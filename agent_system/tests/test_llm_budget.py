"""num_ctx/num_predict, think_roles, backoff siniri ve prompt butceleri testleri."""
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
for _d in ("core", "engines", "agents", "llm", "storage"):
    sys.path.insert(0, str(_ROOT / _d))

import llm_client
import agents as ag
from settings import settings


def _agent(role="developer", model="ollama/qwen3.5:9b"):
    return ag.AgentDefinition(
        id=role, display_name=role, role_type=role, model=model, pipeline_order=1,
        enabled=True, description="", system_prompt="", output_brain_section="x",
        expects_input=["prd", "architecture", "code_files", "repomap"],
        produces_output="o",
    )


# ── num_ctx / num_predict ────────────────────────────────────────
def test_compute_max_output_clamps_to_window():
    assert llm_client.compute_max_output(16384, 2000, 4096) == 4096
    assert llm_client.compute_max_output(16384, 14000, 4096) == 16384 - 14000 - 256
    assert llm_client.compute_max_output(8192, 4000, 4096) == 8192 - 4000 - 256


def test_compute_max_output_never_nonpositive():
    assert llm_client.compute_max_output(8192, 9000, 4096) == 256
    assert llm_client.compute_max_output(8192, 8192, 4096) > 0


def test_ollama_ctx_from_settings(monkeypatch):
    monkeypatch.setitem(settings._data, "ollama_num_ctx", 12288)
    assert llm_client.get_model_context_window("ollama/qwen3.5:9b") == 12288
    # acik kucuk sinir asilmaz
    assert llm_client.get_model_context_window("ollama/qwen3:27b") == 4096


# ── think_roles ──────────────────────────────────────────────────
def test_think_only_for_think_roles(monkeypatch):
    monkeypatch.setitem(settings._data, "think_mode", True)
    monkeypatch.setitem(settings._data, "think_roles", ["coordinator", "product_manager", "software_architect"])
    assert llm_client.think_enabled_for("software_architect")
    assert llm_client.think_enabled_for("coordinator")
    for r in ("developer", "qa_tester", "reviewer", "micro_fix", "documentation_writer"):
        assert not llm_client.think_enabled_for(r)
    monkeypatch.setitem(settings._data, "think_mode", False)
    assert not llm_client.think_enabled_for("coordinator")


def test_call_llm_passes_think_per_role(monkeypatch):
    monkeypatch.setitem(settings._data, "think_mode", True)
    seen = {}

    def fake(**kw):
        seen.update(kw)
        return "ok"
    monkeypatch.setattr(llm_client, "call_ollama_chat", fake)
    llm_client.call_llm("developer", "sys", "usr", model="ollama/qwen3.5:9b")
    assert seen["think_mode"] is False
    assert seen["num_ctx"] == settings.ollama_num_ctx
    assert 0 < seen["max_tokens"] <= settings.max_output_tokens
    llm_client.call_llm("software_architect", "sys", "usr", model="ollama/qwen3.5:9b")
    assert seen["think_mode"] is True


# ── backoff ──────────────────────────────────────────────────────
def test_backoff_delay_capped_and_total_capped():
    delay, waited, sleeps = 5.0, 0.0, []
    while True:
        s, delay, ok = llm_client.next_backoff(delay, waited)
        if not ok:
            break
        sleeps.append(s)
        waited += s
    assert max(sleeps) <= 30.0
    assert waited <= 300.0
    assert len(sleeps) < 20


def test_call_llm_retry_total_wait_capped(monkeypatch):
    slept = []
    monkeypatch.setattr(llm_client.time, "sleep", lambda s: slept.append(s) if s >= 1 else None)  # watcher thread 0.5s uykusunu sayıma

    def boom(**kw):
        raise ConnectionError("down")
    monkeypatch.setattr(llm_client, "call_ollama_chat", boom)
    try:
        llm_client.call_llm("developer", "s", "u", model="ollama/qwen3.5:9b", max_retries=20)
    except RuntimeError:
        pass
    assert slept and max(slept) <= 30.0 and sum(slept) <= 300.0


