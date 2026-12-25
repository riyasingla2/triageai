import os
import subprocess

import psycopg
import pytest

from triageai import pipeline
from triageai.gitrepo import GitRepo
from triageai.ranker import CodeIndex, History, Ranker
from triageai.sources import git_items

URL = os.environ.get("TEST_DATABASE_URL", "postgresql://triage:triage@localhost:5432/triage_test")


@pytest.fixture
def conn():
    if not psycopg.conninfo.conninfo_to_dict(URL).get("dbname", "").endswith("_test"):
        pytest.exit("TEST_DATABASE_URL must name a database ending in _test: the tests wipe it")
    with psycopg.connect(URL) as c:
        c.execute("DROP SCHEMA public CASCADE")
        c.execute("CREATE SCHEMA public")
        pipeline.init_db(c)
        yield c


class Project:
    """A tiny git project whose bugs have known fixes."""

    def __init__(self, path):
        self.path, self.day = path, 0
        self.git("init", "-q", "-b", "main")

    def git(self, *args):
        env = {**os.environ, "GIT_AUTHOR_NAME": "Zed Person", "GIT_AUTHOR_EMAIL": "zed@example.com",
               "GIT_COMMITTER_NAME": "Zed Person", "GIT_COMMITTER_EMAIL": "zed@example.com",
               "GIT_AUTHOR_DATE": f"2024-01-{self.day + 1:02d}T00:00:00Z",
               "GIT_COMMITTER_DATE": f"2024-01-{self.day + 1:02d}T00:00:00Z"}
        return subprocess.run(["git", "-C", str(self.path), *args], check=True, capture_output=True,
                              text=True, env=env).stdout.strip()

    def commit(self, message, files):
        for name, text in files.items():
            target = self.path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        self.day += 1
        return self.git("rev-parse", "HEAD")


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path)
    p.commit("start", {
        "src/parser.py": "def parse_header(line):\n    return line\n",
        "src/cache.py": "def load_cache(folder):\n    return folder\n",
        "src/printer.py": "def show(colour):\n    return colour\n",
        "testing/test_all.py": "def test(): pass\n"})
    p.first = p.commit("Fix header (#11)", {
        "src/parser.py": "def parse_header(line):\n    return line.strip()\n",
        "changelog/10.bugfix.rst": "Trailing spaces broke headers -- by :user:`zed`."})
    p.second = p.commit("Fix cache\n\nCloses #20", {
        "src/cache.py": "def load_cache(folder):\n    return str(folder)\n",
        "changelog/20.bugfix.rst": "Unicode folders crashed the cache."})
    return p


@pytest.fixture
def loaded(conn, project):
    rid = pipeline.repo_id(conn, "acme/app")
    pipeline.stage(conn, rid, git_items(GitRepo(project.path)))
    pipeline.run_workers(URL, rid, 3)
    return conn, rid, project


@pytest.fixture
def ranker(loaded):
    conn, rid, project = loaded
    return Ranker(History(conn, rid), CodeIndex(GitRepo(project.path)))
