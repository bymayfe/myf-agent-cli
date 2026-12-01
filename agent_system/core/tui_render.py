"""TUI cizim: olay -> scrollback (rich) ve durum -> canli panel (prompt_toolkit parcalari).

Hepsi saf fonksiyonlar; terminal gerektirmez.
"""
from __future__ import annotations

import io
import os
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Optional

from rich.cells import cell_len
from rich.console import Console, Group
from rich.markdown import Markdown
from rich.syntax import Syntax
from rich.text import Text

from tui_commands import PERM_LABELS
from tui_state import UiState, est_tokens

PREVIEW_LINES = 6


# --------------------------------------------------------------------------- semboller
@dataclass(frozen=True)
class Symbols:
    dot: str
    ok: str
    err: str
    warn: str
    spin: tuple
    h: str
    v: str
    tl: str
    bl: str
    rtl: str
    rtr: str
    rbl: str
    rbr: str
    sep: str
    minus: str
    arrow: str
    bar_on: str
    bar_off: str
    ellipsis: str
    pending: str
    prompt: str
    fold: str = "▸"
    unfold: str = "▾"
    gutter: str = "┃"
    up: str = "↑"


UNICODE = Symbols(
    dot="●", ok="✓", err="✗", warn="⚠", spin=tuple("⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"), h="─", v="│", tl="┌", bl="└",
    rtl="╭", rtr="╮", rbl="╰", rbr="╯", sep="·", minus="−", arrow="›", bar_on="▓", bar_off="░",
    ellipsis="…", pending="○", prompt="›", fold="▸", unfold="▾", gutter="┃", up="↑",
)
ASCII = Symbols(
    dot="*", ok="v", err="x", warn="!", spin=tuple("|/-\\"), h="-", v="|", tl="+", bl="+",
    rtl="+", rtr="+", rbl="+", rbr="+", sep="-", minus="-", arrow=">", bar_on="#", bar_off=".",
    ellipsis="...", pending="o", prompt=">", fold=">", unfold="v", gutter="|", up="^",
)


# progress eylem adları (ekran çevirisi); continue satırı hiç çizilmez
_PROGRESS_ACTION_TR = {"strategy": "strateji değişti", "stop": "durduruldu"}


def supports_unicode(encoding: Optional[str] = None) -> bool:
    enc = (encoding or getattr(sys.stdout, "encoding", None) or "").lower().replace("_", "-")
    return "utf" in enc


def get_symbols(unicode: Optional[bool] = None) -> Symbols:
    if unicode is None:
        unicode = supports_unicode()
    return UNICODE if unicode else ASCII


# --------------------------------------------------------------------------- yardimcilar
def fit(text: str, width: int, ellipsis: str = "…") -> str:
    """Hucre genisligine gore kirp."""
    text = text.replace("\n", " ")
    if width <= 0:
        return ""
    if cell_len(text) <= width:
        return text
    el = ellipsis if cell_len(ellipsis) < width else ""
    out = ""
    for ch in text:
        if cell_len(out + ch) + cell_len(el) > width:
            break
        out += ch
    return out + el


def fmt_secs(s: float) -> str:
    s = float(s or 0)
    if s < 60:
        return f"{s:.1f}s"
    m, sec = divmod(int(s), 60)
    return f"{m}m{sec:02d}s"


def fmt_tok(n: int) -> str:
    return f"{n/1000:.1f}k" if n >= 1000 else str(int(n))


def shorten_home(path: str, home: Optional[str] = None) -> str:
    if not path:
        return ""
    home = home or os.path.expanduser("~")
    if home and (path == home or path.startswith(home.rstrip("/\\") + os.sep)):
        return "~" + path[len(home.rstrip("/\\")):]
    return path


def _n(v) -> int:
    if isinstance(v, (list, tuple, set, dict)):
        return len(v)
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _as_text(parts) -> Text:
    t = Text()
    for s, st in parts:
        t.append(s, style=st)
    return t


def lr_line(left: Text, right: str, width: int, right_style: str = "bright_black") -> Text:
    """Sola yasli metin + sagda sabit metin; tek satira sigdirir."""
    rw = cell_len(right)
    avail = max(width - rw - 1, 8)
    if left.cell_len > avail:
        left.truncate(avail, overflow="ellipsis")
    pad = max(width - left.cell_len - rw, 1)
    out = left.copy()
    out.append(" " * pad)
    out.append(right, style=right_style)
    return out


# --------------------------------------------------------------------------- baglam
@dataclass
class RenderCtx:
    sym: Symbols = field(default_factory=get_symbols)
    width: int = 80
    thinking_chars: int = 0
    thinking_text: str = ""
    agents: dict = field(default_factory=dict)
    long_title: str = ""
    long_kind: str = ""  # diff | text
    long_text: str = ""
    timeline: list = field(default_factory=list)  # (offset_s, kind, text, ok)
    t0: Optional[float] = None
    files: list = field(default_factory=list)
    test_runs: int = 0
    last_test: Optional[dict] = None
    run_started_at: Optional[float] = None
    items: list = field(default_factory=list)  # dokum ogeleri (bkz. add_item)
    agent_buf: dict = field(default_factory=dict)  # agent id -> biriken agent.token metni
    verbose_logs: bool = False  # log olaylari: yalnizca uyari/hata gosterilir (True: hepsi)
    item_seq: int = 0  # add_item sayaci (MAX_ITEMS kirpmasindan bagimsiz "kac oge eklendi")

    def tl(self, kind: str, text: str, ok: Optional[bool] = None) -> None:
        now = time.monotonic()
        if self.t0 is None:
            self.t0 = now
        self.timeline.append((now - self.t0, kind, text, ok))


def to_ansi(renderables, width: int = 80, color: bool = True) -> str:
    """Rich renderable'lari ANSI metne cevir."""
    buf = io.StringIO()
    con = Console(file=buf, width=width, force_terminal=color, color_system="256" if color else None,
                  legacy_windows=False, highlight=False, emoji=False, soft_wrap=False)
    if not isinstance(renderables, (list, tuple)):
        renderables = [renderables]
    for r in renderables:
        con.print(r)
    return buf.getvalue()


# --------------------------------------------------------------------------- diff
_HDR = re.compile(r"^(---|\+\+\+|@@|diff |index |new file|deleted file|\\ No newline)")


