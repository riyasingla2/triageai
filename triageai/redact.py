"""Remove personal data and secrets before text is stored or sent to a model.

Pattern-based: it catches emails, @mentions, common token formats and home
directories. It cannot recognise a person's name written as plain text.
"""
import re

_SECRETS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S),
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
]
_ASSIGNED = re.compile(
    r"(?i)\b((?:api[_-]?key|secret|password|passwd|access[_-]?token)[\"']?\s*[:=]\s*)([\"']?)[^\s\"']{8,}\2"
)
_URL_CREDENTIALS = re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^\s/:@]+:[^\s/@]+@", re.I)
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_RST_USER = re.compile(r":user:`[^`]*`")
_HOME = re.compile(r"((?:/home/|/Users/|[A-Za-z]:\\+Users\\+))[^/\\\s\"':]+")
_BRANCH_OWNER = re.compile(r"(Merge pull request #\d+ from )[^/\s]+/")
_CODE = re.compile(r"(```.*?(?:```|\Z)|`[^`\n]+`)", re.S)
_DECORATORS = "property|staticmethod|classmethod|overload|dataclass|contextmanager|final|override|wraps"
_MENTION = re.compile(rf"(?<![\w.`/])@(?!(?:{_DECORATORS})\b)[A-Za-z0-9][A-Za-z0-9-]*(?![\w.(/-])")


def redact(text: str | None) -> str:
    if not text:
        return ""
    text = text.replace("\x00", "")  # PostgreSQL text cannot hold NUL
    for pattern in _SECRETS:
        text = pattern.sub("[SECRET]", text)
    text = _ASSIGNED.sub(r"\1[SECRET]", text)
    text = _URL_CREDENTIALS.sub(r"\1[SECRET]@", text)
    text = _EMAIL.sub("[EMAIL]", text)
    text = _RST_USER.sub("[USER]", text)
    text = _HOME.sub(r"\1[USER]", text)
    text = _BRANCH_OWNER.sub(r"\1[USER]/", text)
    # Leave code alone here: "@fixture" in code is a decorator, not a person.
    parts = _CODE.split(text)
    parts[::2] = [_MENTION.sub("[USER]", p) for p in parts[::2]]
    return "".join(parts)
