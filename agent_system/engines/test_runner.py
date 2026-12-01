"""
test_runner.py — Fiziki Kod Doğrulama ve Test Motoru

Üretilen kaynak kodların derlenebilirliğini, sentaksını, bağımlılıklarını 
ve çalışma zamanı sağlığını test eder.
"""

from __future__ import annotations
import os
import re
import sys
import json
import hashlib
import logging
import subprocess
from pathlib import Path
from typing import Optional

logger = logging.getLogger("test_runner")

BUILTIN_AND_PROTECTED = {
    "pytest", "pluggy", "iniconfig", "litellm",
    "sqlite3", "pathlib", "typing", "argparse", "dataclasses",
    "json", "math", "re", "os", "sys", "time", "datetime",
    "uuid", "random", "itertools", "functools", "collections",
    "abc", "unittest", "logging", "shutil", "tempfile", "io",
    "subprocess", "threading", "multiprocessing", "hashlib",
    "secrets", "csv", "copy", "socket", "http", "urllib", "enum"
}

VENV_TIMEOUT = 120
PIP_TIMEOUT = 300
DEP_HINT = (
    "requirements.txt'deki sabit sürümler bu Python sürümünde kurulamıyor; "
    "sürüm sabitlerini kaldır veya güncel sürüm kullan"
)
_PIN_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._\-]*(?:\[[^\]]*\])?)\s*(?:===|==|<=|~=)[^;#]*(;[^#]*)?(?:#.*)?$")


def _venv_python_path(out_path: Path) -> Path:
    """Proje venv'inin python yolu (Windows: Scripts\\python.exe)."""
    if os.name == "nt":
        return out_path / ".venv" / "Scripts" / "python.exe"
    return out_path / ".venv" / "bin" / "python"


def _ensure_project_venv(out_path: Path) -> tuple[str | None, str]:
    """<proje>/.venv yoksa oluşturur. (python_yolu | None, hata_metni) döner.
    Sistem ortamına ASLA kurulum yapılmaz; venv kurulamazsa çağıran taraf kurulumu atlar."""
    vpy = _venv_python_path(out_path)
    if vpy.exists():
        return str(vpy), ""
    logger.info("Proje venv'i olusturuluyor (taban Python %s): %s",
                sys.version.split()[0], out_path / ".venv")
    try:
        res = _sbx_run(
            [sys.executable, "-m", "venv", str(out_path / ".venv")],
            cwd=str(out_path), capture_output=True, text=True, timeout=VENV_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return None, f"venv olusturma {VENV_TIMEOUT}sn icinde tamamlanamadi."
    except Exception as e:
        return None, f"venv olusturulamadi: {e}"
    if res.returncode != 0 or not vpy.exists():
        return None, f"venv olusturulamadi: {(res.stderr or res.stdout or '')[-500:]}"
    return str(vpy), ""


def _relax_pin(line: str) -> str:
    """'pkg==1.2.3' / 'pkg<=2' / 'pkg~=1.0' -> 'pkg' (extras ve env marker korunur)."""
    m = _PIN_RE.match(line.strip())
    if not m:
        return line.strip()
    return m.group(1) + (" " + m.group(2).strip() if m.group(2) else "")


def _deps_state_path(out_path: Path) -> Path:
    return out_path / ".myfcli" / "deps_state.json"


def _load_deps_state(out_path: Path) -> dict:
    try:
        return json.loads(_deps_state_path(out_path).read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_deps_state(out_path: Path, state: dict) -> None:
    try:
        sp = _deps_state_path(out_path)
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        logger.debug("deps_state yazilamadi: %s", e)


def _pip_install(py: str, out_path: Path, pkgs: list[str]) -> tuple[bool, str]:
    try:
        res = _sbx_run(
            [py, "-m", "pip", "install"] + pkgs,
            cwd=str(out_path), capture_output=True, text=True, timeout=PIP_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return False, f"pip install {PIP_TIMEOUT}sn icinde tamamlanamadi (zaman asimi)."
    except Exception as e:
        return False, f"pip install calistirilamadi: {e}"
    if res.returncode != 0:
        return False, ((res.stderr or "") + "\n" + (res.stdout or "")).strip()
    return True, ""


# Import adı != pip adı olan yaygın paketler
_IMPORT_TO_PIP = {"yaml": "PyYAML", "PIL": "Pillow", "cv2": "opencv-python", "sklearn": "scikit-learn",
                  "bs4": "beautifulsoup4", "dotenv": "python-dotenv", "jwt": "PyJWT",
                  "dateutil": "python-dateutil", "multipart": "python-multipart"}


def _missing_package_from_error(error_out: str) -> str | None:
    """Hata çıktısından kurulacak pip paketini çıkarır (yoksa None)."""
    text = error_out or ""
    m = re.search(r"No module named\s+['\"]([A-Za-z0-9_\-]+)", text)
    if m:
        name = m.group(1).strip()
        return _IMPORT_TO_PIP.get(name, name)
    m = (re.search(r"requires the ['\"]?([A-Za-z0-9][A-Za-z0-9._\-]*)['\"]? package to be installed", text)
         or re.search(r"\$?\s*pip install ['\"]?([A-Za-z0-9][A-Za-z0-9._\-]*)['\"]?\s*$", text, re.M))
    return m.group(1) if m else None


def _append_requirement(out_path: Path, pkg: str) -> None:
    """Otomatik kurulan paketi requirements.txt'ye ekler (zaten varsa dokunmaz)."""
    req = out_path / "requirements.txt"
    try:
        lines = req.read_text(encoding="utf-8").splitlines() if req.exists() else []
        names = {re.split(r"[<>=!~\[; ]", l.strip(), maxsplit=1)[0].lower().replace("_", "-") for l in lines if l.strip()}
        if pkg.lower().replace("_", "-") not in names:
            lines.append(pkg)
            req.write_text("\n".join(lines) + "\n", encoding="utf-8")
            logger.info("[TEST_RUNNER] requirements.txt'ye eklendi: %s", pkg)
    except OSError as e:
        logger.debug("[TEST_RUNNER] requirements.txt güncellenemedi: %s", e)


_NET_ERR = re.compile(r"timed out|ConnectionError|NewConnectionError|Temporary failure in name resolution|"
                      r"Network is unreachable|No matching distribution found|Could not find a version|zaman asimi",
                      re.I)
_HARNESS_PTH = "_myf_harness_site.pth"


def _link_harness_site(py: str) -> bool:
    """Çevrimdışı yedek: pip ağa ulaşamıyorsa proje venv'ine harness'ın site-packages'ını `.pth` ile ekler.
    .pth dizinleri venv'in kendi site-packages'ından SONRA gelir; projenin kurulu paketleri önceliklidir.
    Yalnızca aynı Python sürümünde (venv harness yorumlayıcısıyla açıldığında) yapılır."""
    import site
    try:
        res = _sbx_run([py, "-c", "import sys,sysconfig;print(sys.version_info[:2]);"
                              "print(sysconfig.get_paths()['purelib'])"],
                             capture_output=True, text=True, timeout=30)
        ver, purelib = (res.stdout.strip().splitlines() + ["", ""])[:2]
    except Exception:
        return False
    if res.returncode != 0 or ver != str(sys.version_info[:2]) or not purelib:
        return False
    own = Path(purelib).resolve()
    dirs = [d for d in site.getsitepackages() if os.path.isdir(d) and Path(d).resolve() != own]
    if not dirs:
        return False
    try:
        (own / _HARNESS_PTH).write_text("\n".join(dirs) + "\n", encoding="utf-8")
    except OSError:
        return False
    logger.warning("pip ağa ulaşamadı; harness site-packages proje venv'ine bağlandı (çevrimdışı yedek).")
    return True


def _import_name(pkg: str) -> str:
    name = re.split(r"[=<>!~\[;\s]", pkg.strip())[0]
    rev = {v.lower(): k for k, v in _IMPORT_TO_PIP.items()}
    return rev.get(name.lower(), name.replace("-", "_").lower())


def _offline_importable(py: str, out_path: Path, err: str, pkgs: list[str]) -> bool:
    """pip ağ hatasıyla düştüyse harness paketleriyle idare et: hepsi import edilebiliyorsa True."""
    if not _NET_ERR.search(err or "") or not _link_harness_site(py):
        return False
    mods = [_import_name(p) for p in pkgs]
    try:
        chk = _sbx_run([py, "-c", "import importlib,sys\nfor m in sys.argv[1:]: importlib.import_module(m)"] + mods,
                             cwd=str(out_path), capture_output=True, text=True, timeout=60)
    except Exception:
        return False
    return chk.returncode == 0


def _install_requirements(py: str, out_path: Path, pkgs: list[str], req_hash: str) -> str | None:
    """Proje venv'ine bağımlılıkları kurar. Başarılıysa/atlanırsa None, başarısızsa hata metni döner.
    Aynı hash için 'ok' -> atla, 'failed' -> tekrar deneme (hata metnini yeniden döndür)."""
    state = _load_deps_state(out_path)
    if state.get("hash") == req_hash:
        if state.get("status") == "ok":
            return None
        if state.get("status") == "failed":
            return state.get("error_tail") or "bagimlilik kurulumu basarisiz"

    ok, err = _pip_install(py, out_path, pkgs)
    if not ok:
        relaxed = [_relax_pin(p) for p in pkgs]
        if relaxed != pkgs:
            logger.warning("Bagimlilik kurulumu basarisiz, sabit surumler gevsetilip tekrar deneniyor.")
            ok, err = _pip_install(py, out_path, relaxed)
    if ok:
        _save_deps_state(out_path, {"hash": req_hash, "status": "ok", "error_tail": ""})
        return None
    if _offline_importable(py, out_path, err, pkgs):
        return None   # durum kaydedilmez: ağ gelince gerçek kurulum yeniden denenir
    tail = "\n".join(err.splitlines()[-15:])
    _save_deps_state(out_path, {"hash": req_hash, "status": "failed", "error_tail": tail})
    return tail


def _dependency_error(tail: str) -> str:
    return f"Bagimlilik Kurulum Hatasi (requirements.txt):\n{tail}\n\nIpucu: {DEP_HINT}"


def _get_entry_exec_args(entry_path: Path, base_dir: Path, python: str | None = None) -> tuple[list[str], str]:
    """Dizin içindeki dosyayı doğru python / python -m komutu ile çalıştıracak argümanları üretir."""
    try:
        rel_p = entry_path.relative_to(base_dir)
        if len(rel_p.parts) > 1:
            mod_parts = list(rel_p.parts[:-1]) + [rel_p.stem]
            mod_name = ".".join(mod_parts)
            return [python or sys.executable, "-m", mod_name], f"python -m {mod_name}"
    except Exception:
        pass
    return [python or sys.executable, str(entry_path)], f"python {entry_path.name}"


def _check_module_conflicts(out_path: Path) -> str | None:
    """
    Hem foo.py hem de foo/ paketi aynı anda mevcutsa bir hata mesajı döndürür.
    Python hangisini import edeceğini bilemez ve ImportError üretir.
    """
    for py_file in out_path.rglob("*.py"):
        # Sadece __pycache__ veya gizli dizinlerdekini atla
        if any(p.startswith(".") or p == "__pycache__" for p in py_file.parts):
            continue
        sibling_dir = py_file.with_suffix("")
        if sibling_dir.is_dir() and (sibling_dir / "__init__.py").exists():
            rel_py = py_file.relative_to(out_path).as_posix()
            rel_dir = sibling_dir.relative_to(out_path).as_posix()
            return (
                f"Modül Çakışması Tespit Edildi: '{rel_py}' dosyası ile '{rel_dir}/' paketi aynı anda mevcut. "
                f"Python hangisini import edeceğini bilemez (ImportError). "
                f"Çözüm: '{rel_py}' dosyasını silin VEYA '{rel_dir}/' klasörünü kaldırın — ikisi birlikte olamaz."
            )
    return None


_ARTIFACT_SKIP_DIRS = {".venv", "venv", "__pycache__", ".pytest_cache", ".myfcli", ".git", "node_modules"}


def _project_files(out_path: Path) -> set:
    """Proje dosyalarının göreli yolları (venv/önbellek/.myfcli hariç)."""
    found = set()
    for root, dirs, files in os.walk(out_path):
        dirs[:] = [d for d in dirs if d not in _ARTIFACT_SKIP_DIRS]
        for fn in files:
            found.add(os.path.relpath(os.path.join(root, fn), out_path))
    return found


def _remove_test_artifacts(out_path: Path, before: set) -> list:
    """Test koşusunun projede bıraktığı yeni dosyaları siler (9b_expense: testler connect(conn) ile proje
    köküne 35 adet '<sqlite3.Connection object at 0x..>' dosyası bıraktı ve teslim listesine girdi).
    Ajanlar dosyaları test koşusundan önce yazar; koşu sırasında doğan her dosya testin yan ürünüdür."""
    new = sorted(_project_files(out_path) - before)
    if not new or len(new) > 500:
        return []
    for rel in new:
        try:
            os.remove(os.path.join(out_path, rel))
        except OSError:
            pass
    logger.info("Test koşusunun bıraktığı %d dosya silindi: %s", len(new), ", ".join(new[:5]))
    return new


def _clean_and_truncate_traceback(error_out: str, max_chars: int = 3000) -> str:
    """Python traceback ve pytest çıktısındaki gereksiz sistem/<frozen> satırlarını temizler
    ve hem başı hem de asıl hatanın bulunduğu son kısmı (tail) koruyarak döndürür."""
    if not error_out:
        return ""
    lines = []
    skip_src = False
    for line in error_out.splitlines():
        if skip_src:
            skip_src = False
            # traceback'te frame satırını izleyen kaynak satırı (ve ^^^ işaretleri) da gider
            if line.startswith("    ") and not line.lstrip().startswith("File "):
                continue
        if "<frozen importlib" in line or line.strip() == "???":
            continue
        if "/usr/lib/python" in line and ("importlib" in line or "_bootstrap" in line):
            continue
        # Kütüphane frame'leri (Flask/werkzeug iç çağrıları) modele bilgi vermez, asıl satırı kesilmeye iter
        if line.lstrip().startswith("File \"") and "site-packages" in line:
            skip_src = True
            continue
        if line.strip() and set(line.strip()) <= set("^~") and lines and "site-packages" in lines[-1]:
            continue
        lines.append(line)
    cleaned = "\n".join(lines).strip()
    if len(cleaned) <= max_chars:
        return cleaned

    # Harness eklentisinin sunucu tarafı hata bölümü kesilse bile korunur (myf_pytest_plugin)
    import re as _re
    keep = ""
    m = _re.search(r"-+ server 5xx responses[^\n]*\n(.*?)(?=\n[-=_]{5,}|\Z)", cleaned, _re.S)
    if m:
        keep = "[server-side error]\n" + m.group(1).strip()[:700] + "\n\n"
    budget = max(600, max_chars - len(keep))
    head_len = budget // 3
    tail_len = budget - head_len - 60
    return (f"{keep}{cleaned[:head_len]}\n\n... [aradaki sistem/cerceve satirlari sadelestirildi] ...\n\n"
            f"{cleaned[-tail_len:]}")


def _parse_pytest_counts(text: str) -> dict:
    """pytest ozet satirindan passed/failed/errors sayilarini cikarir (bulunamazsa None)."""
    counts = {"passed": None, "failed": None, "errors": None}
    if not text:
        return counts
    # Son ozet satirini al: "=== 2 failed, 3 passed, 1 error in 0.1s ===" / "3 passed in 0.1s"
    for line in reversed(text.strip().splitlines()):
        if re.search(r"\b(passed|failed|error|errors)\b", line) and re.search(r"\bin\s+[\d.]+s", line):
            for num, word in re.findall(r"(\d+)\s+(passed|failed|errors?)\b", line):
                key = "errors" if word.startswith("error") else word
                counts[key] = int(num)
            # Ozet bulundu: bahsedilmeyen kategoriler 0
            counts = {k: (0 if v is None else v) for k, v in counts.items()}
            break
    return counts


# Uzun sure calisan sunucu/dev-server "hazir" gostergeleri (zaman asimi = basari sayilir)
_READY_PATTERNS = (
    "running on", "listening on", "listening at", "uvicorn running", "application startup complete",
    "started server", "serving on", "server started", "server running", "ready on", "ready in",
    "local:   http", "press ctrl+c to quit", "debugger is active",
)


def _timeout_is_ready(exc) -> bool:
    """TimeoutExpired ciktisinda sunucunun ayaga kalktigina dair isaret var mi?"""
    parts = []
    for o in (getattr(exc, "stdout", None), getattr(exc, "stderr", None)):
        if isinstance(o, bytes):
            o = o.decode("utf-8", "ignore")
        if o:
            parts.append(o)
    low = "\n".join(parts).lower()
    return any(pat in low for pat in _READY_PATTERNS)


# ── Go yardımcıları ─────────────────────────────────────────────────────
_GO_TIDY_RE = re.compile(r"no required module provides package|missing go\.sum entry|updates to go\.mod needed")
_GO_STACK_RE = re.compile(r"^\s*(?:goroutine \d+|created by |testing\.|runtime\.|panic\(\{|\[recovered|exit status)"
                          r"|/go/src/|/usr/lib/go/|/usr/local/go/|/pkg/mod/")


def _nested_go_mods(out_path: Path) -> list:
    return sorted((p.parent for p in out_path.rglob("go.mod")
                   if p.parent != out_path and not any(x.startswith(".") or x in ("vendor", "node_modules")
                                                         for x in p.relative_to(out_path).parts)),
                  key=lambda d: len(d.parts))


def go_module_dir(out_path: Path) -> Path:
    """`go` komutlarının koşacağı modül kökü: proje kökü; ama kökte .go dosyası yok ve tek bir alt klasörde
    go.mod varsa o klasör (model kodu `kv/` gibi bir alt klasöre kendi go.mod'u ile koyduğunda)."""
    nested = _nested_go_mods(out_path)
    if nested and not any(out_path.glob("*.go")) and (len(nested) == 1 or not (out_path / "go.mod").exists()):
        return nested[0]
    return out_path


def _ensure_go_mod(out_path: Path, env: dict) -> None:
    """go.mod yoksa oluştur. Modül adı yerel paket importlarından ("ad/alt" + alt/ dizini varsa) çıkarılır."""
    if (out_path / "go.mod").exists() or _nested_go_mods(out_path) or not any(out_path.rglob("*.go")):
        return
    local_dirs = {p.name for p in out_path.iterdir() if p.is_dir() and not p.name.startswith(".")}
    module = ""
    for f in out_path.rglob("*.go"):
        try:
            src = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for imp in re.findall(r'"([A-Za-z0-9_.\-]+)/([A-Za-z0-9_\-]+)[^"]*"', src):
            if imp[1] in local_dirs and "." not in imp[0]:
                module = imp[0]
                break
        if module:
            break
    module = module or re.sub(r"[^A-Za-z0-9_\-]", "", out_path.name.lower()) or "app"
    _sbx_run(["go", "mod", "init", module], cwd=str(out_path), capture_output=True, text=True,
                   timeout=60, env=env)
    logger.info("[test_runner] go.mod yoktu, 'go mod init %s' çalıştırıldı.", module)


_GO_STDLIB = {
    "fmt": "fmt", "strings": "strings", "strconv": "strconv", "errors": "errors", "math": "math", "sort": "sort",
    "time": "time", "sync": "sync", "os": "os", "io": "io", "bytes": "bytes", "unicode": "unicode",
    "regexp": "regexp", "bufio": "bufio", "context": "context", "log": "log", "reflect": "reflect",
    "testing": "testing", "slices": "slices", "maps": "maps", "json": "encoding/json", "csv": "encoding/csv",
    "http": "net/http", "httptest": "net/http/httptest", "url": "net/url", "filepath": "path/filepath",
    "utf8": "unicode/utf8", "atomic": "sync/atomic", "rand": "math/rand", "big": "math/big", "flag": "flag",
    "heap": "container/heap", "list": "container/list", "sha256": "crypto/sha256", "hex": "encoding/hex",
    "base64": "encoding/base64", "ioutil": "io/ioutil", "exec": "os/exec", "path": "path", "html": "html",
    "template": "text/template", "tabwriter": "text/tabwriter", "cmp": "cmp", "iter": "iter",
}
_GO_UNUSED_RE = re.compile(r'^\s*(?:vet: )?(?:\./)?([^\s:]+\.go):(\d+):\d+: "([^"]+)" imported(?: as \w+)? and not used', re.M)
_GO_UNDEF_RE = re.compile(r'^\s*(?:vet: )?(?:\./)?([^\s:]+\.go):\d+:\d+: undefined: (\w+)\s*$', re.M)
_GO_NOPKG_RE = re.compile(r'^\s*(?:\./)?([^\s:]+\.go):(\d+):\d+: package (\S+) is not in std', re.M)


def go_fix_imports(out_path: Path, err_text: str) -> list:
    """Derleyici çıktısındaki import hatalarını deterministik düzeltir (goimports'un küçük alt kümesi):
    kullanılmayan importu siler, `undefined: strconv` gibi standart paket adını import eder.
    Değişen dosyaların göreli yolları döner."""
    changed: dict = {}

    def _src(rel):
        if rel not in changed:
            fp = out_path / rel
            if not fp.is_file():
                return None
            changed[rel] = fp.read_text(encoding="utf-8").split("\n")
        return changed[rel]

    drops: dict = {}
    for rel, line, pkg in _GO_UNUSED_RE.findall(err_text or ""):
        lines = _src(rel)
        if lines is None:
            continue
        i = int(line) - 1
        if 0 <= i < len(lines) and f'"{pkg}"' in lines[i]:
            drops.setdefault(rel, set()).add(i)
    # Modülün kendi içinde olmayan bir alt paketi import etmek ("notlar/server" ama server/ klasörü yok):
    # dosyalar zaten aynı pakette, import satırı ölü; paket adı nitelikli kullanılmıyorsa silinir.
    mod = re.search(r"^module\s+(\S+)", (out_path / "go.mod").read_text(encoding="utf-8")
                    if (out_path / "go.mod").is_file() else "", re.M)
    for rel, line, pkg in _GO_NOPKG_RE.findall(err_text or ""):
        if not mod or not (pkg == mod.group(1) or pkg.startswith(mod.group(1) + "/")):
            continue
        sub = out_path / pkg[len(mod.group(1)):].lstrip("/")
        if pkg != mod.group(1) and sub.is_dir() and any(sub.glob("*.go")):
            continue
        lines = _src(rel)
        if lines is None:
            continue
        i = int(line) - 1
        name = pkg.rsplit("/", 1)[-1]
        body = "\n".join(l for j, l in enumerate(lines) if j != i)
        if 0 <= i < len(lines) and f'"{pkg}"' in lines[i] and not re.search(rf"\b{re.escape(name)}\.\w", body):
            drops.setdefault(rel, set()).add(i)
    for rel, idxs in drops.items():
        lines = changed[rel]
        for i in sorted(idxs, reverse=True):
            if lines[i].strip().startswith("import "):
                lines[i] = ""
            else:
                del lines[i]
    for rel, name in _GO_UNDEF_RE.findall(err_text or ""):
        imp = _GO_STDLIB.get(name)
        lines = _src(rel)
        if not imp or lines is None:
            continue
        text = "\n".join(lines)
        if f'"{imp}"' in text or not re.search(rf"\b{name}\.\w", text):
            continue
        blk = next((i for i, l in enumerate(lines) if l.strip() == "import ("), None)
        if blk is not None:
            lines.insert(blk + 1, f'\t"{imp}"')
        else:
            pk = next((i for i, l in enumerate(lines) if l.startswith("package ")), None)
            if pk is None:
                continue
            lines.insert(pk + 1, f'\nimport "{imp}"')
    out = []
    for rel, lines in changed.items():
        new = "\n".join(lines)
        fp = out_path / rel
        if new != fp.read_text(encoding="utf-8"):
            fp.write_text(new, encoding="utf-8")
            out.append(rel)
    return out



# Ortak venv'de kurulu olup projenin istemediği pytest eklentileri: pytest-flask, `app` adlı her fixture'ı
# Flask uygulaması sanar ve ('tuple' object has no attribute 'response_class') gibi hatalarla gerçek hatayı gizler.
_FOREIGN_PYTEST_PLUGINS = {"flask": ("pytest-flask", "pytest_flask")}


def _foreign_pytest_plugin_flags(out_path: Path) -> list:
    """Projenin requirements/pyproject/conftest'inde adı geçmeyen yabancı eklentiler için `-p no:<ad>`."""
    text = ""
    for name in ("requirements.txt", "requirements-dev.txt", "pyproject.toml", "setup.cfg", "conftest.py"):
        try:
            text += (out_path / name).read_text(encoding="utf-8", errors="ignore").lower()
        except OSError:
            pass
    return [a for plug, names in _FOREIGN_PYTEST_PLUGINS.items()
            if not any(n in text for n in names) for a in ("-p", f"no:{plug}")]


def _sbx_run(cmd, *args, **kwargs):
    """subprocess.run + kum havuzu: proje klasöründe (cwd) çalışan komutlar bwrap içinde koşar
    (engines/sandbox.py; ev dizini ve sistem salt-okunur). Kum havuzu kapalı/yoksa düz subprocess.run."""
    try:
        from sandbox import wrap
        cmd = wrap(cmd, kwargs.get("cwd"))
    except Exception as exc:
        logger.debug("sandbox atlandı: %s", exc)
    return subprocess.run(cmd, *args, **kwargs)


_JS_CONST_RE = re.compile(r"TypeError[^\n]*: Assignment to constant variable\.[\s\S]*?\n\s+at (?:[^\n(]*\()?(?:file://)?([^\s():]+\.[cm]?[jt]sx?):(\d+):\d+")
_JS_ASSIGN_RE = re.compile(r"(?<![\w$.])([A-Za-z_$][\w$]*)\s*(?:(?:\*\*|<<|>>>|>>|\?\?|&&|\|\||[-+*/%&|^])?=(?![=>])|\+\+|--)"
                           r"|(?:\+\+|--)\s*([A-Za-z_$][\w$]*)")


def js_fix_const_assign(out_path: Path, text: str) -> list:
    """`TypeError: Assignment to constant variable.` hatasında yığındaki ilk proje satırında atanan değişkenin
    `const` tanımını `let` yapar (modelin en sık JS hatası). Değişen dosyaların göreli yolları döner."""
    out = []
    root = out_path.resolve()
    for path, line in _JS_CONST_RE.findall(text or ""):
        fp = Path(path) if os.path.isabs(path) else out_path / path
        try:
            rel = fp.resolve().relative_to(root).as_posix()
        except (ValueError, OSError):
            continue
        if "node_modules" in rel or not fp.is_file() or rel in out:
            continue
        lines = fp.read_text(encoding="utf-8").split("\n")
        i = int(line) - 1
        if not 0 <= i < len(lines):
            continue
        names = [a or b for a, b in _JS_ASSIGN_RE.findall(lines[i])]
        for j in range(i, -1, -1):
            hit = next((n for n in names if re.search(rf"\bconst\s+{re.escape(n)}\b(?![\w$])", lines[j])), None)
            if hit:
                lines[j] = re.sub(rf"\bconst(\s+{re.escape(hit)}\b)", r"let\1", lines[j], count=1)
                fp.write_text("\n".join(lines), encoding="utf-8")
                out.append(rel)
                break
    return out


_JS_REFERR_RE = re.compile(r"ReferenceError(?: \[Error\])?: ([A-Za-z_$][\w$]*) is not defined[\s\S]*?\n\s+at (?:[^\n(]*\()?(?:file://)?([^\s():]+\.[cm]?[jt]sx?):(\d+):\d+")


def js_fix_orphan_tests(out_path: Path, text: str) -> list:
    """Model yeni testleri sık sık en dıştaki `describe(...)` kapandıktan (`});`) sonra dosya sonuna ekler;
    `beforeEach` ile kurulan değişken (`let inventory`) orada tanımsızdır -> `ReferenceError: X is not defined`.
    Hata o kuyruktaki bir satırdaysa, X yalnızca bloğun içinde tanımlıysa ve kuyruk süslü parantez dengeliyse
    kuyruk son `});` satırının önüne taşınır. Değişen dosyaların göreli yolları döner."""
    out = []
    root = out_path.resolve()
    for name, path, line in _JS_REFERR_RE.findall(text or ""):
        fp = Path(path) if os.path.isabs(path) else out_path / path
        try:
            rel = fp.resolve().relative_to(root).as_posix()
        except (ValueError, OSError):
            continue
        if "node_modules" in rel or not fp.is_file() or rel in out:
            continue
        lines = fp.read_text(encoding="utf-8").split("\n")
        closes = [k for k, ln in enumerate(lines) if re.match(r"^\}\);?\s*$", ln)]
        i = int(line) - 1
        if not closes or not closes[-1] < i < len(lines):
            continue
        c = closes[-1]
        decl = re.compile(rf"\b(?:let|var|const)\s+{re.escape(name)}\b(?![\w$])")
        inner = any(decl.search(ln) for ln in lines[:c] if ln[:1].isspace())
        top = any(decl.search(ln) for ln in lines if not ln[:1].isspace())
        tail = lines[c + 1:]
        body = "\n".join(tail)
        if not inner or top or not body.strip() or body.count("{") != body.count("}") \
                or body.count("(") != body.count(")"):
            continue
        while tail and not tail[-1].strip():
            tail.pop()
        lines = lines[:c] + [""] + tail + [lines[c], ""]
        fp.write_text("\n".join(lines), encoding="utf-8")
        out.append(rel)
    return out


_GO_PKG_RE = re.compile(r"^package\s+(\w+)", re.M)


def go_fix_package_clauses(go_dir: Path) -> list:
    """Aynı klasörde farklı paket adları ("found packages main (main.go) and server (server.go)") Go'da derlenmez.
    Klasörde `func main()` varsa tüm dosyalar `package main`, yoksa çoğunluğun adı; harici test paketi
    (`x_test`) korunur. Değişen dosyalar döner."""
    changed = []
    by_dir: dict = {}
    for f in go_dir.rglob("*.go"):
        if any(x.startswith(".") or x in ("vendor", "testdata") for x in f.relative_to(go_dir).parts):
            continue
        by_dir.setdefault(f.parent, []).append(f)
    for d, files in by_dir.items():
        pkgs = {}
        for f in files:
            try:
                src = f.read_text(encoding="utf-8")
            except OSError:
                continue
            m = _GO_PKG_RE.search(src)
            if m:
                pkgs[f] = (m.group(1), src)
        names = {n for n, _s in pkgs.values() if not n.endswith("_test")}
        if len(names) <= 1:
            continue
        if any(re.search(r"^func main\(\)", src, re.M) for _n, src in pkgs.values()):
            want = "main"
        else:
            counts: dict = {}
            for f, (n, _s) in pkgs.items():
                if not n.endswith("_test") and not f.name.endswith("_test.go"):
                    counts[n] = counts.get(n, 0) + 1
            want = max(sorted(counts), key=lambda n: counts[n])
        for f, (n, src) in pkgs.items():
            if n != want and not n.endswith("_test"):
                f.write_text(_GO_PKG_RE.sub(f"package {want}", src, count=1), encoding="utf-8")
                changed.append(f.relative_to(go_dir).as_posix())
    return changed

def parse_go_test_json(stdout: str) -> dict:
    """`go test -json` çıktısı → yaprak test sayıları + okunur hata raporu (pytest özeti gibi).
    Alt testi olan üst testler sayılmaz (parametrize benzeri); derlemesi bozuk her paket 1 hata."""
    status: dict = {}
    outputs: dict = {}
    build_out: dict = {}
    build_failed: list = []
    pkg_out: dict = {}
    last_run: dict = {}
    panicked: list = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        act = ev.get("Action")
        if act == "build-output":
            build_out.setdefault(ev.get("ImportPath", ""), []).append(ev.get("Output", ""))
            continue
        if act == "build-fail":
            build_failed.append(ev.get("ImportPath", ""))
            continue
        pkg, test = ev.get("Package", ""), ev.get("Test")
        if act == "run" and test:
            last_run[pkg] = test
            outputs[(pkg, test)] = []   # yeniden koşu (panik sonrası -skip) eski çıktıyı yeniler
        elif act == "output":
            text = ev.get("Output", "")
            if test:
                outputs.setdefault((pkg, test), []).append(text)
            else:
                pkg_out.setdefault(pkg, []).append(text)
            # Panik test ikilisini öldürür; çıktısı üst teste düşer. Paniği son başlayan teste bağla ki
            # rapor gerçek nedeni (index out of range ...) göstersin ve kalan testler -skip ile koşulsun.
            if text.startswith("panic: ") and pkg in last_run and (pkg, last_run[pkg]) not in panicked:
                panicked.append((pkg, last_run[pkg]))
                outputs.setdefault((pkg, last_run[pkg]), []).append(text)
            elif panicked and panicked[-1][0] == pkg and _GO_FRAME_RE.search(text) and not _GO_SYSFRAME_RE.search(text):
                key = panicked[-1]
                if not any(_GO_FRAME_RE.search(l) for l in outputs.get(key, []) if not l.startswith("panic: ")):
                    outputs[key].append("    panic at " + _GO_FRAME_RE.search(text).group(0) + "\n")
        elif act in ("pass", "fail", "skip") and test:
            status[(pkg, test)] = act
    for key in panicked:   # sonraki -skip koşusunda atlanmış görünse de panik bir başarısızlıktır
        status[key] = "fail"
    parents = {(p, t.rsplit("/", 1)[0]) for (p, t) in status if "/" in t}
    leaves = {k: v for k, v in status.items() if k not in parents}
    passed = sum(1 for v in leaves.values() if v == "pass")
    failed_ids = [k for k, v in leaves.items() if v == "fail"]
    # Alt testleri geçtiği halde kendisi kalan üst test (alt test dışında t.Errorf): o da bir başarısızlık
    for k in parents:
        if status.get(k) == "fail" and not any(f[0] == k[0] and f[1].startswith(k[1] + "/") for f in failed_ids):
            failed_ids.append(k)
    errors = len(build_failed)
    parts: list = []
    for ip in build_failed:
        parts.append("".join(build_out.get(ip, [])).strip())
    for key in failed_ids[:8]:
        lines = [l.rstrip("\n") for l in outputs.get(key, [])
                 if not l.startswith("=== ") and not _GO_STACK_RE.search(l)]
        parts.append("\n".join(lines).strip())
    if not failed_ids and not build_failed:
        # testler dışında çöken paket (ör. TestMain/init panik): paket çıktısı
        for pkg, lines in pkg_out.items():
            text = "".join(lines)
            if "FAIL" in text and "panic" in text:
                errors += 1
                parts.append(text.strip()[-1200:])
    report = "\n\n".join(p for p in parts if p)[:3000]
    m = re.search(r"(?m)^\s*(?:\./)?([A-Za-z0-9_\-/\.]+_test\.go):\d+", report) or \
        re.search(r"(?m)^\s*(?:\./)?([A-Za-z0-9_\-/\.]+\.go):\d+", report)
    return {"passed": passed, "failed": len(failed_ids), "errors": errors, "report": report,
            "file": m.group(1) if m else "", "status": status, "panicked": panicked}


_GO_FRAME_RE = re.compile(r"[^\s]+\.go:\d+")
_GO_SYSFRAME_RE = re.compile(r"/go/src/|/pkg/mod/|/usr/lib/go|/usr/local/go|_testmain\.go")


def go_skip_pattern(panicked: list) -> str:
    """Panik yapan testleri atlayan `go test -skip` deseni. Go deseni önce üst düzey '|' ile seçeneklere,
    her seçeneği '/' ile seviyelere böler: ^TestA$|^TestB$/^y$ → yalnızca TestA ve TestB/y atlanır."""
    names = sorted({t for _, t in panicked})
    return "|".join("/".join("^" + re.escape(p) + "$" for p in n.split("/")) for n in names)


# ── JS/TS yardımcıları ──────────────────────────────────────────────────
_NODE_TEST_TIMEOUT_MS = 5000
_JS_SUFFIXES = (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".jsx", ".tsx")
_SKIP_PARTS = {"node_modules", "venv", ".venv", "dist", "build", "vendor", "temp_codes", "coverage"}


def _source_files(out_path: Path, suffixes: tuple) -> list:
    """Proje kaynak dosyaları (gizli dizinler, node_modules, venv, dist ... hariç)."""
    found = []
    for f in out_path.rglob("*"):
        if f.suffix in suffixes and f.is_file():
            rel = f.relative_to(out_path).parts
            if not any(p.startswith(".") or p in _SKIP_PARTS for p in rel):
                found.append(f)
    return found


def _is_js_test_file(f: Path) -> bool:
    n = f.name
    return (".test." in n or ".spec." in n or n.endswith(("_test.js", "-test.js", "_test.mjs", "-test.mjs"))
            or "test" in f.parent.parts or "tests" in f.parent.parts or "__tests__" in f.parent.parts)


def parse_js_test_counts(text: str) -> Optional[dict]:
    """node:test (spec/tap), Jest, Vitest, Mocha özetinden {passed, failed}; tanınmazsa None."""
    def _n(pat):
        m = re.findall(pat, text, re.MULTILINE)
        return int(m[-1]) if m else None
    # node --test (spec: "ℹ pass 3", tap: "# pass 3")
    # süresi dolan (--test-timeout) testler "cancelled" sayılır: onlar da başarısızdır
    p, f, c = _n(r"^[ℹ#] pass (\d+)"), _n(r"^[ℹ#] fail (\d+)"), _n(r"^[ℹ#] cancelled (\d+)")
    if p is not None or f is not None:
        return {"passed": p or 0, "failed": (f or 0) + (c or 0)}
    # Jest: "Tests:       1 failed, 3 passed, 4 total"
    m = re.findall(r"^Tests:\s+(.*\d+ total)", text, re.MULTILINE)
    if m:
        line = m[-1]
        fm, pm = re.search(r"(\d+) failed", line), re.search(r"(\d+) passed", line)
        return {"passed": int(pm.group(1)) if pm else 0, "failed": int(fm.group(1)) if fm else 0}
    # Vitest: "Tests  1 failed | 3 passed (4)"
    m = re.findall(r"^\s*Tests\s+(.*)\(\d+\)", text, re.MULTILINE)
    if m:
        line = m[-1]
        fm, pm = re.search(r"(\d+) failed", line), re.search(r"(\d+) passed", line)
        return {"passed": int(pm.group(1)) if pm else 0, "failed": int(fm.group(1)) if fm else 0}
    # Mocha: "  3 passing" / "  1 failing"
    p, f = _n(r"^\s+(\d+) passing"), _n(r"^\s+(\d+) failing")
    if p is not None or f is not None:
        return {"passed": p or 0, "failed": f or 0}
    return None


_JS_NOISE_RE = re.compile(r"^\s+at .*(?:node:internal|node_modules/|\(node:)|^\s*at async |^> |^npm (?:ERR!|error|notice)")


def js_failure_report(text: str, out_path: Path, limit: int = 3000) -> str:
    """Test çıktısından başarısız testler bölümü (iç yığın satırları ve mutlak yollar atılır)."""
    i = text.find("✖ failing tests:")
    if i < 0:
        i = text.find("●")                       # Jest
    if i < 0:
        m = re.search(r"(?m)^\s+\d+ failing", text)  # Mocha
        i = m.start() if m else -1
    body = text[i:] if i >= 0 else text[-limit:]
    lines = [l for l in body.splitlines() if not _JS_NOISE_RE.search(l)]
    out = "\n".join(lines).replace(str(out_path.resolve()) + "/", "").replace("file://", "")
    return out.strip()[:limit]


class CodeVerifier:
    """
    Projelerin fiziksel sentaks, derleme ve çalışma testlerini yöneten sınıf.
    """

    @classmethod
    def run_tests(cls, output_dir: str) -> dict:
        """
        Üretilen kodları örnek verilerle ve syntax/compile testleriyle fiziki olarak çalıştırıp dener.
        Hata veya derleme sorunu varsa yakalar.
        
        Döndürülen dict:
          syntax_ok  : bool
          executed   : bool
          error      : str | None
          error_type : str — 'syntax' | 'import' | 'runtime' | 'timeout' | 'pytest' | None
          output     : str
          file       : str — hatanın olduğu dosya adı
        """
        out_path = Path(output_dir)
        results = {
            "syntax_ok": True,
            "executed": False,
            "error": None,
            "error_type": None,
            "output": "",
            "file": "",
            "passed": None,
            "failed": None,
            "errors": None,
        }

        py_files = [f for f in out_path.rglob("*.py") if not any(p.startswith(".") for p in f.parts)]
        if not py_files:
            return results

        # 0. Modül Çakışması Ön Kontrolü: hem foo.py hem foo/ aynı anda varsa hata ver
        conflict_error = _check_module_conflicts(out_path)
        if conflict_error:
            results["syntax_ok"] = False
            results["error"] = conflict_error
            results["error_type"] = "import"
            results["file"] = conflict_error.split("'")[1] if "'" in conflict_error else ""
            return results

        # 1. Syntax & Compile Testi
        for py_file in py_files:
            rel_name = str(py_file.relative_to(out_path)).replace("\\", "/")
            try:
                res = _sbx_run(
                    [sys.executable, "-m", "py_compile", str(py_file)],
                    capture_output=True,
                    text=True,
                    timeout=8,
                )
                if res.returncode != 0:
                    stderr = _clean_and_truncate_traceback(res.stderr, 2000)
                    etype = "import" if "ImportError" in stderr or "ModuleNotFoundError" in stderr else "syntax"
                    results["syntax_ok"] = False
                    results["error"] = f"Sentaks Hatasi ({rel_name}):\n{stderr}"
                    results["error_type"] = etype
                    results["file"] = rel_name
                    return results
            except Exception as e:
                results["syntax_ok"] = False
                results["error"] = str(e)
                results["error_type"] = "syntax"
                results["file"] = rel_name
                return results

        # 1.5. Statik AST Import Analizi (Fonksiyon ve sınıf içindeki gizli import hatalarını yakala)
        import ast
        pkg_dirs = [d.name for d in out_path.iterdir() if d.is_dir() and not d.name.startswith(".") and (d / "__init__.py").exists()]
        for py_f in py_files:
            rel_name = str(py_f.relative_to(out_path)).replace("\\", "/")
            try:
                content = py_f.read_text(encoding="utf-8", errors="ignore")
                tree = ast.parse(content, filename=str(py_f))
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                        top_module = node.module.split(".")[0]
                        # Standart veya 3. parti değilse, ve kökte doğrudan yoksa:
                        if not (out_path / top_module).exists() and not (out_path / f"{top_module}.py").exists():
                            for pkg in pkg_dirs:
                                if (out_path / pkg / top_module).exists() or (out_path / pkg / f"{top_module}.py").exists():
                                    correct_import = f"{pkg}.{node.module}"
                                    results["syntax_ok"] = False
                                    results["error"] = (
                                        f"Gecersiz Iceri Aktarma (Import) Hatasi ({rel_name}, satir {node.lineno}):\n"
                                        f"'from {node.module} import ...' yerine projenin tam paket adi olan 'from {correct_import} import ...' kullanilmalidir."
                                    )
                                    results["error_type"] = "import"
                                    results["file"] = rel_name
                                    return results
            except Exception:
                pass

        # 1.6. Proje içi import/isim uyumu (create_app vs app gibi dosyalar arası kayma) —
        # testleri çalıştırmadan, deterministik. Checker çökerse doğrulamayı engellemez.
        try:
            from import_checker import check_project_imports, format_issues
            import_issues = check_project_imports(out_path)
            if import_issues:
                results["syntax_ok"] = False
                results["error"] = format_issues(import_issues)
                results["error_type"] = "import"
                results["file"] = import_issues[0].file
                return results
        except Exception as exc:
            logger.warning("Statik import kontrolu calismadi (devam ediliyor): %s", exc)

        # 2. Örnek Veri İle Çalıştırma / Pytest Testi
        # pytest varsayılanı: test_*.py VE *_test.py (n9b1 logstat: tests/parser_test.py bulunamadı, "test yok"
        # denip proje başarılı sayıldı; gerçekte 18/25)
        test_files = sorted({f for pat in ("test_*.py", "*_test.py") for f in out_path.rglob(pat)
                             if not any(p.startswith(".") or p in ("venv", "node_modules") for p in f.relative_to(out_path).parts)})
        # Tekilleştir: aynı modül isminin birden fazla yolda bulunmasını engelle (import file mismatch önlemi)
        seen_stems = set()
        unique_test_files = []
        for tf in test_files:
            if tf.stem not in seen_stems:
                seen_stems.add(tf.stem)
                unique_test_files.append(tf)
        all_test_files = unique_test_files

        entry_candidates = [f for f in py_files if f.name in ("main.py", "run.py", "app.py", "cli.py")]
        targets = all_test_files if all_test_files else entry_candidates

        if targets:
            target_entry = targets[0]

            try:
                from permission_manager import permission_manager
            except ImportError:
                from core.permission_manager import permission_manager

            # Otomatik Bağımlılık Yükleme — sistem venv'ine ASLA kurulmaz; <proje>/.venv kullanılır
            req_files = [f for f in out_path.rglob("requirements.txt") if not any(p in f.parts for p in (".venv", "venv", ".git", ".myfcli"))]
            if req_files:
                root_req = out_path / "requirements.txt"
                if not root_req.exists() and req_files:
                    try:
                        import shutil
                        shutil.copy2(req_files[0], root_req)
                    except Exception:
                        pass

            is_test = bool(all_test_files)
            # Proje python'u: venv gerekiyorsa (requirements veya pytest) oluştur; olmazsa sadece çalıştırma için sistem python'u
            proj_py = sys.executable
            venv_ready = False
            if req_files or is_test:
                if permission_manager.check_permission("run_command", "python -m venv .venv", agent_name="system_test"):
                    vpy, venv_err = _ensure_project_venv(out_path)
                    if vpy:
                        proj_py = vpy
                        venv_ready = True
                    else:
                        logger.warning("Proje venv'i hazir degil (sistem python'u ile devam, kurulum yok): %s", venv_err)

            if req_files and venv_ready:
                cmd_install = "pip install -r requirements.txt"
                if permission_manager.check_permission("run_command", cmd_install, agent_name="system_test"):
                    try:
                        # Test araçlarının (pytest vb.) eski sürümlerle ezilmesini engelle
                        safe_pkgs = []
                        raw_all = []
                        for rf in req_files:
                            try:
                                raw_text = rf.read_text(encoding="utf-8", errors="ignore")
                                raw_all.append(raw_text)
                                for rline in raw_text.splitlines():
                                    rline_clean = rline.strip()
                                    # '-r', '--index-url' gibi pip seçenekleri (argüman enjeksiyonu) atlanır
                                    if not rline_clean or rline_clean.startswith(("#", "`", "-")):
                                        continue
                                    pkg_name = re.split(r"[=<>!~\[;\s]", rline_clean)[0].strip().lower()
                                    if pkg_name in BUILTIN_AND_PROTECTED:
                                        continue
                                    if rline_clean not in safe_pkgs:
                                        safe_pkgs.append(rline_clean)
                            except Exception:
                                pass

                        if safe_pkgs:
                            req_hash = hashlib.sha256("\n".join(raw_all).encode("utf-8", errors="ignore")).hexdigest()
                            dep_tail = _install_requirements(proj_py, out_path, safe_pkgs, req_hash)
                            if dep_tail:
                                results["error"] = _dependency_error(dep_tail)
                                results["error_type"] = "dependency"
                                results["file"] = "requirements.txt"
                                return results
                    except Exception as exc:
                        logger.warning("Bagimlilik kurulum adimi hata verdi (devam ediliyor): %s", exc)

            # pytest proje venv'inde yoksa kur (requirements'ta olmasa bile)
            if is_test and venv_ready:
                try:
                    chk = _sbx_run([proj_py, "-c", "import pytest"], cwd=str(out_path),
                                         capture_output=True, text=True, timeout=30)
                    if chk.returncode != 0:
                        ok_p, err_p = _pip_install(proj_py, out_path, ["pytest"])
                        if not ok_p and _offline_importable(proj_py, out_path, err_p, ["pytest"]):
                            ok_p = True
                        if not ok_p:
                            logger.warning("pytest proje venv'ine kurulamadi: %s", err_p[-300:])
                except Exception as exc:
                    logger.warning("pytest kontrolu basarisiz: %s", exc)

            if is_test:
                rel_test_paths = [str(f.relative_to(out_path)) for f in all_test_files]
                cmd_str = f"pytest {' '.join(rel_test_paths[:3])}"
                # Harness eklentisi: 5xx yanıt gövdelerini rapora ekler (myf_pytest_plugin.py)
                run_args = [proj_py, "-m", "pytest", "-o", "pythonpath=.", "-p", "myf_pytest_plugin"]
                run_args += _foreign_pytest_plugin_flags(out_path) + rel_test_paths
                try:
                    from brain import _fix_project_conftests, _fix_unregistered_routers, _fix_uncalled_route_registrars
                    _fix_unregistered_routers(out_path)
                    _fix_uncalled_route_registrars(out_path)
                    _cf = _fix_project_conftests(out_path)
                    if _cf:
                        logger.info("conftest @pytest.fixture otomatik eklendi: %s", ", ".join(_cf))
                except Exception as exc:
                    logger.warning("conftest fixture duzeltmesi atlandi: %s", exc)
            else:
                run_args, cmd_str = _get_entry_exec_args(target_entry, out_path, proj_py)

            if not permission_manager.check_permission("run_command", cmd_str, agent_name="system_test"):
                results["error"] = "Test calistirmasi kullanici tarafindan reddedildi."
                results["error_type"] = "permission"
                return results

            try:
                env = os.environ.copy()
                paths = [str(out_path)]
                src_dir = out_path / "src"
                if src_dir.exists() and src_dir.is_dir():
                    paths.append(str(src_dir))
                # Top-level Python paketlerini de PYTHONPATH'e ekle
                for p in out_path.iterdir():
                    if p.is_dir() and not p.name.startswith(".") and p.name not in ("__pycache__", "venv", "env"):
                        paths.append(str(p))
                paths.append(os.path.dirname(os.path.abspath(__file__)))  # myf_pytest_plugin (en sonda: proje modülleri önce)
                env["PYTHONPATH"] = os.pathsep.join(paths)
                # Test bazlı sonuçlar (myf_pytest_plugin): QA'nın geçen testleri yeniden yazmasına karşı koruma için
                env["MYF_PYTEST_OUTCOMES"] = str(out_path / ".myfcli" / "test_outcomes.json")
                _before = _project_files(out_path) if is_test else None
                res = _sbx_run(
                    run_args,
                    cwd=str(out_path),
                    capture_output=True,
                    text=True,
                    timeout=20,
                    env=env,
                )
                if _before is not None:
                    _remove_test_artifacts(out_path, _before)
                results["executed"] = True
                results["output"] = res.stdout[:800]
                if is_test:
                    results.update(_parse_pytest_counts(res.stdout))
                if res.returncode != 0:
                    error_out = res.stderr.strip() if res.stderr.strip() else res.stdout.strip()
                    # Pytest çıkış kodu 5: ExitCode.NO_TESTS_COLLECTED (0 test toplandı / test fonksiyonu yok)
                    # SADECE çıktıda gerçek bir hata (ERROR, FAILED, Traceback, Exception) yoksa bu temiz kabul edilir.
                    has_collection_error = (
                        "error" in error_out.lower()
                        or "failed" in error_out.lower()
                        or "traceback" in error_out.lower()
                    )
                    if is_test and res.returncode == 5 and not has_collection_error:
                        # Test dosyalari var ama hicbiri toplanmadi: sessiz gecis degil, hata
                        results["executed"] = True
                        results["output"] = "Pytest: 0 test toplandi (tanimli test bulunamadi)."
                        results["passed"] = results["failed"] = results["errors"] = 0
                        failing_t = str(target_entry.relative_to(out_path)).replace("\\", "/")
                        results["error"] = (
                            f"Pytest hicbir test toplayamadi ({failing_t}): test dosyalari var ama "
                            f"test fonksiyonu/sinifi bulunamadi.\n[Komut]: {cmd_str}\n[Terminal]:\n{res.stdout.strip()[:800]}"
                        )
                        results["error_type"] = "no_tests"
                        results["file"] = failing_t
                    else:
                        # Eğer ModuleNotFoundError / ImportError oluştuysa ve eksik paket harici bir pip paketi ise, dinamik olarak kurup testi tekrar dene
                        # Eksik paket: "No module named 'x'" ya da kütüphanenin kendi mesajı
                        # ("requires the httpx2 package to be installed", "$ pip install httpx2")
                        top_pkg = _missing_package_from_error(error_out)
                        if top_pkg:
                            if top_pkg.lower() not in BUILTIN_AND_PROTECTED and not (out_path / top_pkg).exists() and not (out_path / f"{top_pkg}.py").exists():
                                is_internal = any(list(out_path.rglob(f"{top_pkg}.py")) + list(out_path.rglob(top_pkg)))
                                # PEP 508 isim karakterleri; '-' ile baslayamaz (pip arguman enjeksiyonu)
                                pkg_ok = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._\-]*", top_pkg) is not None
                                if pkg_ok and not is_internal:
                                    from permission_manager import permission_manager
                                    pkg_ok = permission_manager.check_permission("run_command", f"pip install {top_pkg}", "test_runner")
                                    if not pkg_ok:
                                        logger.info("[TEST_RUNNER] pip install izni verilmedi: %s", top_pkg)
                                if pkg_ok and not is_internal and venv_ready:
                                    try:
                                        logger.info("[TEST_RUNNER] Eksik 3. parti paket tespit edildi: %s, pip install deneniyor...", top_pkg)
                                        pip_try = _sbx_run(
                                            [proj_py, "-m", "pip", "install", top_pkg],
                                            cwd=str(out_path),
                                            capture_output=True,
                                            text=True,
                                            timeout=60,
                                        )
                                        if pip_try.returncode == 0:
                                            _append_requirement(out_path, top_pkg)
                                            res = _sbx_run(
                                                run_args,
                                                cwd=str(out_path),
                                                capture_output=True,
                                                text=True,
                                                timeout=20,
                                                env=env,
                                            )
                                            results["output"] = res.stdout[:800]
                                            results.update(_parse_pytest_counts(res.stdout))
                                            if res.returncode == 0:
                                                results["executed"] = True
                                                results["error"] = None
                                                results["error_type"] = None
                                                return results
                                            else:
                                                error_out = res.stderr.strip() if res.stderr.strip() else res.stdout.strip()
                                    except Exception as ex:
                                        logger.debug("[TEST_RUNNER] Otomatik paket kurulum denemesi hatası: %s", ex)

                        if "ImportError" in error_out or "ModuleNotFoundError" in error_out:
                            etype = "import"
                        elif "SyntaxError" in error_out or "IndentationError" in error_out:
                            etype = "syntax"
                        elif "AssertionError" in error_out or "FAILED" in error_out:
                            etype = "assertion"
                        elif "TypeError" in error_out or "AttributeError" in error_out or "NameError" in error_out:
                            etype = "runtime"
                        elif is_test:
                            etype = "pytest"
                        else:
                            etype = "runtime"

                        # Hatanın meydana geldiği asıl dosyayı yakala:
                        failing_file = str(target_entry.relative_to(out_path)).replace("\\", "/")

                        # 1. Açık bir sentaks/girinti hatası varsa doğrudan o dosyayı al:
                        #    Örn: File ".../app/services/note_service.py", line 13
                        #         IndentationError: expected an indented block
                        syntax_m = re.search(r'File\s+[\'"]([^\'"]+\.py)[\'"],\s+line\s+(\d+).*?(?:SyntaxError|IndentationError|TabError)', error_out, re.DOTALL)
                        found_syntax = False
                        if syntax_m:
                            cand_s = syntax_m.group(1).replace("\\", "/").strip()
                            if not any(sys_dir in cand_s for sys_dir in ("/usr/", "site-packages", ".venv", "lib/python")):
                                p_s = Path(cand_s)
                                try:
                                    if p_s.is_relative_to(out_path):
                                        failing_file = str(p_s.relative_to(out_path)).replace("\\", "/")
                                        found_syntax = True
                                except Exception:
                                    pass
                                if not found_syntax:
                                    if str(p_s).startswith(str(out_path)):
                                        failing_file = str(p_s)[len(str(out_path)):].lstrip("/\\").replace("\\", "/")
                                        found_syntax = True
                                    elif (out_path / cand_s).exists():
                                        failing_file = cand_s
                                        found_syntax = True
                                    elif list(out_path.rglob(p_s.name)):
                                        failing_file = str(list(out_path.rglob(p_s.name))[0].relative_to(out_path)).replace("\\", "/")
                                        found_syntax = True

                        # 2. Genel çağrı yığınını metin sırasına göre (finditer ile) topla:
                        if not found_syntax:
                            frame_pattern = r'(?:File\s+[\'"](?P<f1>[^\'"]+\.py)[\'"],\s+line\s+(?P<l1>\d+))|(?:(?:^|\s|\b)(?P<f2>[a-zA-Z0-9_\-\./\\]+\.py):(?P<l2>\d+):)'
                            frame_cands = []
                            for m in re.finditer(frame_pattern, error_out):
                                cand_path = (m.group('f1') or m.group('f2') or '').replace("\\", "/").strip()
                                if not cand_path or any(sys_dir in cand_path for sys_dir in ("/usr/", "site-packages", ".venv", "lib/python")):
                                    continue
                                p = Path(cand_path)
                                rel_path = ""
                                try:
                                    if p.is_relative_to(out_path):
                                        rel_path = str(p.relative_to(out_path)).replace("\\", "/")
                                except Exception:
                                    pass
                                if not rel_path and str(p).startswith(str(out_path)):
                                    rel_path = str(p)[len(str(out_path)):].lstrip("/\\").replace("\\", "/")
                                if not rel_path and (out_path / cand_path).exists():
                                    rel_path = cand_path
                                if not rel_path:
                                    matches = list(out_path.rglob(p.name))
                                    if matches:
                                        rel_path = str(matches[0].relative_to(out_path)).replace("\\", "/")
                                if rel_path and rel_path not in frame_cands:
                                    frame_cands.append(rel_path)

                            # Uygulama kodları ve test kodlarını ayır
                            from brain import is_test_path
                            app_cands = [fc for fc in frame_cands if not is_test_path(fc)]
                            test_cands = [fc for fc in frame_cands if is_test_path(fc)]

                            if etype in ("syntax", "import", "runtime") and app_cands:
                                # Uygulama içindeki çöküş: en derin (son) uygulama çerçevesini seç
                                failing_file = app_cands[-1]
                            elif frame_cands:
                                # Assertion hatası veya sadece test dosyası varsa en derin çerçeveyi seç
                                failing_file = frame_cands[-1]
                            else:
                                file_match = re.search(r"(?:ERROR|FAILED)\s+([a-zA-Z0-9_\-\./\\]+\.py)", error_out)
                                if file_match:
                                    cand_f = file_match.group(1).replace("\\", "/")
                                    if (out_path / cand_f).exists():
                                        failing_file = cand_f

                        results["error"] = (
                            f"Calistirma Hatasi ({failing_file}):\n"
                            f"[Komut]: {cmd_str}\n"
                            f"[Dizin]: {out_path}\n"
                            f"[Terminal]:\n{_clean_and_truncate_traceback(error_out, 3000)}"
                        )
                        results["error_type"] = etype
                        results["file"] = failing_file
                else:
                    # Pytest geçti veya test yok. Şimdi tüm modülleri ve ana giriş noktalarını doğrula:
                    for py_f in py_files:
                        if py_f.name.startswith("test_") or py_f.name.endswith("_test.py") or ".myfcli" in str(py_f):
                            continue
                        rel_py = str(py_f.relative_to(out_path)).replace("\\", "/")
                        mod_name = rel_py[:-3].replace("/", ".").replace("\\", ".")
                        if mod_name.endswith(".__init__"):
                            mod_name = mod_name[:-9]
                        if not mod_name:
                            continue
                        try:
                            imp_res = _sbx_run(
                                [proj_py, "-c", f"import {mod_name}"],
                                cwd=str(out_path),
                                capture_output=True,
                                text=True,
                                timeout=6,
                                env=env,
                            )
                            if imp_res.returncode != 0 and imp_res.stderr.strip():
                                err_text = _clean_and_truncate_traceback(imp_res.stderr.strip(), 2000)
                                etype = "import" if "ImportError" in err_text or "ModuleNotFoundError" in err_text else "runtime"
                                results["error"] = (
                                    f"Modul Import / Calistirma Hatasi ({rel_py}):\n"
                                    f"[Komut]: python -c 'import {mod_name}'\n"
                                    f"[Terminal]:\n{err_text}"
                                )
                                results["error_type"] = etype
                                results["file"] = rel_py
                                break
                        except Exception:
                            pass

                    if not results.get("error"):
                        for entry_file in entry_candidates:
                            try:
                                base_args, base_cmd = _get_entry_exec_args(entry_file, out_path, proj_py)
                                dry_res = _sbx_run(
                                    base_args + ["--help"],
                                    cwd=str(out_path),
                                    capture_output=True,
                                    text=True,
                                    timeout=6,
                                    env=env,
                                )
                                if dry_res.returncode != 0 and dry_res.stderr.strip():
                                    err_text = _clean_and_truncate_traceback(dry_res.stderr.strip(), 2000)
                                    rel_entry = str(entry_file.relative_to(out_path)).replace("\\", "/")
                                    results["error"] = (
                                        f"Giris Noktasi Import Hatasi ({rel_entry}):\n"
                                        f"[Komut]: {base_cmd} --help\n"
                                        f"[Terminal]:\n{err_text}"
                                    )
                                    results["error_type"] = "import"
                                    results["file"] = rel_entry
                                    break
                                else:
                                    # 3. Canlı Smoke Testi: Alt komutları (train, predict vb.) ve girdi parametrelerini test et
                                    subcmd_matches = re.findall(r"\{([a-zA-Z0-9_,\s\-]+)\}", dry_res.stdout)
                                    subcmds = []
                                    if subcmd_matches:
                                        for sc_group in subcmd_matches:
                                            subcmds.extend([s.strip() for s in sc_group.split(",") if s.strip()])

                                    cmds_to_test = [base_args + [sc] for sc in subcmds[:3]]
                                    if not cmds_to_test:
                                        temp_smoke_file = out_path / ".myfcli" / "smoke_sample.log"
                                        temp_smoke_file.parent.mkdir(parents=True, exist_ok=True)
                                        if not temp_smoke_file.exists() or temp_smoke_file.stat().st_size == 0:
                                            temp_smoke_file.write_text(
                                                "2026-08-28 12:00:00 INFO 127.0.0.1 Test message\n"
                                                "2026-08-28 12:00:01 ERROR 192.168.1.100 Connection failed\n"
                                                "2026-08-28 12:00:02 WARN 192.168.1.100 Endpoint not found\n",
                                                encoding="utf-8"
                                            )
                                        cmds_to_test = [base_args + [str(temp_smoke_file)]]

                                    for cmd_args in cmds_to_test:
                                        smoke_res = _sbx_run(
                                            cmd_args,
                                            cwd=str(out_path),
                                            capture_output=True,
                                            text=True,
                                            timeout=6,
                                            env=env,
                                        )
                                        smoke_err = (smoke_res.stderr + "\n" + smoke_res.stdout).strip()
                                        if ("Traceback" in smoke_err or "ModuleNotFoundError" in smoke_err or "ImportError" in smoke_err or "AttributeError" in smoke_err or "TypeError" in smoke_err) and smoke_res.returncode != 0:
                                            smoke_failing = str(entry_file.relative_to(out_path)).replace("\\", "/")
                                            tb_m = re.findall(r'File\s+"([^"]+\.py)"', smoke_err)
                                            if tb_m:
                                                for cand_p in reversed(tb_m):
                                                    p_cand = Path(cand_p)
                                                    if p_cand.exists() and str(p_cand).startswith(str(out_path)):
                                                        smoke_failing = str(p_cand)[len(str(out_path)):].lstrip("/\\").replace("\\", "/")
                                                        break

                                            cmd_str_clean = " ".join(Path(a).name if "/" in a or "\\" in a else a for a in cmd_args)
                                            results["error"] = (
                                                f"Calisma Zamani (Runtime) Hatasi ({smoke_failing}):\n"
                                                f"[Komut]: {cmd_str_clean}\n"
                                                f"[Terminal]:\n{smoke_err[:1200]}"
                                            )
                                            results["error_type"] = "runtime"
                                            results["file"] = smoke_failing
                                            break
                            except Exception:
                                pass
            except subprocess.TimeoutExpired as te:
                results["executed"] = True
                if not is_test and _timeout_is_ready(te):
                    # Sunucu/dev-server hazir mesaji verdi: bilincli uzun calisan surec, basari
                    results["output"] = "Zaman asimi (sunucu ayaga kalkti, hazir isareti goruldu)"
                    results["error_type"] = None
                else:
                    results["output"] = "Zaman asimi"
                    results["error"] = (
                        f"Zaman Asimi: {cmd_str} 20sn icinde bitmedi ve sunucu hazir isareti vermedi "
                        f"(sonsuz dongu/bloklayan cagri olabilir)."
                    )
                    results["error_type"] = "timeout"
                    results["file"] = str(target_entry.relative_to(out_path)).replace("\\", "/")
            except Exception as e:
                results["error"] = str(e)
                results["error_type"] = "runtime"

        return results

    # ────────────────────────────────────────────────────────────────────
    # Cok Dilli Destek — Node.js/TypeScript, Rust, Go
    #
    # Asagidaki metotlar run_tests() (Python) ile AYNI sozlesmeyi (results
    # dict sekli: syntax_ok, executed, error, error_type, output, file)
    # kullanir, boylece main.py ve fix_engine.py TARAFINDA HICBIR degisiklik
    # gerekmez — sadece hangi motorun cagrildigi degisir.
    # ────────────────────────────────────────────────────────────────────

    @classmethod
    def run_node_ts_tests(cls, output_dir: str) -> dict:
        """
        Node.js / TypeScript projeleri icin fiziksel dogrulama:
          1. Bagimlilik varsa ve node_modules yoksa 'npm install'.
          2. tsconfig.json + node_modules varsa 'npx tsc --noEmit' (tip/sozdizim kontrolu).
          3. Testler: package.json'da gercek 'test' script'i varsa 'npm test', yoksa test dosyalari
             varsa 'node --test'. Cikti ozetinden (node:test/Jest/Vitest/Mocha) passed/failed sayilir.
        """
        out_path = Path(output_dir)
        results = {
            "syntax_ok": True, "executed": False, "error": None,
            "error_type": None, "output": "", "file": "",
            "verified": True, "language": "node",
        }

        from permission_manager import permission_manager

        pkg_json_path = out_path / "package.json"
        pkg_data: dict = {}
        if pkg_json_path.exists():
            try:
                pkg_data = json.loads(pkg_json_path.read_text(encoding="utf-8"))
                if not isinstance(pkg_data, dict):
                    raise ValueError("package.json bir JSON nesnesi degil")
            except Exception as exc:
                results["syntax_ok"] = False
                results["error"] = f"package.json okunamadi/gecersiz JSON: {exc}"
                results["error_type"] = "syntax"
                results["file"] = "package.json"
                results["passed"], results["failed"], results["errors"] = 0, 0, 1
                return results

        node_modules = out_path / "node_modules"
        has_deps = bool(pkg_data.get("dependencies") or pkg_data.get("devDependencies"))
        if has_deps and not node_modules.exists():
            if permission_manager.check_permission("run_command", "npm install", agent_name="system_test"):
                try:
                    inst_res = _sbx_run(
                        ["npm", "install", "--no-audit", "--no-fund", "--ignore-scripts"],   # postinstall vb. koşmaz
                        cwd=str(out_path), capture_output=True, text=True, timeout=240,
                    )
                    if inst_res.returncode != 0:
                        err = (inst_res.stderr or "")[-1500:]
                        logger.warning("npm install basarisiz oldu: %s", err[-500:])
                        if "E404" in err or "ETARGET" in err or "No matching version" in err:
                            # Uydurma paket adı/sürümü: modelin düzeltebileceği gerçek bir hata
                            results["syntax_ok"] = False
                            results["executed"] = True
                            results["error"] = f"npm install Hatasi (paket/surum bulunamadi):\n[Komut]: npm install\n[Terminal]:\n{err}"
                            results["error_type"] = "dependency"
                            results["file"] = "package.json"
                            results["passed"], results["failed"], results["errors"] = 0, 0, 1
                            return results
                except FileNotFoundError:
                    results["verified"] = False
                    results["output"] = "npm bulunamadi (Node.js kurulu degil olabilir), fiziksel dogrulama atlandi."
                    return results
                except subprocess.TimeoutExpired:
                    logger.warning("npm install 240sn icinde tamamlanamadi, devam ediliyor.")

        # 1. TypeScript tip/sozdizim kontrolu
        if (out_path / "tsconfig.json").exists() and (node_modules / "typescript").exists():
            try:
                tsc_res = _sbx_run(
                    ["npx", "--no-install", "tsc", "--noEmit"],
                    cwd=str(out_path), capture_output=True, text=True, timeout=120,
                )
                results["executed"] = True
                if tsc_res.returncode != 0:
                    err_out = (tsc_res.stdout or tsc_res.stderr).strip()
                    file_match = re.search(r"^([a-zA-Z0-9_\-\./\\\[\]]+\.tsx?)\(\d+,\d+\)", err_out, re.MULTILINE)
                    results["syntax_ok"] = False
                    results["error"] = f"TypeScript Tip/Sozdizim Hatasi:\n[Komut]: npx tsc --noEmit\n[Terminal]:\n{err_out[:1500]}"
                    results["error_type"] = "syntax"
                    results["file"] = file_match.group(1).replace("\\", "/") if file_match else ""
                    results["passed"], results["failed"], results["errors"] = 0, 0, 1
                    return results
            except FileNotFoundError:
                logger.warning("npx/tsc bulunamadi, TypeScript kontrolu atlandi.")
            except subprocess.TimeoutExpired:
                logger.warning("tsc --noEmit zaman asimina ugradi, kontrol atlandi.")

        # 2. Test komutu
        scripts = pkg_data.get("scripts") or {}
        test_script = scripts.get("test", "") if isinstance(scripts, dict) else ""
        test_files = [f for f in _source_files(out_path, _JS_SUFFIXES) if _is_js_test_file(f)]
        if test_script and "no test specified" not in test_script.lower():
            cmd, label = ["npm", "test"], "npm test"
            if has_deps and not node_modules.exists():
                results["verified"] = False
                results["output"] = "node_modules kurulamadi; npm test calistirilamadi."
                return results
            # `node --test` script'i doğrudan koşulur: test başına süre sınırı (--test-timeout NODE_OPTIONS'ta
            # yasak) asılı kalan testi adıyla düşürür, diğerleri koşmaya devam eder (jsapi: 'listening' beklemesi).
            _m = re.fullmatch(r"\s*node\s+--test\b([^&|;<>`$]*)", test_script)
            if _m and "--test-timeout" not in test_script:
                import shlex
                cmd = ["node", "--test", f"--test-timeout={_NODE_TEST_TIMEOUT_MS}", *shlex.split(_m.group(1))]
        elif test_files:
            cmd, label = ["node", "--test", f"--test-timeout={_NODE_TEST_TIMEOUT_MS}"], "node --test"
        else:
            results["no_tests"] = True
            return results
        if not permission_manager.check_permission("run_command", label, agent_name="system_test"):
            results["verified"] = False
            return results
        env = dict(os.environ, CI="1", FORCE_COLOR="0", NO_COLOR="1")
        _node_results = None
        if label == "node --test" or "node --test" in test_script:
            try:   # test başına sonuç (odaklı onarım için); spec çıktısı stdout'ta aynen kalır
                from focused_repair_js import reporter_env
                env, _node_results = reporter_env(out_path, env)
            except Exception as exc:
                logger.debug("node reporter eklenemedi: %s", exc)
        try:
            for _ in range(4):
                test_res = _sbx_run(cmd, cwd=str(out_path), capture_output=True, text=True,
                                          timeout=180, env=env)
                _out = (test_res.stdout or "") + "\n" + (test_res.stderr or "")
                fixed = js_fix_const_assign(out_path, _out) + js_fix_orphan_tests(out_path, _out)
                if not fixed:
                    break
                logger.info("[test_runner] JS otomatik düzeltme (const->let / describe dışı test): %s", fixed)
                results.setdefault("autofixed", []).extend(f for f in fixed if f not in results.get("autofixed", []))
        except FileNotFoundError:
            results["verified"] = False
            results["output"] = f"{cmd[0]} bulunamadi, fiziksel dogrulama atlandi."
            return results
        except subprocess.TimeoutExpired:
            results["executed"] = True
            results["syntax_ok"] = False
            results["error"] = (f"Test Zaman Asimi:\n[Komut]: {label}\n180sn icinde tamamlanamadi "
                                "(izleme/watch modu, kapanmayan sunucu ya da sonsuz dongu?).")
            results["error_type"] = "timeout"
            results["file"] = "package.json"
            results["passed"], results["failed"], results["errors"] = 0, 0, 1
            return results
        results["executed"] = True
        if _node_results is not None:
            try:
                from focused_repair_js import write_outcomes as _js_outcomes
                _js_outcomes(out_path, _node_results)
            except Exception as exc:
                logger.debug("node test_outcomes yazılamadı: %s", exc)
        text = (test_res.stdout or "") + "\n" + (test_res.stderr or "")
        counts = parse_js_test_counts(text)
        if counts:
            results["passed"], results["failed"] = counts["passed"], counts["failed"]
            results["errors"] = 0
            results["output"] = f"{label}: {counts['passed']} passed, {counts['failed']} failed"
        if test_res.returncode == 0 and (not counts or not counts["failed"]):
            if counts and not counts["passed"]:
                results["no_tests"] = True
            return results
        if not counts or not (counts["failed"] or counts["passed"]):
            # sayaç yok ya da hiçbir test koşmadan başarısız (ör. describe gövdesinde ReferenceError)
            results["passed"], results["failed"], results["errors"] = 0, 0, 1
            counts = None
        report = js_failure_report(text, out_path)
        # Dosya düzeyinde kalan "test" (node:test kullanmayan betik ya da yüklemede çöken dosya): node --test yalnızca
        # 'test failed' der; dosyayı doğrudan koşup gerçek çıktıyı ekle (ml4m3b1 jsapi: asıl hata '200 !== 201')
        _file_fails = re.findall(r"^✖ ((?:[\w.\-]+/)*[\w.\-]+\.[cm]?js) \(", text, re.M)
        for _ff in list(dict.fromkeys(_file_fails))[:2]:
            try:
                _fr = _sbx_run(["node", _ff], cwd=str(out_path), capture_output=True, text=True,
                                     timeout=30, env=env)
                _ftxt = "\n".join(l for l in ((_fr.stdout or "") + (_fr.stderr or "")).splitlines()
                                  if not _JS_NOISE_RE.search(l))
                _ftxt = _ftxt.replace(str(out_path.resolve()) + "/", "").strip()
                if _ftxt:
                    report += f"\n\n[node {_ff}]:\n{_ftxt[-1500:]}"
            except (OSError, subprocess.SubprocessError):
                pass
        fm = re.search(r"(?m)([A-Za-z0-9_\-./]+\.(?:test|spec)\.[cm]?[jt]sx?):\d+", report) or \
            re.search(r"(?m)([A-Za-z0-9_\-./]+\.[cm]?[jt]sx?):\d+", report)
        results["file"] = fm.group(1).lstrip("./") if fm else ""
        results["syntax_ok"] = bool(counts)
        results["error_type"] = "assertion" if counts else "runtime"
        summary = (f"=== {results['failed']} failed, {results['passed']} passed ===" if counts
                   else "=== testler calismadi (yukleme/sozdizim hatasi) ===")
        results["error"] = f"JS Test Hatasi:\n[Komut]: {label}\n[Terminal]:\n{report}\n{summary}"
        return results

    @classmethod
    def run_rust_tests(cls, output_dir: str) -> dict:
        """Rust projeleri icin 'cargo check' ile hizli tip/sozdizim dogrulamasi."""
        out_path = Path(output_dir)
        results = {
            "syntax_ok": True, "executed": False, "error": None,
            "error_type": None, "output": "", "file": "",
            "verified": True, "language": "rust",
        }
        from permission_manager import permission_manager
        if not permission_manager.check_permission("run_command", "cargo check", agent_name="system_test"):
            results["verified"] = False
            return results
        try:
            res = _sbx_run(
                ["cargo", "check", "--message-format=short"],
                cwd=str(out_path), capture_output=True, text=True, timeout=120,
            )
            results["executed"] = True
            if res.returncode != 0:
                err_out = (res.stderr or "").strip()
                file_match = re.search(r"^([a-zA-Z0-9_\-\./\\]+\.rs):\d+:\d+", err_out, re.MULTILINE)
                results["syntax_ok"] = False
                results["error"] = f"Rust Derleme Hatasi:\n[Komut]: cargo check\n[Terminal]:\n{err_out[:1500]}"
                results["error_type"] = "syntax"
                results["file"] = file_match.group(1).replace("\\", "/") if file_match else ""
        except FileNotFoundError:
            results["verified"] = False
            results["output"] = "cargo bulunamadi (Rust kurulu degil olabilir), fiziksel dogrulama atlandi."
        except subprocess.TimeoutExpired:
            logger.warning("cargo check zaman asimina ugradi.")
        return results

    @classmethod
    def run_go_tests(cls, output_dir: str) -> dict:
        """Go projeleri: go.mod yoksa oluşturur, 'go build ./...' (derleme), sonra 'go test -json ./...'
        ile test başına geçti/kaldı sayar (pytest sonucu gibi passed/failed/errors döner)."""
        out_path = Path(output_dir)
        results = {
            "syntax_ok": True, "executed": False, "error": None,
            "error_type": None, "output": "", "file": "",
            "verified": True, "language": "go",
        }
        from permission_manager import permission_manager
        if not permission_manager.check_permission("run_command", "go test ./...", agent_name="system_test"):
            results["verified"] = False
            return results
        env = dict(os.environ, GOFLAGS=os.environ.get("GOFLAGS", "-mod=mod"), GOTOOLCHAIN="local")
        try:
            _ensure_go_mod(out_path, env)
            go_dir = go_module_dir(out_path)
            sub = "" if go_dir == out_path else go_dir.relative_to(out_path).as_posix() + "/"
            _pk = go_fix_package_clauses(go_dir)
            if _pk:
                logger.info("[test_runner] Go paket adı düzeltildi: %s", _pk)
                results["autofixed"] = [sub + f for f in _pk]
            import tempfile
            try:   # kum havuzu açıksa derleme çıktısı onun yazılabilir geçici klasörüne
                from sandbox import enabled as _sbx_on, _private_tmp
                _tmp_parent = _private_tmp() if _sbx_on() else None
            except Exception:
                _tmp_parent = None
            _bin_dir = tempfile.mkdtemp(prefix="myf_gobuild_", dir=_tmp_parent)
            # ikili proje klasörüne yazılmasın; ana paket yoksa `-o dizin` hata verir (o durumda ikili de üretilmez)
            _has_main = any(re.search(r"^package main\b", f.read_text(encoding="utf-8", errors="replace"), re.M)
                            for f in go_dir.rglob("*.go") if not f.name.endswith("_test.go"))
            build_cmd = ["go", "build", "-o", _bin_dir + os.sep, "./..."] if _has_main else ["go", "build", "./..."]
            res = _sbx_run(build_cmd, cwd=str(go_dir), capture_output=True,
                                 text=True, timeout=180, env=env)
            if res.returncode != 0 and _GO_TIDY_RE.search(res.stderr or ""):
                _sbx_run(["go", "mod", "tidy"], cwd=str(go_dir), capture_output=True, text=True,
                               timeout=180, env=env)
                res = _sbx_run(build_cmd, cwd=str(go_dir), capture_output=True,
                                     text=True, timeout=180, env=env)
            # Import hatalarını (kullanılmayan / eksik standart paket) deterministik düzelt; test dosyaları da
            # derlensin diye hiç test koşmayan `go test -run ^$` (testleri de derler) çıktısı kullanılır.
            for _ in range(3):
                vet = _sbx_run(["go", "test", "-count=1", "-run", "^$", "./..."], cwd=str(go_dir),
                                     capture_output=True, text=True, timeout=180, env=env)
                fixed = go_fix_imports(go_dir, (vet.stdout or "") + (vet.stderr or "") + (res.stderr or ""))
                if not fixed:
                    break
                logger.info("[test_runner] Go import düzeltmesi: %s", fixed)
                _sbx_run(["gofmt", "-w", *fixed], cwd=str(go_dir), capture_output=True, timeout=60)
                results.setdefault("autofixed", []).extend(sub + f for f in fixed if sub + f not in results.get("autofixed", []))
                res = _sbx_run(build_cmd, cwd=str(go_dir), capture_output=True,
                                     text=True, timeout=180, env=env)
            import shutil as _sh
            _sh.rmtree(_bin_dir, ignore_errors=True)
            results["executed"] = True
            if res.returncode != 0:
                err_out = (res.stderr or "").strip()
                file_match = re.search(r"^(?:\./)?([a-zA-Z0-9_\-\./\\]+\.go):\d+:\d+", err_out, re.MULTILINE)
                results["syntax_ok"] = False
                results["error"] = f"Go Derleme Hatasi:\n[Komut]: go build ./...\n[Terminal]:\n{err_out[:1500]}"
                results["error_type"] = "syntax"
                results["file"] = sub + file_match.group(1).replace("\\", "/") if file_match else ""
                results["passed"], results["failed"], results["errors"] = 0, 0, 1
                return results
            if not any(go_dir.rglob("*_test.go")):
                results["no_tests"] = True
                results["output"] = "go build ./... basarili; *_test.go yok."
                return results
            tres = _sbx_run(["go", "test", "-json", "-count=1", "./..."], cwd=str(go_dir),
                                  capture_output=True, text=True, timeout=300, env=env)
        except FileNotFoundError:
            results["verified"] = False
            results["output"] = "go bulunamadi (Go kurulu degil olabilir), fiziksel dogrulama atlandi."
            return results
        except subprocess.TimeoutExpired:
            results["executed"] = True
            results["syntax_ok"] = False
            results["error"] = "Go Test Zaman Asimi:\n[Komut]: go test ./...\n300sn icinde tamamlanamadi (sonsuz dongu/kilitlenme?)."
            results["error_type"] = "timeout"
            results["passed"], results["failed"], results["errors"] = 0, 0, 1
            return results
        parsed = parse_go_test_json(tres.stdout or "")
        # Bir testteki panik sonraki testleri hiç koşturmaz: panikleyenleri atlayıp kalanları yeniden koş,
        # yoksa paniği gideren ama kalanları da etkileyen bir düzeltme gerileme gibi ölçülür.
        go_stdout = tres.stdout or ""
        for _ in range(6):
            pat = go_skip_pattern(parsed.get("panicked") or [])
            if not pat:
                break
            try:
                again = _sbx_run(["go", "test", "-json", "-count=1", "-skip", pat, "./..."], cwd=str(go_dir),
                                       capture_output=True, text=True, timeout=300, env=env)
            except (subprocess.TimeoutExpired, FileNotFoundError):
                break
            before = len(parsed["panicked"])
            go_stdout += "\n" + (again.stdout or "")
            parsed = parse_go_test_json(go_stdout)
            if len(parsed["panicked"]) == before:
                break
        try:
            from focused_repair_go import write_outcomes
            write_outcomes(out_path, parsed["status"])
        except Exception as exc:  # sonuç dökümü yalnızca odaklı onarım içindir
            logger.debug("go test_outcomes yazılamadı: %s", exc)
        results.update(passed=parsed["passed"], failed=parsed["failed"], errors=parsed["errors"])
        results["output"] = f"go test: {parsed['passed']} passed, {parsed['failed']} failed, {parsed['errors']} errors"
        if tres.returncode == 0 and not parsed["failed"] and not parsed["errors"]:
            return results
        report = parsed["report"] or ((tres.stderr or "") + (tres.stdout or ""))[-1500:]
        report = report.replace(str(out_path.resolve()) + "/", "")
        results["syntax_ok"] = parsed["errors"] == 0
        results["error_type"] = "assertion" if parsed["failed"] and not parsed["errors"] else "runtime"
        results["file"] = sub + parsed["file"] if parsed["file"] else ""
        results["error"] = (f"Go Test Hatasi:\n[Komut]: go test ./...\n[Terminal]:\n{report}\n"
                            f"=== {parsed['failed']} failed, {parsed['passed']} passed, {parsed['errors']} errors ===")
        return results


def run_code_verification_tests(output_dir: str) -> dict:
    """
    Cok dilli fiziksel dogrulama dispatcher'i.

    Proje kokundeki marker dosyalarina gore (package.json -> Node/TS,
    Cargo.toml -> Rust, go.mod -> Go, .py dosyalari -> Python) dogru test
    motorunu secip calistirir.

    ONEMLI: Hicbir bilinen dil isareti bulunamazsa, ONCEKI DAVRANISIN
    aksine (sessizce 'basarili' donmek), SONUC ACIKCA 'verified': False
    ile isaretlenir — cagiran kod bunu "kod calisti" olarak yorumlamamali,
    sadece "bu dil icin fiziksel dogrulama motoru henuz yok" anlamina gelir.
    """
    out_path = Path(output_dir)
    try:
        from package_lookup import set_project
        set_project(out_path)   # paket ipuçları yerel modülleri PyPI/npm paketi sanmasın
    except Exception:
        pass

    # 0. Güvenlik: model yazımı kod/script'te kök/ev dizini silme, sudo, `curl | sh` varsa test KOŞULMAZ
    try:
        from command_guard import scan_project, scan_package_scripts, refusal
        _hits = scan_project(out_path)
        if (out_path / "package.json").exists():
            try:
                _hits += scan_package_scripts(json.loads((out_path / "package.json").read_text(encoding="utf-8")).get("scripts") or {})
            except (OSError, ValueError, AttributeError):
                pass
        if _hits:
            logger.warning("[test_runner] Güvenlik reddi: %s", _hits)
            return {"syntax_ok": True, "executed": False, "verified": True, "error": refusal(_hits),
                    "error_type": "security", "output": "", "file": _hits[0][0].split(":")[0],
                    "passed": 0, "failed": 0, "errors": 1}
    except Exception as exc:
        logger.debug("command_guard atlandı: %s", exc)

    # 1. Gerçek proje kaynak .py dosyalarını ara (.myfcli, .venv, node_modules, .git, temp klasörleri hariç)
    genuine_py_files = [
        f for f in out_path.rglob("*.py")
        if not any(part.startswith(".") or part in ("node_modules", "venv", ".venv", "dist", "build", "temp_codes") for part in f.parts)
    ]

    # 2. Node.js / TypeScript / React / React Native / Expo / Next.js Projesi:
    # package.json varsa ve proje TS/JS ise öncelikli olarak Node/TS motorunu çalıştır
    has_package_json = (out_path / "package.json").exists()
    has_tsconfig = (out_path / "tsconfig.json").exists()
    has_ts_js_src = (
        any(out_path.glob("src/**/*.tsx"))
        or any(out_path.glob("src/**/*.ts"))
        or any(out_path.glob("src/**/*.jsx"))
        or any(out_path.glob("src/**/*.js"))
        or (out_path / "App.tsx").exists()
        or (out_path / "app.json").exists()
    )

    if has_package_json:
        # Eğer tsconfig, ts/js kaynak dosyaları varsa VEYA hiç gerçek Python dosyası yoksa:
        if has_tsconfig or has_ts_js_src or not genuine_py_files:
            return CodeVerifier.run_node_ts_tests(output_dir)

    # 3. Rust Projesi
    if (out_path / "Cargo.toml").exists():
        return CodeVerifier.run_rust_tests(output_dir)

    # 4. Go Projesi (go.mod yoksa da .go dosyaları varsa; go.mod koşucuda oluşturulur)
    if (out_path / "go.mod").exists() or (not genuine_py_files and _source_files(out_path, (".go",))):
        return CodeVerifier.run_go_tests(output_dir)

    # 5. Python Projesi (gerçek .py kaynak dosyaları varsa)
    if genuine_py_files:
        results = CodeVerifier.run_tests(output_dir)
        results.setdefault("verified", True)
        results.setdefault("language", "python")
        return results

    # 6. Fallback: package.json varsa ya da package.json'suz JS/TS kaynakları (node --test ile koşulur)
    if has_package_json or _source_files(out_path, _JS_SUFFIXES):
        return CodeVerifier.run_node_ts_tests(output_dir)

    return {
        "syntax_ok": True,
        "executed": False,
        "verified": False,
        "error": None,
        "error_type": None,
        "output": "",
        "file": "",
        "language": "unknown",
        "warning": (
            "Desteklenen bir dil isareti (package.json, Cargo.toml, go.mod, "
            ".py dosyasi) bulunamadi. FIZIKSEL DOGRULAMA YAPILMADI — bu, "
            "kodun calistigi anlamina GELMEZ, sadece bu proje turu icin henuz "
            "bir test/derleme motoru olmadigi anlamina gelir."
        ),
    }
