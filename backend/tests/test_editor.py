"""Editor overrides: caption style validation, ASS output and colour grade."""
from app.pipeline import captions as cap
from app.pipeline import render


def test_clean_cap_clamps_and_rejects():
    out = cap.clean_cap({"x": 2, "cap_scale": 10, "color": "#ff00aa", "font": "Comic Sans", "outline_color": "red",
                         "box": 1, "y": None})
    assert out == {"x": 0.95, "cap_scale": 40, "color": "#FF00AA", "box": True, "y": None}


def test_effective_style_merges_overrides_and_keeps_pop_scale():
    st = cap.effective_style("bold_pop", {"cap": {"x": 0.5, "cap_scale": 150, "font": "Impact"}})
    assert st["x"] == 0.5 and st["cap_scale"] == 150 and st["font"] == "Impact"
    assert st["scale"] == 110            # word-pop scale of the preset is untouched


def test_ass_uses_position_font_and_size():
    tl = cap.Timeline([(0.0, 2.0)])
    chunks = [{"start": 0.0, "end": 1.0, "words": [{"i": 0, "text": "γεια", "start": 0.0, "end": 1.0, "key": False}]}]
    ass = cap.build_ass(chunks, tl, "clean_pro", "Hook", {"cap": {"x": 0.5, "y": 0.4, "cap_scale": 200, "font": "Impact",
                                                                  "hook_x": 0.5, "hook_y": 0.2}})
    assert "Style: Cap,Impact,124," in ass
    assert "\\pos(540,768)" in ass and "\\pos(540,384)" in ass


def test_grade_neutral_and_mono():
    assert render.grade_filters({}, False) is None
    p = render.grade_params({"saturation": -100}, False)
    assert all(abs(p["matrix"][r][0] - 0.213) < 1e-9 for r in range(3))   # every channel = luma weights
    f = render.grade_filters({"contrast": 20, "sharpen": 50, "vignette": 30}, True)
    assert f.startswith("lutrgb=") and "unsharp=" in f and "vignette=" in f
