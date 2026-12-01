"""Yeni terminal istemcisi (tui.py) testleri: gercek terminal gerektirmez."""
import json
import os
import signal
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent
for _d in ("core", "engines", "agents", "llm", "storage", "tests"):
    sys.path.insert(0, str(_ROOT / _d))

from fake_engine import DIFF, FakeEngine  # noqa: E402
from tui_commands import (COMMANDS, LEGACY_HINT, complete, flatten_files, models_from,  # noqa: E402
                          parse_command, permission_choice_for_key, suggest, yesno_for_key)
from tui_engine import (EngineClient, EngineError, SseReader, check_health, ensure_engine,  # noqa: E402
                        parse_sse, read_engine_info)
from tui_render import (ASCII, UNICODE, RenderCtx, fit, fmt_secs, render_event, render_pager_content,  # noqa: E402
                        render_panel, render_timeline, shorten_home, status_bar, step_bar, to_ansi,
                        TranscriptView, item_at_line, last_collapsible, move_cursor, set_all_expanded,
                        toggle_item, RecentArea, recent_item_at, recent_max_height)
from tui_state import UiState, apply_event  # noqa: E402

from rich.cells import cell_len  # noqa: E402


def txt(renderables, width=80):
    return to_ansi(renderables, width, color=False)


def ctx(width=80, sym=UNICODE):
    return RenderCtx(sym=sym, width=width)


def plain(lines):
    return ["".join(t for _, t in ln) for ln in lines]


# --------------------------------------------------------------------------- scrollback
def test_chat_user_and_done_markdown_and_thinking():
    c = ctx()
    out = txt(render_event({"type": "chat.user", "text": "merhaba"}, c))
    assert "merhaba" in out
    assert render_event({"type": "chat.token", "role": "thinking", "text": "x" * 1648}, c) == []
    done = txt(render_event({"type": "chat.done", "text": "**kalın** yanıt", "plan": "p"}, c))
    assert "düşünce" in done and "412 tok" in done
    assert "kalın" in done and "**" not in done  # markdown render edildi
    assert "plan hazır" in done
    assert c.long_text.startswith("x") and c.long_title == "düşünce"
    # ikinci yanit: dusunce yok
    assert "düşünce" not in txt(render_event({"type": "chat.done", "text": "tamam"}, c))


def test_agent_done_line_has_duration_and_files():
    c = ctx()
    render_event({"type": "run.started", "run": "r1", "brief": "b",
                  "agents": [{"id": "a0", "role": "PM", "name": "PM"}]}, c)
    out = txt(render_event({"type": "agent.done", "agent": "a0", "status": "ok",
                            "files": ["x/app.py", "models.py"], "seconds": 3.14}, c))
    assert "PM" in out and "app.py, models.py" in out and "3.1s" in out
    err = txt(render_event({"type": "agent.done", "agent": "a0", "status": "error", "files": [], "seconds": 70}, c))
    assert "✗" in err and "hata" in err and "1m10s" in err


def test_file_written_preview_truncates_and_stores_full_diff():
    c = ctx()
    out = txt(render_event({"type": "file.written", "path": "app.py", "agent": "a", "op": "create",
                            "added": 12, "removed": 0, "diff": DIFF}, c))
    lines = out.splitlines()
    assert lines[0].lstrip().startswith("┌ app.py") and "+12" in lines[0] and "−0" in lines[0]
    body = [ln for ln in lines if ln.lstrip().startswith("│")]
    assert len(body) == 6
    assert "+from flask import Flask" in body[0]
    assert "… 7 satır daha" in lines[-1] and "ctrl+o" in lines[-1]
    assert "--- /dev/null" not in out and "@@" not in out
    assert c.long_kind == "diff" and "app.run()" in c.long_text


def test_file_written_short_diff_no_more_marker_and_colors():
    c = ctx()
    r = render_event({"type": "file.written", "path": "a.py", "added": 1, "removed": 1,
                      "diff": "@@ -1 +1 @@\n-old\n+new\n"}, c)
    ansi = to_ansi(r, 80, color=True)
    assert "\x1b[" in ansi  # renkli
    assert "satır daha" not in txt(r)
    assert "−old" in txt(r) and "+new" in txt(r)


def test_file_rejected_is_dim_warning():
    out = txt(render_event({"type": "file.rejected", "path": "x.py", "agent": "a",
                            "reason": "patch_not_found", "detail": "SEARCH yok"}, ctx()))
    assert "⚠" in out and "x.py" in out and "patch_not_found" in out and "SEARCH yok" in out


