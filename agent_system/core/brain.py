"""
brain.py — Proje hafızası ve günlük yönetimi.

Yönetilen dosyalar:
  output_project/.agent_brain.md     → Proje Özeti, Mimari Kararlar, Bilinen Sorunlar
  output_project/CHANGELOG.md        → Tarih/saat damgalı değişiklik günlüğü
  output_project/ajan_sohbet_gunlugu.txt → Ham sohbet kayıtları
"""

import os
import sys
import re
import time
import contextlib
from typing import Optional
from datetime import datetime
from pathlib import Path

if sys.platform != "win32":
    import fcntl
else:
    import msvcrt

from config import get_output_dir, set_output_dir, PROJECTS_BASE_DIR


import logging

logger = logging.getLogger(__name__)

# ==============================================================================
# Çapraz Platform Dosya Kilidi (Cross-Platform File Lock)
# ==============================================================================

@contextlib.contextmanager
def _file_lock(file_obj, exclusive: bool = True, timeout: float = 5.0, poll_interval: float = 0.05):
    """
    Platforma duyarlı (Linux/macOS fcntl, Windows msvcrt) dosya kilidi context manager.
    Windows için non-blocking lock yerine timeout süresince bloklayıcı bekleme döngüsü uygular.
    """
    if sys.platform == "win32":
        mode = msvcrt.LK_NBLCK if exclusive else msvcrt.LK_NBRLCK
        pos = file_obj.tell()
        file_obj.seek(0)
        start_time = time.monotonic()
        locked = False
        while time.monotonic() - start_time < timeout:
            try:
                msvcrt.locking(file_obj.fileno(), mode, 1)
                locked = True
                break
            except (OSError, IOError):
                time.sleep(poll_interval)
        file_obj.seek(pos)
        if not locked:
            raise TimeoutError(f"Windows dosya kilidi zaman aşımına uğradı ({timeout}s)")
        try:
            yield
        finally:
            try:
                cur_pos = file_obj.tell()
                file_obj.seek(0)
                msvcrt.locking(file_obj.fileno(), msvcrt.LK_UNLCK, 1)
                file_obj.seek(cur_pos)
            except (OSError, IOError) as exc:
                logger.warning("Windows dosya kilidi serbest bırakılırken hata: %s", exc)
    else:
        flags = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        fcntl.flock(file_obj.fileno(), flags)
        try:
            yield
        finally:
            try:
                fcntl.flock(file_obj.fileno(), fcntl.LOCK_UN)
            except (OSError, IOError) as exc:
                logger.warning("POSIX dosya kilidi serbest bırakılırken hata: %s", exc)


def _locked_append(
    path: Path | str,
    content: str,
    max_retries: int = 3,
    retry_delay: float = 0.5
) -> bool:
    """
    Belirtilen dosyaya platforma duyarlı kilit alarak güvenle ekleme (append) yapar.
    Kilit alınamazsa max_retries kadar retry_delay aralıkla tekrar dener.
    """
    target_path = Path(path)
    target_path.parent.mkdir(parents=True, exist_ok=True)

    last_err = None
    for attempt in range(1, max_retries + 1):
        try:
            with open(target_path, "a", encoding="utf-8") as f:
                with _file_lock(f, exclusive=True):
                    f.write(content)
                    f.flush()
            return True
        except (OSError, IOError, TimeoutError) as exc:
            last_err = exc
            if attempt < max_retries:
                time.sleep(retry_delay)
            else:
                logger.error("Kilit alınamadı ve dosya eklenemedi: %s (Hata: %s)", target_path, last_err)
                return False
    return False


def _locked_write(
    path: Path | str,
    content: str,
    max_retries: int = 3,
    retry_delay: float = 0.5
) -> bool:
    """
    Belirtilen dosyayı platforma duyarlı kilit alarak güvenle baştan yazar.
    """
    target_path = Path(path)
    target_path.parent.mkdir(parents=True, exist_ok=True)

    last_err = None
    for attempt in range(1, max_retries + 1):
        try:
            # Dosyayı r+ veya w+ ile açıp kilitleyerek güvenle yaz
            if target_path.exists():
                with open(target_path, "r+", encoding="utf-8") as f:
                    with _file_lock(f, exclusive=True):
                        f.seek(0)
                        f.write(content)
                        f.truncate()
                        f.flush()
            else:
                with open(target_path, "w", encoding="utf-8") as f:
                    with _file_lock(f, exclusive=True):
                        f.write(content)
                        f.flush()
            return True
        except (OSError, IOError, TimeoutError) as exc:
            last_err = exc
            if attempt < max_retries:
                time.sleep(retry_delay)
            else:
                logger.error("Kilit alınamadı ve dosya yazılamadı: %s (Hata: %s)", target_path, last_err)
                return False
    return False


def _myfcli_dir(create: bool = False) -> Path:
    out_dir = get_output_dir()
    if not out_dir or str(Path(out_dir).resolve()) in ("/", "\\", "/bin", "/etc", "/usr", "/var", "/dev", "/proc", "/sys", "/root"):
        out_dir = str(PROJECTS_BASE_DIR / "Yeni_Proje")
        set_output_dir(out_dir)
    base = Path(out_dir)
    myfcli_dir = base / ".myfcli"
    if create:
        try:
            base.mkdir(parents=True, exist_ok=True)
            myfcli_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            base = PROJECTS_BASE_DIR / "Yeni_Proje"
            base.mkdir(parents=True, exist_ok=True)
            myfcli_dir = base / ".myfcli"
            myfcli_dir.mkdir(parents=True, exist_ok=True)
            set_output_dir(str(base))
    return myfcli_dir


def _ensure_myfcli_dir() -> Path:
    return _myfcli_dir(create=True)


# ==============================================================================
# Yollar
# ==============================================================================

def _migrate_file(old_name: str, new_name: str) -> None:
    old_p = Path(get_output_dir()) / old_name
    if old_p.exists():
        new_p = _ensure_myfcli_dir() / new_name
        if not new_p.exists():
            old_p.rename(new_p)


def _brain_path(create: bool = False) -> Path:
    if create:
        _migrate_file(".agent_brain.md", "agent_brain.md")
    return _myfcli_dir(create=create) / "agent_brain.md"

def _changelog_path() -> Path:
    _migrate_file("CHANGELOG.md", "CHANGELOG.md")
    return _ensure_myfcli_dir() / "CHANGELOG.md"

def _log_path() -> Path:
    _migrate_file("ajan_sohbet_gunlugu.txt", "ajan_sohbet_gunlugu.txt")
    return _ensure_myfcli_dir() / "ajan_sohbet_gunlugu.txt"

def _ensure_output_dir():
    os.makedirs(get_output_dir(), exist_ok=True)
    _ensure_myfcli_dir()


def get_brain_file() -> Path:
    return _brain_path(create=False)


def get_changelog_file() -> Path:
    return _changelog_path()


def get_chat_log_file() -> Path:
    return _log_path()


def reset_brain() -> None:
    _ensure_myfcli_dir()


# ─────────────────────────────────────────────
# .agent_brain.md okuma / yazma
# ─────────────────────────────────────────────

_BRAIN_TEMPLATE = """\
# Agent Brain — Proje Hafızası

## Proje Özeti
(henüz doldurulmadı)

## Mimari Kararlar
(henüz doldurulmadı)

## Dosya Yapısı
(henüz doldurulmadı)

## Bilinen Sorunlar
(henüz doldurulmadı)
"""


def read_brain() -> str:
    """Mevcut brain dosyasını oku; yoksa boş şablon döndür. ASLA boş klasör oluşturmaz."""
    p = _brain_path(create=False)
    if p.exists():
        try:
            return p.read_text(encoding="utf-8")
        except Exception:
            pass
    # Eski lokasyon kontrolü
    old_p = Path(get_output_dir()) / ".agent_brain.md"
    if old_p.exists():
        try:
            return old_p.read_text(encoding="utf-8")
        except Exception:
            pass
    return _BRAIN_TEMPLATE


def _update_section(content: str, section: str, new_body: str) -> str:
    """
    Brain markdown içindeki belirtilen `## section` bölümünü günceller.
    Bölüm yoksa dosyanın sonuna ekler.
    """
    header = f"## {section}"
    # Bir sonraki ## başlığına kadar olan bloğu bul
    pattern = rf"(## {re.escape(section)}\n)(.*?)(?=\n## |\Z)"
    replacement = f"{header}\n{new_body.strip()}\n"
    
    # re.sub içinde backslash'lerin hata (bad escape) vermemesi için lambda kullanılır
    new_content, count = re.subn(pattern, lambda m: replacement, content, flags=re.DOTALL)
    if count == 0:
        new_content = content.rstrip() + f"\n\n{replacement}"
    return new_content


def write_brain_section(section: str, body: str):
    """Brain dosyasındaki bir bölümü kilitli ve güvenli şekilde güncelle / oluştur."""
    _ensure_output_dir()
    p = _brain_path()
    current = read_brain()
    updated = _update_section(current, section, body)
    _locked_write(p, updated)


def read_brain_section(section: str) -> str:
    """Belirtilen bölümü brain dosyasından oku."""
    content = read_brain()
    pattern = rf"## {re.escape(section)}\n(.*?)(?=\n## |\Z)"
    m = re.search(pattern, content, re.DOTALL)
    return m.group(1).strip() if m else ""


# ─────────────────────────────────────────────
# CHANGELOG.md
# ─────────────────────────────────────────────

def append_changelog(title: str, body: str):
    """
    CHANGELOG.md'ye tarih/saat damgalı bir giriş ekle.
    En yeni girdi en üstte olacak şekilde kilitli olarak eklenir.
    """
    _ensure_output_dir()
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    entry = f"\n---\n## [{timestamp}] {title}\n\n{body.strip()}\n"

    p = _changelog_path()
    if p.exists():
        existing = p.read_text(encoding="utf-8")
    else:
        existing = "# CHANGELOG\n"

    # İlk ## bloğunun önüne ekle (header'dan sonra)
    if "\n## " in existing:
        insert_pos = existing.index("\n## ")
        new_content = existing[:insert_pos] + entry + existing[insert_pos:]
    else:
        new_content = existing + entry

    _locked_write(p, new_content)


# ─────────────────────────────────────────────
# Sohbet günlüğü
# ─────────────────────────────────────────────

def log_conversation(agent_name: str, system_prompt: str, user_prompt: str, response: str):
    """Ham sohbet kayitlarini kilitli olarak ajan_sohbet_gunlugu.txt'ye ekle."""
    _ensure_output_dir()
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    separator = "=" * 60
    entry = (
        f"\n{separator}\n"
        f"[{timestamp}] AJAN: {agent_name.upper()}\n"
        f"{separator}\n"
        f"--- SYSTEM ---\n{system_prompt[:500]}{'...' if len(system_prompt)>500 else ''}\n\n"
        f"--- USER ---\n{user_prompt[:1000]}{'...' if len(user_prompt)>1000 else ''}\n\n"
        f"--- YANIT ---\n{response[:2000]}{'...' if len(response)>2000 else ''}\n"
    )
    _locked_append(_log_path(), entry)


# ─────────────────────────────────────────────
# Dosya yazma (output_project içine) - Cerrahi Diff Destekli
# ─────────────────────────────────────────────

from permission_manager import permission_manager
from diff_engine import apply_surgical_edit, has_diff_blocks, classify_edit_failure

# ── Yazma hatası kaydı ────────────────────────────────────────────────────
# write_output_file başarısız olduğunda NEDEN başarısız olduğunu burada biriktirir
# (main.py her adımdan önce sıfırlar, sonra okur). Kayıt: {"file", "reason", "detail", "ratio", "src_line"}
# reason: patch_not_found | patch_ambiguous | syntax_guard | outside_project | permission_denied |
#         binary_db | full_file_required | no_code_blocks | role_forbidden | out_of_scope
last_write_failures: list = []

# İçeriği diskteki ile aynı olduğu için yazılmayan (no-op) dosyalar: başarılı sayılır ama
# "yazıldı" olarak sayılmaz, file.written olayı da üretilmez (reset_write_failures ile sıfırlanır).
unchanged_writes: list = []

# Yamanın (SEARCH/REPLACE) iki kez başarısız olduğu dosyalar: bunlara yalnızca TAM dosya kabul edilir.
_full_file_only: set = set()


def reset_write_failures() -> None:
    last_write_failures.clear()
    unchanged_writes.clear()


def get_write_failures() -> list:
    return list(last_write_failures)


def record_write_failure(file: str, reason: str, detail: str = "", ratio=None, src_line: str = "") -> None:
    last_write_failures.append(
        {"file": file, "reason": reason, "detail": detail, "ratio": ratio, "src_line": src_line}
    )
    # Engine olayi (baglam yoksa sessizce atilir)
    try:
        import event_bus
        event_bus.emit("file.rejected", path=file, agent=event_bus.current_agent_id(),
                       reason=reason, detail=(detail or "")[:400])
    except Exception:
        pass


_DIFF_EVENT_MAX = 20 * 1024  # file.written diff'i en fazla 20 KB


def _emit_file_written(path: str, original, final: str, content: str, agent: str) -> None:
    """Engine olayi: yazilan dosya + onceki icerige gore unified diff (<=20KB). Hata yazmayi bozmaz."""
    try:
        import event_bus
        if event_bus.current() is None:
            return
        import difflib
        old_lines = (original or "").splitlines(keepends=True)
        new_lines = final.splitlines(keepends=True)
        diff_lines = list(difflib.unified_diff(
            old_lines, new_lines,
            fromfile="/dev/null" if original is None else f"a/{path}", tofile=f"b/{path}",
        ))
        added = sum(1 for l in diff_lines if l.startswith("+") and not l.startswith("+++"))
        removed = sum(1 for l in diff_lines if l.startswith("-") and not l.startswith("---"))
        diff = "".join(diff_lines)
        if len(diff) > _DIFF_EVENT_MAX:
            diff = diff[:_DIFF_EVENT_MAX] + "\n... (kisaltildi)\n"
        op = "create" if original is None else ("patch" if has_diff_blocks(content) else "full")
        event_bus.emit("file.written", path=path, agent=agent, op=op,
                       added=added, removed=removed, diff=diff)
    except Exception:
        pass


def set_full_file_only(paths) -> None:
    _full_file_only.update(p.replace("\\", "/") for p in paths)


def clear_full_file_only() -> None:
    _full_file_only.clear()
    _stashed_tests.clear()


# Developer'ın rol kısıtıyla reddedilen test dosyaları: QA test dosyasını hiç üretemezse
# (ör. küçük model tüm bütçeyi conftest fixture'larına harcar) taslak olarak benimsenir.
_stashed_tests: dict = {}


def adopt_stashed_tests(paths, output_dir: str) -> list:
    """paths içinde olup diskte henüz olmayan ve developer'dan saklanmış, sentaksı geçerli test dosyalarını yaz."""
    import ast
    adopted = []
    for rel in paths or ():
        rel = _norm_rel(rel)
        content = _stashed_tests.get(rel)
        dest = Path(output_dir) / rel
        if not content or dest.exists():
            continue
        try:
            ast.parse(content)
        except SyntaxError:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content if content.endswith("\n") else content + "\n", encoding="utf-8")
        adopted.append(rel)
        _stashed_tests.pop(rel, None)
    return adopted


def get_full_file_only() -> set:
    return set(_full_file_only)


