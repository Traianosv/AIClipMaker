"""Approving, scheduling and publishing: only approved clips, once, at the right time. And what the numbers say."""
import sqlite3
from datetime import datetime

import httpx
import pytest

from app import db, exports, posts, social, stats
from app.pipeline import runner

NOW = datetime(2026, 12, 21, 10, 0).timestamp()        # a Monday


@pytest.fixture
def app(monkeypatch, tmp_path):
    c = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.executescript(db.SCHEMA)
    monkeypatch.setattr(db, "_conn", c)
    clock = {"now": NOW}
    monkeypatch.setattr(db, "now", lambda: clock["now"])
    saved = {}
    monkeypatch.setattr(runner, "get_settings", lambda: saved)
    monkeypatch.setattr(runner, "save_settings", lambda v: saved.update(v) or saved)
    monkeypatch.setattr(runner, "enqueue", lambda kind, id_: None)
    monkeypatch.setattr(social, "status", lambda: {p: {"connected": True} for p in social.PLATFORMS})
    sent = []
    monkeypatch.setattr(social, "submit", lambda pid, path, publish_at=None: sent.append((pid, publish_at)))
    db.insert("sources", {"id": "s", "name": "Show"})
    db.insert("jobs", {"id": "j", "source_id": "s", "options": {"channel": "chn"}, "created_at": 1})
    clock.update(sent=sent, file=tmp_path / "clip.mp4")
    clock["file"].write_bytes(b"x")
    return clock


def clip(n=1, **kv):
    db.insert("clips", {"id": f"c{n}", "job_id": "j", "source_id": "s", "start": 0, "end": 20, "rank": n, "status": "active", "preview_status": "ready",
                        "edits": {}, "caption_style": "bold_pop", "meta": {"title": "T", "total": 80}, **kv})
    return db.get("clips", f"c{n}")


def plan(c, platforms=("youtube",), at=None, **kv):
    return posts.plan(c, list(platforms), "Title", "Caption", "public", at, **kv)


def exported(app):
    for r in db.query("SELECT id FROM renders WHERE status='queued'"):
        db.update("renders", r["id"], status="done", path=str(app["file"]))


def state(p):
    return db.get("posts", p["id"])["status"]


def test_weekly_times_give_one_clip_each(app):
    posts.save_settings({"days": [0, 2], "times": ["18:00", "9:30"]})
    assert posts.settings()["times"] == ["09:30", "18:00"]
    a, b, c = (plan(clip(n), ("youtube", "tiktok"))[0]["due_at"] for n in (1, 2, 3))
    assert [datetime.fromtimestamp(x) for x in (a, b, c)] == [datetime(2026, 12, 21, 18), datetime(2026, 12, 23, 9, 30), datetime(2026, 12, 23, 18)]
    with pytest.raises(posts.PlanError):
        posts.save_settings({"times": ["25:00"]})
    with pytest.raises(posts.PlanError):
        posts.save_settings({"days": []})


def test_nothing_is_sent_without_approval(app):
    clip()
    app["now"] += 30 * 86400
    posts.tick()
    assert app["sent"] == [] and posts.waiting(True)["channels"] == 1


def test_post_goes_out_once_at_its_time(app):
    p, = plan(clip(), at=NOW + 7200)
    posts.tick()
    assert db.query("SELECT * FROM renders") == []             # too early even for the export
    app["now"] = NOW + 7200 - 600
    posts.tick(); exported(app); posts.tick()
    assert app["sent"] == []                                   # ready, but not its time yet
    app["now"] = NOW + 7201
    posts.tick(); posts.tick()
    assert app["sent"] == [(p["id"], None)] and state(p) == "uploading"


def test_edits_after_approval_are_exported_again(app):
    p, = plan(clip(), at=NOW + 600)
    posts.tick(); exported(app)
    db.update("clips", "c1", edits={"deleted": [1]})
    app["now"] = NOW + 601
    posts.tick()
    assert app["sent"] == [] and len(db.query("SELECT * FROM renders")) == 2
    exported(app); posts.tick()
    assert len(app["sent"]) == 1


def test_late_posts_wait_for_the_user(app):
    p, = plan(clip(), at=NOW + 600)
    app["now"] = NOW + 600 + posts.LATE_S + 1
    posts.tick()
    assert state(p) == "missed" and app["sent"] == []
    posts.change(p["id"], now_=True)
    posts.tick(); exported(app); posts.tick()
    assert len(app["sent"]) == 1


def test_youtube_gets_public_videos_in_advance_only_when_asked(app):
    c = clip()
    p, q = plan(c, ("youtube", "tiktok"), at=NOW + 86400)
    posts.tick(); exported(app); posts.tick()
    assert app["sent"] == []
    posts.save_settings({"yt_early": True})
    posts.tick(); exported(app); posts.tick()
    assert app["sent"] == [(p["id"], NOW + 86400)] and state(q) == "scheduled"
    db.update("posts", p["id"], status="handed")
    with pytest.raises(posts.PlanError):
        posts.cancel(p["id"])
    posts.tick(NOW + 86401)
    assert state(p) == "done"


def test_same_clip_is_not_scheduled_twice_and_cancel_puts_it_back(app):
    c = clip()
    p, = plan(c)
    with pytest.raises(posts.PlanError):
        plan(c)
    assert posts.waiting(False)["all"] == 0
    posts.cancel(p["id"])
    assert posts.waiting(False)["all"] == 1


def test_refusals(app, monkeypatch):
    c = clip()
    for bad in (lambda: plan(c, ()), lambda: plan(c, at=NOW - 3600), lambda: plan({**c, "status": "discarded"}),
                lambda: posts.plan(c, ["youtube"], " ", "", "public", None)):
        with pytest.raises(posts.PlanError):
            bad()
    monkeypatch.setattr(social, "status", lambda: {p: {"connected": False} for p in social.PLATFORMS})
    with pytest.raises(posts.PlanError, match="Connect"):
        plan(c)
    assert db.query("SELECT * FROM posts") == []


