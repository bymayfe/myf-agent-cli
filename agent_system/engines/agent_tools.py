"""agent_tools.py — ajanın kendi isteğiyle bilgi alması (metin etiketleri, native tool calling değil).

Ayar `agent_tools` (settings.json):
  "off"     : kapalı (varsayılan)
  "tags"    : [SEARCH: sorgu] (web), [DOCS: paket] (PyPI/npm/Go kaydı + README özeti),
              [GRAPH: sembol] (projenin kendi kodu); en çok 2 tur
  "focused" : yalnızca [DOCS] ve [GRAPH] (açık web yok); en çok 1 tur

Native tool calling yerine etiket: llama.cpp'nin Qwen araç çağrısı ayrıştırıcısında bilinen hatalar var
(çağrılar reasoning_content'e düşüyor ya da XML gövdesi kayboluyor); düz metin her modelde çalışır.
Ajan cevabı etiket içeriyor ve kod içermiyorsa harness isteği yanıtlar ve aynı ajanı sonuçla yeniden çağırır.
Cevapta kod varsa etiket satırları atılır, kod olduğu gibi döner.
"""
import json
import logging
import re
import urllib.parse
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

MODES = {
    "tags": {"kinds": ("SEARCH", "DOCS", "GRAPH"), "rounds": 2},
    "focused": {"kinds": ("DOCS", "GRAPH"), "rounds": 1},
}
_RESULT_CHARS = 1500
_TAG_RE = re.compile(r"^\s*\[(SEARCH|DOCS|GRAPH):\s*([^\]\n]{1,200})\]\s*$", re.M)
_CODE_RE = re.compile(r"```|<<<<<<< SEARCH|^=======$|>>>>>>> REPLACE", re.M)

_HELP = {
    "SEARCH": "[SEARCH: query] - web search (current docs, error messages, release notes)",
    "DOCS": "[DOCS: package] - official registry entry and README excerpt of a PyPI/npm/Go package",
    "GRAPH": "[GRAPH: symbol] - definition of a function/class/type in THIS project",
}


def mode() -> str:
    try:
        from settings import settings
        m = str(settings._data.get("agent_tools", "off")).lower()
    except Exception:
        m = "off"
    return m if m in MODES else "off"


def instructions(m: str) -> str:
    """Sistem prompt'una eklenen kısa açıklama."""
    cfg = MODES[m]
    lines = "\n".join(f"- {_HELP[k]}" for k in cfg["kinds"])
    return ("\n\n## LOOKUP (optional)\nIf you are NOT sure about a package API or an existing project symbol, "
            "reply with ONLY lookup lines (one per line, at most 2) and nothing else:\n"
            f"{lines}\nYou will get the results and then write your answer. If you are sure, answer directly; "
            "never mix lookup lines with code.")


def requests_in(text: str, m: str) -> list:
    """Cevap yalnızca istek içeriyorsa (kod yoksa) (tür, argüman) listesi; değilse []."""
    if not text or _CODE_RE.search(text):
        return []
    kinds = MODES[m]["kinds"]
    return [(k, a.strip()) for k, a in _TAG_RE.findall(text) if k in kinds][:2]


def strip_tags(text: str) -> str:
    return _TAG_RE.sub("", text or "")


def _project_dir() -> Optional[Path]:
    try:
        import package_lookup
        if package_lookup._project_dir:
            return package_lookup._project_dir
    except Exception:
        pass
    try:
        from config import get_output_dir
        return Path(get_output_dir())
    except Exception:
        return None


def _fetch_json(url: str) -> Optional[dict]:
    try:
        from package_lookup import _http_json
        return _http_json(url)
    except Exception:
        return None