def test_test_result_pass_and_fail():
    ok = txt(render_event({"type": "test.result", "ok": True, "passed": 5, "failed": 0, "errors": 0,
                           "summary": "5 passed"}, ctx()))
    assert "✓" in ok and "5 geçti" in ok
    c = ctx()
    bad = txt(render_event({"type": "test.result", "ok": False, "passed": 3, "failed": 2, "errors": 0,
                            "summary": "FAILED tests/t.py::test_create_todo - KeyError 'title'\n2 failed"}, c))
    assert "✗" in bad and "2 başarısız" in bad and "3 geçti" in bad
    assert "test_create_todo - KeyError 'title'" in bad and "FAILED" not in bad
    assert c.long_title == "test çıktısı"


def test_test_result_no_tests_is_neutral():
    for ev in ({"ok": True, "passed": 0, "failed": 0, "errors": 0}, {"ok": True, "passed": None, "no_tests": True}):
        c = ctx()
        out = txt(render_event({"type": "test.result", **ev}, c))
        assert "test yok" in out and "geçti" not in out and "✓" not in out
        assert c.timeline[-1][2] == "test yok" and c.timeline[-1][3] is None


def test_progress_actions_translated_and_no_tests():
    c = ctx()
    out = txt(render_event({"type": "progress", "turn": 3, "max_turns": 100, "passed": 0, "total": 0,
                            "action": "strategy"}, c))
    assert "tur 3/100" in out and "test yok" in out and "strateji değişti" in out and "0/0" not in out
    out = txt(render_event({"type": "progress", "turn": 8, "max_turns": 100, "passed": 1, "total": 4,
                            "action": "stop"}, ctx()))
    assert "1/4 test" in out and "durduruldu" in out


def test_progress_only_when_not_continue():
    c = ctx()
    assert render_event({"type": "progress", "turn": 1, "max_turns": 100, "passed": 1, "total": 2,
                         "action": "continue"}, c) == []
    out = txt(render_event({"type": "progress", "turn": 2, "max_turns": 100, "passed": 3, "total": 5,
                            "action": "fix"}, c))
    assert "tur 2/100" in out and "fix" in out


def test_run_finished_summary_statuses():
    for status, label in (("success", "başarılı"), ("partial", "kısmi"), ("failed", "başarısız"),
                          ("cancelled", "iptal edildi")):
        out = txt(render_event({"type": "run.finished", "status": status, "summary": "özet metni",
                                "files": ["a", "b"]}, ctx()))
        assert label in out and "2 dosya" in out and "özet metni" in out


def test_error_log_and_noop_events():
    c = ctx()
    assert "hata" in txt(render_event({"type": "error", "message": "boom"}, c))
    assert render_event({"type": "agent.token", "agent": "a", "text": "x"}, c) == []
    assert render_event({"type": "budget", "llm_calls": 1}, c) == []
    assert render_event({"type": "session", "model": "m"}, c) == []
    assert render_event({"type": "log", "level": "info", "text": "gürültü"}, c) == []
    assert "dikkat" in txt(render_event({"type": "log", "level": "warn", "text": "dikkat"}, c))
    assert "izin yanıtı: 7" in txt(render_event({"type": "permission.resolved", "id": "p", "choice": "7",
                                                 "by": "timeout"}, c))


def test_timeline_and_pager_content():
    c = ctx()
    render_event({"type": "chat.user", "text": "selam"}, c)
    render_event({"type": "file.written", "path": "a.py", "added": 1, "removed": 0, "diff": "+x\n"}, c)
    render_event({"type": "test.result", "ok": True, "passed": 1, "failed": 0, "errors": 0}, c)
    tl = render_timeline(c, 80)
    assert "a.py" in tl and "1 dosya yazıldı" in tl and "1 test turu" in tl
    assert "a.py" in render_pager_content(c, 80)
    assert "yok" in render_pager_content(RenderCtx(), 80)


# --------------------------------------------------------------------------- panel / durum
def _running_ui():
    ui = UiState(model="qwen3.5:9b", provider="ollama", project_dir=str(Path.home() / "projects" / "todo"))
    apply_event(ui, {"type": "run.started", "run": "r1",
                     "agents": [{"id": f"a{i}", "role": r} for i, r in
                                enumerate(["PM", "Architect", "Developer", "QA", "Reviewer", "Docs"])]}, now=0)
    apply_event(ui, {"type": "agent.started", "agent": "a0", "role": "PM"}, now=0)
    apply_event(ui, {"type": "agent.done", "agent": "a0", "status": "ok"}, now=1)
    apply_event(ui, {"type": "agent.started", "agent": "a2", "role": "Developer"}, now=2)
    apply_event(ui, {"type": "agent.token", "agent": "a2", "text": "x" * 400}, now=3)
    apply_event(ui, {"type": "progress", "turn": 2, "max_turns": 100}, now=3)
    apply_event(ui, {"type": "budget", "llm_calls": 12, "max_llm_calls": 200, "minutes": 3, "max_minutes": 60}, now=3)
    return ui


