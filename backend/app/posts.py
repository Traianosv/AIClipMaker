"""Approve, schedule and publish clips.

Nothing is posted without the user's approval of that clip. An approved clip becomes one row in `posts` per platform:

  scheduled   waits for its time (its export is made ready shortly before)
  uploading   on its way
  handed      YouTube has the video and publishes it by itself at the chosen time
  done        published (TikTok: waiting as a draft in the TikTok app)
  missed      the app was not running at that time; posting much later would be a surprise, so the user decides
  failed      with the reason in `error`
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta

from . import db, exports, social, stats
from .pipeline import runner

log = logging.getLogger("posts")

NAMES = {"youtube": "YouTube", "tiktok": "TikTok", "instagram": "Instagram"}
EVERY_S = 15
READY_S = 45 * 60          # exports start this long before the time of the post
LATE_S = 3 * 3600          # a post this late (computer off) waits for the user instead of going out
RETRY_S = (60, 300, 900)   # no connection: try again after these pauses
EARLY_MIN_S = 20 * 60      # YouTube gets a video in advance only when there is time to process it
DEFAULTS = {"days": [0, 1, 2, 3, 4, 5, 6], "times": ["12:00", "18:00"], "platforms": [], "privacy": "public", "yt_early": False}

_lock = threading.RLock()
_wake = threading.Event()


class PlanError(RuntimeError):
    pass


# ------------------------------------------------------------------ the weekly times

def settings() -> dict:
    return {**DEFAULTS, **(runner.get_settings().get("posting") or {})}


def save_settings(values: dict) -> dict:
    s = {**settings(), **{k: v for k, v in values.items() if k in DEFAULTS and v is not None}}
    s["days"] = sorted({int(d) for d in s["days"] if 0 <= int(d) <= 6})
    times = set()
    for t in s["times"]:
        try:
            times.add(datetime.strptime(str(t), "%H:%M").strftime("%H:%M"))
        except ValueError:
            raise PlanError(f"{t} is not a time. Use hours and minutes, for example 18:00.")
    s["times"] = sorted(times)
    if not s["days"] or not s["times"]:
        raise PlanError("Choose at least one day and one time.")
    s["platforms"] = [p for p in social.PLATFORMS if p in s["platforms"]]
    if s["privacy"] not in ("public", "unlisted", "private"):
        raise PlanError("Unknown visibility.")
    s["yt_early"] = bool(s["yt_early"])
    runner.save_settings({"posting": s})
    return s


def next_slots(n: int = 1, now: float | None = None) -> list[float]:
    """The next free times of the weekly plan, in this computer's time zone. One clip per time."""
    now = now or db.now()
    s = settings()
    taken = [r["due_at"] for r in db.query("SELECT due_at FROM posts WHERE due_at IS NOT NULL AND status IN ('scheduled','uploading','handed')")]
    out: list[float] = []
    day = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    for k in range(400):
        d = day + timedelta(days=k)
        if d.weekday() not in s["days"]:
            continue
        for t in s["times"]:
            h, m = map(int, t.split(":"))
            at = d.replace(hour=h, minute=m).timestamp()
            if at > now + 600 and not any(abs(at - x) < 60 for x in taken):
                out.append(at)
                if len(out) >= n:
                    return out
    return out


# ------------------------------------------------------------------ approving

def waiting(channels_only: bool, limit: int = 24) -> dict:
    """Finished clips nobody has decided about yet: newest project first, inside it the most promising ones.
    A length that does well for this user moves a clip up. The AI score itself stays as it is."""
    base = ("FROM clips c JOIN jobs j ON j.id=c.job_id JOIN sources s ON s.id=c.source_id WHERE c.status='active' AND c.preview_status='ready' "
            "AND c.review IS NULL AND NOT EXISTS (SELECT 1 FROM posts p WHERE p.clip_id=c.id)")
    ch = " AND json_extract(j.options,'$.channel') IS NOT NULL"
    count = lambda w: db.query(f"SELECT COUNT(*) AS n {base}{w}")[0]["n"]
    rows = db.query(f"SELECT c.id, c.job_id, c.start, c.end, c.meta, j.created_at, s.name AS project {base}{ch if channels_only else ''} "
                    "ORDER BY j.created_at DESC, c.rank LIMIT ?", [limit])
    lifts = stats.length_lifts()
    for r in rows:
        name = stats.length_group(r["end"] - r["start"])
        r["length"], r["lift"] = name, lifts.get(name)
        r["_score"] = ((r["meta"] or {}).get("total") or 0) * (r["lift"] or 1)
    rows.sort(key=lambda r: (-(r["created_at"] or 0), -r["_score"]))
    keep = ("id", "job_id", "project", "length", "lift")
    return {"clips": [{k: r[k] for k in keep} for r in rows], "channels": count(ch), "all": count("")}


