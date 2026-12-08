"""Headless YouTube pipeline: research -> script -> polish -> voice -> video -> upload."""
import argparse, asyncio, json, os, random, subprocess, sys, time
import requests, llm

OUT = "out"
VOICE = os.getenv("VOICE_ID", "en-GB-LibbyNeural")  # returns word timings
WATERMARK = os.getenv("WATERMARK_TEXT", "")
SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly"]


# ---------- YouTube ----------
def yt_client():
    """Always builds a NEW client (call again after rendering: old sockets die during long renders)."""
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build
    c = Credentials(None, refresh_token=os.environ["YOUTUBE_REFRESH_TOKEN"],
                    token_uri="https://oauth2.googleapis.com/token",
                    client_id=os.environ["YOUTUBE_CLIENT_ID"], client_secret=os.environ["YOUTUBE_CLIENT_SECRET"], scopes=SCOPES)
    c.refresh(Request())
    return build("youtube", "v3", credentials=c, cache_discovery=False)


def upload(path, meta, privacy):
    from googleapiclient.http import MediaFileUpload
    import httplib2
    yt = yt_client()  # fresh
    body = {"snippet": {"title": meta["title"][:100], "description": meta["description"][:4900],
                        "tags": meta.get("tags", [])[:15], "categoryId": "27"},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}}
    req = yt.videos().insert(part="snippet,status", body=body,
                             media_body=MediaFileUpload(path, chunksize=8 * 1024 * 1024, resumable=True))
    resp, tries = None, 0
    while resp is None:
        try:
            _, resp = req.next_chunk()
        except (BrokenPipeError, ConnectionError, OSError, httplib2.HttpLib2Error) as e:
            tries += 1
            if tries > 5:
                raise
            print(f"upload retry {tries}/5: {e}")
            for conn in getattr(getattr(yt, "_http", None), "connections", {}).values():
                try: conn.close()
                except Exception: pass
            getattr(getattr(yt, "_http", None), "connections", {}).clear()
            time.sleep(2 ** tries)
    return resp["id"]


# ---------- pre-flight ----------
def check():
    ok_llm = False
    for p, env in llm.KEYS.items():
        if not os.getenv(env, "").strip():
            print(f"{p:10} MISSING key"); continue
        try:
            llm.ask(p, "Reply with JSON.", 'Return {"ok": true}'); print(f"{p:10} OK"); ok_llm = True
        except Exception as e:
            print(f"{p:10} FAIL {type(e).__name__}: {str(e)[:100]}")
    print("pexels    ", "key set" if os.getenv("PEXELS_API_KEY") else "no key (solid background)")
    try:
        items = yt_client().channels().list(part="snippet", mine=True).execute().get("items", [])
        print("youtube    OK channel:", items[0]["snippet"]["title"] if items else "(none!)")
        ok_yt = bool(items)
    except Exception as e:
        print(f"youtube    FAIL {type(e).__name__}: {str(e)[:150]}"); ok_yt = False
    return ok_llm and ok_yt


# ---------- topics ----------
def pick_topic(a):
    if a.topic:
        return {"topic": a.topic, "angle": ""}, None
    if os.path.exists("topics.json"):
        q = json.load(open("topics.json"))
        for t in q:
            if not t.get("used") and t.get("video_type", a.video_type) == a.video_type:
                return t, q
    return None, None


def mark_used(t, q):
    if q is not None:
        t["used"] = True
        json.dump(q, open("topics.json", "w"), indent=2)


# ---------- content ----------
def make_content(topic, angle, vt):
    secs = "45-55" if vt == "shorts" else "300-420"
    if not topic:
        r = llm.call("research", "You are a viral YouTube researcher. Output JSON only.",
                     'Pick ONE fresh, surprising, factual topic for a faceless educational channel. '
                     'JSON: {"topic": str, "angle": str, "facts": [str]}')
    else:
        r = llm.call("research", "You are a viral YouTube researcher. Output JSON only.",
                     f'Topic: {topic}. Angle: {angle}. JSON: {{"topic": str, "angle": str, "facts": [5-8 verified facts]}}')
    s = llm.call("script", "You write punchy viral retention-optimised voiceover scripts. Output JSON only.",
                 f'Research: {json.dumps(r)}\nWrite a {secs} second {vt} script: strong hook in first 3s, short sentences, '
                 'loop-friendly ending. JSON: {"title": str, "script": str, "description": str, "tags": [str]}')
    return llm.call("polish", "You are a YouTube SEO editor and JSON repairer. Output JSON only.",
                    f'Tighten the hook, optimise title (<70 chars, curiosity), description, 10-15 tags. Keep facts. '
                    f'Same JSON keys: title, script, description, tags.\n{json.dumps(s)}')


