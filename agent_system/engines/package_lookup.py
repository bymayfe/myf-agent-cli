"""package_lookup.py — hata gerektirdiğinde resmi paket kayıtlarından (PyPI, npm, Go proxy) kısa bilgi.

Serbest web araması yapmaz. Yalnızca hata metni üçüncü taraf bir paketi işaret ettiğinde devreye girer:
  - Python: `ModuleNotFoundError: No module named 'x'`, `ImportError: cannot import name 'A' from 'pkg'`
  - Node:   `Cannot find module 'x'` (göreli yol ve yerleşik modüller hariç)
  - Go:     `no required module provides package x`, `cannot find package "x"`
Standart kütüphane ve projede bulunan yerel modüller atlanır. Sonuç birkaç satırlık bir ipucudur;
ağ hatasında sessizce boş döner. Ayar: settings.json `web_lookup_on_errors` (varsayılan açık).
"""
import json
import os
import logging
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

_TIMEOUT = 4.0
_MAX_LOOKUPS = 2
_cache: dict = {}
_project_dir: Optional[Path] = None

# import adı -> PyPI paket adı (adları farklı olan yaygın paketler)
_PY_IMPORT_TO_DIST = {
    "yaml": "PyYAML", "cv2": "opencv-python", "PIL": "Pillow", "sklearn": "scikit-learn",
    "bs4": "beautifulsoup4", "dotenv": "python-dotenv", "jwt": "PyJWT", "dateutil": "python-dateutil",
    "magic": "python-magic", "docx": "python-docx", "serial": "pyserial", "Crypto": "pycryptodome",
    "OpenSSL": "pyOpenSSL", "google.protobuf": "protobuf", "attr": "attrs", "multipart": "python-multipart",
}

_NODE_BUILTINS = {
    "assert", "async_hooks", "buffer", "child_process", "cluster", "console", "constants", "crypto", "dgram",
    "diagnostics_channel", "dns", "domain", "events", "fs", "http", "http2", "https", "inspector", "module",
    "net", "os", "path", "perf_hooks", "process", "punycode", "querystring", "readline", "repl", "stream",
    "string_decoder", "sys", "timers", "tls", "trace_events", "tty", "url", "util", "v8", "vm", "wasi",
    "worker_threads", "zlib", "test",
}

_PY_NOMOD_RE = re.compile(r"ModuleNotFoundError: No module named '([\w.]+)'")
_PY_NONAME_RE = re.compile(r"ImportError: cannot import name '(\w+)' from '([\w.]+)' \(([^)]*)\)")
_NODE_RE = re.compile(r"Cannot find (?:module|package) '([^']+)'")
_GO_RE = re.compile(r'no required module provides package ([\w./-]+)|cannot find package "([\w./-]+)"')


def set_project(project_dir) -> None:
    """Yerel modül denetimi için etkin proje klasörü (test_runner her koşuda ayarlar)."""
    global _project_dir
    _project_dir = Path(project_dir) if project_dir else None


def _enabled() -> bool:
    if os.environ.get("MYF_NO_WEB_LOOKUP"):
        return False
    try:
        from settings import settings
        return bool(settings._data.get("web_lookup_on_errors", True))
    except Exception:
        return True


def _allowed(url: str) -> bool:
    try:
        from permission_manager import permission_manager
        return bool(permission_manager.check_permission("network", url, agent_name="reach_engine"))
    except Exception:
        return True


