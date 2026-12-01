"""
Statik proje içi import kontrolcüsü (yalnızca stdlib: ast, difflib, pathlib).

Her dosya ayrı LLM çağrısıyla yazıldığı için dosyalar arası isim kayması olur
(ör. `from .main import create_app` ama main.py'de `app = FastAPI()` var).
Bu modül testleri çalıştırmadan önce bu tür hataları deterministik yakalar.
"""
from __future__ import annotations

import ast
import difflib
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_EXCLUDED_DIRS = {
    ".venv", "venv", "node_modules", "__pycache__", ".git", ".myfcli",
    "site-packages", "build", "dist",
}
_MAX_AVAILABLE = 20


@dataclass
class ImportIssue:
    file: str                      # projeye göre göreli, posix
    line: int
    kind: str                      # missing_name | missing_module | framework_misuse
    message: str
    provider_file: Optional[str] = None
    available: list[str] = field(default_factory=list)


# ── Proje tarama ────────────────────────────────────────────────────────────

def _iter_py_files(root: Path) -> list[Path]:
    out = []
    for f in root.rglob("*.py"):
        rel_parts = f.relative_to(root).parts
        if any(p in _EXCLUDED_DIRS for p in rel_parts[:-1]):
            continue
        out.append(f)
    return sorted(out)


def _rel(root: Path, f: Path) -> str:
    return f.relative_to(root).as_posix()


def _parse(path: Path) -> Optional[ast.Module]:
    try:
        return ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
    except (SyntaxError, ValueError, OSError):
        return None


# ── Tanımlı isimler ─────────────────────────────────────────────────────────

def _target_names(t: ast.AST) -> list[str]:
    if isinstance(t, ast.Name):
        return [t.id]
    if isinstance(t, (ast.Tuple, ast.List)):
        return [n for e in t.elts for n in _target_names(e)]
    if isinstance(t, ast.Starred):
        return _target_names(t.value)
    return []


def _collect(stmts: list, names: set[str], flags: dict) -> None:
    for node in stmts:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
            if node.name == "__getattr__":
                flags["unknown"] = True
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                names.update(_target_names(t))
                if isinstance(t, ast.Name) and t.id == "__all__":
                    try:
                        names.update(str(x) for x in ast.literal_eval(node.value))
                    except Exception:
                        pass
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            names.update(_target_names(node.target))
        elif isinstance(node, ast.Import):
            for a in node.names:
                names.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                if a.name == "*":
                    flags["unknown"] = True
                else:
                    names.add(a.asname or a.name)
        elif isinstance(node, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
            for attr in ("body", "orelse", "finalbody"):
                _collect(getattr(node, attr, []) or [], names, flags)
            for h in getattr(node, "handlers", []) or []:
                _collect(h.body, names, flags)


def _module_names(path: Path) -> Optional[set[str]]:
    """Modülde tanımlı isimler; bilinemiyorsa (star import, __getattr__, parse hatası) None."""
    tree = _parse(path)
    if tree is None:
        return None
    names: set[str] = set()
    flags = {"unknown": False}
    _collect(tree.body, names, flags)
    return None if flags["unknown"] else names


def _submodules(provider: Path) -> set[str]:
    """Bir paketin (__init__.py) içe aktarılabilir alt modülleri."""
    if provider.name != "__init__.py":
        return set()
    return _dir_submodules(provider.parent)


def _dir_submodules(d: Path) -> set[str]:
    subs: set[str] = set()
    if d.is_dir():
        for c in d.iterdir():
            if c.is_file() and c.suffix == ".py" and c.name != "__init__.py":
                subs.add(c.stem)
            elif c.is_dir() and not c.name.startswith("."):
                subs.add(c.name)
    return subs


# ── Modül çözümleme ─────────────────────────────────────────────────────────

class _Resolver:
    def __init__(self, root: Path, files: list[Path]):
        self.root = root
        self.files = files
        self.rels = {_rel(root, f): f for f in files}
        # Yerel paket adları (içinde __init__.py olan klasörler, her derinlikte)
        self.local_pkgs = {f.parent.name for f in files if f.name == "__init__.py"}

    def _candidates(self, parts: list[str]) -> list[str]:
        p = "/".join(parts)
        return [f"{p}.py", f"{p}/__init__.py"] if parts else ["__init__.py"]

    def resolve_abs(self, module: str) -> Optional[Path]:
        parts = module.split(".")
        for c in self._candidates(parts):
            if c in self.rels:
                return self.rels[c]
        # pytest rootdir/conftest düzenleri: benzersiz yol-soneki eşleşmesi
        matches = []
        for c in self._candidates(parts):
            matches += [f for r, f in self.rels.items() if r.endswith("/" + c)]
        return matches[0] if len(matches) == 1 else None

    def resolve_rel(self, importer: Path, level: int, module: Optional[str]) -> Optional[Path]:
        base = importer.parent
        for _ in range(level - 1):
            base = base.parent
        try:
            base.relative_to(self.root)
        except ValueError:
            return None
        parts = module.split(".") if module else []
        for c in self._candidates(parts):
            r = _rel(self.root, base / c)
            if r in self.rels:
                return self.rels[r]
        return None

    def is_local_pkg(self, top: str) -> bool:
        return top in self.local_pkgs


# ── Kurallar ────────────────────────────────────────────────────────────────

def _import_error_guarded(tree: ast.Module) -> set[int]:
    """try/except ImportError içindeki import düğümlerinin id'leri (opsiyonel importlar)."""
    guarded: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try):
            catches = False
            for h in node.handlers:
                t = h.type
                txt = ast.unparse(t) if t is not None else "Exception"
                if any(k in txt for k in ("ImportError", "ModuleNotFoundError", "Exception")):
                    catches = True
            if catches:
                for b in node.body:
                    for n in ast.walk(b):
                        guarded.add(id(n))
    return guarded


