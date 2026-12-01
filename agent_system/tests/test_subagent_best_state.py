"""Mod 2: koşudaki en iyi test durumu sonda geri yüklenir (m2b3 kisalt: son adım app.py'yi bozdu)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for d in ("core", "engines", "agents", "llm", "storage"):
    p = str(ROOT / d)
    if p not in sys.path:
        sys.path.insert(0, p)

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _allow(monkeypatch):
    from permission_manager import permission_manager
    monkeypatch.setattr(permission_manager, "check_permission", lambda *a, **k: True)


def test_restore_best_after_late_regression(tmp_path):
    from subagent_engine import SubagentOrchestrator
    from test_runner import run_code_verification_tests
    (tmp_path / "app.py").write_text("def add(a, b):\n    return a + b\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_app.py").write_text(
        "from app import add\n\ndef test_a():\n    assert add(1, 2) == 3\n\ndef test_b():\n    assert add(0, 0) == 0\n")
    orch = SubagentOrchestrator.__new__(SubagentOrchestrator)
    orch._best = None
    orch._note_best(str(tmp_path), run_code_verification_tests(str(tmp_path)))
    assert orch._best and orch._best["score"][0] == 2
    (tmp_path / "app.py").write_text("@app.route('/x')\ndef add(a, b):\n    return a + b\n")   # NameError
    broken = run_code_verification_tests(str(tmp_path))
    assert broken.get("error")
    orch._note_best(str(tmp_path), broken)          # kötü durum en iyiyi ezmez
    res = orch._restore_best(str(tmp_path), broken)
    assert not res.get("error")
    assert "@app.route" not in (tmp_path / "app.py").read_text()


def test_restore_best_keeps_better_final(tmp_path):
    from subagent_engine import SubagentOrchestrator
    orch = SubagentOrchestrator.__new__(SubagentOrchestrator)
    orch._best = {"score": (1, -1), "snap": {}, "res": {}}
    final = {"error": "", "passed": 3, "failed": 0, "errors": 0}
    assert orch._restore_best(str(tmp_path), final) is final


def test_failed_repair_that_wrote_files_is_measured_and_reverted(tmp_path, monkeypatch):
    """fix_engine fixed=False döndürse de dosya yazdıysa: yeniden ölç, gerilediyse geri al."""
    import subagent_engine as se
    from subagent_engine import SubagentOrchestrator
    (tmp_path / "app.py").write_text("def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a + b\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_app.py").write_text(
        "from app import add, sub\n\ndef test_a():\n    assert add(1, 2) == 3\n\ndef test_s():\n    assert sub(3, 1) == 2\n")

    def bad_repair(**kw):
        (tmp_path / "app.py").write_text("@app.route('/')\ndef add(a, b):\n    return 0\n")
        return False, ["app.py"]

    monkeypatch.setattr(se.fix_engine, "repair", bad_repair)
    for m in ("start_step", "log_error", "finish_step", "resolve_error"):
        monkeypatch.setattr(se.log_store, m, lambda *a, **k: 1)
    import focused_repair
    monkeypatch.setattr(focused_repair, "try_focused_repair", lambda *a, **k: None)
    orch = SubagentOrchestrator.__new__(SubagentOrchestrator)
    orch._best = None
    ok, attempts, err, written = orch._verify_and_fix(str(tmp_path), "brief", "run1", 1, max_attempts=1)
    assert "return a + b" in (tmp_path / "app.py").read_text()
