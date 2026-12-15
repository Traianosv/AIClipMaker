"""Greek/English text rules for captions (PRD section 8)."""
from __future__ import annotations

import re
import unicodedata

_TONOS = "́"       # combining acute accent (τόνος)
_DIAERESIS = "̈"   # combining diaeresis (διαλυτικά) — kept in all-caps


def greek_upper(text: str) -> str:
    """Locale-aware upper-casing: Greek all-caps drops the tonos but keeps the diaeresis.

    "Καλημέρα" -> "ΚΑΛΗΜΕΡΑ" (not "ΚΑΛΗΜΈΡΑ"); "ρολόι" -> "ΡΟΛΟΙ"; "προϊόν" -> "ΠΡΟΪΟΝ";
    "ΐ" -> "Ϊ". The disjunctive "ή" keeps its accent ("Ή") to stay distinct from the article "Η".
    """
    out = []
    for token in re.split(r"(\s+)", text):
        if token in ("ή", "Ή"):
            out.append("Ή")
            continue
        buf = []
        for ch in token:
            d = unicodedata.normalize("NFD", ch)
            if "\u0370" <= d[0] <= "\u03ff":          # Greek base letter: drop the tonos only
                d = "".join(c for c in d if c != _TONOS)
            buf.append(unicodedata.normalize("NFC", d.upper()))
        out.append("".join(buf))
    return "".join(out)


_SIGMA_RE = re.compile(r"[σς]")


def fix_final_sigma(text: str) -> str:
    """ς at word end, σ elsewhere. Run after any text edit."""
    chars = list(text)
    n = len(chars)
    for i, ch in enumerate(chars):
        if ch not in "σς":
            continue
        prev_is_letter = i > 0 and chars[i - 1].isalpha()
        next_is_letter = i + 1 < n and chars[i + 1].isalpha()
        chars[i] = "ς" if (prev_is_letter and not next_is_letter) else "σ"
    return "".join(chars)


def has_greek(text: str) -> bool:
    return any("Ͱ" <= ch <= "Ͽ" or "ἀ" <= ch <= "῿" for ch in text)


def bare(word: str) -> str:
    """Lower-case word without punctuation or accents, for matching."""
    w = unicodedata.normalize("NFD", word.lower())
    w = "".join(ch for ch in w if ch != _TONOS)
    return re.sub(r"[^\w]+", "", unicodedata.normalize("NFC", w), flags=re.UNICODE)


# Words a caption line must never end on (article/preposition split from its noun).
ARTICLES = {
    "ο", "η", "το", "οι", "τα", "του", "της", "των", "τον", "την", "τους", "τις", "τη", "στο", "στη",
    "στην", "στον", "στα", "στους", "στις", "ενας", "μια", "μία", "ενα", "εναν", "ενος", "μιας",
    "a", "an", "the", "to", "of", "in", "on", "at", "my", "your", "his", "her", "our", "their",
}

FILLERS = {"um", "uh", "uhm", "umm", "erm", "hmm", "εε", "εεε", "εεεε", "μμ", "μμμ", "μμμμ", "εμ", "εμμ", "αα", "ααα"}

# Warm-up words trimmed from a clip's first sentence.
WARMUPS = {"so", "well", "okay", "ok", "and", "but", "like", "λοιπον", "ετσι", "και", "δηλαδη", "ναι", "οποτε", "αρα"}

PROFANITY = {
    "fuck", "fucking", "fucked", "shit", "bitch", "asshole", "bullshit",
    "γαμω", "γαμωτο", "γαμημενο", "γαμημενος", "γαμημενη", "μαλακας", "μαλακα", "μαλακια", "μαλακιες", "σκατα", "πουτανα",
}

SENTENCE_END = re.compile(r"[.!?;;…]+[\"'»)]*$")


def is_filler(word: str) -> bool:
    return bare(word) in FILLERS


def ends_sentence(word: str) -> bool:
    return bool(SENTENCE_END.search(word.strip()))


def mask_profanity(word: str) -> str:
    b = bare(word)
    if b not in PROFANITY:
        return word
    m = re.match(r"^(\W*)(\w)(\w*)(\W*)$", word, flags=re.UNICODE)
    if not m:
        return word
    return f"{m.group(1)}{m.group(2)}{'*' * max(2, len(m.group(3)))}{m.group(4)}"
