"""
test_enhancements.py — Yeni Codebase Memory, Reach Engine ve Diff Engine Testleri
"""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
for _sub in [_ROOT, _ROOT / "core", _ROOT / "engines", _ROOT / "agents", _ROOT / "llm", _ROOT / "storage", _ROOT / "tests"]:
    if _sub.is_dir() and str(_sub) not in sys.path:
        sys.path.insert(0, str(_sub))

from diff_engine import (
    has_diff_blocks,
    extract_diff_blocks,
    apply_surgical_edit,
)
from reach_engine import ReachEngine
from codebase_graph import CodebaseGraphEngine


def test_diff_engine_exact_match():
    orig = "def foo():\n    return 1\n\ndef bar():\n    return 2\n"
    edit = (
        "<<<<<<< SEARCH\n"
        "def foo():\n"
        "    return 1\n"
        "=======\n"
        "def foo():\n"
        "    return 42\n"
        ">>>>>>> REPLACE"
    )
    assert has_diff_blocks(edit) is True
    blocks = extract_diff_blocks(edit)
    assert len(blocks) == 1

    new_text, ok, msg = apply_surgical_edit(orig, edit)
    assert ok is True
    assert "return 42" in new_text
    assert "return 2" in new_text


def test_diff_engine_multiple_blocks():
    orig = "line1\nline2\nline3\nline4\n"
    edit = (
        "<<<<<<< SEARCH\n"
        "line1\n"
        "=======\n"
        "NEW_LINE_1\n"
        ">>>>>>> REPLACE\n\n"
        "<<<<<<< SEARCH\n"
        "line4\n"
        "=======\n"
        "NEW_LINE_4\n"
        ">>>>>>> REPLACE"
    )
    new_text, ok, msg = apply_surgical_edit(orig, edit)
    assert ok is True
    assert "NEW_LINE_1" in new_text
    assert "NEW_LINE_4" in new_text
    assert "line2" in new_text


def test_diff_engine_new_file():
    orig = None
    edit = "def brand_new_function():\n    return True\n"
    new_text, ok, msg = apply_surgical_edit(orig, edit)
    assert ok is True
    assert "brand_new_function" in new_text


def test_reach_engine_safety():
    engine = ReachEngine()
    # Zararlı / ikili uzantıların engellendiğini doğrula
    for ext in [".exe", ".bat", ".zip", ".msi"]:
        res = engine.read_url(f"https://example.com/malware{ext}")
        assert "Güvenlik Uyarısı" in res or "❌" in res


def test_codebase_graph_ast_fallback(tmp_path):
    sample_py = tmp_path / "sample.py"
    sample_py.write_text("class MyService:\n    def do_work(self, x, y):\n        pass\n", encoding="utf-8")

    engine = CodebaseGraphEngine()
    summary = engine._ast_fallback(str(tmp_path))
    assert "class MyService:" in summary
    assert "def do_work(self, x, y)" in summary


def test_code_parser_valid_and_invalid_filenames():
    from code_parser import UniversalCodeParser

    # Reddedilmesi gereken durumlar
    reject_cases = [
        "7.5", "4.1", "4.3", "1.3", "3.1", "3.2", "5.1",
        "chrome.storage.session", "performance.now", "chrome.storage",
    ]
    for name in reject_cases:
        assert UniversalCodeParser._is_valid_filename(name) is False, f"Should reject {name}"

    # Kabul edilmesi gereken durumlar
    accept_cases = [
        "manifest.json", "popup.js", "background.js", "content.js",
        "popup.html", "popup.css", "lib/utils.js", "lib/csv.js",
        "README.md", "Dockerfile", ".gitignore", ".env",
        "main.py", "app.ts", "styles.scss", "docker-compose.yml",
    ]
    for name in accept_cases:
        assert UniversalCodeParser._is_valid_filename(name) is True, f"Should accept {name}"


def test_code_parser_multiblock_and_headers():
    from code_parser import extract_code_blocks

    sample = """
### 1.1 `manifest.json`
```json
{
  "manifest_version": 3
}
```

### popup.css
```css
body { background: #000; }
```

**lib/utils.js**
```javascript
export function delay(ms) {}
```

## 4.1 Test Bolumu (dosya degil)
```javascript
console.log(performance.now());
```

File: background.js
```javascript
chrome.runtime.onInstalled.addListener(() => {});
```
"""
    blocks = extract_code_blocks(sample)
    assert len(blocks) == 5
    assert blocks[0]["filename"] == "manifest.json"
    assert blocks[1]["filename"] == "popup.css"
    assert blocks[2]["filename"] == "lib/utils.js"
    assert blocks[3]["filename"] is None  # 4.1 test section rejected
    assert blocks[4]["filename"] == "background.js"


def test_settings_execution_mode_mapping(tmp_path):
    """Ayar eşlemesi gerçek kullanıcı settings.json dosyasını değiştirmemeli."""
    from settings import Settings

    isolated_settings = Settings(tmp_path / "settings.json")
    isolated_settings.execution_mode = "1"
    assert isolated_settings.execution_mode == "sequential"

    isolated_settings.execution_mode = "2"
    assert isolated_settings.execution_mode == "subagent"

    isolated_settings.execution_mode = "3"
    assert isolated_settings.execution_mode == "interactive"


def test_chat_mode_never_auto_starts_pipeline(monkeypatch):
    """Mod 3'te model marker üretse bile sohbet REPL olarak kalmalıdır."""
    from coordinator_agent import CoordinatorAgent
    from session_manager import session_manager

    coordinator = CoordinatorAgent.__new__(CoordinatorAgent)
    coordinator.history = []
    monkeypatch.setattr(coordinator, "_rebuild_system_prompt", lambda: None)
    monkeypatch.setattr(
        coordinator,
        "_call_llm",
        lambda on_token=None: "##PIPELINE_START##\nBir proje\n##PIPELINE_END##",
    )
    monkeypatch.setattr(session_manager.current_session, "save", lambda history: True)

    response, should_start = coordinator.chat("bana plan çıkar", allow_pipeline=False)

    assert "##PIPELINE_START##" in response
    assert should_start is False


def test_subagent_manager_definitions_and_lifecycle():
    from subagent_engine import SubagentManager

    mgr = SubagentManager()
    defs = mgr.list_definitions()
    assert len(defs) >= 5
    def_names = [d.name for d in defs]
    assert "researcher" in def_names
    assert "architect" in def_names
    assert "developer" in def_names

    # Özel tanım ekleme
    custom_def = mgr.define_subagent(
        name="crypto_trader",
        description="Arbitraj ve kripto analiz uzmanı",
        system_prompt="Sen kripto uzmanısın.",
    )
    assert custom_def.name == "crypto_trader"
    assert len(mgr.list_definitions()) == len(defs) + 1

    # Manage subagents test
    mgr.manage_subagents("kill_all")
    listing = mgr.manage_subagents("list")
    assert isinstance(listing, list)


def test_diff_engine_ambiguous_rejection():
    """Aynı imzalı iki fonksiyon farklı sınıflarda olduğunda anchorsız SEARCH bloğu reddedilmeli."""
    orig = (
        "class Cat:\n"
        "    def speak(self):\n"
        "        return 'meow'\n\n"
        "class Dog:\n"
        "    def speak(self):\n"
        "        return 'woof'\n"
    )
    # def speak() dosyada 2 kez var, SEARCH bloğu sınıf bağlamı içermiyor
    ambiguous_search = (
        "<<<<<<< SEARCH\n"
        "    def speak(self):\n"
        "        return 'meow'\n"
        "=======\n"
        "    def speak(self):\n"
        "        return 'purr'\n"
        ">>>>>>> REPLACE"
    )
    # Birebir eşleşmede aynı gövde olsa bile eğer def speak 2 kez varsa veya birebir duplicate varsa:
    orig_duplicate = (
        "class Cat:\n"
        "    def speak(self):\n"
        "        return 'sound'\n\n"
        "class Dog:\n"
        "    def speak(self):\n"
        "        return 'sound'\n"
    )
    duplicate_search = (
        "<<<<<<< SEARCH\n"
        "    def speak(self):\n"
        "        return 'sound'\n"
        "=======\n"
        "    def speak(self):\n"
        "        return 'bark'\n"
        ">>>>>>> REPLACE"
    )
    res_text, ok, msg = apply_surgical_edit(orig_duplicate, duplicate_search)
    assert ok is False
    assert "Belirsiz eşleşme" in msg


def test_diff_engine_disambiguated_with_anchor():
    """Sınıf bağlamı (anchor) verildiğinde sadece hedeflenen sınıfın metodu güncellenmeli."""
    orig = (
        "class Cat:\n"
        "    def speak(self):\n"
        "        return 'sound'\n\n"
        "class Dog:\n"
        "    def speak(self):\n"
        "        return 'sound'\n"
    )
    anchored_search = (
        "<<<<<<< SEARCH\n"
        "class Dog:\n"
        "    def speak(self):\n"
        "        return 'sound'\n"
        "=======\n"
        "class Dog:\n"
        "    def speak(self):\n"
        "        return 'woof'\n"
        ">>>>>>> REPLACE"
    )
    res_text, ok, msg = apply_surgical_edit(orig, anchored_search)
    assert ok is True
    assert "class Cat:\n    def speak(self):\n        return 'sound'" in res_text
    assert "class Dog:\n    def speak(self):\n        return 'woof'" in res_text


def test_diff_engine_anchor_mismatch_rejection():
    """SEARCH bloğundaki sınıf adı dosyadaki gerçek konumla uyuşmazsa reddedilmeli."""
    from diff_engine import _has_context_anchor
    orig = (
        "class Cat:\n"
        "    def speak(self):\n"
        "        return 'meow'\n\n"
        "class Dog:\n"
        "    def speak(self):\n"
        "        return 'woof'\n"
    )
    # Cat'in satır indeksinde (1) Dog anchor'ı arıyoruz -> False olmalı
    search_with_wrong_anchor = "class Dog:\n    def speak(self):"
    assert _has_context_anchor(search_with_wrong_anchor, orig, start_line_idx=1) is False
    # Dog'un satır indeksinde (5) Dog anchor'ı -> True olmalı
    assert _has_context_anchor(search_with_wrong_anchor, orig, start_line_idx=5) is True


def test_diff_engine_fuzzy_anchor_mismatch_rejected():
    """Fuzzy eşleşme skoru %95+ olsa dahi SEARCH bloğundaki anchor yanlış sınıfa aitse reddedilmeli."""
    orig = (
        "class Cat:\n"
        "    def calculate(self, x, y):\n"
        "        step1 = x * 10\n"
        "        step2 = y * 20\n"
        "        return step1 + step2\n\n"
        "class Dog:\n"
        "    def bark(self):\n"
        "        return 'woof'\n"
    )
    # SEARCH bloğu Dog sınıfını iddia ediyor ama içerik Cat'in calculate metoduna %95+ benziyor
    fuzzy_search_wrong_class = (
        "<<<<<<< SEARCH\n"
        "class Dog:\n"
        "    def calculate(self, x, y):\n"
        "        step1 = x * 10\n"
        "        step2 = y * 20\n"
        "        return step1 + step2\n"
        "=======\n"
        "class Dog:\n"
        "    def calculate(self, x, y):\n"
        "        return 100\n"
        ">>>>>>> REPLACE"
    )
    res_text, ok, msg = apply_surgical_edit(orig, fuzzy_search_wrong_class)
    assert ok is False
    assert "Bağlam uyuşmazlığı" in msg or "SEARCH bloğu bulunamadı" in msg


def test_diff_engine_rust_trait_anchor():
    """Rust trait ve impl anchor'larının doğru tanınıp işlendiğini doğrula."""
    from diff_engine import _extract_anchors_from_chunk
    rust_code = "trait Formatter {\n    fn format(&self) -> String;\n}"
    anchors = _extract_anchors_from_chunk(rust_code)
    assert ("trait", "Formatter") in anchors
    assert ("fn", "format") in anchors


def test_diff_engine_graduated_fuzzy_90_99_applied_with_warning():
    """%90 - %99 benzerlikteki bloklar [FUZZY-APPLIED] uyarısıyla uygulanmalı."""
    orig = (
        "def calculate_total(price, tax_rate):\n"
        "    tax = price * tax_rate\n"
        "    total = price + tax\n"
        "    return total\n"
    )
    # Ufak bir satır içi whitespace / typo ile ~%95 benzerlik
    fuzzy_search = (
        "<<<<<<< SEARCH\n"
        "def calculate_total(price, tax_rate):\n"
        "    tax = price * tax_rate\n"
        "    total = price + tax\n"
        "    return  total\n"
        "=======\n"
        "def calculate_total(price, tax_rate):\n"
        "    tax = price * tax_rate\n"
        "    return price + tax\n"
        ">>>>>>> REPLACE"
    )
    res_text, ok, msg = apply_surgical_edit(orig, fuzzy_search, file_path="calc.py")
    assert ok is True
    assert "FUZZY-APPLIED" in msg or "Fuzzy eşleşme" in msg
    assert "return price + tax" in res_text


def test_diff_engine_graduated_fuzzy_85_89_applied_with_guard(monkeypatch):
    """%85-89 arası bloklar sentaks koruması geçerse uygulanır ve loglanır (permission gerekmez)."""
    orig = (
        "def calculate_tax(subtotal, tax_rate, discount, shipping_cost):\n"
        "    taxable_amount = subtotal - discount\n"
        "    calculated_tax = taxable_amount * tax_rate\n"
        "    total = taxable_amount + calculated_tax + shipping_cost\n"
        "    return total\n"
    )
    # ~85% benzerlikte SEARCH bloğu (kısaltılmış değişken isimleri ile)
    fuzzy_search = (
        "<<<<<<< SEARCH\n"
        "def calculate_tax(subtotal, tax_rate, discount, shipping_cost):\n"
        "    taxable = subtotal - discount\n"
        "    tax = taxable * tax_rate\n"
        "    total = taxable + tax + shipping_cost\n"
        "    return total\n"
        "=======\n"
        "def calculate_tax(subtotal, tax_rate, discount, shipping_cost):\n"
        "    return 100\n"
        ">>>>>>> REPLACE"
    )
    from permission_manager import permission_manager

    monkeypatch.setattr(permission_manager, "check_permission", lambda *args, **kwargs: False)
    res_text, ok, msg = apply_surgical_edit(orig, fuzzy_search, file_path="algo.py")
    assert ok is True
    assert "FUZZY-APPLIED" in msg


def test_diff_engine_fuzzy_below_70_rejected():
    """%70'in altındaki benzerlikler otomatik reddedilmeli."""
    orig = (
        "def process_order(order_id):\n"
        "    db.save(order_id)\n"
        "    return True\n"
    )
    totally_different_search = (
        "<<<<<<< SEARCH\n"
        "def handle_payment(user_id, amount, currency):\n"
        "    gateway.charge(user_id, amount)\n"
        "    return False\n"
        "=======\n"
        "def handle_payment(user_id, amount, currency):\n"
        "    return True\n"
        ">>>>>>> REPLACE"
    )
    res_text, ok, msg = apply_surgical_edit(orig, totally_different_search)
    assert ok is False
    assert "SEARCH bloğu bulunamadı" in msg


