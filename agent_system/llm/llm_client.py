"""
llm_client.py — LLM çağrı merkezi wrapper.

Ollama için doğrudan REST client (ollama_client.py) kullanır (LiteLLM chunk parser hatalarını önler).
Bulut / API modelleri için LiteLLM completion() kullanır.
"""

import time
import math
import logging
import warnings
from typing import Optional

from litellm import completion
import litellm

from config import LLM_PARAMS, AGENT_MODELS
from ollama_client import is_ollama_provider, call_ollama_chat

# LiteLLM + Pydantic uyarılarını sustur
litellm.suppress_debug_info = True
logging.getLogger("LiteLLM").setLevel(logging.WARNING)
warnings.filterwarnings("ignore", category=UserWarning, module="pydantic")
warnings.filterwarnings("ignore", category=UserWarning, module="litellm")

logger = logging.getLogger(__name__)
import threading


# ── Engine hook noktasi ───────────────────────────────────────────────────
# Run thread'i set_token_hook(fn) ile bir callback baglar: fn(text, token_type).
# Bagli degilse hicbir sey degismez (CLI/test davranisi ayni). Hook Cancelled
# firlatarak (event_bus.check_cancel) uretimi ortasinda kesebilir.
_hook_tls = threading.local()


def set_token_hook(fn) -> None:
    """Bu thread icin LLM token hook'unu ayarla (None = kaldir)."""
    _hook_tls.fn = fn


def _emit_token(text: str, token_type: str = "content") -> None:
    fn = getattr(_hook_tls, "fn", None)
    if fn is not None and text:
        fn(text, token_type)


def _cancel_point() -> None:
    try:
        from event_bus import check_cancel
        check_cancel()
    except ImportError:
        pass


def is_local_endpoint(api_base: str = "", model: str = "") -> bool:
    """Belirtilen api_base veya model yerel (localhost / llama.cpp / ollama / lm_studio) mi?"""
    b = (api_base or "").lower()
    m = (model or "").lower()
    # Açık bulut sağlayıcıları kesinlikle yerel değildir
    if any(k in b for k in ("nvidia.com", "openrouter.ai", "moonshot.cn", "deepseek.com", "openai.com", "anthropic.com", "googleapis.com")):
        return False
    if any(k in m for k in ("openrouter/", "moonshot/", "anthropic/", "gemini/")):
        return False
    return (
        any(k in b for k in ("localhost", "127.0.0.1", "0.0.0.0", ":8080", ":11434", ":1234"))
        or any(k in m for k in ("ollama", "llama_cpp", "lm_studio"))
    )


class ColdStartWatcher:
    """
    Bulut API veya yerel model çağrılarında cold start / gecikmeleri
    terminalde şeffaf ve canlı sayaçla gösteren yardımcı bağlam yöneticisi.
    """
    def __init__(self, model_name: str, threshold: float = 4.0, api_base: str = ""):
        self.model_name = model_name
        self.threshold = threshold
        self.api_base = api_base
        self.is_local = is_local_endpoint(api_base, model_name)
        self._stop_event = threading.Event()
        self._thread = None
        self._start_time = 0.0

    def __enter__(self):
        self._start_time = time.time()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=0.2)
        elapsed = time.time() - self._start_time
        if elapsed >= self.threshold:
            print(f" (Tamamlandı: {elapsed:.1f}s)", flush=True)

    def _run(self):
        if self.is_local:
            # Yerel model (llama.cpp, Ollama, LM Studio)
            # Yerel modellerde bulut kuyruğu veya cold-start olmaz.
            # İlk saniyeler prompt evaluation (prefill), sonrasında yanıt üretimi gerçekleşir.
            local_intervals = [3, 8, 15, 25, 40, 60, 90, 120, 150, 180, 240, 300]
            idx = 0
            while not self._stop_event.is_set():
                elapsed = int(time.time() - self._start_time)
                if idx < len(local_intervals) and elapsed >= local_intervals[idx]:
                    target = local_intervals[idx]
                    if target <= 4:
                        print(f"\n  [INFO] 🧠 Yerel model promptu işliyor ({elapsed}s)...", end="", flush=True)
                    else:
                        print(f"\n  [INFO] ⚡ Yerel model yanıtı üretiyor ({elapsed}s)...", end="", flush=True)
                    idx += 1
                time.sleep(0.5)
        else:
            # Bulut sağlayıcı (OpenRouter, NVIDIA, Kimi vb.)
            intervals = [4, 8, 15, 25, 40, 60, 90]
            idx = 0
            while not self._stop_event.is_set():
                elapsed = int(time.time() - self._start_time)
                if idx < len(intervals) and elapsed >= intervals[idx]:
                    target = intervals[idx]
                    if target <= 8:
                        print(f"\n  [INFO] ⏳ Sağlayıcıya bağlanıldı, yanıt bekleniyor ({elapsed}s)...", end="", flush=True)
                    elif target <= 20:
                        print(f"\n  [INFO] 🚀 Model uyandırılıyor (Cold-Start / Kuyruk bekleniyor - {elapsed}s)...", end="", flush=True)
                    else:
                        print(f"\n  [INFO] ⏳ Bulut sağlayıcı kuyruğu yoğun ({elapsed}s), lütfen bekleyin...", end="", flush=True)
                    idx += 1
                time.sleep(0.5)



