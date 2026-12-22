"""One adapter for every LLM role (PRD section 15).

- Model IDs come from models.yaml, with a fallback chain per role.
- JSON output is validated with Pydantic; on failure we retry once with the
  error message, then move to the next model.
- 429s are retried up to 3 times, honouring rate-limit headers.
- Jobs marked private are routed to a local Ollama server instead.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Type, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from .settings import env, models_config

log = logging.getLogger("llm")
T = TypeVar("T", bound=BaseModel)

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
VIDEO_ROUNDS = 4
VIDEO_WAIT_S = (30, 60, 120)   # waits between rounds when every Gemini model is busy
GEMINI_OPENAI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"


class LLMError(RuntimeError):
    pass


class Truncated(LLMError):
    """The model hit max_tokens before finishing its answer (usually by thinking for too long)."""


_status = threading.local()


def set_status(fn) -> None:
    """Per-thread callback that receives short live status lines ("trying model X", "busy, retrying in 30 s")."""
    _status.fn = fn


def _note(msg: str) -> None:
    fn = getattr(_status, "fn", None)
    if fn:
        try:
            fn(msg)
        except Exception:
            pass


def _short(model: str) -> str:
    return model.split(":", 1)[-1].split("/")[-1].replace(":free", "")


def _extract_json(text: str) -> str:
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.S)
    if fenced:
        text = fenced.group(1).strip()
    start = min([i for i in (text.find("{"), text.find("[")) if i >= 0], default=-1)
    if start < 0:
        return text
    end = max(text.rfind("}"), text.rfind("]"))
    return text[start : end + 1]


def _parse(raw: str, schema: Type[T]) -> T:
    """Validate a JSON answer. Models asked for {"items": [...]} sometimes return the bare list, or the object inside
    a one-item list; both hold everything we need, so accept them instead of paying for a second request."""
    text = _extract_json(raw)
    if text.startswith("[") and len(schema.model_fields) == 1:
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        name = next(iter(schema.model_fields))
        if isinstance(data, list):
            wrapped = len(data) == 1 and isinstance(data[0], dict) and name in data[0]
            return schema.model_validate(data[0] if wrapped else {name: data})
    return schema.model_validate_json(text)


def _redact(s: str) -> str:
    return re.sub(r"sk-[A-Za-z0-9_\-]{8,}", "sk-***", s)


def _post_with_backoff(url: str, headers: dict, payload: dict, timeout: float, attempts: int = 4) -> dict:
    last = ""
    for attempt in range(attempts):
        try:
            r = httpx.post(url, headers=headers, json=payload, timeout=timeout)
        except httpx.HTTPError as e:
            last = f"network error: {e}"
            time.sleep(2 + attempt * 3)
            continue
        if r.status_code == 429 or r.status_code >= 500:
            wait = 5.0 * (attempt + 1)
            retry_after = r.headers.get("retry-after")
            reset = r.headers.get("x-ratelimit-reset")
            try:
                if retry_after:
                    wait = float(retry_after)
                elif reset:
                    wait = max(1.0, float(reset) / 1000 - time.time())
            except ValueError:
                pass
            last = f"HTTP {r.status_code}: {r.text[:300]}"
            if attempt == attempts - 1:
                break
            log.warning("LLM %s, waiting %.0fs (attempt %d/%d)", r.status_code, min(wait, 60), attempt + 1, attempts)
            time.sleep(min(wait, 60))
            continue
        if r.status_code >= 400:
            raise LLMError(_redact(f"HTTP {r.status_code}: {r.text[:500]}"))
        data = r.json()
        if isinstance(data, dict) and data.get("error"):
            last = f"provider error: {json.dumps(data['error'])[:300]}"
            time.sleep(3 + attempt * 4)
            continue
        return data
    raise LLMError(_redact(last or "request failed"))


def _chat(provider: dict, model: str, messages: list[dict], max_tokens: int, timeout: float) -> str:
    kind = provider.get("provider", "openrouter")
    attempts = 4
    extra: dict = {}
    if kind != "ollama" and model.startswith("gemini:"):
        # Google AI Studio, OpenAI-compatible endpoint. Fast, but busy models return 503:
        # fail over to the next model in the chain quickly instead of waiting.
        key = env("GEMINI_API_KEY")
        if not key:
            raise LLMError("GEMINI_API_KEY is not set in .env")
        url = GEMINI_OPENAI_URL
        headers = {"Authorization": f"Bearer {key}"}
        model = model.split(":", 1)[1]
        attempts = 1
        timeout = min(timeout, 120)      # a full director answer takes 30-60 s; past this the model is stuck
        extra = {"response_format": {"type": "json_object"}}
        if provider.get("gemini_reasoning"):
            extra["reasoning_effort"] = provider["gemini_reasoning"]
    elif kind == "openrouter":
        key = env("OPENROUTER_API_KEY")
        if not key:
            raise LLMError("OPENROUTER_API_KEY is not set in .env")
        url = OPENROUTER_URL
        headers = {"Authorization": f"Bearer {key}", "X-Title": "AI Clip Maker"}
    elif kind == "ollama":
        url = provider.get("base_url", "http://localhost:11434/v1").rstrip("/") + "/chat/completions"
        headers = {}
    else:
        raise LLMError(f"unknown provider {kind}")
    payload = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": 0.3, **extra}
    data = _post_with_backoff(url, headers, payload, timeout, attempts=attempts)
    try:
        choice = data["choices"][0]
        content = choice["message"].get("content")
    except (KeyError, IndexError, TypeError, AttributeError):
        raise LLMError(f"unexpected response shape: {str(data)[:300]}")
    if choice.get("finish_reason") == "length":
        raise Truncated(f"answer cut off at {max_tokens} tokens")
    if not content:
        raise LLMError("empty response")
    return content


def call_json(role: str, system: str, user: str, schema: Type[T], *, private: bool = False,
              max_tokens: int = 16000, timeout: float = 600) -> tuple[T, str]:
    """Run a role and return (validated object, model id used)."""
    cfg = models_config()
    provider = cfg["private"] if private else cfg["roles"][role]
    errors: list[str] = []
    for n, model in enumerate(provider["models"]):
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        _note(_short(model) if not n else f"{_short(provider['models'][n - 1])} unavailable → {_short(model)}")
        for attempt in range(2):
            try:
                raw = _chat(provider, model, messages, max_tokens, timeout)
            except LLMError as e:
                if isinstance(e, Truncated) and model.startswith("gemini:") and provider.get("gemini_reasoning") != "low":
                    log.warning("LLM role=%s model=%s cut off, retrying with less thinking", role, model)
                    provider = {**provider, "gemini_reasoning": "low"}
                    continue
                errors.append(f"{model}: {e}")
                log.warning("LLM role=%s model=%s failed: %s", role, model, e)
                break
            try:
                obj = _parse(raw, schema)
                log.info("LLM role=%s model=%s ok (%d chars)", role, model, len(raw))
                return obj, model
            except ValidationError as e:
                msg = str(e)[:1200]
                errors.append(f"{model}: invalid JSON ({msg[:200]})")
                log.warning("LLM role=%s model=%s invalid JSON, attempt %d", role, model, attempt + 1)
                _note(f"{_short(model)}: fixing its answer")
                messages = messages[:2] + [
                    {"role": "assistant", "content": raw[:6000]},
                    {"role": "user", "content": "Your reply failed validation:\n" + msg +
                     "\nReturn the complete corrected JSON only, no prose, no code fences."},
                ]
    raise LLMError("all models failed for role '%s': %s" % (role, " | ".join(errors)[:1500]))


# ---------------------------------------------------------------- Gemini (Mode B)

class Moment(BaseModel):
    start: float
    end: float
    reason: str = ""


class Moments(BaseModel):
    duration_s: float = 0
    language: str = ""
    moments: list[Moment]


def gemini_watch_youtube(url: str, topic: str | None = None) -> Moments:
    """Analysis-only: Gemini reads a public YouTube video by URL. Nothing is downloaded."""
    key = env("GEMINI_API_KEY")
    if not key:
        raise LLMError("YouTube URL analysis needs a free Google AI Studio key: set GEMINI_API_KEY in .env")
    prompt = (
        "You are a senior short-form marketing director. Watch this video (picture and sound) and list the "
        "10-25 moments most worth clipping into 10-90 second vertical shorts. "
        + (f"Focus on moments about: {topic}. " if topic else "")
        + 'Return JSON only: {"duration_s": <video length in seconds>, "language": "en"|"el"|other ISO code, '
        '"moments": [{"start": <seconds>, "end": <seconds>, "reason": "<one line>"}]}'
    )
    models = models_config()["roles"]["video"]["models"]
    errors: list[str] = []
    busy_only = True
    # Free Gemini models are often overloaded (HTTP 503/429). Go through the whole chain, and if every
    # model was only busy, wait and go round again instead of failing the job.
    for round_ in range(VIDEO_ROUNDS):
        if round_:
            wait = VIDEO_WAIT_S[round_ - 1]
            log.warning("all Gemini models busy, retrying in %ds (round %d/%d)", wait, round_ + 1, VIDEO_ROUNDS)
            for left in range(wait, 0, -5):
                _note(f"All Gemini models busy · retrying in {left}s (try {round_ + 1}/{VIDEO_ROUNDS})")
                time.sleep(min(5, left))
        errors, busy_only = [], True
        for n, model in enumerate(models):
            _note(f"{model} is watching" if not n else f"{models[n - 1]} busy → {model}")
            api = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            payload = {
                "contents": [{"parts": [{"file_data": {"file_uri": url}}, {"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json"},
            }
            try:
                data = _post_with_backoff(api, {"x-goog-api-key": key}, payload, 600, attempts=1)
                text = data["candidates"][0]["content"]["parts"][0]["text"]
                parsed = json.loads(_extract_json(text))
                if isinstance(parsed, list):          # some models wrap the object in a list
                    parsed = parsed[0] if len(parsed) == 1 and isinstance(parsed[0], dict) else {"moments": parsed}
                return Moments.model_validate(parsed)
            except LLMError as e:
                msg = str(e)
                if not any(code in msg for code in ("HTTP 503", "HTTP 429", "HTTP 500", "network error")):
                    busy_only = False
                errors.append(f"{model}: {msg[:200]}")
            except (KeyError, IndexError, ValueError, ValidationError) as e:
                busy_only = False
                errors.append(f"{model}: unreadable answer ({str(e)[:150]})")
        if not busy_only:
            break
    if busy_only:
        raise LLMError("Google's free Gemini models are overloaded right now. Press Retry in a few minutes, "
                       "or attach the video file and use Full AI analysis instead.")
    raise LLMError("Gemini could not analyse this video. Press Retry, or attach the video file and use "
                   "Full AI analysis instead. Details: " + " | ".join(errors)[:800])
