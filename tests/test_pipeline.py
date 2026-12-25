import subprocess

import httpx
import psycopg
import pytest
from conftest import URL

from triageai import pipeline
from triageai.gitrepo import GitRepo, closes
from triageai.sources import GitHubClient, git_items, github_items


def rows(conn, sql):
    return conn.execute(sql).fetchall()


def test_closes():
    assert closes("Fixes #3, closes: #4 and resolved #3") == [3, 4]
    assert closes("prefix #5, see #6") == []


def test_loads_and_links(loaded):
    conn, _, project = loaded
    assert rows(conn, "SELECT number, body FROM bugs ORDER BY number") == [
        (10, "Trailing spaces broke headers -- by [USER]."), (20, "Unicode folders crashed the cache.")]
    assert rows(conn, """SELECT b.number, f.sha FROM bug_fix_links JOIN bugs b ON b.id = bug_id
                         JOIN fixes f ON f.id = fix_id ORDER BY 1""") == [
        (10, project.first), (20, project.second)]
    assert rows(conn, "SELECT count(*) FROM raw_items WHERE payload::text ILIKE '%zed%'") == [(0,)]


def test_rerun_changes_nothing(loaded):
    conn, rid, project = loaded
    before = rows(conn, "SELECT id, number FROM bugs ORDER BY id")
    assert pipeline.stage(conn, rid, git_items(GitRepo(project.path))) == 0
    pipeline.run_workers(URL, rid)
    assert rows(conn, "SELECT id, number FROM bugs ORDER BY id") == before


def test_merge_is_one_fix_against_first_parent(conn, project):
    project.git("checkout", "-q", "-b", "side")
    project.commit("part one", {"src/printer.py": "x = 1\n"})
    project.commit("part two", {"src/cache.py": "y = 2\n"})
    project.git("checkout", "-q", "main")
    project.git("merge", "-q", "--no-ff", "side", "-m", "Merge pull request #5 from zed/side\n\nFixes #4")
    last = list(GitRepo(project.path).commits())[-1]
    assert last["base_sha"] == project.second
    assert {f["path"] for f in last["files"]} == {"src/printer.py", "src/cache.py"}


def test_shallow_clone_is_refused(project, tmp_path_factory):
    target = tmp_path_factory.mktemp("shallow") / "c"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{project.path}", str(target)], check=True)
    with pytest.raises(ValueError, match="shallow"):
        list(git_items(GitRepo(target)))


def test_bad_item_fails_alone(conn):
    rid = pipeline.repo_id(conn, "acme/app")
    good = {"number": 1, "title": "t", "body": "b", "created_at": "2024-01-01T00:00:00Z"}
    pipeline.stage(conn, rid, [
        ("issue", "2", {**good, "number": 2, "created_at": "nonsense"}), ("issue", "1", good)])
    pipeline.run_workers(URL, rid, 2)
    assert rows(conn, "SELECT source_key, status, attempts FROM raw_items ORDER BY source_key") == [
        ("1", "done", 1), ("2", "failed", 3)]
    assert rows(conn, "SELECT number FROM bugs") == [(1,)]


def test_two_workers_never_claim_the_same_item(conn):
    rid = pipeline.repo_id(conn, "acme/app")
    item = {"title": "t", "body": "b", "created_at": "2024-01-01T00:00:00Z"}
    pipeline.stage(conn, rid, [("issue", str(n), {**item, "number": n}) for n in (1, 2)])
    claim = "SELECT source_key FROM raw_items WHERE status = 'pending' ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED"
    with psycopg.connect(URL) as a, psycopg.connect(URL) as b:
        assert a.execute(claim).fetchone() != b.execute(claim).fetchone()


def fake_github(request):
    issue = {"number": 1, "title": "Crash", "body": "from me@example.com", "created_at": "2024-01-01T00:00:00Z"}
    if fake_github.fail:
        fake_github.fail = False
        return httpx.Response(429, headers={"retry-after": "7"})
    if request.url.path.endswith("/pulls"):
        return httpx.Response(200, json=[
            {"number": 3, "title": "Fix", "body": "Fixes #1", "merged_at": "x", "merge_commit_sha": "abc"},
            {"number": 4, "title": "No", "body": None, "merged_at": None, "merge_commit_sha": "def"}])
    if request.url.params.get("page") == "2":
        return httpx.Response(200, json=[{**issue, "number": 2, "body": None}])
    return httpx.Response(200, json=[issue, {**issue, "number": 3, "pull_request": {}}],
                          headers={"link": '<https://api.github.com/repos/a/b/issues?page=2>; rel="next"'})


def test_github_pages_rate_limit_and_redaction():
    fake_github.fail, waits = True, []
    client = GitHubClient("t", transport=httpx.MockTransport(fake_github), sleep=waits.append)
    items = list(github_items("a/b", client))
    assert [(k, key) for k, key, _ in items] == [("issue", "1"), ("issue", "2"), ("pull", "3")]
    assert items[0][2]["body"] == "from [EMAIL]"
    assert items[2][2] == {"number": 3, "merge_sha": "abc", "closes": [1]}
    assert waits == [7.0]


def test_github_issue_links_through_commit_and_pull(loaded):
    conn, rid, project = loaded
    issue = {"title": "t", "body": "b", "created_at": "2024-01-01T00:00:00Z"}
    pipeline.stage(conn, rid, [
        ("issue", "20", {**issue, "number": 20}), ("issue", "30", {**issue, "number": 30}),
        ("pull", "31", {"number": 31, "merge_sha": project.first, "closes": [30]})])
    pipeline.run_workers(URL, rid)
    assert rows(conn, """SELECT b.number, f.sha FROM bug_fix_links JOIN bugs b ON b.id = bug_id
                         JOIN fixes f ON f.id = fix_id WHERE source = 'github_issue' ORDER BY 1""") == [
        (20, project.second), (30, project.first)]
