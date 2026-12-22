"""Clip timeline (silence/filler jump cuts), caption chunking, ASS + SRT writers (PRD sections 6, 8)."""
from __future__ import annotations

import re

from ..greek import ARTICLES, bare, ends_sentence, fix_final_sigma, greek_upper, is_filler, mask_profanity
from ..settings import SILENCE_CUT_S

W, H = 1080, 1920
# Safe zone: captions stay between 25% and 70% of frame height and off the right 15%.
SAFE_L, SAFE_R = 60, int(W * 0.15) + 8
SAFE_CX = (SAFE_L + (W - SAFE_R)) // 2
SAFE_W = W - SAFE_L - SAFE_R

STYLES = {
    "bold_pop": {"label": "Bold Pop", "font": "Arial", "bold": True, "size": 100, "upper": True, "max_words": 2,
                 "max_chars": 16, "lines": 1, "color": "#FFFFFF", "active": "#FFE600", "accent": "#3DFF7A",
                 "outline": 7, "box": False, "y": 0.60, "anchor": "middle", "animate": True, "scale": 110},
    "clean_pro": {"label": "Clean Pro", "font": "Arial", "bold": True, "size": 62, "upper": False, "max_words": 12,
                  "max_chars": 32, "lines": 2, "color": "#FFFFFF", "active": "#FFE600", "accent": "#FFE600",
                  "outline": 0, "box": True, "y": 0.69, "anchor": "bottom", "animate": True, "scale": 100},
    "podcast": {"label": "Podcast", "font": "Arial", "bold": True, "size": 66, "upper": False, "max_words": 8,
                "max_chars": 26, "lines": 2, "color": "#FFE600", "active": "#FFFFFF", "accent": "#FFFFFF",
                "outline": 6, "box": False, "y": 0.68, "anchor": "bottom", "animate": True, "scale": 100},
    "minimal": {"label": "Minimal", "font": "Arial", "bold": False, "size": 50, "upper": False, "max_words": 12,
                "max_chars": 32, "lines": 2, "color": "#FFFFFF", "active": "#FFFFFF", "accent": "#FFFFFF",
                "outline": 3, "box": False, "y": 0.69, "anchor": "bottom", "animate": False, "scale": 100},
}
# Fonts the editor offers: installed on macOS with Greek glyphs, so the browser preview and libass use the same file.
FONTS = ["Arial", "Arial Black", "Helvetica Neue", "Avenir Next", "Futura", "Impact", "DIN Condensed", "Gill Sans",
         "Trebuchet MS", "Georgia", "Rockwell", "Marker Felt"]
# Caption/hook fields the editor can override per clip (edits["cap"]). x/y are fractions of the 1080x1920 frame.
CAP_DEFAULTS = {"x": SAFE_CX / W, "cap_scale": 100, "outline_color": "#000000", "box_color": "#000000", "box_opacity": 0.7,
                "hook_x": SAFE_CX / W, "hook_y": 0.30, "hook_scale": 100, "hook_bg": "#FFE600", "hook_color": "#111111"}
_HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
_CAP_RANGES = {"x": (0.05, 0.95), "y": (0.05, 0.95), "hook_x": (0.05, 0.95), "hook_y": (0.05, 0.95), "cap_scale": (40, 250),
               "hook_scale": (40, 250), "outline": (0, 16), "box_opacity": (0.0, 1.0)}
_CAP_COLORS = ("color", "active", "accent", "outline_color", "box_color", "hook_bg", "hook_color")
_CAP_BOOLS = ("box", "upper", "bold", "animate")


def _user_fonts() -> list[str]:
    from ..studio import user_font_families      # fonts the user uploaded in the Studio
    return user_font_families()


def clean_cap(d: dict) -> dict:
    """Validate an edits["cap"] patch. None values mean "back to the style default"."""
    out: dict = {}
    for k, v in (d or {}).items():
        if v is None:
            out[k] = None
        elif k in _CAP_RANGES:
            lo, hi = _CAP_RANGES[k]
            out[k] = round(min(hi, max(lo, float(v))), 4)
        elif k in _CAP_COLORS and isinstance(v, str) and _HEX.match(v):
            out[k] = v.upper()
        elif k in _CAP_BOOLS:
            out[k] = bool(v)
        elif k == "font" and (v in FONTS or v in _user_fonts()):
            out[k] = v
    return out


