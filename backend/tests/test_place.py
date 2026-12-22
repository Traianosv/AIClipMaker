"""Captions and headline keep off the speaker's face unless the user moved them."""
from app.pipeline import captions, download, place


def visual(cy: float, size: float, a: float = 0, b: float = 20) -> dict:
    return {"track": [{"t": a + k * 0.25, "cx": 0.5, "cy": cy, "size": size} for k in range(int((b - a) * 4))]}


def covers(y: float, height: float, box: tuple[float, float]) -> bool:
    return y - height / 2 < box[1] - 1e-6 and y + height / 2 > box[0] + 1e-6


def test_a_face_in_the_middle_gets_the_headline_above_and_captions_below():
    p = place.positions({"mode": "crop"}, visual(0.45, 0.35), 0, 20)
    box = place.faces({"mode": "crop"}, visual(0.45, 0.35), 0, 20)[0]
    assert p["hook_y"] == 0.15 and not covers(p["hook_y"], place.HOOK_H, box) and not covers(p["mid"], place.CAP_H, box)


def test_a_face_at_the_top_gets_the_headline_below_it():
    v = visual(0.17, 0.17)
    p = place.positions({"mode": "crop"}, v, 0, 20)
    assert not covers(p["hook_y"], place.HOOK_H, place.faces({"mode": "crop"}, v, 0, 20)[0])
    assert p["mid"] - p["hook_y"] > (place.HOOK_H + place.CAP_H) / 2           # and they never touch each other


def test_usual_places_without_a_face_or_a_crop():
    assert place.positions({"mode": "crop"}, {"track": []}, 0, 20) is None
    assert place.positions({"mode": "fit"}, visual(0.4, 0.3), 0, 20) is None


def test_reaction_split_puts_the_webcam_face_in_the_lower_panel():
    lay = {"mode": "react", "cam": [0.7, 0.4, 1.0, 1.0], "segs": [{"a": 0, "b": 20, "kind": "split", "content": [0, 0, 0.7, 1]}]}
    top, bottom = place.faces(lay, visual(0.68, 0.15), 0, 20)[0]
    assert 0.6 <= top < bottom <= 1.0


def test_the_users_own_position_wins_and_every_style_keeps_the_middle():
    spot = {"mid": 0.7, "hook_y": 0.15}
    assert captions.effective_style("bold_pop", {"place": spot})["y"] == 0.7
    low = captions.effective_style("clean_pro", {"place": spot})
    assert 0.7 < low["y"] < 0.76 and low["hook_y"] == 0.15
    mine = captions.effective_style("bold_pop", {"place": spot, "cap": {"y": 0.5, "hook_y": None}})
    assert mine["y"] == 0.5 and mine["hook_y"] == 0.15
    assert captions.effective_style("bold_pop", {"place": None})["y"] == captions.STYLES["bold_pop"]["y"]


def test_replay_graph_is_kept_and_only_asked_for_on_youtube(tmp_path, monkeypatch):
    import json
    import yt_dlp
    calls = []

    class Fake:
        def __init__(self, opts): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def extract_info(self, url, download):
            calls.append(download)
            return {"heatmap": [{"start_time": 0, "end_time": 5, "value": 1}]}
    monkeypatch.setattr(yt_dlp, "YoutubeDL", Fake)
    (tmp_path / "download.json").write_text(json.dumps({"path": "v.mp4"}))
    assert download.replay_graph("https://kick.com/x", tmp_path) == [] and not calls
    assert download.replay_graph("https://youtu.be/x", tmp_path, ask=False) == [] and not calls
    assert download.replay_graph("https://youtu.be/x", tmp_path) == download.replay_graph("https://youtu.be/x", tmp_path) != []
    assert calls == [False]                                    # asked once, never downloaded again
    assert json.loads((tmp_path / "download.json").read_text())["path"] == "v.mp4"
