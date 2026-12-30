"""The Orca Pod app: every project known on this machine, and the ones currently running in this process."""

from __future__ import annotations
import json
import re
import subprocess
import threading
import time
from pathlib import Path

from . import config, github
from .advisor import Advisor
from .runner import Runner, kill_children, plan
from .store import Board

MODES = ("local",)  # "host" and "join" arrive with board sync (docs/multi-user.md)
ONLINE_SECONDS = 12    # a viewer that polled this recently is online
AWAY_SECONDS = 120     # ... and shown as idle until this, then offline
PR_POLL_SECONDS = 60
SYSTEM_AUTHORS = {"import", "planner", "advisor", "github"}


def human(by: str) -> str:
    """The person behind a journal author, or '' for agents and Orca Pod itself."""
    by = by.removesuffix(" (file edit)")
    if not by or ":" in by or by in SYSTEM_AUTHORS or by.startswith(("orch", "orca-pod")):
        return ""
    return by


class Project:
    """One running project: its board, workers and advisor."""

    def __init__(self, board: Board, concurrency: int, run: bool):
        self.board = board
        self.runner = Runner(board, concurrency)
        self.runner.enabled = run
        self.advisor = Advisor(board, self.runner)
        self.runner.on_blocked = lambda tid: threading.Thread(target=self.advisor.draft_answer, args=(tid,),
                                                              daemon=True).start()
        self.planning = {"busy": False, "error": ""}
        self.mode = "local"
        self.presence: dict[str, dict] = {}  # viewer id -> {user, node, github, avatar, seen, idle}
        self._authors = (-1, [])  # (journal size, people who ever changed the board)
        self._stop = threading.Event()
        self.runner.start()
        self.advisor.start_monitor()
        threading.Thread(target=self._poll_prs, daemon=True).start()

    # who is here
    def touch(self, client: str, idle: bool):
        if not re.match(r"^[A-Za-z0-9_-]{1,40}$", client or ""):
            return
        acct = github.account()
        self.presence[client] = {"user": self.board.user, "node": self.board.node, "seen": time.time(), "idle": idle,
                                 "github": acct.get("login", ""), "avatar": acct.get("avatar", ""), "role": "host"}

    def members(self) -> list[dict]:
        now, people = time.time(), {}
        for cid, p in list(self.presence.items()):
            age = now - p["seen"]
            if age > AWAY_SECONDS:
                self.presence.pop(cid, None)
                continue
            status = "online" if age <= ONLINE_SECONDS and not p["idle"] else "idle"
            cur = people.setdefault((p["user"], p["node"]), {**p, "status": status})
            if status == "online":  # any active tab makes the person online
                cur["status"] = "online"
            cur["seen"] = max(cur["seen"], p["seen"])
        out = []
        for (user, node), p in people.items():
            out.append({"name": user, "node": node, "status": p["status"], "role": p["role"], "github": p["github"],
                        "avatar": p["avatar"], "seen": p["seen"], "you": user == self.board.user,
                        "agents": len(self.runner.active) if user == self.board.user else 0})
        here = {m["name"] for m in out}
        for name, last in self._journal_authors():
            if name not in here:
                out.append({"name": name, "node": "", "status": "offline", "role": "", "github": "", "avatar": "",
                            "seen": last, "you": name == self.board.user, "agents": 0})
        rank = {"online": 0, "idle": 1, "offline": 2}
        return sorted(out, key=lambda m: (rank[m["status"]], not m["you"], -m["seen"]))

    def _journal_authors(self) -> list[tuple[str, float]]:
        try:
            size = self.board.journal_file.stat().st_size
        except OSError:
            return []
        if self._authors[0] != size:
            last: dict[str, float] = {}
            for ev in self.board.journal():
                name = human(ev.get("by", ""))
                if name:
                    last[name] = ev["ts"]
            self._authors = (size, sorted(last.items(), key=lambda kv: -kv[1]))
        return self._authors[1]

    # pull requests
    def _poll_prs(self):
        while not self._stop.wait(PR_POLL_SECONDS):
            for t in self.board.list():
                if (t.get("pr") or {}).get("state") == "OPEN":
                    self.refresh_pr(t["id"], quiet=True)

    def refresh_pr(self, tid: str, quiet: bool = False) -> dict:
        t = self.board.get(tid)
        pr = t.get("pr") or {}
        if not pr.get("number"):
            raise ValueError(f"{tid} has no pull request")
        try:
            st = github.pr_status(self.board.root, pr["number"])
        except github.GitHubError:
            if quiet:
                return t
            raise
        t = self.board.update(tid, by="github", pr={**pr, **st})
        if st["state"] == "MERGED" and t["status"] in ("review", "ready", "failed"):
            self.board.event(tid, f"pull request #{st['number']} was merged on GitHub -> done")
            t = self.board.update(tid, by="github", status="done")
        return t

    def run_plan(self, goal: str):
        self.planning.update(busy=True, error="")
        try:
            plan(self.board, goal)
        except Exception as e:  # noqa: BLE001
            self.planning["error"] = str(e)[:500]
        self.planning["busy"] = False

    def stop(self):
        self._stop.set()
        self.advisor.stop_monitor()
        self.runner.shutdown()


def _git(cwd: Path, *args):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300])


