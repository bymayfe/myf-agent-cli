"""
agents.py — Dinamik agent yukleme sistemi.

agents_config.json + role_templates.json'dan agentlari yukler.
Sabit 5-agent sistemi yerine tamamen dinamik CRUD destekli yaklasim.
"""

from __future__ import annotations
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

_HERE = Path(__file__).parent
_CONFIG_PATH    = Path(os.environ["MYF_AGENTS_FILE"]) if os.environ.get("MYF_AGENTS_FILE") else _HERE / "agents_config.json"
_TEMPLATES_PATH = _HERE / "role_templates.json"


# ─────────────────────────────────────────────
# Veri yapisi
# ─────────────────────────────────────────────

@dataclass
class AgentDefinition:
    """Tek bir agent'in tam tanimi."""
    id: str
    display_name: str
    role_type: str                 # role_templates.json'daki anahtar
    model: str
    pipeline_order: int
    enabled: bool
    description: str
    system_prompt: str             # templates'tan veya custom_prompt'tan gelir
    output_brain_section: str
    expects_input: list[str]
    produces_output: str
    custom_prompt: Optional[str] = None
    icon: str = "[???]"


# ─────────────────────────────────────────────
# JSON yukleme
# ─────────────────────────────────────────────

def load_templates() -> dict:
    """role_templates.json'u yukle."""
    with open(_TEMPLATES_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data.get("templates", {})


def load_config() -> dict:
    """agents_config.json'u yukle."""
    if not _CONFIG_PATH.exists():
        raise FileNotFoundError(f"agents_config.json bulunamadi: {_CONFIG_PATH}")
    with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def save_config(config: dict):
    """agents_config.json'a geri yaz."""
    with open(_CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)


def load_agents(enabled_only: bool = True) -> list[AgentDefinition]:
    """
    agents_config.json + role_templates.json birlestirir,
    pipeline_order'a gore sirali AgentDefinition listesi dondurur.

    Args:
        enabled_only: True ise sadece enabled=true agentlari dondur.
    """
    config    = load_config()
    templates = load_templates()
    agents    = []

    for entry in config.get("agents", []):
        if enabled_only and not entry.get("enabled", True):
            continue

        role_type = entry.get("role_type", "custom")
        tmpl      = templates.get(role_type, templates.get("custom", {}))

        # System prompt: custom_prompt varsa onu kullan, yoksa template'tan al
        custom_prompt = entry.get("custom_prompt")
        system_prompt = custom_prompt if custom_prompt else tmpl.get("system_prompt", "")
        if system_prompt:
            from datetime import datetime
            cur_date = datetime.now().strftime("%d.%m.%Y")
            system_prompt = f"TODAY'S CURRENT DATE: {cur_date}\n(Base all library, package, and architectural decisions on the current date).\n\n" + system_prompt

        agents.append(AgentDefinition(
            id                  = entry["id"],
            display_name        = entry.get("display_name", role_type),
            role_type           = role_type,
            model               = entry.get("model", "ollama/qwen2.5-coder:7b"),
            pipeline_order      = entry.get("pipeline_order", 99),
            enabled             = entry.get("enabled", True),
            description         = entry.get("description", tmpl.get("description", "")),
            system_prompt       = system_prompt,
            output_brain_section= tmpl.get("output_brain_section", "Cikti"),
            expects_input       = tmpl.get("expects_input", ["all_previous"]),
            produces_output     = tmpl.get("produces_output", "output"),
            custom_prompt       = custom_prompt,
            icon                = tmpl.get("icon", "[???]"),
        ))

    agents.sort(key=lambda a: a.pipeline_order)
    return agents


# ─────────────────────────────────────────────
# Prompt olusturma (dinamik)
# ─────────────────────────────────────────────


_CONTRACT_HDR = re.compile(r"^#{1,4}\s*\d*\.?\s*(Arayüz Sözleşmesi|Interface Contract)", re.I | re.M)


def _truncate_keep_contract(text: str, max_len: int, contract_cap: int = 2500) -> str:
    """Mimari dokümanı kısaltırken Arayüz Sözleşmesi bölümünü korur
    (küçük modeller dosyalar arası isim tutarlılığını bu bölümden alır).
    Sözleşme en fazla min(contract_cap, uzunluk, max_len'in %60'ı) kadar yer alır;
    sonuç ('...[truncated]' notu hariç) max_len'i aşmaz."""
    if len(text) <= max_len:
        return text
    m = _CONTRACT_HDR.search(text)
    if not m:
        return text[:max_len] + "\n...[truncated]"
    nxt = re.search(r"^#{1,4}\s", text[m.end():], re.M)
    end = m.end() + nxt.start() if nxt else len(text)
    contract = text[m.start():end].strip()
    contract = contract[:min(contract_cap, int(max_len * 0.6))]
    rest = (text[:m.start()] + text[end:]).strip()
    budget = max(0, max_len - len(contract) - 2)
    head = rest[:budget] + ("\n...[truncated]" if len(rest) > budget else "")
    return f"{contract}\n\n{head}".strip()


# ─────────────────────────────────────────────
# Context'ten turetilen karakter butceleri
# ─────────────────────────────────────────────

# Anahtar agirliklari (ilk uretim / retry). Butce bu oranlara gore paylasilir.
_WEIGHTS_FIRST = {
    "project_brief": 1.0, "prd": 3.0, "architecture": 4.0, "code_files": 3.0,
    "repomap": 1.5, "codebase_graph": 1.5, "QA_FEEDBACK": 1.5, "last_test_error": 1.0,
    "test_report": 1.5, "optimization_report": 1.0, "MISSING_FILES": 1.0, "WRITE_FEEDBACK": 2.5,
}
_WEIGHTS_RETRY = {
    "project_brief": 0.5, "prd": 0.7, "architecture": 1.5, "code_files": 3.0,
    "repomap": 1.2, "codebase_graph": 1.0, "QA_FEEDBACK": 2.0, "last_test_error": 2.0,
    "test_report": 1.0, "optimization_report": 1.0, "MISSING_FILES": 1.0, "WRITE_FEEDBACK": 2.5,
}
_DEFAULT_WEIGHT = 1.0
_MIN_KEY_CHARS = 300
_CHARS_PER_TOKEN = 3.0
_HEADROOM = 0.85          # system prompt + etiketler icin pay (sert tavan)
_HARD_CEILING_CHARS = 30000
_RETRY_SCALE = 0.6        # retry toplam butcesi ilk uretimden kucuk


def _model_ctx_and_out(model: str) -> tuple[int, int]:
    """(context penceresi, max_output_tokens); import/ayar hatasinda guvenli varsayilan."""
    try:
        from llm_client import get_model_context_window
        ctx = int(get_model_context_window(model))
    except Exception:
        ctx = 8192
    try:
        from settings import settings
        out = int(settings.max_output_tokens)
    except Exception:
        out = 4096
    return ctx, out


def compute_total_char_budget(ctx: int, max_out: int, retry: bool = False) -> int:
    """(ctx - max_out - 512) * 3.0 karakter, %85 pay ile ve 30k sert tavanla."""
    raw = max(0, (int(ctx) - int(max_out) - 512)) * _CHARS_PER_TOKEN
    total = int(min(raw * _HEADROOM, _HARD_CEILING_CHARS))
    if retry:
        total = int(total * _RETRY_SCALE)
    return max(1500, total)


def allocate_char_limits(lengths: dict, total: int, retry: bool = False) -> dict:
    """
    Mevcut anahtarlara (uzunluklari `lengths`) agirliga gore pay dagitir.
    Payindan kisa olan anahtar kendi uzunlugunu alir, artan butce digerlerine dagilir.
    Toplam sinir `total`'i asmaz (min 300 karakter/anahtar tabani haric).
    """
    weights = _WEIGHTS_RETRY if retry else _WEIGHTS_FIRST
    remaining = {k: weights.get(k, _DEFAULT_WEIGHT) for k in lengths}
    limits: dict = {}
    budget = float(total)
    while remaining:
        wsum = sum(remaining.values())
        shares = {k: budget * w / wsum for k, w in remaining.items()}
        small = [k for k in remaining if lengths[k] <= shares[k]]
        if not small:
            for k in remaining:
                limits[k] = max(_MIN_KEY_CHARS, int(shares[k]))
            break
        for k in small:
            limits[k] = lengths[k]
            budget -= lengths[k]
            del remaining[k]
    return limits


_FENCE_RE = re.compile(r"```[^\n]*\n.*?(?:```|\Z)", re.S)


def strip_code_blocks(text: str) -> str:
    """QA geri bildiriminden fenced kod bloklarini cikar, bulgu metnini koru."""
    out = _FENCE_RE.sub("[kod blogu cikarildi]", text or "")
    return re.sub(r"(\[kod blogu cikarildi\]\s*){2,}", "[kod blogu cikarildi]\n", out).strip()


def build_agent_prompt(
    agent: AgentDefinition,
    context: dict,
    current_files: list[str],
) -> str:
    """
    Her agent icin gorev promptu olusturur.
    Akilli context filtreleme ve boyut budama yaparak 40K'lik siskinlikleri onler.
    """
    parts = []

    # Ajanin bekledigi alanlar veya genel kritik alanlar
    allowed_keys = set(agent.expects_input or [])
    # Otomatik hata/geri bildirim anahtarlarini her zaman ekle (TUM rollere gider,
    # cunku bunlar geri bildirim niteligindedir ve her rol icin anlamlidir)
    allowed_keys.update({"QA_FEEDBACK", "last_test_error", "STUCK_ALERT", "OPTIMIZER_FEEDBACK", "WRITE_FEEDBACK"})
    # OPTIMIZE_MODE ve MISSING_FILES SADECE kod yazan rollere anlamlidir
    # (PM/Architect/QA/Reviewer/Doc gibi kod uretmeyen rollere gonderilmesi
    # alakasiz/yanlis yonlendirici talimat sizmasina yol acar).
    if agent.role_type in ("developer", "optimizer"):
        allowed_keys.update({"OPTIMIZE_MODE", "MISSING_FILES"})
    if "all_previous" in allowed_keys:
        allowed_keys = set(context.keys())

    is_retry = bool(context.get("QA_FEEDBACK") or context.get("last_test_error") or context.get("STUCK_ALERT") or context.get("WRITE_FEEDBACK"))

    if is_retry:
        # QA_FEEDBACK varsa mükerrer yükleri (duplicate) ayıkla:
        if "QA_FEEDBACK" in context:
            if "last_test_error" in context and context.get("last_test_error") in context.get("QA_FEEDBACK", ""):
                allowed_keys.discard("last_test_error")
            if agent.role_type == "developer":
                allowed_keys.discard("prd")  # Developer retry'da PRD'ye değil koda odaklanır

    # Developer QA'nin kod bloklarini gormez (kopyalayip bozuk kodu tekrarlamasin); bulgu metni kalir
    if agent.role_type == "developer" and context.get("QA_FEEDBACK"):
        context = dict(context)
        context["QA_FEEDBACK"] = strip_code_blocks(context["QA_FEEDBACK"])

    # Agent task (butce hesabinda yer ayrilir)
    task_hint = _task_hint(agent)
    # If QA Feedback exists, enforce STRICT REPAIR constraint on developer
    if agent.role_type == "developer" and ("QA_FEEDBACK" in context or "last_test_error" in context or "WRITE_FEEDBACK" in context):
        task_hint = _developer_repair_hint()

    # Context'ten turetilen toplam karakter butcesi
    ctx_tokens, max_out = _model_ctx_and_out(agent.model)
    total_budget = compute_total_char_budget(ctx_tokens, max_out, retry=is_retry)

    # CURRENT FILES: karakterle de sinirli
    files_snippet = ""
    if current_files:
        files_cap = max(300, min(1500, int(total_budget * 0.06)))
        kept, used = [], 0
        for line in current_files[:40]:
            if used + len(line) + 1 > files_cap:
                break
            kept.append(line)
            used += len(line) + 1
        files_snippet = "\n".join(kept)
        if len(kept) < len(current_files):
            files_snippet += f"\n... and {len(current_files) - len(kept)} more files"

    # Gorev + dosya listesi payini dus, kalani anahtarlara dagit
    fixed = len(task_hint) + len(files_snippet)
    ctx_budget = max(int(total_budget * 0.5), total_budget - fixed)

    present = {k: v for k, v in context.items() if k in allowed_keys and v and v.strip()}
    char_limits = allocate_char_limits({k: len(v) for k, v in present.items()}, ctx_budget, retry=is_retry)

    # Baglamlari sec ve ekle
    for key, value in context.items():
        if key not in present:
            continue
        label = _context_label(key)
        max_len = char_limits.get(key, _MIN_KEY_CHARS)
        if len(value) > max_len:
            snippet = _truncate_keep_contract(value, max_len) if key == "architecture" else value[:max_len] + "\n...[truncated]"
        else:
            snippet = value
        parts.append(f"=== {label} ===\n{snippet}")

    if files_snippet:
        parts.append(f"=== CURRENT FILES ===\n{files_snippet}")

    parts.append(f"=== TASK ===\n{task_hint}")
    # Dil kuralları en sona: küçük modeller son talimatı en iyi uygular; rol şablonundaki
    # Python varsayımlarını (pytest, tests/, requirements.txt) geçersiz kılar.
    if context.get("STACK_RULES"):
        parts.append(f"=== LANGUAGE RULES (override any conflicting rule above) ===\n{context['STACK_RULES']}")

    return "\n\n".join(parts)


def _developer_repair_hint() -> str:
    """Developer retry gorevi: yalnizca hatada adi gecen dosyalar duzeltilir."""
    return (
        "REPAIR TASK: Fix ONLY the files named in QA TEST FEEDBACK, PHYSICAL TEST ERROR or SYSTEM FEEDBACK. "
        "Do not touch other working files. Never write or edit files under tests/ (QA owns them); "
        "if a test is wrong, fix the application code or report it in a short note.\n\n"
        "Rules:\n"
        "1. In @dataclass models, required fields (no default) come first; fields with defaults come last.\n"
        "2. Keep the contract: do not delete fields/methods other modules rely on.\n"
        "3. Use the real module paths from the codebase map; never invent directory names.\n"
        "4. One shared db/app object per the architecture contract; model files import it, never re-create it.\n"
        "5. Do not add re-exports to __init__.py; import only names that exist in the contract/codebase map.\n"
        "6. Existing file: send ONLY the functions/classes you change (each complete, plus any new import lines) "
        "under the file's header line `# FILE: app.py` (use the language's line comment, e.g. `// FILE:` for JS/TS); "
        "the harness merges them by name and keeps everything else.\n"
        "7. If SYSTEM FEEDBACK ON YOUR LAST OUTPUT lists a file, output the COMPLETE file under its header.\n"
        "8. The USER REQUEST is the source of truth for names, signatures, endpoints and fields.\n"
        "Only code blocks, no conversational filler.\n"
        "OUTPUT LANGUAGE: Turkish for any short notes."
    )


def _context_label(key: str) -> str:
    labels = {
        "project_brief"      : "USER REQUEST (SOURCE OF TRUTH: if the PRD/architecture below contradicts it, follow this)",
        "prd"                : "PRODUCT REQUIREMENTS DOCUMENT (PRD)",
        "architecture"       : "ARCHITECTURAL DESIGN",
        "code_files"         : "CURRENT CODE SUMMARY",
        "repomap"            : "CODEBASE MAP & GRAPH",
        "codebase_graph"     : "CODEBASE KNOWLEDGE GRAPH",
        "web_research"       : "WEB & GITHUB RESEARCH RESULTS",
        "test_report"        : "TEST REPORT",
        "security_report"    : "SECURITY REPORT",
        "documentation"      : "DOCUMENTATION",
        "all_previous"       : "PREVIOUS OUTPUTS",
        "profiling_log"      : "PROFILING EXECUTION LOG",
        "optimization_report": "OPTIMIZATION REPORT",
        "OPTIMIZE_MODE"      : "OPTIMIZE MODE DIRECTIVE",
        "QA_FEEDBACK"        : "QA TEST FEEDBACK",
        "STUCK_ALERT"        : "APPROACH CHANGE ALERT",
        "OPTIMIZER_FEEDBACK" : "OPTIMIZER FEEDBACK",
        "last_test_error"    : "PHYSICAL TEST ERROR",
        "MISSING_FILES"      : "MISSING ARCHITECTURAL FILES NOT YET CREATED",
        "WRITE_FEEDBACK"     : "SYSTEM FEEDBACK ON YOUR LAST OUTPUT",
    }
    return labels.get(key, key.upper())


def _task_hint(agent: AgentDefinition) -> str:
    hints = {
        "product_manager"     : "Prepare a complete and comprehensive PRD based on the project brief above. Request web/doc research if needed. Present your output to the user in fluent Turkish.",
        "software_architect"  : "Read the USER REQUEST (and the PRD if present) and prepare a modular Architectural Design Document. Present your document and explanations to the user in fluent Turkish.",
        "developer"           : (
            "Write the application code described in the architecture. Never write files under tests/ (QA owns them).\n\n"
            "Every code block must start with a file header on its FIRST line, inside the block "
            "(the language's line comment, e.g. `// FILE:` for JS/TS). Example:\n"
            "```python\n# FILE: app.py\n...\n```\n"
            "Without the header the file cannot be saved.\n\n"
            "Existing file: send ONLY the functions/classes you change (each complete, plus any new import "
            "lines) under its file header; the harness merges them by name and keeps the rest.\n"
            "New file: write the complete file. No TODOs or bare pass statements.\n"
            "OUTPUT LANGUAGE: Turkish for user-facing notes."
        ),
        "qa_tester"           : (
            "Inspect the generated code and write pytest tests. Write ONLY files under tests/ (including tests/conftest.py), "
            "each with a `# FILE: tests/test_x.py` header, plus a short '## Bulgular' findings list. "
            "Pass/fail is decided by pytest, not by your text. OUTPUT LANGUAGE: Turkish for findings."
        ),
        "reviewer"            : (
            "Fix the issues mentioned in the QA report. Perform surgical fixes on existing files using "
            "<<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE blocks instead of rewriting entire files. "
            "Add a CHANGELOG_ENTRY. Present explanations to the user in fluent Turkish."
        ),
        "optimizer"           : (
            "Carefully examine the PROFILING EXECUTION LOG and CODEBASE GRAPH. "
            "Identify hot-spots. Optimize only the relevant functions using SEARCH/REPLACE blocks. "
            "End your report with STATUS: OPTIMIZED or STATUS: NEEDS_MORE. Present explanations in fluent Turkish."
        ),
        "security_auditor"    : "Inspect the code for security vulnerabilities following OWASP Top 10 and write a report. Present findings in fluent Turkish.",
        "documentation_writer": "Write README.md, API.md, and CONTRIBUTING.md for the project. Present explanations in fluent Turkish.",
        "devops_engineer"     : "Write Dockerfile, docker-compose.yml, and GitHub Actions CI pipeline. Present explanations in fluent Turkish.",
        "custom"              : "Perform your task using all the context provided above. Present responses to the user in fluent Turkish.",
    }
    return hints.get(agent.role_type, "Fulfill your task. Present user-facing responses in fluent Turkish.")




def extract_changelog(text: str) -> str:
    """CHANGELOG_ENTRY bolumunu ayristir."""
    m = re.search(r"##\s*CHANGELOG_ENTRY\n(.*?)(?=\n##\s|\Z)", text, re.DOTALL)
    return m.group(1).strip() if m else text[:500]


def extract_pipeline_marker(text: str) -> Optional[str]:
    """
    Koordinator agenttan PIPELINE_START isaretini ara.
    Dondur: refined proje ozeti (varsa), yoksa None.
    """
    m = re.search(r"##PIPELINE_START##\n?(.*?)(?:##PIPELINE_END##|\Z)", text, re.DOTALL)
    return m.group(1).strip() if m else None