# ── butceler ─────────────────────────────────────────────────────
def test_total_budget_scales_with_ctx_and_has_ceiling():
    b16 = ag.compute_total_char_budget(16384, 4096)
    b8 = ag.compute_total_char_budget(8192, 4096)
    assert b8 < b16 <= 30000
    assert 8000 <= b8 <= 10000
    assert ag.compute_total_char_budget(131072, 4096) <= 30000
    assert ag.compute_total_char_budget(16384, 4096, retry=True) < b16


def test_prompt_size_scales_with_ctx(monkeypatch):
    big = "x" * 20000
    ctx = {"prd": big, "architecture": big, "code_files": big, "repomap": big}
    sizes = {}
    for c in (8192, 16384):
        monkeypatch.setattr(ag, "_model_ctx_and_out", lambda m, c=c: (c, 4096))
        sizes[c] = len(ag.build_agent_prompt(_agent(), ctx, ["a.py"]))
    assert sizes[8192] < sizes[16384] <= 30000 + 3000


def test_retry_prompt_smaller_than_first(monkeypatch):
    monkeypatch.setattr(ag, "_model_ctx_and_out", lambda m: (16384, 4096))
    big = "x" * 20000
    first = ag.build_agent_prompt(_agent(), {"architecture": big, "code_files": big, "repomap": big}, [])
    retry = ag.build_agent_prompt(_agent(), {"architecture": big, "code_files": big, "repomap": big,
                                             "last_test_error": big}, [])
    assert len(retry) < len(first)


def test_truncate_honors_cap_and_keeps_contract():
    contract = "## Arayüz Sözleşmesi\n" + "c" * 5000 + "\n"
    text = "# Mimari\n" + "a" * 3000 + "\n" + contract + "## Son\n" + "z" * 3000
    out = ag._truncate_keep_contract(text, 1000)
    body = out.replace("\n...[truncated]", "")
    assert len(body) <= 1000
    assert "Arayüz Sözleşmesi" in out
    assert "a" * 100 in out  # contract %60'tan fazlasini yemez
    assert ag._truncate_keep_contract("kisa", 1000) == "kisa"


def test_current_files_capped_by_chars(monkeypatch):
    monkeypatch.setattr(ag, "_model_ctx_and_out", lambda m: (8192, 4096))
    files = [f"src/very/long/path/module_{i:03d}.py" for i in range(40)]
    out = ag.build_agent_prompt(_agent(), {}, files)
    sect = out.split("=== CURRENT FILES ===")[1].split("=== TASK ===")[0]
    assert len(sect) < 1700
    assert "more files" in sect


# ── QA kod bloklari / hint'ler ───────────────────────────────────
def test_qa_code_blocks_stripped_for_developer(monkeypatch):
    monkeypatch.setattr(ag, "_model_ctx_and_out", lambda m: (16384, 4096))
    qa = "## Bulgular\n- login bozuk\n```python\ndef evil():\n    return 1\n```\nson not"
    out = ag.build_agent_prompt(_agent(), {"QA_FEEDBACK": qa}, [])
    assert "login bozuk" in out and "son not" in out
    assert "def evil" not in out


def test_developer_hint_single_example_no_emoji():
    h = ag._task_hint(_agent())
    r = ag._developer_repair_hint()
    for t in (h, r):
        assert "<<<<<<< SEARCH" not in t and "functions/classes you change" in t
        assert not any(ch in t for ch in "🚨🔴⚠")
        assert "tests/" in t
    assert h.count("# FILE:") == 1
    assert "Go/Rust" not in h


# ── think butcesi: dusunce num_predict'i yerse cevap yerine dusunce donmemeli ──
def test_ollama_think_exhausted_retries_without_think(monkeypatch):
    import json as _json
    import ollama_client

    calls = []

    class _Resp:
        def __init__(self, lines):
            self._lines = lines

        def __enter__(self):
            return iter(self._lines)

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        body = _json.loads(req.data)
        calls.append(body["think"])
        if body["think"]:
            lines = [_json.dumps({"message": {"thinking": "uzun dusunce"}}).encode(),
                     _json.dumps({"message": {}, "done": True, "done_reason": "length"}).encode()]
        else:
            lines = [_json.dumps({"message": {"content": "# Tasarim"}}).encode(),
                     _json.dumps({"message": {}, "done": True}).encode()]
        return _Resp(lines)

    monkeypatch.setattr(ollama_client.urllib.request, "urlopen", fake_urlopen)
    out = ollama_client.call_ollama_chat([{"role": "user", "content": "x"}], "ollama/qwen3.5:9b", think_mode=True)
    assert out == "# Tasarim"
    assert calls == [True, False]


