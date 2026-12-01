#!/usr/bin/env python3
"""MYF modern terminal istemcisi: satir ici scrollback + altta sabit canli panel.

Yalnizca motorla (web_server.py) HTTP+SSE uzerinden konusur (docs/ENGINE_PROTOCOL.md).
Kullanim:  tui.py [--demo] [--new] [--session ID] [--ascii]
"""
from __future__ import annotations

import os
import sys

_ROOT = os.path.dirname(os.path.abspath(__file__))
for _d in ("core", "engines", "agents", "llm", "storage"):
    _p = os.path.join(_ROOT, _d)
    if _p not in sys.path:
        sys.path.insert(0, _p)

import argparse
import asyncio
import tempfile
import time
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Optional

from prompt_toolkit import print_formatted_text
from prompt_toolkit.application import Application, in_terminal, run_in_terminal
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import ANSI
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.mouse_events import MouseButton, MouseEventType
from prompt_toolkit.layout import ConditionalContainer, Dimension, HSplit, Layout, VSplit, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from rich.text import Text

from tui_commands import (COMMANDS, LEGACY_HINT, PERM_LABELS, complete, flatten_files, models_from,
                          parse_command, permission_choice_for_key, suggest)
from tui_engine import EngineClient, EngineError, SseReader, ensure_engine
from tui_render import (RecentArea, RenderCtx, TranscriptView, recent_max_height, error_line, fit, get_symbols, info_line, input_border, render_event,
                        render_pager_content, render_panel, render_timeline, shorten_home, status_bar,
                        supports_unicode, to_ansi)
from tui_state import UiState, apply_event

CLIENT = "cli"
BUSY_MSG = "Başka bir çalışma sürüyor"


def to_pt(lines) -> list:
    """Parca satirlari -> prompt_toolkit formatted text."""
    out: list = []
    for i, line in enumerate(lines):
        if i:
            out.append(("", "\n"))
        for st, tx in line:
            out.append((st if st in ("", "bold") else f"fg:{st}", tx))
    return out


def parse_ts(ts) -> Optional[float]:
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


