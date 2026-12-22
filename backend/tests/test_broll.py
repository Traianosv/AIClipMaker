"""Automatic B-roll: which moments, which footage, and that the export draws it under the captions."""
import subprocess

import httpx
import pytest

from app import broll, db, keys, studio
from app.pipeline import render
from app.settings import FFMPEG

S = lambda a, b, q="city street": broll.Spot(start=a, end=b, query=q)


def test_spots_keep_the_speaker_first_and_in_between():
    out = broll.clean_spots([S(0, 4), S(6, 20), S(11, 14), S(16, 18.5), S(29, 31)], 30)
    assert out[0].start == 3.0 and all(broll.MIN_S - 1e-6 <= s.end - s.start <= broll.MAX_S for s in out)
    assert all(b.start - a.end >= broll.GAP_S - 1e-6 for a, b in zip(out, out[1:]))
    assert sum(s.end - s.start for s in out) <= 30 * broll.SHARE + 1e-6 and out[-1].end <= 29.2 and len(out) <= 3
    assert broll.clean_spots([S(5, 8, "!!")], 30) == [] and broll.clean_spots([S(0, 2)], 30) == []


def test_pick_file_prefers_the_smallest_sharp_one():
    f = lambda w, h, **k: {"file_type": "video/mp4", "width": w, "height": h, "link": f"https://x/{w}", **k}
    assert broll.pick_file({"video_files": [f(2160, 3840), f(1080, 1920), f(540, 960)]})["width"] == 1080
    assert broll.pick_file({"video_files": [f(540, 960), f(720, 1280)]})["width"] == 720
    assert broll.pick_file({"video_files": [f(1080, 1920, link="http://x")]}) is None


def test_search_skips_short_and_used_videos(monkeypatch):
    monkeypatch.setattr(keys, "get", lambda n: "k")
    v = lambda i, d: {"id": i, "duration": d, "video_files": [{"file_type": "video/mp4", "width": 1080, "height": 1920, "link": "https://x"}]}
    monkeypatch.setattr(broll.httpx, "get", lambda *a, **k: httpx.Response(200, json={"videos": [v(1, 2), v(2, 9), v(3, 9)]}))
    assert broll.search("city", 3, {2})["id"] == 3
    monkeypatch.setattr(broll.httpx, "get", lambda *a, **k: httpx.Response(401))
    with pytest.raises(broll.BrollError, match="key"):
        broll.search("city", 3, set())


def test_private_projects_send_nothing(monkeypatch):
    monkeypatch.setattr(broll, "ready", lambda: True)
    monkeypatch.setattr(db, "get", lambda t, i: {"options": {"private": True}})
    monkeypatch.setattr(broll, "choose", lambda *a: 1 / 0)
    with pytest.raises(broll.BrollError, match="private"):
        broll.suggest({"id": "c", "job_id": "j"})


def test_only_over_a_speaker():
    c = {"preview_status": "ready", "edits": {}, "layout": {"mode": "crop"}}
    assert broll.fits(c)
    for kv in ({"layout": {"mode": "react"}}, {"edits": {"content": "gaming"}}, {"edits": {"studio": {"layers": []}}}, {"preview_status": "failed"}):
        assert not broll.fits({**c, **kv})


@pytest.fixture
def green(tmp_path, monkeypatch):
    monkeypatch.setattr(studio, "ASSETS", tmp_path / "assets")
    p = tmp_path / "g.mp4"
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x00FF00:s=360x640:r=25:d=1", "-pix_fmt", "yuv420p", str(p)], check=True)
    return studio.save_asset("g.mp4", p.read_bytes())


def test_video_file_becomes_a_layer(green):
    assert green["kind"] == "video" and green["duration_s"] == pytest.approx(1, abs=0.1) and studio.thumb_path(green["id"]).exists()
    ly = broll.layer(green, 1, 3)
    assert ly["w"] == 1.0
    doc = studio.clean_doc({"layers": [{**ly, "in": 99}, {**ly, "kind": "image"}]}, 0, 10, [])
    assert len(doc["layers"]) == 1 and doc["layers"][0]["in"] <= 1 and doc["layers"][0]["auto"]
    studio.delete_asset(green["id"])
    assert list(studio.ASSETS.iterdir()) == []


def test_landscape_footage_still_fills_the_frame(green):
    ly = broll.layer({**green, "width": 1920, "height": 1080}, 1, 3)
    kept = studio.clean_doc({"layers": [ly]}, 0, 10, [])["layers"][0]
    assert kept["w"] * 1080 * 9 / 16 >= 1919.9


def test_export_shows_footage_only_in_its_time_and_loops_it(green, tmp_path):
    """Red picture, green footage from 1 to 3 s (the file is 1 s long, so it must loop)."""
    layers = studio.clean_doc({"layers": [broll.layer(green, 1, 3)]}, 0, 10, [])["layers"]
    g, inputs = ["[0:v]fps=30[a]"], []
    last, n = render.video_overlays(g, "[a]", layers, 4, 180, 320, 30, inputs, 1)
    assert n == 2
    out = tmp_path / "o.mp4"
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=180x320:r=30:d=4", *inputs, "-filter_complex", ";".join(g),
                    "-map", last, "-pix_fmt", "yuv420p", str(out)], check=True)
    def green_at(t):
        raw = subprocess.run([FFMPEG, "-v", "error", "-ss", str(t), "-i", str(out), "-frames:v", "1", "-vf", "scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                             capture_output=True, check=True).stdout
        return raw[1] > 180 and raw[0] < 90
    assert [green_at(t) for t in (0.5, 1.2, 2.5, 2.9, 3.3)] == [False, True, True, True, False]