def test_ollama_think_truncated_retries_without_think(monkeypatch):
    import json as _json
    import ollama_client

    calls = []

    class _Resp:
        def __init__(self, lines):
            self._lines = lines

        def __enter__(self):
            return iter(self._lines)

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        body = _json.loads(req.data)
        calls.append(body["think"])
        reason = "length" if body["think"] else "stop"
        text = "## 1. Yarim" if body["think"] else "# Tam tasarim"
        return _Resp([_json.dumps({"message": {"content": text}}).encode(),
                      _json.dumps({"message": {}, "done": True, "done_reason": reason}).encode()])

    monkeypatch.setattr(ollama_client.urllib.request, "urlopen", fake_urlopen)
    assert ollama_client.call_ollama_chat([{"role": "user", "content": "x"}], "ollama/q", think_mode=True) == "# Tam tasarim"
    assert calls == [True, False]
    calls.clear()
    # think kapaliyken kesilme tekrar denemez
    assert ollama_client.call_ollama_chat([{"role": "user", "content": "x"}], "ollama/q", think_mode=False) == "# Tam tasarim"
    assert calls == [False]


# ── düşünme bütçesi tükenince ────────────────────────────────────
def test_think_only_reply_retries_with_thinking_off_ollama(monkeypatch):
    monkeypatch.setitem(settings._data, "think_mode", True)
    monkeypatch.setattr(llm_client.time, "sleep", lambda s: None)
    modes = []

    def fake(**kw):
        modes.append(kw["think_mode"])
        if kw["think_mode"]:
            kw["on_token"]("uzun uzun düşün", "thinking")
            return ""
        return "cevap"
    monkeypatch.setattr(llm_client, "call_ollama_chat", fake)
    assert llm_client.call_llm("software_architect", "s", "u", model="ollama/qwen3.5:9b", max_retries=5) == "cevap"
    assert modes == [True, False]


def test_think_only_reply_retries_with_thinking_off_openai(monkeypatch):
    from types import SimpleNamespace as NS
    monkeypatch.setitem(settings._data, "think_mode", True)
    monkeypatch.setitem(llm_client.LLM_PARAMS, "api_base", "http://127.0.0.1:8080/v1")
    slept, bodies = [], []
    monkeypatch.setattr(llm_client.time, "sleep", lambda s: slept.append(s) if s >= 1 else None)

    def chunk(content=None, reasoning=None):
        return NS(choices=[NS(delta=NS(content=content, reasoning_content=reasoning))])

    def fake_completion(**kw):
        bodies.append(kw.get("extra_body"))
        on = (kw.get("extra_body") or {}).get("chat_template_kwargs", {}).get("enable_thinking", True)
        return iter([chunk(reasoning="düşün"), chunk(reasoning="düşün")] if on else [chunk(content="cevap")])
    monkeypatch.setattr(llm_client, "completion", fake_completion)
    out = llm_client.call_llm("software_architect", "s", "u", model="openai/Qwen-27B", max_retries=5)
    assert out == "cevap" and len(bodies) == 2 and not slept
    assert bodies[1] == {"chat_template_kwargs": {"enable_thinking": False}}


def test_empty_reply_without_thinking_still_backs_off(monkeypatch):
    monkeypatch.setitem(settings._data, "think_mode", True)
    slept, calls = [], []
    monkeypatch.setattr(llm_client.time, "sleep", lambda s: slept.append(s) if s >= 1 else None)
    monkeypatch.setattr(llm_client, "call_ollama_chat", lambda **kw: calls.append(kw["think_mode"]) or "")
    try:
        llm_client.call_llm("software_architect", "s", "u", model="ollama/qwen3.5:9b", max_retries=3)
    except RuntimeError:
        pass
    assert calls == [True, True, True] and slept


