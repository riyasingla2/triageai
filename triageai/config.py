import os

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://triage:triage@localhost:5432/triage")
REPO_SLUG = os.environ.get("TRIAGE_REPO", "pytest-dev/pytest")
REPO_PATH = os.environ.get("TRIAGE_REPO_PATH", "data/pytest")
# Only these Python files can be suggested as fix locations.
SOURCE_PREFIXES = tuple(
    p for p in os.environ.get("TRIAGE_SOURCE_PREFIXES", "src/,_pytest/").split(",") if p
)
# A commit touching more source files than this is a refactor or branch merge, not one bug's fix.
MAX_FIX_FILES = 10


def is_source(path: str) -> bool:
    return path.endswith(".py") and path.startswith(SOURCE_PREFIXES)
