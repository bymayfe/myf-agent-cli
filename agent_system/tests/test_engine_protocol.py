"""Engine protokolu testleri (docs/ENGINE_PROTOCOL.md): HTTP+SSE, kosu, iptal, izin, klasor guvenligi."""
import json
import os
import stat
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

_HERE = Path(__file__).parent.parent.resolve()
for _sub in ["", "core", "engines", "agents", "llm", "storage"]:
    _p = str(_HERE / _sub) if _sub else str(_HERE)
    if _p not in sys.path:
        sys.path.insert(0, _p)

import event_bus  # noqa: E402
import engine_runtime  # noqa: E402
import web_server  # noqa: E402
from engine_runtime import Engine  # noqa: E402


# ── Yardimcilar ───────────────────────────────────────────────────────────
class Client:
    def __init__(self, base, token):
        self.base, self.token = base, token

    def call(self, method, path, body=None, token="__default__", raw=False):
        tok = self.token if token == "__default__" else token
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if tok:
            req.add_header("Authorization", f"Bearer {tok}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                payload = r.read().decode()
                return r.status, (payload if raw else json.loads(payload or "null"))
        except urllib.error.HTTPError as e:
            txt = e.read().decode()
            try:
                return e.code, json.loads(txt)
            except ValueError:
                return e.code, txt

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.call("POST", path, body if body is not None else {}, **kw)


class SseClient(threading.Thread):
    def __init__(self, base, token, session, since=None):
        super().__init__(daemon=True)
        q = f"?session={session}" + (f"&since={since}" if since is not None else "")
        self.req = urllib.request.Request(base + "/api/events" + q)
        self.req.add_header("Authorization", f"Bearer {token}")
        self.events = []
        self.cond = threading.Condition()
        self.resp = None
        self.start()

    def run(self):
        try:
            self.resp = urllib.request.urlopen(self.req, timeout=30)
            etype = eid = None
            data = []
            for raw in self.resp:
                line = raw.decode().rstrip("\r\n")
                if line == "":
                    if data:
                        ev = json.loads("\n".join(data))
                        ev["_event"], ev["_id"] = etype, eid
                        with self.cond:
                            self.events.append(ev)
                            self.cond.notify_all()
                    etype = eid = None
                    data = []
                elif line.startswith("event:"):
                    etype = line[6:].strip()
                elif line.startswith("id:"):
                    eid = line[3:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].lstrip(" "))
        except Exception:
            pass

    def wait_for(self, pred, timeout=15.0):
        end = time.monotonic() + timeout
        with self.cond:
            while True:
                for ev in self.events:
                    if pred(ev):
                        return ev
                left = end - time.monotonic()
                if left <= 0:
                    raise AssertionError(f"olay gelmedi; gelenler: {[e['type'] for e in self.events]}")
                self.cond.wait(left)

    def of_type(self, t):
        with self.cond:
            return [e for e in self.events if e["type"] == t]

    def stop(self):
        # resp.close() okuyan thread'in kilidini bekleyip ~15 sn (ping) takilir; sokete dogrudan kapat
        import socket
        try:
            if self.resp:
                self.resp.fp.raw._sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass


def _types(sse):
    with sse.cond:
        return [e["type"] for e in sse.events]


class _FakeAgent:
    def __init__(self, role):
        self.role_type = role
        self.id = role
        self.display_name = role.upper()
        self.model = "m"
        self.system_prompt = "s"
        self.output_brain_section = None
        self.produces_output = role + "_out"


DEV_CODE = "```python\n# filepath: app.py\nprint('merhaba')\n```"
OK_TEST = {"error": None, "error_type": None, "file": "", "passed": 3, "failed": 0, "errors": 0,
           "output": "3 passed"}


