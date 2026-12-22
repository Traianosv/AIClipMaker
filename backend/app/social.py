"""Post finished clips to YouTube Shorts, TikTok and Instagram Reels with the user's own developer credentials.

- YouTube: OAuth 2.0 (PKCE) + resumable videos.insert. With a publish time, YouTube makes the video public by itself.
- TikTok: Login Kit for Desktop (PKCE, hex S256) + Content Posting API "upload to inbox": the clip arrives as a draft in
  the TikTok app, where the user adds sounds and posts it. Unaudited apps are limited to private posting.
- Instagram: a pasted long-lived token + resumable Reels upload from this computer (no public URL needed).

Tokens are kept in data/social.json with owner-only permissions and never sent to the browser.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

import httpx

from . import db, keys
from .settings import DATA

log = logging.getLogger("social")

API_URL = os.environ.get("CLIPMAKER_API_URL", "http://localhost:8000").rstrip("/")
APP_URL = os.environ.get("CLIPMAKER_APP_URL", "http://localhost:3000").rstrip("/")
TOKENS = DATA / "social.json"
PLATFORMS = ("youtube", "tiktok", "instagram")
IG_VERSION = "v21.0"

_lock = threading.Lock()
_pending: dict[str, dict] = {}            # OAuth state -> {platform, verifier, at}
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="post")
on_offline = lambda pid: False            # set by posts.py: True when a post without a connection will be tried again


class SocialError(RuntimeError):
    pass


def redirect_uri(platform: str) -> str:
    return f"{API_URL}/v1/social/{platform}/callback"


# ------------------------------------------------------------------ token store

def _tokens() -> dict:
    return json.loads(TOKENS.read_text(encoding="utf-8")) if TOKENS.exists() else {}


def _save_tokens(d: dict) -> None:
    tmp = TOKENS.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f)
    os.replace(tmp, TOKENS)


def _set_token(platform: str, tok: dict | None) -> None:
    with _lock:
        d = _tokens()
        if tok is None:
            d.pop(platform, None)
        else:
            d[platform] = tok
        _save_tokens(d)


def status() -> dict:
    t = _tokens()
    out = {}
    for p in PLATFORMS:
        if p == "instagram":
            ready = bool(keys.get("INSTAGRAM_ACCESS_TOKEN") and keys.get("INSTAGRAM_USER_ID"))
            out[p] = {"configured": ready, "connected": ready, "account": None, "redirect_uri": None}
            continue
        cid, sec = ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET") if p == "youtube" else ("TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET")
        out[p] = {"configured": bool(keys.get(cid) and keys.get(sec)), "connected": p in t,
                  "account": (t.get(p) or {}).get("account"), "redirect_uri": redirect_uri(p)}
    return out


def disconnect(platform: str) -> None:
    _set_token(platform, None)


# ------------------------------------------------------------------ OAuth

def auth_url(platform: str) -> str:
    verifier = secrets.token_urlsafe(64)[:96]
    state = secrets.token_urlsafe(24)
    now = time.time()
    for s in [s for s, v in _pending.items() if now - v["at"] > 900]:
        _pending.pop(s, None)
    _pending[state] = {"platform": platform, "verifier": verifier, "at": now}
    if platform == "youtube":
        cid = keys.get("YOUTUBE_CLIENT_ID")
        if not cid:
            raise SocialError("Add your Google OAuth client ID and secret first.")
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
            "client_id": cid, "redirect_uri": redirect_uri("youtube"), "response_type": "code",
            "scope": "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly",
            "access_type": "offline", "prompt": "consent", "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256"})
    if platform == "tiktok":
        ck = keys.get("TIKTOK_CLIENT_KEY")
        if not ck:
            raise SocialError("Add your TikTok client key and secret first.")
        challenge = hashlib.sha256(verifier.encode()).hexdigest()      # TikTok desktop: hex-encoded SHA-256
        return "https://www.tiktok.com/v2/auth/authorize/?" + urlencode({
            "client_key": ck, "redirect_uri": redirect_uri("tiktok"), "response_type": "code",
            "scope": "user.info.basic,video.upload", "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256"})
    raise SocialError("This platform does not use a sign-in flow.")


def finish_auth(platform: str, code: str, state: str) -> None:
    p = _pending.pop(state, None)
    if not p or p["platform"] != platform or time.time() - p["at"] > 900:
        raise SocialError("The sign-in link expired or was not started here. Try Connect again.")
    if platform == "youtube":
        r = httpx.post("https://oauth2.googleapis.com/token", data={
            "client_id": keys.get("YOUTUBE_CLIENT_ID"), "client_secret": keys.get("YOUTUBE_CLIENT_SECRET"),
            "code": code, "code_verifier": p["verifier"], "grant_type": "authorization_code",
            "redirect_uri": redirect_uri("youtube")}, timeout=30)
        tok = _check(r, "Google")
        tok["expires_at"] = time.time() + int(tok.get("expires_in", 3600)) - 60
        try:
            ch = httpx.get("https://www.googleapis.com/youtube/v3/channels", params={"part": "snippet", "mine": "true"},
                           headers={"Authorization": f"Bearer {tok['access_token']}"}, timeout=20).json()
            tok["account"] = ch["items"][0]["snippet"]["title"]
        except Exception:
            tok["account"] = None
    else:
        r = httpx.post("https://open.tiktokapis.com/v2/oauth/token/", data={
            "client_key": keys.get("TIKTOK_CLIENT_KEY"), "client_secret": keys.get("TIKTOK_CLIENT_SECRET"),
            "code": code, "grant_type": "authorization_code", "redirect_uri": redirect_uri("tiktok"),
            "code_verifier": p["verifier"]}, timeout=30)
        tok = _check(r, "TikTok")
        if "access_token" not in tok:
            raise SocialError("TikTok sign-in failed: " + str(tok.get("error_description") or tok.get("error") or "no token")[:200])
        tok["expires_at"] = time.time() + int(tok.get("expires_in", 86400)) - 60
        try:
            u = httpx.get("https://open.tiktokapis.com/v2/user/info/", params={"fields": "display_name"},
                          headers={"Authorization": f"Bearer {tok['access_token']}"}, timeout=20).json()
            tok["account"] = u["data"]["user"]["display_name"]
        except Exception:
            tok["account"] = None
    _set_token(platform, {k: tok.get(k) for k in ("access_token", "refresh_token", "expires_at", "account", "open_id")})


def _check(r: httpx.Response, who: str) -> dict:
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code >= 400:
        msg = body.get("error_description") or body.get("error") or (body.get("error", {}) if isinstance(body.get("error"), dict) else "")
        if isinstance(msg, dict):
            msg = msg.get("message") or msg.get("code")
        raise SocialError(f"{who} said: {str(msg or r.status_code)[:300]}")
    return body


def _access(platform: str) -> str:
    tok = _tokens().get(platform)
    if not tok:
        raise SocialError(f"Connect your {platform.title()} account in Settings first.")
    if time.time() < (tok.get("expires_at") or 0):
        return tok["access_token"]
    if not tok.get("refresh_token"):
        raise SocialError(f"Your {platform.title()} sign-in expired. Connect again in Settings.")
    if platform == "youtube":
        r = httpx.post("https://oauth2.googleapis.com/token", data={
            "client_id": keys.get("YOUTUBE_CLIENT_ID"), "client_secret": keys.get("YOUTUBE_CLIENT_SECRET"),
            "refresh_token": tok["refresh_token"], "grant_type": "refresh_token"}, timeout=30)
    else:
        r = httpx.post("https://open.tiktokapis.com/v2/oauth/token/", data={
            "client_key": keys.get("TIKTOK_CLIENT_KEY"), "client_secret": keys.get("TIKTOK_CLIENT_SECRET"),
            "refresh_token": tok["refresh_token"], "grant_type": "refresh_token"}, timeout=30)
    try:
        new = _check(r, platform.title())
    except SocialError as e:
        raise SocialError(f"Your {platform.title()} sign-in expired ({e}). Connect again in Settings.") from e
    tok["access_token"] = new["access_token"]
    tok["refresh_token"] = new.get("refresh_token") or tok["refresh_token"]
    tok["expires_at"] = time.time() + int(new.get("expires_in", 3600)) - 60
    _set_token(platform, tok)
    return tok["access_token"]


# ------------------------------------------------------------------ posting

def start_post(render: dict, platform: str, title: str, caption: str, privacy: str) -> dict:
    if platform not in PLATFORMS:
        raise SocialError("Unknown platform.")
    if render.get("status") != "done" or not render.get("path") or not Path(render["path"]).exists():
        raise SocialError("Export the clip first.")
    if platform == "instagram" and not status()["instagram"]["connected"]:
        raise SocialError("Add your Instagram access token and user ID in Settings first.")
    if platform != "instagram":
        _access(platform)          # fail now, not in the background, when the account is not connected
    pid = db.new_id("post")
    row = {"id": pid, "render_id": render["id"], "clip_id": render["clip_id"], "platform": platform, "status": "uploading",
           "progress": 0.0, "url": None, "error": None, "created_at": db.now(), "title": title.strip(), "caption": caption.strip(), "privacy": privacy}
    clip = db.get("clips", render["clip_id"]) or {}
    meta = clip.get("meta") or {}
    db.insert("posts", {**row, "meta": {"score": meta.get("total"), "scores": meta.get("scores"), "duration_s": render.get("duration_s"),
                                        "style": clip.get("caption_style"), "project": (db.get("sources", clip.get("source_id") or "") or {}).get("name")}})
    submit(pid, render["path"])
    return row


def submit(pid: str, path: str, publish_at: float | None = None) -> None:
    """Upload in the background. The row in posts holds the title, caption and visibility."""
    _pool.submit(_run, pid, Path(path), publish_at)


def _run(pid: str, path: Path, publish_at: float | None = None) -> None:
    p = db.get("posts", pid)
    platform, title, caption, privacy = p["platform"], p["title"] or "", p["caption"] or "", p["privacy"] or "private"

    def prog(p: float) -> None:
        db.update("posts", pid, progress=round(min(0.99, p), 3))
    try:
        remote = None
        if platform == "youtube":
            url, note, remote = _youtube(path, title, caption, privacy, prog, publish_at)
        elif platform == "tiktok":
            url, note = _tiktok(path, prog)
        else:
            url, note, remote = _instagram(path, caption, prog)
        db.update("posts", pid, status="handed" if publish_at else "done", progress=1.0, url=url, error=note, remote_id=remote,
                  published_at=publish_at or db.now())
    except Exception as e:      # noqa: BLE001 - whatever went wrong, the row must not stay "uploading"
        if isinstance(e, httpx.ConnectError) and on_offline(pid):
            return
        log.warning("post %s to %s failed: %s", pid, platform, e)
        sent = isinstance(e, httpx.HTTPError) and (db.get("posts", pid) or {}).get("progress")
        db.update("posts", pid, status="failed", error=str(e)[:400] + (
            " The connection broke during the upload: check on the platform whether the video is there before you try again." if sent else ""))


def _youtube(path: Path, title: str, caption: str, privacy: str, prog, publish_at: float | None = None) -> tuple[str, str | None, str]:
    token = _access("youtube")
    size = path.stat().st_size
    if "#shorts" not in (title + caption).lower():
        caption = (caption + "\n#Shorts").strip()
    meta = {"snippet": {"title": (title or "Clip")[:100], "description": caption[:4900], "categoryId": "22"},
            "status": {"privacyStatus": privacy if privacy in ("private", "unlisted", "public") else "private",
                       "selfDeclaredMadeForKids": False}}
    if publish_at:
        meta["status"].update(privacyStatus="private", publishAt=datetime.fromtimestamp(publish_at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    r = httpx.post("https://www.googleapis.com/upload/youtube/v3/videos",
                   params={"uploadType": "resumable", "part": "snippet,status"},
                   headers={"Authorization": f"Bearer {token}", "X-Upload-Content-Type": "video/mp4",
                            "X-Upload-Content-Length": str(size)}, json=meta, timeout=60)
    _check(r, "YouTube")
    loc = r.headers["Location"]
    body = _put_file(loc, path, {"Authorization": f"Bearer {token}", "Content-Type": "video/mp4"}, prog)
    vid = body.get("id")
    status_ = (body.get("status") or {}).get("privacyStatus")
    note = None
    if status_ and status_ != meta["status"]["privacyStatus"]:
        note = f"YouTube kept it {status_}. Change the visibility in YouTube Studio."
    return f"https://youtube.com/shorts/{vid}", note, vid


def _put_file(url: str, path: Path, headers: dict, prog, chunk: int = 8 * 1024**2) -> dict:
    """Upload in one PUT, streaming the file so progress can be reported."""
    size = path.stat().st_size

    def gen():
        sent = 0
        with open(path, "rb") as f:
            while True:
                b = f.read(chunk)
                if not b:
                    break
                sent += len(b)
                prog(0.05 + 0.9 * sent / size)
                yield b
    r = httpx.put(url, content=gen(), headers={**headers, "Content-Length": str(size)}, timeout=httpx.Timeout(60, write=600))
    return _check(r, "Upload")


def _tiktok(path: Path, prog) -> tuple[str | None, str | None]:
    token = _access("tiktok")
    size = path.stat().st_size
    MB = 1024**2
    if size <= 64 * MB:
        chunk, count = size, 1
    else:
        chunk = 10 * MB
        count = size // chunk           # the last chunk takes the remainder (allowed up to 128 MB)
    r = httpx.post("https://open.tiktokapis.com/v2/post/publish/inbox/video/init/",
                   headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8"},
                   json={"source_info": {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk,
                                         "total_chunk_count": count}}, timeout=30)
    body = _check(r, "TikTok")
    err = body.get("error") or {}
    if err.get("code") not in (None, "ok"):
        raise SocialError(f"TikTok said: {err.get('message') or err.get('code')}")
    data = body["data"]
    with open(path, "rb") as f:
        for i in range(count):
            a = i * chunk
            n = size - a if i == count - 1 else chunk
            f.seek(a)
            blob = f.read(n)
            r = httpx.put(data["upload_url"], content=blob, timeout=httpx.Timeout(60, write=600), headers={
                "Content-Type": "video/mp4", "Content-Length": str(n), "Content-Range": f"bytes {a}-{a + n - 1}/{size}"})
            if r.status_code >= 400:
                raise SocialError(f"TikTok upload failed ({r.status_code}).")
            prog(0.05 + 0.85 * (i + 1) / count)
    for _ in range(40):            # wait until TikTok has the draft
        time.sleep(3)
        s = httpx.post("https://open.tiktokapis.com/v2/post/publish/status/fetch/",
                       headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8"},
                       json={"publish_id": data["publish_id"]}, timeout=30)
        st = (_check(s, "TikTok").get("data") or {}).get("status")
        if st in ("SEND_TO_USER_INBOX", "PUBLISH_COMPLETE"):
            return None, "Sent to your TikTok inbox: open the TikTok app to finish and post it."
        if st == "FAILED":
            raise SocialError("TikTok could not process the video: " + str((s.json().get("data") or {}).get("fail_reason")))
    return None, "Uploaded. TikTok is still processing it: check your TikTok inbox in a few minutes."


def _instagram(path: Path, caption: str, prog) -> tuple[str | None, str | None, str]:
    token = keys.get("INSTAGRAM_ACCESS_TOKEN")
    uid = keys.get("INSTAGRAM_USER_ID")
    host = "graph.instagram.com" if token.startswith("IG") else "graph.facebook.com"
    auth = {"Authorization": f"Bearer {token}"}
    r = httpx.post(f"https://{host}/{IG_VERSION}/{uid}/media", headers=auth, timeout=30,
                   data={"media_type": "REELS", "upload_type": "resumable", "caption": caption[:2200], "share_to_feed": "true"})
    c = _check(r, "Instagram")
    cid, uri = c["id"], c.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{IG_VERSION}/{c['id']}"
    size = path.stat().st_size
    prog(0.1)
    with open(path, "rb") as f:
        r = httpx.post(uri, content=f.read(), timeout=httpx.Timeout(60, write=600),
                       headers={"Authorization": f"OAuth {token}", "offset": "0", "file_size": str(size)})
    _check(r, "Instagram upload")
    prog(0.7)
    for _ in range(60):
        time.sleep(5)
        s = _check(httpx.get(f"https://{host}/{IG_VERSION}/{cid}", params={"fields": "status_code,status"}, headers=auth, timeout=30), "Instagram")
        if s.get("status_code") == "FINISHED":
            break
        if s.get("status_code") in ("ERROR", "EXPIRED"):
            raise SocialError("Instagram could not process the video: " + str(s.get("status") or s.get("status_code")))
    else:
        raise SocialError("Instagram is still processing the video after 5 minutes. Try again later.")
    prog(0.9)
    pub = _check(httpx.post(f"https://{host}/{IG_VERSION}/{uid}/media_publish", headers=auth, data={"creation_id": cid}, timeout=60), "Instagram")
    try:
        link = _check(httpx.get(f"https://{host}/{IG_VERSION}/{pub['id']}", params={"fields": "permalink"}, headers=auth, timeout=30), "Instagram")
        return link.get("permalink"), None, pub["id"]
    except (SocialError, httpx.HTTPError):          # it is online: only its link is unknown
        return None, None, pub["id"]
