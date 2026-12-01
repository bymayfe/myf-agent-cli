"""import_checker + CodeVerifier entegrasyonu + retry politikası testleri."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for d in ("core", "engines", "agents", "llm", "storage"):
    sys.path.insert(0, str(ROOT / d))
sys.path.insert(0, str(ROOT))

import import_checker as ic  # noqa: E402
import test_runner  # noqa: E402


def _w(root, files):
    for rel, txt in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(txt)


def test_missing_name_with_suggestion(tmp_path):
    _w(tmp_path, {
        "todo_api/app/__init__.py": "from .main import create_app\n",
        "todo_api/app/main.py": "from fastapi import FastAPI\napp = FastAPI()\n",
        "todo_api/app/db.py": "engine = None\n",
        "todo_api/tests/conftest.py": "from app.db import engine\nfrom app.main import app\n",
    })
    issues = ic.check_project_imports(tmp_path)
    assert len(issues) == 1
    i = issues[0]
    assert i.kind == "missing_name" and i.file == "todo_api/app/__init__.py" and i.line == 1
    assert i.provider_file == "todo_api/app/main.py"
    assert "create_app" in i.message and "Did you mean: app" in i.message
    assert ic.format_issues(issues).startswith("[STATIC-IMPORT-CHECK]")


def test_valid_reexport_and_submodule(tmp_path):
    _w(tmp_path, {
        "pkg/__init__.py": "from .core import thing\n",
        "pkg/core.py": "thing = 1\n",
        "pkg/sub.py": "x = 1\n",
        "main.py": "from pkg import thing, sub\nfrom pkg.core import thing as t\nimport os, requests\n",
    })
    assert ic.check_project_imports(tmp_path) == []


def test_star_import_unknown(tmp_path):
    _w(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/a.py": "from os.path import *\n",
        "pkg/b.py": "from .a import whatever\n",
    })
    assert ic.check_project_imports(tmp_path) == []


def test_missing_local_module(tmp_path):
    _w(tmp_path, {"pkg/__init__.py": "", "pkg/a.py": "from pkg.nope import x\n"})
    issues = ic.check_project_imports(tmp_path)
    assert [i.kind for i in issues] == ["missing_module"]


def test_test_client_in_fastapi_project(tmp_path):
    _w(tmp_path, {
        "main.py": "from fastapi import FastAPI\napp = FastAPI()\n",
        "tests/conftest.py": "from main import app\nc = app.test_client()\n",
    })
    kinds = [i.kind for i in ic.check_project_imports(tmp_path)]
    assert kinds == ["framework_misuse"]
    # fastapi yoksa işaretlenmez
    (tmp_path / "main.py").write_text("app = 1\n")
    assert ic.check_project_imports(tmp_path) == []


def test_verifier_returns_import_failure_without_pytest(tmp_path, monkeypatch):
    _w(tmp_path, {
        "pkg/__init__.py": "from .main import create_app\n",
        "pkg/main.py": "app = 1\n",
        "tests/test_x.py": "def test_a():\n    assert True\n",
    })
    calls = []
    real = test_runner.subprocess.run

    def fake(args, *a, **k):
        if list(args[1:3]) == ["-m", "pytest"]:
            calls.append(args)
        return real(args, *a, **k)
    monkeypatch.setattr(test_runner.subprocess, "run", fake)
    r = test_runner.CodeVerifier.run_tests(str(tmp_path))
    assert r["error_type"] == "import" and r["file"] == "pkg/__init__.py"
    assert r["error"].startswith("[STATIC-IMPORT-CHECK]")
    assert calls == []


def test_checker_crash_does_not_block(tmp_path, monkeypatch):
    _w(tmp_path, {"a.py": "x = 1\n"})
    monkeypatch.setattr(ic, "check_project_imports", lambda p: 1 / 0)
    r = test_runner.CodeVerifier.run_tests(str(tmp_path))
    assert not r["error"]


def test_analyze_traceback_picks_importer(tmp_path):
    _w(tmp_path, {
        "todo_api/app/__init__.py": "from .main import create_app\n",
        "todo_api/app/main.py": "app = 1\n",
    })
    log = (f"todo_api/app/__init__.py:1: in <module>\n    from .main import create_app\n"
           f"E   ImportError: cannot import name 'create_app' from 'app.main' ({tmp_path}/todo_api/app/main.py)")
    info = ic.analyze_import_failure(log, str(tmp_path), "todo_api/app/models.py")
    assert info["importer"] == "todo_api/app/__init__.py"
    assert info["provider"] == "todo_api/app/main.py"
    assert "app" in info["names"]


def test_retry_policy_uses_settings(monkeypatch):
    import main
    monkeypatch.setattr(type(main.settings), "full_autonomy_cap", property(lambda s: 77))
    assert main._compute_retry_policy(-1)["max_retries"] == 77
    assert main._compute_retry_policy(5)["max_retries"] == 5
