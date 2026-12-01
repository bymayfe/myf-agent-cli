"""
web_server.py — MYF Engine (HTTP + SSE), tek-process motor. Protokol: docs/ENGINE_PROTOCOL.md

Terminal istemcisi (tui.py) ve Next.js UI ayni motorun ince istemcileridir:
- Oturumlar, koordinator sohbeti, pipeline kosulari ve izin kararlari bu surecte yasar.
- Olaylar `GET /api/events` (SSE) uzerinden akar; komutlar JSON/HTTP'dir.
- ~/.myfcli/engine.json (0600) {pid, port, token, started_at, version} yazilir;
  /api/health disindaki tum /api/* istekleri `Authorization: Bearer <token>` ister.
- Varsayilan bind 127.0.0.1 (--host opt-in, uyari verir).

Mantik core/engine_runtime.py'dedir; bu dosya yalnizca HTTP katmani ve baslatma/kapatmadir.
Eski (deprecated) uclar — /api/status, /api/files, /api/file-content, /api/chat,
/api/pipeline/run, /api/permission/respond, /api/sessions/{switch,new}, POST /api/settings,
/api/llm/complete — geriye donuk uyumluluk icin korunur ve ayni yetkilendirmenin arkasindadir.
"""

import os
import socket
import select
import sys
import re
import json
import hmac
import time
import queue
import signal
import atexit
import secrets
import logging
import threading
import urllib.request
from datetime import datetime
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

# Proje ana dizinini import yoluna ekle
_HERE = Path(__file__).parent.resolve()
_SYS_ROOT = _HERE
for _sub in [_SYS_ROOT / "core", _SYS_ROOT / "engines", _SYS_ROOT / "agents", _SYS_ROOT / "llm", _SYS_ROOT / "storage", _SYS_ROOT]:
    _p = str(_sub)
    if _p not in sys.path:
        sys.path.insert(0, _p)

from config import (
    get_output_dir, get_active_provider_name, LLM_PARAMS,
    AGENT_MODELS, list_providers, set_active_provider, reload_config, list_provider_models,
    set_provider_active_model, load_providers
)
from settings import settings
from session_manager import session_manager, Session
from engines.quota_engine import quota_engine
from llm_client import call_llm_stream
import event_bus
import engine_runtime
from engine_runtime import Engine, EngineError, VERSION

logger = logging.getLogger("web_agent")

_MAX_BODY = 8 * 1024 * 1024



