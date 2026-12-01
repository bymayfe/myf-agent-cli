"""focused_repair — son birkaç başarısız test için hakemli, fonksiyon düzeyinde onarım.

Küçük modeller tam dosya ya da SEARCH/REPLACE ile son 1-2 testi düzeltirken geçen testleri bozuyor
(bench: turların ~%43'ü geri alındı) ve döngü "ilerleme yok" ile duruyordu. Burada (Agentless'ın
yerelleştir → onar → doğrula fikri) her başarısız test için modele dar bir soru sorulur:
kullanıcı isteğine göre yanlış olan TEST mi KOD mu? Model tek bir fonksiyonun tamamını döndürür,
harness o fonksiyonu AST ile yerine koyar, testleri koşar ve yalnızca gerilemesiz iyileşmeyi tutar.
"""
from __future__ import annotations

import ast
import json
import re
import textwrap
from pathlib import Path
from typing import Callable, Optional

MAX_FAILING = 3          # en çok bu kadar test (ya da hata grubu temsilcisi) modele sorulur
MAX_CLUSTERED = 25       # bundan fazla başarısız test varsa bu aşama çalışmaz (genel onarım işi)
ATTEMPTS_PER_TEST = 2

SYSTEM_PROMPT = (
    "You fix ONE failing pytest test. Decide which side is wrong according to the USER REQUEST: "
    "the TEST (it expects behaviour the request does not ask for, or it is buggy) or the CODE "
    "(it does not do what the request asks).\n"
    "Reply in exactly this form:\n"
    "TRACE: walk through the test line by line and write what the USER REQUEST says each step must "
    "produce, then compare with the assertion (max 6 short lines)\n"
    "VERDICT: TEST or VERDICT: CODE or VERDICT: BOTH\n"
    "REASON: one short sentence\n"
    "```python\n<the complete corrected function, only that one function>\n```\n"
    "Rules: the code block is REQUIRED: VERDICT TEST -> the corrected test function, VERDICT CODE -> the "
    "corrected application function, VERDICT BOTH (the test expects something the request does not ask AND the code "
    "is buggy) -> the corrected test function and the corrected application function in the same block. Return whole `def`s (keep names, parameters and decorators); if the same bug is in "
    "several functions of the code (e.g. get and put, or __init__ misses an attribute), return up to 3 functions. Do not weaken a test "
    "into something that always passes; it must still call the code and assert the requested behaviour."
)


# ── pytest çıktısı ───────────────────────────────────────────

def failing_test_ids(error_text: str, output_dir: str = "") -> list[str]:
    """'FAILED tests/x.py::C::t[p] - ...' / 'ERROR ...' satırlarından benzersiz test kimlikleri."""
    ids: list[str] = []
    for m in re.finditer(r"^(?:FAILED|ERROR)\s+(\S+?\.py::[^\s]+)", error_text or "", re.M):
        tid = m.group(1)
        if tid not in ids:
            ids.append(tid)
    return ids


def failure_section(error_text: str, test_name: str, limit: int = 1500) -> str:
    """pytest'in '____ test_adı ____' bölümü (yoksa 'E ' satırları)."""
    text = error_text or ""
    pat = re.compile(r"^_{3,} (?:\S+\.)?" + re.escape(test_name) + r"(?:\[[^\]]*\])? _{3,}$", re.M)
    m = pat.search(text)
    if m:
        rest = text[m.end():]
        nxt = re.search(r"^(?:_{3,} \S.* _{3,}|={3,} .* ={3,})$", rest, re.M)
        sec = rest[: nxt.start()] if nxt else rest
        return sec.strip()[-limit:]
    lines = [l for l in text.splitlines() if l.startswith("E ")]
    return "\n".join(lines)[:limit]


def error_signature(section: str) -> str:
    """Bölümün son 'E ' satırı; sayılar ve tırnak içleri normalize (aynı kök nedenli testler eşleşsin)."""
    lines = [l[1:].strip() for l in (section or "").splitlines() if l.startswith("E ")]
    if not lines:
        return ""
    sig = next((l for l in reversed(lines) if re.match(r"[\w.]+(Error|Exception|Exit)\b|assert\b|Failed\b", l)), lines[-1])
    sig = re.sub(r"'[^']*'|\"[^\"]*\"", "S", sig)
    return re.sub(r"\d+(\.\d+)?", "N", sig)[:160]


