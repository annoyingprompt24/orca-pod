"""File-backed task store. The board is a folder of JSON files shared by all agents."""
import json
import os
import threading
import time
from pathlib import Path

STATUSES = ["backlog", "ready", "running", "blocked", "review", "done", "failed"]
_lock = threading.RLock()


# fields added after v1; older task files on disk lack them
DEFAULTS = {"attempts": 0, "question": "", "draft": "", "qa": [], "auto_advance": None, "flag": ""}
# board-wide settings in .board/settings.json
SETTINGS = {"auto_advance": False, "auto_triage": True}


def _load(path: Path) -> dict:
    task = json.loads(path.read_text())
    for k, v in DEFAULTS.items():
        task.setdefault(k, type(v)() if isinstance(v, list) else v)
    return task


class Board:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.dir = self.root / ".board"
        self.tasks_dir = self.dir / "tasks"
        self.artifacts = self.dir / "artifacts"
        self.logs = self.dir / "logs"
        self.scope_file = self.dir / "scope.md"
        self.settings_file = self.dir / "settings.json"
        self.events_file = self.dir / "events.log"
        self.advisor_file = self.dir / "advisor.jsonl"

    def init(self):
        for d in (self.tasks_dir, self.artifacts, self.logs):
            d.mkdir(parents=True, exist_ok=True)
        if not self.scope_file.exists():
            self.scope_file.write_text("# Scope\n\nDescribe the project goal, constraints and conventions here.\n")

    # scope
    def scope(self) -> str:
        return self.scope_file.read_text() if self.scope_file.exists() else ""

    def settings(self) -> dict:
        try:
            saved = json.loads(self.settings_file.read_text())
        except (OSError, ValueError):
            saved = {}
        return {**SETTINGS, **{k: v for k, v in saved.items() if k in SETTINGS}}

    def set_settings(self, **changes) -> dict:
        with _lock:
            merged = {**self.settings(), **{k: bool(v) for k, v in changes.items() if k in SETTINGS}}
            self._write(self.settings_file, json.dumps(merged, indent=2))
            return merged

    def set_scope(self, text: str):
        self._write(self.scope_file, text)

    # tasks
    def _path(self, tid: str) -> Path:
        if not tid.startswith("T-") or not tid[2:].isdigit():
            raise KeyError(tid)
        return self.tasks_dir / f"{tid}.json"

    def _write(self, path: Path, text: str):
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text)
        os.replace(tmp, path)

    def list(self) -> list[dict]:
        with _lock:
            return [_load(p) for p in sorted(self.tasks_dir.glob("T-*.json"))]

    def get(self, tid: str) -> dict:
        p = self._path(tid)
        if not p.exists():
            raise KeyError(tid)
        return _load(p)

    def create(self, title: str, description: str = "", deps=None, inputs=None,
               outputs=None, status: str = "backlog") -> dict:
        with _lock:
            n = max([int(t["id"][2:]) for t in self.list()] + [0]) + 1
            now = time.time()
            task = {
                "id": f"T-{n:03d}", "title": title, "description": description,
                "status": status, "deps": deps or [], "inputs": inputs or [],
                "outputs": outputs or [], "summary": "", "error": "", "branch": "", "attempts": 0, "auto_advance": None, "flag": "",
                "question": "", "draft": "", "qa": [],
                "created": now, "updated": now,
            }
            self._write(self._path(task["id"]), json.dumps(task, indent=2))
            return task

    def update(self, tid: str, **fields) -> dict:
        with _lock:
            task = self.get(tid)
            if "status" in fields and fields["status"] not in STATUSES:
                raise ValueError(f"bad status {fields['status']}")
            if fields.get("auto_advance") not in (None, True, False):
                raise ValueError("auto_advance must be true, false or null (follow the board default)")
            allowed = (set(task) | set(DEFAULTS)) - {"id", "created"}
            task.update({k: v for k, v in fields.items() if k in allowed})
            task["updated"] = time.time()
            self._write(self._path(tid), json.dumps(task, indent=2))
            return task

    def delete(self, tid: str):
        with _lock:
            self._path(tid).unlink(missing_ok=True)
            for t in self.list():
                if tid in t["deps"]:
                    self.update(t["id"], deps=[d for d in t["deps"] if d != tid])

    def artifact_dir(self, tid: str) -> Path:
        d = self.artifacts / tid
        d.mkdir(parents=True, exist_ok=True)
        return d

    def log_path(self, tid: str) -> Path:
        return self.logs / f"{tid}.log"

    # global activity feed shown in the terminal pane
    def event(self, source: str, text: str):
        stamp = time.strftime("%H:%M:%S")
        lines = [f"{stamp} [{source}] {l}" for l in text.splitlines() if l.strip()]
        if lines:
            with _lock, self.events_file.open("a") as f:
                f.write("\n".join(lines) + "\n")

    def events_since(self, offset: int) -> tuple[list[str], int]:
        if not self.events_file.exists():
            return [], 0
        data = self.events_file.read_bytes()
        if offset > len(data):  # file was reset
            offset = 0
        return data[offset:].decode(errors="replace").splitlines(), len(data)

    def task_dir(self, tid: str) -> Path:
        """Directory an agent works in: its worktree if present, else the project root."""
        self.get(tid)  # rejects unknown or malformed ids
        wt = self.dir / "worktrees" / tid
        return wt if wt.is_dir() else self.root

    # advisor chat history
    def add_message(self, role: str, text: str, actions=None) -> dict:
        msg = {"role": role, "text": text, "actions": actions or [], "time": time.time()}
        with _lock, self.advisor_file.open("a") as f:
            f.write(json.dumps(msg) + "\n")
        return msg

    def messages(self, limit: int = 60) -> list[dict]:
        if not self.advisor_file.exists():
            return []
        lines = self.advisor_file.read_text().splitlines()[-limit:]
        return [json.loads(l) for l in lines]