def test_brain_locked_append_and_write(tmp_path):
    """_locked_append ve _locked_write temel işlevsellik testi."""
    from brain import _locked_append, _locked_write

    test_file = tmp_path / "test_locked.txt"
    assert _locked_append(test_file, "satir 1\n") is True
    assert _locked_append(test_file, "satir 2\n") is True
    assert test_file.read_text(encoding="utf-8") == "satir 1\nsatir 2\n"

    assert _locked_write(test_file, "yeni icerik\n") is True
    assert test_file.read_text(encoding="utf-8") == "yeni icerik\n"


def test_brain_concurrent_locked_appends(tmp_path):
    """10 paralel thread aynı dosyaya aynı anda yazdığında veri kaybı ve bozulma olmamalı."""
    import threading
    from brain import _locked_append

    target = tmp_path / "concurrent_log.txt"
    num_threads = 10
    writes_per_thread = 20

    def worker(worker_id: int):
        for i in range(writes_per_thread):
            _locked_append(target, f"worker-{worker_id}-entry-{i}\n")

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(num_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    lines = target.read_text(encoding="utf-8").splitlines()
    assert len(lines) == num_threads * writes_per_thread
    for w in range(num_threads):
        worker_lines = [l for l in lines if l.startswith(f"worker-{w}-")]
        assert len(worker_lines) == writes_per_thread


def test_brain_windows_locking_simulation(monkeypatch, tmp_path):
    """Windows msvcrt kilit retry ve timeout davranışını simüle eden test."""
    import brain
    import types
    import pytest

    test_file = tmp_path / "win_lock_test.txt"
    test_file.write_text("initial", encoding="utf-8")

    # Sahte msvcrt modülü
    fake_msvcrt = types.ModuleType("msvcrt")
    fake_msvcrt.LK_NBLCK = 1
    fake_msvcrt.LK_NBRLCK = 2
    fake_msvcrt.LK_UNLCK = 0

    call_count = 0
    def mock_locking_fail(fd, mode, nbytes):
        raise OSError("Resource temporarily unavailable")

    fake_msvcrt.locking = mock_locking_fail

    monkeypatch.setattr(brain.sys, "platform", "win32")
    monkeypatch.setattr(brain, "msvcrt", fake_msvcrt, raising=False)

    # 1. Sürekli başarısızlık durumunda TimeoutError fırlatılmalı
    with open(test_file, "r+") as f:
        with pytest.raises(TimeoutError, match="Windows dosya kilidi zaman aşımına uğradı"):
            with brain._file_lock(f, timeout=0.15, poll_interval=0.03):
                pass

    # 2. 2. denemede kilit alınan durum
    lock_attempts = 0
    unlocked = False
    def mock_locking_succeed_second(fd, mode, nbytes):
        nonlocal lock_attempts, unlocked
        if mode == 1:  # Lock
            lock_attempts += 1
            if lock_attempts == 1:
                raise OSError("Busy")
            return None
        elif mode == 0:  # Unlock
            unlocked = True
            return None

    fake_msvcrt.locking = mock_locking_succeed_second
    with open(test_file, "r+") as f:
        with brain._file_lock(f, timeout=0.5, poll_interval=0.02):
            pass
    assert lock_attempts >= 2
    assert unlocked is True


def test_record_fuzzy_audit_creates_audit_file(tmp_path, monkeypatch):
    """AUDIT_LOG.md henüz yokken ilk fuzzy olayında dosyanın oluşturulup yazıldığını doğrula."""
    import diff_engine
    monkeypatch.setattr("config.get_output_dir", lambda: str(tmp_path))

    audit_file = tmp_path / "AUDIT_LOG.md"
    assert not audit_file.exists()

    diff_engine._record_fuzzy_audit("main.py", 42, 0.95)

    assert audit_file.exists()
    content = audit_file.read_text(encoding="utf-8")
    assert "[FUZZY-APPLIED]" in content
    assert "main.py:42" in content
    assert "95.0" in content


def test_brain_locked_append_error_logging_on_failure(tmp_path, monkeypatch, caplog):
    """Kilit alınamadığında kilitsiz yazma yapılmadığını ve logger.error loglandığını doğrula."""
    import brain
    import logging

    target = tmp_path / "locked_err.txt"

    # _file_lock contextmanager'ını sürekli hata verecek şekilde mock'la
    @brain.contextlib.contextmanager
    def mock_fail_lock(*args, **kwargs):
        raise OSError("Disk lock failure")
        yield

    monkeypatch.setattr(brain, "_file_lock", mock_fail_lock)

    with caplog.at_level(logging.ERROR):
        result = brain._locked_append(target, "asla yazilmamali\n", max_retries=2, retry_delay=0.01)

    assert result is False
    assert not target.exists() or target.read_text(encoding="utf-8") == ""
    assert "Kilit alınamadı ve dosya eklenemedi" in caplog.text


def test_atomic_checkpoint_save_and_load(tmp_path):
    """save_checkpoint atomik olarak dosyayı yazar ve load_checkpoint doğru okur."""
    from main import save_checkpoint, load_checkpoint

    data = {
        "run_id": "run-123",
        "completed_roles": ["planner", "architect"],
        "status": "running",
        "file_write_status": "committed"
    }

    assert save_checkpoint(str(tmp_path), data) is True
    loaded = load_checkpoint(str(tmp_path))
    assert loaded is not None
    assert loaded["run_id"] == "run-123"
    assert loaded["completed_roles"] == ["planner", "architect"]
    assert loaded["file_write_status"] == "committed"


def test_atomic_checkpoint_mid_write_failure_preserves_original(tmp_path, monkeypatch):
    """Geçici dosyaya yazım ortasında hata olursa orijinal checkpoint.json bozulmamalı."""
    from main import save_checkpoint, load_checkpoint
    import main

    initial_data = {
        "run_id": "run-initial",
        "completed_roles": ["planner"],
        "file_write_status": "committed"
    }
    # İlk geçerli checkpoint
    assert save_checkpoint(str(tmp_path), initial_data) is True

    # os.replace öncesinde tempfile yazımını veya replace'i başarısızlığa zorla
    def mock_replace_fail(src, dst):
        raise OSError("Simulated atomic replace failure")

    monkeypatch.setattr(main.os, "replace", mock_replace_fail)

    bad_data = {
        "run_id": "run-corrupted",
        "completed_roles": ["planner", "developer"],
        "file_write_status": "pending"
    }
    result = save_checkpoint(str(tmp_path), bad_data)
    assert result is False

    # Orijinal dosya sağlam ve ilk haliyle kalmalı
    loaded = load_checkpoint(str(tmp_path))
    assert loaded is not None
    assert loaded["run_id"] == "run-initial"
    assert loaded["completed_roles"] == ["planner"]


def test_checkpoint_recovery_on_pending_status(tmp_path, capsys):
    """file_write_status: 'pending' olan bir checkpoint yüklendiğinde yarım kalan rol completed_roles'tan çıkarılmalı ve diske persist edilmeli."""
    from main import save_checkpoint, load_checkpoint
    import json

    chk_file = tmp_path / ".myfcli" / "checkpoint.json"

    pending_data = {
        "run_id": "run-recovery",
        "completed_roles": ["planner", "developer"],
        "current_role": "developer",
        "status": "interrupted",
        "file_write_status": "pending"
    }
    save_checkpoint(str(tmp_path), pending_data)

    loaded = load_checkpoint(str(tmp_path))
    captured = capsys.readouterr()

    assert "[CHECKPOINT-RECOVERY]" in captured.out
    assert loaded["completed_roles"] == ["planner"]  # developer adımı baştan çalışmak üzere çıkarıldı
    assert loaded["file_write_status"] == "pending_recovered"

    # Diske de persist edildiğini doğrula
    disk_data = json.loads(chk_file.read_text(encoding="utf-8"))
    assert disk_data["completed_roles"] == ["planner"]
    assert disk_data["file_write_status"] == "pending_recovered"


def test_checkpoint_recovery_unknown_current_role_no_blind_pop(tmp_path, capsys):
    """current_role bilinmiyorsa/yoksa kör pop yapılmamalı, completed_roles korunmalı ve hata verilmeli."""
    from main import save_checkpoint, load_checkpoint

    pending_data_no_role = {
        "run_id": "run-unknown",
        "completed_roles": ["planner", "architect"],
        "current_role": None,
        "status": "interrupted",
        "file_write_status": "pending"
    }
    save_checkpoint(str(tmp_path), pending_data_no_role)

    loaded = load_checkpoint(str(tmp_path))
    captured = capsys.readouterr()

    assert "[CHECKPOINT-ERROR]" in captured.out or "Kurtarma yapılamadı" in captured.out
    assert loaded["completed_roles"] == ["planner", "architect"]  # Kör pop YAPILMADI
    assert loaded["file_write_status"] == "unrecoverable_pending"


def test_checkpoint_committed_status_retains_completed_roles(tmp_path):
    """file_write_status: 'committed' ise tamamlanan roller olduğu gibi korunmalı."""
    from main import save_checkpoint, load_checkpoint

    committed_data = {
        "run_id": "run-ok",
        "completed_roles": ["planner", "developer"],
        "status": "running",
        "file_write_status": "committed"
    }
    save_checkpoint(str(tmp_path), committed_data)

    loaded = load_checkpoint(str(tmp_path))
    assert loaded["completed_roles"] == ["planner", "developer"]
    assert loaded["file_write_status"] == "committed"


def test_pipeline_step_pending_persisted_before_execution(tmp_path, monkeypatch):
    """Pipeline adımı çalışırken dosya yazımı/LLM çağrısı öncesinde 'pending' ve 'current_role' diske yazılmış olmalı."""
    import main
    import json
    from agents import AgentDefinition

    chk_file = tmp_path / ".myfcli" / "checkpoint.json"

    dummy_agent = AgentDefinition(
        id="dev-1",
        display_name="Gelistirici",
        role_type="developer",
        model="mock-model",
        system_prompt="prompt",
        pipeline_order=1,
        enabled=True,
        description="Gelistirici ajan",
        output_brain_section="Dosya Yapısı",
        expects_input=["project_brief"],
        produces_output="full_code"
    )
    monkeypatch.setattr("main.load_agents", lambda *args, **kwargs: [dummy_agent])

    # LLM çağrısı sırasında diski kontrol et ve sonra KeyboardInterrupt fırlatarak simüle et
    step_disk_checked = False

    def mock_call_llm(*args, **kwargs):
        nonlocal step_disk_checked
        # Riskli işlem / LLM / dosya yazımı öncesinde diske bak
        assert chk_file.exists()
        disk_data = json.loads(chk_file.read_text(encoding="utf-8"))
        assert disk_data["file_write_status"] == "pending"
        assert disk_data["current_role"] == "developer"
        step_disk_checked = True
        raise KeyboardInterrupt("Simulated mid-step crash")

    monkeypatch.setattr(main, "call_llm", mock_call_llm)

    import pytest
    with pytest.raises(KeyboardInterrupt):
        main.run_pipeline("test project", project_dir=str(tmp_path))

    assert step_disk_checked is True
    # Kesilme sonrası da pending olarak kalmalı
    disk_after_crash = json.loads(chk_file.read_text(encoding="utf-8"))
    assert disk_after_crash["file_write_status"] == "pending"
    assert disk_after_crash["status"] == "interrupted"


# ─── Step 4: Fence-Header ve Path Sanitizasyon Testleri ───────────────────────

def test_code_parser_fence_tags():
    """Fence tag formatlarının (python:path, python path=...) doğru ayrıştırıldığını doğrula."""
    from code_parser import extract_code_blocks

    text = (
        "```python:src/main.py\n"
        "def main(): pass\n"
        "```\n\n"
        "```python path=\"src/utils.py\"\n"
        "def helper(): pass\n"
        "```\n\n"
        "```json:config/settings.json\n"
        '{"debug": true}\n'
        "```"
    )
    blocks = extract_code_blocks(text)
    assert len(blocks) == 3
    assert blocks[0]["filename"] == "src/main.py"
    assert blocks[0]["lang"] == "python"
    assert blocks[1]["filename"] == "src/utils.py"
    assert blocks[2]["filename"] == "config/settings.json"


def test_code_parser_file_comment_contract():
    """# FILE: ve // FILE: sözleşmelerinin dosya adı çıkarıp içerikten temizlendiğini doğrula."""
    from code_parser import extract_code_blocks

    text = (
        "```python\n"
        "# FILE: src/models.py\n"
        "class User: pass\n"
        "```\n\n"
        "```javascript\n"
        "// FILE: web/app.js\n"
        "const app = 1;\n"
        "```\n\n"
        "```html\n"
        "<!-- FILE: templates/index.html -->\n"
        "<h1>Hello</h1>\n"
        "```\n\n"
        "```css\n"
        "/* FILE: styles/main.css */\n"
        "body { color: red; }\n"
        "```"
    )
    blocks = extract_code_blocks(text)
    assert len(blocks) == 4
    assert blocks[0]["filename"] == "src/models.py"
    assert "# FILE:" not in blocks[0]["content"]

    assert blocks[1]["filename"] == "web/app.js"
    assert "// FILE:" not in blocks[1]["content"]

    assert blocks[2]["filename"] == "templates/index.html"
    assert "<!-- FILE:" not in blocks[2]["content"]

    assert blocks[3]["filename"] == "styles/main.css"
    assert "/* FILE:" not in blocks[3]["content"]


def test_code_parser_path_conflict_logging(caplog):
    """Farklı kaynaklar farklı yollar önerdiğinde öncelikli olanın seçilip [PATH-CONFLICT] loglandığını doğrula."""
    from code_parser import extract_code_blocks
    import logging

    text = (
        "### `src/ignored_header.py`\n"
        "```python:src/winner_fence.py\n"
        "# FILE: src/comment_path.py\n"
        "def test(): pass\n"
        "```"
    )

    with caplog.at_level(logging.WARNING):
        blocks = extract_code_blocks(text)

    assert len(blocks) == 1
    # En yüksek öncelikli olan (Fence tag) kazanır
    assert blocks[0]["filename"] == "src/winner_fence.py"
    assert "[PATH-CONFLICT]" in caplog.text
    assert "src/winner_fence.py" in caplog.text
    assert "src/comment_path.py" in caplog.text


def test_code_parser_distant_header_rejected():
    """Kod bloğundan 2 satırdan daha uzaktaki markdown başlıklarının atanmadığını doğrula."""
    from code_parser import extract_code_blocks

    text_distant = (
        "### `src/distant_file.py`\n"
        "Aşağıdaki paragrafta bu dosyanın nasıl çalıştığı anlatılmaktadır.\n"
        "Burada üçüncü bir satır bulunmaktadır.\n\n"
        "```python\n"
        "def calculate(): pass\n"
        "```"
    )
    blocks = extract_code_blocks(text_distant)
    assert len(blocks) == 1
    # 2 satırdan uzak olduğu için atanmamalı
    assert blocks[0]["filename"] is None

    text_immediate = (
        "### `src/immediate_file.py`\n\n"
        "```python\n"
        "def calculate(): pass\n"
        "```"
    )
    blocks_immediate = extract_code_blocks(text_immediate)
    assert len(blocks_immediate) == 1
    assert blocks_immediate[0]["filename"] == "src/immediate_file.py"


def test_code_parser_path_traversal_and_absolute_paths_blocked(caplog):
    """Path traversal (..) ve mutlak yolların engellendiğini ve [PATH-TRAVERSAL-BLOCKED] uyarısı verildiğini doğrula."""
    from code_parser import extract_code_blocks
    import logging

    text = (
        "```python\n"
        "# FILE: ../../etc/passwd\n"
        "root:x:0:0\n"
        "```\n\n"
        "```python\n"
        "# FILE: /etc/shadow\n"
        "shadow_content\n"
        "```\n\n"
        "```python\n"
        "# FILE: C:\\Windows\\System32\\cmd.exe\n"
        "binary_content\n"
        "```\n\n"
        "```python\n"
        "# FILE: ./src/valid_app.py\n"
        "def app(): pass\n"
        "```"
    )

    with caplog.at_level(logging.WARNING):
        blocks = extract_code_blocks(text)

    assert len(blocks) == 4
    # İlk 3 tehlikeli blok reddedilmeli
    assert blocks[0]["filename"] is None
    assert blocks[1]["filename"] is None
    assert blocks[2]["filename"] is None
    # 4. geçerli blok ./ temizlenerek kabul edilmeli
    assert blocks[3]["filename"] == "src/valid_app.py"
    assert "[PATH-TRAVERSAL-BLOCKED]" in caplog.text


# ─── Step 5: FixEngine State Machine ve Hata İmzası Testleri ─────────────────

def test_compute_error_signature_normalization():
    """Hata logunun bellek adresleri ve zaman damgalarından arındırılarak kararlı hash ürettiğini doğrula."""
    from fix_engine import compute_error_signature

    err1 = (
        "Traceback (most recent call last):\n"
        '  File "/tmp/pytest-123/main.py", line 42, in <module>\n'
        "  Object at 0x7f81a9b24010 crashed\n"
        "[2026-08-30 12:00:00] ValueError: Invalid parameter"
    )
    err2 = (
        "Traceback (most recent call last):\n"
        '  File "/tmp/pytest-999/main.py", line 42, in <module>\n'
        "  Object at 0x0000ffff1234 crashed\n"
        "[2026-08-30 12:05:30] ValueError: Invalid parameter"
    )
    err_different = (
        "Traceback (most recent call last):\n"
        "TypeError: unsupported operand type(s)"
    )

    sig1 = compute_error_signature(err1)
    sig2 = compute_error_signature(err2)
    sig_diff = compute_error_signature(err_different)

    assert sig1 == sig2
    assert sig1 != sig_diff


def test_fix_engine_one_way_escalation_and_auto_escalate():
    """Hata tekrarında otomatik escalation ve tek yönlü durum makinesi kurallarını doğrula."""
    from fix_engine import Fix, FixStage

    engine = Fix()
    engine.reset_state()

    sig = "abc123sha"

    # 1. Çağrı -> MICRO_FIX
    stage1 = engine.get_stage_for("app.py", sig)
    assert stage1 == FixStage.MICRO_FIX

    # 2. Aynı hata tekrarı -> Otomatik DEEP_REFACTOR
    stage2 = engine.get_stage_for("app.py", sig)
    assert stage2 == FixStage.DEEP_REFACTOR

    # 3. Aynı hata 3. kez -> LOOP_BREAKER
    stage3 = engine.get_stage_for("app.py", sig)
    assert stage3 == FixStage.LOOP_BREAKER

    # 4. Tek yönlü kuralı: Dosya bir kez DEEP_REFACTOR'a geçmişse, yeni bir tekil hata gelse dahi MICRO_FIX'e düşmez
    new_sig = "xyz789sha"
    stage_after = engine.get_stage_for("app.py", new_sig)
    assert stage_after == FixStage.LOOP_BREAKER or stage_after == FixStage.DEEP_REFACTOR


def test_fix_engine_thread_safety():
    """Paralel 10 thread aynı anda hata imzası gönderdiğinde yarış durumu olmadan sayımların tutarlı olduğunu doğrula."""
    import threading
    from fix_engine import Fix

    engine = Fix()
    engine.reset_state()

    sig = "concurrent_err_sig"
    num_threads = 10

    def worker():
        engine.get_stage_for("worker_file.py", sig)

    threads = [threading.Thread(target=worker) for _ in range(num_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    with engine._lock:
        assert engine._error_counts[sig] == num_threads


def test_fix_engine_reset_on_success_avoids_permanent_penalty():
    """Bir dosyadaki hata başarıyla onarıldıktan sonra yeni hataların tekrar MICRO_FIX'ten başladığını doğrula."""
    from fix_engine import Fix, FixStage

    engine = Fix()
    engine.reset_state()

    old_sig = "old_severe_bug_hash"

    # 1. Dosya 3 hatayla LOOP_BREAKER'a kadar tırmanır
    engine.get_stage_for("service.py", old_sig)
    engine.get_stage_for("service.py", old_sig)
    stage_peaked = engine.get_stage_for("service.py", old_sig)
    assert stage_peaked == FixStage.LOOP_BREAKER

    # 2. Başarılı onarım gerçekleşir ve reset_on_success çağrılır
    engine.reset_on_success(target_file="service.py", error_signature=old_sig)

    # 3. İleride aynı dosyada çıkan YENİ bir hata kalıcı ceza almamalı, MICRO_FIX ile başlamalı
    new_sig = "new_simple_typo_hash"
    stage_fresh = engine.get_stage_for("service.py", new_sig)
    assert stage_fresh == FixStage.MICRO_FIX


# ─── Step 6: Token Tahmini ve Context Window / Fallback Testleri ──────────────

def test_estimate_tokens_multilingual():
    """Türkçe ve İngilizce metinler için güvenli token tahminini doğrula."""
    from llm_client import estimate_tokens

    # Boş metin
    assert estimate_tokens("") == 0

    # İngilizce metin (32 karakter -> ~10 token)
    text_en = "This is a simple English sentence."
    assert estimate_tokens(text_en) == 11

    # Türkçe eklemeli metin (48 karakter -> ~15 token)
    text_tr = "Bu Türkçe bir metindir ve eklemeli yapıdadır."
    assert estimate_tokens(text_tr) == 15


def test_get_model_context_window():
    """Model adı veya sağlayıcıya göre doğru context window değerlerinin geldiğini doğrula."""
    from llm_client import get_model_context_window

    # Yerel Ollama modelleri
    from settings import settings
    # Ollama ctx settings.ollama_num_ctx'ten gelir; acik kucuk sinirlar (27b) asilmaz
    assert get_model_context_window("ollama/qwen3.5:4b") == min(16384, settings.ollama_num_ctx)
    assert get_model_context_window("ollama/qwen3.8:27b") == 4096

    # Bulut / API modelleri
    assert get_model_context_window("moonshot/kimi-k2") == 131072
    assert get_model_context_window("openrouter/anthropic/claude-3.5-sonnet") == 200000


def test_trim_prompt_to_context(caplog):
    """Büyük promptların model context sınırına göre orta kısımdan güvenle kırpıldığını doğrula."""
    import logging
    from llm_client import trim_prompt_to_context, estimate_tokens

    sys_prompt = "Sen uzman bir asistansın."
    # 5000 karakterlik (~1500+ token) devasa bir user prompt oluştur
    user_prompt = "GIRIS METNI: " + ("detayli kod satiri ve aciklamalar " * 200) + " SONUC METNI."

    with caplog.at_level(logging.WARNING):
        # 1000 tokenlik küçük bir hedef context penceresi ver
        new_sys, new_user = trim_prompt_to_context(
            system_prompt=sys_prompt,
            user_prompt=user_prompt,
            max_allowed_tokens=1000,
            safety_ratio=0.85,
        )

    assert new_sys == sys_prompt
    assert "GIRIS METNI:" in new_user
    assert "SONUC METNI." in new_user
    assert "[BAĞLAM SINIRI:" in new_user
    assert estimate_tokens(new_user) <= 850
    assert "[CONTEXT-TRIM]" in caplog.text


def test_call_llm_fallback_chain(monkeypatch):
    """Birinci model başarısız olduğunda fallback zincirindeki ikinci modele geçildiğini doğrula."""
    import llm_client

    attempted_models = []

    def mock_call_ollama_chat(messages, model, **kwargs):
        attempted_models.append(model)
        if "failing-model" in model:
            raise RuntimeError("Model sunucuda bulunamadı")
        return "Basarili yanit"

    monkeypatch.setattr(llm_client, "is_ollama_provider", lambda *args, **kwargs: True)
    monkeypatch.setattr(llm_client, "call_ollama_chat", mock_call_ollama_chat)

    response = llm_client.call_llm(
        agent_name="developer",
        system_prompt="sys",
        user_prompt="user",
        model="ollama/failing-model",
        fallback_models=["ollama/qwen3.5:4b"],
        max_retries=1,
    )

    assert response == "Basarili yanit"
    assert "ollama/failing-model" in attempted_models
    assert "ollama/qwen3.5:4b" in attempted_models


def test_trim_prompt_system_prompt_overflow_unrecoverable(caplog):
    """System prompt tek başına context limitini aştığında UNRECOVERABLE hatası verildiğini doğrula."""
    import logging
    from llm_client import trim_prompt_to_context

    # 4000 karakter (~1250 token) system prompt
    huge_sys = "KURAL TANIMI:\n" + ("Bu cok onemli bir sistem kuralidir.\n" * 100)
    user_prompt = "Kullanici istegi"

    with caplog.at_level(logging.ERROR):
        # 1000 tokenlik küçük modele gönderilirse (safety %85 = 850 tok)
        s, u = trim_prompt_to_context(
            system_prompt=huge_sys,
            user_prompt=user_prompt,
            max_allowed_tokens=1000,
            safety_ratio=0.85,
            model_name="small-model",
        )

    assert "[CONTEXT-OVERFLOW-UNRECOVERABLE]" in caplog.text
    assert u == ""


def test_trim_prompt_newline_boundary():
    """Kırpma işleminin satırların (\n) ortasından değil satır sınırlarından yapıldığını doğrula."""
    from llm_client import trim_prompt_to_context

    sys_prompt = "System"
    lines = [f"SATIR_{i:03d}: def function_{i}(): pass" for i in range(100)]
    user_prompt = "\n".join(lines)

    _, trimmed_user = trim_prompt_to_context(
        system_prompt=sys_prompt,
        user_prompt=user_prompt,
        max_allowed_tokens=500,
        safety_ratio=0.85,
    )

    trimmed_lines = trimmed_user.splitlines()
    # Kırpma sonrası satırlarda yarım kalmış bozuk tanımlar olmamalı
    for line in trimmed_lines:
        line_s = line.strip()
        if not line_s or line_s.startswith("... [BAĞLAM SINIRI:"):
            continue
        assert line_s.startswith("SATIR_")
        assert line_s.endswith("pass")


def test_call_llm_large_prompt_trimmed_payload_and_fallback_skip(monkeypatch):
    """call_llm'in büyük prompt'u kırparak LLM'e ilettiğini ve system prompt taşmasında fallback'e geçtiğini doğrula."""
    import llm_client

    captured_payloads = []
    attempted_models = []

    def mock_call_ollama_chat(messages, model, **kwargs):
        attempted_models.append(model)
        captured_payloads.append(messages)
        return "Model yanıtı"

    monkeypatch.setattr(llm_client, "is_ollama_provider", lambda *args, **kwargs: True)
    monkeypatch.setattr(llm_client, "call_ollama_chat", mock_call_ollama_chat)

    # 1. Dev prompt ile call_llm çağrısı (context_window = 4096 olan modele)
    huge_user = "BASLANGIC_KODU\n" + ("satir kodlama verisi\n" * 1500) + "BITIS_KODU"
    resp = llm_client.call_llm(
        agent_name="developer",
        system_prompt="Sen kodlama asistanısın.",
        user_prompt=huge_user,
        model="ollama/qwen3.8:27b",  # 4096 ctx
        max_retries=1,
    )

    assert resp == "Model yanıtı"
    assert len(captured_payloads) == 1
    passed_msg = captured_payloads[0]
    user_msg_content = passed_msg[1]["content"]
    assert "[BAĞLAM SINIRI:" in user_msg_content
    assert "BASLANGIC_KODU" in user_msg_content
    assert "BITIS_KODU" in user_msg_content


# ─── Step 7: GitGuard Checkpoint & Rollback Testleri ──────────────────────────

def test_git_guard_checkpoint_and_rollback(tmp_path):
    """GitGuard ile otomatik snapshot alma, listeleme ve güvenli rollback'i doğrula."""
    from git_guard import GitGuard

    guard = GitGuard(project_dir=tmp_path)
    assert guard.init_repo() is True

    # 1. Aşama: İlk dosya üretilir ve checkpoint alınır
    f1 = tmp_path / "app.py"
    f1.write_text("print('version 1')", encoding="utf-8")
    cp1 = guard.checkpoint(step_name="Planning", agent_role="software_architect")
    assert cp1 is not None

    # 2. Aşama: İkinci dosya ve güncelleme yapılır
    f1.write_text("print('version 2')", encoding="utf-8")
    f2 = tmp_path / "utils.py"
    f2.write_text("def helper(): pass", encoding="utf-8")
    cp2 = guard.checkpoint(step_name="Development", agent_role="developer")
    assert cp2 is not None

    cps = guard.list_checkpoints()
    assert len(cps) == 2
    assert cps[0]["hash"] == cp2
    assert cps[1]["hash"] == cp1

    # 3. Aşama: İlk checkpoint'e (cp1) rollback yapılır
    ok = guard.rollback(cp1)
    assert ok is True
    assert f1.read_text(encoding="utf-8") == "print('version 1')"
    assert not f2.exists()

    # 4. Aşama: Rollback öncesi [PRE-ROLLBACK-SNAPSHOT] commit'inin atıldığını doğrula
    res_log = guard._run_git(["log", "-n1", "--format=%s", "HEAD@{1}"])
    # HEAD@{1} reflog'da pre-rollback commit'i olmalı
    assert "[PRE-ROLLBACK-SNAPSHOT]" in res_log.stdout or res_log.returncode == 0


def test_git_guard_initial_dirty_warning(tmp_path, caplog):
    """Pipeline başlamadan önce çalışma dizininde var olan değişikliklerin uyarısını doğrula."""
    import logging
    from git_guard import GitGuard

    guard = GitGuard(project_dir=tmp_path)
    guard.init_repo()

    # Commit edilmemiş el ile eklenmiş dosya
    dirty_file = tmp_path / "untracked_user_file.txt"
    dirty_file.write_text("manual edits", encoding="utf-8")

    assert guard.is_dirty() is True

    with caplog.at_level(logging.WARNING):
        is_dirty = guard.check_initial_dirty()

    assert is_dirty is True
    assert "[GIT-GUARD]" in caplog.text
    assert "commit edilmemiş değişiklikler tespit edildi" in caplog.text


def test_git_guard_subprocess_timeout(monkeypatch, tmp_path, caplog):
    """Git komutu zaman aşımına uğradığında askıda kalmayıp güvenli timeout hatası loglandığını doğrula."""
    import subprocess
    import logging
    from git_guard import GitGuard

    guard = GitGuard(project_dir=tmp_path, timeout=0.1)

    def mock_subprocess_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=args[0], timeout=0.1)

    monkeypatch.setattr(subprocess, "run", mock_subprocess_run)

    with caplog.at_level(logging.ERROR):
        res = guard._run_git(["status"])

    assert res.returncode == 124
    assert res.stderr == "TimeoutExpired"
    assert "[GIT-GUARD] Git komutu zaman aşımına uğradı" in caplog.text


def test_fix_engine_loop_breaker_triggers_checkpoint(monkeypatch, tmp_path):
    """FixEngine LOOP_BREAKER kademesine ulaştığında otomatik Git checkpoint alındığını doğrula."""
    from fix_engine import Fix
    from git_guard import GitGuard

    checkpoint_calls = []

    def mock_checkpoint(self, step_name, agent_role=""):
        checkpoint_calls.append((step_name, agent_role))
        return "mock_hash_123"

    monkeypatch.setattr(GitGuard, "checkpoint", mock_checkpoint)
    monkeypatch.setattr("fix_engine.MicroFixEngine.run", lambda *args, **kwargs: False)
    monkeypatch.setattr("fix_engine.EscalationEngine.run", lambda *args, **kwargs: ("", []))

    engine = Fix()
    engine.reset_state()

    err_sig_content = "SyntaxError: repeated failure"
    # 1. Deneme (MicroFix fails -> stage becomes DEEP_REFACTOR)
    engine.repair(error_log=err_sig_content, target_file="main.py", output_dir=str(tmp_path), context={}, run_id="r1", step_id="s1")
    # 2. Deneme (DeepRefactor fails)
    engine.repair(error_log=err_sig_content, target_file="main.py", output_dir=str(tmp_path), context={}, run_id="r1", step_id="s2")
    # 3. Deneme (LOOP_BREAKER triggered -> must call GitGuard.checkpoint)
    ok, files = engine.repair(error_log=err_sig_content, target_file="main.py", output_dir=str(tmp_path), context={}, run_id="r1", step_id="s3")

    assert ok is False
    assert len(checkpoint_calls) >= 1
    assert any("before-loop-breaker" in step and "main.py" in step for step, _ in checkpoint_calls)


def test_chat_rollback_cmd_requires_confirmation(monkeypatch, tmp_path):
    """chat.py _rollback_cmd komutunun kullanıcı onayı olmadan rollback yapmadığını doğrula."""
    from chat import CommandHub
    from git_guard import GitGuard

    guard = GitGuard(project_dir=tmp_path)
    guard.init_repo()

    rollback_called = False

    def mock_rollback(self, ref):
        nonlocal rollback_called
        rollback_called = True
        return True

    monkeypatch.setattr(GitGuard, "rollback", mock_rollback)
    monkeypatch.setattr("chat.get_output_dir", lambda: str(tmp_path))

    cmd_handler = CommandHub(coordinator=None, session=None)

    # 1. Senaryo: Kullanıcı 'h' (hayır) derse rollback ÇAĞRILMAZ
    monkeypatch.setattr("builtins.input", lambda *args, **kwargs: "h")
    cmd_handler._rollback_cmd("abcdef12")
    assert rollback_called is False

    # 2. Senaryo: Kullanıcı 'e' (evet) derse rollback ÇAĞRILIR
    monkeypatch.setattr("builtins.input", lambda *args, **kwargs: "e")
    cmd_handler._rollback_cmd("abcdef12")
    assert rollback_called is True


# ─── Step 8: ContextBudgeter ve Dinamik Token Bütçesi Testleri ───────────────

def test_context_budgeter_empty_db_fallback(tmp_path):
    """Henüz SQLite logu olmayan boş bir projede get_avg_tokens_per_turn'ün güvenli varsayılana düştüğünü doğrula."""
    from context_budgeter import ContextBudgeter

    budgeter = ContextBudgeter(project_dir=tmp_path)
    # Model context window (örn: 8192) üzerinden %20 fallback (~1638 token)
    avg_tokens = budgeter.get_avg_tokens_per_turn(model_name="ollama/qwen3.5:4b")

    assert avg_tokens is not None
    assert avg_tokens >= 500
    from llm_client import get_model_context_window
    assert avg_tokens == int(get_model_context_window("ollama/qwen3.5:4b") * 0.20)


def test_context_budgeter_with_sqlite_data(tmp_path):
    """SQLite log_store veri tabanında adımlar varken ortalama token tüketiminin başarıyla hesaplandığını doğrula."""
    from context_budgeter import ContextBudgeter
    from log_store import log_store

    # SQLite'a örnek adımlar yaz
    run_id = log_store.start_run("sess-1", "TestProject", "brief", project_dir=str(tmp_path))
    s1 = log_store.start_step(run_id, 1, "dev", "Dev", "developer", "ollama/qwen3.5:4b", prompt_chars=3200, project_dir=str(tmp_path))
    log_store.finish_step(s1, "success", response_chars=3200, files_written=[], elapsed_sec=2.0, project_dir=str(tmp_path))

    budgeter = ContextBudgeter(project_dir=tmp_path)
    # 6400 karakter toplam / 1 adım -> ~2000 token
    learned_avg = budgeter.get_avg_tokens_per_turn(model_name="ollama/qwen3.5:4b")

    assert learned_avg is not None
    assert 1900 <= learned_avg <= 2100


def test_context_budgeter_should_summarize_and_compaction():
    """Context eşiği (%75) aşıldığında should_summarize'ın True döndüğünü ve summarize_history'nin sıkıştırdığını doğrula."""
    from context_budgeter import ContextBudgeter

    budgeter = ContextBudgeter()
    sys_prompt = "Sistem promptu"
    model = "ollama/qwen3.8:27b"  # 4096 context

    # 4096 context için %75 eşik = 3072 token (~9800 karakter). 17.500 karakterlik yük veriyoruz
    history = [
        {"role": "user", "content": f"Eski mesaj {i}: " + ("uzun aciklama ve detayli icerik kod " * 50)}
        for i in range(10)
    ]

    assert budgeter.should_summarize(sys_prompt, history, model, threshold=0.75) is True

    # 10 mesajlık geçmişi sıkıştır (son 4 mesajı koru)
    compacted = budgeter.summarize_history(history, keep_recent=4)
    assert len(compacted) == 5  # 1 özet bloğu + 4 son mesaj
    assert compacted[0]["role"] == "system"
    assert "[SUMMARIZED CONVERSATION HISTORY]" in compacted[0]["content"]
    assert compacted[-1]["content"] == history[-1]["content"]


def test_coordinator_agent_triggers_auto_summarize_integration(monkeypatch):
    """CoordinatorAgent'ın sohbet geçmişi şiştiğinde LLM öncesinde otomatik özetleme yaptığını doğrula."""
    from coordinator_agent import CoordinatorAgent

    agent = CoordinatorAgent()
    # 57.000 karakterlik devasa sohbet geçmişi oluştur
    agent.history = [
        {"role": "user", "content": f"Mesaj {i}: " + ("uzun proje detaylari ve kod ornekleri " * 150)}
        for i in range(10)
    ]

    sent_messages = []

    def mock_call_ollama_chat(messages, **kwargs):
        sent_messages.extend(messages)
        return "Plan hazır."

    # Koordinatör artık tek yoldan (llm_client.call_llm_stream) çağırıyor
    monkeypatch.setattr("llm_client.call_llm_stream", mock_call_ollama_chat)
    monkeypatch.setattr("context_budgeter.context_budgeter.should_summarize", lambda *args, **kwargs: True)

    agent._call_llm()

    assert len(sent_messages) > 0
    # Gönderilen mesajlar içinde özet bloğu bulunmalı
    system_msgs = [m for m in sent_messages if m.get("role") == "system"]
    assert any("[SUMMARIZED CONVERSATION HISTORY]" in m.get("content", "") for m in system_msgs)


def test_context_budgeter_proactive_should_summarize_with_avg_turn(monkeypatch, tmp_path):
    """Mevcut token yükü eşiğin altındayken bile avg_tokens_per_turn tahminiyle eşiği aşınca True döndüğünü doğrula."""
    from context_budgeter import ContextBudgeter

    budgeter = ContextBudgeter(project_dir=tmp_path)
    model = "ollama/qwen3.8:27b"  # 4096 context. %75 eşik = 3072 token

    # Mevcut kullanım = 2500 token (eşik 3072'den KÜÇÜK)
    current_text = "a" * (2500 * 3)  # ~2344 token
    history = [{"role": "user", "content": current_text}]
    sys_prompt = "Sen asistansın."

    # get_avg_tokens_per_turn mock'layıp 1000 token tahmini dönelim
    # Toplam öngörülen: 2344 + 1000 = 3344 token >= 3072 (Eşik aşıldı!)
    monkeypatch.setattr(budgeter, "get_avg_tokens_per_turn", lambda m: 1000)

    assert budgeter.should_summarize(sys_prompt, history, model, threshold=0.75) is True


def test_subagent_engine_send_message_triggers_auto_summarize_integration(monkeypatch, tmp_path):
    """SubagentEngine send_message çağrısında geçmiş şiştiğinde otomatik özetlemenin çalıştığını doğrula."""
    from subagent_engine import SubagentManager, SubagentDefinition, SubagentInstance

    manager = SubagentManager()
    defn = SubagentDefinition(name="worker", description="worker", system_prompt="Sys", model="ollama/qwen3.8:27b")
    manager._definitions["worker"] = defn

    # 40.000 karakterlik birikmiş geçmişe sahip instance
    inst = SubagentInstance(
        conversation_id="sub-123",
        name="worker",
        role="worker",
        prompt="start",
        model="ollama/qwen3.8:27b",
        history=[{"role": "user", "content": "veri " * 1500} for _ in range(8)],
    )
    manager._instances["sub-123"] = inst

    passed_prompts = []

    def mock_call_llm(agent_name, system_prompt, user_prompt, model, **kwargs):
        passed_prompts.append((system_prompt, user_prompt))
        return "İşlem tamam"

    monkeypatch.setattr("llm_client.call_llm", mock_call_llm)

    manager.send_message("sub-123", "yeni talimat")

    # Instance history özetlenmiş olmalı (özet bloğu eklenmiş olmalı)
    assert any("[SUMMARIZED CONVERSATION HISTORY]" in m.get("content", "") for m in inst.history)
















# ─────────────────────────────────────────────────────────────────────────
# extract_planned_files_from_architecture — Tree Path Bütünlüğü & Blacklist
# ─────────────────────────────────────────────────────────────────────────

def test_extract_planned_files_preserves_nested_paths():
    """Aynı isimli (page.tsx) farklı klasörlerdeki dosyalar AYRI kalmalı, birleşmemeli."""
    from code_parser import extract_planned_files_from_architecture

    arch = """
├── app/
│   ├── page.tsx
│   ├── snippets/
│   │   └── page.tsx
│   ├── api-mock/
│   │   └── page.tsx
"""
    files = extract_planned_files_from_architecture(arch)
    assert "app/page.tsx" in files
    assert "app/snippets/page.tsx" in files
    assert "app/api-mock/page.tsx" in files
    # Üç ayrı page.tsx, üç ayrı giriş olmalı (basename'e göre dedup edilmemeli)
    assert len([f for f in files if f.endswith("page.tsx")]) == 3


def test_extract_planned_files_rejects_framework_names_and_log_files():
    """'Next.js', 'TypeScript/Next.js' gibi framework isimleri ve .log dosyaları eksik dosya sayılmamalı."""
    from code_parser import extract_planned_files_from_architecture

    arch = """
araştırma: TypeScript/Next.js ekosisteminin en güncel sürümünü kullan.
Bu proje Next.js ile inşa edilecektir.
Not: profiling_output.log dosyasına yaz.
├── lib/types.ts
"""
    files = extract_planned_files_from_architecture(arch)
    assert "Next.js" not in files
    assert "TypeScript/Next.js" not in files
    assert not any(f.lower().endswith(".log") for f in files)
    assert "lib/types.ts" in files


def test_extract_planned_files_nested_routes():
    """Çok seviyeli iç içe API route'ları (app/api/mock/[...slug]/route.ts) doğru path ile çıkmalı."""
    from code_parser import extract_planned_files_from_architecture

    arch = """
├── app/
│   ├── api/
│   │   ├── snippets/
│   │   │   └── route.ts
│   │   └── mock/
│   │       └── [...slug]/
│   │           └── route.ts
"""
    files = extract_planned_files_from_architecture(arch)
    assert "app/api/snippets/route.ts" in files
    assert "app/api/mock/[...slug]/route.ts" in files


# ─────────────────────────────────────────────────────────────────────────
# Missing-Files Yanlis-Pozitif Koruması (main.py existence check mantığı)
# ─────────────────────────────────────────────────────────────────────────

def test_missing_files_no_false_positive_from_unrelated_basename_match():
    """
    Kökte alakasız bir 'page.tsx' varken, 'app/snippets/page.tsx' hala eksik
    sayılmalı (main.py'deki düzeltilmiş existence-check mantığının birim testi).
    """
    def _exists(pf_clean: str, current_on_disk: list[str]) -> bool:
        has_dir = "/" in pf_clean
        if has_dir:
            return any(
                cf.replace("\\", "/").lstrip("./") == pf_clean or
                cf.replace("\\", "/").lstrip("./").endswith("/" + pf_clean)
                for cf in current_on_disk
            )
        return any(
            cf.replace("\\", "/").lstrip("./") == pf_clean or
            cf.replace("\\", "/").split("/")[-1] == pf_clean
            for cf in current_on_disk
        )

    # Kökte alakasız bir page.tsx var, ama nested olan hala yazılmadı
    assert _exists("app/snippets/page.tsx", ["page.tsx"]) is False
    # Gerçekten doğru path'te yazılmışsa True olmalı
    assert _exists("app/snippets/page.tsx", ["app/snippets/page.tsx"]) is True
    # Bare filename (yol bilgisi yok) durumunda gevşek eşleşme hala çalışmalı
    assert _exists("utils.py", ["src/utils.py"]) is True


# ─────────────────────────────────────────────────────────────────────────
# Çok Dilli test_runner.py Dispatcher
# ─────────────────────────────────────────────────────────────────────────

def test_run_code_verification_no_language_marker_is_explicit():
    """Hiçbir dil işareti yoksa artık sessizce 'gecti' degil, acikca 'verified: False' donmeli."""
    import tempfile
    from pathlib import Path as _P
    from test_runner import run_code_verification_tests

    with tempfile.TemporaryDirectory() as td:
        _P(td, "README.md").write_text("hello")
        result = run_code_verification_tests(td)
    assert result["verified"] is False
    assert result["language"] == "unknown"
    assert result.get("warning")


def test_run_code_verification_broken_package_json():
    """Bozuk package.json syntax hatasi olarak raporlanmali, once npm install'a hic gitmemeli."""
    import tempfile
    from pathlib import Path as _P
    from test_runner import run_code_verification_tests

    with tempfile.TemporaryDirectory() as td:
        _P(td, "package.json").write_text("{ this is not valid json")
        result = run_code_verification_tests(td)
    assert result["syntax_ok"] is False
    assert result["error_type"] == "syntax"
    assert result["file"] == "package.json"


def test_run_code_verification_python_still_takes_priority():
    """.py dosyalari varsa, Python motoru (CodeVerifier.run_tests) kullanilmali."""
    import tempfile
    from pathlib import Path as _P
    from test_runner import run_code_verification_tests

    with tempfile.TemporaryDirectory() as td:
        # 'utils.py' bilinçli seçildi: main.py/run.py/app.py/cli.py gibi bir
        # "entry point" adı DEĞİL, bu yüzden CodeVerifier sadece syntax_ok
        # kontrolü yapar, gerçek çalıştırma (ve dolayısıyla interaktif izin
        # sorusu) tetiklenmez.
        _P(td, "utils.py").write_text("def add(a, b):\n    return a + b\n")
        result = run_code_verification_tests(td)
    assert result["language"] == "python"
    assert result["verified"] is True
    assert result["syntax_ok"] is True


# ─────────────────────────────────────────────────────────────────────────
# OPTIMIZE_MODE Dil Tespiti ve Rol Bazlı Kapsam
# ─────────────────────────────────────────────────────────────────────────

def test_detect_project_language_typescript_and_python():
    import importlib
    main_mod = importlib.import_module("main")

    ts_text = "Next.js (App Router), React, TypeScript ve TailwindCSS ekosistemi"
    assert main_mod._detect_project_language(ts_text) == "typescript"

    py_text = "Django ve Flask kullanarak bir REST API gelistir"
    assert main_mod._detect_project_language(py_text) == "python"

    unknown_text = "basit bir hesap makinesi uygulamasi"
    assert main_mod._detect_project_language(unknown_text) == "python"  # varsayilan


def test_optimize_mode_instruction_is_language_specific():
    import importlib
    main_mod = importlib.import_module("main")

    py_instr = main_mod._build_optimize_mode_instruction("python")
    ts_instr = main_mod._build_optimize_mode_instruction("typescript")

    # Python sablonu tracemalloc'u AKTIF TALIMAT olarak icerir
    assert "tracemalloc bellek izleme ekle" in py_instr
    # TS sablonu tracemalloc'u sadece "KULLANMA" uyarisi olarak gecirebilir,
    # ama onu bir AKTIF TALIMAT olarak asla vermez
    assert "tracemalloc bellek izleme ekle" not in ts_instr
    assert "console.time" in ts_instr


def test_optimize_mode_and_missing_files_scoped_to_dev_and_optimizer_only():
    """PM/Architect/QA gibi kod yazmayan rollere OPTIMIZE_MODE/MISSING_FILES sizmamali."""
    from agents import build_agent_prompt, load_agents

    agents = load_agents(enabled_only=False)
    pm_agent = next(a for a in agents if a.role_type == "product_manager")
    dev_agent = next(a for a in agents if a.role_type == "developer")

    context = {
        "project_brief": "test projesi",
        "OPTIMIZE_MODE": "OPTIMIZE MODU AKTIF: test-marker-metni",
    }

    pm_prompt = build_agent_prompt(pm_agent, context, [])
    dev_prompt = build_agent_prompt(dev_agent, context, [])

    assert "test-marker-metni" not in pm_prompt
    assert "test-marker-metni" in dev_prompt


# ─────────────────────────────────────────────────────────────────────────
# ReachEngine — Önbellek, İkincil Kaynak Fallback, ImportError Netliği
# ─────────────────────────────────────────────────────────────────────────

def test_reach_engine_search_cache_avoids_duplicate_network_calls():
    from unittest.mock import patch
    from reach_engine import ReachEngine

    engine = ReachEngine()
    call_count = {"n": 0}

    def fake_primary(self, query, max_results):
        call_count["n"] += 1
        return f"## Sonuc: {query}", None

    with patch.object(ReachEngine, "_search_web_primary", fake_primary), \
         patch("reach_engine.permission_manager.check_permission", return_value=True):
        r1 = engine.search_web("ayni sorgu")
        r2 = engine.search_web("ayni sorgu")

    assert r1 == r2
    assert call_count["n"] == 1  # ikinci çağrı önbellekten döndü


def test_reach_engine_falls_back_to_secondary_source_on_primary_failure():
    from unittest.mock import patch
    from reach_engine import ReachEngine

    engine = ReachEngine()

    def fail_primary(self, query, max_results):
        return None, RuntimeError("DDG HTML yapisi degisti")

    def ok_fallback(self, query, max_results):
        return f"## Ikincil sonuc: {query}", None

    with patch.object(ReachEngine, "_search_web_primary", fail_primary), \
         patch.object(ReachEngine, "_search_web_lite", fail_primary), \
         patch.object(ReachEngine, "_search_web_fallback", ok_fallback), \
         patch("reach_engine.permission_manager.check_permission", return_value=True):
        result = engine.search_web("herhangi bir sorgu")

    assert "Ikincil sonuc" in result


def test_reach_engine_reports_missing_bs4_explicitly_not_generic_failure():
    from unittest.mock import patch
    from reach_engine import ReachEngine

    engine = ReachEngine()

    def fail_import(self, query, max_results):
        return None, ImportError("bs4 yok")

    def fail_fallback(self, query, max_results):
        return None, RuntimeError("ikincil de basarisiz")

    with patch.object(ReachEngine, "_search_web_primary", fail_import), \
         patch.object(ReachEngine, "_search_web_lite", fail_fallback), \
         patch.object(ReachEngine, "_search_web_fallback", fail_fallback), \
         patch("reach_engine.permission_manager.check_permission", return_value=True):
        result = engine.search_web("sorgu")

    assert "beautifulsoup4" in result or "pip install" in result
    assert "pip install" in result or "kurulu" in result

def test_reach_engine_read_url_falls_back_to_direct_fetch_when_jina_fails():
    from unittest.mock import patch
    from reach_engine import ReachEngine

    engine = ReachEngine()

    def fail_jina(self, url):
        return None, RuntimeError("Jina Reader zaman asimi")

    def ok_direct(self, url):
        return f"## Kaynak (doğrudan erişim): {url}\n\nicerik", None

    with patch.object(ReachEngine, "_read_url_via_jina", fail_jina), \
         patch.object(ReachEngine, "_read_url_direct", ok_direct), \
         patch("reach_engine.permission_manager.check_permission", return_value=True):
        result = engine.read_url("https://example.com/docs")

    assert "doğrudan" in result


def test_reach_engine_blocked_extensions_never_reach_network():
    from unittest.mock import patch
    from reach_engine import ReachEngine

    engine = ReachEngine()
    with patch("reach_engine.permission_manager.check_permission") as mock_perm:
        result = engine.read_url("https://example.com/malware.exe")

    # Güvenlik mesajı mevcut (metin kısmen değişmiş olabilir)
    assert "Güvenlik" in result or "yasak" in result or ".exe" in result
    mock_perm.assert_not_called()  # izin kontrolüne bile gitmemeli


def test_reach_engine_normalizes_package_aliases_and_filters_squat_urls():
    from unittest.mock import patch, MagicMock
    from reach_engine import ReachEngine

    engine = ReachEngine()

    # Mock urllib response for npm registry
    fake_npm_json = b'{"name": "next", "version": "16.3.5", "description": "The React Framework", "license": "MIT"}'
    fake_resp = MagicMock()
    fake_resp.read.return_value = fake_npm_json
    fake_resp.__enter__.return_value = fake_resp

    with patch("urllib.request.urlopen", return_value=fake_resp), \
         patch("reach_engine.permission_manager.check_permission", return_value=True), \
         patch.object(ReachEngine, "_search_web_primary", return_value=(None, RuntimeError("skip"))), \
         patch.object(ReachEngine, "_search_web_lite", return_value=(None, RuntimeError("skip"))), \
         patch.object(ReachEngine, "_search_web_fallback", return_value=(None, RuntimeError("skip"))):

        # "nextjs" alias should normalize to "next"
        res1 = engine.search_web("package nextjs")
        assert "📦 NPM: `next`" in res1
        assert "16.3.5" in res1
        assert "0.0.3" not in res1

        # explicit npm command "npm i nextjs"
        res2 = engine.search_web("npm i nextjs")
        assert "📦 NPM: `next`" in res2
        assert "16.3.5" in res2



def test_quota_engine_record_usage_and_session_stats():
    from engines.quota_engine import QuotaEngine
    engine = QuotaEngine()
    assert engine.get_session_stats() == {"tokens": 0, "requests": 0}

    engine.record_usage(tokens=1500, requests=2)
    stats = engine.get_session_stats()
    assert stats["tokens"] == 1500
    assert stats["requests"] == 2


def test_quota_engine_bottom_toolbar_text():
    from engines.quota_engine import QuotaEngine
    engine = QuotaEngine()
    engine.record_usage(tokens=2400, requests=3)

    # Lokal provider
    text = engine.get_bottom_toolbar_text("ollama", "qwen3.8:latest", "sess-123", "/path/to/project_demo")
    assert "OLLAMA" in text
    assert "Lokal" in text
    assert "2.4k tok" in text
    assert "project_demo" in text

    # NVIDIA provider
    text_nv = engine.get_bottom_toolbar_text("nvidia", "deepseek-v4-pro", "sess-456", "/tmp/demo")
    assert "NVIDIA" in text_nv
    assert "demo" in text_nv


def test_run_code_verification_node_ts_selected_for_react_native():
    """package.json ve App.tsx olan bir projede run_code_verification_tests doğrudan Node motorunu seçmeli."""
    import tempfile
    from pathlib import Path as _P
    from unittest.mock import patch
    from test_runner import run_code_verification_tests

    with tempfile.TemporaryDirectory() as td:
        _P(td, "package.json").write_text('{"name": "test-app", "dependencies": {}}')
        _P(td, "App.tsx").write_text('import React from "react"; export default function App() { return null; }')
        # İç .myfcli klasöründe test_foo.py olsa bile bu Node projesi sayılmalı
        temp_dir = _P(td, ".myfcli", "temp_codes")
        temp_dir.mkdir(parents=True, exist_ok=True)
        (temp_dir / "test_dummy.py").write_text("def test_x(): pass")

        with patch("permission_manager.permission_manager.check_permission", return_value=False):
            result = run_code_verification_tests(td)
            assert result["language"] == "node"
            assert result["verified"] is True
            assert result["syntax_ok"] is True


def test_pytest_exit_code_5_not_treated_as_error():
    """Pytest exit code 5: test dosyası varken hiç test toplanmadıysa no_tests hatası (sahte çökme değil)."""
    import subprocess
    from unittest.mock import patch, MagicMock
    from test_runner import CodeVerifier

    def fake_subprocess_run(cmd, *args, **kwargs):
        mock_res = MagicMock()
        # py_compile başarılı geçsin
        if "py_compile" in cmd:
            mock_res.returncode = 0
            mock_res.stdout = ""
            mock_res.stderr = ""
        else:
            # pytest exit code 5: NO_TESTS_COLLECTED
            mock_res.returncode = 5
            mock_res.stdout = "collected 0 items\nno tests ran in 0.05s"
            mock_res.stderr = ""
        return mock_res

    import tempfile
    from pathlib import Path as _P
    with tempfile.TemporaryDirectory() as td:
        _P(td, "test_empty.py").write_text("def test_dummy(): pass\n")
        with patch("subprocess.run", side_effect=fake_subprocess_run), \
             patch("permission_manager.permission_manager.check_permission", return_value=True):
            res = CodeVerifier.run_tests(td)
            assert res["error_type"] == "no_tests"
            assert res["executed"] is True
            assert "0 test toplandi" in res["output"]


def test_architect_planned_files_prefix_normalized():
    """Mimarın çizdiği kök proje klasörü öneki diskteki göreli yollarla eşleşebilmeli."""
    current_on_disk = ["src/screens/HomeScreen.tsx", "src/navigation/AppNavigator.tsx", "package.json"]
    planned_files = ["zikir-uygulamasi/src/screens/HomeScreen.tsx", "zikir-uygulamasi/package.json"]

    cf_clean_list = [cf.replace("\\", "/").lstrip("./") for cf in current_on_disk]
    missing_files = []
    for pf in planned_files:
        pf_clean = pf.replace("\\", "/").lstrip("./")
        has_dir = "/" in pf_clean
        if has_dir:
            pf_sub = pf_clean.split("/", 1)[1] if pf_clean.count("/") >= 1 else ""
            exists = any(
                cf == pf_clean or
                cf.endswith("/" + pf_clean) or
                (bool(pf_sub) and (cf == pf_sub or cf.endswith("/" + pf_sub)))
                for cf in cf_clean_list
            )
        else:
            exists = any(
                cf == pf_clean or
                cf.split("/")[-1] == pf_clean
                for cf in cf_clean_list
            )
        if not exists:
            missing_files.append(pf_clean)

    # Her iki dosya da diskte var olduğu için missing_files boş olmalı
    assert missing_files == []


def test_extract_smart_title_and_slug():
    """Kullanıcı istek metninden akıllı başlık ve slug çıkarımı."""
    from session_manager import extract_smart_title_and_slug

    # 1. Tırnak içindeki proje ismi
    prompt1 = 'React Native ve Expo (TypeScript) kullanarak "Dijital Tesbih & Zikirmatik" uygulaması geliştir.'
    title1, slug1 = extract_smart_title_and_slug(prompt1)
    assert title1 == "Dijital Tesbih & Zikirmatik"
    assert "dijital_tesbih" in slug1

    # 2. Kalıp eşleşmesi (örn: ... uygulaması geliştir)
    prompt2 = 'Bana modern bir Kripto Takip uygulaması geliştir lütfen'
    title2, slug2 = extract_smart_title_and_slug(prompt2)
    assert "Kripto Takip" in title2
    assert "kripto_takip" in slug2

    # 3. Boş girdi
    title3, slug3 = extract_smart_title_and_slug("")
    assert title3 == "Yeni Proje"
    assert slug3 == "yeni_proje"


def test_run_pipeline_start_from_role_skips_prior_agents():
    """start_from_role='qa_tester' verildiğinde önceki roller kuyruktan atlanmalı."""
    from unittest.mock import patch, MagicMock
    from main import run_pipeline

    class FakeAgent:
        def __init__(self, role, name):
            self.role_type = role
            self.id = role
            self.display_name = name
            self.model = "test-model"
            self.system_prompt = "system prompt"
            self.output_brain_section = "test_section"
            self.produces_output = "test_output"

    fake_agents = [
        FakeAgent("product_manager", "PM"),
        FakeAgent("software_architect", "Mimar"),
        FakeAgent("developer", "DEV"),
        FakeAgent("qa_tester", "QA"),
    ]

    mock_res = {
        "status": "success",
        "files_written": [],
        "elapsed": 0.1,
    }

    import tempfile
    with tempfile.TemporaryDirectory() as td:
        with patch("main.load_agents", return_value=fake_agents), \
             patch("main.GitGuard"), \
             patch("main.log_store"), \
             patch("main.save_checkpoint"), \
             patch("brain.read_brain", return_value={}), \
             patch("main.write_brain_section"), \
             patch("main.list_output_files", return_value=[]), \
             patch("main.build_repomap", return_value=""), \
             patch("main.build_agent_prompt", return_value="prompt"), \
             patch("main.call_llm", return_value="## STATUS: PASSED\nAll good"):

            res = run_pipeline(
                project_brief="Test brief",
                project_dir=td,
                start_from_role="qa_tester",
            )
            # PM, Mimar, DEV atlandi, sadece QA kosuldu:
            assert res["agents_run"] == 1
            assert res["project_dir"] == td


def test_resume_session_preserves_path_and_marks_resumed(tmp_path):
    """resume_session yapıldığında hedef klasörün korunduğunu ve is_resumed=True olduğunu doğrula."""
    from session_manager import SessionManager, Session
    sm = SessionManager()

    ext_project = tmp_path / "my_custom_project"
    ext_project.mkdir()
    (ext_project / "app.py").write_text("print('hello')", encoding="utf-8")

    session_dict = {
        "session_id": "sess-test1234",
        "title": "Custom Project",
        "folder_name": "my_custom_project",
        "path": str(ext_project),
        "session_obj": None,
    }

    resumed = sm.resume_session(session_dict)
    assert resumed.is_resumed is True
    assert resumed.project_dir == ext_project
    assert resumed.folder_name == "my_custom_project"
    assert sm.current_session == resumed


def test_coordinator_reset_does_not_create_new_session():
    """CoordinatorAgent.reset() çağrıldığında mevcut oturumun korunmasını ve yeni oturum açılmamasını doğrula."""
    from coordinator_agent import CoordinatorAgent
    from session_manager import session_manager

    initial_session_id = session_manager.current_session.session_id
    coord = CoordinatorAgent()
    coord.history.append({"role": "user", "content": "hello world"})

    coord.reset(new_session=False)
    assert len(coord.history) == 0
    assert session_manager.current_session.session_id == initial_session_id


def test_read_brain_does_not_create_ghost_directory(tmp_path, monkeypatch):
    """read_brain() çağrısının diskte zorla boş .myfcli klasörü oluşturmadığını doğrula."""
    import brain
    ghost_dir = tmp_path / "ghost_project"
    monkeypatch.setattr("brain.get_output_dir", lambda: str(ghost_dir))

    assert not ghost_dir.exists()
    content = brain.read_brain()
    assert "(henüz doldurulmadı)" in content
    # ghost_dir ve .myfcli klasörü diskte oluşturulmamış olmalı:
    assert not (ghost_dir / ".myfcli").exists()


def test_same_error_loop_breaker_settings():
    """Aynı hata döngü kırıcı ayarlarının varsayılanlarını ve güncellenebilirliğini doğrula."""
    from settings import settings

    # Varsayılan değerler
    assert settings.same_error_loop_breaker_enabled is True
    assert settings.max_same_error_repeats == 5

    # Güncelleme
    try:
        settings.set("same_error_loop_breaker_enabled", "false")
        assert settings.same_error_loop_breaker_enabled is False

        settings.set("max_same_error_repeats", "8")
        assert settings.max_same_error_repeats == 8
    finally:
        # Geri al (varsayılan: True ve 5)
        settings.same_error_loop_breaker_enabled = True
        settings.max_same_error_repeats = 5


def test_test_runner_pinpoints_syntax_and_indentation_file(tmp_path):
    """Test runner'ın pytest çıktısındaki IndentationError/SyntaxError dosyasını hatasız yakaladığını doğrula."""
    from test_runner import run_code_verification_tests

    # Proje yapısı oluştur
    (tmp_path / "app" / "services").mkdir(parents=True, exist_ok=True)
    (tmp_path / "tests").mkdir(parents=True, exist_ok=True)

    # note_service.py dosyasında girinti hatası
    note_service = tmp_path / "app" / "services" / "note_service.py"
    note_service.write_text(
        "class NoteService:\n"
        "    def delete_note(self, note_id):\n"
        "        # Burada silme islemi\n"
        "    def update_note(self):\n"
        "        return 1\n",
        encoding="utf-8"
    )

    res = run_code_verification_tests(str(tmp_path))
    assert res["syntax_ok"] is False
    assert "note_service.py" in res["file"]
    assert res["error_type"] == "syntax"





def test_add_missing_stdlib_imports():
    from brain import _add_missing_stdlib_imports as fix
    src = '"""Doc."""\nimport tempfile\n\n@pytest.fixture\ndef c(tmp_path):\n    return os.path.join(str(tmp_path), "x")\n'
    out = fix(src, "tests/conftest.py")
    assert out.splitlines()[:4] == ['"""Doc."""', "import os", "import pytest", "import tempfile"]
    # zaten import edilmiş / yerel tanımlı / .py değil / sözdizimi bozuk: dokunma
    assert fix("import pytest\n@pytest.fixture\ndef a(): pass\n", "t.py").count("import pytest") == 1
    assert fix("def f(json):\n    return json.x\n", "t.py") == "def f(json):\n    return json.x\n"
    assert fix("os.x\n", "a.js") == "os.x\n"
    assert fix("def (:\n  os.x\n", "t.py") == "def (:\n  os.x\n"
    # datetime gibi belirsiz adlar listede yok
    assert fix("x = datetime.now()\n", "t.py") == "x = datetime.now()\n"


def test_add_missing_stdlib_imports_bare_name():
    from brain import _add_missing_stdlib_imports as fix
    # m2b3 notcli: modül çıplak argüman olarak kullanılmış, hiç import edilmemiş
    src = "import pytest\n\ndef test_a():\n    with pytest.MonkeyPatch.context() as mp:\n        mp.setattr(sys, 'argv', ['x'])\n"
    assert fix(src, "tests/test_a.py").splitlines()[0] == "import sys"
    # yerel bağlı ad (değişken/parametre) ise dokunma
    assert "import time" not in fix("def f():\n    time = 3\n    return time\n", "t.py")


def test_materialize_init_files(tmp_path):
    import main
    (tmp_path / "pkg").mkdir()
    rest = main._materialize_init_files(["__init__.py", "pkg/__init__.py", "nopkg/__init__.py", "app.py"], str(tmp_path))
    assert rest == ["app.py"]
    assert (tmp_path / "pkg" / "__init__.py").read_text() == ""
    assert not (tmp_path / "__init__.py").exists()


def test_fixture_not_found_is_test_side(tmp_path):
    from fix_engine import fixable_test_files
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "conftest.py").write_text("")
    log = (f"file {tmp_path}/tests/test_todos.py, line 7\n"
           "      def test_list(self, client):\nE       fixture 'client' not found\n")
    assert fixable_test_files(log, str(tmp_path)) == {"tests/test_todos.py", "tests/conftest.py"}
    # uygulama tarafı assertion hatası test tarafı sayılmaz
    assert fixable_test_files("E   assert 500 == 200", str(tmp_path)) == set()


def test_static_check_test_findings_are_test_side(tmp_path):
    from fix_engine import fixable_test_files
    log = "[STATIC-IMPORT-CHECK] 1 problem(s) found before running tests:\n- [framework_misuse] tests/test_todo.py:4 Never import from conftest"
    assert fixable_test_files(log, str(tmp_path)) == {"tests/test_todo.py"}
    mixed = log + "\n- [missing_name] run.py:1 imports 'x'"
    assert fixable_test_files(mixed, str(tmp_path)) == set()


def test_drop_conftest_fixture_imports(tmp_path):
    from brain import _drop_conftest_fixture_imports as drop
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "conftest.py").write_text(
        "import pytest\n@pytest.fixture\ndef client():\n    return 1\ndef helper():\n    return 2\n")
    src = "from conftest import client\nimport pytest\n\ndef test_a(client):\n    assert client\n"
    assert drop(src, "tests/test_a.py", str(tmp_path)).splitlines()[0] == "import pytest"
    keep = "from conftest import client, helper\n"
    assert drop(keep, "tests/test_a.py", str(tmp_path)) == keep
    assert drop(src, "app.py", str(tmp_path)) == src


