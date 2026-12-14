"""Checks of LLM output against the transcript: verbatim quotes and stray foreign words."""
import bisect
import re
from difflib import SequenceMatcher

QUOTE_MIN_RATIO = 0.8   # similarity of the quote to the transcript piece it is aligned with


def normalize(text):
    text = text.lower().replace("ё", "е")
    return " ".join(re.findall(r"\w+", text, flags=re.U))


def find_quote(quote, segments):
    """Segment where `quote` occurs in `segments` (dicts with start/text), or None.

    Comparison ignores case, punctuation and ё/е. Without an exact match, the quote is
    aligned on its longest common piece with the transcript and accepted if the aligned
    piece is at least QUOTE_MIN_RATIO similar, so small copying slips pass.
    """
    q = normalize(quote or "")
    if len(q) < 10 or not segments:
        return None
    parts, offsets, pos = [], [], 0
    for s in segments:
        n = normalize(s["text"])
        parts.append(n)
        offsets.append(pos)
        pos += len(n) + 1
    text = " ".join(parts)
    idx = text.find(q)
    if idx < 0:
        m = SequenceMatcher(None, text, q, autojunk=False).find_longest_match(
            0, len(text), 0, len(q))
        idx = max(0, m.a - m.b)
        piece = text[idx:idx + len(q)]
        if m.size < 0.3 * len(q) or SequenceMatcher(None, piece, q).ratio() < QUOTE_MIN_RATIO:
            return None
    return segments[bisect.bisect_right(offsets, idx) - 1]


def transcript_words(segments):
    return set(normalize(" ".join(s["text"] for s in segments)).split())


def foreign_words(text, vocabulary):
    """Words a Russian summary should not contain, unless they were spoken.

    Catches the model slipping into English: lowercase Latin words of 5+ letters
    ("announcing"; capitalized ones are skipped as likely names) and words that mix
    Latin and Cyrillic letters ("Israeliский").
    """
    latin = re.findall(r"(?<![\w-])[a-z]{5,}(?![\w-])", text)
    mixed = [w for w in re.findall(r"\w+", text)
             if re.search(r"[a-z]", w, re.I) and re.search(r"[а-яё]", w, re.I)]
    return sorted({w for w in latin + mixed if w.lower() not in vocabulary})
