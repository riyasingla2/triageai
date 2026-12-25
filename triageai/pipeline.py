"""Extract -> stage/queue -> clean tables. Every step is safe to run again."""
import hashlib
import json
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from importlib.resources import files

import psycopg
from psycopg.types.json import Jsonb

MAX_ATTEMPTS = 3


def init_db(conn: psycopg.Connection) -> None:
    conn.execute(files("triageai").joinpath("schema.sql").read_text())
    conn.commit()


def repo_id(conn: psycopg.Connection, slug: str) -> int:
    conn.execute("INSERT INTO repos (slug) VALUES (%s) ON CONFLICT DO NOTHING", (slug,))
    return conn.execute("SELECT id FROM repos WHERE slug = %s", (slug,)).fetchone()[0]


def stage(conn: psycopg.Connection, rid: int, items: Iterable[tuple[str, str, dict]]) -> int:
    """Queue new or changed items; unchanged ones are left alone. Returns how many were queued."""
    queued = 0
    for kind, key, payload in items:
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        queued += conn.execute(
            """INSERT INTO raw_items (repo_id, kind, source_key, payload, payload_hash)
               VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT (repo_id, kind, source_key) DO UPDATE
                  SET payload = EXCLUDED.payload, payload_hash = EXCLUDED.payload_hash,
                      status = 'pending', attempts = 0, last_error = NULL
                WHERE raw_items.payload_hash <> EXCLUDED.payload_hash""",
            (rid, kind, key, Jsonb(payload), digest),
        ).rowcount
    conn.commit()
    return queued


def _load_fix(conn, rid: int, p: dict) -> None:
    fix_id = conn.execute(
        """INSERT INTO fixes (repo_id, sha, base_sha, seq, committed_at, subject)
           VALUES (%s, %s, %s, %s, %s, %s)
           ON CONFLICT (repo_id, sha) DO UPDATE
              SET base_sha = EXCLUDED.base_sha, seq = EXCLUDED.seq,
                  committed_at = EXCLUDED.committed_at, subject = EXCLUDED.subject
           RETURNING id""",
        (rid, p["sha"], p["base_sha"], p["seq"], p["committed_at"], p["subject"]),
    ).fetchone()[0]
    conn.execute("DELETE FROM fix_files WHERE fix_id = %s", (fix_id,))
    conn.execute("DELETE FROM fix_closes WHERE fix_id = %s", (fix_id,))
    conn.execute(
        "DELETE FROM bugs WHERE repo_id = %s AND source = 'changelog' AND origin_sha = %s", (rid, p["sha"])
    )
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO fix_files (fix_id, path, status, old_path) VALUES (%s, %s, %s, %s)",
            [(fix_id, f["path"], f["status"], f["old_path"]) for f in p["files"]],
        )
        cur.executemany("INSERT INTO fix_closes VALUES (%s, %s)", [(fix_id, n) for n in p["closes"]])
        cur.executemany(
            """INSERT INTO bugs (repo_id, source, number, origin_sha, title, body, created_at)
               VALUES (%s, 'changelog', %s, %s, %s, %s, %s)""",
            [
                (rid, e["number"], p["sha"], e["text"].split("\n", 1)[0][:300], e["text"], p["committed_at"])
                for e in p["changelog"] if e["text"].strip()
            ],
        )


def _load_issue(conn, rid: int, p: dict) -> None:
    conn.execute(
        """INSERT INTO bugs (repo_id, source, number, title, body, created_at)
           VALUES (%s, 'github_issue', %s, %s, %s, %s)
           ON CONFLICT (repo_id, source, number, origin_sha) DO UPDATE
              SET title = EXCLUDED.title, body = EXCLUDED.body, created_at = EXCLUDED.created_at""",
        (rid, p["number"], p["title"], p["body"], p["created_at"]),
    )


def _load_pull(conn, rid: int, p: dict) -> None:
    conn.execute("DELETE FROM pull_closes WHERE repo_id = %s AND pull_number = %s", (rid, p["number"]))
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO pull_closes VALUES (%s, %s, %s, %s)",
            [(rid, p["number"], p["merge_sha"], n) for n in p["closes"]],
        )


_LOADERS = {"fix": _load_fix, "issue": _load_issue, "pull": _load_pull}


def work_one(conn: psycopg.Connection, rid: int) -> bool:
    """Process one queued item. Returns False when nothing is left to claim."""
    with conn.transaction():
        row = conn.execute(
            """SELECT id, kind, payload FROM raw_items
                WHERE repo_id = %s AND status = 'pending'
                ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED""",
            (rid,),
        ).fetchone()
        if row is None:
            return False
        item_id, kind, payload = row
        try:
            with conn.transaction():  # savepoint: a bad item leaves no partial rows
                _LOADERS[kind](conn, rid, payload)
        except (psycopg.DataError, psycopg.IntegrityError, KeyError, TypeError, ValueError) as exc:
            conn.execute(
                """UPDATE raw_items
                      SET attempts = attempts + 1, last_error = %s,
                          status = CASE WHEN attempts + 1 >= %s THEN 'failed' ELSE 'pending' END
                    WHERE id = %s""",
                (f"{type(exc).__name__}: {exc}"[:500], MAX_ATTEMPTS, item_id),
            )
        else:
            conn.execute(
                "UPDATE raw_items SET status = 'done', attempts = attempts + 1, last_error = NULL WHERE id = %s",
                (item_id,),
            )
    return True


def run_workers(database_url: str, rid: int, workers: int = 4) -> None:
    def loop(_):
        with psycopg.connect(database_url, autocommit=True) as conn:
            while work_one(conn, rid):
                pass

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(loop, range(workers)))