def pick_representatives(error_text: str, ids: list[str], limit: int = MAX_FAILING) -> list[str]:
    """Çok başarısız test varsa: hata imzasına göre grupla, en büyük gruplardan birer temsilci
    (m2b3 lrucache: 16 testin 9'u aynı `list.remove(x): x not in list` — tek kök neden)."""
    if len(ids) <= limit:
        return ids
    groups: dict[str, list[str]] = {}
    for tid in ids:
        sig = error_signature(failure_section(error_text, split_test_id(tid)[1].split(".")[-1]))
        groups.setdefault(sig, []).append(tid)
    ranked = sorted(groups.items(), key=lambda kv: (kv[0] == "", -len(kv[1])))
    return [g[0] for _sig, g in ranked][:limit]


def split_test_id(tid: str) -> tuple[str, str]:
    """'tests/t.py::C::test_x[1]' -> ('tests/t.py', 'C.test_x')."""
    path, _, rest = tid.partition("::")
    rest = re.sub(r"\[.*\]$", "", rest)
    return path, rest.replace("::", ".")


# ── AST yardımcıları ─────────────────────────────────────────

def _iter_defs(tree: ast.Module):
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node.name, node
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    yield f"{node.name}.{sub.name}", sub


def find_function(src: str, qualname: str) -> Optional[tuple[int, int, str]]:
    """(başlangıç satırı 0-tabanlı, bitiş satırı hariç, kaynak) — dekoratörler dahil."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return None
    lines = src.splitlines(keepends=True)
    for name, node in _iter_defs(tree):
        if name == qualname:
            start = min([node.lineno] + [d.lineno for d in node.decorator_list]) - 1
            end = node.end_lineno
            return start, end, "".join(lines[start:end])
    return None


def replace_function(src: str, qualname: str, new_func: str) -> Optional[str]:
    """qualname fonksiyonunu new_func ile değiştir (girinti hedefe uydurulur). Geçersizse None."""
    loc = find_function(src, qualname)
    if loc is None:
        return None
    start, end, old = loc
    try:
        new_tree = ast.parse(textwrap.dedent(new_func))
    except SyntaxError:
        return None
    defs = [n for n in new_tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    if len(defs) != 1 or defs[0].name != qualname.split(".")[-1]:
        return None
    indent = re.match(r"[ \t]*", old).group(0)
    body = textwrap.indent(textwrap.dedent(new_func).strip("\n") + "\n", indent)
    lines = src.splitlines(keepends=True)
    out = "".join(lines[:start]) + body + "".join(lines[end:])
    try:
        ast.parse(out)
    except SyntaxError:
        return None
    return out


def _called_names(func_src: str) -> set[str]:
    try:
        tree = ast.parse(textwrap.dedent(func_src))
    except SyntaxError:
        return set()
    names = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Name):
                names.add(f.id)
            elif isinstance(f, ast.Attribute):
                names.add(f.attr)
    return names


def project_functions(output_dir: str, names: set[str], limit: int = 3) -> list[tuple[str, str, str]]:
    """names içinden proje (test olmayan) .py dosyalarında tanımlı fonksiyon/metotlar: (yol, qualname, kaynak)."""
    root = Path(output_dir)
    found: list[tuple[str, str, str]] = []
    for p in sorted(root.rglob("*.py")):
        rel = p.relative_to(root).as_posix()
        if any(part.startswith(".") or part in ("tests", "venv", "__pycache__") for part in p.relative_to(root).parts):
            continue
        if p.name.startswith("test_") or p.name == "conftest.py":
            continue
        try:
            src = p.read_text(encoding="utf-8")
            tree = ast.parse(src)
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        for qual, _node in _iter_defs(tree):
            if qual.split(".")[-1] in names and not qual.split(".")[-1].startswith("_"):
                loc = find_function(src, qual)
                if loc:
                    found.append((rel, qual, loc[2]))
                    if len(found) >= limit:
                        return _with_inits(src, rel, found)
        found = _with_inits(src, rel, found)
    return found


def _with_inits(src: str, rel: str, found: list) -> list:
    """Bulunan metotların sınıfının __init__'i de bağlama girer (öznitelikler orada tanımlanır)."""
    for p, q, _s in list(found):
        if p != rel or "." not in q:
            continue
        init = q.rsplit(".", 1)[0] + ".__init__"
        if any(x[1] == init for x in found):
            continue
        loc = find_function(src, init)
        if loc:
            found.insert(0, (rel, init, loc[2]))
    return found


