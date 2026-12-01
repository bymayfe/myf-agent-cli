"""Motor istemcisi: kesif/baslatma, HTTP komutlari, SSE okuyucu (ENGINE_PROTOCOL.md v1)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Optional

DEFAULT_PORT = 3005


class EngineError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def engine_json_path(home: Optional[Path] = None) -> Path:
    if home is None and os.environ.get("MYF_ENGINE_DIR"):
        return Path(os.environ["MYF_ENGINE_DIR"]).expanduser() / "engine.json"
    return Path(home or Path.home()) / ".myfcli" / "engine.json"


def read_engine_info(home: Optional[Path] = None) -> Optional[dict]:
    try:
        info = json.loads(engine_json_path(home).read_text(encoding="utf-8"))
        if isinstance(info, dict) and info.get("port") and info.get("token"):
            return info
    except (OSError, ValueError):
        pass
    return None


def check_health(base: str, timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/api/health", timeout=timeout) as r:
            return bool(json.loads(r.read().decode("utf-8")).get("ok"))
    except Exception:
        return False


def default_start_cmd(port: int = DEFAULT_PORT) -> list:
    root = Path(__file__).resolve().parent.parent
    py = root / ".venv" / "bin" / "python"
    if not py.exists():
        py = root / ".venv" / "Scripts" / "python.exe"
    exe = str(py) if py.exists() else sys.executable
    return [exe, str(root / "web_server.py"), "--port", str(port)]


def start_engine_detached(cmd: list, log_path: Path, env: Optional[dict] = None) -> subprocess.Popen:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log = open(log_path, "ab")
    kw: dict = {}
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                            cwd=str(Path(cmd[1]).parent) if len(cmd) > 1 else None, env=env, **kw)


def ensure_engine(home: Optional[Path] = None, port: int = DEFAULT_PORT, start_cmd: Optional[list] = None,
                  log_path: Optional[Path] = None, wait: float = 15.0, env: Optional[dict] = None,
                  on_status: Optional[Callable[[str], None]] = None) -> tuple:
    """(base_url, token) dondurur; motor yoksa baslatir. Basarisizsa EngineError."""
    say = on_status or (lambda s: None)
    info = read_engine_info(home)
    if info:
        base = f"http://127.0.0.1:{info['port']}"
        if check_health(base):
            return base, info["token"]
    stale_mtime = engine_json_path(home).stat().st_mtime if engine_json_path(home).exists() else 0
    say("Motor başlatılıyor…")
    cmd = start_cmd or default_start_cmd(port)
    log = log_path or (Path(__file__).resolve().parent.parent / "engine.log")
    try:
        proc = start_engine_detached(cmd, log, env)
    except OSError as e:
        raise EngineError(f"Motor başlatılamadı: {e}")
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        info = read_engine_info(home)
        if info:
            base = f"http://127.0.0.1:{info['port']}"
            fresh = engine_json_path(home).stat().st_mtime >= stale_mtime
            if fresh and check_health(base):
                return base, info["token"]
        if proc.poll() is not None and not read_engine_info(home):
            raise EngineError(f"Motor kapandı (kod {proc.returncode}). Log: {log}")
        time.sleep(0.15)
    raise EngineError(f"Motor {wait:.0f} sn içinde hazır olmadı. Log: {log}")


class EngineClient:
    def __init__(self, base: str, token: str, client_name: str = "cli"):
        self.base = base.rstrip("/")
        self.token = token
        self.client_name = client_name

    def _req(self, method: str, path: str, body: Optional[dict] = None, timeout: float = 30.0):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self.token}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read().decode("utf-8") or "null"
                return json.loads(raw)
        except urllib.error.HTTPError as e:
            msg = ""
            try:
                j = json.loads(e.read().decode("utf-8"))
                msg = j.get("error") or j.get("message") or str(j)
            except Exception:
                if os.environ.get("MYF_TUI_DEBUG"):
                    import traceback; traceback.print_exc()
                msg = e.reason or ""
            raise EngineError(f"{e.code} {msg}".strip(), e.code)
        except (urllib.error.URLError, OSError) as e:
            raise EngineError(f"Motora ulaşılamadı: {getattr(e, 'reason', e)}")

    def get(self, path, **kw):
        return self._req("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self._req("POST", path, body if body is not None else {}, **kw)

    def patch(self, path, body, **kw):
        return self._req("PATCH", path, body, **kw)

    # --- komutlar
    def sessions(self) -> list:
        """GET /api/sessions -> {sessions:[...]} (eski liste govdesi de kabul edilir)."""
        r = self.get("/api/sessions")
        if isinstance(r, dict):
            r = r.get("sessions") or []
        return r if isinstance(r, list) else []
    def create_session(self, project_dir=None, title=None):
        b = {k: v for k, v in (("project_dir", project_dir), ("title", title)) if v}
        return self.post("/api/sessions", b)
    def activate(self, sid): return self.post(f"/api/sessions/{sid}/activate")
    def set_folder(self, sid, path, create=False):
        return self.post(f"/api/sessions/{sid}/folder", {"path": path, "create": create})
    def send_message(self, sid, text):
        return self.post(f"/api/sessions/{sid}/message", {"text": text, "client": self.client_name})
    def start_run(self, sid, brief=None, **options):
        body: dict = {"options": options}
        if brief:
            body["brief"] = brief
        return self.post(f"/api/sessions/{sid}/runs", body)
    def cancel_run(self, run): return self.post(f"/api/runs/{run}/cancel")
    def answer_permission(self, pid, choice):
        return self.post(f"/api/permissions/{pid}", {"choice": str(choice), "client": self.client_name})
    def files(self, sid): return self.get(f"/api/sessions/{sid}/files")
    def settings(self): return self.get("/api/settings")
    def patch_settings(self, **kw): return self.patch("/api/settings", kw)
    def models(self, provider=""):
        q = "?provider=" + urllib.parse.quote(provider) if provider else ""
        return self.get("/api/models" + q)


# --------------------------------------------------------------------------- SSE
def parse_sse(lines):
    """Satir iteratoru -> (event, id, data) uclusu. Yorum satirlari (': ping') atlanir."""
    ev = eid = None
    data: list = []
    for raw in lines:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        line = raw.rstrip("\r\n")
        if line == "":
            if data:
                yield ev or "message", eid, "\n".join(data)
            ev = eid = None
            data = []
        elif line.startswith(":"):
            continue
        elif line.startswith("event:"):
            ev = line[6:].strip()
        elif line.startswith("id:"):
            eid = line[3:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip(" "))


class SseReader(threading.Thread):
    """Ayri thread'de SSE okur; kopunca since=<son seq> ile yeniden baglanir."""

    def __init__(self, client: EngineClient, session: str, on_event: Callable[[dict], None],
                 on_state: Optional[Callable[[bool], None]] = None, since: int = 0):
        super().__init__(daemon=True, name="sse-reader")
        self.client, self.session = client, session
        self.on_event, self.on_state = on_event, on_state or (lambda ok: None)
        self.last_seq = since
        self._halt = threading.Event()
        self._resp = None

    def stop(self) -> None:
        self._halt.set()
        try:
            if self._resp:
                self._resp.close()
        except Exception:
            pass

    def run(self) -> None:
        backoff = 0.5
        while not self._halt.is_set():
            url = (f"{self.client.base}/api/events?session={urllib.parse.quote(self.session)}"
                   f"&since={self.last_seq}&client={urllib.parse.quote(self.client.client_name)}")
            req = urllib.request.Request(url)
            req.add_header("Authorization", f"Bearer {self.client.token}")
            req.add_header("Accept", "text/event-stream")
            try:
                self._resp = urllib.request.urlopen(req, timeout=45)
                self.on_state(True)
                backoff = 0.5
                for etype, eid, data in parse_sse(self._resp):
                    if self._halt.is_set():
                        return
                    try:
                        ev = json.loads(data)
                    except ValueError:
                        continue
                    if not isinstance(ev, dict):
                        continue
                    seq = ev.get("seq")
                    if seq is None and eid and eid.isdigit():
                        seq = int(eid)
                    if isinstance(seq, int):
                        if seq <= self.last_seq:
                            continue
                        self.last_seq = seq
                    ev["type"] = etype
                    self.on_event(ev)
            except Exception:
                if os.environ.get("MYF_TUI_DEBUG"):
                    import traceback; traceback.print_exc()
                pass
            finally:
                try:
                    if self._resp:
                        self._resp.close()
                except Exception:
                    pass
            if self._halt.is_set():
                return
            self.on_state(False)
            self._halt.wait(backoff)
            backoff = min(backoff * 2, 5.0)
