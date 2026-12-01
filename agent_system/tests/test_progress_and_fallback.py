"""İlerleme takibi, yama-başarısız geri bildirimi ve tam dosya fallback testleri."""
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


# ── pytest özeti ──────────────────────────────────────────────────────────
def test_parse_pytest_summary():
    from main import parse_pytest_summary
    assert parse_pytest_summary("x\n3 failed, 5 passed, 1 error in 0.20s") == {"passed": 5, "failed": 3, "errors": 1}
    assert parse_pytest_summary("====== 7 passed in 1.2s ======") == {"passed": 7, "failed": 0, "errors": 0}
    assert parse_pytest_summary("Ran 9 tests in 0.1s\n\nFAILED (failures=2, errors=1)") == {"passed": 6, "failed": 2, "errors": 1}
    assert parse_pytest_summary("Traceback: boom") is None


# ── ilerleme tespiti ──────────────────────────────────────────────────────
def _py(p, f, tests=("t1",)):
    fl = "\n".join(f"FAILED tests/x.py::{t} - assert" for t in tests)
    return f"{fl}\n{f} failed, {p} passed in 0.1s"


def test_improving_counts_reset_no_progress():
    from main import ProgressTracker
    t = ProgressTracker()
    t.observe(_py(2, 5, ("a", "b", "c", "d", "e")))
    r = t.observe(_py(2, 5, ("a", "b", "c", "d", "e")))
    assert r["progress"] is False and t.no_progress == 1
    r = t.observe(_py(4, 3, ("a", "b", "c")))
    assert r["progress"] is True and t.no_progress == 0


def test_alternating_errors_accumulate():
    from main import ProgressTracker
    t = ProgressTracker()
    for i in range(8):
        t.observe("ImportError: A" if i % 2 == 0 else "AssertionError: B")
    assert t.no_progress >= 5


def test_nonconsecutive_recurrence_is_stuck():
    from main import ProgressTracker
    t = ProgressTracker()
    acts = [t.observe(e)["action"] for e in ["E: A", "E: B", "E: A", "E: C", "E: A"]]
    assert acts[-1] == "strategy"   # A 3. kez, araya başka hatalar girse de


def test_stop_after_strategy_when_stuck_survives():
    from main import ProgressTracker
    t = ProgressTracker()
    for e in ["E: A", "E: B", "E: A", "E: B"]:
        t.observe(e)
    assert t.observe("E: A")["action"] == "strategy"
    t.mark_strategy_changed()
    assert t.observe("E: A")["action"] == "stop"


# ── döngü partial biter ───────────────────────────────────────────────────
def test_loop_stops_partial_on_no_progress(tmp_path):
    import main
    from config import set_output_dir
    set_output_dir(str(tmp_path))
    errs = iter(["ImportError: A", "AssertionError: B"] * 50)
    dev_calls = []

    def llm(agent_name, **kw):
        if agent_name == "developer":
            dev_calls.append(1)
            return "```python\n# FILE: app.py\nx = %d\n```" % len(dev_calls)
        return "## STATUS: FAILED"

    def verify(_d):
        return {"error": next(errs), "error_type": "runtime"}

    agents = [_Agent("developer"), _Agent("qa_tester")]
    with patch("main.load_agents", return_value=agents), patch("main.GitGuard"), \
         patch("main.log_store") as ls, patch("main.build_repomap", return_value=""), \
         patch("main.build_agent_prompt", return_value="p"), patch("main.append_changelog"), \
         patch("main.log_conversation"), patch("main.call_llm", side_effect=llm), \
         patch("main.laya_engine", None), patch("main._run_code_verification_tests", side_effect=verify), \
         patch.object(main.fix_engine, "last_resort_rewrite", return_value=["app.py"]) as rw:
        ls.start_run.return_value = "run-1"
        res = main.run_pipeline("brief", project_dir=str(tmp_path), max_retries=100)
    assert res["status"] == "partial"
    assert rw.call_count == 1
    assert len(dev_calls) < 15
    assert res["progress_summary"]