# ── Rol bazlı yazma kısıtı ────────────────────────────────────────────────
# developer / micro_fix / fix_engine: tests/ altına YAZAMAZ; qa_tester: tests/ DIŞINA YAZAMAZ.
_APP_ONLY_ROLES = {"developer", "micro_fix", "fix_engine"}
_TEST_ONLY_ROLES = {"qa_tester"}
# Doküman yazarı yalnızca belge yazar: b28 envanter'de son adımda inventory.py'nin üzerine 20 satırlık
# "örnek kullanım" yazıp sınıfı sildi, tüm testler import hatasına düştü.
_DOCS_ONLY_ROLES = {"documentation_writer"}
_CODE_SUFFIXES = {".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".kt", ".c",
                  ".h", ".cpp", ".hpp", ".cs", ".rb", ".php", ".sql", ".sh", ".toml", ".cfg", ".ini"}


def _docs_role_forbidden(relative_path: str) -> bool:
    name = relative_path.rsplit("/", 1)[-1].lower()
    return Path(name).suffix in _CODE_SUFFIXES or (name.startswith("requirements") and name.endswith(".txt"))


def _norm_rel(path: str) -> str:
    p = path.replace("\\", "/")
    while p.startswith("./") or p.startswith("/"):
        p = p[2:] if p.startswith("./") else p[1:]
    return p


def is_test_path(path: str) -> bool:
    """Yol bir test dosyası/dizini mi? (tests/, __tests__/, conftest.py, test_*.py, *_test.py, *.test.ts ...)"""
    parts = _norm_rel(path).split("/")
    name = parts[-1]
    if any(d in ("tests", "__tests__") for d in parts[:-1]):
        return True
    if name == "conftest.py" or name.startswith("test_") or name.endswith(("_test.py", "_test.go")):
        return True
    return ".test." in name or ".spec." in name


# Developer yeniden denemesinde düzenlenebilir dosya kümesi (None = kısıt yok)
_edit_scope: Optional[set] = None
_scope_allow_new: bool = False
_scope_new_dirs: set = set()   # yeni dosyaya izin verilen paket dizinleri ("" = proje kökü)


def set_edit_scope(files, allow_new: bool = False, new_dirs=None) -> None:
    """Developer'ın düzenleyebileceği MEVCUT dosyaları sınırla (files=None -> kısıtı kaldır).
    new_dirs: allow_new kapalıyken bile yeni dosya açılabilen dizinler (ör. hatalı dosyanın paketi)."""
    global _edit_scope, _scope_allow_new, _scope_new_dirs
    _edit_scope = None if files is None else {_norm_rel(f) for f in files}
    _scope_allow_new = bool(allow_new)
    _scope_new_dirs = {str(d).replace("\\", "/").strip("/") for d in (new_dirs or [])}


def allow_new_files_in_scope() -> None:
    global _scope_allow_new
    _scope_allow_new = True


def get_edit_scope() -> Optional[set]:
    return None if _edit_scope is None else set(_edit_scope)


def _sanitize_py_content(text: str, filename: str) -> str:
    """Python (.py) dosyalarının içine kaçan markdown başlıklarını (#) yoruma çevirerek sentaks hatalarını önler."""
    if not filename.endswith(".py"):
        return text
    lines = text.splitlines()
    new_lines = []
    in_triple_single = False
    in_triple_double = False
    for line in lines:
        if "'''" in line:
            in_triple_single = not in_triple_single
        if '"""' in line:
            in_triple_double = not in_triple_double
        
        if not (in_triple_single or in_triple_double):
            s = line.strip()
            if s.startswith("**") or s == "---" or s.startswith("###") or s.startswith("## "):
                new_lines.append(f"# {line}")
                continue
        new_lines.append(line)
    newline = "\r\n" if "\r\n" in text else "\n"
    return newline.join(new_lines)


# Kesin modül adları: "pytest.fixture" / "os.path" gibi kullanılıp hiç import edilmemişse eklenir.
# datetime/Path gibi hem modül hem sınıf olabilen adlar kasıtlı olarak listede yok.
_AUTO_IMPORT_MODULES = frozenset({
    "pytest", "os", "sys", "json", "re", "time", "sqlite3", "tempfile", "shutil", "uuid",
    "math", "random", "logging", "subprocess", "unittest", "io", "hashlib", "base64",
    "itertools", "functools", "collections", "copy", "string", "secrets", "threading",
})


