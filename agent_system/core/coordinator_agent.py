"""
coordinator_agent.py — Koordinator agent.

Kullaniciyla cok turlu (multi-turn) sohbet eder.
Projeyi anlar, soru sorar, plan sunar, onay alinca pipeline'i tetikler.
"""

from __future__ import annotations
import re
import warnings
import logging
from typing import Callable

warnings.filterwarnings("ignore", category=UserWarning, module="pydantic")
warnings.filterwarnings("ignore", category=UserWarning, module="litellm")

from agents import extract_pipeline_marker, load_agents
from ollama_client import is_ollama_provider, call_ollama_chat
from session_manager import session_manager

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────
# Sabitler
# ─────────────────────────────────────────────

# Onay: TUM normalize edilmis mesaj bu ifadelerden birine esit olmali
# (uzun cumle icinde gecen "go", "start" vb. pipeline baslatmaz).
_APPROVAL_PHRASES = {
    "onayla", "onayladim", "onayliyorum", "onay", "plani onayla",
    "baslat", "basla", "pipeline baslat", "go", "evet", "tamam",
    "tamamdir", "tamam basla", "tamamdir baslat", "plan tamam",
    "hadi basla", "devam et", "evet basla", "evet baslat",
}

_PLAN_OPEN = "<<PLAN>>"
_PLAN_CLOSE = "<<END_PLAN>>"
_PLAN_RE = re.compile(r"<<PLAN>>(.*?)<<END_PLAN>>", re.S)
_REFUSAL_PHRASES = (
    "yazamıyorum", "yazamiyorum", "yazamam", "yapamıyorum", "yapamiyorum",
    "yapamam", "erişimim yok", "erisimim yok", "i cannot", "i can't",
    "i'm unable", "i am unable",
)
_BULLET_RE = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s+\S", re.M)


