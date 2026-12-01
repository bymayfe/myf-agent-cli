"""test4 koşusunda görülen hataların düzeltmeleri: sonuç raporu, eksik dosya, kapsam, strateji, ipuçları."""
import json
import sys
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).parent.parent.resolve()
for _sub in ["", "core", "engines", "agents", "llm", "storage"]:
    _p = str(_HERE / _sub) if _sub else str(_HERE)
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _tree(root, files):
    for f, body in files.items():
        p = Path(root) / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)


# ── 1. sonuç raporu ───────────────────────────────────────────────────────
def test_run_result_follows_status(capsys):
    from chat import ChatUI
    ChatUI.run_result({"status": "partial", "files_written": ["a"], "progress_summary": "takildi"}, "d")
    out = capsys.readouterr().out
    assert "KISMEN" in out and "takildi" in out and "[OK]" not in out
    ChatUI.run_result({"status": "success", "files_written": ["a"]}, "d")
    assert "[OK]" in capsys.readouterr().out
    ChatUI.run_result({"status": "failed", "files_written": [], "failed_agents": ["developer"]}, "d")
    out = capsys.readouterr().out
    assert "BASARISIZ" in out and "developer" in out
    ChatUI.run_result({"status": "cancelled", "files_written": []}, "d")
    assert "iptal" in capsys.readouterr().out


# ── 2. eksik dosya ────────────────────────────────────────────────────────
def test_missing_basename_elsewhere_counts_as_present(tmp_path):
    from main import compute_missing_files
    _tree(tmp_path, {"app/main.py": "x", "app/models.py": "x"})
    disk = ["app/main.py", "app/models.py"]
    assert compute_missing_files(["main.py", "models.py", "database.py"], disk, str(tmp_path)) == ["database.py"]
    # planlanan dizin VAR ama dosya yok -> eksik
    (tmp_path / "svc/api").mkdir(parents=True)
    assert compute_missing_files(["svc/api/models.py"], disk, str(tmp_path)) == ["svc/api/models.py"]
    # planlanan dizin yok + aynı basename başka yerde -> tamam
    assert compute_missing_files(["core/models.py"], disk, str(tmp_path)) == []


def test_tests_not_in_developer_missing_and_dedupe(tmp_path):
    from main import compute_missing_files
    planned = ["tests/test_todo.py", "app/x.py", "app/x.py", "tests/conftest.py"]
    assert compute_missing_files(planned, [], str(tmp_path), for_developer=True) == ["app/x.py"]
    assert compute_missing_files(planned, [], str(tmp_path), for_developer=False) == [
        "tests/test_todo.py", "app/x.py", "tests/conftest.py"]


def test_empty_developer_turn_not_requeued(tmp_path):
    """Developer dosya yazmadıysa eksik dosya için art arda tekrar çalıştırılmaz."""
    import main
    from config import set_output_dir
    set_output_dir(str(tmp_path))
    devs = []

    class A:
        def __init__(self, r):
            self.role_type = r; self.id = r; self.display_name = r; self.model = "m"
            self.system_prompt = "s"; self.output_brain_section = None
            self.produces_output = r + "_out"; self.expects_input = []

    def llm(agent_name, **kw):
        if agent_name == "developer":
            devs.append(1)
            return "bos cevap"
        return "ok"

    agents = [A("developer"), A("qa_tester")]
    with patch("main.load_agents", return_value=agents), \
         patch("main.call_llm", side_effect=llm, create=True), \
         patch("main.extract_planned_files_from_architecture", return_value=["never.py"]), \
         patch("main._run_code_verification_tests", return_value={"error": None}):
        try:
            main.run_pipeline("brief", project_dir=str(tmp_path), max_retries=1)
        except Exception:
            pass
    assert len(devs) <= 2


# ── 3. kapsam ─────────────────────────────────────────────────────────────
def test_scope_includes_local_imports_and_package_dirs(tmp_path):
    from main import compute_edit_scope, scope_package_dirs
    _tree(tmp_path, {
        "app/__init__.py": "",
        "app/main.py": "from app.models import Task\nfrom .database import get_db\nimport fastapi\n",
        "app/models.py": "class Task: pass\n",
        "app/database.py": "x = 1\n",
        "tests/test_a.py": "from app.main import app\n",
    })
    err = f'File "{tmp_path}/app/main.py", line 3, in <module>\nValueError: boom'
    files, _ = compute_edit_scope(err, str(tmp_path))
    assert "app/main.py" in files and "app/models.py" in files and "app/database.py" in files
    assert not any(f.startswith("tests/") for f in files)
    assert scope_package_dirs(files) == ["app"]