def diff_body(diff: str) -> list:
    return [ln for ln in (diff or "").splitlines() if not _HDR.match(ln)]


def render_diff_preview(path: str, added: int, removed: int, diff: str, ctx: RenderCtx) -> list:
    s, w = ctx.sym, ctx.width
    body = diff_body(diff)
    head = Text(" ")
    head.append(s.tl + " ", style="bright_black")
    stats = f"  +{added} {s.minus}{removed}"
    room = max(w - 4 - cell_len(stats), 6)
    head.append(fit(path, room, s.ellipsis), style="bold")
    head.append("  ")
    head.append(f"+{added}", style="green")
    head.append(f" {s.minus}{removed}", style="red")
    fill = w - head.cell_len - 1
    if fill > 1:
        head.append(" " + s.h * (fill - 1), style="bright_black")
    out = [head]
    for ln in body[:PREVIEW_LINES]:
        row = Text(" ")
        row.append(s.v + " ", style="bright_black")
        sty = "green" if ln.startswith("+") else "red" if ln.startswith("-") else "bright_black"
        txt = ln
        if ln.startswith("-"):
            txt = s.minus + ln[1:] if s.minus != "-" else ln
        row.append(fit(txt, w - 4, s.ellipsis), style=sty)
        out.append(row)
    foot = Text(" ")
    foot.append(s.bl, style="bright_black")
    rest = len(body) - PREVIEW_LINES
    if rest > 0:
        foot.append(f" {s.ellipsis} {rest} satır daha  (ctrl+o: döküm)", style="bright_black")
    out.append(foot)
    return out


# --------------------------------------------------------------------------- dokum ogeleri
MAX_ITEMS = 2000
AGENT_BODY_CAP = 200_000
_DEFAULT_EXPANDED = ("user", "assistant")


def add_item(ctx: "RenderCtx", kind: str, title: str, body: str = "", collapsible: Optional[bool] = None,
             expanded: Optional[bool] = None) -> dict:
    """Dokum listesine oge ekle (en fazla MAX_ITEMS; eskiler duser)."""
    body = body or ""
    if collapsible is None:
        collapsible = bool(body.strip()) and kind in ("thinking", "diff", "agent", "test")
    if expanded is None:
        expanded = kind in _DEFAULT_EXPANDED
    item = {"kind": kind, "title": " ".join(str(title).split()), "body": body,
            "collapsible": bool(collapsible), "expanded": bool(expanded)}
    ctx.items.append(item)
    ctx.item_seq += 1
    if len(ctx.items) > MAX_ITEMS:
        del ctx.items[: len(ctx.items) - MAX_ITEMS]
    return item


def toggle_item(items: list, idx: int) -> bool:
    """idx'teki ogeyi ac/kapa; yalnizca katlanabilir ogelerde calisir. Degisti mi?"""
    if 0 <= idx < len(items) and items[idx]["collapsible"]:
        items[idx]["expanded"] = not items[idx]["expanded"]
        return True
    return False


def set_all_expanded(items: list, expanded: bool) -> None:
    for it in items:
        if it["collapsible"]:
            it["expanded"] = expanded


def move_cursor(items: list, cur: int, delta: int) -> int:
    if not items:
        return 0
    return max(0, min(cur + delta, len(items) - 1))


def last_collapsible(items: list) -> int:
    for i in range(len(items) - 1, -1, -1):
        if items[i]["collapsible"]:
            return i
    return max(len(items) - 1, 0)


def item_at_line(starts: list, line: int) -> tuple:
    """Dokum satir numarasi -> (oge indeksi, baslik satiri mi). Bos/aralik disi: (-1, False)."""
    import bisect
    if not starts or line < 0:
        return -1, False
    i = bisect.bisect_right(starts, line) - 1
    return i, line == starts[i]


MAX_BODY_LINES = 3000


