"""sandbox: testler bwrap içinde; yalnızca proje, /tmp ve önbellekler yazılabilir."""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
for _d in ("core", "engines", "agents", "llm", "storage"):
    sys.path.insert(0, str(_ROOT / _d))

import pytest
import sandbox
import test_runner

pytestmark = pytest.mark.skipif(not sandbox.available(), reason="bwrap yok/çalışmıyor")


@pytest.fixture
def on(monkeypatch):
    monkeypatch.delenv("MYF_NO_SANDBOX", raising=False)
    from settings import settings
    monkeypatch.setitem(settings._data, "sandbox_tests", "auto")


def test_wrap_prefix_and_off(on, tmp_path, monkeypatch):
    cmd = sandbox.wrap(["python", "-V"], tmp_path)
    assert cmd[0].endswith("bwrap") and cmd[-2:] == ["python", "-V"] and str(tmp_path.resolve()) in cmd
    assert sandbox.wrap("echo hi", tmp_path) == "echo hi"        # kabuk dizgesi sarılmaz
    from settings import settings
    monkeypatch.setitem(settings._data, "sandbox_tests", "off")
    assert sandbox.wrap(["python", "-V"], tmp_path) == ["python", "-V"]


def test_project_writable_home_readonly(on, tmp_path):
    home_probe = Path.home() / ".myf_sandbox_probe"
    code = ("import pathlib,sys\n"
            "pathlib.Path('inside.txt').write_text('ok')\n"
            f"try:\n    pathlib.Path({str(home_probe)!r}).write_text('x')\n    print('HOME-WRITTEN')\n"
            "except OSError as e:\n    print('HOME-BLOCKED', e.errno)\n")
    r = sandbox.run([sys.executable, "-c", code], cwd=str(tmp_path), capture_output=True, text=True, timeout=60)
    assert "HOME-BLOCKED" in r.stdout, r.stdout + r.stderr
    assert (tmp_path / "inside.txt").read_text() == "ok" and not home_probe.exists()


def test_runner_tests_run_inside_sandbox(on, tmp_path, monkeypatch):
    from permission_manager import permission_manager
    monkeypatch.setattr(permission_manager, "check_permission", lambda *a, **k: True)
    (tmp_path / "test_home.py").write_text(
        "import pathlib, pytest\n\ndef test_tmp(tmp_path):\n    (tmp_path / 'a').write_text('1')\n\n"
        "def test_home():\n    with pytest.raises(OSError):\n"
        "        (pathlib.Path.home() / '.myf_sandbox_probe2').write_text('x')\n")
    r = test_runner.run_code_verification_tests(str(tmp_path))
    assert r["passed"] == 2 and not r.get("failed"), r.get("error")
    assert not (Path.home() / ".myf_sandbox_probe2").exists()
