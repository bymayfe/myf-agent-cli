"""focused_repair için Go dil adaptörü: focused_repair.py'deki Python (AST) yardımcılarının Go karşılıkları.
Fonksiyon sınırları dize/yorum farkında parantez sayımıyla bulunur; değiştirilen dosya `gofmt -e` ile doğrulanır.
Test kimliği: '<dosya>_test.go::TestAdı' (üst düzey test fonksiyonu); sonuçlar .myfcli/test_outcomes.json'dan."""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Optional

FENCE = "go"
_SKIP = {"vendor", "node_modules", "testdata"}
_DECL_RE = re.compile(r"^func\s+(?:\(\s*\w*\s*\*?(\w+)(?:\[[^\]]*\])?\s*\)\s*)?(\w+)\s*[\(\[]", re.M)
_KEYWORDS = {"if", "for", "switch", "func", "return", "go", "defer", "select", "case", "range", "make", "len",
             "append", "cap", "new", "panic", "recover", "copy", "delete", "string", "int", "float64", "byte",
             "rune", "error", "bool", "int64", "uint", "struct", "map", "chan", "interface", "print", "println"}


def _block_end(src: str, start: int) -> Optional[int]:
    """start'tan sonraki ilk '{' ile eşleşen '}' sonrası indeks (dize, rune ve yorumlar atlanır)."""
    i, n, depth, opened = start, len(src), 0, False
    while i < n:
        c = src[i]
        if c == "/" and src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if c == "/" and src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if c in "\"'":
            j = i + 1
            while j < n and src[j] != c and src[j] != "\n":
                j += 2 if src[j] == "\\" else 1
            i = j + 1
            continue
        if c == "`":
            j = src.find("`", i + 1)
            i = n if j < 0 else j + 1
            continue
        if c == "{":
            depth += 1
            opened = True
        elif c == "}":
            depth -= 1
            if opened and depth == 0:
                return i + 1
        i += 1
    return None


def _decls(src: str):
    """[(qualname, ad, başlangıç, bitiş)] — üst düzey func bildirimleri; metot qualname'i 'Tip.Ad'."""
    out = []
    for m in _DECL_RE.finditer(src):
        end = _block_end(src, m.end())
        if end is None:
            continue
        recv, name = m.group(1), m.group(2)
        out.append((f"{recv}.{name}" if recv else name, name, m.start(), end))
    return out


def find_function(src: str, qualname: str) -> Optional[tuple[int, int, str]]:
    """(başlangıç satırı 0-tabanlı, bitiş satırı hariç, kaynak)."""
    for qual, _name, s, e in _decls(src):
        if qual == qualname:
            first = src.count("\n", 0, s)
            last = src.count("\n", 0, e) + 1
            lines = src.splitlines(keepends=True)
            return first, last, "".join(lines[first:last])
    return None


