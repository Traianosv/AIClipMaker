"""Settings page: API keys in .env, brand presets, logo overlay, batch ZIP."""
import io
import os
import stat
import zipfile

import cv2
import numpy as np
import pytest

from app import brands, keys
from app.pipeline import render


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("# Secrets\nOPENROUTER_API_KEY=old-value-1234\nOTHER=keep\n")
    monkeypatch.setattr(keys, "ENV_FILE", f)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "old-value-1234")
    return f


def test_keys_save_updates_env_keeps_other_lines_and_is_private(env_file):
    keys.save({"GEMINI_API_KEY": "AIzaTestKey0000000000abcd", "OPENROUTER_API_KEY": None})
    text = env_file.read_text()
    assert "GEMINI_API_KEY=AIzaTestKey0000000000abcd" in text
    assert "OPENROUTER_API_KEY" not in text
    assert "OTHER=keep" in text and "# Secrets" in text
    assert stat.S_IMODE(os.stat(env_file).st_mode) == 0o600
    assert os.environ["GEMINI_API_KEY"] == "AIzaTestKey0000000000abcd"
    assert "OPENROUTER_API_KEY" not in os.environ


def test_keys_status_never_returns_the_value(env_file):
    keys.save({"GEMINI_API_KEY": "AIzaTestKey0000000000abcd"})
    row = next(k for k in keys.status() if k["name"] == "GEMINI_API_KEY")
    assert row["set"] and row["hint"] == "…abcd"
    assert "AIzaTestKey" not in str(keys.status())


def test_keys_reject_unknown_names_and_multiline_values(env_file):
    with pytest.raises(ValueError):
        keys.save({"PATH": "x"})
    with pytest.raises(ValueError):
        keys.save({"GEMINI_API_KEY": "abc\nEVIL=1"})
    assert "EVIL" not in env_file.read_text()


@pytest.fixture
def brand_store(tmp_path, monkeypatch):
    monkeypatch.setattr(brands, "BRANDS_DIR", tmp_path / "brands")
    monkeypatch.setattr(brands, "BRANDS_FILE", tmp_path / "brands.json")
    return tmp_path


def _png(w=200, h=100) -> bytes:
    img = np.zeros((h, w, 4), np.uint8)
    img[..., 2] = 255
    img[..., 3] = 200
    return cv2.imencode(".png", img)[1].tobytes()


def test_brand_logo_default_and_apply(brand_store):
    b = brands.save({"name": "Mine", "caption_style": "clean_pro", "cap": {"color": "#FF0000"}, "is_default": True})
    with pytest.raises(ValueError):
        brands.set_logo(b["id"], b"not an image")
    brands.set_logo(b["id"], _png())
    b = brands.default()
    assert b["has_logo"] and b["name"] == "Mine"
    edits, style = brands.apply_edits(b, {"deleted": [], "cap": {"y": 0.3}})
    assert style == "clean_pro" and edits["cap"] == {"color": "#FF0000", "y": 0.3}     # clip keeps its caption position
    assert edits["logo"]["brand"] == b["id"] and edits["deleted"] == []
    brands.delete(b["id"])
    assert brands.default() is None and not brands.logo_path(b["id"]).exists()


def test_logo_overlay_filter(brand_store):
    b = brands.save({"name": "L"})
    assert render.logo_overlay({"brand": b["id"]}, 1080, 1920) is None       # no logo uploaded yet
    brands.set_logo(b["id"], _png())
    path, prep, ov = render.logo_overlay({"brand": b["id"], "x": 2, "scale": 0.25, "opacity": 0.5}, 1080, 1920)
    assert path.endswith("logo.png") and "scale=270:-2" in prep and "aa=0.50" in prep
    assert "1.0000*W" in ov and "shortest=1" in ov                            # x clamped into the frame


def test_export_zip_puts_each_clip_in_its_own_folder(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import db, main
    kits = []
    for n in range(2):
        k = tmp_path / f"kit{n}.zip"
        with zipfile.ZipFile(k, "w") as z:
            z.writestr("Same_title/Same_title.mp4", b"video%d" % n)
            z.writestr("Same_title/post.txt", b"post")
        kits.append(k)
    rows = {f"rnd_00000000{n}a": {"id": f"rnd_00000000{n}a", "status": "done", "kit_path": str(k)} for n, k in enumerate(kits)}
    monkeypatch.setattr(db, "get", lambda table, i: rows.get(i))
    r = TestClient(main.app).get("/v1/exports.zip", params={"renders": ",".join(rows)})
    assert r.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert "01_Same_title/Same_title.mp4" in names and "02_Same_title/Same_title.mp4" in names
