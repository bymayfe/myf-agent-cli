"""
subagent_engine.py — Dinamik Subagent ve Ajan Orkestrasyon Motoru (v3.3)

Lider koordinatör ajanın projeye özel alt uzmanları (frontend_worker, backend_worker,
db_architect, researcher, debugger) çalışma anında dinamik olarak tanımlamasını,
izole bağlamda çalıştırmasını, mesajlaşmasını ve sonuçları sentezlemesini sağlar.

Temel Yetenekler:
  - define_subagent   : İhtiyaca özel yeni uzman ajan tipi tanımlama
  - invoke_subagent   : Alt ajanı başlatma (izole context & bağımsız LLM turu)
  - send_message      : Ajanlar arası çift yönlü mesajlaşma veri yolu
  - manage_subagents  : Alt ajan durumlarını izleme, listeleme ve sonlandırma
  - SubagentOrchestrator: Dinamik görev ayrıştırma ve çoklu ajan orkestrasyonu
"""

from __future__ import annotations
import json
import logging
import os
import re
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

# Paket içi importlar
_HERE = Path(__file__).resolve().parent
_SYSTEM_ROOT = _HERE.parent
for _sub in [_SYSTEM_ROOT, _SYSTEM_ROOT / "core", _SYSTEM_ROOT / "engines", _SYSTEM_ROOT / "agents", _SYSTEM_ROOT / "llm", _SYSTEM_ROOT / "storage"]:
    if _sub.is_dir() and str(_sub) not in sys.path:
        sys.path.insert(0, str(_sub))

from code_parser import extract_code_blocks
from diff_engine import apply_surgical_edit, has_diff_blocks
from log_store import log_store
from settings import settings
from test_runner import CodeVerifier, run_code_verification_tests
from fix_engine import fix_engine

logger = logging.getLogger("subagent_engine")


# Lider ajanın kendi uydurduğu rol isimlerini ("web_developer", "qa_tester",
# "bugfix_specialist" vb.) önceden tanımlı, uzmanlaşmış şablonlara eşleştirir.
# Eşleşme olmazsa tamamen jenerik (ve zayıf) bir tanıma düşülüyordu — bu da
# örneğin "tester" adını almayan bir test ajanının hiçbir gerçek doğrulama
# talimatı almadan çalışmasına yol açıyordu.
_ROLE_ALIASES: list[tuple[str, tuple[str, ...]]] = [
    ("tester", ("test", "qa", "kalite", "dogrula", "verify", "qc")),
    ("debugger", ("debug", "bugfix", "repair", "onar", "fix")),
    ("architect", ("architect", "mimar", "design", "tasarim")),
    ("researcher", ("research", "arastir", "analiz", "analysis")),
    ("developer", (
        "dev", "coder", "engineer", "backend", "frontend", "fullstack",
        "web", "programmer", "software", "mobile", "api", "ui",
    )),
]


_ROLE_TEMPLATE_FOR = {"developer": "developer", "tester": "qa_tester"}


def _role_template_prompt(role: str) -> str:
    """agents/role_templates.json'daki rolün system_prompt'u (okunamazsa '')."""
    try:
        path = Path(__file__).resolve().parent.parent / "agents" / "role_templates.json"
        return json.loads(path.read_text(encoding="utf-8"))["templates"][role]["system_prompt"]
    except (OSError, KeyError, ValueError):
        return ""


_SNAPSHOT_SUFFIXES = {".py", ".go", ".js", ".mjs", ".cjs", ".ts", ".mts", ".tsx", ".jsx"}


def _project_code_snapshot(project_dir: str, limit: int = 8000, include_tests: bool = False) -> str:
    """Projedeki kaynak dosyaların içeriği (Python, Go, JS/TS; varsayılan testler hariç, toplam `limit` karakter)."""
    from brain import is_test_path
    root = Path(project_dir)
    parts, used = [], 0
    files = [f for f in root.rglob("*") if f.is_file() and (f.suffix in _SNAPSHOT_SUFFIXES or f.name in ("go.mod", "package.json"))]
    for f in sorted(files):
        rel = f.relative_to(root).as_posix()
        if rel.startswith((".", "venv/", "node_modules/")) or "/." in rel or "site-packages" in rel or "node_modules/" in rel:
            continue
        if not include_tests and is_test_path(rel):
            continue
        try:
            body = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        chunk = f"# FILE: {rel}\n{body}\n"
        if used + len(chunk) > limit:
            break
        parts.append(chunk)
        used += len(chunk)
    return ("=== CURRENT CODE ===\n" + "".join(parts) + "\n") if parts else ""