def _rule_test_client(tree: ast.Module, rel: str, ctx: dict) -> list[ImportIssue]:
    if not ctx["uses_fastapi"]:
        return []
    issues = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "test_client":
            issues.append(ImportIssue(
                file=rel, line=n.lineno, kind="framework_misuse",
                message=(f"{rel}:{n.lineno} Flask API used in FastAPI project: use "
                         "`from fastapi.testclient import TestClient; client = TestClient(app)`"),
            ))
    return issues


def _is_test_file(rel: str) -> bool:
    parts = rel.replace("\\", "/").split("/")
    name = parts[-1]
    return name != "conftest.py" and (name.startswith("test_") or name.endswith("_test.py") or "tests" in parts[:-1])


def _rule_conftest_import(tree: ast.Module, rel: str, ctx: dict) -> list[ImportIssue]:
    """Test dosyasında `import conftest` / `from conftest import ...`: pytest fixture'ları isimle enjekte eder."""
    if not _is_test_file(rel):
        return []
    issues = []
    for n in ast.walk(tree):
        bad = (isinstance(n, ast.ImportFrom) and n.level == 0 and n.module == "conftest") or \
              (isinstance(n, ast.Import) and any(a.name == "conftest" for a in n.names))
        if bad:
            issues.append(ImportIssue(
                file=rel, line=n.lineno, kind="framework_misuse",
                message=(f"{rel}:{n.lineno} Never import from conftest; fixtures are injected by name as test "
                         "function parameters; move shared helpers to tests/helpers.py or define them as fixtures"),
            ))
    return issues


_FRAMEWORK_RULES = [_rule_test_client, _rule_conftest_import]


def _uses_fastapi(trees: dict) -> bool:
    for tree in trees.values():
        for n in ast.walk(tree):
            if isinstance(n, ast.Import) and any(a.name.split(".")[0] == "fastapi" for a in n.names):
                return True
            if isinstance(n, ast.ImportFrom) and n.level == 0 and (n.module or "").split(".")[0] == "fastapi":
                return True
    return False


def _suggest(name: str, available: list[str]) -> str:
    sub = [a for a in available if len(a) >= 3 and (a.lower() in name.lower() or name.lower() in a.lower())]
    close = difflib.get_close_matches(name, available, n=3, cutoff=0.5)
    return ", ".join(dict.fromkeys(sub + close))


def _check_importfrom(node: ast.ImportFrom, importer: Path, rel: str, res: _Resolver) -> list[ImportIssue]:
    dots = "." * node.level
    shown = f"{dots}{node.module or ''}"
    if node.level:
        provider = res.resolve_rel(importer, node.level, node.module)
        pkg_dir = importer.parent
        for _ in range(node.level - 1):
            pkg_dir = pkg_dir.parent
        if provider is None and not node.module:
            provider = pkg_dir / "__init__.py" if (pkg_dir / "__init__.py").exists() else None
        sub_dir = pkg_dir / (node.module or "").replace(".", "/") if node.module else pkg_dir
    else:
        top = (node.module or "").split(".")[0]
        provider = res.resolve_abs(node.module or "")
        if provider is None:
            if res.is_local_pkg(top):
                return [ImportIssue(
                    file=rel, line=node.lineno, kind="missing_module",
                    message=f"{rel}:{node.lineno} imports module '{node.module}' but no such module exists in the project.",
                )]
            return []  # 3. parti / stdlib
        sub_dir = provider.parent if provider.name == "__init__.py" else None
    if provider is None:
        return []
    defined = _module_names(provider)
    if defined is None:
        return []
    subs = _submodules(provider) if provider.name == "__init__.py" else set()
    prel = _rel(res.root, provider)
    issues = []
    for alias in node.names:
        n = alias.name
        if n == "*" or n in defined or n in subs:
            continue
        avail = sorted(x for x in defined if not x.startswith("_"))[:_MAX_AVAILABLE]
        hint = _suggest(n, sorted(defined | subs))
        msg = (f"{rel}:{node.lineno} imports '{n}' from {shown} ({prel}) but it is not defined there. "
               f"Defined: {', '.join(avail) or '(none)'}.")
        if hint:
            msg += f" Did you mean: {hint}?"
        issues.append(ImportIssue(file=rel, line=node.lineno, kind="missing_name",
                                  message=msg, provider_file=prel, available=avail))
    return issues


