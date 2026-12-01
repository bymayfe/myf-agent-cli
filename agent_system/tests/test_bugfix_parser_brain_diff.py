"""Fence adı normalizasyonu, üst klasör öneki yönlendirmesi, fuzzy/sentaks koruması testleri."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for d in ("core", "engines", "agents", "llm", "storage"):
    sys.path.insert(0, str(ROOT / d))

import brain  # noqa: E402
import diff_engine  # noqa: E402
from code_parser import UniversalCodeParser, extract_code_blocks  # noqa: E402


# ── Bug 1 ──
def test_fence_name_normalized():
    assert UniversalCodeParser._parse_fence_tag("python:# FILE: a/b.py") == ("python", "a/b.py")
    assert UniversalCodeParser._parse_fence_tag("python:// FILE: x.ts") == ("python", "x.ts")
    assert UniversalCodeParser._parse_fence_tag("python:a/b.py") == ("python", "a/b.py")


def test_fence_bad_name_falls_back_to_comment():
    text = "```python:# FILE: bad name.py\n# FILE: pkg/ok.py\nx = 1\n```"
    blocks = extract_code_blocks(text)
    assert blocks[0]["filename"] == "pkg/ok.py"
    assert not UniversalCodeParser._is_valid_filename("a b/c.py")
    assert not UniversalCodeParser._is_valid_filename("# x.py")


# ── Bug 2 ──
def _setup(monkeypatch, tmp_path):
    monkeypatch.setattr(brain, "get_output_dir", lambda: str(tmp_path))
    monkeypatch.setattr(brain.permission_manager, "check_permission", lambda *a, **k: True)


def test_dropped_prefix_redirect(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path)
    (tmp_path / "pkg" / "app").mkdir(parents=True)
    (tmp_path / "pkg" / "app" / "models.py").write_text("old = 1\n")
    assert brain.write_output_file("app/models.py", "new = 2\n")
    assert (tmp_path / "pkg" / "app" / "models.py").read_text().startswith("new")
    assert not (tmp_path / "app").exists()


def test_dropped_prefix_ambiguous_stays(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path)
    for pk in ("p1", "p2"):
        (tmp_path / pk / "app").mkdir(parents=True)
        (tmp_path / pk / "app" / "models.py").write_text("old = 1\n")
    brain.write_output_file("app/models.py", "new = 2\n")
    assert (tmp_path / "app" / "models.py").exists()


def test_dropped_prefix_existing_top_dir_stays(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path)
    (tmp_path / "app").mkdir()
    (tmp_path / "pkg" / "app").mkdir(parents=True)
    (tmp_path / "pkg" / "app" / "models.py").write_text("old = 1\n")
    brain.write_output_file("app/models.py", "new = 2\n")
    assert (tmp_path / "app" / "models.py").exists()
    assert (tmp_path / "pkg" / "app" / "models.py").read_text() == "old = 1\n"


# ── Bug 3 ──
def _diff(search, replace):
    return f"<<<<<<< SEARCH\n{search}\n=======\n{replace}\n>>>>>>> REPLACE"


def test_syntax_guard_rejects_indent_error():
    orig = "def f():\n    x = 1\n    return x\n"
    edit = _diff("    x = 1", "  x = 1\n      y = 2")
    out, ok, _ = diff_engine.apply_surgical_edit(orig, edit, file_path="m.py")
    assert not ok and out == orig


def test_low_similarity_rejected():
    orig = "def f():\n    alpha = compute(1, 2)\n    return alpha\n"
    search = "    alpha = compute(1, 2, 3, 4)\n    return alpha"
    out, ok, _ = diff_engine.apply_search_replace_block(orig, search.replace("compute", "calc"), "    pass", "m.py")
    assert not ok and out == orig


def test_fuzzy_high_similarity_applies_and_reindents(monkeypatch):
    monkeypatch.setattr(diff_engine, "_record_fuzzy_audit", lambda *a, **k: None)
    orig = "class A:\n    def f(self):\n        value = compute_thing(1, 2)\n        return value\n"
    search = "value = compute_thing(1, 2, )\nreturn value"
    edit = _diff(search, "value = 5\nreturn value")
    out, ok, _ = diff_engine.apply_surgical_edit(orig, edit, file_path="m.py")
    assert ok
    assert "        value = 5\n        return value" in out


def test_exact_patch_applies():
    orig = "a = 1\nb = 2\n"
    out, ok, _ = diff_engine.apply_surgical_edit(orig, _diff("b = 2", "b = 3"), file_path="m.py")
    assert ok and out == "a = 1\nb = 3\n"


def test_bare_file_header_without_fences():
    """test4: QA '# FILE:' yazıp kod çiti kullanmadı -> hiçbir test dosyası kaydedilmedi."""
    from code_parser import extract_code_blocks
    text = ("Testler aşağıda.\n\n# FILE: tests/test_todo.py\nimport pytest\n\n"
            "def test_a():\n    assert 1 == 1\n\n## Bulgular\n- app/main.py: response_model hatalı\n")
    bl = extract_code_blocks(text)
    assert [b["filename"] for b in bl] == ["tests/test_todo.py"]
    assert bl[0]["content"].endswith("assert 1 == 1\n")
    assert "Bulgular" not in bl[0]["content"]


def test_bare_headers_multiple_files_and_fenced_wins():
    from code_parser import extract_code_blocks
    text = "# FILE: a.py\nx = 1\n# FILE: b.py\ny = 2\n"
    assert [(b["filename"], b["content"]) for b in extract_code_blocks(text)] == [("a.py", "x = 1\n"), ("b.py", "y = 2\n")]
    fenced = "```python\n# FILE: c.py\nz = 3\n```\n"
    assert [b["filename"] for b in extract_code_blocks(fenced)] == ["c.py"]