# ---------- voice + captions ----------
def ts(t):
    h, r = divmod(int(t * 1000), 3600000); m, r = divmod(r, 60000); s, ms = divmod(r, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def build_srt(words, n=3):
    out = []
    for i in range(0, len(words), n):
        g = words[i:i + n]
        out.append(f"{len(out)+1}\n{ts(g[0][0])} --> {ts(g[-1][1])}\n{' '.join(w[2] for w in g)}\n")
    return "\n".join(out)


async def tts(text, mp3):
    import edge_tts
    c = edge_tts.Communicate(text, VOICE, boundary="WordBoundary")
    words = []
    with open(mp3, "wb") as f:
        async for ch in c.stream():
            if ch["type"] == "audio":
                f.write(ch["data"])
            elif ch["type"] == "WordBoundary":
                s = ch["offset"] / 1e7
                words.append((s, s + ch["duration"] / 1e7, ch["text"]))
    return words


# ---------- video ----------
def background(vt):
    key = os.getenv("PEXELS_API_KEY", "").strip()
    if not key:
        return None
    try:  # one request, hard timeout, never blocks the job
        r = requests.get("https://api.pexels.com/v1/search", headers={"Authorization": key}, timeout=8,
                         params={"query": "nature abstract", "orientation": "portrait" if vt == "shorts" else "landscape", "per_page": 15})
        url = random.choice(r.json()["photos"])["src"]["large2x"]
        p = f"{OUT}/bg.jpg"; open(p, "wb").write(requests.get(url, timeout=10).content); return p
    except Exception as e:
        print("pexels skipped:", e); return None


def render(mp3, srt, vt, dur):
    w, h = (1080, 1920) if vt == "shorts" else (1920, 1080)
    bg = background(vt)
    src = ["-loop", "1", "-i", bg] if bg else ["-f", "lavfi", "-i", f"color=c=0x101830:s={w}x{h}"]
    vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},eq=brightness=-0.15,"
    vf += f"subtitles={srt}:force_style='FontSize={14 if vt=='shorts' else 18},Bold=1,Alignment=2,MarginV={w//4 if vt=='shorts' else 60},Outline=3'"
    if WATERMARK:
        vf += f",drawtext=text='{WATERMARK}':fontcolor=white@0.6:fontsize=36:x=w-tw-30:y=30"
    mp4 = f"{OUT}/video.mp4"
    subprocess.run(["ffmpeg", "-y", *src, "-i", mp3, "-t", f"{dur+0.5}", "-vf", vf, "-r", "30",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-c:a", "aac", "-shortest", mp4],
                   check=True, capture_output=True)
    return mp4


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--video-type", choices=["shorts", "normal"], default="shorts")
    ap.add_argument("--topic", default="")
    ap.add_argument("--privacy", choices=["private", "unlisted", "public"], default="private")
    ap.add_argument("--no-upload", action="store_true")
    a = ap.parse_args()
    if a.check:
        sys.exit(0 if check() else 1)
    os.makedirs(OUT, exist_ok=True)
    t, q = pick_topic(a)
    c = make_content(t["topic"] if t else "", t["angle"] if t else "", a.video_type)
    json.dump(c, open(f"{OUT}/content.json", "w"), indent=2)
    words = asyncio.run(tts(c["script"], f"{OUT}/voice.mp3"))
    open(f"{OUT}/cap.srt", "w").write(build_srt(words))
    mp4 = render(f"{OUT}/voice.mp3", f"{OUT}/cap.srt", a.video_type, words[-1][1] if words else 50)
    print("rendered", mp4)
    if a.no_upload:
        return
    vid = upload(mp4, c, a.privacy)
    print("uploaded https://youtu.be/" + vid)
    if t: mark_used(t, q)


if __name__ == "__main__":
    main()
