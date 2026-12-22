"""The narrator: turns a script into speech and finds out when each of its words is spoken.

Voices come from Google Gemini (the user's own key) or from macOS (`say`, nothing leaves the computer). Neither reports
word times, so the finished audio goes through the app's speech recognition and the script is matched to what was heard.
"""
from __future__ import annotations

import base64
import difflib
import logging
import re
import subprocess
import sys
import threading
import uuid
import wave
from functools import lru_cache
from pathlib import Path

import httpx

from . import keys
from .greek import bare
from .pipeline import asr
from .pipeline.media import MediaError, run
from .settings import DATA, FFMPEG, models_config

log = logging.getLogger("voice")
API = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
SAMPLES = DATA / "voices"
MAX_CHARS = 2600               # about 3 minutes, the longest Short
HEARD_MIN = 0.6                # less of the script than this in the recording: the voice said something else
GEMINI = [("Kore", "f"), ("Puck", "m"), ("Charon", "m"), ("Aoede", "f"), ("Fenrir", "m"), ("Leda", "f"), ("Orus", "m"), ("Zephyr", "f")]
SAMPLE_TEXT = {"en": "Hi! This is how your next video will sound.", "el": "Γεια! Κάπως έτσι θα ακούγεται το επόμενο βίντεό σου."}
_lock = threading.Lock()


class VoiceError(RuntimeError):
    pass


# ------------------------------------------------------------------ which voices there are

@lru_cache(maxsize=1)
def _mac_voices() -> tuple[dict, ...]:
    if sys.platform != "darwin":
        return ()
    try:
        text = subprocess.run(["say", "-v", "?"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ()
    out = {}
    for line in text.splitlines():
        m = re.match(r"(.+?)\s+([a-z]{2})_[A-Z]{2}\s+#", line)
        if not m or m.group(2) not in ("en", "el"):
            continue
        name = re.sub(r" \([^()]+ \([^()]+\)\)$", "", m.group(1))      # "Melina (Greek (Greece))"
        # macOS also lists dozens of joke and robot voices
        if re.match(r"(Samantha|Daniel|Melina)\b", name) or "Enhanced" in name or "Premium" in name:
            out[name] = {"id": f"mac:{name}", "name": name.split(" (")[0], "engine": "mac", "gender": None, "langs": [m.group(2)]}
    return tuple(out.values())


def voices() -> list[dict]:
    gem = [{"id": f"gemini:{n}", "name": n, "engine": "gemini", "gender": g, "langs": ["en", "el"]} for n, g in GEMINI]
    return (gem if keys.get("GEMINI_API_KEY") else []) + list(_mac_voices())


def check(voice: str, lang: str) -> None:
    v = next((v for v in voices() if v["id"] == voice), None)
    if v is None:
        raise VoiceError("Add a free Google Gemini key in Settings to use this voice." if voice.startswith("gemini:") else "This voice is not on this computer.")
    if lang not in v["langs"]:
        raise VoiceError(f"{v['name']} does not speak {'Greek' if lang == 'el' else 'English'}. Pick another voice.")


# ------------------------------------------------------------------ the script as words

_CUE = re.compile(r"\[[^\]\n]{0,60}\]")      # [laughs], [pause]: directions for the voice, never captions


def clean_script(text: str) -> str:
    """Plain text: no markdown, no control characters, tidy spaces. Voice directions in [brackets] stay."""
    text = re.sub(r"[\x00-\x09\x0b-\x1f]", " ", (text or "").replace("\r\n", "\n"))
    text = re.sub(r"^\s*(#+|[-*•])\s+", "", text, flags=re.M)
    text = re.sub(r"\*+|`+|(?<!\w)_+|_+(?!\w)", "", text)
    return re.sub(r"\n{2,}", "\n\n", re.sub(r" {2,}", " ", text)).strip()


def tokens(script: str) -> list[str]:
    """The words shown in the captions. Loose dashes and emoji are not words."""
    return [t for t in _CUE.sub(" ", script).split() if any(c.isalnum() for c in t)]


def align(script: list[str], heard: list[dict], duration: float) -> tuple[list[dict], float]:
    """Give every script word a time. Words the recogniser wrote the same way are anchors; the others (numbers, names,
    small mistakes) share the time between two anchors by their length. Returns (words, share of anchors)."""
    a, b = [bare(t) for t in script], [bare(w["text"]) for w in heard]
    spans: list[tuple[float, float] | None] = [None] * len(script)
    for m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
        for k in range(m.size):
            w = heard[m.b + k]
            spans[m.a + k] = (w["start"], w["end"])
    hits = sum(s is not None for s in spans)
    first = heard[0]["start"] if heard else 0.0
    last = heard[-1]["end"] if heard else duration
    k = 0
    while k < len(spans):
        if spans[k] is not None:
            k += 1
            continue
        j = k
        while j < len(spans) and spans[j] is None:
            j += 1
        lo = spans[k - 1][1] if k else first
        hi = max(lo, spans[j][0] if j < len(spans) else last)
        size = [len(t) + 1 for t in script[k:j]]
        t = lo
        for n, s in enumerate(size):
            step = (hi - lo) * s / sum(size)
            spans[k + n] = (t, t + step)
            t += step
        k = j
    out, t = [], 0.0
    for i, (text, (s, e)) in enumerate(zip(script, spans)):
        s = max(s, t)
        t = max(e, s + 0.04)
        out.append({"i": i, "text": text, "start": round(s, 3), "end": round(t, 3), "confidence": 1.0})
    return out, hits / max(1, len(script))


# ------------------------------------------------------------------ speaking

def _gemini(text: str, name: str, out: Path, model: str) -> None:
    body = {"contents": [{"parts": [{"text": text}]}],
            "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": name}}}}}
    try:
        r = httpx.post(API.format(model), headers={"x-goog-api-key": keys.get("GEMINI_API_KEY")}, json=body, timeout=240)
    except httpx.HTTPError as e:
        raise VoiceError("Google Gemini could not be reached. Check your connection.") from e
    if r.status_code == 429:
        raise VoiceError("Gemini's free limit for voices is used up for now. Try again later, or pick a voice of this computer.")
    if r.status_code in (401, 403):
        raise VoiceError("Gemini refused the key. Check it in Settings.")
    if r.status_code >= 400:
        raise VoiceError(f"Gemini could not make the voice ({r.status_code}). Try again in a minute.")
    try:
        data = next(p["inlineData"] for p in r.json()["candidates"][0]["content"]["parts"] if p.get("inlineData"))
        raw = base64.b64decode(data["data"])
    except (KeyError, IndexError, TypeError, ValueError, StopIteration) as e:
        raise VoiceError("Gemini answered without a voice. It may have refused this text.") from e
    if raw[:4] == b"RIFF":
        out.write_bytes(raw)
        return
    rate = re.search(r"rate=(\d+)", data.get("mimeType", ""))      # older models send bare samples
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(rate.group(1)) if rate else 24000)
        w.writeframes(raw)


