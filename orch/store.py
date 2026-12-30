"""File-backed task store. The board is a folder of JSON files shared by all agents.

Source of truth is the journal (.board/journal.jsonl): an append-only log with one JSON event per line, recording
who changed what and when. tasks/*.json, scope.md and settings.json are views rebuilt from it. They are kept so
humans, agents and scripts can read the board as plain files. Each event carries a seq (its position in the
log) and a term (which host ordered it; 0 = local) so boards can later be synced between machines.
See docs/multi-user.md.
"""

from __future__ import annotations
import getpass
import json
import os
import socket
import subprocess
import threading
import time
import uuid
from pathlib import Path

try:
    import fcntl
    msvcrt = None
except ImportError:  # Windows
    fcntl = None
    import msvcrt

STATUSES = ["backlog", "ready", "running", "blocked", "review", "done", "failed"]
OPS = ("task.create", "task.update", "task.delete", "scope.set", "settings.set")
DEFAULT_SCOPE = "# Scope\n\nDescribe the project goal, constraints and conventions here.\n"

# fields added after v1; older task files on disk lack them
DEFAULTS = {"attempts": 0, "question": "", "draft": "", "qa": [], "auto_advance": None, "flag": "", "pr": {}}
# board-wide settings in .board/settings.json
SETTINGS = {"auto_advance": False, "auto_triage": True}

_feed_lock = threading.Lock()  # activity feed and advisor chat (not journaled)
_locks: dict[Path, "_BoardLock"] = {}
_locks_guard = threading.Lock()


class _BoardLock:
    """Reentrant lock held across threads (RLock) and processes (flock), so a CLI command and a running
    server never interleave journal appends."""

    def __init__(self, path: Path):
        self.path, self.rlock, self.depth, self.fd = path, threading.RLock(), 0, None

    def __enter__(self):
        self.rlock.acquire()
        if self.depth == 0 and self.path.parent.is_dir():
            self.fd = open(self.path, "a+")
            if fcntl:
                fcntl.flock(self.fd, fcntl.LOCK_EX)
            else:
                self.fd.seek(0)
                while True:  # LK_LOCK gives up after ~10s; keep waiting like flock does
                    try:
                        msvcrt.locking(self.fd.fileno(), msvcrt.LK_LOCK, 1)
                        break
                    except OSError:
                        continue
        self.depth += 1
        return self

    def __exit__(self, *exc):
        self.depth -= 1
        if self.depth == 0 and self.fd:
            if fcntl:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            else:
                self.fd.seek(0)
                msvcrt.locking(self.fd.fileno(), msvcrt.LK_UNLCK, 1)
            self.fd.close()
            self.fd = None
        self.rlock.release()


def _with_defaults(task: dict) -> dict:
    for k, v in DEFAULTS.items():
        task.setdefault(k, type(v)() if isinstance(v, (list, dict)) else v)
    return task


def _load(path: Path) -> dict:
    return _with_defaults(json.loads(path.read_text()))


def whoami(root: Path | None = None) -> str:
    """The local human: $ORCH_USER, else the name from setup, else git user.name, else the OS login.
    (Tailscale identity replaces this once boards are shared.)"""
    if os.environ.get("ORCH_USER"):
        return os.environ["ORCH_USER"]
    from . import config
    if config.settings()["name"]:
        return config.settings()["name"]
    try:
        name = subprocess.run(["git", "config", "user.name"], cwd=root, capture_output=True, text=True).stdout.strip()
    except OSError:
        name = ""
    return name or getpass.getuser()


def apply_event(state: dict, ev: dict) -> None:
    """Fold one journal event into a board state {tasks, scope, settings, seq}."""
    op, data, tid = ev["op"], ev.get("data") or {}, ev.get("task")
    if op == "task.create":
        state["tasks"][tid] = _with_defaults({**data, "id": tid, "created": data.get("created", ev["ts"]),
                                              "updated": ev["ts"]})
    elif op == "task.update" and tid in state["tasks"]:
        state["tasks"][tid].update(data)
        state["tasks"][tid]["updated"] = ev["ts"]
    elif op == "task.delete":
        state["tasks"].pop(tid, None)
    elif op == "scope.set":
        state["scope"] = data.get("text", "")
    elif op == "settings.set":
        state["settings"].update({k: v for k, v in data.items() if k in SETTINGS})
    state["seq"] = ev["seq"]


def replay(events) -> dict:
    state = {"tasks": {}, "scope": DEFAULT_SCOPE, "settings": dict(SETTINGS), "seq": 0}
    for ev in events:
        apply_event(state, ev)
    return state


