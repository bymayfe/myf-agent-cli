#!/usr/bin/env python3
"""Gercek uctan uca: gercek motor + gercek Ollama + TUI istemci modulu + Next proxy.

Varsayilan pytest kosusunda TOPLANMAZ (dosya adi test_*.py degil; acikca verilirse MYF_E2E=1 ister).
Calistirma:   MYF_E2E=1 agent_system/.venv/bin/python agent_system/tests/e2e_engine_clients.py

Izolasyon: motor/engine.json, proje dizini gecici klasorde; port 3005 ve gercek ~/.myfcli kullanilmaz.
Yalnizca bu betigin baslattigi surecler sonlandirilir. Pipeline calistirilmaz (tek kisa koordinator mesaji).
Izin gidis-donusu icin motorda test kancasi yok: yalnizca 404/400 hata sekilleri dogrulanir.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # agent_system
REPO = ROOT.parent
for d in ("core", "engines", "agents", "llm", "storage"):
    sys.path.insert(0, str(ROOT / d))

MESSAGE = "Merhaba, kısaca kendini tanıt."
TIMEOUT_CHAT = float(os.environ.get("MYF_E2E_CHAT_TIMEOUT", "240"))


def free_port(start: int) -> int:
    for p in range(start, start + 50):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    raise RuntimeError("bos port yok")


def wait_for(pred, timeout: float, step: float = 0.1) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return False


class Collector:
    """Bir SSE akisini thread'de okur; olaylari (type, data) olarak biriktirir."""

    def __init__(self, url: str, headers: dict):
        self.events: list = []
        self.err = None
        self._resp = None
        self._stop = False
        self._t = threading.Thread(target=self._run, args=(url, headers), daemon=True)
        self._t.start()

    def _run(self, url, headers):
        from tui_engine import parse_sse
        try:
            req = urllib.request.Request(url, headers=headers)
            self._resp = urllib.request.urlopen(req, timeout=300)
            for etype, eid, data in parse_sse(self._resp):
                if self._stop:
                    return
                try:
                    ev = json.loads(data)
                except ValueError:
                    continue
                ev["type"] = etype
                ev["_id"] = eid
                self.events.append(ev)
        except Exception as e:  # kapatma sirasinda beklenir
            if not self._stop:
                self.err = e

    def has(self, pred) -> bool:
        return any(pred(e) for e in list(self.events))

    def stop(self):
        self._stop = True
        try:
            if self._resp:
                self._resp.close()
        except Exception:
            pass


def http_json(method, url, headers=None, body=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "null")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode())
        except Exception:
            return e.code, None


class Results:
    def __init__(self):
        self.rows: list = []

    def check(self, name: str, ok: bool, detail: str = ""):
        self.rows.append((name, bool(ok), detail))
        print(f"  [{'OK' if ok else 'FAIL'}] {name}{('  ' + detail) if detail else ''}", flush=True)
        return ok

    @property
    def failed(self):
        return [r for r in self.rows if not r[1]]


