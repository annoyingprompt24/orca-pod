"""Prerequisite checks for the setup wizard, with a fix for each platform."""

from __future__ import annotations
import json
import shutil
import subprocess
import sys

PLATFORM = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")

INSTALL = {
    "claude": {
        "windows": "irm https://claude.ai/install.ps1 | iex     (PowerShell)",
        "macos": "curl -fsSL https://claude.ai/install.sh | bash",
        "linux": "curl -fsSL https://claude.ai/install.sh | bash",
    },
    "git": {
        "windows": "winget install --id Git.Git -e",
        "macos": "xcode-select --install",
        "linux": "sudo apt install git     (or your distro's package manager)",
    },
    "gh": {
        "windows": "winget install --id GitHub.cli -e",
        "macos": "brew install gh     (or download from https://cli.github.com)",
        "linux": "see https://github.com/cli/cli#installation (e.g. sudo apt install gh)",
    },
    "tailscale": {
        "windows": "winget install --id tailscale.tailscale -e",
        "macos": "Install from the Mac App Store or https://tailscale.com/download/mac",
        "linux": "curl -fsSL https://tailscale.com/install.sh | sh",
    },
}
TAILSCALE_UP = {"windows": "tailscale up", "macos": "tailscale up", "linux": "sudo tailscale up"}


def _run(*cmd, timeout=10) -> subprocess.CompletedProcess | None:
    exe = shutil.which(cmd[0])
    if not exe:
        return None
    try:
        return subprocess.run([exe, *cmd[1:]], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None


def check_claude() -> dict:
    out = {"id": "claude", "name": "Claude Code", "required": True, "fix": INSTALL["claude"][PLATFORM]}
    v = _run("claude", "--version")
    if not v or v.returncode:
        return {**out, "ok": False, "detail": "not installed (or not on PATH)"}
    s = _run("claude", "auth", "status")
    try:
        auth = json.loads(s.stdout) if s else {}
    except ValueError:
        auth = {}
    if not auth.get("loggedIn"):
        return {**out, "ok": False, "detail": f"{v.stdout.strip()}, not logged in",
                "fix": "claude auth login     (or set ANTHROPIC_API_KEY)"}
    how = {"claude.ai": "Claude subscription"}.get(auth.get("authMethod"), auth.get("authMethod") or "logged in")
    return {**out, "ok": True, "detail": f"{v.stdout.strip()} · {how}"}


def check_git() -> dict:
    out = {"id": "git", "name": "Git", "required": True, "fix": INSTALL["git"][PLATFORM]}
    v = _run("git", "--version")
    if not v or v.returncode:
        return {**out, "ok": False, "detail": "not installed"}
    name = _run("git", "config", "--global", "user.name")
    if not name or not name.stdout.strip():
        return {**out, "ok": False, "detail": f"{v.stdout.strip()}, no user.name set",
                "fix": 'git config --global user.name "Your Name"  and  git config --global user.email you@example.com'}
    return {**out, "ok": True, "detail": v.stdout.strip()}


def check_tailscale() -> dict:
    out = {"id": "tailscale", "name": "Tailscale", "required": False,
           "why": "Only needed to share boards with other people.", "fix": INSTALL["tailscale"][PLATFORM]}
    s = _run("tailscale", "status", "--json")
    if s is None:
        return {**out, "ok": False, "detail": "not installed"}
    try:
        d = json.loads(s.stdout)
    except ValueError:
        return {**out, "ok": False, "detail": "installed, not running", "fix": TAILSCALE_UP[PLATFORM]}
    if d.get("BackendState") != "Running":
        return {**out, "ok": False, "detail": f"installed, {d.get('BackendState', 'stopped').lower()}",
                "fix": TAILSCALE_UP[PLATFORM]}
    me = d.get("Self") or {}
    user = (d.get("User") or {}).get(str(me.get("UserID")), {}).get("LoginName", "")
    return {**out, "ok": True, "detail": f"connected as {user or 'unknown'} · {me.get('DNSName', '').rstrip('.')}"}


def check_github() -> dict:
    from . import github
    out = {"id": "github", "name": "GitHub", "required": False,
           "why": "Optional: publish projects, open pull requests and merge from the board.",
           "fix": INSTALL["gh"][PLATFORM]}
    a = github.account()
    if not a["installed"]:
        return {**out, "ok": False, "detail": "GitHub CLI (gh) not installed"}
    if not a["connected"]:
        return {**out, "ok": False, "detail": "not connected", "fix": "", "action": "github_login"}
    return {**out, "ok": True, "detail": f"connected as @{a['login']}", "avatar": a.get("avatar", "")}


def check_python() -> dict:
    ok = sys.version_info >= (3, 10)
    return {"id": "python", "name": "Python", "required": True, "ok": ok,
            "detail": sys.version.split()[0], "fix": "" if ok else "install Python 3.10 or newer"}


def run_all() -> dict:
    items = [check_python(), check_claude(), check_git(), check_github(), check_tailscale()]
    return {"platform": PLATFORM, "items": items, "ready": all(i["ok"] for i in items if i["required"])}
