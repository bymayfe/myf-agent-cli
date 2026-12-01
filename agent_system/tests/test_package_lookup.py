"""package_lookup: hata üçüncü taraf paketi işaret edince resmi kayıttan ipucu (ağ sahte fetch ile)."""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
for _d in ("core", "engines", "agents", "llm", "storage"):
    sys.path.insert(0, str(_ROOT / _d))

import pytest
import package_lookup as pl


@pytest.fixture(autouse=True)
def _online(monkeypatch, tmp_path):
    monkeypatch.delenv("MYF_NO_WEB_LOOKUP", raising=False)
    pl._cache.clear()
    pl.set_project(tmp_path)
    yield
    pl.set_project(None)


def _fake(table):
    calls = []

    def fetch(url):
        calls.append(url)
        for key, val in table.items():
            if key in url:
                return val
        return {"_missing": True}
    return fetch, calls


def test_python_missing_module_maps_import_name_to_pip_name():
    fetch, calls = _fake({"pypi.org/pypi/PyYAML/json": {"info": {"name": "PyYAML", "version": "6.0.2",
                                                                  "summary": "YAML parser"}}})
    hints = pl.package_hints("ModuleNotFoundError: No module named 'yaml'\n", fetch)
    assert calls == ["https://pypi.org/pypi/PyYAML/json"]
    assert len(hints) == 1 and "`PyYAML`" in hints[0] and "requirements.txt" in hints[0] and "6.0.2" in hints[0]


def test_stdlib_and_project_modules_are_not_looked_up(tmp_path):
    (tmp_path / "utils.py").write_text("x = 1\n")
    (tmp_path / "pkg").mkdir()
    fetch, calls = _fake({})
    text = ("ModuleNotFoundError: No module named 'json'\nModuleNotFoundError: No module named 'utils'\n"
            "ModuleNotFoundError: No module named 'pkg.sub'\n")
    assert pl.package_hints(text, fetch) == [] and calls == []


def test_unknown_pypi_name_says_write_it_or_use_stdlib():
    fetch, _ = _fake({})
    hints = pl.package_hints("ModuleNotFoundError: No module named 'hesaplayici'\n", fetch)
    assert len(hints) == 1 and "no PyPI package" in hints[0] and "standard library" in hints[0]


def test_import_name_missing_from_installed_package():
    fetch, _ = _fake({"pypi.org/pypi/pydantic/json": {"info": {"name": "pydantic", "version": "2.9.2"}}})
    text = ("ImportError: cannot import name 'validator' from 'pydantic' "
            "(/p/.venv/lib/python3.12/site-packages/pydantic/__init__.py)\n")
    hints = pl.package_hints(text, fetch)
    assert len(hints) == 1 and "`validator`" in hints[0] and "2.9.2" in hints[0]
    # proje içi modülden eksik isim paket sorunu değildir
    assert pl.package_hints("ImportError: cannot import name 'A' from 'app' (/p/app.py)\n", fetch) == []


def test_node_package_lookup_skips_relative_and_builtin():
    fetch, calls = _fake({"registry.npmjs.org/express/latest": {"version": "4.21.1"},
                          "registry.npmjs.org/@scope/pkg/latest": {"version": "1.0.0"}})
    text = ("Error: Cannot find module './db'\nError: Cannot find module 'fs'\n"
            "Error: Cannot find module 'express'\n")
    hints = pl.package_hints(text, fetch)
    assert calls == ["https://registry.npmjs.org/express/latest"]
    assert len(hints) == 1 and '"express": "^4.21.1"' in hints[0]
    pl._cache.clear()
    assert "@scope/pkg" in pl.package_hints("Error: Cannot find module '@scope/pkg/sub'\n", fetch)[0]


def test_go_package_resolves_to_module():
    fetch, calls = _fake({"proxy.golang.org/github.com/google/uuid/@latest": {"Version": "v1.6.0"}})
    text = "main.go:4:2: no required module provides package github.com/google/uuid; to add it:\n"
    hints = pl.package_hints(text, fetch)
    assert len(hints) == 1 and "require github.com/google/uuid v1.6.0" in hints[0]
    pl._cache.clear()
    assert pl.package_hints("x.go:3:2: no required module provides package hesap/util\n", fetch) == []


def test_network_failure_gives_no_hint():
    assert pl.package_hints("ModuleNotFoundError: No module named 'requests'\n", lambda url: None) == []


def test_disabled_by_setting_or_env(monkeypatch):
    from settings import settings
    fetch, calls = _fake({})
    monkeypatch.setitem(settings._data, "web_lookup_on_errors", False)
    assert pl.package_hints("ModuleNotFoundError: No module named 'requests'\n", fetch) == [] and calls == []
    monkeypatch.setitem(settings._data, "web_lookup_on_errors", True)
    monkeypatch.setenv("MYF_NO_WEB_LOOKUP", "1")
    assert pl.package_hints("ModuleNotFoundError: No module named 'requests'\n", fetch) == [] and calls == []


def test_error_hints_include_package_hints(monkeypatch):
    import error_hints
    monkeypatch.setattr(pl, "_http_json", lambda url: {"info": {"name": "requests", "version": "2.32.3"}})
    out = error_hints.append_hints("ModuleNotFoundError: No module named 'requests'\n")
    assert "## KNOWN ERROR HINTS" in out and "PyPI lookup" in out and "`requests`" in out