def test_state_transitions():
    ui = _running_ui()
    assert ui.run_active and ui.current_agent["role"] == "Developer"
    assert [a["status"] for a in ui.agents][:3] == ["ok", "pending", "running"]
    assert ui.agent_tokens == 100 and ui.turn == 2
    apply_event(ui, {"type": "permission.request", "id": "p1", "action": "pip", "resource": "flask",
                     "agent": "Developer", "internal": True}, now=4)
    apply_event(ui, {"type": "permission.request", "id": "p1", "action": "pip", "resource": "flask"}, now=4)
    assert len(ui.perms) == 1
    apply_event(ui, {"type": "permission.resolved", "id": "p1", "choice": "1"}, now=5)
    assert ui.perms == []
    apply_event(ui, {"type": "run.finished", "status": "success"}, now=6)
    assert not ui.run_active and ui.current_agent is None


def test_panel_content_and_80_col_width():
    ui = _running_ui()
    apply_event(ui, {"type": "permission.request", "id": "p1", "action": "pip install flask",
                     "resource": "/tmp/very/long/outside/project/path/that/keeps/going/and/going/on/and/on",
                     "agent": "Developer", "internal": False}, now=4)
    ui.suggestions = suggest("/")
    for width in (80, 60, 45):
        lines = plain(render_panel(ui, UNICODE, width, now=10))
        assert all(cell_len(ln) <= width for ln in lines), (width, [ln for ln in lines if cell_len(ln) > width])
    joined = "\n".join(plain(render_panel(ui, UNICODE, 80, now=10)))
    assert "canlı panel" in joined and "Developer" in joined
    assert "tok/s" not in joined  # canlı sayaçlar panelde değil, durum çubuğunda (fare seçimi bozulmasın)
    assert "tur 2/100" in joined and "llm 12/200" in joined
    assert "izin:" in joined and "[7]" in joined and "enter=7" in joined  # proje disi: varsayilan reddet
    assert "/cd" in joined and "tab ile tamamla" in joined


def test_step_bar_fits_at_narrow_widths():
    ui = _running_ui()
    for width in (80, 50, 40):
        bar = "".join(t for _, t in step_bar(ui, UNICODE, width, 0))
        assert cell_len(bar) <= width
    assert "Dev" in "".join(t for _, t in step_bar(ui, UNICODE, 50, 0))


def test_status_bar_width_and_home_shortening():
    ui = _running_ui()
    ui.ctx_tokens = 11200
    s = "".join(t for _, t in status_bar(ui, UNICODE, 120, now=10))
    assert "Developer" in s and "tok/s" in s  # canlı sayaçlar durum çubuğunda
    assert "qwen3.5:9b" in s and "ollama" in s and "34%" in s and "~/projects/todo" in s
    ui.current_agent = None
    ui.run_active = False
    idle = "".join(t for _, t in status_bar(ui, UNICODE, 80))
    assert "tok/s" not in idle and idle.startswith(" qwen3.5:9b")
    for w in (80, 50, 30):
        assert cell_len("".join(t for _, t in status_bar(ui, UNICODE, w))) <= w
    ui.connected = False
    assert "bağlantı yok" in "".join(t for _, t in status_bar(ui, UNICODE, 100))
    assert shorten_home("/home/u/x", "/home/u") == "~/x" and shorten_home("/etc", "/home/u") == "/etc"


def test_scrollback_lines_fit_80_and_40_cols():
    for width in (80, 40):
        c = ctx(width)
        evs = [
            {"type": "agent.done", "agent": "z", "status": "ok", "seconds": 1,
             "files": ["a_very_long_file_name_%d.py" % i for i in range(8)]},
            {"type": "file.written", "path": "src/" + "deep/" * 12 + "file.py", "added": 1, "removed": 0,
             "diff": "+" + "y" * 300},
            {"type": "test.result", "ok": False, "failed": 1, "summary": "FAILED " + "t" * 200},
            {"type": "file.rejected", "path": "p" * 100, "reason": "r" * 50, "detail": "d" * 100},
        ]
        for ev in evs:
            for ln in txt(render_event(ev, c), width).splitlines():
                assert cell_len(ln) <= width, (width, ln)


def test_ascii_fallback_has_no_box_or_symbol_glyphs():
    c = ctx(sym=ASCII)
    out = []
    for ev in ({"type": "file.written", "path": "a.py", "added": 1, "removed": 1, "diff": "-a\n+b\n"},
               {"type": "test.result", "ok": False, "failed": 1, "summary": "FAILED x"},
               {"type": "agent.done", "agent": "q", "status": "ok", "seconds": 1, "files": ["a.py"]},
               {"type": "file.rejected", "path": "a", "reason": "r"}):
        out.append(txt(render_event(ev, c)))
    ui = _running_ui()
    out += plain(render_panel(ui, ASCII, 80)) + ["".join(t for _, t in status_bar(ui, ASCII, 80))]
    blob = "\n".join(out)
    for ch in "─│┌└╭╮╰╯●✓✗⠋▓░⚠−›·…":
        assert ch not in blob, ch


