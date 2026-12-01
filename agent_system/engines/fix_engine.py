"""
fix_engine.py — Modüler Hata Onarım ve Escalation Motoru

Cerrahi kod düzeltmeleri (Micro-Fix), geniş bağlamlı mimari onarımlar (Escalation) 
ve otomatik onarım döngülerini yönetir.
"""

from __future__ import annotations
import time
import logging
import re
import enum
import hashlib
import threading
from pathlib import Path
from typing import Optional

from config import (
    ESCALATION_MODEL,
    MICRO_FIX_MAX_TRIES,
)
from llm_client import call_llm
from brain import write_output_file, is_test_path, unchanged_writes, salvage_truncated_python, get_output_dir
from run_budget import run_budget
from codebase_graph import build_repomap
from code_parser import extract_code_blocks
from log_store import log_store
from test_runner import CodeVerifier, run_code_verification_tests
from git_guard import GitGuard

try:
    from laya_engine import laya_engine
except ImportError:
    try:
        from engines.laya_engine import laya_engine
    except ImportError:
        laya_engine = None

logger = logging.getLogger("fix_engine")


class FixStage(str, enum.Enum):
    """Hata onarım durum makinesi aşamaları."""
    MICRO_FIX = "MICRO_FIX"
    DEEP_REFACTOR = "DEEP_REFACTOR"
    LOOP_BREAKER = "LOOP_BREAKER"