def _name_usage(tree) -> tuple[set, set, set]:
    """(attr_bases, loads, bound): `x.y`'deki x adları, okunan tüm adlar, dosyada herhangi bir yerde bağlanan adlar."""
    import ast
    attr_bases, loads, bound = set(), set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                loads.add(node.id)
            else:
                bound.add(node.id)
            continue
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and isinstance(node.value.ctx, ast.Load):
            attr_bases.add(node.value.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                bound.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bound.update(node.names)
    return attr_bases, loads, bound


def _insert_lines_after_header(text: str, tree, new_lines: list) -> str:
    """Modül docstring'i ve __future__ import'larından sonra satır ekler."""
    import ast
    insert_at = 0
    for node in tree.body:
        is_doc = isinstance(node, ast.Expr) and isinstance(getattr(node, "value", None), ast.Constant) \
            and isinstance(node.value.value, str) and insert_at == 0
        is_future = isinstance(node, ast.ImportFrom) and node.module == "__future__"
        if is_doc or is_future:
            insert_at = node.end_lineno
        else:
            break
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(newline)
    lines[insert_at:insert_at] = new_lines
    return newline.join(lines)


def _add_missing_stdlib_imports(text: str, filename: str) -> str:
    """Kullanılan ama hiç bağlanmamış bilinen modüller için en üste `import X` ekler.
    Dosya parse edilemiyorsa ya da ad dosyada herhangi bir yerde tanımlıysa dokunmaz."""
    if not filename.endswith(".py"):
        return text
    import ast
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    attr_bases, loads, bound = _name_usage(tree)
    # Çıplak kullanım da sayılır (m2b3 notcli: `mp.setattr(sys, 'argv', ...)`, 12 test NameError);
    # dosyada hiç bağlanmamış bir adın okunması zaten NameError verir, import etmek yalnızca kurtarır.
    missing = sorted(((attr_bases | loads) & _AUTO_IMPORT_MODULES) - bound)
    if not missing:
        return text
    logger.info("[brain] %s: eksik import eklendi: %s", filename, ", ".join(missing))
    return _insert_lines_after_header(text, tree, [f"import {m}" for m in missing])


def _module_top_names(tree) -> set:
    """Modülün üst seviyede tanımladığı adlar (def/class/atama)."""
    import ast
    names = set()
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(n.name)
        elif isinstance(n, (ast.Assign, ast.AnnAssign)):
            for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                if isinstance(t, ast.Name):
                    names.add(t.id)
    return names


# Bilinen framework adları: modül projede zaten kullanılıyorsa (ya da stdlib ise) eksik import eklenir.
_KNOWN_FROM_IMPORTS = {
    "flask": {"Flask", "Blueprint", "jsonify", "request", "abort", "g", "current_app", "make_response",
              "render_template", "redirect", "url_for"},
    "fastapi": {"FastAPI", "APIRouter", "Depends", "HTTPException", "status", "Query", "Body"},
    "fastapi.testclient": {"TestClient"},
    "pydantic": {"BaseModel", "Field", "ConfigDict"},
    "sqlalchemy": {"create_engine", "Column", "Integer", "String", "Boolean", "DateTime", "ForeignKey",
                   "Text", "Float", "select"},
    "sqlalchemy.orm": {"sessionmaker", "declarative_base", "Session", "relationship", "DeclarativeBase"},
    "typing": {"Optional", "List", "Dict", "Any", "Union", "Tuple"},
    "dataclasses": {"dataclass", "field", "asdict"},
    "datetime": {"datetime", "date", "timedelta", "timezone"},
}
_STDLIB_FROM = {"typing", "dataclasses", "datetime"}


def _external_import_sources(names: set, root, me: str, tree) -> dict:
    """{ad: modül}: projedeki diğer .py dosyalarında `from modül import ad` olarak geçen ya da bilinen
    framework tablosunda olup modülü projede kullanılan adlar. Çakışan (iki farklı modül) adlar atlanır."""
    import ast
    seen: dict = {}
    used_mods = set()

    def _scan(t):
        for n in ast.walk(t):
            if isinstance(n, ast.ImportFrom) and n.module and not n.level:
                used_mods.add(n.module)
                for a in n.names:
                    if not a.asname and a.name in names:
                        seen.setdefault(a.name, set()).add(n.module)
            elif isinstance(n, ast.Import):
                for a in n.names:
                    used_mods.add(a.name)

    _scan(tree)
    scanned = 0
    for f in Path(root).rglob("*.py"):
        rel = f.relative_to(root).as_posix()
        if rel == me or set(rel.split("/")[:-1]) & (IGNORED_SCAN_DIRS | {".myfcli", "site-packages"}):
            continue
        scanned += 1
        if scanned > 200:
            break
        try:
            _scan(ast.parse(f.read_text(encoding="utf-8", errors="ignore")))
        except (OSError, SyntaxError):
            continue
    out = {}
    for name in names:
        mods = seen.get(name, set())
        if len(mods) == 1:
            out[name] = next(iter(mods))
            continue
        if mods:
            continue
        cands = [m for m, ns in _KNOWN_FROM_IMPORTS.items()
                 if name in ns and (m in _STDLIB_FROM or m.split(".")[0] in {u.split(".")[0] for u in used_mods})]
        if len(cands) == 1:
            out[name] = cands[0]
    return out


def _add_missing_local_imports(text: str, relative_path: str, out_dir) -> str:
    """Dosyada okunup hiç tanımlanmayan bir ad projede TEK bir modülün üst seviyesinde tanımlıysa
    `from paket.modul import ad` ekler (test14: router.py get_db'yi database.py'den import etmeyi unuttu).
    Birden çok tanım, döngüsel import riski ya da parse hatası varsa dokunmaz."""
    if not relative_path.endswith(".py") or not out_dir:
        return text
    import ast
    import builtins
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    _attr, loads, bound = _name_usage(tree)
    free = loads - bound - set(dir(builtins)) - {"__file__", "__name__", "__doc__"}
    if not free:
        return text
    root = Path(out_dir)
    me = relative_path.replace("\\", "/")
    me_mod = me[:-3].replace("/", ".")
    me_mod = me_mod[:-9] if me_mod.endswith(".__init__") else me_mod
    definers: dict = {}
    scanned = 0
    for f in root.rglob("*.py"):
        rel = f.relative_to(root).as_posix()
        parts = set(rel.split("/")[:-1])
        if rel == me or parts & (IGNORED_SCAN_DIRS | {".myfcli", "site-packages"}) or is_test_path(rel):
            continue
        scanned += 1
        if scanned > 200:
            break
        try:
            src = f.read_text(encoding="utf-8", errors="ignore")
            mtree = ast.parse(src)
        except (OSError, SyntaxError):
            continue
        hits = free & _module_top_names(mtree)
        if not hits:
            continue
        mod = rel[:-3].replace("/", ".")
        mod = mod[:-9] if mod.endswith(".__init__") else mod
        # Döngü riski: tanımlayan modül bu dosyayı import ediyorsa ekleme
        imports_me = any(
            isinstance(n, ast.ImportFrom) and n.module and (n.module == me_mod or n.module.endswith("." + me_mod.split(".")[-1])
                                                            or n.module == me_mod.split(".")[-1])
            for n in ast.walk(mtree)
        )
        if imports_me:
            continue
        for h in hits:
            definers.setdefault(h, []).append(mod)
    by_mod: dict = {}
    for name, mods in definers.items():
        if len(mods) == 1:
            by_mod.setdefault(mods[0], []).append(name)
    # Projede tanımlı olmayan adlar: başka dosyada aynen import ediliyorsa o import'u, değilse bilinen
    # framework tablosunu kullan (framework projede zaten import ediliyorsa ya da stdlib ise)
    rest = free - set(definers)
    if rest:
        for name, mod in _external_import_sources(rest, root, me, tree).items():
            by_mod.setdefault(mod, []).append(name)
    if not by_mod:
        return text
    new_lines = [f"from {m} import {', '.join(sorted(ns))}" for m, ns in sorted(by_mod.items())]
    logger.info("[brain] %s: eksik yerel import eklendi: %s", relative_path, "; ".join(new_lines))
    return _insert_lines_after_header(text, tree, new_lines)


def _node_span(node) -> tuple:
    """(ilk satır, son satır) 1-tabanlı; dekoratörler dahil."""
    start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
    return start, node.end_lineno


def salvage_truncated_python(original: Optional[str], new: str) -> str:
    """Yarıda kesilmiş .py bloğunu (token sınırı / tekrar döngüsü; kod çiti kapanmamış) kurtarır.
    b21 sepet: 4b model 150 satır yorumla 'düşündü', 4096 token'da kesildi; kesik cart.py tam dosya
    sayıldı ve apply_discount silindi. Sırayla: tekrarlanan uzun yorum satırlarını atar, parse olana dek
    sondan kırpar, mevcut dosyada da olan son (yarım) tanımı atar; sonra mevcut dosyadaki ama gelen blokta
    olmayan metotları/tanımları/import'ları geri ekler. Hiçbir şey kurtarılamazsa mevcut dosyayı döner."""
    import ast
    seen, lines = set(), []
    for line in (new or "").rstrip("\n").splitlines():
        s = line.strip()
        if s.startswith("#") and len(s) >= 20:
            if s in seen:
                continue
            seen.add(s)
        lines.append(line)
    tree = None
    for cut in range(0, min(80, len(lines)) + 1):
        try:
            tree = ast.parse("\n".join(lines[:len(lines) - cut]))
            lines = lines[:len(lines) - cut]
            break
        except SyntaxError:
            continue
    if tree is None or not tree.body:
        return original if original is not None else ""
    try:
        otree = ast.parse(original) if original else None
    except SyntaxError:
        otree = None
    funcs = (ast.FunctionDef, ast.AsyncFunctionDef)
    defs = funcs + (ast.ClassDef,)
    o_lines = original.splitlines() if original else []
    odefs = {n.name: n for n in otree.body if isinstance(n, defs)} if otree else {}

    # Son tanım büyük olasılıkla yarım: mevcut dosyada aynısı varsa at (aşağıda orijinali geri gelir)
    last = tree.body[-1]
    if isinstance(last, ast.ClassDef) and last.name in odefs and len(last.body) > 1 \
            and isinstance(last.body[-1], funcs):
        o_meths = {m.name for m in odefs[last.name].body if isinstance(m, funcs)}
        if last.body[-1].name in o_meths:
            lines = lines[:_node_span(last.body[-1])[0] - 1]
    elif isinstance(last, funcs) and last.name in odefs and len(tree.body) > 1:
        lines = lines[:_node_span(last)[0] - 1]
    while lines and not lines[-1].strip():
        lines.pop()
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return original if original is not None else ""
    if otree is None:
        return "\n".join(lines) + "\n"

    def seg(src, node):
        a, b = _node_span(node)
        return src[a - 1: b]

    # 1) Sınıflar: mevcut sınıfta olup gelen sınıfta olmayan metotları sınıf sonuna ekle (aşağıdan yukarı)
    ndefs = {n.name: n for n in tree.body if isinstance(n, defs)}
    for name in sorted((k for k in ndefs if isinstance(ndefs[k], ast.ClassDef)
                        and isinstance(odefs.get(k), ast.ClassDef)), key=lambda k: -ndefs[k].lineno):
        have = {m.name for m in ndefs[name].body if isinstance(m, funcs)}
        chunk = []
        for m in odefs[name].body:
            if isinstance(m, funcs) and m.name not in have:
                chunk += [""] + seg(o_lines, m)
        if chunk:
            end = ndefs[name].end_lineno
            lines[end:end] = chunk
    # 2) Üst seviye: eksik tanımlar sona, eksik import'lar başa
    tree = ast.parse("\n".join(lines))
    have_top = {n.name for n in tree.body if isinstance(n, defs)}
    for n in otree.body:
        if isinstance(n, defs) and n.name not in have_top:
            lines += ["", ""] + seg(o_lines, n)
    new_text = "\n".join(lines)
    imps = [ast.get_source_segment(original, n) for n in otree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    missing_imps = [i for i in imps if i and i not in new_text]
    if missing_imps:
        new_text = "\n".join(missing_imps) + "\n" + new_text
    try:
        ast.parse(new_text)
    except SyntaxError:
        return original
    return new_text.rstrip("\n") + "\n"



def _merge_partial_go(original: str, new: str, filename: str) -> str:
    """Mevcut .go dosyası için gelen blok KISMİ ise (package satırı yok ya da orijinaldeki bazı func'ları içermiyor
    ve belirgin kısa) ada göre birleştirir: aynı adlı func/metot yerinde değişir, yeni func'lar sona eklenir, yeni
    import yolları import bloğuna eklenir. _merge_partial_python'un Go karşılığı (developer'a "yalnız değişen
    fonksiyonları gönder" deniyor; Go'da bu dosyanın kalanını siliyordu)."""
    if not filename.endswith(".go"):
        return new
    from focused_repair_go import _decls
    odecls = {q: (s0, e0) for q, _n, s0, e0 in _decls(original)}
    ndecls = [(q, s0, e0) for q, _n, s0, e0 in _decls(new)]
    if not ndecls or not odecls:
        return new
    has_pkg = bool(re.search(r"^package\s+\w+", new, re.M))
    missing = set(odecls) - {q for q, _s, _e in ndecls}
    if has_pkg and not missing:
        return new
    if has_pkg and (len(new.splitlines()) > 0.7 * len(original.splitlines()) or len(ndecls) >= len(odecls)):
        return new
    if has_pkg and not ({q for q, _s, _e in ndecls} & set(odecls)):
        return new
    out = original
    for q, ns, ne in sorted(ndecls, key=lambda d: -odecls.get(d[0], (-1, -1))[0]):
        if q in odecls:
            os_, oe = odecls[q]
            out = out[:os_] + new[ns:ne] + out[oe:]
    added = [new[ns:ne] for q, ns, ne in ndecls if q not in odecls]
    if added:
        out = out.rstrip("\n") + "\n\n" + "\n\n".join(a.strip("\n") for a in added) + "\n"
    have = set(re.findall(r'"([^"\s]+)"', "\n".join(l for l in original.splitlines()
                                                     if l.startswith(("import", "\t\"")) or l.strip().startswith('"'))))
    imports = []
    for m in re.finditer(r'^import\s*\(\s*\n(.*?)^\)', new, re.M | re.S):
        imports += re.findall(r'"([^"\s]+)"', m.group(1))
    imports += re.findall(r'^import\s+(?:\w+\s+)?"([^"\s]+)"', new, re.M)
    for path in [i for i in dict.fromkeys(imports) if i not in have]:
        if re.search(r"^import\s*\(", out, re.M):
            out = re.sub(r"^import\s*\(\s*\n", lambda m: m.group(0) + f'\t"{path}"\n', out, count=1, flags=re.M)
        else:
            out = re.sub(r"^(package\s+\w+[^\n]*\n)", lambda m: m.group(1) + f'\nimport "{path}"\n', out, count=1, flags=re.M)
    print(f"  🧩 Kısmi Go bloğu birleştirildi: {filename}")
    return out



_NODE_TEST_NAMES = ("test", "describe", "it", "before", "after", "beforeEach", "afterEach")
_EXPECT_MAP = {"toBe": "strictEqual", "toEqual": "deepStrictEqual", "toStrictEqual": "deepStrictEqual"}


def _uses_other_js_runner(out_dir) -> bool:
    """package.json Jest/Mocha/Vitest/AVA/Jasmine kullanıyorsa True (global describe/it onların)."""
    import json as _json
    try:
        pkg = _json.loads((Path(out_dir) / "package.json").read_text(encoding="utf-8")) if out_dir else {}
    except (OSError, ValueError):
        return False
    deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
    script = str((pkg.get("scripts") or {}).get("test", ""))
    return any(r in deps or r in script for r in ("jest", "mocha", "vitest", "ava", "jasmine", "tap"))


def _jest_to_node_test(text: str, relative_path: str, out_dir=None) -> str:
    """node:test kullanan JS test dosyasındaki Jest kalıntılarını çevirir (4b jsapi: `beforeAll is not defined`):
    beforeAll/afterAll -> before/after, tek `done` parametreli hook/test -> (t, done), kullanılan ama import
    edilmeyen node:test adları import'a eklenir, basit expect(a).toBe/toEqual/toBeTruthy/toBeFalsy -> assert."""
    if not relative_path.endswith((".js", ".cjs", ".mjs")) or not is_test_path(relative_path):
        return text
    if not re.search(r"""(?:require\(\s*|from\s+)['"]node:test['"]""", text):
        # node:test import'u yok ama global describe/it/test kullanılıyor (Jest/Mocha alışkanlığı) ve proje başka
        # bir koşucu kullanmıyor: node:test import'u eklenir (ml4m2b1 jsenvanter: `describe is not defined`)
        if (_uses_other_js_runner(out_dir) or re.search(r"""['"](?:@jest/globals|vitest|mocha|chai)['"]""", text)
                or not re.search(r"(?<![\w.])(?:describe|it|test)\s*\(\s*['\"`]", text)):
            return text
        esm = relative_path.endswith(".mjs") or re.search(r"^\s*import\s.+\sfrom\s", text, re.M)
        line = "import { test } from 'node:test';" if esm else "const { test } = require('node:test');"
        m0 = re.match(r"(\s*(?:'use strict'|\"use strict\");?\s*\n)", text)
        text = (text[:m0.end()] + line + "\n" + text[m0.end():]) if m0 else line + "\n" + text
    from focused_repair_js import _match
    out = re.sub(r"\bbeforeAll\s*\(", "before(", text)
    out = re.sub(r"\bafterAll\s*\(", "after(", out)
    out = re.sub(r"\b((?:before|after|beforeEach|afterEach)\s*\(\s*(?:async\s*)?)\(\s*done\s*\)\s*=>",
                 r"\1(t, done) =>", out)
    out = re.sub(r"\b((?:before|after|beforeEach|afterEach)\s*\(\s*(?:async\s+)?)function\s*\(\s*done\s*\)",
                 r"\1function (t, done)", out)
    out = re.sub(r"""\b((?:test|it)\s*\(\s*(['"`]).*?\2\s*,\s*(?:async\s*)?)\(\s*done\s*\)\s*=>""", r"\1(t, done) =>", out)
    # expect(a).toBe(b) -> assert.strictEqual(a, b)
    pos = 0
    while True:
        m = re.compile(r"\bexpect\s*\(").search(out, pos)
        if not m:
            break
        a_end = _match(out, m.end() - 1)
        tail = re.match(r"\s*\.\s*(toBe|toEqual|toStrictEqual|toBeTruthy|toBeFalsy)\s*\(", out[a_end:] if a_end else "")
        if not a_end or not tail:
            pos = m.end()
            continue
        b_open = a_end + tail.end() - 1
        b_end = _match(out, b_open)
        if not b_end:
            pos = m.end()
            continue
        actual, expected, kind = out[m.end():a_end - 1], out[b_open + 1:b_end - 1].strip(), tail.group(1)
        if kind == "toBeTruthy":
            repl = f"assert.ok({actual})"
        elif kind == "toBeFalsy":
            repl = f"assert.ok(!({actual}))"
        else:
            repl = f"assert.{_EXPECT_MAP[kind]}({actual}, {expected})"
        out = out[:m.start()] + repl + out[b_end:]
        pos = m.start() + len(repl)
    if "assert." in out and not re.search(r"""\bassert\b\s*=\s*require|import\s+assert\b|\{[^}]*\bassert\b[^}]*\}\s*=\s*require""", out):
        out = "const assert = require('node:assert/strict');\n" + out
    used = [n for n in _NODE_TEST_NAMES if re.search(rf"(?<![\w.]){n}\s*\(", out)]
    m = re.search(r"""(const|let|var)\s*\{([^}]*)\}\s*=\s*require\(\s*['"]node:test['"]\s*\)""", out)
    mi = re.search(r"""import\s*\{([^}]*)\}\s*from\s*['"]node:test['"]""", out)
    if m:
        have = {x.strip().split(":")[0].strip() for x in m.group(2).split(",") if x.strip()}
        need = [n for n in used if n not in have and not re.search(rf"\b(?:const|let|var|function)\s+{n}\b", out)]
        if need:
            names = ", ".join([x.strip() for x in m.group(2).split(",") if x.strip()] + need)
            out = out[:m.start()] + f"{m.group(1)} {{ {names} }} = require('node:test')" + out[m.end():]
    elif mi:
        have = {x.strip().split(" as ")[0].strip() for x in mi.group(1).split(",") if x.strip()}
        need = [n for n in used if n not in have]
        if need:
            names = ", ".join([x.strip() for x in mi.group(1).split(",") if x.strip()] + need)
            out = out[:mi.start()] + f"import {{ {names} }} from 'node:test'" + out[mi.end():]
    else:
        dm = re.search(r"""(const|let|var)\s+(\w+)\s*=\s*require\(\s*['"]node:test['"]\s*\)\s*;?""", out)
        if dm:
            need = [n for n in used if n != dm.group(2) and not re.search(rf"\b(?:const|let|var|function)\s+{n}\b|\{{[^}}]*\b{n}\b[^}}]*\}}\s*=", out)]
            if need:
                out = out[:dm.end()] + f"\nconst {{ {', '.join(need)} }} = require('node:test');" + out[dm.end():]
    if out != text:
        print(f"  🔧 Jest kalıntısı node:test'e çevrildi: {relative_path}")
    return out


def _protect_passing_tests_lang(original: str, new: str, relative_path: str, out_dir) -> str:
    """_protect_passing_tests'in Go/JS karşılığı: son koşuda GEÇEN test fonksiyonu (Go `TestX`, JS `test('ad', ...)`)
    yeni sürümde değişmiş ya da silinmişse orijinali geri konur; yalnızca başarısız testler değişebilir
    (ml4b2 gohesap: QA test dosyasını 4 kez baştan yazdı, geçen 8 test her seferinde 0'a indi)."""
    if relative_path.endswith(".go"):
        import focused_repair_go as L
    elif relative_path.endswith((".js", ".cjs", ".mjs")):
        import focused_repair_js as L
    else:
        return new
    import json as _json
    try:
        data = _json.loads((Path(out_dir) / ".myfcli" / "test_outcomes.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return new
    prefix = relative_path + "::"
    status: dict = {}
    for k, v in data.items():
        if k.startswith(prefix):
            top = k[len(prefix):].split("/")[0] if relative_path.endswith(".go") else k[len(prefix):]
            status[top] = status.get(top, True) and v == "passed"
    passing = {t for t, ok in status.items() if ok}
    if not passing:
        return new
    odecls = {q: original[s0:e0] for q, _n, s0, e0 in L._decls(original)}
    out = new
    restored = []
    for name in sorted(passing):
        old_body = odecls.get(name)
        if old_body is None:
            continue
        loc = next(((s0, e0) for q, _n, s0, e0 in L._decls(out) if q == name), None)
        if loc is None:
            out = out.rstrip("\n") + "\n\n" + old_body.strip("\n") + "\n"
            restored.append(name)
        elif out[loc[0]:loc[1]].strip() != old_body.strip():
            out = out[:loc[0]] + old_body + out[loc[1]:]
            restored.append(name)
    if restored:
        print(f"  🛡️  {relative_path}: geçen testler korundu: {', '.join(n.replace(chr(0x2024), '.') for n in restored[:6])}")
    return out

def _syntax_error_for(relative_path: str, text: str) -> str:
    """Python dışı dillerde hızlı sözdizimi kontrolü: .go -> `gofmt -e`, .js/.cjs/.mjs -> `node --check`.
    Araç yoksa ya da dil desteklenmiyorsa ''."""
    import subprocess
    import tempfile
    try:
        if relative_path.endswith(".go"):
            cp = subprocess.run(["gofmt", "-e"], input=text, capture_output=True, text=True, timeout=30)
            return (cp.stderr or "").strip()[:400] if cp.returncode else ""
        if relative_path.endswith((".js", ".cjs", ".mjs")):
            suffix = os.path.splitext(relative_path)[1]
            with tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False, encoding="utf-8") as tf:
                tf.write(text)
            try:
                cp = subprocess.run(["node", "--check", tf.name], capture_output=True, text=True, timeout=30)
            finally:
                os.unlink(tf.name)
            return (cp.stderr or "").replace(tf.name, relative_path).strip()[:400] if cp.returncode else ""
    except (OSError, subprocess.SubprocessError):
        return ""
    return ""

def _merge_partial_python(original: str, new: str, filename: str) -> str:
    """Mevcut .py dosyası için gelen blok KISMİ ise (orijinaldeki bazı üst seviye def/class'ları içermiyor ve
    belirgin şekilde kısa) ada göre birleştirir: gelen def/class aynı adlı olanın yerine geçer, yeni adlar sona
    (`if __name__` bloğundan önce) eklenir, eksik import'lar başa eklenir, dokunulmayan tanımlar korunur.
    Küçük modeller SEARCH/REPLACE'i tutturamayıp tek fonksiyon gönderdiğinde dosyanın kalanı silinmesin diye
    (bench: 256 tam yazımın 56'sı mevcut tanımları kaybetti). Tam yeniden yazım ya da parse hatası -> dokunmaz."""
    if not filename.endswith(".py"):
        return new
    import ast
    try:
        otree, ntree = ast.parse(original), ast.parse(new)
    except SyntaxError:
        return new
    defs = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    odefs = {n.name: n for n in otree.body if isinstance(n, defs)}
    ndefs = {n.name: n for n in ntree.body if isinstance(n, defs)}
    missing = set(odefs) - set(ndefs)
    if not ndefs:
        return new
    o_lines, n_lines = original.splitlines(), new.splitlines()
    imp = (ast.Import, ast.ImportFrom)
    # Import'suz yalnızca-fonksiyon bloğu (orijinalde import varken): tanımlar aynı olsa da kısmi sayılır
    lost_imports = (not any(isinstance(n, imp) for n in ntree.body)
                    and any(isinstance(n, imp) for n in otree.body))
    if not missing and not lost_imports:
        return new
    # Kısmi blok ölçütü: metin belirgin şekilde kısa ve (eksik tanım varsa) gelen tanımlar azınlıkta
    if len(n_lines) > 0.7 * len(o_lines) or (missing and len(ndefs) >= len(odefs)):
        return new
    if not (set(ndefs) & set(odefs)):
        return new  # ortak ad yok: farklı içerik, birleştirme tahmin olur

    def seg(lines, node):
        a, b = _node_span(node)
        return lines[a - 1: b]

    out = list(o_lines)
    # 1) Aynı adlı tanımları yerinde değiştir (aşağıdan yukarı: satır numaraları kaymasın)
    for name in sorted(set(ndefs) & set(odefs), key=lambda k: -odefs[k].lineno):
        a, b = _node_span(odefs[name])
        out[a - 1: b] = seg(n_lines, ndefs[name])
    # 2) Yeni tanımları `if __name__ == "__main__":` öncesine ya da sona ekle
    added = [n for n in ntree.body if isinstance(n, defs) and n.name not in odefs]
    if added:
        merged_tree = ast.parse("\n".join(out))
        main_at = next((n.lineno for n in merged_tree.body if isinstance(n, ast.If)
                        and "__name__" in ast.dump(n.test)), None)
        chunk = []
        for n in added:
            chunk += ["", ""] + seg(n_lines, n)
        if main_at:
            out[main_at - 1: main_at - 1] = chunk[2:] + ["", ""]
        else:
            out += chunk
    # 2b) Modül seviyesi atamalar: aynı adlı atamayı değiştir, yoksa ilk tanımdan önce ekle
    def _targets(n):
        ts = n.targets if isinstance(n, ast.Assign) else [n.target]
        return tuple(sorted(t.id for t in ts if isinstance(t, ast.Name)))
    assigns = [n for n in ntree.body if isinstance(n, (ast.Assign, ast.AnnAssign)) and _targets(n)]
    if assigns:
        mtree = ast.parse("\n".join(out))
        oassign = {_targets(n): n for n in mtree.body if isinstance(n, (ast.Assign, ast.AnnAssign)) and _targets(n)}
        mdefs_at = next((n.lineno for n in mtree.body if isinstance(n, defs)), len(out) + 1)
        inserts = []
        for n in assigns:
            src = seg(n_lines, n)
            if _targets(n) in oassign:
                if seg(out, oassign[_targets(n)]) != src:
                    a, b = _node_span(oassign[_targets(n)])
                    out[a - 1: b] = src
                    mtree = ast.parse("\n".join(out))
                    oassign = {_targets(x): x for x in mtree.body
                               if isinstance(x, (ast.Assign, ast.AnnAssign)) and _targets(x)}
                    mdefs_at = next((x.lineno for x in mtree.body if isinstance(x, defs)), len(out) + 1)
            else:
                inserts += src
        if inserts:
            out[mdefs_at - 1: mdefs_at - 1] = inserts + [""]
    # 3) Orijinalde olmayan import'ları başa ekle
    have = {ast.dump(n) for n in otree.body if isinstance(n, (ast.Import, ast.ImportFrom))}
    new_imports = [n for n in ntree.body if isinstance(n, (ast.Import, ast.ImportFrom)) and ast.dump(n) not in have]
    text = "\n".join(out) + ("\n" if original.endswith("\n") else "")
    if new_imports:
        try:
            text = _insert_lines_after_header(text, ast.parse(text),
                                              ["\n".join(seg(n_lines, n)) for n in new_imports])
        except SyntaxError:
            return new
    try:
        ast.parse(text)
    except SyntaxError:
        return new
    logger.info("[brain] %s: kısmi blok birleştirildi (değişen: %s; korunan: %s)", filename,
                ", ".join(sorted(set(ndefs) & set(odefs))) or "-", ", ".join(sorted(missing)))
    return text


def _names_imported_from(module_rel: str, out_dir, exclude_rel: str) -> set:
    """Projede `from <modül> import ad` ile bu modülden import edilen adlar (tests dahil, .venv hariç)."""
    import ast
    me_mod = module_rel[:-3].replace("/", ".")
    me_mod = me_mod[:-9] if me_mod.endswith(".__init__") else me_mod
    short = me_mod.split(".")[-1]
    root = Path(out_dir)
    names, scanned = set(), 0
    for f in root.rglob("*.py"):
        rel = f.relative_to(root).as_posix()
        if rel == exclude_rel or set(rel.split("/")[:-1]) & (IGNORED_SCAN_DIRS | {".myfcli", "site-packages"}):
            continue
        scanned += 1
        if scanned > 300:
            break
        try:
            tree = ast.parse(f.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, SyntaxError):
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom) and n.module and (n.module == me_mod or n.module == short
                                                               or n.module.endswith("." + short)):
                names.update(a.name for a in n.names if a.name != "*")
    return names


def _preserve_imported_defs(original: str, new: str, relative_path: str, out_dir) -> str:
    """Tam yeniden yazım, başka dosyaların import ettiği üst seviye def/class'ı siliyorsa (yeniden adlandırma
    dahil) orijinal tanımı yeni içeriğe geri ekler. Bench b6: db.py yeniden yazılırken app.py'nin import ettiği
    create_todo/get_connection/init_db kayboldu -> ImportError. Parse hatası varsa dokunmaz."""
    if not relative_path.endswith(".py") or not out_dir or is_test_path(relative_path):
        return new
    import ast
    try:
        otree, ntree = ast.parse(original), ast.parse(new)
    except SyntaxError:
        return new
    defs = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    odefs = {n.name: n for n in otree.body if isinstance(n, defs)}
    nnames = _module_top_names(ntree) | {(a.asname or a.name).split(".")[0]
                                         for n in ntree.body if isinstance(n, (ast.Import, ast.ImportFrom))
                                         for a in n.names}
    lost = set(odefs) - nnames
    if not lost:
        return new
    needed = sorted(lost & _names_imported_from(relative_path.replace("\\", "/"), out_dir, relative_path))
    if not needed:
        return new
    o_lines = original.splitlines()
    chunk = []
    for name in needed:
        a, b = _node_span(odefs[name])
        chunk += ["", ""] + o_lines[a - 1: b]
    n_lines = new.splitlines()
    main_at = next((n.lineno for n in ntree.body if isinstance(n, ast.If) and "__name__" in ast.dump(n.test)), None)
    if main_at:
        n_lines[main_at - 1: main_at - 1] = chunk[2:] + ["", ""]
    else:
        n_lines += chunk
    out = "\n".join(n_lines) + ("\n" if new.endswith("\n") else "")
    try:
        ast.parse(out)
    except SyntaxError:
        return new
    print(f"  🛡️  {relative_path}: başka dosyaların import ettiği tanımlar korundu: {', '.join(needed)}")
    return out


def _passing_tests_for(relative_path: str, out_dir) -> set:
    """Son pytest koşusunda (myf_pytest_plugin dökümü) bu dosyada TÜM parametreleriyle geçen testler:
    {"test_x", "TestCls::test_y"}."""
    import json
    try:
        data = json.loads((Path(out_dir) / ".myfcli" / "test_outcomes.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    status: dict = {}
    prefix = relative_path.replace("\\", "/") + "::"
    for nid, outcome in data.items():
        if not nid.startswith(prefix):
            continue
        key = nid[len(prefix):].split("[", 1)[0]
        status[key] = status.get(key, True) and outcome == "passed"
    return {k for k, ok in status.items() if ok}


def _protect_passing_tests(original: str, new: str, relative_path: str, out_dir) -> str:
    """QA bir test dosyasını yeniden yazarken son koşuda GEÇEN testleri değiştirir/silerse orijinal hallerini
    geri koyar; yalnızca başarısız testler değiştirilebilir (bench b9 todoapi: QA her tur test dosyasını baştan
    yazdı, geçen 2 test 0'a indi). conftest'e ve parse edilemeyen içeriğe dokunmaz."""
    if not relative_path.endswith(".py") or not out_dir or relative_path.split("/")[-1] == "conftest.py":
        return new
    passing = _passing_tests_for(relative_path, out_dir)
    if not passing:
        return new
    import ast
    try:
        otree, ntree = ast.parse(original), ast.parse(new)
    except SyntaxError:
        return new
    o_lines, n_lines = original.splitlines(), new.splitlines()
    fdefs = (ast.FunctionDef, ast.AsyncFunctionDef)

    def members(tree):
        out = {}
        for n in tree.body:
            if isinstance(n, fdefs):
                out[n.name] = (n, None)
            elif isinstance(n, ast.ClassDef):
                for m in n.body:
                    if isinstance(m, fdefs):
                        out[f"{n.name}::{m.name}"] = (m, n)
        return out

    om, nm = members(otree), members(ntree)
    edits, appends, restored = [], [], []
    for key in sorted(passing):
        if key not in om:
            continue
        onode, ocls = om[key]
        a, b = _node_span(onode)
        osrc = o_lines[a - 1: b]
        if key in nm:
            nnode, _ = nm[key]
            na, nb = _node_span(nnode)
            if n_lines[na - 1: nb] != osrc:
                edits.append((na, nb, osrc))
                restored.append(key)
        elif ocls is None:
            appends.append(osrc)
            restored.append(key)
        else:
            ncls = next((n for n in ntree.body if isinstance(n, ast.ClassDef) and n.name == ocls.name), None)
            if ncls is not None:
                edits.append((ncls.end_lineno + 1, ncls.end_lineno, [""] + osrc))  # sınıf sonuna ekle
                restored.append(key)
    if not restored:
        return new
    for a, b, src in sorted(edits, key=lambda e: -e[0]):
        n_lines[a - 1: b] = src
    for src in appends:
        n_lines += ["", ""] + src
    out = "\n".join(n_lines) + ("\n" if new.endswith("\n") else "")
    try:
        ast.parse(out)
    except SyntaxError:
        return new
    print(f"  🔒 {relative_path}: geçen testler korundu (yalnızca başarısızlar değişebilir): {', '.join(restored[:6])}")
    return out


def _find_test_node(tree, parts: list):
    """["TestCls", "test_y"] / ["test_x"] -> fonksiyon düğümü (iç içe sınıflar dahil) ya da None."""
    import ast
    body = tree.body
    for i, name in enumerate(parts):
        node = next((n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                     and n.name == name), None)
        if node is None:
            return None
        if i == len(parts) - 1:
            return node if not isinstance(node, ast.ClassDef) else None
        body = node.body
    return None


def _import_lines_for(tree, lines: list, used: set, existing_text: str) -> list:
    """`tree`deki üst seviye import'lardan `used` adlardan birini bağlayan ve `existing_text`te olmayan satırlar."""
    import ast
    out = []
    for n in tree.body:
        if not isinstance(n, (ast.Import, ast.ImportFrom)):
            continue
        bound = {(a.asname or a.name).split(".")[0] for a in n.names}
        src = lines[n.lineno - 1: n.end_lineno]
        if bound & used and "\n".join(src) not in existing_text:
            out += src
    return out


def _protect_passing_fixtures(original: str, new: str, relative_path: str, out_dir) -> str:
    """conftest.py yeniden yazılırken YALNIZCA geçen testlerin (doğrudan ya da başka fixture üzerinden)
    kullandığı fixture'lar değiştirilir/silinirse orijinal hallerini geri koyar; başarısız bir testin de
    kullandığı fixture serbesttir (bench b11 csvrapor: tek fixture'da `temp_path = f.name` eksikti, QA her tur
    conftest'i baştan yazıp diğer fixture'ları bozdu, 7 geçen -> 4)."""
    if relative_path.split("/")[-1] != "conftest.py" or not out_dir:
        return new
    import ast
    import json
    try:
        data = json.loads((Path(out_dir) / ".myfcli" / "test_outcomes.json").read_text(encoding="utf-8"))
        otree, ntree = ast.parse(original), ast.parse(new)
    except (OSError, ValueError, SyntaxError):
        return new
    fdefs = (ast.FunctionDef, ast.AsyncFunctionDef)
    ofix = {n.name: n for n in otree.body if isinstance(n, fdefs) and _is_fixture_def(n)}
    if not ofix:
        return new

    def _params(fn) -> set:
        return {a.arg for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs}

    deps = {name: _params(n) & set(ofix) for name, n in ofix.items()}
    autouse = {name for name, n in ofix.items() for d in n.decorator_list if isinstance(d, ast.Call)
               and any(k.arg == "autouse" and getattr(k.value, "value", False) is True for k in d.keywords)}
    base = relative_path.rsplit("/", 1)[0] + "/" if "/" in relative_path else ""
    trees: dict = {}
    users: dict = {name: [] for name in ofix}
    for nid, outcome in data.items():
        path, _, rest = nid.partition("::")
        if not rest or not path.startswith(base):
            continue
        if path not in trees:
            try:
                trees[path] = ast.parse((Path(out_dir) / path).read_text(encoding="utf-8"))
            except (OSError, ValueError, SyntaxError):
                trees[path] = None
        node = _find_test_node(trees[path], rest.split("[", 1)[0].split("::")) if trees[path] else None
        if node is None:
            continue
        stack, seen = list((_params(node) & set(ofix)) | autouse), set()
        while stack:
            f = stack.pop()
            if f not in seen:
                seen.add(f)
                stack += deps.get(f, ())
        for f in seen:
            users[f].append(outcome == "passed")
    protected = sorted(f for f, u in users.items() if u and all(u))
    if not protected:
        return new
    o_lines, n_lines = original.splitlines(), new.splitlines()
    ndefs = {n.name: n for n in ntree.body if isinstance(n, fdefs)}
    edits, appends, restored = [], [], []
    for name in protected:
        a, b = _node_span(ofix[name])
        osrc = o_lines[a - 1: b]
        if name in ndefs:
            na, nb = _node_span(ndefs[name])
            if n_lines[na - 1: nb] != osrc:
                edits.append((na, nb, osrc))
                restored.append(name)
        else:
            appends.append(osrc)
            restored.append(name)
    if not restored:
        return new
    for a, b, src in sorted(edits, key=lambda e: -e[0]):
        n_lines[a - 1: b] = src
    for src in appends:
        n_lines += ["", ""] + src
    used = {x.id for name in restored for x in ast.walk(ofix[name]) if isinstance(x, ast.Name)}
    imports = _import_lines_for(otree, o_lines, used, "\n".join(n_lines))
    if imports:
        n_lines = imports + n_lines
    out = "\n".join(n_lines) + ("\n" if new.endswith("\n") else "")
    try:
        ast.parse(out)
    except SyntaxError:
        return new
    print(f"  🔒 {relative_path}: yalnızca geçen testlerin kullandığı fixture'lar korundu: {', '.join(restored[:6])}")
    return out


def _move_tests_out_of_conftest(text: str, relative_path: str, out_dir, agent_name: str = "") -> str:
    """conftest.py'ye yazılan test_* fonksiyonları / Test* sınıfları pytest tarafından HİÇ toplanmaz (bench b11
    sepet: QA testleri conftest'te düzeltti, çalışan test dosyası hiç değişmedi). Onları aynı dizindeki test
    dosyasına taşır: aynı adlı tanım varsa yerine geçer (geçen test koruması uygulanır), yoksa sona eklenir.
    Geriye testlerden arındırılmış conftest metnini döndürür."""
    if relative_path.split("/")[-1] != "conftest.py" or not out_dir:
        return text
    import ast
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    fdefs = (ast.FunctionDef, ast.AsyncFunctionDef)
    nodes = [n for n in tree.body if (isinstance(n, fdefs) and n.name.startswith("test") and not _is_fixture_def(n))
             or (isinstance(n, ast.ClassDef) and n.name.startswith("Test"))]  # test_* adlı fixture'lar kalır
    if not nodes:
        return text
    rel_dir = relative_path.rsplit("/", 1)[0] if "/" in relative_path else ""
    dir_path = Path(out_dir) / rel_dir
    siblings = sorted(set(dir_path.glob("test_*.py")) | set(dir_path.glob("*_test.py")))
    names = {n.name for n in nodes}
    target = None
    for p in siblings:
        try:
            if names & {n.name for n in ast.parse(p.read_text(encoding="utf-8")).body if hasattr(n, "name")}:
                target = p
                break
        except (OSError, ValueError, SyntaxError):
            continue
    if target is None:
        target = siblings[0] if siblings else dir_path / "test_from_conftest.py"
    target_rel = f"{rel_dir}/{target.name}" if rel_dir else target.name
    try:
        ttext = target.read_text(encoding="utf-8") if target.exists() else ""
        ttree = ast.parse(ttext)
    except (OSError, ValueError, SyntaxError):
        return text
    lines, t_lines = text.splitlines(), ttext.splitlines()
    tdefs = {n.name: n for n in ttree.body if isinstance(n, fdefs + (ast.ClassDef,))}
    replaces, appends = [], []
    for n in nodes:
        a, b = _node_span(n)
        if n.name in tdefs:
            replaces.append((*_node_span(tdefs[n.name]), lines[a - 1: b]))
        else:
            appends.append(lines[a - 1: b])
    for a, b, src in sorted(replaces, key=lambda e: -e[0]):
        t_lines[a - 1: b] = src
    for src in appends:
        t_lines += ["", ""] + src
    used = {x.id for n in nodes for x in ast.walk(n) if isinstance(x, ast.Name)}
    imports = _import_lines_for(tree, lines, used, ttext)
    if "pytest" in used and not re.search(r"^import pytest", ttext, re.M) and "import pytest" not in imports:
        imports = ["import pytest"] + imports
    if imports:
        last_imp = max((n.end_lineno for n in ttree.body if isinstance(n, (ast.Import, ast.ImportFrom))), default=0)
        t_lines[last_imp:last_imp] = imports
    new_t = "\n".join(t_lines).strip("\n") + "\n"
    try:
        ast.parse(new_t)
    except SyntaxError:
        return text
    if ttext:
        new_t = _protect_passing_tests(ttext, new_t, target_rel, out_dir)
    if new_t != ttext:
        target.write_text(new_t, encoding="utf-8")
        _emit_file_written(target_rel, ttext or None, new_t, new_t, agent_name)
    for n in sorted(nodes, key=lambda n: -n.lineno):
        a, b = _node_span(n)
        del lines[a - 1: b]
    out = re.sub(r"\n{3,}", "\n\n\n", "\n".join(lines)).strip("\n") + "\n"
    print(f"  📦 {relative_path}: conftest'teki {len(nodes)} test tanımı {target_rel} dosyasına taşındı "
          f"(conftest'teki testler pytest tarafından çalıştırılmaz)")
    return out


def _top_level_imported_modules(tree) -> set:
    """Modülün üst seviyede (import anında) yüklediği modül adları."""
    import ast
    mods = set()
    for n in tree.body:
        if isinstance(n, ast.ImportFrom) and n.module and not n.level:
            mods.add(n.module)
        elif isinstance(n, ast.Import):
            mods.update(a.name for a in n.names)
    return mods


def _fix_shadowed_local_imports(text: str, relative_path: str, out_dir) -> str:
    """`from models import add_todo` + aynı dosyada `def add_todo():` (view) -> view içindeki
    `add_todo(conn, title)` kendini çağırır: "add_todo() takes 0 positional arguments but 2 were given" (bench b14
    todoapi). Yerel tanımın alamayacağı kadar çok konumsal argümanla yapılan çağrılar import edilen fonksiyona
    aittir: import `X as _<modül>_X` olarak yeniden adlandırılır ve yalnızca o çağrılar yönlendirilir."""
    if not relative_path.endswith(".py") or not out_dir or is_test_path(relative_path):
        return text
    import ast
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    root = Path(out_dir)
    fdefs = (ast.FunctionDef, ast.AsyncFunctionDef)
    local_defs = {n.name: n for n in tree.body if isinstance(n, fdefs)}
    edits = []  # (satır, bayt_kolon_başı, bayt_kolon_sonu, yeni) ya da ("span", a, b, kaynak)
    renamed = []
    for node in tree.body:
        if not (isinstance(node, ast.ImportFrom) and node.module and not node.level):
            continue
        base = root / node.module.replace(".", "/")
        if not (base.with_suffix(".py").is_file() or (base / "__init__.py").is_file()):
            continue
        changed_alias = False
        for alias in node.names:
            bound = alias.asname or alias.name
            fn = local_defs.get(bound)
            if fn is None or fn.lineno < node.lineno or fn.args.vararg:
                continue
            max_pos = len(fn.args.posonlyargs) + len(fn.args.args)
            calls = [c for c in ast.walk(tree) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
                     and c.func.id == bound and not any(isinstance(a, ast.Starred) for a in c.args)
                     and len(c.args) > max_pos]
            if not calls:
                continue
            new_name = f"_{node.module.split('.')[-1]}_{alias.name}"
            for c in calls:
                edits.append((c.func.lineno, c.func.col_offset, c.func.end_col_offset, new_name))
            alias.asname = new_name
            changed_alias = True
            renamed.append(f"{bound} -> {new_name}")
        if changed_alias:
            edits.append(("span", node.lineno, node.end_lineno, ast.unparse(node)))
    if not renamed:
        return text
    lines = text.splitlines()

    def _key(e):
        return (e[1], 0) if e[0] == "span" else (e[0], e[1])

    for e in sorted(edits, key=_key, reverse=True):
        if e[0] == "span":
            _, a, b, src = e
            lines[a - 1: b] = [src]
        else:
            ln, c0, c1, new = e
            raw = lines[ln - 1].encode("utf-8")
            lines[ln - 1] = (raw[:c0] + new.encode("utf-8") + raw[c1:]).decode("utf-8")
    out = "\n".join(lines) + ("\n" if text.endswith("\n") else "")
    try:
        ast.parse(out)
    except SyntaxError:
        return text
    print(f"  🪞 {relative_path}: aynı adlı yerel tanımın gölgelediği import yeniden adlandırıldı: {', '.join(renamed)}")
    return out


def _drop_shadowed_test_duplicates(relative_path: str, out_dir) -> None:
    """Aynı adlı ikinci test modülü (kökte test_x.py + tests/test_x.py, ikisinde de __init__.py yok) pytest'in
    tüm suite'i "import file mismatch" ile toplayamamasına yol açar (b26 envanter: 0/1). Yeni yazılan dosya
    güncel olandır; paket dışındaki eski aynı adlı kopyalar silinir."""
    name = relative_path.split("/")[-1]
    if not out_dir or not name.endswith(".py") or not (name.startswith("test_") or name.endswith("_test.py")):
        return
    root = Path(out_dir)
    mine = root / relative_path
    if (mine.parent / "__init__.py").exists():
        return
    try:
        others = [p for p in root.rglob(name)
                  if p.is_file() and p.resolve() != mine.resolve()
                  and not any(x in p.relative_to(root).parts for x in IGNORED_SCAN_DIRS)
                  and not (p.parent / "__init__.py").exists()]
    except OSError:
        return
    for p in others:
        try:
            p.unlink()
        except OSError:
            continue
        rel = p.relative_to(root).as_posix()
        logger.info("[brain] Aynı adlı bayat test modülü silindi: %s (yeni: %s)", rel, relative_path)
        print(f"  🧽 {rel}: {relative_path} ile aynı adlı (pytest import çakışması); bayat kopya silindi")


def _dedupe_moved_tests(text: str, relative_path: str, out_dir) -> None:
    """Gerçek test dosyası yazıldığında, conftest'ten taşınmış eski kopyalar (test_from_conftest.py) aynı adlı
    tanımları bayat ikinci kopya olarak koşmasın: örtüşenler silinir, test kalmazsa dosya silinir."""
    name = relative_path.split("/")[-1]
    if not out_dir or not name.startswith("test_") or name == "test_from_conftest.py" or not name.endswith(".py"):
        return
    import ast
    moved = (Path(out_dir) / relative_path).parent / "test_from_conftest.py"
    if not moved.is_file():
        return
    try:
        mtext = moved.read_text(encoding="utf-8")
        mtree, tree = ast.parse(mtext), ast.parse(text)
    except (OSError, ValueError, SyntaxError):
        return
    mine = {n.name for n in tree.body if hasattr(n, "name")}
    dup = [n for n in mtree.body if getattr(n, "name", None) in mine]
    if not dup:
        return
    lines = mtext.splitlines()
    for n in sorted(dup, key=lambda n: -n.lineno):
        a, b = _node_span(n)
        del lines[a - 1: b]
    out = "\n".join(lines).strip("\n") + "\n"
    try:
        left = ast.parse(out)
    except SyntaxError:
        return
    if not any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) for n in left.body):
        moved.unlink()
        print(f"  🧽 {moved.name}: tüm testler {relative_path} içinde yeniden yazıldı; bayat kopya silindi")
    else:
        moved.write_text(out, encoding="utf-8")
        print(f"  🧽 {moved.name}: {relative_path} ile çakışan {len(dup)} bayat test kopyası silindi")


def _drop_cyclic_unused_imports(text: str, relative_path: str, out_dir) -> str:
    """Döngüsel import kırıcı (test18: models.py `from app import create_app` + app.py `from models import ...`
    -> partially initialized module). Üst seviyedeki `from yerel import X` satırından, karşı modül de bu dosyayı
    üst seviyede import ediyorsa ve X burada hiç okunmuyor ya da üst seviyede yeniden tanımlanıyorsa X düşürülür.
    Sonuç parse edilemiyorsa dokunmaz."""
    if not relative_path.endswith(".py") or not out_dir:
        return text
    import ast
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    root = Path(out_dir)
    me = relative_path.replace("\\", "/")
    me_mod = me[:-3].replace("/", ".")
    me_mod = me_mod[:-9] if me_mod.endswith(".__init__") else me_mod
    me_short = me_mod.split(".")[-1]
    _attr, loads, _bound = _name_usage(tree)
    top = _module_top_names(tree)
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(newline)
    changed = []
    for node in reversed(tree.body):
        if not (isinstance(node, ast.ImportFrom) and node.module and not node.level):
            continue
        base = root / node.module.replace(".", "/")
        other = base.with_suffix(".py") if base.with_suffix(".py").is_file() else base / "__init__.py"
        if not other.is_file() or other.resolve() == (root / me).resolve():
            continue
        try:
            omods = _top_level_imported_modules(ast.parse(other.read_text(encoding="utf-8", errors="ignore")))
        except (OSError, SyntaxError):
            continue
        if not any(m == me_mod or m == me_short or m.endswith("." + me_short) for m in omods):
            continue
        keep, drop = [], []
        for a in node.names:
            local = a.asname or a.name
            (drop if a.name != "*" and (local not in loads or local in top) else keep).append(a)
        if not drop:
            continue
        repl = []
        if keep:
            names = ", ".join(a.name + (f" as {a.asname}" if a.asname else "") for a in keep)
            indent = lines[node.lineno - 1][: len(lines[node.lineno - 1]) - len(lines[node.lineno - 1].lstrip())]
            repl = [f"{indent}from {node.module} import {names}"]
        lines[node.lineno - 1: node.end_lineno] = repl
        changed.append(f"{node.module}: {', '.join(a.name for a in drop)}")
    if not changed:
        return text
    out = newline.join(lines)
    try:
        ast.parse(out)
    except SyntaxError:
        return text
    logger.info("[brain] %s: döngüsel ve kullanılmayan import kaldırıldı: %s", relative_path, "; ".join(changed))
    return out


def _fix_dataclass_field_order(text: str, filename: str) -> str:
    """@dataclass'ta varsayılanlı alandan sonra varsayılansız alan gelirse (TypeError: non-default argument
    follows default argument) varsayılansızları öne alır; göreli sıra korunur. Yalnızca tek satırlık alanlar,
    kw_only olmayan sınıflar ve sonucu parse edilebilen durumlarda dokunur."""
    if not filename.endswith(".py") or "dataclass" not in text:
        return text
    import ast
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(newline)
    changed = False
    for cls in [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]:
        decos = [ast.unparse(d) for d in cls.decorator_list]
        if not any("dataclass" in d for d in decos) or any("kw_only" in d for d in decos):
            continue
        fields = [n for n in cls.body if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)
                  and "ClassVar" not in ast.unparse(n.annotation) and "KW_ONLY" not in ast.unparse(n.annotation)]
        if any(f.lineno != f.end_lineno for f in fields):
            continue
        seen_default, bad = False, False
        for f in fields:
            if f.value is not None:
                seen_default = True
            elif seen_default:
                bad = True
        if not bad:
            continue
        slots = [f.lineno - 1 for f in fields]
        ordered = [f for f in fields if f.value is None] + [f for f in fields if f.value is not None]
        src = [lines[f.lineno - 1] for f in ordered]
        for slot, line in zip(slots, src):
            lines[slot] = line
        changed = True
    if not changed:
        return text
    out = newline.join(lines)
    try:
        ast.parse(out)
    except SyntaxError:
        return text
    logger.info("[brain] %s: dataclass alan sırası düzeltildi (varsayılansızlar öne)", filename)
    return out


_BUILTIN_FIXTURES = frozenset({"tmp_path", "tmp_path_factory", "tmpdir", "tmpdir_factory", "monkeypatch",
                               "capsys", "capfd", "caplog", "request", "recwarn"})


def _decorate_conftest_fixtures(text: str, test_trees: list) -> str:
    """conftest.py'de @pytest.fixture'ı unutulmuş fonksiyonları dekore eder (bench b1 csvrapor: 12 tur
    `fixture 'sample_csv_data' not found`). Koşul: test fonksiyonlarınca parametre olarak isteniyor ya da
    kendisi fixture parametresi (tmp_path, başka conftest fonksiyonu...) alıyor; ve hiçbir yerde doğrudan
    çağrılmıyor. Parse edilemiyorsa dokunmaz."""
    import ast
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    funcs = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    if not funcs:
        return text
    requested, called = set(), set()
    for t in [tree] + list(test_trees):
        for n in ast.walk(t):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and (n.name.startswith("test") or n.name in funcs):
                requested.update(a.arg for a in n.args.args)
            elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
                called.add(n.func.id)
    targets = []
    for name, fn in funcs.items():
        if fn.decorator_list or name.startswith(("_", "test", "pytest_")) or name in called:
            continue
        params = {a.arg for a in fn.args.args}
        if name in requested or params & (_BUILTIN_FIXTURES | set(funcs)):
            targets.append(fn)
    if not targets:
        return text
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(newline)
    for fn in sorted(targets, key=lambda f: -f.lineno):
        line = lines[fn.lineno - 1]
        indent = line[: len(line) - len(line.lstrip())]
        lines.insert(fn.lineno - 1, f"{indent}@pytest.fixture")
    out = newline.join(lines)
    try:
        ast.parse(out)
    except SyntaxError:
        return text
    logger.info("[brain] conftest: @pytest.fixture eklendi: %s", ", ".join(f.name for f in targets))
    return _add_missing_stdlib_imports(out, "conftest.py")


def _is_fixture_def(fn) -> bool:
    import ast
    for d in fn.decorator_list:
        d = d.func if isinstance(d, ast.Call) else d
        if (isinstance(d, ast.Attribute) and d.attr == "fixture") or (isinstance(d, ast.Name) and d.id == "fixture"):
            return True
    return False


# Eklenti fixture'ları (pytest-flask, pytest-mock, pytest-django...): projede tanımlı olmasalar da geçerli olabilirler
_PLUGIN_FIXTURE_NAMES = frozenset({"client", "app", "db", "mocker", "event_loop", "live_server", "settings", "rf",
                                   "admin_client", "httpx_mock", "requests_mock", "benchmark", "faker", "subtests",
                                   "capteesys", "capsysbinary", "capfdbinary", "pytestconfig", "doctest_namespace",
                                   "record_property", "record_testsuite_property", "record_xml_attribute"})


def _setup_method_fixtures(text: str, fixtures: set) -> str:
    """pytest `setup_method`'a fixture vermez: `def setup_method(self, tmp_path)` içinde tmp_path bağlı metot
    olur ("unsupported operand type(s) for /: 'method' and 'str'", n9b1 notcli 8 hata). Fixture isteyen
    setup_method, aynı gövdeyle `@pytest.fixture(autouse=True)` metoduna çevrilir."""
    import ast
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    known = set(fixtures) | _BUILTIN_FIXTURES
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(newline)
    hits = []
    for cls in ast.walk(tree):
        if not isinstance(cls, ast.ClassDef):
            continue
        for fn in cls.body:
            if (isinstance(fn, ast.FunctionDef) and fn.name == "setup_method" and not fn.decorator_list
                    and len(fn.args.args) >= 2 and fn.args.args[0].arg == "self"
                    and all(a.arg in known for a in fn.args.args[1:])):
                hits.append(fn)
    if not hits:
        return text
    for fn in sorted(hits, key=lambda f: -f.lineno):
        line = lines[fn.lineno - 1]
        indent = line[:len(line) - len(line.lstrip())]
        lines[fn.lineno - 1] = line.replace("def setup_method(", "def _autouse_setup(", 1)
        lines.insert(fn.lineno - 1, f"{indent}@pytest.fixture(autouse=True)")
    out = newline.join(lines)
    if not re.search(r"^\s*import pytest\b", out, re.M):
        out = "import pytest" + newline + out
    try:
        ast.parse(out)
    except SyntaxError:
        return text
    return out


def _rename_unknown_fixture_params(text: str, fixtures: set) -> str:
    """Test fonksiyonu tanımsız bir fixture istiyor ama tek bir yakın adlı fixture var (m2b5 csvrapor:
    `def test_x(sample_csv)` + conftest'te yalnızca `sample_csv_path` -> "fixture 'sample_csv' not found").
    Parametre ve fonksiyon içindeki kullanımları o fixture'ın adına çevrilir. Eşleşme tek değilse dokunmaz."""
    import ast
    import difflib
    if not fixtures:
        return text
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    known = set(fixtures) | _BUILTIN_FIXTURES | _PLUGIN_FIXTURE_NAMES | {"self", "cls"}
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(newline)
    spans = []   # (satır, başlangıç, bitiş, yeni ad)
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or not fn.name.startswith("test"):
            continue
        deco = " ".join(ast.unparse(d) for d in fn.decorator_list)
        if "parametrize" in deco or "usefixtures" in deco:
            continue
        for a in fn.args.args + fn.args.kwonlyargs:
            name = a.arg
            if name in known:
                continue
            cands = [f for f in fixtures if f.startswith(name + "_") or name.startswith(f + "_") or f.endswith("_" + name)]
            if len(cands) != 1:
                cands = difflib.get_close_matches(name, sorted(fixtures), n=2, cutoff=0.85)
            if len(cands) != 1 or cands[0] in {x.arg for x in fn.args.args + fn.args.kwonlyargs}:
                continue
            target = cands[0]
            spans.append((a.lineno, a.col_offset, a.col_offset + len(name), target))
            for n in ast.walk(fn):
                if isinstance(n, ast.Name) and n.id == name:
                    spans.append((n.lineno, n.col_offset, n.end_col_offset, target))
    if not spans:
        return text
    for ln, a, b, target in sorted(set(spans), key=lambda x: (-x[0], -x[1])):
        line = lines[ln - 1]
        lines[ln - 1] = line[:a] + target + line[b:]
    out = newline.join(lines)
    try:
        ast.parse(out)
    except SyntaxError:
        return text
    return out


def _inject_fixture_params(text: str, fixtures: set) -> str:
    """Fixture/test fonksiyonu gövdesinde parametre olarak alınmadan adıyla kullanılan fixture'ı parametreye
    ekler (bench b3 sepet: `cart.add(product_with_low_price, 3)` -> 'FixtureFunctionDefinition' object has no
    attribute 'price'). Yalnızca tek satırlık `def ...(...)` imzaları; ad fonksiyonda yerel atanıyorsa dokunmaz."""
    import ast
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    if not fixtures:
        return text
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(newline)
    edits = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not (fn.name.startswith("test") or _is_fixture_def(fn)):
            continue
        a = fn.args
        if a.vararg or a.kwarg or a.kwonlyargs or a.defaults:
            continue
        params = {x.arg for x in a.posonlyargs + a.args}
        loads, stores = set(), set()
        for n in ast.walk(fn):
            if n is fn:
                continue
            if isinstance(n, ast.Name):
                (loads if isinstance(n.ctx, ast.Load) else stores).add(n.id)
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                stores.add(n.name)
        need = sorted((loads & fixtures) - params - stores - {fn.name})
        if not need:
            continue
        line = lines[fn.lineno - 1]
        head = f"def {fn.name}("
        i = line.find(head)
        j = line.find(")", i)
        if i < 0 or j < 0 or line.count("(") != 1:
            continue
        inner = line[i + len(head): j]
        joined = (inner.rstrip() + ", " if inner.strip() else "") + ", ".join(need)
        edits.append((fn.lineno - 1, line[: i + len(head)] + joined + line[j:], fn.name, need))
    if not edits:
        return text
    for idx, new_line, _n, _need in edits:
        lines[idx] = new_line
    out = newline.join(lines)
    try:
        ast.parse(out)
    except SyntaxError:
        return text
    logger.info("[brain] fixture parametresi eklendi: %s",
                "; ".join(f"{n}({', '.join(nd)})" for _i, _l, n, nd in edits))
    return out


def _prefer_self_attrs(text: str, names: set) -> str:
    """Test sınıfı metodunda çıplak kullanılan fixture adı, sınıf `self.<ad>` atıyorsa `self.<ad>` yapılır
    (m2b3 banka: setup_method `self.bank = Bank()`, test `bank.save(path)` -> modül fixture fonksiyonu:
    'FixtureFunctionDefinition' object has no attribute 'save'). Parametre ya da yerel atanan adlara dokunmaz."""
    import ast
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(newline)
    spots = []
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        methods = [m for m in cls.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))]
        attrs = {n.attr for m in methods for n in ast.walk(m)
                 if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store)
                 and isinstance(n.value, ast.Name) and n.value.id == "self"}
        cand = attrs & names
        if not cand:
            continue
        for m in methods:
            args = m.args.posonlyargs + m.args.args
            if not args or args[0].arg != "self":
                continue
            params = {a.arg for a in args + m.args.kwonlyargs}
            stores = {n.id for n in ast.walk(m) if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load)}
            for n in ast.walk(m):
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id in cand \
                        and n.id not in params and n.id not in stores and n.lineno == n.end_lineno:
                    spots.append((n.lineno - 1, n.col_offset, n.end_col_offset, n.id))
    if not spots:
        return text
    for ln, a, b, name in sorted(spots, key=lambda x: (x[0], x[1]), reverse=True):
        line = lines[ln].encode("utf-8")
        lines[ln] = (line[:a] + b"self." + line[a:b] + line[b:]).decode("utf-8")
    out = newline.join(lines)
    try:
        ast.parse(out)
    except SyntaxError:
        return text
    logger.info("[brain] self özniteliğine bağlandı: %s", ", ".join(sorted({x[3] for x in spots})))
    return out