def main() -> int:
    res = Results()
    tmp = Path(tempfile.mkdtemp(prefix="myf_e2e_"))
    eng_dir, proj_dir = tmp / "engine", tmp / "projects"
    proj_dir.mkdir()
    eng_port, web_port = free_port(3925), free_port(3931)
    env = dict(os.environ, MYF_ENGINE_DIR=str(eng_dir), MYF_PROJECTS_DIR=str(proj_dir),
               MYF_ENGINE_FILE=str(eng_dir / "engine.json"))
    os.environ.update(MYF_ENGINE_DIR=str(eng_dir))  # tui_engine.engine_json_path() bunu okur
    procs: list = []
    collectors: list = []
    t0 = time.time()
    lap = lambda: f"{time.time() - t0:.1f}s"  # noqa: E731
    try:
        print(f"gecici dizin: {tmp}  motor:{eng_port} web:{web_port}", flush=True)
        py = ROOT / ".venv" / "bin" / "python"
        elog = open(tmp / "engine.log", "wb")
        eng = subprocess.Popen([str(py), str(ROOT / "web_server.py"), "--port", str(eng_port)], env=env,
                               stdout=elog, stderr=elog, cwd=str(ROOT), start_new_session=True)
        procs.append(eng)

        from tui_engine import EngineClient, check_health, ensure_engine, read_engine_info
        base = f"http://127.0.0.1:{eng_port}"
        ok = wait_for(lambda: check_health(base), 30)
        res.check("motor ayağa kalktı (/api/health)", ok, lap())
        if not ok:
            return 1
        # TUI kesfi: MYF_ENGINE_DIR uzerinden engine.json, motoru yeniden baslatmadan
        b2, token = ensure_engine(start_cmd=["/nonexistent"], wait=2)
        res.check("TUI ensure_engine engine.json'u buldu", b2 == base and read_engine_info()["pid"] == eng.pid)
        auth = {"Authorization": f"Bearer {token}"}
        res.check("401 tokensiz", http_json("GET", base + "/api/sessions")[0] == 401)

        cli = EngineClient(base, token, "cli")
        sess = cli.create_session(str(proj_dir / "demo"), "e2e")
        sid = sess["id"]
        cli.activate(sid)
        lst = cli.sessions()
        act = [s for s in lst if s.get("active")]
        res.check("sessions {sessions:[...active]}", bool(act) and act[0]["id"] == sid, f"{len(lst)} oturum")
        st = cli.settings()
        res.check("settings num_ctx/model", isinstance(st.get("num_ctx"), int) and ":" in str(st.get("model")),
                  f"model={st.get('model')} num_ctx={st.get('num_ctx')}")
        mo = cli.models(st.get("provider", ""))
        res.check("models {provider,active,models}", {"provider", "active", "models"} <= set(mo) and isinstance(mo["models"], list),
                  f"{len(mo.get('models', []))} model")
        fl = cli.files(sid)
        res.check("files {files:[...]}", isinstance(fl, dict) and isinstance(fl.get("files"), list))
        c, j = http_json("POST", base + "/api/permissions/yok", auth, {"choice": "1", "client": "cli"})
        res.check("permissions bilinmeyen id -> 404", c == 404, str(j))
        print("  [SKIP] izin gidis-donusu: motorda test kancasi yok (pipeline calistirilmadi)", flush=True)

        # Next
        nxt = subprocess.Popen([str(REPO / "web_ui" / "node_modules" / ".bin" / "next"), "dev", "-p", str(web_port)],
                               env=env, cwd=str(REPO / "web_ui"), stdout=open(tmp / "next.log", "wb"),
                               stderr=subprocess.STDOUT, start_new_session=True)
        procs.append(nxt)
        wbase = f"http://127.0.0.1:{web_port}"
        def web_up():
            try:
                return http_json("GET", wbase + "/api/engine/health", timeout=60)[0] == 200
            except Exception:
                return False
        ok = wait_for(web_up, 180, 1.0)
        res.check("Next proxy /api/engine/health", ok, lap())
        if not ok:
            return 1
        c, h = http_json("GET", wbase + "/api/engine/health")
        res.check("health gövdesi", h == {"ok": True, "version": "1"}, str(h))
        c, ws = http_json("GET", wbase + "/api/engine/sessions", timeout=60)
        res.check("proxy sessions {sessions:[...]} + active", c == 200 and any(s.get("active") for s in ws.get("sessions", [])))
        c, wm = http_json("GET", wbase + f"/api/engine/models?provider={st.get('provider', '')}", timeout=60)
        res.check("proxy models şekli", c == 200 and "active" in wm and isinstance(wm.get("models"), list))

        # Iki SSE: TUI istemci modulu (SseReader) + web proxy (client=web)
        from tui_engine import SseReader
        tui_events: list = []
        reader = SseReader(cli, sid, tui_events.append)
        reader.start()
        web = Collector(f"{wbase}/api/engine/events?session={sid}&since=0&client=web", {"Accept": "text/event-stream"})
        collectors.append(web)
        res.check("TUI SSE session snapshot (seq yok)",
                  wait_for(lambda: any(e["type"] == "session" and "seq" not in e for e in tui_events), 10))
        res.check("web SSE session snapshot (seq yok)",
                  wait_for(lambda: web.has(lambda e: e["type"] == "session" and "seq" not in e), 60))
        res.check("presence: TUI akışı cli>=1 ve web>=1",
                  wait_for(lambda: any(e["type"] == "clients" and e.get("cli", 0) >= 1 and e.get("web", 0) >= 1
                                       for e in tui_events), 10))
        res.check("presence: web akışı cli>=1 ve web>=1",
                  wait_for(lambda: web.has(lambda e: e["type"] == "clients" and e.get("cli", 0) >= 1 and e.get("web", 0) >= 1), 10))

        # Tek koordinator mesaji (gercek Ollama)
        t_chat = time.time()
        cli.send_message(sid, MESSAGE)
        got_tui = wait_for(lambda: any(e["type"] == "chat.done" for e in tui_events), TIMEOUT_CHAT, 0.2)
        t_tui = time.time() - t_chat
        got_web = wait_for(lambda: web.has(lambda e: e["type"] == "chat.done"), 30, 0.2)
        res.check("TUI: chat.token + chat.done", got_tui and any(e["type"] == "chat.token" for e in tui_events),
                  f"{t_tui:.1f}s")
        res.check("web proxy: chat.token + chat.done", got_web and web.has(lambda e: e["type"] == "chat.token"))
        if got_tui:
            done = next(e for e in tui_events if e["type"] == "chat.done")
            res.check("chat.done boş değil, hata yok", bool(str(done.get("text", "")).strip()) and not done.get("error"),
                      f"{len(done.get('text', ''))} karakter, start_pipeline={done.get('start_pipeline')}")
            res.check("chat.user client=cli iki akışta", any(e["type"] == "chat.user" and e.get("client") == "cli" for e in tui_events)
                      and web.has(lambda e: e["type"] == "chat.user" and e.get("client") == "cli"))
        seqs = [e["seq"] for e in tui_events if "seq" in e]
        res.check("TUI seq monoton", seqs == sorted(set(seqs)))
        reader.stop()
        # kopunca presence azalir (web akisi hala acik: cli sayisi 0'a iner)
        res.check("presence: TUI kapanınca web akışı cli=0 görür",
                  wait_for(lambda: web.has(lambda e: e["type"] == "clients" and e.get("cli") == 0 and e.get("web", 0) >= 1), 45))  # motor kopmayi bir sonraki ping yazisinda (<=15 sn) fark eder
        print(f"toplam süre {lap()}", flush=True)
    finally:
        for c in collectors:
            c.stop()
        try:
            base = f"http://127.0.0.1:{eng_port}"
            info = json.loads((eng_dir / "engine.json").read_text())
            http_json("POST", base + "/api/shutdown", {"Authorization": f"Bearer {info['token']}"}, {}, timeout=5)
        except Exception:
            pass
        for p in reversed(procs):
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        shutil.rmtree(tmp, ignore_errors=True)
    bad = res.failed
    print(f"\n{len(res.rows) - len(bad)}/{len(res.rows)} kontrol geçti", flush=True)
    for n, _, d in bad:
        print(f"  FAIL: {n} {d}")
    return 1 if bad else 0


def test_e2e():  # yalnizca acikca verilirse; MYF_E2E=1 yoksa atla
    import pytest
    if os.environ.get("MYF_E2E") != "1":
        pytest.skip("MYF_E2E=1 gerekli")
    assert main() == 0


if __name__ == "__main__":
    if os.environ.get("MYF_E2E") != "1":
        print("MYF_E2E=1 ayarlayın (gerçek Ollama + next dev başlatır).")
        sys.exit(2)
    sys.exit(main())