class TranscriptView:
    """Tam ekran dokum gorunumunun saf durumu (terminal gerektirmez). Govde satirlari
    oge+genislik basina onbellekte; her tus basisinda yalniz gorunen pencere uretilir."""

    def __init__(self, items: list, sym: Symbols):
        self.items, self.sym = items, sym
        self.cursor = last_collapsible(items)
        self.top = 10 ** 9  # alta ac; clamp ile duzelir
        self.width, self.height = 80, 24
        self._cache: dict = {}

    # -- govde
    def _body_lines(self, it: dict, width: int) -> list:
        key = (id(it), width)
        got = self._cache.get(key)
        if got is not None:
            return got
        body = it["body"]
        lines = body.splitlines()
        note = ""
        if len(lines) > MAX_BODY_LINES:
            note = f"{self.sym.ellipsis} {len(lines) - MAX_BODY_LINES} satır daha kesildi"
            body = "\n".join(lines[:MAX_BODY_LINES])
        w = max(width - 4, 20)
        if it["kind"] == "diff":
            r = Syntax(body, "diff", theme="ansi_dark", word_wrap=True, background_color="default")
        elif it["kind"] == "thinking":
            r = Text(body, style="dim italic")
        elif it["kind"] == "assistant":
            r = Markdown(body)
        else:
            r = Text(body)
        rows = to_ansi(r, w).rstrip("\n").split("\n")
        if note:
            rows.append(to_ansi(Text(note, style="bright_black"), w).rstrip("\n"))
        rows = ["    " + x for x in rows]
        if len(self._cache) > 400:
            self._cache.clear()
        self._cache[key] = rows
        return rows

    def _shows_body(self, it: dict) -> bool:
        if not it["body"].strip() or not it["expanded"]:
            return False
        if it["kind"] == "user":
            return "\n" in it["body"].strip()
        return it["collapsible"] or it["kind"] == "assistant"

    def height_of(self, i: int) -> int:
        it = self.items[i]
        if not self._shows_body(it):
            return 1
        return 1 + len(self._body_lines(it, self.width))

    def starts(self) -> tuple:
        out, pos = [], 0
        for i in range(len(self.items)):
            out.append(pos)
            pos += self.height_of(i)
        return out, pos

    # -- baslik
    def title_line(self, i: int, selected: bool) -> str:
        it, s = self.items[i], self.sym
        if it["collapsible"]:
            mark = (s.unfold if it["expanded"] else s.fold) + " "
        else:
            mark = "  "
        t = Text()
        kind = it["kind"]
        sty = {"user": "bold", "agent": "", "diff": "", "rejected": "yellow"}.get(kind, "bright_black")
        if kind == "user":
            t.append(mark + s.prompt + " ", style="bold cyan")
        else:
            t.append(mark, style="cyan")
        t.append(fit(it["title"], max(self.width - cell_len(t.plain) - 1, 4), s.ellipsis), style=sty)
        if selected:
            t.append(" " * max(self.width - t.cell_len, 0))
            t.stylize("reverse")
        return to_ansi(t, self.width).rstrip("\n")

    # -- gezinme
    def clamp(self) -> None:
        _, total = self.starts()
        self.top = max(0, min(self.top, max(total - self.height, 0)))

    def ensure_visible(self) -> None:
        if not self.items:
            return
        starts, total = self.starts()
        a = starts[self.cursor]
        b = a + self.height_of(self.cursor)
        if a < self.top:
            self.top = a
        elif b > self.top + self.height:
            self.top = max(b - self.height, 0) if b - a <= self.height else a
        self.clamp()

    def move(self, delta: int) -> None:
        self.cursor = move_cursor(self.items, self.cursor, delta)
        self.ensure_visible()

    def scroll(self, n: int) -> None:
        self.top += n
        self.clamp()

    def toggle(self) -> None:
        if toggle_item(self.items, self.cursor):
            self.ensure_visible()

    def expand_all(self) -> None:
        set_all_expanded(self.items, True)
        self.ensure_visible()

    def collapse_all(self) -> None:
        set_all_expanded(self.items, False)
        self.ensure_visible()

    def click(self, row: int) -> None:
        """Pencere satiri -> baslik satirina tiklandiysa sec ve ac/kapa."""
        starts, _ = self.starts()
        i, is_title = item_at_line(starts, self.top + row)
        if i >= 0 and is_title:
            self.cursor = i
            self.toggle()

    # -- cizim
    def window(self) -> list:
        """Gorunen pencere: height adet ANSI satir (kisa icerik bos satirla tamamlanir)."""
        self.clamp()
        starts, total = self.starts()
        out: list = []
        for i, st in enumerate(starts):
            h = self.height_of(i)
            if st + h <= self.top:
                continue
            if st >= self.top + self.height:
                break
            rows = [self.title_line(i, i == self.cursor)]
            if h > 1:
                rows += self._body_lines(self.items[i], self.width)
            lo = max(self.top - st, 0)
            out += rows[lo: lo + self.top + self.height - st - lo]
        return out[: self.height]

    def footer(self) -> str:
        n = len(self.items)
        return (f" döküm  {min(self.cursor + 1, n)}/{n}  {self.sym.v} ↑↓ gez  enter/tık aç-kapa  "
                f"e hepsini aç  c hepsini kapa  q geri ")


# --------------------------------------------------------------------------- olay -> scrollback
_STATUS = {
    "ok": ("ok", "green", None),
    "error": ("err", "red", "hata"),
    "partial": ("warn", "yellow", "kısmi"),
}


def _first_failure(summary: str) -> str:
    lines = [ln.strip() for ln in (summary or "").splitlines() if ln.strip()]
    for pat in ("FAILED", "Error", "assert"):
        for ln in lines:
            if pat in ln:
                return re.sub(r"^FAILED\s+", "", ln)
    return lines[0] if lines else ""


