"""test5 koşusundan çıkan düzeltmeler: no_code_blocks rolleri, Laya düşük güven logu, conftest import kuralı."""
import logging
import sys
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).parent.parent.resolve()
for _sub in ["", "core", "engines", "agents", "llm", "storage"]:
    _p = str(_HERE / _sub) if _sub else str(_HERE)
    if _p not in sys.path:
        sys.path.insert(0, _p)


class _Agent:
    def __init__(self, role):
        self.role_type = role
        self.id = role
        self.display_name = role
        self.model = "m"
        self.system_prompt = "s"
        self.output_brain_section = None
        self.produces_output = role + "_out"
        self.expects_input = []


def test_no_code_blocks_only_for_file_writing_roles(tmp_path):
    import main
    from config import set_output_dir
    set_output_dir(str(tmp_path))
    seen = []

    agents = [_Agent("product_manager"), _Agent("software_architect"), _Agent("developer")]
    orig_rec = main.record_write_failure

    def rec(path, reason, detail=""):
        seen.append((reason, agents_now[0]))
        return orig_rec(path, reason, detail)

    agents_now = [""]

    def llm(agent_name, **kw):
        agents_now[0] = agent_name
        return "sadece metin"

    with patch("main.load_agents", return_value=agents), patch("main.GitGuard"), \
         patch("main.log_store") as ls, patch("main.build_repomap", return_value=""), \
         patch("main.build_agent_prompt", return_value="p"), patch("main.append_changelog"), \
         patch("main.log_conversation"), patch("main.call_llm", side_effect=llm), \
         patch("main.record_write_failure", side_effect=rec), \
         patch("main._run_code_verification_tests", return_value={"error": None}):
        ls.start_run.return_value = "run-1"
        main.run_pipeline("brief", project_dir=str(tmp_path), max_retries=1)
    nb = [a for r, a in seen if r == "no_code_blocks"]
    assert nb == ["developer"]


def test_laya_low_confidence_not_a_warning(caplog, capsys):
    import fix_engine as fe
    src = Path(fe.__file__).read_text()
    assert "Düşük güven" in src
    assert 'print(f"  ⚠  [LAYA Karar Motoru] Düşük güven' not in src
    # düşük güven logu warning seviyesinde olmamalı
    idx = src.index("laya_low_confidence = True")
    assert "logger.warning" not in src[idx:idx + 200]
    assert "logger.info" in src[idx:idx + 200]


def test_conftest_import_flagged(tmp_path):
    from import_checker import check_project_imports
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "conftest.py").write_text("import pytest\n\n@pytest.fixture\ndef x():\n    return 1\n\ndef create_todo_data():\n    return {}\n")
    (tmp_path / "tests" / "test_api.py").write_text("from conftest import create_todo_data\n\ndef test_a():\n    assert create_todo_data()\n")
    (tmp_path / "tests" / "test_b.py").write_text("import conftest\n\ndef test_b():\n    pass\n")
    (tmp_path / "tests" / "test_ok.py").write_text("def test_c(x):\n    assert x\n")
    issues = [i for i in check_project_imports(tmp_path) if i.kind == "framework_misuse"]
    files = sorted(i.file for i in issues)
    assert files == ["tests/test_api.py", "tests/test_b.py"]
    assert "Never import from conftest" in issues[0].message


def test_conftest_hint():
    from error_hints import get_hints
    hs = get_hints("ImportError while loading conftest '/p/tests/conftest.py'.")
    assert any("Never import from conftest" in h for h in hs)


def test_test_only_failure_routes_to_qa_rule(tmp_path):
    """test11: QA'nın conftest hatası developer'a gidiyordu (developer tests/'e yazamaz)."""
    import main
    static = ("[STATIC-IMPORT-CHECK] 1 problem(s) found before running tests:\n"
              "- [framework_misuse] tests/conftest.py:83 Flask API used in FastAPI project")
    assert main._test_only_failure(static, str(tmp_path)) == ["tests/conftest.py"]
    mixed = static + "\n- [missing_name] app/main.py:3 imports 'x' from app.db"
    assert main._test_only_failure(mixed, str(tmp_path)) == []
    # assertion hatası (uygulama hatası testte görünür) QA'ya yönlendirilmez
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("x")
    assertion = (f'  File "{tmp_path}/tests/test_a.py", line 5, in test_x\n    assert r.status_code == 200\n'
                 "AssertionError: assert 500 == 200")
    assert main._test_only_failure(assertion, str(tmp_path)) == []
