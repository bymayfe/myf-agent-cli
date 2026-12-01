"""
engine_runtime.py — Tek-process engine cekirdegi (docs/ENGINE_PROTOCOL.md).

CLI (tui.py) ve web UI ayni engine'in ince istemcileridir. Bu modul:
  - oturum kayit defteri (session_manager uzerinde),
  - oturum basina tek pipeline kosusu (arka plan thread'i) + cooperative iptal,
  - koordinator sohbeti (arka plan thread'i, chat.token / chat.done),
  - izin komisyoncusu (permission.request -> POST /api/permissions/{id}),
  - stdout proxy'si (pipeline thread'inin print'lerini `log` olayina cevirir)
iceren HTTP'den bagimsiz mantigi tutar. HTTP katmani web_server.py'dedir.

NOT: config.get_output_dir(), session_manager.current_session ve permission_manager
surec-genelidir; bu yuzden ayni anda yalnizca TEK kosu calisabilir ve kosu varken
baska oturuma gecilemez (409).
"""

from __future__ import annotations
import contextlib
import logging
import re
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

import event_bus
from event_bus import Cancelled

logger = logging.getLogger("engine")

VERSION = "1"

# İzin istekleri bu sure sonunda otomatik reddedilir (testler monkeypatch ile kisaltir).
PERMISSION_TIMEOUT = 600.0

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")
_PLAN_MARKERS = {"<<PLAN>>", "<<END_PLAN>>"}

PERMISSION_CHOICES = ["1", "2", "3", "4", "5", "6", "7"]
PERMISSION_OPTIONS = [
    {"key": "1", "label": "Bir kez izin ver"},
    {"key": "2", "label": "Bu dosyaya hep izin ver"},
    {"key": "3", "label": "Bu klasöre hep izin ver"},
    {"key": "4", "label": "Projede bu işleme hep izin ver"},
    {"key": "5", "label": "Proje içinde tam yetki"},
    {"key": "6", "label": "Her yerde tam yetki (tehlikeli)"},
    {"key": "7", "label": "Reddet"},
]


class EngineError(Exception):
    """HTTP katmaninin dogrudan duruma cevirdigi engine hatasi."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@contextlib.contextmanager
def preserving_output_dir():
    """Session()/set_custom_project_dir() global output dir'i degistirir; blok sonunda geri yukle."""
    from config import get_output_dir, set_output_dir
    prev = get_output_dir()
    try:
        yield
    finally:
        set_output_dir(prev)


# ─────────────────────────────────────────────
# stdout proxy: run thread'inin print'leri -> log olayi
# ─────────────────────────────────────────────

class StdoutProxy:
    """Gercek stdout'a yazmaya devam eder; capture_log baglamli thread'lerin ciktisini
    satir satir (ANSI temiz) `log` olayina da cevirir."""

    _MAX_PARTIAL = 8192

    def __init__(self, real):
        self._real = real

    def write(self, s):
        n = self._real.write(s)
        try:
            self._capture(s)
        except Exception:
            pass
        return n

    def _capture(self, s) -> None:
        ctx = event_bus.current()
        if ctx is None or not ctx.capture_log or not isinstance(s, str):
            return
        ctx.log_buf += s
        if "\n" in ctx.log_buf:
            *lines, ctx.log_buf = ctx.log_buf.split("\n")
            for line in lines:
                self.emit_line(line)
        elif len(ctx.log_buf) > self._MAX_PARTIAL:
            self.emit_line(ctx.log_buf)
            ctx.log_buf = ""

    @staticmethod
    def emit_line(line: str) -> None:
        line = _ANSI_RE.sub("", line)
        if "\r" in line:  # \r ile ezilen ilerleme satirlari: son parcayi al
            line = [p for p in line.split("\r") if p.strip()][-1] if line.strip("\r ") else ""
        line = line.rstrip()
        if not line.strip():
            return
        low = line.lower()
        if "[!!]" in line or "hata" in low or "error" in low or "❌" in line:
            level = "error"
        elif "⚠" in line or "uyari" in low or "warn" in low or "[engel]" in low:
            level = "warn"
        else:
            level = "info"
        event_bus.emit("log", level=level, text=line[:2000])

    @staticmethod
    def flush_context() -> None:
        ctx = event_bus.current()
        if ctx is not None and ctx.log_buf:
            StdoutProxy.emit_line(ctx.log_buf)
            ctx.log_buf = ""

    def flush(self):
        return self._real.flush()

    def __getattr__(self, name):
        return getattr(self._real, name)


