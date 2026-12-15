"""Gaming mode: hype peaks, clip windows, re-cut rules and the stream (facecam + gameplay) layout."""
import numpy as np

from app.pipeline import analysis, hype, render


def test_peaks_respect_gap_and_floor():
    h = [0.0] * 300
    h[50], h[60], h[200] = 3.0, 2.5, 2.0
    assert hype.peaks(h, 10, min_gap=40) == [(50, 3.0), (200, 2.0)]
    assert hype.peaks(h, 10, floor=2.6) == [(50, 3.0)]


def test_windows_put_build_up_before_peak_and_never_cut_words():
    words = [{"text": "no", "start": 85.5, "end": 86.4}]
    wins = hype.windows([(100, 3.0)], "punchy", 600, words)
    for w in wins:
        assert w["start"] < 100 < w["end"]
        assert (100 - w["start"]) > (w["end"] - 100)          # more build-up than aftermath
        assert not (85.5 < w["start"] < 86.4)


def test_robust_z_flags_spike():
    x = np.ones(200, dtype=np.float32)
    x[100] = 10
    z = hype._robust_z(x, 61)
    assert z[100] > 5 and abs(z[10]) < 1


def test_recut_time_keeps_peak_and_length():
    cand = {"start": 80.0, "end": 98.0, "peak": 92}
    d = analysis.DirectorClip(clip_id="c_001", start=93.0, end=95.0,
                              scores=analysis.Scores(hook=50, clarity=50, payoff=50, emotion=50, pacing=50, value=50, loop=50, visual=50))
    a, b = analysis.recut_time(d, cand, [], "punchy", 600)
    assert a < 92 < b and 10 <= b - a <= 20


def test_stream_layout_filter():
    lay = {"mode": "stream", "cam": {"x": 0.02, "y": 0.6, "w": 0.25, "h": 0.35}, "gx": 0.5, "keys": []}
    f = render._frame_filters(lay, 1920, 1080, 1080, 1920, [])
    assert "vstack" in f and "scale=1080:728" in f and "scale=1080:1192" in f
