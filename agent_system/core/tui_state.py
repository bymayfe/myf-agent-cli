"""TUI durum modeli: motor olaylarindan canli panel durumunu guncelleyen saf mantik."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Optional


def est_tokens(text: str) -> int:
    """Kaba token tahmini (~4 karakter / token)."""
    return max(1, len(text) // 4) if text else 0


@dataclass
class UiState:
    session_id: str = ""
    project_dir: str = ""
    title: str = ""
    provider: str = ""
    model: str = ""
    ctx_limit: int = 32768
    ctx_tokens: int = 0
    connected: bool = True
    # pipeline
    agents: list = field(default_factory=list)  # {id, role, name, status}
    current_agent: Optional[dict] = None
    agent_t0: float = 0.0
    agent_tok0: float = 0.0
    agent_tokens: int = 0
    note: str = ""
    run_id: Optional[str] = None
    run_active: bool = False
    turn: int = 0
    max_turns: int = 0
    budget: dict = field(default_factory=dict)
    # etkilesim
    perms: list = field(default_factory=list)
    question: Optional[dict] = None
    chat_busy: bool = False
    chat_tail: str = ""
    notice: str = ""
    notice_until: float = 0.0
    suggestions: list = field(default_factory=list)
    spinner_i: int = 0
    clients: dict = field(default_factory=dict)  # {cli: n, web: n} (presence)
    run_active_hint: bool = False  # oturum acilirken calisiyorsa gecmis olaylar da gosterilir

    def set_notice(self, text: str, secs: float = 4.0, now: Optional[float] = None) -> None:
        self.notice = text
        self.notice_until = (now if now is not None else time.monotonic()) + secs


def _norm_options(opts) -> list:
    """[{key,label}] (eski: ["1",..]) -> [{key,label}]."""
    out = []
    for o in opts or []:
        if isinstance(o, dict) and o.get("key") is not None:
            out.append({"key": str(o["key"]), "label": str(o.get("label") or "")})
        elif isinstance(o, (str, int)):
            out.append({"key": str(o), "label": ""})
    return out


def _find_agent(ui: UiState, agent_id: Any) -> Optional[dict]:
    for a in ui.agents:
        if a.get("id") == agent_id:
            return a
    return None


def apply_event(ui: UiState, ev: dict, now: Optional[float] = None) -> None:
    """Olayi canli panel durumuna uygula (scrollback'ten bagimsiz)."""
    now = now if now is not None else time.monotonic()
    t = ev.get("type") or ev.get("event") or ""
    if t == "session":
        ui.session_id = ev.get("session") or ui.session_id
        ui.project_dir = ev.get("project_dir") or ui.project_dir
        ui.title = ev.get("title") or ui.title
        ui.provider = ev.get("provider") or ui.provider
        ui.model = ev.get("model") or ui.model
    elif t == "clients":
        ui.clients = {"cli": int(ev.get("cli") or 0), "web": int(ev.get("web") or 0)}
    elif t == "chat.user":
        ui.ctx_tokens += est_tokens(ev.get("text", ""))
        ui.chat_busy = True
        ui.chat_tail = ""
    elif t == "chat.token":
        if ev.get("role") != "thinking":
            ui.chat_busy = True
            ui.chat_tail = (ui.chat_tail + ev.get("text", ""))[-200:]
    elif t == "chat.done":
        ui.chat_busy = False
        ui.chat_tail = ""
        ui.ctx_tokens += est_tokens(ev.get("text", ""))
    elif t == "run.started":
        ui.run_active = True
        ui.run_id = ev.get("run") or ev.get("run_id") or ui.run_id
        ui.agents = [
            {"id": a.get("id"), "role": a.get("role") or a.get("name") or str(a.get("id")),
             "name": a.get("name", ""), "status": "pending"}
            for a in ev.get("agents", []) or []
        ]
        ui.current_agent = None
        ui.turn = 0
        ui.max_turns = 0
        ui.budget = {}
        ui.note = ""
    elif t == "agent.started":
        a = _find_agent(ui, ev.get("agent"))
        if a is None:
            a = {"id": ev.get("agent"), "role": ev.get("role") or ev.get("name") or "?",
                 "name": ev.get("name", ""), "status": "pending"}
            ui.agents.append(a)
        a["status"] = "running"
        ui.current_agent = a
        ui.agent_t0 = now
        ui.agent_tok0 = 0.0
        ui.agent_tokens = 0
        ui.note = "çalışıyor"
    elif t == "agent.token":
        n = est_tokens(ev.get("text", ""))
        if not ui.agent_tok0:
            ui.agent_tok0 = now
        ui.agent_tokens += n
        ui.ctx_tokens += n
        ui.note = "üretiyor"
    elif t == "agent.done":
        a = _find_agent(ui, ev.get("agent"))
        if a is not None:
            a["status"] = ev.get("status", "ok")
        if ui.current_agent is a:
            ui.current_agent = None
        ui.note = ""
    elif t == "file.written":
        ui.note = f"{ev.get('path', '')} yazıldı"
    elif t == "progress":
        ui.turn = ev.get("turn", ui.turn) or 0
        ui.max_turns = ev.get("max_turns", ui.max_turns) or 0
    elif t == "budget":
        ui.budget = {k: ev.get(k) for k in ("llm_calls", "max_llm_calls", "minutes", "max_minutes")}
    elif t == "permission.request":
        if not any(p.get("id") == ev.get("id") for p in ui.perms):
            ui.perms.append({
                "id": ev.get("id"), "action": ev.get("action", ""), "resource": ev.get("resource", ""),
                "agent": ev.get("agent", ""), "internal": bool(ev.get("internal", False)),
                "options": _norm_options(ev.get("options")),
                "default": str(ev.get("default") or ("1" if ev.get("internal", False) else "7")),
            })
    elif t == "permission.resolved":
        ui.perms = [p for p in ui.perms if p.get("id") != ev.get("id")]
    elif t == "run.finished":
        ui.run_active = False
        ui.current_agent = None
        ui.perms = []
        ui.note = ""
    elif t == "error":
        ui.chat_busy = False