def get_available_models(provider_name: str) -> list[dict]:
    """Seçilen sağlayıcıya göre kullanılabilir model listesini döndürür."""
    if provider_name == "ollama":
        installed = []
        running = set()
        # 1. VRAM'de aktif model var mı? (api/ps)
        try:
            req = urllib.request.urlopen("http://localhost:11434/api/ps", timeout=1.2)
            ps_data = json.loads(req.read().decode("utf-8"))
            for m in ps_data.get("models", []):
                running.add(m.get("name", "").split(":")[0])
                running.add(m.get("name", ""))
        except Exception:
            pass

        # 2. İndirilmiş modeller (api/tags)
        try:
            req = urllib.request.urlopen("http://localhost:11434/api/tags", timeout=1.2)
            tags_data = json.loads(req.read().decode("utf-8"))
            for m in tags_data.get("models", []):
                name = m.get("name", "")
                size_gb = round(m.get("size", 0) / (1024**3), 1)
                is_active_vram = (name in running) or (name.split(":")[0] in running)
                label = f"{name} ({size_gb} GB)"
                if is_active_vram:
                    label += " ⚡ [VRAM'de Aktif]"
                installed.append({
                    "id": f"ollama/{name}" if not name.startswith("ollama/") else name,
                    "name": name,
                    "label": label,
                    "in_vram": is_active_vram,
                    "size_gb": size_gb,
                })
        except Exception:
            pass

        if not installed:
            installed = [
                {"id": "ollama/qwen3.8:latest", "name": "qwen3.8:latest", "label": "qwen3.8:latest (Lokal)", "in_vram": False},
                {"id": "ollama/qwen3.5:4b", "name": "qwen3.5:4b", "label": "qwen3.5:4b (Lokal)", "in_vram": False}
            ]
        return installed

    elif provider_name == "nvidia":
        return [
            {"id": "openai/deepseek-ai/deepseek-v4-pro-0813", "name": "deepseek-ai/deepseek-v4-pro-0813", "label": "DeepSeek V4 Pro (H100 Cloud, 65K)"},
            {"id": "openai/meta/llama-3.3-70b-instruct", "name": "meta/llama-3.3-70b-instruct", "label": "Meta LLaMA 3.3 70B Instruct"},
            {"id": "openai/mistralai/mistral-large-2-instruct", "name": "mistralai/mistral-large-2-instruct", "label": "Mistral Large 2 (128K)"},
            {"id": "openai/nvidia/llama-3.1-nemotron-70b-instruct", "name": "nvidia/llama-3.1-nemotron-70b-instruct", "label": "NVIDIA Nemotron 70B"}
        ]

    elif provider_name == "openrouter":
        return [
            {"id": "openrouter/qwen/qwen-2.5-coder-32b-instruct", "name": "qwen/qwen-2.5-coder-32b-instruct", "label": "Qwen 2.5 Coder 32B (OpenRouter)"},
            {"id": "openrouter/deepseek/deepseek-chat", "name": "deepseek/deepseek-chat", "label": "DeepSeek V3 / R1 (OpenRouter)"},
            {"id": "openrouter/anthropic/claude-3.5-sonnet", "name": "anthropic/claude-3.5-sonnet", "label": "Claude 3.5 Sonnet"},
            {"id": "openrouter/meta-llama/llama-3.3-70b-instruct", "name": "meta-llama/llama-3.3-70b-instruct", "label": "LLaMA 3.3 70B Instruct"}
        ]

    elif provider_name == "moonshot":
        return [
            {"id": "moonshot/moonshot-v1-8k", "name": "moonshot-v1-8k", "label": "Kimi K2 (8K Context)"},
            {"id": "moonshot/moonshot-v1-32k", "name": "moonshot-v1-32k", "label": "Kimi K2 (32K Context)"},
            {"id": "moonshot/moonshot-v1-128k", "name": "moonshot-v1-128k", "label": "Kimi K2 (128K Context)"}
        ]

    elif provider_name == "lm_studio":
        return [
            {"id": "openai/local-model", "name": "local-model", "label": "Lokal Aktif Model (Port 1234)"}
        ]

    elif provider_name == "llama_cpp":
        models = []
        # providers_config.json'daki available_models veya model_context_windows'tan oku
        try:
            from config import load_providers as _lp
            p_data = _lp().get("providers", {}).get("llama_cpp", {})
            avail = p_data.get("available_models", {})
            ctx_wins = p_data.get("model_context_windows", {})
            if avail:
                for m_name, m_info in avail.items():
                    ctx = m_info.get("context_window", p_data.get("default_context_window", 32768))
                    size = m_info.get("size", "")
                    desc = m_info.get("description", "")
                    label_parts = [m_name]
                    if size:
                        label_parts.append(f"({size})")
                    if desc:
                        label_parts.append(f"— {desc}")
                    models.append({
                        "id": f"openai/{m_name}",
                        "name": m_name,
                        "label": " ".join(label_parts),
                        "context_window": ctx,
                    })
            elif ctx_wins:
                for m_name, ctx in ctx_wins.items():
                    if m_name == "default":
                        continue
                    models.append({
                        "id": f"openai/{m_name}",
                        "name": m_name,
                        "label": f"{m_name} ({ctx // 1024}K ctx)",
                        "context_window": ctx,
                    })
        except Exception:
            pass

        # models/ klasörünü de tara (config'de olmayan GGUF'lar için)
        if not models:
            llama_models_dir = Path(__file__).parent.parent / "llama_server" / "models"
            if llama_models_dir.exists():
                for gguf in sorted(llama_models_dir.glob("*.gguf")):
                    m_name = gguf.stem
                    size_gb = round(gguf.stat().st_size / (1024 ** 3), 1)
                    models.append({
                        "id": f"openai/{m_name}",
                        "name": m_name,
                        "label": f"{m_name} ({size_gb} GB)",
                    })

        if not models:
            models = [{"id": "openai/default", "name": "default", "label": "Lokal Aktif Model (Port 8080)"}]

        return models

    return []



class SSEWriter:
    """Tek bir HTTP response üzerinden event:/data: çerçeveleriyle SSE akışı yazar.

    Eski (deprecated) /api/chat, /api/llm/complete ve /api/pipeline/run uclari kullanir.
    """

    def __init__(self, handler: "EngineHandler"):
        self.handler = handler
        self._lock = threading.Lock()
        self._closed = False

    def start(self):
        self.handler.send_response(200)
        self.handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.handler.send_header("Cache-Control", "no-cache")
        self.handler.send_header("X-Accel-Buffering", "no")
        self.handler.end_headers()

    def send(self, event: str, data) -> bool:
        """True döner: yazma başarılı. False: bağlantı kapanmış (client ayrıldı)."""
        if self._closed:
            return False
        payload = json.dumps(data, ensure_ascii=False)
        frame = f"event: {event}\ndata: {payload}\n\n".encode("utf-8")
        with self._lock:
            try:
                self.handler.wfile.write(frame)
                self.handler.wfile.flush()
                return True
            except Exception:
                self._closed = True
                return False


_ROLE_ICONS = {
    "product_manager": "📋", "software_architect": "🏗️", "developer": "💻",
    "qa_tester": "🧪", "reviewer": "🔍", "security_auditor": "🛡️",
    "documentation_writer": "📝", "devops_engineer": "🚀", "optimizer": "⚡",
    "coordinator": "🧭", "custom": "🤖",
}