def _docs(pkg: str, fetch=None) -> str:
    fetch = fetch or _fetch_json
    pkg = pkg.strip().strip("`'\"")
    if "." in pkg.split("/")[0] and "/" in pkg:   # Go modül yolu
        esc = re.sub(r"[A-Z]", lambda m: "!" + m.group(0).lower(), pkg)
        data = fetch(f"https://proxy.golang.org/{esc}/@latest")
        if data and not data.get("_missing"):
            return f"Go module {pkg}: latest {data.get('Version', '?')}. require it in go.mod."
        return f"No Go module found at {pkg}."
    out = []
    py = fetch(f"https://pypi.org/pypi/{urllib.parse.quote(pkg)}/json")
    if py and not py.get("_missing"):
        info = py.get("info") or {}
        out.append(f"PyPI {info.get('name', pkg)} {info.get('version', '?')}: {(info.get('summary') or '').strip()}\n"
                   f"{(info.get('description') or '')[:_RESULT_CHARS]}")
    npm = fetch(f"https://registry.npmjs.org/{urllib.parse.quote(pkg, safe='@')}")
    if npm and not npm.get("_missing"):
        latest = (npm.get("dist-tags") or {}).get("latest", "?")
        out.append(f"npm {pkg} {latest}: {(npm.get('description') or '').strip()}\n"
                   f"{(npm.get('readme') or '')[:_RESULT_CHARS]}")
    return "\n\n".join(out)[:2 * _RESULT_CHARS] or f"No PyPI or npm package named {pkg}."


_DEF_PATTERNS = (r"^\s*(?:async\s+)?def\s+{n}\b", r"^\s*class\s+{n}\b", r"^func\s+(?:\([^)]*\)\s*)?{n}\b",
                 r"^type\s+{n}\b", r"^\s*(?:export\s+)?(?:async\s+)?function\s+{n}\b",
                 r"^\s*(?:export\s+)?(?:const|let|var)\s+{n}\s*=", r"^\s*(?:export\s+)?class\s+{n}\b")


def _graph(symbol: str) -> str:
    root = _project_dir()
    name = symbol.strip().split(".")[-1].split("(")[0]
    if not root or not root.is_dir() or not re.fullmatch(r"[A-Za-z_$][\w$]*", name or ""):
        return f"No project symbol {symbol}."
    pats = [re.compile(p.format(n=re.escape(name)), re.M) for p in _DEF_PATTERNS]
    hits = []
    for f in sorted(root.rglob("*")):
        if f.suffix not in (".py", ".go", ".js", ".mjs", ".cjs", ".ts") or not f.is_file():
            continue
        if any(p.startswith(".") or p in ("node_modules", "venv", "__pycache__") for p in f.relative_to(root).parts):
            continue
        try:
            lines = f.read_text(encoding="utf-8", errors="ignore").split("\n")
        except OSError:
            continue
        for i, ln in enumerate(lines):
            if any(p.match(ln) for p in pats):
                hits.append(f"{f.relative_to(root).as_posix()}:{i + 1}\n" + "\n".join(lines[i:i + 25]))
                break
        if len(hits) >= 2:
            break
    return "\n\n".join(hits)[:_RESULT_CHARS] if hits else f"{name} is not defined anywhere in the project."


def _search(query: str) -> str:
    try:
        from reach_engine import reach_engine
        from untrusted import wrap
        return wrap("web search", reach_engine.search_web(query, max_results=3) or "", _RESULT_CHARS, web=True) \
            or "no result from allowed sources"
    except Exception as exc:
        return f"search failed: {exc}"


def run(kind: str, arg: str) -> str:
    try:
        if kind == "DOCS":
            from untrusted import wrap
            return wrap("package registry", _docs(arg), 2 * _RESULT_CHARS) or "no result"
        if kind == "GRAPH":
            return _graph(arg)
        if kind == "SEARCH":
            return _search(arg)
    except Exception as exc:
        logger.debug("agent_tools %s %s: %s", kind, arg, exc)
    return "no result"


def results_block(reqs: list, final: bool = True) -> str:
    parts = [f"### [{k}: {a}]\n{run(k, a)}" for k, a in reqs]
    tail = ("Now write your full answer. Do not request more lookups." if final
            else "Now write your full answer (one more lookup round is allowed only if really needed).")
    return "\n\n## LOOKUP RESULTS\n" + "\n\n".join(parts) + "\n\n" + tail
