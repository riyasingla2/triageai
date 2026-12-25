"""Combine code search, the bug -> fix -> file graph, and how often each file gets fixed."""
import json
import math
from collections import Counter
from dataclasses import dataclass
from importlib.resources import files

import psycopg

from .config import MAX_FIX_FILES, is_source
from .gitrepo import GitRepo
from .search import bm25, ranked, tokenize

NEIGHBOURS = 20


@dataclass(frozen=True)
class PastBug:
    bug_id: int
    number: int
    title: str
    tokens: Counter
    fix_sha: str
    seq: int
    paths: tuple[str, ...]


@dataclass(frozen=True)
class Similar:
    bug: PastBug
    score: float
    paths: tuple[str, ...]  # the fix's files under the names they have at the searched commit


def load_weights() -> dict[str, float]:
    return json.loads(files("triageai").joinpath("weights.json").read_text())


class History:
    """Every fixed bug, filterable to what was already fixed at a point in history."""

    def __init__(self, conn: psycopg.Connection, rid: int):
        rows = conn.execute(
            """SELECT b.id, b.number, b.title, b.title || E'\n' || b.body, f.sha, f.seq,
                      array_agg(ff.path ORDER BY ff.path)
                 FROM bug_fix_links l
                 JOIN bugs b ON b.id = l.bug_id
                 JOIN fixes f ON f.id = l.fix_id
                 JOIN fix_files ff ON ff.fix_id = f.id
                WHERE b.repo_id = %s
                GROUP BY b.id, f.id ORDER BY f.seq, b.id""",
            (rid,),
        ).fetchall()
        self.bugs = []
        for bug_id, number, title, text, sha, seq, paths in rows:
            source = tuple(p for p in paths if is_source(p))
            if 0 < len(source) <= MAX_FIX_FILES:
                self.bugs.append(PastBug(bug_id, number, title, Counter(tokenize(text)), sha, seq, source))
        self._renames = [
            (seq, old, new) for seq, old, new in conn.execute(
                """SELECT f.seq, ff.old_path, ff.path FROM fix_files ff JOIN fixes f ON f.id = ff.fix_id
                    WHERE f.repo_id = %s AND ff.status = 'R' ORDER BY f.seq""", (rid,),
            ) if is_source(old)
        ]

    def before(self, seq: int, exclude_number: int | None = None) -> list[PastBug]:
        return [b for b in self.bugs if b.seq < seq and b.number != exclude_number]

    def current_path(self, path: str, fixed_at: int, seq: int) -> str:
        """Follow renames made after the fix and before `seq`."""
        for at, old, new in self._renames:
            if fixed_at < at < seq and old == path:
                path = new
        return path


class CodeIndex:
    """Token counts per source file, cached by blob so nearby commits are cheap."""

    def __init__(self, repo: GitRepo):
        self.repo = repo
        self._cache: dict[str, Counter] = {}

    def at(self, sha: str) -> dict[str, Counter]:
        tree = {p: blob for p, blob in self.repo.tree(sha).items() if is_source(p)}
        missing = sorted({blob for blob in tree.values() if blob not in self._cache})
        for blob, text in self.repo.blobs(missing).items():
            self._cache[blob] = Counter(tokenize(text))
        return {p: self._cache[blob] + Counter(tokenize(p)) for p, blob in tree.items()}


def _normalise(scores: dict[str, float]) -> dict[str, float]:
    top = max(scores.values(), default=0.0)
    return {k: v / top for k, v in scores.items()} if top > 0 else {}


class Ranker:
    def __init__(self, history: History, code: CodeIndex):
        self.history, self.code = history, code

    def similar_bugs(self, query: str, seq: int, exclude_number: int | None = None) -> list[Similar]:
        past = {b.bug_id: b for b in self.history.before(seq, exclude_number)}
        scores = bm25(tokenize(query), {k: b.tokens for k, b in past.items()})
        return [
            Similar(past[k], scores[k], tuple(
                self.history.current_path(p, past[k].seq, seq) for p in past[k].paths))
            for k in ranked(scores)[:NEIGHBOURS]
        ]

    def signals(self, query: str, sha: str, seq: int, exclude_number: int | None = None) -> dict[str, dict]:
        """Three separate scores per file, each scaled to 0-1. Uses nothing from `seq` onwards."""
        docs = self.code.at(sha)
        code = bm25(tokenize(query), docs)

        per_fix: dict[str, tuple[float, tuple[str, ...]]] = {}
        for s in self.similar_bugs(query, seq, exclude_number):
            if s.score > per_fix.get(s.bug.fix_sha, (0.0, ()))[0]:  # one vote per fix
                per_fix[s.bug.fix_sha] = (s.score, s.paths)
        graph: dict[str, float] = {}
        for score, paths in per_fix.values():
            for p in paths:
                if p in docs:
                    graph[p] = graph.get(p, 0.0) + score / len(paths)

        fixes_by_file: dict[str, set[str]] = {}
        for b in self.history.before(seq, exclude_number):
            for p in b.paths:
                fixes_by_file.setdefault(self.history.current_path(p, b.seq, seq), set()).add(b.fix_sha)
        prior = {p: math.log1p(len(s)) for p, s in fixes_by_file.items() if p in docs}
        return {"code": _normalise(code), "graph": _normalise(graph), "prior": _normalise(prior)}


def combine(signals: dict[str, dict], weights: dict[str, float]) -> dict[str, float]:
    out: dict[str, float] = {}
    for name, weight in weights.items():
        if weight:
            for path, value in signals[name].items():
                out[path] = out.get(path, 0.0) + weight * value
    return out