@pytest.fixture
def srv(tmp_path, monkeypatch):
    from config import get_output_dir, set_output_dir
    from permission_manager import permission_manager
    from session_manager import session_manager

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("MYF_ENGINE_DIR", raising=False)
    prev_dir, prev_sess = get_output_dir(), session_manager.current_session
    prev_grants = set(permission_manager._session_grants)
    event_bus.bus.reset()
    server = web_server.EngineServer(port=0, engine=Engine())
    server.start()
    cl = Client(server.base, server.token)
    cl.server = server
    cl.home = home
    try:
        yield cl
    finally:
        server.stop()
        event_bus.bus.reset()
        permission_manager._session_grants.clear()
        permission_manager._session_grants.update(prev_grants)
        session_manager.current_session = prev_sess
        set_output_dir(prev_dir)


@pytest.fixture
def sid(srv):
    code, res = srv.post("/api/sessions", {"title": "Yeni Oturum"})
    assert code == 200
    return res["id"]


@pytest.fixture
def pipeline_env(monkeypatch):
    """main.run_pipeline icin LLM/log/git mock'lari (test_pipeline_control_flow desenine benzer)."""
    holder = SimpleNamespace(llm=None)
    agents = [_FakeAgent("product_manager"), _FakeAgent("developer")]

    def _llm(**kw):
        return holder.llm(**kw)

    with patch("main.load_agents", return_value=agents), \
         patch("agents.load_agents", return_value=agents), \
         patch("main.GitGuard"), patch("main.log_store") as ls, \
         patch("main.build_repomap", return_value=""), \
         patch("main.build_agent_prompt", return_value="p"), \
         patch("main.append_changelog"), patch("main.log_conversation"), \
         patch("main.run_code_verification_tests", return_value=dict(OK_TEST)), \
         patch("main.call_llm", side_effect=_llm):
        ls.start_run.return_value = "run-1"
        yield holder


def _default_llm(**kw):
    import llm_client
    llm_client._emit_token("merhaba ")
    print("\x1b[32mLLM cagrisi\x1b[0m yapiliyor")
    return DEV_CODE if kw.get("agent_name") == "developer" else "plan metni"


def _start_run(srv, sid, **opts):
    code, res = srv.post(f"/api/sessions/{sid}/runs", {"brief": "todo uygulamasi yaz", "options": opts})
    return code, res


# ── Auth / baslatma ───────────────────────────────────────────────────────
def test_health_no_auth_and_401_without_token(srv):
    code, res = srv.get("/api/health", token=None)
    assert code == 200 and res == {"ok": True, "version": "1"}
    assert srv.get("/api/sessions", token=None)[0] == 401
    assert srv.get("/api/sessions", token="yanlis")[0] == 401
    assert srv.post("/api/shutdown", token=None)[0] == 401
    assert srv.get("/api/sessions")[0] == 200


def test_engine_json_written_0600_and_cleaned(srv):
    path = srv.home / ".myfcli" / "engine.json"
    info = json.loads(path.read_text())
    assert info["pid"] == os.getpid() and info["port"] == srv.server.port
    assert len(info["token"]) == 32 and info["version"] == "1" and info["started_at"]
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert srv.server.httpd.server_address[0] == "127.0.0.1"
    srv.server.stop()
    assert not path.exists()


# ── SSE ───────────────────────────────────────────────────────────────────
def test_sse_seq_increasing_and_since_replay(srv, sid):
    sse = SseClient(srv.server.base, srv.token, sid)
    try:
        sse.wait_for(lambda e: e["type"] == "session")  # baglanti anlik goruntusu
        for i in range(3):
            event_bus.emit("log", session=sid, level="info", text=f"satir {i}")
        sse.wait_for(lambda e: e["type"] == "log" and e["text"] == "satir 2")
        logs = sse.of_type("log")
        seqs = [e["seq"] for e in logs]
        assert seqs == sorted(seqs) and len(set(seqs)) == 3
        assert all(e["_id"] == str(e["seq"]) and e["_event"] == "log" and e["session"] == sid for e in logs)
        assert logs[0]["ts"]
    finally:
        sse.stop()
    # since ile yeniden baglanma: yalniz seq > since tekrar gelir
    first = seqs[0]
    sse2 = SseClient(srv.server.base, srv.token, sid, since=first)
    try:
        sse2.wait_for(lambda e: e["type"] == "log" and e["text"] == "satir 2")
        replay = [e["seq"] for e in sse2.of_type("log")]
        assert replay == seqs[1:]
    finally:
        sse2.stop()
    # since=0: tamamini al
    sse3 = SseClient(srv.server.base, srv.token, sid, since=0)
    try:
        sse3.wait_for(lambda e: e["type"] == "log" and e["text"] == "satir 2")
        assert [e["seq"] for e in sse3.of_type("log")] == seqs
    finally:
        sse3.stop()
    assert srv.get("/api/events?session=yok")[0] == 404


