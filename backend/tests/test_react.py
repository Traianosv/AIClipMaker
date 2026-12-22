"""Reaction framing: finding the webcam box, paused videos, moving the plan to the output, and the filter graph."""
import subprocess
from types import SimpleNamespace

import numpy as np

from app.pipeline import react
from app.settings import FFMPEG, FFPROBE

W, H = 960, 540


def edge_maps(box, noise=0.1):
    x0, y0, x1, y1 = box
    px, py = np.full((H, W), noise), np.full((H, W), noise)
    if x0 > 0:
        px[y0:y1, x0] = 1
    if x1 < W:
        px[y0:y1, x1] = 1
    if y0 > 0:
        py[y0, x0:x1] = 1
    if y1 < H:
        py[y1, x0:x1] = 1
    return px, py


def test_webcam_box_in_a_corner_and_floating():
    for box in ((680, 220, 960, 540), (40, 40, 340, 220)):
        x0, y0, x1, y1 = box
        got = react.box_from_cluster(*edge_maps(box), ((x0 + x1) / 2, (y0 + y1) / 2, (y1 - y0) * 0.4))
        assert got and all(abs(a - b) <= 2 for a, b in zip(got, box))


def test_a_full_camera_shot_is_not_a_webcam_box():
    px, py = np.full((H, W), 0.1), np.full((H, W), 0.1)
    px[:, 700] = 1                      # a door frame behind the speaker
    assert react.box_from_cluster(px, py, (480, 270, 170)) is None


def test_frozen_only_after_it_played():
    playing = [(t / 4, 5.0) for t in range(8)]
    paused = [(2 + t / 4, 0.1) for t in range(16)]
    assert react.frozen_spans(playing + paused, 6.0) == [(2.5, 6.0)]
    assert react.frozen_spans(paused, 6.0) == []                       # a page being read, not a paused video
    assert react.frozen_spans(playing + paused[:6], 3.5) == []         # too short


def test_content_box_stays_clear_of_the_webcam():
    assert react._clear((0, 0, 950, 540), (680, 220, 960, 540)) == (0, 0, 680, 540)
    assert react._clear((200, 0, 500, 540), (680, 220, 960, 540)) == (200, 0, 500, 540)


def test_plan_follows_cuts_and_speed():
    tl = SimpleNamespace(segments=[(10, 14), (20, 24)], offsets=[0, 4], speeds=[1, 2])
    segs = [{"a": 0, "b": 12, "kind": "face"}, {"a": 12, "b": 22, "kind": "cam"}, {"a": 22, "b": 30, "kind": "face"}]
    assert [(s["a"], s["b"], s["kind"]) for s in react.output_segments(segs, tl)] == [
        (0, 2, "face"), (2, 4, "cam"), (4, 5, "cam"), (5, 6, "face")]


def test_graph_keeps_every_frame_and_switches_on_the_cut(tmp_path):
    """Left half red, webcam corner blue: the framing must change exactly on the planned frame."""
    segs = [{"a": 0, "b": 1, "kind": "face"}, {"a": 1, "b": 2, "kind": "split", "content": [0, 0, 0.3, 1]},
            {"a": 2, "b": 3, "kind": "cam"}, {"a": 3, "b": 4, "kind": "content", "content": [0, 0, 0.3, 1]}]
    vf = react.filters(segs, [0.7, 0.4, 1, 1], "crop=202:360:219:0,scale=90:160", 640, 360, 90, 160, 30)
    src = "color=c=green:s=640x360:r=30:d=4,drawbox=x=0:y=0:w=192:h=360:c=red:t=fill,drawbox=x=448:y=144:w=192:h=216:c=blue:t=fill"
    raw = subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", src, "-filter_complex", f"[0:v]{vf}[v]", "-map", "[v]",
                          "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    f = np.frombuffer(raw, np.uint8).reshape(-1, 160, 90, 3)
    assert len(f) == 120
    name = lambda px: "rgb"[int(np.argmax(px))]
    seen = ["".join((name(x[40, 45]), name(x[140, 45]))) for x in f]
    assert seen == ["gg"] * 30 + ["rb"] * 30 + ["bb"] * 30 + ["rr"] * 30