def test_new_file_allowed_in_package_dir_only(tmp_path):
    import brain
    from config import set_output_dir
    set_output_dir(str(tmp_path))
    _tree(tmp_path, {"app/main.py": "x = 1\n"})
    try:
        brain.set_edit_scope(["app/main.py"], allow_new=False, new_dirs=["app"])
        assert brain.write_output_file("app/schemas.py", "class TaskOut:\n    pass\n", agent_role="developer") is not False
        assert (tmp_path / "app/schemas.py").exists()
        assert brain.write_output_file("other/new.py", "x = 1\n", agent_role="developer") is False
        assert brain.write_output_file("app/tests/test_x.py", "x = 1\n", agent_role="developer") is False
    finally:
        brain.set_edit_scope(None)
        brain.reset_write_failures()


# ── 4. strateji tek kez ───────────────────────────────────────────────────
def test_strategy_runs_once_even_if_rewrite_writes_nothing(tmp_path):
    import main
    from config import set_output_dir
    set_output_dir(str(tmp_path))

    class A:
        def __init__(self, r):
            self.role_type = r; self.id = r; self.display_name = r; self.model = "m"
            self.system_prompt = "s"; self.output_brain_section = None
            self.produces_output = r + "_out"; self.expects_input = []

    def llm(agent_name, **kw):
        return "```python\n# FILE: app.py\nx = 1\n```" if agent_name == "developer" else "x"

    with patch("main.load_agents", return_value=[A("developer"), A("qa_tester")]), \
         patch("main.call_llm", side_effect=llm, create=True), \
         patch("main._run_code_verification_tests",
               return_value={"error": "AssertionError: same", "error_type": "runtime"}), \
         patch.object(main.fix_engine, "last_resort_rewrite", return_value=[]) as rw:
        res = main.run_pipeline("brief", project_dir=str(tmp_path), max_retries=-1)
    assert rw.call_count == 1 and res["status"] == "partial"


# ── 5. hata ipuçları ──────────────────────────────────────────────────────
def test_error_hints_table():
    from error_hints import get_hints, append_hints
    cases = {
        "FastAPIError: Invalid args for response field! typing.List[app.models.Task] is a valid Pydantic field type": "Pydantic schema",
        "RuntimeError: The current Flask app is not registered with this 'SQLAlchemy' instance": "app_context",
        "sqlite3.OperationalError: no such table: task": "StaticPool",
        "ImportError: The starlette.testclient requires the httpx package": "requirements.txt",
        "ImportError: cannot import name 'foo' from 'app.models'": "STATIC-IMPORT-CHECK",
        "pydantic.errors.PydanticUserError: 'orm_mode' has been renamed to 'from_attributes'": "from_attributes",
    }
    for err, word in cases.items():
        hs = get_hints(err)
        assert hs and any(word in h for h in hs), err
    assert get_hints("AssertionError: 1 != 2") == []
    out = append_hints(cases and next(iter(cases)))
    assert append_hints(out) == out   # çift eklenmez


def test_repair_appends_hint_to_error_log(tmp_path):
    from fix_engine import Fix
    seen = {}
    eng = Fix.__new__(Fix)
    # repair, ilk iş olarak ipucunu ekler; ilerisini taklit edip yakalıyoruz
    import fix_engine as fe

    def boom(*a, **k):
        seen["log"] = k.get("error_log") or (a[0] if a else "")
        raise RuntimeError("stop")

    with patch.object(fe, "compute_error_signature", wraps=fe.compute_error_signature), \
         patch("import_checker.analyze_import_failure", side_effect=lambda e, *a, **k: seen.setdefault("log", e) and None):
        try:
            eng.repair("sqlite3.OperationalError: no such table: t", "a.py", str(tmp_path), {}, "r", "s")
        except Exception:
            pass
    assert "StaticPool" in seen["log"]


# ── 6. prompt ─────────────────────────────────────────────────────────────
def test_prompts_show_fenced_header():
    t = json.load(open(_HERE / "agents" / "role_templates.json"))["templates"]
    for role in ("developer", "qa_tester"):
        sp = t[role]["system_prompt"]
        assert "inside a ``` fenced block with the # FILE: line first" in sp
        assert "```python\n# FILE:" in sp