def effective_style(style_id: str, edits: dict | None = None) -> dict:
    """Preset style + the positions found for this clip (place.py) + the user's own overrides (position, size, font, colours).
    Used by the API, ASS writer and chunker."""
    st = {**STYLES.get(style_id, STYLES["bold_pop"]), **CAP_DEFAULTS}
    spot = (edits or {}).get("place")
    if spot:
        st["hook_y"] = spot["hook_y"]          # y is the middle of the text in some styles and its bottom in others
        st["y"] = round(spot["mid"] + (0.625 * st["size"] * st["lines"] / H if st["anchor"] == "bottom" else 0), 4)
    st.update({k: v for k, v in ((edits or {}).get("cap") or {}).items() if v is not None})
    return st


DEFAULT_TOGGLES = {"captions": True, "hook_text": True, "silence_trim": True, "filler_trim": True, "punch_in": True,
                   "progress_bar": False, "profanity": False, "color": True}


def toggles_of(edits: dict | None) -> dict:
    return {**DEFAULT_TOGGLES, **((edits or {}).get("toggles") or {})}


# ------------------------------------------------------------------ timeline

class Timeline:
    """Source-time pieces in output order and the source->output time mapping.

    The automatic cut keeps pieces in source order at normal speed. The Studio editor may reorder pieces
    and change their speed, so a piece is (a, b) with an optional playback speed.
    """

    def __init__(self, segments: list[tuple[float, float]], speeds: list[float] | None = None):
        self.segments = segments
        self.speeds = list(speeds) if speeds else [1.0] * len(segments)
        self.offsets = []
        acc = 0.0
        for (a, b), sp in zip(segments, self.speeds):
            self.offsets.append(acc)
            acc += (b - a) / sp
        self.duration = acc

    @property
    def custom(self) -> bool:
        """True when pieces are reordered or sped up (the render then frames each piece on its own)."""
        return any(abs(sp - 1) > 1e-6 for sp in self.speeds) or any(
            b0 > a1 + 1e-6 for (_, b0), (a1, _) in zip(self.segments, self.segments[1:]))

    def map(self, t: float) -> float:
        """Output time of source time t. A time inside no piece maps to the end of the piece just before it
        (or the start of the first piece after it), which is where a cut puts it."""
        for (a, b), off, sp in zip(self.segments, self.offsets, self.speeds):
            if a <= t <= b:
                return off + (t - a) / sp
        before = [(b, off + (b - a) / sp) for (a, b), off, sp in zip(self.segments, self.offsets, self.speeds) if b <= t]
        if before:
            return max(before)[1]
        after = [(a, off) for (a, _), off in zip(self.segments, self.offsets) if a >= t]
        return min(after)[1] if after else self.duration


def studio_pieces(edits: dict | None) -> list[dict] | None:
    """The Studio main track (pieces of source in output order), or None when the automatic cut is used."""
    pieces = ((edits or {}).get("studio") or {}).get("pieces")
    return pieces or None