def _drop_builtin_fixture_overrides(text: str, relative_path: str = "conftest.py") -> str:
    """conftest'te pytest'in yerleşik fixture'larını (tmp_path, monkeypatch, capsys ...) EZEN tanımları siler
    (bench b13 todoapi: `def tmp_path(request)` tests/test.db döndürdü; her test aynı dosyayı paylaştı,
    `unable to open database file`). Yerleşik fixture her zaman daha doğru davranır."""
    import ast
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    names = _BUILTIN_FIXTURES - {"request"}
    nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
             and n.name in names and _is_fixture_def(n)]
    if not nodes:
        return text
    lines = text.splitlines()
    for n in sorted(nodes, key=lambda n: -n.lineno):
        a, b = _node_span(n)
        del lines[a - 1: b]
    out = re.sub(r"\n{3,}", "\n\n\n", "\n".join(lines)).strip("\n") + "\n"
    try:
        ast.parse(out)
    except SyntaxError:
        return text
    print(f"  🧹 {relative_path}: pytest yerleşik fixture'ını ezen tanım silindi: {', '.join(n.name for n in nodes)}")
    return out


def _fix_project_conftests(out_dir) -> list:
    """Projedeki tüm conftest.py dosyalarına _decorate_conftest_fixtures uygular; ardından conftest ve test
    dosyalarında parametre olmadan kullanılan fixture'ları parametreye ekler. Değişen dosyaları döner."""
    import ast
    root = Path(out_dir)
    skip = IGNORED_SCAN_DIRS | {".myfcli", "site-packages"}
    files = [f for f in root.rglob("*.py") if not set(f.relative_to(root).parts[:-1]) & skip]
    tests = []
    for f in files:
        rel = f.relative_to(root).as_posix()
        if is_test_path(rel) and f.name != "conftest.py":
            try:
                tests.append(ast.parse(f.read_text(encoding="utf-8", errors="ignore")))
            except (OSError, SyntaxError):
                pass
    changed = []
    for f in files:
        if f.name != "conftest.py":
            continue
        try:
            src = f.read_text(encoding="utf-8")
        except OSError:
            continue
        new = _drop_builtin_fixture_overrides(_decorate_conftest_fixtures(src, tests), f.relative_to(root).as_posix())
        if new != src:
            f.write_text(new, encoding="utf-8")
            changed.append(f.relative_to(root).as_posix())
    # Fixture adları: conftest'lerdeki dekore fonksiyonlar
    fixtures = set()
    for f in files:
        if f.name == "conftest.py":
            try:
                t = ast.parse(f.read_text(encoding="utf-8", errors="ignore"))
            except (OSError, SyntaxError):
                continue
            fixtures.update(n.name for n in t.body
                            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_fixture_def(n))
    for f in files:
        rel = f.relative_to(root).as_posix()
        if not is_test_path(rel) and f.name != "conftest.py":
            continue
        try:
            src = f.read_text(encoding="utf-8")
            _own = {n.name for n in ast.parse(src).body
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_fixture_def(n)}
        except (OSError, SyntaxError):
            continue
        new = _setup_method_fixtures(src, fixtures | _own)
        if fixtures | _own:
            # aynı dosyadaki fixture'lar da sayılır; sınıf self.<ad> tutuyorsa önce ona bağla
            new = _inject_fixture_params(_prefer_self_attrs(_rename_unknown_fixture_params(new, fixtures | _own),
                                                            fixtures | _own), fixtures | _own)
        if new != src:
            f.write_text(new, encoding="utf-8")
            if rel not in changed:
                changed.append(rel)
    # Tek nesne döndüren fixture'ı tuple olarak açan atamalar (conftest + test dosyaları)
    single = set()
    for f in files:
        if f.name == "conftest.py":
            try:
                single |= _single_value_fixtures(ast.parse(f.read_text(encoding="utf-8", errors="ignore")))
            except (OSError, SyntaxError):
                pass
    for f in files:
        rel = f.relative_to(root).as_posix()
        if not is_test_path(rel) and f.name != "conftest.py":
            continue
        try:
            src = f.read_text(encoding="utf-8")
            _t = ast.parse(src)
            _own = {n.name for n in _t.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_fixture_def(n)}
            local = (single - _own) | _single_value_fixtures(_t)
        except (OSError, SyntaxError):
            continue
        new = _fix_fixture_tuple_unpack(src, local, rel)
        if new != src:
            f.write_text(new, encoding="utf-8")
            if rel not in changed:
                changed.append(rel)
    # conftest'teki fixture OLMAYAN yardımcıyı import etmeden kullanan test dosyalarına tanımı kopyala
    for f in files:
        conf = f.parent / "conftest.py"
        if f.name == "conftest.py" or not conf.exists() or not is_test_path(f.relative_to(root).as_posix()):
            continue
        try:
            src, csrc = f.read_text(encoding="utf-8"), conf.read_text(encoding="utf-8")
        except OSError:
            continue
        new = _copy_conftest_helpers(src, csrc)
        if new != src:
            f.write_text(new, encoding="utf-8")
            rel = f.relative_to(root).as_posix()
            print(f"  📋 {rel}: conftest'teki yardımcı tanım(lar) test dosyasına kopyalandı (import edilmeden kullanılıyordu)")
            if rel not in changed:
                changed.append(rel)
    return changed


