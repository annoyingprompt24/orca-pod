# orch

Tiny multi-agent kanban for Claude Code. Zero dependencies (Python 3.10+, `claude` CLI on PATH).

All agents share state through `.board/` in the target project:

- `scope.md` – shared brief, injected into every agent
- `tasks/T-nnn.json` – tasks (status, deps, inputs, outputs, summary)
- `artifacts/T-nnn/` – each task's outputs; downstream tasks are told where they are
- `logs/T-nnn.log` – condensed live agent log

## Use

    python -m orch -C /path/to/project serve --run      # board at http://127.0.0.1:8765
    python -m orch -C /path/to/project plan "goal"      # or plan from the CLI

Flow: Plan → cards land in **backlog** → drag to **ready** (your approval) → workers run them
once deps are **done** → result lands in **review** → Approve → **done** (unblocks dependents).

If the project is a git repo with commits, each task runs in its own worktree/branch
(`task/T-nnn`, under `.board/worktrees/`); otherwise concurrency is forced to 1.
Workers get `Read Edit Write Glob Grep Bash` headless; edit `WORKER_TOOLS` in `orch/runner.py` to tighten.
