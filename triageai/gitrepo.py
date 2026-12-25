"""Read-only access to a local git clone."""
import re
import subprocess
from collections.abc import Iterator

_CLOSES = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+#(\d+)\b", re.I)
_CHANGELOG = re.compile(r"^changelog/(\d+)\.bugfix(?:\.\d+)?(?:\.rst)?$")
_HEX = re.compile(r"^[0-9a-f]{40}$")


def closes(text: str) -> list[int]:
    """Issue numbers that a commit or pull request says it closes."""
    return sorted({n for n in map(int, _CLOSES.findall(text or "")) if n < 2**31})


class GitRepo:
    def __init__(self, path: str):
        self.path = str(path)

    def _git(self, *args: str) -> bytes:
        return subprocess.run(
            ["git", "-c", "core.quotepath=off", "-C", self.path, *args],
            check=True, capture_output=True,
        ).stdout

    def head(self) -> str:
        return self._git("rev-parse", "HEAD").decode().strip()

    def is_shallow(self) -> bool:
        return self._git("rev-parse", "--is-shallow-repository").strip() == b"true"

    def tree(self, sha: str) -> dict[str, str]:
        """path -> blob id for every regular file at a commit."""
        if not _HEX.match(sha):
            raise ValueError(f"not a commit id: {sha!r}")
        out = {}
        for entry in self._git("ls-tree", "-r", "-z", sha).split(b"\0"):
            if entry:
                meta, path = entry.split(b"\t", 1)
                mode, _, blob = meta.decode().split()
                if mode.startswith("100"):
                    out[path.decode("utf-8", "replace")] = blob
        return out

    def blobs(self, ids: list[str]) -> dict[str, str]:
        """Text of several blobs, in one git process."""
        if not ids:
            return {}
        raw = subprocess.run(
            ["git", "-C", self.path, "cat-file", "--batch"],
            input="\n".join(ids).encode() + b"\n", check=True, capture_output=True,
        ).stdout
        out, pos = {}, 0
        for blob in ids:
            end = raw.index(b"\n", pos)
            header = raw[pos:end].split()
            if len(header) != 3:
                raise ValueError(f"git object {blob} is missing")
            size = int(header[2])
            out[blob] = raw[end + 1 : end + 1 + size].decode("utf-8", "replace")
            pos = end + 1 + size + 1
        return out

    def commits(self) -> Iterator[dict]:
        """Main-line commits, oldest first. A merge is compared with its first parent."""
        log = self._git(
            "log", "--first-parent", "--diff-merges=first-parent", "--reverse", "-M",
            "--name-status", "--format=%x1e%H%x1f%P%x1f%cI%x1f%B%x1f", "HEAD",
        ).decode("utf-8", "replace")
        for seq, record in enumerate(log.split("\x1e")[1:]):
            head, names = record.rsplit("\x1f", 1)
            sha, parents, date, message = head.split("\x1f", 3)
            files = []
            for line in names.splitlines():
                if line:
                    status, *paths = line.split("\t")
                    files.append({
                        "status": status[0], "path": paths[-1],
                        "old_path": paths[0] if len(paths) == 2 else None,
                    })
            yield {
                "seq": seq, "sha": sha, "base_sha": parents.split()[0] if parents else None,
                "committed_at": date, "message": message.strip(), "files": files,
                "changelog": [
                    {"number": int(m[1]), "path": f["path"]}
                    for f in files if f["status"] == "A" and (m := _CHANGELOG.match(f["path"]))
                ],
            }
