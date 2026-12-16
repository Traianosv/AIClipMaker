"""Studio editor: timeline maths, document validation, render helpers."""
from pathlib import Path

import pytest

from app import studio
from app.pipeline import captions as cap
from app.pipeline import render


def W(i, start, end, text="word"):
    return {"i": i, "text": text, "start": start, "end": end}


def test_timeline_speed_and_reorder_mapping():
    tl = cap.Timeline([(10.0, 12.0), (2.0, 4.0)], [2.0, 1.0])      # later footage first, at 2x
    assert tl.duration == pytest.approx(1.0 + 2.0)
    assert tl.map(11.0) == pytest.approx(0.5)                     # 1 s into a 2x piece = 0.5 s
    assert tl.map(3.0) == pytest.approx(2.0)                      # second piece starts at output 1.0
    assert tl.map(12.5) == pytest.approx(1.0)                     # just after piece 1 in source: end of piece 1
    assert tl.custom


def test_timeline_plain_cut_matches_old_rules():
    tl = cap.Timeline([(1.0, 2.0), (3.0, 4.0)])
    assert not tl.custom
    assert tl.map(0.5) == 0.0
    assert tl.map(2.5) == pytest.approx(1.0)
    assert tl.map(3.5) == pytest.approx(1.5)
    assert tl.map(9) == pytest.approx(2.0)


def test_studio_pieces_decide_kept_words_and_chunks():
    words = [W(0, 0.0, 0.4, "one"), W(1, 0.5, 0.9, "two"), W(2, 5.0, 5.4, "three"), W(3, 5.5, 5.9, "four.")]
    edits = {"studio": {"pieces": [{"id": "b", "a": 4.9, "b": 6.0, "speed": 1}, {"id": "a", "a": 0.0, "b": 1.0, "speed": 2}]}}
    kept, tl = cap.build_timeline(words, 0, 6, edits, 10)
    assert [w["i"] for w in kept] == [2, 3, 0, 1]                 # output order follows the pieces
    chunks = cap.chunk_words(kept, edits, "clean_pro")
    assert all(len({w["i"] < 2 for w in c["words"]}) == 1 for c in chunks)   # no chunk spans two pieces
    assert tl.map(0.5) == pytest.approx(1.1 + 0.25)


def test_clean_doc_clamps_and_drops_bad_parts(tmp_path, monkeypatch):
    monkeypatch.setattr(studio, "ASSETS", tmp_path)
    doc = {"volume": 5, "pieces": [{"a": -3, "b": 4, "speed": 9}, {"a": 2, "b": 2.01}],
           "layers": [{"kind": "text", "text": "Hi", "start": 0, "end": 2, "color": "red", "font": "Nope", "size": 9999},
                      {"kind": "text", "text": "   ", "start": 0, "end": 2},
                      {"kind": "image", "asset": "ast_missing00", "start": 0, "end": 1}],
           "audio": [{"asset": "ast_missing00"}]}
    out = studio.clean_doc(doc, 1.0, 20.0, ["Arial"])
    assert out["volume"] == 2
    assert out["pieces"] == [{"id": out["pieces"][0]["id"], "a": 1.0, "b": 4.0, "speed": 4.0}]
    (t,) = out["layers"]
    assert t["color"] == "#FFFFFF" and t["font"] == "Arial" and t["size"] == 400
    assert out["audio"] == []
    assert studio.clean_doc({"pieces": None, "layers": [], "audio": []}, 0, 10, []) is None
    with pytest.raises(ValueError):
        studio.clean_doc({"pieces": [{"a": 3, "b": 3}]}, 0, 10, [])


def test_atempo_chains_keep_each_stage_in_range():
    assert render.atempo(1) == ""
    assert render.atempo(4) == ",atempo=2.0000,atempo=2.0000"
    assert render.atempo(0.25) == ",atempo=0.5000,atempo=0.5000"
    assert render.atempo(1.5) == ",atempo=1.5000"