# ─── Bilinen modeller için genel fallback context window sözlüğü ────────────
_KNOWN_MODEL_CONTEXT: dict[str, int] = {
    # Yerel Modeller (Ollama default KV-cache optimize: 4096 / 8192)
    "qwen3.5:4b": 8192,
    "qwen2.5-coder:7b": 8192,
    "qwen2.5-coder:14b": 8192,
    "qwen3.8:27b": 4096,
    "qwen3:27b": 4096,
    "deepseek-r1:8b": 8192,
    "deepseek-r1:14b": 8192,
    "deepseek-r1:32b": 4096,
    "ornith-1.5:9b": 8192,
    # Kimi / Moonshot
    "kimi-k2": 131072,
    "moonshot-v1-8k": 8192,
    "moonshot-v1-32k": 32768,
    "moonshot-v1-128k": 131072,
    # OpenRouter / Cloud
    "qwen3-235b": 32768,
    "qwen2.5-coder-32b": 32768,
    "claude-3.5-sonnet": 200000,
    "gpt-4o": 128000,
    "gemini-2.0-flash": 1000000,
    "deepseek-r1": 65536,
}


def estimate_tokens(text: str) -> int:
    """
    Türkçe ve İngilizce metinler için güvenli (muhafazakâr) token tahmini.
    Türkçe eklemeli yapısı ve karakter/token oranı göz önüne alınarak
    len(text) / 3.2 formülü ve tavan yuvarlama (ceil) kullanılır.
    """
    if not text:
        return 0
    return math.ceil(len(text) / 3.2)


def _ollama_configured_ctx() -> int:
    """settings.ollama_num_ctx (varsayilan 16384)."""
    try:
        from settings import settings as _s
        return int(_s.ollama_num_ctx)
    except Exception:
        return 16384


def _explicit_model_ctx(clean_name: str) -> int:
    """providers_config.json'da bu model icin ACIK tanimli context (yoksa 0)."""
    try:
        from config import load_providers
        data = load_providers()
        for p_data in data.get("providers", {}).values():
            for m_key, ctx_val in p_data.get("model_context_windows", {}).items():
                if m_key.lower() == clean_name:
                    return int(ctx_val)
    except Exception:
        pass
    return 0


def think_enabled_for(role: Optional[str]) -> bool:
    """Think yalnizca global think_mode acik VE rol settings.think_roles icindeyse acilir."""
    try:
        from settings import settings as _s
        if not _s.think_mode:
            return False
        return _resolve_role(role) in set(_s.think_roles)
    except Exception:
        return False


def _resolve_role(name: Optional[str]) -> str:
    """call_llm'e gelen agent_name bazen rol tipi ('developer'), bazen ajan kimliği ('agent-003')
    ya da görünen ad ('Yazilim Gelistirici') olur. think_roles eşleşmesi için rol tipine çevir."""
    name = (name or "").strip()
    if not name:
        return ""
    try:
        from agents import load_agents
        for a in load_agents(enabled_only=False):
            if name in (a.role_type, a.id, a.display_name):
                return a.role_type
    except Exception:
        pass
    return name


def compute_max_output(ctx: int, prompt_tokens: int, max_output: Optional[int] = None) -> int:
    """
    num_predict / max_tokens hesabi: min(max_output_tokens, ctx - prompt - 256).
    Hicbir zaman <= 0 donmez; prompt pencereye sigmiyorsa uyari loglanir ve 256 doner.
    """
    if max_output is None:
        try:
            from settings import settings as _s
            max_output = int(_s.max_output_tokens)
        except Exception:
            max_output = 4096
    avail = int(ctx) - int(prompt_tokens) - 256
    if avail <= 0:
        logger.warning(
            "[CONTEXT] Prompt (%d tok) pencereyi (%d tok) dolduruyor; cikti icin yer yok, 256 tok minimum kullaniliyor.",
            prompt_tokens, ctx,
        )
        return 256
    return max(1, min(int(max_output), avail))