def _http_json(url: str) -> Optional[dict]:
    """JSON döner; 404'te {"_missing": True}; ağ hatasında None."""
    if not _allowed(url):
        return None
    req = urllib.request.Request(url, headers={"User-Agent": "MYF-Agent/1.0", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as r:
            return json.loads(r.read().decode("utf-8", errors="ignore"))
    except urllib.error.HTTPError as exc:
        return {"_missing": True} if exc.code in (404, 410) else None
    except Exception as exc:
        logger.debug("paket sorgusu başarısız (%s): %s", url, exc)
        return None


def _is_local(name: str) -> bool:
    """Ad projede bir dosya/klasör olarak var mı (x.py, x/, x.js, x.ts...)."""
    root = _project_dir
    if not root or not root.is_dir():
        return False
    first = name.split(".")[0].split("/")[0]
    for p in root.rglob(first + "*"):
        if any(part.startswith(".") or part in ("node_modules", "venv", "__pycache__") for part in p.parts):
            continue
        if p.is_dir() and p.name == first:
            return True
        if p.is_file() and p.stem == first:
            return True
    return False


def _pypi(dist: str, fetch) -> Optional[dict]:
    data = fetch(f"https://pypi.org/pypi/{urllib.parse.quote(dist)}/json")
    if data is None or data.get("_missing"):
        return data
    info = data.get("info") or {}
    from untrusted import sanitize   # özet kayıttan gelen serbest metin: injection kalıpları atılır
    return {"name": info.get("name") or dist, "version": info.get("version", "?"),
            "summary": sanitize((info.get("summary") or "").replace("\n", " "), 140).split("\n[")[0],
            "requires_python": info.get("requires_python")}


def _python_hints(text: str, fetch) -> list:
    out = []
    for mod in dict.fromkeys(_PY_NOMOD_RE.findall(text)):
        top = mod.split(".")[0]
        if top in getattr(sys, "stdlib_module_names", ()) or _is_local(mod):
            continue
        dist = _PY_IMPORT_TO_DIST.get(mod) or _PY_IMPORT_TO_DIST.get(top) or top
        res = _pypi(dist, fetch)
        if res is None:
            continue
        if res.get("_missing"):
            out.append(f"HINT (PyPI lookup): no PyPI package is named `{dist}`, and `{top}` is not a file in the "
                       f"project. Either write the module `{top}` yourself, or replace it with the standard library.")
        else:
            rp = f", requires Python {res['requires_python']}" if res.get("requires_python") else ""
            out.append(f"HINT (PyPI lookup): `import {top}` comes from the PyPI package `{res['name']}` "
                       f"(latest {res['version']}{rp}: {res['summary']}). Add `{res['name']}` to requirements.txt "
                       f"(the pip name, not the import name). If `{top}` was meant to be a project module, create "
                       f"it instead.")
    for name, mod, where in _PY_NONAME_RE.findall(text):
        top = mod.split(".")[0]
        if "site-packages" not in where or top in getattr(sys, "stdlib_module_names", ()):
            continue
        dist = _PY_IMPORT_TO_DIST.get(mod) or _PY_IMPORT_TO_DIST.get(top) or top
        res = _pypi(dist, fetch)
        if not res or res.get("_missing"):
            continue
        out.append(f"HINT (PyPI lookup): the installed `{res['name']}` does not export `{name}` from `{mod}`. "
                   f"Latest release is {res['version']}; the name was likely renamed or moved between major "
                   f"versions. Use the API of the installed version, or pin `{res['name']}=={res['version']}` in "
                   f"requirements.txt and use that version's API.")
    return out


def _node_hints(text: str, fetch) -> list:
    out = []
    for spec in dict.fromkeys(_NODE_RE.findall(text)):
        if spec.startswith((".", "/", "node:")) or ":" in spec:
            continue
        parts = spec.split("/")
        pkg = "/".join(parts[:2]) if spec.startswith("@") else parts[0]
        if pkg in _NODE_BUILTINS or _is_local(pkg):
            continue
        data = fetch(f"https://registry.npmjs.org/{urllib.parse.quote(pkg, safe='@')}/latest")
        if data is None:
            continue
        if data.get("_missing"):
            out.append(f"HINT (npm lookup): there is no npm package `{pkg}`. Fix the import path (a project file "
                       f"needs a relative path like './{pkg}') or use a Node built-in module.")
        else:
            out.append(f"HINT (npm lookup): `{pkg}` is an npm package (latest {data.get('version', '?')}). Add "
                       f"\"{pkg}\": \"^{data.get('version', '*')}\" to \"dependencies\" in package.json; a project file "
                       f"would instead need a relative path like './{pkg}'.")
    return out


def _go_hints(text: str, fetch) -> list:
    out = []
    for a, b in _GO_RE.findall(text):
        path = a or b
        if "." not in path.split("/")[0] or _is_local(path.split("/")[-1]):
            continue   # standart kütüphane ya da modül içi paket
        parts = path.split("/")
        for n in range(len(parts), 1, -1):   # paket yolundan modül yoluna doğru dene
            mod = "/".join(parts[:n])
            esc = re.sub(r"[A-Z]", lambda m: "!" + m.group(0).lower(), mod)
            data = fetch(f"https://proxy.golang.org/{esc}/@latest")
            if data is None:
                break
            if not data.get("_missing"):
                out.append(f"HINT (Go proxy lookup): package `{path}` belongs to module `{mod}` (latest "
                           f"{data.get('Version', '?')}). Add `require {mod} {data.get('Version', '')}` to go.mod "
                           f"(or run `go get {mod}@{data.get('Version', 'latest')}`), or use the standard library.")
                break
    return out


def package_hints(error_text: str, fetch: Optional[Callable[[str], Optional[dict]]] = None) -> list:
    """Hata metni üçüncü taraf paketi işaret ediyorsa kayıt bilgisinden ipuçları döner (en çok _MAX_LOOKUPS)."""
    if not error_text or not _enabled():
        return []
    fetch = fetch or _http_json
    key = (hash(error_text), str(_project_dir))
    if key in _cache:
        return _cache[key]
    hints = []
    for fn in (_python_hints, _node_hints, _go_hints):
        try:
            hints += fn(error_text, fetch)
        except Exception as exc:
            logger.debug("package_hints %s: %s", fn.__name__, exc)
        if len(hints) >= _MAX_LOOKUPS:
            break
    _cache[key] = hints[:_MAX_LOOKUPS]
    return _cache[key]