# ── `saglayici:model` yönlendirmesi (farklı rol -> farklı sağlayıcı/bulut) ──
def test_unprefixed_model_keeps_active_provider():
    r = llm_client.resolve_model_route("ollama/qwen3.5:9b")
    assert r["model"] == "ollama/qwen3.5:9b" and r["api_base"] == llm_client.LLM_PARAMS.get("api_base", "")
    assert llm_client._routed_provider("qwen3.5:9b") is None   # Ollama etiketi sağlayıcı sanılmaz


def test_prefixed_model_goes_to_that_provider(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "k-test")
    r = llm_client.resolve_model_route("openrouter:qwen/qwen3-coder")
    assert r == {"model": "openrouter/qwen/qwen3-coder", "api_base": "https://openrouter.ai/api/v1",
                 "api_key": "k-test", "provider": "openrouter"}
    r = llm_client.resolve_model_route("llama_cpp:Qwen3.5-9B-MTP-Q4_K_M")
    assert r["model"] == "openai/Qwen3.5-9B-MTP-Q4_K_M" and r["api_base"] == "http://localhost:8080/v1"


def test_prefixed_cloud_model_without_key_fails_fast(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(llm_client.time, "sleep", lambda s: None)
    calls = []
    monkeypatch.setattr(llm_client, "completion", lambda **kw: calls.append(kw))
    import pytest
    with pytest.raises(RuntimeError):
        llm_client.call_llm("developer", "s", "u", model="openrouter:qwen/qwen3-coder", max_retries=5)
    assert calls == []


def test_call_llm_sends_prefixed_model_to_its_provider(monkeypatch):
    from types import SimpleNamespace as NS
    monkeypatch.setenv("OPENROUTER_API_KEY", "k-test")
    seen = {}

    def fake_completion(**kw):
        seen.update(kw)
        return iter([NS(choices=[NS(delta=NS(content="tamam", reasoning_content=None))])])
    monkeypatch.setattr(llm_client, "completion", fake_completion)
    assert llm_client.call_llm("developer", "s", "u", model="openrouter:qwen/qwen3-coder") == "tamam"
    assert (seen["model"], seen["api_base"], seen["api_key"]) == \
        ("openrouter/qwen/qwen3-coder", "https://openrouter.ai/api/v1", "k-test")


def test_prefixed_model_uses_its_providers_context_window():
    assert llm_client.get_model_context_window("llama_cpp:Huihui-Qwen3.8-27B-abliterated-UD-DW-Q4_K_M") == 16384
    assert llm_client.get_model_context_window("llama_cpp:bilinmeyen-model") == 32768


def test_empty_reply_cut_at_token_limit_retries_with_thinking_off(monkeypatch):
    """LiteLLM llama-server'ın reasoning_content akışını iletmeyebilir; boş cevap + finish_reason=length yeter."""
    from types import SimpleNamespace as NS
    monkeypatch.setitem(settings._data, "think_mode", True)
    monkeypatch.setitem(llm_client.LLM_PARAMS, "api_base", "http://127.0.0.1:8080/v1")
    monkeypatch.setattr(llm_client.time, "sleep", lambda s: None)
    bodies = []

    def fake_completion(**kw):
        bodies.append(kw.get("extra_body"))
        on = (kw.get("extra_body") or {}).get("chat_template_kwargs", {}).get("enable_thinking", True)
        if on:
            return iter([NS(choices=[NS(delta=NS(content=None), finish_reason=None)]),
                         NS(choices=[NS(delta=NS(content=None), finish_reason="length")])])
        return iter([NS(choices=[NS(delta=NS(content="plan"), finish_reason="stop")])])
    monkeypatch.setattr(llm_client, "completion", fake_completion)
    assert llm_client.call_llm("product_manager", "s", "u", model="openai/Qwen-27B", max_retries=5) == "plan"
    assert len(bodies) == 2 and bodies[1] == {"chat_template_kwargs": {"enable_thinking": False}}
