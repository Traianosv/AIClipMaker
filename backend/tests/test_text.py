from app.greek import fix_final_sigma, greek_upper, is_filler, mask_profanity
from app.pipeline import captions as cap
from app.pipeline.analysis import rank, split_sentences, total_score


def test_greek_upper_drops_tonos():
    assert greek_upper("Καλημέρα") == "ΚΑΛΗΜΕΡΑ"
    assert greek_upper("Αυτό που κανείς δεν ξέρει") == "ΑΥΤΟ ΠΟΥ ΚΑΝΕΙΣ ΔΕΝ ΞΕΡΕΙ"


def test_greek_upper_keeps_diaeresis():
    assert greek_upper("προϊόν") == "ΠΡΟΪΟΝ"
    assert greek_upper("ΐ ΰ ϊ ϋ") == "Ϊ Ϋ Ϊ Ϋ"
    assert greek_upper("γαϊδούρι") == "ΓΑΪΔΟΥΡΙ"


def test_greek_upper_disjunctive_and_latin():
    assert greek_upper("ναι ή όχι") == "ΝΑΙ Ή ΟΧΙ"
    assert greek_upper("café 100% ok") == "CAFÉ 100% OK"


def test_final_sigma():
    assert fix_final_sigma("κοσμοσ") == "κοσμος"
    assert fix_final_sigma("ςωστός") == "σωστός"
    assert fix_final_sigma("όλος ο κόσμος, σωστά;") == "όλος ο κόσμος, σωστά;"
    assert greek_upper("κόσμος") == "ΚΟΣΜΟΣ"


def test_fillers_and_profanity():
    assert is_filler("εεε,") and is_filler("Um") and not is_filler("εγώ")
    assert mask_profanity("fuck!") == "f***!"
    assert mask_profanity("hello") == "hello"


def _words(text: str, step: float = 0.4, gaps: dict | None = None):
    out, t = [], 0.0
    for i, tok in enumerate(text.split()):
        t += (gaps or {}).get(i, 0.0)
        out.append({"i": i, "text": tok, "start": round(t, 3), "end": round(t + step * 0.8, 3)})
        t += step
    return out


def test_timeline_cuts_silence_and_fillers():
    words = _words("Αυτό είναι εεε ένα τεστ. Και συνεχίζουμε εδώ.", gaps={5: 2.0})
    kept, tl = cap.build_timeline(words, 0, words[-1]["end"], {}, 60)
    assert [w["text"] for w in kept] == ["Αυτό", "είναι", "ένα", "τεστ.", "Και", "συνεχίζουμε", "εδώ."]
    assert len(tl.segments) == 3                      # filler cut + silence cut
    assert tl.duration < words[-1]["end"] - 1.5       # the 2 s pause is gone
    assert tl.map(words[-1]["start"]) < words[-1]["start"]
    for (a, b), (c, d) in zip(tl.segments, tl.segments[1:]):
        assert a < b <= c < d


def test_chunks_never_end_on_article():
    words = _words("Πήγα στο σπίτι με το αυτοκίνητο του φίλου μου")
    kept, tl = cap.build_timeline(words, 0, 99, {}, 99)
    for c in cap.chunk_words(kept, {}, "bold_pop", [], tl):
        if len(c["words"]) > 1:
            assert c["words"][-1]["text"] not in ("ΣΤΟ", "ΤΟ", "ΤΟΥ", "ΜΕ ΤΟ")
        assert len(c["words"]) <= 2


def test_ass_and_srt_are_well_formed():
    words = _words("This is 100 percent a test. It really works!")
    kept, tl = cap.build_timeline(words, 0, 99, {}, 99)
    ass = cap.build_ass(cap.chunk_words(kept, {}, "bold_pop", ["test"], tl), tl, "bold_pop", "Καλημέρα κόσμε")
    assert "PlayResY: 1920" in ass and "ΚΑΛΗΜΕΡΑ ΚΟΣΜΕ" in ass and ass.count("Dialogue:") >= len(kept)
    srt = cap.build_srt(cap.phrase_chunks(kept, {}, tl), tl)
    assert srt.startswith("1\n00:00:00,") and "-->" in srt


def test_sentences_and_rank():
    words = _words("One two three. Four five six? Seven eight")
    sents = split_sentences(words)
    assert [s["text"] for s in sents] == ["One two three.", "Four five six?", "Seven eight"]
    base = {"hook": 80, "clarity": 80, "payoff": 70, "emotion": 60, "pacing": 70, "value": 60, "loop": 50, "visual": 80}
    assert total_score(base) == 72.0
    res = rank([
        {"scores": base, "start": 0, "end": 20, "text": "alpha beta gamma delta"},
        {"scores": {**base, "hook": 30}, "start": 100, "end": 120, "text": "weak hook here words"},
        {"scores": {**base, "payoff": 60}, "start": 5, "end": 22, "text": "alpha beta gamma delta again"},
        {"scores": {**base, "value": 50}, "start": 200, "end": 220, "text": "something entirely different topic"},
    ], top_n=5)
    assert [r["status"] for r in res] == ["ok", "rejected", "duplicate", "ok"]
    assert res[0]["rank"] == 1 and res[3]["rank"] == 2