def _gofmt_ok(src: str) -> bool:
    try:
        cp = subprocess.run(["gofmt", "-e"], input=src, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return True          # gofmt yoksa doğrulama testlere kalır
    return cp.returncode == 0


def replace_function(src: str, qualname: str, new_func: str) -> Optional[str]:
    loc = find_function(src, qualname)
    if loc is None:
        return None
    defs = _decls(new_func)
    if len(defs) != 1 or defs[0][1] != qualname.split(".")[-1]:
        return None
    start, end, _old = loc
    body = new_func[defs[0][2]:defs[0][3]].rstrip() + "\n"
    lines = src.splitlines(keepends=True)
    out = "".join(lines[:start]) + body + "".join(lines[end:])
    return out if _gofmt_ok(out) else None


def _called_names(func_src: str) -> set[str]:
    return {n for n in re.findall(r"\b([A-Za-z_]\w*)\s*\(", func_src or "") if n not in _KEYWORDS}


def _go_files(root: Path, tests: bool):
    for p in sorted(root.rglob("*.go")):
        parts = p.relative_to(root).parts
        if any(x.startswith(".") or x in _SKIP for x in parts):
            continue
        if p.name.endswith("_test.go") == tests:
            yield p


def project_functions(output_dir: str, names: set[str], limit: int = 3) -> list[tuple[str, str, str]]:
    """Test dışı .go dosyalarında adı names içinde olan fonksiyon/metotlar (+ metotların tip bildirimi)."""
    root = Path(output_dir)
    found: list[tuple[str, str, str]] = []
    for p in _go_files(root, tests=False):
        try:
            src = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        rel = p.relative_to(root).as_posix()
        for qual, name, s, e in _decls(src):
            if name in names:
                found.append((rel, qual, src[s:e] + "\n"))
                if "." in qual:
                    typ = qual.split(".")[0]
                    tm = re.search(rf"^type\s+{re.escape(typ)}\s+struct\s*{{", src, re.M)
                    if tm and not any(q == f"type {typ}" for _p, q, _s in found):
                        te = _block_end(src, tm.start())
                        if te:
                            found.insert(0, (rel, f"type {typ}", src[tm.start():te] + "\n"))
                if len([f for f in found if not f[1].startswith("type ")]) >= limit:
                    return found
    return found


def parse_reply(raw: str) -> tuple[Optional[str], Optional[str]]:
    m = re.search(r"VERDICT:\s*\**\s*(TEST|CODE|BOTH)", raw or "", re.I)
    verdict = m.group(1).upper() if m else None
    for b in re.findall(r"```(?:go|golang)?\s*\n(.*?)```", raw or "", re.S):
        b = "\n".join(l for l in b.splitlines() if not re.match(r"\s*//\s*FILE:", l))
        if _DECL_RE.search(b):
            return verdict, b
    return verdict, None


def split_defs(func_src: str, limit: int = 3) -> list[tuple[str, str]]:
    return [(name, func_src[s:e] + "\n") for _q, name, s, e in _decls(func_src)][:limit]


def _locate(root: Path, callees: list, name: str) -> Optional[tuple[str, str]]:
    hit = next(((p, q) for p, q, _s in callees if not q.startswith("type ") and q.split(".")[-1] == name), None)
    if hit:
        return hit
    for p, q, _s in callees:
        try:
            src = (root / p).read_text(encoding="utf-8")
        except OSError:
            continue
        typ = q.split(" ")[-1].split(".")[0] if ("." in q or q.startswith("type ")) else ""
        for qual in ([f"{typ}.{name}"] if typ else []) + [name]:
            if find_function(src, qual):
                return p, qual
    return None


def _asserts_something(func_src: str) -> bool:
    return bool(re.search(r"\bt\.(?:Error|Errorf|Fatal|Fatalf|Fail|FailNow)\b|\b(?:assert|require)\.\w+\(", func_src or ""))


def split_test_id(tid: str) -> tuple[str, str]:
    path, _, name = tid.partition("::")
    return path, name.split("/")[0]


def failing_test_ids(error_text: str, output_dir: str = "") -> list[str]:
    """Başarısız üst düzey Go testleri (test_outcomes.json'dan; alt testler üst teste toplanır)."""
    try:
        data = json.loads((Path(output_dir) / ".myfcli" / "test_outcomes.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    ids: list[str] = []
    for nid, outcome in data.items():
        if outcome != "failed":
            continue
        path, name = split_test_id(nid)
        top = f"{path}::{name}"
        if top not in ids:
            ids.append(top)
    return ids


def pick_representatives(error_text: str, ids: list[str], limit: int = 3) -> list[str]:
    return ids[:limit]


def failure_section(error_text: str, test_name: str, limit: int = 1500) -> str:
    lines = (error_text or "").splitlines()
    keep = [l for l in lines if test_name in l or re.match(r"\s*\S+_test\.go:\d+:", l)]
    return "\n".join(keep)[-limit:]


def rerun_with_locals(output_dir: str, tid: str, limit: int = 1800) -> str:
    """Tek Go testini -v ile yeniden koş (alt testlerin hata mesajları + t.Log çıktıları)."""
    path, name = split_test_id(tid)
    root = Path(output_dir).resolve()
    pkg_dir = (root / path).parent
    mod = next((d for d in [pkg_dir, *pkg_dir.parents] if (d / "go.mod").exists() and (d == root or root in d.parents)), root)
    rel = pkg_dir.relative_to(mod).as_posix()
    pkg = "." if rel in ("", ".") else "./" + rel
    try:
        cp = subprocess.run(["go", "test", "-count=1", "-v", "-run", f"^{name}$", pkg], cwd=str(mod),
                            capture_output=True, text=True, timeout=120,
                            env=dict(os.environ, GOFLAGS=os.environ.get("GOFLAGS", "-mod=mod"), GOTOOLCHAIN="local"))
    except (OSError, subprocess.SubprocessError):
        return ""
    out = [l for l in (cp.stdout + cp.stderr).splitlines()
           if l.strip() and not l.startswith(("=== RUN", "=== PAUSE", "=== CONT")) and "--- PASS" not in l
           and not l.startswith(("ok ", "FAIL\t", "PASS"))]
    return "\n".join(out).replace(str(Path(output_dir).resolve()) + "/", "")[-limit:]


def write_outcomes(out_path: Path, status: dict) -> None:
    """parse_go_test_json'un {(paket, test): 'pass'|'fail'|'skip'} sözlüğü -> test_outcomes.json
    ('dosya_test.go::TestX/alt' -> 'passed'|'failed'), Python koşucusunun biçimiyle."""
    files: dict = {}
    for p in _go_files(out_path, tests=True):
        try:
            src = p.read_text(encoding="utf-8")
        except OSError:
            continue
        rel = p.relative_to(out_path).as_posix()
        for m in re.finditer(r"^func\s+(Test\w*)\s*\(", src, re.M):
            files.setdefault((os.path.dirname(rel), m.group(1)), rel)
    data = {}
    for (pkg, test), st in status.items():
        top = test.split("/")[0]
        rel = next((r for (d, n), r in files.items() if n == top and (not d or pkg.endswith("/" + d) or pkg.endswith(d))),
                   None) or next((r for (d, n), r in files.items() if n == top), None)
        if rel and st in ("pass", "fail"):
            data[f"{rel}::{test}"] = "passed" if st == "pass" else "failed"
    try:
        (out_path / ".myfcli").mkdir(exist_ok=True)
        (out_path / ".myfcli" / "test_outcomes.json").write_text(json.dumps(data, indent=0), encoding="utf-8")
    except OSError:
        pass