def test_failed_export_and_discarded_clip_stop_the_post(app):
    p, = plan(clip(1), now_=True)
    posts.tick()
    db.update("renders", db.get("posts", p["id"])["render_id"], status="failed", error="boom")
    posts.tick(); posts.tick()
    assert state(p) == "failed" and "boom" in db.get("posts", p["id"])["error"] and len(db.query("SELECT * FROM renders")) == 1
    q, = plan(clip(2), now_=True)
    db.update("clips", "c2", status="discarded")
    posts.tick()
    assert state(q) == "failed" and app["sent"] == []


def test_interrupted_upload_is_never_sent_again_by_itself(app):
    p, = plan(clip(), now_=True)
    db.update("posts", p["id"], status="uploading")
    posts.recover(); posts.tick()
    assert state(p) == "failed" and app["sent"] == []


def test_no_connection_tries_again_but_a_broken_upload_does_not(app, monkeypatch):
    p, = plan(clip(), now_=True)
    db.update("posts", p["id"], status="uploading")
    def offline(*a, **k): raise httpx.ConnectError("offline")
    monkeypatch.setattr(social, "_youtube", offline)
    social._run(p["id"], app["file"])
    assert state(p) == "scheduled" and db.get("posts", p["id"])["retry_at"] > NOW
    def broken(path, title, caption, privacy, prog, at): prog(0.5); raise httpx.ConnectError("gone")
    monkeypatch.setattr(social, "_youtube", broken)
    social._run(p["id"], app["file"])
    row = db.get("posts", p["id"])
    assert row["status"] == "failed" and "check on the platform" in row["error"]


def test_youtube_schedule_is_private_with_a_time(app, monkeypatch):
    seen = {}
    monkeypatch.setattr(social, "_access", lambda p: "tok")
    def post(url, json=None, **k):
        seen.update(json)
        return httpx.Response(200, headers={"Location": "https://up"}, json={})
    monkeypatch.setattr(social.httpx, "post", post)
    monkeypatch.setattr(social, "_put_file", lambda *a: {"id": "vid", "status": {"privacyStatus": "private"}})
    url, note, remote = social._youtube(app["file"], "T", "C", "public", lambda p: None, 1782950400.0)
    assert seen["status"]["privacyStatus"] == "private" and seen["status"]["publishAt"] == "2026-07-02T00:00:00Z" and (note, remote) == (None, "vid")
    social._youtube(app["file"], "T", "C", "public", lambda p: None)
    assert seen["status"]["privacyStatus"] == "public" and "publishAt" not in seen["status"]


# ------------------------------------------------------------------ numbers

def posted(n, views, score=70, dur=15, platform="youtube", days=5):
    db.insert("posts", {"id": f"p{n}", "clip_id": f"c{n}", "platform": platform, "status": "done", "remote_id": f"v{n}", "views": views, "created_at": NOW,
                        "published_at": NOW - days * 86400, "meta": {"score": score, "duration_s": dur, "style": "bold_pop"}})


def test_refresh_reads_youtube_and_keeps_numbers_of_deleted_videos(app, monkeypatch):
    posted(1, None); posted(2, 50)
    monkeypatch.setattr(social, "_access", lambda p: "tok")
    monkeypatch.setattr(stats.httpx, "get", lambda *a, **k: httpx.Response(200, json={"items": [{"id": "v1", "statistics": {"viewCount": "120", "likeCount": "7"}}]}))
    assert stats.refresh() == []
    s = stats.summary()
    assert s["totals"]["views"] == 170 and s["totals"]["likes"] == 7
    assert db.get("posts", "p2")["gone"] == 1 and db.get("posts", "p2")["views"] == 50
    assert s["trend"] == [] or s["trend"][-1]["views"] == 120
    monkeypatch.setattr(stats.httpx, "get", lambda *a, **k: 1 / 0)
    stats.refresh()                                            # read a moment ago: nothing to do


def test_few_clips_prove_nothing(app):
    for n in range(4):
        posted(n, 100 * n)
    posted(9, 9999, days=0)                                    # too young to compare
    c = stats.summary()["compare"]
    assert c["measured"] == 4 and c["groups"] == {} and c["score_match"] is None


def test_compare_is_fair_between_platforms(app):
    for n in range(4):
        posted(n, 100, score=60, dur=30)
        posted(10 + n, 200, score=90, dur=12)
        posted(20 + n, 10_000, score=60, dur=30, platform="instagram")
    c = stats.summary()["compare"]
    assert [g["name"] for g in c["groups"]["length"]] == ["short", "medium"]
    assert c["groups"]["length"][0]["lift"] == pytest.approx(1.33, abs=0.01)
    assert c["score_match"] > 0.3


def test_spearman():
    assert stats.spearman([1, 2, 3, 4], [10, 20, 30, 40]) == 1
    assert stats.spearman([1, 2, 3, 4], [4, 3, 2, 1]) == -1
    assert stats.spearman([1, 1, 1], [1, 2, 3]) is None


def test_lengths_that_work_move_up_in_the_queue(app):
    clip(1, end=30, meta={"total": 80}); clip(2, end=12, meta={"total": 75})
    assert [c["id"] for c in posts.waiting(False)["clips"]] == ["c1", "c2"]
    for n in range(4):
        posted(10 + n, 100, dur=30); posted(20 + n, 300, dur=12)
    w = posts.waiting(False)["clips"]
    assert [c["id"] for c in w] == ["c2", "c1"] and w[0]["lift"] == 1.5
