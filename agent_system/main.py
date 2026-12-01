"""
main.py — Pipeline motoru (dinamik, agents_config.json'dan yükler).

Özellikler:
  - 5 Aşamalı Pipeline: Planlama → Kod Üretimi → Micro-Fix → Escalation → Dokümantasyon
  - Micro-Fix Döngüsü: qwen2.5-coder:7b ile hızlı syntax onarımı (maks 3 deneme)
  - Escalation: 3 denemede çözülemeyen hatalar qwen3.8:27b'ye iletilir
  - Stuck-Loop Tespiti: Aynı hata 3x → farklı yaklaşım ipucu enjekte edilir
  - Merkezi Log: log_store.py ile her adım (planner dahil) SQLite'a kaydedilir
  - Fiziksel Test: Üretilen kodlar derlenir ve örnek verilerle çalıştırılır
"""

from __future__ import annotations
import os
import re
import sys
import json
import time
import tempfile
import logging
from pathlib import Path
from datetime import datetime

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_HERE = Path(__file__).parent.resolve()
for _sub in [_HERE, _HERE / "core", _HERE / "engines", _HERE / "agents", _HERE / "llm", _HERE / "storage", _HERE / "tests"]:
    _s = str(_sub)
    if _sub.is_dir() and _s not in sys.path:
        sys.path.insert(0, _s)

# Eger sistem python ile calistirildiysa .venv paketlerini sys.path'e ekle
for _site in (_HERE / ".venv" / "lib").glob("python*/site-packages"):
    if _site.is_dir() and str(_site) not in sys.path:
        sys.path.insert(0, str(_site))

from config import (
    get_output_dir,
)
from settings import settings
from llm_client import call_llm
from brain import (
    write_brain_section,
    append_changelog,
    log_conversation,
    write_output_file,
    list_output_files,
    reset_write_failures,
    get_write_failures,
    record_write_failure,
    set_full_file_only,
    clear_full_file_only,
    adopt_stashed_tests,
    set_edit_scope,
    allow_new_files_in_scope,
    is_test_path,
    unchanged_writes,
)
from run_budget import run_budget, BudgetExceeded
from codebase_graph import build_repomap
from code_parser import extract_code_blocks, extract_planned_files_from_architecture
from test_runner import run_code_verification_tests
from fix_engine import (
    fix_engine, MicroFixEngine, EscalationEngine, compute_error_signature,
    _save_code_blocks,  # fix_engine ile ortak (tekrarlanan kopya kaldırıldı)
    traceback_files,
)
from profiling_engine import ProfilingEngine, StuckLoopDetector
from agents import (
    load_agents,
    build_agent_prompt,
    extract_changelog,
)
from log_store import log_store
from git_guard import GitGuard
try:
    from laya_engine import laya_engine
except ImportError:
    laya_engine = None

logger = logging.getLogger("pipeline")


# ————————————————————————————————————————————————————————————————————————
# Fiziksel Kod Çalıştırma & Örnek Veri Test Motoru
# ————————————————————————————————————————————————————————————————————————

def _emit_test_result(res: dict | None) -> None:
    """Engine olayi: dogrulama sonucu (baglam yoksa atilir). Pipeline mantigini etkilemez."""
    try:
        from event_bus import emit, current
        if current() is None or not isinstance(res, dict):
            return
        cnt = _counts_from_result(res) or {}
        text = res.get("error") or res.get("output") or ""
        emit("test.result",
             ok=not res.get("error"),
             passed=cnt.get("passed"), failed=cnt.get("failed"), errors=cnt.get("errors"),
             error_type=res.get("error_type"), file=res.get("file") or "",
             no_tests=(not res.get("error") and not ((cnt.get("passed") or 0) + (cnt.get("failed") or 0) + (cnt.get("errors") or 0))),
             summary=str(text)[-4096:])
    except Exception:
        pass


def _run_code_verification_tests(output_dir: str) -> dict:
    """run_code_verification_tests + engine test.result olayi."""
    res = run_code_verification_tests(output_dir)
    _emit_test_result(res)
    return res


# ————————————————————————————————————————————————————————————————————————
# Yeşil durum koruması: geçen testleri bozan yazımlar geri alınır
# ————————————————————————————————————————————————————————————————————————

_SNAP_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache",
                   ".ruff_cache", ".mypy_cache", ".idea", ".vscode", ".myfcli"}
_SNAP_SKIP_EXT = {".db", ".sqlite", ".sqlite3", ".db-wal", ".db-shm", ".pyc"}
_SNAP_MAX_BYTES = 2 * 1024 * 1024


def _test_only_failure(err_text: str, output_dir: str) -> list[str]:
    """Hata YALNIZCA test dosyalarında mı? (test11: QA'nın conftest'indeki hata developer'a gitti,
    developer tests/'e yazamadığı için tur boşa gitti). Dar kural: statik kontrol bulgularının hepsi
    test dosyasındaysa ya da import/sentaks hatasının en içteki proje çerçevesi test dosyasındaysa.
    Assertion hataları (uygulama hatası testte görünür) kapsam dışı. Döner: ilgili test dosyaları."""
    from fix_engine import fixable_test_files
    return sorted(fixable_test_files(err_text or "", output_dir))


_TEXT_ASSERT = re.compile(
    r"^E\s+(?:AssertionError: )?assert (['\"])(.+?)\1 (?:in|==) (['\"])(.*?)\3\s*$", re.MULTILINE)


def _overspecified_text_assertions(err_text: str, brief: str) -> list[str]:
    """Her başarısız test, isteğin hiç belirtmediği bir mesaj metnini birebir mi arıyor? (b21 todoapi:
    test 'Zorunlu alan eksik' bekledi, uygulama 'Başlık boş olamaz' döndü; istek metni belirtmemişti,
    developer app.py'yi baştan yazıp her şeyi bozdu.) Öyleyse test aşırı belirtilmiştir: QA düzeltir.
    Döner: beklenen metinler (başarısızlıkların hepsi böyle değilse boş liste)."""
    failed = sum(1 for s in _failing_set(err_text) if s.startswith("T:"))
    brief_l = (brief or "").lower()
    found = []
    for m in _TEXT_ASSERT.finditer(err_text or ""):
        expected, actual = m.group(2), m.group(4)
        # Hiçbir taraf istekte geçmiyorsa metin belirtilmemiştir (pytest '==' sırası testin yazımına bağlı)
        if (expected != actual and actual.strip() and any(c.isalpha() for c in expected)
                and expected.lower() not in brief_l and actual.lower() not in brief_l):
            found.append(expected)
    return found if failed and len(found) >= failed else []


def _green_passed(res: dict | None) -> int | None:
    """Doğrulama yeşilse (hata yok, passed>0, failed=errors=0) geçen test sayısı; değilse None."""
    if not isinstance(res, dict) or res.get("error"):
        return None
    cnt = _counts_from_result(res)
    if not cnt or cnt["passed"] <= 0 or cnt["failed"] or cnt["errors"]:
        return None
    return cnt["passed"]


def _ran_passed(res: dict | None) -> int | None:
    """Testler gerçekten çalıştı ve en az biri geçtiyse geçen sayısı (yeşil olmasa da); değilse None."""
    cnt = _counts_from_result(res)
    return cnt["passed"] if cnt and cnt["passed"] > 0 else None


def _result_score(res: dict | None) -> tuple | None:
    """Karşılaştırılabilir skor (geçen, -(başarısız+hata)); sayaç yoksa (çökme) (0, -1)."""
    if not isinstance(res, dict):
        return None
    cnt = _counts_from_result(res)
    if not cnt:
        return (0, -1)
    return (cnt["passed"], -(cnt["failed"] + cnt["errors"]))


_RESTORE_CODE_EXT = (".py", ".js", ".mjs", ".cjs", ".ts", ".mts", ".tsx", ".jsx", ".go", ".rs")


def _restore_code_snapshot(output_dir: str, snap: dict) -> None:
    """Anlık görüntüdeki dosyaları geri yazar; sonradan eklenen yalnızca kaynak kod dosyalarını siler
    (docs/README gibi sonradan üretilen belgeler korunur)."""
    current = _snapshot_project(output_dir)
    for rel in current:
        if rel not in snap and rel.endswith(_RESTORE_CODE_EXT):
            try:
                os.remove(os.path.join(output_dir, rel))
            except OSError:
                pass
    for rel, data in snap.items():
        if current.get(rel) != data:
            fp = os.path.join(output_dir, rel)
            os.makedirs(os.path.dirname(fp), exist_ok=True)
            with open(fp, "wb") as fh:
                fh.write(data)


def _broke_test_run(res: dict | None) -> bool:
    """Doğrulama testleri hiç çalıştıramadı mı (import/sentaks/statik hata; sayaç yok)?"""
    return bool((res or {}).get("error")) and _counts_from_result(res) is None


def _is_regression(base_passed: int, res: dict | None) -> tuple[bool, int]:
    """Yeşil tabana (base_passed) göre gerileme var mı? (gerileme, yeni geçen sayısı)"""
    res = res or {}
    cnt = _counts_from_result(res)
    new_passed = cnt["passed"] if cnt else base_passed
    bad = bool(res.get("error")) or new_passed < base_passed or bool(cnt and (cnt["failed"] or cnt["errors"]))
    return bad, new_passed


def _snapshot_project(output_dir: str) -> dict:
    """Proje dosyalarının bellek içi anlık görüntüsü {göreli yol: bytes} (büyük/ikili/önbellek hariç)."""
    snap: dict[str, bytes] = {}
    for root, dirs, files in os.walk(output_dir):
        dirs[:] = [d for d in dirs if d not in _SNAP_SKIP_DIRS]
        for fn in files:
            fp = os.path.join(root, fn)
            if os.path.splitext(fn)[1].lower() in _SNAP_SKIP_EXT:
                continue
            try:
                if os.path.getsize(fp) > _SNAP_MAX_BYTES:
                    continue
                with open(fp, "rb") as fh:
                    snap[os.path.relpath(fp, output_dir).replace("\\", "/")] = fh.read()
            except OSError:
                continue
    return snap


def _restore_snapshot(output_dir: str, snap: dict) -> None:
    """Anlık görüntüye geri dön: değişen/silinen dosyaları yaz, sonradan eklenenleri sil."""
    current = _snapshot_project(output_dir)
    for rel in current:
        if rel not in snap:
            try:
                os.remove(os.path.join(output_dir, rel))
            except OSError:
                pass
    for rel, data in snap.items():
        if current.get(rel) != data:
            fp = os.path.join(output_dir, rel)
            os.makedirs(os.path.dirname(fp), exist_ok=True)
            with open(fp, "wb") as fh:
                fh.write(data)


# ————————————————————————————————————————————————————————————————————————
# ————————————————————————————————————————————————————————————————————————
# FixEngine — Modüler Hata Onarım Yöneticisi
# ————————————————————————————————————————————————————————————————————————

def _run_micro_fix(
    error_log: str,
    file_path: str,
    output_dir: str,
    model: str,
    max_tries: int,
    run_id: str,
    step_id: str,
) -> bool:
    """Tek bir dosyadaki sentaks/runtime hatasını hızlıca düzeltmeye çalışır."""
    return MicroFixEngine.run(error_log, file_path, output_dir, model, max_tries, run_id, step_id)


def _run_escalation(
    error_log: str,
    output_dir: str,
    model: str,
    context: dict,
    run_id: str,
    step_id: str,
) -> tuple[str, list[str]]:
    """Geniş bağlamı ve codebase grafiğini okur, refactoring yapar, kökten düzeltir."""
    return EscalationEngine.run(error_log, output_dir, model, context, run_id, step_id)


# ————————————————————————————————————————————————————————————————————————
# Optimizasyon & Stuck-Loop Tespiti
# ————————————————————————————————————————————————————————————————————————

_FULL_AUTONOMY_CAP = 50  # settings.full_autonomy_cap okunamazsa yedek varsayılan


def _compute_retry_policy(max_retries: int) -> dict:
    """
    Tek retry politikası. max_retries < 0 -> full otonomi (settings.full_autonomy_cap ile sınırlı).
      - max_retries      : efektif (sınırlanmış) deneme üst limiti
      - qa_retry_limit   : QA -> Developer döngü limiti (aynı-hata dalı dahil)
      - llm_retries      : tek LLM çağrısı içindeki yeniden deneme sayısı
    """
    is_full_autonomy = max_retries < 0
    if is_full_autonomy:
        try:
            limit = int(settings.full_autonomy_cap)
        except Exception:
            limit = _FULL_AUTONOMY_CAP
    else:
        limit = max_retries
    return {
        "is_full_autonomy": is_full_autonomy,
        "max_retries":      limit,
        "qa_retry_limit":   limit,
        "llm_retries":      20 if is_full_autonomy else 3,
    }