# main.py'nin progress_callback'inde kullandığı "phase" isimlerini
# PipelineStepEvent.status ile eşler (web_ui/src/lib/pipeline/pipelineRunner.ts).
_PHASE_TO_STATUS = {
    "start": "start",
    "generating": "progress",
    "error": "error",
    "missing_files": "progress",
    "completed": "done",
}


def _pipeline_step_event(step: int, total: int, agent, phase: str, extra: dict) -> dict:
    role = getattr(agent, "role_type", "custom")
    status = _PHASE_TO_STATUS.get(phase, "progress")
    extra = extra or {}

    message = {
        "start": f"{getattr(agent, 'display_name', role)} başladı",
        "generating": "Üretiliyor...",
        "error": extra.get("error", "Hata oluştu"),
        "missing_files": f"Eksik dosyalar tespit edildi: {', '.join(extra.get('missing', []) or [])}",
        "completed": f"{len(extra.get('written', []) or [])} dosya üretildi" if extra.get("written") else "Tamamlandı",
    }.get(phase, phase)

    written = extra.get("written") or []
    test_results = extra.get("test_results")
    if test_results:
        status = "test_fail" if test_results.get("error") or extra.get("is_loop_triggered") else (
            "test_pass" if written else status
        )

    return {
        "stage": step,
        "totalStages": total,
        "stageName": role,
        "stageIcon": _ROLE_ICONS.get(role, "🤖"),
        "status": status,
        "message": message,
        "file": written[0] if written else None,
        "details": {
            "files": written,
            "role": role,
            "model": getattr(agent, "model", None),
            **extra,
        },
    }




# ─────────────────────────────────────────────
# Yardimcilar: engine.json, ayarlar, dosya agaci
# ─────────────────────────────────────────────

def engine_dir() -> Path:
    """engine.json dizini (~/.myfcli). MYF_ENGINE_DIR testler/ozel kurulumlar icin override."""
    env = os.environ.get("MYF_ENGINE_DIR")
    return Path(env).expanduser() if env else Path.home() / ".myfcli"


def engine_json_path() -> Path:
    return engine_dir() / "engine.json"


def write_engine_json(port: int, token: str) -> Path:
    """engine.json'u 0600 izinle atomik yazar."""
    d = engine_dir()
    d.mkdir(parents=True, exist_ok=True)
    path = engine_json_path()
    tmp = path.with_name(f"engine.json.{os.getpid()}.tmp")
    data = {
        "pid": os.getpid(), "port": int(port), "token": token,
        "started_at": datetime.now().isoformat(timespec="seconds"), "version": VERSION,
    }
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    return path


def remove_engine_json() -> None:
    """Yalniz kendi yazdigimiz engine.json'u sil (baska bir motorun dosyasina dokunma)."""
    path = engine_json_path()
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
        if int(info.get("pid", -1)) == os.getpid():
            path.unlink()
    except (OSError, ValueError):
        pass


def _bare_model(full: str, provider: str = None) -> str:
    """'ollama/qwen3.5:9b' -> 'qwen3.5:9b' (saglayici model_prefix'i sokulur)."""
    full = full or ""
    try:
        prov = provider or get_active_provider_name()
        prefix = load_providers().get("providers", {}).get(prov, {}).get("model_prefix", "")
        if prefix and full.startswith(prefix + "/"):
            return full[len(prefix) + 1:]
    except Exception:
        pass
    return full


def _active_model_bare() -> str:
    return _bare_model(AGENT_MODELS.get("coordinator") or settings.default_model)


def _settings_dict() -> dict:
    return {
        "provider": get_active_provider_name(),
        "model": _active_model_bare(),
        "execution_mode": settings.execution_mode,
        "permission_mode": settings.permission_mode,
        "think_mode": settings.think_mode,
        "num_ctx": settings.ollama_num_ctx,
        "max_output_tokens": settings.max_output_tokens,
        # eski (deprecated) istemciler icin ek alanlar
        "mode": settings.execution_mode,
        "temperature": settings.temperature,
        "max_tokens": settings.max_tokens,
        "default_model": settings.default_model,
        "coordinator_name": settings.coordinator_name,
        "micro_fix_max_tries": settings.micro_fix_max_tries,
        "full_autonomy_cap": settings.full_autonomy_cap,
        "repomap_tokens": settings.repomap_tokens,
        "auto_audit_log": settings.auto_audit_log,
        "warmup": settings.warmup,
        "providers": list_providers(),
    }


