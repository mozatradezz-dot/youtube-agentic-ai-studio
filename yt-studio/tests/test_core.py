import os, sys; sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import llm, run

def test_extract_json_ok_and_refusal():
    assert llm.extract_json('x ```json\n{"a":1}\n``` y') == {"a": 1}
    assert llm.extract_json("I'm sorry, but I cannot assist with that request.") is None

def test_skips_missing_keys(monkeypatch):
    for k in llm.KEYS.values(): monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    assert llm.available(llm.CHAINS["research"]) == ["openai"]

def test_failover_and_repair(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "x"); monkeypatch.setenv("OPENAI_API_KEY", "x")
    calls = []
    def fake(p, s, pr):
        calls.append(p)
        if p == "gemini": raise RuntimeError("429")
        return "sorry" if len([c for c in calls if c == "openai"]) == 1 else '{"ok": 1}'
    monkeypatch.setattr(llm, "ask", fake)
    assert llm.call("research", "s", "p", log=lambda *_: None) == {"ok": 1}
    assert calls == ["gemini", "openai", "openai"]  # failover, then one repair call

def test_no_keys_raises(monkeypatch):
    for k in llm.KEYS.values(): monkeypatch.delenv(k, raising=False)
    try: llm.call("script", "s", "p"); assert False
    except RuntimeError: pass

def test_srt():
    s = run.build_srt([(0, .4, "a"), (.4, .8, "b"), (.8, 1.2, "c"), (1.2, 1.6, "d")])
    assert "00:00:00,000 --> 00:00:01,200\na b c" in s and "d" in s
