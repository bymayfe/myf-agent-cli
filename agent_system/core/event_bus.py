"""
event_bus.py — Engine olay yolu (docs/ENGINE_PROTOCOL.md).

- Oturum basina 2000 olaylik halka tampon (ring buffer) ve monoton artan `seq`.
- subscribe()/unsubscribe(): thread-guvenli kuyruklar; abone `since` ile eski olaylari tekrar alir.
- emit(type, session=None, run=None, **data): herhangi bir thread'den cagrilabilir.
  session/run verilmezse thread-local "baglam"dan (bind) alinir; baglam yoksa olay atilir
  (CLI/test gibi engine disi kullanimlar etkilenmez).
- Cooperative iptal: bind(cancel=Event) ile baglanan thread'de check_cancel() Cancelled firlatir.
  Cancelled bilincli olarak KeyboardInterrupt'tan turer: main.run_pipeline'in mevcut
  `except KeyboardInterrupt` yolu checkpoint'i "interrupted" yazar; `except Exception`
  bloklari onu yutamaz.
"""

from __future__ import annotations
import collections
import contextlib
import queue
import threading
from datetime import datetime
from typing import Any, Optional

RING_SIZE = 2000


class Cancelled(KeyboardInterrupt):
    """Kullanici kosuyu iptal etti (cooperative)."""


class Subscription:
    """Tek bir SSE istemcisinin olay kuyrugu. None = akis kapandi."""

    def __init__(self, session: str):
        self.session = session
        self.q: "queue.Queue[Optional[dict]]" = queue.Queue()

    def close(self) -> None:
        self.q.put(None)


class _Channel:
    def __init__(self) -> None:
        self.seq = 0
        self.ring: collections.deque = collections.deque(maxlen=RING_SIZE)
        self.subs: set[Subscription] = set()


class EventBus:
    def __init__(self, ring_size: int = RING_SIZE) -> None:
        self._lock = threading.Lock()
        self._channels: dict[str, _Channel] = {}
        self._ring_size = ring_size

    def _chan(self, session: str) -> _Channel:
        ch = self._channels.get(session)
        if ch is None:
            ch = _Channel()
            ch.ring = collections.deque(maxlen=self._ring_size)
            self._channels[session] = ch
        return ch

    def emit_to(self, session: str, type_: str, run: Optional[str] = None, **data: Any) -> dict:
        """Belirli oturuma olay yayinlar ve (seq, ts dahil) olay sozlugunu dondurur."""
        with self._lock:
            ch = self._chan(session)
            ch.seq += 1
            ev = {
                "seq": ch.seq,
                "ts": datetime.now().isoformat(timespec="milliseconds"),
                "session": session,
                "run": run,
                "type": type_,
                **data,
            }
            ch.ring.append(ev)
            subs = list(ch.subs)
        for s in subs:
            s.q.put(ev)
        return ev

    def subscribe(self, session: str, since: Optional[int] = None) -> Subscription:
        """since verilirse seq > since olan tampon olaylari once kuyruga konur (atomik)."""
        sub = Subscription(session)
        with self._lock:
            ch = self._chan(session)
            if since is not None:
                for ev in ch.ring:
                    if ev["seq"] > since:
                        sub.q.put(ev)
            ch.subs.add(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        with self._lock:
            ch = self._channels.get(sub.session)
            if ch:
                ch.subs.discard(sub)

    def history(self, session: str, since: int = 0) -> list[dict]:
        with self._lock:
            ch = self._channels.get(session)
            return [e for e in ch.ring if e["seq"] > since] if ch else []

    def last_seq(self, session: str) -> int:
        with self._lock:
            ch = self._channels.get(session)
            return ch.seq if ch else 0

    def close_all(self) -> None:
        with self._lock:
            subs = [s for ch in self._channels.values() for s in ch.subs]
        for s in subs:
            s.close()

    def reset(self) -> None:
        """Testler icin: tum kanallari ve aboneleri temizle."""
        self.close_all()
        with self._lock:
            self._channels.clear()


bus = EventBus()


# ─────────────────────────────────────────────
# Thread-local baglam (pipeline'in derinindeki hook'lar plumbing'siz emit edebilsin)
# ─────────────────────────────────────────────

class _Ctx:
    __slots__ = ("session", "run", "cancel", "agent", "capture_log", "log_buf")

    def __init__(self, session, run, cancel, capture_log):
        self.session = session
        self.run = run
        self.cancel: Optional[threading.Event] = cancel
        self.agent: Optional[dict] = None   # {"id","role","name","model"}
        self.capture_log = capture_log
        self.log_buf = ""


_tls = threading.local()


def current() -> Optional[_Ctx]:
    return getattr(_tls, "ctx", None)


@contextlib.contextmanager
def bind(session: str, run: Optional[str] = None, cancel: Optional[threading.Event] = None,
         capture_log: bool = False):
    """Bu thread'i bir oturum/kosuya baglar (with blogu boyunca)."""
    prev = current()
    _tls.ctx = _Ctx(session, run, cancel, capture_log)
    try:
        yield _tls.ctx
    finally:
        _tls.ctx = prev


def set_agent(info: Optional[dict]) -> None:
    ctx = current()
    if ctx:
        ctx.agent = info


def current_agent_id(default: str = "") -> str:
    ctx = current()
    if ctx and ctx.agent:
        return ctx.agent.get("id") or default
    return default


def emit(type_: str, session: Optional[str] = None, run: Optional[str] = None, **data: Any) -> Optional[dict]:
    """Olay yayinla. session/run yoksa thread-local baglamdan alinir; baglam da yoksa None (atilir)."""
    ctx = current()
    if session is None:
        if not ctx:
            return None
        session = ctx.session
        if run is None:
            run = ctx.run
    return bus.emit_to(session, type_, run=run, **data)


def cancel_requested() -> bool:
    ctx = current()
    return bool(ctx and ctx.cancel is not None and ctx.cancel.is_set())


def check_cancel() -> None:
    """Baglanmis thread'de iptal istendiyse Cancelled firlatir (aksi halde no-op)."""
    if cancel_requested():
        raise Cancelled("kosu iptal edildi")
