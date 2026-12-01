"""Sahte MYF motoru (ENGINE_PROTOCOL.md v1): stdlib HTTP+SSE, senaryolu olaylar.

Kullanim:  python tests/fake_engine.py --port 3005 [--speed 1.0]
Testlerde: FakeEngine(port=0, home=tmp).start()
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

DIFF = """--- /dev/null
+++ b/app.py
@@ -0,0 +1,12 @@
+from flask import Flask, jsonify, request
+
+app = Flask(__name__)
+todos = []
+
+@app.post("/todos")
+def create_todo():
+    data = request.get_json()
+    todos.append({"title": data["title"], "done": False})
+    return jsonify(todos[-1]), 201
+
+if __name__ == "__main__":
+    app.run()
"""

MODELS = ["qwen3.5:9b", "qwen3-coder:30b", "llama3.1:8b"]
PERM_OPTIONS = [{"key": "1", "label": "Bir kez izin ver"}, {"key": "2", "label": "Bu dosyaya hep izin ver"},
                {"key": "3", "label": "Bu klasöre hep izin ver"}, {"key": "4", "label": "Projede bu işleme hep izin ver"},
                {"key": "5", "label": "Proje içinde tam yetki"}, {"key": "6", "label": "Her yerde tam yetki (tehlikeli)"},
                {"key": "7", "label": "Reddet"}]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Session:
    def __init__(self, sid, project_dir, title="oturum"):
        self.id, self.project_dir, self.title = sid, project_dir, title
        self.events: list = []
        self.seq = 0
        self.cond = threading.Condition()
        self.running = False
        self.run_id = None
        self.cancel = threading.Event()
        self.updated = now_iso()

    def emit(self, etype, **data):
        with self.cond:
            self.seq += 1
            ev = {"seq": self.seq, "ts": now_iso(), "session": self.id, "run": self.run_id, **data}
            self.events.append((etype, ev))
            self.events = self.events[-2000:]
            self.cond.notify_all()
        return ev


class FakeEngine:
    def __init__(self, port=0, home=None, speed=1.0, token=None, write_info=True):
        self.speed = speed
        self.token = token or secrets.token_hex(16)
        self.home = Path(home) if home else Path.home()
        self.write_info = write_info
        self.sessions: dict = {}
        self.permissions: dict = {}
        self.settings = {"provider": "ollama", "model": "qwen3.5:9b", "execution_mode": "pipeline",
                         "permission_mode": "ask", "think_mode": "auto", "num_ctx": 32768,
                         "max_output_tokens": 4096}
        self.active = "s1"
        self.presence: dict = {}  # sid -> {cli, web}
        self.calls: list = []  # (method, path, body)
        self.slow_health = False
        s = Session("s1", str(Path.home() / "projects" / "todo"), "demo")
        self.sessions["s1"] = s
        eng = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _json(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def _auth(self):
                if self.headers.get("Authorization") != f"Bearer {eng.token}":
                    self._json(401, {"error": "unauthorized"})
                    return False
                return True

            def _body(self):
                n = int(self.headers.get("Content-Length") or 0)
                if not n:
                    return {}
                try:
                    return json.loads(self.rfile.read(n).decode())
                except ValueError:
                    return {}

            def do_GET(self):
                u = urlparse(self.path)
                if u.path == "/api/health":
                    return self._json(200, {"ok": True, "version": "1"})
                if not self._auth():
                    return
                eng.calls.append(("GET", self.path, None))
                if u.path == "/api/events":
                    return self._sse(parse_qs(u.query))
                if u.path == "/api/sessions":
                    return self._json(200, {"sessions": [
                        {"id": s.id, "title": s.title, "project_dir": s.project_dir, "updated_at": s.updated,
                         "running": s.running, "active": s.id == eng.active} for s in eng.sessions.values()]})
                if u.path == "/api/settings":
                    return self._json(200, eng.settings)
                if u.path == "/api/models":
                    prov = (parse_qs(u.query).get("provider") or [eng.settings["provider"]])[0]
                    return self._json(200, {"provider": prov, "active": eng.settings["model"], "models": MODELS})
                if u.path.endswith("/files"):
                    return self._json(200, {"files": [{"path": p, "size": 100} for p in
                                                      ("app.py", "models.py", "tests/test_app.py")]})
                self._json(404, {"error": "not found"})

            def do_POST(self):
                if not self._auth():
                    return
                body = self._body()
                eng.calls.append(("POST", self.path, body))
                p = urlparse(self.path).path.strip("/").split("/")
                if p == ["api", "sessions"]:
                    sid = f"s{len(eng.sessions) + 1}"
                    s = Session(sid, body.get("project_dir") or str(Path.cwd()), body.get("title") or "yeni")
                    eng.sessions[sid] = s
                    s.emit("session", project_dir=s.project_dir, title=s.title, mode="pipeline",
                           provider=eng.settings["provider"], model=eng.settings["model"])
                    return self._json(200, {"id": sid, "title": s.title, "project_dir": s.project_dir})
                if len(p) == 4 and p[:2] == ["api", "sessions"] and p[2] in eng.sessions:
                    s = eng.sessions[p[2]]
                    if p[3] == "activate":
                        if eng.any_running() and eng.active != s.id:
                            return self._json(409, {"error": "çalışma sürerken oturum değiştirilemez"})
                        eng.active = s.id
                        return self._json(200, {"ok": True, "id": s.id, "project_dir": s.project_dir,
                                                "title": s.title, "mode": "pipeline",
                                                "provider": eng.settings["provider"],
                                                "model": eng.settings["model"]})
                    if p[3] == "folder":
                        path = body.get("path", "")
                        if not os.path.isdir(path) and not body.get("create"):
                            return self._json(400, {"error": "klasör yok"})
                        s.project_dir = path
                        s.emit("session", project_dir=path, title=s.title, mode="pipeline",
                               provider=eng.settings["provider"], model=eng.settings["model"])
                        return self._json(200, {"ok": True, "project_dir": path})
                    if p[3] == "message":
                        threading.Thread(target=eng._chat, args=(s, body), daemon=True).start()
                        return self._json(202, {"ok": True})
                    if p[3] == "runs":
                        if eng.any_running():
                            return self._json(409, {"error": "Başka bir çalışma sürüyor"})
                        s.running = True
                        s.run_id = "r" + secrets.token_hex(3)
                        threading.Thread(target=eng._run, args=(s, body), daemon=True).start()
                        return self._json(202, {"ok": True, "run": s.run_id, "session": s.id})
                if len(p) == 4 and p[:2] == ["api", "runs"] and p[3] == "cancel":
                    for s in eng.sessions.values():
                        if s.run_id == p[2]:
                            s.cancel.set()
                    return self._json(200, {"ok": True})
                if len(p) == 3 and p[:2] == ["api", "permissions"]:
                    ent = eng.permissions.get(p[2])
                    if not ent:
                        return self._json(404, {"error": "yok"})
                    ent["choice"] = str(body.get("choice"))
                    ent["event"].set()
                    return self._json(200, {"ok": True, "run": p[2]})
                self._json(404, {"error": "not found"})

            def do_PATCH(self):
                if not self._auth():
                    return
                body = self._body()
                eng.calls.append(("PATCH", self.path, body))
                eng.settings.update(body)
                for s in eng.sessions.values():
                    s.emit("session", project_dir=s.project_dir, title=s.title, mode="pipeline",
                           provider=eng.settings["provider"], model=eng.settings["model"])
                self._json(200, eng.settings)

            def _sse(self, q):
                sid = (q.get("session") or ["s1"])[0]
                since = int((q.get("since") or ["0"])[0] or 0)
                s = eng.sessions.get(sid)
                if not s:
                    return self._json(404, {"error": "oturum yok"})
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                client = (q.get("client") or [""])[0]
                if client in ("cli", "web"):
                    eng.presence_change(s, client, +1)
                snap = {"ts": now_iso(), "session": s.id, "run": s.run_id}
                try:
                    for t, extra in (("session", {"project_dir": s.project_dir, "title": s.title,
                                                  "mode": "pipeline", "provider": eng.settings["provider"],
                                                  "model": eng.settings["model"]}),
                                     ("clients", dict(eng.presence.get(s.id, {"cli": 0, "web": 0})))):
                        # anlik goruntu: id/seq tasimaz
                        self.wfile.write(f"event: {t}\ndata: {json.dumps({**snap, 'type': t, **extra})}\n\n".encode())
                    self.wfile.flush()

                    while not eng._closing:
                        with s.cond:
                            pending = [(t, e) for t, e in s.events if e["seq"] > since]
                            if not pending:
                                s.cond.wait(timeout=1.0)
                                pending = [(t, e) for t, e in s.events if e["seq"] > since]
                        if eng._drop_sse:
                            eng._drop_sse = False
                            return
                        if not pending:
                            self.wfile.write(b": ping\n\n")
                            self.wfile.flush()
                            continue
                        for t, e in pending:
                            self.wfile.write(f"id: {e['seq']}\nevent: {t}\ndata: {json.dumps(e)}\n\n".encode())
                            since = e["seq"]
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    if client in ("cli", "web"):
                        eng.presence_change(s, client, -1)

        self._closing = False
        self._drop_sse = False
        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self._thread = None

    # ---- yasam dongusu
    def start(self):
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()
        if self.write_info:
            d = self.home / ".myfcli"
            d.mkdir(parents=True, exist_ok=True)
            f = d / "engine.json"
            f.write_text(json.dumps({"pid": os.getpid(), "port": self.port, "token": self.token,
                                     "started_at": now_iso(), "version": "1"}))
            os.chmod(f, 0o600)
        return self

    def stop(self):
        self._closing = True
        self.httpd.shutdown()
        self.httpd.server_close()

    def any_running(self):
        return any(x.running for x in self.sessions.values())

    def presence_change(self, s, client, d):
        pr = self.presence.setdefault(s.id, {"cli": 0, "web": 0})
        pr[client] = max(0, pr[client] + d)
        s.emit("clients", **pr)

    def drop_sse_once(self):
        self._drop_sse = True

    def _sleep(self, s):
        time.sleep(s * self.speed)

    # ---- senaryolar
    def _chat(self, s: Session, body):
        text = body.get("text", "")
        s.emit("chat.user", text=text, client=body.get("client", "cli"))
        self._sleep(0.2)
        for w in ["Tamam, ", "bir ", "Flask ", "todo ", "API'si ", "yazalım."]:
            s.emit("chat.token", role="thinking", text="düşünüyorum ve planı hazırlıyorum. " * 3)
            self._sleep(0.05)
        for w in ["Tamam, ", "bir ", "Flask ", "todo ", "API'si ", "yazalım."]:
            s.emit("chat.token", role="assistant", text=w)
            self._sleep(0.05)
        full = ("**Plan**\n\n- `app.py` Flask uygulaması\n- `models.py` veri modeli\n- `test_app.py` testler\n\n"
                "Başlatmak için `/run` yaz.")
        s.emit("chat.done", text=full, plan="app.py, models.py, test_app.py",
               start_pipeline=bool(body.get("text", "").strip().lower() in ("onay", "/run", "başla")))

    def _ask_permission(self, s, action, resource, agent, internal):
        pid = "p" + secrets.token_hex(3)
        ent = {"event": threading.Event(), "choice": None}
        self.permissions[pid] = ent
        s.emit("permission.request", id=pid, action=action, resource=resource, agent=agent,
               internal=internal, default="1" if internal else "7", options=PERM_OPTIONS)
        ok = ent["event"].wait(timeout=60)
        choice = ent["choice"] if ok else "7"
        s.emit("permission.resolved", id=pid, choice=choice, by=(ent.get("by") or "cli") if ok else "timeout")
        return choice

    def _run(self, s: Session, body):
        opts = body.get("options") or {}
        s.cancel.clear()
        agents = [{"id": f"a{i}", "role": r, "name": r, "model": "qwen3.5:9b"} for i, r in
                  enumerate(["PM", "Architect", "Developer", "QA", "Reviewer", "Docs"])]
        s.emit("run.started", run=s.run_id, brief=body.get("brief") or "todo uygulaması", options=opts, agents=agents)
        total = len(agents)
        calls = 0

        def budget():
            nonlocal calls
            calls += 1
            s.emit("budget", llm_calls=calls, max_llm_calls=200, minutes=calls * 0.3, max_minutes=60)

        def cancelled():
            if s.cancel.is_set():
                s.emit("run.finished", run=s.run_id, status="cancelled", summary="Kullanıcı iptal etti.", files=[])
                s.running = False
                return True
            return False

        def stream(a, n=12):
            for _ in range(n):
                s.emit("agent.token", agent=a["id"], text="x" * 40)
                self._sleep(0.08)

        for i, a in enumerate(agents):
            if cancelled():
                return
            s.emit("agent.started", agent=a["id"], role=a["role"], name=a["name"], model=a["model"],
                   step=i + 1, total=total)
            stream(a, 8 if a["role"] != "Developer" else 20)
            budget()
            files = []
            if a["role"] == "Developer":
                if not opts.get("full_autonomy"):
                    choice = self._ask_permission(s, "komut çalıştır", "pip install flask", "Developer", True)
                    if choice == "7":
                        s.emit("file.rejected", path="requirements.txt", agent=a["id"], reason="permission_denied",
                               detail="izin reddedildi")
                s.emit("file.written", path="app.py", agent=a["id"], op="create", added=12, removed=0, diff=DIFF)
                s.emit("file.written", path="models.py", agent=a["id"], op="create", added=3, removed=0,
                       diff="--- /dev/null\n+++ b/models.py\n@@ -0,0 +1,3 @@\n+class Todo:\n+    title: str\n+    done: bool = False\n")
                s.emit("file.rejected", path="../etc/x", agent=a["id"], reason="out_of_scope", detail="proje dışı yol")
                files = ["app.py", "models.py"]
            if a["role"] == "QA":
                s.emit("test.result", ok=False, passed=3, failed=2, errors=0, error_type="AssertionError",
                       file="tests/test_app.py", summary="FAILED tests/test_app.py::test_create_todo - KeyError 'title'\n2 failed, 3 passed")
                s.emit("progress", turn=1, max_turns=100, no_progress=0, passed=3, total=5, action="fix")
                self._sleep(0.4)
                s.emit("test.result", ok=True, passed=5, failed=0, errors=0, error_type="", file="tests/test_app.py",
                       summary="5 passed")
                s.emit("progress", turn=2, max_turns=100, no_progress=0, passed=5, total=5, action="continue")
            s.emit("agent.done", agent=a["id"], status="ok", files=files, seconds=round(0.5 + i * 0.9, 1), tokens=800)
            s.emit("log", level="info", text=f"{a['role']} tamamlandı")
        s.emit("run.finished", run=s.run_id, status="success", summary="Todo API hazır; 5 test geçti.",
               files=["app.py", "models.py", "tests/test_app.py"])
        s.running = False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=3005)
    ap.add_argument("--speed", type=float, default=1.0)
    a = ap.parse_args()
    eng = FakeEngine(port=a.port, speed=a.speed).start()
    print("fake engine", eng.base, flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        eng.stop()


if __name__ == "__main__":
    main()
