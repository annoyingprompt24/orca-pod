"""GitHub through the GitHub CLI (`gh`): sign-in, repos, pull requests, merges.

gh keeps each person's token in their OS keychain/credential store, so Orca Pod never stores or sees it. Git
operations that talk to GitHub pass gh as a one-off credential helper, so the user's global git config is left
alone. Every push, PR and merge is made under the signed-in user's own GitHub account.
"""

from __future__ import annotations
import json
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

HOST = "github.com"
CRED = ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"]
_login = {"state": "idle", "code": "", "url": "", "error": "", "proc": None}
_account = {"at": 0.0, "value": None}
_lock = threading.Lock()


class GitHubError(RuntimeError):
    pass


def installed() -> bool:
    return shutil.which("gh") is not None


def gh(*args, cwd=None, timeout=60, check=True) -> str:
    exe = shutil.which("gh")
    if not exe:
        raise GitHubError("the GitHub CLI (gh) is not installed; see Settings")
    try:
        r = subprocess.run([exe, *args], cwd=cwd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace", env=_env())
    except subprocess.TimeoutExpired:
        raise GitHubError(f"gh {args[0]} timed out") from None
    if check and r.returncode:
        raise GitHubError((r.stderr or r.stdout).strip()[:500] or f"gh {args[0]} failed")
    return r.stdout


def git(cwd: Path, *args, remote=False, timeout=120, check=True) -> subprocess.CompletedProcess:
    """git in cwd; remote=True authenticates GitHub traffic with the signed-in gh account."""
    cmd = ["git", *(CRED if remote else []), *args]
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace", env=_env())
    except subprocess.TimeoutExpired:
        raise GitHubError(f"git {args[0]} timed out") from None
    if check and r.returncode:
        raise GitHubError((r.stderr or r.stdout).strip()[:500] or f"git {args[0]} failed")
    return r


def _env():
    import os
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1"}


# account
def account(refresh: bool = False) -> dict:
    """{installed, connected, login, name, avatar} for the signed-in GitHub user (cached for a minute)."""
    with _lock:
        if not refresh and _account["value"] and time.time() - _account["at"] < 60:
            return {**_account["value"], "login_flow": _flow()}
    if not installed():
        value = {"installed": False, "connected": False}
    else:
        try:
            u = json.loads(gh("api", "user", timeout=15))
            value = {"installed": True, "connected": True, "login": u["login"], "name": u.get("name") or u["login"],
                     "avatar": u.get("avatar_url", "")}
        except (GitHubError, ValueError, KeyError):
            value = {"installed": True, "connected": False}
    with _lock:
        _account.update(at=time.time(), value=value)
    return {**value, "login_flow": _flow()}


def _flow() -> dict:
    return {k: _login[k] for k in ("state", "code", "url", "error")}


def login_start() -> dict:
    """Start gh's browser sign-in. Returns the one-time code and URL for the person to open."""
    exe = shutil.which("gh")
    if not exe:
        raise GitHubError("the GitHub CLI (gh) is not installed; see Settings")
    with _lock:
        if _login["state"] == "waiting" and _login["proc"] and _login["proc"].poll() is None:
            return _flow()
        _login.update(state="starting", code="", url="", error="")
        proc = subprocess.Popen([exe, "auth", "login", "--hostname", HOST, "--web", "--git-protocol", "https",
                                 "--scopes", "repo,read:org,workflow"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", env=_env())
        _login["proc"] = proc
    try:
        proc.stdin.write("\n")
        proc.stdin.close()
    except OSError:
        pass
    found = threading.Event()

    def watch():
        out = []
        for line in proc.stdout:
            out.append(line)
            m = re.search(r"\b([A-Z0-9]{4}-[A-Z0-9]{4})\b", line)
            if m and not _login["code"]:
                _login.update(code=m.group(1), url=f"https://{HOST}/login/device", state="waiting")
                found.set()
        proc.wait()
        if proc.returncode == 0:
            _login.update(state="done")
            account(refresh=True)
        elif _login["state"] != "cancelled":
            _login.update(state="failed", error="".join(out).strip()[-300:] or "sign-in failed")
        found.set()

    threading.Thread(target=watch, daemon=True).start()
    found.wait(20)
    return _flow()


def login_cancel():
    p = _login.get("proc")
    if p and p.poll() is None:
        _login["state"] = "cancelled"
        p.terminate()


def logout() -> dict:
    a = account(refresh=True)
    if a.get("connected"):
        gh("auth", "logout", "--hostname", HOST, "--user", a["login"])
    _login.update(state="idle", code="", url="", error="")
    return account(refresh=True)


# repositories
def parse_remote(url: str) -> str:
    """owner/name for a GitHub remote URL, else ''."""
    m = re.match(r"^(?:https://(?:[^@/]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)([^/]+/[^/]+?)(?:\.git)?/?$",
                 url.strip())
    return m.group(1) if m else ""


def remote_url(root: Path) -> str:
    r = git(root, "config", "--get", "remote.origin.url", check=False)  # as configured, before any insteadOf rewrite
    return r.stdout.strip() if r.returncode == 0 else ""


def base_branch(root: Path) -> str:
    r = git(root, "rev-parse", "--abbrev-ref", "HEAD", check=False)
    name = r.stdout.strip()
    return name if r.returncode == 0 and name != "HEAD" else "main"


def repo_status(root: Path) -> dict:
    """GitHub repo of a project and how its main branch compares to GitHub (as of the last fetch)."""
    url = remote_url(root)
    slug = parse_remote(url)
    out = {"remote": url, "repo": slug, "url": f"https://{HOST}/{slug}" if slug else "", "base": base_branch(root)}
    if slug:
        r = git(root, "rev-list", "--left-right", "--count", f"{out['base']}...origin/{out['base']}", check=False)
        if r.returncode == 0:
            ahead, behind = (int(x) for x in r.stdout.split())
            out.update(ahead=ahead, behind=behind)
        d = git(root, "status", "--porcelain", "--untracked-files=no", check=False)
        out["dirty"] = bool(d.stdout.strip())
    return out


def publish(root: Path, name: str, visibility: str = "private") -> dict:
    if visibility not in ("private", "public"):
        raise ValueError("visibility must be private or public")
    if remote_url(root):
        raise ValueError("this project already has a remote (origin)")
    if git(root, "rev-parse", "HEAD", check=False).returncode:
        raise ValueError("make the initial commit first (button in the board header)")
    if not re.match(r"^[A-Za-z0-9._-]{1,100}$", name):
        raise ValueError("repo names may use letters, digits, '.', '-' and '_'")
    gh("repo", "create", name, f"--{visibility}", "--source=.", "--remote=origin", cwd=root, timeout=90)
    git(root, "push", "-u", "origin", base_branch(root), remote=True)
    return repo_status(root)


def clone(repo: str, dest: Path):
    slug = parse_remote(repo) or repo.strip()
    if not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", slug):
        raise ValueError("give the repo as owner/name or a github.com URL")
    gh("repo", "clone", slug, str(dest), timeout=600)


def fetch(root: Path) -> dict:
    git(root, "fetch", "--prune", "origin", remote=True)
    return repo_status(root)


def pull(root: Path) -> dict:
    """Fast-forward the project's main checkout to GitHub. Refuses if that would need a merge."""
    git(root, "fetch", "origin", remote=True)
    base = base_branch(root)
    r = git(root, "merge", "--ff-only", f"origin/{base}", check=False)
    if r.returncode:
        raise GitHubError(f"cannot fast-forward {base}: it has commits GitHub does not, or local changes "
                          f"conflict. Resolve in the project folder. ({(r.stderr or r.stdout).strip()[:200]})")
    return repo_status(root)


# per-task work
def commit_task(wt: Path, task: dict) -> bool:
    """Commit whatever the agent left uncommitted in its worktree. Returns True if a commit was made."""
    if not wt.is_dir():
        return False
    if not git(wt, "status", "--porcelain", check=False).stdout.strip():
        return False
    git(wt, "add", "-A")
    msg = f"{task['id']}: {task['title']}\n\n{(task.get('summary') or '').strip()}\n\nOrca-Pod-Task: {task['id']}"
    git(wt, "commit", "-q", "-m", msg)
    return True


def open_pr(root: Path, wt: Path, task: dict) -> dict:
    branch = task.get("branch")
    if not branch:
        raise ValueError("this task has no branch (it ran without git worktrees)")
    if not parse_remote(remote_url(root)):
        raise ValueError("publish the project to GitHub first")
    commit_task(wt, task)
    base = base_branch(root)
    if git(root, "rev-list", "--count", f"{base}..{branch}").stdout.strip() in ("", "0"):
        raise ValueError(f"{branch} has no commits that {base} lacks; nothing to propose")
    git(root, "push", "-u", "origin", f"{branch}:{branch}", remote=True)
    body = (f"{task.get('description', '').strip()}\n\n### Agent summary\n{(task.get('summary') or '(none)').strip()}"
            f"\n\n---\nOpened from the Orca Pod board, task {task['id']}.")
    url = gh("pr", "create", "--draft", "--head", branch, "--base", base, "--title", f"{task['id']}: {task['title']}",
             "--body", body, cwd=root, timeout=90).strip().splitlines()[-1]
    m = re.search(r"/pull/(\d+)", url)
    return {"number": int(m.group(1)) if m else 0, "url": url, "state": "OPEN", "draft": True}


def pr_status(root: Path, number: int) -> dict:
    d = json.loads(gh("pr", "view", str(number), "--json",
                      "number,url,state,isDraft,mergeable,reviewDecision,statusCheckRollup", cwd=root, timeout=30))
    checks = d.get("statusCheckRollup") or []
    concl = [(c.get("conclusion") or c.get("state") or c.get("status") or "").upper() for c in checks]
    if not checks:
        ci = ""
    elif any(c in ("FAILURE", "ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED") for c in concl):
        ci = "failing"
    elif all(c in ("SUCCESS", "NEUTRAL", "SKIPPED") for c in concl):
        ci = "passing"
    else:
        ci = "pending"
    return {"number": d["number"], "url": d["url"], "state": d["state"], "draft": d["isDraft"],
            "mergeable": d.get("mergeable", ""), "review": d.get("reviewDecision") or "", "checks": ci}


def mark_ready(root: Path, number: int):
    gh("pr", "ready", str(number), cwd=root)


def merge_pr(root: Path, wt: Path, task: dict) -> dict:
    """Squash-merge the task's PR on GitHub, then tidy up locally: remove its worktree and branch, delete the
    remote branch, and fast-forward main so dependent tasks start from the merged code."""
    pr = task.get("pr") or {}
    if not pr.get("number"):
        raise ValueError("this task has no pull request")
    commit_task(wt, task)  # anything changed since the PR was opened
    if git(root, "rev-list", "--count", f"origin/{task['branch']}..{task['branch']}", check=False).stdout.strip() not in ("", "0"):
        git(root, "push", "origin", f"{task['branch']}:{task['branch']}", remote=True)
    status = pr_status(root, pr["number"])
    if status["state"] == "MERGED":
        pass
    elif status["state"] != "OPEN":
        raise ValueError(f"pull request is {status['state'].lower()}")
    elif status["mergeable"] == "CONFLICTING":
        raise ValueError("the pull request has merge conflicts; send it back to the agent to resolve them")
    else:
        if status["draft"]:
            mark_ready(root, pr["number"])
        gh("pr", "merge", str(pr["number"]), "--squash", cwd=root, timeout=90)
    if wt.is_dir():
        git(root, "worktree", "remove", "--force", str(wt), check=False)
    git(root, "branch", "-D", task["branch"], check=False)
    git(root, "push", "origin", "--delete", task["branch"], remote=True, check=False)
    try:
        pull(root)
    except GitHubError:
        pass  # merged on GitHub; the overview shows main as behind until the person pulls
    return {**status, "state": "MERGED"}


def update_from_base(root: Path, wt: Path, task: dict) -> bool:
    """Merge the latest base branch into the task's worktree. True if clean; False if it conflicts (aborted)."""
    if not wt.is_dir():
        raise ValueError(f"{task['id']}'s working folder is gone (already merged?)")
    git(root, "fetch", "origin", remote=True)
    commit_task(wt, task)
    r = git(wt, "merge", "--no-edit", f"origin/{base_branch(root)}", check=False)
    if r.returncode:
        git(wt, "merge", "--abort", check=False)
        return False
    return True