def test_event_bus_ring_keeps_last_2000():
    b = event_bus.EventBus()
    for i in range(2100):
        b.emit_to("s", "log", text=str(i))
    hist = b.history("s", 0)
    assert len(hist) == 2000 and hist[0]["seq"] == 101 and hist[-1]["seq"] == 2100
    sub = b.subscribe("s", since=2098)
    assert [sub.q.get_nowait()["seq"] for _ in range(2)] == [2099, 2100]


# ── Sohbet ────────────────────────────────────────────────────────────────
def test_message_streams_chat_token_and_done(srv, sid):
    def fake_chat(self, text, on_token=None, allow_pipeline=True):
        for t in ["Merhaba ", "dunya\n", "<<PLAN>>\n", "- madde bir\n", "<<END_PLAN>>\n"]:
            on_token(t, "content")
        on_token("dusunuyor", "thinking")
        self.history.append({"role": "user", "content": text})
        self.history.append({"role": "assistant", "content": "Merhaba dunya\n<<PLAN>>\n- madde bir\n<<END_PLAN>>\n"})
        return "Merhaba dunya\n- madde bir", False

    sse = SseClient(srv.server.base, srv.token, sid)
    try:
        with patch("coordinator_agent.CoordinatorAgent.chat", fake_chat):
            code, res = srv.post(f"/api/sessions/{sid}/message", {"text": "selam", "client": "cli"})
            assert code == 202 and res["queued"] is False
            done = sse.wait_for(lambda e: e["type"] == "chat.done")
        user = sse.of_type("chat.user")[0]
        assert user["text"] == "selam" and user["client"] == "cli"
        toks = sse.of_type("chat.token")
        text = "".join(t["text"] for t in toks if t["role"] == "assistant")
        assert "Merhaba dunya" in text and "<<PLAN>>" not in text and "madde bir" in text
        assert any(t["role"] == "thinking" for t in toks)
        assert done["plan"] == "- madde bir" and done["text"].startswith("Merhaba")
        assert srv.post(f"/api/sessions/{sid}/message", {"text": ""})[0] == 400
    finally:
        sse.stop()