def _single_value_fixtures(tree) -> set:
    """Tüm return/yield değerleri tek nesne olan (tuple değil, None değil) fixture adları."""
    import ast
    out = set()
    for n in tree.body:
        if not (isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_fixture_def(n)):
            continue
        vals, stack = [], list(n.body)
        while stack:
            x = stack.pop()
            if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            if isinstance(x, ast.Return):
                vals.append(x.value)
            elif isinstance(x, ast.Expr) and isinstance(x.value, (ast.Yield, ast.YieldFrom)):
                vals.append(x.value.value)
            stack.extend(ast.iter_child_nodes(x))
        if vals and all(v is not None and not isinstance(v, (ast.Tuple, ast.List, ast.Constant)) for v in vals):
            out.add(n.name)
    return out


def _fix_fixture_tuple_unpack(text: str, single: set, relative_path: str = "") -> str:
    """`inv, _ = inventory` ama `inventory` fixture'ı tek nesne döndürüyor -> TypeError: cannot unpack
    non-iterable X object (b24 envanter: autouse fixture'daki bu satır 7 testin 7'sini düşürdü; b21 todoapi
    `client, _ = app`). Hedeflerden en çok biri kullanılıyorsa atama `ad = fixture` olur; aksi halde dokunmaz."""
    import ast
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    lines = text.splitlines(keepends=True)
    edits = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        params = {a.arg for a in fn.args.args} & single
        if not params:
            continue
        loads = {x.id for x in ast.walk(fn) if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load)}
        for st in ast.walk(fn):
            if not (isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Tuple)
                    and isinstance(st.value, ast.Name) and st.value.id in params
                    and all(isinstance(e, ast.Name) for e in st.targets[0].elts)
                    and st.lineno == st.end_lineno):
                continue
            used = [e.id for e in st.targets[0].elts if e.id in loads and not e.id.startswith("_")]
            if len(used) > 1:
                continue
            target = used[0] if used else st.targets[0].elts[0].id
            edits.append((st.lineno, st.col_offset, st.end_col_offset, f"{target} = {st.value.id}"))
    if not edits:
        return text
    for ln, c0, c1, rep in sorted(edits, reverse=True):
        raw = lines[ln - 1].encode("utf-8")
        lines[ln - 1] = (raw[:c0] + rep.encode("utf-8") + raw[c1:]).decode("utf-8")
    new = "".join(lines)
    try:
        ast.parse(new)
    except SyntaxError:
        return text
    print(f"  🎯 {relative_path}: tek nesne döndüren fixture tuple olarak açılıyordu; düz atamaya çevrildi")
    return new


