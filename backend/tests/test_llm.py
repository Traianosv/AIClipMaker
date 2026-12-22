"""LLM adapter: answers that are usable but not in the exact shape, and answers that were cut off."""
import pytest
from pydantic import BaseModel, ValidationError

from app import llm
from app.pipeline import analysis


class Item(BaseModel):
    id: str


class Out(BaseModel):
    items: list[Item]


@pytest.mark.parametrize("raw", ['{"items":[{"id":"a"}]}', '[{"id":"a"}]', '[{"items":[{"id":"a"}]}]', '```json\n[{"id":"a"}]\n```'])
def test_parse_accepts_bare_and_wrapped_lists(raw):
    assert llm._parse(raw, Out).items[0].id == "a"


def test_parse_rejects_wrong_or_broken_json():
    for raw in ('[{"name":"a"}]', '[{"id":"a"', "sorry"):
        with pytest.raises(ValidationError):
            llm._parse(raw, Out)


CFG = {"roles": {"director": {"provider": "openrouter", "gemini_reasoning": "medium", "models": ["gemini:x", "gemini:y"]}}}


def _reply(content, reason="stop"):
    return {"choices": [{"message": {"content": content}, "finish_reason": reason}]}


def test_cut_off_answer_is_retried_with_less_thinking(monkeypatch):
    sent = []
    replies = [_reply('[{"id":', "length"), _reply('{"items":[{"id":"a"}]}')]
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(llm, "models_config", lambda: CFG)
    monkeypatch.setattr(llm, "_post_with_backoff", lambda url, h, payload, *a, **k: sent.append(payload) or replies.pop(0))
    out, model = llm.call_json("director", "s", "u", Out)
    assert out.items[0].id == "a" and model == "gemini:x"
    assert [p["reasoning_effort"] for p in sent] == ["medium", "low"]
    assert CFG["roles"]["director"]["gemini_reasoning"] == "medium"


def test_twice_cut_off_moves_to_the_next_model(monkeypatch):
    replies = [_reply("", "length"), _reply(None, "length"), _reply('[{"id":"b"}]')]
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(llm, "models_config", lambda: CFG)
    monkeypatch.setattr(llm, "_post_with_backoff", lambda *a, **k: replies.pop(0))
    assert llm.call_json("director", "s", "u", Out)[1] == "gemini:y"


def _clip(cid):
    scores = dict.fromkeys(analysis.WEIGHTS, 50)
    return analysis.DirectorClip(clip_id=cid, start=0, end=20, confidence=0.5, scores=scores, hook_line="h",
                                 suggested_title="t", on_screen_hook_text="o", why="w", risks=[])


def test_unscored_candidates_are_asked_for_again():
    asked = []

    def ask(part):
        ids = [c["id"] for c in part]
        asked.append(ids)
        return [_clip(i) for i in ids[:2]] + [_clip("made-up")], "m"
    out, model = analysis.score_all([{"id": i} for i in "abcd"], ask)
    assert [c.clip_id for c in out] == list("abcd") and model == "m"
    assert asked == [list("abcd"), list("cd")]


def test_partial_scores_survive_a_failed_second_request():
    calls = []

    def ask(part):
        calls.append(1)
        if len(calls) > 1:
            raise llm.LLMError("busy")
        return [_clip("a")], "m"
    assert [c.clip_id for c in analysis.score_all([{"id": "a"}, {"id": "b"}], ask)[0]] == ["a"]
    with pytest.raises(llm.LLMError):
        analysis.score_all([{"id": "a"}], ask)


def test_stops_asking_when_nothing_new_comes_back():
    calls = []
    out, _ = analysis.score_all([{"id": "a"}, {"id": "b"}], lambda part: (calls.append(1) or [_clip("a")], "m"))
    assert len(out) == 1 and len(calls) == 2
