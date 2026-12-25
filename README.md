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

Test set: the 100 most recent usable pytest bug fixes (June 26 to December 24, 2026). Weights were
chosen on the 100 fixes before those. Each bug is searched against the code as it was just before its
fix, using only earlier fixes, with about 81 files to choose from. Brackets are 95% bootstrap intervals.

| System | Hit@1 | Hit@5 | Recall@5 | MRR |
|---|---|---|---|---|
| code search (BM25 baseline) | 0.69 [0.60, 0.78] | 0.91 [0.85, 0.96] | 0.86 [0.79, 0.91] | 0.78 [0.71, 0.85] |
| most-fixed files (no bug text) | 0.10 [0.05, 0.16] | 0.33 [0.24, 0.42] | 0.26 [0.18, 0.34] | 0.21 [0.16, 0.27] |
| graph only | 0.53 [0.43, 0.63] | 0.82 [0.74, 0.89] | 0.76 [0.68, 0.83] | 0.66 [0.58, 0.74] |
| hybrid (weights tuned on dev) | 0.75 [0.66, 0.83] | 0.92 [0.86, 0.97] | 0.88 [0.82, 0.93] | 0.83 [0.76, 0.89] |
| **hybrid minus baseline** | +0.06 [+0.00, +0.13] | +0.01 [+0.00, +0.03] | +0.02 [+0.00, +0.05] | +0.04 [+0.01, +0.08] |

- Adding the graph improves average ranking slightly (MRR +0.04). Hit@5 barely changes, because plain
  code search is already strong here.
- **These numbers are probably optimistic.** The bug text is pytest's changelog entry, written alongside
  the fix. It is cleaner than a user's report, and in 34 of 100 cases it names the fixed file's module.
  Hit@1 is 0.88 on those 34 and 0.68 on the other 66.
- LLM mode has not been evaluated. The table is search mode only.

Next: rerun on real issue text with `ingest --github` and `evaluate --source github_issue`.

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
docker compose exec api python -m triageai ingest --github --limit 3000
docker compose exec api python -m triageai evaluate --source github_issue --dev-only
```

Use `--dev-only` while changing anything, and run the test set once at the end. This set contains every
closed issue linked to a fix, including some feature requests. If it finds too few, raise `--limit`.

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
