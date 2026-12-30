"""Archive the board (.board/) to GitHub.

.board/ becomes its own git repo, separate from the project's history, with a (private by default) GitHub remote.
To use the archive elsewhere: `git clone <url> <project>/.board`.
"""

from __future__ import annotations
import os
import re
import subprocess
import threading
import time

from .store import Board

IGNORE = "worktrees/\n*.tmp\n.lock\n"  # worktrees are checkouts of the project, not board data
MAX_BYTES = 50 * 1024 * 1024  # GitHub rejects files over 100 MB; stop well before that
RISKY = re.compile(r"(^|/)(\.env.*|.*\.(pem|key|p12|pfx)|id_(rsa|ed25519).*|credentials.*|.*secret.*)$", re.I)
NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_lock = threading.Lock()


def _run(board: Board, *cmd, timeout=90) -> str:
    try:
        r = subprocess.run(cmd, cwd=board.dir, capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})  # fail instead of hanging on a login prompt
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"`{' '.join(cmd[:3])}` timed out after {timeout}s") from None
    except FileNotFoundError:
        raise RuntimeError(f"`{cmd[0]}` is not installed") from None
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip()[:500] or f"`{' '.join(cmd[:3])}` failed")
    return r.stdout


def _is_repo(board: Board) -> bool:
    return (board.dir / ".git").exists()


def _remote(board: Board) -> str:
    if not _is_repo(board):
        return ""
    r = subprocess.run(["git", "remote", "get-url", "origin"], cwd=board.dir, capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def _candidates(board: Board) -> list[str]:
    """Files that would go into the next archive commit."""
    if _is_repo(board):
        out = _run(board, "git", "status", "--porcelain", "-uall")
        return [line[3:].strip('"') for line in out.splitlines() if line[:2].strip() != "D"]
    found = []
    for dirpath, dirs, files in os.walk(board.dir):
        dirs[:] = [d for d in dirs if d not in ("worktrees", ".git")]
        found += [os.path.relpath(os.path.join(dirpath, f), board.dir) for f in files if not f.endswith(".tmp") and f != ".lock"]
    return sorted(found)


def default_repo_name(board: Board) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]", "-", board.root.name).strip("-.") or "project"
    return f"{base}-orca-pod-board"[:100]


def preview(board: Board) -> dict:
    files = _candidates(board)
    sizes = {f: (board.dir / f).stat().st_size for f in files if (board.dir / f).is_file()}
    return {
        "remote": _remote(board),
        "initialised": _is_repo(board),
        "files": files[:200], "total": len(files),
        "large": [f for f, n in sizes.items() if n > MAX_BYTES],
        "risky": [f for f in files if RISKY.search(f)],
        "default_repo": default_repo_name(board),
    }


def archive(board: Board, repo: str = "", visibility: str = "private") -> dict:
    """Commit every board change and push; creates the GitHub repo on first use. Blocking (network)."""
    if visibility not in ("private", "public"):
        raise ValueError("visibility must be private or public")
    repo = repo or default_repo_name(board)
    if not NAME.match(repo.split("/")[-1]) or repo.count("/") > 1:
        raise ValueError(f"bad repo name {repo!r}")
    if not _lock.acquire(blocking=False):
        raise ValueError("an archive is already running")
    try:
        info = preview(board)
        if info["large"]:
            raise ValueError("files over 50 MB can't be archived: " + ", ".join(info["large"][:5]))
        if not _is_repo(board):
            _run(board, "git", "init", "-q", "-b", "main")
        ignore = board.dir / ".gitignore"
        if not ignore.exists():
            ignore.write_text(IGNORE)
        _run(board, "git", "add", "-A")
        tasks = board.list()
        committed = bool(_run(board, "git", "status", "--porcelain").strip())
        if committed:
            done = sum(t["status"] == "done" for t in tasks)
            _run(board, "git", "commit", "-q", "-m",
                 f"Archive {time.strftime('%Y-%m-%d %H:%M')}: {len(tasks)} tasks ({done} done)")
        if _remote(board):
            _run(board, "git", "push", "-q", "-u", "origin", "HEAD")
        else:
            if subprocess.run(["git", "rev-parse", "HEAD"], cwd=board.dir, capture_output=True).returncode:
                raise ValueError("nothing to archive yet")  # no commit to publish
            _run(board, "gh", "repo", "create", repo, f"--{visibility}", "--source=.", "--remote=origin", "--push",
                 timeout=120)
        # no board.event() here: events.log is archived too, so logging would dirty the board on every run
        return {"url": _remote(board), "committed": committed}
    finally:
        _lock.release()