# Backoff sinirlari: tek gecikme ve tek mantiksal cagri icin toplam bekleme
MAX_BACKOFF_DELAY = 30.0
MAX_TOTAL_BACKOFF = 300.0


def next_backoff(delay: float, waited: float) -> tuple[float, float, bool]:
    """
    (bu sefer beklenecek sure, sonraki gecikme, devam edilsin mi) dondurur.
    Gecikme MAX_BACKOFF_DELAY ile sinirli, toplam bekleme MAX_TOTAL_BACKOFF ile sinirli.
    """
    sleep_for = min(delay, MAX_BACKOFF_DELAY)
    if waited + sleep_for > MAX_TOTAL_BACKOFF:
        return 0.0, sleep_for, False
    return sleep_for, min(sleep_for * 2, MAX_BACKOFF_DELAY), True


class MissingProviderKey(ValueError):
    """`saglayici:model` ile seçilen bulut sağlayıcının anahtarı tanımlı değil (tekrar denemek düzeltmez)."""


def _routed_provider(model_name: str):
    """`saglayici:model` biçimindeki model adını çözer. Sol taraf providers_config.json'da tanımlı bir sağlayıcı
    adıysa (adında `/` yoksa) (sağlayıcı yapılandırması, model adı) döner; değilse None (Ollama'nın
    `qwen3.5:9b` gibi etiketleri de None'a düşer)."""
    if not model_name or ":" not in model_name:
        return None
    name, rest = model_name.split(":", 1)
    if not name or "/" in name or not rest:
        return None
    try:
        from config import load_providers, get_provider_config
        if name not in load_providers().get("providers", {}):
            return None
        return get_provider_config(name), rest
    except Exception:
        return None


def resolve_model_route(model_name: str) -> dict:
    """Bir modelin hangi adrese/anahtarla ve LiteLLM'e hangi adla gönderileceğini döndürür.
    `saglayici:model` -> o sağlayıcının api_base/api_key'i, ad `<model_prefix>/model`.
    Önek yoksa bugünkü davranış: etkin sağlayıcı (LLM_PARAMS)."""
    routed = _routed_provider(model_name)
    if not routed:
        return {"model": model_name, "api_base": LLM_PARAMS.get("api_base", ""),
                "api_key": LLM_PARAMS.get("api_key", ""), "provider": LLM_PARAMS.get("provider", "")}
    cfg, rest = routed
    if cfg.get("requires_key") and not (cfg.get("api_key") or "").strip():
        raise MissingProviderKey(f"'{cfg.get('name')}' sağlayıcısının API anahtarı yok: "
                                 f"{cfg.get('api_key_env') or 'api_key'} ortam değişkenini ayarla (model: {model_name}).")
    prefix = (cfg.get("model_prefix") or "").strip("/")
    model = rest if not prefix or rest.startswith(prefix + "/") else f"{prefix}/{rest}"
    return {"model": model, "api_base": cfg.get("api_base", ""), "api_key": cfg.get("api_key", "") or "",
            "provider": cfg.get("name", "")}


def get_model_context_window(model_name: str, default_ctx: int = 8192) -> int:
    """
    Model için tanımlı context window limitini döndürür.
    Öncelik:
      1. providers_config.json model_context_windows
      2. providers_config.json default_context_window
      3. _KNOWN_MODEL_CONTEXT sözlüğü
      4. default_ctx (varsayılan: 8192)
    """
    if not model_name:
        return default_ctx

    routed = _routed_provider(model_name)
    if routed:   # `saglayici:model`: önce o sağlayıcının kendi pencereleri
        cfg, rest = routed
        bare = rest.split("/")[-1].lower()
        for m_key, ctx_val in (cfg.get("model_context_windows") or {}).items():
            if m_key.lower() == bare:
                return int(ctx_val)
        if cfg.get("default_context_window"):
            return int(cfg["default_context_window"])
        model_name = rest   # anahtar denetimi çağrıda yapılır; burada yalnızca ad lazım

    clean_name = model_name.split("/")[-1].lower()

    # 0. Ollama: num_ctx ayarlardan gelir (model_context_windows'ta acik sinir varsa onu asmaz)
    if model_name.lower().startswith("ollama/") or model_name.lower().startswith("ollama:"):
        ollama_ctx = _ollama_configured_ctx()
        explicit = _explicit_model_ctx(clean_name)
        return min(explicit, ollama_ctx) if explicit else ollama_ctx

    # 1. Config'den dene
    try:
        from config import load_providers
        data = load_providers()
        for p_name, p_data in data.get("providers", {}).items():
            model_ctxs = p_data.get("model_context_windows", {})
            for m_key, ctx_val in model_ctxs.items():
                if m_key.lower() == clean_name or m_key.lower() in model_name.lower():
                    return int(ctx_val)
            if p_data.get("model_prefix", "") in model_name.lower():
                if "default_context_window" in p_data:
                    return int(p_data["default_context_window"])
    except Exception:
        pass

    # 2. _KNOWN_MODEL_CONTEXT'ten eşleştir
    for k, v in _KNOWN_MODEL_CONTEXT.items():
        if k in clean_name or k in model_name.lower():
            return v

    return default_ctx


