"""Time-split evaluation: tune on older bugs, then score the newest ones once."""
import json
import random
from pathlib import Path

import psycopg

from .config import MAX_FIX_FILES, is_source
from .ranker import Ranker, combine
from .search import ranked

GRID = [
    {"code": 1.0, "graph": g, "prior": p}
    for g in (0.0, 0.25, 0.5, 1.0, 2.0) for p in (0.0, 0.1, 0.25, 0.5, 1.0)
]
SINGLE = {
    "code search (BM25 baseline)": {"code": 1.0},
    "most-fixed files (no bug text)": {"prior": 1.0},
    "graph only": {"graph": 1.0},
}
HYBRID = "hybrid (weights tuned on dev)"
BASELINE = "code search (BM25 baseline)"


def load_cases(conn: psycopg.Connection, rid: int, source: str) -> tuple[list[dict], dict]:
    """One case per fix: the bug's text, and the existing source files its first fix changed."""
    rows = conn.execute(
        """SELECT DISTINCT ON (b.number) b.number, b.title, b.body, f.id, f.sha, f.base_sha, f.seq
             FROM bugs b JOIN bug_fix_links l ON l.bug_id = b.id JOIN fixes f ON f.id = l.fix_id
            WHERE b.repo_id = %s AND b.source = %s ORDER BY b.number, f.seq, b.id""",
        (rid, source),
    ).fetchall()
    cases, seen = [], set()
    skipped = {"same fix as another bug": 0, "bulk change": 0, "no existing source file changed": 0}
    for number, title, body, fix_id, sha, base, seq in sorted(rows, key=lambda r: (r[6], r[0])):
        if sha in seen:
            skipped["same fix as another bug"] += 1
            continue
        seen.add(sha)
        changed = [
            old or path for path, old, status in conn.execute(
                "SELECT path, old_path, status FROM fix_files WHERE fix_id = %s", (fix_id,))
            if status in "MRD" and is_source(old or path)
        ]
        if len(changed) > MAX_FIX_FILES:
            skipped["bulk change"] += 1
        elif not changed or base is None:
            skipped["no existing source file changed"] += 1
        else:
            text = body if source == "changelog" else f"{title}\n{body}"
            cases.append({"number": number, "text": text, "sha": sha, "base": base, "seq": seq,
                          "truth": sorted(changed)})
    return cases, skipped


def score(ranking: list[str], truth: list[str]) -> dict[str, float]:
    ranks = [ranking.index(t) + 1 for t in truth if t in ranking]
    best = min(ranks, default=0)
    return {
        "hit@1": float(best == 1), "hit@5": float(0 < best <= 5),
        "recall@5": sum(r <= 5 for r in ranks) / len(truth),
        "mrr": 1 / best if best else 0.0,
    }


def mean(values: list[float]) -> float:
    return sum(values) / len(values)


def bootstrap(values: list[float], seed: int = 0, rounds: int = 10_000) -> list[float]:
    """95% percentile interval for a mean, resampling bugs."""
    rng = random.Random(seed)
    means = sorted(mean(rng.choices(values, k=len(values))) for _ in range(rounds))
    return [means[int(0.025 * rounds)], means[int(0.975 * rounds) - 1]]


def run(cases: list[dict], ranker: Ranker) -> list[dict]:
    return [ranker.signals(c["text"], c["base"], c["seq"], exclude_number=c["number"]) for c in cases]


def scores_for(cases, signals, weights) -> list[dict]:
    return [score(ranked(combine(s, weights)), c["truth"]) for c, s in zip(cases, signals, strict=True)]


def tune(cases, signals) -> tuple[dict, float]:
    """Best mean reciprocal rank; ties go to the earlier, simpler grid entry."""
    results = [(mean([s["mrr"] for s in scores_for(cases, signals, w)]), w) for w in GRID]
    best = max(r[0] for r in results)
    return next(w for m, w in results if m == best), best


def evaluate(conn, rid: int, ranker: Ranker, source: str, n_test: int = 100, n_dev: int = 100,
             dev_only: bool = False) -> dict:
    cases, skipped = load_cases(conn, rid, source)
    if len(cases) < n_test + n_dev:
        raise ValueError(f"Need {n_test + n_dev} usable bugs, found {len(cases)}. Lower --test/--dev.")
    dev, test = cases[-(n_test + n_dev):-n_test], cases[-n_test:]
    dev_signals = run(dev, ranker)
    weights, dev_mrr = tune(dev, dev_signals)
    report = {"source": source, "usable_bugs": len(cases), "skipped": skipped,
              "weights": weights, "dev": {"n": len(dev), "mrr": dev_mrr}}
    chosen = (dev, dev_signals) if dev_only else (test, run(test, ranker))
    systems = {**SINGLE, HYBRID: weights}
    per_case = {name: scores_for(*chosen, w) for name, w in systems.items()}
    metrics = list(per_case[HYBRID][0])
    report["split"] = "dev" if dev_only else "test"
    report["n"] = len(chosen[0])
    report["files_to_choose_from"] = mean([len(ranker.code.at(c["base"])) for c in chosen[0]])
    report["systems"] = {
        name: {m: {"mean": mean([s[m] for s in rows]), "ci95": bootstrap([s[m] for s in rows])} for m in metrics}
        for name, rows in per_case.items()
    }
    report["hybrid_minus_baseline"] = {}
    for m in metrics:
        diff = [a[m] - b[m] for a, b in zip(per_case[HYBRID], per_case[BASELINE], strict=True)]
        report["hybrid_minus_baseline"][m] = {"mean": mean(diff), "ci95": bootstrap(diff)}
    report["cases"] = [
        {"bug": c["number"], "fix": c["sha"], "truth": c["truth"],
         "top5": ranked(combine(s, weights))[:5]} for c, s in zip(*chosen, strict=True)
    ]
    return report


def markdown(report: dict) -> str:
    rows = ["| System | Hit@1 | Hit@5 | Recall@5 | MRR |", "|---|---|---|---|---|"]
    for name, m in report["systems"].items():
        cells = [f"{m[k]['mean']:.2f} [{m[k]['ci95'][0]:.2f}, {m[k]['ci95'][1]:.2f}]"
                 for k in ("hit@1", "hit@5", "recall@5", "mrr")]
        rows.append(f"| {name} | " + " | ".join(cells) + " |")
    d = report["hybrid_minus_baseline"]
    rows.append("| **hybrid minus baseline** | " + " | ".join(
        f"{d[k]['mean']:+.2f} [{d[k]['ci95'][0]:+.2f}, {d[k]['ci95'][1]:+.2f}]"
        for k in ("hit@1", "hit@5", "recall@5", "mrr")) + " |")
    return "\n".join(rows)


def save(report: dict, folder: str) -> Path:
    path = Path(folder) / f"{report['source']}_{report['split']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2) + "\n")
    path.with_suffix(".md").write_text(markdown(report) + "\n")
    return path
