"""Brand presets: a logo plus caption look and colour grade, saved once and applied to any clip."""
from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path

from .settings import DATA

BRANDS_DIR = DATA / "brands"
BRANDS_FILE = DATA / "brands.json"
LOGO_MAX_BYTES = 5 * 1024**2
LOGO_DEFAULT = {"x": 0.86, "y": 0.06, "scale": 0.18, "opacity": 0.9}   # centre, as fractions of the 9:16 frame
POSITION_KEYS = {"x", "y", "hook_x", "hook_y"}
_lock = threading.Lock()


def _read() -> dict:
    if BRANDS_FILE.exists():
        return json.loads(BRANDS_FILE.read_text(encoding="utf-8"))
    return {"brands": [], "default": None}


def _write(d: dict) -> None:
    BRANDS_FILE.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


def logo_path(bid: str) -> Path:
    return BRANDS_DIR / bid / "logo.png"


def clean_logo(v: dict | None) -> dict:
    v = v or {}
    out = dict(LOGO_DEFAULT)
    for k, (lo, hi) in {"x": (0, 1), "y": (0, 1), "scale": (0.04, 0.6), "opacity": (0.1, 1)}.items():
        if isinstance(v.get(k), (int, float)):
            out[k] = round(min(hi, max(lo, float(v[k]))), 4)
    return out


def _view(b: dict) -> dict:
    p = logo_path(b["id"])
    return {**b, "has_logo": p.exists(), "logo_v": int(p.stat().st_mtime) if p.exists() else 0}


def list_all() -> dict:
    d = _read()
    return {"brands": [_view(b) for b in d["brands"]], "default": d.get("default")}


def get(bid: str | None) -> dict | None:
    if not bid:
        return None
    return next((_view(b) for b in _read()["brands"] if b["id"] == bid), None)


def default() -> dict | None:
    return get(_read().get("default"))


def save(body: dict, bid: str | None = None) -> dict:
    """Create (bid None) or update a brand. body: name, caption_style, cap, adjust, logo, is_default."""
    from .pipeline import captions, render
    with _lock:
        d = _read()
        b = next((x for x in d["brands"] if x["id"] == bid), None) if bid else None
        if bid and b is None:
            raise KeyError(bid)
        if b is None:
            b = {"id": "brand_" + uuid.uuid4().hex[:8], "name": "My brand", "caption_style": "bold_pop", "cap": {}, "adjust": {},
                 "logo": dict(LOGO_DEFAULT)}
            d["brands"].append(b)
        if isinstance(body.get("name"), str) and body["name"].strip():
            b["name"] = body["name"].strip()[:60]
        if body.get("caption_style") in captions.STYLES:
            b["caption_style"] = body["caption_style"]
        if isinstance(body.get("cap"), dict):
            b["cap"] = {k: v for k, v in captions.clean_cap(body["cap"]).items() if v is not None and k not in POSITION_KEYS}
        if isinstance(body.get("adjust"), dict):
            b["adjust"] = {k: v for k, v in render.clean_adjust(body["adjust"]).items() if v is not None}
        if isinstance(body.get("logo"), dict):
            b["logo"] = clean_logo({**b.get("logo", {}), **body["logo"]})
        if body.get("is_default") is True:
            d["default"] = b["id"]
        elif body.get("is_default") is False and d.get("default") == b["id"]:
            d["default"] = None
        _write(d)
        return _view(b)


def delete(bid: str) -> None:
    with _lock:
        d = _read()
        d["brands"] = [b for b in d["brands"] if b["id"] != bid]
        if d.get("default") == bid:
            d["default"] = None
        _write(d)
    p = logo_path(bid)
    if p.exists():
        p.unlink()
        p.parent.rmdir()


def set_logo(bid: str, data: bytes) -> None:
    """Decode the upload as an image (PNG/JPEG/WebP) and store a clean PNG with alpha; anything else is refused."""
    import cv2
    import numpy as np
    if get(bid) is None:
        raise KeyError(bid)
    if not data or len(data) > LOGO_MAX_BYTES:
        raise ValueError("The logo must be an image under 5 MB.")
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)
    if img is None or img.ndim not in (2, 3):
        raise ValueError("That file is not a PNG, JPEG or WebP image.")
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGRA)
    elif img.shape[2] == 3:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2BGRA)
    h, w = img.shape[:2]
    s = min(1.0, 1024 / max(h, w))
    if s < 1:
        img = cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
    p = logo_path(bid)
    p.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(p), img)


def remove_logo(bid: str) -> None:
    p = logo_path(bid)
    if p.exists():
        p.unlink()


def apply_edits(brand: dict, edits: dict) -> tuple[dict, str]:
    """Return (edits, caption_style) with the brand's look applied."""
    e = dict(edits)
    # caption position belongs to the clip (it depends on its layout), the rest of the look to the brand
    keep = {k: v for k, v in (edits.get("cap") or {}).items() if k in POSITION_KEYS}
    e["cap"] = {**{k: v for k, v in (brand.get("cap") or {}).items() if k not in POSITION_KEYS}, **keep}
    e["adjust"] = dict(brand.get("adjust") or {})
    e["brand"] = brand["id"]
    e["logo"] = {**clean_logo(brand.get("logo")), "brand": brand["id"]} if brand.get("has_logo") else None
    return e, brand.get("caption_style") or "bold_pop"
