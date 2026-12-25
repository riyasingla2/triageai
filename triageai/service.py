"""Shared by the API and the command line."""
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .agent import LLM, Agent
from .gitrepo import GitRepo
from .ranker import CodeIndex, History, Ranker
from .redact import redact


class NotReady(RuntimeError):
    pass


def current_position(conn, rid: int, repo: GitRepo) -> tuple[str, int]:
    """The clone's HEAD, and the sequence number just after it."""
    head = repo.head()
    row = conn.execute("SELECT seq FROM fixes WHERE repo_id = %s AND sha = %s", (rid, head)).fetchone()
    if row is None:
        raise NotReady("The clone's current commit is not loaded. Run: python -m triageai ingest")
    return head, row[0] + 1


def triage(conn, rid: int, repo: GitRepo, title: str, body: str, use_llm: bool) -> dict:
    sha, seq = current_position(conn, rid, repo)
    agent = Agent(Ranker(History(conn, rid), CodeIndex(repo)), LLM.from_env() if use_llm else None)
    result = agent.triage(title, body, sha, seq)
    new_id = conn.execute(
        "INSERT INTO triages (repo_id, title, body, result) VALUES (%s, %s, %s, %s) RETURNING id",
        (rid, redact(title), redact(body), Jsonb(result)),
    ).fetchone()[0]
    conn.commit()
    return get(conn, rid, new_id)


def get(conn, rid: int, triage_id: int) -> dict | None:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            """SELECT id, title, body, result, status, created_at, decided_at
                 FROM triages WHERE repo_id = %s AND id = %s""", (rid, triage_id)).fetchone()


def decide(conn, rid: int, triage_id: int, approve: bool) -> bool:
    """Record a person's decision once. Returns False if it was already decided or doesn't exist."""
    changed = conn.execute(
        """UPDATE triages SET status = %s, decided_at = now()
            WHERE repo_id = %s AND id = %s AND status = 'proposed'""",
        ("approved" if approve else "rejected", rid, triage_id),
    ).rowcount
    conn.commit()
    return changed == 1


def stats(conn: psycopg.Connection, rid: int) -> dict:
    with conn.cursor(row_factory=dict_row) as cur:
        queue = cur.execute(
            "SELECT status, count(*) AS items FROM raw_items WHERE repo_id = %s GROUP BY 1 ORDER BY 1", (rid,)
        ).fetchall()
        hot = cur.execute(
            """SELECT ff.path, count(DISTINCT l.bug_id) AS bugs,
                      rank() OVER (ORDER BY count(DISTINCT l.bug_id) DESC) AS rank
                 FROM bug_fix_links l
                 JOIN bugs b ON b.id = l.bug_id
                 JOIN fix_files ff ON ff.fix_id = l.fix_id
                WHERE b.repo_id = %s AND ff.path LIKE '%%.py' AND ff.path !~ '(^|/)(testing|tests?)/'
                GROUP BY ff.path ORDER BY bugs DESC, ff.path LIMIT 10""", (rid,)).fetchall()
        decisions = cur.execute(
            "SELECT status, count(*) AS triages FROM triages WHERE repo_id = %s GROUP BY 1 ORDER BY 1", (rid,)
        ).fetchall()
    return {"queue": queue, "most_fixed_files": hot, "triages": decisions}
