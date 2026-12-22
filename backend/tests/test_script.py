"""Videos from a script: caption words and their times, scenes, footage, and that the finished video exports whole."""
import json
import sqlite3
import subprocess

import pytest

from app import broll, db, keys, llm, script, voice
from app.pipeline import media, render, runner
from app.settings import FFMPEG

H = lambda *ws: [{"text": t, "start": a, "end": b} for t, a, b in ws]
W = lambda text, step=0.4: [{"i": i, "text": t, "start": round(i * step, 3), "end": round((i + 1) * step - 0.05, 3)} for i, t in enumerate(text.split())]


@pytest.fixture()
def empty_app(monkeypatch, tmp_path):
    """An app without projects: nothing is written to the real data folder."""
    c = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.executescript(db.SCHEMA)
    monkeypatch.setattr(db, "_conn", c)
    for name in ("SOURCES", "JOBS", "CLIPS"):
        (tmp_path / name).mkdir()
        monkeypatch.setattr(runner, name, tmp_path / name)
    monkeypatch.setattr(script, "CLIPS", tmp_path / "CLIPS")
    monkeypatch.setattr(script.brands, "default", lambda: None)


def test_script_becomes_plain_words():
    s = voice.clean_script("# Title\n\n**Coffee** is _great_.\n- [laughs] It   costs $3.50 — really ☕")
    assert "*" not in s and "#" not in s and "[laughs]" in s
    assert voice.tokens(s) == ["Title", "Coffee", "is", "great.", "It", "costs", "$3.50", "really"]
    assert voice.clean_script("snake_case stays") == "snake_case stays"


def test_words_keep_the_scripts_spelling_and_the_voices_times():
    want = voice.tokens("Το 2024 ο Γιάννης ξόδεψε πολλά.")
    heard = H(("το", 0.1, 0.2), ("δύο", 0.3, 0.5), ("χιλιάδες", 0.5, 0.9), ("ο", 1.3, 1.4), ("γιαννης", 1.4, 1.8), ("ξόδεψε", 1.8, 2.2), ("πολλά", 2.2, 2.6))
    words, hit = voice.align(want, heard, 3)
    assert [w["text"] for w in words] == want and hit == pytest.approx(5 / 6)
    assert words[1]["start"] == 0.2 and words[1]["end"] == 1.3 and words[3]["start"] == 1.4      # the number fills the gap
    assert all(a["end"] <= b["start"] + 1e-6 and a["end"] > a["start"] for a, b in zip(words, words[1:]))


def test_align_survives_a_wrong_recording():
    words, hit = voice.align(["one", "two", "three"], [], 3)
    assert hit == 0 and len(words) == 3 and all(b["start"] >= a["end"] for a, b in zip(words, words[1:]))


def test_scenes_have_no_gaps_and_lose_no_words():
    text = ("Your coffee is lying to you. It gives you no energy at all, and that is the strange part of a story that keeps going on and on "
            "without any stop at all until it does. Then you crash. Wait first. Sip.")
    words = W(text)
    dur = words[-1]["end"] + script.TAIL_S
    sc = script.split_scenes(words, dur)
    assert " ".join(s["text"] for s in sc) == text and [s["n"] for s in sc] == list(range(len(sc)))
    assert sc[0]["start"] == 0 and sum(s["frames"] for s in sc) == round(dur * script.FPS)
    assert all(a["end"] == b["start"] for a, b in zip(sc, sc[1:])) and all(1.5 <= s["end"] - s["start"] <= 8 for s in sc)
    assert len(script.split_scenes(W("Just this one line."), 2.2)) == 1


def test_the_song_repeats_and_fades():
    m = script.music_layers({"id": "ast_1", "duration_s": 10}, 25)
    assert [(s["start"], s["dur"]) for s in m] == [(0, 10), (10, 10), (20, 5)] and m[0]["fade_in"] and m[-1]["fade_out"] and not m[1]["fade_out"]