def _check_import(node: ast.Import, rel: str, res: _Resolver) -> list[ImportIssue]:
    issues = []
    for a in node.names:
        top = a.name.split(".")[0]
        if "." in a.name and res.is_local_pkg(top) and res.resolve_abs(a.name) is None:
            issues.append(ImportIssue(
                file=rel, line=node.lineno, kind="missing_module",
                message=f"{rel}:{node.lineno} imports module '{a.name}' but no such module exists in the project.",
            ))
    return issues


def check_project_imports(project_dir) -> list[ImportIssue]:
    root = Path(project_dir)
    files = _iter_py_files(root)
    res = _Resolver(root, files)
    trees = {}
    for f in files:
        t = _parse(f)
        if t is not None:  # sentaks hatası: mevcut sentaks kontrolü halleder
            trees[f] = t
    ctx = {"uses_fastapi": _uses_fastapi(trees)}
    issues: list[ImportIssue] = []
    for f, tree in trees.items():
        rel = _rel(root, f)
        guarded = _import_error_guarded(tree)
        for node in ast.walk(tree):
            if id(node) in guarded:
                continue
            if isinstance(node, ast.ImportFrom):
                issues += _check_importfrom(node, f, rel, res)
            elif isinstance(node, ast.Import):
                issues += _check_import(node, rel, res)
        for rule in _FRAMEWORK_RULES:
            issues += rule(tree, rel, ctx)
    issues.sort(key=lambda i: (i.file, i.line))
    return issues


def format_issues(issues: list[ImportIssue]) -> str:
    lines = [f"[STATIC-IMPORT-CHECK] {len(issues)} problem(s) found before running tests:"]
    lines += [f"- [{i.kind}] {i.message}" for i in issues]
    return "\n".join(lines)


# ── fix_engine yardımcıları ─────────────────────────────────────────────────

_RE_STATIC = re.compile(r"(\S+?\.py):(\d+) imports '(\w+)' from \S+ \((\S+?\.py)\)")
_RE_CANNOT = re.compile(r"cannot import name '(\w+)' from '([\w.]+)'(?: \(([^)]+)\))?")
_RE_FRAME = re.compile(r'(?:^|\s)([^\s:"]+\.py):\d+: in |File "([^"]+\.py)", line \d+')


def _to_project_file(project_dir: Path, raw: str) -> Optional[str]:
    """Traceback yolunu proje-göreli posix dosyaya çevir (varsa)."""
    p = Path(raw)
    try:
        if p.is_absolute():
            return p.resolve().relative_to(project_dir.resolve()).as_posix()
    except ValueError:
        pass
    cand = raw.replace("\\", "/").lstrip("./")
    if (project_dir / cand).is_file():
        return cand
    hits = [_rel(project_dir, f) for f in _iter_py_files(project_dir)
            if _rel(project_dir, f).endswith("/" + cand) or _rel(project_dir, f) == cand]
    return hits[0] if len(hits) == 1 else None


def analyze_import_failure(error_log: str, project_dir: str, fallback_file: str = "") -> Optional[dict]:
    """
    ImportError / STATIC-IMPORT-CHECK raporundan {importer, provider, names, note} çıkarır.
    importer: eksik ismi isteyen dosya (düzeltme genelde burada). Tanınmazsa None.
    """
    root = Path(project_dir)
    importer = provider = name = None
    m = _RE_STATIC.search(error_log)
    if m:
        importer, name, provider = m.group(1), m.group(3), m.group(4)
    else:
        m = _RE_CANNOT.search(error_log)
        if not m:
            return None
        name, mod, ppath = m.group(1), m.group(2), m.group(3)
        if ppath:
            provider = _to_project_file(root, ppath)
        if provider is None:
            try:
                pf = _Resolver(root, _iter_py_files(root)).resolve_abs(mod)
                provider = _rel(root, pf) if pf else None
            except Exception:
                provider = None
        # ImportError satırının hemen üstündeki traceback karesi
        head = error_log[:m.start()]
        frames = _RE_FRAME.findall(head)
        for g1, g2 in reversed(frames):
            cand = _to_project_file(root, g1 or g2)
            if cand and cand != provider:
                importer = cand
                break
        if importer:
            try:
                if name not in (root / importer).read_text(encoding="utf-8", errors="ignore"):
                    importer = None
            except OSError:
                importer = None
        if importer is None:
            importer = provider or fallback_file or None
    names: list[str] = []
    if provider and (root / provider).is_file():
        d = _module_names(root / provider)
        if d is not None:
            names = sorted(x for x in d if not x.startswith("_"))[:_MAX_AVAILABLE]
    note = ""
    if provider:
        note = (f"IMPORT CONTEXT: '{name}' is imported but missing in {provider}. "
                f"Names defined in {provider}: {', '.join(names) or '(unknown)'}. "
                f"Fix the IMPORTER ({importer}) to use an existing name, or add '{name}' to the provider only if it truly belongs there.")
    return {"importer": importer, "provider": provider, "names": names, "note": note}