def review(cid: str, state: str | None) -> None:
    db.update("clips", cid, review=state)


def plan(clip: dict, platforms: list[str], title: str, caption: str, privacy: str, at: float | None, now_: bool = False) -> list[dict]:
    """The user approved this clip. at=None takes the next free time of the weekly plan."""
    platforms = [p for p in social.PLATFORMS if p in platforms]
    if not platforms:
        raise PlanError("Choose where to post it.")
    if clip["status"] != "active":
        raise PlanError("This clip was discarded.")
    if privacy not in ("public", "unlisted", "private"):
        raise PlanError("Unknown visibility.")
    on = social.status()
    for p in platforms:
        if not on[p]["connected"]:
            raise PlanError(f"Connect your {NAMES[p]} account in Settings first.")
    if "youtube" in platforms and not title.strip():
        raise PlanError("YouTube needs a title.")
    with _lock:
        for p in platforms:
            if db.query("SELECT id FROM posts WHERE clip_id=? AND platform=? AND status IN ('scheduled','uploading','handed')", [clip["id"], p]):
                raise PlanError(f"This clip is already scheduled for {NAMES[p]}.")
        if now_:
            at = db.now()
        elif at is None:
            free = next_slots(1)
            if not free:
                raise PlanError("No free time was found. Add more posting times.")
            at = free[0]
        elif at < db.now() - 60:
            raise PlanError("This time has passed. Choose a later one.")
        meta = clip.get("meta") or {}
        tl = max(0.0, clip["end"] - clip["start"])
        rows = []
        for p in platforms:
            row = {"id": db.new_id("post"), "clip_id": clip["id"], "platform": p, "status": "scheduled", "progress": 0.0, "created_at": db.now(),
                   "due_at": at, "title": title.strip()[:100], "caption": caption.strip()[:4900], "privacy": privacy, "attempts": 0,
                   "meta": {"score": meta.get("total"), "scores": meta.get("scores"), "duration_s": round(tl, 1), "style": clip.get("caption_style"),
                            "project": (db.get("sources", clip["source_id"]) or {}).get("name")}}
            db.insert("posts", row)
            rows.append(row)
        review(clip["id"], "approved")
        if not settings()["platforms"]:
            save_settings({"platforms": platforms})        # the first choice becomes the usual one
    _wake.set()
    return [db.get("posts", r["id"]) for r in rows]


def change(pid: str, at: float | None = None, now_: bool = False, title: str | None = None, caption: str | None = None) -> dict:
    """Move a post, or send a missed / failed one again."""
    with _lock:
        p = db.get("posts", pid)
        if not p or p["due_at"] is None:
            raise PlanError("This post is not in the plan any more.")
        if p["status"] not in ("scheduled", "missed", "failed"):
            raise PlanError("This post has already been sent.")
        if at is not None and at < db.now() - 60:
            raise PlanError("This time has passed. Choose a later one.")
        due = db.now() if now_ else at if at is not None else p["due_at"] if p["status"] == "scheduled" else next(iter(next_slots(1)), None)
        if due is None:
            raise PlanError("No free time was found. Add more posting times.")
        if p["status"] != "scheduled" and db.query("SELECT id FROM posts WHERE clip_id=? AND platform=? AND id!=? AND status IN ('scheduled','uploading','handed')",
                                                   [p["clip_id"], p["platform"], pid]):
            raise PlanError(f"This clip is already scheduled for {NAMES[p['platform']]}.")
        kv = {k: v.strip() for k, v in (("title", title), ("caption", caption)) if v is not None}
        db.update("posts", pid, status="scheduled", due_at=due, error=None, progress=0.0, attempts=0, retry_at=None,
                  render_id=p["render_id"] if p["status"] == "scheduled" else None, **kv)
    _wake.set()
    return db.get("posts", pid)