def _ctx_for_checkpoint(context: dict) -> dict:
    """Checkpoint'e yazılabilecek (büyük/geçici olmayan) bağlam alanları."""
    return {k: v for k, v in context.items()
            if k not in ("repomap",) and len(str(v)) < 30000}

def _detect_optimize_request(text: str) -> bool:
    """
    YALNIZCA açık optimizasyon/profiling isteğinde True. 'performans', 'hız', 'speed' gibi genel
    sözcükler (ör. "hızlı bir API") normal koşuya @profile_timer/tracemalloc zorlamasın diye yetmez.
    """
    import re as _re
    if not ProfilingEngine.detect_optimize_request(text):
        return False
    return bool(_re.search(
        r"(?i)\b(optimi[sz]e|optimizasyon|optimize\s+et|profil(?:e|ing|leme)?|bottleneck|darbo[gğ]az)\b", text or ""))
_check_stuck = StuckLoopDetector.check_stuck
_STUCK_HINTS = StuckLoopDetector.HINTS
_run_profiling_capture = ProfilingEngine.run_profiling


# Dil tespiti icin anahtar kelime haritasi (siralama onemli: daha spesifik
# framework/ekosistem isimleri, genel dil isimlerinden ONCE kontrol edilir).
_LANGUAGE_KEYWORD_MAP: list[tuple[str, tuple[str, ...]]] = [
    ("typescript", ("next.js", "nextjs", "typescript", ".tsx", ".ts ", "tailwindcss", "react")),
    ("javascript", ("javascript", "node.js", "nodejs", "express", "vue.js", "vuejs")),
    ("go", ("golang", " go ", "gin framework", "go modules")),
    ("rust", ("rust", "cargo", "actix", "tokio")),
    ("java", ("spring boot", "java ", "maven", "gradle")),
    ("csharp", ("c#", ".net", "asp.net", "csharp")),
    ("python", ("python", "django", "flask", "fastapi", "pytest")),
]


from stack_rules import project_language, stack_rules  # noqa: E402


def _detect_project_language(text: str) -> str:
    """
    Verilen metinden (proje istegi veya mimari belge) basit anahtar kelime
    eslesmesiyle proje dilini tahmin eder. Hicbir eslesme yoksa 'python'
    (sistemin varsayilan/en cok test edilen dili) donulur.
    """
    if not text:
        return "python"
    lowered = f" {text.lower()} "
    for lang, keywords in _LANGUAGE_KEYWORD_MAP:
        if any(kw in lowered for kw in keywords):
            return lang
    return "python"


# Her dil icin OPTIMIZE MODU talimati — sadece o dilde ANLAMLI olan
# profiling/performans izleme mekanizmalarini onerir. Python'a ozgu
# @profile_timer/tracemalloc gibi kavramlar ARTIK diger dillere sizmiyor.
_OPTIMIZE_MODE_TEMPLATES: dict[str, str] = {
    "python": (
        "OPTIMIZE MODU AKTIF: Kod yazarken tum kritik fonksiyonlara @profile_timer "
        "decorator ve tracemalloc bellek izleme ekle. Sureleri ve bellek kullanimi "
        "profiling_output.log dosyasina yaz. os.environ.get('PROFILING_MODE') == '1' "
        "ise calistirma sirasinda ayrintili profiling ciktisi ver."
    ),
    "typescript": (
        "OPTIMIZE MODU AKTIF: Kod yazarken kritik fonksiyonlara console.time()/"
        "console.timeEnd() veya performance.now() ile sure olcumu ekle. Next.js/"
        "React projelerinde agir bilesenleri React.memo, useMemo, useCallback ile "
        "optimize et. process.env.PROFILING_MODE === '1' ise ayrintili performans "
        "loglari yaz. ASLA Python'a ozgu @profile_timer veya tracemalloc kullanma."
    ),
    "javascript": (
        "OPTIMIZE MODU AKTIF: Kod yazarken kritik fonksiyonlara console.time()/"
        "console.timeEnd() ile sure olcumu ekle. process.env.PROFILING_MODE === '1' "
        "ise ayrintili performans loglari yaz. ASLA Python'a ozgu @profile_timer "
        "veya tracemalloc kullanma."
    ),
    "go": (
        "OPTIMIZE MODU AKTIF: Kritik fonksiyonlara time.Now()/time.Since() ile sure "
        "olcumu ekle; gerekirse net/http/pprof paketiyle profiling endpoint'i ekle. "
        "ASLA Python'a ozgu @profile_timer veya tracemalloc kullanma."
    ),
    "rust": (
        "OPTIMIZE MODU AKTIF: Kritik fonksiyonlara std::time::Instant ile sure "
        "olcumu ekle. ASLA Python'a ozgu @profile_timer veya tracemalloc kullanma."
    ),
    "java": (
        "OPTIMIZE MODU AKTIF: Kritik fonksiyonlara System.nanoTime() ile sure "
        "olcumu ekle. ASLA Python'a ozgu @profile_timer veya tracemalloc kullanma."
    ),
    "csharp": (
        "OPTIMIZE MODU AKTIF: Kritik fonksiyonlara System.Diagnostics.Stopwatch ile "
        "sure olcumu ekle. ASLA Python'a ozgu @profile_timer veya tracemalloc kullanma."
    ),
}


def _build_optimize_mode_instruction(language: str) -> str:
    """Verilen dile uygun OPTIMIZE MODU talimatini dondurur (bilinmeyen dil -> python)."""
    return _OPTIMIZE_MODE_TEMPLATES.get(language, _OPTIMIZE_MODE_TEMPLATES["python"])



# ─────────────────────────────────────────────
# Checkpoint (Devam) Sistemi
# ─────────────────────────────────────────────

CHECKPOINT_FILE = ".myfcli/checkpoint.json"


def get_checkpoint_path(project_dir: str) -> Path:
    return Path(project_dir) / CHECKPOINT_FILE


def save_checkpoint(project_dir: str, data: dict) -> bool:
    """
    Checkpoint'i diske ATOMİK olarak yazar.
    tempfile.NamedTemporaryFile + os.replace kullanır.
    Yazım başarısız olursa orijinal checkpoint korunur ve False döner.
    """
    path = get_checkpoint_path(project_dir)
    path.parent.mkdir(parents=True, exist_ok=True)

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            dir=str(path.parent),
            prefix="chk_",
            suffix=".tmp",
            delete=False,
            encoding="utf-8"
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(json.dumps(data, ensure_ascii=False, indent=2))
            tmp.flush()
            os.fsync(tmp.fileno())

        os.replace(tmp_path, path)
        return True
    except Exception as exc:
        logger.error("Atomik checkpoint yazımı başarısız oldu (%s): %s", path, exc)
        if tmp_path and tmp_path.exists():
            try:
                tmp_path.unlink()
            except Exception:
                pass
        return False


def load_checkpoint(project_dir: str) -> dict | None:
    """
    Mevcut checkpoint'i oku.
    file_write_status kontrolü:
      - Eğer file_write_status == 'pending' ise, yarım kalmış adım tespit edilir.
      - current_role belirtilmiş ve completed_roles içindeyse çıkarılır.
      - current_role belirtilmemişse veya tespit edilemiyorsa, KÖR TAHMİNLE rol silinmez;
        kullanıcıya net hata uyarısı verilir.
      - Kurtarma sonrası düzeltilmiş durum atomik olarak diske yazılır (persist edilir).
      - Alan yoksa geriye dönük uyumluluk için 'committed' varsayılır.
    """
    path = get_checkpoint_path(project_dir)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if "file_write_status" not in data:
            data["file_write_status"] = "committed"

        if data.get("file_write_status") == "pending":
            print("\n  ⚠️  [CHECKPOINT-RECOVERY] Yarım kalmış bir dosya yazımı (pending) tespit edildi!")
            completed = data.get("completed_roles", [])
            pending_role = data.get("current_role")

            if pending_role:
                if pending_role in completed:
                    completed.remove(pending_role)
                    print(f"     Yarım kalan adım '{pending_role}' güvenli şekilde baştan çalıştırılacak.")
                else:
                    print(f"     Yarım kalan adım '{pending_role}' henüz tamamlananlara eklenmemişti, baştan çalıştırılacak.")
                data["completed_roles"] = completed
                data["file_write_status"] = "pending_recovered"
                # Kurtarılmış durumu hemen diske yaz (persist et)
                save_checkpoint(project_dir, data)
            else:
                logger.error("Kurtarma yapılamadı: Yarım kalan adım (current_role) tespit edilemedi.")
                print("  ❌ [CHECKPOINT-ERROR] Kurtarma yapılamadı: Yarım kalan adım tespit edilemedi. Checkpoint'i manuel kontrol edin.")
                data["file_write_status"] = "unrecoverable_pending"

        return data
    except Exception as exc:
        logger.error("Checkpoint okunurken hata: %s", exc)
        return None


def clear_checkpoint(project_dir: str) -> None:
    """Tamamlanan pipeline'in checkpoint'ini sil."""
    path = get_checkpoint_path(project_dir)
    try:
        path.unlink(missing_ok=True)
    except Exception:
        pass


# ─────────────────────────────────────────────
# Ana Pipeline
# ─────────────────────────────────────────────

# ————————————————————————————————————————————————————————————————————————
# İlerleme Takibi (progress tracker) & Yazma Hatası Geri Bildirimi
# ————————————————————————————————————————————————————————————————————————

# Politika sabitleri (settings'te aynı adlı alan varsa o kullanılır)
PROGRESS_STRATEGY_AFTER = 4   # bu kadar ilerlemesiz turdan sonra bir kez strateji değişimi
PROGRESS_STOP_AFTER = 8       # bu kadar ilerlemesiz turdan sonra döngüyü durdur (partial)
STUCK_SIGNATURE_LIMIT = 3     # aynı imza (ardışık olmasa da) toplam bu kadar görülürse "takılı"
PATCH_FAIL_FULL_FILE_AT = 2   # aynı dosyada bu kadar yama başarısızlığı -> yalnızca tam dosya


def _cfg(name: str, default: int) -> int:
    try:
        return int(getattr(settings, name, default))
    except Exception:
        return default


def parse_pytest_summary(text: str) -> dict | None:
    """
    Çıktıdaki son test özetini ayrıştırır: {"passed", "failed", "errors"} ya da None.
    pytest ("3 failed, 5 passed, 1 error in 0.2s") ve unittest ("Ran 9 tests" + "FAILED (failures=2, errors=1)") desteklenir.
    """
    import re as _re
    if not text:
        return None
    for line in reversed(text.splitlines()):
        found = _re.findall(r"(\d+)\s+(passed|failed|errors?)\b", line)
        if found and (_re.search(r"\bin\s+\d", line) or _re.search(r"^\W*\d+\s+(passed|failed|errors?)", line.strip())):
            res = {"passed": 0, "failed": 0, "errors": 0}
            for n, kind in found:
                res["errors" if kind.startswith("error") else kind] += int(n)
            return res
    m = _re.search(r"Ran (\d+) tests?", text)
    if m:
        total = int(m.group(1))
        fm = _re.search(r"failures=(\d+)", text)
        em = _re.search(r"errors=(\d+)", text)
        failed = int(fm.group(1)) if fm else 0
        errs = int(em.group(1)) if em else 0
        return {"passed": max(total - failed - errs, 0), "failed": failed, "errors": errs}
    return None


def _failing_set(text: str) -> set:
    """Hata metninden normalize imza kümesi: toplam imza + pytest 'FAILED path::test' kimlikleri."""
    import re as _re
    sigs = {compute_error_signature(text or "")}
    for m in _re.finditer(r"^(?:FAILED|ERROR)\s+(\S+?::\S+)", text or "", _re.MULTILINE):
        sigs.add("T:" + m.group(1))
    # Go ("--- FAIL: TestX") ve node:test ("✖ ad (1.2ms)") başarısız test adları
    for m in _re.finditer(r"^\s*--- FAIL: (\S+)|^✖ (?!failing tests)(.+?) \(\d", text or "", _re.MULTILINE):
        sigs.add("T:" + (m.group(1) or m.group(2)))
    return sigs


# Dosya yazması beklenen roller; diğerleri (PM, mimar, reviewer, docs) blok yazmadıysa hata sayılmaz
_FILE_WRITING_ROLES = frozenset({"developer", "qa_tester", "fix", "micro_fix", "micro-fix", "devops"})

NOVELTY_PROGRESS_MAX = 2  # sayı yokken art arda 'yeni hata' ilerlemesi üst sınırı


