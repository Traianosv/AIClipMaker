"""Watched channels: notice a new video (or a stream that starts) and make clips from it with no clicks.

One background thread lists the newest videos of every channel every few minutes. The first look only remembers what
is already there. After that an unknown video becomes an ordinary project with the choices saved on the channel.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import db
from .pipeline import live, runner
from .settings import DATA

log = logging.getLogger("channels")

EVERY_S = 300                  # how often a channel is checked
LISTED = 30                    # newest videos looked at on every check
MAX_NEW = 3                    # after a long time off, only the newest few are made: the rest wait for a click
MIN_S = 60                     # nothing to cut from anything shorter
SETTLE_S = 40 * 60             # a fresh upload first exists in low quality: wait this long for 720p
GIVE_UP_S = 3 * 3600           # a video that cannot be opened for this long is marked as failed
RETRY_S = (600, 1800, 7200)    # a project that failed while downloading is tried again after these pauses
MAX_LIVE = 2                   # streams recorded at the same time
FREE_VIDEO, FREE_LIVE = 6e9, 10e9

_locks: dict[str, threading.Lock] = {}
_guard = threading.Lock()
_wake = threading.Event()
_awake: subprocess.Popen | None = None


class ChannelError(RuntimeError):
    pass


# ------------------------------------------------------------------ links and listings

def parse(url: str) -> tuple[str, str, str]:
    """(platform, tidy link, handle). A video link comes back as platform "video": its channel must be looked up."""
    url = url.strip()
    if re.fullmatch(r"@[\w.\-]{2,}", url):
        url = "https://www.youtube.com/" + url
    if not re.match(r"https?://", url, re.I):
        url = "https://" + url
    m = re.match(r"https?://([^/\s?#]+)/?([^\s?#]*)", url, re.I)
    if not m or "." not in m.group(1):
        raise ChannelError("Paste the link of a channel, for example https://www.youtube.com/@name")
    host, path = re.sub(r"^(www|m)\.", "", m.group(1).lower()), m.group(2).strip("/")
    first = path.split("/")[0]
    if host == "youtu.be" or (host == "youtube.com" and first in ("watch", "live", "shorts")):
        return "video", url, ""
    if host == "youtube.com":
        c = re.match(r"(@[^/]+|(?:channel|c|user)/[^/]+)", path)
        if not c:
            raise ChannelError("Paste the link of a YouTube channel, for example https://www.youtube.com/@name")
        return "youtube", f"https://www.youtube.com/{c.group(1)}", c.group(1).split("/")[-1]
    if host in ("twitch.tv", "kick.com"):
        if not re.fullmatch(r"[\w\-]+", first) or first in ("videos", "video", "directory", "browse", "categories"):
            raise ChannelError(f"Paste the link of the channel itself, for example https://{host}/name")
        return host.split(".")[0], f"https://{'www.' if host == 'twitch.tv' else ''}{host}/{first.lower()}", first
    if not path:
        raise ChannelError("Paste the link of a channel, not of a whole site.")
    return "other", url, path.split("/")[-1]


def _ydl(**extra):
    import yt_dlp
    return yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True, "extract_flat": "in_playlist",
                             "playlistend": LISTED, "js_runtimes": {"node": {}}, "socket_timeout": 20, "retries": 2, **extra})


def _flat(url: str) -> dict:
    with _ydl() as y:
        info = y.extract_info(url, download=False) or {}
        info["entries"] = [e for e in (info.get("entries") or []) if e]
        return info


def _reason(e: Exception) -> str:
    msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "")
    if "404" in msg or "does not exist" in msg:
        return "This channel was not found. Check the link."
    if "403" in msg or "429" in msg or "not a bot" in msg:
        return "The site refused the connection. It sometimes blocks apps for a while. The app keeps trying."
    if any(k in msg for k in ("resolve", "timed out", "Network is unreachable", "Connection", "Temporary failure")):
        return "No connection to the site. The app keeps trying."
    return re.sub(r"^\[[^\]]+\]\s*", "", msg)[:240]


def _item(e: dict) -> dict:
    return {"id": str(e["id"]), "url": e.get("url") or e.get("webpage_url"), "title": e.get("title") or str(e["id"]),
            "duration_s": e.get("duration"), "live": e.get("live_status") == "is_live", "upcoming": e.get("live_status") == "is_upcoming"}


def _youtube(url: str) -> dict:
    def tab(name: str):
        try:
            return _flat(f"{url}/{name}")
        except Exception as e:
            return None if "does not have a" in str(e) else e
    with ThreadPoolExecutor(2) as ex:
        videos, streams = ex.map(tab, ("videos", "streams"))
    for r in (videos, streams):
        if isinstance(r, Exception):
            raise r
    info = videos or streams
    if not info:
        raise ChannelError("This channel has no public videos yet.")
    avatar = next((x["url"] for x in info.get("thumbnails") or [] if x.get("id") == "avatar_uncropped"), None)
    return {"name": info.get("channel") or info.get("title"), "key": info.get("channel_id"), "avatar": avatar and re.sub(r"=s0$", "=s176", avatar),
            "lists": [[_item(e) for e in r["entries"]] for r in (videos, streams) if r]}


def _twitch(url: str, handle: str) -> dict:
    def on():
        try:
            with _ydl() as y:
                i = y.extract_info(url, download=False)
            return i if i.get("is_live") else None
        except Exception as e:
            if any(k in str(e) for k in ("not currently live", "offline")):
                return None
            raise
    with ThreadPoolExecutor(2) as ex:
        vods, now = ex.submit(_flat, f"{url}/videos?filter=archives&sort=time"), ex.submit(on)
        vods, now = vods.result(), now.result()
    items = [_item(e) for e in vods["entries"]]
    if now:
        title = re.sub(r" \d{4}-\d\d-\d\d \d\d:\d\d$", "", now.get("description") or now.get("title") or handle)
        items.insert(0, {"id": f"live-{now['id']}", "url": url, "title": title, "duration_s": None, "live": True, "upcoming": False})
    return {"name": (now or {}).get("uploader") or handle, "avatar": None, "lists": [items]}


def _kick(url: str, handle: str) -> dict:
    with _ydl() as y:
        rows = json.loads(y.urlopen(f"https://kick.com/api/v2/channels/{handle.lower()}/videos").read())
    items = []
    for r in rows[:LISTED]:
        on, vid = bool(r.get("is_live")), (r.get("video") or {}).get("uuid")
        if on or vid:
            items.append({"id": f"live-{r['id']}" if on else vid, "url": url if on else f"{url}/videos/{vid}",
                          "title": r.get("session_title") or handle, "duration_s": (r.get("duration") or 0) / 1000 or None,
                          "live": on, "upcoming": False})
    return {"name": handle, "avatar": None, "lists": [items]}


def listing(platform: str, url: str, handle: str) -> dict:
    """{"name", "avatar", "lists"}: each list holds the newest first. A stream that is on is an item with live=True."""
    try:
        if platform == "youtube":
            return _youtube(url)
        if platform == "twitch":
            return _twitch(url, handle)
        if platform == "kick":
            return _kick(url, handle)
        info = _flat(url)
        if not info["entries"]:
            raise ChannelError("No list of videos was found at this link. Paste the link of the channel page.")
        return {"name": info.get("channel") or info.get("uploader") or info.get("title") or handle, "avatar": None,
                "lists": [[_item(e) for e in info["entries"] if e.get("id") and (e.get("url") or e.get("webpage_url"))]]}
    except ChannelError:
        raise
    except Exception as e:
        raise ChannelError(_reason(e)) from e


def look(url: str) -> dict:
    """One video in full: is it ready, how long, how sharp."""
    with _ydl(noplaylist=True, extract_flat=False) as y:
        i = y.extract_info(url, download=False, process=False) or {}
    heights = [f.get("height") or 0 for f in i.get("formats") or []]
    return {"live_status": "is_live" if i.get("is_live") else i.get("live_status"), "duration_s": i.get("duration"),
            "height": max(heights, default=0), "title": i.get("title"), "channel_url": i.get("channel_url")}


# ------------------------------------------------------------------ deciding

def pick_new(items: list[dict], known: set[str]) -> tuple[list[dict], list[dict]]:
    """(new, old): unknown videos above a known one are new. Unknown ones below every known one only moved up
    because something was deleted, so they are old."""
    at = [n for n, i in enumerate(items) if i["id"] in known]
    last = at[-1] if at else len(items)
    unknown = [(n, i) for n, i in enumerate(items) if i["id"] not in known and not i["upcoming"]]
    return [i for n, i in unknown if n < last], [i for n, i in unknown if n > last]


def judge(v: dict, content: str, waited_s: float) -> tuple[str, str | None]:
    """("go" | "wait" | "skip", reason) for a video that was just looked at in full."""
    if v["live_status"] in ("is_live", "is_upcoming", "post_live"):
        return "wait", "live"
    d = v["duration_s"] or 0
    if d and d < MIN_S:
        return "skip", "short"
    if d > (360 if content == "gaming" else 180) * 60:
        return "skip", "long"
    if 0 < v["height"] < 720 and waited_s < SETTLE_S:
        return "wait", "quality"
    return "go", None


def _add(ch: dict, item: dict, state: str, **kv) -> dict | None:
    """Remember a video. None when another check was faster."""
    row = {"id": f"{ch['id']}:{item['id']}", "channel_id": ch["id"], "url": item["url"], "title": item["title"],
           "duration_s": item["duration_s"], "state": state, "found_at": db.now(), "attempts": 0, **kv}
    try:
        return db.insert("channel_videos", row)
    except db.sqlite3.IntegrityError:
        return None


def _free() -> float:
    return shutil.disk_usage(DATA).free


def _project(ch: dict, v: dict, is_live: bool) -> str:
    sid = db.new_id("src")
    db.insert("sources", {"id": sid, "origin": "live" if is_live else "youtube_url", "youtube_url": v["url"], "name": v["title"],
                          "rights_attested_at": ch["rights_attested_at"], "created_at": db.now()})
    # a stream that was already on when the channel was added may be many hours long: join it from now
    opts = {**ch["options"], "live": is_live, "live_from": "start" if ch["checked_at"] else "now", "mode": "ai", "channel": ch["id"]}
    jid = runner.create_job(sid, opts)["id"]
    log.info("%s: new %s -> %s", ch["name"], "stream" if is_live else "video", jid)
    return jid


def make(ch: dict, vid: str) -> dict:
    """The user pressed "Make clips" on a video of the list."""
    v = db.get("channel_videos", vid)
    if not v or v["channel_id"] != ch["id"]:
        raise ChannelError("This video is not in the list any more.")
    if v["job_id"] and db.get("jobs", v["job_id"]):
        return v
    db.update("channel_videos", vid, state="waiting", note=None, found_at=db.now(), attempts=0)
    _wake.set()
    return db.get("channel_videos", vid)


def _live_running() -> int:
    return sum(1 for j in db.query("SELECT options FROM jobs WHERE status IN ('queued','running')") if (j["options"] or {}).get("live"))


def advance(ch: dict) -> None:
    """Move the videos that are waiting: open them, start their project, or try a failed download again."""
    for v in db.query("SELECT * FROM channel_videos WHERE channel_id=? AND state='waiting' ORDER BY found_at", [ch["id"]]):
        if _free() < FREE_VIDEO:
            db.update("channel_videos", v["id"], note="disk")
            continue
        waited = db.now() - v["found_at"]
        try:
            info = look(v["url"])
        except Exception as e:
            msg = _reason(e)
            if any(k in str(e) for k in ("members", "Private", "Sign in to confirm your age", "removed")):
                db.update("channel_videos", v["id"], state="skipped", note="private")
            elif waited > GIVE_UP_S:
                db.update("channel_videos", v["id"], state="failed", note=msg)
            continue
        verdict, why = judge(info, ch["options"].get("content") or "talk", waited)
        if info["title"] and v["url"].find(v["title"]) >= 0:        # some sites list only numbers
            v["title"] = info["title"]
        kv = {"title": v["title"], "duration_s": info["duration_s"] or v["duration_s"], "note": why}
        if verdict == "go":
            kv.update(state="project", job_id=_project(ch, v, False))
        elif verdict == "skip":
            kv.update(state="skipped")
        db.update("channel_videos", v["id"], **kv)
    for v in db.query("SELECT v.id, v.attempts, v.job_id, j.finished_at, j.stages, j.options FROM channel_videos v JOIN jobs j ON j.id=v.job_id "
                      "WHERE v.channel_id=? AND v.state='project' AND j.status='failed'", [ch["id"]]):
        n = v["attempts"] or 0
        if ((v["stages"] or {}).get("download") or {}).get("status") == "failed" and n < len(RETRY_S) \
                and db.now() - (v["finished_at"] or 0) > RETRY_S[n]:
            db.update("channel_videos", v["id"], attempts=n + 1)
            db.update("jobs", v["job_id"], status="queued", error=None, message=None)
            runner.enqueue("job", v["job_id"])


def _stream(ch: dict, item: dict) -> bool:
    """A stream is on. True when its project covers it, so its recording must not become a second project."""
    row = db.get("channel_videos", f"{ch['id']}:{item['id']}")
    if row:
        job = db.get("jobs", row["job_id"]) if row["job_id"] else None
        return row["state"] == "seen" or bool(job and job["status"] != "failed")
    if not ch["live"] or not live.URL_RE.match(item["url"]) or _live_running() >= MAX_LIVE or _free() < FREE_LIVE:
        return False
    row = _add(ch, item, "project")
    if row:
        db.update("channel_videos", row["id"], job_id=_project(ch, item, True))
    return True


def check(cid: str) -> None:
    """Look at one channel now."""
    with _guard:
        lock = _locks.setdefault(cid, threading.Lock())
    with lock:
        ch = db.get("channels", cid)
        if not ch:
            return
        try:
            got = listing(ch["platform"], ch["url"], ch["handle"])
        except ChannelError as e:
            db.update("channels", cid, checked_at=db.now(), error=str(e), fails=(ch["fails"] or 0) + 1)
            return
        known = {r["id"].split(":", 1)[1] for r in db.query("SELECT id FROM channel_videos WHERE channel_id=?", [cid])}
        on = [i for items in got["lists"] for i in items if i["live"]]
        covered = [_stream(ch, i) for i in on]
        fresh = []
        for items in got["lists"]:
            new, old = pick_new([i for i in items if not i["live"]], known)
            fresh += new
            for i in old:
                _add(ch, i, "seen")
        for n, i in enumerate(fresh):
            if any(covered) and ch["platform"] != "youtube":      # the recording of the stream being watched
                _add(ch, i, "seen")
            elif i["duration_s"] and i["duration_s"] < MIN_S and not on:
                _add(ch, i, "skipped", note="short")
            else:
                _add(ch, i, "waiting" if n < MAX_NEW else "skipped", note=None if n < MAX_NEW else "backlog")
        db.update("channels", cid, checked_at=db.now(), error=None, fails=0, is_live=int(bool(on)),
                  name=got["name"] or ch["name"], avatar=got["avatar"] or ch["avatar"])
        advance(ch)


# ------------------------------------------------------------------ adding, showing, removing

def add(url: str, options: dict, follow_live: bool, latest: bool) -> dict:
    platform, url, handle = parse(url)
    if platform == "video":
        try:
            found = look(url)["channel_url"]
        except Exception as e:
            raise ChannelError(_reason(e)) from e
        if not found:
            raise ChannelError("The channel of this video was not found. Paste the link of the channel.")
        platform, url, handle = parse(found)
    got = listing(platform, url, handle)
    handle = got.get("key") or handle             # YouTube: the same channel has several links, but one id
    same = next((c for c in db.query("SELECT * FROM channels WHERE platform=?", [platform])
                 if c["url"].lower() == url.lower() or c["handle"].lower() == handle.lower()), None)
    if same:
        raise ChannelError(f"You already follow {same['name']}.")
    ch = {"id": db.new_id("chn"), "url": url, "platform": platform, "handle": handle, "name": got["name"] or handle, "avatar": got["avatar"],
          "options": options, "live": int(follow_live), "enabled": 1, "is_live": 0, "fails": 0, "rights_attested_at": db.now(), "created_at": db.now()}
    db.insert("channels", ch)
    done = [i for items in got["lists"] for i in items if not i["live"] and not i["upcoming"]]
    pick = next((i for i in done if (i["duration_s"] or MIN_S) >= MIN_S), None) if latest else None
    for i in done:
        _add(ch, i, "waiting" if i is pick else "seen")
    _wake.set()                   # the thread takes it from here (also a stream that is on right now)
    return view(db.get("channels", ch["id"]))


def view(ch: dict) -> dict:
    rows = db.query("SELECT v.*, j.status AS job_status, j.stage AS job_stage, j.options AS options, j.error AS job_error, "
                    "(SELECT COUNT(*) FROM clips c WHERE c.job_id=v.job_id AND c.status='active') AS clips "
                    "FROM channel_videos v LEFT JOIN jobs j ON j.id=v.job_id WHERE v.channel_id=? AND v.state!='seen' "
                    "ORDER BY v.found_at DESC LIMIT 12", [ch["id"]])
    for r in rows:
        r["is_live"] = bool((r.pop("options") or {}).get("live")) and r["job_status"] in ("queued", "running")
        if r["state"] == "project" and not r["job_status"]:
            r.update(state="removed", job_id=None)
    total = db.query("SELECT COUNT(DISTINCT v.job_id) AS projects, COUNT(c.id) AS clips FROM channel_videos v JOIN jobs j ON j.id=v.job_id "
                     "LEFT JOIN clips c ON c.job_id=v.job_id AND c.status='active' WHERE v.channel_id=?", [ch["id"]])[0]
    latest = None if rows else next(iter(db.query("SELECT id, title FROM channel_videos WHERE channel_id=? ORDER BY rowid LIMIT 1", [ch["id"]])), None)
    return {**ch, "enabled": bool(ch["enabled"]), "live": bool(ch["live"]), "is_live": bool(ch["is_live"]), "videos": rows, "latest": latest, **total,
            "next_check": (ch["checked_at"] or 0) + _pause(ch) if ch["enabled"] else None}


def remove(cid: str) -> None:
    """Stop following. Projects that were made stay."""
    db.delete("channels", "id=?", [cid])
    db.delete("channel_videos", "channel_id=?", [cid])


# ------------------------------------------------------------------ the thread

def _pause(ch: dict) -> float:
    return min(3600, EVERY_S * 2 ** min(4, ch["fails"] or 0))


def poke() -> None:
    _wake.set()


def keep_awake(on: bool | None = None) -> bool:
    """While channels are followed or posts are scheduled, stop the Mac from falling asleep by itself (only if the user turned this on)."""
    global _awake
    if on is not None:
        runner.save_settings({"keep_awake": on})
    want = sys.platform == "darwin" and bool(runner.get_settings().get("keep_awake")) \
        and bool(db.query("SELECT id FROM channels WHERE enabled=1 LIMIT 1") or db.query("SELECT id FROM posts WHERE status='scheduled' LIMIT 1"))
    with _guard:
        alive = _awake is not None and _awake.poll() is None
        if want and not alive:
            _awake = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-s", "-w", str(os.getpid())])
        elif alive and not want:
            _awake.terminate()
            _awake.wait()
    return bool(runner.get_settings().get("keep_awake"))


def _loop() -> None:
    while True:
        _wake.wait(20)
        poked = _wake.is_set()
        _wake.clear()
        try:
            keep_awake()
            for ch in db.query("SELECT * FROM channels WHERE enabled=1 ORDER BY checked_at IS NOT NULL, checked_at"):
                if db.now() - (ch["checked_at"] or 0) >= _pause(ch):
                    check(ch["id"])
                    time.sleep(1)
                elif poked and db.query("SELECT id FROM channel_videos WHERE channel_id=? AND state='waiting' LIMIT 1", [ch["id"]]):
                    with _guard:
                        lock = _locks.setdefault(ch["id"], threading.Lock())
                    with lock:
                        advance(ch)
        except Exception:
            log.exception("channel check failed")
            time.sleep(30)


def start() -> None:
    threading.Thread(target=_loop, daemon=True, name="channels").start()
