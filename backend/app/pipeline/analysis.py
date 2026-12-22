"""Candidate generation, pre-filter, director pass, re-cut, dedupe/rank (PRD sections 5-6)."""
from __future__ import annotations

import logging
import math
import re
from collections import Counter

from pydantic import BaseModel, Field, field_validator

from .. import llm
from ..greek import WARMUPS, bare, ends_sentence
from ..settings import HARD_MIN_S, LENGTH_PRESETS, VETO, WEIGHTS
from . import replay
from .media import energy_between

log = logging.getLogger("analysis")


# ------------------------------------------------------------------ sentences

def split_sentences(words: list[dict]) -> list[dict]:
    """Sentence-complete units: break on end punctuation, long pauses, or run-on length."""
    sents, cur = [], []
    for k, w in enumerate(words):
        cur.append(w)
        nxt = words[k + 1] if k + 1 < len(words) else None
        gap = (nxt["start"] - w["end"]) if nxt else 99
        if ends_sentence(w["text"]) or gap > 0.9 or (len(cur) >= 45 and gap > 0.25) or nxt is None:
            sents.append({"i0": cur[0]["i"], "i1": cur[-1]["i"], "start": cur[0]["start"], "end": cur[-1]["end"],
                          "text": " ".join(x["text"] for x in cur)})
            cur = []
    return sents


def _window(sents: list[dict], s: int, target: float, max_len: float) -> int | None:
    """Extend from sentence s until ~target seconds; never exceed max_len."""
    e = s
    while e + 1 < len(sents) and sents[e]["end"] - sents[s]["start"] < target * 0.85:
        if sents[e + 1]["end"] - sents[s]["start"] > max_len:
            break
        e += 1
    return e