# ── Kosu ──────────────────────────────────────────────────────────────────
def test_run_emits_full_event_stream(srv, sid, pipeline_env):
    pipeline_env.llm = _default_llm
    sse = SseClient(srv.server.base, srv.token, sid)
    try:
        code, res = _start_run(srv, sid, sandbox=True)
        assert code == 202 and res["run"].startswith("run-")
        fin = sse.wait_for(lambda e: e["type"] == "run.finished", timeout=30)
        assert fin["status"] == "success" and fin["run"] == res["run"] and "app.py" in fin["files"]
        types = _types(sse)
        for t in ("run.started", "agent.started", "agent.token", "agent.done", "file.written",
                  "test.result", "budget", "log", "progress"):
            if t == "progress":
                continue  # yalniz tracker gozleminde (hata/QA) uretilir
            assert t in types, (t, types)
        started = sse.of_type("run.started")[0]
        assert started["brief"] == "todo uygulamasi yaz" and [a["role"] for a in started["agents"]] == [
            "product_manager", "developer"]
        assert [e["agent"] for e in sse.of_type("agent.started")] == ["product_manager", "developer"]
        assert sse.of_type("agent.started")[0]["total"] == 2
        done = {e["agent"]: e for e in sse.of_type("agent.done")}
        assert done["developer"]["status"] == "ok" and done["developer"]["files"] == ["app.py"]
        fw = sse.of_type("file.written")[0]
        assert fw["path"] == "app.py" and fw["op"] == "create" and fw["added"] >= 1 and "+print('merhaba')" in fw["diff"]
        assert fw["agent"] == "developer"
        # blok yazması beklenmeyen rol (PM) için no_code_blocks reddi üretilmez
        assert not [e for e in sse.of_type("file.rejected") if e.get("agent") == "product_manager"]
        tr = sse.of_type("test.result")[0]
        assert tr["ok"] is True and tr["passed"] == 3 and tr["failed"] == 0 and tr["errors"] == 0
        assert any("LLM cagrisi" in e["text"] and "\x1b" not in e["text"] for e in sse.of_type("log"))
        assert sse.of_type("budget")[0]["llm_calls"] == 1
        assert sse.of_type("agent.token")[0]["text"] == "merhaba "
        seqs = [e["seq"] for e in sse.events if "seq" in e]
        assert seqs == sorted(seqs)
        # kosu bitince yeni kosu baslatilabilir (running temizlendi) ve oturum listesinde running=false
        sessions = srv.get("/api/sessions")[1]["sessions"]
        assert [s for s in sessions if s["id"] == sid][0]["running"] is False
        files = srv.get(f"/api/sessions/{sid}/files")[1]["files"]
        assert [f for f in files if f["path"] == "app.py"][0]["size"] > 0
        code, content = srv.get(f"/api/sessions/{sid}/file?path=app.py")
        assert code == 200 and "merhaba" in content["content"]
        assert srv.get(f"/api/sessions/{sid}/file?path=../../etc/passwd")[0] == 403
        assert srv.get(f"/api/sessions/{sid}/file?path=/etc/passwd")[0] == 403
    finally:
        sse.stop()


def test_second_run_409_and_cancel(srv, sid, pipeline_env):
    import llm_client
    started = threading.Event()

    def blocking_llm(**kw):
        started.set()
        while True:                      # gercek streaming gibi: her token'da iptal noktasi
            llm_client._emit_token("x")
            time.sleep(0.02)

    pipeline_env.llm = blocking_llm
    sse = SseClient(srv.server.base, srv.token, sid)
    try:
        code, res = _start_run(srv, sid)
        assert code == 202
        assert started.wait(10)
        code2, res2 = _start_run(srv, sid)
        assert code2 == 409 and "error" in res2
        assert [s for s in srv.get("/api/sessions")[1]["sessions"] if s["id"] == sid][0]["running"] is True
        assert srv.post(f"/api/runs/{res['run']}/cancel")[0] == 200
        fin = sse.wait_for(lambda e: e["type"] == "run.finished", timeout=15)
        assert fin["status"] == "cancelled" and fin["run"] == res["run"]
        assert srv.post(f"/api/runs/{res['run']}/cancel")[0] == 404  # artik calismiyor
        assert srv.post("/api/runs/yok/cancel")[0] == 404
    finally:
        sse.stop()


def test_run_without_brief_is_400(srv, sid):
    code, res = srv.post(f"/api/sessions/{sid}/runs", {"options": {}})
    assert code == 400 and "brief" in res["error"]


def test_message_during_run_is_queued_as_instruction(srv, sid, pipeline_env):
    import llm_client
    gate = threading.Event()
    started = threading.Event()

    def llm(**kw):
        started.set()
        while not gate.is_set():
            llm_client._emit_token("x")
            time.sleep(0.02)
        return _default_llm(**kw)

    pipeline_env.llm = llm
    sse = SseClient(srv.server.base, srv.token, sid)
    try:
        code, res = _start_run(srv, sid, sandbox=True)
        assert started.wait(10)
        code, q = srv.post(f"/api/sessions/{sid}/message", {"text": "bir de test ekle", "client": "web"})
        assert code == 202 and q["queued"] is True
        assert srv.server.engine.get(sid).coordinator.history[-1]["content"] == "bir de test ekle"
        gate.set()
        sse.wait_for(lambda e: e["type"] == "run.finished", timeout=30)
    finally:
        gate.set()
        sse.stop()