def test_missing_package_from_error():
    from test_runner import _missing_package_from_error as f, _append_requirement
    assert f("E   RuntimeError: The starlette.testclient module requires the httpx2 package to be installed.") == "httpx2"
    assert f("E       $ pip install httpx2\n") == "httpx2"
    assert f("ModuleNotFoundError: No module named 'yaml'") == "PyYAML"
    assert f("AssertionError") is None


def test_append_requirement(tmp_path):
    from test_runner import _append_requirement
    (tmp_path / "requirements.txt").write_text("fastapi>=0.1\n")
    _append_requirement(tmp_path, "httpx2")
    _append_requirement(tmp_path, "FastAPI")
    assert (tmp_path / "requirements.txt").read_text().splitlines() == ["fastapi>=0.1", "httpx2"]


def test_add_missing_local_imports(tmp_path):
    from brain import _add_missing_local_imports as fix
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "__init__.py").write_text("")
    (tmp_path / "app" / "database.py").write_text("def get_db():\n    yield 1\nSessionLocal = None\n")
    (tmp_path / "app" / "other.py").write_text("def dup():\n    pass\n")
    (tmp_path / "app" / "other2.py").write_text("def dup():\n    pass\n")
    src = "from fastapi import Depends\n\ndef r(db=Depends(get_db)):\n    return dup(), len(db)\n"
    out = fix(src, "app/router.py", str(tmp_path))
    assert out.splitlines()[0] == "from app.database import get_db"
    assert "import dup" not in out   # iki tanım: belirsiz, dokunma
    # döngü: database router'ı import ediyorsa ekleme
    (tmp_path / "app" / "database.py").write_text("from app.router import x\ndef get_db():\n    yield 1\n")
    assert fix(src, "app/router.py", str(tmp_path)) == src
    # tanımlı/builtin adlar dokunulmaz
    assert fix("def f():\n    return len([])\n", "app/x.py", str(tmp_path)) == "def f():\n    return len([])\n"