def render_event(ev: dict, ctx: RenderCtx) -> list:
    """Tek olayi scrollback'e yazilacak rich renderable listesine cevir.
    Durum biriktirme (dusunce, uzun cikti, zaman cizelgesi) ctx uzerinden yapilir."""
    s, w = ctx.sym, ctx.width
    t = ev.get("type") or ev.get("event") or ""
    out: list = []

    if t == "chat.user" and ev.get("client") == "auto":
        # Mod 3: test çıktısı modele otomatik geri verildi (metni ctrl+o dökümünde)
        out.append(Text(f" {s.dot} otomatik geri bildirim modele verildi", style="bright_black italic"))
        add_item(ctx, "test", "otomatik geri bildirim", ev.get("text", ""))
        ctx.thinking_chars = 0
        ctx.thinking_text = ""

    elif t == "chat.applied":
        files, tests = ev.get("files") or [], ev.get("tests") or {}
        row = Text(" ")
        row.append(f"{s.dot} ", style="green" if tests.get("ok", True) else "red")
        row.append("Uygulandı  ", style="bold")
        if files:
            row.append(", ".join(files), style="cyan")
        else:
            row.append("cevapta dosya yok" if ev.get("next") else "dosya yazılamadı", style="red")
        if files and tests:
            if not tests.get("ran"):
                row.append(f" {s.sep} test yok", style="bright_black")
            elif tests.get("ok"):
                row.append(f" {s.sep} testler geçti ({tests.get('passed')})", style="green")
            else:
                row.append(f" {s.sep} testler başarısız ({tests.get('passed') or 0}/{tests.get('ran')})", style="red")
        if ev.get("reverted"):
            row.append(f" {s.sep} gerileme geri alındı", style="yellow")
        if ev.get("next"):
            row.append(f" {s.sep} otomatik düzeltme turu {int(ev.get('turn') or 0) + 1}/3", style="yellow")
        out.append(row)

    elif t == "chat.user":
        row = Text()
        row.append(f"{s.prompt} ", style="bold cyan")
        row.append(ev.get("text", ""), style="bold")
        out += [Text(""), row]
        add_item(ctx, "user", ev.get("text", ""), ev.get("text", ""))
        ctx.tl("chat", "sen: " + fit(ev.get("text", ""), 60))
        ctx.thinking_chars = 0
        ctx.thinking_text = ""

    elif t == "chat.token":
        if ev.get("role") == "thinking":
            ctx.thinking_chars += len(ev.get("text", ""))
            ctx.thinking_text += ev.get("text", "")

    elif t == "chat.done":
        if ctx.thinking_chars:
            n = est_tokens("x" * ctx.thinking_chars)
            out.append(Text(f" {s.sep} düşünce {s.sep} {n} tok  (ctrl+o: döküm)", style="bright_black italic"))
            ctx.long_title, ctx.long_kind, ctx.long_text = "düşünce", "text", ctx.thinking_text
            add_item(ctx, "thinking", f"düşünce {s.sep} {n} tok", ctx.thinking_text)
        ctx.thinking_chars = 0
        ctx.thinking_text = ""
        text = ev.get("text", "")
        if ev.get("error"):
            out.append(Text(f" {s.warn} koordinatör hatası: {ev['error']}", style="red"))
        if text.strip():
            out.append(Markdown(text))
        if ev.get("plan"):
            out.append(Text(f" {s.dot} plan hazır {s.sep} /run ile başlat", style="cyan"))
        if text.strip():
            add_item(ctx, "assistant", "asistan yanıtı", text)
        ctx.tl("chat", "asistan yanıtı")

    elif t == "run.started":
        agents = ev.get("agents") or []
        ctx.agents = {a.get("id"): a for a in agents}
        ctx.run_started_at = time.monotonic()
        ctx.files = []
        ctx.test_runs = 0
        brief = fit(str(ev.get("brief") or ""), max(w - 22, 10), s.ellipsis)
        head = Text()
        head.append(f" {s.h * 3} çalıştırma başladı ", style="bold cyan")
        head.append(brief, style="bright_black")
        out += [Text(""), head]
        names = f" {s.arrow} ".join(a.get("role") or a.get("name") or "?" for a in agents)
        if names:
            out.append(Text(" " + fit(names, w - 2, s.ellipsis), style="bright_black"))
        add_item(ctx, "run", "çalıştırma başladı " + str(ev.get("brief") or ""))
        ctx.agent_buf = {}
        ctx.tl("run", "çalıştırma başladı")

    elif t == "agent.started":
        ctx.agents.setdefault(ev.get("agent"), {}).update(
            {"role": ev.get("role"), "name": ev.get("name")})
        ctx.agent_buf[ev.get("agent")] = ""
        ctx.tl("agent", f"{ev.get('role') or ev.get('name')} başladı")

    elif t == "agent.token":
        aid = ev.get("agent")
        buf = ctx.agent_buf.get(aid, "") + str(ev.get("text", ""))
        if len(buf) > AGENT_BODY_CAP:
            buf = buf[-AGENT_BODY_CAP:]
        ctx.agent_buf[aid] = buf

    elif t == "agent.done":
        a = ctx.agents.get(ev.get("agent"), {})
        role = a.get("role") or a.get("name") or str(ev.get("agent"))
        key, color, label = _STATUS.get(ev.get("status", "ok"), _STATUS["ok"])
        icon = {"ok": s.dot, "err": s.err, "warn": s.dot}[key]
        files = ev.get("files") or []
        if label and not files:
            summ = label
        elif files:
            summ = fit(", ".join(os.path.basename(f) for f in files), max(w - 30, 10), s.ellipsis)
            if label:
                summ = f"{label} {s.sep} {summ}"
        else:
            summ = "tamamlandı"
        left = Text(" ")
        left.append(icon + " ", style=color if key != "ok" else "cyan")
        left.append(f"{role:<10} ", style="bold")
        left.append(summ)
        out.append(lr_line(left, fmt_secs(ev.get("seconds", 0)), w))
        add_item(ctx, "agent", f"{role} {s.sep} {summ} {s.sep} {fmt_secs(ev.get('seconds', 0))}",
                 ctx.agent_buf.pop(ev.get("agent"), ""))
        ctx.tl("agent", f"{role} {fmt_secs(ev.get('seconds', 0))} {summ}", key == "ok")

    elif t == "file.written":
        path = ev.get("path", "")
        out += render_diff_preview(path, _n(ev.get("added")), _n(ev.get("removed")), ev.get("diff", ""), ctx)
        ctx.long_title, ctx.long_kind, ctx.long_text = path, "diff", ev.get("diff", "")
        add_item(ctx, "diff", f"{path} +{_n(ev.get('added'))} {s.minus}{_n(ev.get('removed'))}",
                 ev.get("diff", ""))
        ctx.files.append(path)
        ctx.tl("file", f"{path} +{_n(ev.get('added'))} -{_n(ev.get('removed'))}")

    elif t == "file.rejected":
        row = Text(f" {s.warn} ", style="yellow")
        row.append(f"{ev.get('path', '')} reddedildi", style="bright_black")
        row.append(f" {s.sep} {ev.get('reason', '')}", style="bright_black")
        det = (ev.get("detail") or "").strip()
        if det:
            row.append(f" {s.sep} {det}", style="bright_black")
        row.truncate(w - 1, overflow="ellipsis")
        out.append(row)
        add_item(ctx, "rejected", row.plain.strip())
        ctx.tl("file", f"reddedildi: {ev.get('path', '')} ({ev.get('reason', '')})", False)

    elif t == "test.result":
        ok = bool(ev.get("ok"))
        p, f, e = _n(ev.get("passed")), _n(ev.get("failed")), _n(ev.get("errors"))
        ctx.test_runs += 1
        ctx.last_test = ev
        row = Text(" ")
        # Hiç test yok (engine bayrağı ya da toplam 0): yeşil "0 geçti" yerine nötr "test yok"
        no_tests = ok and (bool(ev.get("no_tests")) or (p + f + e) == 0)
        if no_tests:
            row.append(f"{s.dot} ", style="bright_black")
            row.append("Testler    ", style="bold")
            row.append("test yok", style="bright_black")
        elif ok:
            row.append(f"{s.ok} ", style="green")
            row.append("Testler    ", style="bold")
            row.append(f"{p} geçti", style="green")
        else:
            row.append(f"{s.err} ", style="red")
            row.append("Testler    ", style="bold")
            row.append(f"{f + e} başarısız", style="red")
            if p:
                row.append(f" {s.sep} {p} geçti", style="bright_black")
        row.truncate(w - 1, overflow="ellipsis")
        out.append(row)
        if not ok:
            first = _first_failure(ev.get("summary", ""))
            if first:
                out.append(Text("   " + fit(first, w - 4, s.ellipsis), style="bright_black"))
            if ev.get("summary"):
                ctx.long_title, ctx.long_kind, ctx.long_text = "test çıktısı", "text", ev.get("summary", "")
        add_item(ctx, "test", row.plain.strip(), ev.get("summary", "") if not no_tests else "")
        ctx.tl("test", "test yok" if no_tests else f"{p} geçti, {f + e} başarısız", None if no_tests else ok)

    elif t == "progress":
        action = ev.get("action") or "continue"
        label = _PROGRESS_ACTION_TR.get(action, action)
        if action != "continue":
            tot = ev.get("total")
            tests_txt = "test yok" if not tot else f"{_n(ev.get('passed'))}/{_n(tot)} test"
            row = Text(f" {s.dot} ", style="bright_black")
            row.append(f"tur {ev.get('turn', '?')}/{ev.get('max_turns', '?')} {s.sep} "
                       f"{tests_txt} {s.sep} {label}",
                       style="bright_black")
            row.truncate(w - 1, overflow="ellipsis")
            out.append(row)
            add_item(ctx, "progress", row.plain.strip())
            ctx.tl("progress", f"tur {ev.get('turn')}: {label}")

    elif t == "permission.resolved":
        ch = ev.get("choice", "")
        by = ev.get("by", "")
        row = Text(f" {s.sep} izin yanıtı: {ch}" + (f" ({by})" if by else ""), style="bright_black")
        out.append(row)
        ctx.tl("izin", f"yanıt {ch}")

    elif t == "log":
        txt = (ev.get("text") or "").rstrip()
        lvl = ev.get("level", "")
        if txt and (ctx.verbose_logs or lvl in ("warn", "warning", "error")):
            sty = "yellow" if lvl in ("warn", "warning") else "red" if lvl == "error" else "bright_black"
            for ln in txt.splitlines()[:3]:
                out.append(Text("   " + fit(ln, w - 4, s.ellipsis), style=sty))

    elif t == "run.finished":
        status = ev.get("status", "success")
        label, color = {
            "success": ("başarılı", "green"), "partial": ("kısmi", "yellow"),
            "failed": ("başarısız", "red"), "cancelled": ("iptal edildi", "bright_black"),
        }.get(status, (status, "bright_black"))
        head = Text()
        head.append(f" {s.h * 3} çalıştırma bitti {s.sep} ", style="bold cyan")
        head.append(label, style=f"bold {color}")
        out += [Text(""), head]
        files = ev.get("files") or ctx.files
        el = ""
        if ctx.run_started_at is not None:
            el = f" {s.sep} " + fmt_secs(time.monotonic() - ctx.run_started_at)
        out.append(Text(f" {len(files)} dosya {s.sep} {ctx.test_runs} test turu{el}", style="bright_black"))
        summ = (ev.get("summary") or "").strip()
        if summ:
            for ln in summ.splitlines()[:6]:
                out.append(Text(" " + fit(ln, w - 2, s.ellipsis)))
        out.append(Text(""))
        add_item(ctx, "run", f"çalıştırma bitti {s.sep} {label}")
        ctx.tl("run", f"bitti: {label}", status == "success")

    elif t == "error":
        row = Text(f" {s.err} hata: ", style="bold red")
        row.append(str(ev.get("message", "")))
        out.append(row)
        add_item(ctx, "info", f"hata: {ev.get('message', '')}")
        ctx.tl("hata", str(ev.get("message", "")), False)

    return out


