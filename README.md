# TriageAI

Give it a bug report. It suggests which source files to look at, shows similar bugs that were fixed
before, and drafts a reply with its evidence. A person approves or rejects each suggestion, and nothing
is ever posted to GitHub.

```mermaid
flowchart LR
  G[git history] --> R[redact]
  H[GitHub API] --> R
  R --> Q[(raw_items: staging + queue)]
  Q --> W[parallel workers]
  W --> D[(bugs, fixes, files)]
  D --> S[code search + bug-fix-file graph]
  S --> A[agent: search or LLM mode]
  A --> P[person approves or rejects]
```

## Results

### Real GitHub issues (main result)

Test set: the 100 most recently fixed usable pytest issues. Weights were chosen on the 100 before those,
and the test set was run once. Each issue is searched against the code as it was just before its fix,
using only earlier fixes. Brackets are 95% bootstrap intervals.

| System | Hit@1 | Hit@5 | Recall@5 | MRR |
|---|---|---|---|---|
| code search (BM25 baseline) | 0.57 [0.47, 0.67] | 0.80 [0.72, 0.88] | 0.72 [0.64, 0.80] | 0.68 [0.61, 0.76] |
| most-fixed files (no bug text) | 0.03 [0.00, 0.07] | 0.37 [0.28, 0.46] | 0.29 [0.21, 0.38] | 0.19 [0.15, 0.24] |
| graph only | 0.32 [0.23, 0.41] | 0.62 [0.52, 0.71] | 0.55 [0.46, 0.64] | 0.46 [0.38, 0.54] |
| hybrid (weights tuned on dev) | 0.55 [0.45, 0.65] | 0.84 [0.76, 0.91] | 0.76 [0.68, 0.83] | 0.68 [0.60, 0.75] |
| **hybrid minus baseline** | -0.02 [-0.10, +0.06] | +0.04 [+0.01, +0.08] | +0.04 [+0.00, +0.08] | -0.00 [-0.05, +0.04] |

- With the graph, a correct file is in the top 5 for **84% of issues, against 80%** for code search alone.
- It does **not** improve the first suggestion (55% against 57%, well within noise).
- So the graph helps build a better shortlist, not a better single guess.
- Four measures were compared without naming a main one in advance, so treat the small gain with care.
- Some of these issues are feature requests, and an issue's text may have been edited after the fix.
- LLM mode has not been evaluated. The tables are search mode only.

### Changelog descriptions (easier)

The same test using pytest's own changelog entries as the bug text, for fixes from June 26 to
December 24, 2026. These are written alongside the fix, and 34 of 100 name the fixed file's module, so the
scores are higher than a real user's report would get.

| System | Hit@1 | Hit@5 | Recall@5 | MRR |
|---|---|---|---|---|
| code search (BM25 baseline) | 0.69 [0.60, 0.78] | 0.91 [0.85, 0.96] | 0.86 [0.79, 0.91] | 0.78 [0.71, 0.85] |
| most-fixed files (no bug text) | 0.10 [0.05, 0.16] | 0.33 [0.24, 0.42] | 0.26 [0.18, 0.34] | 0.21 [0.16, 0.27] |
| graph only | 0.53 [0.43, 0.63] | 0.82 [0.74, 0.89] | 0.76 [0.68, 0.83] | 0.66 [0.58, 0.74] |
| hybrid (weights tuned on dev) | 0.75 [0.66, 0.83] | 0.92 [0.86, 0.97] | 0.88 [0.82, 0.93] | 0.83 [0.76, 0.89] |
| **hybrid minus baseline** | +0.06 [+0.00, +0.13] | +0.01 [+0.00, +0.03] | +0.02 [+0.00, +0.05] | +0.04 [+0.01, +0.08] |

## Run it

You need Docker and git. The clone must have its full history (no `--depth`).

```bash
git clone https://github.com/pytest-dev/pytest data/pytest
docker compose up -d --build
docker compose exec api python -m triageai ingest
docker compose exec api python -m triageai triage "tmp_path fails when username has a backslash"
docker compose exec api python -m triageai decide 1 approve
docker compose exec api python -m triageai evaluate
```

The API is at http://localhost:8000/docs. It has no login, so it only listens on your own machine.

**GitHub issues.** Create a fine-grained token with read-only public access, set `GITHUB_TOKEN` in a
`.env` file (git ignores it), run `docker compose up -d` again, then:

```bash
docker compose exec api python -m triageai ingest --github
docker compose exec api python -m triageai evaluate --source github_issue --dev-only
```

Use `--dev-only` while changing anything, and run the test set once at the end. This set contains every
closed issue linked to a fix, including some feature requests. The **evaluate** workflow in the Actions tab
runs the same thing on GitHub, with no token to set up.

**LLM mode.** Add `--llm`. It uses Ollama on your machine by default (`ollama pull qwen2.5:7b`). Set
`LLM_BASE_URL`, `LLM_MODEL` and `LLM_API_KEY` for another OpenAI-compatible service. On Linux, Ollama must
listen on more than localhost for Docker to reach it. If the model fails, you get the search result and a
`fallback_reason`.

**Without Docker.** `pip install -e ".[dev]"`, then set `DATABASE_URL` and `TRIAGE_REPO_PATH`.

## Tests

```bash
docker compose exec db createdb -U triage triage_test
pip install -e ".[dev]"
ruff check . && pytest
```

## Design choices

- **Leak-free by position, not date.** Commit dates can run backwards, so "known at the time" uses a
  commit's place in the main-line history.
- **PostgreSQL as the queue.** Workers claim rows with `FOR UPDATE SKIP LOCKED`. Items are hashed, so a
  rerun only processes changes, and a bad item is retried 3 times without blocking the others.
- **The model's answer is checked.** It can only name files and cite evidence that its tools returned. Its
  tools are read-only, which limits what a malicious bug report could make it do.

## Limits

- Redaction uses patterns: emails, @mentions, common tokens, home folders. It misses names in plain text.
- It suggests existing Python files under `src/` or `_pytest/` only. Change `TRIAGE_SOURCE_PREFIXES` for
  another layout.
- Each request rebuilds the search index. That is fine for one project this size, not for heavy traffic.
- Tested on one repository.

Built with AI coding assistance.