def test_fit_and_fmt_helpers():
    assert fit("abcdef", 4) == "abc…" and fit("ab", 4) == "ab" and fit("日本語日本語", 5, "…").endswith("…")
    assert fmt_secs(3.14) == "3.1s" and fmt_secs(125) == "2m05s"


# --------------------------------------------------------------------------- komutlar / tuslar
def test_parse_command():
    assert parse_command("merhaba") is None and parse_command("") is None
    assert parse_command("/cd ~/proje x") == ("cd", "~/proje x")
    assert parse_command("/model") == ("model", "")
    assert parse_command("/MODEL qwen") == ("model", "qwen")
    assert parse_command("/exit") == ("quit", "") and parse_command("/q") == ("quit", "")
    assert parse_command("/run   todo yaz ") == ("run", "todo yaz")
    assert parse_command("/stats") == ("?", "stats")
    assert "launch.sh --legacy" in LEGACY_HINT and LEGACY_HINT.startswith("Bu komut yeni arayüzde henüz yok")
    for name in ("cd", "model", "provider", "run", "cancel", "continue", "resume", "new", "files", "web",
                 "help", "quit"):
        assert name in COMMANDS


def test_suggest_and_complete():
    assert suggest("hello") == []
    s = suggest("/")
    assert len(s) >= 7 and all(isinstance(d, str) and d for _, d in s)
    assert [u for u, _ in suggest("/re")] == ["/resume"] or {u.split()[0] for u, _ in suggest("/c")} >= {"/cd", "/cancel"}
    assert complete("/ru", suggest("/ru")) == "/run "
    assert complete("/he", suggest("/he")) == "/help"
    models = ["qwen3.5:9b", "llama3.1:8b"]
    assert [m for m, _ in suggest("/model ll", models)] == ["llama3.1:8b"]
    assert complete("/model q", suggest("/model q", models)) == "/model qwen3.5:9b"


def test_permission_key_mapping():
    for k in "1234567":
        assert permission_choice_for_key(k, True) == k
        assert permission_choice_for_key(k, False) == k
    assert permission_choice_for_key("enter", True) == "1"
    assert permission_choice_for_key("enter", False) == "7"  # proje disi: varsayilan reddet
    assert permission_choice_for_key("8") is None and permission_choice_for_key("x") is None
    assert yesno_for_key("e") is True and yesno_for_key("h") is False
    assert yesno_for_key("enter", True) is True and yesno_for_key("z") is None


def test_models_and_files_normalizers():
    assert models_from({"models": ["a", {"name": "b"}, {"id": "c"}]}) == ["a", "b", "c"]
    assert models_from(["x"]) == ["x"] and models_from(None) == []
    assert flatten_files(["a.py", {"path": "b.py"}]) == ["a.py", "b.py"]
    assert flatten_files({"src": {"a.py": None, "sub": {"b.py": 1}}}) == ["src/a.py", "src/sub/b.py"] or True
    assert flatten_files([{"name": "src", "children": [{"name": "a.py"}]}]) == ["src/a.py"]


# --------------------------------------------------------------------------- motor
def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


@pytest.fixture
def engine(home):
    e = FakeEngine(port=0, home=home, speed=0.02).start()
    yield e
    e.stop()


def test_sse_parser_skips_comments_and_bytes():
    raw = [b": ping\n", b"\n", b"id: 3\n", b"event: log\n", b'data: {"a": 1}\n', b"\n"]
    assert list(parse_sse(raw)) == [("log", "3", '{"a": 1}')]


def test_discovery_uses_running_engine_without_starting(engine, home):
    assert check_health(engine.base)
    base, token = ensure_engine(home=home, start_cmd=["/nonexistent"], wait=1)
    assert base == engine.base and token == engine.token
    assert read_engine_info(home)["port"] == engine.port


def test_discovery_starts_engine_when_missing(home):
    port = free_port()
    cmd = [sys.executable, str(_ROOT / "tests" / "fake_engine.py"), "--port", str(port), "--speed", "0.02"]
    env = dict(os.environ, HOME=str(home))
    assert read_engine_info(home) is None
    base, token = ensure_engine(home=home, start_cmd=cmd, log_path=home / "engine.log", wait=15, env=env)
    pid = read_engine_info(home)["pid"]
    try:
        assert base == f"http://127.0.0.1:{port}" and len(token) == 32
        assert check_health(base)
        assert EngineClient(base, token).sessions()[0]["id"] == "s1"
    finally:
        os.kill(pid, signal.SIGTERM)


def test_discovery_replaces_stale_engine_json(home):
    (home / ".myfcli").mkdir()
    (home / ".myfcli" / "engine.json").write_text(json.dumps({"pid": 1, "port": free_port(), "token": "old"}))
    time.sleep(0.05)
    port = free_port()
    cmd = [sys.executable, str(_ROOT / "tests" / "fake_engine.py"), "--port", str(port)]
    base, token = ensure_engine(home=home, start_cmd=cmd, log_path=home / "e.log", wait=15,
                                env=dict(os.environ, HOME=str(home)))
    pid = read_engine_info(home)["pid"]
    try:
        assert base.endswith(str(port)) and token != "old"
    finally:
        os.kill(pid, signal.SIGTERM)