def trim_prompt_to_context(
    system_prompt: str,
    user_prompt: str,
    max_allowed_tokens: int,
    safety_ratio: float = 0.85,
    model_name: Optional[str] = None,
) -> tuple[str, str]:
    """
    Prompt toplamı hedef modelin context penceresinin safety_ratio oranını aşıyorsa,
    system_prompt'u koruyarak user_prompt'un orta kısmını satır sınırlarına (\n) dikkat ederek kırpar.

    Eğer system_prompt tek başına sınırı aşıyorsa [CONTEXT-OVERFLOW-UNRECOVERABLE] hatası loglanır.
    """
    sys_tokens = estimate_tokens(system_prompt)
    max_safe_tokens = int(max_allowed_tokens * safety_ratio)

    if sys_tokens >= max_safe_tokens:
        logger.error(
            "[CONTEXT-OVERFLOW-UNRECOVERABLE] System prompt (%d tok) tek başına model (%s / %d tok) context sınırını aşıyor!",
            sys_tokens,
            model_name or "unknown",
            max_allowed_tokens,
        )
        return system_prompt, ""

    budget_for_user = max_safe_tokens - sys_tokens

    user_tokens = estimate_tokens(user_prompt)
    if user_tokens <= budget_for_user:
        return system_prompt, user_prompt

    # User prompt kırpılmalı (yaklaşık karakter bütçesi: budget * 3.0)
    max_user_chars = int(budget_for_user * 3.0)
    if len(user_prompt) <= max_user_chars:
        return system_prompt, user_prompt

    # ── Satır sınırına (\n) duyarlı kırpma (kod bloklarını bozmamak için) ──────
    raw_head = int(max_user_chars * 0.4)
    split_head = user_prompt.rfind("\n", 0, raw_head)
    if split_head == -1 or split_head < int(raw_head * 0.4):
        head_cut = raw_head
    else:
        head_cut = split_head

    raw_tail = int(max_user_chars * 0.5)
    tail_start = len(user_prompt) - raw_tail
    split_tail = user_prompt.find("\n", tail_start)
    if split_tail == -1 or split_tail > (tail_start + int(raw_tail * 0.6)):
        tail_cut = tail_start
    else:
        tail_cut = split_tail

    omitted_chars = len(user_prompt) - head_cut - (len(user_prompt) - tail_cut)

    trimmed_user = (
        user_prompt[:head_cut].rstrip()
        + f"\n\n... [BAĞLAM SINIRI: {omitted_chars} karakter kırpıldı] ...\n\n"
        + user_prompt[tail_cut:].lstrip()
    )
    logger.warning(
        "[CONTEXT-TRIM] User prompt satır sınırlarıyla kırpıldı: %d tok -> ~%d tok (Hedef model context: %d)",
        user_tokens,
        estimate_tokens(trimmed_user),
        max_allowed_tokens,
    )
    return system_prompt, trimmed_user



class ThinkBudgetExhausted(ValueError):
    """Model çıktı bütçesinin tamamını düşünmeye (reasoning) harcadı, cevap boş kaldı."""


def _is_non_transient_error(exc: Exception) -> bool:
    """Tekrar denemekle düzelmeyecek litellm hataları (auth / bad request / not found)."""
    if isinstance(exc, MissingProviderKey):
        return True
    try:
        import litellm
        return isinstance(exc, (litellm.AuthenticationError, litellm.BadRequestError, litellm.NotFoundError))
    except Exception:
        return False