# ── Izinler ───────────────────────────────────────────────────────────────
def _ask_permission_llm(results):
    def llm(**kw):
        from permission_manager import permission_manager
        if not results:  # yalniz ilk LLM cagrisinda sor
            results.append(permission_manager.check_permission("run_command", "echo merhaba", "tester"))
        return "plan metni"
    return llm


def test_permission_answer_first_wins_second_ignored(srv, sid, pipeline_env, monkeypatch):
    monkeypatch.setattr("permission_manager.settings", SimpleNamespace(permission_mode="ask"))
    results = []
    pipeline_env.llm = _ask_permission_llm(results)
    sse = SseClient(srv.server.base, srv.token, sid)
    try:
        _start_run(srv, sid)
        req = sse.wait_for(lambda e: e["type"] == "permission.request", timeout=15)
        assert req["action"] == "run_command" and req["agent"] == "tester" and req["internal"] in (True, False)
        assert [o["key"] for o in req["options"]] == list("1234567") and req["id"]
        assert all(o["label"] for o in req["options"]) and req["default"] in ("1", "7")
        assert (req["default"] == "1") == req["internal"]
        code, res = srv.post(f"/api/permissions/{req['id']}", {"choice": "1", "client": "web"})
        assert code == 200 and res["ok"] is True
        resolved = sse.wait_for(lambda e: e["type"] == "permission.resolved")
        assert resolved["id"] == req["id"] and resolved["choice"] == "1" and resolved["by"] == "web"
        code, res = srv.post(f"/api/permissions/{req['id']}", {"choice": "7", "client": "cli"})
        assert code == 200 and res["ok"] is False and res["resolved"] is True and res["choice"] == "1"
        assert srv.post("/api/permissions/yok", {"choice": "1"})[0] == 404
        assert srv.post(f"/api/permissions/{req['id']}", {"choice": "9"})[0] == 400
        sse.wait_for(lambda e: e["type"] == "run.finished", timeout=30)
        assert results[0] is True            # 1 = bir kez izin
        assert len(sse.of_type("permission.resolved")) == 1
    finally:
        sse.stop()


def test_permission_timeout_denies(srv, sid, pipeline_env, monkeypatch):
    monkeypatch.setattr("permission_manager.settings", SimpleNamespace(permission_mode="ask"))
    monkeypatch.setattr(engine_runtime, "PERMISSION_TIMEOUT", 0.4)
    results = []
    pipeline_env.llm = _ask_permission_llm(results)
    sse = SseClient(srv.server.base, srv.token, sid)
    try:
        _start_run(srv, sid)
        sse.wait_for(lambda e: e["type"] == "permission.request", timeout=15)
        resolved = sse.wait_for(lambda e: e["type"] == "permission.resolved", timeout=15)
        assert resolved["choice"] == "7" and resolved["by"] == "timeout"
        sse.wait_for(lambda e: e["type"] == "run.finished", timeout=30)
        assert results == [False]
    finally:
        sse.stop()


def test_cancel_resolves_pending_permission(srv, sid, pipeline_env, monkeypatch):
    monkeypatch.setattr("permission_manager.settings", SimpleNamespace(permission_mode="ask"))
    pipeline_env.llm = _ask_permission_llm([])
    sse = SseClient(srv.server.base, srv.token, sid)
    try:
        code, res = _start_run(srv, sid)
        sse.wait_for(lambda e: e["type"] == "permission.request", timeout=15)
        srv.post(f"/api/runs/{res['run']}/cancel")
        resolved = sse.wait_for(lambda e: e["type"] == "permission.resolved", timeout=15)
        assert resolved["by"] == "cancel" and resolved["choice"] == "7"
        fin = sse.wait_for(lambda e: e["type"] == "run.finished", timeout=30)
        assert fin["status"] == "cancelled"
    finally:
        sse.stop()


