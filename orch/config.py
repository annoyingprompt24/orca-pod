"""Per-user settings and the list of known projects, stored in the platform's config folder:
Linux ~/.config/orca-pod, macOS ~/Library/Application Support/orca-pod, Windows %APPDATA%\\orca-pod.
Settings from before the rename (an `orch` folder in the same place) are copied over on first run.
$ORCH_HOME overrides the location (handy for tests and portable installs)."""

from __future__ import annotations
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

DEFAULTS = {
    "setup_done": False,
    "name": "",                 # display name shown on every change you make
    "projects_dir": "",         # where new projects are created
    "concurrency": 2,           # worker slots per project
    "start_workers": False,     # start a project's workers as soon as it starts
    "open_browser": True,       # open the overview when `orcapod` starts
    "port": 8765,
    "check_updates": True,      # look for a new release once a day
}
_lock = threading.Lock()


def _base_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def config_dir() -> Path:
    if os.environ.get("ORCH_HOME"):
        return Path(os.environ["ORCH_HOME"])
    new = _base_dir() / "orca-pod"
    if not new.exists():
        _migrate(_base_dir() / "orch", new)
    return new


def _migrate(old: Path, new: Path) -> None:
    """Copy settings and the project list from the pre-rename folder (copy, so an old copy still running keeps working)."""
    files = [old / n for n in ("settings.json", "projects.json")]
    if not any(f.is_file() for f in files):
        return
    try:
        new.mkdir(parents=True, exist_ok=True)
        for f in files:
            if f.is_file():
                shutil.copy2(f, new / f.name)
    except OSError:
        pass


def default_projects_dir() -> Path:
    docs = Path.home() / "Documents"
    return (docs if docs.is_dir() else Path.home()) / "Orca Pod Projects"


def _read(name: str) -> dict:
    try:
        return json.loads((config_dir() / name).read_text())
    except (OSError, ValueError):
        return {}


def _save(name: str, data: dict):
    d = config_dir()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / (name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.replace(tmp, d / name)


def settings() -> dict:
    s = {**DEFAULTS, **{k: v for k, v in _read("settings.json").items() if k in DEFAULTS}}
    s["projects_dir"] = s["projects_dir"] or str(default_projects_dir())
    return s


def save_settings(**changes) -> dict:
    with _lock:
        cur = settings()
        for k, v in changes.items():
            if k not in DEFAULTS:
                continue
            want = type(DEFAULTS[k])
            if want is int:
                v = max(1, min(16, int(v))) if k == "concurrency" else int(v)
            elif want is bool:
                v = bool(v)
            else:
                v = str(v).strip()
            cur[k] = v
        _save("settings.json", cur)
        return cur


# registry of projects on this machine: {project_id: {path, name, added, running}}
def projects() -> dict:
    return _read("projects.json")


def remember(pid: str, path: Path, name: str, **extra):
    with _lock:
        reg = projects()
        entry = reg.get(pid, {"added": time.time()})
        entry.update(path=str(path), name=name, **extra)
        reg[pid] = entry
        _save("projects.json", reg)


def forget(pid: str):
    with _lock:
        reg = projects()
        reg.pop(pid, None)
        _save("projects.json", reg)