def call_llm_stream(
    messages: list[dict],
    model: Optional[str] = None,
    on_token=None,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
    think_mode: Optional[bool] = None,
    role: Optional[str] = None,
) -> str:
    """
    Genel amaçlı, keyfi bir `messages` listesiyle çalışan streaming completion.

    coordinator_agent.py::_call_llm ile web_server.py'nin /api/llm/complete
    endpoint'i AYNI bu fonksiyonu kullanır — böylece "hangi model, hangi
    branching mantığıyla çağrılıyor" tek bir yerde tanımlı kalır (CLI ile
    web arasında bu katmanda drift olmaz).

    on_token(token: str, token_type: "content"|"thinking") çağrılır.
    Tam metni döndürür.
    """
    from settings import settings as _settings

    selected_model = model or AGENT_MODELS.get("coordinator") or list(AGENT_MODELS.values())[0]
    temp = _settings.temperature if temperature is None else temperature
    # Rol verilmezse bu fonksiyon koordinator sohbeti icindir
    think = think_enabled_for(role or "coordinator") if think_mode is None else think_mode
    ctx_window = get_model_context_window(selected_model)
    prompt_tok = sum(estimate_tokens(m.get("content", "")) for m in messages)
    requested = _settings.max_output_tokens if max_tokens is None else max_tokens
    # Sessiz max() yok: cikti her zaman ctx - prompt - 256 icinde kalir
    max_tok = compute_max_output(ctx_window, prompt_tok, requested)

    route = resolve_model_route(selected_model)
    if is_ollama_provider(route["model"], route["api_base"]):
        return call_ollama_chat(
            messages=messages,
            model=route["model"],
            api_base=route["api_base"] or "http://localhost:11434",
            stream=True,
            on_token=on_token,
            think_mode=think,
            temperature=temp,
            max_tokens=max_tok,
            num_ctx=ctx_window,
        )

    comp_kwargs = {
        "model": route["model"],
        "messages": messages,
        "temperature": temp,
        "max_tokens": max_tok,
        "api_base": route["api_base"],
        "api_key": route["api_key"],
        "stream": True,
    }
    is_thinking_model = any(k in selected_model.lower() for k in ("nemotron", "deepseek", "kimi", "r1"))
    if think or is_thinking_model:
        comp_kwargs["extra_body"] = {
            "chat_template_kwargs": {"enable_thinking": True},
            "reasoning_budget": min(max_tok, 16384),
        }

    with ColdStartWatcher(selected_model, api_base=route["api_base"]):
        resp = completion(**comp_kwargs)
        resp_iter = iter(resp)
        first_chunk = next(resp_iter, None)

    full_text = ""

    def _handle_chunk(chunk):
        nonlocal full_text
        delta = chunk.choices[0].delta if chunk and chunk.choices else None
        if delta:
            reasoning = getattr(delta, "reasoning_content", None) or getattr(delta, "thinking", None)
            if reasoning and on_token and think:
                on_token(reasoning, "thinking")
            token = getattr(delta, "content", "") or ""
            if token:
                full_text += token
                if on_token:
                    on_token(token, "content")

    try:
        if first_chunk:
            _handle_chunk(first_chunk)
        for chunk in resp_iter:
            _handle_chunk(chunk)
    except KeyboardInterrupt:
        if on_token:
            on_token("\n[durduruldu]\n", "content")
    return full_text


def call_llm(
    agent_name: str,
    system_prompt: str,
    user_prompt: str,
    model: Optional[str] = None,
    max_retries: int = 3,
    retry_delay: float = 5.0,
    fallback_models: Optional[list[str]] = None,
    temperature: Optional[float] = None,
) -> str:
    """call_llm + isteğe bağlı ajan araçları (settings `agent_tools`: off | tags | focused).
    Ajan yalnızca [DOCS: ...]/[GRAPH: ...]/[SEARCH: ...] satırlarıyla cevap verirse harness bunları yanıtlar ve
    aynı ajanı sonuçlarla yeniden çağırır (engines/agent_tools.py)."""
    kw = dict(model=model, max_retries=max_retries, retry_delay=retry_delay,
              fallback_models=fallback_models, temperature=temperature)
    try:
        import agent_tools
        m = agent_tools.mode()
    except Exception:
        m = "off"
    if m == "off":
        return _call_llm_raw(agent_name, system_prompt, user_prompt, **kw)
    sys_p = system_prompt + agent_tools.instructions(m)
    usr_p = user_prompt
    rounds = agent_tools.MODES[m]["rounds"]
    out = ""
    for r in range(rounds + 1):
        out = _call_llm_raw(agent_name, sys_p, usr_p, **kw)
        reqs = agent_tools.requests_in(out, m) if r < rounds else []
        if not reqs:
            break
        logger.info("[%s] ajan araç isteği (tur %d): %s", agent_name, r + 1, reqs)
        print(f"  [{agent_name}] 🔎 araç isteği: " + ", ".join(f"{k}: {a}" for k, a in reqs))
        usr_p = usr_p + agent_tools.results_block(reqs, final=(r + 1 >= rounds))
    stripped = agent_tools.strip_tags(out)
    return stripped if stripped.strip() else out


