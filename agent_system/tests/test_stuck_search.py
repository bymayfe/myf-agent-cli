"""stuck_search: takılan hata için sorgu kurma ve yalnızca bilgi eksikliği türü hatalarda arama."""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
for _d in ("core", "engines", "agents", "llm", "storage"):
    sys.path.insert(0, str(_ROOT / _d))

import pytest
import stuck_search as ss


@pytest.fixture(autouse=True)
def _online(monkeypatch):
    monkeypatch.delenv("MYF_NO_WEB_LOOKUP", raising=False)
    ss._searched.clear()


def test_query_from_python_import_error_drops_paths():
    err = ("tests/test_app.py:3: in <module>\n    from pydantic import validator\n"
           "E   ImportError: cannot import name 'validator' from 'pydantic' "
           "(/home/u/p/.venv/lib/python3.12/site-packages/pydantic/__init__.py)\n")
    q = ss.build_query(err)
    assert q.startswith("python ImportError: cannot import name 'validator' from 'pydantic'")
    assert "/home/u" not in q


def test_query_from_go_compile_error():
    err = "# siparis\n./siparis.go:12:9: undefined: uuid.NewV7String\nFAIL\tsiparis [build failed]\n"
    assert ss.build_query(err) == "golang undefined: uuid.NewV7String"


def test_logic_failures_are_not_searched():
    assert ss.build_query("E   AssertionError: assert 3 == 4\n") is None
    assert ss.build_query("    siparis_test.go:20: Total() = 3, want 4\n") is None
    assert ss.build_query("  AssertionError [ERR_ASSERTION]: Expected values to be strictly equal:\n") is None


def test_project_local_errors_are_not_searched():
    # mx matrisinde gerçekten aranan ama webde cevabı olmayan hatalar
    assert ss.build_query("ReferenceError: getTasks is not defined\n    at app.test.js:12:5\n") is None
    assert ss.build_query("ReferenceError [Error]: express is not defined\n") is None
    assert ss.build_query("E   config.ConfigError: port alanı eksik\n") is None
    assert ss.build_query("E   TypeError: 'PosixPath' object is not callable\n") is None
    assert ss.build_query("./main.go:9:2: undefined: newStore\n") is None


def test_package_errors_are_searched():
    assert ss.build_query("E   ModuleNotFoundError: No module named 'yaml'\n").startswith("python ModuleNotFoundError")
    assert ss.build_query("Error: Cannot find module 'express'\nRequire stack:\n").startswith("node.js")
    assert ss.build_query("E   AttributeError: module 'yaml' has no attribute 'FullLoader'\n")


def test_search_block_once_per_query():
    calls = []
    search = lambda q: calls.append(q) or "### Result\nvalidator was renamed to field_validator in pydantic v2"
    err = "E   ImportError: cannot import name 'validator' from 'pydantic' (/x/site-packages/pydantic/__init__.py)\n"
    out = ss.search_block(err, search)
    assert "## WEB SEARCH" in out and "field_validator" in out and len(calls) == 1
    assert ss.search_block(err, search) == "" and len(calls) == 1


def test_search_block_off_or_empty(monkeypatch):
    from settings import settings
    err = "ModuleNotFoundError: No module named 'flask_cors'\n"
    assert ss.search_block(err, lambda q: "") == ""
    ss._searched.clear()
    monkeypatch.setitem(settings._data, "web_search_when_stuck", False)
    assert ss.search_block(err, lambda q: "x") == ""