def parse_reply(raw: str) -> tuple[Optional[str], Optional[str]]:
    """('TEST'|'CODE'|None, fonksiyon kaynağı|None)."""
    m = re.search(r"VERDICT:\s*\**\s*(TEST|CODE|BOTH)", raw or "", re.I)
    verdict = m.group(1).upper() if m else None
    blocks = re.findall(r"```(?:python|py)?\s*\n(.*?)```", raw or "", re.S)
    func = None
    for b in blocks:
        b = "\n".join(l for l in b.splitlines() if not l.strip().startswith("# FILE:"))
        if re.search(r"^\s*(?:async\s+)?def\s", b, re.M):
            func = b
            break
    return verdict, func


def split_defs(func_src: str, limit: int = 3) -> list[tuple[str, str]]:
    """Bloktaki üst düzey def'ler: [(ad, kaynak)] (girinti kaldırılmış)."""
    src = textwrap.dedent(func_src)
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    lines = src.splitlines(keepends=True)
    out = []
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            start = min([n.lineno] + [d.lineno for d in n.decorator_list]) - 1
            out.append((n.name, "".join(lines[start:n.end_lineno])))
    return out[:limit]


def _locate(root: Path, callees: list, name: str) -> Optional[tuple[str, str]]:
    """Ad için hedef (dosya, qualname): önce çağrılan fonksiyonlar, sonra onların sınıfı/dosyası (__init__ vb.)."""
    hit = next(((p, q) for p, q, _s in callees if q.split(".")[-1] == name), None)
    if hit:
        return hit
    for p, q, _s in callees:
        try:
            src = (root / p).read_text(encoding="utf-8")
        except OSError:
            continue
        cls = q.rsplit(".", 1)[0] if "." in q else ""
        for qual in ([f"{cls}.{name}"] if cls else []) + [name]:
            if find_function(src, qual):
                return p, qual
    return None


def _asserts_something(func_src: str) -> bool:
    try:
        tree = ast.parse(textwrap.dedent(func_src))
    except SyntaxError:
        return False
    for n in ast.walk(tree):
        if isinstance(n, ast.Assert) and not (isinstance(n.test, ast.Constant) and n.test.value):
            return True
        if isinstance(n, ast.Attribute) and n.attr == "raises":
            return True
    return False


_LOCALS_PLUGIN = '''
import os, reprlib, pytest
_r = reprlib.Repr(); _r.maxstring = 80; _r.maxother = 80; _r.maxlist = 8; _r.maxdict = 8

@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    if call.excinfo is None or rep.passed:
        return
    root, lines = str(item.config.rootpath), []
    for entry in call.excinfo.traceback:
        fn = str(entry.path)
        if not fn.startswith(root) or "site-packages" in fn or os.sep + "tests" + os.sep in fn:
            continue
        obj = entry.frame.f_locals.get("self")
        if obj is not None and hasattr(obj, "__dict__"):
            attrs = ", ".join(f"{k}={_r.repr(v)}" for k, v in list(vars(obj).items())[:12])
            lines.append(f"{os.path.basename(fn)}:{entry.lineno + 1} self = {type(obj).__name__}({attrs})")
    if lines:
        rep.sections.append(("object state at failure", "\\n".join(lines[-3:])))
'''


def rerun_with_locals(output_dir: str, tid: str, limit: int = 1800) -> str:
    """Tek testi `pytest -l --tb=short` ile yeniden koş: hata anındaki yerel değişkenler küçük modele kök nedeni
    gösterir (m2b3 lrucache: `self.order = [('a', 1717.2)]` iken kod `remove(('a', 1))` çağırıyordu)."""
    import os
    import subprocess
    import sys
    vpy = Path(output_dir) / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    py = str(vpy) if vpy.exists() else sys.executable
    pdir = Path(output_dir) / ".myfcli"
    try:
        pdir.mkdir(exist_ok=True)
        (pdir / "fr_locals.py").write_text(_LOCALS_PLUGIN, encoding="utf-8")
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(filter(None, [str(pdir), os.environ.get("PYTHONPATH", "")])))
        cp = subprocess.run([py, "-m", "pytest", "-q", "-l", "--tb=short", "-p", "no:cacheprovider",
                             "-p", "fr_locals", tid], cwd=output_dir, capture_output=True, text=True, timeout=60, env=env)
    except (OSError, subprocess.SubprocessError):
        return ""
    out = cp.stdout or ""
    m = re.search(r"^_{3,} .* _{3,}$", out, re.M)
    if not m:
        return ""
    end = re.search(r"^={3,} short test summary", out, re.M)
    sec = out[m.end(): end.start() if end else len(out)].strip()
    sec = "\n".join(l for l in sec.splitlines() if "site-packages" not in l)
    return sec[-limit:]


