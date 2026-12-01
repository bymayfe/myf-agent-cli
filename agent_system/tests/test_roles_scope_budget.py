"""Rol kısıtı, yeniden deneme kapsamı, pytest-karar, tek döngü kontrolcüsü ve koşu bütçesi testleri."""
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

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


@pytest.fixture
def proj(tmp_path):
    import brain
    from config import set_output_dir
    set_output_dir(str(tmp_path))
    brain.reset_write_failures()
    brain.set_edit_scope(None)
    yield tmp_path
    brain.set_edit_scope(None)
    brain.reset_write_failures()


# ── rol kısıtı ────────────────────────────────────────────────────────────
def test_developer_cannot_write_tests(proj):
    import brain
    assert brain.write_output_file("tests/test_x.py", "def test_a():\n    pass\n", agent_role="developer") is False
    assert brain.get_write_failures()[-1]["reason"] == "role_forbidden"
    assert not (proj / "tests" / "test_x.py").exists()
    assert brain.write_output_file("app.py", "x = 1\n", agent_role="developer") is True


def test_qa_cannot_write_app_but_can_write_tests(proj):
    import brain
    assert brain.write_output_file("app.py", "x = 1\n", agent_role="qa_tester") is False
    assert brain.get_write_failures()[-1]["reason"] == "role_forbidden"
    assert brain.write_output_file("tests/conftest.py", "import pytest\n", agent_role="qa_tester") is True


def test_fix_engine_test_exception_is_narrow(proj):
    import brain
    from fix_engine import fixable_test_files
    (proj / "tests").mkdir()
    (proj / "tests" / "test_x.py").write_text("from app import nothing\n")
    (proj / "app.py").write_text("x = 1\n")
    tb_test = 'Traceback:\n  File "tests/test_x.py", line 1, in <module>\nImportError: cannot import name'
    tb_app = 'Traceback:\n  File "tests/test_x.py", line 3, in t\n  File "app.py", line 2, in f\nImportError: boom'
    tb_assert = 'File "tests/test_x.py", line 3\nAssertionError: 1 != 2'
    assert fixable_test_files(tb_test, str(proj)) == {"tests/test_x.py"}
    assert fixable_test_files(tb_app, str(proj)) == set()      # en içteki çerçeve uygulama kodu
    assert fixable_test_files(tb_assert, str(proj)) == set()   # import/sentaks değil
    # izinsiz yazım reddedilir, izinli yazılır
    assert brain.write_output_file("tests/test_x.py", "x = 1\n", agent_role="fix_engine") is False
    assert brain.write_output_file("tests/test_x.py", "x = 1\n", agent_role="fix_engine",
                                   allow_paths={"tests/test_x.py"}) is True


def test_role_forbidden_feedback_explains():
    from main import build_write_feedback
    msg = build_write_feedback([{"file": "tests/a.py", "reason": "role_forbidden", "detail": "x"}], ".")
    assert "role" in msg.lower() and "tests/a.py" in msg


# ── yeniden deneme kapsamı ────────────────────────────────────────────────
def test_retry_scope_rejects_out_of_scope_write(proj):
    import brain
    (proj / "a.py").write_text("a = 1\n")
    (proj / "b.py").write_text("b = 1\n")
    brain.set_edit_scope(["a.py"], allow_new=False)
    assert brain.write_output_file("b.py", "b = 2\n", agent_role="developer") is False
    assert brain.get_write_failures()[-1]["reason"] == "out_of_scope"
    assert (proj / "b.py").read_text() == "b = 1\n"
    assert brain.write_output_file("a.py", "a = 2\n", agent_role="developer") is True
    # yeni dosya: yalnızca allow_new ile
    assert brain.write_output_file("c.py", "c = 1\n", agent_role="developer") is False
    brain.set_edit_scope(["a.py"], allow_new=True)
    assert brain.write_output_file("c.py", "c = 1\n", agent_role="developer") is True


def test_compute_edit_scope_excludes_tests_and_flags_missing_module(proj):
    from main import compute_edit_scope
    (proj / "tests").mkdir()
    (proj / "tests" / "test_x.py").write_text("x = 1\n")
    (proj / "svc.py").write_text("x = 1\n")
    err = ('File "tests/test_x.py", line 3, in t\nFile "svc.py", line 2, in f\n'
           "ModuleNotFoundError: No module named 'zzz'")
    files, allow_new = compute_edit_scope(err, str(proj))
    assert "svc.py" in files and "tests/test_x.py" not in files and allow_new
    files, allow_new = compute_edit_scope('File "svc.py", line 2\nAssertionError', str(proj))
    assert files == ["svc.py"] and not allow_new
    assert compute_edit_scope("no frames here", str(proj)) == (None, False)