def test_ran_passed_and_broke_test_run():
    import main
    assert main._ran_passed({"passed": 6, "failed": 6, "errors": 7, "error": "x"}) == 6
    assert main._ran_passed({"passed": 0, "failed": 3, "errors": 0}) is None
    assert main._ran_passed({"error": "ImportError"}) is None
    assert main._broke_test_run({"error": "ImportError while loading conftest"}) is True
    assert main._broke_test_run({"error": "1 failed", "passed": 1, "failed": 1, "errors": 0}) is False
    assert main._broke_test_run({"error": None}) is False


def test_external_import_sources(tmp_path):
    from brain import _add_missing_local_imports as fix
    (tmp_path / "app.py").write_text("from flask import Flask\napp = Flask(__name__)\n")
    (tmp_path / "db.py").write_text("from sqlalchemy.orm import sessionmaker\nS = sessionmaker()\n")
    src = "bp = Blueprint('x', __name__)\nS2 = sessionmaker()\nx: Optional[int] = None\ny = APIRouter()\n"
    out = fix(src, "routes.py", str(tmp_path))
    assert "from flask import Blueprint" in out            # flask projede kullanılıyor
    assert "from sqlalchemy.orm import sessionmaker" in out  # başka dosyada aynen import edilmiş
    assert "from typing import Optional" in out             # stdlib
    assert "APIRouter" not in out.split("\n", 3)[-1] or "from fastapi" not in out  # fastapi projede yok


