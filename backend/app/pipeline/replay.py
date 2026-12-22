"""YouTube's "most replayed" graph: which parts of a video its viewers went back to.

It only suggests moments. A peak can also be the place where people land after skipping an ad, so the director judges
the clips without being told, only by what is said in them. New and small videos have no graph; nothing changes for them.
"""
from __future__ import annotations

from statistics import median

SKIP_FIRST_S = 15.0         # everybody starts at the beginning, so the graph is always high there
MIN_VALUE, MIN_TIMES = 0.3, 3.0       # of the video's highest point / of its normal level
MAX_PEAKS = 6


def clean(heatmap) -> list[dict]:
    """yt-dlp's heatmap as [{start, end, value}], or [] when there is none or it looks different than expected."""
    try:
        return [{"start": round(float(x["start_time"]), 2), "end": round(float(x["end_time"]), 2), "value": round(float(x["value"]), 3)}
                for x in heatmap or [] if float(x["end_time"]) > float(x["start_time"])]
    except (KeyError, TypeError, ValueError):
        return []


def peaks(graph: list[dict] | None) -> list[dict]:
    """The parts that clearly stand out, in time order. Neighbouring high points are one part, at most two points long."""
    if not graph or len(graph) < 20:
        return []
    pts = [p for n, p in enumerate(graph) if n >= 2 and p["start"] >= SKIP_FIRST_S]
    if not pts:
        return []
    floor = max(MIN_VALUE, MIN_TIMES * median(p["value"] for p in pts))
    out: list[dict] = []
    for p in sorted(pts, key=lambda p: -p["value"]):
        if p["value"] < floor or len(out) >= MAX_PEAKS:
            break
        near = next((q for q in out if abs(p["start"] - q["end"]) < 0.5 or abs(q["start"] - p["end"]) < 0.5), None)
        if near is None:
            out.append(dict(p, n=1))
        elif near["n"] == 1:
            near.update(start=min(near["start"], p["start"]), end=max(near["end"], p["end"]), n=2)
    return [{k: p[k] for k in ("start", "end", "value")} for p in sorted(out, key=lambda p: p["start"])]


def hit(start: float, end: float, parts: list[dict]) -> dict | None:
    """The replayed part a clip shows: at least half of the part, or a clip that lies mostly inside a long one."""
    best = None
    for p in parts:
        shared = min(end, p["end"]) - max(start, p["start"])
        if shared >= 0.5 * min(p["end"] - p["start"], end - start) and (best is None or p["value"] > best["value"]):
            best = p
    return best