# ── QA metni / Bulgular ───────────────────────────────────────────────────
def test_extract_qa_findings_strips_code_and_other_sections():
    from main import extract_qa_findings
    raw = ("## Test Plan\nplan\n```python\n# FILE: tests/t.py\nx=1\n```\n"
           "## Bulgular\n- login bozuk\n```\ncode\n```\n- kayit eksik\n## STATUS: FAILED\n")
    out = extract_qa_findings(raw)
    assert "login bozuk" in out and "kayit eksik" in out
    assert "code" not in out and "plan" not in out and "STATUS" not in out
    assert extract_qa_findings("no sections") == ""


def test_summarize_pytest_failures():
    from main import summarize_pytest_failures
    err = "FAILED tests/t.py::test_a - assert 1 == 2\nE   assert 1 == 2\n1 failed, 2 passed in 0.1s"
    out = summarize_pytest_failures(err)
    assert "tests/t.py::test_a" in out and "assert 1 == 2" in out and "2 passed" in out


# ── ProgressTracker: EN İYİYE karşı ───────────────────────────────────────
def _c(p, f=0, e=0):
    return {"passed": p, "failed": f, "errors": e}


def test_tracker_fluctuation_is_not_progress():
    from main import ProgressTracker
    t = ProgressTracker(strategy_after=99, stop_after=99)
    assert t.observe("E: 1", counts=_c(3, 5))["progress"]            # taban
    assert t.observe("E: 2", counts=_c(5, 3))["progress"]            # en iyi
    assert not t.observe("E: 3", counts=_c(2, 6))["progress"]        # geriledi
    assert not t.observe("E: 4", counts=_c(5, 3))["progress"]        # toparlandı ama en iyi değil
    assert t.observe("E: 5", counts=_c(6, 2))["progress"]            # gerçek ilerleme


def test_tracker_strategy_failure_does_not_consume_strategy():
    from main import ProgressTracker
    t = ProgressTracker(strategy_after=2, stop_after=50, stuck_limit=99)
    t.observe("E: x1")
    t.observe("E: x1")
    r = t.observe("E: x1")
    assert r["action"] == "strategy" and not t.strategy_changed
    t.note_strategy_failure()
    assert t.observe("E: x1")["action"] == "strategy" and not t.strategy_changed
    t.note_strategy_failure()
    assert t.observe("E: x1")["action"] == "stop"


def test_tracker_exhausted_stops_without_progress():
    from main import ProgressTracker
    t = ProgressTracker()
    t.observe("E: a")
    assert t.observe("E: a", exhausted=True)["action"] == "stop"


# ── bütçe ─────────────────────────────────────────────────────────────────
def test_run_budget_calls_and_minutes():
    from run_budget import RunBudget, BudgetExceeded
    b = RunBudget()
    b.charge()  # start edilmediyse limit yok
    b.start(max_calls=2, max_minutes=45)
    b.charge(); b.charge()
    with pytest.raises(BudgetExceeded):
        b.charge()
    assert "çağrı" in b.exceeded()
    b.start(max_calls=100, max_minutes=1)
    b._t0 -= 61
    assert "süre" in b.exceeded()
    with pytest.raises(BudgetExceeded):
        b.charge()


# ── pipeline entegrasyonu ─────────────────────────────────────────────────
def _run(tmp_path, llm, verify, agents=("developer", "qa_tester"), extra_patches=(), max_retries=100):
    import main
    from config import set_output_dir
    set_output_dir(str(tmp_path))
    ags = [_Agent(r) for r in agents]
    from contextlib import ExitStack
    with ExitStack() as st:
        for target, kw in [("main.load_agents", dict(return_value=ags)), ("main.GitGuard", {}),
                           ("main.build_repomap", dict(return_value="")),
                           ("main.build_agent_prompt", dict(return_value="p")),
                           ("main.append_changelog", {}), ("main.log_conversation", {}),
                           ("main.call_llm", dict(side_effect=llm)), ("main.laya_engine", dict(new=None)),
                           ("main._run_code_verification_tests", dict(side_effect=verify))]:
            st.enter_context(patch(target, **kw))
        ls = st.enter_context(patch("main.log_store"))
        ls.start_run.return_value = "run-1"
        for ep in extra_patches:
            st.enter_context(ep)
        return main.run_pipeline("brief", project_dir=str(tmp_path), max_retries=max_retries)


def test_qa_pass_decided_by_pytest_not_text(tmp_path):
    calls = {"dev": 0}

    def llm(agent_name, **kw):
        if agent_name == "developer":
            calls["dev"] += 1
            return "```python\n# FILE: app.py\nx = 1\n```"
        return "## Bulgular\n- hata var\n## STATUS: FAILED"

    res = _run(tmp_path, llm, lambda d: {"error": None})
    assert res["status"] == "success" and calls["dev"] == 1