# --------------------------------------------------------------------------- son blok (canli alanin ustu)
RECENT_BODY_LINES = 20
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# bu olaylar ogelerini scrollback yerine son blokta tutar
_RECENT_TYPES = ("chat.done", "chat.applied", "agent.done", "file.written", "test.result", "file.rejected")
# bu olaylar once onceki son bloku scrollback'e iter
_RECENT_FLUSH_ON = ("chat.user", "agent.started", "run.started")
_KIND_STYLE = {"thinking": ("düşünce", "dim magenta"), "diff": ("diff", "dim blue"),
               "agent": ("çıktı", "dim cyan"), "test": ("test", "dim yellow")}


def _vis_len(ansi: str) -> int:
    return cell_len(_ANSI_RE.sub("", ansi))


def recent_item_at(hits: list, y: int) -> int:
    """Son blok pencere satiri -> tiklanabilir baslik satirinin oge indeksi (yoksa -1)."""
    if 0 <= y < len(hits):
        return hits[y]
    return -1


def recent_max_height(rows: int, used: int) -> int:
    """Son bloga ayrilabilir satir: terminal satiri - panel/giris/durum yuksekligi - 1 bos satir."""
    return max(rows - used - 1, 0)


class RecentArea:
    """Mevcut turun ogelerini (dusunce, yanit, adim ciktisi, diff, test) scrollback'e basmadan tutan
    dinamik alan. Saf durum + cizim; terminal gerektirmez."""

    def __init__(self, sym: Symbols):
        self.sym = sym
        self.entries: list = []  # {"items": [...], "out": [renderable...]}
        self.version = 0
        self._cache: dict = {}  # (id(oge), genislik, acik) -> [(ansi, baslik_mi)]
        self._memo: Optional[tuple] = None
        self._hits: list = []

    # -- durum
    @property
    def items(self) -> list:
        return [it for e in self.entries for it in e["items"]]

    def empty(self) -> bool:
        return not self.entries

    def add(self, items: list, out: list) -> None:
        self.entries.append({"items": list(items), "out": list(out)})
        self.version += 1

    def flush(self) -> list:
        """Scrollback'e basilacak (kapali bicimli) renderable'lar; alani bosaltir."""
        out = [r for e in self.entries for r in e["out"]]
        self.entries = []
        self._cache.clear()
        self._memo = None
        self._hits = []
        self.version += 1
        return out

    def process(self, ev: dict, ctx: "RenderCtx", history: bool = False) -> list:
        """render_event + son blok yonlendirmesi. Hemen basilacak renderable'lari dondurur."""
        t = ev.get("type") or ev.get("event") or ""
        pre: list = []
        if t in _RECENT_FLUSH_ON and not history:
            pre = self.flush()
        before = ctx.item_seq
        r = render_event(ev, ctx)
        if history:
            return []
        k = min(ctx.item_seq - before, len(ctx.items))
        new = ctx.items[len(ctx.items) - k:] if k else []
        if t in _RECENT_TYPES and new:
            if t == "chat.done":
                if ev.get("error"):
                    new.append(_loose_item("info", f"koordinatör hatası: {ev['error']}"))
                if ev.get("plan"):
                    new.append(_loose_item("info", f"plan hazır {self.sym.sep} /run ile başlat"))
            self.add(new, r)
            return pre
        return pre + r

    def toggle_at(self, y: int) -> bool:
        i = recent_item_at(self._hits, y)
        items = self.items
        if 0 <= i < len(items) and toggle_item(items, i):
            self.version += 1
            self._memo = None
            return True
        return False

    # -- cizim
    def _frame(self, it: dict, w: int) -> list:
        s = self.sym
        label, bs = _KIND_STYLE.get(it["kind"], (it["kind"], "dim"))
        inner = max(w - 4, 8)
        body = it["body"].strip("\n")
        if it["kind"] == "diff":
            r = Syntax(body, "diff", theme="ansi_dark", word_wrap=True, background_color="default")
        elif it["kind"] == "thinking":
            r = Text(body, style="dim italic")
        else:
            r = Text(body)
        rows = to_ansi(r, inner).rstrip("\n").split("\n")
        extra = ""
        if len(rows) > RECENT_BODY_LINES:
            extra = f"{s.ellipsis} {len(rows) - RECENT_BODY_LINES} satır daha (ctrl+o)"
            rows = rows[:RECENT_BODY_LINES]
        edge = to_ansi(Text(s.v, style=bs), 4).rstrip("\n")
        top = Text(s.rtl + s.h + f" {label} ", style=bs)
        top.append(s.h * max(w - top.cell_len - 1, 0) + s.rtr, style=bs)
        out = [to_ansi(top, w).rstrip("\n")]
        for row in rows:
            out.append(f"{edge} {row}{' ' * max(inner - _vis_len(row), 0)} {edge}")
        if extra:
            out.append(f"{edge} " + to_ansi(Text(fit(extra, inner, s.ellipsis), style="bright_black"), inner)
                       .rstrip("\n") + f"{' ' * max(inner - cell_len(fit(extra, inner, s.ellipsis)), 0)} {edge}")
        out.append(to_ansi(Text(s.rbl + s.h * (w - 2) + s.rbr, style=bs), w).rstrip("\n"))
        return out

    def _item_lines(self, it: dict, w: int) -> list:
        key = (id(it), w, it["expanded"])
        got = self._cache.get(key)
        if got is not None:
            return got
        s, kind = self.sym, it["kind"]
        if it["collapsible"]:
            t = Text()
            t.append((s.unfold if it["expanded"] else s.fold) + " ", style="cyan")
            sty = "" if kind in ("agent", "diff") else "bright_black"
            t.append(fit(it["title"], max(w - 3, 4), s.ellipsis), style=sty)
            lines = [(to_ansi(t, w).rstrip("\n"), True)]
            if it["expanded"] and it["body"].strip():
                lines += [(x, False) for x in self._frame(it, w)]
        elif kind == "assistant" and it["body"].strip():
            lines = [(x, False) for x in to_ansi(Markdown(it["body"]), max(w - 1, 10)).rstrip("\n").split("\n")]
        else:
            sty = {"rejected": "yellow", "info": "yellow"}.get(kind, "bright_black")
            lines = [(to_ansi(Text(fit(it["title"], w - 1, s.ellipsis), style=sty), w).rstrip("\n"), False)]
        if len(self._cache) > 400:
            self._cache.clear()
        self._cache[key] = lines
        return lines

    def render(self, width: int, max_h: int) -> list:
        """ANSI satirlari (en fazla max_h). Sigmazsa alttaki kisim + ust satir '↑ N satır daha'."""
        memo_key = (width, max_h, self.version)
        if self._memo and self._memo[0] == memo_key:
            self._hits = self._memo[2]
            return self._memo[1]
        s, w = self.sym, max(width - 2, 12)
        gut = to_ansi(Text(s.gutter + " ", style="dim cyan"), 4).rstrip("\n")
        full: list = []  # (ansi, oge indeksi veya -1)
        idx = 0
        for e in self.entries:
            for it in e["items"]:
                for ansi, is_title in self._item_lines(it, w):
                    full.append((gut + ansi, idx if is_title else -1))
                idx += 1
        if max_h <= 0:
            lines, hits = [], []
        elif len(full) <= max_h:
            lines, hits = [a for a, _ in full], [h for _, h in full]
        else:
            keep = max_h - 1
            shown = full[len(full) - keep:] if keep else []
            note = to_ansi(Text(f"{s.up} {len(full) - keep} satır daha {s.sep} ctrl+o döküm", style="bright_black"),
                           w).rstrip("\n")
            lines = [gut + note] + [a for a, _ in shown]
            hits = [-1] + [h for _, h in shown]
        self._hits = hits
        self._memo = (memo_key, lines, hits)
        return lines


