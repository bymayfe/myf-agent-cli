"""
safe_input.py — Yapıştırmaya dayanıklı tek satırlık soru/onay girdisi.

Sorun: Çok satırlı bir metin yanlışlıkla bir onay/seçim sorusuna yapıştırılınca
her satır sıradaki input()'a cevap olarak akıyor; sağlayıcı/mod/izin seçimleri
kendi kendine yapılıyor ve pipeline istenmeden başlıyordu.

Çözüm (yalnızca etkileşimli TTY'de; testlerde/pipe'ta düz input() gibi davranır):
  1. Sorudan ÖNCE terminal girdi tamponundaki bekleyen satırları at.
  2. Cevap okunduktan hemen SONRA hâlâ bekleyen veri varsa bu bir yapıştırmadır:
     tamponu temizle, uyar ve soruyu yeniden sor.
  3. Bracketed-paste kaçış dizisi (ESC[200~) görülürse yine yapıştırma say.
"""
from __future__ import annotations

import builtins
import os
import sys

_PASTE_GAP_SEC = 0.03   # Enter'dan sonra bu kadar içinde gelen veri = yapıştırma
_MAX_RETRIES = 5


def _is_tty() -> bool:
    try:
        return sys.stdin.isatty()
    except Exception:
        return False


def _flush_pending() -> None:
    """Terminal girdi tamponunda bekleyen her şeyi at."""
    try:
        if os.name == "nt":
            import msvcrt
            while msvcrt.kbhit():
                msvcrt.getwch()
        else:
            import termios
            termios.tcflush(sys.stdin, termios.TCIFLUSH)
    except Exception:
        pass


def _has_pending(timeout: float = _PASTE_GAP_SEC) -> bool:
    try:
        if os.name == "nt":
            import msvcrt, time
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                if msvcrt.kbhit():
                    return True
                time.sleep(0.005)
            return False
        import select
        r, _, _ = select.select([sys.stdin], [], [], timeout)
        return bool(r)
    except Exception:
        return False


def ask(prompt: str = "") -> str:
    """input() yerine: yapıştırılan çok satırlı metni cevap olarak kabul etmez."""
    if not _is_tty():
        return builtins.input(prompt)

    for _ in range(_MAX_RETRIES):
        _flush_pending()
        line = builtins.input(prompt)
        pasted = "\x1b[200~" in line or "\x1b[201~" in line or _has_pending()
        if not pasted:
            return line
        _flush_pending()
        print("  ⚠️  Yapıştırma algılandı, cevap olarak kabul edilmedi. Lütfen cevabı elle yazın.")
    # Sürekli yapıştırma: güvenli taraf — boş cevap yerine iptal anlamına gelen değer
    print("  ⚠️  Geçerli cevap alınamadı, işlem iptal edildi.")
    raise KeyboardInterrupt
