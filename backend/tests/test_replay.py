"""YouTube's most-replayed graph: which parts stand out, and how they reach the director."""
import pytest

from app import llm
from app.pipeline import analysis, replay


def graph(high: dict[int, float], n: int = 100, step: float = 10.0) -> list[dict]:
    return [{"start": k * step, "end": (k + 1) * step, "value": high.get(k, 0.05)} for k in range(n)]


def sentences(n: int = 200, step: float = 5.0) -> list[dict]:
    return [{"i0": k * 5, "i1": k * 5 + 4, "start": k * step, "end": k * step + 4.6, "text": f"Sentence number {k} is here."} for k in range(n)]


def test_clean_accepts_only_what_it_knows():
    assert replay.clean([{"start_time": 0, "end_time": 9.5, "value": 0.12345}]) == [{"start": 0.0, "end": 9.5, "value": 0.123}]
    assert replay.clean(None) == [] and replay.clean([{"x": 1}]) == [] and replay.clean([1]) == []


def test_the_start_of_the_video_is_not_a_peak():
    assert replay.peaks(graph({0: 1.0, 1: 0.9})) == []
    assert replay.peaks(None) == [] and replay.peaks([]) == []


def test_only_parts_that_stand_out_count():
    assert [(p["start"], p["value"]) for p in replay.peaks(graph({30: 0.8, 50: 0.2, 70: 1.0}))] == [(300.0, 0.8), (700.0, 1.0)]
    flat = [{**p, "value": 0.5 + 0.01 * (k % 9)} for k, p in enumerate(graph({}))]
    assert replay.peaks(flat) == []                     # evenly watched: nothing to learn


def test_neighbours_are_one_part_and_the_number_is_limited():
    p = replay.peaks(graph({30: 0.9, 31: 0.8, 32: 0.7}))
    assert p[0] == {"start": 300.0, "end": 320.0, "value": 0.9}
    assert len(replay.peaks(graph({k: 0.9 for k in range(10, 90, 8)}))) == replay.MAX_PEAKS


def test_hit_needs_a_real_overlap():
    part = [{"start": 100.0, "end": 120.0, "value": 0.9}]
    assert replay.hit(95, 125, part) and replay.hit(108, 140, part)
    assert replay.hit(118, 150, part) is None
    assert replay.hit(130, 150, [{"start": 100.0, "end": 220.0, "value": 0.9}])       # a clip inside a long part


def test_a_video_without_a_graph_gets_the_same_candidates():
    s = sentences()
    assert analysis.generate_candidates(s, {}, "standard", 1000) == analysis.generate_candidates(s, {}, "standard", 1000, None, [])


@pytest.fixture
def cands():
    parts = replay.peaks(graph({70: 1.0}))
    return analysis.generate_candidates(sentences(), {}, "standard", 1000, None, parts)


def _score(monkeypatch, fn):
    monkeypatch.setattr(llm, "call_json", lambda role, system, user, schema, **k: (analysis.PreOut(items=[
        {"id": line.split(" | ")[0], **fn(line)} for line in user.splitlines() if line.startswith("c_")]), "test"))


def test_the_replayed_part_always_reaches_the_director(monkeypatch, cands):
    marked = {c["id"] for c in cands if c.get("replay")}
    assert any(c["origin"] == "replay" for c in cands)
    _score(monkeypatch, lambda line: {"hook": 10 if line[:5] in marked else 90, "clarity": 50})
    picked, _ = analysis.prefilter(cands, {}, "en", None, False, keep=8)
    assert len(picked) == 8 and sum("replay" in c for c in picked) >= 1


def test_not_when_it_is_off_the_requested_topic(monkeypatch, cands):
    marked = {c["id"] for c in cands if c.get("replay")}
    _score(monkeypatch, lambda line: {"hook": 60, "clarity": 60, "topic": 5 if line[:5] in marked else 90})
    picked, _ = analysis.prefilter(cands, {}, "en", "money", False, keep=8)
    assert not any("replay" in c for c in picked)


def test_the_director_judges_without_knowing(monkeypatch, cands):
    seen = []

    def ask(role, system, user, schema, **k):
        seen.append(user)
        raise llm.LLMError("stop")
    monkeypatch.setattr(llm, "call_json", ask)
    words = [{"i": i, "text": "w", "start": i, "end": i + 0.5} for i in range(1000)]
    with pytest.raises(llm.LLMError):
        analysis.director([c for c in cands if c.get("replay")], sentences(), words, {}, {}, "en", "en", "standard", None, False)
    assert "replay" not in seen[0]
