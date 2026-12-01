"""
config.py — Sistem yapilandirmasi.

Proje dizini dinamiktir. Varsayilan: projects/output_project/
set_output_dir() ile belirli bir proje klasorune gecilebilir.
"""

from __future__ import annotations
import os
import json
from pathlib import Path
from typing import Any

load_dotenv_available = False
try:
    from dotenv import load_dotenv
    load_dotenv()
    load_dotenv_available = True
except ImportError:
    pass

_HERE = Path(__file__).parent
_SYSTEM_ROOT = _HERE.parent
_PROVIDERS_PATH = (Path(os.environ["MYF_PROVIDERS_FILE"]) if os.environ.get("MYF_PROVIDERS_FILE")
                   else _SYSTEM_ROOT / "llm" / "providers_config.json" if (_SYSTEM_ROOT / "llm" / "providers_config.json").exists() else _SYSTEM_ROOT / "providers_config.json")
# MYF_PROJECTS_DIR: testler/özel kurulumlar için proje kök dizini override (testler gerçek projects/'i kirletmesin)
PROJECTS_BASE_DIR = Path(os.environ["MYF_PROJECTS_DIR"]).expanduser() if os.environ.get("MYF_PROJECTS_DIR") else _SYSTEM_ROOT / "projects"
PROJECTS_BASE_DIR.mkdir(parents=True, exist_ok=True)

# ─────────────────────────────────────────────
# Pipeline Model Sabitleri
# (settings.py'den okunur — /settings ile degistirilebilir)
# ─────────────────────────────────────────────

def _get_pipeline_models():
    """settings.py singleton'dan canli model degerlerini al."""
    try:
        from settings import settings as _s
        return (
            _s.planning_model,
            _s.code_model,
            _s.micro_fix_model,
            _s.micro_fix_max_tries,
            _s.full_autonomy_cap,
        )
    except Exception:
        return (
            "ollama/qwen3.5:4b",
            "ollama/qwen3.5:4b",
            "ollama/qwen3.5:4b",
            3,
            50,
        )

# Modul yuklendiginde bir kez oku
_pm, _cm, _mfm, _mft, _fac = _get_pipeline_models()

PLANNING_MODEL      = _pm   # Planlama (PRD + Mimari)
ESCALATION_MODEL    = _cm   # Agir kod / Escalation
MICRO_FIX_MODEL     = _mfm  # Hizli syntax onarimi
MICRO_FIX_MAX_TRIES = _mft  # kac basarisiz micro-fix sonrasi escalation
SAME_ERROR_LOOP_BREAKER_ENABLED = True
MAX_SAME_ERROR_REPEATS          = 5

# Default output dir points to projects/ directory
_CURRENT_OUTPUT_DIR = str(PROJECTS_BASE_DIR / "Yeni_Proje")


# ─────────────────────────────────────────────
# Proje Dizini Yonetimi
# ─────────────────────────────────────────────

def get_output_dir() -> str:
    """Mevcut aktif proje klasorunun mutlak yolunu dondur."""
    return _CURRENT_OUTPUT_DIR


def set_output_dir(target_name_or_path: str) -> str:
    """
    Aktif proje klasorunu degistir.
    Eger hedef bir isim ise (örn "Tarim_Platformu"), projects/ altinda acilir.
    Eger mutlak bir yol ise (örn "C:/Users/..."), direkt o yol kullanilir.
    """
    global _CURRENT_OUTPUT_DIR
    target = (target_name_or_path or "").strip()

    if not target or target in ("/", "\\", "."):
        target = "Yeni_Proje"

    p = Path(target)
    if p.is_absolute() and str(p.resolve()) not in ("/", "\\", "/bin", "/etc", "/usr", "/var", "/dev", "/proc", "/sys", "/root"):
        final_path = p
    else:
        # Gecersiz karakterleri temizle
        safe_name = "".join(c if c.isalnum() or c in ("_", "-") else "_" for c in target).strip("_")
        if not safe_name or safe_name in ("/", "\\", "."):
            safe_name = "Yeni_Proje"
        final_path = PROJECTS_BASE_DIR / safe_name

    _CURRENT_OUTPUT_DIR = str(final_path.resolve())
    # Kayitli proje izinlerini (yalnizca grant listeleri) yeniden yukle.
    # Lazy import: permission_manager config'i import ediyor (dongusel bagimlilik).
    try:
        from permission_manager import permission_manager
        permission_manager.load_project_policy()
    except Exception:
        pass
    return _CURRENT_OUTPUT_DIR


