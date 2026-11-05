import argparse
import threading
from pathlib import Path

from .advisor import Advisor
from .runner import Runner, plan
from .server import serve
from .store import Board


def main():
    ap = argparse.ArgumentParser(prog="orch", description="Multi-agent kanban orchestrator for Claude Code")
    ap.add_argument("-C", "--project", default=".", help="project directory (default: cwd)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create .board/ in the project")
    p = sub.add_parser("plan", help="have the planner agent fill the backlog")
    p.add_argument("goal")
    p.add_argument("--ready", action="store_true", help="skip the backlog approval gate")
    sub.add_parser("list", help="print tasks")
    a = sub.add_parser("add", help="add a task by hand")
    a.add_argument("title")
    a.add_argument("-d", "--description", default="")
    s = sub.add_parser("serve", help="run the kanban UI and worker loop")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("-j", "--concurrency", type=int, default=2)
    s.add_argument("--run", action="store_true", help="start with workers enabled")
    s.add_argument("--auto-approve", action="store_true", help="move finished tasks straight to done")
    args = ap.parse_args()

    board = Board(Path(args.project))
    board.init()
    if args.cmd == "plan":
        for t in plan(board, args.goal, args.ready):
            print(t["id"], t["status"], t["title"], t["deps"] or "")
    elif args.cmd == "list":
        for t in board.list():
            print(f"{t['id']}  {t['status']:<8} {t['title']}  {t['deps'] or ''}")
    elif args.cmd == "add":
        print(board.create(args.title, args.description)["id"])
    elif args.cmd == "serve":
        runner = Runner(board, args.concurrency, args.auto_approve)
        runner.enabled = args.run
        advisor = Advisor(board, runner)
        runner.on_blocked = lambda tid: threading.Thread(target=advisor.draft_answer, args=(tid,), daemon=True).start()
        runner.start()
        serve(board, runner, advisor, args.port)
    elif args.cmd == "init":
        print(f"initialised {board.dir}")
