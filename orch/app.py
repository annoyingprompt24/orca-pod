"""The orch app: every project known on this machine, and the ones currently running in this process."""
import json
import re
import subprocess
import threading
from pathlib import Path

from . import config
from .advisor import Advisor
from .runner import Runner, kill_children, plan
from .store import Board

MODES = ("local",)  # "host" and "join" arrive with board sync (docs/multi-user.md)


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
        self.runner.start()
        self.advisor.start_monitor()

    def run_plan(self, goal: str):
        self.planning.update(busy=True, error="")
        try:
            plan(self.board, goal)
        except Exception as e:  # noqa: BLE001
            self.planning["error"] = str(e)[:500]
        self.planning["busy"] = False

    def stop(self):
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

    def create(self, name: str, parent: str = "", git: bool = True, scope: str = "") -> str:
        name = name.strip()
        if not name:
            raise ValueError("name is required")
        folder = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name).strip(" .") or "project"
        root = Path(parent or config.settings()["projects_dir"]).expanduser() / folder
        if root.exists() and any(root.iterdir()):
            raise ValueError(f"{root} already exists and is not empty; use Add existing folder instead")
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
                f.write("\n# orch\n.board/\n")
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
        """Start the projects that were running when orch last closed."""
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