def apply_settings_patch(payload: dict) -> None:
    """Kismi ayar guncellemesi (PATCH /api/settings ve eski POST ortak)."""
    if "mode" in payload and "execution_mode" not in payload:
        payload = {**payload, "execution_mode": payload["mode"]}
    if "execution_mode" in payload:
        settings.execution_mode = payload["execution_mode"]
    if "think_mode" in payload:
        settings.think_mode = bool(payload["think_mode"])
    if "temperature" in payload:
        settings.temperature = float(payload["temperature"])
    if "max_tokens" in payload:
        settings.max_tokens = int(payload["max_tokens"])
    if "num_ctx" in payload:
        settings.ollama_num_ctx = int(payload["num_ctx"])
    if "permission_mode" in payload:
        settings.permission_mode = payload["permission_mode"]
    if "micro_fix_max_tries" in payload:
        settings.micro_fix_max_tries = int(payload["micro_fix_max_tries"])
    if "full_autonomy_cap" in payload:
        settings.full_autonomy_cap = int(payload["full_autonomy_cap"])
    if "repomap_tokens" in payload:
        settings.repomap_tokens = int(payload["repomap_tokens"])
    if "auto_audit_log" in payload:
        settings.auto_audit_log = bool(payload["auto_audit_log"])
    if "warmup" in payload:
        settings.warmup = bool(payload["warmup"])

    # Saglayici ve model degisimi
    if "provider" in payload:
        prov = payload["provider"]
        if prov != get_active_provider_name():
            set_active_provider(prov)

    if "model" in payload and payload["model"]:
        # Bare ad gelir; saglayici on-ekini mevcut config yardimcisi ekler
        try:
            chosen_m = set_provider_active_model(get_active_provider_name(), str(payload["model"]))
        except ValueError:
            chosen_m = str(payload["model"])
        settings.default_model = chosen_m
        settings.planning_model = chosen_m
        settings.code_model = chosen_m
        settings.micro_fix_model = chosen_m
        settings.coordinator_model = chosen_m

    settings.save()
    reload_config()


_TREE_IGNORE = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache",
                ".ruff_cache", ".mypy_cache", ".idea", ".vscode", ".myfcli"}


def list_project_files(root: Path, limit: int = 5000) -> list:
    """Proje dosyalarinin proje-goreli (posix) yollari; gizli/agir dizinler atlanir."""
    out: list = []
    root = Path(root)
    if not root.is_dir():
        return out
    for cur, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in _TREE_IGNORE and not d.startswith("."))
        for f in sorted(files):
            if f.startswith("."):
                continue
            out.append(os.path.relpath(os.path.join(cur, f), root).replace("\\", "/"))
            if len(out) >= limit:
                return out
    return out


def read_project_file(root: Path, rel: str, max_bytes: int = 1024 * 1024) -> dict:
    """Proje klasorune hapsedilmis dosya okuma (path traversal / mutlak yol / symlink kacisi kapali)."""
    root = Path(root).resolve()
    if not rel:
        raise EngineError(400, "path gerekli")
    target = (root / rel).resolve()
    if target != root and root not in target.parents:
        raise EngineError(403, "erisim reddedildi: proje disina cikilamaz")
    if not target.is_file():
        raise EngineError(404, "dosya bulunamadi")
    raw = target.read_bytes()[: max_bytes + 1]
    truncated = len(raw) > max_bytes
    raw = raw[:max_bytes]
    if b"\x00" in raw[:4096]:
        return {"path": rel, "binary": True, "content": "", "size": target.stat().st_size, "truncated": False}
    return {"path": rel, "binary": False, "content": raw.decode("utf-8", errors="replace"),
            "size": target.stat().st_size, "truncated": truncated}


# Eski -> yeni izin karari (POST /api/permission/respond; deprecated)
_LEGACY_DECISION = {"once": "1", "file": "2", "session": "5", "deny": "7"}


class _Streamed:
    """Rota fonksiyonu yaniti kendisi yazdi (SSE vb.)."""


STREAMED = _Streamed()

_ROUTES = []  # (method, compiled_regex, attr_name)


def route(method: str, pattern: str):
    def deco(fn):
        _ROUTES.append((method, re.compile("^" + pattern + "$"), fn.__name__))
        return fn
    return deco


