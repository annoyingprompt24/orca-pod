"""Stdlib HTTP server: JSON API plus the single-page kanban."""
import json
import shutil
import signal
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import archive
from .advisor import Advisor
from .runner import Runner, plan
from .store import STATUSES, Board

STATIC = Path(__file__).parent / "static"


def make_handler(board: Board, runner: Runner, advisor: Advisor):
    planning = {"busy": False, "error": ""}

    def run_plan(goal):
        planning.update(busy=True, error="")
        try:
            plan(board, goal)
        except Exception as e:  # noqa: BLE001
            planning["error"] = str(e)[:500]
        planning["busy"] = False

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            if isinstance(body, dict):
                body.pop("by", None)  # authorship comes from the server, never from the request
            return body

        def _query(self):
            return dict(kv.split("=", 1) for kv in self.path.partition("?")[2].split("&") if "=" in kv)

        def _guard(self, fn):
            try:
                fn()
            except KeyError as e:
                self._send(404, {"error": f"not found: {e}"})
            except (ValueError, TypeError) as e:
                self._send(400, {"error": str(e)})
            except RuntimeError as e:
                self._send(500, {"error": str(e)})

        def do_GET(self):
            def go():
                p = self.path.split("?")[0]
                if p == "/":
                    self._send(200, (STATIC / "index.html").read_bytes(), "text/html")
                elif p == "/api/state":
                    self._send(200, {"scope": board.scope(), "tasks": board.list(), "statuses": STATUSES,
                                     "runner": {"enabled": runner.enabled, "active": sorted(runner.active),
                                                "concurrency": runner.concurrency, "worktrees": runner.use_worktrees},
                                     "planning": planning, "attention": advisor.attention(),
                                     "orbs": advisor.orbs(), "settings": board.settings(),
                                     "drafting": sorted(advisor.drafting),
                                     "project": board.project(), "user": board.user})
                elif p == "/api/project":
                    self._send(200, {**board.project(), "user": board.user, "node": board.node})
                elif p == "/api/journal":
                    self._send(200, {"events": board.journal(int(self._query().get("after", 0)))})
                elif p.startswith("/api/tasks/") and p.endswith("/history"):
                    self._send(200, {"history": board.history(p.split("/")[3])})
                elif p == "/api/advisor":
                    self._send(200, {"messages": board.messages(), "busy": advisor.busy, "error": advisor.error})
                elif p == "/api/archive":
                    self._send(200, archive.preview(board))
                elif p == "/api/git":
                    self._send(200, runner.git_preview())
                elif p == "/api/events":
                    lines, nxt = board.events_since(int(self._query().get("after", 0)))
                    self._send(200, {"lines": lines, "next": nxt})
                elif p.startswith("/api/tasks/") and p.endswith("/log"):
                    lp = board.log_path(p.split("/")[3])
                    self._send(200, {"log": lp.read_text() if lp.exists() else ""})
                else:
                    self._send(404, {"error": "not found"})
            self._guard(go)

        def do_POST(self):
            def go():
                b, p = self._body(), self.path
                if p == "/api/tasks":
                    self._send(200, board.create(b["title"], b.get("description", ""), b.get("deps"),
                                                 b.get("inputs"), b.get("outputs"), b.get("status", "backlog")))
                elif p == "/api/scope":
                    board.set_scope(b["scope"])
                    self._send(200, {})
                elif p == "/api/plan":
                    if planning["busy"]:
                        return self._send(409, {"error": "planner already running"})
                    threading.Thread(target=run_plan, args=(b["goal"],), daemon=True).start()
                    self._send(202, {})
                elif p == "/api/open":
                    target = board.task_dir(b["task"]) if b.get("task") else board.root
                    opener = shutil.which("xdg-open") or shutil.which("open")
                    if not opener:
                        return self._send(500, {"error": "no xdg-open found", "path": str(target)})
                    subprocess.Popen([opener, str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    self._send(200, {"path": str(target)})
                elif p == "/api/advisor":
                    if advisor.busy:
                        return self._send(409, {"error": "advisor is still answering"})
                    advisor.busy = True  # set before the thread starts so a second request cannot slip in
                    threading.Thread(target=advisor.ask, args=(b["text"],), daemon=True).start()
                    self._send(202, {})
                elif p == "/api/advisor/apply":
                    self._send(200, advisor.apply(b["action"]))
                elif p.startswith("/api/tasks/") and p.endswith("/answer"):
                    self._send(200, advisor.answer(p.split("/")[3], b["answer"]))
                elif p.startswith("/api/tasks/") and p.endswith("/draft"):
                    tid = p.split("/")[3]
                    board.get(tid)
                    if tid not in advisor.drafting:
                        threading.Thread(target=advisor.draft_answer, args=(tid,), daemon=True).start()
                    self._send(202, {})
                elif p == "/api/settings":
                    self._send(200, board.set_settings(**b))
                elif p == "/api/archive":
                    self._send(200, archive.archive(board, b.get("repo", ""), b.get("visibility", "private")))
                elif p == "/api/git/init":
                    runner.init_git()
                    self._send(200, {"worktrees": runner.use_worktrees})
                elif p == "/api/runner":
                    runner.enabled = bool(b["enabled"])
                    self._send(200, {})
                else:
                    self._send(404, {"error": "not found"})
            self._guard(go)

        def do_PATCH(self):
            self._guard(lambda: self._send(200, board.update(self.path.split("/")[3], **self._body())))

        def do_DELETE(self):
            def go():
                board.delete(self.path.split("/")[3])
                self._send(200, {})
            self._guard(go)

    return Handler


def serve(board: Board, runner: Runner, advisor: Advisor, port: int):
    handler = make_handler(board, runner, advisor)
    for p in range(port, port + 20):  # another project's board may already hold the port
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", p), handler)
            break
        except OSError:
            continue
    else:
        raise SystemExit(f"no free port in {port}-{port + 19}")
    print(f"orch board at http://127.0.0.1:{p}  (project: {board.root})", flush=True)
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        print("stopping agents...")
        runner.shutdown()