def list_all_projects() -> list[dict[str, Any]]:
    """
    projects/ klasorundeki tum proje klasorlerini tara ve liste dondur.
    """
    results = []
    # 1. projects/ altindaki klasorler
    for item in PROJECTS_BASE_DIR.iterdir():
        if item.is_dir() and not item.name.startswith("."):
            files = [f for f in item.rglob("*") if f.is_file() and not f.name.startswith(".")]
            mtime = item.stat().st_mtime
            results.append({
                "name":       item.name,
                "path":       str(item),
                "file_count": len(files),
                "mtime":      mtime,
            })

    # 2. Eski agent_system/output_project klasoru varsa ve projeler icindeyse tara
    legacy_dir = _HERE / "output_project"
    if legacy_dir.exists() and legacy_dir.is_dir():
        files = [f for f in legacy_dir.rglob("*") if f.is_file() and not f.name.startswith(".")]
        if len(files) > 0:
            results.append({
                "name":       "output_project (eski)",
                "path":       str(legacy_dir),
                "file_count": len(files),
                "mtime":      legacy_dir.stat().st_mtime,
            })

    # En son degistirilene gore sirala
    results.sort(key=lambda x: x["mtime"], reverse=True)
    return results


# Backward compatibility alias.
# NOTE: `@property` only works on class attributes, not module-level
# functions — using it here silently returned a `property` object
# instead of the path string for any caller doing `config.OUTPUT_DIR`.
# `__getattr__` (PEP 562) is the correct way to expose a computed,
# always-current value as a plain module attribute.
def __getattr__(name: str):
    if name == "OUTPUT_DIR":
        return get_output_dir()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# ─────────────────────────────────────────────
# Provider yukleme
# ─────────────────────────────────────────────