def _outcomes(output_dir: str) -> dict:
    try:
        return json.loads((Path(output_dir) / ".myfcli" / "test_outcomes.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _passing(outcomes: dict) -> set:
    return {k for k, v in outcomes.items() if v == "passed"}



_CRASH_RE = re.compile(r"\b(?:TypeError|ReferenceError|SyntaxError|RangeError|AttributeError|NameError|KeyError|"
                       r"IndexError|ImportError|ModuleNotFoundError|ZeroDivisionError|UnboundLocalError|RecursionError)\b"
                       r"|^panic: |nil pointer dereference|index out of range", re.M)
_ASSERT_RE = re.compile(r"AssertionError|\bassert\b|ERR_ASSERTION|_test\.go:\d+: |Expected values", re.M)


def _is_crash(section: str) -> bool:
    """Test kodun içinde çöktü (beklenti karşılaştırmasına varmadan)."""
    return bool(_CRASH_RE.search(section or ""))


def _is_assertion(section: str) -> bool:
    """Test çalıştı ve yalnızca beklenti tutmadı (çökme yok)."""
    return bool(section) and not _is_crash(section) and bool(_ASSERT_RE.search(section))


def _system_prompt(fence: str) -> str:
    if fence == "python":
        return SYSTEM_PROMPT
    return (SYSTEM_PROMPT.replace("failing pytest test", "failing test").replace("```python", f"```{fence}")
            .replace("Return whole `def`s (keep names, parameters and decorators)",
                     "Return whole functions/methods (keep names, receivers and parameters)")
            .replace("__init__ misses an attribute", "a constructor misses a field"))


def _adapter(output_dir: str, error_text: str):
    """Dil adaptörü: Go projesi -> focused_repair_go, aksi halde bu modül (Python)."""
    import sys as _sys
    root = Path(output_dir)
    if (root / "go.mod").exists() or re.search(r"\[Komut\]: go (?:test|build)", error_text or "") \
            or any(root.glob("*/go.mod")):
        import focused_repair_go
        return focused_repair_go
    if (root / "package.json").exists() or (error_text or "").startswith("JS Test Hatasi"):
        import focused_repair_js
        return focused_repair_js
    return _sys.modules[__name__]


# ── ana akış ─────────────────────────────────────────────────

def focused_repair(output_dir: str, user_request: str, error_text: str,
                   run_tests: Callable[[str], dict], llm: Callable[[str, str, float], str],
                   counts: Optional[dict] = None, log: Callable[[str], None] = print) -> dict:
    """Son başarısız testleri tek tek hakemli onarımla düzeltmeyi dener.
    run_tests(output_dir) -> test_runner sonucu; llm(system, user, temperature) -> metin.
    Döner: {"fixed": [test id], "result": son test sonucu | None, "changed": [dosya]}."""
    out = {"fixed": [], "result": None, "changed": []}
    L = _adapter(output_dir, error_text)
    fence = getattr(L, "FENCE", "python")
    ids = L.failing_test_ids(error_text, output_dir)
    if not ids or len(ids) > MAX_CLUSTERED or not counts or counts.get("passed", 0) == 0:
        return out
    ids = L.pick_representatives(error_text, ids)
    root = Path(output_dir)
    base_pass = _passing(_outcomes(output_dir))
    err = error_text
    for tid in ids:
        if tid in base_pass:      # önceki bir düzeltme bunu da geçirdi
            if tid not in out["fixed"]:
                out["fixed"].append(tid)
            continue
        tpath, tqual = L.split_test_id(tid)
        tfile = root / tpath
        try:
            tsrc = tfile.read_text(encoding="utf-8")
        except OSError:
            continue
        tloc = L.find_function(tsrc, tqual)
        if tloc is None:
            continue
        test_func = tloc[2]
        callees = L.project_functions(output_dir, L._called_names(test_func))
        fixtures = ""
        cf = root / "tests" / "conftest.py"
        if cf.is_file():
            fixtures = cf.read_text(encoding="utf-8", errors="ignore")[:1200]
        def _user() -> str:
            return (
                f"=== USER REQUEST (source of truth) ===\n{(user_request or '').strip()[:2000]}\n\n"
                f"=== FAILING TEST ({tpath}) ===\n{test_func}\n"
                f"=== FAILURE (with local variables) ===\n"
                f"{L.rerun_with_locals(output_dir, tid) or L.failure_section(err, tqual.split('.')[-1])}\n\n"
                + "".join(f"=== CODE ({p}: {q}) ===\n{s}\n" for p, q, s in callees)
                + (f"=== tests/conftest.py ===\n{fixtures}\n" if fixtures else "")
            )
        user = _user()
        last_try, pending_verdict = "", None
        for attempt in range(ATTEMPTS_PER_TEST):
            prompt = user
            if attempt and pending_verdict:
                side = {"TEST": f"the failing test `{tqual.split('.')[-1]}`",
                        "BOTH": f"the failing test `{tqual.split('.')[-1]}` and the application function"
                        }.get(pending_verdict, "the application function")
                prompt += (f"\n=== YOUR VERDICT WAS {pending_verdict} BUT YOU SENT NO FUNCTION ===\n"
                           f"Keep that verdict. Now write the complete corrected {side} in a ```{fence} block.\n")
            elif attempt and last_try:
                prompt += ("\n=== YOUR PREVIOUS ANSWER DID NOT MAKE THE TEST PASS ===\n" + last_try
                           + "\nThat side was not the problem or the fix was wrong. Check the other side (or BOTH) "
                           "carefully before answering.\n")
            try:
                raw = llm(_system_prompt(fence), prompt, 0.2 if attempt == 0 else 0.7)
            except Exception as exc:  # LLM hatası onarımı düşürmesin
                log(f"  ⚠ odaklı onarım LLM hatası: {exc}")
                return out
            verdict, func = L.parse_reply(raw)
            pending_verdict = verdict if verdict and not func else None
            if not verdict or not func:
                continue
            last_try = f"VERDICT: {verdict}\n{func.strip()[:800]}\n"
            defs = L.split_defs(func)
            fname = defs[0][0] if defs else ""
            tname = tqual.split(".")[-1]
            if verdict == "TEST" and defs and all(n != tname for n, _d in defs):
                verdict = "CODE"    # "TEST" dedi ama yalnızca uygulama fonksiyonu gönderdi: gönderdiğine göre davran
            edits: dict = {}            # hedef dosya -> (eski kaynak, yeni kaynak)
            if verdict == "TEST" or (fname == tname and verdict != "BOTH"):
                tdef = next((d for n, d in defs if n == tname), None)
                if tdef is None or not L._asserts_something(tdef):
                    continue
                new_src = L.replace_function(tsrc, tqual, tdef)
                if new_src is None or new_src == tsrc:
                    continue
                edits[tfile] = (tsrc, new_src)
            else:
                if verdict == "BOTH":
                    # test ve kod birlikte yanlış (jsslug: test '-1' bekliyor, istek '-2'; kod const'a atıyor):
                    # ikisi birlikte uygulanır, tek ölçüm
                    tdef = next((d for n, d in defs if n == tname), None)
                    if tdef is None or not L._asserts_something(tdef):
                        continue
                    new_t = L.replace_function(tsrc, tqual, tdef)
                    if new_t is None or new_t == tsrc:
                        continue
                    edits[tfile] = (tsrc, new_t)
                    defs = [(n, d) for n, d in defs if n != tname]
                for name, dsrc in defs:
                    hit = L._locate(root, callees, name)
                    if not hit:
                        continue
                    target = root / hit[0]
                    cur = edits[target][1] if target in edits else target.read_text(encoding="utf-8")
                    new_src = L.replace_function(cur, hit[1], dsrc)
                    if new_src is not None and new_src != cur:
                        edits[target] = (edits[target][0] if target in edits else cur, new_src)
                if not edits or (verdict == "BOTH" and len(edits) < 2):
                    continue
            for target, (_old, new_src) in edits.items():
                target.write_text(new_src, encoding="utf-8")
            res = run_tests(output_dir)
            now_pass = _passing(_outcomes(output_dir))
            if tid in now_pass and base_pass <= now_pass:
                rels = [t.relative_to(root).as_posix() for t in edits]
                log(f"  🎯 Odaklı onarım: {tid} düzeldi ({'test' if tfile in edits else 'kod'}: {', '.join(rels)})")
                out["fixed"].append(tid)
                out["result"] = res
                for rel in rels:
                    if rel not in out["changed"]:
                        out["changed"].append(rel)
                base_pass = now_pass
                err = (res or {}).get("error") or ""
                if tfile in edits:
                    tsrc = edits[tfile][1]
                break
            _crash_fixed = (base_pass <= now_pass and tid not in now_pass
                            and _is_crash(L.failure_section(err, tqual.split(".")[-1]))
                            and _is_assertion(L.failure_section((res or {}).get("error") or "", tqual.split(".")[-1])))
            if base_pass < now_pass or _crash_fixed:
                # hedef test geçmedi ama gerilemesiz net iyileşme (m2b3 lrucache: 19→23) ya da test artık çökmüyor,
                # yalnızca beklenti uyuşmuyor (jsslug: const'a atama düzeldi, test '-1' bekliyor): tut, devam et
                if _crash_fixed and not base_pass < now_pass:
                    log(f"  🎯 Odaklı onarım: {tid} artık çökmüyor, yalnızca beklenti uyuşmuyor")
                else:
                    log(f"  🎯 Odaklı onarım: +{len(now_pass - base_pass)} test geçti ({tid} henüz değil)")
                out["result"], base_pass = res, now_pass
                out["improved"] = True
                err = (res or {}).get("error") or ""
                if tfile in edits:
                    tsrc = edits[tfile][1]
                for t in edits:
                    rel = t.relative_to(root).as_posix()
                    if rel not in out["changed"]:
                        out["changed"].append(rel)
                test_func = (L.find_function(tsrc, tqual) or (0, 0, test_func))[2]
                callees = L.project_functions(output_dir, L._called_names(test_func))
                user, last_try, pending_verdict = _user(), "", None
                continue
            if (res or {}).get("error_type") == "syntax" and (res or {}).get("error"):
                # derlenmedi/sözdizimi bozuk: sonraki deneme derleyici hatasını görsün (gohesap: 3/6 deneme
                # tip hatasıyla geri alındı, model yalnızca "geçmedi" duydu)
                last_try += "It did not compile:\n" + res["error"].split("[Terminal]:", 1)[-1].strip()[:600] + "\n"
            for target, (old_src, _new) in edits.items():   # gerileme ya da düzelmedi: geri al
                target.write_text(old_src, encoding="utf-8")
    if (out["fixed"] or out.get("improved")) and out["result"] is not None and (out["result"] or {}).get("error"):
        # son durumu yeniden ölç (geri alınan denemeler sonuç dosyasını değiştirmiş olabilir)
        out["result"] = run_tests(output_dir)
    elif not out["fixed"] and not out.get("improved"):
        out["result"] = None
    return out


def try_focused_repair(output_dir: str, user_request: str, result: Optional[dict],
                       model: Optional[str] = None) -> Optional[dict]:
    """Üç modun ortak girişi: result başarısızsa odaklı onarımı gerçek LLM + test koşucusuyla dener.
    Bir şey düzeldiyse yeni test sonucunu, yoksa None döndürür. Bütçe/LLM hataları sessizce None olur."""
    if not result or not result.get("error"):
        return None
    try:
        from settings import settings
        if not getattr(settings, "_data", {}).get("focused_repair", True):
            return None
    except Exception:
        pass
    from llm_client import call_llm
    from test_runner import run_code_verification_tests
    try:
        from main import _run_code_verification_tests as run_tests   # engine test.result olayı da yayınlanır
    except Exception:
        run_tests = run_code_verification_tests
    try:
        from run_budget import run_budget
    except Exception:
        run_budget = None

    def _llm(system: str, user: str, temp: float) -> str:
        if run_budget is not None:
            run_budget.charge()
        return call_llm(agent_name="focused_repair", system_prompt=system, user_prompt=user,
                        model=model, max_retries=2, temperature=temp)

    counts = {k: int(result.get(k) or 0) for k in ("passed", "failed", "errors")}
    try:
        out = focused_repair(output_dir, user_request, result["error"], run_tests, _llm, counts=counts)
    except Exception as exc:
        print(f"  ⚠ odaklı onarım atlandı: {exc}")
        return None
    return out["result"] if (out["fixed"] or out.get("improved")) else None
