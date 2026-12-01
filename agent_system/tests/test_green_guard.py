"""Yeşil durum: doğrulama geçince QA turu açılmaz; geçen testleri bozan yazım geri alınır; no-op yazım sayılmaz."""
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


def _verify_factory(root: Path):
    """Projede 'BROKEN' içeren .py varsa test başarısız, yoksa 3 test geçer."""
    def verify(_d):
        for f in root.rglob("*.py"):
            if "BROKEN" in f.read_text():
                return {"error": "boom", "error_type": "runtime", "passed": 2, "failed": 1, "errors": 0}
        return {"error": None, "passed": 3, "failed": 0, "errors": 0}
    return verify


def _run(tmp_path, roles, llm):
    import main
    from config import set_output_dir
    set_output_dir(str(tmp_path))
    agents = [_Agent(r) for r in roles]
    with patch("main.load_agents", return_value=agents), patch("main.GitGuard"), \
         patch("main.log_store") as ls, patch("main.build_repomap", return_value=""), \
         patch("main.build_agent_prompt", return_value="p"), patch("main.append_changelog"), \
         patch("main.log_conversation"), patch("main.call_llm", side_effect=llm), \
         patch("main.laya_engine", None), \
         patch("main._run_code_verification_tests", side_effect=_verify_factory(tmp_path)):
        ls.start_run.return_value = "run-1"
        return main.run_pipeline("brief", project_dir=str(tmp_path), max_retries=3)


def test_green_dev_skips_qa_and_goes_to_reviewer(tmp_path):
    calls = []

    def llm(agent_name, **kw):
        calls.append(agent_name)
        if agent_name == "developer":
            return "```python\n# FILE: app.py\nx = 1\n```"
        return "## OK"

    res = _run(tmp_path, ["developer", "qa_tester", "reviewer"], llm)
    assert calls == ["developer", "reviewer"]          # QA tekrar çalışmadı
    assert res["status"] == "success"


def test_qa_write_breaking_green_is_rolled_back(tmp_path):
    n = {"qa": 0}

    def llm(agent_name, **kw):
        n["qa"] += 1
        if n["qa"] == 1:   # ilk QA: geçen test yazar
            return "```python\n# FILE: tests/test_a.py\ndef test_a():\n    assert True\n```"
        # ikinci QA: yeşili bozar + yeni dosya ekler
        return ("```python\n# FILE: tests/test_a.py\ndef test_a():\n    BROKEN\n```\n"
                "```python\n# FILE: tests/test_new.py\ndef test_n():\n    pass\n```")

    res = _run(tmp_path, ["qa_tester", "qa_tester"], llm)
    assert "BROKEN" not in (tmp_path / "tests" / "test_a.py").read_text()
    assert not (tmp_path / "tests" / "test_new.py").exists()
    assert len(res["guard_rollbacks"]) == 1 and "qa_tester" in res["guard_rollbacks"][0]
    assert "geri alınan" in res["progress_summary"]
    assert res["status"] == "success"      # koşu devam etti, yeşil durum korundu


def test_reviewer_write_breaking_green_is_rolled_back(tmp_path, capsys):
    def llm(agent_name, **kw):
        if agent_name == "developer":
            return "```python\n# FILE: app.py\nx = 1\n```"
        return "```python\n# FILE: app.py\nx = BROKEN\n```"

    res = _run(tmp_path, ["developer", "reviewer"], llm)
    assert (tmp_path / "app.py").read_text().strip() == "x = 1"
    assert res["guard_rollbacks"] and res["guard_rollbacks"][0].startswith("reviewer")
    assert "↩ Geri alındı: reviewer geçen testleri bozdu (3 geçen → 2)" in capsys.readouterr().out


def test_noop_write_emits_no_event_and_not_counted(tmp_path):
    import brain
    import fix_engine
    from config import set_output_dir
    set_output_dir(str(tmp_path))
    (tmp_path / "db.py").write_text("x = 1\n")
    brain.reset_write_failures()
    events = []
    with patch("brain._emit_file_written", side_effect=lambda *a, **k: events.append(a)):
        assert brain.write_output_file("db.py", "x = 1\n") is True
        assert events == [] and brain.unchanged_writes == ["db.py"]
        assert fix_engine._save_code_blocks([{"filename": "db.py", "content": "x = 1\n"}]) == []
        # gerçek değişiklik hâlâ yazılır ve sayılır
        assert fix_engine._save_code_blocks([{"filename": "db.py", "content": "x = 2\n"}]) == ["db.py"]
        assert len(events) == 1
    assert (tmp_path / "db.py").read_text().strip() == "x = 2"
