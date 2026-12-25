import argparse
import json
import sys

import psycopg

from . import config, evaluate, pipeline, service
from .gitrepo import GitRepo
from .ranker import CodeIndex, History, Ranker
from .sources import git_items, github_items


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="triageai")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("ingest", help="load git history, and optionally GitHub issues")
    p.add_argument("--github", action="store_true", help="also fetch issues and pull requests (set GITHUB_TOKEN)")
    p.add_argument("--limit", type=int, help="newest N issues and N pull requests")
    p.add_argument("--workers", type=int, default=4)
    p = sub.add_parser("triage", help="triage one bug report")
    p.add_argument("title")
    p.add_argument("--body", default="")
    p.add_argument("--llm", action="store_true", help="use the model at LLM_BASE_URL")
    p = sub.add_parser("decide", help="approve or reject a triage")
    p.add_argument("id", type=int)
    p.add_argument("decision", choices=["approve", "reject"])
    p = sub.add_parser("evaluate", help="tune on older bugs, then test on the newest")
    p.add_argument("--source", choices=["changelog", "github_issue"], default="changelog")
    p.add_argument("--test", type=int, default=100)
    p.add_argument("--dev", type=int, default=100)
    p.add_argument("--dev-only", action="store_true", help="leave the test bugs untouched while developing")
    sub.add_parser("stats", help="queue, most-fixed files and decisions")
    args = parser.parse_args(argv)

    repo = GitRepo(config.REPO_PATH)
    with psycopg.connect(config.DATABASE_URL) as conn:
        pipeline.init_db(conn)
        rid = pipeline.repo_id(conn, config.REPO_SLUG)
        conn.commit()
        if args.command == "ingest":
            queued = pipeline.stage(conn, rid, git_items(repo))
            if args.github:
                queued += pipeline.stage(conn, rid, github_items(config.REPO_SLUG, limit=args.limit))
            pipeline.run_workers(config.DATABASE_URL, rid, args.workers)
            print(f"{queued} new or changed items")
            queue = service.stats(conn, rid)["queue"]
            print(json.dumps(queue))
            return int(any(q["status"] == "failed" for q in queue))
        if args.command == "triage":
            out = service.triage(conn, rid, repo, args.title, args.body, args.llm)
            print(json.dumps(out, indent=2, default=str))
        elif args.command == "decide":
            if not service.decide(conn, rid, args.id, args.decision == "approve"):
                print("No open triage with that id", file=sys.stderr)
                return 1
            print("Recorded")
        elif args.command == "evaluate":
            ranker = Ranker(History(conn, rid), CodeIndex(repo))
            report = evaluate.evaluate(conn, rid, ranker, args.source, args.test, args.dev, args.dev_only)
            path = evaluate.save(report, "results")
            print(evaluate.markdown(report))
            print(f"\nWeights from the tuning bugs: {report['weights']}\nSaved {path}")
        else:
            print(json.dumps(service.stats(conn, rid), indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (service.NotReady, ValueError) as exc:
        sys.exit(f"Error: {exc}")
    except psycopg.OperationalError as exc:
        sys.exit(f"Error: cannot reach the database. {exc}")
