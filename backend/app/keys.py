"""API keys and account credentials, pasted on the Settings page.

They are written to the project's .env (git-ignored, owner-only permissions) and take effect at once.
The API never sends a stored key back to the browser: only whether it is set and its last 4 characters.
"""
from __future__ import annotations

import os
import re
import threading

import httpx

from .settings import ROOT

ENV_FILE = ROOT / ".env"
_lock = threading.Lock()

# name, group, label, where to get it, needed?
KEYS: list[dict] = [
    {"name": "GEMINI_API_KEY", "group": "ai", "label": "Google Gemini", "url": "https://aistudio.google.com/apikey",
     "need": "recommended", "help": "Free. Scores and ranks moments (fast, best quality), and reads your scripts aloud."},
    {"name": "OPENROUTER_API_KEY", "group": "ai", "label": "OpenRouter", "url": "https://openrouter.ai/settings/keys",
     "need": "recommended", "help": "Free models. Backup when Gemini is busy; translation."},
    {"name": "GROQ_API_KEY", "group": "ai", "label": "Groq", "url": "https://console.groq.com/keys",
     "need": "optional", "help": "Free tier. Cloud transcription (Whisper). Optional: local Cohere Transcribe is more accurate."},
    {"name": "PEXELS_API_KEY", "group": "stock", "label": "Pexels", "url": "https://www.pexels.com/api/", "need": "optional",
     "help": "Free. Finds the stock videos for automatic B-roll and for videos from a script."},
    {"name": "ASR_ENGINE", "group": "asr", "label": "Transcription engine", "url": "https://huggingface.co/CohereLabs/cohere-transcribe-2.0",
     "need": "optional", "choices": ["auto", "cohere-nano", "cohere", "whisper", "groq"],
     "help": "Auto uses Cohere Transcribe 2 Nano on this computer: more accurate than Whisper and far faster. "
             "The first run downloads the model (0.9 GB, or 4.3 GB for the full model)."},
    {"name": "YOUTUBE_CLIENT_ID", "group": "youtube", "label": "Google OAuth client ID",
     "url": "https://console.cloud.google.com/apis/credentials", "need": "optional",
     "help": "Enable “YouTube Data API v3”, create an OAuth client (Web application) with the redirect URI below."},
    {"name": "YOUTUBE_CLIENT_SECRET", "group": "youtube", "label": "Google OAuth client secret",
     "url": "https://console.cloud.google.com/apis/credentials", "need": "optional", "help": ""},
    {"name": "TIKTOK_CLIENT_KEY", "group": "tiktok", "label": "TikTok client key", "url": "https://developers.tiktok.com/apps",
     "need": "optional", "help": "Create a Desktop app with Login Kit + Content Posting API (scope video.upload) and the redirect URI below."},
    {"name": "TIKTOK_CLIENT_SECRET", "group": "tiktok", "label": "TikTok client secret", "url": "https://developers.tiktok.com/apps",
     "need": "optional", "help": ""},
    {"name": "INSTAGRAM_ACCESS_TOKEN", "group": "instagram", "label": "Instagram access token",
     "url": "https://developers.facebook.com/docs/instagram-platform/content-publishing", "need": "optional",
     "help": "Long-lived token for a professional (Business/Creator) account with instagram_content_publish."},
    {"name": "INSTAGRAM_USER_ID", "group": "instagram", "label": "Instagram user ID",
     "url": "https://developers.facebook.com/docs/instagram-platform/content-publishing", "need": "optional", "help": ""},
]
NAMES = {k["name"] for k in KEYS}
_VALUE = re.compile(r"^[\x21-\x7e]{1,4096}$")      # printable ASCII, no spaces / newlines / quotes issues


def get(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def status() -> list[dict]:
    out = []
    for k in KEYS:
        v = get(k["name"])
        if k.get("choices"):      # a plain setting, not a secret: the value itself is shown
            out.append({**k, "set": bool(v), "hint": "", "value": v if v in k["choices"] else k["choices"][0]})
            continue
        out.append({**k, "set": bool(v), "hint": ("…" + v[-4:]) if len(v) >= 12 else ("set" if v else "")})
    return out


def save(values: dict[str, str | None]) -> None:
    """Set (non-empty) or remove (empty / None) keys in .env, keeping comments and other lines."""
    for name, v in values.items():
        if name not in NAMES:
            raise ValueError(f"Unknown key: {name}")
        choices = next((k.get("choices") for k in KEYS if k["name"] == name), None)
        if v and choices and v.strip() not in choices:
            raise ValueError(f"{name}: must be one of {', '.join(choices)}.")
        if v and not _VALUE.match(v.strip()):
            raise ValueError(f"{name}: keys are a single line without spaces.")
    with _lock:
        lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else ["# Secrets — never commit this file."]
        todo = {n: (v or "").strip() for n, v in values.items()}
        out = []
        for line in lines:
            m = re.match(r"\s*([A-Z0-9_]+)\s*=", line)
            if m and m.group(1) in todo:
                v = todo.pop(m.group(1))
                if v:
                    out.append(f"{m.group(1)}={v}")
                continue
            out.append(line)
        out += [f"{n}={v}" for n, v in todo.items() if v]
        tmp = ENV_FILE.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(out) + "\n")
        os.replace(tmp, ENV_FILE)
        os.chmod(ENV_FILE, 0o600)
        for n, v in values.items():
            if (v or "").strip():
                os.environ[n] = v.strip()
            else:
                os.environ.pop(n, None)


def test(name: str) -> tuple[bool, str]:
    """Make one cheap, read-only call to check a key works. Never logs the key."""
    v = get(name)
    if not v:
        return False, "Not set."
    try:
        if name == "GEMINI_API_KEY":
            r = httpx.get("https://generativelanguage.googleapis.com/v1beta/models", headers={"x-goog-api-key": v}, timeout=20)
        elif name == "OPENROUTER_API_KEY":
            r = httpx.get("https://openrouter.ai/api/v1/key", headers={"Authorization": f"Bearer {v}"}, timeout=20)
        elif name == "GROQ_API_KEY":
            r = httpx.get("https://api.groq.com/openai/v1/models", headers={"Authorization": f"Bearer {v}"}, timeout=20)
        elif name == "PEXELS_API_KEY":
            r = httpx.get("https://api.pexels.com/videos/search", params={"query": "city", "per_page": 1}, headers={"Authorization": v}, timeout=20)
        elif name == "INSTAGRAM_ACCESS_TOKEN":
            host = "graph.instagram.com" if v.startswith("IG") else "graph.facebook.com"
            r = httpx.get(f"https://{host}/me", params={"fields": "id,username" if host.startswith("graph.instagram") else "id,name"},
                          headers={"Authorization": f"Bearer {v}"}, timeout=20)
        else:
            return True, "Saved. It is checked when you connect the account."
    except httpx.HTTPError as e:
        return False, f"Could not reach the service: {type(e).__name__}"
    if r.status_code == 200:
        return True, "Works."
    if r.status_code in (400, 401, 403):
        return False, "Rejected: the key is wrong, expired or missing permissions."
    if r.status_code == 429:
        return True, "Valid, but rate-limited right now."
    return False, f"Unexpected answer ({r.status_code})."