def _loose_item(kind: str, title: str) -> dict:
    return {"kind": kind, "title": title, "body": "", "collapsible": False, "expanded": False}


def info_line(text: str, ctx: RenderCtx, style: str = "bright_black") -> Text:
    return Text(" " + fit(text, ctx.width - 2, ctx.sym.ellipsis), style=style)


def error_line(text: str, ctx: RenderCtx) -> Text:
    row = Text(f" {ctx.sym.err} ", style="red")
    row.append(fit(text, ctx.width - 4, ctx.sym.ellipsis))
    return row


# --------------------------------------------------------------------------- pager / zaman cizelgesi
def render_pager_content(ctx: RenderCtx, width: int) -> str:
    if not ctx.long_text:
        return to_ansi(Text("Gösterilecek uzun çıktı yok.", style="bright_black"), width)
    if ctx.long_kind == "diff":
        body = Syntax(ctx.long_text, "diff", theme="ansi_dark", word_wrap=True, background_color="default")
    else:
        body = Text(ctx.long_text)
    head = Text(ctx.long_title, style="bold cyan")
    return to_ansi([head, Text(ctx.sym.h * min(width, 60), style="bright_black"), body], width)


def render_timeline(ctx: RenderCtx, width: int) -> str:
    s = ctx.sym
    if not ctx.timeline:
        return to_ansi(Text("Henüz olay yok.", style="bright_black"), width)
    rows = [Text("Çalıştırma zaman çizelgesi", style="bold cyan"),
            Text(s.h * min(width, 60), style="bright_black")]
    icon = {"agent": s.dot, "file": "+", "test": s.ok, "run": s.arrow, "chat": s.prompt}
    for off, kind, text, ok in ctx.timeline:
        r = Text(f"{off:7.1f}s  ", style="bright_black")
        sty = "green" if ok is True and kind == "test" else "red" if ok is False else ""
        r.append(f"{icon.get(kind, s.sep)} ", style=sty or "cyan")
        r.append(f"{kind:<9}", style="bright_black")
        r.append(fit(text, width - 23, s.ellipsis), style=sty)
        rows.append(r)
    rows.append(Text(""))
    rows.append(Text(f"{len(ctx.files)} dosya yazıldı {s.sep} {ctx.test_runs} test turu", style="bright_black"))
    return to_ansi(rows, width)


