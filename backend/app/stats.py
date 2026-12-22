"""How published clips did: views, likes and comments from YouTube and Instagram, and what they say about the scores.

TikTok gives no numbers for clips that were sent as drafts, so it is not measured.
"""
from __future__ import annotations

import logging
import statistics
import threading
from datetime import datetime, timedelta

import httpx

from . import db, keys, social

log = logging.getLogger("stats")

MEASURED = ("youtube", "instagram")
SETTLED_S = 48 * 3600      # views of a younger clip are still climbing: not compared with others
MIN_COMPARE = 5            # fewer clips than this prove nothing
MIN_SCORE_CHECK = 8
FIELDS = ("views", "likes", "comments", "shares")
_lock = threading.Lock()


# ------------------------------------------------------------------ reading the numbers

def _int(v) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _youtube(ids: list[str]) -> dict[str, dict | None]:
    """{video id: numbers}, None for a video that is gone."""
    token = social._access("youtube")
    out: dict[str, dict | None] = {}
    for k in range(0, len(ids), 50):
        part = ids[k:k + 50]
        body = social._check(httpx.get("https://www.googleapis.com/youtube/v3/videos", params={"part": "statistics", "id": ",".join(part), "maxResults": 50},
                                       headers={"Authorization": f"Bearer {token}"}, timeout=30), "YouTube")
        found = {i["id"]: i.get("statistics") or {} for i in body.get("items") or []}
        for vid in part:
            s = found.get(vid)
            out[vid] = None if s is None else {"views": _int(s.get("viewCount")), "likes": _int(s.get("likeCount")), "comments": _int(s.get("commentCount"))}
    return out


def _instagram(mid: str) -> dict:
    token = keys.get("INSTAGRAM_ACCESS_TOKEN")
    base = f"https://{'graph.instagram.com' if token.startswith('IG') else 'graph.facebook.com'}/{social.IG_VERSION}/{mid}"
    auth = {"Authorization": f"Bearer {token}"}
    try:
        body = social._check(httpx.get(f"{base}/insights", params={"metric": "views,likes,comments,shares"}, headers=auth, timeout=30), "Instagram")
        got = {m["name"]: _int(((m.get("values") or [{}])[0]).get("value")) for m in body.get("data") or []}
        return {k: got.get(k) for k in FIELDS}
    except social.SocialError:       # the token has no insights permission: likes and comments still work
        body = social._check(httpx.get(base, params={"fields": "like_count,comments_count"}, headers=auth, timeout=30), "Instagram")
        return {"views": None, "likes": _int(body.get("like_count")), "comments": _int(body.get("comments_count"))}


def _pause(age: float) -> float:
    return 3600 if age < 3 * 86400 else 12 * 3600


def refresh(force: bool = False) -> list[str]:
    """Read new numbers for the clips that are due for it. Returns problems worth showing."""
    problems: list[str] = []
    with _lock:
        now = db.now()
        rows = [p for p in db.query("SELECT * FROM posts WHERE status='done' AND remote_id IS NOT NULL AND platform IN ('youtube','instagram')")
                if (age := now - (p["published_at"] or p["created_at"])) < 90 * 86400 and now - (p["stats_at"] or 0) > (60 if force else _pause(age))]
        yt = [p for p in rows if p["platform"] == "youtube"]
        results: list[tuple[dict, dict | None]] = []
        if yt:
            try:
                got = _youtube([p["remote_id"] for p in yt])
                results += [(p, got[p["remote_id"]]) for p in yt]
            except (social.SocialError, httpx.HTTPError) as e:
                problems.append(f"YouTube: {e}")
        for p in rows:
            if p["platform"] == "instagram":
                try:
                    results.append((p, _instagram(p["remote_id"])))
                except (social.SocialError, httpx.HTTPError) as e:
                    problems.append(f"Instagram: {e}")
                    break
        for p, s in results:
            if s is None:            # deleted on the platform: keep the last numbers
                db.update("posts", p["id"], stats_at=now, gone=1)
                continue
            s = {k: s.get(k) for k in FIELDS}
            db.update("posts", p["id"], stats_at=now, gone=0, **s)
            db.insert("post_stats", {"post_id": p["id"], "at": now, **s})
    for m in problems:
        log.warning("numbers not read: %s", m)
    return problems


# ------------------------------------------------------------------ what they say