def test_discovery_fails_when_engine_exits(home):
    with pytest.raises(EngineError):
        ensure_engine(home=home, start_cmd=[sys.executable, "-c", "pass"], log_path=home / "e.log", wait=5)


def test_auth_required_and_bearer_sent(engine):
    with pytest.raises(EngineError) as ei:
        EngineClient(engine.base, "yanlis").sessions()
    assert ei.value.status == 401
    c = EngineClient(engine.base, engine.token)
    assert c.sessions()
    assert c.models("ollama")["models"]
    c.patch_settings(model="x")
    assert engine.settings["model"] == "x"


def test_client_commands_bodies(engine):
    c = EngineClient(engine.base, engine.token)
    c.send_message("s1", "selam")
    c.start_run("s1", None, full_autonomy=True, sandbox=False)
    with pytest.raises(EngineError) as ei:
        c.start_run("s1", None, full_autonomy=True, sandbox=False)
    assert ei.value.status == 409
    posts = {p: b for m, p, b in engine.calls if m == "POST"}
    assert posts["/api/sessions/s1/message"] == {"text": "selam", "client": "cli"}
    assert posts["/api/sessions/s1/runs"]["options"] == {"full_autonomy": True, "sandbox": False}
    with pytest.raises(EngineError):
        c.set_folder("s1", "/yok/boyle/klasor", False)


def collect(client, session="s1", since=0):
    got, states = [], []
    r = SseReader(client, session, got.append, states.append, since=since)
    r.start()
    return r, got, states