def _resolve_role_alias(name: str) -> Optional[str]:
    """name lider ajan tarafından serbestçe verilmiş bir rol adıysa, en yakın
    önceden tanımlı subagent şablonunun anahtarını döndürür (yoksa None)."""
    lname = name.lower()
    for canonical, keywords in _ROLE_ALIASES:
        if any(kw in lname for kw in keywords):
            return canonical
    return None


# ─────────────────────────────────────────────────────────────────────────────
# Veri Yapıları
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class SubagentDefinition:
    """Dinamik olarak tanımlanmış bir alt ajan şablonu."""
    name: str
    description: str
    system_prompt: str
    model: Optional[str] = None
    enable_write_tools: bool = True
    enable_reach_tools: bool = True


@dataclass
class SubagentInstance:
    """Çalışan veya tamamlanmış bir alt ajan örneği."""
    conversation_id: str
    name: str
    role: str
    prompt: str
    model: str
    state: str = "running"  # "running", "idle", "completed", "errored", "waiting_for_message"
    state_detail: str = ""
    history: list[dict[str, str]] = field(default_factory=list)
    files_written: list[str] = field(default_factory=list)
    output_text: str = ""
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())
    completed_at: str = ""


# ─────────────────────────────────────────────────────────────────────────────
# SubagentManager (Yönetim & Mesajlaşma Hub'ı)
# ─────────────────────────────────────────────────────────────────────────────