# --------------------------------------------------------------------------- canli panel (prompt_toolkit parcalari)
# Her satir: [(stil, metin), ...]; stiller prompt_toolkit ANSI renk adlari.
A, D, OK, ER, WA = "ansicyan", "ansibrightblack", "ansigreen", "ansired", "ansiyellow"


def _w(parts) -> int:
    return sum(cell_len(t) for _, t in parts)


_SHORT = {"architect": "Arch", "developer": "Dev", "reviewer": "Review", "optimizer": "Optim",
          "devops": "DevOps", "docs": "Docs"}


def _short_role(role: str, n: int) -> str:
    r = (role or "?").split()[0]
    if n < 8 or len(r) > n:
        r = _SHORT.get(r.lower(), r)
    return r[:n]


def step_bar(ui: UiState, sym: Symbols, width: int, now: float) -> list:
    """Adim cubugu: 'PM ✓ › Arch ✓ › Dev ⠋ › QA ○'."""
    spin = sym.spin[ui.spinner_i % len(sym.spin)]
    for nmax in (8, 6, 4, 3):
        parts: list = [(D, " ")]
        for i, a in enumerate(ui.agents):
            st = a.get("status")
            if st == "ok":
                mark, sty = sym.ok, OK
            elif st == "error":
                mark, sty = sym.err, ER
            elif st == "partial":
                mark, sty = sym.warn, WA
            elif st == "running":
                mark, sty = sym.dot, A
            else:
                mark, sty = sym.pending, D
            if i:
                parts.append((D, f" {sym.arrow} "))
            parts.append(("bold" if st == "running" else "", _short_role(a.get("role", ""), nmax)))
            parts.append((sty, " " + mark))
        if _w(parts) <= width - 2:
            return parts
    return parts[: max(1, width // 4)]


def budget_text(ui: UiState, sym: Symbols) -> str:
    b = ui.budget or {}
    bits = []
    if ui.max_turns:
        bits.append(f"tur {ui.turn}/{ui.max_turns}")
    if b.get("max_llm_calls"):
        bits.append(f"llm {b.get('llm_calls', 0)}/{b['max_llm_calls']}")
    if b.get("max_minutes"):
        bits.append(f"{float(b.get('minutes') or 0):.0f}/{b['max_minutes']} dk")
    return f" {sym.sep} ".join(bits)


def activity_line(ui: UiState, sym: Symbols, width: int, now: float) -> list:
    """Panelde STATİK aktivite satırı: yalnızca olay gelince değişir. Spinner, süre ve tok/s
    en alttaki durum çubuğunda (live_segment); böylece panel metni fareyle seçilebilir —
    terminaller seçili hücreler yeniden çizilince seçimi iptal ediyor."""
    if ui.current_agent:
        a = ui.current_agent
        name = a.get("role") or a.get("name") or "?"
        note = ui.note or "çalışıyor"
        return [(D, " "), (A, "▸ "), ("bold", f"{name} "), ("", fit(note, max(width - cell_len(name) - 6, 8), sym.ellipsis))]
    if ui.chat_busy:
        return [(D, " "), (A, "▸ "), ("", "koordinatör yazıyor" + sym.ellipsis)]
    if ui.run_active:
        return [(D, " "), (A, "▸ "), ("", "pipeline çalışıyor" + sym.ellipsis)]
    return [(D, " hazır")]


def live_segment(ui: UiState, sym: Symbols, now: Optional[float] = None) -> str:
    """Durum çubuğunun başındaki canlı kısım (spinner + süre + token hızı). Boştayken ''."""
    now = now if now is not None else time.monotonic()
    spin = sym.spin[ui.spinner_i % len(sym.spin)]
    if ui.current_agent:
        a = ui.current_agent
        name = a.get("role") or a.get("name") or "?"
        el = max(now - ui.agent_t0, 0.0)
        bits = [f"{spin} {name}", f"{el:.0f}s"]
        if ui.agent_tokens:
            bits.append(f"{fmt_tok(ui.agent_tokens)} tok")
            if ui.agent_tok0:
                bits.append(f"{ui.agent_tokens / max(now - ui.agent_tok0, 0.5):.0f} tok/s")
        return f" {sym.sep} ".join(bits)
    if ui.chat_busy:
        return f"{spin} koordinatör"
    if ui.run_active:
        return f"{spin} pipeline"
    return ""


SHORT_PERM = {"1": "bir kez", "4": "hep", "7": "red"}


def permission_lines(ui: UiState, sym: Symbols, width: int) -> list:
    if not ui.perms:
        return []
    p = ui.perms[0]
    extra = f" (+{len(ui.perms) - 1} bekliyor)" if len(ui.perms) > 1 else ""
    prefix = f" {sym.warn} izin: "
    suffix = []
    if p.get("agent"):
        suffix.append((D, f"  [{p['agent']}]"))
    if not p.get("internal", True):
        suffix.append((ER, "  proje dışı"))
    room = max(width - cell_len(prefix) - cell_len(extra) - _w(suffix) - 1, 8)
    res = fit(f"{p['action']} {p['resource']}".strip(), room, sym.ellipsis)
    l1 = [(WA, prefix), ("bold", res), (D, extra)] + suffix
    default = str(p.get("default") or ("1" if p.get("internal", True) else "7"))
    labels = {str(o.get("key")): o.get("label") or PERM_LABELS.get(str(o.get("key")), "")
              for o in (p.get("options") or [])}
    for k, v in PERM_LABELS.items():
        labels.setdefault(k, v)
    # Tüm seçenekler görünür; satıra sığmayan seçenek alt satıra kayar (yarıda kesilmez).
    items = []
    for k in ("1", "2", "3", "4", "5", "6", "7"):
        if k not in labels:
            continue
        sty = ER if k in ("6", "7") else ""
        mark = (A, "›") if k == default else (D, " ")
        items.append([mark, (sty or "bold", f"[{k}]"), (D if k != default else "", f" {labels[k]}")])
    items.append([(D, f"   enter={default}")])
    lines, cur = [], [(WA, "  ")]
    for it in items:
        sep = [("", "   ")] if len(cur) > 1 else []
        if len(cur) > 1 and _w(cur) + _w(sep) + _w(it) > width - 1:
            lines.append(cur)
            cur = [(WA, "  ")]
            sep = []
        cur += sep + it
    lines.append(cur)
    return [l1] + lines


def question_lines(ui: UiState, sym: Symbols, width: int) -> list:
    q = ui.question
    if not q:
        return []
    tail = f"  e = evet · h = hayır · enter = {'evet' if q.get('default') else 'hayır'}"
    room = max(width - 3 - cell_len(tail), 12)
    text = q["text"]
    if cell_len(text) <= room:
        return [[(A, " ? "), ("bold", text), (D, tail)]]
    # Uzun soru kesilmez: soru bir satırda, seçenekler alt satırda
    return [[(A, " ? "), ("bold", fit(text, width - 3, sym.ellipsis))], [(D, "  " + tail.strip())]]


def suggestion_lines(ui: UiState, sym: Symbols, width: int) -> list:
    rows = []
    for i, (cmd, desc) in enumerate(ui.suggestions[:7]):
        rows.append([(A if i == 0 else "", f"  {fit(cmd, 20, sym.ellipsis):<20}"),
                     (D, fit(desc, width - 24, sym.ellipsis))])
    if rows:
        rows.append([(D, "  tab ile tamamla")])
    return rows


def render_panel(ui: UiState, sym: Symbols, width: int, now: Optional[float] = None) -> list:
    """Canli panel satirlari (her biri parca listesi)."""
    now = now if now is not None else time.monotonic()
    width = max(width, 40)
    lines: list = []
    label = " canlı panel "
    b = ui.budget or {}
    bits = []
    if b.get("max_llm_calls"):
        bits.append(f"llm {b.get('llm_calls', 0)}/{b['max_llm_calls']}")
    if b.get("max_minutes"):
        bits.append(f"{float(b.get('minutes') or 0):.0f}/{b['max_minutes']} dk")
    tail = f" {f' {sym.sep} '.join(bits)} " if bits else ""
    if cell_len(label) + cell_len(tail) + 6 > width:
        tail = ""
    if tail:
        fill = width - cell_len(label) - cell_len(tail) - 2 - 2
        lines.append([(D, sym.h * 2 + label + sym.h * fill + tail + sym.h * 2)])
    else:
        side = max((width - cell_len(label)) // 2, 2)
        lines.append([(D, sym.h * side + label + sym.h * max(width - side - cell_len(label), 0))])
    if ui.agents:
        bar = step_bar(ui, sym, width, now)
        if ui.max_turns:
            r2 = f"tur {ui.turn}/{ui.max_turns}"
            if _w(bar) + cell_len(r2) + 3 <= width:
                bar = bar + [("", " " * (width - _w(bar) - cell_len(r2) - 1)), (D, r2)]
        lines.append(bar)
    lines.append(activity_line(ui, sym, width, now))
    lines += permission_lines(ui, sym, width)
    lines += question_lines(ui, sym, width)
    if ui.notice and now < ui.notice_until:
        lines.append([(WA, " " + fit(ui.notice, width - 2, sym.ellipsis))])
    lines += suggestion_lines(ui, sym, width)
    return lines


def ctx_bar(ui: UiState, sym: Symbols, cells: int = 7) -> str:
    pct = min(100, int(100 * ui.ctx_tokens / max(ui.ctx_limit, 1)))
    on = round(cells * pct / 100)
    return f"{sym.bar_on * on}{sym.bar_off * (cells - on)} {pct}%"


def status_bar(ui: UiState, sym: Symbols, width: int, home: Optional[str] = None,
               now: Optional[float] = None) -> list:
    sep = f" {sym.sep} "
    model = (ui.model or "model?").split("/", 1)[-1]  # "ollama/qwen3.5:9b" -> "qwen3.5:9b" (sağlayıcı ayrıca gösteriliyor)
    prov = ui.provider or "?"
    cwd = shorten_home(ui.project_dir, home) or "(klasör yok)"
    live = live_segment(ui, sym, now)
    head = [(A, " " + live)] if live else []
    width = width - (cell_len(live) + 1 if live else 0)
    tail = [] if ui.connected else [(ER, sep + "bağlantı yok")]
    if ui.clients.get("web", 0) > 0:
        tail.append((D, sep + "web bağlı"))
    for variant in range(4):
        if variant == 0:
            segs = [model, prov, "ctx " + ctx_bar(ui, sym), cwd]
        elif variant == 1:
            segs = [model, "ctx " + ctx_bar(ui, sym, 4), cwd]
        elif variant == 2:
            segs = [model, cwd]
        else:
            segs = [model]
        text = " " + sep.join(segs)
        if cell_len(text) + sum(cell_len(t) for _, t in tail) <= width:
            break
    if cell_len(text) > width - 1:
        # klasoru soldan kirp
        over = cell_len(text) - (width - 1)
        base = " " + sep.join(segs[:-1]) + (sep if len(segs) > 1 else "")
        room = max(width - 1 - cell_len(base), 5)
        last = segs[-1]
        last = (sym.ellipsis + last[-(room - 1):]) if cell_len(last) > room else last
        text = base + last
        text = fit(text, width - 1, sym.ellipsis)
    return head + [(D, (sep.rstrip() if live else "") + text)] + tail


def input_border(sym: Symbols, width: int, top: bool) -> str:
    l, r = (sym.rtl, sym.rtr) if top else (sym.rbl, sym.rbr)
    return l + sym.h * max(width - 2, 0) + r