_proxy_lock = threading.Lock()


def install_stdout_proxy() -> Optional[StdoutProxy]:
    with _proxy_lock:
        if isinstance(sys.stdout, StdoutProxy):
            return sys.stdout
        proxy = StdoutProxy(sys.stdout)
        sys.stdout = proxy
        return proxy


def uninstall_stdout_proxy() -> None:
    with _proxy_lock:
        if isinstance(sys.stdout, StdoutProxy):
            sys.stdout = sys.stdout._real


# ─────────────────────────────────────────────
# Izin komisyoncusu
# ─────────────────────────────────────────────

class _Pending:
    def __init__(self, req_id: str, session: str, run: Optional[str]):
        self.id = req_id
        self.session = session
        self.run = run
        self.event = threading.Event()
        self.choice: Optional[str] = None


class PermissionBroker:
    """permission_manager.approval_hook yerine gecer: istegi olay olarak yayinlar ve
    POST /api/permissions/{id} cevabini (ilk cevap kazanir) ya da zaman asimini bekler."""

    def __init__(self, engine: "Engine"):
        self._engine = engine
        self._lock = threading.Lock()
        self._pending: dict[str, _Pending] = {}
        self._done: dict[str, str] = {}

    # permission_manager.approval_hook imzasi
    def hook(self, action: str, resource: str, agent_name: str, is_internal: bool) -> str:
        ctx = event_bus.current()
        session = ctx.session if ctx else self._engine.active_id()
        run = ctx.run if ctx else None
        if not session:
            return "7"
        req_id = uuid.uuid4().hex[:12]
        pend = _Pending(req_id, session, run)
        with self._lock:
            self._pending[req_id] = pend
        event_bus.bus.emit_to(
            session, "permission.request", run=run,
            id=req_id, action=action, resource=resource, agent=agent_name,
            internal=bool(is_internal), default=("1" if is_internal else "7"), options=PERMISSION_OPTIONS,
        )
        deadline = time.monotonic() + float(PERMISSION_TIMEOUT)
        while not pend.event.is_set():
            if pend.event.wait(timeout=min(0.25, max(0.0, deadline - time.monotonic()))):
                break
            if event_bus.cancel_requested():
                self._resolve(req_id, "7", "cancel")
            elif time.monotonic() >= deadline:
                self._resolve(req_id, "7", "timeout")
        event_bus.check_cancel()  # iptal beklerken geldiyse kosuyu burada kes
        return pend.choice or "7"

    def _resolve(self, req_id: str, choice: str, by: str) -> bool:
        with self._lock:
            pend = self._pending.pop(req_id, None)
            if pend is None:
                return False
            pend.choice = choice
            self._done[req_id] = choice
            if len(self._done) > 500:
                self._done.pop(next(iter(self._done)))
        event_bus.bus.emit_to(pend.session, "permission.resolved", run=pend.run,
                              id=req_id, choice=choice, by=by)
        pend.event.set()
        return True

    def answer(self, req_id: str, choice: str, client: str = "") -> tuple[str, Optional[str]]:
        """('ok'|'resolved'|'unknown', gecerli_secim)"""
        if str(choice) not in PERMISSION_CHOICES:
            raise EngineError(400, "choice 1..7 olmali")
        choice = str(choice)
        if self._resolve(req_id, choice, client or "client"):
            return "ok", choice
        with self._lock:
            if req_id in self._done:
                return "resolved", self._done[req_id]
        return "unknown", None

    def cancel_run(self, run_id: str) -> None:
        with self._lock:
            ids = [p.id for p in self._pending.values() if p.run == run_id]
        for i in ids:
            self._resolve(i, "7", "cancel")

    def pending_for(self, session: str) -> list[str]:
        with self._lock:
            return [p.id for p in self._pending.values() if p.session == session]


# ─────────────────────────────────────────────
# Koordinator yaniti: <<PLAN>> isaretlerini akistan ayikla
# ─────────────────────────────────────────────

