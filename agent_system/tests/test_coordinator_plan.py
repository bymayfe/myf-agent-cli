"""Coordinator: onay eslesmesi, <<PLAN>> isaretleri, brief plan secimi, prompt boyutlari."""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
for _d in ("core", "engines", "agents", "llm", "storage"):
    sys.path.insert(0, str(_ROOT / _d))

import coordinator_agent as ca
from coordinator_agent import CoordinatorAgent


def _agent(monkeypatch, reply="", history=None):
    a = CoordinatorAgent.__new__(CoordinatorAgent)
    a.history = list(history or [])
    a._system_prompt = ""
    a._rebuild_system_prompt = lambda: None
    a._call_llm = lambda on_token=None: reply
    monkeypatch.setattr(ca.session_manager, "current_session", type("S", (), {"save": lambda self, h: None})(), raising=False)
    return a


PLAN_MSG = {"role": "assistant", "content": "Plan:\n<<PLAN>>\n- Flask API\n- SQLite\n<<END_PLAN>>\nUygun mu?"}


def test_whole_message_approval():
    for w in ("başla", "Onayla!", "tamam", "evet", "devam et", "go", "Başlat."):
        assert ca._is_approval(w), w
    for w in ("go to the folder and check", "start the server later", "ok", "tamam ama sqlite olsun"):
        assert not ca._is_approval(w), w


def test_go_to_folder_does_not_start_pipeline(monkeypatch):
    a = _agent(monkeypatch, reply="Klasör pipeline başlarken seçilir.", history=[{"role": "user", "content": "todo api"}, PLAN_MSG])
    _, start = a.chat("go to the folder and check")
    assert start is False
    _, start = a.chat("başla")
    assert start is True


def test_plan_markers_stripped_for_display(monkeypatch):
    a = _agent(monkeypatch, reply="<<PLAN>>\n- A\n- B\n<<END_PLAN>>\nUygun mu?")
    out, start = a.chat("todo api yap")
    assert "<<PLAN>>" not in out and "<<END_PLAN>>" not in out and "- A" in out
    assert start is False


def test_brief_uses_only_marked_plan(monkeypatch):
    a = _agent(monkeypatch, history=[
        {"role": "user", "content": "SQLite kullanan basit bir todo REST API yaz"},
        {"role": "assistant", "content": "Merhaba uzun bir giriş " * 10 + "\n<<PLAN>>\n- Flask\n- sqlite3\n<<END_PLAN>>\nUygun mu?"},
        {"role": "user", "content": "başla"},
    ])
    brief = a.get_project_brief()
    assert "- Flask\n- sqlite3" in brief
    assert "Merhaba uzun" not in brief


def test_brief_omits_refusal_and_non_bullet(monkeypatch):
    refusal = "Bu proje yeni olduğu için tam kaynak kodu yazamıyorum. " * 3 + "\n- madde"
    a = _agent(monkeypatch, history=[
        {"role": "user", "content": "todo api yap"},
        {"role": "assistant", "content": refusal},
    ])
    assert "APPROVED ARCHITECTURE" not in a.get_project_brief()
    a.history[1]["content"] = "Düz paragraf, madde yok. " * 10
    assert "APPROVED ARCHITECTURE" not in a.get_project_brief()


def test_brief_bullet_fallback_without_markers(monkeypatch):
    a = _agent(monkeypatch, history=[
        {"role": "user", "content": "todo api yap"},
        {"role": "assistant", "content": "Plan:\n- Flask\n- sqlite3\n" + "x" * 100},
    ])
    assert "APPROVED ARCHITECTURE" in a.get_project_brief()


def test_prompts_render_and_sizes():
    import json
    from agents import build_agent_prompt, load_agents
    t = json.load(open(_ROOT / "agents" / "role_templates.json", encoding="utf-8"))["templates"]
    limits = {"developer": 2000, "qa_tester": 1800, "software_architect": 1800}
    for role, lim in limits.items():
        assert len(t[role]["system_prompt"]) <= lim, role
    for role in ("developer", "qa_tester", "software_architect", "reviewer"):
        sp = t[role]["system_prompt"]
        for bad in ("🚨", "🔴", "⚠", "// FILE: src/app.js |"):
            assert bad not in sp, (role, bad)
    assert "## 4. Arayüz Sözleşmesi" in t["software_architect"]["system_prompt"]
    assert "## CHANGELOG_ENTRY" in t["reviewer"]["system_prompt"]
    assert len(load_agents(enabled_only=False)) > 0