def _copy_conftest_helpers(text: str, conftest_text: str) -> str:
    """Test dosyası conftest.py'deki fixture OLMAYAN bir yardımcıyı (düz fonksiyon/sınıf/sabit) import etmeden
    kullanıyorsa (NameError; conftest'ten import yasak) tanımı, bağımlı yardımcılarıyla ve gereken import
    satırlarıyla dosyanın import'larının ardına kopyalar (bench n1 logstat: `create_valid_log_entry`)."""
    import ast
    import builtins
    try:
        tree, ctree = ast.parse(text), ast.parse(conftest_text)
    except SyntaxError:
        return text
    fdefs = (ast.FunctionDef, ast.AsyncFunctionDef)
    helpers = {}
    for n in ctree.body:
        if isinstance(n, fdefs + (ast.ClassDef,)) and not (isinstance(n, fdefs) and _is_fixture_def(n)) \
                and not n.name.startswith(("test", "Test")):
            helpers[n.name] = n
        elif isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            helpers[n.targets[0].id] = n
    if not helpers:
        return text
    bound = set(dir(builtins))
    for x in ast.walk(tree):
        if isinstance(x, ast.Name) and not isinstance(x.ctx, ast.Load):
            bound.add(x.id)
        elif isinstance(x, fdefs + (ast.ClassDef,)):
            bound.add(x.name)
        elif isinstance(x, ast.arg):
            bound.add(x.arg)
        elif isinstance(x, (ast.Import, ast.ImportFrom)):
            bound.update((a.asname or a.name).split(".")[0] for a in x.names)
        elif isinstance(x, ast.ExceptHandler) and x.name:
            bound.add(x.name)
    used = {x.id for x in ast.walk(tree) if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load)}
    stack, need = sorted((used - bound) & set(helpers)), set()
    while stack:
        name = stack.pop()
        if name in need or name in bound:
            continue
        need.add(name)
        stack += [x.id for x in ast.walk(helpers[name]) if isinstance(x, ast.Name) and x.id in helpers]
    if not need:
        return text
    c_lines, lines = conftest_text.splitlines(), text.splitlines()
    chunk = []
    for n in ctree.body:  # conftest'teki sırayla (bağımlılık sırası korunur)
        name = n.targets[0].id if isinstance(n, ast.Assign) else getattr(n, "name", None)
        if name in need and helpers.get(name) is n:
            a, b = _node_span(n)
            chunk += c_lines[a - 1: b] + ["", ""]
    helper_used = {x.id for name in need for x in ast.walk(helpers[name]) if isinstance(x, ast.Name)}
    imports = _import_lines_for(ctree, c_lines, helper_used, text)
    last_imp = max((n.end_lineno for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))), default=0)
    lines[last_imp:last_imp] = ([""] if last_imp else []) + imports + ["", ""] + chunk
    out = re.sub(r"\n{3,}", "\n\n\n", "\n".join(lines)).strip("\n") + "\n"
    try:
        ast.parse(out)
    except SyntaxError:
        return text
    return out


