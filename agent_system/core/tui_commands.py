"""TUI slash komutlari: ayristirma, tamamlama listesi, izin tus esleme."""
from __future__ import annotations

from typing import Optional

LEGACY_HINT = "Bu komut yeni arayüzde henüz yok: ./launch.sh --legacy"

# ad -> (kullanim, aciklama)
COMMANDS: dict = {
    "cd": ("/cd <yol>", "proje klasörünü değiştir"),
    "model": ("/model [ad]", "modelleri listele / model seç"),
    "provider": ("/provider [ad]", "sağlayıcıyı göster / değiştir"),
    "run": ("/run [brief]", "pipeline başlat (onaylı planla)"),
    "cancel": ("/cancel", "çalışan işi iptal et"),
    "continue": ("/continue", "kesilen işi devam ettir"),
    "resume": ("/resume", "eski oturumlardan birini aç"),
    "new": ("/new", "yeni oturum başlat"),
    "files": ("/files", "proje dosyalarını listele"),
    "web": ("/web", "web arayüzünü aç (localhost:3111)"),
    "help": ("/help", "komut listesi"),
    "quit": ("/quit", "çık"),
}
ALIASES = {"exit": "quit", "q": "quit", "yardim": "help", "yardım": "help", "?": "help"}


def parse_command(text: str) -> Optional[tuple]:
    """'/cd foo' -> ('cd', 'foo'). Slash ile baslamiyorsa None.
    Bilinmeyen komut -> ('?', ad)."""
    t = (text or "").strip()
    if not t.startswith("/") or t.startswith("//"):
        return None
    head, _, rest = t[1:].partition(" ")
    name = head.lower()
    if not name:
        return None
    name = ALIASES.get(name, name)
    if name not in COMMANDS:
        return ("?", head)
    return (name, rest.strip())


def suggest(text: str, models: Optional[list] = None, limit: int = 7) -> list:
    """Giris metnine gore (komut, aciklama) onerileri."""
    if not text.startswith("/"):
        return []
    if " " in text:
        head, _, arg = text[1:].partition(" ")
        if head.lower() == "model" and models:
            a = arg.strip().lower()
            return [(m, "model") for m in models if a in m.lower()][:limit]
        return []
    pre = text[1:].lower()
    out = [(u, d) for n, (u, d) in COMMANDS.items() if n.startswith(pre)]
    return out[:limit]


def complete(text: str, suggestions: list, index: int = 0) -> str:
    """Tab ile secili oneriyi girise yaz."""
    if not suggestions:
        return text
    cmd = suggestions[index % len(suggestions)][0]
    if text.startswith("/model "):
        return "/model " + cmd
    return cmd.split(" ")[0] + (" " if " " in cmd else "")


PERM_LABELS = {
    "1": "Bir kez izin ver", "2": "Bu dosyaya hep izin ver", "3": "Bu klasöre hep izin ver",
    "4": "Projede bu işleme hep izin ver", "5": "Proje içinde tam yetki",
    "6": "Her yerde tam yetki (tehlikeli)", "7": "Reddet",
}


def permission_choice_for_key(key: str, internal: bool = True) -> Optional[str]:
    """Tus -> '1'..'7'. Enter/bos = varsayilan (proje ici 1, dis 7). Gecersiz -> None."""
    if key in ("enter", "\r", "\n", ""):
        return "1" if internal else "7"
    if key in PERM_LABELS:
        return key
    return None


YES_KEYS = {"e", "y", "E", "Y"}
NO_KEYS = {"h", "n", "H", "N"}


def yesno_for_key(key: str, default: bool = False) -> Optional[bool]:
    if key in YES_KEYS:
        return True
    if key in NO_KEYS:
        return False
    if key in ("enter", ""):
        return default
    return None


def models_from(obj) -> list:
    """GET /api/models govdesini ad listesine cevir (liste / {models:[..]} / dict listeleri)."""
    if isinstance(obj, dict):
        obj = obj.get("models", obj.get("data", []))
    out = []
    for m in obj or []:
        if isinstance(m, str):
            out.append(m)
        elif isinstance(m, dict):
            n = m.get("name") or m.get("id") or m.get("model")
            if n:
                out.append(str(n))
    return out


def flatten_files(obj, prefix: str = "") -> list:
    """Dosya agaci cevabini yol listesine cevir (liste, {files:[..]} veya ic ice dict)."""
    if isinstance(obj, dict):
        for k in ("files", "tree", "children"):
            if k in obj and isinstance(obj[k], (list, dict)) and "path" not in obj:
                return flatten_files(obj[k], prefix)
        if "path" in obj and "children" not in obj:
            return [str(obj["path"])]
        out = []
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                out += flatten_files(v, f"{prefix}{k}/")
            else:
                out.append(f"{prefix}{k}")
        return out
    out = []
    for it in obj or []:
        if isinstance(it, str):
            out.append(prefix + it)
        elif isinstance(it, dict):
            if it.get("children"):
                out += flatten_files(it["children"], f"{prefix}{it.get('name', '')}/")
            else:
                out.append(str(it.get("path") or prefix + str(it.get("name", ""))))
    return out