def cancel(pid: str) -> None:
    with _lock:
        p = db.get("posts", pid)
        if not p:
            return
        if p["status"] == "handed":
            raise PlanError("YouTube already has this video and will publish it. Cancel it in YouTube Studio.")
        if p["status"] not in ("scheduled", "missed", "failed"):
            raise PlanError("This post has already been sent.")
        db.delete("posts", "id=?", [pid])
        if not db.query("SELECT id FROM posts WHERE clip_id=? LIMIT 1", [p["clip_id"]]):
            review(p["clip_id"], None)       # back to the clips that wait for a decision


def planned() -> list[dict]:
    return db.query("SELECT p.*, r.status AS render_status, r.progress AS render_progress FROM posts p LEFT JOIN renders r ON r.id=p.render_id "
                    "WHERE p.due_at IS NOT NULL AND p.status!='done' ORDER BY p.due_at, p.id")


# ------------------------------------------------------------------ publishing

def _fail(p: dict, msg: str) -> None:
    db.update("posts", p["id"], status="failed", error=msg)


def _step(p: dict, now: float, early: bool) -> None:
    """Move one scheduled post forward."""
    if now - p["due_at"] > LATE_S:
        db.update("posts", p["id"], status="missed", error=None)
        return
    clip = db.get("clips", p["clip_id"])
    if not clip or clip["status"] != "active":
        return _fail(p, "The clip was discarded.")
    hand = early and p["platform"] == "youtube" and p["privacy"] == "public" and p["due_at"] - now > EARLY_MIN_S
    if not hand and p["due_at"] - now > READY_S:
        return
    if p["retry_at"] and now < p["retry_at"]:
        return
    old = db.get("renders", p["render_id"]) if p["render_id"] else None
    if old and old["status"] == "failed" and exports.sig_of(old) == exports.signature(clip, exports.DEFAULT):
        return _fail(p, f"The export failed: {old['error'] or 'unknown reason'}")
    r = exports.ready(clip) or exports.queue(clip, reuse=True)            # follows the latest edits
    if r["id"] != p["render_id"]:
        db.update("posts", p["id"], render_id=r["id"])
    if r["status"] != "done" or not (hand or p["due_at"] <= now):
        return
    if db.claim("posts", p["id"], "scheduled", status="uploading", progress=0.0, error=None):
        social.submit(p["id"], r["path"], publish_at=p["due_at"] if hand else None)


def offline(pid: str) -> bool:
    """The upload could not even start: no connection. True when it will be tried again."""
    p = db.get("posts", pid)
    n = p["attempts"] or 0
    if p["due_at"] is None or p["progress"] or n >= len(RETRY_S):
        return False
    db.update("posts", pid, status="scheduled", attempts=n + 1, retry_at=db.now() + RETRY_S[n], error="No connection. Trying again soon.")
    return True


social.on_offline = offline


def tick(now: float | None = None) -> None:
    now = now or db.now()
    early = settings()["yt_early"]
    with _lock:
        for p in db.query("SELECT * FROM posts WHERE status='handed' AND due_at<=?", [now]):
            db.update("posts", p["id"], status="done", published_at=p["due_at"])
        for p in db.query("SELECT * FROM posts WHERE status='scheduled' ORDER BY due_at"):
            try:
                _step(p, now, early)
            except Exception as e:
                log.exception("post %s", p["id"])
                _fail(p, str(e)[:300])


def recover() -> None:
    """The app stopped in the middle of an upload: the video may or may not be online, so never send it twice."""
    for p in db.query("SELECT id FROM posts WHERE status='uploading'"):
        db.update("posts", p["id"], status="failed", error="The app stopped during the upload. Check on the platform whether the video is there before you try again.")


def _loop() -> None:
    last_stats = 0.0
    while True:
        try:
            tick()
            if db.now() - last_stats > 600:
                last_stats = db.now()
                stats.refresh()
        except Exception:
            log.exception("posting loop")
        _wake.wait(EVERY_S)
        _wake.clear()


def start() -> None:
    recover()
    threading.Thread(target=_loop, daemon=True, name="posts").start()
