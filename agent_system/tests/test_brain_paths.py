"""brain.write_output_file yol normalizasyonu ve proje kapsama kapısı testleri."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for d in ("core", "engines", "agents", "llm", "storage"):
    sys.path.insert(0, str(ROOT / d))

import brain  # noqa: E402


def _setup(monkeypatch, tmp_path):
    monkeypatch.setattr(brain, "get_output_dir", lambda: str(tmp_path))
    monkeypatch.setattr(brain.permission_manager, "check_permission", lambda *a, **k: True)


def test_dotfile_name_preserved(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path)
    assert brain.write_output_file(".env", "A=1\n")
    assert (tmp_path / ".env").exists() and not (tmp_path / "env").exists()
    assert brain.write_output_file("./.github/ci.yml", "x: 1\n")
    assert (tmp_path / ".github" / "ci.yml").exists()


def test_root_file_redirect_only_when_unique(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path)
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "util.py").write_text("old\n")
    brain.write_output_file("util.py", "new = 1\n")
    assert (tmp_path / "a" / "util.py").read_text().startswith("new")
    assert not (tmp_path / "util.py").exists()

    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "helper.py").write_text("1\n")
    (tmp_path / "c").mkdir()
    (tmp_path / "c" / "helper.py").write_text("2\n")
    brain.write_output_file("helper.py", "root = 1\n")
    assert (tmp_path / "helper.py").exists()
    assert (tmp_path / "b" / "helper.py").read_text() == "1\n"


def test_containment_gate_blocks_escape(monkeypatch, tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    _setup(monkeypatch, proj)
    assert brain.write_output_file("../evil.py", "x = 1\n") is False
    assert not (tmp_path / "evil.py").exists()