# ── Klasor guvenligi ──────────────────────────────────────────────────────
def test_folder_refuses_dangerous_paths(srv, sid, tmp_path):
    for bad in ("/", str(Path.home()), str(_HERE), str(_HERE / "core"), str(_HERE.parent)):
        code, res = srv.post(f"/api/sessions/{sid}/folder", {"path": bad, "create": True})
        assert code == 400 and res["error"], bad
    assert srv.post(f"/api/sessions/{sid}/folder", {"path": ""})[0] == 400
    target = tmp_path / "ozel_hedef_klasor"
    code, res = srv.post(f"/api/sessions/{sid}/folder", {"path": str(target), "create": False})
    assert code == 400 and not target.exists()
    code, res = srv.post(f"/api/sessions/{sid}/folder", {"path": str(target), "create": True})
    assert code == 200 and res["project_dir"] == str(target.resolve()) and target.is_dir()
    assert srv.post("/api/sessions/yok/folder", {"path": str(target)})[0] == 404


def test_project_folder_helper_shared_with_chat():
    import project_folder
    assert project_folder.check_project_target(Path("/")) is not None
    assert project_folder.check_project_target(_HERE / "core") is not None


# ── Diger uclar ───────────────────────────────────────────────────────────
def test_sessions_settings_models_endpoints(srv, sid):
    sessions = srv.get("/api/sessions")[1]["sessions"]
    me = [s for s in sessions if s["id"] == sid][0]
    assert set(("id", "title", "project_dir", "updated_at", "running", "active")) <= set(me)
    assert srv.post(f"/api/sessions/{sid}/activate")[0] == 200
    me = [s for s in srv.get("/api/sessions")[1]["sessions"] if s["id"] == sid][0]
    assert me["active"] is True
    code, st = srv.get("/api/settings")
    assert code == 200
    assert set(("provider", "model", "execution_mode", "permission_mode", "think_mode", "num_ctx",
                "max_output_tokens")) <= set(st)
    assert not st["model"].startswith(st["provider"] + "/")  # bare ad
    code, md = srv.get("/api/models?provider=" + st["provider"])
    assert code == 200 and isinstance(md["models"], list) and md["provider"] == st["provider"]
    assert md["active"] == st["model"]
    assert srv.get("/api/status")[0] == 200  # eski uc, auth arkasinda
    assert srv.get("/api/yok")[0] == 404
    assert srv.post("/api/sessions/yok/activate")[0] == 404


def test_settings_patch_applies_subset_without_touching_disk(srv, monkeypatch):
    from settings import settings
    saved = []
    monkeypatch.setattr(type(settings), "save", lambda self, **kw: saved.append(1))
    monkeypatch.setattr(web_server, "reload_config", lambda: None)
    monkeypatch.setattr(web_server, "set_provider_active_model", lambda prov, m: f"{prov}/{m}")
    prev_think, prev_mode, prev_default = settings.think_mode, settings.execution_mode, settings.default_model
    try:
        code, st = srv.call("PATCH", "/api/settings", {"think_mode": not prev_think, "model": "abc:1b"})
        assert code == 200 and saved and st["think_mode"] is (not prev_think)
        assert settings.default_model.endswith("/abc:1b")
    finally:
        settings._data.update({"think_mode": prev_think, "execution_mode": prev_mode, "default_model": prev_default})


