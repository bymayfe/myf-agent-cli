"""Pipeline kontrol akışı testleri: retry politikası, fix_engine döngü kırıcı, dosya çözümleme."""
import sys
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).parent.parent.resolve()
for _sub in ["", "core", "engines", "agents", "llm", "storage"]:
    _p = str(_HERE / _sub) if _sub else str(_HERE)
    if _p not in sys.path:
        sys.path.insert(0, _p)


# ── Retry politikası ──────────────────────────────────────────────────────
def test_retry_policy_fixed_limit():
    from main import _compute_retry_policy
    p = _compute_retry_policy(3)
    assert p["is_full_autonomy"] is False
    assert p["max_retries"] == 3 and p["qa_retry_limit"] == 3 and p["llm_retries"] == 3
    assert _compute_retry_policy(7)["qa_retry_limit"] == 7
    assert _compute_retry_policy(0)["qa_retry_limit"] == 0


def test_retry_policy_full_autonomy_capped():
    from main import _compute_retry_policy, settings
    _FULL_AUTONOMY_CAP = int(settings.full_autonomy_cap)
    p = _compute_retry_policy(-1)
    assert p["is_full_autonomy"] is True
    assert p["max_retries"] == _FULL_AUTONOMY_CAP
    assert p["qa_retry_limit"] == _FULL_AUTONOMY_CAP
    assert p["llm_retries"] == 20


# ── MicroFix dosya çözümleme ──────────────────────────────────────────────
def test_resolve_unique_file_ambiguous_returns_none(tmp_path):
    from fix_engine import _resolve_unique_file
    for d in ("pkg_a", "pkg_b"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "__init__.py").write_text("x = 1\n")
    assert _resolve_unique_file(str(tmp_path), "__init__.py") is None


def test_resolve_unique_file_ignores_venv_and_pycache(tmp_path):
    from fix_engine import _resolve_unique_file
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "models.py").write_text("x = 1\n")
    (tmp_path / ".venv" / "lib").mkdir(parents=True)
    (tmp_path / ".venv" / "lib" / "models.py").write_text("y = 2\n")
    (tmp_path / "node_modules" / "m").mkdir(parents=True)
    (tmp_path / "node_modules" / "m" / "models.py").write_text("z = 3\n")
    assert _resolve_unique_file(str(tmp_path), "models.py") == tmp_path / "app" / "models.py"


def test_microfix_ambiguous_file_fails_without_llm(tmp_path):
    from fix_engine import MicroFixEngine
    for d in ("a", "b"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "models.py").write_text("x = 1\n")
    with patch("fix_engine.call_llm") as llm, patch("fix_engine.log_store"):
        ok = MicroFixEngine.run("err", "models.py", str(tmp_path), "m", 2, "r", "s")
    assert ok is False
    llm.assert_not_called()


# ── Loop breaker ──────────────────────────────────────────────────────────
def _engine_at_loop_breaker(sig_log):
    from fix_engine import Fix, compute_error_signature
    eng = Fix()
    eng.reset_state()
    sig = compute_error_signature(sig_log)
    eng.get_stage_for("app.py", sig)
    eng.get_stage_for("app.py", sig)  # repair() 3. çağrıyı LOOP_BREAKER yapar
    return eng


def test_loop_breaker_last_attempt_failure_marks_exhausted(tmp_path):
    from fix_engine import FixStage
    log = "SyntaxError: boom"
    eng = _engine_at_loop_breaker(log)
    calls = []

    def fake_esc(**kw):
        calls.append(kw["error_log"])
        return "raw", ["app.py"]

    with patch("fix_engine.EscalationEngine.run", side_effect=fake_esc), \
         patch("fix_engine.run_code_verification_tests", return_value={"error": "still broken"}), \
         patch("fix_engine.GitGuard"):
        ok, files = eng.repair(log, "app.py", str(tmp_path), {}, "r", "s")
        assert ok is False and files == ["app.py"]
        assert len(calls) == 1 and "LAST RESORT" in calls[0]
        assert eng.is_loop_broken and eng.is_exhausted(log)

        # Tükenmiş imza: LLM tekrar çağrılmaz
        ok2, files2 = eng.repair(log, "app.py", str(tmp_path), {}, "r", "s2")
        assert (ok2, files2) == (False, [])
        assert len(calls) == 1

    eng.reset_state()
    assert not eng.is_exhausted(log)


def test_loop_breaker_last_attempt_success_resets(tmp_path):
    log = "SyntaxError: boom"
    eng = _engine_at_loop_breaker(log)
    with patch("fix_engine.EscalationEngine.run", return_value=("raw", ["app.py"])), \
         patch("fix_engine.run_code_verification_tests", return_value={}), \
         patch("fix_engine.GitGuard"):
        ok, files = eng.repair(log, "app.py", str(tmp_path), {}, "r", "s")
    assert ok is True and files == ["app.py"]
    assert not eng.is_loop_broken and not eng.is_exhausted(log)