def test_missing_status_line_is_not_failure(tmp_path):
    def llm(agent_name, **kw):
        return "```python\n# FILE: app.py\nx = 1\n```" if agent_name == "developer" else "all good"
    assert _run(tmp_path, llm, lambda d: {"error": None})["status"] == "success"


def test_developer_gets_bulgular_only_and_scope(tmp_path):
    import main
    (tmp_path / "app.py").write_text("x = 1\n")
    seen = []
    n = {"dev": 0}

    def llm(agent_name, **kw):
        if agent_name == "developer":
            n["dev"] += 1
            return "```python\n# FILE: app.py\nx = %d\n```" % (n["dev"] + 1)
        return ("## Test Plan\nSECRET_PLAN\n## Bulgular\n- finding-one\n"
                "```python\n# FILE: tests/t.py\nCODEBLOCK\n```\n## STATUS: FAILED")

    state = {"i": 0}

    def verify(d):
        state["i"] += 1
        if state["i"] <= 2:
            return {"error": 'File "app.py", line 1\nFAILED tests/t.py::test_a - boom\n1 failed, 0 passed in 0.1s',
                    "error_type": "runtime", "passed": 0, "failed": 1, "errors": 0}
        return {"error": None}

    def bap(agent, context, files):
        if agent.role_type == "developer":
            seen.append(context.get("QA_FEEDBACK", ""))
        return "p"

    res = _run(tmp_path, llm, verify, extra_patches=[patch("main.build_agent_prompt", side_effect=bap)])
    fb = [x for x in seen if x][0]
    assert "finding-one" in fb and "SECRET_PLAN" not in fb and "CODEBLOCK" not in fb
    assert "tests/t.py::test_a" in fb and "EDITABLE FILES" in fb and "app.py" in fb
    assert res["status"] == "success"


def test_dev_step_verifications_are_observed(tmp_path):
    import main
    obs = []

    class Rec(main.ProgressTracker):
        def observe(self, error, counts=None, exhausted=False):
            obs.append(error)
            return super().observe(error, counts, exhausted)

    def llm(agent_name, **kw):
        return "```python\n# FILE: app.py\nx = 1\n```" if agent_name == "developer" else "ok"

    _run(tmp_path, llm, lambda d: {"error": None}, extra_patches=[patch("main.ProgressTracker", Rec)])
    # developer doğrulaması + QA doğrulaması (QA dosya yazmadığı için QA'da çift sayılmaz) -> en az 1 gözlem
    assert len(obs) == 1


def test_dev_and_qa_observations_both_counted_when_qa_writes(tmp_path):
    import main
    obs = []

    class Rec(main.ProgressTracker):
        def observe(self, error, counts=None, exhausted=False):
            obs.append(error)
            return super().observe(error, counts, exhausted)

    def llm(agent_name, **kw):
        if agent_name == "developer":
            return "```python\n# FILE: app.py\nx = 1\n```"
        return "```python\n# FILE: tests/test_a.py\ndef test_a():\n    pass\n```"

    _run(tmp_path, llm, lambda d: {"error": None}, extra_patches=[patch("main.ProgressTracker", Rec)])
    assert len(obs) == 2


def test_llm_call_budget_stops_partial(tmp_path, monkeypatch):
    import main
    monkeypatch.setattr(main.settings, "max_llm_calls_per_run", 4, raising=False)
    calls = []
    n = {"i": 0}

    def llm(agent_name, **kw):
        calls.append(agent_name)
        n["i"] += 1
        return "```python\n# FILE: app.py\nx = %d\n```" % n["i"] if agent_name == "developer" else "x"

    k = {"i": 0}

    def verify(d):
        k["i"] += 1
        return {"error": f"AssertionError: unique {k['i']}", "error_type": "runtime"}

    res = _run(tmp_path, llm, verify)
    assert res["status"] == "partial" and len(calls) <= 4
    assert "bütçe" in res["progress_summary"]


def test_minutes_budget_stops_partial(tmp_path, monkeypatch):
    import main
    monkeypatch.setattr(main.settings, "max_run_minutes", 1, raising=False)
    from run_budget import run_budget

    def llm(agent_name, **kw):
        run_budget._t0 -= 120   # süre aşıldı
        return "```python\n# FILE: app.py\nx = 1\n```" if agent_name == "developer" else "x"

    res = _run(tmp_path, llm, lambda d: {"error": "AssertionError: x", "error_type": "runtime"})
    assert res["status"] == "partial" and "süre" in res["progress_summary"]