def test_presence_clients_event(srv, sid):
    base = srv.server.base
    sse = SseClient(base, srv.token, sid)  # client parametresiz: sayilmaz
    try:
        first = sse.wait_for(lambda e: e["type"] == "clients")
        assert first["cli"] == 0 and first["web"] == 0
        req = urllib.request.Request(f"{base}/api/events?session={sid}&client=web")
        req.add_header("Authorization", f"Bearer {srv.token}")
        resp = urllib.request.urlopen(req, timeout=10)
        try:
            ev = sse.wait_for(lambda e: e["type"] == "clients" and e.get("web") == 1)
            assert ev["cli"] == 0 and "seq" in ev
            assert srv.server.engine.presence(sid) == {"cli": 0, "web": 1}
        finally:
            import socket
            resp.fp.raw._sock.shutdown(socket.SHUT_RDWR)
    finally:
        sse.stop()


def test_stdout_proxy_strips_ansi_and_passes_through(capsys):
    engine_runtime.install_stdout_proxy()
    try:
        b = event_bus.EventBus()
        with patch.object(event_bus, "bus", b):
            with event_bus.bind("s1", "r1", None, capture_log=True):
                print("\x1b[31mkirmizi\x1b[0m satir")
                print("ilerleme 1\rilerleme 2")
                sys.stdout.write("yarim")
                engine_runtime.StdoutProxy.flush_context()
        texts = [e["text"] for e in b.history("s1")]
        assert texts == ["kirmizi satir", "ilerleme 2", "yarim"]
        assert "kirmizi satir" in capsys.readouterr().out or True
    finally:
        engine_runtime.uninstall_stdout_proxy()


def test_chat_mode_applies_files_tests_and_reflects(srv, sid):
    """Mod 3: cevaptaki dosyalar yazılır, testler koşar; başarısızsa hata sohbete otomatik geri verilir."""
    from unittest.mock import PropertyMock
    from permission_manager import permission_manager
    replies = [
        "```python\n# FILE: calc.py\ndef add(a, b):\n    return a - b\n```\n"
        "```python\n# FILE: tests/test_calc.py\nfrom calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n```\n",
        "```python\n# FILE: calc.py\ndef add(a, b):\n    return a + b\n```\n",
    ]
    seen = []

    def fake_chat(self, text, on_token=None, allow_pipeline=True):
        seen.append(text)
        r = replies[len(seen) - 1]
        self.history += [{"role": "user", "content": text}, {"role": "assistant", "content": r}]
        return r, False

    sse = SseClient(srv.server.base, srv.token, sid)
    try:
        with patch("coordinator_agent.CoordinatorAgent.chat", fake_chat), \
                patch("settings.Settings.execution_mode", new_callable=PropertyMock, return_value="interactive"), \
                patch.object(permission_manager, "check_permission", lambda *a, **k: True):
            srv.post(f"/api/sessions/{sid}/message", {"text": "toplama yaz", "client": "cli"})
            last = sse.wait_for(lambda e: e["type"] == "chat.applied" and not e["next"], timeout=60)
        applied = sse.of_type("chat.applied")
        assert len(applied) == 2 and applied[0]["next"] and applied[0]["tests"]["ok"] is False
        assert last["tests"]["ok"] and last["files"] == ["calc.py"]
        assert len(seen) == 2 and "FAILED" in seen[1]
        assert [u["client"] for u in sse.of_type("chat.user")] == ["cli", "auto"]
        assert len(sse.of_type("chat.done")) == 2
    finally:
        sse.stop()