class PlanTokenFilter:
    """chat.PlanMarkerFilter'in kopyasi (chat.py terminal bagimliligi nedeniyle import edilmez):
    yalniz <<PLAN>> / <<END_PLAN>> isaret satirlarini akistan atar."""

    def __init__(self, sink: Callable[[str, str], None]):
        self._sink = sink
        self._buf = ""
        self._passthru = False

    def _could_be_marker(self, partial: str) -> bool:
        t = partial.strip()
        return bool(t) and any(m.startswith(t) for m in _PLAN_MARKERS)

    def __call__(self, token: str, token_type: str = "content") -> None:
        if token_type != "content":
            self._sink(token, token_type)
            return
        for ch in token:
            if ch == "\n":
                if not self._passthru and self._buf.strip() in _PLAN_MARKERS:
                    self._buf = ""
                else:
                    self._sink(self._buf + "\n", "content")
                    self._buf = ""
                self._passthru = False
                continue
            if self._passthru:
                self._sink(ch, "content")
                continue
            self._buf += ch
            if not self._could_be_marker(self._buf) and self._buf.strip():
                self._sink(self._buf, "content")
                self._buf = ""
                self._passthru = True

    def flush(self) -> None:
        if self._buf and self._buf.strip() not in _PLAN_MARKERS:
            self._sink(self._buf, "content")
        self._buf = ""
        self._passthru = False


class _TokenCoalescer:
    """agent.token olaylarini birlestirir (yuksek hacim): ~256 karakter ya da ~150 ms."""

    def __init__(self):
        self.buf: list[str] = []
        self.size = 0
        self.last = time.monotonic()
        self.chars_total = 0

    def hook(self, text: str, token_type: str = "content") -> None:
        event_bus.check_cancel()
        if token_type != "content" or not text:
            return
        self.buf.append(text)
        self.size += len(text)
        self.chars_total += len(text)
        if self.size >= 256 or time.monotonic() - self.last >= 0.15:
            self.flush()

    def flush(self) -> None:
        if self.buf:
            text = "".join(self.buf)
            self.buf, self.size = [], 0
            event_bus.emit("agent.token", agent=event_bus.current_agent_id(), text=text)
        self.last = time.monotonic()


# ─────────────────────────────────────────────
# Oturum / kosu durumu
# ─────────────────────────────────────────────

class RunState:
    def __init__(self, session_id: str, brief: str, options: dict):
        self.id = "run-" + uuid.uuid4().hex[:8]
        self.session_id = session_id
        self.brief = brief
        self.options = options
        self.cancel = threading.Event()
        self.thread: Optional[threading.Thread] = None
        self.status = "running"
        self.started_at = datetime.now().isoformat(timespec="seconds")


CHAT_MAX_REFLECTIONS = 3  # sohbet modunda test hatası için otomatik düzeltme turu
# Kod vaat edip blok vermeyen cevap (m3b4 logstat: think kesildi, tekrar denemede yalnızca
# "...kodu aşağıda sunuyorum." döndü ve hiçbir dosya yazılmadı).
_ANNOUNCES_CODE = re.compile(r"(aşağıda|aşağıdaki|şöyle|sunuyorum|veriyorum|paylaşıyorum|here is|here's|below|"
                             r"following)|:\s*$", re.I)
CHAT_WRITE_NOW = ("You announced the code but sent no files. Write the complete project now: every file in "
                  "its own fenced block whose first line is `# FILE: path`. No explanations.")


class EngineSession:
    def __init__(self, sess, coordinator):
        self.sess = sess
        self.coordinator = coordinator
        self.run: Optional[RunState] = None
        self.chat_lock = threading.Lock()
        self.chat_best: Optional[dict] = None   # sohbet modu düzeltme turlarındaki en iyi test durumu
        self.chat_last_res: Optional[dict] = None   # son başarısız test sonucu (değişmeden gelen cevap için)

    @property
    def id(self) -> str:
        return self.sess.session_id


# ─────────────────────────────────────────────
# Engine
# ─────────────────────────────────────────────