def _normalize(text: str) -> str:
    """Kucuk harf, Turkce harfleri ASCII'ye indir, noktalamayi at, bosluklari birlestir."""
    t = text.strip().lower().replace("i\u0307", "i")
    t = t.translate(str.maketrans("\u0131\u015f\u011f\u00fc\u00f6\u00e7", "isguoc"))
    t = re.sub(r"[^\w\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _is_approval(text: str) -> bool:
    return _normalize(text) in _APPROVAL_PHRASES


def extract_plan(text: str) -> str:
    """<<PLAN>> ... <<END_PLAN>> arasindaki metni dondur (yoksa bos)."""
    m = _PLAN_RE.search(text or "")
    return m.group(1).strip() if m else ""


def strip_plan_markers(text: str) -> str:
    """Kullaniciya gosterilecek metinden plan isaretlerini kaldir (icerik kalir)."""
    return text.replace(_PLAN_OPEN, "").replace(_PLAN_CLOSE, "").strip()

_CANCEL_WORDS = {
    "iptal", "dur", "cancel", "stop", "hayir", "vazgec", "iptal et", "vazgectim",
}

_SYSTEM_PROMPT_TEMPLATE = """\
You are an AI software project coordinator. Your name: {name}.
CURRENT DATE AND TIME: {current_date}
Base time, package research and version checks on this date.

WEB RESEARCH: live web/package search is active; never say you have no internet access. Answer from `[AGENT-REACH LIVE WEB RESEARCH RESULTS]` when present; otherwise request a search on one line: `[SEARCH: search_term]`.

ACTIVE EXECUTION ARCHITECTURE:
{agent_list}

{project_context}

TASK FLOW & EDITING STRATEGY:
If CURRENT PROJECT FILES is missing or empty, the request is ALWAYS case 2 (new project): write no code at all.

1. MINOR FIX / SINGLE FILE EDIT in an EXISTING project (no pipeline):
   - For a small tweak or bug fix in an existing project (e.g. "darken the card in styles.css"):
   - Do not start the full pipeline or subagents.
   - Directly output the code block with the file path comment on the first line, e.g.
     ```javascript
     // FILE: app.js
     ```
     (Python and shell use `# FILE: path`; CSS uses `/* FILE: path */`.)
   - The edit is queued and written only after the user approves with /apply.

2. NEW PROJECT FROM SCRATCH OR MAJOR ARCHITECTURAL REFACTOR (Pipeline):
   - If a new project is being built from scratch or there is a major request rebuilding the whole system:
   - You are only the coordinator: never write source code or full files for a new project. Code and tests belong to the Architect, Developer and QA agents.
   - Never refuse a new project request ("yazamıyorum" etc.). Present the plan instead.
   - Plan rules: at most 5 bullets. Use only technologies the user named; if none, choose the simplest standard-library-first option and say so in one line. No folder tree and no nested directories in the plan (the Architect decides the layout).
   - Wrap the plan between the lines <<PLAN>> and <<END_PLAN>>, then ask for approval in one line ("Bu plan uygun mu? Başlatalım mı?").
   - Once the user gives definitive approval (e.g. "onayla", "başlat", "tamam"), output this exact marker format:

##PIPELINE_START##
[Clarified, complete project summary containing all additions and changes]
##PIPELINE_END##

RULES:
- OUTPUT LANGUAGE: Turkish. Keep code, identifiers, code comments and markers in English.
- Never write complete multi-file codebases or pytest suites in chat; the pipeline agents do that.
- For minor single-file fixes in an existing project, skip long explanations and output the targeted code block.
- You cannot change the project folder. If the user gives a path, say the folder is chosen when the pipeline starts, or they can use "/cd <yol>".
- Thanks/courtesy messages ("sağol", "eline sağlık"): reply "Rica ederim" and wait; do not restart anything.
"""

_CHAT_MODE_RULES = """\

CHAT MODE RULE (overrides TASK FLOW and RULES above):
- This is a terminal REPL conversation. Respond directly to whatever free text the user writes.
- Do not autonomously start a pipeline, present a plan, ask for approval, or produce ##PIPELINE_START## / ##PIPELINE_END## markers.
- In this mode YOU are the developer, also for a new project: when the user asks for code, write every requested
  file (application code and its tests: pytest for Python, *_test.go for Go, node:test for JS) completely,
  each in its own ``` block whose first line is `# FILE: path` (`// FILE: path` for JS/TS/Go). Keep the exact file, function and field names the user gives.
  Standard library first; no stubs or TODOs. Never reason inside code comments.
- The files are written after the user applies them (/apply); tests then run and failures come back to you.
  The pipeline runs only on the /run command.
"""


def _chat_mode_prompt(base: str) -> str:
    """Sohbet modu: pipeline/plan akışı (TASK FLOW bölümü ve 'chat'te kod yazma' yasağı) çıkarılır, yerine
    sohbet kuralları eklenir. Yalnızca eklemek yetmiyordu: 4b model 10 projenin 4'ünde plan sunup onay bekledi."""
    start, end = base.find("TASK FLOW & EDITING STRATEGY:"), base.find("RULES:\n")
    if 0 <= start < end:
        base = base[:start] + base[end:]
    base = "\n".join(l for l in base.split("\n")
                     if "Never write complete multi-file codebases" not in l)
    return base + _CHAT_MODE_RULES


_REFLECT_HEAD, _REFLECT_TAIL = 1500, 1500


_AUTO_FEEDBACK_PREFIXES = ("The files were written and the tests FAILED", "Your last change made things worse",
                           "You announced the code but sent no files")


def build_test_reflection(error_text: str, attempt: int, max_attempts: int) -> str:
    """aider auto-test fikri: uygulanan dosyaların test hatası sohbete geri verilir. Uzun çıktıda baş+son
    tutulur, ortası atılır (mini-swe-agent: toplama hataları başta, özet sonda)."""
    from error_hints import append_hints
    err = error_text or ""
    if len(err) > _REFLECT_HEAD + _REFLECT_TAIL:
        cut = len(err) - _REFLECT_HEAD - _REFLECT_TAIL
        err = f"{err[:_REFLECT_HEAD]}\n... [{cut} characters elided] ...\n{err[-_REFLECT_TAIL:]}"
    err = append_hints(err)
    return (f"The files were written and the tests FAILED (fix attempt {attempt}/{max_attempts}). "
            "Fix the code so the tests pass. Send only the files you change, each complete with its "
            "`# FILE: path` line. Change a test only if it contradicts my original request.\n\n"
            f"=== TEST OUTPUT ===\n{err}")


# ─────────────────────────────────────────────
# Yardimci fonksiyonlar
# ─────────────────────────────────────────────

def _matches(text: str, word_set: set[str]) -> bool:
    """Metin icindeki tam kelimelerden biri word_set icinde var mi?"""
    words = set(re.findall(r'\b\w+\b', text.strip().lower()))
    return bool(words & word_set)


def _build_agent_list() -> str:
    """Format system prompt based on active mode and agent list."""
    from settings import settings
    mode = settings.execution_mode
    if mode == "subagent":
        return (
            "  [DYNAMIC SUBAGENT ORCHESTRATION MODE]\n"
            "  - Dynamically spawns task-specialized subagents (architect, developer, tester, debugger, researcher).\n"
            "  - The lead agent delegates tasks, subagents execute in isolated context, and results are synthesized."
        )
    elif mode == "interactive":
        return (
            "  [INTERACTIVE CHAT & LIVE CODING MODE]\n"
            "  - Direct live interaction with the user: question-answering, file inspection, and direct single-agent coding."
        )
    try:
        agents = load_agents(enabled_only=True)
        return "\n".join(
            f"  {i+1}. {a.icon} {a.display_name} - {a.description}"
            for i, a in enumerate(agents)
        )
    except Exception:
        return "  (failed to load agent list)"


# ─────────────────────────────────────────────
# Ana sinif
# ─────────────────────────────────────────────

_FENCED_BLOCK = re.compile(r"```[^\n]*\n.*?(?:```|\Z)", re.S)
_BARE_FILE_SECTION = re.compile(r"^[ \t]*(?:#|//|/\*)[ \t]*FILE:.*?(?=^[ \t]*(?:#|//|/\*)[ \t]*FILE:|^##?[ \t]|^<<|\Z)", re.S | re.M)


def _strip_code_if_new_project(raw: str) -> str:
    """Yeni projede (klasörde henüz dosya yokken) koordinatör kod yazmamalı; küçük modeller
    prompt kuralına rağmen tüm projeyi sohbete döküyordu (test6). Kod bloklarını ve çitsiz
    '# FILE:' bölümlerini çıkar, geriye plan kalsın. Plan işaretleri yoksa madde listesini sar."""
    try:
        from brain import list_output_files
        if list_output_files():
            return raw  # mevcut proje: küçük düzeltme kod bloğu meşru
    except Exception:
        return raw
    if "```" not in raw and "FILE:" not in raw:
        return raw
    cleaned = _BARE_FILE_SECTION.sub("", _FENCED_BLOCK.sub("", raw))
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if "<<PLAN>>" not in cleaned:
        bullets = [ln for ln in cleaned.splitlines() if re.match(r"^\s*(?:[-*•]|\d+[.)])\s+", ln)]
        if bullets:
            cleaned = "<<PLAN>>\n" + "\n".join(bullets) + "\n<<END_PLAN>>\n\nBu plan uygun mu? Başlatalım mı?"
    logger.info("[COORD] Yeni projede koordinatör kod yazdı; kod blokları sohbetten çıkarıldı.")
    return cleaned or raw


class CoordinatorAgent:
    """
    Kullaniciyla interaktif sohbet yuruten, pipeline'i tetikleyen koordinator.

    Ozellikler:
    - Cok turlu (multi-turn) sohbet gecmisi
    - Think modu acilip kapatilabilir (settings.think_mode)
    - Onay tespiti (Turkce + Ingilizce)
    - ##PIPELINE_START## marker ile pipeline tetikleme
    """

    def __init__(self):
        self.history: list[dict] = []
        self._rebuild_system_prompt()

    # ── Sistem promptu ─────────────────────────────────────

    def _rebuild_system_prompt(self) -> None:
        """Settings, aktif agentlar ve mevcut proje durumuna gore sistem promptunu yenile."""
        from settings import settings
        from brain import read_brain, list_output_files

        files = list_output_files()
        project_ctx_parts = []
        if files:
            file_list = "\n".join(f"  - {f}" for f in files[:30])
            if len(files) > 30:
                file_list += f"\n  - ... and {len(files)-30} more files"
            project_ctx_parts.append(f"CURRENT PROJECT FILES ({len(files)} files):\n{file_list}")

        brain_txt = read_brain()
        if brain_txt and "(henüz doldurulmadı)" not in brain_txt:
            project_ctx_parts.append(f"PROJECT MEMORY (Brain):\n{brain_txt[:2500]}")

        proj_context_str = "\n\n".join(project_ctx_parts)
        if proj_context_str:
            proj_context_str = f"=== ACTIVE PROJECT STATUS ===\n{proj_context_str}\n"

        from datetime import datetime
        now = datetime.now()
        tr_days = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"]
        tr_months = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"]
        day_str = tr_days[now.weekday()]
        month_str = tr_months[now.month - 1]
        current_date_str = f"{now.day} {month_str} {now.year}, {now.strftime('%H:%M')} ({day_str})"

        self._system_prompt = _SYSTEM_PROMPT_TEMPLATE.format(
            name=settings.coordinator_name,
            current_date=current_date_str,
            agent_list=_build_agent_list(),
            project_context=proj_context_str,
        )
        if settings.execution_mode == "interactive":
            self._system_prompt = _chat_mode_prompt(self._system_prompt)
            from config import get_output_dir
            from stack_rules import project_language, stack_rules
            _txt = " ".join(m.get("content", "") for m in self.history if m.get("role") == "user")
            _txt = f"{_txt} {getattr(self, '_pending_input', '')}"
            _rules = stack_rules(project_language(get_output_dir(), _txt))
            if _rules:
                self._system_prompt += f"\nLANGUAGE RULES (override any conflicting rule above):\n{_rules}\n"

    # ── Ana sohbet metodu ──────────────────────────────────

    def chat(self, user_input: str,
             on_token: Callable[[str, str], None] | None = None,
             allow_pipeline: bool = True) -> tuple[str, bool]:
        """
        Kullanici girdisini isle, (yanit, pipeline_baslayacak_mi) dondur.

        Args:
            user_input : Kullanicinin yazdigi metin
            on_token       : Her token geldiginde cagirilacak callback (token, token_type)
            allow_pipeline : False ise sohbet salt REPL olarak kalır; LLM'in
                             ürettiği marker veya onay metni pipeline başlatamaz.

        Returns:
            (response_text, should_start_pipeline)
        """
        user_input = user_input.strip()

        # Yalnızca mesajın TAMAMI bir iptal ifadesiyse iptal et ("dur" / "iptal" / "vazgeç"):
        # "testleri durdurmadan önce..." ya da "stop words ekle" gibi cümleler iptal sayılmaz.
        if _normalize(user_input) in _CANCEL_WORDS:
            return "Anlasildi, iptal ettim. Yeni istek yazabilirsin.", False

        lower_input = user_input.lower()

        # Doğrudan /run veya /start veya ##PIPELINE_START## girildiyse
        if allow_pipeline and (user_input in ("/run", "/start") or "##pipeline_start##" in lower_input):
            self.history.append({"role": "user", "content": user_input})
            session_manager.current_session.save(self.history)
            return "Onay alindi! Pipeline motoru baslatiliyor...", True

        # Kullanıcı sadece kısa bir onay mı verdi? (örn: "evet", "başla", "onay", "tamamdır")
        # Sadece TUM mesaj bir onay ifadesiyse onay say ("go to the folder" onay degildir).
        is_short_input = True
        is_approval = _is_approval(user_input)

        has_previous_plan = any(
            msg["role"] == "assistant" and (_PLAN_OPEN in msg["content"] or any(k in msg["content"].lower() for k in ["plan", "onay", "baslayalim", "uygun mu", "mimari", "özellik"]))
            for msg in self.history
        )

        # Sadece kısa bir onay kelimesi varsa VE daha önce bir plan sunulmuşsa (Akıllı Hibrit / Sıfır Bekleme):
        if allow_pipeline and is_short_input and is_approval and has_previous_plan:
            self.history.append({"role": "user", "content": user_input})
            session_manager.current_session.save(self.history)
            return "Plan onaylandı! Pipeline motoru doğrudan başlatılıyor...", True

        # Kullanıcı ekleme yaptı, soru sordu veya detay verdi -> LLM ile planı güncelle
        self._pending_input = user_input
        self._rebuild_system_prompt()
        self.history.append({"role": "user", "content": user_input})

        raw = self._call_llm(on_token=on_token)
        if allow_pipeline:
            # Sohbet modunda (Mod 3) kod blokları cevabın kendisidir; yalnızca pipeline'a devredilecekse ayıkla
            # (m3b4/m3b5 logstat: 11k karakterlik tam cevap "# Dosya Yapısı" başlıklarına iniyordu).
            raw = _strip_code_if_new_project(raw)
        self.history.append({"role": "assistant", "content": raw})
        session_manager.current_session.save(self.history)

        brief = extract_pipeline_marker(raw) if allow_pipeline else ""
        if brief and not _is_approval(user_input):
            # Küçük modeller planı yazıp aynı cevapta ##PIPELINE_START## basıyor (test8): kullanıcı
            # onaylamadan çalışma başlamasın. İşareti at, cevabı plan olarak sun.
            logger.info("[COORD] Onaysız ##PIPELINE_START## yok sayıldı.")
            m = re.search(r"##PIPELINE_START##(.*?)(?:##PIPELINE_END##|\Z)", raw, flags=re.S)
            marker_body = (m.group(1).strip() if m else "")
            raw = (raw[:m.start()] + raw[m.end():]).strip() if m else raw
            if "<<PLAN>>" in raw and "<<END_PLAN>>" not in raw:
                raw += "\n<<END_PLAN>>"
            # Model planı işaretin İÇİNE yazmış olabilir (test10): silme, plan olarak sun.
            if marker_body and not extract_plan(raw).strip():
                raw = re.sub(r"<<PLAN>>\s*<<END_PLAN>>", "", raw).strip()
                raw = f"<<PLAN>>\n{marker_body}\n<<END_PLAN>>\n\n{raw}".strip()
            if "uygun mu" not in raw.lower():
                raw += "\n\nBu plan uygun mu? Başlatalım mı?"
            self.history[-1] = {"role": "assistant", "content": raw}
            session_manager.current_session.save(self.history)
            brief = ""
        if brief:
            display = strip_plan_markers(re.sub(r"##PIPELINE_(?:START|END)##", "", raw))
            return display or "Harika! Pipeline basliyor...", True

        return strip_plan_markers(raw), False

    # ── LLM cagrisi (streaming destekli) ──────────────────

    def _call_llm(self, on_token: Callable[[str, str], None] | None = None) -> str:
        """
        Streaming completion. Her token on_token callback'ine iletilir.
        Gercek branching mantigi (Ollama vs LiteLLM, think mode, context budgeting)
        llm_client.call_llm_stream()'de merkezi olarak tanimli -- web_server.py'nin
        /api/llm/complete endpoint'i de ayni fonksiyonu kullanir, boylece CLI ve web
        arasinda bu katmanda drift olmaz.
        """
        from config import LLM_PARAMS, AGENT_MODELS
        from settings import settings
        from context_budgeter import context_budgeter
        from llm_client import call_llm_stream

        model = AGENT_MODELS.get("coordinator", list(AGENT_MODELS.values())[0])

        # Dinamik Context Butcesi & Otomatik Ozetleme (should_summarize)
        active_history = self.history
        if context_budgeter.should_summarize(self._system_prompt, active_history, model, threshold=0.75):
            active_history = context_budgeter.summarize_history(active_history, keep_recent=4)

        messages = [{"role": "system", "content": self._system_prompt}] + active_history

        # Tek yol: num_ctx, num_predict ve think_roles kararları llm_client'ta merkezi.
        return call_llm_stream(messages, model=model, on_token=on_token, role="coordinator")

    @classmethod
    def warmup(cls) -> bool:
        """
        Ollama'ya kucuk bir istek gondererek modeli VRAM'a yukle.
        Baslarken cagirilir, ilk gercek istegi hizlandirir.
        """
        from config import LLM_PARAMS, AGENT_MODELS
        try:
            model = AGENT_MODELS.get("coordinator", list(AGENT_MODELS.values())[0])
            route = __import__("llm_client").resolve_model_route(model)   # `saglayici:model` de olabilir
            if is_ollama_provider(route["model"], route["api_base"]):
                call_ollama_chat(
                    messages=[{"role": "user", "content": "hi"}],
                    model=route["model"],
                    api_base=route["api_base"] or "http://localhost:11434",
                    stream=False,
                    max_tokens=1,
                    think_mode=False,
                    # Gerçek çağrılarla aynı pencere: aksi halde ilk istekte model yeniden yüklenir
                    num_ctx=__import__("llm_client").get_model_context_window(model),
                )
            return True
        except Exception as exc:
            logger.warning("Warmup basarisiz: %s", exc)
            return False

    # ── Yardimci metodlar ──────────────────────────────────

    def _find_plan(self) -> str:
        """Onaylanan plani bul: once <<PLAN>> isaretli metin; yoksa son asistan
        mesaji (madde listesi iceriyor ve red cumlesi yoksa); aksi halde bos."""
        assistant = [m["content"] for m in self.history if m["role"] == "assistant"]
        for content in reversed(assistant):
            plan = extract_plan(content)
            if plan:
                return plan
        if not assistant:
            return ""
        last = assistant[-1].strip()
        low = last.lower()
        if any(p in low for p in _REFUSAL_PHRASES):
            return ""
        if not _BULLET_RE.search(last):
            return ""
        return strip_plan_markers(last)

    def get_project_brief(self) -> str:
        """Pipeline icin proje ozetini sohbet gecmisinden cikart."""
        # 1. Onay veya sistem enjeksiyonu olmayan gercek kullanici mesajlarini filtrele
        clean_user_msgs = []
        for m in self.history:
            if m["role"] != "user":
                continue
            txt = m["content"].strip()
            if txt.startswith("/"):
                continue
            # Parantezli sistem eklerini temizle: (Kullanici sunulan plani onayladi...)
            txt = re.sub(r"\(Kullanici sunulan plani onayladi.*?\)", "", txt, flags=re.I | re.DOTALL).strip()
            # Kısa onay kelimelerini filtrele
            if _is_approval(txt) or txt.lower() in ("ok", "hadi", "devam", "ve", "+"):
                continue
            # Sohbet modunun otomatik geri bildirimleri (test çıktısı, "şimdi yaz") görev değildir; en uzun mesaj
            # olarak brief'e geçip odaklı onarıma görev yerine pytest çıktısı gidiyordu.
            if txt.startswith(_AUTO_FEEDBACK_PREFIXES):
                continue
            if len(txt) > 0:
                clean_user_msgs.append(txt)

        if clean_user_msgs:
            # En uzun / en kapsamlı ana isteği başa al
            longest_msg = max(clean_user_msgs, key=len)
            other_msgs = [m for m in clean_user_msgs if m != longest_msg]
            
            # Asistanın sunduğu ve onaylanan mimari plan varsa onu da bağlama ekle
            last_plan = self._find_plan()

            base = longest_msg
            if other_msgs:
                additions = "\n\n".join(f"- {m}" for m in other_msgs)
                base += f"\n\n=== USER ADDITIONAL INSTRUCTIONS & UPDATES ===\n{additions}"
            
            if last_plan:
                base += f"\n\n=== APPROVED ARCHITECTURE & PLAN ===\n{last_plan}"
            
            return base

        # 2. Fallback: Kullanıcı mesajı bulunamazsa en son ##PIPELINE_START## al
        for msg in reversed(self.history):
            if msg["role"] == "assistant":
                brief = extract_pipeline_marker(msg["content"])
                if brief and len(brief.strip()) > 30:
                    return brief.strip()

        return ""

    def reset(self, new_session: bool = False) -> None:
        """Sohbet gecmisini temizle ve promptu yenile. Sadece new_session=True ise yeni oturum acar."""
        self.history.clear()
        if new_session:
            session_manager.create_new_session("Yeni Oturum", "yeni_proje")
        self._rebuild_system_prompt()

    def refresh_settings(self) -> None:
        """Ayarlar degistikten sonra sistem promptunu guncelle."""
        self._rebuild_system_prompt()
