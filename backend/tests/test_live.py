"""Live streams: links, playlists, which stretch to analyse next, joining transcripts, picking candidates."""
import json

import pytest

from app.pipeline import live, runner


@pytest.mark.parametrize("url,ok", [
    ("https://www.youtube.com/watch?v=abcdefghijk", True), ("https://www.youtube.com/live/abcdefghijk?si=x", True),
    ("https://www.youtube.com/@NASA/live", True), ("https://www.youtube.com/@NASA", True), ("https://youtu.be/abcdefghijk", True),
    ("https://www.twitch.tv/bobross", True), ("https://kick.com/some-one", True),
    ("https://example.com/watch?v=abcdefghijk", False), ("https://www.youtube.com/@NASA/videos", False), ("nonsense", False)])
def test_live_links(url, ok):
    assert bool(live.URL_RE.match(url)) is ok


def test_playlist_skips_ads_and_keeps_numbering():
    text = """#EXTM3U
#EXT-X-MEDIA-SEQUENCE:7
#EXTINF:2.000,live
a.ts
#EXTINF:2.000,Amazon|123
ad.ts
#EXTINF:4.5,live
https://cdn.test/b.ts
"""
    pl = live.parse_playlist(text, "https://host.test/x/list.m3u8")
    assert pl["segments"] == [(7, "https://host.test/x/a.ts", 2.0), (9, "https://cdn.test/b.ts", 4.5)]
    assert not pl["ended"] and live.parse_playlist(text + "#EXT-X-ENDLIST", "https://h.test/")["ended"]


def test_encrypted_playlist_is_refused():
    with pytest.raises(live.LiveError):
        live.parse_playlist('#EXT-X-KEY:METHOD=AES-128,URI="k"', "https://h.test/")


def test_next_block():
    nb = runner.next_block
    assert nb(0, 300, True, False) is None                   # not enough new footage yet
    assert nb(0, 7200, True, False) == (0, 600)              # first clips come quickly
    assert nb(600, 7200, True, False) == (600, 2400)         # then catch up in bigger steps
    assert nb(1200, 1500, False, True) == (1200, 1500)       # Stop: finish the short rest
    assert nb(1200, 9000, False, True) is None               # Stop with hours left: really stop
    assert nb(1200, 9000, False, False) == (1200, 3000)      # the stream itself ended: analyse everything
    assert nb(1200, 1210, False, False) is None


def test_merge_words_has_no_doubles():
    w = lambda i, t, x: {"i": i, "start": t, "end": t + 0.5, "text": x}
    out = runner.merge_words([w(0, 1, "a"), w(1, 5, "b"), w(2, 9, "cut")], [w(0, 5, "b"), w(1, 9, "whole"), w(2, 12, "d")], 7)
    assert [(x["i"], x["text"]) for x in out] == [(0, "a"), (1, "b"), (2, "whole"), (3, "d")]


def test_pick_live():
    c = lambda i, s, e, pre: {"id": i, "start": s, "end": e, "pre": pre}
    cands = [c("old", 10, 40, 99), c("new", 80, 110, 60), c("same", 82, 111, 50), c("clip", 200, 230, 90), c("open", 570, 598, 95)]
    taken = [{"start": 1195, "end": 1235}]
    pick = lambda final: [x["id"] for x in runner.pick_live(cands, 1000, 1090, 600, final, taken, 10)]
    assert pick(False) == ["new"]
    assert pick(True) == ["new", "open"]


def test_interrupted_recording_is_picked_up(tmp_path):
    rec = live.Recorder("https://youtu.be/abcdefghijk", tmp_path, True)
    assert not rec.load() and rec.running
    (tmp_path / "p00000.mp4").write_bytes(b"x")
    (tmp_path / "pieces.json").write_text(json.dumps([{"file": "p00000.mp4", "start": 0, "dur": 24.0}, {"file": "gone.mp4", "start": 24, "dur": 9}]))
    assert rec.load() and rec.reason == "interrupted" and rec.duration == 24
    path, off, dur = rec.window(3, 20)
    assert (off, dur) == (0, 24) and "file p00000.mp4" in path.read_text()


def test_unclear_first_piece_does_not_fix_the_language(tmp_path, monkeypatch):
    """Music or a foreign guest in the first minutes: the next pieces must be detected again, not asked for as "other"."""
    import wave
    from app import settings
    from app.pipeline import asr
    monkeypatch.setattr(settings, "DATA", tmp_path)
    wav = tmp_path / "a.wav"
    with wave.open(str(wav), "wb") as f:
        f.setnchannels(1), f.setsampwidth(2), f.setframerate(16000)
        f.writeframes(bytes(2 * 16000 * 30))
    asked = []

    def engine(audio, lang):
        asked.append(lang)
        return {"language": lang or ["other", "el"][min(1, len(asked) - 1)], "words": []}
    out = asr._chunked(wav, None, "test", engine, lambda p: None, [(0, 10), (10, 20), (20, 30)])
    assert asked == [None, None, "el"] and out["language"] == "el"