class ProgressTracker:
    """
    Developer/QA onarım döngüsü için ilerleme takibi. Her doğrulama sonrası observe() çağrılır.
    İlerleme: geçen test sayısı arttı / başarısız kümesi küçüldü / (sayı yoksa) hiç görülmemiş yeni hata.
    Aynı imza ardışık olmasa da toplam STUCK_SIGNATURE_LIMIT kez görülürse "takılı" sayılır.
    """

    def __init__(self, strategy_after=None, stop_after=None, stuck_limit=None):
        self.strategy_after = strategy_after or _cfg("progress_strategy_after", PROGRESS_STRATEGY_AFTER)
        self.stop_after = stop_after or _cfg("progress_stop_after", PROGRESS_STOP_AFTER)
        self.stuck_limit = stuck_limit or _cfg("stuck_signature_limit", STUCK_SIGNATURE_LIMIT)
        self.no_progress = 0
        self.turns = 0
        self.strategy_changed = False
        self.strategy_failures = 0
        self.best_passed: int | None = None
        self.best_fe: int | None = None      # en iyi (failed + errors)
        self.best_fe_passed: int = 0         # en iyi failed+errors görüldüğünde geçen sayı (test silerek "ilerleme" olmasın)
        self.best_counts: dict | None = None
        self.last_counts: dict | None = None
        self.prev_set: set | None = None
        self.seen: set = set()
        self.sig_counts: dict[str, int] = {}
        self.sig_sample: dict[str, str] = {}
        self._counts_at_change: dict[str, int] = {}
        self.novel_streak = 0
        self.last_result: dict | None = None

    max_turns: int | None = None  # run_pipeline QA deneme limitini yazar (yalnizca olay icin)

    defer_emit = False  # True: bir sonraki observe() olay yaymaz; cagiran gercek eylemi bilince emit(res, action) cagirir

    def observe(self, error: str | None, counts: dict | None = None, exhausted: bool = False) -> dict:
        """Gozlem + engine 'progress' olayi (mantik _observe'da)."""
        res = self._observe(error, counts, exhausted)
        deferred, self.defer_emit = self.defer_emit, False
        if not deferred:
            self.emit(res)
        return res

    def emit(self, res: dict, action: str | None = None) -> None:
        """'progress' olayi; action verilirse (gercekte alinan eylem) onu yansitir."""
        if action is not None:
            res["action"] = action
        try:
            from event_bus import emit, current
            if current() is not None:
                c = res.get("counts") or self.last_counts
                tot = (c["passed"] + c["failed"] + c["errors"]) if c else None
                emit("progress", turn=self.turns, max_turns=self.max_turns,
                     no_progress=res.get("no_progress"), passed=(c["passed"] if c else None),
                     total=tot, action=res.get("action"))
        except Exception:
            pass

    def _observe(self, error: str | None, counts: dict | None = None, exhausted: bool = False) -> dict:
        """
        error=None -> doğrulama geçti. counts: {"passed","failed","errors"} (yoksa metinden ayrıştırılır).
        exhausted: fix_engine bu hata imzası için tükendi (tracker'ı besler; ilerleme yoksa stop).
        Döner: {progress, no_progress, action('continue'|'strategy'|'stop'), counts}.
        """
        self.turns += 1
        if counts is None and error:
            counts = parse_pytest_summary(error)
        if error is None:
            self.no_progress = 0
            self.prev_set = set()
            self.last_result = {"progress": True, "no_progress": 0, "action": "continue", "counts": counts}
            return self.last_result

        cur = _failing_set(error)
        sig = compute_error_signature(error)
        self.sig_counts[sig] = self.sig_counts.get(sig, 0) + 1
        lines = [l.strip() for l in error.splitlines() if l.strip()]
        self.sig_sample.setdefault(sig, (lines[-1] if lines else "")[:140])

        if self.prev_set is None:
            progress = True   # ilk gözlem: taban çizgisi
        elif counts is not None and self.best_passed is not None and self.best_fe is not None:
            # EN İYİ sonuca karşı: dalgalanma (geri düşüp toparlanma) ilerleme sayılmaz
            fe = counts["failed"] + counts["errors"]
            # Geçen sayının artması tek başına ilerleme değil: QA her turda test ekleyince geçen de artar
            # (17/18 -> 23/32 -> 24/49: başarısızlar 1'den 25'e çıkarken "ilerliyor" sayılıyordu).
            progress = (
                (counts["passed"] > self.best_passed and fe <= self.best_fe)
                or (fe < self.best_fe and counts["passed"] >= self.best_fe_passed)
            )
        else:
            shrank = cur < self.prev_set
            novel = not (cur & self.seen)
            # Sayı yokken "yeni hata" ilerlemesi sınırlı: küçük modeller sürekli farklı hata
            # üretip sonsuza dek "ilerliyor" görünebilir. Art arda en fazla NOVELTY_PROGRESS_MAX kez sayılır.
            if novel and not shrank:
                self.novel_streak += 1
                progress = self.novel_streak <= NOVELTY_PROGRESS_MAX
            else:
                progress = shrank
        if progress and not (counts is None and self.prev_set is not None and not (cur < self.prev_set) and not (cur & self.seen)):
            self.novel_streak = 0
        if counts is not None:
            fe = counts["failed"] + counts["errors"]
            if self.best_passed is None or counts["passed"] > self.best_passed:
                self.best_passed = counts["passed"]
            if self.best_fe is None or fe < self.best_fe or (fe == self.best_fe and counts["passed"] > self.best_fe_passed):
                self.best_fe, self.best_fe_passed = fe, counts["passed"]
            self.last_counts = counts
            best = self.best_counts
            if best is None or (counts["passed"], -fe) > (best["passed"], -best["failed"] - best["errors"]):
                self.best_counts = counts
        self.seen |= cur
        self.prev_set = cur

        self.no_progress = 0 if progress else self.no_progress + 1
        stuck = self.sig_counts[sig] >= self.stuck_limit and not progress
        action = "continue"
        if not self.strategy_changed:
            if self.no_progress >= self.strategy_after or stuck:
                # strateji denemesi iki kez başarısız olduysa (çıktı yok / istisna) tekrar deneme: dur
                action = "strategy" if self.strategy_failures < 2 else "stop"
        else:
            survived = stuck and self.sig_counts[sig] > self._counts_at_change.get(sig, 0)
            if self.no_progress >= self.stop_after or survived:
                action = "stop"
        if self.no_progress >= self.stop_after or (exhausted and not progress):
            action = "stop"
        self.last_result = {"progress": progress, "no_progress": self.no_progress, "action": action, "counts": counts}
        return self.last_result

    def note_strategy_failure(self) -> None:
        """Strateji değişimi sonuç vermedi (istisna/çıktı yok): 'kullanıldı' sayılmaz."""
        self.strategy_failures += 1

    def mark_strategy_changed(self) -> None:
        self.strategy_changed = True
        self.no_progress = 0
        self._counts_at_change = dict(self.sig_counts)

    def summary(self) -> str:
        parts = []
        if self.best_counts:
            b = self.best_counts
            parts.append(f"en iyi sonuç: {b['passed']} geçti / {b['failed']} başarısız / {b['errors']} hata")
        top = sorted(self.sig_counts.items(), key=lambda kv: -kv[1])[:3]
        rec = [f"{n}x {self.sig_sample.get(sg, '')}" for sg, n in top if n > 1]
        if rec:
            parts.append("tekrarlayan hatalar: " + " | ".join(rec))
        return "; ".join(parts) or "ilerleme kaydedilemedi"


def _read_project_file(output_dir: str, rel: str, limit: int = 4000) -> str:
    try:
        return (Path(output_dir) / rel).read_text(encoding="utf-8", errors="ignore")[:limit]
    except OSError:
        return ""


def build_write_feedback(failures: list, output_dir: str) -> str:
    """Yazılamayan çıktılar için developer'a net, uygulanabilir talimat üretir (boşsa '')."""
    msgs = []
    for f in failures:
        fn, reason = f.get("file", ""), f.get("reason", "")
        if reason in ("patch_not_found", "patch_ambiguous", "full_file_required"):
            best = f.get("ratio")
            best_s = f"best %{best:.1f}" if isinstance(best, (int, float)) else "no close match"
            why = ("did not match the current file" if reason != "patch_ambiguous"
                   else "was ambiguous in the current file")
            if reason == "full_file_required":
                why, best_s = "failed twice already", "SEARCH/REPLACE disabled for this file"
            cur = _read_project_file(output_dir, fn)
            msgs.append(
                f"SEARCH block for {fn} {why} ({best_s}). Do NOT send SEARCH/REPLACE for {fn} again; "
                f"output the COMPLETE file content with the '# FILE: {fn}' header.\n"
                f"=== CURRENT CONTENT OF {fn} ===\n{cur}"
            )
        elif reason == "syntax_guard":
            msgs.append(
                f"Your output for {fn} was REJECTED (not written): {f.get('detail', '')}\n"
                + (f"Offending line: {f['src_line']}\n" if f.get("src_line") else "")
                + f"Output the COMPLETE, syntactically valid file with the '# FILE: {fn}' header."
            )
        elif reason == "outside_project":
            msgs.append(f"{fn}: path is outside the project folder. Use a relative path inside the project.")
        elif reason == "binary_db":
            msgs.append(f"{fn}: binary DB files cannot be written. Create tables in code instead.")
        elif reason == "permission_denied":
            msgs.append(f"{fn}: write permission was denied.")
        elif reason == "role_forbidden":
            msgs.append(f"{fn}: REJECTED, not written. {f.get('detail', '')}. Do not output this file again; "
                        "stay within your role (developer: application code only; qa_tester: files under tests/ only).")
        elif reason == "out_of_scope":
            msgs.append(f"{fn}: REJECTED, not written. {f.get('detail', '')}. Edit only the listed files; "
                        "do not touch other files in this retry.")
    return "\n\n".join(msgs)


def _counts_from_result(res: dict | None) -> dict | None:
    """test_runner sonucundaki passed/failed/errors alanları (varsa); yoksa None (metinden ayrıştırılır)."""
    if not res:
        return None
    vals = [res.get("passed"), res.get("failed"), res.get("errors")]
    if all(v is None for v in vals):
        return None
    return {"passed": int(vals[0] or 0), "failed": int(vals[1] or 0), "errors": int(vals[2] or 0)}


def extract_qa_findings(raw: str, limit: int = 1500) -> str:
    """QA çıktısından yalnızca '## Bulgular' bölümünü alır; kod çitlerini (```...```) atar. Yoksa ''."""
    import re as _re
    if not raw:
        return ""
    m = _re.search(r"(?im)^#{1,3}\s*(?:bulgular|findings)\b.*$", raw)
    if not m:
        return ""
    body = raw[m.end():]
    nxt = _re.search(r"(?m)^#{1,3}\s+\S", body)
    if nxt:
        body = body[:nxt.start()]
    body = _re.sub(r"```.*?```", "", body, flags=_re.DOTALL)
    body = body.replace("```", "")
    body = "\n".join(l.rstrip() for l in body.splitlines() if l.strip())
    return body.strip()[:limit]


def summarize_pytest_failures(error: str, max_ids: int = 12, max_err_lines: int = 8, limit: int = 1800) -> str:
    """Başarısız test kimlikleri (+ kısa neden) ve ilk 'E ' hata satırları."""
    import re as _re
    if not error:
        return ""
    ids = []
    for m in _re.finditer(r"^(FAILED|ERROR)\s+(\S+?(?:::\S+)?)(?:\s+-\s+(.*))?$", error, _re.MULTILINE):
        ids.append(f"{m.group(1)} {m.group(2)}" + (f" - {m.group(3)[:140]}" if m.group(3) else ""))
        if len(ids) >= max_ids:
            break
    elines = [l.strip() for l in error.splitlines() if l.lstrip().startswith("E ")][:max_err_lines]
    tail = parse_pytest_summary(error)
    if not ids and not elines and "[Terminal]:" in error:
        # pytest dışı (Go/JS) rapor: koşucu zaten başarısız testleri özetledi, gövdeyi ver
        body = error.split("[Terminal]:", 1)[1].strip()
        return body[:limit]
    parts = []
    if ids:
        parts.append("\n".join(ids))
    if elines:
        parts.append("First error lines:\n" + "\n".join(elines))
    if tail:
        parts.append(f"Totals: {tail['passed']} passed, {tail['failed']} failed, {tail['errors']} errors")
    return "\n".join(parts)[:limit]


def _materialize_init_files(missing: list, output_dir: str) -> list:
    """Eksik listesindeki __init__.py'leri LLM'e bırakmaz: kökteki atlanır, paket dizinindekiler
    boş dosya olarak harness tarafından açılır. Kalan (gerçekten yazılması gereken) listeyi döndürür."""
    rest = []
    for f in missing:
        p = f.replace("\\", "/")
        if p.split("/")[-1] != "__init__.py":
            rest.append(f)
            continue
        if "/" not in p:
            continue
        target = Path(output_dir) / p
        if target.parent.is_dir() and not target.exists():
            try:
                target.write_text("", encoding="utf-8")
                logger.info("[pipeline] Boş paket dosyası açıldı: %s", p)
            except OSError:
                rest.append(f)
    return rest