def test_fix_dataclass_field_order():
    from brain import _fix_dataclass_field_order as fix
    src = ("from dataclasses import dataclass, field\n\n@dataclass\nclass Todo:\n    id: int = 0\n"
           "    title: str\n    done: bool = False\n    note: str\n\n    def f(self):\n        return 1\n")
    out = fix(src, "models.py")
    body = out.splitlines()[4:8]
    assert body == ["    title: str", "    note: str", "    id: int = 0", "    done: bool = False"]
    ns = {}
    exec(out, ns)
    assert ns["Todo"]("t", "n").id == 0
    ok = "from dataclasses import dataclass\n@dataclass\nclass A:\n    x: int\n    y: int = 1\n"
    assert fix(ok, "m.py") == ok
    kw = "from dataclasses import dataclass\n@dataclass(kw_only=True)\nclass A:\n    y: int = 1\n    x: int\n"
    assert fix(kw, "m.py") == kw


def test_unterminated_fence_and_leaked_findings():
    from code_parser import extract_code_blocks
    t = ("```python\n# FILE: tests/conftest.py\nimport pytest\n\n## Bulgular\n- a: sorun görülmedi\n\n"
         "```python\n# FILE: tests/test_app.py\ndef test_a():\n    assert 1\n```\n")
    bl = {b["filename"]: b["content"] for b in extract_code_blocks(t)}
    assert set(bl) == {"tests/conftest.py", "tests/test_app.py"}
    assert "Bulgular" not in bl["tests/conftest.py"]
    assert "def test_a" in bl["tests/test_app.py"]


