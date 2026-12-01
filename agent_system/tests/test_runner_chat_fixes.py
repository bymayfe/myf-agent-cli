"""test_runner yanlis-gecis duzeltmeleri ve chat.py (/cd, banner, plan isaretcisi) testleri."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for d in ("core", "engines", "agents", "llm", "storage"):
    sys.path.insert(0, str(ROOT / d))
sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
import test_runner  # noqa: E402
from test_runner import CodeVerifier, _parse_pytest_counts  # noqa: E402


class _PermAllow:
    def check_permission(self, *a, **k):
        return True


class _PermDeny:
    def check_permission(self, *a, **k):
        return False


def _patch_perm(monkeypatch, perm):
    import permission_manager as pm
    monkeypatch.setattr(pm, "permission_manager", perm)


def test_counts_parser():
    assert _parse_pytest_counts("=== 2 failed, 3 passed, 1 error in 0.10s ===") == {"passed": 3, "failed": 2, "errors": 1}
    assert _parse_pytest_counts("3 passed in 0.01s") == {"passed": 3, "failed": 0, "errors": 0}
    assert _parse_pytest_counts("garbage") == {"passed": None, "failed": None, "errors": None}


def test_python_permission_denied_has_type(tmp_path, monkeypatch):
    (tmp_path / "main.py").write_text("print(1)\n")
    _patch_perm(monkeypatch, _PermDeny())
    r = CodeVerifier.run_tests(str(tmp_path))
    assert r["error"] and r["error_type"] == "permission"


def test_python_timeout_without_ready_is_failure(tmp_path, monkeypatch):
    (tmp_path / "main.py").write_text("while True: pass\n")
    _patch_perm(monkeypatch, _PermAllow())

    def fake_run(args, **kw):
        if "py_compile" in args or "-c" in args:
            return subprocess.CompletedProcess(args, 0, "", "")
        raise subprocess.TimeoutExpired(args, 20, output=b"", stderr=b"")
    monkeypatch.setattr(test_runner.subprocess, "run", fake_run)
    r = CodeVerifier.run_tests(str(tmp_path))
    assert r["error"] and r["error_type"] == "timeout"


def test_python_timeout_with_ready_is_pass(tmp_path, monkeypatch):
    (tmp_path / "main.py").write_text("print(1)\n")
    _patch_perm(monkeypatch, _PermAllow())

    def fake_run(args, **kw):
        if "py_compile" in args or "-c" in args:
            return subprocess.CompletedProcess(args, 0, "", "")
        raise subprocess.TimeoutExpired(args, 20, output=b"Uvicorn running on http://0.0.0.0:8000", stderr=b"")
    monkeypatch.setattr(test_runner.subprocess, "run", fake_run)
    r = CodeVerifier.run_tests(str(tmp_path))
    assert r["error"] is None


def test_pytest_exit5_with_tests_is_failure(tmp_path, monkeypatch):
    (tmp_path / "app.py").write_text("x = 1\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("x = 1\n")
    _patch_perm(monkeypatch, _PermAllow())
    monkeypatch.setattr(test_runner, "_ensure_project_venv", lambda p: (sys.executable, ""))

    def fake_run(args, **kw):
        if "pytest" in args and "-m" in args:
            return subprocess.CompletedProcess(args, 5, "no tests ran in 0.01s\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(test_runner.subprocess, "run", fake_run)
    r = CodeVerifier.run_tests(str(tmp_path))
    assert r["error_type"] == "no_tests" and r["error"]


def test_pytest_counts_in_result(tmp_path, monkeypatch):
    (tmp_path / "app.py").write_text("x = 1\n")
    (tmp_path / "test_a.py").write_text("def test_ok():\n    assert True\n")
    _patch_perm(monkeypatch, _PermAllow())
    monkeypatch.setattr(test_runner, "_ensure_project_venv", lambda p: (sys.executable, ""))
    r = CodeVerifier.run_tests(str(tmp_path))
    assert r["passed"] == 1 and r["failed"] == 0 and r["errors"] == 0


def test_node_npm_test_timeout_is_failure(tmp_path, monkeypatch):
    (tmp_path / "package.json").write_text('{"scripts": {"test": "jest"}}')
    (tmp_path / "node_modules").mkdir()
    _patch_perm(monkeypatch, _PermAllow())

    def fake_run(args, **kw):
        raise subprocess.TimeoutExpired(args, 60)
    monkeypatch.setattr(test_runner.subprocess, "run", fake_run)
    r = CodeVerifier.run_node_ts_tests(str(tmp_path))
    assert r["error"] and r["error_type"] == "timeout"


# ── chat.py ──
import chat  # noqa: E402


def test_banner_hint_per_mode():
    assert "Mod 1" in chat.mode_hint("sequential") and "Mod 3" not in chat.mode_hint("sequential")
    assert "Mod 2" in chat.mode_hint("subagent")
    assert "Mod 3" in chat.mode_hint("interactive")


def test_strip_plan_markers():
    t = "a\n<<PLAN>>\nplan\n<<END_PLAN>>\nb\n"
    assert chat.strip_plan_markers(t) == "a\nplan\nb\n"


def test_plan_filter_streaming():
    out = []
    f = chat.PlanMarkerFilter(lambda tok, tt="content": out.append(tok))
    for tok in ["hi\n<<PL", "AN>>\nx <", "<y\n<<END", "_PLAN>>\nend"]:
        f(tok)
    f.flush()
    assert "".join(out) == "hi\nx <<y\nend"


class _FakeSess:
    def __init__(self):
        self.dir = None
        self.title = None

    def set_custom_project_dir(self, p):
        self.dir = Path(p)
        Path(p).mkdir(parents=True, exist_ok=True)

    def set_title(self, t):
        self.title = t


def test_cd_sets_folder(tmp_path):
    s = _FakeSess()
    ok, _ = chat.apply_project_folder(s, tmp_path / "proj")
    assert ok and s.dir == (tmp_path / "proj").resolve() and chat._CD_STATE["folder"] == s.dir


def test_cd_creates_after_confirm(tmp_path, monkeypatch):
    monkeypatch.setattr(chat, "ask", lambda *a, **k: "e")
    s = _FakeSess()
    ok, _ = chat.apply_project_folder(s, tmp_path / "new", confirm_create=True)
    assert ok and (tmp_path / "new").is_dir()
    monkeypatch.setattr(chat, "ask", lambda *a, **k: "h")
    ok, _ = chat.apply_project_folder(s, tmp_path / "other", confirm_create=True)
    assert not ok and not (tmp_path / "other").exists()


@pytest.mark.parametrize("target", [
    "/", str(Path.home()), str(ROOT), str(ROOT.parent), str(ROOT / "core"),
])
def test_cd_refuses_dangerous(target):
    s = _FakeSess()
    ok, _ = chat.apply_project_folder(s, Path(target))
    assert not ok and s.dir is None
