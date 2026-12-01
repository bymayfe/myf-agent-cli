"""focused_repair için JavaScript (node:test) dil adaptörü.
Test kimliği: '<dosya>::<test adı>' (adın içindeki '.' -> '․', çekirdek qualname'i noktadan böler).
Test "fonksiyonu" = `test('ad', ...)` / `it('ad', ...)` çağrısının tamamı; uygulama fonksiyonları: function bildirimi,
`const f = (...) => {}`, `exports.f = function`, sınıf metotları ('Sınıf.metot'). Düzenleme `node --check` ile doğrulanır.
Test sonuçları .myfcli/test_outcomes.json'dan (koşucu node:test reporter'ı ile yazar)."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

FENCE = "javascript"
_DOT = "․"
_SUFFIXES = (".js", ".cjs", ".mjs")
_SKIP = {"node_modules", "dist", "build", "coverage"}
_KEYWORDS = {"if", "for", "while", "switch", "catch", "function", "return", "typeof", "new", "await", "super",
             "test", "it", "describe", "before", "after", "beforeEach", "afterEach", "require", "assert", "expect",
             "import", "constructor"}

_TOP_RES = [
    re.compile(r"^([ \t]*)(?:export\s+)?(?:async\s+)?function\s*\*?\s*(\w+)\s*\(", re.M),
    re.compile(r"^([ \t]*)(?:export\s+)?(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s+)?"
               r"(?:function\b[^(]*\(|\([^)]*\)\s*=>|\w+\s*=>)", re.M),
    re.compile(r"^([ \t]*)(?:module\.)?exports\.(\w+)\s*=\s*(?:async\s+)?(?:function\b[^(]*\(|\([^)]*\)\s*=>|\w+\s*=>)", re.M),
]
_CLASS_RE = re.compile(r"^[ \t]*(?:export\s+)?class\s+(\w+)[^{]*\{", re.M)
_METHOD_RE = re.compile(r"^([ \t]*)(?:static\s+)?(?:async\s+)?(?:get\s+|set\s+)?(\w+)\s*\([^)]*\)\s*\{", re.M)
_TEST_RE = re.compile(r"""^([ \t]*)(?:test|it)(?:\.only|\.skip)?\s*\(\s*(['"`])((?:\\.|(?!\2).)*)\2""", re.M)


# ── tarayıcı ─────────────────────────────────────────────────

def _match(src: str, i: int) -> Optional[int]:
    """src[i] bir açma parantezi ('(' ya da '{'); eşleşen kapanıştan sonraki indeks (dize/yorum/şablon farkında)."""
    pairs = {"(": ")", "{": "}", "[": "]"}
    stack, n = [], len(src)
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
        if c in "\"'`":
            j = i + 1
            while j < n and src[j] != c and (c == "`" or src[j] != "\n"):
                j += 2 if src[j] == "\\" else 1
            i = j + 1
            continue
        if c in pairs:
            stack.append(pairs[c])
        elif c in ")}]":
            if not stack or stack.pop() != c:
                return None
            if not stack:
                return i + 1
        i += 1
    return None


def _stmt_end(src: str, k: int) -> int:
    """k'den sonra gövde: '{' ise eşleşen '}', değilse satır sonu; ardından gelen ';' dahil."""
    while k < len(src) and src[k] in " \t":
        k += 1
    if k < len(src) and src[k] == "{":
        e = _match(src, k) or len(src)
    else:
        e = src.find("\n", k)
        e = len(src) if e < 0 else e
    if src[e:e + 1] == ";":
        e += 1
    return e


def _decls(src: str):
    """[(qualname, ad, başlangıç, bitiş)] — fonksiyonlar, sınıf metotları ve test çağrıları ('test:<ad>')."""
    out = []
    taken = []
    for rx in _TOP_RES:
        for m in rx.finditer(src):
            head = src[m.start():m.end()]
            if "=>" in head:
                k = src.index("=>", m.start()) + 2
            else:
                p = m.end() - 1
                q = _match(src, p)
                if q is None:
                    continue
                k = q
                arrow = re.match(r"\s*=>", src[k:])
                if arrow:
                    k += arrow.end()
            e = _stmt_end(src, k)
            out.append((m.group(2), m.group(2), m.start(), e))
            taken.append((m.start(), e))
    for cm in _CLASS_RE.finditer(src):
        cend = _match(src, cm.end() - 1)
        if cend is None:
            continue
        body_start = cm.end()
        depth_ok = []
        for mm in _METHOD_RE.finditer(src, body_start, cend):
            name = mm.group(2)
            if name in _KEYWORDS and name != "constructor":
                continue
            # yalnızca sınıf gövdesinin doğrudan çocukları
            if any(s < mm.start() < e for s, e in depth_ok):
                continue
            e = _match(src, mm.end() - 1)
            if e is None:
                continue
            depth_ok.append((mm.start(), e))
            out.append((f"{cm.group(1)}.{name}", name, mm.start(), e))
    for tm in _TEST_RE.finditer(src):
        p = src.index("(", tm.start())
        e = _match(src, p)
        if e is None:
            continue
        if src[e:e + 1] == ";":
            e += 1
        name = tm.group(3).replace(".", _DOT)
        out.append((name, name, tm.start(), e))
    return out


def find_function(src: str, qualname: str) -> Optional[tuple[int, int, str]]:
    for qual, _n, s, e in _decls(src):
        if qual == qualname:
            first = src.count("\n", 0, s)
            last = src.count("\n", 0, e) + 1
            lines = src.splitlines(keepends=True)
            return first, last, "".join(lines[first:last])
    return None


def _check(src: str, suffix: str = ".js") -> bool:
    try:
        with tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False, encoding="utf-8") as tf:
            tf.write(src)
        cp = subprocess.run(["node", "--check", tf.name], capture_output=True, text=True, timeout=30)
        return cp.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return True
    finally:
        try:
            os.unlink(tf.name)
        except (OSError, UnboundLocalError):
            pass


def replace_function(src: str, qualname: str, new_func: str) -> Optional[str]:
    loc = find_function(src, qualname)
    if loc is None:
        return None
    short = qualname.split(".")[-1]
    defs = [d for d in _decls(new_func) if d[1] == qualname.split(".")[-1] or d[0] == qualname]
    if not defs:
        # sınıf dışında gönderilen yalın metot: "name(args) {"
        m = re.search(rf"^[ \t]*(?:async\s+)?{re.escape(short)}\s*\([^)]*\)\s*\{{", new_func, re.M)
        if not m:
            return None
        e = _match(new_func, m.end() - 1)
        if e is None:
            return None
        body = new_func[m.start():e]
    else:
        body = new_func[defs[0][2]:defs[0][3]]
    start, end, old = loc
    indent = re.match(r"[ \t]*", old).group(0)
    lines = [l for l in body.strip("\n").splitlines()]
    base = min((len(l) - len(l.lstrip()) for l in lines if l.strip()), default=0)
    body = "\n".join((indent + l[base:]) if l.strip() else "" for l in lines) + "\n"
    src_lines = src.splitlines(keepends=True)
    out = "".join(src_lines[:start]) + body + "".join(src_lines[end:])
    return out if _check(out) else None


def _called_names(func_src: str) -> set[str]:
    return {n for n in re.findall(r"\b([A-Za-z_$][\w$]*)\s*\(", func_src or "") if n not in _KEYWORDS}


def _js_files(root: Path, tests: bool):
    from brain import is_test_path
    for p in sorted(root.rglob("*")):
        if p.suffix not in _SUFFIXES or not p.is_file():
            continue
        parts = p.relative_to(root).parts
        if any(x.startswith(".") or x in _SKIP for x in parts):
            continue
        if is_test_path(p.relative_to(root).as_posix()) == tests:
            yield p


def project_functions(output_dir: str, names: set[str], limit: int = 3) -> list[tuple[str, str, str]]:
    root = Path(output_dir)
    found: list[tuple[str, str, str]] = []
    for p in _js_files(root, tests=False):
        try:
            src = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        rel = p.relative_to(root).as_posix()
        decls = _decls(src)
        for qual, name, s, e in decls:
            if name in names and not qual.startswith("test"):
                if "." in qual:
                    ctor = qual.split(".")[0] + ".constructor"
                    c = next((d for d in decls if d[0] == ctor), None)
                    if c and not any(q == ctor for _p, q, _s in found):
                        found.insert(0, (rel, ctor, src[c[2]:c[3]] + "\n"))
                found.append((rel, qual, src[s:e] + "\n"))
                if len([f for f in found if not f[1].endswith(".constructor")]) >= limit:
                    return found
    return found


def parse_reply(raw: str) -> tuple[Optional[str], Optional[str]]:
    m = re.search(r"VERDICT:\s*\**\s*(TEST|CODE|BOTH)", raw or "", re.I)
    verdict = m.group(1).upper() if m else None
    for b in re.findall(r"```(?:javascript|js|typescript|ts|mjs|cjs)?\s*\n(.*?)```", raw or "", re.S):
        b = "\n".join(l for l in b.splitlines() if not re.match(r"\s*//\s*FILE:", l))
        if _decls(b) or re.search(r"^[ \t]*(?:async\s+)?\w+\s*\([^)]*\)\s*\{", b, re.M):
            return verdict, b
    return verdict, None


def split_defs(func_src: str, limit: int = 3) -> list[tuple[str, str]]:
    out = [(name, func_src[s:e] + "\n") for _q, name, s, e in _decls(func_src)]
    if not out:
        for m in re.finditer(r"^[ \t]*(?:async\s+)?(\w+)\s*\([^)]*\)\s*\{", func_src, re.M):
            if m.group(1) in _KEYWORDS:
                continue
            e = _match(func_src, m.end() - 1)
            if e:
                out.append((m.group(1), func_src[m.start():e] + "\n"))
    return out[:limit]


def _locate(root: Path, callees: list, name: str) -> Optional[tuple[str, str]]:
    hit = next(((p, q) for p, q, _s in callees if q.split(".")[-1] == name and not q.endswith(".constructor")), None)
    if hit:
        return hit
    if name == "constructor":
        hit = next(((p, q) for p, q, _s in callees if q.endswith(".constructor")), None)
        if hit:
            return hit
    for p, q, _s in callees:
        try:
            src = (root / p).read_text(encoding="utf-8")
        except OSError:
            continue
        cls = q.split(".")[0] if "." in q else ""
        for qual in ([f"{cls}.{name}"] if cls else []) + [name]:
            if find_function(src, qual):
                return p, qual
    return None


def _asserts_something(func_src: str) -> bool:
    return bool(re.search(r"\bassert(?:\.\w+)?\s*\(|\bexpect\s*\(|\.rejects\b|\.throws\b", func_src or ""))


def split_test_id(tid: str) -> tuple[str, str]:
    path, _, name = tid.partition("::")
    return path, name


def failing_test_ids(error_text: str, output_dir: str = "") -> list[str]:
    try:
        data = json.loads((Path(output_dir) / ".myfcli" / "test_outcomes.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [k for k, v in data.items() if v == "failed"]


def pick_representatives(error_text: str, ids: list[str], limit: int = 3) -> list[str]:
    return ids[:limit]


def failure_section(error_text: str, test_name: str, limit: int = 1500) -> str:
    name = test_name.replace(_DOT, ".")
    text = error_text or ""
    i = text.find(f"✖ {name} (")
    if i < 0:
        return ""
    rest = text[i:]
    nxt = re.search(r"\n\s*\ntest at |\n✖ ", rest[2:])
    return rest[: nxt.start() + 2 if nxt else len(rest)].strip()[:limit]


def rerun_with_locals(output_dir: str, tid: str, limit: int = 1800) -> str:
    return ""


# ── koşucu tarafı: node:test reporter -> test_outcomes.json ────

REPORTER = """export default async function* (source) {
  for await (const ev of source) {
    if ((ev.type === 'test:pass' || ev.type === 'test:fail') && ev.data && ev.data.details
        && ev.data.details.type !== 'suite') {
      yield JSON.stringify({ok: ev.type === 'test:pass', name: ev.data.name, file: ev.data.file || ''}) + '\\n';
    }
  }
}
"""


def reporter_env(out_path: Path, env: dict) -> tuple[dict, Path]:
    """node:test için ek reporter (stdout'taki spec çıktısı aynen kalır); NODE_OPTIONS npm test'ten de geçer."""
    d = out_path / ".myfcli"
    d.mkdir(exist_ok=True)
    rep = d / "myf_node_reporter.mjs"
    rep.write_text(REPORTER, encoding="utf-8")
    dest = d / "node_results.jsonl"
    try:
        dest.unlink()
    except OSError:
        pass
    opts = (f"--test-reporter=spec --test-reporter-destination=stdout "
            f"--test-reporter={rep} --test-reporter-destination={dest}")
    env = dict(env, NODE_OPTIONS=(env.get("NODE_OPTIONS", "") + " " + opts).strip())
    return env, dest


def write_outcomes(out_path: Path, results_file: Path) -> bool:
    try:
        lines = results_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    data = {}
    root = str(out_path.resolve())
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        f = (ev.get("file") or "").replace("file://", "")
        rel = os.path.relpath(f, root).replace(os.sep, "/") if f.startswith("/") else f
        key = f"{rel}::{str(ev.get('name', '')).replace('.', _DOT)}"
        if data.get(key) == "failed":
            continue
        data[key] = "passed" if ev.get("ok") else "failed"
    try:
        (out_path / ".myfcli" / "test_outcomes.json").write_text(json.dumps(data, indent=0, ensure_ascii=False),
                                                                encoding="utf-8")
    except OSError:
        return False
    return bool(data)
