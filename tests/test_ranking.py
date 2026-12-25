from collections import Counter

import pytest

from triageai import evaluate, pipeline
from triageai.gitrepo import GitRepo
from triageai.ranker import CodeIndex, History, Ranker, combine
from triageai.search import bm25, ranked, tokenize
from triageai.sources import git_items


def test_tokenize_splits_identifiers():
    assert tokenize("parse_header HTTPServer the") == [
        "parse_header", "parse", "header", "httpserver", "http", "server"]
    assert "func" not in tokenize(":func:`pytest.exit`")


def test_bm25_prefers_rare_terms_and_handles_nothing():
    docs = {"a": Counter(["common", "rare"]), "b": Counter(["common", "other"])}
    assert ranked(bm25(["common", "rare"], docs)) == ["a", "b"]
    assert bm25(["x"], docs) == {} and bm25(["x"], {}) == {}


def test_past_fix_leads_to_file_the_code_search_misses(ranker, project):
    signals = ranker.signals("Trailing spaces are kept", project.second, 3)
    assert signals["code"] == {}
    assert ranked(combine(signals, {"code": 1, "graph": 1})) == ["src/parser.py"]


def test_nothing_from_the_future_or_the_bug_itself(ranker, project):
    assert [s.bug.number for s in ranker.similar_bugs("trailing spaces unicode cache", 2)] == [10]
    assert ranker.similar_bugs("trailing spaces", 1) == []
    assert ranker.similar_bugs("trailing spaces", 3, exclude_number=10) == []


def test_follows_renames(conn, project):
    project.git("mv", "src/parser.py", "src/reader.py")
    head = project.commit("rename", {})
    rid = pipeline.repo_id(conn, "acme/app")
    pipeline.stage(conn, rid, git_items(GitRepo(project.path)))
    while pipeline.work_one(conn, rid):
        pass
    ranker = Ranker(History(conn, rid), CodeIndex(GitRepo(project.path)))
    assert list(ranker.signals("trailing spaces", head, 4)["graph"]) == ["src/reader.py"]
    assert ranker.similar_bugs("trailing spaces", 3)[0].paths == ("src/parser.py",)


def test_metrics_by_hand():
    assert evaluate.score(["a", "b", "c"], ["b", "z"]) == {"hit@1": 0, "hit@5": 1, "recall@5": 0.5, "mrr": 0.5}
    assert evaluate.score(["a"], ["z"]) == {"hit@1": 0, "hit@5": 0, "recall@5": 0, "mrr": 0}
    assert evaluate.bootstrap([1.0] * 5) == [1.0, 1.0]


def test_evaluation_uses_code_from_before_the_fix(loaded, ranker, project):
    conn, rid, _ = loaded
    cases, _ = evaluate.load_cases(conn, rid, "changelog")
    assert [(c["number"], c["truth"]) for c in cases] == [(10, ["src/parser.py"]), (20, ["src/cache.py"])]
    assert cases[1]["base"] == project.first
    report = evaluate.evaluate(conn, rid, ranker, "changelog", n_test=1, n_dev=1)
    assert [c["bug"] for c in report["cases"]] == [20]
    with pytest.raises(ValueError, match="usable bugs"):
        evaluate.evaluate(conn, rid, ranker, "changelog")