def load_providers() -> dict:
    if not _PROVIDERS_PATH.exists():
        raise FileNotFoundError(f"providers_config.json bulunamadi: {_PROVIDERS_PATH}")
    with open(_PROVIDERS_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def save_providers(data: dict):
    with open(_PROVIDERS_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def get_active_provider_name() -> str:
    env_provider = os.getenv("PROVIDER", "").strip().lower()
    if env_provider:
        return env_provider
    data = load_providers()
    return data.get("active_provider", "ollama")


def set_active_provider(provider_name: str):
    data = load_providers()
    if provider_name not in data.get("providers", {}):
        raise ValueError(f"Bilinmeyen saglayici: {provider_name}")
    data["active_provider"] = provider_name
    save_providers(data)


def get_provider_config(provider_name: str = None) -> dict:
    data      = load_providers()
    name      = provider_name or get_active_provider_name()
    providers = data.get("providers", {})
    if name not in providers:
        raise ValueError(f"Saglayici bulunamadi: {name}. Mevcut: {list(providers.keys())}")
    cfg = providers[name].copy()
    cfg["name"] = name

    key_env = cfg.get("api_key_env")
    if key_env:
        env_val = os.getenv(key_env, "").strip()
        if env_val:
            cfg["api_key"] = env_val

    return cfg


def list_providers() -> list[dict]:
    data      = load_providers()
    active    = get_active_provider_name()
    providers = data.get("providers", {})
    result    = []
    for name, cfg in providers.items():
        result.append({
            "name":         name,
            "label":        cfg.get("label", name),
            "description":  cfg.get("description", ""),
            "requires_key": cfg.get("requires_key", False),
            "key_url":      cfg.get("key_url", ""),
            "is_active":    name == active,
        })
    return result


def llama_models_dirs() -> list[Path]:
    """llama-server GGUF model klasörleri (LLAMA_MODELS_DIR > proje içi > kardeş klasör)."""
    cands = []
    env_dir = os.environ.get("LLAMA_MODELS_DIR")
    if env_dir:
        cands.append(Path(env_dir).expanduser())
    repo_root = _SYSTEM_ROOT.parent
    cands += [repo_root / "llama_server" / "models", repo_root.parent / "llama_server" / "models"]
    seen, out = set(), []
    for d in cands:
        try:
            r = d.resolve()
        except OSError:
            continue
        if r.is_dir() and r not in seen:
            seen.add(r)
            out.append(r)
    return out


def discover_provider_models(provider_name: str = None, timeout: float = 1.5) -> list[str]:
    """
    Yerel sağlayıcıda GERÇEKTEN kurulu modelleri canlı keşfeder.
      - ollama    : GET /api/tags
      - llama_cpp : models klasöründeki *.gguf + çalışan sunucunun /v1/models'i
      - lm_studio : GET /v1/models
    Bulut sağlayıcılar ve ulaşılamayan sunucular için [] döner.
    """
    import urllib.request
    name = provider_name or get_active_provider_name()
    try:
        cfg = get_provider_config(name)
    except Exception:
        return []
    api_base = (cfg.get("api_base") or "").rstrip("/")

    def _get_json(url: str) -> dict:
        req = urllib.request.Request(url, headers={"User-Agent": "CLI_Project"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    found: list[str] = []
    try:
        if name == "ollama":
            base = api_base[:-3] if api_base.endswith("/v1") else api_base
            for m in _get_json(f"{base}/api/tags").get("models", []):
                n = m.get("name") or m.get("model")
                if n:
                    found.append(n)
        elif name == "llama_cpp":
            for d in llama_models_dirs():
                for f in sorted(d.rglob("*.gguf")):
                    # Çok parçalı modellerde yalnızca ilk parça; projektör (mmproj) dosyalarını atla
                    if "-0000" in f.name and "-00001-of-" not in f.name:
                        continue
                    if f.name.lower().startswith("mmproj"):
                        continue
                    found.append(f.stem)
            try:
                for m in _get_json(f"{api_base}/models").get("data", []):
                    stem = Path(m.get("id", "")).name.removesuffix(".gguf")
                    if stem:
                        found.append(stem)
            except Exception:
                pass  # sunucu kapalı olabilir; dosya listesi yeterli
        elif name == "lm_studio":
            for m in _get_json(f"{api_base}/models").get("data", []):
                if m.get("id"):
                    found.append(m["id"])
    except Exception as exc:
        import logging
        logging.getLogger("config").info("Model keşfi başarısız (%s): %s", name, exc)
        return []
    return list(dict.fromkeys(found))  # sırayı koruyarak tekilleştir


_LOCAL_PROVIDERS = {"ollama", "llama_cpp", "lm_studio"}


def list_provider_models(provider_name: str = None) -> list[str]:
    """
    Sağlayıcının model listesi. Yerel sağlayıcılarda kurulu modeller canlı keşfedilir;
    keşif boş dönerse (sunucu kapalı vb.) config'e kayıtlı listeye düşülür.
    """
    data = load_providers()
    name = provider_name or get_active_provider_name()
    if name in _LOCAL_PROVIDERS:
        live = discover_provider_models(name)
        if live:
            return live
    p_data = data.get("providers", {}).get(name, {})
    # "default" gibi meta key'leri filtrele
    _SKIP = {"default"}
    return [k for k in p_data.get("model_context_windows", {}).keys() if k not in _SKIP]


def add_provider_model(provider_name: str, model_name: str, context_window: int = 131072) -> str:
    """Sağlayıcıya yeni bir model ekler ve hem CLI hem Web UI yapılandırmasına kalıcı kaydeder."""
    data = load_providers()
    if provider_name not in data.get("providers", {}):
        raise ValueError(f"Bilinmeyen sağlayıcı: {provider_name}")
    p_data = data["providers"][provider_name]
    if "model_context_windows" not in p_data:
        p_data["model_context_windows"] = {}
    p_data["model_context_windows"][model_name] = context_window
    save_providers(data)

    # Web UI data/providers_config.json dosyasını da senkronize et (varsa)
    web_providers_path = _SYSTEM_ROOT.parent / "web_ui" / "data" / "providers_config.json"
    if os.environ.get("MYF_PROVIDERS_FILE"):
        web_providers_path = Path(os.environ["MYF_PROVIDERS_FILE"]).with_name("web_providers_config.json")
    if web_providers_path.exists():
        try:
            with open(web_providers_path, "r", encoding="utf-8") as wf:
                wdata = json.load(wf)
            if provider_name in wdata.get("providers", {}):
                if "model_context_windows" not in wdata["providers"][provider_name]:
                    wdata["providers"][provider_name]["model_context_windows"] = {}
                wdata["providers"][provider_name]["model_context_windows"][model_name] = context_window
                with open(web_providers_path, "w", encoding="utf-8") as wf:
                    json.dump(wdata, wf, ensure_ascii=False, indent=2)
        except Exception:
            pass

    return model_name


def set_provider_active_model(provider_name: str, model_name: str) -> str:
    """Sağlayıcının varsayılan agent_models'ini günceller ve settings ile senkronize eder."""
    data = load_providers()
    if provider_name not in data.get("providers", {}):
        raise ValueError(f"Bilinmeyen sağlayıcı: {provider_name}")
    p_data = data["providers"][provider_name]
    prefix = p_data.get("model_prefix", "")
    full_model_id = model_name
    if prefix and not model_name.startswith(f"{prefix}/"):
        full_model_id = f"{prefix}/{model_name}"

    if "agent_models" in p_data:
        for role in p_data["agent_models"]:
            p_data["agent_models"][role] = full_model_id
    save_providers(data)

    try:
        from settings import settings
        settings.default_model = full_model_id
    except Exception:
        pass
    return full_model_id


def detect_running_model(provider_name: str = None) -> tuple[str | None, str | None, int | None]:
    """
    Yerel veya API sağlayıcının arkasında şu an aktif çalışan modeli tespit eder.
    Döndürür: (provider_name, clean_model_name, context_window)
    """
    import urllib.request
    name = provider_name or get_active_provider_name()
    try:
        cfg = get_provider_config(name)
    except Exception:
        return None, None, None

    api_base = cfg.get("api_base", "").rstrip("/")
    if not api_base:
        return None, None, None

    # 1. llama.cpp / llama-server (OpenAI uyumlu endpoint)
    if name == "llama_cpp" or "8080" in api_base:
        try:
            req = urllib.request.Request(f"{api_base}/models", headers={"User-Agent": "CLI_Project"})
            with urllib.request.urlopen(req, timeout=1.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                models = data.get("data") or data.get("models") or []
                if models:
                    first = models[0]
                    raw_id = first.get("id") or first.get("name") or ""
                    ctx = first.get("meta", {}).get("n_ctx")
                    clean = Path(raw_id).name
                    if clean.endswith(".gguf"):
                        clean = clean[:-5]
                    if clean:
                        return name, clean, ctx
        except Exception:
            pass

    # 2. Ollama (VRAM'deki aktif model)
    elif name == "ollama" or "11434" in api_base:
        try:
            req = urllib.request.Request(f"{api_base}/api/ps", headers={"User-Agent": "CLI_Project"})
            with urllib.request.urlopen(req, timeout=1.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                models = data.get("models") or []
                if models:
                    clean = models[0].get("name") or models[0].get("model")
                    if clean:
                        return name, clean, None
        except Exception:
            pass

    # 3. LM Studio / Genel /v1/models
    elif name == "lm_studio" or "1234" in api_base:
        try:
            req = urllib.request.Request(f"{api_base}/models", headers={"User-Agent": "CLI_Project"})
            with urllib.request.urlopen(req, timeout=1.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                models = data.get("data") or []
                if models:
                    clean = models[0].get("id", "")
                    if clean:
                        return name, clean, None
        except Exception:
            pass

    return None, None, None


def auto_sync_running_model(provider_name: str = None) -> tuple[str | None, bool]:
    """
    Aktif çalışan modeli tespit eder, providers_config ve settings ile otomatik senkronize eder.
    Döndürür: (model_adi, degisti_mi)
    """
    prov_name, detected_name, ctx = detect_running_model(provider_name)
    if not detected_name:
        return None, False

    try:
        from settings import settings
        current_default = settings.default_model or ""
    except Exception:
        current_default = ""

    clean_current = current_default.split("/")[-1]
    changed = (clean_current != detected_name)

    if ctx:
        try:
            add_provider_model(prov_name, detected_name, context_window=int(ctx))
        except Exception:
            pass

    full_id = set_provider_active_model(prov_name, detected_name)
    reload_config()
    return full_id, changed


# ─────────────────────────────────────────────
# LLM Parametreleri
# ─────────────────────────────────────────────

def _get_llm_params() -> dict:
    cfg = get_provider_config()
    try:
        from settings import settings as _s
        s_temp = _s.temperature
        s_max_tok = _s.max_tokens
        s_top_p = _s.top_p
        s_top_k = _s.top_k
    except Exception:
        s_temp = 0.2
        s_max_tok = 8192
        s_top_p = 0.95
        s_top_k = 40

    return {
        "provider":    cfg.get("name", "ollama"),
        "api_base":    cfg.get("api_base", "http://localhost:11434"),
        "api_key":     cfg.get("api_key", ""),
        "temperature": float(os.getenv("TEMPERATURE", str(s_temp))),
        "max_tokens":  int(os.getenv("MAX_TOKENS", str(s_max_tok))),
        "top_p":       float(os.getenv("TOP_P", str(s_top_p))),
        "top_k":       int(os.getenv("TOP_K", str(s_top_k))),
    }


def _get_agent_models() -> dict:
    cfg = get_provider_config()
    prov_models = cfg.get("agent_models", {})
    if prov_models:
        coord = prov_models.get("coordinator") or list(prov_models.values())[0]
        dev   = prov_models.get("developer") or coord
        return {
            "coordinator":         os.getenv("COORD_MODEL", coord),
            "product_manager":     os.getenv("PM_MODEL",    prov_models.get("product_manager", coord)),
            "software_architect":  os.getenv("ARCH_MODEL",  prov_models.get("software_architect", coord)),
            "developer":           os.getenv("DEV_MODEL",   dev),
            "qa_tester":           os.getenv("QA_MODEL",    prov_models.get("qa_tester", dev)),
            "reviewer":            os.getenv("REV_MODEL",   prov_models.get("reviewer", coord)),
            "optimizer":           prov_models.get("optimizer", dev),
            "security_auditor":    prov_models.get("security_auditor", dev),
            "documentation_writer":prov_models.get("documentation_writer", dev),
            "devops_engineer":     prov_models.get("devops_engineer", dev),
            "custom":              prov_models.get("custom", coord),
        }

    try:
        from settings import settings as _s
        default = _s.default_model
        p_model = _s.planning_model or default
        c_model = _s.code_model or default
        f_model = _s.micro_fix_model or default
        coord   = _s.coordinator_model or default
    except Exception:
        default = "ollama/ornith-1.5:9b"
        p_model = c_model = f_model = coord = default

    return {
        "coordinator":         os.getenv("COORD_MODEL", coord),
        "product_manager":     os.getenv("PM_MODEL",    p_model),
        "software_architect":  os.getenv("ARCH_MODEL",  p_model),
        "developer":           os.getenv("DEV_MODEL",   c_model),
        "qa_tester":           os.getenv("QA_MODEL",    f_model),
        "reviewer":            os.getenv("REV_MODEL",   c_model),
        "optimizer":           f_model,
        "security_auditor":    c_model,
        "documentation_writer":c_model,
        "devops_engineer":     c_model,
        "custom":              default,
    }


LLM_PARAMS   = _get_llm_params()
AGENT_MODELS = _get_agent_models()
REPOMAP_TOKENS = int(os.getenv("REPOMAP_TOKENS", "2048"))


def reload_config():
    global PLANNING_MODEL, ESCALATION_MODEL, MICRO_FIX_MODEL, MICRO_FIX_MAX_TRIES
    global SAME_ERROR_LOOP_BREAKER_ENABLED, MAX_SAME_ERROR_REPEATS
    _pm, _cm, _mfm, _mft, _fac = _get_pipeline_models()
    PLANNING_MODEL      = _pm
    ESCALATION_MODEL    = _cm
    MICRO_FIX_MODEL     = _mfm
    MICRO_FIX_MAX_TRIES = _mft
    try:
        from settings import settings as _s
        SAME_ERROR_LOOP_BREAKER_ENABLED = _s.same_error_loop_breaker_enabled
        MAX_SAME_ERROR_REPEATS = _s.max_same_error_repeats
    except Exception:
        pass
    LLM_PARAMS.clear()
    LLM_PARAMS.update(_get_llm_params())
    AGENT_MODELS.clear()
    AGENT_MODELS.update(_get_agent_models())


def print_config():
    from permission_manager import permission_manager
    active_name = get_active_provider_name()
    cfg = get_provider_config(active_name)
    print("\n" + "=" * 50)
    print("  Multi-Agent Sistem v2.1")
    print("=" * 50)
    print(f"  Saglayici : {cfg.get('label', active_name)}")
    print(f"  Aktif Diz : {get_output_dir()}")
    print(f"  Guvenlik  : {permission_manager.get_status_badge()}")
    print(f"  Temp      : {LLM_PARAMS['temperature']}")
    print(f"  MaxTok    : {LLM_PARAMS['max_tokens']}")
    print(f"  Top-P     : {LLM_PARAMS.get('top_p', 0.95)}")
    print(f"  Top-K     : {LLM_PARAMS.get('top_k', 40)}")
    print("\n  Ajan -> Model:")
    for ajan, model in AGENT_MODELS.items():
        short = model.split("/")[-1]
        print(f"    {ajan:<24} -> {short}")
    print()