async def run_pager(get_text, title: str) -> None:
    """Tam ekran, kaydirilabilir goruntuleyici (q / esc ile doner)."""
    st = {"top": 0}
    kb = KeyBindings()

    def lines():
        cols = app.output.get_size().columns
        return get_text(cols).split("\n")

    def height():
        return max(app.output.get_size().rows - 1, 3)

    def clamp():
        st["top"] = max(0, min(st["top"], max(len(lines()) - height(), 0)))

    def body():
        clamp()
        return ANSI("\n".join(lines()[st["top"]: st["top"] + height()]))

    def footer():
        ls = lines()
        a = st["top"] + 1
        b = min(st["top"] + height(), len(ls))
        return [("reverse", f" {title}  {a}-{b}/{len(ls)}  q/esc: geri  ↑↓ PgUp PgDn g G: kaydır ")]

    def move(n):
        def h(event):
            st["top"] += n
            clamp()
        return h

    for k, n in (("up", -1), ("k", -1), ("down", 1), ("j", 1), ("pageup", -10 ** 3), ("pagedown", 10 ** 3)):
        kb.add(k)(lambda e, n=n: move(n if abs(n) < 100 else (n // abs(n)) * (height() - 1))(e))
    kb.add("space")(lambda e: move(height() - 1)(e))
    kb.add("home")(lambda e: st.update(top=0))
    kb.add("g")(lambda e: st.update(top=0))
    kb.add("end")(lambda e: st.update(top=10 ** 9))
    kb.add("G")(lambda e: st.update(top=10 ** 9))
    for k in ("q", "escape", "c-c"):
        kb.add(k, eager=True)(lambda e: e.app.exit())
    layout = Layout(HSplit([Window(FormattedTextControl(body), wrap_lines=False),
                            Window(FormattedTextControl(footer), height=1)]))
    app = Application(layout=layout, key_bindings=kb, full_screen=True, mouse_support=False)
    await app.run_async()



async def run_transcript(items: list, sym) -> None:
    """Tam ekran dokum gorunumu: oge basina ac/kapa (enter/bosluk/tik). Fare yalniz burada acik."""
    view = TranscriptView(items, sym)
    kb = KeyBindings()

    def sync():
        size = app.output.get_size()
        view.width, view.height = max(size.columns, 20), max(size.rows - 1, 3)

    def body():
        sync()
        return ANSI("\n".join(view.window()))

    def footer():
        return [("reverse", fit(view.footer(), max(view.width, 20)).ljust(view.width))]

    def act(fn):
        def h(event):
            sync()
            fn()
        return h

    for k, n in (("up", -1), ("k", -1), ("down", 1), ("j", 1)):
        kb.add(k)(act(lambda n=n: view.move(n)))
    kb.add("pageup")(act(lambda: view.scroll(-(view.height - 1))))
    kb.add("pagedown")(act(lambda: view.scroll(view.height - 1)))
    kb.add("home")(act(lambda: (setattr(view, "top", 0), setattr(view, "cursor", 0))))
    kb.add("end")(act(lambda: (setattr(view, "top", 10 ** 9), setattr(view, "cursor", max(len(items) - 1, 0)))))
    for k in ("enter", "space"):
        kb.add(k)(act(view.toggle))
    kb.add("e")(act(view.expand_all))
    kb.add("c")(act(view.collapse_all))
    for k in ("q", "escape", "c-c"):
        kb.add(k, eager=True)(lambda e: e.app.exit())

    def on_mouse(ev):
        sync()
        if ev.event_type == MouseEventType.SCROLL_UP:
            view.scroll(-3)
        elif ev.event_type == MouseEventType.SCROLL_DOWN:
            view.scroll(3)
        elif ev.event_type == MouseEventType.MOUSE_DOWN and ev.button == MouseButton.LEFT:
            view.click(ev.position.y)
        else:
            return NotImplemented
        return None

    class _Ctl(FormattedTextControl):
        def mouse_handler(self, mouse_event):
            return on_mouse(mouse_event)

    sync_size = Window(_Ctl(body), wrap_lines=False)
    layout = Layout(HSplit([sync_size, Window(FormattedTextControl(footer), height=1)]))
    app = Application(layout=layout, key_bindings=kb, full_screen=True, mouse_support=True)
    view.height = max(app.output.get_size().rows - 1, 3)
    view.width = max(app.output.get_size().columns, 20)
    view.ensure_visible()
    await app.run_async()


# Geniş terminallerde içerik bu genişlikte tutulur: süre/token gibi sağa yaslı değerler
# metnin hemen yanında kalır, satırlar 200+ sütuna yayılmaz.
MAX_CONTENT_WIDTH = 120
SHIFT_HINT = "metin seçmek/kaydırmak için Shift'e basılı tutun"

# Ekranı anında yeniden çizdirmeyen yüksek frekanslı olaylar (bkz. pump)
QUIET_EVENTS = {"agent.token", "chat.token", "budget", "log", "clients"}


class TuiApp:
    def __init__(self, client: EngineClient, unicode: bool = True, demo_hooks: bool = False):
        self.client = client
        self.sym = get_symbols(unicode)
        self.ui = UiState()
        self.ctx = RenderCtx(sym=self.sym)
        self.recent = RecentArea(self.sym)
        self.sid = ""
        self.demo = demo_hooks
        self.q: asyncio.Queue = asyncio.Queue()
        self.reader: Optional[SseReader] = None
        self.models: list = []
        self.pick: Optional[dict] = None
        self.tasks: set = set()
        self.exit_armed = 0.0
        self.last_user_client = None
        self.cancel_armed = 0.0
        self.start_wall = time.time()
        self.chat_done = asyncio.Event()
        self._tab_base: Optional[str] = None
        self._tab_idx = 0
        self._tabbing = False
        self.history = InMemoryHistory()
        self.buf = Buffer(history=self.history, multiline=True, on_text_changed=self._on_text)
        self.app: Application = self._build_app()

    # ------------------------------------------------------------------ yardimcilar
    def cols(self) -> int:
        try:
            return min(max(self.app.output.get_size().columns, 40), MAX_CONTENT_WIDTH)
        except Exception:
            import shutil
            return min(max(shutil.get_terminal_size((80, 24)).columns, 40), MAX_CONTENT_WIDTH)

    def spawn(self, coro):
        t = asyncio.ensure_future(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return t

    async def io(self, fn, *a, **kw):
        return await asyncio.get_running_loop().run_in_executor(None, lambda: fn(*a, **kw))

    async def emit(self, renderables) -> None:
        if not renderables:
            return
        text = to_ansi(renderables, self.cols())
        await run_in_terminal(lambda: print_formatted_text(ANSI(text), end=""))

    async def say(self, text: str, style: str = "bright_black") -> None:
        self.ctx.width = self.cols()
        await self.emit([info_line(text, self.ctx, style)])

    async def err(self, text: str) -> None:
        self.ctx.width = self.cols()
        await self.emit([error_line(text, self.ctx)])

    def notice(self, text: str, secs: float = 4.0) -> None:
        self.ui.set_notice(text, secs)
        self.app.invalidate()

    # ------------------------------------------------------------------ yerlesim
    def _on_text(self, _buf) -> None:
        if not self._tabbing:
            self._tab_base = None
        t = self.buf.text
        first = t.split("\n")[0] if t.startswith("/") else ""
        self.ui.suggestions = suggest(first, self.models) if first and "\n" not in t else []

    def panel_text(self):
        return to_pt(render_panel(self.ui, self.sym, self.cols()))

    def status_text(self):
        return to_pt([status_bar(self.ui, self.sym, self.cols())])

    def _inp_rows(self) -> int:
        inner = max(self.cols() - 6, 10)
        rows = sum(max(1, -(-(len(ln) + 2) // inner)) for ln in (self.buf.text.split("\n") or [""]))
        return min(max(rows, 1), 6)

    def recent_height(self) -> int:
        """Son bloga ayrilabilir satir sayisi: panel + giris kutusu (2 kenar) + durum cubugu ayrilir."""
        try:
            rows = self.app.output.get_size().rows
        except Exception:
            import shutil
            rows = shutil.get_terminal_size((80, 24)).lines
        used = len(render_panel(self.ui, self.sym, self.cols())) + 2 + self._inp_rows() + 1
        return recent_max_height(rows, used)

    def recent_text(self):
        return ANSI("\n".join(self.recent.render(self.cols(), self.recent_height())))

    def _recent_mouse(self, ev):
        if ev.event_type == MouseEventType.MOUSE_DOWN and ev.button == MouseButton.LEFT:
            if self.recent.toggle_at(ev.position.y):
                self.app.invalidate()
            return None
        return NotImplemented  # tekerlek vb.: yok say

    def _build_app(self) -> Application:
        sym = self.sym

        class _RecentCtl(FormattedTextControl):
            def mouse_handler(ctl, mouse_event):
                return self._recent_mouse(mouse_event)

        recent = ConditionalContainer(
            Window(_RecentCtl(self.recent_text), dont_extend_height=True, wrap_lines=False),
            filter=Condition(lambda: not self.recent.empty()))
        panel = Window(FormattedTextControl(self.panel_text), dont_extend_height=True)
        top = Window(FormattedTextControl(lambda: [("fg:ansibrightblack", input_border(sym, self.cols(), True))]),
                     height=1)
        bot = Window(FormattedTextControl(lambda: [("fg:ansibrightblack", input_border(sym, self.cols(), False))]),
                     height=1)

        def prefix(lineno, wrap):
            if lineno == 0 and wrap == 0:
                return [("fg:ansicyan bold", f"{sym.prompt} ")]
            return [("", "  ")]

        def inp_height():
            # Tam ekran olmayan modda sabit max=6 kutuyu hep 6 satır yapıyordu: yüksekliği içeriğe göre ver.
            return Dimension.exact(self._inp_rows())

        inp = Window(BufferControl(self.buf), height=inp_height, wrap_lines=True,
                     get_line_prefix=prefix, dont_extend_height=True)
        box = VSplit([Window(width=1, char=sym.v, style="fg:ansibrightblack"), Window(width=1), inp,
                      Window(width=1), Window(width=1, char=sym.v, style="fg:ansibrightblack")])
        status = Window(FormattedTextControl(self.status_text), height=1)
        layout = Layout(HSplit([recent, panel, top, box, bot, status]), focused_element=inp)
        return Application(layout=layout, key_bindings=self._keys(), full_screen=False,
                           mouse_support=True, erase_when_done=True)

    # ------------------------------------------------------------------ tuslar
    def _keys(self) -> KeyBindings:
        kb = KeyBindings()
        ui = self.ui
        has_perm = Condition(lambda: bool(ui.perms) and ui.question is None and not self.buf.text.strip())
        has_q = Condition(lambda: ui.question is not None)

        for k in "1234567":
            kb.add(k, filter=has_perm, eager=True)(lambda e, k=k: self._answer_perm(k))  # _answer_perm anahtari seceneklere karsi dogrular
        for k in ("e", "y", "E", "Y"):
            kb.add(k, filter=has_q, eager=True)(lambda e: self._answer_q(True))
        for k in ("h", "n", "H", "N"):
            kb.add(k, filter=has_q, eager=True)(lambda e: self._answer_q(False))

        @kb.add("enter", eager=True)
        def _enter(event):
            if ui.question is not None:
                return self._answer_q(ui.question.get("default", False))
            text = self.buf.text
            if ui.perms and not text.strip():
                p = ui.perms[0]
                return self._answer_perm(p.get("default") or permission_choice_for_key("enter", p.get("internal", True)))
            if text.strip():
                self.history.append_string(text)
                self.buf.reset()
                self.spawn(self.on_submit(text))

        @kb.add("escape", "enter")
        @kb.add("c-j")
        def _nl(event):
            self.buf.insert_text("\n")

        @kb.add("escape")
        def _esc(event):
            if ui.question is not None:
                return self._answer_q(None)
            if self.pick:
                self.pick = None
                return self.notice("seçim iptal")
            if ui.run_active:
                now = time.monotonic()
                if now - self.cancel_armed < 3.0:
                    self.cancel_armed = 0.0
                    self.spawn(self.cmd_cancel())
                else:
                    self.cancel_armed = now
                    self.notice("çalışmayı iptal etmek için esc'e tekrar bas", 3.0)

        @kb.add("c-c")
        def _cc(event):
            now = time.monotonic()
            if self.buf.text:
                self.buf.reset()
                self.exit_armed = 0.0
            elif now - self.exit_armed < 2.0:
                event.app.exit()
            else:
                self.exit_armed = now
                self.notice("çıkmak için ctrl+c'ye tekrar bas", 2.0)

        @kb.add("c-d")
        def _cd(event):
            if not self.buf.text:
                event.app.exit()

        @kb.add("c-o")
        def _co(event):
            self.spawn(self.open_pager())

        @kb.add("c-t")
        def _ct(event):
            self.spawn(self.open_timeline())

        @kb.add("tab")
        def _tab(event):
            if self._tab_base is None:
                self._tab_base, self._tab_idx = self.buf.text, 0
            else:
                self._tab_idx += 1
            sugs = suggest(self._tab_base, self.models)
            if not sugs:
                self._tab_base = None
                return
            self._tabbing = True
            try:
                new = complete(self._tab_base, sugs, self._tab_idx)
                self.buf.document = Document(new, len(new))
            finally:
                self._tabbing = False

        return kb

    def _answer_q(self, val) -> None:
        q = self.ui.question
        if q and not q["fut"].done():
            q["fut"].set_result(val)
        self.app.invalidate()

    def _answer_perm(self, choice) -> None:
        if not choice or not self.ui.perms:
            return
        keys = [o["key"] for o in self.ui.perms[0].get("options") or []]
        if keys and choice not in keys:
            return
        p = self.ui.perms.pop(0)
        self.app.invalidate()

        async def go():
            try:
                label = next((o.get("label") for o in p.get("options") or [] if o["key"] == choice), "")
                await self.io(self.client.answer_permission, p["id"], choice)
                await self.say(f"izin: {label or PERM_LABELS.get(choice, choice)}")
            except EngineError as e:
                await self.err(f"izin yanıtı gitmedi: {e}")

        self.spawn(go())

    async def ask_yes_no(self, text: str, default: bool = False) -> Optional[bool]:
        fut = asyncio.get_running_loop().create_future()
        self.ui.question = {"text": text, "default": default, "fut": fut}
        self.app.invalidate()
        try:
            return await fut
        finally:
            self.ui.question = None
            self.app.invalidate()

    # ------------------------------------------------------------------ pager / zaman cizelgesi
    async def open_pager(self) -> None:
        if not self.ctx.items:
            return self.notice("döküm boş")
        async with in_terminal():
            await run_transcript(self.ctx.items, self.sym)

    async def open_timeline(self) -> None:
        async with in_terminal():
            await run_pager(lambda w: render_timeline(self.ctx, w), "zaman çizelgesi")

    # ------------------------------------------------------------------ olay akisi
    def on_sse_event(self, ev: dict, loop) -> None:
        loop.call_soon_threadsafe(self.q.put_nowait, ev)

    def on_sse_state(self, ok: bool, loop) -> None:
        def set_():
            self.ui.connected = ok
            self.app.invalidate()
        loop.call_soon_threadsafe(set_)

    def start_reader(self, sid: str) -> None:
        if self.reader:
            self.reader.stop()
        loop = asyncio.get_running_loop()
        self.sid = sid
        self.reader = SseReader(self.client, sid, lambda ev: self.on_sse_event(ev, loop),
                                lambda ok: self.on_sse_state(ok, loop))
        self.reader.start()

    async def pump(self) -> None:
        running_at_start = False
        while True:
            ev = await self.q.get()
            batch = [ev]
            while len(batch) < 500:
                try:
                    batch.append(self.q.get_nowait())
                except asyncio.QueueEmpty:
                    break
            out: list = []
            self.ctx.width = self.cols()
            for ev in batch:
                sess = ev.get("session")
                if sess and self.sid and sess != self.sid:
                    continue
                ts = parse_ts(ev.get("ts"))
                history = ts is not None and ts < self.start_wall - 1.0 and not self.ui.run_active_hint
                try:
                    apply_event(self.ui, ev)
                    out += self.recent.process(ev, self.ctx, history)
                except Exception as e:  # cizim hatasi arayuzu dusurmesin
                    out.append(error_line(f"çizim hatası: {e}", self.ctx))
                if ev.get("type") == "chat.user":
                    self.last_user_client = ev.get("client")
                if ev.get("type") == "chat.done":
                    self.chat_done.set()
                    if (ev.get("start_pipeline") and not history and not self.ui.run_active
                            and self.last_user_client == CLIENT):
                        self.spawn(self._auto_start())
                if ev.get("type") == "run.finished":
                    self.cancel_armed = 0.0
                if ev.get("type") == "permission.request" and not history:
                    self.app.output.bell()
            # Sessiz olaylar (token akışı, bütçe sayaçları): ekranı HEMEN yeniden çizme — model saniyede
            # onlarca token üretirken her olayda çizim terminaldeki fare seçimini iptal ediyordu.
            # Sayaçlar saniyede bir ticker ile güncellenir; görünür değişiklik olunca anında çizilir.
            if out:
                await self.emit(out)
            if out or any(e.get("type") not in QUIET_EVENTS for e in batch):
                self.app.invalidate()

    async def ticker(self) -> None:
        # Saniyede 1 yenileme ve yalnızca meşgulken: sık yeniden çizim terminalde fare seçimini iptal ediyordu.
        while True:
            await asyncio.sleep(1.0)
            if self.ui.run_active or self.ui.chat_busy:
                self.ui.spinner_i += 1
                self.app.invalidate()

    # ------------------------------------------------------------------ oturum
    async def switch_session(self, sid: str, title: str = "", running: bool = False) -> None:
        u = self.ui
        fresh = UiState(provider=u.provider, model=u.model, ctx_limit=u.ctx_limit, project_dir=u.project_dir,
                        session_id=sid, run_active_hint=running)
        u.__dict__.update(fresh.__dict__)  # ayni nesne: tus filtreleri eski referansi tutuyor
        await self.emit(self.recent.flush())
        self.ctx = RenderCtx(sym=self.sym)
        self.start_wall = time.time()
        self.start_reader(sid)
        await self.say(f"oturum: {title or sid}")

    async def bootstrap(self, force_new: bool, want: Optional[str]) -> None:
        try:
            st = await self.io(self.client.settings)
            if isinstance(st, dict):
                self.ui.provider = str(st.get("provider") or st.get("llm_provider") or "")
                self.ui.model = str(st.get("model") or st.get("coordinator_model") or "")
                for k in ("num_ctx", "context_window", "ctx_size", "context_size"):
                    if isinstance(st.get(k), int) and st[k] > 0:
                        self.ui.ctx_limit = st[k]
                        break
        except EngineError:
            pass
        sessions = await self.io(self.client.sessions) or []
        pick = None
        if want:
            pick = next((s for s in sessions if s.get("id") == want), None)
        elif not force_new and sessions:
            act = [s for s in sessions if s.get("active")]
            run = [s for s in sessions if s.get("running")]
            pick = (act or run or sorted(sessions, key=lambda s: s.get("updated_at") or "", reverse=True))[0]
        if pick is None:
            pick = await self.io(self.client.create_session, os.getcwd())
        self.ui.project_dir = pick.get("project_dir") or self.ui.project_dir
        self.ui.run_active_hint = bool(pick.get("running"))
        self.ui.session_id = pick["id"]
        self.start_reader(pick["id"])
        try:
            await self.io(self.client.activate, pick["id"])
        except EngineError:
            pass

    # ------------------------------------------------------------------ giris / komutlar
    async def on_submit(self, text: str) -> None:
        text = text.strip()
        try:
            if self.pick:
                return await self._on_pick(text)
            cmd = parse_command(text)
            if cmd is None:
                await self.io(self.client.send_message, self.sid, text)
                return
            name, arg = cmd
            if name == "?":
                return await self.say(LEGACY_HINT, "yellow")
            await getattr(self, f"cmd_{name}")(arg)
        except EngineError as e:
            await self.err(BUSY_MSG if e.status == 409 else str(e))
        except Exception as e:
            await self.err(f"komut hatası: {e}")

    async def _on_pick(self, text: str) -> None:
        pk, self.pick = self.pick, None
        if text.isdigit() and 1 <= int(text) <= len(pk["items"]):
            await pk["cb"](pk["items"][int(text) - 1])
        else:
            await self.say("seçim iptal")

    async def cmd_help(self, arg="") -> None:
        t = Text()
        for u, d in COMMANDS.values():
            t.append(f"  {u:<18}", style="cyan")
            t.append(d + "\n", style="bright_black")
        t.append("\n  ctrl+o", style="cyan"); t.append("  döküm (enter/tık aç-kapa)   ", style="bright_black")
        t.append("ctrl+t", style="cyan"); t.append("  zaman çizelgesi\n", style="bright_black")
        t.append("  esc", style="cyan"); t.append("     çalışmayı iptal (2x)  ", style="bright_black")
        t.append("alt+enter", style="cyan"); t.append("  yeni satır\n", style="bright_black")
        t.append("  ctrl+c", style="cyan"); t.append("  girişi temizle / 2x çık\n", style="bright_black")
        t.append("  " + SHIFT_HINT, style="bright_black")
        await self.emit([t])

    async def cmd_quit(self, arg="") -> None:
        self.app.exit()

    async def cmd_web(self, arg="") -> None:
        url = "http://localhost:3111"
        await self.say(f"web arayüzü: {url}")
        try:
            webbrowser.open(url)
        except Exception:
            pass

    async def cmd_cd(self, arg: str) -> None:
        if not arg:
            return await self.say("kullanım: /cd <yol>   şu an: " + (shorten_home(self.ui.project_dir) or "-"))
        path = os.path.expanduser(arg)
        if not os.path.isabs(path):
            path = os.path.normpath(os.path.join(self.ui.project_dir or os.getcwd(), path))
        if self.ui.project_dir and os.path.realpath(path) != os.path.realpath(self.ui.project_dir):
            # Farklı klasör = farklı proje: önceki projenin sohbet geçmişi taşınmasın (test7'de koordinatör
            # test6'nın konuşmasını görüp "bu projeyi daha önce tamamladım" dedi). Yeni oturum aç.
            # Eski klasörde açılmaz (o projenin session.json'u ezilmesin); aşağıda hedef klasöre bağlanır.
            s = await self.io(self.client.create_session, None)
            await self.io(self.client.activate, s["id"])
            await self.switch_session(s["id"], s.get("title", ""))
        try:
            await self.io(self.client.set_folder, self.sid, path, False)
        except EngineError as e:
            if os.path.isdir(path) or e.status in (0, 401, 403):
                raise
            if await self.ask_yes_no(f"{shorten_home(path)} yok. Oluşturulsun mu?"):
                await self.io(self.client.set_folder, self.sid, path, True)
            else:
                return
        self.ui.project_dir = path
        await self.say(f"klasör: {shorten_home(path)}")

    async def cmd_model(self, arg: str) -> None:
        if arg:
            await self.io(self.client.patch_settings, model=arg)
            self.ui.model = arg
            return await self.say(f"model: {arg}")
        obj = await self.io(self.client.models, self.ui.provider)
        self.models = models_from(obj)
        if not self.models:
            return await self.say("model listesi boş")
        t = Text()
        for i, m in enumerate(self.models, 1):
            cur = m == self.ui.model
            t.append(f" {self.sym.dot if cur else ' '} {i:>2}  ", style="cyan" if cur else "bright_black")
            t.append(m + "\n", style="bold" if cur else "")
        t.append("  seçmek için: /model <ad>", style="bright_black")
        await self.emit([t])

    async def cmd_provider(self, arg: str) -> None:
        if not arg:
            return await self.say(f"sağlayıcı: {self.ui.provider or '?'}   değiştir: /provider <ad>")
        await self.io(self.client.patch_settings, provider=arg)
        self.ui.provider = arg
        self.models = []
        await self.say(f"sağlayıcı: {arg}")

    async def _start(self, brief: Optional[str], resume: bool) -> None:
        if self.ui.run_active:
            return await self.say("zaten bir çalıştırma var (/cancel)", "yellow")
        fa = await self.ask_yes_no("Full otonomi: hata olursa pes etmeden farklı yollar denensin mi (en fazla 100 tur)?", False)
        if fa is None:
            return await self.say("iptal")
        sb = await self.ask_yes_no("Tam yetki (sandbox): proje klasöründe dosya yazma ve komutlar için izin sorulmasın mı?", False)
        if sb is None:
            return await self.say("iptal")
        opts = {"full_autonomy": fa, "sandbox": sb}
        if resume:
            opts["resume"] = True
        r = await self.io(self.client.start_run, self.sid, brief, **opts)
        if isinstance(r, dict) and (r.get("run") or r.get("run_id")):
            self.ui.run_id = r.get("run") or r.get("run_id")

    async def _auto_start(self) -> None:
        try:
            await self._start(None, False)
        except EngineError as e:
            await self.err(BUSY_MSG if e.status == 409 else str(e))

    async def cmd_run(self, arg: str) -> None:
        await self._start(arg or None, False)

    async def cmd_continue(self, arg: str = "") -> None:
        await self._start(None, True)

    async def cmd_cancel(self, arg: str = "") -> None:
        if not self.ui.run_active or not self.ui.run_id:
            return await self.say("çalışan iş yok")
        await self.io(self.client.cancel_run, self.ui.run_id)
        self.notice("iptal isteği gönderildi")

    async def cmd_new(self, arg: str = "") -> None:
        s = await self.io(self.client.create_session, self.ui.project_dir or os.getcwd())
        await self.io(self.client.activate, s["id"])
        await self.switch_session(s["id"], s.get("title", ""))

    async def cmd_resume(self, arg: str = "") -> None:
        sessions = await self.io(self.client.sessions) or []
        sessions = sorted(sessions, key=lambda s: s.get("updated_at") or "", reverse=True)[:15]
        if not sessions:
            return await self.say("kayıtlı oturum yok")
        t = Text()
        for i, s in enumerate(sessions, 1):
            t.append(f" {i:>2}  ", style="cyan")
            t.append(fit(s.get("title") or s["id"], 24), style="bold")
            t.append("  " + shorten_home(s.get("project_dir", "")), style="bright_black")
            if s.get("running"):
                t.append("  (çalışıyor)", style="yellow")
            t.append("\n")
        t.append("  numara yaz (enter), esc iptal", style="bright_black")
        await self.emit([t])

        async def cb(s):
            await self.io(self.client.activate, s["id"])
            self.ui.project_dir = s.get("project_dir", "")
            await self.switch_session(s["id"], s.get("title", ""), bool(s.get("running")))

        self.pick = {"items": sessions, "cb": cb}

    async def cmd_files(self, arg: str = "") -> None:
        files = flatten_files(await self.io(self.client.files, self.sid))
        if not files:
            return await self.say("dosya yok")
        t = Text()
        for f in files[:60]:
            t.append("  " + f + "\n")
        if len(files) > 60:
            t.append(f"  {self.sym.ellipsis} {len(files) - 60} dosya daha", style="bright_black")
        await self.emit([t])

    # ------------------------------------------------------------------ calistir
    async def run(self, demo_script=None) -> None:
        pump = asyncio.ensure_future(self.pump())
        tick = asyncio.ensure_future(self.ticker())
        extra = asyncio.ensure_future(demo_script(self)) if demo_script else None
        self.ui.set_notice(SHIFT_HINT, 8.0)
        try:
            await self.app.run_async()
        finally:
            rest = self.recent.flush()  # cikista son blok kaybolmasin
            if rest:
                try:
                    print_formatted_text(ANSI(to_ansi(rest, self.cols())), end="")
                except Exception:
                    pass
            for t in (pump, tick, extra, *self.tasks):
                if t:
                    t.cancel()
            if self.reader:
                self.reader.stop()


async def demo_script(app: TuiApp) -> None:
    await asyncio.sleep(0.8)
    await app.say("DEMO: sahte motor, gerçek model yok. Senaryo otomatik oynuyor "
                  "(izin sorusu çıkınca 1 veya 4 bas).", "yellow")
    await asyncio.sleep(1.0)
    await app.io(app.client.send_message, app.sid, "basit bir todo API'si yaz")
    try:
        await asyncio.wait_for(app.chat_done.wait(), 20)
    except asyncio.TimeoutError:
        return
    await asyncio.sleep(1.0)
    await app.io(app.client.start_run, app.sid, None, full_autonomy=False, sandbox=False)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="tui.py", description="MYF terminal istemcisi")
    ap.add_argument("--demo", action="store_true", help="sahte motorla senaryo oynat (model gerekmez)")
    ap.add_argument("--new", action="store_true", help="yeni oturumla başla")
    ap.add_argument("--session", help="oturum id")
    ap.add_argument("--ascii", action="store_true", help="ASCII çizgiler")
    ap.add_argument("--port", type=int, default=3005)
    a = ap.parse_args(argv)

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("Bu arayüz etkileşimli bir terminal gerektirir (TTY yok).", file=sys.stderr)
        return 2

    fake = None
    try:
        if a.demo:
            sys.path.insert(0, os.path.join(_ROOT, "tests"))
            from fake_engine import FakeEngine
            fake = FakeEngine(port=0, home=tempfile.mkdtemp(prefix="myf_demo_"), speed=1.0, write_info=False).start()
            base, token = fake.base, fake.token
        else:
            print("Motor kontrol ediliyor…", flush=True)
            base, token = ensure_engine(port=a.port, on_status=lambda s: print(s, flush=True),
                                        log_path=Path(_ROOT) / "engine.log")
    except EngineError as e:
        print(f"Hata: {e}", file=sys.stderr)
        return 1

    unicode_ok = supports_unicode() and not a.ascii
    app = TuiApp(EngineClient(base, token, CLIENT), unicode=unicode_ok)

    async def go():
        await app.bootstrap(a.new, a.session)
        await app.run(demo_script if a.demo else None)

    try:
        asyncio.run(go())
    except EngineError as e:
        print(f"Hata: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    finally:
        if fake:
            fake.stop()
    print("Çıkıldı. Motor arka planda çalışmaya devam ediyor." if not a.demo else "Demo bitti.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
