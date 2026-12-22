"""Followed channels: links, what counts as new, waiting for a finished video, live streams, retries."""
import sqlite3

import pytest

from app import channels, db
from app.pipeline import runner


@pytest.fixture
def mem(monkeypatch):
    """An empty database in memory, and projects that are only written down."""
    c = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.executescript(db.SCHEMA)
    monkeypatch.setattr(db, "_conn", c)
    started = []
    monkeypatch.setattr(runner, "enqueue", lambda kind, id_: started.append(id_))
    monkeypatch.setattr(channels, "_free", lambda: 1e12)
    return started


def item(id_, live=False, upcoming=False, duration=600, url=None):
    return {"id": id_, "url": url or f"https://www.youtube.com/watch?v={id_}", "title": id_, "duration_s": duration, "live": live, "upcoming": upcoming}


class Site:
    """A pretend channel page."""
    def __init__(self, monkeypatch, *items):
        self.items, self.video = list(items), {"live_status": None, "duration_s": 600, "height": 1080, "title": "", "channel_url": None}
        monkeypatch.setattr(channels, "listing", lambda *a: {"name": "Chan", "key": "UC1", "avatar": None, "lists": [list(self.items)]})
        monkeypatch.setattr(channels, "look", lambda url: dict(self.video))


def follow(live=False, latest=False, url="https://www.youtube.com/@chan"):
    return channels.add(url, {"max_clips": 3, "content": "talk"}, live, latest)["id"]


def states(cid):
    return {r["id"].split(":", 1)[1]: r["state"] for r in db.query("SELECT * FROM channel_videos WHERE channel_id=?", [cid])}


@pytest.mark.parametrize("url,want", [
    ("https://www.youtube.com/@Some.Name/videos", ("youtube", "https://www.youtube.com/@Some.Name", "@Some.Name")),
    ("youtube.com/channel/UCabc", ("youtube", "https://www.youtube.com/channel/UCabc", "UCabc")),
    ("@name", ("youtube", "https://www.youtube.com/@name", "@name")),
    ("https://m.twitch.tv/BobRoss/videos?x=1", ("twitch", "https://www.twitch.tv/bobross", "BobRoss")),
    ("https://kick.com/some-one", ("kick", "https://kick.com/some-one", "some-one")),
    ("https://youtu.be/abcdefghijk", ("video", "https://youtu.be/abcdefghijk", "")),
    ("https://vimeo.com/staffpicks", ("other", "https://vimeo.com/staffpicks", "staffpicks"))])
def test_links(url, want):
    assert channels.parse(url) == want


@pytest.mark.parametrize("url", ["nonsense", "https://www.youtube.com/", "https://www.twitch.tv/videos/123", "https://example.com"])
def test_links_that_are_not_channels(url):
    with pytest.raises(channels.ChannelError):
        channels.parse(url)


def test_only_videos_above_a_known_one_are_new():
    new, old = channels.pick_new([item("n"), item("soon", upcoming=True), item("a"), item("gap"), item("b"), item("older")], {"a", "b"})
    assert [i["id"] for i in new] == ["n", "gap"] and [i["id"] for i in old] == ["older"]
    assert len(channels.pick_new([item("first")], set())[0]) == 1


def test_judge():
    v = {"live_status": None, "duration_s": 600, "height": 1080}
    assert channels.judge(v, "talk", 0) == ("go", None)
    assert channels.judge({**v, "live_status": "is_live"}, "talk", 1e6) == ("wait", "live")
    assert channels.judge({**v, "duration_s": 30}, "talk", 0) == ("skip", "short")
    assert channels.judge({**v, "duration_s": 5 * 3600}, "talk", 0) == ("skip", "long")
    assert channels.judge({**v, "duration_s": 5 * 3600}, "gaming", 0) == ("go", None)
    assert channels.judge({**v, "height": 360}, "talk", 60) == ("wait", "quality")
    assert channels.judge({**v, "height": 360}, "talk", 3600) == ("go", None)