class Board:
    def __init__(self, root: Path, user: str | None = None):
        self.root = Path(root).resolve()
        self.dir = self.root / ".board"
        self.tasks_dir = self.dir / "tasks"
        self.artifacts = self.dir / "artifacts"
        self.logs = self.dir / "logs"
        self.scope_file = self.dir / "scope.md"
        self.settings_file = self.dir / "settings.json"
        self.events_file = self.dir / "events.log"  # human-readable activity feed (Output pane), not the journal
        self.advisor_file = self.dir / "advisor.jsonl"
        self.journal_file = self.dir / "journal.jsonl"
        self.project_file = self.dir / "project.json"
        self.user = user or whoami(self.root)
        self.node = socket.gethostname()
        with _locks_guard:
            self._lock = _locks.setdefault(self.dir, _BoardLock(self.dir / ".lock"))

    def init(self):
        for d in (self.tasks_dir, self.artifacts, self.logs):
            d.mkdir(parents=True, exist_ok=True)
        with self._lock:
            if not self.project_file.exists():
                self._write(self.project_file, json.dumps(
                    {"id": uuid.uuid4().hex, "name": self.root.name, "created": time.time(), "created_by": self.user},
                    indent=2))
            if not self.journal_file.exists():
                self._import_views()
            self._reconcile()

    # project identity: the same id on every machine that shares this board
    def project(self) -> dict:
        return json.loads(self.project_file.read_text())

    # journal
    def _append(self, op: str, by: str | None, task: str | None = None, data: dict | None = None) -> dict:
        """Write one event to the journal (fsynced) and return it. Caller holds the lock and updates the views."""
        assert op in OPS, op
        ev = {"seq": self._last_seq() + 1, "id": uuid.uuid4().hex, "term": 0, "ts": time.time(),
              "by": by or self.user, "node": self.node, "op": op}
        if task:
            ev["task"] = task
        if data is not None:
            ev["data"] = data
        with self.journal_file.open("a") as f:
            f.write(json.dumps(ev, separators=(",", ":")) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return ev

    def _last_seq(self) -> int:
        if not self.journal_file.exists():
            return 0
        with self.journal_file.open("rb") as f:
            f.seek(0, os.SEEK_END)
            pos = f.tell()
            buf = b""
            while pos > 0 and buf.count(b"\n") < 2:  # last complete line
                step = min(4096, pos)
                pos -= step
                f.seek(pos)
                buf = f.read(step) + buf
        for line in reversed(buf.splitlines()):
            try:
                return json.loads(line)["seq"]
            except (ValueError, KeyError):
                continue  # torn final line from a crash
        return 0

    def journal(self, after: int = 0) -> list[dict]:
        """Events with seq > after, oldest first."""
        if not self.journal_file.exists():
            return []
        out = []
        with self.journal_file.open() as f:
            for line in f:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev["seq"] > after:
                    out.append(ev)
        return out

    def history(self, tid: str) -> list[dict]:
        self._path(tid)  # validates the id
        return [ev for ev in self.journal() if ev.get("task") == tid]

    def _import_views(self):
        """First run on a board made before the journal: record its current files as the starting events."""
        for p in sorted(self.tasks_dir.glob("T-*.json"), key=lambda p: int(p.stem[2:]) if p.stem[2:].isdigit() else 0):
            try:
                t = _load(p)
            except ValueError:
                continue
            self._append("task.create", "import", t["id"], {k: v for k, v in t.items() if k not in ("id", "updated")})
        self._append("scope.set", "import", data={"text": self.scope_file.read_text() if self.scope_file.exists() else DEFAULT_SCOPE})
        try:
            saved = json.loads(self.settings_file.read_text())
            self._append("settings.set", "import", data={k: v for k, v in saved.items() if k in SETTINGS})
        except (OSError, ValueError):
            pass

    def _reconcile(self):
        """Make the views match the journal. Hand edits to the files are kept by journaling them first;
        missing or unreadable files are restored from the journal."""
        state = replay(self.journal())
        hand = f"{self.user} (file edit)"
        for p in self.tasks_dir.glob("T-*.json"):
            try:
                t = _load(p)
            except ValueError:
                continue  # rewritten from the journal below
            tid = p.stem
            if tid not in state["tasks"]:
                apply_event(state, self._append("task.create", hand, tid,
                                                {k: v for k, v in t.items() if k not in ("id", "updated")}))
                continue
            cur = state["tasks"][tid]
            diff = {k: v for k, v in t.items() if k not in ("id", "created", "updated") and cur.get(k) != v}
            if diff:
                apply_event(state, self._append("task.update", hand, tid, diff))
        if self.scope_file.exists() and self.scope_file.read_text() != state["scope"]:
            apply_event(state, self._append("scope.set", hand, data={"text": self.scope_file.read_text()}))
        for tid, t in state["tasks"].items():
            p = self._path(tid)
            try:
                same = _load(p) == t
            except (OSError, ValueError):
                same = False
            if not same:
                self._write(p, json.dumps(t, indent=2))
        for p in self.tasks_dir.glob("T-*.json"):
            if p.stem not in state["tasks"]:
                p.unlink()  # unreadable file for a task the journal never had
        if not self.scope_file.exists():
            self._write(self.scope_file, state["scope"])
        settings_text = json.dumps(state["settings"], indent=2)
        if not self.settings_file.exists() or self.settings_file.read_text() != settings_text:
            self._write(self.settings_file, settings_text)

    # scope
    def scope(self) -> str:
        return self.scope_file.read_text() if self.scope_file.exists() else ""

    def settings(self) -> dict:
        try:
            saved = json.loads(self.settings_file.read_text())
        except (OSError, ValueError):
            saved = {}
        return {**SETTINGS, **{k: v for k, v in saved.items() if k in SETTINGS}}

    def set_settings(self, by: str | None = None, **changes) -> dict:
        with self._lock:
            cur = self.settings()
            diff = {k: bool(v) for k, v in changes.items() if k in SETTINGS and cur[k] != bool(v)}
            merged = {**cur, **diff}
            if diff:
                self._append("settings.set", by, data=diff)
                self._write(self.settings_file, json.dumps(merged, indent=2))
            return merged

    def set_scope(self, text: str, by: str | None = None):
        with self._lock:
            if text != self.scope():
                self._append("scope.set", by, data={"text": text})
                self._write(self.scope_file, text)

    # tasks
    def _path(self, tid: str) -> Path:
        if not isinstance(tid, str) or not tid.startswith("T-") or not tid[2:].isdigit():
            raise KeyError(tid)
        return self.tasks_dir / f"{tid}.json"

    def _write(self, path: Path, text: str):
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text)
        os.replace(tmp, path)

    def list(self) -> list[dict]:
        with self._lock.rlock:
            out = []
            for p in sorted(self.tasks_dir.glob("T-*.json")):
                try:
                    out.append(_load(p))
                except ValueError:
                    continue
            return out

    def get(self, tid: str) -> dict:
        p = self._path(tid)
        if not p.exists():
            raise KeyError(tid)
        return _load(p)

    def _next_id(self) -> str:
        """Ids are never reused, even after a delete, so a task's history stays its own."""
        used = [int(ev["task"][2:]) for ev in self.journal() if ev["op"] == "task.create" and ev["task"][2:].isdigit()]
        used += [int(t["id"][2:]) for t in self.list()]
        return f"T-{max(used + [0]) + 1:03d}"

    def create(self, title: str, description: str = "", deps=None, inputs=None,
               outputs=None, status: str = "backlog", by: str | None = None) -> dict:
        if status not in STATUSES:
            raise ValueError(f"bad status {status}")
        with self._lock:
            tid, now = self._next_id(), time.time()
            task = {
                "id": tid, "title": title, "description": description,
                "status": status, "deps": deps or [], "inputs": inputs or [],
                "outputs": outputs or [], "summary": "", "error": "", "branch": "", "attempts": 0, "auto_advance": None, "flag": "", "pr": {},
                "question": "", "draft": "", "qa": [],
                "created": now, "updated": now,
            }
            ev = self._append("task.create", by, tid, {k: v for k, v in task.items() if k not in ("id", "updated")})
            task["updated"] = ev["ts"]
            self._write(self._path(tid), json.dumps(task, indent=2))
            return task

    def update(self, tid: str, by: str | None = None, **fields) -> dict:
        with self._lock:
            task = self.get(tid)
            if "status" in fields and fields["status"] not in STATUSES:
                raise ValueError(f"bad status {fields['status']}")
            if fields.get("auto_advance") not in (None, True, False):
                raise ValueError("auto_advance must be true, false or null (follow the board default)")
            allowed = (set(task) | set(DEFAULTS)) - {"id", "created", "updated"}
            diff = {k: v for k, v in fields.items() if k in allowed and task.get(k) != v}
            if not diff:
                return task
            ev = self._append("task.update", by, tid, diff)
            task.update(diff)
            task["updated"] = ev["ts"]
            self._write(self._path(tid), json.dumps(task, indent=2))
            return task

    def delete(self, tid: str, by: str | None = None):
        with self._lock:
            if not self._path(tid).exists():
                raise KeyError(tid)
            self._append("task.delete", by, tid)
            self._path(tid).unlink(missing_ok=True)
            for t in self.list():
                if tid in t["deps"]:
                    self.update(t["id"], by=by, deps=[d for d in t["deps"] if d != tid])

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
            with _feed_lock, self.events_file.open("a") as f:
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
        with _feed_lock, self.advisor_file.open("a") as f:
            f.write(json.dumps(msg) + "\n")
        return msg

    def messages(self, limit: int = 60) -> list[dict]:
        if not self.advisor_file.exists():
            return []
        lines = self.advisor_file.read_text().splitlines()[-limit:]
        return [json.loads(l) for l in lines]