def _mac(text: str, name: str, out: Path) -> None:
    txt = out.with_suffix(".txt")
    txt.write_text(_CUE.sub(" ", text), encoding="utf-8")
    try:
        subprocess.run(["say", "-v", name, "-f", str(txt), "-o", str(out), "--file-format=WAVE", "--data-format=LEI16@22050"],
                       check=True, capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as e:
        raise VoiceError("This computer's voice did not work. Try another one.") from e
    finally:
        txt.unlink(missing_ok=True)


def _speak(text: str, voice: str, out: Path, speed: float, model: str | None) -> None:
    """One recording as 48 kHz mono WAV, without the silence around it."""
    engine, _, name = voice.partition(":")
    raw = out.with_name(f"{uuid.uuid4().hex[:8]}.raw.wav")
    try:
        _gemini(text, name, raw, model) if engine == "gemini" else _mac(text, name, raw)
        trim = "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.05"
        run([FFMPEG, "-y", "-v", "error", "-i", str(raw), "-af", f"{trim},areverse,{trim},areverse,atempo={speed}",
             "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", str(out)])
    except MediaError as e:
        raise VoiceError("The recording could not be read. Try again.") from e
    finally:
        raw.unlink(missing_ok=True)


def seconds(wav: Path) -> float:
    with wave.open(str(wav), "rb") as w:
        return w.getnframes() / w.getframerate()


def _models(voice: str) -> list[str | None]:
    return models_config()["tts"]["models"] if voice.startswith("gemini:") else [None]


def narrate(script: str, voice: str, lang: str, out: Path, speed: float = 1.0, note=lambda m: None) -> dict:
    """Record the script to `out` and return {"engine", "language", "words", "duration"}."""
    want = tokens(script)
    problem: VoiceError | None = None
    for model in _models(voice):
        note(model or voice.split(":", 1)[1])
        try:
            _speak(script, voice, out, speed, model)
        except VoiceError as e:
            log.warning("voice %s %s: %s", voice, model, e)
            problem = e
            continue
        small = out.with_name("heard.wav")
        run([FFMPEG, "-y", "-v", "error", "-i", str(out), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(small)])
        dur = seconds(out)
        try:
            heard = asr.transcribe(small, dur, lang, private=True, allow_silent=True)["words"]
        except asr.UnsupportedLanguage:
            heard = []
        finally:
            small.unlink(missing_ok=True)
        words, hit = align(want, heard, dur)
        log.info("voice %s %s: %.1f s, %d%% of the words matched", voice, model, dur, hit * 100)
        if hit >= HEARD_MIN or len(want) < 8:
            return {"engine": model or voice, "language": lang, "words": words, "duration": dur}
        problem = VoiceError("The voice did not read the script as written. Try again, or pick another voice.")
    raise problem or VoiceError("No voice is available.")


def sample(voice: str, lang: str) -> Path:
    """A short greeting in this voice, recorded once."""
    check(voice, lang)
    out = SAMPLES / f"{re.sub(r'[^A-Za-z0-9]+', '_', voice)}_{lang}.wav"
    with _lock:
        if out.exists():
            return out
        SAMPLES.mkdir(parents=True, exist_ok=True)
        problem = None
        for model in _models(voice):
            tmp = out.with_suffix(".tmp.wav")
            try:
                _speak(SAMPLE_TEXT[lang], voice, tmp, 1.0, model)
                tmp.replace(out)
                return out
            except VoiceError as e:
                problem = e
            finally:
                tmp.unlink(missing_ok=True)
        raise problem or VoiceError("No voice is available.")