def test_bad_requests_are_explained(monkeypatch):
    monkeypatch.setattr(keys, "get", lambda n: "")
    monkeypatch.setattr(voice, "_mac_voices", lambda: ({"id": "mac:Melina", "name": "Melina", "engine": "mac", "langs": ["el"]},))
    with pytest.raises(script.ScriptError, match="sentence"):
        script.create("Too short", "mac:Melina")
    with pytest.raises(script.ScriptError, match="Pexels"):
        script.create("This is a whole sentence here.", "mac:Melina")
    monkeypatch.setattr(broll, "ready", lambda: True)
    with pytest.raises(voice.VoiceError, match="does not speak English"):
        script.create("This is a whole sentence here.", "mac:Melina")
    with pytest.raises(voice.VoiceError, match="Gemini key"):
        script.create("This is a whole sentence here.", "gemini:Kore")
    with pytest.raises(script.ScriptError, match="too long"):
        script.create("word " * 700, "mac:Melina")


def test_the_whole_way(empty_app, monkeypatch, tmp_path):
    """Stock videos of different shapes and colour tags, one scene without footage, then a swap. The export must keep its full length."""
    monkeypatch.setattr(runner._jobs_q, "put", lambda x: None)
    monkeypatch.setattr(runner._media_q, "put", lambda x: None)
    monkeypatch.setattr(broll, "ready", lambda: True)
    monkeypatch.setattr(voice, "check", lambda *a: None)
    text = "Your coffee is lying to you. It gives no energy at all today. Then in the afternoon you crash hard. Wait a little and sip."

    def narrate(s, v, lang, out, speed=1.0, note=None):
        words = W(s)
        subprocess.run([FFMPEG, "-y", "-v", "error", "-f", "lavfi", "-i", "sine=300:r=48000", "-t", str(words[-1]["end"]), "-ac", "1", str(out)], check=True)
        return {"engine": "test", "language": lang, "words": words, "duration": voice.seconds(out)}
    monkeypatch.setattr(voice, "narrate", narrate)

    def answer(role, system, user, schema, **k):
        n = len(user.split("\n\n", 1)[1].splitlines())
        return script.Plan(title="Coffee", on_screen_hook_text="Wait", hashtags=["coffee time"], general_query="nothing here",
                           scenes=[{"n": i, "queries": ["nothing here"] if i == 2 else [f"clip {i}"]} for i in range(n)]), "model"
    monkeypatch.setattr(llm, "call_json", answer)
    ids = iter(range(1, 99))
    monkeypatch.setattr(broll, "search", lambda q, s, used: None if q == "nothing here" else {"id": next(ids), "duration": 9, "user": {"name": "Ann"}, "url": "https://x"})
    looks = [("640x360", "bt709", "yuv420p"), ("360x640", "bt470bg", "yuvj420p"), ("400x400", "smpte170m", "yuv420p")]

    def download(video, part):
        size, space, pix = looks[video["id"] % 3]
        subprocess.run([FFMPEG, "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=s={size}:r=25", "-t", "4", "-pix_fmt", pix, "-colorspace", space,
                        "-timecode", "01:00:00:00", "-f", "mp4", str(part)], check=True)
    monkeypatch.setattr(broll, "download", download)

    job = script.create(text, "test:voice")
    runner._run_one("job", job["id"])
    job = db.get("jobs", job["id"])
    assert job["status"] == "done", job["error"]
    assert "scene 3" in job["message"]
    clip = db.query("SELECT * FROM clips WHERE job_id=?", [job["id"]])[0]
    assert clip["preview_status"] == "ready" and clip["meta"]["hashtags"] == ["#coffeetime"]
    source = db.get("sources", clip["source_id"])
    want = len(W(text)) * 0.4 - 0.05 + script.TAIL_S
    out = render.render_final(source, clip, runner.load_words(source["id"]), tmp_path / "out", opts={"height": 720})
    info = json.loads(subprocess.run([media.FFPROBE, "-v", "error", "-of", "json", "-show_streams", out["path"]], capture_output=True, text=True).stdout)
    assert all(abs(float(s["duration"]) - want) < 0.15 for s in info["streams"]) and len(info["streams"]) == 2

    before = script.scenes_of(job)
    after = script.swap(job, 2, "clip new!")
    assert before[2]["video"] is None and after[2]["video"]["by"] == "Ann" and after[2]["query"] == "clip new" and after[2]["v"] == 2
    assert [a["video"] for i, a in enumerate(after) if i != 2] == [b["video"] for i, b in enumerate(before) if i != 2]
    assert db.get("clips", clip["id"])["edits"]["scenes_v"] == 1 and db.get("jobs", job["id"])["message"] is None
    assert abs(media.probe(source["path"])["duration_s"] - want) < 0.1
