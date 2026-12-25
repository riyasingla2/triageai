CREATE TABLE IF NOT EXISTS repos (
    id   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE
);

-- Staging table and work queue in one. Workers claim rows with SKIP LOCKED.
-- Payloads are redacted before they are written here.
CREATE TABLE IF NOT EXISTS raw_items (
    id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    repo_id      BIGINT NOT NULL REFERENCES repos ON DELETE CASCADE,
    kind         TEXT NOT NULL CHECK (kind IN ('fix', 'issue', 'pull')),
    source_key   TEXT NOT NULL,
    payload      JSONB NOT NULL,
    payload_hash TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'done', 'failed')),
    attempts     INT NOT NULL DEFAULT 0,
    last_error   TEXT,
    UNIQUE (repo_id, kind, source_key)
);
CREATE INDEX IF NOT EXISTS raw_items_pending ON raw_items (repo_id, id) WHERE status = 'pending';

-- One row per commit on the main line. seq is its position in that history,
-- which is safer for "what was known then" than commit dates.
CREATE TABLE IF NOT EXISTS fixes (
    id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    repo_id      BIGINT NOT NULL REFERENCES repos ON DELETE CASCADE,
    sha          TEXT NOT NULL,
    base_sha     TEXT,
    seq          INT NOT NULL,
    committed_at TIMESTAMPTZ NOT NULL,
    subject      TEXT NOT NULL,
    UNIQUE (repo_id, sha)
);

CREATE TABLE IF NOT EXISTS fix_files (
    fix_id   BIGINT NOT NULL REFERENCES fixes ON DELETE CASCADE,
    path     TEXT NOT NULL,
    status   TEXT NOT NULL,
    old_path TEXT,
    PRIMARY KEY (fix_id, path)
);
CREATE INDEX IF NOT EXISTS fix_files_path ON fix_files (path);

CREATE TABLE IF NOT EXISTS bugs (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    repo_id    BIGINT NOT NULL REFERENCES repos ON DELETE CASCADE,
    source     TEXT NOT NULL CHECK (source IN ('changelog', 'github_issue')),
    number     INT NOT NULL,
    origin_sha TEXT NOT NULL DEFAULT '',   -- changelog only: the commit that added it
    title      TEXT NOT NULL,
    body       TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    UNIQUE (repo_id, source, number, origin_sha)
);

-- Links are stored by number/sha, so items can be processed in any order.
CREATE TABLE IF NOT EXISTS fix_closes (
    fix_id     BIGINT NOT NULL REFERENCES fixes ON DELETE CASCADE,
    bug_number INT NOT NULL,
    PRIMARY KEY (fix_id, bug_number)
);
CREATE TABLE IF NOT EXISTS pull_closes (
    repo_id     BIGINT NOT NULL REFERENCES repos ON DELETE CASCADE,
    pull_number INT NOT NULL,
    merge_sha   TEXT NOT NULL,
    bug_number  INT NOT NULL,
    PRIMARY KEY (repo_id, pull_number, bug_number)
);

-- The graph's bug -> fix edges; fix_files holds the fix -> file edges.
CREATE OR REPLACE VIEW bug_fix_links AS
    SELECT b.id AS bug_id, f.id AS fix_id
      FROM bugs b JOIN fixes f ON f.repo_id = b.repo_id AND f.sha = b.origin_sha
     WHERE b.source = 'changelog'
    UNION
    SELECT b.id, f.id
      FROM bugs b
      JOIN fix_closes c ON c.bug_number = b.number
      JOIN fixes f ON f.id = c.fix_id AND f.repo_id = b.repo_id
     WHERE b.source = 'github_issue'
    UNION
    SELECT b.id, f.id
      FROM bugs b
      JOIN pull_closes p ON p.repo_id = b.repo_id AND p.bug_number = b.number
      JOIN fixes f ON f.repo_id = b.repo_id AND f.sha = p.merge_sha
     WHERE b.source = 'github_issue';

CREATE TABLE IF NOT EXISTS triages (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    repo_id    BIGINT NOT NULL REFERENCES repos ON DELETE CASCADE,
    title      TEXT NOT NULL,
    body       TEXT NOT NULL,
    result     JSONB NOT NULL,
    status     TEXT NOT NULL DEFAULT 'proposed'
               CHECK (status IN ('proposed', 'approved', 'rejected')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at TIMESTAMPTZ
);