def build_timeline(words: list[dict], start: float, end: float, edits: dict | None, duration: float) -> tuple[list[dict], Timeline]:
    """Returns (kept words, timeline). Cuts deleted words, fillers and silences over 0.7 s."""
    edits = edits or {}
    tog = toggles_of(edits)
    deleted = set(edits.get("deleted") or [])
    pieces = studio_pieces(edits)
    if pieces:
        # Studio main track: the user's pieces decide what plays; a word belongs to the piece holding its middle.
        kept = []
        for n, p in enumerate(pieces):
            a, b = p["a"], p["b"]
            for w in words:
                mid = (w["start"] + w["end"]) / 2
                if a <= mid <= b and w["i"] not in deleted and not (tog["filler_trim"] and is_filler(w["text"])):
                    kept.append({**w, "start": max(a, w["start"]), "end": min(b, w["end"]), "_p": n})
        return kept, Timeline([(p["a"], p["b"]) for p in pieces], [p.get("speed", 1.0) for p in pieces])
    span = [w for w in words if w["start"] >= start - 0.02 and w["end"] <= end + 0.02]
    kept = [w for w in span if w["i"] not in deleted and not (tog["filler_trim"] and is_filler(w["text"]))]
    if not kept:
        return [], Timeline([(round(start, 3), round(max(end, start + 0.1), 3))])
    segs: list[list[float]] = [[max(0.0, kept[0]["start"] - 0.06), kept[0]["end"]]]
    for a, b in zip(kept, kept[1:]):
        gap = b["start"] - a["end"]
        removed_between = b["i"] - a["i"] > 1
        if removed_between or (tog["silence_trim"] and gap > SILENCE_CUT_S):
            # keep a little breathing room, more after a sentence end (punchline)
            tail = min(gap / 2, 0.35 if ends_sentence(a["text"]) else 0.14) if not removed_between else min(max(gap, 0) / 2, 0.06)
            lead = min(max(gap, 0) / 2, 0.08)
            segs[-1][1] = a["end"] + max(0.0, tail)
            segs.append([b["start"] - lead, b["end"]])
        else:
            segs[-1][1] = b["end"]
    # End of sentence + 0.3-0.6 s tail, never into the next word.
    nxt = next((w for w in words if w["i"] == kept[-1]["i"] + 1), None)
    tail_end = kept[-1]["end"] + 0.45
    if nxt is not None:
        tail_end = min(tail_end, max(kept[-1]["end"] + 0.05, nxt["start"] - 0.03))
    segs[-1][1] = min(tail_end, duration) if duration else tail_end
    if not tog["silence_trim"]:
        # Raw cut: honour the chosen start/end exactly instead of snapping to the first/last word.
        segs[0][0] = min(segs[0][0], start)
        segs[-1][1] = max(segs[-1][1], min(end, duration) if duration else end)
    return kept, Timeline([(round(a, 3), round(b, 3)) for a, b in segs if b - a > 0.01])


# ------------------------------------------------------------------ chunking

_TRAIL = re.compile(r"[,.;:·…\"«»]+$")


def display_text(word: dict, edits: dict | None, style: dict, profanity: bool) -> str:
    text = ((edits or {}).get("text") or {}).get(str(word["i"]), word["text"])
    text = fix_final_sigma(text.strip())
    if profanity:
        text = mask_profanity(text)
    if style["max_words"] <= 3:
        text = _TRAIL.sub("", text) or text
    return greek_upper(text) if style["upper"] else text


