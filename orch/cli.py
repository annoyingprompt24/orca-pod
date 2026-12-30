from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from . import archive, checks, config
from .app import App
from .runner import plan
from .server import serve
from .store import Board


def _utf8():
    """Windows: rerun in UTF-8 mode so scope, logs and task text are read and written as UTF-8 everywhere."""
    if sys.platform == "win32" and not sys.flags.utf8_mode and not os.environ.get("ORCH_NO_UTF8_RELAUNCH"):
        env = {**os.environ, "ORCH_NO_UTF8_RELAUNCH": "1"}
        argv = list(getattr(sys, "orig_argv", [])) or [sys.executable, "-m", "orch", *sys.argv[1:]]
        raise SystemExit(subprocess.call([sys.executable, "-X", "utf8", *argv[1:]], env=env))


def _restart_port() -> int:
    """After an update Orca Pod restarts on the port it had (set by server.restart)."""
    try:
        return int(os.environ.pop("ORCH_PORT", "0"))
    except ValueError:
        return 0


def main():
    _utf8()
    ap = argparse.ArgumentParser(prog="orcapod", description="Orca Pod: a multi-agent kanban for Claude Code")
    ap.add_argument("-C", "--project", default=".", help="project directory (default: cwd)")
    sub = ap.add_subparsers(dest="cmd")
    st = sub.add_parser("start", help="open the project overview (default when no command is given)")
    st.add_argument("--port", type=int, help="port (default from settings, 8765)")
    st.add_argument("--no-browser", action="store_true", help="do not open a browser")
    sub.add_parser("doctor", help="check that Claude Code, git and Tailscale are set up")
    sub.add_parser("version", help="print the version and check for updates")
    sub.add_parser("update", help="install the latest release (installed copies) and exit")
    sub.add_parser("init", help="create .board/ in the project")
    p = sub.add_parser("plan", help="have the planner agent fill the backlog")
    p.add_argument("goal")
    p.add_argument("--ready", action="store_true", help="skip the backlog approval gate")
    sub.add_parser("list", help="print tasks")
    ar = sub.add_parser("archive", help="commit the board and push it to a GitHub repo")
    ar.add_argument("--repo", default="", help="repo name for first-time creation (default <project>-orca-pod-board)")
    ar.add_argument("--public", action="store_true", help="create the repo public (default private)")
    ar.add_argument("-y", "--yes", action="store_true", help="skip the confirmation")
    a = sub.add_parser("add", help="add a task by hand")
    a.add_argument("title")
    a.add_argument("-d", "--description", default="")
    s = sub.add_parser("serve", help="start one project (-C) and its board, without opening a browser")
    s.add_argument("--port", type=int, help="port (default from settings, 8765)")
    s.add_argument("-j", "--concurrency", type=int, help="worker slots (default from settings, 2)")
    s.add_argument("--run", action="store_true", help="start with workers enabled")
    s.add_argument("--auto-approve", action="store_true", help="turn on auto-advance: finished tasks go straight to done")
    args = ap.parse_args()
    cmd = args.cmd or "start"

    if cmd == "start":
        app = App()
        app.resume()
        settings = config.settings()
        # plain `orcapod` has no subcommand, so start's options may be absent
        restarted = os.environ.pop("ORCH_RESTARTED", "")  # after an update the open page reconnects by itself
        url = "/" if settings["open_browser"] and not getattr(args, "no_browser", False) and not restarted else None
        serve(app, getattr(args, "port", None) or _restart_port() or settings["port"], open_url=url)
        return
    if cmd == "doctor":
        res = checks.run_all()
        for i in res["items"]:
            mark = "ok " if i["ok"] else ("!! " if i["required"] else "-- ")
            print(f"{mark}{i['name']:<11} {i['detail']}")
            if not i["ok"] and i.get("fix"):
                print(f"   fix: {i['fix']}")
        print("ready" if res["ready"] else "not ready: fix the items marked !!")
        raise SystemExit(0 if res["ready"] else 1)

    if cmd == "version":
        from . import __version__, updater
        st = updater.status(force=True)
        print(f"Orca Pod {__version__} ({st['kind']})")
        if st.get("error"):
            print(f"update check failed: {st['error']}")
        elif st.get("available"):
            print(f"Orca Pod {st['latest']} is available. {st['how']}")
        elif st["repo"]:
            print("up to date")
        return
    if cmd == "update":
        from . import updater
        try:
            print(f"updated to {updater.apply()}; restart Orca Pod to use it")
        except updater.UpdateError as e:
            raise SystemExit(str(e))
        return

    board = Board(Path(args.project))
    board.init()
    if cmd == "plan":
        for t in plan(board, args.goal, args.ready):
            print(t["id"], t["status"], t["title"], t["deps"] or "")
    elif cmd == "archive":
        info = archive.preview(board)
        target = info["remote"] or f"new {'public' if args.public else 'private'} repo {args.repo or info['default_repo']}"
        print(f"{info['total']} file(s) to archive -> {target}")
        for f in info["risky"]:
            print(f"  warning: possible secret: {f}")
        if not args.yes and input("Continue? [y/N] ").strip().lower() != "y":
            raise SystemExit("cancelled")
        print(archive.archive(board, args.repo, "public" if args.public else "private")["url"])
    elif cmd == "list":
        for t in board.list():
            print(f"{t['id']}  {t['status']:<8} {t['title']}  {t['deps'] or ''}")
    elif cmd == "add":
        print(board.create(args.title, args.description)["id"])
    elif cmd == "serve":
        if args.auto_approve:
            board.set_settings(auto_advance=True)  # saved in the board; the header toggle changes it back
        app = App()
        pid = app.add_existing(str(board.root))
        app.start(pid, run=args.run, concurrency=args.concurrency)
        serve(app, args.port or _restart_port() or config.settings()["port"])
    elif cmd == "init":
        print(f"initialised {board.dir}")