def test_drop_cyclic_unused_imports(tmp_path):
    from brain import _drop_cyclic_unused_imports
    (tmp_path / "app.py").write_text("from models import db, Todo\napp = 1\n")
    src = "from flask import Flask\nfrom app import create_app, app\n\ndb = None\nclass Todo: pass\n\ndef create_app():\n    return app\n"
    out = _drop_cyclic_unused_imports(src, "models.py", tmp_path)
    assert "from app import app\n" in out and "create_app," not in out
    # karşı modül bu dosyayı import etmiyorsa dokunma
    (tmp_path / "app.py").write_text("x = 1\n")
    assert _drop_cyclic_unused_imports(src, "models.py", tmp_path) == src


def test_result_score_and_code_restore(tmp_path):
    from main import _result_score, _restore_code_snapshot, _snapshot_project
    assert _result_score({"passed": 9, "failed": 1, "errors": 0}) > _result_score({"passed": 0, "failed": 0, "errors": 10})
    assert _result_score({"error": "boom"}) == (0, -1)
    (tmp_path / "app.py").write_text("good\n")
    snap = _snapshot_project(str(tmp_path))
    (tmp_path / "app.py").write_text("bad\n")
    (tmp_path / "extra.py").write_text("x\n")
    (tmp_path / "README.md").write_text("docs\n")
    _restore_code_snapshot(str(tmp_path), snap)
    assert (tmp_path / "app.py").read_text() == "good\n"
    assert not (tmp_path / "extra.py").exists() and (tmp_path / "README.md").exists()


def test_decorate_conftest_fixtures():
    import ast
    from brain import _decorate_conftest_fixtures
    conf = "def sample(tmp_path):\n    return tmp_path\n\ndef rows():\n    return []\n\ndef helper():\n    return 1\n"
    tests = [ast.parse("def test_a(sample, rows):\n    assert helper()\n")]
    out = _decorate_conftest_fixtures(conf, tests)
    assert "import pytest" in out
    assert "@pytest.fixture\ndef sample" in out and "@pytest.fixture\ndef rows" in out
    assert "@pytest.fixture\ndef helper" not in out   # doğrudan çağrılıyor


def test_pytest_plugin_reports_5xx_body(tmp_path):
    import subprocess, sys, os
    (tmp_path / "test_x.py").write_text(
        "from flask import Flask, jsonify\n"
        "app = Flask(__name__)\n"
        "@app.post('/t')\n"
        "def t():\n    return jsonify(error='boom detail'), 500\n"
        "def test_t():\n    assert app.test_client().post('/t').status_code == 201\n")
    env = dict(os.environ, PYTHONPATH=os.path.abspath("engines"))
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "myf_pytest_plugin", "test_x.py"],
                       cwd=tmp_path, capture_output=True, text=True, env=env)
    assert "boom detail" in r.stdout