# ── yama bulunamadı -> tam dosya geri bildirimi ───────────────────────────
def test_patch_not_found_feedback_and_full_file_accepted(tmp_path):
    import brain
    from config import set_output_dir
    set_output_dir(str(tmp_path))
    (tmp_path / "app.py").write_text("def f():\n    return 1\n\nclass A:\n    pass\n")
    patch_txt = "<<<<<<< SEARCH\nzzz totally different\nqqq\n=======\nx\n>>>>>>> REPLACE"
    brain.reset_write_failures()
    assert brain.write_output_file("app.py", patch_txt) is False
    fails = brain.get_write_failures()
    assert fails[0]["reason"] == "patch_not_found" and fails[0]["file"] == "app.py"

    import main
    fb = main.build_write_feedback(fails, str(tmp_path))
    assert "Do NOT send SEARCH/REPLACE for app.py again" in fb
    assert "COMPLETE file content with the '# FILE: app.py' header" in fb
    assert "def f():" in fb          # güncel içerik

    assert brain.write_output_file("app.py", "def f():\n    return 2\n") is True
    assert "return 2" in (tmp_path / "app.py").read_text()


def test_full_file_only_mode_rejects_patches(tmp_path):
    import brain
    from config import set_output_dir
    set_output_dir(str(tmp_path))
    (tmp_path / "m.py").write_text("a = 1\n")
    brain.set_full_file_only(["m.py"])
    try:
        brain.reset_write_failures()
        ok = brain.write_output_file("m.py", "<<<<<<< SEARCH\na = 1\n=======\na = 2\n>>>>>>> REPLACE")
        assert ok is False and brain.get_write_failures()[0]["reason"] == "full_file_required"
        assert brain.write_output_file("m.py", "a = 3\n") is True
    finally:
        brain.clear_full_file_only()


def test_full_file_syntax_error_rejected_with_reason(tmp_path):
    import brain
    from config import set_output_dir
    set_output_dir(str(tmp_path))
    (tmp_path / "ok.py").write_text("x = 1\n")
    brain.reset_write_failures()
    assert brain.write_output_file("ok.py", "def broken(:\n    pass\n") is False
    f = brain.get_write_failures()[0]
    assert f["reason"] == "syntax_guard" and f["src_line"] == "def broken(:"
    assert (tmp_path / "ok.py").read_text() == "x = 1\n"
    import main
    assert "SyntaxError" in main.build_write_feedback([f], str(tmp_path))


# ── dependency yönlendirmesi ──────────────────────────────────────────────
def test_dependency_error_routes_to_requirements_only(tmp_path):
    import main
    from config import set_output_dir
    set_output_dir(str(tmp_path))
    (tmp_path / "requirements.txt").write_text("flask==0.0.1\n")
    calls = {"n": 0}

    def llm(agent_name, **kw):
        calls["n"] += 1
        return "```python\n# FILE: app.py\nx = 1\n```"

    def verify(_d):
        return {"error": "pip: no matching distribution", "error_type": "dependency", "file": "requirements.txt"}

    ctx_seen = {}
    real = main.build_dependency_feedback

    def spy(d, e):
        out = real(d, e)
        ctx_seen["fb"] = out
        return out

    with patch("main.load_agents", return_value=[_Agent("developer")]), patch("main.GitGuard"), \
         patch("main.log_store") as ls, patch("main.build_repomap", return_value=""), \
         patch("main.build_agent_prompt", return_value="p"), patch("main.append_changelog"), \
         patch("main.log_conversation"), patch("main.call_llm", side_effect=llm), \
         patch("main._run_code_verification_tests", side_effect=verify), \
         patch.object(main.fix_engine, "repair") as repair, \
         patch("main.build_dependency_feedback", side_effect=spy):
        ls.start_run.return_value = "run-1"
        main.run_pipeline("brief", project_dir=str(tmp_path))
    repair.assert_not_called()
    assert "ONLY requirements.txt" in ctx_seen["fb"] and "flask==0.0.1" in ctx_seen["fb"]
    assert "# FILE: requirements.txt" in ctx_seen["fb"]