def chunk_words(kept: list[dict], edits: dict | None, style_id: str, keywords: list[str] | None = None,
                timeline: Timeline | None = None) -> list[dict]:
    """Group words into caption chunks. Never end a chunk on an article/preposition ("το | σπίτι")."""
    style = effective_style(style_id, edits)
    tog = toggles_of(edits)
    # The director sometimes returns phrases; use their significant words, capped so highlights stay rare.
    keys = {b for k in (keywords or [])[:8] if k for b in (bare(x) for x in str(k).split()) if len(b) >= 4}
    budget = style["max_chars"] * style["lines"]
    chunks: list[dict] = []
    cur: list[dict] = []

    def flush() -> None:
        nonlocal cur
        if cur:
            chunks.append({"start": cur[0]["start"], "end": cur[-1]["end"], "words": cur})
            cur = []

    for k, w in enumerate(kept):
        item = {"i": w["i"], "text": display_text(w, edits, style, tog["profanity"]), "start": w["start"], "end": w["end"],
                "key": bare(w["text"]) in keys or bool(re.search(r"\d", w["text"]))}
        length = sum(len(x["text"]) + 1 for x in cur) + len(item["text"])
        if cur and (len(cur) >= style["max_words"] or length > budget):
            # don't strand an article at the end of the previous chunk
            if len(cur) > 1 and bare(cur[-1]["text"]) in ARTICLES:
                carry = cur.pop()
                flush()
                cur = [carry]
            else:
                flush()
        cur.append(item)
        nxt = kept[k + 1] if k + 1 < len(kept) else None
        if nxt is None or ends_sentence(w["text"]) or nxt["start"] - w["end"] > 0.6 or nxt.get("_p") != w.get("_p"):
            flush()
        elif w["text"].rstrip().endswith(",") and len(cur) >= max(2, style["max_words"] // 2):
            flush()
    flush()
    for a, b in zip(chunks, chunks[1:]):
        if b["start"] >= a["end"]:          # (Studio pieces may play out of source order)
            a["end"] = min(a["end"] + 0.12, b["start"])
    if chunks:
        chunks[-1]["end"] += 0.15
    return chunks


def translated_chunks(phrases: list[dict], style_id: str, edits: dict | None = None) -> list[dict]:
    """Translated captions keep timing per phrase; words are spread evenly inside the phrase."""
    style = effective_style(style_id, edits)
    out = []
    for p in phrases:
        toks = p["text"].split()
        if not toks:
            continue
        n = max(1, min(style["max_words"], 4 if style["max_words"] > 3 else style["max_words"]))
        groups = [toks]
        if style["max_words"] <= 3:
            groups, cur = [], []
            for t in toks:
                if len(cur) >= n:
                    carry = [cur.pop()] if len(cur) > 1 and bare(cur[-1]) in ARTICLES else []
                    groups.append(cur)
                    cur = carry
                cur.append(t)
            groups.append(cur)
        if style["max_words"] > 3:  # split long phrases to the char budget
            groups, cur = [], []
            for t in toks:
                if cur and len(" ".join(cur + [t])) > style["max_chars"] * style["lines"]:
                    groups.append(cur)
                    cur = []
                cur.append(t)
            groups.append(cur)
        per = (p["end"] - p["start"]) / len(toks)
        k = 0
        for g in groups:
            ws = []
            for t in g:
                txt = fix_final_sigma(t)
                if style["max_words"] <= 3:
                    txt = _TRAIL.sub("", txt) or txt
                ws.append({"i": -1, "text": greek_upper(txt) if style["upper"] else txt,
                           "start": p["start"] + k * per, "end": p["start"] + (k + 1) * per, "key": bool(re.search(r"\d", t))})
                k += 1
            out.append({"start": ws[0]["start"], "end": ws[-1]["end"], "words": ws})
    return out


def phrase_chunks(kept: list[dict], edits: dict | None, timeline: Timeline | None = None) -> list[dict]:
    """Classic 2x32 phrases: used for SRT and as translation units."""
    return chunk_words(kept, {**(edits or {}), "cap": None}, "minimal", None, timeline)


# ------------------------------------------------------------------ writers

def _ass_color(hex_rgb: str, alpha: int = 0) -> str:
    r, g, b = hex_rgb[1:3], hex_rgb[3:5], hex_rgb[5:7]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def _ts(t: float) -> str:
    t = max(0.0, t)
    cs = int(round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _esc(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def _wrap(words: list[str], max_chars: int, lines: int) -> list[int]:
    """Indices after which to break a line (balanced two-line wrap)."""
    if lines < 2 or len(" ".join(words)) <= max_chars or len(words) < 2:
        return []
    total = len(" ".join(words))
    best, best_diff, run = 0, 1e9, 0
    for k, w in enumerate(words[:-1]):
        run += len(w) + (1 if k else 0)
        diff = abs(total - 2 * run)
        if bare(w) in ARTICLES:
            diff += 6
        if diff < best_diff:
            best, best_diff = k, diff
    return [best]


def chunk_breaks(chunk: dict, style: dict) -> list[int]:
    """Word indices after which the ASS writer starts a new line (sent to the web player so it breaks the same way)."""
    return _wrap([_esc(w["text"]) for w in chunk["words"]], style["max_chars"], style["lines"])


def fit_width(scale: float) -> float:
    """Widest a caption line may get before its font shrinks (the web player uses the same rule)."""
    return min(1000.0, SAFE_W * max(1.0, scale / 100))


def build_ass(chunks: list[dict], timeline: Timeline, style_id: str, hook_text: str | None = None,
              edits: dict | None = None) -> str:
    st = effective_style(style_id, edits)
    k = st["cap_scale"] / 100
    primary, active, accent = _ass_color(st["color"]), _ass_color(st["active"]), _ass_color(st["accent"])
    border = 3 if st["box"] else 1
    outline = round(14 * k) if st["box"] else round(st["outline"] * k, 1)
    box_alpha = int(round((1 - st["box_opacity"]) * 255))
    back = _ass_color(st["box_color"], box_alpha)
    outline_col = back if st["box"] else _ass_color(st["outline_color"])
    an = 5 if st["anchor"] == "middle" else 2
    size = round(st["size"] * k)
    cx, y = round(st["x"] * W), round(st["y"] * H)
    hk = st["hook_scale"] / 100
    hook_bg = _ass_color(st["hook_bg"])
    limit = fit_width(st["cap_scale"])
    side = int((W - limit) / 2)        # libass wraps at PlayResX minus margins: same width as the web player's box
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{st['font']},{size},{primary},{primary},{outline_col},{back},{-1 if st['bold'] else 0},0,0,0,100,100,0,0,{border},{outline},{0 if st['box'] else 2},{an},{side},{side},{H - y},1
Style: Hook,{st['font']},{round(68 * hk)},{_ass_color(st['hook_color'])},{_ass_color(st['hook_color'])},{hook_bg},{hook_bg},-1,0,0,0,100,100,0,0,3,{round(18 * hk)},0,5,{SAFE_L},{SAFE_R},0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    if hook_text and hook_text.strip():
        txt = _esc(greek_upper(hook_text.strip()))
        hx, hy = round(st["hook_x"] * W), round(st["hook_y"] * H)
        ev.append(f"Dialogue: 1,{_ts(0)},{_ts(min(3.0, timeline.duration))},Hook,,0,0,0,,{{\\an5\\pos({hx},{hy})\\fad(120,200)}}{txt}")
    for c in chunks:
        ws = c["words"]
        texts = [_esc(w["text"]) for w in ws]
        breaks = set(_wrap(texts, st["max_chars"], st["lines"]))
        lines, cur_line = [], []
        for j, txt in enumerate(texts):
            cur_line.append(txt)
            if j in breaks:
                lines.append(cur_line)
                cur_line = []
        lines.append(cur_line)
        longest = max(len(" ".join(ln)) for ln in lines)
        fs = size
        est = longest * fs * (0.66 if st["upper"] else 0.56)
        if est > limit:
            fs = max(30, int(fs * limit / est))
        base = f"{{\\an{an}\\pos({cx},{y})" + (f"\\fs{fs}" if fs != size else "") + "}"
        c_end = timeline.map(c["end"])
        slots = [(k2, timeline.map(w["start"])) for k2, w in enumerate(ws)] if st["animate"] else [(-1, timeline.map(c["start"]))]
        for n, (k2, t0) in enumerate(slots):
            t1 = slots[n + 1][1] if n + 1 < len(slots) else c_end
            if t1 - t0 < 0.02:
                continue
            parts = []
            for j, txt in enumerate(texts):
                col = accent if ws[j]["key"] else primary
                if j == k2:
                    sc = st["scale"]
                    parts.append(f"{{\\1c{active}\\fscx{sc}\\fscy{sc}}}{txt}{{\\1c{primary}\\fscx100\\fscy100}}")
                elif col != primary:
                    parts.append(f"{{\\1c{col}}}{txt}{{\\1c{primary}}}")
                else:
                    parts.append(txt)
                parts.append("\\N" if j in breaks else (" " if j < len(texts) - 1 else ""))
            ev.append(f"Dialogue: 0,{_ts(t0)},{_ts(t1)},Cap,,0,0,0,,{base}{''.join(parts)}")
    return head + "\n".join(ev) + "\n"


def _srt_ts(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def build_srt(chunks: list[dict], timeline: Timeline) -> str:
    out = []
    for n, c in enumerate(chunks, 1):
        texts = [w["text"] for w in c["words"]]
        breaks = set(_wrap(texts, 32, 2))
        body = "".join(t + ("\n" if j in breaks else " ") for j, t in enumerate(texts)).strip()
        a, b = timeline.map(c["start"]), timeline.map(c["end"])
        if b - a < 0.05:
            continue
        out.append(f"{n}\n{_srt_ts(a)} --> {_srt_ts(b)}\n{body}\n")
    return "\n".join(out)