class EngineHandler(BaseHTTPRequestHandler):
    """HTTP islemcisi. `engine` ve `token` EngineServer tarafindan alt sinifa baglanir."""

    engine: Engine = None  # type: ignore[assignment]
    token: str = ""
    server_ref = None  # EngineServer
    protocol_version = "HTTP/1.0"

    def log_message(self, format, *args):
        return

    # ── temel yardimcilar ─────────────────────
    def _json(self, code: int, obj) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0:
            return {}
        if n > _MAX_BODY:
            raise EngineError(413, "istek govdesi cok buyuk")
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8"))
        except ValueError:
            raise EngineError(400, "gecersiz JSON")
        return data if isinstance(data, dict) else {}

    def _authorized(self) -> bool:
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return False
        return hmac.compare_digest(auth[7:].strip().encode("utf-8"), self.token.encode("utf-8"))

    # ── dagitim ───────────────────────────────
    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def _dispatch(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if method == "GET" and path == "/api/health":
                return self._json(200, {"ok": True, "version": VERSION})
            if not path.startswith("/api/"):
                return self._json(404, {"error": "not found"})
            if not self._authorized():
                return self._json(401, {"error": "unauthorized"})
            query = parse_qs(parsed.query)
            for m, rx, name in _ROUTES:
                if m != method:
                    continue
                mt = rx.match(path)
                if mt:
                    body = self._body() if method in ("POST", "PATCH") else {}
                    res = getattr(self, name)(mt, query, body)
                    if res is not STREAMED:
                        self._json(200, res)
                    return
            self._json(404, {"error": "not found"})
        except EngineError as e:
            self._json(e.status, {"error": e.message})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # noqa: BLE001
            logger.exception("[web_server] istek hatasi: %s %s", method, path)
            try:
                self._json(500, {"error": str(exc)})
            except Exception:
                pass

    # ── SSE yardimcilari ──────────────────────
    def _sse_start(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def _sse_write(self, ev: dict, with_id: bool = True) -> None:
        head = f"id: {ev['seq']}\n" if with_id and "seq" in ev else ""
        frame = f"{head}event: {ev['type']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
        self.wfile.write(frame.encode("utf-8"))
        self.wfile.flush()

    # ═════════ Protokol uclari ═════════

    @route("GET", r"/api/events")
    def _r_events(self, m, q, _b):
        eng = self.engine
        sid = (q.get("session") or [None])[0] or eng.active_id()
        es = eng.get(sid or "")
        raw_since = (q.get("since") or [None])[0] or self.headers.get("Last-Event-ID") or "0"
        try:
            since = int(raw_since)
        except ValueError:
            since = 0
        client = (q.get("client") or [""])[0]
        client = client if client in ("cli", "web") else ""
        sub = event_bus.bus.subscribe(es.id, since=since)  # once abone ol: kayip olay olmasin
        if client:
            eng.presence_add(es.id, client)
        try:
            self._sse_start()
            # Baglanti anlik goruntusu: seq/id tasimaz (istemci seq takibini bozmasin)
            snap = {"ts": datetime.now().isoformat(timespec="milliseconds"), "session": es.id,
                    "run": es.run.id if es.run else None, "type": "session", **eng.session_payload(es)}
            self._sse_write(snap, with_id=False)
            self._sse_write({"ts": snap["ts"], "session": es.id, "run": snap["run"], "type": "clients",
                             **eng.presence(es.id)}, with_id=False)
            idle = 0.0
            while True:
                try:
                    ev = sub.q.get(timeout=0.25)
                except queue.Empty:
                    # İstemci kapandı mı? (pencere kapatma/kill dahil) Soket EOF ile okunabilir olur;
                    # 15 sn'lik ping'i beklemeden ~1 sn içinde fark et -> presence düşer, boşta motor kapanır.
                    if _peer_closed(self.connection):
                        break
                    idle += 0.25
                    if idle >= 15:
                        idle = 0.0
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                    continue
                if ev is None:
                    break
                idle = 0.0
                self._sse_write(ev)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            event_bus.bus.unsubscribe(sub)
            if client:
                eng.presence_remove(es.id, client)
        return STREAMED

    @route("GET", r"/api/sessions")
    def _r_sessions(self, m, q, _b):
        act = self.engine.active_id()
        out = self.engine.list_sessions()
        for it in out:
            it["active"] = it["id"] == act
        return {"sessions": out}

    @route("POST", r"/api/sessions")
    def _r_session_create(self, m, q, body):
        es = self.engine.create_session(str(body.get("title") or ""), str(body.get("project_dir") or ""))
        self.engine.emit_session(es)
        return {"id": es.id, "title": es.sess.title, "project_dir": str(es.sess.project_dir)}

    @route("POST", r"/api/sessions/([^/]+)/activate")
    def _r_session_activate(self, m, q, body):
        es = self.engine.activate(unquote(m.group(1)))
        return {"ok": True, "id": es.id, **self.engine.session_payload(es)}

    @route("POST", r"/api/sessions/([^/]+)/folder")
    def _r_session_folder(self, m, q, body):
        return self.engine.set_folder(unquote(m.group(1)), str(body.get("path") or ""), bool(body.get("create")))

    @route("POST", r"/api/sessions/([^/]+)/message")
    def _r_session_message(self, m, q, body):
        res = self.engine.send_message(unquote(m.group(1)), str(body.get("text") or ""),
                                       str(body.get("client") or "web"))
        self._json(202, res)
        return STREAMED

    @route("POST", r"/api/sessions/([^/]+)/runs")
    def _r_session_run(self, m, q, body):
        opts = body.get("options") if isinstance(body.get("options"), dict) else {}
        run = self.engine.start_run(unquote(m.group(1)), str(body.get("brief") or ""), opts)
        self._json(202, {"ok": True, "run": run.id, "session": run.session_id})
        return STREAMED

    @route("POST", r"/api/runs/([^/]+)/cancel")
    def _r_run_cancel(self, m, q, body):
        return self.engine.cancel_run(unquote(m.group(1)))

    @route("POST", r"/api/permissions/([^/]+)")
    def _r_permission(self, m, q, body):
        status, choice = self.engine.broker.answer(unquote(m.group(1)), str(body.get("choice", "")),
                                                   str(body.get("client") or "client"))
        if status == "unknown":
            raise EngineError(404, "izin istegi bulunamadi")
        # 'resolved': baska istemci once cevapladi (ilk cevap kazanir) -> ok:false
        return {"ok": status == "ok", "resolved": status == "resolved", "choice": choice}

    @route("GET", r"/api/sessions/([^/]+)/files")
    def _r_files(self, m, q, _b):
        es = self.engine.get(unquote(m.group(1)))
        root = Path(es.sess.project_dir)
        files = []
        for rel in list_project_files(root):
            try:
                size = (root / rel).stat().st_size
            except OSError:
                size = 0
            files.append({"path": rel, "size": size})
        return {"files": files}

    @route("GET", r"/api/sessions/([^/]+)/file")
    def _r_file(self, m, q, _b):
        es = self.engine.get(unquote(m.group(1)))
        return read_project_file(es.sess.project_dir, (q.get("path") or [""])[0])

    @route("GET", r"/api/settings")
    def _r_settings_get(self, m, q, _b):
        return _settings_dict()

    @route("PATCH", r"/api/settings")
    def _r_settings_patch(self, m, q, body):
        apply_settings_patch(body)
        self._after_settings_change()
        return _settings_dict()

    def _after_settings_change(self) -> None:
        for es in list(self.engine._sessions.values()):
            try:
                es.coordinator.refresh_settings()
            except Exception:
                pass
        cur = self.engine.active_id()
        if cur:
            try:
                self.engine.emit_session(self.engine.get(cur))
            except EngineError:
                pass

    @route("GET", r"/api/models")
    def _r_models(self, m, q, _b):
        prov = (q.get("provider") or [get_active_provider_name()])[0]
        try:
            names = list_provider_models(prov)
        except Exception:
            names = []
        active = _active_model_bare() if prov == get_active_provider_name() else ""
        out = {"provider": prov, "active": active, "models": names}
        if (q.get("detail") or ["0"])[0] == "1":
            out["items"] = get_available_models(prov)  # eski zengin format (deprecated)
        return out

    @route("POST", r"/api/shutdown")
    def _r_shutdown(self, m, q, body):
        self._json(200, {"status": "stopped"})
        srv = self.server_ref
        if srv:
            threading.Thread(target=srv.shutdown, daemon=True).start()
        return STREAMED

    # ═════════ ESKI (DEPRECATED) uclar ═════════

    @route("GET", r"/api/status")
    def _l_status(self, m, q, _b):  # deprecated
        prov = get_active_provider_name()
        quota_text = quota_engine.get_provider_quota_display(prov, LLM_PARAMS.get("api_key", ""))
        curr = session_manager.current_session
        pdir = str(curr.project_dir) if curr else get_output_dir()
        return {
            "provider": prov,
            "model": AGENT_MODELS.get("coordinator") or settings.default_model,
            "quota": quota_text,
            "project_dir": pdir,
            "project_dir_name": Path(pdir).name,
            "session_id": curr.session_id if curr else "sess",
        }

    @route("GET", r"/api/files")
    def _l_files(self, m, q, _b):  # deprecated -> GET /api/sessions/{id}/files
        return list_project_files(Path(get_output_dir()))

    @route("GET", r"/api/file-content")
    def _l_file_content(self, m, q, _b):  # deprecated -> GET /api/sessions/{id}/file
        res = read_project_file(Path(get_output_dir()), (q.get("path") or [""])[0])
        body = res["content"].encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        return STREAMED

    @route("POST", r"/api/settings")
    def _l_settings_post(self, m, q, body):  # deprecated -> PATCH /api/settings
        try:
            apply_settings_patch(body)
            self._after_settings_change()
            return {"ok": True}
        except Exception as e:  # noqa: BLE001
            self._json(500, {"ok": False, "error": str(e)})
            return STREAMED

    @route("POST", r"/api/sessions/switch")
    def _l_session_switch(self, m, q, body):  # deprecated -> POST /api/sessions/{id}/activate
        p = Path(str(body.get("path") or ""))
        with engine_runtime.preserving_output_dir():
            s_obj = Session.load_from_dir(p)
        if not s_obj:
            raise EngineError(400, "oturum yuklenemedi")
        es = self.engine._adopt(s_obj)
        self.engine.activate(es.id)
        hist = [{"role": mm.get("role", "user"), "content": mm.get("content", "")}
                for mm in es.coordinator.history]
        return {"ok": True, "history": hist, "session_id": es.id}

    @route("POST", r"/api/sessions/new")
    def _l_session_new(self, m, q, body):  # deprecated -> POST /api/sessions
        es = self.engine.create_session("Yeni Oturum")
        self.engine.activate(es.id)
        return {"ok": True, "session_id": es.id, "project_dir": str(es.sess.project_dir)}

    @route("POST", r"/api/permission/respond")
    def _l_permission_respond(self, m, q, body):  # deprecated -> POST /api/permissions/{id}
        choice = _LEGACY_DECISION.get(str(body.get("decision", "deny")), "7")
        status, _c = self.engine.broker.answer(str(body.get("id", "")), choice, "web-legacy")
        return {"ok": status == "ok"}

    @route("POST", r"/api/llm/complete")
    def _l_llm_complete(self, m, q, body):  # deprecated: motor-bagimsiz streaming completion
        sse = SSEWriter(self)
        sse.start()

        def _on_token(token: str, token_type: str = "content"):
            sse.send("token", {"type": token_type, "text": token})

        try:
            full_text = call_llm_stream(
                body.get("messages") or [], model=body.get("model") or None, on_token=_on_token,
                temperature=body.get("temperature"), max_tokens=body.get("max_tokens"),
                think_mode=body.get("think_mode"),
            )
            sse.send("done", {"text": full_text})
        except Exception as exc:  # noqa: BLE001
            sse.send("done", {"text": "", "error": str(exc)})
        return STREAMED

    @route("POST", r"/api/chat")
    def _l_chat(self, m, q, body):  # deprecated -> POST /api/sessions/{id}/message + SSE
        prompt = str(body.get("prompt", "")).strip()
        if not prompt:
            raise EngineError(400, "prompt gerekli")
        es = self.engine.activate(self.engine.active_id() or "")
        sse = SSEWriter(self)
        sse.start()

        def token_callback(token: str, token_type: str = "content"):
            if token:
                sse.send("token", {"type": token_type, "text": token})

        try:
            with es.chat_lock:
                full_resp, is_pipeline = es.coordinator.chat(prompt, on_token=token_callback)
            sse.send("chat_done", {"response": full_resp, "is_pipeline": is_pipeline})
        except Exception as exc:  # noqa: BLE001
            sse.send("chat_done", {"response": "", "is_pipeline": False, "error": str(exc)})
        return STREAMED

    @route("POST", r"/api/pipeline/run")
    def _l_pipeline_run(self, m, q, body):  # deprecated -> POST /api/sessions/{id}/runs + SSE
        brief = str(body.get("project_brief", "")).strip()
        if not brief:
            raise EngineError(400, "project_brief gerekli")
        eng = self.engine
        es = eng.activate(eng.active_id() or "")
        if body.get("project_dir"):
            eng.set_folder(es.id, str(body["project_dir"]), True)
        sse = SSEWriter(self)
        sse.start()
        sub = event_bus.bus.subscribe(es.id, since=event_bus.bus.last_seq(es.id))

        def _cb(step, total, agent, phase, extra=None):
            sse.send("pipeline_step", _pipeline_step_event(step, total, agent, phase, extra or {}))

        try:
            eng.start_run(es.id, brief, {"full_autonomy": bool(body.get("full_autonomy")),
                                         "sandbox": bool(body.get("sandbox"))}, extra_progress_cb=_cb)
        except EngineError as e:
            event_bus.bus.unsubscribe(sub)
            sse.send("pipeline_done", {"ok": False, "error": e.message})
            return STREAMED
        try:
            while True:
                try:
                    ev = sub.q.get(timeout=15)
                except queue.Empty:
                    if not sse.send("ping", {}):
                        break
                    continue
                if ev is None:
                    break
                if ev["type"] == "permission.request":
                    sse.send("permission_request", {
                        "id": ev["id"], "action": ev["action"], "resource": ev["resource"],
                        "agentName": ev["agent"], "isExternal": not ev["internal"]})
                elif ev["type"] == "run.finished":
                    sse.send("pipeline_done", {"ok": ev["status"] in ("success", "partial"), "result": {
                        "status": ev["status"], "files_written": ev.get("files", []),
                        "project_dir": str(es.sess.project_dir)}})
                    break
        finally:
            event_bus.bus.unsubscribe(sub)
        return STREAMED


class EngineServer:
    """ThreadingHTTPServer + engine.json yasam dongusu. Testler port=0 ile in-thread calistirir."""

    def __init__(self, host: str = "127.0.0.1", port: int = 3005, engine: Engine = None,
                 token: str = None, write_info: bool = True):
        self.engine = engine or Engine()
        self.token = token or secrets.token_hex(16)
        self.host = host
        self.write_info = write_info
        handler = type("BoundEngineHandler", (EngineHandler,), {
            "engine": self.engine, "token": self.token, "server_ref": self,
        })
        self.httpd = ThreadingHTTPServer((host, port), handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self._thread = None
        self._closed = False

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        """Arka plan thread'inde servis et (testler)."""
        self.engine.install()
        if self.write_info:
            write_engine_json(self.port, self.token)
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True, name="engine-http")
        self._thread.start()

    def serve_forever(self) -> None:
        self.engine.install()
        if self.write_info:
            write_engine_json(self.port, self.token)
        try:
            self.httpd.serve_forever()
        finally:
            self.close()

    def shutdown(self) -> None:
        """serve_forever'i durdurur (baska thread'den cagrilabilir)."""
        self.httpd.shutdown()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.engine.shutdown()
        except Exception:
            logger.exception("[web_server] engine kapatilirken hata")
        try:
            self.httpd.server_close()
        except Exception:
            pass
        self.engine.uninstall()
        if self.write_info:
            remove_engine_json()

    def stop(self) -> None:
        """start() ile baslatilmis sunucuyu tam kapat."""
        try:
            self.httpd.shutdown()
        except Exception:
            pass
        if self._thread:
            self._thread.join(timeout=5)
        self.close()


def _existing_engine_alive() -> dict:
    """engine.json'daki motor hala saglikliysa bilgisini dondur (aksi halde {})."""
    try:
        info = json.loads(engine_json_path().read_text(encoding="utf-8"))
        with urllib.request.urlopen(f"http://127.0.0.1:{int(info['port'])}/api/health", timeout=1.5) as r:
            if json.loads(r.read().decode("utf-8")).get("ok"):
                return info
    except Exception:
        pass
    return {}



def _peer_closed(sock) -> bool:
    """SSE istemcisi bağlantıyı kapattı mı? (okunabilir + 0 bayt = EOF). Bloklamaz."""
    try:
        r, _, _ = select.select([sock], [], [], 0)
        if not r:
            return False
        return sock.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


def _start_idle_watchdog(server: "EngineServer") -> None:
    """Son istemci (CLI/web) ayrılınca ve iş yokken motoru HEMEN kapat.
    Kullanıcı CLI penceresini kapatınca (SIGHUP, /quit yok) motor arkada eski kodla günlerce
    yaşıyordu. Çalışan pipeline varsa bitmesi beklenir. Kopan SSE istemcisi ~0.25 sn içinde
    fark edilir (_peer_closed). Motor yeni açıldığında ilk istemcinin bağlanması için en fazla
    MYF_ENGINE_START_GRACE sn (varsayılan 20) beklenir. MYF_ENGINE_IDLE_EXIT=saniye (0 = kapatma yok)."""
    try:
        limit = float(os.environ.get("MYF_ENGINE_IDLE_EXIT", "0.5"))
        grace = float(os.environ.get("MYF_ENGINE_START_GRACE", "20"))
    except ValueError:
        limit, grace = 0.5, 20.0
    if limit <= 0:
        return
    started = time.monotonic()

    def _loop():
        seen_client = False
        idle_since = None
        while True:
            time.sleep(0.25)
            eng = server.engine
            if not eng.is_idle():
                seen_client = True
                idle_since = None
                continue
            if not seen_client and time.monotonic() - started < grace:
                continue  # açılışta CLI henüz bağlanmadı
            idle_since = idle_since or time.monotonic()
            if time.monotonic() - idle_since >= limit:
                print("  [KAPATILIYOR] Bağlı istemci ve iş kalmadı; motor kapanıyor.", flush=True)
                server.shutdown()
                return

    threading.Thread(target=_loop, daemon=True, name="engine-idle-watchdog").start()


def start_web_server(port: int = 3005, open_browser: bool = False, host: str = "127.0.0.1"):
    """Motoru baslatir (bloklayici). open_browser eski imza icin korunur, yok sayilir."""
    if host not in ("127.0.0.1", "localhost", "::1"):
        print(f"  [UYARI] Motor {host} adresine baglandi: agdaki herkes TCP'ye erisebilir. "
              "Her /api istegi Bearer token ister, ancak trafik sifrelenmez; yalnizca guvendiginiz aglarda kullanin.")
    server = EngineServer(host=host, port=port)
    print("\n" + "=" * 60)
    print("  MYF Engine basladi")
    print(f"  Adres      : http://{host}:{server.port}")
    print(f"  engine.json: {engine_json_path()}")
    print("  Kapatmak icin: Ctrl+C (ya da POST /api/shutdown)")
    print("=" * 60 + "\n", flush=True)

    def _term(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    try:
        signal.signal(signal.SIGTERM, _term)
    except (ValueError, OSError):
        pass
    atexit.register(remove_engine_json)
    _start_idle_watchdog(server)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  [KAPATILIYOR] Motor durduruldu.")
        server.close()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="MYF Engine")
    parser.add_argument("--port", type=int, default=3005, help="Motor portu (varsayılan: 3005)")
    parser.add_argument("--host", default=os.environ.get("MYF_WEB_HOST", "127.0.0.1"),
                        help="Bind adresi (varsayılan: 127.0.0.1; LAN için 0.0.0.0 veya MYF_WEB_HOST)")
    parser.add_argument("--no-browser", action="store_true", help="(eski; yok sayılır)")
    args = parser.parse_args()

    alive = _existing_engine_alive()
    if alive:
        print(f"  Motor zaten çalışıyor (pid {alive.get('pid')}, port {alive.get('port')}).")
        sys.exit(0)
    start_web_server(port=args.port, host=args.host)
