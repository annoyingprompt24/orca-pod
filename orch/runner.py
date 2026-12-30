"""Planner and worker loop. Every agent is a `claude -p` subprocess sharing the board."""

from __future__ import annotations
import ctypes
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .github import commit_task
from .store import Board

PLAN_SCHEMA = {
    "type": "object",
    "required": ["tasks"],
    "properties": {"tasks": {"type": "array", "items": {
        "type": "object",
        "required": ["ref", "title", "description"],
        "properties": {
            "ref": {"type": "string", "description": "short local key, e.g. 'a'"},
            "title": {"type": "string"},
            "description": {"type": "string", "description": "what to do and the acceptance criteria"},
            "deps": {"type": "array", "items": {"type": "string"},
                     "description": "refs of new tasks, or existing ids like T-003"},
            "inputs": {"type": "array", "items": {"type": "string"},
                       "description": "files or facts the agent needs"},
            "outputs": {"type": "array", "items": {"type": "string"},
                        "description": "files or results the task must produce"},
        }}}},
}

WORKER_TOOLS = ["Read", "Edit", "Write", "Glob", "Grep", "Bash"]
PLANNER_TOOLS = ["Read", "Glob", "Grep"]


_children: set[subprocess.Popen] = set()


def _die_with_parent():
    """Linux: have the kernel SIGTERM the agent if this process dies, even on kill -9."""
    try:
        ctypes.CDLL("libc.so.6").prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
    except (OSError, AttributeError):  # not Linux
        pass


def kill_children():
    for proc in list(_children):
        proc.terminate()


def _git(cwd: Path, *args) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


def has_commits(root: Path) -> bool:
    return _git(root, "rev-parse", "HEAD").returncode == 0


def run_claude(prompt: str, cwd: Path, tools: list[str], extra=None, on_event=None,
               permission_mode="acceptEdits", track: set | None = None) -> dict:
    """Run claude headless, streaming events to on_event. Returns the final result event."""
    exe = shutil.which("claude")  # resolves claude.exe / claude.cmd on Windows
    if not exe:
        return {"is_error": True, "result": "Claude Code (`claude`) is not installed or not on PATH; see the setup wizard"}
    cmd = [exe, "-p", prompt, "--output-format", "stream-json", "--verbose",
           "--permission-mode", permission_mode, "--allowedTools", *tools, *(extra or [])]
    proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                            preexec_fn=_die_with_parent if sys.platform.startswith("linux") else None,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    _children.add(proc)
    if track is not None:
        track.add(proc)
    final = {}
    for line in proc.stdout:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "result":
            final = ev
        elif on_event:
            on_event(ev)
    err = proc.stderr.read()
    proc.wait()
    _children.discard(proc)
    if track is not None:
        track.discard(proc)
    if not final:
        final = {"is_error": True, "result": err.strip() or f"claude exited {proc.returncode}"}
    return final


def describe(ev: dict) -> list[str]:
    """Condense a stream event into readable log lines."""
    out = []
    if ev.get("type") == "assistant":
        for block in ev.get("message", {}).get("content", []):
            if block.get("type") == "text" and block["text"].strip():
                out.append(block["text"].strip())
            elif block.get("type") == "tool_use":
                arg = next(iter(block.get("input", {}).values()), "")
                out.append(f"-> {block['name']}({str(arg)[:120]})")
    return out


def structured(res: dict) -> dict:
    """The JSON object from a --json-schema run."""
    data = res.get("structured_output")
    return data if data is not None else json.loads(res["result"])


def plan(board: Board, goal: str, auto_ready=False) -> list[dict]:
    existing = "\n".join(f"{t['id']} [{t['status']}] {t['title']}" for t in board.list()) or "(none)"
    prompt = f"""You are the planner for a multi-agent workflow. Break the goal into small,
independently executable tasks for coding agents. Each task should be completable in one focused
session and list the inputs it needs and outputs it produces so later tasks can build on them.
Use deps to express ordering. Do not duplicate existing tasks.

# Shared scope
{board.scope()}

# Existing tasks
{existing}

# Goal
{goal}"""
    board.event("plan", f"planning: {goal[:100]}")
    res = run_claude(prompt, board.root, PLANNER_TOOLS, permission_mode="plan",
                     extra=["--json-schema", json.dumps(PLAN_SCHEMA)],
                     on_event=lambda ev: [board.event("plan", l) for l in describe(ev)])
    if res.get("is_error"):
        board.event("plan", f"FAILED: {res.get('result', '')[:200]}")
        raise RuntimeError(res.get("result", "planner failed"))
    data = structured(res)
    ids, created = {}, []
    for item in data["tasks"]:
        t = board.create(item["title"], item["description"], inputs=item.get("inputs"),
                         outputs=item.get("outputs"), status="ready" if auto_ready else "backlog", by="planner")
        ids[item["ref"]] = t["id"]
        created.append((t, item.get("deps", [])))
    out = []
    for t, deps in created:
        out.append(board.update(t["id"], by="planner", deps=[ids.get(d, d) for d in deps]))
    board.event("plan", f"added {len(out)} tasks: " + ", ".join(t["id"] for t in out))
    return out