def test_stop_applied_without_real_crash(tmp_path):
    """Testler geçiyor ama mimari dosya hiç yazılmıyor: tracker durdurmalı (eskiden sadece has_real_crash'te)."""
    dev = []

    def llm(agent_name, **kw):
        if agent_name == "developer":
            dev.append(1)
            return "```python\n# FILE: app.py\nx = 1\n```"
        return "ok"

    res = _run(tmp_path, llm, lambda d: {"error": None},
               extra_patches=[patch("main.extract_planned_files_from_architecture", return_value=["never_written.py"])])
    assert res["status"] == "partial" and len(dev) < 40 and res["progress_summary"]


def test_strategy_exception_does_not_consume_strategy(tmp_path):
    import main
    k = {"i": 0}

    def llm(agent_name, **kw):
        return "```python\n# FILE: app.py\nx = 1\n```" if agent_name == "developer" else "x"

    def verify(d):
        return {"error": "AssertionError: same", "error_type": "runtime"}

    with patch.object(main.fix_engine, "last_resort_rewrite", side_effect=RuntimeError("x")) as rw:
        res = _run(tmp_path, llm, verify)
    assert res["status"] == "partial"
    assert rw.call_count == 2          # iki başarısız deneme, sonra stop


def test_no_tests_routes_to_qa_not_developer(tmp_path):
    dev, qa = [], []

    def llm(agent_name, **kw):
        if agent_name == "developer":
            dev.append(1)
            return "```python\n# FILE: app.py\nx = 1\n```"
        qa.append(1)
        return "ok"

    def verify(d):
        if len(qa) < 2:
            return {"error": "no tests ran", "error_type": "no_tests"}
        return {"error": None}

    res = _run(tmp_path, llm, verify)
    assert len(dev) == 1 and len(qa) == 2 and res["status"] == "success"


def test_permission_error_does_not_loop(tmp_path):
    dev = []

    def llm(agent_name, **kw):
        if agent_name == "developer":
            dev.append(1)
            return "```python\n# FILE: app.py\nx = 1\n```"
        return "ok"

    res = _run(tmp_path, llm, lambda d: {"error": "izin reddedildi", "error_type": "permission"})
    assert len(dev) == 1 and res["status"] == "partial"


# ── fix_engine ────────────────────────────────────────────────────────────
def test_microfix_prompt_gates_flask_rules_on_stack(tmp_path):
    from fix_engine import MicroFixEngine
    (tmp_path / "a.py").write_text("x = 1\n" * 3)
    seen = {}

    def fake(**kw):
        seen["sys"] = kw["system_prompt"]
        seen["user"] = kw["user_prompt"]
        return "no code"

    with patch("fix_engine.call_llm", side_effect=fake), patch("fix_engine.log_store"):
        MicroFixEngine.run("SyntaxError", "a.py", str(tmp_path), "m", 1, "r", "s")
    assert "FLASK" not in seen["sys"].upper() and "SQLALCHEMY" not in seen["sys"].upper()
    assert "🚨" not in seen["sys"]
    (tmp_path / "requirements.txt").write_text("flask\nflask-sqlalchemy\n")
    with patch("fix_engine.call_llm", side_effect=fake), patch("fix_engine.log_store"):
        MicroFixEngine.run("SyntaxError", "a.py", str(tmp_path), "m", 1, "r", "s")
    assert "FLASK" in seen["sys"].upper()


def test_microfix_notes_truncation(tmp_path):
    from fix_engine import MicroFixEngine
    (tmp_path / "big.py").write_text("x = 1\n" * 3000)
    seen = {}

    def fake(**kw):
        seen["user"] = kw["user_prompt"]
        return "none"

    with patch("fix_engine.call_llm", side_effect=fake), patch("fix_engine.log_store"):
        MicroFixEngine.run("err", "big.py", str(tmp_path), "m", 1, "r", "s")
    assert "truncated" in seen["user"]


def test_escalation_full_file_prompt_for_last_resort(tmp_path):
    from fix_engine import EscalationEngine
    seen = []

    def fake(**kw):
        seen.append(kw["system_prompt"])
        return "none"

    with patch("fix_engine.call_llm", side_effect=fake), patch("fix_engine.log_store"), \
         patch("fix_engine.build_repomap", return_value=""):
        EscalationEngine.run("err", str(tmp_path), "m", {}, "r", "s", full_file=True)
        EscalationEngine.run("err", str(tmp_path), "m", {}, "r", "s")
    assert "COMPLETE, WORKING file" in seen[0] and "Do NOT use SEARCH/REPLACE" in seen[0]
    assert "send ONLY the functions/classes you change" in seen[1]