def compute_missing_files(planned_files, on_disk, output_dir: str, for_developer: bool = True) -> list:
    """
    Mimaride planlanan ama yazılmamış dosyalar (tekilleştirilmiş).
    - Planlanan yolun dizini diskte yoksa ve aynı basename başka yerde varsa: ağaç/sözleşme uyuşmazlığı, TAMAM sayılır.
    - for_developer=True: tests/ altındaki dosyalar QA'nın işidir, developer listesine girmez.
    """
    cf_list = [c.replace("\\", "/").lstrip("./") for c in on_disk]
    missing = []
    for pf in planned_files:
        pf_clean = pf.replace("\\", "/").lstrip("./")
        for pfx in ("project_root/", "root/", "workspace/", "project/", "app_root/"):
            if pf_clean.lower().startswith(pfx):
                pf_clean = pf_clean[len(pfx):]
        if not pf_clean or pf_clean in missing:
            continue
        if for_developer and is_test_path(pf_clean):
            continue
        if "/" in pf_clean:
            pf_sub = pf_clean.split("/", 1)[1]
            exists = any(
                cf == pf_clean or cf.endswith("/" + pf_clean)
                or (bool(pf_sub) and (cf == pf_sub or cf.endswith("/" + pf_sub)))
                for cf in cf_list
            )
        else:
            exists = any(cf == pf_clean or cf.split("/")[-1] == pf_clean for cf in cf_list)
        if not exists:
            base = pf_clean.split("/")[-1]
            pdir = pf_clean.rsplit("/", 1)[0] if "/" in pf_clean else ""
            if pdir and not (Path(output_dir) / pdir).is_dir() \
                    and any(cf.split("/")[-1] == base for cf in cf_list):
                exists = True   # ağaç/sözleşme uyuşmazlığı: aynı dosya başka dizinde var
        if not exists:
            missing.append(pf_clean)
    return missing


