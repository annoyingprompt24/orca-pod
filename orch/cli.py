import argparse
import threading
from pathlib import Path

from . import archive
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
    ar = sub.add_parser("archive", help="commit the board and push it to a GitHub repo")
    ar.add_argument("--repo", default="", help="repo name for first-time creation (default <project>-orch-board)")
    ar.add_argument("--public", action="store_true", help="create the repo public (default private)")
    ar.add_argument("-y", "--yes", action="store_true", help="skip the confirmation")
    a = sub.add_parser("add", help="add a task by hand")
    a.add_argument("title")
    a.add_argument("-d", "--description", default="")
    s = sub.add_parser("serve", help="run the kanban UI and worker loop")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("-j", "--concurrency", type=int, default=2)
    s.add_argument("--run", action="store_true", help="start with workers enabled")
    s.add_argument("--auto-approve", action="store_true", help="turn on auto-advance: finished tasks go straight to done")
    args = ap.parse_args()

    board = Board(Path(args.project))
    board.init()
    if args.cmd == "plan":
        for t in plan(board, args.goal, args.ready):
            print(t["id"], t["status"], t["title"], t["deps"] or "")
    elif args.cmd == "archive":
        info = archive.preview(board)
        target = info["remote"] or f"new {'public' if args.public else 'private'} repo {args.repo or info['default_repo']}"
        print(f"{info['total']} file(s) to archive -> {target}")
        for f in info["risky"]:
            print(f"  warning: possible secret: {f}")
        if not args.yes and input("Continue? [y/N] ").strip().lower() != "y":
            raise SystemExit("cancelled")
        print(archive.archive(board, args.repo, "public" if args.public else "private")["url"])
    elif args.cmd == "list":
        for t in board.list():
            print(f"{t['id']}  {t['status']:<8} {t['title']}  {t['deps'] or ''}")
    elif args.cmd == "add":
        print(board.create(args.title, args.description)["id"])
    elif args.cmd == "serve":
        if args.auto_approve:
            board.set_settings(auto_advance=True)  # saved in .board/settings.json; the header toggle changes it back
        runner = Runner(board, args.concurrency)
        runner.enabled = args.run
        advisor = Advisor(board, runner)
        runner.on_blocked = lambda tid: threading.Thread(target=advisor.draft_answer, args=(tid,), daemon=True).start()
        runner.start()
        advisor.start_monitor()
        serve(board, runner, advisor, args.port)
    elif args.cmd == "init":
        print(f"initialised {board.dir}")