class Runner:
    def __init__(self, board: Board, concurrency=2):
        self.board = board
        self.agent = f"agent:{board.user}"  # whose subscription runs the work
        self.requested = concurrency
        self.use_worktrees = has_commits(board.root)
        self.concurrency = concurrency if self.use_worktrees else 1
        self.enabled = False
        self.on_blocked = None  # called with a task id when a worker asks a question
        self.active: set[str] = set()
        self.procs: set[subprocess.Popen] = set()  # this runner's agents only
        self._stop = threading.Event()
        self.stopping = threading.Event()
        self._pool = ThreadPoolExecutor(max_workers=self.concurrency)
        for t in board.list():  # recover from a crash mid-run
            if t["status"] == "running":
                board.update(t["id"], by="orca-pod (crash recovery)", status="ready")

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def git_preview(self) -> dict:
        """What an initial commit would include (honours .gitignore when a repo already exists)."""
        root = self.board.root
        if has_commits(root):
            return {"commits": True, "files": [], "total": 0}
        if _git(root, "rev-parse", "--is-inside-work-tree").returncode == 0:
            names = _git(root, "ls-files", "--others", "--exclude-standard", "--cached").stdout.split("\n")
        else:  # no repo yet; list files, minus the usual junk (a .gitignore will apply once it is initialised)
            skip = {".git", ".board", "node_modules", "__pycache__", ".venv"}
            names = [str(p.relative_to(root)) for p in sorted(root.rglob("*"))
                     if p.is_file() and not skip & set(p.relative_to(root).parts)]
        files = [f for f in names if f and not f.startswith(".board/")]
        return {"commits": False, "files": files[:200], "total": len(files)}

    def init_git(self) -> None:
        """git init (if needed) and make an initial commit, then switch to per-task worktrees."""
        root = self.board.root
        if not has_commits(root):
            if self.active:  # agents edit the shared tree until this commit exists; do not snapshot half-done work
                raise ValueError("wait for running tasks to finish before the initial commit")
            if _git(root, "rev-parse", "--is-inside-work-tree").returncode:
                r = _git(root, "init", "-q")
                if r.returncode:
                    raise RuntimeError(r.stderr.strip())
            # keep the board's own files out of project history without touching the user's .gitignore
            exclude = Path(_git(root, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude").stdout.strip())
            exclude.parent.mkdir(parents=True, exist_ok=True)
            if ".board/" not in (exclude.read_text() if exclude.exists() else ""):
                with exclude.open("a") as f:
                    f.write("\n# Orca Pod board (synced separately)\n.board/\n")
            for cmd in (["add", "-A"], ["commit", "-q", "--allow-empty", "-m", "Initial commit"]):
                r = _git(root, *cmd)
                if r.returncode:
                    raise RuntimeError((r.stderr or r.stdout).strip())
            self.board.event("orca-pod", "made initial commit; tasks can now run in parallel worktrees")
        self.enable_worktrees()

    def enable_worktrees(self):
        """Once the project has a commit, new tasks run in worktrees at the requested concurrency."""
        if self.use_worktrees or not has_commits(self.board.root):
            return
        self.use_worktrees = True
        self.concurrency = self.requested
        old, self._pool = self._pool, ThreadPoolExecutor(max_workers=self.concurrency)
        old.shutdown(wait=False)  # tasks already running finish in the old pool

    def shutdown(self):
        """Stop scheduling, terminate running agents and put their tasks back to ready."""
        self.stopping.set()
        self._stop.set()
        for proc in list(self.procs):
            proc.terminate()
        self._pool.shutdown(wait=True)

    def runnable(self) -> list[dict]:
        """Ready tasks whose dependencies are done, in the order they will be picked up."""
        return list(self._runnable())

    def _runnable(self):
        done = {t["id"] for t in self.board.list() if t["status"] == "done"}
        for t in self.board.list():
            if t["status"] == "ready" and t["id"] not in self.active and set(t["deps"]) <= done:
                yield t

    def _loop(self):
        while not self._stop.is_set():
            if self.enabled:
                for t in self._runnable():
                    if self.stopping.is_set() or len(self.active) >= self.concurrency:
                        break
                    self.active.add(t["id"])
                    self.board.update(t["id"], by=self.agent, status="running", error="")
                    self._pool.submit(self._work, t["id"])
            time.sleep(2)

    def _prompt(self, task: dict, art: Path, cwd: Path) -> str:
        parts = [f"# Shared scope\n{self.board.scope()}", f"# Your task: {task['id']} {task['title']}\n{task['description']}"]
        if task["inputs"]:
            parts.append("# Inputs\n" + "\n".join(f"- {i}" for i in task["inputs"]))
        for dep in task["deps"]:
            d = self.board.get(dep)
            files = [str(p) for p in self.board.artifact_dir(dep).rglob("*") if p.is_file()]
            parts.append(f"# Upstream {dep}: {d['title']}\nSummary: {d['summary']}\nArtifacts: {', '.join(files) or 'none'}")
        if task["outputs"]:
            parts.append("# Required outputs\n" + "\n".join(f"- {o}" for o in task["outputs"]))
        if task.get("qa"):
            parts.append("# Clarifications from the human\n" + "\n".join(f"Q: {x['q']}\nA: {x['a']}" for x in task["qa"]))
        if task.get("attempts", 0) > 1:
            parts.append(f"""# Resuming
A previous attempt at this task was interrupted, sent back for rework, or paused to ask a question. Partial work may already exist in {cwd}
(check `git status` and `git diff`) and in {art}. Review it and continue from there rather than starting over.""")
        parts.append(f"""# Rules
- Put any notes, reports or data that other agents may need in {art} (shared across agents).
- Make code changes in the current directory.
- If you cannot proceed without a decision or fact only the human can give, stop and make your final message
  exactly `QUESTION: <one specific question>`. Do not guess on anything important; do not ask trivial questions.
- Otherwise finish with a short summary (under 150 words) of what you did and where the outputs are.""")
        return "\n\n".join(parts)

    def _work(self, tid: str):
        board = self.board
        task = board.get(tid)
        attempt = task.get("attempts", 0) + 1
        board.update(tid, by=self.agent, attempts=attempt)
        task["attempts"] = attempt
        log = board.log_path(tid).open("a", buffering=1)
        log.write(f"\n--- attempt {attempt} ---\n")

        def emit(ev):
            for line in describe(ev):
                log.write(line + "\n")
                board.event(tid, line)

        board.event(tid, f"started: {task['title']}")
        try:
            cwd, extra = board.root, []
            if self.use_worktrees:
                wt, branch = board.dir / "worktrees" / tid, f"task/{tid}"
                if not wt.exists():
                    r = _git(board.root, "worktree", "add", "-B", branch, str(wt))
                    if r.returncode:
                        raise RuntimeError(r.stderr)
                cwd = wt
                board.update(tid, by=self.agent, branch=branch)
            art = board.artifact_dir(tid)
            extra = ["--add-dir", str(board.artifacts)]
            res = run_claude(self._prompt(task, art, cwd), cwd, WORKER_TOOLS, extra=extra,
                             on_event=emit, track=self.procs)
            if self.stopping.is_set():
                log.write("\n== interrupted by shutdown ==\n")
                board.event(tid, "interrupted by shutdown; back to ready")
                board.update(tid, by=self.agent, status="ready")
                return
            summary = res.get("result", "")
            log.write(f"\n== finished ({res.get('subtype', '')}) ==\n{summary}\n")
            if not res.get("is_error") and summary.lstrip().startswith("QUESTION:"):
                question = summary.lstrip()[len("QUESTION:"):].strip()
                board.update(tid, by=self.agent, status="blocked", question=question, draft="")
                board.event(tid, f"BLOCKED: {question[:200]}")
                if self.on_blocked:
                    self.on_blocked(tid)
            elif res.get("is_error"):
                board.update(tid, by=self.agent, status="failed", error=summary[:500])
                board.event(tid, f"FAILED: {summary[:200]}")
            else:
                auto = board.get(tid)["auto_advance"]  # re-read: the human may have changed it mid-run
                if auto is None:
                    auto = board.settings()["auto_advance"]
                nxt = "done" if auto else "review"
                if self.use_worktrees:  # put the agent's work on its branch so it can be reviewed, pushed and merged
                    try:
                        if commit_task(cwd, {**board.get(tid), "summary": summary}):
                            board.event(tid, f"committed work to {board.get(tid)['branch']}")
                    except Exception as e:  # noqa: BLE001 - never lose the result over a commit problem
                        board.event(tid, f"could not commit work: {e}")
                board.event(tid, f"finished -> {nxt}" + (" (auto-advance)" if auto else ""))
                board.update(tid, by=self.agent, status=nxt, summary=summary)
        except Exception as e:  # noqa: BLE001 - surface any failure on the card
            log.write(f"\nERROR: {e}\n")
            board.event(tid, f"ERROR: {e}")
            board.update(tid, by=self.agent, status="failed", error=str(e)[:500])
        finally:
            log.close()
            self.active.discard(tid)
