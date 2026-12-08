"""3-AI router: Gemini / OpenAI / Claude / Groq over plain HTTP. Skips providers with no key."""
import json, os, re, requests

T = 60
MODELS = {  # override any with env, e.g. OPENAI_MODEL
    "gemini": os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
    "openai": os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
    "anthropic": os.getenv("ANTHROPIC_MODEL", "claude-3-5-haiku-latest"),
    "groq": os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
}
KEYS = {"gemini": "GEMINI_API_KEY", "openai": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY", "groq": "GROQ_API_KEY"}
CHAINS = {
    "research": ["gemini", "openai", "anthropic", "groq"],
    "script":   ["openai", "anthropic", "gemini"],
    "polish":   ["anthropic", "openai", "gemini"],
}


def available(chain):
    return [p for p in chain if os.getenv(KEYS[p], "").strip()]


def _post(url, headers, body):
    r = requests.post(url, headers=headers, json=body, timeout=T)
    r.raise_for_status()
    return r.json()


def ask(provider, system, prompt):
    key, m = os.environ[KEYS[provider]].strip(), MODELS[provider]
    if provider == "gemini":
        j = _post(f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={key}", {},
                  {"systemInstruction": {"parts": [{"text": system}]},
                   "contents": [{"parts": [{"text": prompt}]}],
                   "generationConfig": {"responseMimeType": "application/json"}})
        return j["candidates"][0]["content"]["parts"][0]["text"]
    if provider in ("openai", "groq"):
        base = "https://api.openai.com/v1" if provider == "openai" else "https://api.groq.com/openai/v1"
        j = _post(base + "/chat/completions", {"Authorization": "Bearer " + key},
                  {"model": m, "response_format": {"type": "json_object"},
                   "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]})
        return j["choices"][0]["message"]["content"]
    j = _post("https://api.anthropic.com/v1/messages", {"x-api-key": key, "anthropic-version": "2023-06-01"},
              {"model": m, "max_tokens": 4096, "system": system,
               "messages": [{"role": "user", "content": prompt}]})
    return j["content"][0]["text"]


def extract_json(text):
    """First {...} object in text, or None (refusals / prose / bad JSON)."""
    s = re.sub(r"```(?:json)?", "", text or "")
    a, b = s.find("{"), s.rfind("}")
    if a < 0 or b <= a:
        return None
    try:
        return json.loads(s[a:b + 1])
    except ValueError:
        return None


def call(role, system, prompt, log=print):
    """Walk the role's chain; per provider: ask, extract, one repair call, else next provider."""
    errors = []
    for p in available(CHAINS[role]):
        try:
            out = ask(p, system, prompt)
            data = extract_json(out)
            if data is None:
                out = ask(p, system, "Return ONLY valid JSON. Fix this so it is valid JSON "
                          "matching the original request, no commentary:\n" + (out or "")[:6000] +
                          "\n\nOriginal request:\n" + prompt)
                data = extract_json(out)
            if data is not None:
                log(f"[{role}] ok via {p}")
                return data
            errors.append(f"{p}: no JSON")
        except Exception as e:
            errors.append(f"{p}: {type(e).__name__} {str(e)[:120]}")
        log(f"[{role}] {errors[-1]} -> next")
    raise RuntimeError(f"All providers failed for '{role}': {errors or 'no API keys set'}")