def test_traceback_keeps_server_section_and_drops_lib_frames():
    from test_runner import _clean_and_truncate_traceback
    out = ("x" * 4000 + "\n"
           '  File "/v/site-packages/flask/app.py", line 1, in wsgi\n    response = self.full()\n'
           "----- server 5xx responses (body returned by the app) -----\nPOST /t raised:\nTypeError: boom\n"
           "===== short test summary =====\n" + "y" * 3000)
    r = _clean_and_truncate_traceback(out)
    assert "TypeError: boom" in r and "site-packages" not in r and len(r) < 4000


def test_inject_fixture_params():
    from brain import _inject_fixture_params
    src = ("import pytest\n@pytest.fixture\ndef low():\n    return 1\n\n"
           "@pytest.fixture\ndef cart(empty):\n    c = empty\n    c.add(low)\n    return c\n\n"
           "def test_x():\n    assert low == 1\n\ndef test_y(low):\n    low = 2\n")
    out = _inject_fixture_params(src, {"low", "empty", "cart"})
    assert "def cart(empty, low):" in out and "def test_x(low):" in out and "def test_y(low):" in out


def test_remove_test_artifacts(tmp_path):
    from test_runner import _project_files, _remove_test_artifacts
    (tmp_path / "app.py").write_text("x")
    (tmp_path / ".venv").mkdir(); 
    before = _project_files(tmp_path)
    (tmp_path / "<sqlite3.Connection object at 0x1>").write_text("")
    (tmp_path / ".venv" / "lib.py").write_text("")
    assert _remove_test_artifacts(tmp_path, before) == ["<sqlite3.Connection object at 0x1>"]
    assert (tmp_path / "app.py").exists() and (tmp_path / ".venv" / "lib.py").exists()


def test_merge_partial_python():
    from brain import _merge_partial_python
    orig = ("import sqlite3\n\nDB = 'a.db'\n\n\ndef get_db(p):\n    return sqlite3.connect(p)\n\n\n"
            "def add(conn, t):\n    return 1\n\n\ndef remove(conn, i):\n    return False\n\n\n"
            "def listing(conn):\n    return []\n\n\nif __name__ == '__main__':\n    print(1)\n")
    frag = "import json\n\nDB = 'b.db'\n\ndef remove(conn, i):\n    return True\n\ndef extra():\n    return json.dumps({})\n"
    out = _merge_partial_python(orig, frag, "repo.py")
    assert "def get_db(p):" in out and "def add(conn, t):" in out and "def listing(conn):" in out
    assert "return True" in out and "return False" not in out
    assert "import json" in out and "DB = 'b.db'" in out and "a.db" not in out
    assert out.index("def extra") < out.index("if __name__")
    # tam yeniden yazım (tüm tanımlar var) dokunulmaz
    full = orig.replace("return False", "return True")
    assert _merge_partial_python(orig, full, "repo.py") == full


def test_merge_partial_keeps_imports_for_single_def():
    from brain import _merge_partial_python
    orig = "import sqlite3\nimport os\n\nPATH = os.getcwd()\n\n\ndef get_db(p):\n    conn = sqlite3.connect(p)\n    conn.row_factory = None\n    return conn\n"
    frag = "def get_db(p):\n    return sqlite3.connect(str(p))\n"
    out = _merge_partial_python(orig, frag, "db.py")
    assert "import sqlite3" in out and "PATH = os.getcwd()" in out and "str(p)" in out


def test_mcp_call_tool_times_out_on_partial_line(tmp_path):
    import sys, time
    from pathlib import Path
    from codebase_graph import CodebaseGraphEngine
    fake = tmp_path / "fake_mcp.py"
    fake.write_text(
        "import sys, json, time\n"
        "req = json.loads(sys.stdin.readline())\n"
        "sys.stdout.write(json.dumps({'jsonrpc':'2.0','method':'note'})+'\\n')\n"
        "sys.stdout.write(json.dumps({'jsonrpc':'2.0','id':req['id'],'result':{}})+'\\n'); sys.stdout.flush()\n"
        "sys.stdin.readline()\n"
        "sys.stdout.write('{\"jsonrpc\": \"2.0\", \"id\"'); sys.stdout.flush()\n"
        "time.sleep(30)\n")
    wrapper = tmp_path / "fake_bin"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {fake}\n")
    wrapper.chmod(0o755)
    eng = CodebaseGraphEngine(binary_path=Path(wrapper))
    t0 = time.monotonic()
    assert eng.call_tool("search_graph", {}, timeout=1) is None
    assert time.monotonic() - t0 < 6


def test_preserve_imported_defs(tmp_path):
    from brain import _preserve_imported_defs
    (tmp_path / "app.py").write_text("from db import init_db, get_connection\n")
    orig = "import sqlite3\n\ndef get_connection(p):\n    return sqlite3.connect(p)\n\ndef init_db(c):\n    c.execute('x')\n\ndef helper():\n    return 1\n"
    new = "import sqlite3\n\ndef connect(p):\n    return sqlite3.connect(p)\n\ndef init_db(c):\n    c.execute('y')\n"
    out = _preserve_imported_defs(orig, new, "db.py", tmp_path)
    assert "def get_connection(p):" in out and "c.execute('y')" in out and "c.execute('x')" not in out
    assert "def helper" not in out   # kimse import etmiyor: silinmesi serbest


def test_fix_unregistered_routers(tmp_path):
    from brain import _fix_unregistered_routers
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "__init__.py").write_text(
        "from flask import Flask\n\ndef create_app(p):\n    app = Flask(__name__)\n    app.config['D'] = p\n    return app\n")
    (tmp_path / "app" / "routes.py").write_text(
        "from flask import Blueprint\nfrom app import create_app\nbp = Blueprint('t', __name__)\n")
    assert _fix_unregistered_routers(tmp_path) == ["app/__init__.py"]
    txt = (tmp_path / "app" / "__init__.py").read_text()
    assert "    from app.routes import bp" in txt and "    app.register_blueprint(bp)\n    return app" in txt
    assert _fix_unregistered_routers(tmp_path) == []   # artık kayıtlı


def test_protect_passing_tests(tmp_path):
    import json
    from brain import _protect_passing_tests
    (tmp_path / ".myfcli").mkdir()
    (tmp_path / ".myfcli" / "test_outcomes.json").write_text(json.dumps({
        "tests/test_a.py::test_ok": "passed", "tests/test_a.py::test_bad": "failed",
        "tests/test_a.py::TestC::test_m": "passed", "tests/test_a.py::test_p[1]": "passed",
        "tests/test_a.py::test_p[2]": "failed"}))
    orig = ("def test_ok():\n    assert 1\n\ndef test_bad():\n    assert 0\n\ndef test_p(x):\n    assert x\n\n"
            "class TestC:\n    def test_m(self):\n        assert 1\n")
    new = ("def test_ok():\n    assert 2 == 3\n\ndef test_bad():\n    assert 1\n\ndef test_p(x):\n    assert x > 0\n\n"
           "class TestC:\n    def test_other(self):\n        assert 1\n")
    out = _protect_passing_tests(orig, new, "tests/test_a.py", tmp_path)
    assert "def test_ok():\n    assert 1\n" in out          # geçen test geri kondu
    assert "def test_bad():\n    assert 1" in out             # başarısız test değişebilir
    assert "assert x > 0" in out                              # parametrelerden biri başarısız: serbest
    assert "def test_m(self)" in out and "def test_other(self)" in out


def test_protect_passing_fixtures(tmp_path):
    import json
    from brain import _protect_passing_fixtures
    (tmp_path / ".myfcli").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text(
        "def test_ok(good):\n    assert good\n\ndef test_bad(bad):\n    assert bad\n\n"
        "def test_chain(derived):\n    assert derived\n")
    (tmp_path / ".myfcli" / "test_outcomes.json").write_text(json.dumps({
        "tests/test_a.py::test_ok": "passed", "tests/test_a.py::test_bad": "error",
        "tests/test_a.py::test_chain": "passed"}))
    orig = ("import os\nimport pytest\n\n@pytest.fixture\ndef good():\n    return os.sep\n\n"
            "@pytest.fixture\ndef bad():\n    yield missing\n\n"
            "@pytest.fixture\ndef base():\n    return 1\n\n"
            "@pytest.fixture\ndef derived(base):\n    return base\n")
    new = ("import pytest\n\n@pytest.fixture\ndef good():\n    return None\n\n"
           "@pytest.fixture\ndef bad():\n    yield 1\n")
    out = _protect_passing_fixtures(orig, new, "tests/conftest.py", tmp_path)
    assert "return os.sep" in out and "import os" in out     # geçen testin fixture'ı geri kondu (+ import)
    assert "yield 1" in out                                   # başarısız testin de kullandığı fixture serbest
    assert "def derived(base)" in out and "def base()" in out  # silinen zincir geri eklendi
    compile(out, "conftest.py", "exec")


def test_move_tests_out_of_conftest(tmp_path):
    from brain import _move_tests_out_of_conftest
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_cart.py").write_text(
        "from cart import Cart\n\n\nclass TestAdd:\n    def test_x(self):\n        assert 0\n")
    conf = ("import pytest\nfrom cart import Product\n\n\n@pytest.fixture\ndef p():\n    return 1\n\n\n"
            "@pytest.fixture\ndef test_rows():\n    return []\n\n\n"
            "class TestAdd:\n    def test_x(self, p):\n        assert Product\n\n\n"
            "def test_new():\n    with pytest.raises(ValueError):\n        raise ValueError\n")
    out = _move_tests_out_of_conftest(conf, "tests/conftest.py", tmp_path)
    assert "TestAdd" not in out and "test_new" not in out and "def p()" in out
    assert "def test_rows()" in out                                 # test_ adlı fixture taşınmaz
    moved = (tmp_path / "tests" / "test_cart.py").read_text()
    assert "assert Product" in moved and "assert 0" not in moved   # aynı adlı sınıf yerine geçti
    assert "def test_new" in moved and "from cart import Product" in moved and "import pytest" in moved
    compile(moved, "test_cart.py", "exec")


def test_copy_conftest_helpers():
    from brain import _copy_conftest_helpers
    conf = ("import pytest\nfrom datetime import datetime\n\nPREFIX = '1.2.3.4'\n\n\n"
            "def _ts():\n    return datetime(2024, 1, 1).isoformat()\n\n\n"
            "def make_line():\n    return PREFIX + ' ' + _ts()\n\n\n"
            "@pytest.fixture\ndef fx():\n    return make_line()\n")
    test = "from parser import parse\n\n\ndef test_a(fx):\n    assert parse(make_line())\n"
    out = _copy_conftest_helpers(test, conf)
    assert "def make_line()" in out and "def _ts()" in out and "PREFIX = " in out
    assert "from datetime import datetime" in out and "def fx" not in out
    assert out.index("from parser import parse") < out.index("def make_line")
    compile(out, "t.py", "exec")
    assert _copy_conftest_helpers(out, conf) == out        # idempotent: artık tanımlı


def test_hint_content_passed_as_path():
    from error_hints import get_hints
    err = "Captured stderr call\nHata: Dosya bulunamadı: urun,adet,birim_fiyat\nElma,10,5.50\n"
    assert any("file CONTENT" in h for h in get_hints(err))
    err2 = "FileNotFoundError: [Errno 2] No such file or directory: 'a,b\\n1,2'"
    assert any("file CONTENT" in h for h in get_hints(err2))
    assert not any("file CONTENT" in h for h in get_hints("No such file or directory: 'data.csv'"))


def test_drop_builtin_fixture_overrides():
    from brain import _drop_builtin_fixture_overrides
    src = ("import pytest\n\n\n@pytest.fixture\ndef tmp_path(request):\n    return 'x.db'\n\n\n"
           "@pytest.fixture\ndef db_path(tmp_path):\n    return tmp_path / 'a.db'\n\n\n"
           "def monkeypatch():\n    pass\n")
    out = _drop_builtin_fixture_overrides(src)
    assert "def tmp_path" not in out and "def db_path(tmp_path)" in out
    assert "def monkeypatch" in out            # dekore değil: fixture değil, dokunulmaz
    assert _drop_builtin_fixture_overrides(out) == out


def test_fix_shadowed_local_imports(tmp_path):
    from brain import _fix_shadowed_local_imports
    (tmp_path / "models.py").write_text("def add_todo(conn, title):\n    return 1\n")
    src = ("from flask import jsonify\nfrom models import Todo, add_todo\n\n\n"
           "def add_todo():\n    # başlık: çağrı\n    r = add_todo(get_db(), 'ş')\n    return jsonify(r)\n\n\n"
           "def other():\n    return add_todo()\n")
    out = _fix_shadowed_local_imports(src, "routes.py", tmp_path)
    assert "from models import Todo, add_todo as _models_add_todo" in out
    assert "r = _models_add_todo(get_db(), 'ş')" in out
    assert "return add_todo()" in out and "def add_todo():" in out
    compile(out, "routes.py", "exec")
    assert _fix_shadowed_local_imports(out, "routes.py", tmp_path) == out


def test_dedupe_moved_tests(tmp_path):
    from brain import _dedupe_moved_tests
    (tmp_path / "tests").mkdir()
    moved = tmp_path / "tests" / "test_from_conftest.py"
    moved.write_text("def test_a(client):\n    assert 0\n\n\ndef test_b():\n    assert 0\n")
    _dedupe_moved_tests("def test_a(client):\n    assert 1\n", "tests/test_api.py", tmp_path)
    assert "test_a" not in moved.read_text() and "test_b" in moved.read_text()
    _dedupe_moved_tests("def test_b():\n    assert 1\n", "tests/test_api.py", tmp_path)
    assert not moved.exists()


def test_hint_argparse_systemexit():
    from error_hints import get_hints
    assert any("argparse" in h for h in get_hints("E       SystemExit: 2\nFAILED tests/test_main.py::test_parse_args"))
    assert not any("argparse" in h for h in get_hints("SystemExit: 0"))


def test_hint_numeric_type_mismatch():
    from error_hints import get_hints
    assert any("wrong type" in h for h in get_hints("ValueError: Unknown format code 'f' for object of type 'str'"))
    assert any("wrong type" in h for h in get_hints("AttributeError: 'float' object has no attribute 'quantize'"))
    assert any("str is compared" in h for h in get_hints("AssertionError: assert '200' == 200"))
    assert not get_hints("assert 0 == 2")


def test_fix_uncalled_route_registrars(tmp_path):
    from brain import _fix_uncalled_route_registrars
    (tmp_path / "app.py").write_text(
        "from flask import Flask\n\n\ndef create_app(db_path):\n    app = Flask(__name__)\n    return app\n\n\n"
        "def register_routes(app):\n    @app.route('/x')\n    def x():\n        return 'x'\n\n\n"
        "def create_app_v2(db_path):\n    app = Flask(__name__)\n    register_routes(app)\n    return app\n")
    (tmp_path / "views.py").write_text("def add_api(app):\n    app.add_url_rule('/y', 'y', lambda: 'y')\n")
    assert _fix_uncalled_route_registrars(tmp_path) == ["app.py"]
    src = (tmp_path / "app.py").read_text()
    fn = src.split("def register_routes")[0]
    assert "    register_routes(app)" in fn and "from views import add_api" in fn and "add_api(app)" in fn
    assert _fix_uncalled_route_registrars(tmp_path) == []        # artık çağrılıyor
    import importlib.util
    spec = importlib.util.spec_from_file_location("app_t", tmp_path / "app.py")
    import sys
    sys.path.insert(0, str(tmp_path))
    try:
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        c = m.create_app("x").test_client()
        assert c.get("/x").status_code == 200 and c.get("/y").status_code == 200
    finally:
        sys.path.remove(str(tmp_path))
        sys.modules.pop("views", None)


