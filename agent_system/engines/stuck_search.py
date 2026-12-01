"""stuck_search.py — aynı hata düzeltilemeyince harness'in hatayı internette aratması.

Ne zaman: aynı hata imzası en az 2 düzeltme denemesinden sağ çıktıysa (çağıran karar verir) ve hata
"bilgi eksikliği" türündeyse: import/paket/sürüm/API değişikliği hataları (bkz. _KNOWLEDGE_RE). Mantık hatalarında
(assert, "got X want Y", beklenen/gerçek farkı) aranmaz: cevabı webde değil, koddadır.
Sorgu, hata satırından yollar ve proje adları atılarak kurulur; her sorgu bir kez aranır.
Ayar: settings.json `web_search_when_stuck` (varsayılan açık).
"""
import logging
import os
import re
from typing import Callable, Optional

logger = logging.getLogger(__name__)

_RESULT_CHARS = 1500
_searched: dict = {}

# Aranmaya değer hata satırları (dil başına)
_ERR_LINE_RE = re.compile(
    r"^\s*(?:E\s+)?((?:[\w.]*(?:Error|Exception|Warning))(?:\s*\[\w+\])?:\s*.+)$"           # Python / Node
    r"|^\s*((?:\S+\.go:\d+:\d+:\s*)?(?:undefined|cannot use|no required module|cannot find package|"
    r"missing go\.sum|imported and not used|too many arguments|not enough arguments)[^\n]*)$"  # Go derleme
    r"|^\s*(npm ERR! [^\n]+|ERR_[A-Z_]+[^\n]*)$",                                               # npm/Node kod
    re.M,
)
# Mantık hatası işaretleri: aramak işe yaramaz
_LOGIC_RE = re.compile(r"AssertionError|assert\s|got\b.*\bwant\b|expected\b.*\b(?:actual|got|received)\b|"
                       r"!==|deepStrictEqual|toEqual|Expected values to be", re.I | re.S)
# Bilgi eksikliği türü: paket/modül/sürüm/API değişikliği. Proje içi hatalar (ReferenceError, TypeError,
# projenin kendi istisnaları, Go'da paket nitelemesiz `undefined: x`) aranmaz: cevabı webde değil, koddadır.
_KNOWLEDGE_RE = re.compile(
    r"ModuleNotFoundError|ImportError|AttributeError: module\b|DeprecationWarning|FutureWarning|"
    r"Cannot find (?:module|package)|ERR_(?:REQUIRE_ESM|MODULE_NOT_FOUND|PACKAGE_PATH_NOT_EXPORTED|"
    r"UNSUPPORTED_DIR_IMPORT|UNKNOWN_FILE_EXTENSION)|npm ERR!|"
    r"undefined: [A-Za-z_]\w*\.\w+|no required module|cannot find package|missing go\.sum")


def enabled() -> bool:
    if os.environ.get("MYF_NO_WEB_LOOKUP"):
        return False
    try:
        from settings import settings
        return bool(settings._data.get("web_search_when_stuck", True))
    except Exception:
        return True


def _lang(text: str) -> str:
    if re.search(r"\.go:\d+|go: |go\.mod|panic:", text):
        return "golang"
    if re.search(r"node:|npm ERR|\.m?js:\d+|\.ts:\d+|ERR_[A-Z_]+|Cannot find module|Require stack", text):
        return "node.js"
    return "python"


def build_query(error_text: str) -> Optional[str]:
    """Hata metninden kısa bir arama sorgusu; aranmaya değmezse None."""
    if not error_text:
        return None
    lines = [a or b or c for a, b, c in _ERR_LINE_RE.findall(error_text)]
    lines = [ln for ln in lines if not _LOGIC_RE.search(ln) and _KNOWLEDGE_RE.search(ln)]
    if not lines:
        return None
    line = lines[-1]
    line = re.sub(r"(?:/[\w.\-]+)+/([\w.\-]+)", r"\1", line)        # yolları dosya adına indir
    line = re.sub(r"(?:\./)?\b\w+\.(?:go|py|js|ts|mjs):\d+(?::\d+)?:?\s*", "", line)  # dosya:satır:sütun
    line = re.sub(r"0x[0-9a-fA-F]+", "", line)
    line = re.sub(r"\s+", " ", line).strip()[:140]
    if len(line) < 12:
        return None
    return f"{_lang(error_text)} {line}"


def search_block(error_text: str, search: Optional[Callable[[str], str]] = None) -> str:
    """Takılmış hata için web sonuçları bloğu; aranmaz/aranamazsa ''. Aynı sorgu bir kez aranır."""
    if not enabled():
        return ""
    q = build_query(error_text)
    if not q or q in _searched:
        return ""
    if search is None:
        try:
            from reach_engine import reach_engine
            search = lambda s: reach_engine.search_web(s, max_results=3)
        except Exception:
            return ""
    try:
        res = (search(q) or "").strip()
    except Exception as exc:
        logger.debug("stuck_search: %s", exc)
        res = ""
    _searched[q] = bool(res)
    if not res or res.startswith("❌"):
        return ""
    from untrusted import wrap
    body = wrap("web search", res, _RESULT_CHARS, web=True)   # izinli alan adları + injection temizliği
    if not body:
        return ""
    print(f"  🌐 [Takıldı] Aynı hata çözülemedi, internette aranıyor: {q}")
    return (f"\n## WEB SEARCH (this error survived 2 fix attempts; query: {q})\n{body}\n"
            "Use these results only if they explain the error (e.g. a renamed API, a version change, "
            "a missing dependency); otherwise ignore them.\n")
