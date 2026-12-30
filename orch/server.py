"""Stdlib HTTP server: the project overview at /, each running project's board at /p/<id>/, JSON APIs."""

from __future__ import annotations
import json
import os
import re
import signal
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__, archive, checks, config, github, updater
from .app import App, Project
from .store import STATUSES, whoami

STATIC = Path(__file__).parent / "static"
PROJECT_PATH = re.compile(r"^/p/([0-9a-f]{32})(/.*)?$")
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}


def open_path(target: Path):
    """Open a folder in the platform's file manager."""
    if sys.platform == "win32":
        os.startfile(target)  # noqa: S606 - local folder chosen by the user
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(target)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _redirect(self, to):
            self.send_response(302)
            self.send_header("Location", to)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            if isinstance(body, dict):
                body.pop("by", None)  # authorship comes from the server, never from the request
            return body

        def _query(self):
            return dict(kv.split("=", 1) for kv in self.path.partition("?")[2].split("&") if "=" in kv)

        def _trusted(self) -> bool:
            """Only this machine's browser may use the API. Checking Host blocks DNS rebinding; requiring a JSON
            content type on writes forces a CORS preflight (which we never approve), so other websites open in
            the same browser cannot create tasks or start agents."""
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            if host not in LOCAL_HOSTS:
                return False
            origin = self.headers.get("Origin")
            if origin and re.sub(r"^https?://", "", origin).rsplit(":", 1)[0] not in LOCAL_HOSTS:
                return False
            if self.command != "GET" and not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return False
            return True

        def _guard(self, fn):
            if not self._trusted():
                return self._send(403, {"error": "forbidden"})
            try:
                fn()
            except (BrokenPipeError, ConnectionResetError):
                pass  # the browser went away mid-response
            except KeyError as e:
                self._send(404, {"error": f"not found: {e}"})
            except (ValueError, TypeError) as e:
                self._send(400, {"error": str(e)})
            except (github.GitHubError, updater.UpdateError) as e:
                self._send(502, {"error": str(e)})
            except (RuntimeError, OSError) as e:
                self._send(500, {"error": str(e)})

        def _dispatch(self):
            path = self.path.split("?")[0]
            m = PROJECT_PATH.match(path)
            if m:
                rest = m.group(2) or ""
                if rest == "":
                    return self._redirect(f"/p/{m.group(1)}/")
                if rest == "/" and self.command == "GET":
                    return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
                if rest.startswith("/api/"):
                    return self._project(app.get(m.group(1)), rest)
            elif path == "/" and self.command == "GET":
                return self._send(200, (STATIC / "home.html").read_bytes(), "text/html; charset=utf-8")
            elif path.startswith("/static/") and self.command == "GET":
                m = re.match(r"^/static/([a-z0-9_-]+\.(css|js|svg))$", path)
                if m and (STATIC / m.group(1)).is_file():
                    kind = {"css": "text/css", "js": "text/javascript", "svg": "image/svg+xml"}[m.group(2)]
                    return self._send(200, (STATIC / m.group(1)).read_bytes(), f"{kind}; charset=utf-8")
            elif path.startswith("/api/app/"):
                return self._app(path)
            self._send(404, {"error": "not found"})

        do_GET = do_POST = do_PATCH = do_DELETE = lambda self: self._guard(self._dispatch)

        # overview, projects, settings, setup checks
        def _app(self, p):
            if self.command == "GET":
                if p == "/api/app/overview":
                    s = config.settings()
                    return self._send(200, {"projects": app.overview(), "settings": s, "platform": checks.PLATFORM,
                                            "version": __version__,
                                            "suggested_name": s["name"] or whoami()})
                if p == "/api/app/checks":
                    return self._send(200, checks.run_all())
                if p == "/api/app/github":
                    return self._send(200, github.account(refresh=self._query().get("refresh") == "1"))
                if p == "/api/app/update":
                    return self._send(200, {**updater.status(force=self._query().get("force") == "1"),
                                            "agents_running": app.agents_running()})
            elif self.command == "POST":
                b = self._body()
                if p == "/api/app/settings":
                    return self._send(200, config.save_settings(**b))
                if p == "/api/app/github/login":
                    return self._send(200, github.login_start())
                if p == "/api/app/github/cancel":
                    github.login_cancel()
                    return self._send(200, {})
                if p == "/api/app/github/logout":
                    return self._send(200, github.logout())
                if p in ("/api/app/update/apply", "/api/app/update/rollback"):
                    n = app.agents_running()
                    if n and not b.get("force"):
                        raise ValueError(f"{n} agent(s) are running; they will be stopped and their tasks resume "
                                         "after the restart. Confirm to continue.")
                    version = updater.apply() if p.endswith("apply") else updater.rollback()
                    self._send(200, {"version": version, "restarting": True})
                    app.request_restart()
                    return
                if p == "/api/app/projects":
                    pid = app.create(b.get("name", ""), b.get("parent", ""), bool(b.get("git", True)), b.get("scope", ""),
                                     b.get("repo", ""))
                    if b.get("start"):
                        app.start(pid)
                    return self._send(200, {"id": pid})
                if p == "/api/app/projects/add":
                    return self._send(200, {"id": app.add_existing(b.get("path", ""))})
                m = re.match(r"^/api/app/projects/([0-9a-f]{32})/(start|stop|forget|open)$", p)
                if m:
                    pid, act = m.groups()
                    if act == "start":
                        app.start(pid, b.get("mode", "local"))
                    elif act == "stop":
                        app.stop(pid)
                    elif act == "forget":
                        app.forget(pid)
                    else:
                        open_path(Path(config.projects()[pid]["path"]))
                    return self._send(200, {})
            self._send(404, {"error": "not found"})

        # one project's board API
        def _project(self, proj: Project, p):
            board, runner, advisor = proj.board, proj.runner, proj.advisor
            tid = p.split("/")[3] if p.startswith("/api/tasks/") and p.count("/") >= 3 else None
            if self.command == "GET":
                if p == "/api/state":
                    q = self._query()
                    if q.get("client"):
                        proj.touch(q["client"], q.get("idle") == "1")
                    return self._send(200, {
                        "members": proj.members(),
                        "scope": board.scope(), "tasks": board.list(), "statuses": STATUSES,
                        "runner": {"enabled": runner.enabled, "active": sorted(runner.active),
                                   "concurrency": runner.concurrency, "worktrees": runner.use_worktrees},
                        "planning": proj.planning, "attention": advisor.attention(),
                        "orbs": advisor.orbs(), "settings": board.settings(),
                        "drafting": sorted(advisor.drafting),
                        "project": board.project(), "user": board.user, "mode": proj.mode})
                if p == "/api/project":
                    return self._send(200, {**board.project(), "user": board.user, "node": board.node, "mode": proj.mode})
                if p == "/api/journal":
                    return self._send(200, {"events": board.journal(int(self._query().get("after", 0)))})
                if p == "/api/advisor":
                    return self._send(200, {"messages": board.messages(), "busy": advisor.busy, "error": advisor.error})
                if p == "/api/archive":
                    return self._send(200, archive.preview(board))
                if p == "/api/git":
                    return self._send(200, runner.git_preview())
                if p == "/api/events":
                    lines, nxt = board.events_since(int(self._query().get("after", 0)))
                    return self._send(200, {"lines": lines, "next": nxt})
                if tid and p.endswith("/log"):
                    lp = board.log_path(tid)
                    return self._send(200, {"log": lp.read_text(encoding="utf-8", errors="replace") if lp.exists() else ""})
                if tid and p.endswith("/history"):
                    return self._send(200, {"history": board.history(tid)})
                if p == "/api/github":
                    return self._send(200, {"account": github.account(), "repo": github.repo_status(board.root)})
            elif self.command == "POST":
                b = self._body()
                if p == "/api/tasks":
                    return self._send(200, board.create(b["title"], b.get("description", ""), b.get("deps"),
                                                        b.get("inputs"), b.get("outputs"), b.get("status", "backlog")))
                if p == "/api/scope":
                    board.set_scope(b["scope"])
                    return self._send(200, {})
                if p == "/api/plan":
                    if proj.planning["busy"]:
                        return self._send(409, {"error": "planner already running"})
                    proj.planning["busy"] = True
                    threading.Thread(target=proj.run_plan, args=(b["goal"],), daemon=True).start()
                    return self._send(202, {})
                if p == "/api/open":
                    target = board.task_dir(b["task"]) if b.get("task") else board.root
                    open_path(target)
                    return self._send(200, {"path": str(target)})
                if p == "/api/advisor":
                    if advisor.busy:
                        return self._send(409, {"error": "advisor is still answering"})
                    advisor.busy = True  # set before the thread starts so a second request cannot slip in
                    threading.Thread(target=advisor.ask, args=(b["text"],), daemon=True).start()
                    return self._send(202, {})
                if p == "/api/advisor/apply":
                    return self._send(200, advisor.apply(b["action"]))
                if tid and p.endswith("/answer"):
                    return self._send(200, advisor.answer(tid, b["answer"]))
                if tid and p.endswith("/draft"):
                    board.get(tid)
                    if tid not in advisor.drafting:
                        threading.Thread(target=advisor.draft_answer, args=(tid,), daemon=True).start()
                    return self._send(202, {})
                if p == "/api/settings":
                    return self._send(200, board.set_settings(**b))
                if p == "/api/archive":
                    return self._send(200, archive.archive(board, b.get("repo", ""), b.get("visibility", "private")))
                if p == "/api/git/init":
                    runner.init_git()
                    return self._send(200, {"worktrees": runner.use_worktrees})
                if p == "/api/runner":
                    runner.enabled = bool(b["enabled"])
                    return self._send(200, {})
                if p == "/api/github/publish":
                    repo = github.publish(board.root, b.get("name") or board.root.name, b.get("visibility", "private"))
                    board.event("github", f"published to {repo['url']}")
                    return self._send(200, repo)
                if p == "/api/github/fetch":
                    return self._send(200, github.fetch(board.root))
                if p == "/api/github/pull":
                    repo = github.pull(board.root)
                    board.event("github", f"pulled {repo['base']} from GitHub")
                    return self._send(200, repo)
                if tid and p.endswith("/pr/ready"):
                    t = board.get(tid)
                    github.mark_ready(board.root, t["pr"]["number"])
                    return self._send(200, proj.refresh_pr(tid))
                if tid and p.endswith("/pr/refresh"):
                    return self._send(200, proj.refresh_pr(tid))
                if tid and p.endswith("/pr"):
                    t = board.get(tid)
                    if (t.get("pr") or {}).get("state") == "OPEN":
                        return self._send(200, proj.refresh_pr(tid))
                    pr = github.open_pr(board.root, board.dir / "worktrees" / tid, t)
                    board.event(tid, f"opened pull request #{pr['number']}: {pr['url']}")
                    board.update(tid, pr=pr)
                    return self._send(200, proj.refresh_pr(tid))
                if tid and p.endswith("/merge"):
                    t = board.get(tid)
                    if tid in runner.active:
                        raise ValueError(f"{tid} is running; wait for it to finish")
                    pr = github.merge_pr(board.root, board.dir / "worktrees" / tid, t)
                    board.event(tid, f"merged pull request #{pr['number']} and pulled {github.base_branch(board.root)}")
                    return self._send(200, board.update(tid, pr={**t["pr"], **pr}, status="done"))
                if tid and p.endswith("/resolve"):
                    t = board.get(tid)
                    if tid in runner.active:
                        raise ValueError(f"{tid} is running; wait for it to finish")
                    base = github.base_branch(board.root)
                    if github.update_from_base(board.root, board.dir / "worktrees" / tid, t):
                        if (t.get("pr") or {}).get("number"):
                            github.git(board.root, "push", "origin", f"{t['branch']}:{t['branch']}", remote=True)
                        board.event(tid, f"merged the latest {base} into {t['branch']} cleanly")
                        return self._send(200, proj.refresh_pr(tid) if (t.get("pr") or {}).get("number") else board.get(tid))
                    note = (f"This task's branch {t['branch']} conflicts with {base}. In your working directory run "
                            f"`git fetch origin` and `git merge origin/{base}`, resolve every conflict keeping the intent "
                            f"of both sides, run the tests, and commit the merge.")
                    board.event(tid, f"conflicts with {base}; sent back to the agent to resolve")
                    return self._send(200, board.update(tid, status="ready", qa=t["qa"] + [{"q": f"Merge conflict with {base}", "a": note}]))
            elif self.command == "PATCH" and tid:
                return self._send(200, board.update(tid, **self._body()))
            elif self.command == "DELETE" and tid:
                board.delete(tid)
                return self._send(200, {})
            self._send(404, {"error": "not found"})

    return Handler


def serve(app: App, port: int, open_url: str | None = None):
    handler = make_handler(app)
    for p in range(port, port + 20):  # another copy may already hold the port
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", p), handler)
            break
        except OSError:
            continue
    else:
        raise SystemExit(f"no free port in {port}-{port + 19}")
    base = f"http://127.0.0.1:{p}"
    print(f"Orca Pod at {base}/", flush=True)
    for pid in app.running:
        print(f"  {app.running[pid].board.project()['name']}: {base}/p/{pid}/", flush=True)
    if open_url is not None:
        import webbrowser
        threading.Timer(0.5, webbrowser.open, args=(base + open_url,)).start()
    app.server = srv
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        app.restart = False
    finally:
        print("stopping agents...")
        app.shutdown()
        srv.server_close()
    if app.restart:
        restart(p)


def restart(port: int):
    """Start Orca Pod again (the launcher picks up the newly installed version) on the same port."""
    argv = updater.restart_argv()
    env = {**os.environ, "ORCH_RESTARTED": "1", "ORCH_PORT": str(port)}  # come back where the browser is
    print("restarting Orca Pod...", flush=True)
    if os.name == "posix":
        os.execve(sys.executable, argv, env)
    subprocess.Popen(argv, env=env)
    sys.exit(0)