def _local_imports_of(rel_path: str, output_dir: str) -> list:
    """Dosyanın doğrudan yerel (proje içi) import'larını proje-göreli .py yollarına çözer (ast)."""
    import ast as _ast
    root = Path(output_dir)
    try:
        tree = _ast.parse((root / rel_path).read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return []
    pkg = Path(rel_path).parent.as_posix()
    pkg = "" if pkg == "." else pkg
    mods = []
    for node in _ast.walk(tree):
        if isinstance(node, _ast.Import):
            mods += [a.name for a in node.names]
        elif isinstance(node, _ast.ImportFrom):
            if node.level:  # göreli import: paket dizininden yukarı çık
                base = pkg.split("/") if pkg else []
                base = base[:len(base) - (node.level - 1)] if node.level > 1 else base
                prefix = ".".join(base)
                head = ".".join(x for x in (prefix, node.module or "") if x)
            else:
                head = node.module or ""
            if head:
                mods.append(head)
                mods += [f"{head}.{a.name}" for a in node.names]
            else:
                mods += [a.name for a in node.names]
    out = []
    for m in mods:
        rel = m.replace(".", "/")
        for cand in (rel + ".py", rel + "/__init__.py"):
            if (root / cand).is_file() and cand != rel_path and cand not in out:
                out.append(cand)
                break
    return out


def scope_package_dirs(files) -> list:
    """Kapsamdaki dosyaların dizinleri (tests hariç): bu paketlerde yeni dosya açılabilir."""
    dirs = []
    for f in files or []:
        d = Path(f).parent.as_posix()
        d = "" if d == "." else d
        if d not in dirs and not is_test_path(d + "/x.py" if d else "x.py") and not is_test_path(f):
            dirs.append(d)
    return dirs


def compute_edit_scope(error: str, output_dir: str, has_missing_files: bool = False):
    """
    Developer yeniden denemesinde düzenlenebilir dosyalar: traceback'te geçen proje-içi UYGULAMA dosyaları
    (tests/ hariç). Çerçeve yoksa (None, False) -> kısıt yok. Yeni dosyaya yalnızca eksik modül/dosya hatasında izin.
    """
    import re as _re
    files = [f for f in traceback_files(error, output_dir) if not is_test_path(f)]
    try:
        from import_checker import analyze_import_failure
        info = analyze_import_failure(error, output_dir, files[-1] if files else "")
        if info and info.get("provider") and not is_test_path(info["provider"]) and info["provider"] not in files:
            files.append(info["provider"])
        if info and info.get("importer") and not is_test_path(info["importer"]) and info["importer"] not in files:
            files.append(info["importer"])
    except Exception:
        pass
    if not files:
        return None, False
    # Hatalı dosyaların doğrudan yerel import'ları da düzenlenebilir (ör. app/models.py, şema dosyası)
    for _f in list(files):
        for _dep in _local_imports_of(_f, output_dir):
            if _dep not in files and not is_test_path(_dep):
                files.append(_dep)
    allow_new = bool(has_missing_files or _re.search(
        r"ModuleNotFoundError|No module named|FileNotFoundError|No such file|cannot import name", error or ""))
    return files, allow_new


def dependency_manifest(output_dir: str) -> str:
    """Projenin bağımlılık dosyası: package.json (Node), go.mod (Go), yoksa requirements.txt."""
    root = Path(output_dir)
    if (root / "package.json").exists():
        return "package.json"
    if (root / "go.mod").exists():
        return "go.mod"
    return "requirements.txt"


def _test_file_hint(output_dir: str) -> str:
    """Dile göre test dosyası adı ipucu."""
    root = Path(output_dir)
    if (root / "go.mod").exists() or any(root.glob("*.go")):
        return "*_test.go files next to the code, package testing, run by `go test ./...`"
    if (root / "package.json").exists() or any(root.glob("*.js")) or any(root.glob("*.ts")):
        return "test/*.test.js using node:test and node:assert, run by `node --test`"
    return "tests/test_*.py, plus tests/conftest.py if needed"


def build_dependency_feedback(output_dir: str, err_msg: str) -> str:
    """Bağımlılık kurulum hatası için: yalnızca bağımlılık dosyası (requirements.txt/package.json/go.mod) yeniden yazılsın."""
    man = dependency_manifest(output_dir)
    cur = _read_project_file(output_dir, man, 2000)
    return (
        f"DEPENDENCY INSTALL FAILED. Do NOT touch application code. Rewrite ONLY {man}: "
        "use packages that really exist with currently available versions (prefer the standard library), "
        "and output the COMPLETE file as a "
        f"full-file block starting with '# FILE: {man}'.\n"
        f"=== CURRENT {man} ===\n{cur}\n=== INSTALL ERROR ===\n{err_msg[-1500:]}"
    )


def _pick_failing_file(error: str, output_dir: str, fallback: str = "") -> str:
    """Hata metnindeki son proje içi dosya yolunu seçer; yoksa fallback."""
    import re as _re
    root = Path(output_dir).resolve()
    cands = _re.findall(r'File "([^"]+\.\w+)"|(\S+\.(?:py|ts|tsx|js|jsx))(?::\d+|::)', error or "")
    for a, b in reversed(cands):
        raw = a or b
        try:
            pth = Path(raw)
            rel = pth.resolve().relative_to(root) if pth.is_absolute() else Path(raw)
            if (root / rel).is_file() and ".venv" not in rel.parts and "site-packages" not in rel.parts:
                return rel.as_posix()
        except (ValueError, OSError):
            continue
    return fallback


def _apply_strategy_change(progress: "ProgressTracker", error: str, output_dir: str, context: dict,
                           all_files_written: list, patch_fail_counts: dict, run_id, step_id) -> None:
    """Strateji değişimi (ortak yol: developer-adımı ve QA-turu gözlemleri): hatalı dosya tam yeniden yazılır.
    Strateji TEK KEZ kullanılır; yalnızca istisnada 'kullanıldı' sayılmaz."""
    _tgt = _pick_failing_file(error, output_dir, all_files_written[-1] if all_files_written else "")
    print(f"\n  🔀 [STRATEJİ DEĞİŞİMİ] İlerleme yok; {_tgt or 'dosya'} tam yeniden yazılıyor.")
    _rw = []
    _rw_exc = False
    try:
        _rw = fix_engine.last_resort_rewrite(error, _tgt, output_dir, context, run_id, step_id)
    except Exception as exc:
        _rw_exc = True
        logger.warning("[PROGRESS] Strateji değişimi başarısız: %s", exc)
    if _rw:
        all_files_written.extend(_rw)
        patch_fail_counts.clear()
        clear_full_file_only()
    if _rw_exc:
        # yalnızca istisna: strateji "kullanıldı" sayılmaz
        progress.note_strategy_failure()
    else:
        # yeniden yazım çıktı üretti (yazılsa da reddedilse de) -> strateji TEK KEZ kullanıldı
        progress.mark_strategy_changed()


def run_pipeline(
    project_brief: str,
    progress_callback=None,
    project_dir: str = None,
    max_retries: int = 3,
    resume_checkpoint: dict = None,
    start_from_role: str = None,
) -> dict:
    """
    5 Aşamalı Pipeline:
      1. Planlama
      2. Kod Üretimi
      3. Micro-Fix Döngüsü
      4. Escalation
      5. Dokümantasyon/Review

    Tüm adımlar log_store.py ile SQLite'a kaydedilir.
    resume_checkpoint: dict ise tamamlanan ajanlar atlanır, bağlam geri yüklenir.
    """
    output_dir = project_dir or get_output_dir()
    os.makedirs(output_dir, exist_ok=True)
    start_time = datetime.now()

    # Yeni veya devam eden koşu için fix_engine state'ini sıfırla
    fix_engine.reset_state()
    # Koşu bütçesi: tüm call_llm çağrıları (pipeline + fix_engine) ve süre için tek sayaç
    run_budget.start(
        max_calls=_cfg("max_llm_calls_per_run", 80),
        max_minutes=_cfg("max_run_minutes", 45),
    )
    set_edit_scope(None)

    # Git Guard başlat ve kirli çalışma ağacı kontrolü yap
    guard = GitGuard(project_dir=output_dir)
    guard.check_initial_dirty()

    agents = load_agents(enabled_only=True)
    if not agents:
        raise RuntimeError("Hic aktif agent yok! manage_agents.py ile agent ekleyin.")

    # Oturum bilgisi
    try:
        from session_manager import session_manager
        session_id = session_manager.current_session.session_id
        project_name = session_manager.current_session.title
    except Exception:
        session_id   = "unknown"
        project_name = project_brief[:30]

    # Log: pipeline başlat
    run_id = log_store.start_run(
        session_id=session_id,
        project_name=project_name,
        brief=project_brief,
        project_dir=output_dir,
    )

    # Full Otonomi
    policy = _compute_retry_policy(max_retries)
    is_full_autonomy = policy["is_full_autonomy"]
    max_retries      = policy["max_retries"]
    MAX_QA_RETRIES   = policy["qa_retry_limit"]

    is_optimize_mode = _detect_optimize_request(project_brief)
    if is_optimize_mode:
        logger.info("[OPTIMIZE MODU] Aktif — Profiling + Optimizer akisi etkinlesti.")

    mode_str = (f"Full Otonomi + {'Optimize' if is_optimize_mode else 'Standart'}"
                if is_full_autonomy
                else f"Maks {max_retries} Deneme")
    logger.info("Pipeline basliyor (%s). istek: %s", mode_str, project_brief[:80])

    context: dict[str, str] = {"project_brief": project_brief}
    _lang = project_language(output_dir, project_brief)
    if stack_rules(_lang):
        context["STACK_RULES"] = stack_rules(_lang)
        logger.info("Proje dili: %s (dil kuralları eklendi)", _lang)
    if is_optimize_mode:
        # Baslangicta sadece proje istegi metninden (brief) tahmini bir dil tespiti
        # yapilir. Mimari belge uretildikten sonra (asagida) daha guvenilir bir
        # tespitle bu talimat GUNCELLENIR (bkz. _build_optimize_mode_instruction).
        context["OPTIMIZE_MODE"] = _build_optimize_mode_instruction(
            _detect_project_language(project_brief)
        )

    all_files_written: list[str] = []
    queue = agents.copy()
    if not is_optimize_mode:
        # Optimizasyon modu açık değilse optimizer ajanını normal akıştan çıkar
        queue = [a for a in queue if a.role_type != "optimizer"]

    step  = 0
    retry_count = 0

    error_history:   list[str] = []
    stuck_hint_idx:  int = 0
    qa_fail_streak:  int = 0
    permission_stop = False         # kullanıcı izni reddetti -> döngü kurma
    dev_obs_fresh = False           # developer doğrulaması gözlendi; QA aynı durumu tekrar saymasın
    dev_stopped = False             # developer-adımı gözlemi "stop" dedi -> QA turu da döngü kurmaz
    budget_stop_reason = ""

    progress = ProgressTracker()
    progress.max_turns = MAX_QA_RETRIES
    progress_stalled = False        # ilerleme takibi döngüyü durdurdu -> partial
    progress_summary = ""
    patch_fail_counts: dict[str, int] = {}
    reset_write_failures()
    clear_full_file_only()

    failed_agents: list[str] = []   # LLM hatasıyla atlanan roller (tamamlandı sayılmaz)
    green_state: dict | None = None  # son doğrulama yeşilse {"passed": n, "res": sonuç}; değilse None
    ran_state: dict | None = None    # son doğrulamada testler çalıştı ve >0 geçtiyse (yeşil olmasa da)
    guard_rollbacks: list[str] = []  # geçen testleri bozduğu için geri alınan yazımlar (özet için)
    reverted_streak: dict[str, int] = {}  # rol -> art arda geri alınan tur sayısı (sıcaklık yükseltme)
    best_state: dict | None = None   # koşudaki en iyi test sonucu {"score", "snap", "res"} (sonda geri dönmek için)
    last_score: tuple | None = None  # son doğrulamanın skoru

    def _note_result(res):
        """Her doğrulamadan sonra: en çok geçen durumu anlık görüntü olarak sakla (test19: 9/1'e ulaştı,
        sonraki turlar 0/10'a düşürdü ve proje o halde teslim edildi)."""
        nonlocal best_state, last_score
        last_score = _result_score(res)
        if last_score is not None and last_score[0] > 0 and (best_state is None or last_score > best_state["score"]):
            best_state = {"score": last_score, "snap": _snapshot_project(output_dir), "res": res}
    fix_exhausted = False           # fix_engine döngü kırıcısı da başarısız oldu

    _optimizer_agent = next((a for a in agents if a.role_type == "optimizer"), None)

    # ── Resume: checkpoint'ten kaldığı yerden devam ─────────────────
    completed_roles: list[str] = []
    if resume_checkpoint:
        completed_roles = resume_checkpoint.get("completed_roles", [])
        retry_count     = resume_checkpoint.get("retry_count", 0)
        # Kaydedilmiş bağlamı geri yükle (prd, architecture, vb.)
        saved_ctx = resume_checkpoint.get("context", {})
        context.update(saved_ctx)
        run_id = resume_checkpoint.get("run_id", run_id)
        saved_queue = resume_checkpoint.get("queue_roles")
        if saved_queue is not None:
            # Kayıtlı kuyruk varsa (QA/optimizer ile yeniden kuyruğa alınmış tur dahil)
            # aynen geri yükle; completed_roles filtresi bu turları yanlışlıkla atlardı.
            by_role = {a.role_type: a for a in agents}
            queue = [by_role[r] for r in saved_queue if r in by_role]
        else:
            # Tamamlanan ajanları kuyruktan çıkar
            queue = [a for a in queue if a.role_type not in completed_roles]
        logger.info("[RESUME] Tamamlanan ajanlar atlaniyor: %s", completed_roles)
        logger.info("[RESUME] Devam: %s", [a.role_type for a in queue])

    # ── Belirli bir rolden başlatma (örn: doğrudan QA Test Mühendisi) ─────────
    if start_from_role:
        target_idx = next((i for i, a in enumerate(queue) if a.role_type == start_from_role), None)
        if target_idx is not None and target_idx > 0:
            skipped = queue[:target_idx]
            queue = queue[target_idx:]
            for sk in skipped:
                if sk.role_type not in completed_roles:
                    completed_roles.append(sk.role_type)
            logger.info("[START_FROM_ROLE] '%s' oncesi roller tamamlandi sayildi: %s", start_from_role, [a.role_type for a in skipped])

        # Mevcut hafıza/mimariyi context'e yükle
        from brain import read_brain
        brain_data = read_brain()
        if brain_data:
            if "brain" not in context:
                context["brain"] = brain_data

    # ── Başlangıç checkpoint ──────────────────────────────────────────
    _checkpoint_base = {
        "run_id":            run_id,
        "session_id":        session_id,
        "project_dir":       output_dir,
        "brief":             project_brief,
        "max_retries":       max_retries,
        "completed_roles":   completed_roles,
        "retry_count":       retry_count,
        "status":            "running",
        "file_write_status": "committed",
        "started_at":        start_time.isoformat(),
    }
    save_checkpoint(output_dir, {**_checkpoint_base, "context": {},
                                 "queue_roles": [a.role_type for a in queue]})

    while queue:
        _bx = run_budget.exceeded()
        if _bx:
            budget_stop_reason = _bx
            progress_stalled = True
            progress_summary = f"{_bx}; {progress.summary()}"
            print(f"\n  🛑 [BÜTÇE] {_bx}. Koşu durduruldu (partial).")
            logger.warning("[BUDGET] %s", _bx)
            break
        try:
            agent = queue.pop(0)
            step += 1
            total = step + len(queue)

            if progress_callback:
                progress_callback(step, total, agent, "start",
                                  {"role": agent.role_type, "model": agent.model, "retry_count": retry_count})

            # Adım başı: dosya yazımı öncesi 'pending' olarak kaydet
            _ctx_to_save = _ctx_for_checkpoint(context)
            save_checkpoint(output_dir, {
                **_checkpoint_base,
                "completed_roles":   completed_roles,
                "current_role":      agent.role_type,
                "retry_count":       retry_count,
                "status":            "running",
                "file_write_status": "pending",
                "queue_roles":       [agent.role_type] + [a.role_type for a in queue],
                "context":           _ctx_to_save,
            })

            t_prep_start = time.monotonic()
            current_files = list_output_files()
            repomap       = build_repomap(output_dir)
            context["repomap"] = repomap

            if agent.role_type == "qa_tester" and context.get("_qa_wf"):
                context["WRITE_FEEDBACK"] = context.pop("_qa_wf")
                context["_wf_owner"] = "qa_tester"
            # WRITE_FEEDBACK yalnızca onu üreten rolün kendi çıktısı hakkındadır: başka role ("SYSTEM FEEDBACK ON
            # YOUR LAST OUTPUT" başlığıyla) gösterilirse yanlış yönlendirir (bench b15 csvrapor: developer'ın
            # "tests/test_report.py REJECTED, do not output this file again" uyarısını QA kendine aldı, 9 tur
            # test dosyası yazmadı). Başka rolün turunda gizlenir, sonra geri konur.
            _hidden_wf = None
            if context.get("WRITE_FEEDBACK") and context.get("_wf_owner", "developer") != agent.role_type:
                _hidden_wf = context.pop("WRITE_FEEDBACK")
            user_prompt = build_agent_prompt(agent, context, current_files)
            if _hidden_wf is not None:
                context["WRITE_FEEDBACK"] = _hidden_wf
            prep_sec = round(time.monotonic() - t_prep_start, 2)

            if progress_callback:
                progress_callback(step, total, agent, "generating", {"prompt_len": len(user_prompt), "prep_sec": prep_sec})

            # Log: agent adımı başlat
            step_id = log_store.start_step(
                run_id=run_id,
                step_number=step,
                agent_id=agent.id,
                agent_name=agent.display_name,
                agent_role=agent.role_type,
                model=agent.model,
                prompt_chars=len(user_prompt),
                prompt_text=user_prompt,
                project_dir=output_dir,
            )

            step_start = time.monotonic()
            try:
                llm_retries = policy["llm_retries"]
                run_budget.charge()
                # Geri alınan rol düşük sıcaklıkta aynı değişikliği tekrar üretiyor: art arda geri almada
                # sıcaklık yükselir (Agentless: greedy sonra T=0.8 örnekler). Kabul edilen turda sıfırlanır.
                _rb_n = reverted_streak.get(agent.role_type, 0)
                raw = call_llm(
                    agent_name=agent.id,
                    system_prompt=agent.system_prompt,
                    user_prompt=user_prompt,
                    model=agent.model,
                    max_retries=llm_retries,
                    temperature=(None if _rb_n == 0 else 0.6 if _rb_n == 1 else 0.8),
                )
            except BudgetExceeded:
                # Bütçe doldu: ajan kuyruğa geri konur (/continue), döngü başında partial ile çıkılır.
                queue.insert(0, agent)
                continue
            except RuntimeError as exc:
                elapsed = time.monotonic() - step_start
                log_store.finish_step(step_id, "llm_error",
                                      response_chars=0, files_written=[],
                                      elapsed_sec=elapsed, full_output=str(exc),
                                      project_dir=output_dir)
                log_store.log_error(
                    run_id=run_id, step_id=step_id,
                    agent_name=agent.display_name, agent_model=agent.model,
                    error_type="llm", error_msg=str(exc),
                    project_dir=output_dir,
                )
                logger.error("[%s] LLM hatasi: %s", agent.display_name, exc)
                if progress_callback:
                    progress_callback(step, total, agent, "error", {"error": str(exc)})
                # Başarısız ajan tamamlandı sayılmaz; /continue tekrar dener ve koşu "partial" biter.
                failed_agents.append(agent.role_type)
                continue

            # Kod çıktılarını kaydet
            blocks  = extract_code_blocks(raw)
            reset_write_failures()
            _snap = _snapshot_project(output_dir) if (green_state or ran_state) else None
            written = _save_code_blocks(blocks, agent_name=agent.id, agent_role=agent.role_type)
            write_failures = get_write_failures()
            guard_res = None   # guard doğrulaması; dev/QA aşağıda aynı sonucu yeniden kullanır
            _rolled_back = False
            if _snap is not None and written:
                guard_res = _run_code_verification_tests(output_dir)
                _dropped = False
                if green_state:
                    _base = green_state
                    _bad, _newp = _is_regression(green_state["passed"], guard_res)
                else:
                    # Yeşil değil ama testler koşuyordu: tur testleri hiç çalışmaz hale getirdiyse geri al
                    # (test15: 6 geçen durumdan sonra QA import hatasına düşürdü, 4 tur orada takıldı)
                    _base = ran_state
                    _bad, _newp = _broke_test_run(guard_res), 0
                    # Mandal: developer/QA turu geçen test sayısını düşürürse geri al (bench b8: 4 projenin 4'ünde
                    # yeşile 1-2 test kala sonraki turlar geçenleri bozdu, ör. todoapi 10/11 -> 2/9). QA'nın geçen
                    # testleri yeniden yazması zaten engelli (brain._protect_passing_tests); düşüş = gerileme.
                    _gc = _counts_from_result(guard_res)
                    _dropped = (not _bad and agent.role_type in ("developer", "qa_tester") and _gc is not None
                                and _gc["passed"] < ran_state["passed"])
                    if _dropped:
                        _bad, _newp = True, _gc["passed"]
                if _bad:
                    # Taban sayının ölçüldüğü duruma dön (tur öncesine değil): aradaki guard dışı yazımlar
                    # (strateji değişimi vb.) kodu zaten bozmuşsa tur öncesi anlık görüntü bozuk durumdur
                    # (bench b18 sepet: 9 geçen taban, her geri alma 3-4 geçen koda döndü).
                    _restore_snapshot(output_dir, _base.get("snap") or _snap)
                    _msg = (f"↩ Geri alındı: {agent.display_name} geçen testleri bozdu "
                            f"({_base['passed']} geçen → {_newp})")
                    print(f"  {_msg}")
                    logger.warning("[GUARD] %s", _msg)
                    guard_rollbacks.append(f"{agent.role_type}: {_base['passed']} → {_newp}")
                    try:
                        from codebase_graph import codebase_graph
                        codebase_graph.invalidate_cache(output_dir)
                    except Exception:
                        pass
                    # Ajan hiçbir şey yazmamış gibi devam et
                    written = []
                    _rolled_back = True
                    reverted_streak[agent.role_type] = reverted_streak.get(agent.role_type, 0) + 1
                    # Ajana neden geri alındığını söyle: aynı hatayı tekrar üretmesin. STUCK_ALERT her rolün
                    # prompt'una girer ve yalnızca testler geçince temizlenir (last_test_error ise aşağıda ezilir).
                    if not green_state and _dropped:
                        context["STUCK_ALERT"] = (
                            f"YOUR PREVIOUS CHANGE WAS REVERTED: it made passing tests fail "
                            f"({_base['passed']} passing -> {_newp}). Keep the code those tests rely on and change "
                            f"ONLY what the still-failing test needs. Failures your change caused:\n"
                            + str(guard_res.get("error") or "")[:1500])
                    else:
                        context["STUCK_ALERT"] = (
                            f"YOUR PREVIOUS CHANGE WAS REVERTED: it made the test run fail before any test "
                            f"executed ({_base['passed']} tests were passing). Error it caused:\n"
                            + str(guard_res.get("error") or "")[:1500])
                    guard_res = _base["res"]
                else:
                    reverted_streak.pop(agent.role_type, None)
                    _gp = _green_passed(guard_res)
                    if _gp:
                        green_state = {"passed": _gp, "res": guard_res, "snap": _snapshot_project(output_dir)}
                    _rp = _ran_passed(guard_res)
                    ran_state = {"passed": _rp, "res": guard_res, "snap": _snapshot_project(output_dir)} if _rp else None
                    _note_result(guard_res)
            if not blocks and agent.role_type in _FILE_WRITING_ROLES:
                record_write_failure("", "no_code_blocks", "yanıtta dosya başlıklı kod bloğu yok")
            all_files_written.extend(written)
            if agent.role_type == "qa_tester":
                _qwf = build_write_feedback([f for f in write_failures if f["reason"] == "role_forbidden"], output_dir)
                if _qwf:
                    context["_qa_wf"] = _qwf
                    logger.warning("[%s] Rol kısıtı: %s", agent.display_name,
                                   "; ".join(f["file"] for f in write_failures if f["reason"] == "role_forbidden"))
            if agent.role_type == "developer":
                # Yama başarısızlıklarını say; aynı dosyada 2 kez -> yalnızca tam dosya modu
                for f in write_failures:
                    if f["reason"] in ("patch_not_found", "patch_ambiguous"):
                        patch_fail_counts[f["file"]] = patch_fail_counts.get(f["file"], 0) + 1
                        if patch_fail_counts[f["file"]] >= PATCH_FAIL_FULL_FILE_AT:
                            set_full_file_only([f["file"]])
                for w in written:
                    patch_fail_counts.pop(w, None)
                wf = build_write_feedback(write_failures, output_dir)
                if wf:
                    context["WRITE_FEEDBACK"] = wf
                    context["_wf_owner"] = "developer"
                    logger.warning("[%s] Yazma başarısız: %s", agent.display_name,
                                   "; ".join(f"{f['file']}:{f['reason']}" for f in write_failures))
                else:
                    context.pop("WRITE_FEEDBACK", None)
            if written:
                try:
                    from codebase_graph import codebase_graph
                    codebase_graph.invalidate_cache(output_dir)
                except Exception:
                    pass

            # ── DEV ajani: fiziksel test + Eksik Dosya Tespiti + Micro-Fix + Escalation ──
            test_results     = None
            has_physical_error = False

            if agent.role_type == "developer":
                if not written and not unchanged_writes and not _rolled_back:
                    # Dosya yazılmadıysa (hem ilk çalışmada hem retry'da):
                    no_file_err = context.get(
                        "last_test_error",
                        "CRITICAL ERROR: No files were saved! "
                        "The model failed to include a FILEPATH COMMENT like '# filepath: file.py' "
                        "or '// filepath: file.js' on the VERY FIRST line of each code block, "
                        "so the system could not identify or save the files. "
                        "In your next attempt, you MUST add the filepath comment on the FIRST line "
                        "of ALL code blocks."
                    )
                    if not any(f["reason"] != "no_code_blocks" for f in write_failures):
                        context["last_test_error"] = no_file_err
                    error_history.append(no_file_err)
                    _real = [f for f in write_failures if f["reason"] != "no_code_blocks"]
                    if _real:
                        logger.warning(
                            "[%s] Dosya yazilmadi (deneme=%d). Gerçek neden: %s",
                            agent.display_name, retry_count,
                            "; ".join(f"{f['file']}:{f['reason']} {f.get('detail', '')[:80]}" for f in _real),
                        )
                    else:
                        logger.warning(
                            "[%s] Dosya yazilmadi (deneme=%d). filepath yorumu eksik olmali.",
                            agent.display_name, retry_count,
                        )
                    if _check_stuck(error_history):
                        hint = _STUCK_HINTS[stuck_hint_idx % len(_STUCK_HINTS)]
                        stuck_hint_idx += 1
                        context["STUCK_ALERT"] = hint
                        error_history.clear()

                # Mimaride planlanan ancak henüz yazılmamış dosyaları kontrol et
                #
                # ÖNEMLİ: pf_clean bir dizin yolu içeriyorsa (örn. "app/snippets/page.tsx")
                # SADECE tam yol eşleşmesi veya o TAM YOLUN sonek olarak eşleşmesi kabul
                # edilir. Ters yönlü ("pf_clean.endswith('/' + cf)") eşleşme KASITLI
                # OLARAK KULLANILMAZ — aksi halde kökte alakasız bir "page.tsx" varken
                # sistem "app/snippets/page.tsx" de yazılmış zannedebilir (yanlış pozitif).
                # pf_clean'in hiç dizin bilgisi yoksa (bare filename), mimari metninde
                # zaten dizin bağlamı verilmemiş demektir; bu durumda tek bir gevşek
                # (sadece basename) eşleşmeye izin verilir.
                arch_text = context.get("architecture", "")
                planned_files = extract_planned_files_from_architecture(arch_text)
                missing_files = compute_missing_files(planned_files, list_output_files(), output_dir, for_developer=True)

                dev_loop_count = context.get("_dev_turn_count", 0) + 1
                context["_dev_turn_count"] = dev_loop_count
                MAX_DEV_TURNS = _cfg("max_dev_turns", 4)

                # Boş __init__.py dosyalarını LLM'e yazdırma: paket dizini varsa harness kendisi açar;
                # kökteki __init__.py düz yapıda gereksizdir (developer şablonu sarmalayıcı dizini yasaklar).
                missing_files = _materialize_init_files(missing_files, output_dir)

                # Developer hiç dosya yazmadıysa art arda boş tur açma: doğrulama/QA'ya geç
                if missing_files and written and dev_loop_count < MAX_DEV_TURNS:
                    # Eksik dosya turu yalnızca YENİ dosya açar; mevcut dosyaları baştan yazıp
                    # çalışan kodu bozmasın (test12: app.py 4 turda 4 kez yeniden yazıldı).
                    set_edit_scope([], allow_new=True)
                    context["_missing_scope"] = True
                    logger.info(
                        "[%s] Mimarideki %d eksik dosya tespit edildi, tamamlanıyor: %s",
                        agent.display_name, len(missing_files), missing_files
                    )
                    print(f"\n  📝 [DEV OTOMATIK TAMAMLAMA] Mimaride planlanan {len(missing_files)} eksik dosya yazılıyor: {missing_files[:3]}...")
                    missing_msg = (
                        f"{len(missing_files)} MISSING FILES PLANNED IN ARCHITECTURE BUT NOT YET WRITTEN:\n"
                        + "\n".join(f"- {f}" for f in missing_files)
                        + "\n\nTASK: Write ONLY these missing files, each complete. Existing files are locked "
                        + "in this turn; do not output them. Put the FILE header on the first line of each "
                        + "code block, with the comment syntax of the file's real extension "
                        + "('# FILE: pkg/mod.py', '// FILE: src/app.ts', '<!-- FILE: index.html -->', "
                        + "'/* FILE: styles.css */')."
                    )
                    context["MISSING_FILES"] = missing_msg
                    # Developer'ı sıranın başına tekrar ekle
                    queue.insert(0, agent)
                    if progress_callback:
                        progress_callback(step, total, agent, "missing_files", {"missing": missing_files})
                else:
                    context.pop("MISSING_FILES", None)
                    if context.pop("_missing_scope", None):
                        set_edit_scope(None)

                if written:
                    test_results = guard_res or _run_code_verification_tests(output_dir)
                    err_type = test_results.get("error_type") or "runtime"
                    _dev_obs_err = test_results.get("error")

                    if test_results.get("error"):
                        err_msg = test_results["error"]
                        logger.warning("[%s] Test Hatasi (%s): %s", agent.display_name, err_type, err_msg[:200])

                        # Log: test hatası — kesin error_type kullan
                        err_id = log_store.log_error(
                            run_id=run_id, step_id=step_id,
                            agent_name=agent.display_name, agent_model=agent.model,
                            error_type=err_type,
                            error_msg=err_msg,
                            file_path=test_results.get("file", ""),
                            project_dir=output_dir,
                        )

                        # ── MICRO-FIX SADECE SENTAKS VE IMPORT HATALARINDA ÇALIŞIR ──
                        # Test ve mantık hataları (pytest, assertion, runtime vb.) doğrudan QA -> Developer döngüsüne devredilir.
                        if err_type == "no_tests":
                            # Test yok/toplanamadı: uygulama kodu hatası değil; developer'a değil QA'ya gider.
                            _dev_obs_err = "__skip__"
                        elif err_type == "permission":
                            # Kullanıcı izni reddetti: bu eylem tekrarlanmaz, döngü kurulmaz.
                            permission_stop = True
                            context["last_test_error"] = err_msg
                            has_physical_error = True
                        elif err_type == "dependency":
                            # Bağımlılık kurulum hatası: uygulama koduna / micro-fix'e gitmez;
                            # yalnızca requirements.txt yeniden yazdırılır.
                            context["WRITE_FEEDBACK"] = build_dependency_feedback(output_dir, err_msg)
                            context["_wf_owner"] = "developer"
                            context["last_test_error"] = err_msg
                            has_physical_error = True
                        elif err_type in ("syntax", "import"):
                            target_fix_file = test_results.get("file") or (written[0] if written else "")
                            fixed, fix_written = fix_engine.repair(
                                error_log=err_msg,
                                target_file=target_fix_file,
                                output_dir=output_dir,
                                context=context,
                                run_id=run_id,
                                step_id=step_id,
                            )
                            all_files_written.extend(fix_written)
                            if not fixed and fix_engine.is_loop_broken:
                                # Döngü kırıcı son denemesi de başarısız: bu hata için tükendi.
                                fix_exhausted = True

                            if fixed or fix_written:
                                # Onarım dosya yazdı: GÜNCEL (onarım sonrası) hatayı kullan
                                post_test = _run_code_verification_tests(output_dir)
                                test_results = post_test
                                _dev_obs_err = post_test.get("error")
                                if not post_test.get("error"):
                                    print("  ✓ [MICRO-FIX] Sentaks/Import hatası cerrahi olarak giderildi!")
                                    test_results["resolved"] = True
                                    log_store.resolve_error(err_id, resolver="fix_engine")
                                    error_history.clear()
                                    qa_fail_streak = 0
                                    context.pop("last_test_error", None)
                                    context.pop("STUCK_ALERT", None)
                                else:
                                    context["last_test_error"] = post_test["error"]
                                    has_physical_error = True
                                    error_history.append(post_test["error"])
                                    if _check_stuck(error_history):
                                        hint = _STUCK_HINTS[stuck_hint_idx % len(_STUCK_HINTS)]
                                        stuck_hint_idx += 1
                                        context["STUCK_ALERT"] = hint
                                        error_history.clear()
                            else:
                                context["last_test_error"] = err_msg
                                has_physical_error = True
                        else:
                            # Mantık, test, timeout veya runtime hatalarında Micro-Fix çalıştırılmaz; hata QA/Developer döngüsüne devredilir
                            context["last_test_error"] = err_msg
                            has_physical_error = True
                    else:
                        # Test başarılı
                        error_history.clear()
                        qa_fail_streak = 0
                        context.pop("last_test_error", None)
                        context.pop("STUCK_ALERT", None)

                        if is_optimize_mode:
                            prof_log = _run_profiling_capture(output_dir)
                            if prof_log:
                                context["profiling_log"] = prof_log

                    # Testler geçse bile eksik mimari dosya varsa bu "ilerleme/çözüm" sayılmaz (QA ile aynı kural)
                    if _dev_obs_err is None and missing_files:
                        _dev_obs_err = "MISSING FILES: " + ", ".join(missing_files[:10])

                    # Yeşil = bitti: testler geçiyor ve eksik planlı dosya yok -> QA turu kuyruktan düşer
                    # (geçen testleri yeniden yazıp bozmasın); pipeline reviewer/docs'a ilerler.
                    _gp = _green_passed(test_results)
                    green_state = {"passed": _gp, "res": test_results, "snap": _snapshot_project(output_dir)} if _gp else None
                    _rp = _ran_passed(test_results)
                    ran_state = {"passed": _rp, "res": test_results, "snap": _snapshot_project(output_dir)} if _rp else None
                    _note_result(test_results)
                    if _gp and not missing_files:
                        _before = len(queue)
                        queue[:] = [a for a in queue if a.role_type != "qa_tester"]
                        if len(queue) != _before:
                            print(f"  ✅ Testler geçiyor ({_gp}); QA turu atlandı, sonraki role geçiliyor.")
                            logger.info("[GREEN] Dev doğrulaması yeşil (%d test); QA turu kuyruktan çıkarıldı.", _gp)

                    # Her doğrulama = bir gözlem (QA turu beklenmeden). no_tests gözlenmez.
                    if _dev_obs_err != "__skip__":
                        _cnt_src = test_results
                        progress.defer_emit = True
                        prog_dev = progress.observe(
                            _dev_obs_err,
                            counts=_counts_from_result(_cnt_src) if _dev_obs_err else None,
                            exhausted=bool(_dev_obs_err) and fix_engine.is_exhausted(_dev_obs_err),
                        )
                        _dev_act = prog_dev["action"]
                        _taken = "continue"
                        if _dev_act == "stop" and not permission_stop:
                            # QA-turu durdurmasıyla aynı: partial + özet, döngü kurulmaz
                            _taken = "stop"
                            dev_stopped = True
                            progress_stalled = True
                            progress_summary = progress.summary()
                            print(f"\n  🛑 [İLERLEME YOK] {progress.no_progress} tur ilerleme olmadı / hata takıldı. "
                                  f"Döngü durduruldu (partial): {progress_summary}")
                            logger.warning("[PROGRESS] Döngü durduruldu (developer adımı): %s", progress_summary)
                        elif (_dev_act == "strategy" and _dev_obs_err and test_results.get("error")
                              and not _dev_obs_err.startswith("MISSING FILES")):
                            _taken = "strategy"
                            _apply_strategy_change(progress, test_results["error"], output_dir, context,
                                                   all_files_written, patch_fail_counts, run_id, step_id)
                        progress.emit(prog_dev, _taken)
                        if _taken == "strategy":
                            prog_dev["action"] = "continue"   # QA aynı gözlemi yeniden kullanırsa strateji ikinci kez çalışmasın
                        dev_obs_fresh = True

            # Brain bölümü güncelle
            if agent.output_brain_section:
                write_brain_section(agent.output_brain_section, raw[:4000])

            context[agent.produces_output] = raw

            # Mimari belge yeni uretildiyse, OPTIMIZE_MODE talimatini artik cok
            # daha guvenilir olan mimari metnine (package.json, .tsx uzantilari,
            # framework isimleri vb. acikca gecer) gore YENIDEN tespit et.
            if agent.role_type == "software_architect" and is_optimize_mode:
                detected_lang = _detect_project_language(raw)
                context["OPTIMIZE_MODE"] = _build_optimize_mode_instruction(detected_lang)
                logger.info("[OPTIMIZE MODU] Mimariye gore dil tespiti: %s", detected_lang)

            # Log: adım tamamla
            elapsed_step = time.monotonic() - step_start
            log_store.finish_step(
                step_id=step_id,
                status="success" if not has_physical_error else "partial",
                response_chars=len(raw),
                files_written=written,
                elapsed_sec=elapsed_step,
                full_output=raw,
                project_dir=output_dir,
            )

            # Her adım tamamlandığında AUDIT_LOG.md dosyasını otomatik tazele (ayar açıksa)
            if getattr(settings, "auto_audit_log", True):
                try:
                    log_store.export_full_logs_md(project_dir=output_dir)
                except Exception:
                    pass

            # ── Checkpoint güncelle (her ajan sonrası atomik olarak committed yaz) ──
            if agent.role_type not in completed_roles:
                completed_roles.append(agent.role_type)
            _ctx_to_save = _ctx_for_checkpoint(context)
            save_ok = save_checkpoint(output_dir, {
                **_checkpoint_base,
                "completed_roles":   completed_roles,
                "current_role":      None,
                "retry_count":       retry_count,
                "status":            "running",
                "file_write_status": "committed",
                "queue_roles":       [a.role_type for a in queue],
                "context":           _ctx_to_save,
            })
            if not save_ok:
                logger.error("Checkpoint 'committed' olarak kaydedilemedi: %s", output_dir)
            else:
                # Adım başarılı olduğunda otomatik git checkpoint'i al
                guard.checkpoint(step_name=agent.display_name, agent_role=agent.role_type)

            # ── Optimizer ajani ──────────────────────────────────────────────────
            if agent.role_type == "optimizer":
                is_optimized = "STATUS: OPTIMIZED" in raw.upper()
                can_retry    = is_full_autonomy or (retry_count < max_retries)
                if is_optimized:
                    changelog_text = extract_changelog(raw)
                    elapsed_now    = (datetime.now() - start_time).total_seconds()
                    append_changelog(
                        title=f"Optimizasyon Tamamlandi: {project_brief[:50]}",
                        body=f"{changelog_text}\n\n_Sure: {elapsed_now:.1f}s_",
                    )
                    log_conversation(agent.display_name, agent.system_prompt, user_prompt, raw)
                    if progress_callback:
                        progress_callback(step, total, agent, "completed", {
                            "written": written, "raw_len": len(raw),
                            "test_results": test_results, "is_loop_triggered": False,
                            "retry_count": retry_count,
                            "elapsed_sec": round(elapsed_step, 1),
                        })
                    if not queue:
                        break
                elif can_retry and _optimizer_agent:
                    dev_agent = next((a for a in agents if a.role_type == "developer"), None)
                    if dev_agent:
                        retry_count += 1
                        queue.insert(0, _optimizer_agent)
                        queue.insert(0, dev_agent)
                        context["OPTIMIZER_FEEDBACK"] = (
                            f"## OPTIMIZER REPORT (Round {retry_count})\n{raw[:2000]}\n\n"
                            "Rewrite and optimize the code taking the optimization report above into account."
                        )

            # ── QA ajani ─────────────────────────────────────────────────────────────
            # KARAR pytest'ten gelir (QA metninden değil). Tek karar noktası: ProgressTracker.
            is_loop_triggered = False
            if agent.role_type == "qa_tester":
                context["_dev_turn_count"] = 0   # developer otomatik tamamlama sayacı QA turu başına sıfırlanır

                # QA sonrası gerçek fiziksel testleri çalıştır ve doğrula
                qa_test_run = guard_res or _run_code_verification_tests(output_dir)
                _qgp = _green_passed(qa_test_run)
                green_state = {"passed": _qgp, "res": qa_test_run, "snap": _snapshot_project(output_dir)} if _qgp else None
                _qrp = _ran_passed(qa_test_run)
                ran_state = {"passed": _qrp, "res": qa_test_run, "snap": _snapshot_project(output_dir)} if _qrp else None
                _note_result(qa_test_run)
                qa_err_type = qa_test_run.get("error_type") or ""
                has_real_crash = bool(qa_test_run.get("error"))
                test_results = qa_test_run
                if has_real_crash:
                    context["last_test_error"] = qa_test_run["error"]
                else:
                    context.pop("last_test_error", None)

                # Mimari eksik dosya kontrolü
                arch_text = context.get("architecture", "")
                planned_files = extract_planned_files_from_architecture(arch_text)
                missing_files = compute_missing_files(planned_files, list_output_files(), output_dir, for_developer=False)

                # Bu adımın GÜNCEL hatası (QA'nın metni değil)
                current_err_text = qa_test_run["error"] if has_real_crash else ""
                is_qa_failed = has_real_crash or bool(missing_files)
                if has_real_crash:
                    obs_err = current_err_text
                elif missing_files:
                    obs_err = "MISSING FILES: " + ", ".join(missing_files[:10])
                else:
                    obs_err = None

                # İlerleme gözlemi: developer doğrulaması aynı durumu zaten gözlediyse (QA dosya yazmadı) tekrar sayma
                _qa_emit = False
                _qa_taken = "continue"
                if dev_obs_fresh and not written and progress.last_result is not None:
                    prog = progress.last_result
                else:
                    progress.defer_emit = True
                    prog = progress.observe(
                        obs_err,
                        counts=_counts_from_result(qa_test_run) if has_real_crash else None,
                        exhausted=bool(obs_err) and fix_engine.is_exhausted(obs_err),
                    )
                    _qa_emit = True
                if dev_stopped and prog["action"] != "stop":
                    prog = {**prog, "action": "stop"}
                dev_obs_fresh = False
                _cnt = prog["counts"] or progress.last_counts
                _tot = (_cnt["passed"] + _cnt["failed"] + _cnt["errors"]) if _cnt else 0
                _pt = f"{_cnt['passed']}/{_tot}" if _cnt else "-"
                print(f"  🔁 Tur {retry_count + 1}/{MAX_QA_RETRIES} · ilerleme yok: {prog['no_progress']} · geçen test: {_pt}")

                stop_reason = ""
                can_retry = is_qa_failed
                if is_qa_failed:
                    if has_real_crash and fix_engine.is_exhausted(current_err_text):
                        fix_exhausted = True
                    if permission_stop or qa_err_type == "permission":
                        can_retry, stop_reason = False, "permission"
                        progress_stalled = True
                        progress_summary = "kullanıcı izni reddedildi; eylem tekrarlanmadı"
                    elif retry_count >= MAX_QA_RETRIES:
                        can_retry, stop_reason = False, "retry_cap"
                    elif prog["action"] == "stop":
                        can_retry, stop_reason = False, "progress"
                        progress_stalled = True
                        progress_summary = progress.summary()
                        print(f"\n  🛑 [İLERLEME YOK] {progress.no_progress} tur ilerleme olmadı / hata takıldı. "
                              f"Döngü durduruldu (partial): {progress_summary}")
                        logger.warning("[PROGRESS] Döngü durduruldu: %s", progress_summary)
                    elif prog["action"] == "strategy" and has_real_crash and qa_err_type != "no_tests":
                        _qa_taken = "strategy"
                        _apply_strategy_change(progress, qa_test_run["error"], output_dir, context,
                                               all_files_written, patch_fail_counts, run_id, step_id)
                if stop_reason == "progress":
                    _qa_taken = "stop"
                if _qa_emit:
                    progress.emit(prog, _qa_taken)

                if is_qa_failed and can_retry:
                    retry_count += 1
                    is_loop_triggered = True
                    qa_fail_streak += 1

                    dev_agent = next((a for a in agents if a.role_type == "developer"), None)
                    qa_agent  = next((a for a in agents if a.role_type == "qa_tester"),  None)

                    if dev_agent and qa_agent:
                        err_text = current_err_text
                        header = f"## QA TEST REPORT (Attempt {retry_count}/{MAX_QA_RETRIES})\n"
                        _dev_missing = [f for f in missing_files if not is_test_path(f)]
                        _only_test_missing = bool(missing_files) and not _dev_missing and not has_real_crash
                        if has_real_crash and qa_err_type == "no_tests":
                            # Test toplanamadı: sorun uygulama kodu değil; yalnızca QA test yazar/onarır.
                            queue.insert(0, qa_agent)
                            set_edit_scope(None)
                            feedback_msg = (
                                header + "The test runner collected NO tests. qa_tester: write real test files "
                                f"({_test_file_hint(output_dir)}) that import and exercise the application code.\n"
                                f"=== TEST OUTPUT ===\n{err_text[-1200:]}\n"
                            )
                        elif has_real_crash and _test_only_failure(err_text, output_dir):
                            # Hata yalnızca test dosyasında: QA düzeltir, developer turu harcanmaz.
                            from error_hints import append_hints
                            _tfiles = _test_only_failure(err_text, output_dir)
                            queue.insert(0, qa_agent)
                            set_edit_scope(None)
                            feedback_msg = (
                                header + "qa_tester: the failure is in YOUR test files ("
                                + ", ".join(_tfiles) + "); fix them (application code is not the problem):\n"
                                f"=== ERROR ===\n{append_hints(err_text)[-2500:]}\n"
                            )
                        elif has_real_crash and _overspecified_text_assertions(err_text, context.get("project_brief", "")):
                            # Test, isteğin belirtmediği bir mesaj metnini birebir arıyor: uygulama değil test yanlış
                            _txts = _overspecified_text_assertions(err_text, context.get("project_brief", ""))
                            queue.insert(0, qa_agent)
                            set_edit_scope(None)
                            feedback_msg = (
                                header + "qa_tester: the failing tests compare exact message text that the USER REQUEST "
                                "never specifies (" + ", ".join(repr(t) for t in _txts[:3]) + "). The application code is "
                                "fine. Change only those assertions: check the status code and that the error key/field "
                                "exists (e.g. `assert 'error' in data`), not the exact wording. Keep every passing test.\n"
                                f"=== FAILED TESTS ===\n{summarize_pytest_failures(err_text)[:1500]}\n"
                            )
                        elif _only_test_missing:
                            # Eksik olanlar yalnızca tests/ dosyaları: QA'nın işi, developer'a gitmez.
                            queue.insert(0, qa_agent)
                            set_edit_scope(None)
                            _adopted = adopt_stashed_tests(missing_files, output_dir) if retry_count >= 2 else []
                            if _adopted:
                                print(f"  🧩 Developer'ın test taslağı benimsendi: {', '.join(_adopted)}")
                                logger.info("[TESTS] developer test taslağı benimsendi: %s", _adopted)
                            _still = [f for f in missing_files if f not in _adopted]
                            feedback_msg = header + (
                                ("qa_tester: these planned test files are MISSING; write them FIRST, each as its own "
                                 "`# FILE:` block with real `def test_...` functions:\n"
                                 + "\n".join(f"- {f}" for f in _still) + "\n") if _still else "")
                            if _adopted:
                                feedback_msg += ("qa_tester: draft tests were added as " + ", ".join(_adopted)
                                                 + ". Keep that file; fix only tests that contradict the USER REQUEST.\n")
                            if (Path(output_dir) / "tests" / "conftest.py").exists():
                                feedback_msg += ("Do NOT write tests/conftest.py this turn. Put plain literal values "
                                                 "directly inside each test (no fixtures needed); 8-15 focused tests.\n")
                        else:
                            queue.insert(0, qa_agent)
                            queue.insert(0, dev_agent)
                            if has_real_crash and qa_err_type == "dependency":
                                feedback_msg = header + build_dependency_feedback(output_dir, err_text) + "\n"
                                set_edit_scope([dependency_manifest(output_dir)], allow_new=True)
                            else:
                                feedback_msg = header
                                if has_real_crash and laya_engine:
                                    feedback_msg += laya_engine.create_focused_retry_context(
                                        error_log=err_text,
                                        full_code_files=context.get("code_files", ""),
                                        project_dir=output_dir,
                                        retry_count=retry_count,
                                    ) + "\n"
                                    pinpoint = laya_engine.extract_pinpoint_diagnostic(err_text, project_dir=output_dir)
                                    if pinpoint.get("file"):
                                        print(f"  ⚡ [LAYA Karar Motoru] Odaklanmış Hata Konumu: {pinpoint['file']} (Satır {pinpoint['line']})")
                                # Yalnızca QA'nın "## Bulgular" bölümü + pytest başarısızlık özeti (ham QA çıktısı değil)
                                _fsum = summarize_pytest_failures(err_text) if has_real_crash else ""
                                if _fsum:
                                    feedback_msg += f"\n## FAILED TESTS (pytest)\n{_fsum}\n"
                                _find = extract_qa_findings(raw)
                                if _find:
                                    feedback_msg += f"\n## QA FINDINGS (Bulgular)\n{_find}\n"
                                # Developer kapsamı: yalnızca hatayla ilişkili mevcut dosyalar
                                if has_real_crash:
                                    _scope, _new_ok = compute_edit_scope(err_text, output_dir, bool(missing_files))
                                else:
                                    _scope, _new_ok = None, True
                                set_edit_scope(_scope, allow_new=_new_ok, new_dirs=scope_package_dirs(_scope))
                                if _scope:
                                    feedback_msg += (
                                        "\n## EDITABLE FILES (edits to any other existing file are rejected)\n"
                                        + "\n".join(f"- {f}" for f in _scope)
                                        + ("\n(New files are allowed because the error is a missing module/file.)\n" if _new_ok else "\n")
                                    )

                        if _dev_missing and not _only_test_missing:
                            feedback_msg += "\nMISSING FILES PLANNED IN ARCHITECTURE BUT NOT YET WRITTEN:\n" + "\n".join(f"- {f}" for f in _dev_missing) + "\n"
                        if "last_test_error" in context:
                            feedback_msg += f"\n## PHYSICAL TEST ERROR\n{context['last_test_error'][:1500]}\n"
                        try:
                            from error_hints import get_hints
                            for _h in get_hints(err_text):
                                feedback_msg += f"\n{_h}\n"
                        except Exception:
                            pass

                        if qa_fail_streak >= 2 and "STUCK_ALERT" not in context:
                            hint = _STUCK_HINTS[stuck_hint_idx % len(_STUCK_HINTS)]
                            stuck_hint_idx += 1
                            try:   # paket/sürüm/derleme hatası 2 turdur çözülmediyse internette ara
                                from stuck_search import search_block
                                hint += search_block(err_text)
                            except Exception:
                                pass
                            context["STUCK_ALERT"] = hint
                            qa_fail_streak = 0

                        if "STUCK_ALERT" in context:
                            feedback_msg += f"\n{context['STUCK_ALERT']}\n"

                        context["QA_FEEDBACK"] = feedback_msg

                        # Log: QA hatası
                        log_store.log_error(
                            run_id=run_id, step_id=step_id,
                            agent_name=agent.display_name, agent_model=agent.model,
                            error_type="qa_failed", error_msg=(current_err_text or obs_err or "")[:500],
                            retry_attempt=retry_count,
                            project_dir=output_dir,
                        )

                elif is_qa_failed:
                    set_edit_scope(None)
                    if stop_reason == "retry_cap":
                        print(f"\n  ⚠️  [DÖNGÜ SINIRI] Maksimum QA deneme sınırına ({MAX_QA_RETRIES}) ulaşıldı. Kalan sorunlar Reviewer'a aktarılıyor.")
                    elif stop_reason == "permission":
                        print("\n  ⚠️  [İZİN] Kullanıcı izni reddedildi; döngü kurulmadı. Kalan sorunlar Reviewer'a aktarılıyor.")
                    post_v = _run_code_verification_tests(output_dir)
                    if post_v.get("error"):
                        context["QA_FEEDBACK"] = (
                            f"## DİKKAT (REVIEWER İÇİN KRİTİK TEST HATASI):\n"
                            f"{post_v['error']}\n\n"
                            f"Lütfen yukarıdaki hatayı SEARCH/REPLACE blokları ile kesinlikle düzelt."
                        )
                    else:
                        context.pop("QA_FEEDBACK", None)
                    context.pop("last_test_error", None)

                else:
                    # QA Tamamen Başarılı (pytest geçti) — Hata bağlamını ve döngü bayraklarını temizle
                    context.pop("last_test_error", None)
                    context.pop("QA_FEEDBACK", None)
                    context.pop("STUCK_ALERT", None)
                    set_edit_scope(None)
                    qa_fail_streak = 0

            # Optimizer/QA kararından SONRA kuyruğu (yeniden kuyruğa alınan tur dahil) kalıcılaştır;
            # aksi halde /continue yeniden kuyruğa alınan Developer/QA turunu atlardı.
            if save_ok:
                save_checkpoint(output_dir, {
                    **_checkpoint_base,
                    "completed_roles":   completed_roles,
                    "current_role":      None,
                    "retry_count":       retry_count,
                    "status":            "running",
                    "file_write_status": "committed",
                    "queue_roles":       [a.role_type for a in queue],
                    "context":           _ctx_for_checkpoint(context),
                })

            # Changelog (son adım veya reviewer)
            is_last = (len(queue) == 0)
            if is_last or agent.role_type == "reviewer":
                changelog_text = extract_changelog(raw)
                elapsed = (datetime.now() - start_time).total_seconds()
                append_changelog(
                    title=f"Proje: {project_brief[:60]}",
                    body=f"{changelog_text}\n\n_Sure: {elapsed:.1f}s, {len(all_files_written)} dosya_",
                )

            log_conversation(agent.display_name, agent.system_prompt, user_prompt, raw)

            if progress_callback:
                progress_callback(step, total, agent, "completed", {
                    "written":           written,
                    "raw_len":           len(raw),
                    "test_results":      test_results,
                    "is_loop_triggered": is_loop_triggered,
                    "retry_count":       retry_count,
                    "elapsed_sec":       round(elapsed_step, 1),
                })

        except KeyboardInterrupt:
            # Checkpoint'i "interrupted" ve "pending" olarak kaydet ve çık
            _ctx_to_save = _ctx_for_checkpoint(context)
            save_checkpoint(output_dir, {
                **_checkpoint_base,
                "completed_roles":   completed_roles,
                "current_role":      agent.role_type if 'agent' in locals() else None,
                "retry_count":       retry_count,
                "status":            "interrupted",
                "file_write_status": "pending",
                "interrupted_at":    datetime.now().isoformat(),
                "queue_roles":       ([agent.role_type] if 'agent' in locals() else []) + [a.role_type for a in queue],
                "context":           _ctx_to_save,
            })
            log_store.finish_run(
                run_id=run_id, status="interrupted",
                total_agents=step, files_written=len(list_output_files()),
                elapsed_sec=(datetime.now() - start_time).total_seconds(),
                project_dir=output_dir,
            )
            raise  # chat.py'deki handler'a ilet

    # Pipeline tamamlandı — başarılıysa checkpoint temizle (partial/failed ise /continue için sakla)
    elapsed     = (datetime.now() - start_time).total_seconds()
    final_files = list_output_files()

    # Son durum koşudaki en iyi durumdan kötüyse en iyiye dön (yalnızca kod dosyaları; README vb. korunur)
    if best_state and last_score is not None and last_score < best_state["score"]:
        _restore_code_snapshot(output_dir, best_state["snap"])
        _bres = _run_code_verification_tests(output_dir)
        _bs = _result_score(_bres)
        _p, _neg = best_state["score"]
        _msg = (f"↩ En iyi duruma dönüldü: {_p} geçen / {-_neg} kalan "
                f"(son durum {last_score[0]} geçen / {-last_score[1]} kalan)")
        print(f"  {_msg}")
        logger.warning("[BEST] %s; yeniden doğrulama skoru=%s", _msg, _bs)
        progress_summary = f"{progress_summary} | {_msg}" if progress_summary else _msg
        if _green_passed(_bres):
            context.pop("last_test_error", None)

    # Son 1-3 başarısız test: hakemli, fonksiyon düzeyinde odaklı onarım (yalnızca gerilemesiz iyileşme tutulur)
    # Koşul gerçek test sonucuna bakar: QA döngüsü "ilerleme yok"/deneme sınırıyla bitince last_test_error
    # bağlamdan silinir ama testler hâlâ kırıktır (b27: 6 proje 1 test eksik bitti, onarım hiç koşmadı).
    _fr_base = None
    if not budget_stop_reason and any(is_test_path(f) for f in list_output_files()):
        _fr_base = _run_code_verification_tests(output_dir)
        if _fr_base.get("error"):
            context["last_test_error"] = _fr_base["error"]
    if "last_test_error" in context and _fr_base is not None and _fr_base.get("error"):
        from focused_repair import try_focused_repair
        _dev = next((a for a in agents if a.role_type == "developer"), None)
        _fr_res = try_focused_repair(output_dir, context.get("project_brief", "") or project_brief, _fr_base,
                                     model=_dev.model if _dev else None)
        if _fr_res is not None:
            _msg = "odaklı onarım: " + (f"{_fr_res.get('passed')} geçti" if _fr_res.get("error") else "tüm testler geçti")
            progress_summary = f"{progress_summary} | {_msg}" if progress_summary else _msg
        if _green_passed(_fr_res if _fr_res is not None else _fr_base):
            context.pop("last_test_error", None)
            progress_stalled = False
            fix_exhausted = False

    final_status = "success"
    if failed_agents and len(failed_agents) >= step:
        final_status = "failed"
    elif failed_agents or fix_exhausted or progress_stalled or "last_test_error" in context:
        final_status = "partial"

    if guard_rollbacks:
        _gs = "geri alınan yazımlar: " + "; ".join(guard_rollbacks)
        progress_summary = f"{progress_summary} | {_gs}" if progress_summary else _gs

    log_store.finish_run(
        run_id=run_id,
        status=final_status,
        total_agents=step,
        files_written=len(final_files),
        elapsed_sec=elapsed,
        project_dir=output_dir,
    )
    if final_status == "success":
        clear_checkpoint(output_dir)
    else:
        # Başarısız roller tamamlananlarda olmadığı için /continue onları tekrar çalıştırır.
        save_checkpoint(output_dir, {
            **_checkpoint_base,
            "completed_roles":   completed_roles,
            "current_role":      None,
            "retry_count":       retry_count,
            "status":            final_status,
            "file_write_status": "committed",
            "queue_roles":       list(failed_agents) + ([a.role_type for a in queue] if budget_stop_reason else []),
            "failed_agents":     list(failed_agents),
            "context":           _ctx_for_checkpoint(context),
        })

    run_budget.stop()
    set_edit_scope(None)
    return {
        "run_id":       run_id,
        "status":       final_status,
        "failed_agents": list(failed_agents),
        "files_written": final_files,
        "elapsed":       elapsed,
        "agents_run":    step,
        "project_dir":   output_dir,
        "progress_summary": progress_summary,
        "guard_rollbacks": list(guard_rollbacks),
        "llm_calls":    run_budget.calls,
    }