def test_cancel_only_whole_message():
    from coordinator_agent import _normalize, _CANCEL_WORDS
    assert _normalize("İptal") in _CANCEL_WORDS
    assert _normalize("vazgeç!") in _CANCEL_WORDS
    assert _normalize("stop words listesini ekle") not in _CANCEL_WORDS
    assert _normalize("testleri dur durak çalıştır") not in _CANCEL_WORDS


def test_new_project_reply_code_stripped_and_plan_wrapped():
    """test6: koordinatör yeni projede tüm kodu sohbete döktü."""
    from unittest.mock import patch
    import coordinator_agent as ca
    raw = ("Özet\n\n - Dosyalar: app.py\n - Endpoint: POST /todos\n\n"
           "```python\n# FILE: app.py\napp = 1\n```\n\n# FILE: database.py\nBase = 1\n")
    with patch("brain.list_output_files", return_value=[]):
        out = ca._strip_code_if_new_project(raw)
    assert "app = 1" not in out and "Base = 1" not in out and "FILE:" not in out
    assert out.startswith("<<PLAN>>") and "POST /todos" in out
    with patch("brain.list_output_files", return_value=["app.py"]):
        assert ca._strip_code_if_new_project(raw) == raw  # mevcut projede küçük düzeltme serbest


def test_pipeline_marker_ignored_without_user_approval(monkeypatch):
    """test8: model planla birlikte ##PIPELINE_START## bastı, onay beklemeden çalışma başladı."""
    import coordinator_agent as ca
    agent = ca.CoordinatorAgent()
    agent.history = []
    reply = "<<PLAN>>\n- app.py\n- tests/\n##PIPELINE_START##\n[Todo API]\n##PIPELINE_END##"
    monkeypatch.setattr(agent, "_call_llm", lambda on_token=None: reply)
    monkeypatch.setattr(agent, "_rebuild_system_prompt", lambda: None)
    monkeypatch.setattr(ca.session_manager.current_session, "save", lambda *a, **k: True)
    text, start = agent.chat("SQLite kullanan basit bir todo REST API yaz", allow_pipeline=True)
    assert start is False
    assert "PIPELINE" not in agent.history[-1]["content"]
    assert "<<END_PLAN>>" in agent.history[-1]["content"]


def test_unapproved_marker_keeps_plan_inside_marker(monkeypatch):
    """test10: plan ##PIPELINE_START## içindeydi; işaret silinince plan da kayboldu, soru iki kez yazıldı."""
    import coordinator_agent as ca
    agent = ca.CoordinatorAgent()
    agent.history = []
    reply = "Bu plan uygun mu? Başlatalım mı?\n##PIPELINE_START##\n- app.py: FastAPI\n- tests/: pytest\n##PIPELINE_END##"
    monkeypatch.setattr(agent, "_call_llm", lambda on_token=None: reply)
    monkeypatch.setattr(agent, "_rebuild_system_prompt", lambda: None)
    monkeypatch.setattr(ca.session_manager.current_session, "save", lambda *a, **k: True)
    text, start = agent.chat("SQLite kullanan basit bir todo REST API yaz", allow_pipeline=True)
    stored = agent.history[-1]["content"]
    assert start is False
    assert "app.py: FastAPI" in ca.extract_plan(stored)
    assert stored.lower().count("uygun mu") == 1


def test_chat_mode_keeps_code_in_new_project(monkeypatch):
    """m3b5 logstat: sohbet modunda (allow_pipeline=False) yeni projedeki dosya blokları silinip
    cevap başlıklara iniyordu; hiçbir dosya yazılmıyordu."""
    from unittest.mock import patch
    reply = "# FILE: pkg/a.py\n```python\nx = 1\n```\n\n# Kullanım\n```bash\npython -m pkg\n```\n"
    a = _agent(monkeypatch, reply)
    with patch("brain.list_output_files", return_value=[]):
        text, start = a.chat("paket yaz", allow_pipeline=False)
    assert "x = 1" in a.history[-1]["content"] and not start
    b = _agent(monkeypatch, reply)
    with patch("brain.list_output_files", return_value=[]):
        b.chat("paket yaz", allow_pipeline=True)
    assert "x = 1" not in b.history[-1]["content"]


def test_brief_ignores_auto_test_feedback(monkeypatch):
    from coordinator_agent import build_test_reflection
    a = _agent(monkeypatch)
    a._find_plan = lambda: ""
    a.history = [{"role": "user", "content": "todo API yaz"},
                 {"role": "assistant", "content": "x"},
                 {"role": "user", "content": build_test_reflection("E " * 2000, 1, 3)},
                 {"role": "user", "content": "Your last change made things worse (1 passing instead of 3) ..." + "y" * 500}]
    assert a.get_project_brief() == "todo API yaz"
