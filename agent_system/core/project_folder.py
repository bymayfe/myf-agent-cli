"""
project_folder.py — Proje klasoru secimi icin saf (etkilesimsiz) guvenlik yardimcilari.

chat.py (/cd, pipeline baslangici) ve engine (POST /api/sessions/{id}/folder) ayni
kurallari kullanir; input() / terminal bagimliligi yoktur.
"""

from __future__ import annotations
from pathlib import Path
from typing import Optional

# core/ -> agent_system/ (chat.py'deki _HERE ile ayni dizin)
_SYS_DIR = Path(__file__).parent.parent.resolve()


def check_project_target(path: Path) -> Optional[str]:
    """Proje klasoru olarak tehlikeli hedefler icin red nedeni dondurur (guvenliyse None)."""
    try:
        p = Path(path).expanduser().resolve()
    except Exception as exc:
        return f"Gecersiz yol: {exc}"
    if p == Path(p.anchor):
        return "Kok dizin proje klasoru olamaz."
    if p == Path.home().resolve():
        return "Ev dizininin kendisi proje klasoru olamaz; bir alt klasor secin."
    sys_root = _SYS_DIR.parent
    if p == sys_root:
        return "CLI sistem dizini proje klasoru olamaz."
    try:
        from config import PROJECTS_BASE_DIR
        base = Path(PROJECTS_BASE_DIR).resolve()
    except Exception:
        base = None
    if base and (p == base or base in p.parents):
        return None  # oturum projeleri agent_system/projects altinda olabilir
    if p == _SYS_DIR or _SYS_DIR in p.parents:
        return "agent_system/ sistem klasoru proje klasoru olamaz."
    return None


def apply_folder_noninteractive(sess, path: Path, create: bool = False) -> tuple[bool, str]:
    """
    Oturumun proje klasorunu etkilesimsiz ayarlar (engine kullanir).
    create=False ve klasor yoksa reddeder. Returns (ok, mesaj_veya_yol).
    """
    try:
        p = Path(path).expanduser().resolve()
    except Exception as exc:
        return False, f"Gecersiz yol: {exc}"
    reason = check_project_target(p)
    if reason:
        return False, reason
    if p.exists() and not p.is_dir():
        return False, f"Bu yol bir klasor degil: {p}"
    if not p.exists() and not create:
        return False, f"Klasor yok: {p} (create=true ile olusturulabilir)"
    sess.set_custom_project_dir(p)
    sess.set_title(p.name)
    return True, str(p)
