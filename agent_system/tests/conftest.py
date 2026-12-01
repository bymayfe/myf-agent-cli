"""Test oturumu boyunca proje kök dizinini geçici klasöre yönlendir.

session_manager import anında bir oturum klasörü oluşturduğu için, bu ayar
herhangi bir sistem modülü import edilmeden ÖNCE (conftest yüklenirken) yapılmalı;
aksi halde testler gerçek agent_system/projects/ altına *_yeni_proje klasörleri bırakır.
"""
import atexit
import os
import shutil
import tempfile

_TMP_PROJECTS = tempfile.mkdtemp(prefix="myf_test_projects_")
os.environ["MYF_NO_WEB_LOOKUP"] = "1"
if not os.environ.get("MYF_TEST_SANDBOX"):   # MYF_TEST_SANDBOX=1: gerçek koşu testleri kum havuzunda
    os.environ["MYF_NO_SANDBOX"] = "1"   # komut biçimini doğrulayan testler için; test_sandbox.py kum havuzunu açar   # testler ağa çıkmasın (package_lookup testleri sahte fetch verir)
os.environ["MYF_PROJECTS_DIR"] = _TMP_PROJECTS
atexit.register(shutil.rmtree, _TMP_PROJECTS, ignore_errors=True)


# ── Gerçek yapılandırma dosyalarını izole et ─────────────────────────────────
# Testler ayar kaydetme yollarını çalıştırıyor (ör. PATCH /api/settings "abc:1b"). Önceki
# "oturum sonunda geri yükle" koruması paralel test oturumlarında yarışa girip bozuk hali
# geri yükledi. Artık testler gerçek dosyaların GEÇİCİ KOPYALARIYLA çalışır; bu ayar sistem
# modülleri import edilmeden önce (conftest yüklenirken) yapılmalı.
from pathlib import Path as _Path

_ROOT = _Path(__file__).resolve().parent.parent
_TMP_CFG = _Path(tempfile.mkdtemp(prefix="myf_test_cfg_"))
atexit.register(shutil.rmtree, str(_TMP_CFG), ignore_errors=True)
for _env, _src in (("MYF_SETTINGS_FILE", _ROOT / "settings.json"),
                   ("MYF_PROVIDERS_FILE", _ROOT / "llm" / "providers_config.json"),
                   ("MYF_AGENTS_FILE", _ROOT / "agents" / "agents_config.json")):
    _dst = _TMP_CFG / _src.name
    if _src.exists():
        shutil.copy2(_src, _dst)
    os.environ[_env] = str(_dst)

# Bekçi: gerçek dosyalar test sırasında değişirse yalnızca UYAR (geri yükleme yok: testler
# çalışırken kullanıcının CLI'dan yaptığı gerçek bir ayar değişikliğini ezmemek için).
_GUARDED = [_ROOT / "settings.json", _ROOT / "llm" / "providers_config.json",
            _ROOT / "agents" / "agents_config.json", _ROOT.parent / "web_ui" / "data" / "providers_config.json"]
_SNAPSHOT = {p: (p.read_bytes() if p.exists() else None) for p in _GUARDED}


def pytest_sessionfinish(session, exitstatus):
    for p, data in _SNAPSHOT.items():
        if (p.read_bytes() if p.exists() else None) != data:
            print(f"\n[conftest] UYARI: gerçek {p.relative_to(_ROOT.parent)} test oturumu sırasında değişti "
                  "(bir test izolasyonu atlıyor olabilir ya da CLI'dan ayar değiştirildi).")