def test_output_keys_follow_reordered_pieces():
    tl = cap.Timeline([(10.0, 12.0), (0.0, 2.0)])
    keys = [(0.0, 0.2), (2.0, 0.2), (10.0, 0.8), (12.0, 0.8)]
    out = render.output_keys(keys, tl)
    assert out[0] == (0.0, 0.8)
    assert [x for t, x in out if t > 2.0005] == [0.2, 0.2]       # after the joint the crop jumps to the other face
    assert all(b[0] > a[0] for a, b in zip(out, out[1:]))


def test_text_layer_ass_matches_preview_rules():
    ly = {"kind": "text", "text": "Hello\nworld", "font": "Arial", "size": 90, "color": "#FF0000", "bold": True, "italic": False,
          "align": "left", "outline": 4, "outline_color": "#000000", "shadow": True, "bg": None, "bg_opacity": 0.8,
          "x": 0.25, "y": 0.5, "rotation": 15, "opacity": 1.0, "start": 1.0, "end": 3.5}
    ass = render._ass_text_layers([ly, {**ly, "bg": "#FFFFFF", "align": "center", "rotation": 0}])
    assert "Style: L0,Arial,90,&H000000FF," in ass
    assert ",4,5,4,0,0,0,1" in ass                                 # outline 4, shadow 5, left anchor
    assert "Dialogue: 0,0:00:01.00,0:00:03.50,L0,,0,0,0,,{\\pos(270,960)\\frz-15.0}Hello\\Nworld" in ass
    assert ",3,16,0,5," in ass                                     # box style with padding for the boxed copy


def test_font_family_reads_name_table():
    for p in ("/System/Library/Fonts/Supplemental/Arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if Path(p).exists():
            assert studio.font_family(Path(p).read_bytes()) in ("Arial", "DejaVu Sans")
            break
    else:
        pytest.skip("no system font to read")
    assert studio.font_family(b"not a font") is None


def test_list_assets_ignores_waveform_caches(tmp_path, monkeypatch):
    monkeypatch.setattr(studio, "ASSETS", tmp_path)
    (tmp_path / "ast_0123456789.json").write_text('{"id": "ast_0123456789", "kind": "audio", "name": "a.mp3", "file": "x"}')
    (tmp_path / "ast_0123456789.peaks.json").write_text('{"per_s": 50, "peaks": []}')
    assert [a["id"] for a in studio.list_assets()] == ["ast_0123456789"]


def test_clean_frame_and_geometry():
    from app.pipeline import render
    fr = studio.clean_frame({"tpl": "split", "cam": {"x": 0.9, "y": 0.0, "w": 0.3, "h": 0.3}, "split": 5, "cam_start": 3, "cam_end": 1})
    assert fr["cam"]["x"] == 0.7                      # pushed back inside the picture
    assert fr["split"] == 0.7 and fr["cam_start"] is None
    assert studio.clean_frame("nope") is None
    geo = render.frame_geometry(fr, 1920, 1080, 1080, 1920)
    (cw, ch, cx, cy), (dx, dy, dw, dh) = geo["cam"]
    assert (dy, dw) == (0, 1080) and dh == 1344
    assert abs(cw / ch - 1080 / 1344) < 0.02 and cx >= 1344 and cx + cw <= 1920
    (gw, gh, gx, gy), (_, gdy, _, gdh) = geo["game"]
    assert gdy == 1344 and gdh == 576 and gx + gw <= 1920


def test_custom_filters_per_template():
    from app.pipeline import render
    for tpl in studio.FRAME_TEMPLATES:
        fr = studio.clean_frame({"tpl": tpl, "cam_start": 1, "cam_end": 4})
        plain = render._custom_filters(fr, 1920, 1080, 1080, 1920, timed=False)
        timed = render._custom_filters(fr, 1920, 1080, 1080, 1920, timed=True)
        assert "between(t," not in plain
        assert ("between(t,1.000,4.000)" in timed) == (tpl != "game")