def generate_candidates(sents: list[dict], energy: dict, preset: str, duration: float,
                        moments: list[dict] | None = None, replayed: list[dict] | None = None) -> list[dict]:
    cfg = LENGTH_PRESETS.get(preset, LENGTH_PRESETS["standard"])
    lo, hi = max(HARD_MIN_S, cfg["min"]), cfg.get("soft_max", cfg["max"])
    seen: dict[tuple[int, int], dict] = {}

    def add(s: int, e: int, origin: str) -> None:
        dur = sents[e]["end"] - sents[s]["start"]
        if dur < lo or dur > hi or (s, e) in seen:
            return
        seen[(s, e)] = {"s": s, "e": e, "start": sents[s]["start"], "end": sents[e]["end"], "origin": origin}

    # 1. Sliding sentence-complete windows with ~50% overlap, per target length.
    for target in cfg["targets"]:
        s = 0
        while s < len(sents):
            e = _window(sents, s, target, hi)
            add(s, e, "window")
            half = sents[s]["start"] + max(4.0, (sents[e]["end"] - sents[s]["start"]) / 2)
            nxt = next((k for k in range(s + 1, len(sents)) if sents[k]["start"] >= half), None)
            if nxt is None:
                break
            s = nxt

    # 2. Peak-anchored windows: a short burst (laugh, punchline) becomes a hook anchor —
    #    start on its sentence (peak as hook) or one sentence earlier (peak as payoff after setup).
    mid = cfg["targets"][len(cfg["targets"]) // 2]
    anchors = [(p, "peak") for p in energy.get("peaks", [])] + [(m["start"], "gemini") for m in (moments or [])]
    for t, origin in anchors:
        k = next((j for j, sn in enumerate(sents) if sn["start"] <= t <= sn["end"] + 0.5), None)
        if k is None:
            continue
        for s in {k, max(0, k - 1)}:
            add(s, _window(sents, s, mid, hi), origin)
    for m in moments or []:
        s = min(range(len(sents)), key=lambda j: abs(sents[j]["start"] - m["start"]))
        e = min(range(s, len(sents)), key=lambda j: abs(sents[j]["end"] - m["end"]))
        add(s, e, "gemini")

    # 3. The parts YouTube viewers replayed most: a clip from every sentence that starts in one (8 s apart).
    for p in replayed or []:
        last = -99.0
        for s, sn in enumerate(sents):
            if p["start"] - 3 <= sn["start"] < p["end"] and sn["start"] - last >= 8:
                last = sn["start"]
                add(s, _window(sents, s, mid, hi), "replay")

    cands = sorted(seen.values(), key=lambda c: (c["start"], c["end"]))
    cap = max(40, int(150 * duration / 3600))
    if len(cands) > cap:  # keep anchors, thin the sliding windows evenly
        keep = [c for c in cands if c["origin"] != "window"]
        rest = [c for c in cands if c["origin"] == "window"]
        room = max(0, cap - len(keep))
        step = len(rest) / room if room else 0
        keep += [rest[int(i * step)] for i in range(room)] if room else []
        cands = sorted(keep, key=lambda c: (c["start"], c["end"]))
    for n, c in enumerate(cands, 1):
        c["id"] = f"c_{n:03d}"
        c["text"] = " ".join(sents[k]["text"] for k in range(c["s"], c["e"] + 1))
        part = replay.hit(c["start"], c["end"], replayed or [])
        if part:
            c["replay"] = {"part": part["start"], "value": part["value"]}
    return cands


# ------------------------------------------------------------------ pre-filter

class PreItem(BaseModel):
    id: str
    hook: float = 0
    clarity: float = 0
    topic: float = 100


class PreOut(BaseModel):
    items: list[PreItem]


def _iou(a: dict, b: dict) -> float:
    inter = max(0.0, min(a["end"], b["end"]) - max(a["start"], b["start"]))
    union = max(a["end"], b["end"]) - min(a["start"], b["start"])
    return inter / union if union > 0 else 0.0


def _heuristic(c: dict, energy: dict) -> float:
    words = len(c["text"].split())
    wps = words / max(1.0, c["end"] - c["start"])
    first = c["text"].split(".")[0]
    score = 45 + 8 * energy_between(energy, c["start"], min(c["end"], c["start"] + 4)) + 6 * min(wps, 3.5)
    if "?" in first or ";" in first or re.search(r"\d", first):
        score += 8
    return max(0.0, min(100.0, score))


def prefilter(cands: list[dict], energy: dict, lang: str, topic: str | None, private: bool,
              keep: int = 25) -> tuple[list[dict], str]:
    """Cheap model scores hook + clarity only (and topic match when a topic prompt is given)."""
    model_used = "heuristic"
    scores: dict[str, float] = {}
    try:
        for b in range(0, len(cands), 150):
            batch = cands[b : b + 150]
            lines = []
            for c in batch:
                w = c["text"].split()
                head = " ".join(w[:24])
                tail = " ".join(w[-10:]) if len(w) > 34 else ""
                lines.append(f'{c["id"]} | {c["end"] - c["start"]:.0f}s | START: {head}' + (f" ... END: {tail}" if tail else ""))
            system = (
                "You screen candidate short-form video clips. The transcript language is "
                + ("Greek" if lang == "el" else "English")
                + ". For each candidate score 0-100:\n"
                "- hook: would the FIRST spoken line stop a stranger scrolling (curiosity, tension, bold claim, question, pattern interrupt)?\n"
                "- clarity: does it make sense with zero context (no 'as I said', no unresolved pronouns)?\n"
                + ("- topic: how well does it match the requested topic?\n" if topic else "")
                + 'Be strict; most candidates are mediocre. Return JSON only: {"items":[{"id":"c_001","hook":0,"clarity":0'
                + (',"topic":0' if topic else "") + "}]} with one item per candidate."
            )
            user = (f"Requested topic: {topic}\n\n" if topic else "") + "\n".join(lines)
            out, model_used = llm.call_json("prefilter", system, user, PreOut, private=private, max_tokens=16000)
            for it in out.items:
                base = 0.6 * it.hook + 0.4 * it.clarity
                scores[it.id] = (0.5 * it.topic + 0.5 * base if it.topic >= 40 else 0.2 * base) if topic else base
    except llm.LLMError as e:
        log.warning("pre-filter LLM failed, using heuristic: %s", e)
        scores, model_used = {}, "heuristic"
    for c in cands:
        c["pre"] = round(scores.get(c["id"], _heuristic(c, energy)), 1)
    order = sorted(cands, key=lambda c: -c["pre"])
    # The best cut of every most-replayed part always reaches the director; it is not told about the graph
    # there (that only inflated its scores), so the cut has to win on what is said in it.
    # (Not when the user asked for a topic and the cut is about something else.)
    best: dict[float, dict] = {}
    for c in order:
        if c.get("replay") and not (topic and c["pre"] < 40):
            best.setdefault(c["replay"]["part"], c)
    picked: list[dict] = []
    for c in [*best.values(), *order]:
        if len(picked) >= keep:
            break
        if all(_iou(c, p) < 0.6 for p in picked):
            picked.append(c)
    return sorted(picked, key=lambda c: c["start"]), model_used


# ------------------------------------------------------------------ director

class Scores(BaseModel):
    hook: float = Field(ge=0, le=100)
    clarity: float = Field(ge=0, le=100)
    payoff: float = Field(ge=0, le=100)
    emotion: float = Field(ge=0, le=100)
    pacing: float = Field(ge=0, le=100)
    value: float = Field(ge=0, le=100)
    loop: float = Field(ge=0, le=100)
    visual: float = Field(ge=0, le=100)


class PlatformFit(BaseModel):
    tiktok: float = 0.5
    reels: float = 0.5
    shorts: float = 0.5


class DirectorClip(BaseModel):
    clip_id: str
    start: float
    end: float
    scores: Scores
    confidence: float = 0.5
    hook_line: str = ""
    suggested_title: str = ""
    on_screen_hook_text: str = ""
    why: str = ""
    risks: list[str] = []
    platform_fit: PlatformFit = PlatformFit()
    hashtags: list[str] = []
    keywords: list[str] = []

    @field_validator("confidence")
    @classmethod
    def _conf(cls, v: float) -> float:
        return max(0.0, min(1.0, v))


class DirectorOut(BaseModel):
    clips: list[DirectorClip]


DIRECTOR_SYSTEM = """You are a senior short-form marketing director with 10 years running TikTok, Reels and Shorts for media brands. You decide which moments of a long video are worth posting, and you cut each one to the SHORTEST length that still delivers the hook and the payoff.

Score every candidate 0-100 on each criterion (weights in brackets):
1. hook [25] — first 0-3 s: does the first spoken line or visual create curiosity, tension, a bold claim, a question or a pattern interrupt? Would a stranger stop scrolling?
2. clarity [15] — makes sense with zero context from the long video. No "as I said before", no unresolved pronouns.
3. payoff [15] — delivers on the hook before the end: an answer, punchline, reveal, number or strong opinion.
4. emotion [10] — laughter, surprise, anger, vulnerability, conviction (use the audio energy signal).
5. pacing [10] — words per second, no dead air, one idea only.
6. value [10] — would someone send it to a friend or save it? Useful tip, relatable truth, controversial take.
7. loop [5] — ends cleanly or loops back into the start.
8. visual [10] — speaker in frame and sharp (use face_ratio and sharpness signals; sharpness under 40 is blurry).

Veto: a clip with hook < 40 or clarity < 40 is rejected regardless of total. Be honest and strict — a typical talking-head moment scores 45-65. Do not inflate.

Re-cut: you may move "start" later (skip the warm-up; put the strongest line first) and "end" earlier (stop on the punchline). start and end MUST be timestamps that appear in the candidate's sentence list (a sentence start for start, a sentence end for end), and the clip must stay inside the allowed length range. If the original cut is best, return it unchanged.

Return STRICT JSON only, no prose, no code fences:
{"clips":[{"clip_id":"c_007","start":1284.42,"end":1316.10,
"scores":{"hook":82,"clarity":75,"payoff":70,"emotion":60,"pacing":78,"value":65,"loop":50,"visual":85},
"confidence":0.62,
"hook_line":"<the clip's first spoken line, verbatim>",
"suggested_title":"<post title, max 70 chars>",
"on_screen_hook_text":"<3-7 word headline shown in the first 3 seconds>",
"why":"<one sentence in English: why this works>",
"risks":["<short English note on anything that hurts it>"],
"platform_fit":{"tiktok":0.8,"reels":0.7,"shorts":0.75},
"hashtags":["#tag1","#tag2","#tag3"],
"keywords":["<3-6 SINGLE words copied exactly from the transcript worth highlighting: numbers, emotional words. One word per item, never phrases>"]}]}
One object per candidate, every candidate included."""


def score_all(finalists: list[dict], ask) -> tuple[list[DirectorClip], str]:
    """Models sometimes stop early and score only part of a long list. Ask again for the ones left out, so no
    candidate is dropped unseen. ask(part) -> (clips, model)."""
    left = {c["id"]: c for c in finalists}
    out: list[DirectorClip] = []
    model = ""
    for attempt in range(5):         # a partial answer is quick (about 5 clips in 9 s)
        before = len(out)
        try:
            clips, m = ask(list(left.values()))
        except llm.LLMError as e:
            if not out:
                raise
            log.warning("director: %d candidates left unscored: %s", len(left), e)
            break
        model = model or m
        for c in clips:
            if left.pop(c.clip_id, None) is not None:
                out.append(c)
        if not left or len(out) == before:
            break
        log.warning("director scored %d of %d candidates (request %d)", len(out), len(finalists), attempt + 1)
    return out, model


def director(finalists: list[dict], sents: list[dict], words: list[dict], energy: dict, visuals: dict,
             lang: str, caption_lang: str, preset: str, topic: str | None, private: bool) -> tuple[list[DirectorClip], str]:
    cfg = LENGTH_PRESETS.get(preset, LENGTH_PRESETS["standard"])
    names = {"el": "Greek", "en": "English"}
    blocks: dict[str, str] = {}
    for c in finalists:
        n_words = sents[c["e"]]["i1"] - sents[c["s"]]["i0"] + 1
        dur = c["end"] - c["start"]
        gaps = [words[k + 1]["start"] - words[k]["end"] for k in range(sents[c["s"]]["i0"], sents[c["e"]]["i1"])]
        vis = visuals.get(c["id"], {})
        before = sents[c["s"] - 1]["text"][-220:] if c["s"] > 0 else "(start of video)"
        after = sents[c["e"] + 1]["text"][:220] if c["e"] + 1 < len(sents) else "(end of video)"
        lines = [f'[{sents[k]["start"]:.2f}-{sents[k]["end"]:.2f}] {sents[k]["text"]}' for k in range(c["s"], c["e"] + 1)]
        blocks[c["id"]] = (
            f'### {c["id"]}  ({c["start"]:.2f}-{c["end"]:.2f}, {dur:.1f}s)\n'
            f"context before: {before}\n" + "\n".join(lines) + f"\ncontext after: {after}\n"
            f"signals: words_per_sec={n_words / max(dur, 1):.1f}, longest_pause={max(gaps, default=0):.1f}s, "
            f"energy_first_3s_z={energy_between(energy, c['start'], c['start'] + 3)}, "
            f"energy_mean_z={energy_between(energy, c['start'], c['end'])}, "
            f"face_ratio={vis.get('face_ratio', 'n/a')}, sharpness={vis.get('sharpness', 'n/a')}"
        )
    head = (
        f"Spoken language: {names.get(lang, lang)}. Write hook_line, suggested_title, on_screen_hook_text and hashtags in "
        f"{names.get(caption_lang, caption_lang)} (correct, natural {names.get(caption_lang, caption_lang)}); keywords stay in the spoken language exactly as transcribed.\n"
        f"Allowed clip length: {max(HARD_MIN_S, cfg['min']):.0f}-{cfg['max']:.0f}s"
        + (f" (up to {cfg['soft_max']}s only when the payoff lands late and pacing >= 70)" if cfg.get("soft_max") else "") + ".\n"
        + (f"The user asked for moments about: {topic}. Penalise 'value' for off-topic clips.\n" if topic else "")
    )

    def ask(part: list[dict]) -> tuple[list[DirectorClip], str]:
        user = head + f"\n{len(part)} candidates:\n\n" + "\n\n".join(blocks[c["id"]] for c in part)
        out, model = llm.call_json("director", DIRECTOR_SYSTEM, user, DirectorOut, private=private, max_tokens=32000, timeout=900)
        return out.clips, model
    return score_all(finalists, ask)


def heuristic_director(finalists: list[dict]) -> list[DirectorClip]:
    """Used only if every model in the chain fails: rank by pre-filter score so the job still completes."""
    out = []
    for c in finalists:
        s = float(c.get("pre", 50))
        first = re.split(r"(?<=[.!?;;])\s", c["text"])[0]
        out.append(DirectorClip(
            clip_id=c["id"], start=c["start"], end=c["end"], confidence=0.2,
            scores=Scores(hook=s, clarity=s, payoff=50, emotion=50, pacing=55, value=50, loop=50, visual=60),
            hook_line=first, suggested_title=first[:70], on_screen_hook_text=" ".join(first.split()[:5]),
            why="Ranked by fallback heuristic — the AI director was unavailable.", risks=["not scored by the director model"]))
    return out


# ------------------------------------------------------------------ re-cut, veto, dedupe

def total_score(scores: dict) -> float:
    return round(sum(WEIGHTS[k] * float(scores.get(k, 0)) for k in WEIGHTS) / 100, 1)


def recut(d: DirectorClip, cand: dict, sents: list[dict], words: list[dict], preset: str) -> tuple[float, float, int, int]:
    """Snap the director's boundaries to sentence/word edges and enforce the length rules.
    Returns (start, end, first_word_index, last_word_index)."""
    cfg = LENGTH_PRESETS.get(preset, LENGTH_PRESETS["standard"])
    lo = max(HARD_MIN_S, cfg["min"])
    hi = cfg["max"]
    if cfg.get("soft_max") and d.scores.pacing >= 70:
        hi = cfg["soft_max"]
    span = range(cand["s"], cand["e"] + 1)
    s = min(span, key=lambda k: abs(sents[k]["start"] - d.start))
    e = min(span, key=lambda k: abs(sents[k]["end"] - d.end))
    if e < s or not (lo <= sents[e]["end"] - sents[s]["start"] <= hi):
        s, e = cand["s"], cand["e"]            # proposal breaks the rules: keep the original cut
        while e > s and sents[e]["end"] - sents[s]["start"] > hi:
            e -= 1
    i0, i1 = sents[s]["i0"], sents[e]["i1"]
    # Trim warm-up words ("so", "λοιπόν", "έτσι λοιπόν") from the first sentence.
    trimmed = 0
    while trimmed < 2 and sents[s]["i1"] - i0 >= 4 and bare(words[i0]["text"]) in WARMUPS \
            and words[i1]["end"] - words[i0 + 1]["start"] >= lo:
        i0 += 1
        trimmed += 1
    return words[i0]["start"], words[i1]["end"], i0, i1


def _bow(text: str) -> Counter:
    return Counter(b for b in (bare(w) for w in text.split()) if len(b) > 3)


def _cos(a: Counter, b: Counter) -> float:
    dot = sum(a[k] * b[k] for k in a if k in b)
    na, nb = math.sqrt(sum(v * v for v in a.values())), math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


def rank(results: list[dict], top_n: int, veto: dict | None = None) -> list[dict]:
    """Apply vetoes, drop near-duplicates (time overlap or text similarity > 0.85), keep top N."""
    for r in results:
        r["total"] = total_score(r["scores"])
        vetoes = [f"{k} {r['scores'][k]:.0f} < {v}" for k, v in (veto or VETO).items() if r["scores"][k] < v]
        r["status"] = "rejected" if vetoes else "ok"
        r["veto"] = vetoes
    kept: list[dict] = []
    for r in sorted([r for r in results if r["status"] == "ok"], key=lambda r: -r["total"]):
        bow = _bow(r["text"])
        dup = any(_iou(r, k) > 0.35 or (bow and _cos(bow, _bow(k["text"])) > 0.85) for k in kept)
        if dup:
            r["status"] = "duplicate"
        elif len(kept) < top_n:
            kept.append(r)
            r["rank"] = len(kept)
        else:
            r["status"] = "below_cut"
    return results


# ------------------------------------------------------------------ translation

class TransClip(BaseModel):
    clip_id: str
    phrases: list[str]


class TransOut(BaseModel):
    clips: list[TransClip]


def translate_phrases(items: dict[str, list[str]], src: str, dst: str, private: bool) -> dict[str, list[str]]:
    """Translate caption phrases EN <-> EL, one output phrase per input phrase (timing stays per phrase)."""
    names = {"el": "Greek", "en": "English"}
    system = (
        f"You translate video captions from {names[src]} to {names[dst]} for social media. Natural spoken register, "
        "concise, no added words, correct grammar and accents. Each input phrase maps to exactly one output phrase, "
        'same order, same count. Return JSON only: {"clips":[{"clip_id":"...","phrases":["..."]}]}'
    )
    user = "\n\n".join(f"clip_id: {cid}\n" + "\n".join(f"{n + 1}. {p}" for n, p in enumerate(ph)) for cid, ph in items.items())
    out, _ = llm.call_json("writer", system, user, TransOut, private=private, max_tokens=16000)
    res = {}
    for c in out.clips:
        if c.clip_id in items and len(c.phrases) == len(items[c.clip_id]):
            res[c.clip_id] = [re.sub(r"^\d+\.\s*", "", p).strip() for p in c.phrases]
    return res


# ------------------------------------------------------------------ gaming / streams

GAMING_VETO = {"hook": 40, "clarity": 25}

DIRECTOR_SYSTEM_GAMING = """You are the head of clips for big gaming streamers (GTA, shooters, RP). You pick the stream moments that go viral as TikTok / Shorts / Reels clips and cut each one tight.

Each candidate is a window around a "hype peak" found from loudness spikes, on-screen action, live-chat activity and shouted reactions. Speech can be sparse: gameplay and the streamer's reaction ARE the content. Judge from the transcript, the reaction words and the signals.

Score every candidate 0-100 (weights in brackets):
1. hook [25] — first 0-3 s: action already happening, a scream, a funny line, an obvious "something is about to go wrong". No slow warm-up.
2. clarity [15] — a stranger understands what is happening without the rest of the stream (chase, crash, fail, win, argument, funny moment).
3. payoff [15] — the clip contains the result: the crash, the escape, the kill, the fail, the punchline, the reaction.
4. emotion [10] — streamer reaction strength: laughing, screaming, rage, shock (use loud and react signals).
5. pacing [10] — constant action or talk, no dead air.
6. value [10] — would gamers share it or comment? Funny, insane, relatable, "only in GTA".
7. loop [5] — ends right after the payoff / reaction.
8. visual [10] — on-screen action (use the motion signal; low motion = menu, loading or standing still).

Veto: hook < 40 or clarity < 25 is rejected. Be strict: most stream minutes are filler and score 40-60. Do not inflate.

Re-cut: move "start" later to skip dead time (the clip must still show the build-up that makes the payoff land) and "end" earlier to stop right after the reaction. Keep the peak inside the clip and the length inside the allowed range. Times are seconds in the stream.

Return STRICT JSON only, no prose, no code fences:
{"clips":[{"clip_id":"c_007","start":1284.4,"end":1310.1,
"scores":{"hook":82,"clarity":75,"payoff":70,"emotion":60,"pacing":78,"value":65,"loop":50,"visual":85},
"confidence":0.62,
"hook_line":"<the first spoken line, verbatim, or a short description of the opening action if nobody talks>",
"suggested_title":"<post title, max 70 chars, gamer tone, no clickbait lies>",
"on_screen_hook_text":"<3-7 word headline shown in the first 3 seconds>",
"why":"<one sentence in English: why this works>",
"risks":["<short English note on anything that hurts it>"],
"platform_fit":{"tiktok":0.8,"reels":0.7,"shorts":0.75},
"hashtags":["#gta6","#gaming","#tag3"],
"keywords":["<0-5 SINGLE words copied exactly from the transcript worth highlighting>"]}]}
One object per candidate, every candidate included."""


def gaming_candidates(windows: list[dict], words: list[dict], duration: float, cap: int) -> list[dict]:
    """Windows from the hype peaks, with their transcript text, strongest first, near-duplicates dropped."""
    picked: list[dict] = []
    for c in sorted(windows, key=lambda c: -c["hype"]):
        if all(_iou(c, p) < 0.5 for p in picked):
            picked.append(dict(c))
        if len(picked) >= cap:
            break
    picked.sort(key=lambda c: c["start"])
    for n, c in enumerate(picked, 1):
        c["id"] = f"c_{n:03d}"
        c["text"] = " ".join(w["text"] for w in words if c["start"] - 0.05 <= w["start"] and w["end"] <= c["end"] + 0.05)
        c["pre"] = round(min(100.0, 40 + 12 * c["hype"]), 1)
    return picked


def _at(series: list[float] | None, t: int, k: int = 2) -> float:
    if not series:
        return 0.0
    seg = series[max(0, t - k): t + k + 1]
    return round(max(seg), 2) if seg else 0.0


def director_gaming(finalists: list[dict], words: list[dict], hype_data: dict, lang: str, caption_lang: str,
                    preset: str, topic: str | None, private: bool) -> tuple[list[DirectorClip], str]:
    cfg = LENGTH_PRESETS.get(preset, LENGTH_PRESETS["standard"])
    names = {"el": "Greek", "en": "English"}
    parts = hype_data.get("parts") or {}
    blocks: dict[str, str] = {}
    for c in finalists:
        ws = [w for w in words if c["start"] - 0.05 <= w["start"] and w["end"] <= c["end"] + 0.05]
        lines = [f'[{s["start"]:.1f}-{s["end"]:.1f}] {s["text"]}' for s in split_sentences(ws)] if ws else ["(no speech)"]
        t = int(c["peak"])
        sig = ", ".join(f"{k}={_at(parts.get(k), t)}" for k in ("loud", "motion", "chat", "react") if parts.get(k))
        blocks[c["id"]] = (f'### {c["id"]}  ({c["start"]:.1f}-{c["end"]:.1f}, {c["end"] - c["start"]:.1f}s, hype peak at {c["peak"]}s)\n'
                      + "\n".join(lines) + f"\nsignals at peak (robust z, 0 = normal, 3+ = big spike): hype={c['hype']}, {sig}, "
                      f"words_per_sec={len(ws) / max(1.0, c['end'] - c['start']):.1f}")
    head = (
        f"Spoken language: {names.get(lang, lang)}. Write hook_line, suggested_title, on_screen_hook_text and hashtags in "
        f"{names.get(caption_lang, caption_lang)}; keywords stay in the spoken language exactly as transcribed.\n"
        f"Allowed clip length: {max(HARD_MIN_S, cfg['min']):.0f}-{cfg.get('soft_max', cfg['max']):.0f}s.\n"
        + (f"The user wants moments about: {topic}. Penalise 'value' for off-topic clips.\n" if topic else "")
    )

    def ask(part: list[dict]) -> tuple[list[DirectorClip], str]:
        user = head + f"\n{len(part)} candidates:\n\n" + "\n\n".join(blocks[c["id"]] for c in part)
        out, model = llm.call_json("director", DIRECTOR_SYSTEM_GAMING, user, DirectorOut, private=private, max_tokens=32000, timeout=900)
        return out.clips, model
    return score_all(finalists, ask)


def recut_time(d: DirectorClip, cand: dict, words: list[dict], preset: str, duration: float) -> tuple[float, float]:
    """Gaming re-cut: keep the peak inside, stay within the length rules, never cut through a word."""
    cfg = LENGTH_PRESETS.get(preset, LENGTH_PRESETS["standard"])
    lo, hi = max(HARD_MIN_S, cfg["min"]), cfg.get("soft_max", cfg["max"])
    peak = float(cand.get("peak", (cand["start"] + cand["end"]) / 2))
    a = min(max(d.start, cand["start"] - 8), peak - 2)
    b = max(min(d.end, cand["end"] + 8), peak + 2)
    if not lo <= b - a <= hi:
        a, b = cand["start"], cand["end"]
    a, b = max(0.0, a), min(duration, b)
    for w in words:
        if w["start"] < a < w["end"]:
            a = w["start"]
        if w["start"] < b < w["end"]:
            b = w["end"]
    return round(a, 2), round(b, 2)
