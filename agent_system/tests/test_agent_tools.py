"""agent_tools: ajanın [DOCS]/[GRAPH]/[SEARCH] etiketleriyle bilgi istemesi (ağ yok, sahte cevaplar)."""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
for _d in ("core", "engines", "agents", "llm", "storage"):
    sys.path.insert(0, str(_ROOT / _d))

import pytest
import agent_tools
import llm_client
import package_lookup
from settings import settings


@pytest.fixture
def project(tmp_path):
    (tmp_path / "store.py").write_text("import json\n\nclass Store:\n    def get(self, key):\n        return None\n")
    (tmp_path / "util.go").write_text("package x\n\nfunc Parse(s string) int {\n\treturn 0\n}\n")
    package_lookup.set_project(tmp_path)
    yield tmp_path
    package_lookup.set_project(None)


def test_requests_only_when_reply_has_no_code():
    assert agent_tools.requests_in("[DOCS: flask]\n[GRAPH: Store]\n", "focused") == [("DOCS", "flask"), ("GRAPH", "Store")]
    assert agent_tools.requests_in("[SEARCH: x]\n", "focused") == []          # focused: açık web yok
    assert agent_tools.requests_in("[SEARCH: x]\n", "tags") == [("SEARCH", "x")]
    assert agent_tools.requests_in("[DOCS: flask]\n```python\nx = 1\n```\n", "tags") == []


def test_graph_finds_project_definitions(project):
    assert "store.py:3" in agent_tools._graph("Store") and "def get" in agent_tools._graph("Store")
    assert "util.go:3" in agent_tools._graph("Parse")
    assert "not defined" in agent_tools._graph("Missing")


def test_docs_uses_registries():
    table = {"pypi.org/pypi/flask/json": {"info": {"name": "Flask", "version": "3.1.0", "summary": "web",
                                                    "description": "Usage: app = Flask(__name__)"}}}
    fetch = lambda url: next((v for k, v in table.items() if k in url), {"_missing": True})
    out = agent_tools._docs("flask", fetch)
    assert "Flask 3.1.0" in out and "app = Flask(__name__)" in out
    assert "No PyPI or npm package" in agent_tools._docs("yokboyle", fetch)


def test_call_llm_answers_lookup_then_returns_code(monkeypatch, project):
    monkeypatch.setitem(settings._data, "agent_tools", "focused")
    prompts = []

    def fake_raw(agent, sys_p, usr_p, **kw):
        prompts.append((sys_p, usr_p))
        return "[GRAPH: Store]" if len(prompts) == 1 else "```python\nprint(1)\n```"
    monkeypatch.setattr(llm_client, "_call_llm_raw", fake_raw)
    out = llm_client.call_llm("developer", "SYS", "TASK")
    assert out == "```python\nprint(1)\n```" and len(prompts) == 2
    assert "## LOOKUP" in prompts[0][0] and "[GRAPH: name]" not in prompts[0][0]
    assert "## LOOKUP RESULTS" in prompts[1][1] and "class Store" in prompts[1][1]


def test_call_llm_lookup_rounds_are_capped(monkeypatch, project):
    monkeypatch.setitem(settings._data, "agent_tools", "focused")
    calls = []
    monkeypatch.setattr(llm_client, "_call_llm_raw", lambda *a, **k: calls.append(1) or "[GRAPH: Store]")
    out = llm_client.call_llm("developer", "SYS", "TASK")
    assert len(calls) == 2 and out == "[GRAPH: Store]"   # 1 araç turu + son cevap; boşa düşürülmez


def test_tools_off_is_a_plain_call(monkeypatch):
    monkeypatch.setitem(settings._data, "agent_tools", "off")
    seen = []
    monkeypatch.setattr(llm_client, "_call_llm_raw", lambda a, s, u, **k: seen.append(s) or "[DOCS: x]")
    assert llm_client.call_llm("developer", "SYS", "T") == "[DOCS: x]" and seen == ["SYS"]