_ROUTER_CTORS = {"Blueprint": "register_blueprint", "APIRouter": "include_router"}
_APP_CTORS = {"Flask", "FastAPI"}


def _ctor_name(call) -> str:
    import ast
    f = call.func if isinstance(call, ast.Call) else None
    return f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else "")


def _fix_unregistered_routers(out_dir) -> list:
    """Tanımlanıp hiç kaydedilmeyen Flask Blueprint / FastAPI APIRouter'ı tek `create_app` fabrikasına kaydeder
    (bench b7 todoapi: routes.py'de todo_bp var, create_app register_blueprint etmiyor -> tüm testler 404).
    Import fonksiyon içine konur (döngüsel import olmasın). Birden çok fabrika/uygulama, parse hatası -> dokunmaz."""
    import ast
    root = Path(out_dir)
    skip = IGNORED_SCAN_DIRS | {".myfcli", "site-packages"}
    trees = {}
    for f in root.rglob("*.py"):
        rel = f.relative_to(root).as_posix()
        if set(rel.split("/")[:-1]) & skip or is_test_path(rel):
            continue
        try:
            trees[rel] = (f, ast.parse(f.read_text(encoding="utf-8")))
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        if len(trees) > 200:
            return []
    routers, registered, factories = [], set(), []
    for rel, (_f, tree) in trees.items():
        for n in tree.body:
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) \
                    and _ctor_name(n.value) in _ROUTER_CTORS:
                routers.append((rel, n.targets[0].id, _ROUTER_CTORS[_ctor_name(n.value)]))
            if isinstance(n, ast.FunctionDef) and n.name == "create_app":
                app_vars = {t.id for s in ast.walk(n) if isinstance(s, ast.Assign) and _ctor_name(s.value) in _APP_CTORS
                            for t in s.targets if isinstance(t, ast.Name)}
                rets = [s for s in ast.walk(n) if isinstance(s, ast.Return) and isinstance(s.value, ast.Name)
                        and s.value.id in app_vars]
                if len(rets) == 1:
                    factories.append((rel, n, rets[0]))
        for c in ast.walk(tree):
            if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr in _ROUTER_CTORS.values() \
                    and c.args:
                a = c.args[0]
                registered.add(a.id if isinstance(a, ast.Name) else getattr(a, "attr", ""))
    pending = [r for r in routers if r[1] not in registered]
    if not pending or len(factories) != 1:
        return []
    frel, fnode, ret = factories[0]
    fpath, _t = trees[frel]
    lines = fpath.read_text(encoding="utf-8").split("\n")
    ret_line = lines[ret.lineno - 1]
    indent = ret_line[: len(ret_line) - len(ret_line.lstrip())]
    app_var = ret.value.id
    new_lines = []
    for rel, name, method in pending:
        if rel == frel:
            continue  # aynı modülde tanımlı: fabrika dışındaki kod sırası belirsiz, dokunma
        mod = rel[:-3].replace("/", ".")
        mod = mod[:-9] if mod.endswith(".__init__") else mod
        new_lines += [f"{indent}from {mod} import {name}  # harness: kaydedilmemiş router",
                      f"{indent}{app_var}.{method}({name})"]
    if not new_lines:
        return []
    lines[ret.lineno - 1: ret.lineno - 1] = new_lines
    out = "\n".join(lines)
    try:
        ast.parse(out)
    except SyntaxError:
        return []
    fpath.write_text(out, encoding="utf-8")
    names = [p[1] for p in pending if p[0] != frel]
    print(f"  🔌 {frel}: kaydedilmemiş router create_app'e eklendi: {', '.join(names)}")
    return [frel]


_ROUTE_DECOS = {"route", "get", "post", "put", "patch", "delete", "add_url_rule", "register_blueprint", "include_router"}


def _fix_uncalled_route_registrars(out_dir) -> list:
    """`def register_routes(app): @app.route(...)` tanımlı ama tek `create_app` fabrikası onu hiç çağırmıyor
    (bench b19 todoapi: çağrı yalnızca kullanılmayan create_app_v2'de, tüm uç noktalar 404). Çağrıyı create_app'in
    return'ünden önce ekler; başka modüldeyse import fonksiyon içine konur. create_app kendi route'larını zaten
    tanımlıyorsa (çift kayıt riski), birden çok fabrika ya da parse hatası -> dokunmaz."""
    import ast
    root = Path(out_dir)
    skip = IGNORED_SCAN_DIRS | {".myfcli", "site-packages"}
    trees = {}
    for f in root.rglob("*.py"):
        rel = f.relative_to(root).as_posix()
        if set(rel.split("/")[:-1]) & skip or is_test_path(rel):
            continue
        try:
            trees[rel] = (f, ast.parse(f.read_text(encoding="utf-8")))
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        if len(trees) > 200:
            return []

    def _registers_on(fn, param: str) -> bool:
        for s in ast.walk(fn):
            targets = [s.func] if isinstance(s, ast.Call) else []
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
                targets += [d.func if isinstance(d, ast.Call) else d for d in s.decorator_list]
            for t in targets:
                if isinstance(t, ast.Attribute) and t.attr in _ROUTE_DECOS and isinstance(t.value, ast.Name) \
                        and t.value.id == param:
                    return True
        return False

    factories, registrars = [], []
    for rel, (_f, tree) in trees.items():
        for n in tree.body:
            if not isinstance(n, ast.FunctionDef):
                continue
            if n.name == "create_app":
                app_vars = {t.id for s in ast.walk(n) if isinstance(s, ast.Assign) and _ctor_name(s.value) in _APP_CTORS
                            for t in s.targets if isinstance(t, ast.Name)}
                rets = [s for s in ast.walk(n) if isinstance(s, ast.Return) and isinstance(s.value, ast.Name)
                        and s.value.id in app_vars]
                if len(rets) == 1:
                    factories.append((rel, n, rets[0]))
            elif n.args.args and _registers_on(n, n.args.args[0].arg) \
                    and len(n.args.args) - len(n.args.defaults) == 1:
                registrars.append((rel, n.name))
    if len(factories) != 1 or not registrars:
        return []
    frel, fnode, ret = factories[0]
    app_var = ret.value.id
    if _registers_on(fnode, app_var):
        return []
    called = {c.func.id for c in ast.walk(fnode) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}
    pending = [(rel, name) for rel, name in registrars if name not in called]
    if not pending:
        return []
    fpath, _t = trees[frel]
    lines = fpath.read_text(encoding="utf-8").split("\n")
    ret_line = lines[ret.lineno - 1]
    indent = ret_line[: len(ret_line) - len(ret_line.lstrip())]
    new_lines = []
    for rel, name in pending:
        if rel != frel:
            mod = rel[:-3].replace("/", ".")
            mod = mod[:-9] if mod.endswith(".__init__") else mod
            new_lines.append(f"{indent}from {mod} import {name}  # harness: çağrılmayan route kaydı")
        new_lines.append(f"{indent}{name}({app_var})  # harness: çağrılmayan route kaydı")
    lines[ret.lineno - 1: ret.lineno - 1] = new_lines
    out = "\n".join(lines)
    try:
        ast.parse(out)
    except SyntaxError:
        return []
    fpath.write_text(out, encoding="utf-8")
    print(f"  🔌 {frel}: create_app'in çağırmadığı route kaydı eklendi: {', '.join(n for _r, n in pending)}")
    return [frel]