def test_first_look_makes_nothing_then_a_new_video_becomes_a_project_once(mem, monkeypatch):
    site = Site(monkeypatch, item("a"), item("b"))
    cid = follow()
    channels.check(cid)
    assert mem == [] and states(cid) == {"a": "seen", "b": "seen"}
    site.items.insert(0, item("new"))
    channels.check(cid)
    channels.check(cid)
    assert len(mem) == 1 and states(cid)["new"] == "project"
    job = db.get("jobs", mem[0])
    assert job["options"]["max_clips"] == 3 and not job["options"]["live"]
    assert db.get("sources", job["source_id"])["rights_attested_at"]
    with pytest.raises(channels.ChannelError):
        follow()
    with pytest.raises(channels.ChannelError):
        follow(url="https://www.youtube.com/channel/UC1")


def test_latest_backlog_and_low_quality(mem, monkeypatch):
    site = Site(monkeypatch, item("short", duration=20), item("a"), item("b"))
    cid = follow(latest=True)
    channels.check(cid)
    assert states(cid) == {"short": "seen", "a": "project", "b": "seen"}
    site.items[:0] = [item(f"n{k}") for k in range(5)]
    site.video["height"] = 360
    channels.check(cid)
    s = states(cid)
    assert [s[f"n{k}"] for k in range(5)] == ["waiting"] * 3 + ["skipped"] * 2 and len(mem) == 1
    site.video["height"] = 1080
    channels.check(cid)
    assert len(mem) == 4
    channels.make(db.get("channels", cid), f"{cid}:n4")
    channels.check(cid)
    assert len(mem) == 5


def test_stream_is_followed_once_and_its_recording_is_not_a_second_project(mem, monkeypatch):
    site = Site(monkeypatch, item("v1", url="https://www.twitch.tv/videos/1"))
    cid = follow(live=True, url="https://www.twitch.tv/chan")
    channels.check(cid)
    on = item("live-9", live=True, duration=None, url="https://www.twitch.tv/chan")
    site.items = [on, item("v2", duration=30), item("v1")]
    channels.check(cid)
    assert len(mem) == 1 and db.get("jobs", mem[0])["options"]["live"] and db.get("jobs", mem[0])["options"]["live_from"] == "start" and states(cid)["v2"] == "seen"
    site.items = [item("v2"), item("v1")]
    channels.check(cid)
    assert len(mem) == 1


def test_stream_that_is_not_followed_waits_until_it_ends(mem, monkeypatch):
    site = Site(monkeypatch, item("v1"))
    cid = follow(url="https://www.twitch.tv/chan")
    site.items = [item("live-9", live=True, duration=None), item("v2", duration=30), item("v1")]
    site.video["live_status"] = "is_live"
    channels.check(cid)
    assert mem == [] and states(cid)["v2"] == "waiting"
    site.items, site.video["live_status"] = [item("v2"), item("v1")], "was_live"
    channels.check(cid)
    assert len(mem) == 1


def test_failed_download_is_tried_again_later_and_full_disk_waits(mem, monkeypatch):
    site = Site(monkeypatch, item("a"))
    cid = follow()
    site.items.insert(0, item("new"))
    monkeypatch.setattr(channels, "_free", lambda: 1e9)
    channels.check(cid)
    assert mem == [] and channels.view(db.get("channels", cid))["videos"][0]["note"] == "disk"
    monkeypatch.setattr(channels, "_free", lambda: 1e12)
    channels.check(cid)
    db.update("jobs", mem[0], status="failed", stages={"download": {"status": "failed"}}, finished_at=db.now())
    channels.check(cid)
    assert len(mem) == 1
    db.update("jobs", mem[0], finished_at=db.now() - 700)
    channels.check(cid)
    assert len(mem) == 2 and mem[0] == mem[1]


def test_unreachable_site_is_shown_and_checked_less_often(mem, monkeypatch):
    Site(monkeypatch, item("a"))
    cid = follow()

    def down(*a):
        raise channels.ChannelError("No connection")
    monkeypatch.setattr(channels, "listing", down)
    channels.check(cid)
    channels.check(cid)
    ch = db.get("channels", cid)
    assert ch["error"] == "No connection" and channels._pause(ch) == 4 * channels.EVERY_S