class SubagentManager:
    """Tüm subagent'ların kaydını, yaşam döngüsünü ve mesajlaşmasını yöneten motor."""

    def __init__(self):
        self._definitions: dict[str, SubagentDefinition] = {}
        self._instances: dict[str, SubagentInstance] = {}
        self._register_default_definitions()

    def _register_default_definitions(self) -> None:
        """Varsayılan uzman subagent şablonlarını kaydet."""
        defaults = [
            SubagentDefinition(
                name="researcher",
                description="Expert researching codebase, documentation, and web resources.",
                system_prompt=(
                    "You are an expert Codebase & Web Researcher.\n"
                    "Task: Deeply analyze the given topic, codebase relationships, and external API documentation, "
                    "then produce a clear, structured research synthesis in fluent Turkish."
                ),
            ),
            SubagentDefinition(
                name="architect",
                description="Architect designing data models, API interfaces, and modular structure.",
                system_prompt=(
                    "You are a senior Software Architect.\n"
                    "Task: Transform requirements into a clean, minimal, modular, and complete architectural design and file structure."
                ),
            ),
            SubagentDefinition(
                name="developer",
                description="Developer generating clean, defect-free, directly runnable source code.",
                system_prompt=(
                    "You are an expert Senior Software Developer.\n"
                    "Task: Faithfully implement all source code files according to the architectural plan.\n"
                    "RULE: On the very first line of EVERY code block, you MUST include `# filepath: file.py` or `// filepath: file.js`."
                ),
            ),
            SubagentDefinition(
                name="debugger",
                description="Debugger diagnosing root causes and producing surgical patches.",
                system_prompt=(
                    "You are an expert Senior Debugger & Repair Specialist.\n"
                    "Task: Analyze the error log and source files to fix the issue surgically with minimal changes."
                ),
            ),
            SubagentDefinition(
                name="tester",
                description="Testing specialist writing unit tests and verification scenarios.",
                system_prompt=(
                    "You are an expert QA / Test Specialist.\n"
                    "Task: Prepare automated tests and verification scenarios to validate produced code end-to-end."
                ),
            ),
        ]
        for d in defaults:
            self._definitions[d.name] = d

    def define_subagent(
        self,
        name: str,
        description: str,
        system_prompt: str,
        model: Optional[str] = None,
        enable_write_tools: bool = True,
        enable_reach_tools: bool = True,
    ) -> SubagentDefinition:
        """Yeni bir özel subagent şablonu tanımla."""
        clean_name = re.sub(r"[^a-zA-Z0-9_\-.]", "_", name).lower()
        defn = SubagentDefinition(
            name=clean_name,
            description=description,
            system_prompt=system_prompt,
            model=model or settings.code_model,
            enable_write_tools=enable_write_tools,
            enable_reach_tools=enable_reach_tools,
        )
        self._definitions[clean_name] = defn
        logger.info("Subagent tanimlandi: %s (%s)", clean_name, description)
        return defn

    def list_definitions(self) -> list[SubagentDefinition]:
        return list(self._definitions.values())

    def invoke_subagent(
        self,
        name: str,
        prompt: str,
        role: str = "",
        model: Optional[str] = None,
        project_dir: Optional[str] = None,
        on_token: Optional[Callable[[str, str], None]] = None,
    ) -> SubagentInstance:
        """Belirtilen subagent'ı izole bir oturum ve prompt ile çalıştır."""
        defn = self._definitions.get(name)
        if not defn:
            # Lider ajanın uydurduğu isim, bilinen bir role benziyor mu? (ör. "qa_tester" -> "tester")
            canonical = _resolve_role_alias(name)
            if canonical:
                defn = self._definitions.get(canonical)
                logger.info("Subagent rol eslesmesi: '%s' -> '%s' sablonu kullanilacak.", name, canonical)
        if not defn:
            # Hiçbir bilinen role benzemiyorsa: son çare olarak jenerik dinamik tanım oluştur
            defn = self.define_subagent(
                name=name,
                description=f"Dinamik oluşturulan {name} uzmanı",
                system_prompt=f"You are an AI assistant specialized in {role or name}.",
                model=model,
            )

        # Developer/tester şablonları yerine sıralı modun rol kuralları (sözleşme, kısmi düzenleme, test kuralları)
        _canon = name if name in self._definitions else _resolve_role_alias(name)
        _tpl = _ROLE_TEMPLATE_FOR.get(_canon or "")
        if _tpl:
            _rule_prompt = _role_template_prompt(_tpl)
            if _rule_prompt and _tpl == "developer":
                # Subagent modunda ayrı mimari belge yok: sözleşme kullanıcı isteğidir (m2b2: şablon olmayan
                # "Interface Contract"ı beklediği için developer 74 token yazıp hiç dosya üretmedi)
                _rule_prompt = _rule_prompt.replace(
                    "Task: implement the architecture's Interface Contract with complete, working code.",
                    "Task: implement the USER REQUEST (PROJE İSTEĞİ) with complete, working code. It is your "
                    "contract: keep every file, function, class and field name it gives exactly. Write every "
                    "application file it needs; never answer without code blocks.")
            if _rule_prompt:
                defn = SubagentDefinition(name=defn.name, description=defn.description,
                                          system_prompt=_rule_prompt, model=defn.model)

        conv_id = f"subagent-{uuid.uuid4().hex[:8]}"
        target_model = model or defn.model or settings.code_model
        role_label = role or defn.description

        instance = SubagentInstance(
            conversation_id=conv_id,
            name=name,
            role=role_label,
            prompt=prompt,
            model=target_model,
            state="running",
            state_detail=f"Çalışıyor: {prompt[:60]}...",
        )
        self._instances[conv_id] = instance

        # LLM Çağrısı
        from llm_client import call_llm

        sys_prompt = (
            f"{defn.system_prompt}\n\n"
            f"WORKING DIRECTORY: {project_dir or os.getcwd()}\n\n"
            "🔴 CRITICAL RULE — ADD FILE PATH COMMENT ON THE VERY FIRST LINE OF EVERY CODE BLOCK:\n"
            "  HTML         : <!-- filepath: index.html -->\n"
            "  CSS          : /* filepath: styles.css */\n"
            "  JS/TS        : // filepath: file.js\n"
            "  JSON/YAML    : // filepath: manifest.json\n"
            "  Python/Shell : # filepath: script.py\n"
            "This comment MUST be inside the code block, on the first line.\n"
            "WITHOUT this comment, the file will not be saved to disk!\n"
            "Do not engage in unnecessary chit-chat; produce all required files as complete, working code blocks.\n"
            "OUTPUT LANGUAGE: Present explanations, status, and summaries to the user in fluent Turkish."
        )
        from stack_rules import project_language, stack_rules
        _rules = stack_rules(project_language(project_dir or "", prompt))
        if _rules:
            sys_prompt += f"\n\nLANGUAGE RULES (override any conflicting rule above):\n{_rules}"

        messages = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": prompt},
        ]
        instance.history = list(messages)

        try:
            raw_response = call_llm(
                agent_name=name,
                system_prompt=sys_prompt,
                user_prompt=prompt,
                model=target_model,
            )
            instance.output_text = raw_response
            instance.history.append({"role": "assistant", "content": raw_response})
            instance.state = "completed"
            instance.state_detail = "Görev tamamlandı"
            instance.completed_at = datetime.now().isoformat()

            # Kod bloklarını ayrıştır ve yaz (eğer izinliyse)
            if defn.enable_write_tools and project_dir:
                blocks = extract_code_blocks(raw_response)
                written = self._write_blocks_to_disk(blocks, project_dir, name)

                # Eğer kodlayıcı ajan dosya üretemediyse (filepath eksikse) otomatik tek tık kurtarma
                if not written and (len(raw_response) > 500 or _canon in ("developer", "tester")) \
                        and defn.enable_write_tools:
                    logger.warning("[%s] Dosya ayrıştırılamadı, filepath hatırlatma turu yapılıyor...", name)
                    retry_prompt = (
                        f"{prompt}\n\n"
                        "🔴 CRITICAL ERROR AND MANDATORY RULE:\n"
                        "The system could not save your generated files because the VERY FIRST line of each code block "
                        "did not contain a filepath comment like `<!-- filepath: index.html -->`, "
                        "`/* filepath: styles.css */`, or `// filepath: file.js`!\n"
                        "Please RE-WRITE ALL required files above with the appropriate filepath comment "
                        "on the FIRST line of every code block, completely and fully functional."
                    )
                    raw_retry = call_llm(
                        agent_name=f"{name}-fix",
                        system_prompt=sys_prompt,
                        user_prompt=retry_prompt,
                        model=target_model,
                    )
                    retry_blocks = extract_code_blocks(raw_retry)
                    written = self._write_blocks_to_disk(retry_blocks, project_dir, name)
                    if written:
                        instance.output_text += f"\n\n{raw_retry}"
                        instance.history.append({"role": "assistant", "content": raw_retry})

                instance.files_written = written

        except Exception as exc:
            instance.state = "errored"
            instance.state_detail = str(exc)
            logger.error("Subagent [%s] hatasi: %s", name, exc)
            print(f"  [!!] Subagent [{name}] hatasi: {exc}")

        return instance

    def send_message(
        self,
        conversation_id: str,
        message: str,
        project_dir: Optional[str] = None,
        on_token: Optional[Callable[[str, str], None]] = None,
    ) -> str:
        """Mevcut bir subagent örneğine yeni talimat gönder ve devam ettir."""
        instance = self._instances.get(conversation_id)
        if not instance:
            raise ValueError(f"Subagent bulunamadı: {conversation_id}")

        from llm_client import call_llm
        from context_budgeter import context_budgeter

        instance.history.append({"role": "user", "content": message})
        instance.state = "running"
        instance.state_detail = f"Yeni mesaj işleniyor: {message[:50]}..."

        sys_prompt = instance.history[0]["content"] if instance.history else "You are an expert AI assistant."
        # Subagent hafızası context limitine yaklaştığında öngörülü özetle
        if context_budgeter.should_summarize(sys_prompt, instance.history, instance.model, threshold=0.75):
            instance.history = context_budgeter.summarize_history(instance.history, keep_recent=4)

        try:
            raw_response = call_llm(
                agent_name=instance.name,
                system_prompt=sys_prompt,
                user_prompt=message,
                model=instance.model,
            )
            instance.history.append({"role": "assistant", "content": raw_response})
            instance.output_text = raw_response
            instance.state = "completed"
            instance.state_detail = "Yanıt verildi"

            # Kod bloklarını yaz
            if project_dir:
                blocks = extract_code_blocks(raw_response)
                written = self._write_blocks_to_disk(blocks, project_dir)
                instance.files_written.extend(written)

            return raw_response
        except Exception as exc:
            instance.state = "errored"
            instance.state_detail = str(exc)
            raise exc

    def manage_subagents(self, action: str = "list", conversation_id: Optional[str] = None) -> Any:
        """Subagent havuzunu yönet."""
        if action == "list":
            return [
                {
                    "conversation_id": inst.conversation_id,
                    "name": inst.name,
                    "role": inst.role,
                    "model": inst.model,
                    "state": inst.state,
                    "state_detail": inst.state_detail,
                    "files_count": len(inst.files_written),
                    "created_at": inst.created_at,
                }
                for inst in self._instances.values()
            ]
        elif action == "kill" and conversation_id:
            if conversation_id in self._instances:
                self._instances[conversation_id].state = "completed"
                self._instances[conversation_id].state_detail = "Kullanıcı tarafından durduruldu"
                return True
            return False
        elif action == "kill_all":
            for inst in self._instances.values():
                inst.state = "completed"
                inst.state_detail = "Tüm ajanlar durduruldu"
            return True
        return None

    def _write_blocks_to_disk(self, blocks: list[dict], project_dir: str,
                              agent_name: str = "subagent") -> list[str]:
        """Kod bloklarını pipeline ile AYNI yazım yolundan (brain.write_output_file) geçirir: kısmi blok
        birleştirme, kesik yanıt kurtarma, sentaks koruması, geçen test koruması, proje dışı yol engeli.
        (Eski kendi yazıcısı bunların hiçbirini yapmıyordu ve uymayan SEARCH/REPLACE'i dosyaya ham yazıyordu.)"""
        from config import get_output_dir, set_output_dir
        from fix_engine import _save_code_blocks
        prev = get_output_dir()
        set_output_dir(str(Path(project_dir).resolve()))
        try:
            return sorted(set(_save_code_blocks(blocks, agent_name=agent_name, agent_role=None)))
        finally:
            if prev and Path(prev).resolve() != Path(project_dir).resolve():
                set_output_dir(prev)