def compute_error_signature(error_log: str) -> str:
    """
    Hata logunu normalleştirip kararlı bir SHA-256 imzası üretir.
    Geçici adresleri (0x7f...), zaman damgalarını ve geçici dosya yollarını temizler.
    """
    if not error_log:
        return hashlib.sha256(b"").hexdigest()

    # 1. Bellek adreslerini temizle (0x7f8a9b1c -> 0xADDR)
    normalized = re.sub(r"0x[0-9a-fA-F]+", "0xADDR", error_log)
    # 2. Tarih/saat damgalarını temizle
    normalized = re.sub(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?", "TIMESTAMP", normalized)
    # 3. Yollardaki geçici klasör isimlerini (/tmp/pytest-xxx/) normalize et
    normalized = re.sub(r"/tmp/[^/\s]+", "/tmp/DIR", normalized)
    # 4. Pytest ve terminal yürütme sürelerini ve yüzdelerini normalize et (in 0.20s, 1.45s vb.)
    normalized = re.sub(r"\bin \d+(?:\.\d+)?s\b", "in DURATION", normalized)
    normalized = re.sub(r"\b\d+(?:\.\d+)?s\b", "DURATION", normalized)
    normalized = re.sub(r"\b\d+(?:\.\d+)?ms\b", "DURATION", normalized)
    normalized = re.sub(r"\[\s*\d+%\s*\]", "[PERCENT]", normalized)
    # 5. Fazla boşlukları sadeleştir
    normalized = "\n".join(line.strip() for line in normalized.splitlines() if line.strip())

    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _save_code_blocks(
    blocks: list[dict],
    agent_name: str = "fix_engine",
    agent_role: Optional[str] = None,
    allow_paths=None,
) -> list[str]:
    """Kod bloklarını aktif proje klasörü altına kaydeder (agent_role verilirse rol kısıtı uygulanır)."""
    written = []
    for block in blocks:
        fname = block.get("filename")
        content = block.get("content", "")
        if fname and content.strip() and block.get("truncated") and fname.endswith(".py"):
            # Yanıt yarıda kesildi (çit kapanmadı): kesik dosya tam dosya sayılıp tanımları silmesin
            _p = Path(get_output_dir()) / fname
            _orig = _p.read_text(encoding="utf-8", errors="ignore") if _p.is_file() else None
            content = salvage_truncated_python(_orig, content)
            print(f"  ✂️  Kesik yanıt kurtarıldı: {fname} (yarım tanım atıldı, eksikler mevcut dosyadan geri eklendi)")
        if fname and content.strip():
            _n_unch = len(unchanged_writes)
            ok = write_output_file(fname, content, agent_name=agent_name,
                                   agent_role=agent_role, allow_paths=allow_paths)
            # İçerik değişmediyse (no-op) "yazıldı" sayılmaz
            if ok and len(unchanged_writes) == _n_unch:
                written.append(fname)
    return written


_FALLBACK_SKIP_DIRS = {".venv", "venv", "node_modules", "__pycache__", ".git", ".myfcli"}


def _resolve_unique_file(output_dir: str, file_path: str) -> Optional[Path]:
    """
    file_path diskte yoksa basename ile arar; SADECE tam olarak 1 eşleşme varsa döner.
    0 veya >1 eşleşmede (örn. birden fazla __init__.py / models.py) None döner —
    yanlış dosyayı yamalamaktansa net şekilde başarısız olunur.
    """
    root = Path(output_dir)
    matches = [
        m for m in root.rglob(Path(file_path).name)
        if m.is_file() and not (set(m.relative_to(root).parts[:-1]) & _FALLBACK_SKIP_DIRS)
    ]
    if len(matches) == 1:
        return matches[0]
    logger.error(
        "[MICRO-FIX] '%s' diskte bulunamadı; basename eşleşmesi %d sonuç verdi (tek eşleşme gerekir): %s",
        file_path, len(matches), [str(m.relative_to(root)) for m in matches[:5]],
    )
    return None


_FRAME_RE = re.compile(
    r'File "([^"]+)", line \d+'
    r'|(?<![\w/.\\-])((?:[\w.\-]+/)*[\w.\-]+\.(?:py|ts|tsx|js|jsx)):\d+'
)
_NON_PROJECT_PARTS = {".venv", "venv", "site-packages", "node_modules", "__pycache__", ".git"}


def traceback_files(error_log: str, output_dir: str) -> list[str]:
    """Hata metnindeki PROJE İÇİ mevcut dosya yolları (traceback sırasıyla; sonuncu en içteki çerçeve)."""
    root = Path(output_dir).resolve()
    found: list[str] = []
    for m in _FRAME_RE.finditer(error_log or ""):
        raw = m.group(1) or m.group(2)
        try:
            pth = Path(raw)
            rel = pth.resolve().relative_to(root) if pth.is_absolute() else Path(raw)
        except (ValueError, OSError):
            continue
        if set(rel.parts) & _NON_PROJECT_PARTS:
            continue
        try:
            if not (root / rel).is_file():
                continue
        except OSError:
            continue
        posix = rel.as_posix()
        if posix not in found:
            found.append(posix)
    return found


def fixable_test_files(error_log: str, output_dir: str) -> set:
    """
    DAR istisna: fix_engine test dosyasına yalnızca hata import/sentaks hatasıysa VE en içteki
    proje çerçevesi o test dosyasındaysa dokunabilir. Aksi halde boş küme.
    """
    log = error_log or ""
    # Statik kontrol: bulguların HEPSİ test dosyasındaysa o test dosyaları
    if "[STATIC-IMPORT-CHECK]" in log:
        files = re.findall(r"^- \[[a-z_]+\] ([^:\s]+):\d+", log, re.M)
        return set(files) if files and all(is_test_path(f) for f in files) else set()
    # "fixture 'client' not found" her zaman test tarafının eksiği (fixture conftest'te tanımlanır)
    if re.search(r"fixture '[^']+' not found", log):
        out = set()
        root = Path(output_dir)
        for f in re.findall(r"^\s*file (\S+?\.py), line \d+", log, re.M):
            try:
                rel = Path(f).resolve().relative_to(root.resolve()).as_posix()
            except (ValueError, OSError):
                rel = f.replace("\\", "/")
            if is_test_path(rel):
                out.add(rel)
        if out:
            conf = sorted({str(Path(r).parent / "conftest.py").replace("\\", "/") for r in out})
            out.update(c for c in conf if (root / c).exists() or c == "tests/conftest.py")
        return out
    if not re.search(r"SyntaxError|IndentationError|ImportError|ModuleNotFoundError", log):
        return set()
    frames = traceback_files(log, output_dir)
    if frames and is_test_path(frames[-1]):
        return {frames[-1]}
    return set()


def _stack_flags(output_dir: str, extra_text: str = "") -> dict:
    """Projenin Flask / SQLAlchemy kullanıp kullanmadığı (bağımlılık dosyaları + .py başlıkları + ek metin)."""
    blob = (extra_text or "").lower()
    root = Path(output_dir)
    for name in ("requirements.txt", "pyproject.toml", "setup.py", "Pipfile"):
        try:
            blob += "\n" + (root / name).read_text(encoding="utf-8", errors="ignore")[:5000].lower()
        except OSError:
            pass
    try:
        n = 0
        for f in root.rglob("*.py"):
            if set(f.relative_to(root).parts[:-1]) & _FALLBACK_SKIP_DIRS:
                continue
            try:
                blob += "\n" + f.read_text(encoding="utf-8", errors="ignore")[:3000].lower()
            except OSError:
                continue
            n += 1
            if n >= 60:
                break
    except OSError:
        pass
    return {
        "flask": bool(re.search(r"\bflask\b", blob)),
        "sqlalchemy": bool(re.search(r"\bsqlalchemy\b", blob)),
    }


class MicroFixEngine:
    """Tek bir dosyadaki sentaks/runtime hatasını hızlıca ve cerrahi olarak düzeltir."""

    @classmethod
    def run(
        cls,
        error_log: str,
        file_path: str,
        output_dir: str,
        model: str,
        max_tries: int,
        run_id: str,
        step_id: str,
        laya_diagnosis: Optional[dict] = None,
        allow_test_paths=None,
    ) -> bool:
        full_path = Path(output_dir) / file_path if file_path else None
        if full_path and not full_path.exists() and file_path:
            resolved = _resolve_unique_file(output_dir, file_path)
            if resolved is None:
                return False
            full_path = resolved
            file_path = str(full_path.relative_to(output_dir)).replace("\\", "/")

        file_content = ""
        if full_path and full_path.exists():
            try:
                file_content = full_path.read_text(encoding="utf-8", errors="ignore")
            except Exception as exc:
                logger.warning("[MICRO-FIX] Dosya okunamadı (%s): %s", full_path, exc)

        diag_hint = ""
        if laya_diagnosis:
            cat = laya_diagnosis.get("category", "")
            act = laya_diagnosis.get("suggested_action", "")
            diag_hint = f"## FAST DIAGNOSTIC (LAYA Karar Motoru)\n- Category: {cat}\n- Suggested Action: {act}\n\n"

        # Flask/SQLAlchemy kuralları yalnızca proje gerçekten bu yığını kullanıyorsa eklenir
        stack = _stack_flags(output_dir, error_log)
        rules = [
            "CONTRACT PRESERVATION: Never delete, empty, or hollow out existing working classes/methods. Preserve existing functionality and append or integrate missing symbols.",
            "TECH STACK DISCIPLINE: Adhere strictly to the existing libraries and tech stack. Never import unrequested external frameworks or ORMs when standard libraries are used.",
            "NO PLACEHOLDERS: Never write empty `pass` implementations, TODO comments, or functions containing only comments. Every function must have real executable statements to prevent IndentationError.",
        ]
        if stack["sqlalchemy"]:
            rules.append(
                "SQLALCHEMY SINGLETON RULE: NEVER create a new `db = SQLAlchemy()` inside model files. "
                "There must be exactly ONE shared `db = SQLAlchemy()` in the project (typically `app/db.py` or `app/__init__.py`); "
                "model files must IMPORT it (`from app.db import db`)."
            )
        if stack["flask"] and stack["sqlalchemy"]:
            rules.append(
                "FLASK APP CONTEXT: SQLAlchemy operations (`db.session`, `db.create_all()`) require an active Flask application context. "
                "If fixing test files, ensure they call `create_app()` and push an app_context before any db operation."
            )
        if stack["flask"]:
            rules.append(
                "FLASK BLUEPRINT CONTRACT: In Flask route modules use a Blueprint (`api_bp = Blueprint('api', __name__)`); "
                "NEVER do `app = Flask(__name__)` inside route files."
            )
            rules.append(
                "NO EXTERNAL HTTP REQUESTS IN TESTS: use the Flask test client (`client.get(...)`), never `requests.get('http://localhost:5000')`."
            )
        rules_txt = "\n".join(f"{i}. {r}" for i, r in enumerate(rules, 1))
        system_prompt = (
            "You are an expert code repair specialist.\n"
            "You will be given an error log and the problematic file.\n"
            "Fix the error SURGICALLY with minimal changes.\n"
            "The file already exists, so do NOT rewrite it: send ONLY the function(s)/class(es) you change, each "
            "complete, plus any new import lines; the harness merges them by name and keeps the rest of the file "
            "(SEARCH/REPLACE blocks are also accepted; send the complete file only if the error log asks for it):\n"
            "```python\n# FILE: " + (file_path or "file.py") + "\n"
            "def the_function_you_fixed(...):\n    ...fixed body...\n```\n"
            "REPAIR RULES:\n" + rules_txt + "\n"
            "Write application code only; test files are not yours to edit unless the error is an import/syntax error inside that test file.\n"
            "OUTPUT LANGUAGE: If you include explanations, write them in fluent Turkish."
        )

        _FILE_LIMIT = 8000

        for attempt in range(1, max_tries + 1):
            micro_step_id = log_store.start_step(
                run_id=run_id,
                step_number=0,
                agent_id="micro-fix",
                agent_name=f"Micro-Fix #{attempt}",
                agent_role="micro_fix",
                model=model,
                prompt_chars=len(error_log) + len(file_content),
            )

            trunc_note = ""
            if len(file_content) > _FILE_LIMIT:
                trunc_note = (
                    f"(NOTE: file truncated, showing the first {_FILE_LIMIT} of {len(file_content)} characters. "
                    "SEARCH blocks must match text inside the shown part.)\n"
                )
            user_prompt = (
                f"## ERROR LOG\n{error_log}\n\n"
                f"{diag_hint}"
                f"## PROBLEMATIC FILE: {file_path}\n{trunc_note}```python\n# FILE: {file_path}\n"
                f"{file_content[:_FILE_LIMIT]}\n```\n\n"
                "Surgically fix the error: send only the changed function(s)/class(es) of this file."
            )

            t0 = time.monotonic()
            try:
                run_budget.charge()
                raw = call_llm(
                    agent_name="micro_fix",
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    model=model,
                    max_retries=2,
                )
                elapsed = time.monotonic() - t0

                blocks = extract_code_blocks(raw)
                written = _save_code_blocks(blocks, agent_name="micro_fix", agent_role="micro_fix",
                                            allow_paths=allow_test_paths)

                log_store.finish_step(
                    step_id=micro_step_id,
                    status="success" if written else "no_output",
                    response_chars=len(raw),
                    files_written=written,
                    elapsed_sec=elapsed,
                    full_output=raw,
                    project_dir=output_dir,
                )

                if written:
                    test = run_code_verification_tests(output_dir)
                    if not test.get("error"):
                        logger.info("[MICRO-FIX #%d] Hata cozuldu: %s", attempt, file_path)
                        err_id = log_store.log_error(
                            run_id=run_id,
                            step_id=step_id,
                            agent_name="Micro-Fix",
                            agent_model=model,
                            error_type="micro_fix",
                            error_msg=error_log[:500],
                            file_path=file_path,
                            retry_attempt=attempt,
                        )
                        log_store.resolve_error(err_id, resolver="micro_fix")
                        return True
                    else:
                        error_log = test["error"]
                        logger.warning("[MICRO-FIX #%d] Test gecmedi, sonraki deneme...", attempt)
                else:
                    logger.warning("[MICRO-FIX #%d] Kod blogu uretilmedi.", attempt)

            except Exception as exc:
                elapsed = time.monotonic() - t0
                log_store.finish_step(
                    micro_step_id,
                    "llm_error",
                    response_chars=0,
                    files_written=[],
                    elapsed_sec=elapsed,
                    full_output=str(exc),
                    project_dir=output_dir,
                )
                log_store.log_error(
                    run_id=run_id,
                    step_id=step_id,
                    agent_name="Micro-Fix",
                    agent_model=model,
                    error_type="llm",
                    error_msg=str(exc),
                    file_path=file_path,
                    retry_attempt=attempt,
                )
                logger.error("[MICRO-FIX #%d] LLM hatasi: %s", attempt, exc)

        return False


class EscalationEngine:
    """Geniş bağlamı ve codebase grafiğini okur, refactoring yapar, hatayı kökten düzeltir."""

    @classmethod
    def run(
        cls,
        error_log: str,
        output_dir: str,
        model: str,
        context: dict,
        run_id: str,
        step_id: str,
        full_file: bool = False,
        allow_test_paths=None,
    ) -> tuple[str, list[str]]:
        repomap = build_repomap(output_dir)
        stack = _stack_flags(output_dir, (context or {}).get("project_brief", "") + "\n" + error_log)

        if full_file:
            edit_rule = ("Edit mode: provide the COMPLETE, WORKING file under # FILE: path/to/file.py. "
                         "Do NOT use SEARCH/REPLACE in this attempt.")
        else:
            edit_rule = ("Edit mode: " + 'For an EXISTING file send ONLY the functions/classes you change (each complete, plus any new import lines) under its # FILE: header; the harness merges them by name and keeps every other function untouched. Do not re-send unchanged code. (SEARCH/REPLACE blocks are also accepted.)' + " Give the complete file only for a NEW file "
                         "or when the error text explicitly asks for the full file.")
        rules = [
            "Strictly adhere to the existing project file tree and package structure.",
            "NEVER invent a different directory hierarchy (e.g. inventing 'src/' or placing files at root when packages exist).",
            edit_rule,
            "Every file block MUST begin with # FILE: (or // FILE:, <!-- FILE:, etc.).",
            "CONTRACT PRESERVATION: When adding missing classes, models, or functions to an existing file, NEVER delete or overwrite existing classes/methods. Retain all existing code and integrate the missing symbols.",
            "TECH STACK DISCIPLINE: Respect the project's chosen technologies. NEVER introduce unrequested third-party libraries or ORMs when the project uses the standard library.",
            "COMPLETE IMPLEMENTATION: Every function or method MUST contain real executable statements. NEVER leave a body empty or containing only comments (IndentationError); no empty stub classes (`pass`) or TODO placeholders.",
            "NO BINARY OR DB FILES: Never output .db/.sqlite files. Create tables in code via `CREATE TABLE IF NOT EXISTS`.",
            "SQLITE TESTING: Do NOT use `:memory:` across independent connections; use a temporary file or share a single connection.",
            "EXISTING MODULE REUSE: NEVER define entity models inside service files when a models module already exists. Import from where the model ACTUALLY lives per the Codebase Graph (single file or package submodule).",
            "DIRECTORY PLURALITY: NEVER invent plural/singular variants of existing directories (repositories/ vs repository/). Check the Codebase Graph.",
            "DATACLASS FIELD ORDERING: in `@dataclass` classes, non-default fields MUST come before fields with defaults.",
            "ROLE SCOPE: Fix application code. Do not edit test files unless the error is an import/syntax error inside that test file.",
        ]
        if stack["sqlalchemy"]:
            rules.append(
                "SQLALCHEMY SINGLETON RULE: NEVER create `db = SQLAlchemy()` inside model files. Keep exactly ONE shared instance "
                "(typically `app/db.py` or `app/__init__.py`) and import it in models. Duplicating it causes 'Table already defined' errors."
            )
            rules.append(
                "TRACEBACK LOCALIZATION: when the traceback passes through flask_sqlalchemy or sqlalchemy/orm, the root cause is usually "
                "the last user-code frame before the library call (your model definition)."
            )
        if stack["flask"] and stack["sqlalchemy"]:
            rules.append(
                "FLASK APP CONTEXT IN TESTS: db.session / db.create_all need a pushed app context: create_app(...) then app.app_context() in setUp/fixture."
            )
        if stack["flask"]:
            rules.append(
                "FLASK BLUEPRINT CONTRACT: route modules define a Blueprint and are registered with app.register_blueprint(bp). "
                "NEVER create `app = Flask(__name__)` inside route modules."
            )
            rules.append(
                "NO EXTERNAL HTTP REQUESTS IN TESTS: use Flask's test client, never requests.get('http://localhost:5000')."
            )
        rules_txt = "\n".join(f"{i}. {r}" for i, r in enumerate(rules, 1))
        system_prompt = (
            "You are a senior software architect and debugging specialist.\n"
            "You will be provided with an error log or code defect.\n\n"
            "STRICT RULES:\n" + rules_txt + "\n"
            "OUTPUT LANGUAGE: Always provide explanations and summaries to the user in fluent Turkish."
        )

        # Fix Hafızası: Önceki başarısız denemeleri prompt'a ekle
        # Bu sayede LLM aynı hatalı pattern'ı tekrar üretmez.
        failed_attempts = context.get("failed_fix_attempts", [])
        failed_attempts_block = ""
        if failed_attempts:
            attempts_summary = "\n".join([
                f"  - Deneme {i + 1}: [{a.get('strategy', '?')}] -> BASARISIZ: {str(a.get('error', ''))[:250]}"
                for i, a in enumerate(failed_attempts[-5:])
            ])
            failed_attempts_block = (
                f"\n\nPREVIOUS FAILED REPAIR ATTEMPTS ({len(failed_attempts)}) - DO NOT REPEAT THEM:\n"
                f"{attempts_summary}"
            )

        uncertainty_note = (
            "\n\nNOTE: The automated error classifier had LOW CONFIDENCE on this error's category. "
            "Do not anchor on any single guessed category — read the raw error log and codebase graph "
            "yourself and diagnose the actual root cause from first principles."
            if context.get("laya_uncertain") else ""
        )

        user_prompt = (
            f"## ERROR / REPAIR REQUEST\n{error_log}\n\n"
            f"## CODEBASE GRAPH & REPO MAP\n{repomap[:4000]}\n\n"
            f"## PROJECT BRIEF\n{context.get('project_brief', '')[:500]}"
            f"{failed_attempts_block}"
            f"{uncertainty_note}\n\n"
            "Resolve this issue at its root cause. "
            + ("Output COMPLETE files." if full_file
               else "For existing files send only the changed functions/classes (merged by name) or SEARCH/REPLACE; complete files only for new files.")
        )

        esc_step_id = log_store.start_step(
            run_id=run_id,
            step_number=0,
            agent_id="fix_engine",
            agent_name="Fix Engine (Onarım)",
            agent_role="fix_engine",
            model=model,
            prompt_chars=len(user_prompt),
            prompt_text=user_prompt,
        )

        t0 = time.monotonic()
        try:
            run_budget.charge()
            raw = call_llm(
                agent_name="fix_engine",
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                model=model,
                max_retries=3,
            )
            elapsed = time.monotonic() - t0

            blocks = extract_code_blocks(raw)
            written = _save_code_blocks(blocks, agent_name="fix_engine", agent_role="fix_engine",
                                        allow_paths=allow_test_paths)

            log_store.finish_step(
                step_id=esc_step_id,
                status="success" if written else "no_output",
                response_chars=len(raw),
                files_written=written,
                elapsed_sec=elapsed,
                full_output=raw,
                project_dir=output_dir,
            )
            return raw, written

        except Exception as exc:
            elapsed = time.monotonic() - t0
            log_store.finish_step(
                esc_step_id,
                "llm_error",
                response_chars=0,
                files_written=[],
                elapsed_sec=elapsed,
                full_output=str(exc),
                project_dir=output_dir,
            )
            log_store.log_error(
                run_id=run_id,
                step_id=step_id,
                agent_name="Fix Engine",
                agent_model=model,
                error_type="llm",
                error_msg=str(exc),
            )
            return "", []


class MicroFix:
    """Fix sınıfının alt bileşeni (Sub-fixer)."""

    def __init__(self, parent_fix: "Fix", model: Optional[str] = None, max_tries: int = MICRO_FIX_MAX_TRIES):
        self.parent = parent_fix
        self._model = model
        self.max_tries = max_tries

    def _effective_tries(self) -> int:
        """Onarım başına micro-fix denemesi: ayar (varsayılan 2) ile üst sınırlı; ardından TEK escalation."""
        try:
            from settings import settings
            cap = int(getattr(settings, "micro_fix_tries_per_repair", 2))
        except Exception:
            cap = 2
        return max(1, min(self.max_tries, cap))

    @property
    def model(self) -> str:
        return self._model or self.parent.model

    def run(
        self,
        error_log: str,
        file_path: str,
        output_dir: str,
        run_id: str,
        step_id: str,
        laya_diagnosis: Optional[dict] = None,
        allow_test_paths=None,
    ) -> bool:
        model_name = self.model.split("/")[-1]
        print(f"\n  ⚡ [FIX::Micro] Hata onarımı ({file_path}) -> Model: {model_name}")
        return MicroFixEngine.run(
            error_log=error_log,
            file_path=file_path,
            output_dir=output_dir,
            model=self.model,
            max_tries=self._effective_tries(),
            run_id=run_id,
            step_id=step_id,
            laya_diagnosis=laya_diagnosis,
            allow_test_paths=allow_test_paths,
        )


class Fix:
    """
    Tek Yönlü Hata Onarım ve State Machine Motoru (One-Way Escalation State Machine).
    Aşamalar: MICRO_FIX -> DEEP_REFACTOR -> LOOP_BREAKER.

    Özellikler:
      - Tek yönlü geçiş kuralı: Bir hata veya dosya için kademe yükseltildiğinde asla geri düşmez.
      - Hata İmzası Takibi (SHA-256):
          - Aynı hata 2. kez görülürse -> Otomatik DEEP_REFACTOR'a yükseltilir (Micro-Fix atlanır).
          - Aynı hata 3. kez görülürse -> LOOP_BREAKER devreye girer (Pipeline durdurulur / döngü kırılır).
      - Laya Karar Desteği: Hata teşhisi (Karar Motoru, ~30ms) ile akıllı mikro-onarım ve döngü riski puanlaması.
      - Thread-Safe: Singleton state, threading.Lock ile eşzamanlı subagent çağrılarına karşı korunur.
    """

    def __init__(self, model: Optional[str] = None, micro_model: Optional[str] = None):
        self.model = model or ESCALATION_MODEL
        self.micro = MicroFix(parent_fix=self, model=micro_model)
        self._lock = threading.Lock()
        self._error_counts: dict[str, int] = {}
        self._file_stages: dict[str, FixStage] = {}
        self._last_loop_broken = False
        self._exhausted_sigs: set[str] = set()

    @property
    def is_loop_broken(self) -> bool:
        return getattr(self, "_last_loop_broken", False)

    def reset_state(self) -> None:
        """Yeni bir pipeline veya test koşusunda durum hafızasını sıfırlar."""
        with self._lock:
            self._error_counts.clear()
            self._file_stages.clear()
            self._last_loop_broken = False
            self._exhausted_sigs.clear()

    def is_exhausted(self, error_log: str) -> bool:
        """Bu hata imzası için döngü kırıcının son denemesi de başarısız oldu mu?"""
        return compute_error_signature(error_log) in self._exhausted_sigs

    def get_stage_for(self, target_file: str, error_signature: str) -> FixStage:
        """
        Dosya ve hata imzasına göre çalıştırılması gereken geçerli onarım aşamasını hesaplar.
        """
        with self._lock:
            count = self._error_counts.get(error_signature, 0) + 1
            self._error_counts[error_signature] = count

            prev_stage = self._file_stages.get(target_file, FixStage.MICRO_FIX)

            if count >= 3:
                calc_stage = FixStage.LOOP_BREAKER
            elif count == 2:
                calc_stage = FixStage.DEEP_REFACTOR
            else:
                calc_stage = FixStage.MICRO_FIX

            stage_order = {FixStage.MICRO_FIX: 1, FixStage.DEEP_REFACTOR: 2, FixStage.LOOP_BREAKER: 3}
            # Dosya seviyesinde tek yönlü tırmanma:
            # SADECE aynı hata veya tırmanmış dosya için geçerli, ancak LOOP_BREAKER SADECE count >= 3 durumunda tetiklenir!
            if prev_stage == FixStage.LOOP_BREAKER and count < 3:
                effective_stage = FixStage.DEEP_REFACTOR
            elif stage_order[prev_stage] > stage_order[calc_stage]:
                effective_stage = prev_stage
            else:
                effective_stage = calc_stage

            self._file_stages[target_file] = effective_stage
            return effective_stage

    def reset_on_success(self, target_file: Optional[str] = None, error_signature: Optional[str] = None) -> None:
        """
        Bir onarım başarılı olduğunda dosyanın stage cezasını ve hata sayacını temizler.
        Böylece gelecekte o dosyada çıkacak yeni/farklı hatalar yeniden MICRO_FIX'ten başlar.
        """
        with self._lock:
            if target_file and target_file in self._file_stages:
                del self._file_stages[target_file]
            if error_signature and error_signature in self._error_counts:
                del self._error_counts[error_signature]

    def last_resort_rewrite(
        self,
        error_log: str,
        target_file: str,
        output_dir: str,
        context: dict,
        run_id: str,
        step_id: str,
    ) -> list[str]:
        """
        İlerleme takibi strateji değişimi: hedef dosyayı güncel içeriği ve TAM hata ile
        sıfırdan bütüncül yeniden yazdırır (yama yok). Yazılan dosyaları döner.
        """
        current = ""
        if target_file:
            try:
                current = (Path(output_dir) / target_file).read_text(encoding="utf-8", errors="ignore")[:6000]
            except OSError:
                current = ""
        log = (
            "STRATEGY CHANGE: many repair turns made NO progress. Do NOT send SEARCH/REPLACE. "
            f"Rewrite the COMPLETE file under '# FILE: {target_file}' from scratch, fixing the root cause.\n\n"
            f"=== CURRENT CONTENT OF {target_file} ===\n{current}\n\n=== FULL ERROR ===\n{error_log}"
        )
        _, written = EscalationEngine.run(
            error_log=log,
            output_dir=output_dir,
            model=self.model,
            context=context,
            run_id=run_id,
            step_id=step_id,
            full_file=True,
            allow_test_paths=fixable_test_files(error_log, output_dir),
        )
        return written

    def repair(
        self,
        error_log: str,
        target_file: str,
        output_dir: str,
        context: dict,
        run_id: str,
        step_id: str,
    ) -> tuple[bool, list[str]]:
        sig = compute_error_signature(error_log)
        try:
            from error_hints import append_hints
            error_log = append_hints(error_log)
        except Exception:
            pass

        # ImportError / STATIC-IMPORT-CHECK: hedef = eksik ismi isteyen (importer) dosya;
        # sağlayıcı dosya ve tanımlı isimleri onarım bağlamına eklenir.
        try:
            from import_checker import analyze_import_failure
            info = analyze_import_failure(error_log, output_dir, target_file)
            if info and info.get("importer"):
                target_file = info["importer"]
                extra = [info["note"]] if info.get("note") else []
                prov = info.get("provider")
                if prov and prov != target_file:
                    try:
                        pcode = (Path(output_dir) / prov).read_text(encoding="utf-8", errors="ignore")[:3000]
                        extra.append(f"## PROVIDER FILE: {prov}\n```python\n# FILE: {prov}\n{pcode}\n```")
                    except OSError:
                        pass
                if extra:
                    error_log = error_log + "\n\n" + "\n\n".join(extra)
        except Exception as exc:
            logger.debug("[FIX] Import analizi atlandi: %s", exc)

        # Dar istisna: yalnızca testin kendi import/sentaks hatasında test dosyasına dokunulabilir
        allow_tests = fixable_test_files(error_log, output_dir)

        stage = self.get_stage_for(target_file, sig)

        with self._lock:
            count = self._error_counts.get(sig, 1)
        if count >= 3:   # aynı hata 2 düzeltme denemesinden sağ çıktı: bilgi eksikliği türündeyse internette ara
            try:
                from stuck_search import search_block
                error_log += search_block(error_log)
            except Exception:
                pass

        # Laya Karar Motoru Hata Analizi ve Teşhisi (~30ms)
        # Güven eşiği: Laya sınıflandırması bu eşiğin altındaysa, kategoriye göre dar bir
        # onarım stratejisi (örn. yalnızca import satırı yaması) seçmek yerine güvenli
        # varsayılana (full_file) düşülür ve belirsizlik escalation prompt'una iletilir —
        # aksi halde düşük güvenli (%29-40) yanlış teşhisler, yüksek güvenliymiş gibi aynı
        # dar stratejiyi tekrar tekrar tetikleyip döngüye sokabilir.
        LAYA_CONFIDENCE_THRESHOLD = 0.5
        laya_diagnosis = None
        repair_strategy = "full_file"
        strategy_reason = ""
        laya_low_confidence = False
        if laya_engine:
            try:
                laya_diagnosis = laya_engine.classify_error(error_log)
                cat = laya_diagnosis.get("category", "unknown")
                conf = laya_diagnosis.get("confidence", 0.0)
                ms = laya_diagnosis.get("elapsed_ms", 0.0)
                logger.info("[FIX::Laya] Hata Sınıfı: %s (Güven: %.2f, Süre: %.1fms)", cat, conf, ms)
                print(f"  ⚡ [LAYA Karar Motoru] Teşhis: {cat} (Güven: %{int(conf*100)}, {ms:.1f}ms)")

                if conf < LAYA_CONFIDENCE_THRESHOLD:
                    laya_low_confidence = True
                    # Bilgilendirici: istemcilerde uyarı satırı olarak görünmesin
                    logger.info(
                        "[FIX::Laya] Güven eşiğinin altında (%.2f < %.2f) — kategoriye özel dar strateji yerine full_file'a düşülüyor. "
                        "Düşük güven (%%%d): teşhis kategorisine güvenilmeyecek, geniş bağlamlı yaklaşıma düşülüyor.",
                        conf, LAYA_CONFIDENCE_THRESHOLD, int(conf * 100),
                    )
                elif hasattr(laya_engine, "determine_repair_strategy"):
                    strat_info = laya_engine.determine_repair_strategy(
                        error_log=error_log,
                        file_path=target_file,
                        project_dir=output_dir,
                    )
                    repair_strategy = strat_info.get("strategy", "full_file")
                    strategy_reason = strat_info.get("reason", "")
            except Exception as exc:
                logger.debug("[FIX::Laya] Analiz sırasında hata: %s", exc)

        if laya_low_confidence:
            context = dict(context)
            context["laya_uncertain"] = True

        # 1. Aşama: LOOP_BREAKER (3. tekrar veya son çare)
        if stage == FixStage.LOOP_BREAKER:
            logger.warning("[FIX::LoopBreaker] Aynı hata imzası %d. kez tekrarlandı (İmza: %s). Döngü kırıcı devrede.", count, sig[:8])
            print(f"\n  🛑 [FIX::LoopBreaker] Aynı hata ({sig[:8]}) {count}. kez tekrarlandı! Pipeline döngü kırıcıyla durduruluyor.")
            # Güvenlik ağı: Loop breaker öncesi anlık checkpoint al
            try:
                guard = GitGuard(project_dir=output_dir)
                guard.checkpoint(step_name=f"before-loop-breaker: {target_file}", agent_role="fix_engine")
            except Exception as exc:
                logger.warning("[FIX::LoopBreaker] Git checkpoint alınamadı: %s", exc)
            if sig in self._exhausted_sigs:
                # Son deneme zaten yapıldı ve başarısız: LLM'i boşa çağırma, çağıran durdursun.
                self._last_loop_broken = True
                return False, []

            # Son girişim: önceki stratejilerden (micro-fix / yama) farklı olarak dosyayı
            # sıfırdan bütüncül yeniden yazdır (EscalationEngine, başarısız deneme geçmişiyle).
            print(f"  🔁 [FIX::LoopBreaker] Son girişim: {target_file} için bütüncül yeniden yazım deneniyor.")
            last_resort_log = (
                "LAST RESORT: All previous repair attempts for this exact error FAILED (see failed attempts below). "
                "Do NOT repeat them. Rewrite the COMPLETE failing file from scratch under # FILE: path, "
                f"re-deriving the logic from the error and the repo map. Target file: {target_file}\n\n{error_log}"
            )
            _, written = EscalationEngine.run(
                error_log=last_resort_log,
                output_dir=output_dir,
                model=self.model,
                context=context,
                run_id=run_id,
                step_id=step_id,
                full_file=True,
                allow_test_paths=allow_tests,
            )
            if written:
                test = run_code_verification_tests(output_dir)
                if not test.get("error"):
                    self.reset_on_success(target_file=target_file, error_signature=sig)
                    self._last_loop_broken = False
                    return True, written
            else:
                written = []
            with self._lock:
                self._exhausted_sigs.add(sig)
            self._last_loop_broken = True
            return False, written
        else:
            self._last_loop_broken = False

        # 2. Aşama: MICRO_FIX
        # Laya Karar Motoru: Yalnızca noktasal sentaks ve import hatalarında cerrahi diff (MicroFix) çalıştırılır.
        # Mantık, test veya mimari sorunlarda doğrudan Bütüncül (Full-File) Onarım uygulanır.
        if stage == FixStage.MICRO_FIX and target_file and repair_strategy == "micro_fix":
            ok = self.micro.run(
                error_log=error_log,
                file_path=target_file,
                output_dir=output_dir,
                run_id=run_id,
                step_id=step_id,
                laya_diagnosis=laya_diagnosis,
                allow_test_paths=allow_tests,
            )
            if ok:
                # Başarılı onarım: stage cezasını ve hata sayacını sıfırla
                self.reset_on_success(target_file=target_file, error_signature=sig)
                return True, [target_file]

            # Micro-Fix başarısız olduysa tek yönlü olarak bir üst aşamaya (DEEP_REFACTOR) geç
            with self._lock:
                self._file_stages[target_file] = FixStage.DEEP_REFACTOR
        elif stage == FixStage.MICRO_FIX and repair_strategy == "full_file":
            print(f"  ⚡ [LAYA Karar Motoru] Strateji Tavsiyesi: Bütüncül (Full-File) yaklaşım -> {strategy_reason}")

        # 3. Aşama: DEEP_REFACTOR (Escalation)
        active_error_log = error_log
        if laya_engine and hasattr(laya_engine, "generate_loop_breaking_intervention"):
            intervention = laya_engine.generate_loop_breaking_intervention(
                error_log=error_log,
                retry_count=count,
                project_dir=output_dir,
            )
            active_error_log = f"{intervention}\n\n{error_log}"
            print(f"  ⚡ [LAYA Karar Motoru] Strateji Tavsiyesi ({count}. deneme) -> Döngü kırıcı yönlendirme enjekte edildi.")

        print(f"\n  🚨 [FIX::DeepRefactor] Bütüncül Onarım ({count}. deneme) -> {self.model.split('/')[-1]}!")
        raw, written = EscalationEngine.run(
            error_log=active_error_log,
            output_dir=output_dir,
            model=self.model,
            context=context,
            run_id=run_id,
            step_id=step_id,
            allow_test_paths=allow_tests,
        )
        if written:
            test = run_code_verification_tests(output_dir)
            if not test.get("error"):
                # Başarılı derin onarım: stage cezasını ve hata sayacını sıfırla
                self.reset_on_success(target_file=target_file, error_signature=sig)
                return True, written
            else:
                # Başarısız — bu denemeyi context'e kaydet (fix hafızası)
                if "failed_fix_attempts" not in context:
                    context["failed_fix_attempts"] = []
                context["failed_fix_attempts"].append({
                    "strategy": "deep_refactor",
                    "error": test.get("error", "")[:300],
                    "files_written": written,
                    "attempt": count,
                })
                return False, written
        # Dosya üretilmedi — yine de kaydet
        if "failed_fix_attempts" not in context:
            context["failed_fix_attempts"] = []
        context["failed_fix_attempts"].append({
            "strategy": "deep_refactor_no_output",
            "error": error_log[:300],
            "files_written": [],
            "attempt": count,
        })
        return False, []



# Singleton Fix Nesnesi
fix_engine = Fix(model=ESCALATION_MODEL, micro_model=None)