# ── run_pipeline: LLM hatası -> partial + checkpoint korunur ───────────────
class _FakeAgent:
    def __init__(self, role):
        self.role_type = role
        self.id = role
        self.display_name = role
        self.model = "m"
        self.system_prompt = "s"
        self.output_brain_section = None
        self.produces_output = role + "_out"


def _run(tmp_path, llm):
    import main
    agents = [_FakeAgent("product_manager"), _FakeAgent("reviewer")]
    with patch("main.load_agents", return_value=agents), \
         patch("main.GitGuard"), patch("main.log_store") as ls, \
         patch("main.list_output_files", return_value=[]), \
         patch("main.build_repomap", return_value=""), \
         patch("main.build_agent_prompt", return_value="p"), \
         patch("main.append_changelog"), patch("main.log_conversation"), \
         patch("main.call_llm", side_effect=llm):
        ls.start_run.return_value = "run-1"
        return main.run_pipeline("brief", project_dir=str(tmp_path))


def test_pipeline_llm_failure_is_partial_and_resumable(tmp_path):
    from main import load_checkpoint

    def llm(agent_name, **kw):
        if agent_name == "product_manager":
            raise RuntimeError("model down")
        return "ok"

    res = _run(tmp_path, llm)
    assert res["status"] == "partial"
    assert res["failed_agents"] == ["product_manager"]
    chk = load_checkpoint(str(tmp_path))
    assert chk is not None and chk["status"] == "partial"
    assert "product_manager" not in chk["completed_roles"]
    assert "reviewer" in chk["completed_roles"]
    assert chk["queue_roles"] == ["product_manager"]


def test_pipeline_success_clears_checkpoint(tmp_path):
    from main import load_checkpoint
    res = _run(tmp_path, lambda agent_name, **kw: "ok")
    assert res["status"] == "success"
    assert load_checkpoint(str(tmp_path)) is None


def test_pipeline_resume_uses_saved_queue(tmp_path):
    """queue_roles varsa completed_roles'taki rol bile yeniden kuyruğa alınmış turda çalışır."""
    import main
    ran = []

    def llm(agent_name, **kw):
        ran.append(agent_name)
        return "ok"

    chk = {"completed_roles": ["product_manager", "reviewer"], "queue_roles": ["product_manager"],
           "retry_count": 1, "context": {}}
    agents = [_FakeAgent("product_manager"), _FakeAgent("reviewer")]
    with patch("main.load_agents", return_value=agents), \
         patch("main.GitGuard"), patch("main.log_store") as ls, \
         patch("main.list_output_files", return_value=[]), \
         patch("main.build_repomap", return_value=""), \
         patch("main.build_agent_prompt", return_value="p"), \
         patch("main.append_changelog"), patch("main.log_conversation"), \
         patch("main.call_llm", side_effect=llm):
        ls.start_run.return_value = "run-1"
        main.run_pipeline("brief", project_dir=str(tmp_path), resume_checkpoint=chk)
    assert ran == ["product_manager"]


def test_focused_repair_runs_on_real_failure_even_if_context_was_cleared(tmp_path):
    """b27: QA döngüsü durunca last_test_error silinmişti; 6 proje 1 test eksik bitti, odaklı onarım hiç koşmadı."""
    import main
    calls = []
    bad = {"error": "1 failed, 8 passed", "passed": 8, "failed": 1, "errors": 0}
    good = {"error": None, "passed": 9, "failed": 0, "errors": 0}

    def fr(output_dir, brief, result, model=None):
        calls.append(result)
        return good

    agents = [_FakeAgent("product_manager"), _FakeAgent("reviewer")]
    with patch("main.load_agents", return_value=agents), \
         patch("main.GitGuard"), patch("main.log_store") as ls, \
         patch("main.list_output_files", return_value=["calc.py", "tests/test_calc.py"]), \
         patch("main.build_repomap", return_value=""), \
         patch("main.build_agent_prompt", return_value="p"), \
         patch("main.append_changelog"), patch("main.log_conversation"), \
         patch("main._run_code_verification_tests", return_value=bad), \
         patch("focused_repair.try_focused_repair", side_effect=fr), \
         patch("main.call_llm", side_effect=lambda agent_name, **kw: "ok"):
        ls.start_run.return_value = "run-1"
        res = main.run_pipeline("brief", project_dir=str(tmp_path))
    assert calls and calls[0] is bad
    assert res["status"] == "success"
