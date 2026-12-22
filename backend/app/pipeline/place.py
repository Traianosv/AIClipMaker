"""Where the captions and the headline go when the user has not moved them: off the speaker's face.

Fixed positions put the headline on a forehead and the captions on a mouth whenever the face was somewhere else than expected.
The positions found here are saved as edits["place"], underneath the user's own edits["cap"], which always win.
"""
from __future__ import annotations

from . import react

HOOK_S = 3.0                    # the headline is on screen this long
HOOK_H = 0.10                   # two lines with their yellow box, as a share of the frame height
HOOK_BEST, HOOK_RANGE = 0.15, (0.15, 0.46)          # high up, but clear of the apps' own buttons
CAP_H = 0.08
CAP_BEST, CAP_RANGE = 0.62, (0.56, 0.735)          # lower down the apps draw the account name and description
PULL = 0.06                     # how much moving away from the usual place costs, against covering a face


def faces(layout: dict, visual: dict, a: float, b: float, shape: float = 16 / 9) -> list[tuple[float, float]]:
    """(top, bottom) of the face in the finished 9:16 picture, for every moment of a..b where it was found. shape = the video's width / height."""
    out = []
    for p in visual.get("track") or []:
        if not a <= p["t"] <= b:
            continue
        top, bottom = p["cy"] - 0.55 * p["size"], p["cy"] + 0.6 * p["size"]        # the detector's box ends at the chin
        if layout["mode"] == "react":
            seg = next((s for s in layout["segs"] if s["a"] <= p["t"] < s["b"]), None)
            if seg is None or seg["kind"] == "content":
                continue
            if seg["kind"] != "face":           # the webcam box fills the lower panel (or, alone, the frame), cut to its shape
                x0, y0, x1, y1 = layout["cam"]
                start, lean = (react.SPLIT, 0.35) if seg["kind"] == "split" else (0.0, 0.5)
                seen = min(y1 - y0, (x1 - x0) * shape * (1 - start) * 16 / 9)
                y0 += (y1 - y0 - seen) * lean
                y1 = y0 + seen
                top, bottom = (start + (1 - start) * min(1.0, max(0.0, (v - y0) / (y1 - y0))) for v in (top, bottom))
        out.append((max(0.0, top), min(1.0, bottom)))
    return out


def _best(boxes: list[tuple[float, float]], height: float, usual: float, lo: float, hi: float) -> float:
    """The middle of a text of this height that covers the least face, near its usual place when it does not matter."""
    def cost(y: float) -> float:
        covered = sum(max(0.0, min(bottom, y + height / 2) - max(top, y - height / 2)) for top, bottom in boxes)
        return covered / height / len(boxes) + PULL * abs(y - usual) / (hi - lo)
    grid = [lo + (hi - lo) * k / 60 for k in range(61)]
    return min(grid, key=cost)


def positions(layout: dict, visual: dict, start: float, end: float, shape: float = 16 / 9) -> dict | None:
    """{"mid", "hook_y"} for a clip (mid = the middle of the captions, so it holds for every style), or None to keep the usual places (no crop on a person, or no face found)."""
    if layout["mode"] not in ("crop", "react"):
        return None
    whole = faces(layout, visual, start, end, shape)
    if len(whole) < 4:
        return None
    first = faces(layout, visual, start, start + HOOK_S, shape)
    mid = _best(whole, CAP_H, CAP_BEST, *CAP_RANGE)
    hook = _best(first, HOOK_H, HOOK_BEST, *HOOK_RANGE) if first else HOOK_BEST
    return {"mid": round(mid, 3), "hook_y": round(hook, 3)}