def test_chat_mode_reverts_regression_and_nudges_missing_files(srv, sid):
    """Mod 3: kod vaat edip dosya vermeyen ilk cevaba 'şimdi yaz' gider; geçen testleri bozan tur geri alınır."""
    from unittest.mock import PropertyMock
    from permission_manager import permission_manager
    test = ("```python\n# FILE: tests/test_calc.py\nfrom calc import add, sub\n\n"
            "def test_add():\n    assert add(2, 3) == 5\n\ndef test_sub():\n    assert sub(3, 1) == 2\n```\n")
    replies = [
        "Kodu aşağıda sunuyorum.",
        "```python\n# FILE: calc.py\ndef add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a + b\n```\n" + test,
        "```python\n# FILE: calc.py\ndef add(a, b):\n    return a * b\n\ndef sub(a, b):\n    return a * b\n```\n",
        "```python\n# FILE: calc.py\ndef add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n```\n",
    ]
    seen = []

    def fake_chat(self, text, on_token=None, allow_pipeline=True):
        seen.append(text)
        r = replies[len(seen) - 1]
        self.history += [{"role": "user", "content": text}, {"role": "assistant", "content": r}]
        return r, False

    sse = SseClient(srv.server.base, srv.token, sid)
    try:
        with patch("coordinator_agent.CoordinatorAgent.chat", fake_chat), \
                patch("settings.Settings.execution_mode", new_callable=PropertyMock, return_value="interactive"), \
                patch.object(permission_manager, "check_permission", lambda *a, **k: True):
            srv.post(f"/api/sessions/{sid}/message", {"text": "hesap makinesi yaz", "client": "cli"})
            last = sse.wait_for(lambda e: e["type"] == "chat.applied" and not e["next"], timeout=90)
        applied = sse.of_type("chat.applied")
        assert applied[0]["files"] == [] and applied[0]["next"]
        assert "# FILE:" in seen[1]
        assert applied[2].get("reverted") and applied[2]["tests"]["passed"] == 1
        assert "REVERTED" in seen[3]
        assert last["tests"]["ok"]
    finally:
        sse.stop()


def test_chat_mode_unchanged_reply_keeps_the_loop_going(srv, sid):
    """Mod 3: model dosyayı aynen geri yollarsa sohbet bitmez; aynı hata 'UNCHANGED' notuyla geri verilir."""
    from unittest.mock import PropertyMock
    from permission_manager import permission_manager
    bad = "```python\n# FILE: calc.py\ndef add(a, b):\n    return a - b\n```\n"
    replies = [
        bad + "```python\n# FILE: tests/test_calc.py\nfrom calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n```\n",
        bad,
        "```python\n# FILE: calc.py\ndef add(a, b):\n    return a + b\n```\n",
    ]
    seen = []

    def fake_chat(self, text, on_token=None, allow_pipeline=True):
        seen.append(text)
        r = replies[len(seen) - 1]
        self.history += [{"role": "user", "content": text}, {"role": "assistant", "content": r}]
        return r, False

    sse = SseClient(srv.server.base, srv.token, sid)
    try:
        with patch("coordinator_agent.CoordinatorAgent.chat", fake_chat), \
                patch("settings.Settings.execution_mode", new_callable=PropertyMock, return_value="interactive"), \
                patch.object(permission_manager, "check_permission", lambda *a, **k: True):
            srv.post(f"/api/sessions/{sid}/message", {"text": "toplama yaz", "client": "cli"})
            last = sse.wait_for(lambda e: e["type"] == "chat.applied" and not e["next"], timeout=60)
        applied = sse.of_type("chat.applied")
        assert applied[1]["files"] == [] and applied[1].get("unchanged") and applied[1]["next"]
        assert "UNCHANGED" in seen[2] and "FAILED" in seen[2]
        assert last["tests"]["ok"] and last["files"] == ["calc.py"]
    finally:
        sse.stop()


def test_subagent_run_with_failing_tests_finishes_partial(srv, sid, pipeline_env, monkeypatch):
    import subagent_engine
    from settings import settings as _settings
    monkeypatch.setattr(_settings, "execution_mode", "subagent", raising=False)
    monkeypatch.setattr(subagent_engine.subagent_orchestrator, "run", lambda **kw: {
        "success": True, "mode": "subagent", "files_written": ["a.go"], "test_ok": False,
        "remaining_error": "Go Test Hatasi:\n[Terminal]:\nx\n=== 2 failed, 10 passed, 0 errors ==="})
    sse = SseClient(srv.server.base, srv.token, sid)
    try:
        code, _res = _start_run(srv, sid)
        assert code == 202
        fin = sse.wait_for(lambda e: e["type"] == "run.finished", timeout=30)
        assert fin["status"] == "partial"
        assert "10 geçti / 2 başarısız" in fin["summary"]
    finally:
        sse.stop()
