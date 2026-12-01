"""/temizle: sohbeti silinmiş (d1) ama dosyaları kalan projeler."""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
for _d in ("core", "engines", "agents", "llm", "storage"):
    sys.path.insert(0, str(_ROOT / _d))

from session_manager import session_manager  # noqa: E402


def _make_project(base: Path, name: str) -> Path:
    p = base / name
    (p / ".myfcli").mkdir(parents=True)
    (p / "app.py").write_text("print(1)\n")
    return p


def test_d1_then_cleanup_external_project(tmp_path):
    ext = _make_project(tmp_path / "work" / "deep", "proj_ext")
    assert session_manager.delete_session(str(ext), delete_files=False)
    assert ext.exists() and (ext / ".deleted_session").exists()

    found = {it["path"] for it in session_manager.list_orphaned_projects()}
    assert ext.resolve() in found

    assert session_manager.purge_orphaned_project(ext) is True
    assert not ext.exists()
    assert ext.resolve() not in {it["path"] for it in session_manager.list_orphaned_projects()}


def test_purge_refuses_without_marker(tmp_path):
    p = _make_project(tmp_path / "a" / "b", "live")
    assert session_manager.purge_orphaned_project(p) is False
    assert p.exists()


def test_purge_refuses_dangerous_paths(tmp_path):
    home = Path.home()
    assert session_manager._is_safe_to_rmtree(home) is False
    assert session_manager._is_safe_to_rmtree(Path("/")) is False