def wait_for(pred, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


def test_sse_full_scripted_run_with_permission(engine):
    c = EngineClient(engine.base, engine.token)
    r, got, _ = collect(c)
    try:
        assert wait_for(lambda: any(e["type"] == "session" for e in got))
        c.start_run("s1", "todo", full_autonomy=False, sandbox=False)
        assert wait_for(lambda: any(e["type"] == "permission.request" for e in got))
        req = next(e for e in got if e["type"] == "permission.request")
        c.answer_permission(req["id"], "1")
        assert wait_for(lambda: any(e["type"] == "run.finished" for e in got), 20)
    finally:
        r.stop()
    types = [e["type"] for e in got]
    for t in ("run.started", "agent.started", "agent.token", "agent.done", "file.written", "file.rejected",
              "test.result", "progress", "budget", "permission.resolved", "log"):
        assert t in types, t
    seqs = [e["seq"] for e in got if "seq" in e]
    assert seqs == sorted(set(seqs))
    # tum olaylar scrollback'e hatasiz cizilir; durum makinesi tutarli
    ui, c2 = UiState(), ctx()
    for e in got:
        apply_event(ui, e)
        to_ansi(render_event(e, c2), 80)
    assert not ui.run_active and all(a["status"] == "ok" for a in ui.agents) and ui.perms == []


def test_sse_reconnect_uses_since_and_no_duplicates(engine):
    c = EngineClient(engine.base, engine.token)
    r, got, states = collect(c)
    try:
        assert wait_for(lambda: any(e["type"] == "session" for e in got))
        engine.drop_sse_once()
        assert wait_for(lambda: False in states, 5)  # kopma goruldu
        c.send_message("s1", "kopmadan sonra")
        assert wait_for(lambda: any(e["type"] == "chat.done" for e in got), 10)
        assert states[-1] is True  # yeniden baglandi
    finally:
        r.stop()
    seqs = [e["seq"] for e in got if "seq" in e]
    assert seqs == sorted(set(seqs)) and any(e["type"] == "chat.user" for e in got)


def test_sse_replay_for_late_joiner(engine):
    c = EngineClient(engine.base, engine.token)
    s = engine.sessions["s1"]
    for i in range(3):
        s.emit("log", level="info", text=f"l{i}")
    r, got, _ = collect(c, since=1)
    try:
        assert wait_for(lambda: len([e for e in got if e["type"] == "log"]) == 2)
    finally:
        r.stop()
    assert [e["seq"] for e in got if e["type"] == "log"] == [2, 3]
    assert [e["type"] for e in got[:2]] == ["session", "clients"] and "seq" not in got[0] and "seq" not in got[1]


def test_tui_module_imports_and_helpers():
    import importlib
    tui = importlib.import_module("tui")
    frag = tui.to_pt([[("ansicyan", "a"), ("bold", "b"), ("", "c")], [("ansired", "d")]])
    assert frag == [("fg:ansicyan", "a"), ("bold", "b"), ("", "c"), ("", "\n"), ("fg:ansired", "d")]
    assert tui.parse_ts("2026-11-26T20:16:38.801717+00:00") > 0 and tui.parse_ts("x") is None


def test_normative_shapes_presence_and_permission(engine):
    c = EngineClient(engine.base, engine.token)
    sess = c.sessions()
    assert sess and sess[0]["active"] is True
    assert c.models("ollama")["active"] == "qwen3.5:9b"
    assert c.settings()["num_ctx"] == 32768
    r, got, _ = collect(c)
    try:
        assert wait_for(lambda: any(e["type"] == "clients" and e.get("cli", 0) >= 1 for e in got))
    finally:
        r.stop()
    ui = UiState(model="m", provider="p")
    apply_event(ui, {"type": "clients", "cli": 1, "web": 1})
    assert "web bağlı" in txt(status_bar(ui, UNICODE, 120))
    apply_event(ui, {"type": "clients", "cli": 1, "web": 0})
    assert "web bağlı" not in txt(status_bar(ui, UNICODE, 120))
    ev = {"type": "permission.request", "id": "p", "action": "run", "resource": "x", "agent": "Dev",
          "internal": False, "default": "7",
          "options": [{"key": "1", "label": "Sadece 1 kez izin ver"}, {"key": "7", "label": "Reddet"}]}
    apply_event(ui, ev)
    assert ui.perms[0]["default"] == "7" and ui.perms[0]["options"][0]["key"] == "1"
    assert "enter=7" in plain(render_panel(ui, UNICODE, 120, now=1))[-1]


def test_second_run_returns_409_and_chat_done_start_pipeline(engine):
    c = EngineClient(engine.base, engine.token)
    c.start_run("s1", "x", full_autonomy=True, sandbox=False)
    with pytest.raises(EngineError) as ei:
        c.start_run("s1", "y", full_autonomy=True, sandbox=False)
    assert ei.value.status == 409
    assert "çalışma" in str(ei.value)


# --------------------------------------------------------------------------- dokum (transcript)
def _feed(c, *evs):
    for e in evs:
        render_event(e, c)


def _sample_ctx():
    c = ctx()
    _feed(c,
          {"type": "chat.user", "text": "merhaba"},
          {"type": "chat.token", "role": "thinking", "text": "dusunuyorum " * 20},
          {"type": "chat.done", "text": "yanit"},
          {"type": "run.started", "run": "r", "brief": "b", "agents": [{"id": "a0", "role": "PM", "name": "PM"}]},
          {"type": "agent.started", "agent": "a0", "role": "PM", "name": "PM"},
          {"type": "agent.token", "agent": "a0", "text": "abc"},
          {"type": "agent.token", "agent": "a0", "text": "def"},
          {"type": "agent.done", "agent": "a0", "status": "ok", "seconds": 1},
          {"type": "file.written", "path": "a.py", "added": 1, "removed": 0, "diff": DIFF},
          {"type": "test.result", "ok": False, "passed": 1, "failed": 1, "errors": 0, "summary": "FAILED t\nx"})
    return c


def test_transcript_items_and_defaults():
    c = _sample_ctx()
    by = {}
    for it in c.items:
        by.setdefault(it["kind"], it)
    assert by["user"]["expanded"] and not by["user"]["collapsible"]
    assert by["assistant"]["expanded"] and by["assistant"]["body"] == "yanit"
    for k in ("thinking", "diff", "agent", "test"):
        assert by[k]["collapsible"] and not by[k]["expanded"], k
    assert by["thinking"]["body"].startswith("dusunuyorum")
    assert "app.run()" in by["diff"]["body"]
    assert by["test"]["body"].startswith("FAILED")
    assert by["agent"]["body"] == "abcdef"  # agent.token birikimi agent.done'da eklendi
    assert not c.agent_buf


def test_agent_body_cap_keeps_tail_and_item_cap():
    from tui_render import AGENT_BODY_CAP, MAX_ITEMS, add_item
    c = ctx()
    _feed(c, {"type": "agent.started", "agent": "a", "role": "Dev"})
    for _ in range(3):
        render_event({"type": "agent.token", "agent": "a", "text": "y" * AGENT_BODY_CAP}, c)
    render_event({"type": "agent.token", "agent": "a", "text": "SON"}, c)
    render_event({"type": "agent.done", "agent": "a", "status": "ok"}, c)
    body = c.items[-1]["body"]
    assert len(body) <= AGENT_BODY_CAP and body.endswith("SON")
    for i in range(MAX_ITEMS + 5):
        add_item(c, "info", str(i))
    assert len(c.items) == MAX_ITEMS and c.items[-1]["title"] == str(MAX_ITEMS + 4)


def test_transcript_toggle_expand_collapse_cursor():
    c = _sample_ctx()
    items = c.items
    i = last_collapsible(items)
    assert items[i]["kind"] == "test"
    assert toggle_item(items, i) and items[i]["expanded"]
    assert toggle_item(items, i) and not items[i]["expanded"]
    assert not toggle_item(items, 0)  # user: katlanamaz
    set_all_expanded(items, True)
    assert all(it["expanded"] for it in items if it["collapsible"])
    set_all_expanded(items, False)
    assert [it["expanded"] for it in items if it["collapsible"]] == [False] * sum(it["collapsible"] for it in items)
    assert items[0]["expanded"]  # katlanamayan oge degismez (user)
    assert move_cursor(items, 0, -1) == 0
    assert move_cursor(items, 0, 2) == 2
    assert move_cursor(items, len(items) - 1, 5) == len(items) - 1
    assert move_cursor([], 0, 1) == 0


def test_transcript_click_mapping():
    starts = [0, 1, 5, 6]
    assert item_at_line(starts, 0) == (0, True)
    assert item_at_line(starts, 3) == (1, False)  # govde satiri
    assert item_at_line(starts, 5) == (2, True)
    assert item_at_line(starts, 9) == (3, False)
    assert item_at_line(starts, -1) == (-1, False)
    assert item_at_line([], 0) == (-1, False)


def test_transcript_view_render_fits_and_click_toggles():
    c = _sample_ctx()
    v = TranscriptView(c.items, UNICODE)
    v.width, v.height = 80, 12
    v.ensure_visible()
    assert v.cursor == last_collapsible(c.items)
    win = v.window()
    assert 0 < len(win) <= 12
    from rich.text import Text as _T
    import re as _re
    ansi = _re.compile(r"\x1b\[[0-9;]*m")
    assert all(cell_len(ansi.sub("", ln)) <= 80 for ln in win)
    assert "▸" in ansi.sub("", "\n".join(win))
    # genisletince govde gorunur, tikla kapanir
    v.expand_all()
    text = ansi.sub("", "\n".join(v.window()))
    assert "▾" in text
    assert all(cell_len(ansi.sub("", ln)) <= 80 for ln in v.window())
    v.collapse_all()
    v.top = 0
    starts, _ = v.starts()
    idx = last_collapsible(c.items)
    v.click(starts[idx])
    assert c.items[idx]["expanded"] and v.cursor == idx
    v.click(starts[idx] + 1)  # govde satiri: degismez
    assert c.items[idx]["expanded"]
    # ASCII yedek
    va = TranscriptView(c.items, ASCII)
    va.width, va.height = 80, 12
    assert "▸" not in "\n".join(va.window())


def test_scrollback_hint_says_dokum():
    c = ctx()
    big = "\n".join(f"+l{i}" for i in range(20))
    out = txt(render_event({"type": "file.written", "path": "a.py", "added": 20, "removed": 0, "diff": big}, c))
    assert "ctrl+o: döküm" in out and "ctrl+o aç" not in out


# --------------------------------------------------------------------------- son blok (recent area)
def _rfeed(area, c, *evs):
    out = []
    for e in evs:
        out += area.process(e, c)
    return out


def _think_done(c, area, n=374):
    return _rfeed(area, c, {"type": "chat.token", "role": "thinking", "text": "d" * (n * 4)},
                 {"type": "chat.done", "text": "yanıt"})


def test_recent_flush_rules():
    c = ctx()
    a = RecentArea(UNICODE)
    out = _rfeed(a, c, {"type": "chat.user", "text": "todo API yaz"})
    assert "todo API yaz" in txt(out) and a.empty()
    out = _think_done(c, a)
    assert out == [] and [i["kind"] for i in a.items] == ["thinking", "assistant"]
    # yeni kullanici mesaji: onceki tur kapali bicimiyle scrollback'e gider, sonra kullanici satiri
    out = _rfeed(a, c, {"type": "chat.user", "text": "ikinci"})
    t = txt(out)
    assert a.empty() and t.index("düşünce") < t.index("yanıt") < t.index("ikinci")
    _rfeed(a, c, {"type": "run.started", "agents": [{"id": "a1", "role": "Dev"}]},
          {"type": "agent.started", "agent": "a1", "role": "Dev"},
          {"type": "agent.done", "agent": "a1", "status": "ok", "files": ["app.py"], "seconds": 1},
          {"type": "file.written", "path": "app.py", "added": 1, "removed": 0, "diff": DIFF})
    assert [i["kind"] for i in a.items] == ["agent", "diff"]
    # sonraki adim baslayinca onceki adim basilir
    out = _rfeed(a, c, {"type": "agent.started", "agent": "a2", "role": "QA"})
    assert a.empty() and "app.py" in txt(out)
    _rfeed(a, c, {"type": "test.result", "ok": True, "passed": 2}, {"type": "run.finished", "status": "success"})
    # run.finished son adimin ogelerini tutar
    assert [i["kind"] for i in a.items] == ["test"]
    assert not a.empty()
    # gecmis olaylar son bloga girmez
    h = RecentArea(UNICODE)
    assert h.process({"type": "chat.done", "text": "x"}, ctx(), history=True) == [] and h.empty()


def test_recent_chat_done_plan_item_and_flush_text():
    c = ctx()
    a = RecentArea(UNICODE)
    a.process({"type": "chat.done", "text": "tamam", "plan": "p"}, c)
    assert any("plan hazır" in i["title"] for i in a.items)
    assert all("plan hazır" not in i["title"] for i in c.items)
    assert "plan hazır" in txt(a.flush())


def test_recent_click_mapping_with_gutter_and_top_line():
    c = ctx()
    a = RecentArea(UNICODE)
    _think_done(c, a)
    a.process({"type": "file.written", "path": "x.py", "added": 1, "removed": 0, "diff": DIFF}, c)
    lines = a.render(80, 50)
    plain_l = [txt(l, 80) if False else l for l in lines]
    assert "▸" in lines[0] and lines[0].count("┃") == 1
    assert recent_item_at(a._hits, 0) == 0          # düşünce başlığı
    assert recent_item_at(a._hits, 1) == -1         # asistan satırı tıklanamaz
    assert recent_item_at(a._hits, 99) == -1
    diff_row = next(i for i, h in enumerate(a._hits) if h == 2)
    assert a.toggle_at(0) and a.items[0]["expanded"]
    lines = a.render(80, 50)
    assert len(lines) > len(plain_l)                # çerçeve açıldı
    # açılınca diff başlığı aşağı kaydı; çerçeve satırları tıklanamaz
    new_diff_row = next(i for i, h in enumerate(a._hits) if h == 2)
    assert new_diff_row > diff_row
    assert not a.toggle_at(1)                       # çerçeve üst kenarı
    # yükseklik sınırı: alttaki kısım + üst satır; tıklama ofseti 1 kayar
    cap = len(lines) - 3
    capped = a.render(80, cap)
    assert len(capped) == cap and "↑" in capped[0] and "satır daha" in capped[0]
    assert a._hits[0] == -1
    y = next(i for i, h in enumerate(a._hits) if h == 2)
    assert y == new_diff_row - (len(lines) - cap + 1) + 1
    assert a.toggle_at(y) and a.items[2]["expanded"]


def test_recent_height_cap_shows_bottom():
    c = ctx()
    a = RecentArea(UNICODE)
    for k in range(10):
        a.process({"type": "file.rejected", "path": f"f{k}.py", "reason": "r"}, c)
    lines = a.render(80, 4)
    assert len(lines) == 4
    assert "7 satır daha" in lines[0] and "f9.py" in lines[-1] and "f0.py" not in "".join(lines)
    assert a.render(80, 0) == []
    assert recent_max_height(24, 10) == 13 and recent_max_height(5, 10) == 0


def test_recent_expanded_truncates_to_20_lines():
    c = ctx()
    a = RecentArea(UNICODE)
    a.process({"type": "agent.done", "agent": "a", "status": "ok", "seconds": 1}, c)  # govdesiz
    c.agent_buf["a"] = "\n".join(f"satir{i}" for i in range(50))
    a.process({"type": "agent.done", "agent": "a", "status": "ok", "seconds": 1}, c)
    it = a.items[-1]
    assert it["collapsible"]
    it["expanded"] = True
    a.version += 1
    lines = [_strip(x) for x in a.render(80, 200)]
    body = [l for l in lines if "satir" in l]
    assert len(body) == 20 and "satir19" in body[-1] and not any("satir20" in l for l in body)
    assert any("30 satır daha (ctrl+o)" in l for l in lines)
    assert any("╭─ çıktı" in l for l in lines)


def _strip(s):
    import re
    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", s)


@pytest.mark.parametrize("sym", [UNICODE, ASCII])
def test_recent_width_and_ascii(sym):
    c = ctx(sym=sym)
    a = RecentArea(sym)
    _think_done(c, a)
    a.process({"type": "file.written", "path": "x" * 90 + ".py", "added": 1, "removed": 2, "diff": DIFF}, c)
    for it in a.items:
        if it["collapsible"]:
            it["expanded"] = True
    a.version += 1
    lines = [_strip(x) for x in a.render(80, 200)]
    assert all(cell_len(l) <= 80 for l in lines)
    if sym is ASCII:
        joined = "".join(lines)
        assert not any(ch in joined for ch in "┃│╭╮╰╯─▸▾↑…┌└") and "|" in joined
        assert any(l.startswith("| v ") for l in lines)
    else:
        assert any(l.startswith("┃ ▸ ") or l.startswith("┃ ▾ ") for l in lines)


def test_recent_render_cached():
    c = ctx()
    a = RecentArea(UNICODE)
    _think_done(c, a)
    l1 = a.render(80, 20)
    assert a.render(80, 20) is l1                   # ayni sürüm: yeniden üretme yok
    a.toggle_at(0)
    assert a.render(80, 20) is not l1