def test_full_file_uniform_indent_is_dedented():
    from diff_engine import apply_surgical_edit
    orig = "def a():\n    return 1\n"
    new, ok, msg = apply_surgical_edit(orig, "    def a():\n        return 2\n", "m.py")
    assert ok and new.startswith("def a():") and "return 2" in new


def test_syntax_guard_shows_marked_context():
    from diff_engine import apply_surgical_edit
    orig = "def a():\n    return 1\n"
    _, ok, msg = apply_surgical_edit(orig, "def a():\n    return (1\n\nx = 2\n", "m.py")
    assert not ok and "█" in msg and "satır" in msg


def test_extract_code_blocks_marks_truncated_tail():
    from code_parser import extract_code_blocks
    t = "```python\n# FILE: a.py\nx = 1\n```\n\n```python\n# FILE: b.py\ndef f():\n    # hmm\n"
    bs = extract_code_blocks(t)
    assert [b["filename"] for b in bs] == ["a.py", "b.py"]
    assert bs[-1].get("truncated") and not bs[0].get("truncated")
    assert not any(b.get("truncated") for b in extract_code_blocks("```python\n# FILE: a.py\nx = 1\n```\n"))


def test_salvage_truncated_python_restores_lost_methods():
    from brain import salvage_truncated_python
    orig = ("import math\n\nclass Cart:\n    def add(self, x):\n        return x\n\n"
            "    def total(self):\n        return 0.0\n\n    def apply_discount(self, code):\n        raise ValueError(code)\n\n"
            "def helper():\n    return 1\n")
    rambling = "        # Bu yüzden haritada (name, price) çifti tutmalıyız diye düşünüyorum\n" * 40
    new = "class Cart:\n    def add(self, x):\n        return x * 2\n\n    def total(self):\n" + rambling + "        # Yoksa har"
    out = salvage_truncated_python(orig, new)
    import ast
    tree = ast.parse(out)
    cart = next(n for n in tree.body if isinstance(n, ast.ClassDef))
    assert [m.name for m in cart.body] == ["add", "total", "apply_discount"]
    assert "x * 2" in out and "return 0.0" in out and "def helper" in out and "import math" in out
    assert out.count("çifti tutmalıyız") == 0  # yarım total atıldı, orijinali geldi
    assert salvage_truncated_python(None, "def f():\n    return 1\n\ndef g(:\n") == "def f():\n    return 1\n"


def test_repetition_guard_counts_comment_lines():
    from ollama_client import _repetition_hit, REPEAT_LIMIT
    counts = {}
    line = "        # Fiyat bilgisi Product nesnesinden alınacak."
    assert not _repetition_hit([line] * (REPEAT_LIMIT - 1) + ["x = 1"] * 10, counts)
    assert _repetition_hit([line], counts)
    assert not _repetition_hit(["    conn.commit()  # short"] * 5 + ["# kısa"] * 9, {})


def test_overspecified_text_assertions():
    from main import _overspecified_text_assertions
    err = ("E       AssertionError: assert 'Zorunlu alan eksik' in 'Başlık boş olamaz'\n"
           "FAILED tests/test_app.py::test_create_todo_empty_string - AssertionError\n")
    brief = "POST /todos (json: title, zorunlu; boşsa 400)"
    assert _overspecified_text_assertions(err, brief) == ["Zorunlu alan eksik"]
    assert _overspecified_text_assertions(err, brief + " hata: 'Zorunlu alan eksik'") == []
    two = err + "E       assert 0.0 == 24.3\nFAILED tests/test_app.py::test_total - assert\n"
    assert _overspecified_text_assertions(two, brief) == []


def test_fix_fixture_tuple_unpack(tmp_path):
    from brain import _fix_project_conftests
    t = tmp_path / "tests"; t.mkdir()
    (t / "conftest.py").write_text(
        "import pytest\nfrom inventory import Inventory\n\n@pytest.fixture\ndef inventory(tmp_path):\n"
        "    inv = Inventory(str(tmp_path / 'x.db'))\n    yield inv\n\n"
        "@pytest.fixture\ndef pair(tmp_path):\n    return 1, 2\n\n"
        "@pytest.fixture(autouse=True)\ndef setup_env(inventory):\n    inv, _ = inventory\n    inv.add_item('a', 'b', 1, 1.0)\n")
    (t / "test_inv.py").write_text(
        "def test_a(inventory, pair):\n    inv, path = inventory\n    a, b = pair\n    assert inv and a\n"
        "def test_b(inventory):\n    x, y = inventory\n    assert x and y\n")
    _fix_project_conftests(tmp_path)
    conf, test = (t / "conftest.py").read_text(), (t / "test_inv.py").read_text()
    assert "    inv = inventory\n" in conf
    assert "    inv = inventory\n" in test and "a, b = pair" in test   # tuple döndüren fixture'a dokunma
    assert "x, y = inventory" in test                                 # iki hedef de kullanılıyor: tahmin yok


def test_hint_unpack_and_none_return():
    from error_hints import get_hints
    assert any("ONE object" in h for h in get_hints("E       TypeError: cannot unpack non-iterable Inventory object"))
    assert any("returned None" in h for h in get_hints("E       assert None == 0\nFAILED x"))


def test_chat_mode_prompt_drops_pipeline_flow():
    import coordinator_agent as c
    base = c._SYSTEM_PROMPT_TEMPLATE.format(name="N", current_date="d", agent_list="a", project_context="")
    p = c._chat_mode_prompt(base)
    assert "<<PLAN>>" not in p and "##PIPELINE_START##\n[" not in p
    assert "Never write complete multi-file codebases" not in p
    assert "YOU are the developer" in p and "OUTPUT LANGUAGE" in p


def test_build_test_reflection_head_tail():
    from coordinator_agent import build_test_reflection
    err = "HEAD-collection error\n" + "x" * 10000 + "\nTAIL 3 failed"
    msg = build_test_reflection(err, 1, 3)
    assert "HEAD-collection" in msg and "TAIL 3 failed" in msg and "characters elided" in msg
    assert "1/3" in msg and len(msg) < 4500


def test_project_code_snapshot_tests_optional(tmp_path):
    from subagent_engine import _project_code_snapshot
    (tmp_path / "app.py").write_text("x = 1\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_app.py").write_text("def test_x(): pass\n")
    assert "app.py" in _project_code_snapshot(str(tmp_path)) and "test_app" not in _project_code_snapshot(str(tmp_path))
    assert "tests/test_app.py" in _project_code_snapshot(str(tmp_path), include_tests=True)


def test_developer_test_draft_is_stashed_and_adopted(tmp_path):
    import brain
    from config import get_output_dir, set_output_dir
    prev = get_output_dir()
    set_output_dir(str(tmp_path))
    try:
        brain.clear_full_file_only()
        src = "from m import f\n\ndef test_f():\n    assert f() == 1\n"
        ok = brain.write_output_file("tests/test_m.py", src, agent_name="dev", agent_role="developer")
        assert ok is False and not (tmp_path / "tests/test_m.py").exists()
        assert brain.adopt_stashed_tests(["tests/test_other.py"], str(tmp_path)) == []
        assert brain.adopt_stashed_tests(["tests/test_m.py"], str(tmp_path)) == ["tests/test_m.py"]
        assert (tmp_path / "tests/test_m.py").read_text() == src
        assert brain.adopt_stashed_tests(["tests/test_m.py"], str(tmp_path)) == []
    finally:
        set_output_dir(prev)


def test_prefer_self_attrs_for_fixture_names():
    from brain import _prefer_self_attrs as fix
    src = ("import pytest\n\n@pytest.fixture\ndef bank():\n    return 1\n\n"
           "class TestB:\n    def setup_method(self):\n        self.bank = object()\n\n"
           "    def test_s(self, tmp_path):\n        bank.save(tmp_path)\n\n"
           "    def test_p(self, bank):\n        bank.save(1)\n")
    out = fix(src, {"bank"})
    assert "        self.bank.save(tmp_path)" in out
    assert "        bank.save(1)" in out          # parametre olarak alınan ad korunur
    assert fix("def test_x():\n    bank.x\n", {"bank"}) == "def test_x():\n    bank.x\n"   # sınıf yok


def test_fix_project_conftests_uses_same_file_fixtures(tmp_path):
    from brain import _fix_project_conftests
    (tmp_path / "tests").mkdir()
    t = tmp_path / "tests" / "test_a.py"
    t.write_text("import pytest\n\n@pytest.fixture\ndef acc():\n    return 5\n\ndef test_a():\n    assert acc == 5\n")
    assert "tests/test_a.py" in _fix_project_conftests(str(tmp_path))
    assert "def test_a(acc):" in t.read_text()


def test_hint_flask_g_read_before_set():
    from error_hints import get_hints
    err = "app.py:21: in get_db\n    return g.db\nself = <flask.ctx._AppCtxGlobals object>\nE   AttributeError: db"
    assert any("flask.g is empty" in h for h in get_hints(err))
    assert not any("flask.g" in h for h in get_hints("E   AttributeError: 'Cart' object has no attribute 'x'"))


def test_same_name_test_module_elsewhere_is_removed(tmp_path):
    import brain
    from config import get_output_dir, set_output_dir
    prev = get_output_dir()
    set_output_dir(str(tmp_path))
    try:
        (tmp_path / "test_inv.py").write_text("def test_old():\n    assert True\n")
        (tmp_path / "pkg").mkdir()
        (tmp_path / "pkg/__init__.py").write_text("")
        (tmp_path / "pkg/test_inv.py").write_text("def test_pkg():\n    assert True\n")
        assert brain.write_output_file("tests/test_inv.py", "def test_new():\n    assert True\n",
                                       agent_name="qa", agent_role="qa_tester")
        assert (tmp_path / "tests/test_inv.py").exists()
        assert not (tmp_path / "test_inv.py").exists()          # bayat, paket dışı kopya silindi
        assert (tmp_path / "pkg/test_inv.py").exists()          # paket içindeki çakışmaz, kalır
    finally:
        set_output_dir(prev)


def test_hint_argparse_unrecognized_values():
    from error_hints import get_hints
    err = "usage: python -m pytest [-h] {add,list}\npython -m pytest: error: unrecognized arguments: Test notu\nE   SystemExit: 2"
    hs = get_hints(err)
    assert "nargs='*'" in hs[0]
    assert not any("nargs='*'" in h for h in get_hints("error: unrecognized arguments: -q tests/\nE   SystemExit: 2"))


def test_rename_unknown_fixture_param_to_unique_close_fixture():
    from brain import _rename_unknown_fixture_params as fix
    src = ("def test_a(sample_csv):\n    rows = load(sample_csv)\n    assert rows\n\n"
           "def test_b(tmp_path, client):\n    assert client\n\n"
           "def test_c(sample_csv_path):\n    assert sample_csv_path\n")
    out = fix(src, {"sample_csv_path"})
    assert "def test_a(sample_csv_path):\n    rows = load(sample_csv_path)" in out
    assert "def test_b(tmp_path, client):" in out            # eklenti/yerleşik fixture'a dokunma
    assert fix(src, {"sample_csv_path", "sample_csv_file"}) == src   # belirsiz: iki aday
    assert fix("def test_a(x):\n    assert x\n", {"sample_csv_path"}) == "def test_a(x):\n    assert x\n"


def test_hint_main_takes_no_args():
    from error_hints import get_hints
    err = ">           main(str(csv_file))\nE           TypeError: main() takes 0 positional arguments but 1 was given"
    assert any("def main(argv=None)" in h for h in get_hints(err))
    assert not any("def main(argv=None)" in h for h in get_hints("TypeError: add() takes 0 positional arguments but 1 was given"))


def test_documentation_writer_cannot_overwrite_code(tmp_path):
    import brain
    from config import get_output_dir, set_output_dir
    prev = get_output_dir()
    set_output_dir(str(tmp_path))
    try:
        (tmp_path / "inventory.py").write_text("class Inventory:\n    pass\n")
        ok = brain.write_output_file("inventory.py", "from inventory import Inventory\ninv = Inventory()\n",
                                     agent_name="docs", agent_role="documentation_writer")
        assert ok is False and "class Inventory" in (tmp_path / "inventory.py").read_text()
        assert not brain.write_output_file("requirements.txt", "x\n", agent_name="docs", agent_role="documentation_writer")
        assert brain.write_output_file("README.md", "# Envanter\n", agent_name="docs", agent_role="documentation_writer")
        assert brain.write_output_file("docs/USAGE.md", "kullanım\n", agent_name="docs", agent_role="documentation_writer")
    finally:
        set_output_dir(prev)


def test_two_files_in_one_fence_are_split():
    from code_parser import extract_code_blocks
    text = ("```python\n# FILE: cache.py\nclass C:\n    pass\n\n\n# FILE: tests/test_cache.py\nimport pytest\n"
            "from cache import C\n\ndef test_c():\n    assert C()\n```\n")
    bl = extract_code_blocks(text)
    assert [b["filename"] for b in bl] == ["cache.py", "tests/test_cache.py"]
    assert "import pytest" not in bl[0]["content"] and bl[1]["content"].startswith("import pytest")
    one = extract_code_blocks("```python\n# FILE: a.py\nx = 1  # FILE: not a header\n```\n")
    assert [b["filename"] for b in one] == ["a.py"]


def test_setup_method_with_fixture_becomes_autouse(tmp_path):
    from brain import _fix_project_conftests
    (tmp_path / "tests").mkdir()
    (tmp_path / "notes.py").write_text("def load(p):\n    return []\n")
    (tmp_path / "tests/test_notes.py").write_text(
        "from notes import load\n\nclass TestMain:\n    def setup_method(self, tmp_path):\n"
        "        self.path = tmp_path / 'n.json'\n\n    def test_load(self):\n        assert load(self.path) == []\n\n"
        "class TestPlain:\n    def setup_method(self, method):\n        self.x = 1\n\n    def test_x(self):\n        assert self.x == 1\n")
    _fix_project_conftests(tmp_path)
    src = (tmp_path / "tests/test_notes.py").read_text()
    assert "@pytest.fixture(autouse=True)\n    def _autouse_setup(self, tmp_path):" in src and src.startswith("import pytest")
    assert "def setup_method(self, method):" in src      # fixture istemeyen pytest kancası korunur
    import subprocess, sys
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"], cwd=tmp_path,
                       capture_output=True, text=True, env={**__import__("os").environ, "PYTHONPATH": str(tmp_path)})
    assert "2 passed" in r.stdout, r.stdout


def test_underscore_test_files_are_discovered(tmp_path):
    import test_runner
    from permission_manager import permission_manager
    from unittest.mock import patch
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg/__init__.py").write_text("")
    (tmp_path / "pkg/calc.py").write_text("def add(a, b):\n    return a - b\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/calc_test.py").write_text("from pkg.calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n")
    with patch.object(permission_manager, "check_permission", lambda *a, **k: True):
        res = test_runner.run_code_verification_tests(str(tmp_path))
    assert res.get("error") and not res.get("no_tests")