# ── developer-adımı gözlemi: stop / strategy gerçekten uygulanır ──────────
def _run_scripted(tmp_path, script):
    """Developer+QA koşusu; ProgressTracker eylemi `script(tracker)` belirler. (res, emitted, rewrite_mock)"""
    import main
    from config import set_output_dir
    set_output_dir(str(tmp_path))
    emitted = []

    class _T(main.ProgressTracker):
        def _observe(self, error, counts=None, exhausted=False):
            self.turns += 1
            self.last_result = {"progress": False, "no_progress": 1, "action": script(self), "counts": counts}
            return self.last_result

        def emit(self, res, action=None):
            if action is not None:
                res["action"] = action
            emitted.append(res["action"])

    n = []

    def llm(agent_name, **kw):
        if agent_name == "developer":
            n.append(1)
            return "```python\n# FILE: app.py\nx = %d\n```" % len(n)
        return "## STATUS: FAILED"

    agents = [_Agent("developer"), _Agent("qa_tester")]
    with patch("main.load_agents", return_value=agents), patch("main.GitGuard"), \
         patch("main.log_store") as ls, patch("main.build_repomap", return_value=""), \
         patch("main.build_agent_prompt", return_value="p"), patch("main.append_changelog"), \
         patch("main.log_conversation"), patch("main.call_llm", side_effect=llm), \
         patch("main.ProgressTracker", _T), \
         patch("main.laya_engine", None), \
         patch("main._run_code_verification_tests",
               return_value={"error": "AssertionError: boom", "error_type": "runtime"}), \
         patch.object(main.fix_engine, "last_resort_rewrite", return_value=["app.py"]) as rw:
        ls.start_run.return_value = "run-1"
        res = main.run_pipeline("brief", project_dir=str(tmp_path), max_retries=100)
    return res, emitted, rw, n


def test_dev_step_stop_ends_run_partial(tmp_path):
    res, emitted, rw, n = _run_scripted(tmp_path, lambda t: "stop")
    assert res["status"] == "partial"
    assert res["progress_summary"] is not None
    assert len(n) == 1                 # QA sonrası developer'a döngü kurulmadı
    assert emitted[0] == "stop"
    assert rw.call_count == 0


def test_strategy_runs_once_across_dev_and_qa(tmp_path):
    res, emitted, rw, n = _run_scripted(
        tmp_path, lambda t: "stop" if t.turns > 4 else ("continue" if t.strategy_changed else "strategy"))
    assert rw.call_count == 1
    assert emitted.count("strategy") == 1
    assert res["status"] == "partial"


def test_progress_emit_reflects_action_taken():
    import main
    t = main.ProgressTracker()
    t.defer_emit = True
    with patch("event_bus.current", return_value=object()), patch("event_bus.emit") as em:
        r = t.observe("ImportError: A")
    assert not em.called and t.defer_emit is False
    seen = []
    with patch("event_bus.current", return_value=object()), patch("event_bus.emit", side_effect=lambda *a, **k: seen.append(k)):
        t.emit(r, "continue")
    assert seen and seen[0]["action"] == "continue"


def test_more_passing_tests_with_more_failures_is_not_progress():
    """QA test ekledikçe geçen sayı artar ama başarısızlar da artar: ilerleme değil (dep4on_pyyamlcfg)."""
    from main import ProgressTracker
    t = ProgressTracker(strategy_after=4, stop_after=8)
    t.observe("E fail", {"passed": 17, "failed": 1, "errors": 0})
    r = t.observe("E fail", {"passed": 22, "failed": 8, "errors": 0})
    assert r["progress"] is False and r["no_progress"] == 1
    r = t.observe("E fail", {"passed": 24, "failed": 25, "errors": 0})
    assert r["progress"] is False and r["no_progress"] == 2
    assert t.observe("E fail", {"passed": 18, "failed": 0, "errors": 0})["progress"] is True


def test_fewer_failures_by_deleting_tests_is_not_progress():
    from main import ProgressTracker
    t = ProgressTracker(strategy_after=4, stop_after=8)
    t.observe("E fail", {"passed": 10, "failed": 3, "errors": 0})
    assert t.observe("E fail", {"passed": 6, "failed": 1, "errors": 0})["progress"] is False
