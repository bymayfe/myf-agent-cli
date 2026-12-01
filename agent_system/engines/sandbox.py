"""sandbox.py — model yazımı kodu (testler, kurulumlar) bubblewrap kum havuzunda çalıştırmak.

Kum havuzunda dosya sistemi salt-okunurdur; yalnızca şunlar yazılabilir:
  - proje klasörü (venv'i ve node_modules'u dahil),
  - koşuya özel bir geçici klasör (TMPDIR; pytest tmp_path, Go t.TempDir, Node os.tmpdir onu kullanır),
  - Go/npm/pip önbellekleri (indirme ve derleme önbelleği; yoksa atlanır).
Ev dizini, sistem dosyaları ve diğer projeler yazılamaz: `rm -rf ~` "Read-only file system" ile düşer.
Ağ paylaşılır (go mod / pip / npm indirmeleri ve localhost testleri için).
Ayar `sandbox_tests`: "auto" (varsayılan: Linux'ta bwrap varsa ve çalışıyorsa) | "off".
"""
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)
_probe: Optional[bool] = None
_tmp: Optional[str] = None


def _private_tmp() -> str:
    """Kum havuzunda yazılabilir tek geçici klasör (süreç başına bir kez; çıkışta silinir)."""
    global _tmp
    if not _tmp or not os.path.isdir(_tmp):
        import atexit
        import tempfile
        _tmp = tempfile.mkdtemp(prefix="myf_sbx_")
        atexit.register(shutil.rmtree, _tmp, True)
    return _tmp


def _cache_dirs() -> list:
    home = Path.home()
    dirs = [Path(os.environ.get("GOCACHE") or home / ".cache" / "go-build"),
            Path(os.environ.get("GOMODCACHE") or Path(os.environ.get("GOPATH") or home / "go") / "pkg" / "mod"),
            home / ".npm", home / ".cache" / "pip", home / ".cache" / "node-gyp"]
    return [d for d in dirs if d.is_dir()]


def available() -> bool:
    """bwrap kurulu ve bu çekirdekte çalışıyor mu (kullanıcı ad alanları açık mı); sonuç önbelleklenir."""
    global _probe
    if _probe is None:
        _probe = False
        exe = shutil.which("bwrap")
        if sys.platform.startswith("linux") and exe:
            try:
                r = subprocess.run([exe, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "true"],
                                   capture_output=True, timeout=10)
                _probe = r.returncode == 0
                if not _probe:
                    logger.warning("bwrap çalışmadı, testler kum havuzu olmadan koşacak: %s",
                                   (r.stderr or b"").decode(errors="ignore")[:200])
            except Exception as exc:
                logger.warning("bwrap denemesi başarısız: %s", exc)
    return _probe


def enabled() -> bool:
    if os.environ.get("MYF_NO_SANDBOX"):
        return False
    try:
        from settings import settings
        mode = str(settings._data.get("sandbox_tests", "auto")).lower()
    except Exception:
        mode = "auto"
    return mode != "off" and available()


def _project_root(cwd: Path) -> Path:
    try:
        import package_lookup
        root = package_lookup._project_dir
        if root and cwd.resolve().is_relative_to(Path(root).resolve()):
            return Path(root).resolve()
    except Exception:
        pass
    return cwd.resolve()


def wrap(cmd, cwd) -> list:
    """Komutu kum havuzu önekiyle döner; kum havuzu kapalıysa ya da komut liste değilse aynen döner."""
    if not cwd or not isinstance(cmd, (list, tuple)) or not cmd or not enabled():
        return cmd
    cwd = Path(cwd).resolve()
    root = str(_project_root(cwd))
    tmp = _private_tmp()
    args = [shutil.which("bwrap"), "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
            "--bind", root, root, "--bind", tmp, tmp, "--setenv", "TMPDIR", tmp]
    for d in _cache_dirs():
        args += ["--bind", str(d), str(d)]
    args += ["--die-with-parent", "--new-session", "--chdir", str(cwd), "--"]
    return args + list(cmd)


def run(cmd, *args, **kwargs):
    """subprocess.run yerine: proje kodunu çalıştıran komutları kum havuzuna sokar."""
    cwd = kwargs.get("cwd")
    return subprocess.run(wrap(cmd, cwd), *args, **kwargs)