# ─────────────────────────────────────────────────────────────────────────────
# SubagentOrchestrator (Lider Ajan & Dinamik Görev Dağıtıcı)
# ─────────────────────────────────────────────────────────────────────────────

class SubagentOrchestrator:
    """
    Kullanıcı projesini dinamik alt görevlere bölen, uzman subagent'ları
    sırayla ve birbirleriyle haberleştirerek çalıştıran lider orkestratör.
    """

    def __init__(self, manager: Optional[SubagentManager] = None):
        self.manager = manager or SubagentManager()

    def _note_best(self, project_dir: str, res: dict) -> None:
        """Koşudaki en çok geçen durumu sakla (m2b3 kisalt: ara adımda testler geçiyordu, sonraki
        adımlar app.py'yi import edilemez hale getirdi ve proje o halde teslim edildi)."""
        from main import _result_score, _snapshot_project
        score = _result_score(res)
        best = getattr(self, "_best", None)
        if score is not None and score[0] > 0 and (best is None or score > best["score"]):
            self._best = {"score": score, "snap": _snapshot_project(project_dir), "res": res}

    def _restore_best(self, project_dir: str, res: dict) -> dict:
        """Son durum koşudaki en iyiden kötüyse en iyiye dön (yalnızca kod dosyaları) ve yeniden doğrula."""
        from main import _result_score, _restore_code_snapshot
        best, score = getattr(self, "_best", None), _result_score(res)
        if not best or score is None or score >= best["score"]:
            return res
        _restore_code_snapshot(project_dir, best["snap"])
        new = run_code_verification_tests(project_dir)
        print(f"  ↩ En iyi duruma dönüldü: {best['score'][0]} geçen (son durum {score[0]} geçen)")
        return new

    def _verify_and_fix(
        self,
        project_dir: str,
        project_brief: str,
        run_id: str,
        step_number_base: int,
        max_attempts: int = 3,
        restore_best: bool = False,
    ) -> tuple[bool, int, str, list[str]]:
        """Üretilen kodu fiilen çalıştırır (syntax + bağımlılık kurulumu + çalıştırma/pytest);
        hata bulursa fix_engine (Micro-Fix -> Deep-Refactor -> Loop-Breaker) ile onarmayı dener.
        Bu adım, adım-adım bir subagent görevi kod ürettiği HER SEFERİNDE çağrılır — böylece
        bir sonraki ajan, henüz çalışmayan/bozuk bir çıktının üzerine inşa etmek zorunda kalmaz.

        Dönüş: (basarili_mi, deneme_sayisi, kalan_hata_metni, fix_engine_tarafindan_yazilan_dosyalar)
        """
        fix_attempts = 0
        newly_written: list[str] = []
        verify_result = run_code_verification_tests(project_dir)
        self._note_best(project_dir, verify_result)

        while verify_result.get("error") and fix_attempts < max_attempts:
            fix_attempts += 1
            err_msg = verify_result["error"]
            target_fix_file = verify_result.get("file") or ""

            step_id = log_store.start_step(
                run_id=run_id, step_number=step_number_base * 100 + fix_attempts,
                agent_id="debugger", agent_name=f"Debugger #{fix_attempts}",
                agent_role="debugger", model=settings.code_model,
                prompt_chars=len(err_msg), project_dir=project_dir,
            )
            err_id = log_store.log_error(
                run_id=run_id, step_id=step_id,
                agent_name="Test & Onarim", agent_model=settings.code_model,
                error_type=verify_result.get("error_type") or "runtime",
                error_msg=err_msg, file_path=target_fix_file, project_dir=project_dir,
            )
            from main import _snapshot_project, _restore_snapshot, _ran_passed
            _snap, _base = _snapshot_project(project_dir), (_ran_passed(verify_result) or 0)
            if fix_attempts < max_attempts:
                # aider auto-test yansıması: test çıktısı (baş+son, ipuçlarıyla) + güncel kod developer
                # alt ajanına gider; fix_engine'in tek dosyalık onarımı eksik modül yazamıyordu (m2b2 envanter)
                from coordinator_agent import build_test_reflection
                inst = self.manager.invoke_subagent(
                    name="developer",
                    prompt=(f"=== PROJE İSTEĞİ ===\n{project_brief}\n\n"
                            f"{_project_code_snapshot(project_dir, include_tests=True)}\n"
                            + build_test_reflection(err_msg, fix_attempts, max_attempts)
                            + "\nIf a module the tests import is missing, write that file."),
                    role="Debugger", project_dir=project_dir)
                fix_written = list(inst.files_written)
                fixed = bool(fix_written)
            else:
                fixed, fix_written = fix_engine.repair(
                    error_log=err_msg,
                    target_file=target_fix_file,
                    output_dir=project_dir,
                    context={"project_brief": project_brief},
                    run_id=run_id,
                    step_id=step_id,
                )
            log_store.finish_step(
                step_id=step_id, status="success" if fixed else "failed",
                files_written=fix_written, project_dir=project_dir,
            )
            if fix_written:
                newly_written.extend(fix_written)

            if fixed or fix_written:
                # "başarısız" dönen onarım da dosya yazmış olabilir (m2b4 todoapi: fix_engine fixed=False ama
                # app.py'yi yazdı, 18 geçen → 0; sonuç yeniden ölçülmediği için bozuk hali teslim edildi)
                new_result = run_code_verification_tests(project_dir)
                if (_ran_passed(new_result) or 0) < _base:
                    # Onarım geçen testleri bozdu: geri al, sonraki denemeye geç (sıralı moddaki mandal)
                    _restore_snapshot(project_dir, _snap)
                    print(f"  ↩ Geri alındı: onarım geçen testleri bozdu ({_base} geçen → {_ran_passed(new_result) or 0})")
                    if not fixed:
                        break
                    continue
                verify_result = new_result
                self._note_best(project_dir, verify_result)
                if not fixed:
                    break
                log_store.resolve_error(err_id, resolver="fix_engine")
            else:
                break

        if restore_best:
            verify_result = self._restore_best(project_dir, verify_result)

        if verify_result.get("error"):
            # Son 1-3 başarısız test: hakemli fonksiyon düzeyinde onarım (sıralı moddaki son aşama)
            from focused_repair import try_focused_repair
            _fr = try_focused_repair(project_dir, project_brief, verify_result, model=settings.code_model)
            if _fr is not None:
                verify_result = _fr

        return (not verify_result.get("error")), fix_attempts, verify_result.get("error", ""), newly_written

    def run(
        self,
        project_brief: str,
        project_dir: str,
        progress_callback: Optional[Callable[[int, int, Any, str, dict], None]] = None,
    ) -> dict[str, Any]:
        """Dinamik Subagent modunda projeyi inşa et."""
        start_time = time.time()
        self._best = None   # koşu başına en iyi test durumu (_note_best / _restore_best)
        p_path = Path(project_dir).resolve()
        p_path.mkdir(parents=True, exist_ok=True)

        all_files_written: list[str] = []
        task_log: list[dict] = []
        total_fix_attempts = 0
        any_unresolved_error = ""

        # ── 1. Planlama & Görev Ayrıştırma ─────────────────────────────────
        if progress_callback:
            progress_callback(1, 4, None, "start", {"agent_name": "Lider Ajan", "role": "Görev Ayrıştırma"})

        leader_prompt = (
            f"PROJECT BRIEF AND TECHNICAL SPECIFICATIONS:\n{project_brief}\n\n"
            "TASK:\n"
            "You are an expert Project Architect and Lead Orchestrator. Determine ONLY the necessary "
            "subagent specialists needed to build this project in the most agile, accurate, and complete way.\n\n"
            "STRATEGY AND PRINCIPLES:\n"
            "1. Do NOT create artificial or bloated roles. Keep it lean (1-2 specialists for simple/medium tasks, "
            "as many as needed for complex multi-tier systems).\n"
            "2. If the project is a pure Vanilla JS/HTML/CSS UI or frontend task: Assign a `frontend_developer` or "
            "`web_engineer` who writes all files directly. Do not introduce unwanted backend, npm, or TypeScript.\n"
            "3. In each agent's task description, explicitly state the files to generate (e.g., `index.html`, `styles.css`, `app.js`, `storage.js`).\n\n"
            "Output ONLY the following JSON format:\n"
            "```json\n"
            "[\n"
            "  {\"name\": \"web_developer\", \"role\": \"Web UI & Core Code Specialist\", \"task\": \"Produce index.html, styles.css, app.js, storage.js as complete code blocks.\"},\n"
            "  {\"name\": \"qa_tester\", \"role\": \"Testing & Verification Specialist\", \"task\": \"Complete usage and verification scenarios.\"}\n"
            "]\n"
            "```"
        )

        from llm_client import call_llm
        raw_plan = ""
        try:
            raw_plan = call_llm(
                agent_name="orchestrator",
                system_prompt="You are an expert software project architect and orchestrator. Your task is to decompose the project into clean, specialized sub-tasks as needed.",
                user_prompt=leader_prompt,
                model=settings.planning_model,
            )
            m_json = re.search(r"```(?:json)?\s*(\[.*?\])\s*```", raw_plan, re.DOTALL)
            plan_json_str = m_json.group(1) if m_json else raw_plan
            tasks = json.loads(plan_json_str)
        except Exception as exc:
            logger.warning("Lider plan ayrıştırma hatası, yalın görev zincirine geçiliyor: %s", exc)
            tasks = [
                {"name": "developer", "role": "Yazılım Geliştirici", "task": f"Proje isteklerindeki tüm kaynak kod dosyalarını eksiksiz üret:\n{project_brief}"},
                {"name": "tester", "role": "Doğrulama Uzmanı", "task": "Kullanım ve test doğrulamasını tamamla."},
            ]

        if not isinstance(tasks, list):
            tasks = []
        tasks = [t for t in tasks if isinstance(t, dict)]
        _rank = {"architect": 0, "researcher": 0, "developer": 1, "tester": 2, "debugger": 3}
        tasks.sort(key=lambda t: _rank.get(_resolve_role_alias(str(t.get("name", ""))) or "", 1))
        if not any(_resolve_role_alias(str(t.get("name", ""))) == "tester" for t in tasks):
            # Testsiz plan doğrulanamaz: geliştirici rol kuralı tests/'e yazmayı yasaklar, testi tester yazar
            from stack_rules import project_language
            _tl = project_language(project_dir, project_brief)
            _where = {"go": "Go tests (*_test.go next to the code, package testing)",
                      "javascript": "node:test tests under test/*.test.js",
                      "typescript": "tests with the runner in package.json"}.get(_tl, "pytest tests under tests/")
            tasks.append({"name": "tester", "role": "Test Uzmanı",
                          "task": f"Write {_where} for every function and endpoint in the request."})

        if progress_callback:
            progress_callback(1, len(tasks) + 2, None, "completed", {"written": [], "raw_len": len(raw_plan)})

        # Tüm adımlar boyunca kullanılacak tek bir log_store "run" kaydı
        verify_run_id = log_store.start_run(
            session_id=f"subagent-{uuid.uuid4().hex[:6]}",
            project_name=p_path.name,
            brief=project_brief,
            project_dir=str(p_path),
        )

        # ── 2. Görevleri Subagent'lara Dağıt, HER ADIMDAN SONRA Çalıştır/Onar ──
        total_steps = len(tasks) + 2
        accumulated_context = f"=== PROJE İSTEĞİ ===\n{project_brief}\n\n"

        for idx, task_info in enumerate(tasks, 2):
            sub_name = task_info.get("name", "developer")
            sub_role = task_info.get("role", "Uzman")
            sub_task = task_info.get("task", "")

            if progress_callback:
                progress_callback(
                    idx, total_steps, None, "start",
                    {"agent_name": f"{sub_name.upper()}", "role": sub_role, "task": sub_task}
                )

            code_ctx = ""
            if _resolve_role_alias(sub_name) in ("tester", "debugger"):
                # Tester kodu görmeden test yazıyordu (önceki çıktılar 2000 karakterle kesik)
                code_ctx = _project_code_snapshot(project_dir)
            current_prompt = (
                f"{accumulated_context}\n{code_ctx}"
                f"=== SENİN ÖZEL GÖREVİN ({sub_role}) ===\n"
                f"{sub_task}\n\n"
                "Lütfen görevini eksiksiz yerine getir ve gereken tüm dosyaları kod blokları içinde `# filepath: ...` veya `// filepath: ...` ile üret."
            )

            instance = self.manager.invoke_subagent(
                name=sub_name,
                prompt=current_prompt,
                role=sub_role,
                project_dir=project_dir,
            )

            all_files_written.extend(instance.files_written)
            accumulated_context += f"\n=== [{sub_name.upper()} ÇIKTISI] ===\n{instance.output_text[:2000]}\n"

            # ── Bu adım kod ürettiyse: HEMEN fiilen çalıştır ve gerekirse onar ──
            # (bir sonraki subagent, önceki adımın bozuk çıktısının üzerine inşa etmesin diye)
            step_test_ok: Optional[bool] = None
            step_fix_attempts = 0
            step_remaining_error = ""
            if instance.files_written:
                if progress_callback:
                    progress_callback(idx, total_steps, None, "testing", {"agent_name": sub_name, "role": "Fiziksel Doğrulama"})

                step_test_ok, step_fix_attempts, step_remaining_error, fix_written = self._verify_and_fix(
                    project_dir=project_dir,
                    project_brief=project_brief,
                    run_id=verify_run_id,
                    step_number_base=idx,
                )
                if fix_written:
                    all_files_written.extend(fix_written)
                    instance.files_written = list(set(instance.files_written) | set(fix_written))
                total_fix_attempts += step_fix_attempts
                if not step_test_ok:
                    any_unresolved_error = step_remaining_error

            task_log.append({
                "step": idx,
                "subagent": sub_name,
                "role": sub_role,
                "task": sub_task,
                "files_written": instance.files_written,
                "state": instance.state,
                "test_ok": step_test_ok,
                "fix_attempts": step_fix_attempts,
            })

            if progress_callback:
                progress_callback(
                    idx, total_steps, None, "completed",
                    {
                        "written": instance.files_written, "state": instance.state, "raw_len": len(instance.output_text),
                        "test_ok": step_test_ok, "fix_attempts": step_fix_attempts,
                    }
                )

        # ── 2.5 Son Bütünleşme Kontrolü ─────────────────────────────────────
        # Adım adım testler her dosyayı tek tek doğrular; ama örn. frontend'in
        # backend'e bağlandığı bir adım henüz backend yazılmadan test edilmiş
        # olabilir. Tüm adımlar bittikten sonra tek bir bütünleşik (integration)
        # kontrolüyle bunu da yakalıyoruz.
        if progress_callback:
            progress_callback(total_steps, total_steps, None, "start", {"agent_name": "Test & Onarım", "role": "Bütünleşik Son Kontrol"})

        final_test_ok, final_fix_attempts, final_remaining_error, final_fix_written = self._verify_and_fix(
            project_dir=project_dir,
            project_brief=project_brief,
            run_id=verify_run_id,
            step_number_base=99,
            restore_best=True,
        )
        if final_fix_written:
            all_files_written.extend(final_fix_written)
        total_fix_attempts += final_fix_attempts
        test_ok = final_test_ok
        if not test_ok:
            any_unresolved_error = final_remaining_error

        log_store.finish_run(
            run_id=verify_run_id,
            status="success" if test_ok else "failed",
            total_agents=len(tasks),
            files_written=len(set(all_files_written)),
            project_dir=str(p_path),
        )

        if progress_callback:
            progress_callback(
                total_steps, total_steps, None, "completed",
                {"test_ok": test_ok, "fix_attempts": total_fix_attempts, "remaining_error": any_unresolved_error[:200]},
            )

        # ── 3. Final Sentez & Dokümantasyon ────────────────────────────────
        if progress_callback:
            progress_callback(total_steps, total_steps, None, "start", {"agent_name": "Lider Sentezleyici", "role": "Finalleştirme"})

        elapsed = time.time() - start_time
        unique_files = sorted(list(set(all_files_written)))

        # Canlı AUDIT_LOG.md yazımı
        audit_file = p_path / "AUDIT_LOG.md"
        audit_content = (
            f"# 🤖 Subagent Orkestrasyon Raporu\n\n"
            f"- **Tarih:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"- **Mod:** Dinamik Subagent & Swarm Orkestrasyonu\n"
            f"- **Toplam Süre:** {elapsed:.1f} saniye\n"
            f"- **Üretilen Dosyalar ({len(unique_files)}):** {', '.join(unique_files)}\n\n"
            f"## 🧪 Fiziksel Test & Onarım Sonucu (Her Adımdan Sonra + Bütünleşik Son Kontrol)\n\n"
            f"- **Durum:** {'✅ Başarılı — kod çalıştırılıp doğrulandı' if test_ok else '⚠️ Çözülemeyen hata kaldı (elle kontrol gerekebilir)'}\n"
            f"- **Toplam Otomatik Onarım Denemesi:** {total_fix_attempts}\n"
            + (f"- **Kalan Hata:**\n```\n{any_unresolved_error[:1000]}\n```\n" if not test_ok else "")
            + "\n"
            f"## 📋 Ajan Görev Dağılımı ve Çıktılar\n\n"
        )
        for t in task_log:
            audit_content += f"### Adım {t['step']}: {t['subagent']} ({t['role']})\n"
            audit_content += f"- **Görev:** {t['task']}\n"
            audit_content += f"- **Üretilen Dosyalar:** {', '.join(t['files_written']) or 'Yok (Rapor)'}\n"
            audit_content += f"- **Durum:** {t['state']}\n"
            if t.get("test_ok") is not None:
                test_label = "✅ Çalıştırıldı, hata yok" if t["test_ok"] else f"⚠️ Onarılamadı ({t.get('fix_attempts', 0)} deneme sonrası)"
                audit_content += f"- **Fiziksel Test:** {test_label}\n"
            audit_content += "\n"

        audit_file.write_text(audit_content, encoding="utf-8")
        if "AUDIT_LOG.md" not in unique_files:
            unique_files.append("AUDIT_LOG.md")

        if progress_callback:
            progress_callback(total_steps, total_steps, None, "completed", {"written": ["AUDIT_LOG.md"], "elapsed_sec": round(elapsed, 1)})

        return {
            "success": True,
            "mode": "subagent",
            "files_written": unique_files,
            "tasks": task_log,
            "elapsed": elapsed,
            "test_ok": test_ok,
            "fix_attempts": total_fix_attempts,
            "remaining_error": any_unresolved_error,
        }


# Modül seviyesinde singleton
subagent_manager = SubagentManager()
subagent_orchestrator = SubagentOrchestrator(subagent_manager)
