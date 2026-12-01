"""Proje venv'i + bagimlilik politikasi testleri (subprocess mock'lu, cevrimdisi)."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for d in ("core", "engines", "agents", "llm", "storage"):
    sys.path.insert(0, str(ROOT / d))
sys.path.insert(0, str(ROOT))

import test_runner as tr  # noqa: E402


class FakeRun:
    """subprocess.run yerine: komutlari kaydeder, pip install icin yapilandirilabilir sonuc verir."""
    def __init__(self, pip_results=None):
        self.calls = []
        self.pip_results = list(pip_results or [])

    def __call__(self, args, **kw):
        self.calls.append(list(args))
        if "venv" in args and "-m" in args:
            vpy = tr._venv_python_path(Path(args[-1]).parent)
            vpy.parent.mkdir(parents=True, exist_ok=True)
            vpy.write_text("")
            return subprocess.CompletedProcess(args, 0, "", "")
        if "pip" in args:
            rc, err = self.pip_results.pop(0) if self.pip_results else (0, "")
            return subprocess.CompletedProcess(args, rc, "", err)
        return subprocess.CompletedProcess(args, 0, "ok", "")

    def pip_calls(self):
        return [c for c in self.calls if "pip" in c]


@pytest.fixture
def allow(monkeypatch):
    from permission_manager import permission_manager
    monkeypatch.setattr(permission_manager, "check_permission", lambda *a, **k: True)


def _project(tmp_path, req):
    (tmp_path / "app.py").write_text("print('hi')\n")
    (tmp_path / "requirements.txt").write_text(req)
    return tmp_path


def test_relax_pin():
    assert tr._relax_pin("fastapi==0.115.6") == "fastapi"
    assert tr._relax_pin("uvicorn[standard]==0.32.1") == "uvicorn[standard]"
    assert tr._relax_pin("a<=2.0") == "a"
    assert tr._relax_pin("b~=1.4") == "b"
    assert tr._relax_pin("c>=1.0") == "c>=1.0"
    assert tr._relax_pin("d==1.0; python_version<'3.12'") == "d ; python_version<'3.12'"


def test_install_targets_project_venv_not_sys_executable(tmp_path, monkeypatch, allow):
    _project(tmp_path, "fastapi==0.115.6\n")
    fake = FakeRun()
    monkeypatch.setattr(tr.subprocess, "run", fake)
    tr.CodeVerifier.run_tests(str(tmp_path))
    vpy = str(tr._venv_python_path(tmp_path))
    pips = fake.pip_calls()
    assert pips and all(c[0] == vpy for c in pips)
    assert not any(c[0] == sys.executable and "pip" in c for c in fake.calls)


def test_relaxed_retry_args(tmp_path, monkeypatch):
    fake = FakeRun([(1, "boom"), (0, "")])
    monkeypatch.setattr(tr.subprocess, "run", fake)
    err = tr._install_requirements("py", tmp_path, ["fastapi==0.115.6", "uvicorn[standard]==0.32.1"], "h1")
    assert err is None
    assert fake.pip_calls()[0][-2:] == ["fastapi==0.115.6", "uvicorn[standard]==0.32.1"]
    assert fake.pip_calls()[1][-2:] == ["fastapi", "uvicorn[standard]"]
    st = json.loads((tmp_path / ".myfcli" / "deps_state.json").read_text())
    assert st["hash"] == "h1" and st["status"] == "ok"


def test_failed_state_same_hash_not_retried_and_reports_dependency(tmp_path, monkeypatch, allow):
    req = "pydantic==2.10.4\n"
    _project(tmp_path, req)
    h = hashlib.sha256(req.encode()).hexdigest()
    (tmp_path / ".myfcli").mkdir()
    (tmp_path / ".myfcli" / "deps_state.json").write_text(
        json.dumps({"hash": h, "status": "failed", "error_tail": "Failed building wheel for pydantic-core"}))
    fake = FakeRun()
    monkeypatch.setattr(tr.subprocess, "run", fake)
    res = tr.CodeVerifier.run_tests(str(tmp_path))
    assert fake.pip_calls() == []
    assert res["error_type"] == "dependency"
    assert res["file"] == "requirements.txt"
    assert "pydantic-core" in res["error"] and "sürüm sabitlerini kaldır" in res["error"]


def test_changed_hash_retries(tmp_path, monkeypatch, allow):
    _project(tmp_path, "pydantic\n")
    (tmp_path / ".myfcli").mkdir()
    (tmp_path / ".myfcli" / "deps_state.json").write_text(
        json.dumps({"hash": "eski", "status": "failed", "error_tail": "x"}))
    fake = FakeRun()
    monkeypatch.setattr(tr.subprocess, "run", fake)
    res = tr.CodeVerifier.run_tests(str(tmp_path))
    assert fake.pip_calls()
    assert res["error_type"] != "dependency"
    st = json.loads((tmp_path / ".myfcli" / "deps_state.json").read_text())
    assert st["status"] == "ok" and st["hash"] != "eski"


def test_ok_state_skips_install(tmp_path, monkeypatch, allow):
    req = "pydantic\n"
    _project(tmp_path, req)
    h = hashlib.sha256(req.encode()).hexdigest()
    (tmp_path / ".myfcli").mkdir()
    (tmp_path / ".myfcli" / "deps_state.json").write_text(
        json.dumps({"hash": h, "status": "ok", "error_tail": ""}))
    fake = FakeRun()
    monkeypatch.setattr(tr.subprocess, "run", fake)
    tr.CodeVerifier.run_tests(str(tmp_path))
    assert fake.pip_calls() == []


def test_pip_timeout_is_failure(tmp_path, monkeypatch):
    def boom(args, **kw):
        raise subprocess.TimeoutExpired(args, 300)
    monkeypatch.setattr(tr.subprocess, "run", boom)
    err = tr._install_requirements("py", tmp_path, ["a==1"], "h")
    assert "zaman asimi" in err


def test_real_venv_created(tmp_path):
    """Gercek venv olusturma (ag gerektirmez; pip kurulumu yapilmaz)."""
    vpy, err = tr._ensure_project_venv(tmp_path)
    assert vpy and Path(vpy).exists(), err