class App:
    def __init__(self):
        self.running: dict[str, Project] = {}
        self._lock = threading.Lock()
        self.server = None      # the HTTP server, set by serve()
        self.restart = False    # serve() restarts Orca Pod after shutting down (used after an update)

    def request_restart(self):
        self.restart = True
        threading.Thread(target=self.server.shutdown, daemon=True).start()

    def agents_running(self) -> int:
        return sum(len(p.runner.active) for p in self.running.values())

    def get(self, pid: str) -> Project:
        if pid not in self.running:
            raise KeyError(pid)
        return self.running[pid]

    def overview(self) -> list[dict]:
        out = []
        for pid, e in config.projects().items():
            path = Path(e["path"])
            item = {"id": pid, "name": e.get("name") or path.name, "path": str(path), "added": e.get("added", 0)}
            if pid in self.running:
                p = self.running[pid]
                item.update(status="running", mode=p.mode, workers=p.runner.enabled, active=len(p.runner.active))
            elif not (path / ".board" / "project.json").exists():
                item.update(status="missing")
            else:
                item.update(status="paused")
            if item["status"] != "missing":
                counts: dict[str, int] = {}
                for t in Board(path).list():
                    counts[t["status"]] = counts.get(t["status"], 0) + 1
                item["counts"] = counts
            out.append(item)
        order = {"running": 0, "paused": 1, "missing": 2}
        return sorted(out, key=lambda i: (order[i["status"]], -i["added"]))

    def add_existing(self, path: str) -> str:
        root = Path(path).expanduser().resolve()
        if not root.is_dir():
            raise ValueError(f"no such folder: {root}")
        board = Board(root)
        board.init()
        pid = board.project()["id"]
        other = config.projects().get(pid)
        if other and Path(other["path"]).resolve() != root and (Path(other["path"]) / ".board").exists():
            raise ValueError(f"this board has the same project id as {other['path']} (a copied folder?). "
                             "Delete .board/project.json in the copy to give it its own id.")
        config.remember(pid, root, board.project()["name"])
        return pid

    def create(self, name: str, parent: str = "", git: bool = True, scope: str = "", repo: str = "") -> str:
        name = name.strip() or (github.parse_remote(repo) or repo).split("/")[-1].strip()
        if not name:
            raise ValueError("name is required")
        folder = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name).strip(" .") or "project"
        root = Path(parent or config.settings()["projects_dir"]).expanduser() / folder
        if root.exists() and any(root.iterdir()):
            raise ValueError(f"{root} already exists and is not empty; use Add existing folder instead")
        if repo.strip():  # clone an existing GitHub repo instead of starting empty
            if root.exists():
                root.rmdir()
            github.clone(repo, root)
            exclude = root / ".git" / "info" / "exclude"
            exclude.parent.mkdir(parents=True, exist_ok=True)
            with exclude.open("a", encoding="utf-8") as f:
                f.write("\n# Orca Pod board (synced separately)\n.board/\n")
            git = False
        root.mkdir(parents=True, exist_ok=True)
        if git:
            _git(root, "-c", "init.defaultBranch=main", "init", "-q")
            (root / "README.md").write_text(f"# {name}\n", encoding="utf-8")
            # keep the board out of project history without touching .gitignore
            _git(root, "add", "README.md")
            _git(root, "commit", "-q", "-m", "Initial commit")
            exclude = root / ".git" / "info" / "exclude"
            exclude.parent.mkdir(parents=True, exist_ok=True)
            with exclude.open("a", encoding="utf-8") as f:
                f.write("\n# Orca Pod board (synced separately)\n.board/\n")
        board = Board(root)
        board.init()
        project = board.project()
        if project["name"] != name:  # display name may differ from the folder name
            project["name"] = name
            board._write(board.project_file, json.dumps(project, indent=2))
        board.set_scope(scope.strip() + "\n" if scope.strip() else f"# Scope: {name}\n\nDescribe the goal, "
                        "constraints and conventions here. Every agent receives this.\n")
        config.remember(project["id"], root, name)
        return project["id"]

    def start(self, pid: str, mode: str = "local", run: bool | None = None, concurrency: int | None = None) -> Project:
        if mode not in MODES:
            raise ValueError("sharing (host online / join) is not available yet; run the project offline for now")
        with self._lock:
            if pid in self.running:
                return self.running[pid]
            entry = config.projects().get(pid)
            if not entry:
                raise KeyError(pid)
            board = Board(Path(entry["path"]))
            if not board.project_file.exists():
                raise ValueError(f"project folder is missing: {entry['path']}")
            board.init()
            s = config.settings()
            proj = Project(board, concurrency or s["concurrency"], s["start_workers"] if run is None else run)
            self.running[pid] = proj
            config.remember(pid, board.root, board.project()["name"], running=True)
            return proj

    def stop(self, pid: str, remember: bool = True):
        with self._lock:
            proj = self.running.pop(pid, None)
        if proj:
            proj.stop()
            if remember:
                config.remember(pid, proj.board.root, proj.board.project()["name"], running=False)

    def forget(self, pid: str):
        self.stop(pid)
        config.forget(pid)

    def resume(self):
        """Start the projects that were running when Orca Pod last closed."""
        for pid, e in config.projects().items():
            if e.get("running"):
                try:
                    self.start(pid)
                except (KeyError, ValueError, OSError):
                    config.remember(pid, Path(e["path"]), e.get("name", ""), running=False)

    def shutdown(self):
        for pid in list(self.running):
            self.stop(pid, remember=False)  # keep running=True so they resume next time
        kill_children()  # planner/advisor runs
        github.login_cancel()  # a GitHub sign-in still waiting for approval