class Engine:
    def __init__(self):
        self._lock = threading.RLock()
        self._sessions: dict[str, EngineSession] = {}
        self._runs: dict[str, RunState] = {}
        self.broker = PermissionBroker(self)
        self._prev_hook = None
        self._installed = False
        self._presence: dict[str, dict[str, int]] = {}

    # ── istemci varligi (presence) ────────────
    def presence(self, sid: str) -> dict:
        with self._lock:
            p = self._presence.get(sid, {})
            return {"cli": p.get("cli", 0), "web": p.get("web", 0)}

    def _presence_change(self, sid: str, client: str, delta: int) -> None:
        with self._lock:
            p = self._presence.setdefault(sid, {})
            p[client] = max(0, p.get(client, 0) + delta)
        event_bus.bus.emit_to(sid, "clients", **self.presence(sid))

    def presence_add(self, sid: str, client: str) -> None:
        self._presence_change(sid, client, 1)

    def presence_remove(self, sid: str, client: str) -> None:
        self._presence_change(sid, client, -1)

    # ── yasam dongusu ─────────────────────────
    def install(self) -> None:
        """Izin komisyoncusunu ve stdout proxy'sini bagla (sunucu baslarken)."""
        from permission_manager import permission_manager
        self._prev_hook = permission_manager.approval_hook
        permission_manager.approval_hook = self.broker.hook
        install_stdout_proxy()
        self._installed = True

    def uninstall(self) -> None:
        if not self._installed:
            return
        from permission_manager import permission_manager
        permission_manager.approval_hook = self._prev_hook
        uninstall_stdout_proxy()
        self._installed = False

    def shutdown(self, wait: float = 5.0) -> None:
        """Calisan kosulari iptal et ve bitmelerini bekle."""
        runs = [r for r in list(self._runs.values()) if r.status == "running"]
        for r in runs:
            r.cancel.set()
            self.broker.cancel_run(r.id)
        for r in runs:
            if r.thread:
                r.thread.join(timeout=wait)
        event_bus.bus.close_all()

    # ── oturum kayit defteri ──────────────────
    @staticmethod
    def active_id() -> Optional[str]:
        from session_manager import session_manager
        cur = session_manager.current_session
        return cur.session_id if cur else None

    def _new_coordinator(self, sess):
        from coordinator_agent import CoordinatorAgent
        coord = CoordinatorAgent()
        coord.history = list(sess.conversation_history)
        return coord

    def _adopt(self, sess) -> EngineSession:
        with self._lock:
            es = self._sessions.get(sess.session_id)
            if es is None:
                es = EngineSession(sess, self._new_coordinator(sess))
                self._sessions[sess.session_id] = es
            return es

    def get(self, sid: str) -> EngineSession:
        from session_manager import session_manager, Session
        with self._lock:
            es = self._sessions.get(sid)
            if es:
                return es
            cur = session_manager.current_session
            if cur and cur.session_id == sid:
                return self._adopt(cur)
        for item in session_manager.list_all_sessions():
            if item.get("session_id") == sid:
                with preserving_output_dir():
                    s = item.get("session_obj") or Session.load_from_dir(Path(item["path"]))
                    if not s:
                        s = Session(session_id=sid, title=item.get("title", ""), folder_name=Path(item["path"]).name)
                    s.project_dir = Path(item["path"]).resolve()
                    s.is_resumed = True
                return self._adopt(s)
        raise EngineError(404, f"oturum bulunamadi: {sid}")

    def is_idle(self) -> bool:
        """Bağlı istemci (CLI/web) yok, çalışan pipeline yok ve süren sohbet yok mu?"""
        with self._lock:
            if any(v > 0 for p in self._presence.values() for v in p.values()):
                return False
            for es in self._sessions.values():
                if es.run is not None or es.chat_lock.locked():
                    return False
        return True

    def running_session(self) -> Optional[EngineSession]:
        with self._lock:
            for es in self._sessions.values():
                if es.run is not None:
                    return es
        return None

    def _activate_locked(self, es: EngineSession) -> None:
        from session_manager import session_manager
        from config import set_output_dir
        busy = self.running_session()
        if busy is not None and busy is not es:
            raise EngineError(409, "baska bir oturumda kosu suruyor; bitmesini bekleyin ya da iptal edin")
        if session_manager.current_session is not es.sess:
            session_manager.current_session = es.sess
        set_output_dir(str(es.sess.project_dir))

    def activate(self, sid: str) -> EngineSession:
        es = self.get(sid)
        with self._lock:
            changed = self.active_id() != es.id
            self._activate_locked(es)
        if changed:
            self.emit_session(es)
        return es

    def create_session(self, title: str = "", project_dir: str = "") -> EngineSession:
        from session_manager import Session
        from project_folder import apply_folder_noninteractive
        with preserving_output_dir():
            sess = Session(title=title or "Yeni Oturum", slug="yeni_proje")
            if project_dir:
                ok, msg = apply_folder_noninteractive(sess, Path(project_dir), create=True)
                if not ok:
                    raise EngineError(400, msg)
        return self._adopt(sess)

    def session_payload(self, es: EngineSession) -> dict:
        from config import get_active_provider_name, AGENT_MODELS
        from settings import settings
        return {
            "project_dir": str(es.sess.project_dir),
            "title": es.sess.title,
            "mode": settings.execution_mode,
            "provider": get_active_provider_name(),
            "model": AGENT_MODELS.get("coordinator") or settings.default_model,
        }

    def emit_session(self, es: EngineSession) -> None:
        event_bus.bus.emit_to(es.id, "session", **self.session_payload(es))

    def list_sessions(self) -> list[dict]:
        from session_manager import session_manager
        out: list[dict] = []
        seen: set[str] = set()
        for it in session_manager.list_all_sessions():
            sid = it["session_id"]
            seen.add(sid)
            es = self._sessions.get(sid)
            try:
                updated = datetime.fromtimestamp(float(it.get("mtime", 0))).isoformat(timespec="seconds")
            except Exception:
                updated = ""
            out.append({
                "id": sid, "title": es.sess.title if es else it.get("title", ""),
                "project_dir": it.get("path", ""), "updated_at": updated,
                "running": bool(es and es.run),
                # eski (deprecated) istemciler icin alanlar
                "session_id": sid, "folder_name": it.get("folder_name", ""), "path": it.get("path", ""),
                "file_count": it.get("file_count", 0), "msg_count": it.get("msg_count", 0),
                "mtime_str": it.get("mtime_str", ""),
            })
        with self._lock:
            extra = [es for sid, es in self._sessions.items() if sid not in seen]
        cur = session_manager.current_session
        if cur and cur.session_id not in seen and cur.session_id not in {e.id for e in extra}:
            extra.append(self._adopt(cur))
        for es in extra:
            s = es.sess
            out.append({
                "id": es.id, "title": s.title, "project_dir": str(s.project_dir),
                "updated_at": s.updated_at, "running": bool(es.run),
                "session_id": es.id, "folder_name": s.folder_name, "path": str(s.project_dir),
                "file_count": 0, "msg_count": len(es.coordinator.history), "mtime_str": "",
            })
        return out

    # ── klasor ────────────────────────────────
    def set_folder(self, sid: str, path: str, create: bool) -> dict:
        from project_folder import apply_folder_noninteractive
        if not path or not str(path).strip():
            raise EngineError(400, "path gerekli")
        es = self.get(sid)
        with self._lock:
            if es.run is not None:
                raise EngineError(409, "kosu suruyor; klasor degistirilemez")
            self._activate_locked(es)
            ok, msg = apply_folder_noninteractive(es.sess, Path(str(path).strip().strip('"').strip("'")), create)
        if not ok:
            raise EngineError(400, msg)
        self.emit_session(es)
        return {"ok": True, "project_dir": msg}

    # ── sohbet ────────────────────────────────
    def send_message(self, sid: str, text: str, client: str = "web") -> dict:
        text = (text or "").strip()
        if not text:
            raise EngineError(400, "text gerekli")
        es = self.get(sid)
        busy = self.running_session()
        if busy is not None and busy is not es:
            raise EngineError(409, "baska bir oturumda kosu suruyor")
        event_bus.bus.emit_to(es.id, "chat.user", text=text, client=client)
        if es.run is not None:
            # Kosu sirasinda gelen mesaj: ek talimat olarak gecmise eklenir (get_project_brief
            # bunlari "USER ADDITIONAL INSTRUCTIONS" olarak sonraki brief'e katar); ikinci kosu baslatilmaz.
            with self._lock:
                es.coordinator.history.append({"role": "user", "content": text})
                es.sess.save(es.coordinator.history)
            event_bus.bus.emit_to(es.id, "log", run=es.run.id, level="info",
                                  text="Mesaj ek talimat olarak kuyruga alindi (kosu suruyor).")
            return {"ok": True, "queued": True}
        with self._lock:
            self._activate_locked(es)
        threading.Thread(target=self._chat_worker, args=(es, text), daemon=True,
                         name=f"chat-{es.id}").start()
        return {"ok": True, "queued": False}

    def _chat_worker(self, es: EngineSession, text: str) -> None:
        from settings import settings
        from coordinator_agent import extract_plan
        with es.chat_lock, event_bus.bind(es.id, None):
            def _sink(token: str, token_type: str = "content") -> None:
                if token:
                    event_bus.emit("chat.token", role="thinking" if token_type == "thinking" else "assistant",
                                   text=token)

            filt = PlanTokenFilter(_sink)
            try:
                with self._lock:
                    self._activate_locked(es)
                es.chat_best = None   # bu mesajın düzeltme turlarındaki en iyi test durumu
                es.chat_last_res = None   # son test sonucu (model dosyayı aynen geri yollarsa yeniden kullanılır)
                for turn in range(CHAT_MAX_REFLECTIONS + 1):
                    full, start_pipe = es.coordinator.chat(
                        text, on_token=filt,
                        allow_pipeline=settings.execution_mode != "interactive",
                    )
                    filt.flush()
                    hist = es.coordinator.history
                    raw = hist[-1]["content"] if hist and hist[-1].get("role") == "assistant" else ""
                    plan = extract_plan(raw)
                    data: dict[str, Any] = {"text": full, "start_pipeline": bool(start_pipe)}
                    if plan:
                        data["plan"] = plan
                    event_bus.emit("chat.done", **data)
                    if settings.execution_mode != "interactive" or not settings.chat_auto_apply:
                        break
                    # Mod 3 (tek ajan, opencode/aider gibi): cevaptaki `# FILE:` blokları harness yazım
                    # yolundan diske, ardından testler; başarısızsa çıktı sohbete geri verilir (aider auto-test).
                    text = self._chat_apply(es, raw, turn)
                    if not text:
                        break
                    event_bus.emit("chat.user", text=text, client="auto")
            except BaseException as exc:  # noqa: BLE001 - sohbet thread'i asla sessizce olmemeli
                filt.flush()
                logger.exception("[engine] sohbet hatasi")
                event_bus.emit("error", message=f"LLM hatasi: {exc}")
                event_bus.emit("chat.done", text="", error=str(exc))
                if not isinstance(exc, Exception):
                    raise

    def _chat_apply(self, es: EngineSession, reply: str, turn: int) -> str:
        """Sohbet modu: cevaptaki dosya bloklarını yaz, testleri koş, `chat.applied` yayınla.
        Testler başarısızsa ve tur hakkı varsa bir sonraki tur için yansıtma mesajını döndürür, yoksa ""."""
        from code_parser import extract_code_blocks
        from fix_engine import _save_code_blocks
        from settings import settings
        blocks = [b for b in extract_code_blocks(reply or "") if b.get("filename")]
        if not blocks:
            if turn == 0 and "```" not in (reply or "") and _ANNOUNCES_CODE.search((reply or "").strip()[-300:]):
                event_bus.emit("chat.applied", files=[], turn=turn, tests=None, next=True)
                return CHAT_WRITE_NOW
            return ""
        files = _save_code_blocks(blocks, agent_name=settings.coordinator_name, agent_role=None)
        info: dict[str, Any] = {"files": files, "turn": turn, "tests": None, "next": False}
        reflection = ""
        unchanged = ""
        last = getattr(es, "chat_last_res", None)
        if not files and last is not None:
            # Model dosyaları aynen geri yolladı (jsapi m3: port 0'a istek, test dosyası değişmeden geldi);
            # sohbet burada bitmesin: aynı hatayla bir sonraki tura ya da son turda odaklı onarıma geç.
            unchanged = (f"You sent {', '.join(b['filename'] for b in blocks)} back UNCHANGED, so nothing was fixed. "
                         "Read the test output again and change the code (or the test, if it contradicts my "
                         "request).\n\n")
            info["unchanged"] = True
        if files or unchanged:
            from main import _run_code_verification_tests, _counts_from_result
            from coordinator_agent import build_test_reflection
            res = last if unchanged else _run_code_verification_tests(str(es.sess.project_dir))
            cnt = _counts_from_result(res) or {}
            reverted = ""
            from main import _result_score, _snapshot_project, _restore_code_snapshot
            score, best = _result_score(res), getattr(es, "chat_best", None)
            if score is not None and best is not None and score < best["score"]:
                # Bu tur geçen testleri bozdu (m3b4 sepet: 10→1→10→1, en kötü halde bitti): en iyiye dön
                _restore_code_snapshot(str(es.sess.project_dir), best["snap"])
                res = _run_code_verification_tests(str(es.sess.project_dir))
                cnt = _counts_from_result(res) or {}
                info["reverted"] = True
                reverted = (f"Your last change made things worse ({score[0]} passing instead of {best['score'][0]}) "
                            "and was REVERTED. Start again from the current files and try a different fix.\n\n")
                score = _result_score(res)
            if score is not None and score[0] > 0 and (best is None or score > best["score"]):
                es.chat_best = {"score": score, "snap": _snapshot_project(str(es.sess.project_dir))}
            ran = (cnt.get("passed") or 0) + (cnt.get("failed") or 0) + (cnt.get("errors") or 0)
            info["tests"] = {"ok": not res.get("error"), "ran": ran, "passed": cnt.get("passed")}
            if res.get("error") and turn >= CHAT_MAX_REFLECTIONS:
                # Yansıtma turları bitti: son 1-3 test için hakemli fonksiyon düzeyinde onarım
                from focused_repair import try_focused_repair
                _fr = try_focused_repair(str(es.sess.project_dir), es.coordinator.get_project_brief() or "", res,
                                         model=settings.coordinator_model)
                if _fr is not None:
                    res, cnt = _fr, _counts_from_result(_fr) or {}
                    info["tests"] = {"ok": not res.get("error"), "passed": cnt.get("passed"),
                                     "ran": (cnt.get("passed") or 0) + (cnt.get("failed") or 0) + (cnt.get("errors") or 0)}
            es.chat_last_res = res if res.get("error") else None
            if res.get("error") and turn < CHAT_MAX_REFLECTIONS:
                reflection = unchanged + reverted + build_test_reflection(res["error"], turn + 1, CHAT_MAX_REFLECTIONS)
                info["next"] = True
        event_bus.emit("chat.applied", **info)
        return reflection

    # ── kosu ──────────────────────────────────
    def start_run(self, sid: str, brief: str = "", options: Optional[dict] = None,
                  extra_progress_cb: Optional[Callable] = None) -> RunState:
        from settings import settings
        from permission_manager import permission_manager
        options = dict(options or {})
        es = self.get(sid)
        with self._lock:
            if self.running_session() is not None:
                raise EngineError(409, "bir kosu zaten calisiyor")
            self._activate_locked(es)
            project_dir = str(es.sess.project_dir)

            resume_chk = None
            if options.get("resume"):
                from main import load_checkpoint
                resume_chk = load_checkpoint(project_dir)
                if not resume_chk:
                    raise EngineError(400, "devam edilecek checkpoint yok")
                brief = brief or resume_chk.get("brief", "")
            brief = (brief or "").strip() or es.coordinator.get_project_brief()
            if not brief:
                raise EngineError(400, "brief bos: once plani sohbette netlestirin ya da brief gonderin")

            # CLI'daki akilli proje basligi (yalniz varsayilan baslikta)
            s = es.sess
            if not options.get("start_from_role") and not resume_chk and (
                    s.title in ("Yeni Oturum", "Yeni Proje") or "yeni_proje" in s.folder_name):
                try:
                    from session_manager import extract_smart_title_and_slug
                    p_title, p_slug = extract_smart_title_and_slug(brief)
                    if p_title and p_title not in ("Yeni Proje", "Yeni Oturum"):
                        s.set_title(p_title, p_slug)
                        project_dir = str(s.project_dir)
                except Exception:
                    logger.exception("[engine] baslik guncellenemedi")

            # Sandbox: CLI'daki "Sandbox Modu (Tam Yetki)" secimi
            if options.get("sandbox"):
                permission_manager._session_grants.add("all")
                permission_manager._save_project_policy()
            elif "all" in permission_manager._session_grants:
                permission_manager._session_grants.discard("all")
                permission_manager._save_project_policy()

            if options.get("full_autonomy"):
                max_retries = -1
            elif resume_chk is not None:
                max_retries = resume_chk.get("max_retries", 3)
            else:
                max_retries = 3

            run = RunState(es.id, brief, {k: options.get(k) for k in
                                          ("full_autonomy", "sandbox", "start_from_role", "resume")})
            es.run = run
            self._runs[run.id] = run

        install_stdout_proxy()  # idempotent; sys.stdout sonradan degistirildiyse (pytest) yeniden sar
        run.thread = threading.Thread(
            target=self._run_worker,
            args=(es, run, brief, project_dir, max_retries, resume_chk,
                  options.get("start_from_role") or None, extra_progress_cb),
            daemon=True, name=f"run-{run.id}",
        )
        run.thread.start()
        return run

    def cancel_run(self, run_id: str) -> dict:
        run = self._runs.get(run_id)
        if run is None or run.status != "running":
            raise EngineError(404, "calisan kosu bulunamadi")
        run.cancel.set()
        self.broker.cancel_run(run_id)
        return {"ok": True, "run": run_id}

    def _run_worker(self, es: EngineSession, run: RunState, brief: str, project_dir: str,
                    max_retries: int, resume_chk, start_from_role, extra_cb) -> None:
        from settings import settings
        from llm_client import set_token_hook
        from run_budget import run_budget
        import brain

        status, summary, files = "failed", "", []
        coalescer = _TokenCoalescer()
        with event_bus.bind(es.id, run.id, run.cancel, capture_log=True):
            agents_info: list[dict] = []
            try:
                from agents import load_agents
                agents_info = [{"id": a.id, "role": a.role_type, "name": a.display_name, "model": a.model}
                               for a in load_agents(enabled_only=True)]
            except Exception:
                pass
            event_bus.emit("run.started", brief=brief, options=run.options, agents=agents_info)
            set_token_hook(coalescer.hook)

            def _progress_cb(step, total, agent, phase, extra=None):
                event_bus.check_cancel()  # agent siniri: iptal istendiyse burada kes
                extra = extra or {}
                info = {"id": getattr(agent, "id", "") or getattr(agent, "role_type", ""),
                        "role": getattr(agent, "role_type", ""),
                        "name": getattr(agent, "display_name", ""),
                        "model": getattr(agent, "model", "")}
                if phase == "start":
                    coalescer.flush()
                    coalescer.chars_total = 0
                    event_bus.set_agent(info)
                    event_bus.emit("agent.started", agent=info["id"], role=info["role"], name=info["name"],
                                   model=info["model"], step=step, total=total)
                elif phase in ("completed", "error"):
                    coalescer.flush()
                    tr = extra.get("test_results") or {}
                    if phase == "error":
                        st = "error"
                    elif extra.get("is_loop_triggered") or (isinstance(tr, dict) and tr.get("error")):
                        st = "partial"
                    else:
                        st = "ok"
                    event_bus.emit("agent.done", agent=info["id"], status=st,
                                   files=list(extra.get("written") or []),
                                   seconds=extra.get("elapsed_sec"),
                                   tokens=coalescer.chars_total // 4,
                                   **({"error": str(extra.get("error"))[:500]} if phase == "error" else {}))
                if extra_cb:
                    try:
                        extra_cb(step, total, agent, phase, extra)
                    except Exception:
                        pass

            try:
                if settings.execution_mode == "subagent" and resume_chk is None and not start_from_role:
                    from subagent_engine import subagent_orchestrator
                    result = subagent_orchestrator.run(
                        project_brief=brief, project_dir=project_dir, progress_callback=_progress_cb)
                    result = dict(result or {})
                    # Testler hâlâ kalıyorsa "success" değil (önceden her Mod 2 koşusu success görünüyordu:
                    # notcli 37/52, lrucache 94/103)
                    result.setdefault("status", "partial" if result.get("test_ok") is False else "success")
                    if result.get("test_ok") is False and result.get("remaining_error"):
                        try:
                            from main import parse_pytest_summary
                            _c = parse_pytest_summary(result["remaining_error"])
                        except Exception:
                            _c = None
                        if _c:
                            result.setdefault("progress_summary", f"kalan: {_c['passed']} geçti / "
                                                                  f"{_c['failed']} başarısız / {_c['errors']} hata")
                else:
                    import main
                    result = main.run_pipeline(
                        project_brief=brief, progress_callback=_progress_cb, project_dir=project_dir,
                        max_retries=max_retries, resume_checkpoint=resume_chk,
                        start_from_role=start_from_role)
                result = result or {}
                status = result.get("status") or "success"
                if status not in ("success", "partial", "failed"):
                    status = "success"
                files = list(result.get("files_written") or [])
                bits = [f"{result.get('agents_run', '?')} ajan", f"{len(files)} dosya"]
                if result.get("elapsed") is not None:
                    bits.append(f"{float(result['elapsed']):.0f}s")
                summary = ", ".join(bits)
                if result.get("progress_summary"):
                    summary += f"; {result['progress_summary']}"
            except Cancelled:
                status, summary = "cancelled", "Kullanici iptal etti"
            except Exception as exc:  # noqa: BLE001
                logger.exception("[engine] pipeline hatasi")
                status, summary = "failed", str(exc)
                event_bus.emit("error", message=f"Pipeline hatasi: {exc}\n{traceback.format_exc()[-1500:]}")
            finally:
                set_token_hook(None)
                try:
                    coalescer.flush()
                    StdoutProxy.flush_context()
                except Exception:
                    pass
                try:
                    run_budget.stop()
                    brain.set_edit_scope(None)
                except Exception:
                    pass
                try:
                    es.sess.save(es.coordinator.history)
                except Exception:
                    pass
                # Once durumu temizle (istemci run.finished'ta hemen yeni kosu baslatabilsin)
                with self._lock:
                    run.status = status
                    if es.run is run:
                        es.run = None
            event_bus.emit("run.finished", status=status, summary=summary, files=files)


engine = Engine()