def _drop_conftest_fixture_imports(text: str, relative_path: str, out_dir) -> str:
    """Test dosyasındaki `from conftest import a, b` satırını siler; yalnızca a, b'nin hepsi
    conftest.py'de fixture ise (pytest fixture'ları ada göre enjekte eder, import hatadır)."""
    if not (relative_path.endswith(".py") and is_test_path(relative_path)) or "conftest" not in text:
        return text
    if relative_path.split("/")[-1] == "conftest.py" or not out_dir:
        return text
    import ast
    conf = Path(out_dir) / Path(relative_path).parent / "conftest.py"
    if not conf.exists():
        conf = Path(out_dir) / "tests" / "conftest.py"
    try:
        ctree = ast.parse(conf.read_text(encoding="utf-8"))
        tree = ast.parse(text)
    except (OSError, SyntaxError):
        return text
    fixtures = set()
    for n in ast.walk(ctree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in n.decorator_list:
                src = ast.unparse(d)
                if "fixture" in src:
                    fixtures.add(n.name)
    drop = set()
    for n in tree.body:
        if isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[-1] == "conftest" \
                and all(a.name in fixtures and not a.asname for a in n.names):
            drop.update(range(n.lineno, n.end_lineno + 1))
    if not drop:
        return text
    newline = "\r\n" if "\r\n" in text else "\n"
    logger.info("[brain] %s: conftest fixture import'u kaldırıldı", relative_path)
    return newline.join(l for i, l in enumerate(text.split(newline), start=1) if i not in drop)


def write_output_file(
    relative_path: str,
    content: str,
    agent_name: str = "developer",
    agent_role: Optional[str] = None,
    allow_paths=None,
) -> bool:
    """
    Üretilen kodu veya SEARCH/REPLACE diff bloklarını aktif proje klasörü altına uygular.
    Alt dizinler otomatik oluşturulur.
    agent_role verilirse rol kısıtı uygulanır (None -> kısıt yok): developer/micro_fix/fix_engine
    tests/ altına, qa_tester tests/ dışına yazamaz. allow_paths: kısıttan muaf yollar (dar fix_engine istisnası).
    """
    # 1. Veritabanı ikili dosyalarını metin olarak yazmayı engelle (.db, .sqlite vb.)
    ext = Path(relative_path).suffix.lower()
    if ext in {".db", ".sqlite", ".sqlite3", ".db-wal", ".db-shm"}:
        logger.warning("Veritabanı ikili dosyası (%s) metin olarak diske yazılamaz. Tablo şemaları kodla oluşturulmalıdır.", relative_path)
        print(f"  ⚠️  Veritabanı ikili dosyası metin olarak yazılamaz (engellendi): {relative_path}")
        record_write_failure(relative_path, "binary_db", "ikili veritabanı dosyası metin olarak yazılamaz")
        return False

    out_dir = get_output_dir()

    # 2. Halüsinasyon öneklerini temizle (laya/, project_root/, workspace/, app_root/ vb.)
    # Yalnızca baştaki "./" önekleri ve "/" temizlenir (".env", ".github/x" korunur)
    clean_p = relative_path.replace("\\", "/")
    while clean_p.startswith("./") or clean_p.startswith("/"):
        clean_p = clean_p[2:] if clean_p.startswith("./") else clean_p[1:]
    relative_path = clean_p
    for pfx in ("laya/", "project_root/", "root/", "workspace/", "project/", "app_root/"):
        if clean_p.lower().startswith(pfx) and not (clean_p.lower() == pfx.rstrip("/")):
            # Eğer proje kökünde gerçekten 'laya' klasörü önceden yoksa öneki temizle
            if not (Path(out_dir) / pfx.rstrip("/")).is_dir():
                clean_p = clean_p[len(pfx):]
                relative_path = clean_p
                break

    # 2.5. Go: modül adı klasör sanılmış ("module kv" kökte, model "kv/store.go" yazıyor). kv/ klasörü yoksa ve
    # kökte Go kaynakları varsa yazı köke gider; yoksa paketin ikinci bir kopyası oluşur ve düzeltmeler bölünür.
    if "/" in relative_path and out_dir and (relative_path.endswith(".go") or relative_path.endswith("/go.mod")):
        _gomod = Path(out_dir) / "go.mod"
        _top, _rest = relative_path.split("/", 1)
        if _gomod.is_file() and not (Path(out_dir) / _top).is_dir() and any(Path(out_dir).glob("*.go")):
            _m = re.search(r"^module\s+(\S+)", _gomod.read_text(encoding="utf-8", errors="replace"), re.M)
            if _m and _m.group(1).rsplit("/", 1)[-1] == _top:
                logger.info("[brain] Go modül adı klasör sanılmış: %s -> %s", relative_path, _rest)
                relative_path = _rest

    # 3. Kök dizinde aynı isimde dosya açılmaya çalışılıyorsa ama alt dizinde mevcutsa o alt dizine yönlendir
    if "/" not in relative_path and out_dir and Path(out_dir).is_dir():
        # Yalnızca TAM OLARAK bir eşleşme varsa yönlendir (0 veya 2+ ise orijinal yol korunur)
        matches = []
        try:
            for existing in Path(out_dir).rglob(relative_path):
                if existing.is_file() and not any(p in existing.parts for p in IGNORED_SCAN_DIRS):
                    matches.append(existing)
        except Exception:
            matches = []
        if len(matches) == 1:
            try:
                rel_exist = matches[0].relative_to(Path(out_dir)).as_posix()
                if rel_exist != relative_path:
                    relative_path = rel_exist
            except Exception:
                pass

    # 3.5. Üst klasör öneki düşmüşse (örn. "app/models.py" yazılıyor ama gerçek dosya
    # "todo_api/app/models.py"): hedef yok, üst dizini de yok ve yolu "/" + relative_path ile
    # biten TAM BİR mevcut dosya varsa oraya yönlendir (0 veya 2+ ise orijinal yol korunur)
    if "/" in relative_path and out_dir and Path(out_dir).is_dir():
        _top = relative_path.split("/", 1)[0]
        if not (Path(out_dir) / relative_path).exists() and not (Path(out_dir) / _top).exists():
            _suffix = "/" + relative_path
            _matches = []
            try:
                for existing in Path(out_dir).rglob(Path(relative_path).name):
                    if not existing.is_file() or any(p in existing.parts for p in IGNORED_SCAN_DIRS):
                        continue
                    rel_exist = existing.relative_to(Path(out_dir)).as_posix()
                    if rel_exist.endswith(_suffix):
                        _matches.append(rel_exist)
            except Exception:
                _matches = []
            if len(_matches) == 1:
                logger.info("[brain] Eksik üst klasör öneki tamamlandı: %s -> %s", relative_path, _matches[0])
                relative_path = _matches[0]

    # 4. Klasör tekil/çoğul uyuşmazlığı koruması (örn: repositories/ vs repository/, services/ vs service/)
    parts = list(Path(relative_path).parts)
    if len(parts) > 1 and out_dir and Path(out_dir).is_dir():
        first_dir = parts[0]
        if not (Path(out_dir) / first_dir).is_dir():
            alt_candidates = []
            if first_dir.endswith("ies"):
                alt_candidates.append(first_dir[:-3] + "y")
            elif first_dir.endswith("s"):
                alt_candidates.append(first_dir[:-1])
            elif first_dir.endswith("y"):
                alt_candidates.append(first_dir[:-1] + "ies")
            else:
                alt_candidates.append(first_dir + "s")

            for alt in alt_candidates:
                if (Path(out_dir) / alt).is_dir():
                    parts[0] = alt
                    relative_path = str(Path(*parts)).replace("\\", "/")
                    break

    # 4.5. Test dizini mükerrerlik koruması:
    # Eğer dosya 'tests/...' altına yazılmaya çalışılıyorsa ama projede zaten var olan bir alt dizinde '.../tests' varsa,
    # (örn. 'my_app/tests' varken kökte mükerrer 'tests/' açılmasını engelle), dosyayı mevcut test klasörüne yönlendir.
    if parts[0] == "tests" and not (Path(out_dir) / "tests").is_dir() and out_dir and Path(out_dir).is_dir():
        # Yalnızca tek aday tests/ dizini varsa yönlendir
        test_dirs = [
            t for t in Path(out_dir).rglob("tests")
            if t.is_dir() and not any(p in t.parts for p in IGNORED_SCAN_DIRS)
        ]
        if len(test_dirs) == 1:
            try:
                rel_tests = test_dirs[0].relative_to(Path(out_dir)).as_posix()
                if rel_tests != "tests":
                    parts = list(Path(rel_tests).parts) + parts[1:]
                    relative_path = str(Path(*parts)).replace("\\", "/")
            except Exception:
                pass

    # Rol kısıtı: kimin neyi yazabileceği (yol normalizasyonundan SONRA, izinden ÖNCE)
    if agent_role:
        _exempt = {_norm_rel(p) for p in (allow_paths or ())}
        _is_t = is_test_path(relative_path)
        if relative_path not in _exempt:
            if agent_role in _APP_ONLY_ROLES and _is_t:
                if (agent_role == "developer" and relative_path.endswith((".py", ".go", ".js", ".mjs", ".cjs", ".ts"))
                        and os.path.basename(relative_path) != "conftest.py" and not has_diff_blocks(content)):
                    _stashed_tests[relative_path] = content
                print(f"  ⛔ Rol kısıtı: '{agent_role}' test dosyasına yazamaz: {relative_path}")
                record_write_failure(
                    relative_path, "role_forbidden",
                    f"'{agent_role}' rolü tests/ altındaki dosyalara yazamaz (testleri yalnızca qa_tester yazar)",
                )
                return False
            if agent_role in _DOCS_ONLY_ROLES and _docs_role_forbidden(relative_path):
                print(f"  ⛔ Rol kısıtı: '{agent_role}' kod dosyasına yazamaz: {relative_path}")
                record_write_failure(
                    relative_path, "role_forbidden",
                    f"'{agent_role}' rolü yalnızca belge yazar (README.md, docs/); kod dosyalarına dokunamaz",
                )
                return False
            if agent_role in _TEST_ONLY_ROLES and not _is_t:
                print(f"  ⛔ Rol kısıtı: '{agent_role}' uygulama dosyasına yazamaz: {relative_path}")
                record_write_failure(
                    relative_path, "role_forbidden",
                    f"'{agent_role}' rolü yalnızca tests/ altına yazabilir (uygulama kodunu developer yazar)",
                )
                return False

    if not permission_manager.check_permission("write_file", relative_path, agent_name=agent_name):
        print(f"  ❌ Dosya yazımı engellendi: {relative_path}")
        record_write_failure(relative_path, "permission_denied", "yazma izni verilmedi")
        return False

    full_path = Path(out_dir) / relative_path
    # Kapsama kapısı: çözümlenen yol proje klasörünün dışına çıkamaz
    try:
        full_path.resolve().relative_to(Path(out_dir).resolve())
    except ValueError:
        logger.error("[brain] Proje dışına yazma engellendi: %s", relative_path)
        print(f"  ❌ Proje dışına yazma engellendi: {relative_path}")
        record_write_failure(relative_path, "outside_project", "yol proje klasörünün dışına çıkıyor")
        return False
    full_path.parent.mkdir(parents=True, exist_ok=True)

    # Modül Çakışması Temizleme: hem foo.py hem foo/ paketi aynı anda olamaz.
    # Hangisi yazılıyorsa diğerini temizle — Python import belirsizliğini önler.
    if full_path.suffix == ".py":
        # .py dosyası yazılıyor → aynı isimli klasör (paket) varsa sil
        sibling_pkg = full_path.with_suffix("")
        if sibling_pkg.is_dir() and (sibling_pkg / "__init__.py").exists():
            import shutil as _shutil
            try:
                _shutil.rmtree(sibling_pkg)
                logger.info("[brain] Çakışan paket klasörü silindi: %s/", sibling_pkg.relative_to(Path(out_dir)))
                print(f"  🧹 Çakışan paket klasörü temizlendi: {sibling_pkg.relative_to(Path(out_dir))}/")
            except Exception as _e:
                logger.warning("[brain] Çakışan paket klasörü silinemedi: %s", _e)
    elif full_path.suffix == "" and "__init__" not in full_path.name:
        # Paket klasörü oluşturuluyor → aynı isimli .py varsa sil
        sibling_py = full_path.with_suffix(".py")
        if sibling_py.is_file():
            try:
                sibling_py.unlink()
                logger.info("[brain] Çakışan modül dosyası silindi: %s", sibling_py.relative_to(Path(out_dir)))
                print(f"  🧹 Çakışan modül dosyası temizlendi: {sibling_py.relative_to(Path(out_dir))}")
            except Exception as _e:
                logger.warning("[brain] Çakışan modül dosyası silinemedi: %s", _e)

    original_text = None
    if full_path.exists():
        try:
            original_text = full_path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            original_text = None

    # Yeniden deneme kapsamı: yalnızca arızayla ilişkili mevcut dosyalar düzenlenebilir
    if agent_role == "developer" and _edit_scope is not None:
        if original_text is not None and relative_path not in _edit_scope:
            print(f"  ⛔ Kapsam dışı düzenleme reddedildi: {relative_path}")
            record_write_failure(
                relative_path, "out_of_scope",
                "bu denemede yalnızca hatayla ilişkili dosyalar düzenlenebilir: " + ", ".join(sorted(_edit_scope)),
            )
            return False
        _new_dir_ok = (os.path.dirname(relative_path).replace("\\", "/") in _scope_new_dirs
                       and not is_test_path(relative_path))
        if original_text is None and not _scope_allow_new and not _new_dir_ok:
            print(f"  ⛔ Kapsam dışı yeni dosya reddedildi: {relative_path}")
            record_write_failure(
                relative_path, "out_of_scope",
                "bu denemede yeni dosya açılamaz (hata eksik modül/dosya değil); düzenlenebilir: "
                + ", ".join(sorted(_edit_scope)),
            )
            return False

    # İki kez yama denemesi başarısız olan dosyada yalnızca TAM dosya kabul edilir
    if original_text is not None and relative_path in _full_file_only and has_diff_blocks(content):
        print(f"  ⚠️  {relative_path} için SEARCH/REPLACE kapalı (tam dosya gerekli).")
        record_write_failure(
            relative_path, "full_file_required",
            "SEARCH/REPLACE bu dosya için iki kez uyuşmadı; TAM dosya içeriği gönder",
        )
        return False

    # Tam dosya yazımında markdown kaçaklarını sentaks korumasından ÖNCE temizle
    if not has_diff_blocks(content):
        content = _sanitize_py_content(content, relative_path)
        # Kısmi blok (yalnızca değişen fonksiyonlar) mevcut dosyayla ada göre birleştirilir; dosyanın kalanı silinmez
        if original_text is not None:
            _pre_merge = content
            content = _merge_partial_python(original_text, content, relative_path)
            content = _merge_partial_go(original_text, content, relative_path)
            if content is not _pre_merge:
                print(f"  🧩 Kısmi blok birleştirildi: {relative_path} (dokunulmayan tanımlar korundu)")
            content = _preserve_imported_defs(original_text, content, relative_path, out_dir)
            if is_test_path(relative_path):
                content = _protect_passing_tests_lang(original_text, content, relative_path, out_dir)
                content = _protect_passing_tests(original_text, content, relative_path, out_dir)
                content = _protect_passing_fixtures(original_text, content, relative_path, out_dir)

    # Cerrahi diff veya tam yazma uygula
    final_content, success, msg = apply_surgical_edit(original_text, content, file_path=relative_path)
    final_content = _add_missing_stdlib_imports(_sanitize_py_content(final_content, relative_path), relative_path)
    final_content = _drop_conftest_fixture_imports(final_content, relative_path, out_dir)
    final_content = _add_missing_local_imports(final_content, relative_path, out_dir)
    final_content = _drop_cyclic_unused_imports(final_content, relative_path, out_dir)
    final_content = _fix_shadowed_local_imports(final_content, relative_path, out_dir)
    final_content = _fix_dataclass_field_order(final_content, relative_path)
    final_content = _move_tests_out_of_conftest(final_content, relative_path, out_dir, agent_name)
    final_content = _jest_to_node_test(final_content, relative_path, out_dir)

    # Go/JS sözdizimi koruması: çalışan (sözdizimi temiz) dosyanın üzerine bozuk içerik yazılmaz
    # (ml4b1 gonotlar: 4b main.go'yu yorumlarda düşünürken yarıda kesti, proje derlenmez halde bitti)
    if success and original_text is not None and relative_path.endswith((".go", ".js", ".cjs", ".mjs")):
        _serr = _syntax_error_for(relative_path, final_content)
        if _serr and not _syntax_error_for(relative_path, original_text):
            print(f"  ⛔ Sözdizimi koruması: {relative_path} bozuk içerikle yazılmadı")
            record_write_failure(relative_path, "syntax_guard",
                                 f"yeni içerik derlenmiyor, dosya değiştirilmedi: {_serr}")
            return False

    # No-op yazım: sonuç içerik diskteki ile aynıysa dosyaya dokunma, olay üretme (+0 −0 gürültüsü)
    if success and original_text is not None and final_content.splitlines() == original_text.splitlines():
        unchanged_writes.append(relative_path)
        logger.info("[brain] İçerik değişmedi, yazım atlandı: %s", relative_path)
        return True

    if success or (original_text is None):
        full_path.write_text(final_content, encoding="utf-8")
        _emit_file_written(relative_path, original_text, final_content, content, agent_name)
        _dedupe_moved_tests(final_content, relative_path, out_dir)
        _drop_shadowed_test_duplicates(relative_path, out_dir)
        if has_diff_blocks(content):
            print(f"  ✂️  Cerrahi Düzenleme Yapıldı ({msg}): {relative_path}")
        else:
            print(f"  📄 Dosya yazıldı: {relative_path}")
    else:
        print(f"  ⚠️  Cerrahi Düzenleme Hatası ({msg}): {relative_path}")
        _reason, _ratio = classify_edit_failure(msg)
        _src = ""
        _m = re.search(r"satır (\d+)", msg) if _reason == "syntax_guard" else None
        if _m:
            _lines = content.splitlines()
            _ln = int(_m.group(1))
            if 1 <= _ln <= len(_lines):
                _src = _lines[_ln - 1].strip()[:200]
        record_write_failure(relative_path, _reason, msg[:400], ratio=_ratio, src_line=_src)
        # Hiçbir blok uygulanamadıysa final_content == orijinal metindir; yeniden
        # yazmak anlamsız ve başarısızlığı gizler → yazma, başarısız bildir.
        if original_text is not None and final_content == _sanitize_py_content(original_text, relative_path):
            return False
        # Kısmi uygulama: geçerli bloklar uygulanmış içeriği yaz
        full_path.write_text(final_content, encoding="utf-8")
        _emit_file_written(relative_path, original_text, final_content, content, agent_name)

    # Kod tabanı harita önbelleğini tazele
    try:
        from codebase_graph import codebase_graph
        codebase_graph.invalidate_cache(out_dir)
    except Exception:
        pass

    return True


IGNORED_SCAN_DIRS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__",
    ".pytest_cache", ".ruff_cache", ".mypy_cache", ".idea", ".vscode"
}

def list_output_files() -> list:
    """Aktif proje klasörü içindeki tüm geçerli dosyaları ultra hızlı listele."""
    out_str = str(get_output_dir())
    if not os.path.exists(out_str):
        return []

    result = []
    for root, dirs, files in os.walk(out_str):
        # Gereksiz ve devasa klasör ağaçlarına HİÇ GİRME (Ultra Hızlı Pruning)
        dirs[:] = [
            d for d in dirs
            if not d.startswith(".")
            and d not in IGNORED_SCAN_DIRS
        ]
        # .myfcli klasörü içinde sadece temp_codes'a izin ver
        rel_root = os.path.relpath(root, out_str)
        if ".myfcli" in rel_root and "temp_codes" not in rel_root:
            continue

        for fname in files:
            if fname.startswith(".") or fname in {"CHANGELOG.md", "ajan_sohbet_gunlugu.txt"}:
                continue
            full_p = os.path.join(root, fname)
            rel_p = os.path.relpath(full_p, out_str).replace("\\", "/")
            result.append(rel_p)

    return sorted(result)
