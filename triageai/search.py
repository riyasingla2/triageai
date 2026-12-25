"""Tokenising and BM25 ranking."""
import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping

_ROLE = re.compile(r":[a-z:]+:`")
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_PART = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_STOP = frozenset(
    "a an and are as at be been but by can did do does for from had has have how if in into is it its "
    "no not now of on or so than that the their then there this to too was we were when where which "
    "while will with would you i my user secret email".split()
)


def tokenize(text: str) -> list[str]:
    """Words plus the parts of snake_case and CamelCase identifiers."""
    out = []
    for word in _WORD.findall(_ROLE.sub(" `", text)):
        whole = word.strip("_").lower()
        if len(whole) < 2 or whole in _STOP:
            continue
        out.append(whole)
        parts = [p.lower() for p in _PART.findall(word)]
        if len(parts) > 1:
            out.extend(p for p in parts if len(p) > 1 and p not in _STOP)
    return out


def bm25(query: Iterable[str], docs: Mapping[object, Counter], k1: float = 1.2, b: float = 0.75) -> dict:
    """Scores for the documents that share at least one term with the query."""
    if not docs:
        return {}
    lengths = {key: sum(d.values()) for key, d in docs.items()}
    average = sum(lengths.values()) / len(docs) or 1.0
    scores: dict = {}
    for term in set(query):
        hits = [(key, d[term]) for key, d in docs.items() if term in d]
        idf = math.log(1 + (len(docs) - len(hits) + 0.5) / (len(hits) + 0.5))
        for key, tf in hits:
            norm = tf + k1 * (1 - b + b * lengths[key] / average)
            scores[key] = scores.get(key, 0.0) + idf * tf * (k1 + 1) / norm
    return scores


def ranked(scores: Mapping) -> list:
    """Best first; ties break by key so results never depend on dict order."""
    return sorted(scores, key=lambda key: (-scores[key], key))