def spearman(xs: list[float], ys: list[float]) -> float | None:
    """Do the two lists rise together? 1 = same order, 0 = no relation, -1 = opposite order."""
    def ranks(v: list[float]) -> list[float]:
        order = sorted(range(len(v)), key=lambda i: v[i])
        out = [0.0] * len(v)
        i = 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                out[order[k]] = (i + j) / 2
            i = j + 1
        return out
    if len(xs) < 3 or len(set(xs)) < 2 or len(set(ys)) < 2:
        return None
    return round(statistics.correlation(ranks(xs), ranks(ys)), 2)


def length_group(seconds: float) -> str:
    return "short" if seconds < 20 else "medium" if seconds < 40 else "long"


def _groups(p: dict) -> dict[str, str]:
    m = p["meta"] or {}
    d, sc, h = m.get("duration_s"), m.get("score"), datetime.fromtimestamp(p["published_at"]).hour
    out = {"hour": "night" if h < 6 else "morning" if h < 12 else "afternoon" if h < 18 else "evening"}
    if d:
        out["length"] = length_group(d)
    if sc is not None:
        out["score"] = "high" if sc >= 75 else "mid" if sc >= 60 else "low"
    if m.get("style"):
        out["style"] = m["style"]
    return out


def compare(rows: list[dict]) -> dict:
    """Views of each clip against the typical clip on the same platform, grouped by what the clips have in common."""
    typical = {pl: statistics.median(v) for pl in MEASURED if (v := [p["views"] for p in rows if p["platform"] == pl])}
    rel = [(p, p["views"] / typical[p["platform"]]) for p in rows if typical.get(p["platform"])]
    out: dict = {"measured": len(rel), "needed": MIN_COMPARE, "groups": {}, "score_match": None}
    if len(rel) < MIN_COMPARE:
        return out
    buckets: dict[str, dict[str, list[float]]] = {}
    for p, r in rel:
        for kind, name in _groups(p).items():
            buckets.setdefault(kind, {}).setdefault(name, []).append(r)
    for kind, names in buckets.items():
        big = [{"name": n, "n": len(v), "lift": round(statistics.median(v), 2)} for n, v in names.items() if len(v) >= 2]
        if len(big) > 1:             # one group alone compares with nothing
            out["groups"][kind] = sorted(big, key=lambda g: -g["lift"])
    scored = [(p["meta"]["score"], r) for p, r in rel if (p["meta"] or {}).get("score") is not None]
    if len(scored) >= MIN_SCORE_CHECK:
        out["score_match"] = spearman([a for a, _ in scored], [b for _, b in scored])
    return out


def trend(days: int = 30) -> list[dict]:
    """All views together at the end of each day."""
    snaps = db.query("SELECT post_id, at, views FROM post_stats WHERE views IS NOT NULL ORDER BY at")
    if not snaps:
        return []
    end = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    out, last, i = [], {}, 0
    for k in range(days - 1, -1, -1):
        edge = (end - timedelta(days=k)).timestamp()
        while i < len(snaps) and snaps[i]["at"] < edge:
            last[snaps[i]["post_id"]] = snaps[i]["views"]
            i += 1
        if last:
            out.append({"day": datetime.fromtimestamp(edge - 1).strftime("%Y-%m-%d"), "views": sum(last.values())})
    return out


def _ripe(rows: list[dict]) -> list[dict]:
    now = db.now()
    return [p for p in rows if p["views"] is not None and p["published_at"] and now - p["published_at"] >= SETTLED_S and p["platform"] in MEASURED]


def length_lifts() -> dict[str, float]:
    """How clips of each length do for this user (1 = typical). Empty until there is enough to go by."""
    groups = compare(_ripe(db.query("SELECT * FROM posts WHERE status='done'")))["groups"]
    return {g["name"]: g["lift"] for g in groups.get("length", [])}


def summary() -> dict:
    rows = db.query("SELECT p.*, EXISTS(SELECT 1 FROM clips c WHERE c.id=p.clip_id) AS has_clip FROM posts p WHERE p.status='done' "
                    "ORDER BY COALESCE(p.published_at, p.created_at) DESC")
    return {"posts": rows, "totals": {"posts": len(rows), **{k: sum(p[k] or 0 for p in rows) for k in FIELDS}},
            "checked_at": max((p["stats_at"] or 0 for p in rows), default=0) or None, "trend": trend(), "compare": compare(_ripe(rows))}