def _call_llm_raw(
    agent_name: str,
    system_prompt: str,
    user_prompt: str,
    model: Optional[str] = None,
    max_retries: int = 3,
    retry_delay: float = 5.0,
    fallback_models: Optional[list[str]] = None,
    temperature: Optional[float] = None,
) -> str:
    """
    LLM'e senkron istek gönder ve metin yanıtı döndür. temperature verilirse ayardaki değerin yerine geçer.
    Model context window kontrolü, kurtarılamaz system prompt taşmasında fallback'e geçiş
    ve satır sınırlarına duyarlı prompt kırpma (trim) uygular.
    """
    _cancel_point()  # engine: iptal istendiyse LLM cagrisina hic girme
    _temp = LLM_PARAMS["temperature"] if temperature is None else temperature
    selected_model = model or AGENT_MODELS.get(agent_name, list(AGENT_MODELS.values())[0])
    model_chain = [selected_model]
    if fallback_models:
        for fb in fallback_models:
            if fb not in model_chain:
                model_chain.append(fb)

    last_exc: Optional[Exception] = None
    total_waited = 0.0  # mantiksal cagri basina toplam backoff

    for m_idx, current_model in enumerate(model_chain):
        is_fallback = (m_idx > 0)
        ctx_window = get_model_context_window(current_model)
        tot_tok = estimate_tokens(system_prompt) + estimate_tokens(user_prompt)
        sys_tokens = estimate_tokens(system_prompt)

        # 1. System prompt tek başına hedef model sınırını aşıyorsa bu modeli atla ve sonraki modele geç
        if sys_tokens >= int(ctx_window * 0.85):
            logger.error(
                "[CONTEXT-OVERFLOW-UNRECOVERABLE] System prompt (%d tok) tek başına model (%s / %d tok) sınırını aşıyor.",
                sys_tokens,
                current_model,
                ctx_window,
            )
            if m_idx < len(model_chain) - 1:
                logger.warning("[%s] Daha büyük context'li fallback modele geçiliyor...", agent_name)
                continue
            else:
                raise ValueError(
                    f"[{agent_name}] [CONTEXT-OVERFLOW-UNRECOVERABLE] System prompt ({sys_tokens} tok) hiçbir modelin context limitine sığmıyor."
                )

        # 2. Context kontrolü & Satır duyarlı Trim
        curr_sys_prompt = system_prompt
        curr_user_prompt = user_prompt
        # Prompt limiti: %85 ya da (ctx - cikti butcesi - 256); hangisi kucukse (en az ctx/2)
        try:
            from settings import settings as _st
            _reserve = int(_st.max_output_tokens) + 256
        except Exception:
            _reserve = 4096 + 256
        prompt_limit = max(ctx_window // 2, min(int(ctx_window * 0.85), ctx_window - _reserve))
        if tot_tok > prompt_limit:
            logger.warning(
                "[CONTEXT-LIMIT] Prompt (%d tok) prompt limitinin (%d tok / model=%s) üstünde, kırpılıyor.",
                tot_tok,
                prompt_limit,
                current_model,
            )
            curr_sys_prompt, curr_user_prompt = trim_prompt_to_context(
                curr_sys_prompt,
                curr_user_prompt,
                max_allowed_tokens=prompt_limit,
                safety_ratio=1.0,
                model_name=current_model,
            )

        messages = [
            {"role": "system", "content": curr_sys_prompt},
            {"role": "user",   "content": curr_user_prompt},
        ]
        # Cikti butcesi: prompt'tan arta kalan pencereyle sinirli (think + cikti ayni pencereyi paylasir)
        prompt_tok_now = estimate_tokens(curr_sys_prompt) + estimate_tokens(curr_user_prompt)
        out_tokens = compute_max_output(ctx_window, prompt_tok_now)
        think_on = think_enabled_for(agent_name)
        think_forced_off = False   # düşünme tüm bütçeyi yiyip boş cevap verdiyse sonraki denemelerde kapalı
        think_seen = [0]
        hit_length = [False]   # üretim token sınırında kesildi (LiteLLM düşünme akışını iletmese de görünür)

        for attempt in range(1, max_retries + 1):
            _cancel_point()
            think_seen[0] = 0
            hit_length[0] = False
            try:
                logger.info(
                    "[%s] → model=%s | attempt=%d | sys=%d tok | user=%d tok",
                    agent_name,
                    current_model,
                    attempt,
                    estimate_tokens(curr_sys_prompt),
                    estimate_tokens(curr_user_prompt),
                )
                if is_fallback:
                    print(f"  [{agent_name}] Fallback model ({current_model}) deneniyor... (deneme {attempt}/{max_retries})")
                else:
                    print(f"  [{agent_name}] LLM cagrisi yapiliyor... (deneme {attempt}/{max_retries})")

                route = resolve_model_route(current_model)   # `saglayici:model` -> o sağlayıcının adresi
                api_base = route["api_base"]
                is_local = is_local_endpoint(api_base, route["model"])

                # Ollama provider ise doğrudan Ollama REST client kullan (sıfır hata)
                if is_ollama_provider(route["model"], api_base):
                    ollama_token_count = 0
                    t_ollama_start = time.time()
                    last_ollama_update = [0.0]

                    def _ollama_on_token(token: str, token_type: str):
                        nonlocal ollama_token_count
                        _emit_token(token, token_type)
                        if token_type != "content" and token:
                            think_seen[0] += 1
                        if token_type == "content" and token:
                            ollama_token_count += 1
                            now = time.time()
                            if now - last_ollama_update[0] >= 0.3:
                                last_ollama_update[0] = now
                                elapsed = now - t_ollama_start
                                tok_s = ollama_token_count / elapsed if elapsed > 0 else 0
                                print(f"\r  [INFO] ⚡ Yerel model üretiyor: {ollama_token_count} token ({tok_s:.1f} tok/s - {elapsed:.1f}s)...  ", end="", flush=True)

                    with ColdStartWatcher(current_model, api_base=api_base):
                        content = call_ollama_chat(
                            messages=messages,
                            model=route["model"],
                            api_base=api_base or "http://localhost:11434",
                            stream=True,
                            on_token=_ollama_on_token,
                            think_mode=think_on,
                            temperature=_temp,
                            max_tokens=out_tokens,
                            num_ctx=ctx_window,
                            top_p=LLM_PARAMS.get("top_p"),
                            top_k=LLM_PARAMS.get("top_k"),
                        )
                    if ollama_token_count > 0:
                        elapsed_total = time.time() - t_ollama_start
                        tok_s_total = ollama_token_count / elapsed_total if elapsed_total > 0 else 0
                        print(f"\r  [INFO] ⚡ Yanıt alındı: {ollama_token_count} token ({elapsed_total:.1f}s — {tok_s_total:.1f} tok/s)                                \n", end="", flush=True)
                else:
                    completion_kwargs = {
                        "model": route["model"],
                        "messages": messages,
                        "temperature": _temp,
                        "max_tokens": out_tokens,
                        "api_base": api_base,
                        "api_key": route["api_key"],
                        "stream": True,
                    }
                    if "top_p" in LLM_PARAMS and LLM_PARAMS["top_p"] is not None:
                        completion_kwargs["top_p"] = LLM_PARAMS["top_p"]

                    is_thinking_model = any(k in current_model.lower() for k in ("nemotron", "deepseek", "kimi", "r1"))
                    if think_forced_off:
                        completion_kwargs["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}
                    elif think_on or is_thinking_model:
                        completion_kwargs["extra_body"] = {
                            "chat_template_kwargs": {"enable_thinking": bool(think_on)},
                            "reasoning_budget": out_tokens,
                        }

                    # Canlı Streaming ve TTFT / Token / Hız Sayacı
                    try:
                        t_stream_start = time.time()
                        chunks = []
                        token_count = 0
                        last_update = 0.0

                        with ColdStartWatcher(current_model, api_base=api_base):
                            response = completion(**completion_kwargs)
                            resp_iter = iter(response)
                            first_chunk = next(resp_iter, None)

                        if first_chunk and first_chunk.choices and getattr(first_chunk.choices[0], "finish_reason", None) == "length":
                            hit_length[0] = True
                        if first_chunk:
                            d = (
                                first_chunk.choices[0].delta.content
                                if (first_chunk.choices and hasattr(first_chunk.choices[0], "delta") and getattr(first_chunk.choices[0].delta, "content", None))
                                else ""
                            )
                            if d:
                                chunks.append(d)
                                token_count += 1
                                _emit_token(d)

                        model_label = "Yerel model" if is_local else "Model"

                        for chunk in resp_iter:
                            if chunk.choices and getattr(chunk.choices[0], "finish_reason", None) == "length":
                                hit_length[0] = True
                            delta = chunk.choices[0].delta if chunk.choices and hasattr(chunk.choices[0], "delta") else None
                            if delta:
                                if getattr(delta, "reasoning_content", None) or getattr(delta, "thinking", None):
                                    think_seen[0] += 1
                                token = getattr(delta, "content", "") or ""
                                if token:
                                    chunks.append(token)
                                    token_count += 1
                                    _emit_token(token)
                                    now = time.time()
                                    if now - last_update >= 0.3:
                                        last_update = now
                                        elapsed = now - t_stream_start
                                        tok_s = token_count / elapsed if elapsed > 0 else 0
                                        print(f"\r  [INFO] ⚡ {model_label} üretiyor: {token_count} token ({tok_s:.1f} tok/s - {elapsed:.1f}s)...  ", end="", flush=True)

                        elapsed_total = time.time() - t_stream_start
                        tok_s_total = token_count / elapsed_total if elapsed_total > 0 else 0
                        if token_count > 0:
                            print(f"\r  [INFO] ⚡ Yanıt alındı: {token_count} token ({elapsed_total:.1f}s — {tok_s_total:.1f} tok/s)                                \n", end="", flush=True)

                        content = "".join(chunks)

                    except Exception as stream_err:
                        logger.warning("[%s] Streaming hatası (%s), senkron denenecek: %s", agent_name, current_model, stream_err)
                        completion_kwargs["stream"] = False
                        with ColdStartWatcher(current_model, api_base=api_base):
                            response = completion(**completion_kwargs)
                        content = response.choices[0].message.content
                        hit_length[0] = getattr(response.choices[0], "finish_reason", None) == "length"

                print(f"  [{agent_name}] Yanit alindi.")

                if not content or not content.strip():
                    if (think_seen[0] or hit_length[0]) and not think_forced_off:
                        # Aynı isteği tekrarlamak aynı sonucu verir: model tüm çıktı bütçesini düşünmeye harcadı.
                        think_on, think_forced_off = False, True
                        raise ThinkBudgetExhausted(
                            f"LLM tüm çıktı bütçesini düşünmeye harcadı (düşünme parçası: {think_seen[0]}, "
                            f"token sınırı: {'evet' if hit_length[0] else 'hayır'}), cevap boş; "
                            "sonraki deneme düşünme kapalı yapılacak.")
                    raise ValueError("LLM bos veya 0 karakterli yanit dondu.")

                try:
                    from engines.quota_engine import quota_engine
                    tok_in = estimate_tokens(curr_sys_prompt) + estimate_tokens(curr_user_prompt)
                    tok_out = estimate_tokens(content)
                    quota_engine.record_usage(tokens=tok_in + tok_out, requests=1)
                except Exception:
                    pass

                return content

            except Exception as exc:
                last_exc = exc
                logger.warning("[%s] Deneme %d başarısız (%s): %s", agent_name, attempt, current_model, exc)
                print(f"  [!] [{agent_name}] Hata ({current_model}, deneme {attempt}): {exc}")
                # Geçici olmayan hatalarda (yanlış anahtar, geçersiz istek, olmayan model) tekrar denemenin anlamı yok
                if _is_non_transient_error(exc):
                    break
                if isinstance(exc, ThinkBudgetExhausted) and attempt < max_retries:
                    continue   # sunucu sağlıklı; beklemeden düşünme kapalı tekrar dene
                if attempt < max_retries:
                    sleep_for, retry_delay, keep_going = next_backoff(retry_delay, total_waited)
                    if not keep_going:
                        logger.warning("[%s] Toplam backoff siniri (%.0fs) asildi, vazgeciliyor.", agent_name, MAX_TOTAL_BACKOFF)
                        break
                    print(f"     {sleep_for:.0f}s bekleniyor...")
                    time.sleep(sleep_for)
                    total_waited += sleep_for
                else:
                    # Model deneme hakkı bitti, eğer varsa zincirdeki bir sonraki fallback modeline geç
                    break

    raise RuntimeError(
        f"[{agent_name}] {len(model_chain)} model ve {max_retries} denemeden sonra LLM yanıt vermedi."
    ) from last_exc
