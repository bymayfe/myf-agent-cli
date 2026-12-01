"""GitGuard gölge depo izolasyonu: checkpoint/rollback üst repoya dokunmamalı."""
import os
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
for _d in ("core", "engines", "agents", "llm", "storage"):
    sys.path.insert(0, str(_ROOT / _d))

from git_guard import GitGuard  # noqa: E402


def _git(cwd, *args):
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd, capture_output=True, text=True, check=True,
    ).stdout


def test_checkpoint_does_not_touch_parent_repo(tmp_path):
    outer = tmp_path / "outer"
    outer.mkdir()
    _git(outer, "init", "-q")
    (outer / "user_work.txt").write_text("keep\n")
    _git(outer, "add", "user_work.txt")
    _git(outer, "commit", "-qm", "init")
    (outer / "user_work.txt").write_text("keep\ndirty\n")  # kullanıcının commit'lenmemiş işi

    proj = outer / "proj"
    proj.mkdir()
    (proj / "a.py").write_text("x")

    g = GitGuard(project_dir=proj)
    c1 = g.checkpoint("s1", "developer")
    (proj / "b.py").write_text("y")
    g.checkpoint("s2", "developer")
    assert g.rollback(c1) is True

    # Proje geri alındı
    assert not (proj / "b.py").exists()
    # Üst repo: yeni commit yok, kullanıcının değişikliği duruyor
    assert _git(outer, "log", "--format=%s").split("\n")[0] == "init"
    assert len(_git(outer, "log", "--format=%s").strip().splitlines()) == 1
    assert (outer / "user_work.txt").read_text() == "keep\ndirty\n"
    # .myfcli üst repoda görünmüyor
    assert ".myfcli" not in _git(outer, "status", "--porcelain", "-uall")


def test_project_own_repo_history_untouched(tmp_path):
    _git(tmp_path, "init", "-q")
    (tmp_path / "a.py").write_text("x")
    _git(tmp_path, "add", "a.py")
    _git(tmp_path, "commit", "-qm", "user commit")

    (tmp_path / "a.py").write_text("changed by agent")
    GitGuard(project_dir=tmp_path).checkpoint("dev", "developer")

    log = _git(tmp_path, "log", "--format=%s").strip().splitlines()
    assert log == ["user commit"]
    assert (tmp_path / ".myfcli" / "shadow.git" / "HEAD").is_file()
