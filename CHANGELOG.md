# 📝 Değişiklik Günlüğü (CHANGELOG)

Bu projedeki tüm önemli değişiklikler, yeni özellikler, mimari refactoringler ve hata düzeltmeleri bu dosyada belgelenmektedir.

Format standardı: [Keep a Changelog](https://keepachangelog.com/tr/1.0.0/)

## [v3.20.0] - 2026-09-27

### ⚡ Laya System 1 Karar ve Refleks Motoru Entegrasyonu, Zengin Repomap AST ve Kusursuz Test Motoru

- **Laya System 1 Karar ve Refleks Motoru (`agent_system/engines/laya_engine.py`):**
  - Ultra-hızlı (~30ms) çıkarım sağlayan `laya` karar modeli entegre edildi.
  - Ajanlar arası durum sınıflandırma, kısır döngü kırma (loop-breaker) ve acil durum yönlendirmeleri için yerel System 1 refleksi sağlandı.
  - Model yerel depolama desteği kazandı: `llama_server/models/laya` dizinindeki yerel ağırlıklar (`model.safetensors`, `rl_agent_config.json`) otomatik olarak tespit edilip internet bağımlılığı olmadan 100% offline çalıştırılıyor.
- **Zengin AST Repomap & Model Alan Çıkarımı (`agent_system/engines/codebase_graph.py`):**
  - AST ayrıştırıcısı `ast.AnnAssign` (dataclass/tür tanımlı alanlar) ve `ast.Assign` (SQLAlchemy / standart sınıf nitelikleri) desteğiyle donatıldı.
  - Repomap özetinde `ast_map`, MCP grafiğinin en başına yerleştirilerek LLM prompt karakter sınırları (2000-2500 karakter) nedeniyle sınıf alanlarının ve metot imzalarının budanması engellendi.
  - `User(password_hash=...)` vb. veritabanı sözleşmeleri QA test mühendisleri tarafından sıfır hatayla algılanabilir hale getirildi.
- **Kusursuz Pytest Koleksiyonu & Modül İsim Çakışması Önleme (`agent_system/engines/test_runner.py`):**
  - `rglob("test_*.py")` ve `rglob("*.py")` aramalarında `.myfcli`, `.venv`, `.git` ve `__pycache__` gibi gizli dizinler tamamen hariç tutuldu.
  - Pytest çalıştırılırken test dosyaları modül gövdesine (`stem`) göre tekilleştirildi; böylece aynı isme sahip dosyaların Pytest'te ölümcül `import file mismatch` hatasına yol açması engellendi.
  - `pytest -o pythonpath=.` argümanı ve kök dizin ortam değişkenleri doğrudan çalıştırıcıya enjekte edildi.
- **Ajan Rol Şablonları & Flask App Context / Factory Standardı (`agent_system/agents/role_templates.json`):**
  - Developer ve QA şablonlarından yanıltıcı `.myfcli/temp_codes/` ibareleri kaldırıldı; tüm testlerin kesinlikle `tests/` dizininde üretilmesi kurala bağlandı.
  - Flask-SQLAlchemy projeleri için QA testlerinde `@pytest.fixture` ile `with app.app_context(): yield client/app` kalıbı zorunlu kılındı (`RuntimeError: Working outside of application context` hatası sıfırlandı).
  - Developer ajanına `def create_app(config=None):` factory imzasını destekleme ve servislerde `from app.db import db` import etme kuralı eklendi.
- **Web UI & CLI Senkronizasyonu (`web_ui`):**
  - `pipelineRunnerPython.ts` içerisindeki `PipelineStepEvent` tip dışa aktarımı düzeltildi.
  - Web UI sürümü `3.0.0`'a yükseltildi ve `PY_BACKEND_URL` entegrasyonu tamamlandı.

## [v3.19.0] - 2026-09-21

### 🏷️ Akıllı Oturum İsimlendirme, Geçmiş Zenginleştirme ve Pipeline QA / Test Doğrulama Yönlendirmesi

- **İlk İstekten Otomatik Akıllı Başlık ve Slug Çıkarımı (`agent_system/core/session_manager.py`):**
  - `extract_smart_title_and_slug`: Kullanıcının doğal dil promptundaki tırnak içi ifadeler, proje kalıpları (`"... uygulaması geliştir"`, `"... servisi yap"`, `"... botu yaz"`) veya ilk anlamlı satırdan gereksiz selamlama ve dolgu kelimeleri temizlenerek şık bir başlık ve klasör slug'ı üretilir.
  - `Session.set_title(title, slug=None)`: Boş veya `yeni_proje` şablonundaki klasör adı anında yeni proje adıyla atomik olarak yeniden adlandırılır (`rename`).
- **Geçmiş Oturum Listesinin Otomatik Zenginleştirilmesi (`list_all_sessions`):**
  - Başlığı `Yeni Oturum` veya `yeni_proje` olan eski oturumlar ve legacy klasörler; `session.json` içindeki ilk kullanıcı isteği, `package.json` (`"name"`), `README.md` (ilk `# Başlık`) ve `.agent_brain.md` taranarak otomatik olarak gerçek proje adıyla listelenir ve `session.json` güncellenir.
- **Pipeline Girişinde Akıllı Başlık Güncelleme (`agent_system/chat.py`):**
  - Pipeline başlangıcında PM ve koordinatörün oluşturduğu proje brief'i üzerinden daha rafine bir başlık belirlenir ve `[Enter = Varsayilan: ...]` önerisi doğru proje klasörünü sunar.
- **Sohbette Canlı Test & Pipeline QA Adımına Yönlendirme:**
  - Kullanıcı sohbet esnasında "çalışıp çalışmadığını kontrol et", "test et", "hata var mı", "durum ne" yazdığında veya `/test`, `/verify` komutunu kullandığında:
    - Aktif dizinde çalıştırılabilir kod olup olmadığı denetlenir; boş klasörlerde açıklayıcı yönlendirme yapılır.
    - Çalıştırılabilir kod varsa `run_code_verification_tests` ile fiziksel testler koşulur.
    - Sistem **Pipeline Modunda (Sequential)** ise `main.py` içindeki `start_from_role="qa_tester"` özelliği devreye girerek doğrudan QA Test Mühendisi (ve gerekirse Onarım / Reviewer) adımını başlatır.

## [v3.18.0] - 2026-09-21

### 🎯 Proje Türüne Göre Akıllı Test Başlatıcı (Language-Aware Test Runner), Pytest Hata Önleme ve Mimari Yol Normalizasyonu

- **Çok Dilli Test Dağıtıcısı & Önceliği (`agent_system/engines/test_runner.py`):**
  - Proje kökünde `package.json`, `tsconfig.json` veya `src/**/*.{ts,tsx,js,jsx}`, `App.tsx` olduğunda Node/TypeScript motoru (`run_node_ts_tests`) kesin öncelikle çalıştırılacak şekilde yapılandırıldı.
  - Proje içi gizli ve geçici dizinler (`.myfcli/temp_codes`, `.venv`, `node_modules` vb.) filtrelenerek sahte Python dosyası tespiti ve TypeScript/React projelerinde `pytest`'in yanlışlıkla devreye girmesi engellendi.
  - **Pytest Çıkış Kodu 5 (`NO_TESTS_COLLECTED`) Tuzağı Giderildi:** Pytest test dosyası bulamadığında standart olarak 5 döndürür. Bu durum artık ölümcül hata sayılmıyor (`results["error"] = None`), sahte Micro-Fix / Onarım döngüleri tamamen sonlandırıldı.
- **Onarım ve Subagent Motorlarında Çok Dilli Doğrulama Entegrasyonu:**
  - `agent_system/engines/fix_engine.py`: Hardcoded `CodeVerifier.run_tests` çağrıları (Micro-Fix ve Deep Refactor aşamaları) çok dilli `run_code_verification_tests` ile değiştirildi.
  - `agent_system/engines/subagent_engine.py`: Dinamik subagent görev sonu doğrulamaları (`_verify_and_repair_output`) `run_code_verification_tests` ile güncellendi.
- **QA / Test Mühendisi Sistem Promptu Düzeltmesi (`agent_system/agents/role_templates.json`):**
  - Prompttaki hardcoded Python test kodu yazma zorlaması kaldırıldı (`# FILE: .myfcli/temp_codes/test_xxx.py`).
  - QA ajanına projenin birincil diline (TypeScript/JavaScript için Jest/Vitest, Python için Pytest, Rust için Cargo test, Go için Go test) uygun yerel test senaryoları üretmesi kuralı verildi.
- **Mimarideki Hayali Kök Dizin Öneki Normalizasyonu (`agent_system/main.py`):**
  - Mimarın proje adını kök klasör olarak planladığı durumlarda (`zikir-uygulamasi/src/...`), diskteki gerçek göreli yollarla (`src/...`) eşleşmesini sağlayan `pf_sub` normalizasyonu eklendi.
  - Bu sayede dosyaları diskte var olduğu halde eksik sanıp DEV ajanının 4 tur fazladan çalışması ve süreyi 30+ dakika uzatması engellendi.

## [v3.17.0] - 2026-09-20

### ⚡ Canlı Streaming (stream=True), Yerel Model Tespiti ve llama.cpp Ayarları

- **Gerçek Zamanlı Canlı Streaming & Token/Hız Sayacı (`agent_system/llm/llm_client.py`):**
  - `call_llm` fonksiyonuna `stream=True` desteği entegre edildi.
  - İlk token (TTFT - Time To First Token) geldiği andan itibaren terminalde tek satırda anlık güncellenen (`\r`) canlı token sayacı ve hız göstergesi eklendi: `[INFO] ⚡ Yerel model üretiyor: {token} token ({tok_s} tok/s - {elapsed}s)...`
  - İstek tamamlandığında özet çıktı basılır: `[INFO] ⚡ Yanıt alındı: {token} token ({elapsed}s — {tok_s} tok/s)`.
  - Ollama REST istemcisi (`call_ollama_chat`) için `on_token` callback'i bağlanarak aynı canlı sayaç aktifleştirildi.
  - Streaming desteklemeyen sağlayıcılar için otomatik senkron (non-streaming) geri dönüş (fallback) mekanizması eklendi.
- **Akıllı Yerel / Bulut Sağlayıcı Tespiti (`is_local_endpoint` & `ColdStartWatcher`):**
  - `localhost`, `127.0.0.1`, `8080`, `11434`, `1234` veya `llama_cpp`, `ollama`, `lm_studio` sağlayıcıları için `is_local_endpoint` tespiti eklendi.
  - Yerel modellerde yanıltıcı olan "Bulut sağlayıcı kuyruğu yoğun" ve "Cold-Start" mesajları kaldırıldı; yerine prompt prefill (`🧠 Yerel model promptu işliyor...`) ve üretim durum bildirimleri getirildi.
  - `ColdStartWatcher` içinde TTFT (ilk token) bekleme süreci şeffaf biçimde kapsandı.
- **Web UI Durum Mesajları İyileştirmesi (`web_ui/src/app/api/chat/route.ts`):**
  - Web sohbet arayüzündeki `coldStartTimer`'a yerel sağlayıcı kontrolü eklenerek, yerel modeller için doğru durum bildirimleri (`Yerel model promptu işliyor`, `Yerel model yanıtı hazırlıyor`) sağlandı.
- **llama.cpp Sunucu Yönetimi & Git Entegrasyonu (`llama_server/`):**
  - Donanım profiline (AMD Ryzen 7 8845HS + NVIDIA RTX 4070 8GB VRAM) göre optimize edilmiş başlatma ve durdurma betikleri (`llama_server_baslat.sh`, `llama_server_durdur.sh`, Windows `.bat` dosyaları, DeepSeek indirme betiği ve detaylı `README.md`) Git reposuna dahil edildi.
  - Gigabaytlarca yer kaplayan `.gguf` model ağırlıklarının Git'e girmesi engellenirken (`.gitignore`), repo klonlandığında tek komutla yerel AI sunucusunun ayağa kaldırılabilmesi sağlandı.

## [v3.16.0] - 2026-09-20

### 🛡️ Kısır Döngü Kırıcı (Hard Loop Breaker), Expo/Metro Canlı Sunucu Algılama & CLI Sanal Ortam Düzeltmesi

- **Sert Döngü Kırıcı (Hard Loop Breaker) (`web_ui/src/app/api/chat/route.ts`):**
  - Modelin aynı araç ve parametre kombinasyonunu art arda çağırması durumunda, 2. tekrarda araç çalıştırması engellenerek otonom döngü fiziksel olarak kırıldı (`break`).
  - İlk tekrarda modele Türkçe sonuç üretmesi için zorunlu uyarı yönergesi enjekte edildi.
- **Expo, React Native ve Vite Canlı Sunucu Tespiti (`web_ui/src/lib/terminalManager.ts`):**
  - `expo start`, `npx expo start`, `react-native start`, `vite` komutları için dev server regex'i genişletildi.
  - Metro Bundler hazır sinyalleri (`Metro is running`, `Logs for your project will appear`, `Waiting on exp://`, vb.) algılandığında portu kilitlemeden test sürecini başarıyla sonlandıran otomatik mekanizma devreye alındı.
- **Akıllı Alt Proje Dosya Yönlendiricisi (`web_ui/src/app/api/chat/route.ts`):**
  - Scaffolding komutları (örn. `npx create-expo-app <proje>`) ile açılan alt klasörlerdeki `package.json` yapısı otomatik algılanarak, modelin ürettiği `App.tsx` ve `src/...` kodlarının kök yerine doğru alt proje klasörüne kaydedilmesi sağlandı.
- **Tüm İç Pipeline & Hata Onarım Motorlarının İngilizceye Taşınması (`agent_system`):**
  - `agents.py`: `_context_label()` ve `_task_hint()` etiket ve talimatları İngilizceye uyarlandı.
  - `fix_engine.py`: `MicroFixEngine` ve `EscalationEngine` cerrahi onarım promptları İngilizceye çevrildi.
  - `subagent_engine.py`: Lider Orkestratör planlama ve retry promptları İngilizceye çevrildi.
  - `profiling_engine.py`: `StuckLoopDetector.HINTS` 4 aşamalı döngü kırma stratejileri İngilizceye taşındı.
  - `context_budgeter.py`: `[SUMMARIZED CONVERSATION HISTORY]` başlığı uyarlandı ve 74/74 pytest testi başarıyla geçti.
- **CLI Sanal Ortam (.venv) ve litellm Bağımlılık İyileştirmesi (`chat.py`, `main.py`, `launch.sh`):**
  - Taşınan dizinler için `.venv` yolları onarıldı; `chat.py` ve `main.py` içerisine `.venv/lib/python*/site-packages` otomatik keşif mekanizması eklendi.
  - `launch.sh` doğrudan `.venv/bin/python3` üzerinden çalışacak şekilde kilitlendi.

## [v3.15.0] - 2026-09-20

### 🌐 Sistem Promptlarının İngilizceye Taşınması & İki Dilli Mimari (Türkçe Çıktı Kuralı)

- **LLM Sistem Promptları ve Kural Setleri İngilizceye Çevrildi (`coordinator.ts`, `coordinator_agent.py`):**
  - Qwen2.5-Coder ve benzeri modellerin kural takibini, bağlam verimliliğini ve araç çağırma hassasiyetini artırmak amacıyla tüm sistem promptu kuralları, şablonlar ve mod tanımları İngilizceye taşındı.
- **Zorunlu Türkçe Kullanıcı İletişim Kuralı (OUTPUT LANGUAGE):**
  - Tüm sistem promptlarına ve döngü rehberlerine `"Always communicate with the user, explain your steps, and write all chat messages and summaries in fluent Turkish (Türkçe). Keep all code, variable names, comments inside code files, and tool call JSON in English."` kuralı entegre edildi.
- **Eklenti ve Araç Açıklamaları İngilizceye Güncellendi (`web_ui/src/lib/plugins/`):**
  - `pluginManager.ts` araç çağırma kuralları ve örnekleri ile birlikte 8 yerleşik eklentinin (`gitPlugin`, `fsPlugin`, `codebasePlugin`, `codebaseMemoryPlugin`, `webPlugin`, `terminalPlugin`, `patchPlugin`, `testRunnerPlugin`) sistem katkıları, araç ve parametre açıklamaları ile çıktı formatları İngilizceye dönüştürüldü.
- **Hafıza ve Arama Formatlayıcıları (`codebaseMap.ts`, `webSearch.ts`):**
  - `formatMapForLLM` ve `formatSearchResultsForLLM` çıktı başlıkları ve boş dizin uyarıları İngilizceye taşındı.
- **Ajan Döngü Kırıcıları ve Rehberlik Mesajları (`route.ts`):**
  - Döngü uyarıları, adım limiti yönlendirmeleri ve boş dizin tespit yönergeleri İngilizce talimat / Türkçe kullanıcı yanıtı formatına uyarlandı.
- **Python Alt Ajan ve Sıralı Pipeline Rol Şablonları (`subagent_engine.py`, `role_templates.json`):**
  - `researcher`, `architect`, `developer`, `debugger`, `tester`, `product_manager`, `software_architect`, `qa_tester`, `reviewer`, `security_auditor`, `documentation_writer`, `devops_engineer`, `optimizer` rol promptları İngilizceye çevrildi.

## [v3.14.0] - 2026-09-20

### 🛡️ Web Sunucusu Güvenliği, Çoklu İstek Desteği & Web UI Tip İyileştirmeleri

- **Path Traversal / Keyfi Dosya Okuma Açığı Kapatıldı (`web_server.py`):**
  - `/api/file-content` uç noktasında mutlak yol (`/etc/passwd`) veya `../` parametreleri ile proje dizini dışına çıkılması engellendi; birleşik yol `resolve()` edilerek proje sınırları doğrulanır, ihlal durumunda `403 Forbidden` döner.
- **Eşzamanlı İstek & Donma Koruması (`ThreadingHTTPServer` & `_coordinator_lock`):**
  - Tek iş parçacıklı `HTTPServer` yerine `ThreadingHTTPServer`'a geçildi; `/api/chat` streaming yanıtı sürerken durum çubuğu ve dosya listesi isteklerinin kilitlenmesi önlendi. Paylaşılan koordinatör nesnesine eşzamanlı erişim thread kilidi ile korundu.
- **Hata Yanıtlarında JSON Güvenliği (`/api/settings`):**
  - Exception mesajlarının düz string interpolasyonu yerine `json.dumps()` ile serileştirilmesi sağlanarak bozuk JSON üretimi engellendi.
- **Çalışma Modunun LLM Sistem Promptuna Entegrasyonu (`coordinator.ts`):**
  - Ayarlar panelinde seçilen çalışma modunun (`sequential`, `subagent`, `interactive`) `buildAgentListBlock` aracılığıyla sistem promptuna dinamik olarak enjekte edilmesi sağlandı; model hangi modda çalıştığını doğrudan bilir.
- **TypeScript Tip Güvenliği & React Kuralları (`web_ui`):**
  - `ProviderConfig` ve `ModelOption` arayüzlerine `available_models` ve `context_window` alanları eklenerek `tsc --noEmit` sıfır hatayla derlendi.
  - `ThinkBlock.tsx` içerisindeki saf olmayan `Date.now()` çağrısı `useRef(0)` ile güvenli hale getirildi.
  - `coordinator.ts` içindeki kullanılmayan eski onay kelime listeleri temizlendi.

## [v3.13.0] - 2026-09-18

### 🤖 Yeni Yerel GGUF Modelleri & llama.cpp Entegrasyonu

#### Yeni Modeller (`llama_server/models/`)
- **Qwen2.5-Coder-7B-Instruct-abliterated-Q5_K_M** (5.1 GB) — Yüksek kaliteli Q5_K_M kuantizasyonu ile sansürsüz kodlama modeli
- **Qwen2.5-Coder-14B-Instruct-abliterated-IQ3_M** (6.5 GB) — Büyük 14B sansürsüz kodlama modeli, IQ3_M kuantizasyonu
- **Huihui-Qwen3.8-27B-abliterated-UD-DW-Q4_K_M** (15.4 GB) — En güçlü lokal model, 27B sansürsüz, UD-DW serisinden

#### `llama_server_baslat.sh` — İnteraktif Model Seçim Menüsü
- `models/` klasöründeki tüm `.gguf` dosyaları otomatik taranarak numaralı liste halinde sunulur
- Her model için boyut ve açıklama bilgisi gösterilir
- **Otomatik context window ayarı:** 27B modeller için `CTX=16384` (VRAM koruması), diğerleri için `CTX=32768`
- Tek model varsa otomatik seçilir; argümanla isim bazlı arama (`bash llama_server_baslat.sh 14b`) korundu
- `[0]` seçeneği ile HuggingFace'ten canlı indirme desteği eklendi

#### Web UI — `llama.cpp` Provider Dinamik Model Listesi
- `get_available_models("llama_cpp")` artık `providers_config.json`'daki `available_models` bölümünü okuyarak model adı, boyut ve açıklamayla birlikte dropdown'a sunar
- Config boşsa `llama_server/models/` klasörünü fiziksel olarak tarayarak GGUF dosyalarını listeler (fallback)

#### CLI — `llama_cpp` Provider Model Listesi
- `/provider` komutuyla `llama.cpp` seçildiğinde artık 6 model listelenir
- `list_provider_models()` fonksiyonundan `"default"` gibi meta key'ler filtrelendi

#### `providers_config.json` — `llama_cpp` Güncellendi
- `default_context_window`: `8192` → `32768`
- `available_models` bölümü eklendi: her model için `size`, `context_window`, `description` alanları
- `model_context_windows` tüm 6 modelle güncellendi

## [v3.12.0] - 2026-09-18

### ⚡ F5 ve Yenilemede Kesintisiz Arka Plan Süreci (SessionExecutionManager) & Canlı Re-Attach
- **Arka Planda Kesintisiz Yürütme (`SessionExecutionManager`):**
  - Tarayıcıda F5'e basıldığında veya sekme yenilendiğinde HTTP bağlantısının kopması (`req.signal.abort`) artık sunucudaki LLM ve araç döngüsünü durdurmaz.
  - `sessionExecutionManager` singleton mimarisi devreye alındı; LLM çıkarımları, düşünce adımları, dosya yazımları ve araç çalıştırmaları sunucu tarafında bağımsız bir arka plan süreci olarak akışına devam eder.
- **Canlı Yeniden Bağlanma (Live Re-Attach) & SSE Olay Tamponu (Event Buffer):**
  - Sunucuda üretilen tüm SSE olayları (`content`, `thinking`, `status`, `activity`, `file_changes`, `terminal_task` vb.) oturum bazlı tamponlanır.
  - Sayfa yenilendiğinde veya oturuma geri dönüldüğünde istemci `GET /api/chat?sessionId=...&action=status` ile canlı süreci algılar ve `action=attach` ile canlı akışa kaldığı yerden bağlanır; kayıp olmadan canlı yanıt akmaya devam eder.
- **Gerçek Zamanlı Adım Kalıcılığı (`persistTurn`):**
  - Çok adımlı araç döngüsünde her araç çağrısının hemen ardından oturum geçmişi diske (`data/sessions/<id>.json`) anlık kaydedilir; elektrik kesilse veya sekme kapansa dahi ara adımlar korunur.
- **Kazara Yenileme Koruması (`beforeunload` Tarayıcı Uyarısı):**
  - Canlı akış sürerken veya çalışan terminal görevleri varken kullanıcının yanlışlıkla sayfayı yenilemesini veya sekmeyi kapatmasını önleyen tarayıcı onay diyaloğu eklendi.

### 🐛 Maximum Update Depth Exceeded (Sonsuz Re-Render Döngüsü) Düzeltmesi
- **Hook Referans Kararlılığı (`useCoordinatorChat`):**
  - `options` parametresi `optionsRef` ile sarmalanarak `attachToLiveSession`, `sendMessage` ve `loadHistory` fonksiyonlarının her render'da yeniden üretilip bağımlılık zincirini tetiklemesi önlendi.
- **Tekil İlk Yükleme Koruması (`page.tsx`):**
  - `chatOptions` nesnesi `useMemo` ile stabilize edildi; başlangıç ayar ve oturum geri yükleme `useEffect`'i `initialLoadDone` bayrağı ile tek sefere kilitlendi.
- **Ayarlar Modalı Koruması (`SettingsModal.tsx`):**
  - Modal kapalıyken arka plandaki ayar değişikliklerinin `setDraft` tetikleyerek React render sınırını aşması (`if (!open) return`) engellendi.

### 🛡️ Terminal Sekmesi Kapatma Kalıcılığı & Çalışan İşlem Uyarı Modalı
- **Kapatılan Sekmelerin Yeniden Açılması Sorunu Giderildi:**
  - `removeTerminalTask` çalıştırıldığında görevin yalnızca yerel React state'ten değil, `sessionStore.current` içindeki tüm oturum önbelleklerinden ve sunucu tarafındaki `TerminalManager` görev havuzundan temizlenmesi sağlandı.
  - `dismissedTaskIds` listesi `localStorage` (`myf_dismissed_terminal_tasks`) üzerinde kalıcı kılındı; sayfa yenilense veya canlı SSE akışı sürse dahi kapatılan görevlerin tekrar açılması engellendi.
  - `TerminalManager` singleton örneği (`globalThis.terminalManager`) modül yeniden yüklemelerinde sıfırlanmayacak şekilde korundu.
  - ANSI renk kodları (`stripAnsi`) temizlenerek port tespitinin kusursuz çalışması sağlandı; bir görev silindiğinde o porta bağlı arka plan süreçleri ve dev sunucuları anında temizlenir.
- **Çalışan İşlem Kapatma Uyarı Modalı (`TerminalPanel.tsx`):**
  - Aktif çalışan bir terminal görevi (`status === "running"`) kapatılmak istendiğinde kazara veri/işlem kaybını önlemek için onay diyaloğu eklendi.
  - Kullanıcıya işlemin sonlandırılacağı ve portun serbest bırakılacağı açıkça bildirilir; "İşlemi Sonlandır ve Kapat" veya "Vazgeç" seçenekleri sunulur.

### 🧪 Kokpit Geliştirme Ortamı İzolasyonu (Turbopack & Dev Server Sızıntı Koruması)
- **Alt Projelere `TURBOPACK` ve `__NEXT_DEV_SERVER` Sızıntısı Engellendi:**
  - Web UI (Kokpit) Next.js geliştirme modunda çalışırken `process.env` üzerinde oluşan `TURBOPACK`, `__NEXT_DEV_SERVER`, `NEXT_RUNTIME` ve `NEXT_PRIVATE_*` ortam değişkenlerinin alt projelerdeki shell/terminal komutlarına (`childEnv`) sızması engellendi.
  - Alt projelerdeki `npm run build` komutlarının çakışma yaşamadan tamamen saf ve bağımsız bir ortamda derlenmesi sağlandı.

## [v3.11.0] - 2026-09-18

### 🛑 Terminal Görev Sekmelerinin Kesin Kapatılması & Portların Serbest Bırakılması
- **Kapatılan Sekmelerin Geri Gelmesi Engellendi:**
  - Kapatılan (`X`) veya silinen terminal görevlerinin periyodik arka plan taraması (`scanRunningDevServers`) sebebiyle hemen tekrar ekrana gelmesi sorunu kökten giderildi.
  - `dismissedTaskIds`, `dismissedPids` ve `dismissedPorts` dışlama setleri oluşturularak arka plan taramalarının kapatılan görevleri diriltmesi engellendi.
  - `useCoordinatorChat.ts` içerisine `dismissedTaskIdsRef` eklenerek yerel React state ile backend anket senkronizasyonu arasındaki yarış durumları (race-condition) önlendi.
- **Port ve Süreç Ağacı Temizliği (`fuser` & Recursive `pgrep`):**
  - Görev sonlandırıldığında veya sekme silindiğinde dinleyen portlar `fuser -k -9 <port>/tcp` ile anında serbest bırakılır.
  - `killProcessTree` fonksiyonu özyinelemeli `pgrep -P` ile alt süreçleri (Next.js, Vite, npm, node worker'ları) hiyerarşik olarak toplayıp SIGKILL fallback ile temizler; askıda kalan zombi süreç ve sonsuz döngü hissi tamamen ortadan kaldırıldı.

### 📜 Akıllı Otomatik Kaydırma & Yüzen "Yeni İleti ↓" Butonu
- **Zorunlu Aşağı Çekme (Aggressive Auto-Scroll) Kaldırıldı:**
  - Mesaj akarken veya düşünce adımları üretilirken kullanıcının yukarı kaydırıp önceki düşünceleri/kodları okumasını engelleyen agresif otomatik kaydırma iptal edildi.
  - Mesaj konteyneri kaydırma konumu dinamik takip edilir; kullanıcı en alttan yukarıdaysa ekran konumu sabit kalır.
- **Yüzen "Yeni İleti ↓" Butonu:**
  - Kullanıcı yukarıdayken yeni bir yanıt veya akış geldiğinde mesaj alanının üzerinde dikkat çekici ve şık bir **"Yeni İleti ↓"** butonu (animasyonlu) belirir.
  - Kullanıcı sadece geçmişi incelerken ise **"Aşağı Kaydır ↓"** butonu sunulur.
  - Butona tıklandığında veya kullanıcı yeni bir mesaj gönderdiğinde akıcı bir şekilde en alta inilir.

### 🤝 Nezaket / Teşekkür ("eyw", "sağol", "teşekkürler") Algılama & Sıfır Araç Döngüsü
- **Kısa Devre Nezaket Yanıtı (`preEvaluateUserInput`):**
  - Kullanıcı "eyw", "eyvallah", "teşekkürler", "sağol", "eline sağlık", "harika", "tamamdır" gibi teşekkür veya memnuniyet iletisi yazdığında ajanın gereksiz yere 14 adımlık test/derleme (`npm run build`, `npm run dev`) döngüsüne girmesi engellendi.
  - Konuşma durumuna göre sıfır gecikmeyle ve token harcamadan projenin hazır olduğunu teyit eden nezaket cevabı dönülür.
- **Koordinatör Sistem Promptu Kuralı (Kural 8):**
  - Hem Web UI (`coordinator.ts`) hem de Python CLI (`coordinator_agent.py`) sistem promptlarına teşekkür/onay durumlarında tekrar derleme veya dosya okuma araçlarını çağırmama kuralı eklendi.

## [v3.10.0] - 2026-09-18

### 🧠 Çok Aşamalı Düşünme Pencereleri ("Düşünce 1, 2, 3...") & Evrensel Sağlayıcı Uyumluluğu
- **Adımlı ve Ayrık Düşünme Blokları:**
  - Çok turlu araç döngüsünde (`MAX_TOOL_ITERATIONS`) her akıl yürütme aşaması artık tek bir kutuya yığılmak yerine sırasıyla numaralandırılmış bağımsız paneller halinde sunulur (`Düşünce 1`, `Düşünce 2`, `Düşünce 3`...).
  - Sürekli aynı düşünme kutusuna metin ekleme (birikme) sorunu giderildi; her düşünce bloğu ilgili araç çağrısının ve eyleminin hemen öncesinde kronolojik olarak gösterilir.
  - Canlı düşünme esnasında `Düşünce 1 düşünüyor... (2.1s)` sayacı ve son satır önizlemesi her blok için bağımsız çalışır; tamamlandığında satır ve süre bilgisi kilitlenir.
  - Her düşünce kartı birbirinden bağımsız açılıp kapatılabilir (`İncele` / `Gizle`) ve kendi paneline özel `Kopyala` butonuna sahiptir.
- **Sıfır Hata & Evrensel Sağlayıcı (Universal Provider) Desteği:**
  - Ollama (DeepSeek-R1, Qwen reasoning vb.), DeepSeek API, OpenAI (o1/o3), OpenRouter, Moonshot (Kimi), Anthropic ve yerel llama.cpp modelleriyle tam uyumlu.
  - Akıl yürütme (reasoning) yeteneği olmayan modeller (GPT-4o, Claude 3.5 Sonnet standart, Llama 3) kullanıldığında sistem hiçbir hata vermez; düşünme blokları oluşturulmadan standart metin ve araç akışı pürüzsüz çalışır.
  - Ollama stream katmanına inline `<think>` fallback ayrıştırıcısı eklendi.
- **Geçmiş Arındırma (Context Sanitization):**
  - Çok adımlı döngüde LLM'e geri beslenen asistan geçmişinden `<think>` blokları arındırıldı (`cleanTurnForLlm`). Modelin geçmiş düşünceleri görerek kilitlenmesi veya token israfı yapması engellendi.
  - Oturum kaydedilirken (`history`) ve oturum tekrar yüklendiğinde düşünce bloklarının kronolojik sırası eksiksiz korunur.

### 🖥️ Canlı Terminal: Açık Dev Sunucularını Devralma & Süreç Ağacı Sonlandırma
- **Arka Plandaki Dev Sunucularının Otomatik Keşfi (Orphan Adoption):**
  - Linux `ss -tlpn` socket denetimiyle sistemde arka planda açık kalmış veya web UI dışından başlatılmış dev sunucuları (`npm run dev`, `vite`, `python -m http.server`) taranır; ilgili portlar (örn: 3000, 3001, 3002) otomatik olarak terminal yöneticisine devralınarak bağlanır.
- **Kapsamlı Süreç Ağacı Sonlandırma (`killProcessTree`):**
  - Next.js ve Vite gibi alt süreç (worker thread/subprocess) doğuran dev sunucularını `pkill -P` ve `SIGTERM` / `SIGKILL` ile hiyerarşik olarak temizleyen mekanizma eklendi; portların askıda kalması ve zombi süreçler tamamen engellendi.
- **Terminal Yönetim UI & Sekme Kapatma:**
  - Terminal paneline çalışan komutları tek tıkla sonlandıran **"Durdur"** butonu ve sekmeleri kapatma (**"X"**) butonu eklendi.
  - Yeni REST API endpoint'leri: `/api/terminal/tasks`, `/api/terminal/tasks/[id]`, `/api/terminal/tasks/[id]/kill`.

### 🛡️ Göz Yormayan Sabit Canlı Port Rozeti (Titreşim ve Yanıp Sönme Kaldırıldı)
- **Sadeleştirilmiş Arayüz (Minimal UI):**
  - Mesaj kutusunun üzerinde sürekli yanıp sönen (`animate-ping`) genel işlem çubuğu kaldırıldı.
  - Yalnızca aktif dinleyen portlar olduğunda zarif ve titreşimsiz sabit bir **"Canlı Port: :3000 [X]"** göstergesi sunuldu.
  - Port rozeti üzerinden çalışan dev server tek tıkla durdurulabilir veya tarayıcıda doğrudan açılabilir.
  - `useCoordinatorChat` anket mekanizması optimize edildi, gereksiz React yeniden render'ları engellendi.

## [v3.9.0] - 2026-09-17

### 📦 NPM & PyPI Registry Doğrulama & Squat Filtresi (0.0.3 Sürüm Fixi)
- **Akıllı Paket Normalizasyonu:**
  - `nextjs`, `next.js` → `next`; `reactjs` → `react`; `vuejs` → `vue`; `tailwind` → `tailwindcss`; `sveltekit` → `@sveltejs/kit`; `nestjs` → `@nestjs/core`; `expressjs` → `express`; `angularjs` → `@angular/core` eşleştirmeleri eklendi.
  - NPM kayıt defterinde 12 yıl önce terk edilmiş `nextjs: 0.0.3` gibi sahte/kukla paketlerin DuckDuckGo arama sonuçlarında ve registry sorgularında gerçek Next.js (v16.3.5) yerine geçmesi engellendi (`_SQUAT_URL_PATTERN` ve `SQUAT_URL_REGEX`).
  - Hem Python (`reach_engine.py`) hem de Web UI (`webSearch.ts`) arama katmanlarında tam paket alias haritası ve PyPI (`fastapi`, `pydantic` vb.) desteği sağlandı.

### 🛡️ Ajan Döngüsü, Port İzolasyonu & Halüsinasyon Önleme
- **14 Adımlı Ajan Kapasitesi:** `MAX_TOOL_ITERATIONS` sınırı 8'den **14'e** çıkarıldı; ajanın proje dosyalarını incelerken yarı yolda kalması önlendi.
- **Tarafsız Sentez ve Halüsinasyon Yasağı:** Limit dolduğunda modeli zorla *"hata ara ve açıkla"* moduna sokan dil kaldırıldı; derleme/test başarılıysa projenin çalıştığını açıkça bildirme ve hayali hata uydurmama kuralı getirildi.
- **Bağlam ve Port İzolasyonu:** Web UI'ın 3111 portunun `child_process.spawn` ile alt projelere sızması (`delete childEnv.PORT`) engellendi; `hayditest` gibi projelerin varsayılan 3000 portunda temiz açılması sağlandı.
- **Dev Server Yaşam Döngüsü:** `terminalPlugin.ts` dev server doğrulandığında açık ve net mesaj dönecek şekilde güncellendi; sistem promptuna `timeout` gerekmediği bilgisi eklendi.
- **Akıllı Test Stratejisi:** Projedeki tüm dosyaları tek tek okumak yerine doğrudan derleme/test (`npm run build`) önceliği sistem promptuna kural olarak yerleştirildi.
- **Dengeli Ayraç JSON Ayrıştırıcı:** `extractBalancedJsonObjects` ile iç içe JSON araç çağrıları ve parametreler kırpılmadan tam olarak ayıklanır.

## [v3.8.0] - 2026-09-17

### 🌐 Agent-Reach Hibrit Platform Entegrasyonu
- **Panniantong/Agent-Reach Çekirdeği:**
  - Jina Reader ve DuckDuckGo tabanlı arama motoruna GitHub (`gh`), YouTube (`yt-dlp`), V2EX, RSS/Atom, Reddit ve Twitter kanalları entegre edildi (`reach_engine.py`).
  - Akıllı yönlendirici (`reach_engine.search`) URL veya anahtar kelimeye göre uygun kanalı otomatik devreye sokar; araç veya oturum eksikliğinde sessizce DDG/Jina fallback yapar.
  - CLI arayüzüne `/reach github`, `/reach youtube`, `/reach v2ex`, `/reach rss`, `/reach status` alt komutları eklendi.
  - Bağımlılıklar güncellendi (`requirements.txt`), `reach_setup.py` otomatik kurulum komutu eklendi.

### ⏱️ Evrensel Cold-Start & Bulut Gecikme İzleyicisi (Cold-Start Guardian)
- **Web UI Canlı Durum Rozeti:**
  - Modelden ilk token gelene kadar geçen sürede dinamik durum ve sayaç gösterimi sağlandı (`⏳ Sağlayıcıya bağlanıldı (6s)...`, `🚀 Model uyandırılıyor / Cold-Start bekleniyor (14s)...`).
  - İlk token (düşünce veya içerik) geldiğinde durum göstergesi anında temizlenir.
- **CLI Terminal Bildirimi:**
  - Python tarafına `ColdStartWatcher` bağlam yöneticisi entegre edildi (`llm_client.py`, `coordinator_agent.py`); 4 saniyeyi aşan API çağrılarında canlı bekleme ve tamamlama bilgisi basılır.

### 🛡️ Katı Bulut API & Akıl Yürütme (Reasoning) Uyumluluğu
- **Kimi-K3 / OpenAI o1 Uyumluluğu:**
  - OpenAI uyumlu çağrılardaki (`llmClient.ts`) sabit `repeat_penalty`, `presence_penalty` ve `frequency_penalty` parametreleri kaldırıldı.
  - Kimi-K3 gibi modellerin `presence_penalty is immutable and must be 0` hatasıyla çağrıyı 400 Bad Request ile reddetmesi engellendi.
  - Katı REST API'lerin hata vermesini önlemek için `top_k` parametresi isteğe bağlı hale getirildi.

### ⚡ Web UI Canlı Akış (Streaming) & Kod İyileştirmeleri
- **React State Referans Senkronizasyonu (`useCoordinatorChat.ts`):**
  - Akış sırasında `last.content` doğrudan mutate edildiğinde React'in referans eşitliği (`Object.is`) nedeniyle ekranı güncellememesi ve "Working"de takılı kalması sorunu, mesaj dizisi ve nesneleri klonlanarak (`[...state.messages.map(m => ({ ...m }))]`) tamamen çözüldü.
  - `session_created` anında aktif oturum referansı hemen güncellenir hale getirildi.
- **Temiz Araç Çağrısı & HTML Ayrıştırma:**
  - `ToolCallBlock.tsx` içerisindeki JSON ayrıştırma hatası durumunda çalışan kırılgan regex blokları kaldırılarak temiz fallback sağlandı.
  - `chat/route.ts` içerisindeki inline HTML temizleme zinciri bağımsız `stripHtml()` fonksiyonuna taşındı.

## [v3.7.0] - 2026-09-14

### 🚀 Otonom Araç Döngüsü, Kısır Döngü Koruması & Nihai Sentez Ajanı
- **Tam Kod Dosyası İletimi (Truncation Fix):**
  - Dosya okuma (`read_file`) ve araç çıktı özetlerindeki 3.000 karakterlik yapay budama kaldırıldı; limit 18.000 karaktere (~800 satır) çıkarıldı.
  - Modelin dosya sonlarını (`interactive_menu`, `main`) görememesi nedeniyle girdiği tekrarlayan dosya okuma döngüsü (`infinite loop`) tamamen giderildi.
- **Kısır Döngü Tespiti (Stuck-Loop Detection):**
  - Model aynı aracı aynı parametrelerle üst üste 2'den fazla çağırdığında araya girilerek zorunlu uyarı enjekte edilir; modelin doğrudan kod üretimine ve çözüme geçmesi sağlanır.
- **Kesintisiz Nihai Sentez (Escalation / Final Synthesis):**
  - `MAX_TOOL_ITERATIONS` limitine ulaşıldığında sistemin sessizce durması engellendi.
  - Sınır tavanında otomatik olarak son bir özet turu (`final synthesis`) çalıştırılarak modelin tespit ettiği hataları, yaptığı düzeltmeleri ve nihai durumu kullanıcıya açıkça raporlaması sağlandı.
- **Parametre Esnekliği:**
  - `fsPlugin` (`read_file`, `write_file`) artık hem `filePath` hem `path` hem de `file` parametrelerini tam uyumlu olarak kabul eder.

### 🌐 SSE Canlı Akışı & Tamponlama İptali (Buffering Disabled)
- **Sıfır Gecikmeli Token Dağıtımı:**
  - `api/chat` ve `api/pipeline` SSE yanıt başlıklarına `Cache-Control: no-cache, no-transform` ve `X-Accel-Buffering: no` direktifleri eklendi.
  - Proxy, Node.js ve tarayıcı düzeyindeki paket biriktirme (buffering) kapatıldı; token'lar birikip toplu patlamak yerine kelime kelime akıcı şekilde arayüze yansıtılır.

### 🏷️ Anında Oturum Adlandırma (Instant Session Naming)
- **Dinamik Başlık Ataması:**
  - Sol menüden açılan boş `"Yeni Oturum"`lar için ilk kullanıcı mesajı girildiği anda ilk cümleden anında anlamlı başlık oluşturulup kaydedilir.
  - Yapay zeka ile 3-5 kelimelik özet başlık üretiminde token bütçesi (60 token) optimize edildi; oturumların "Yeni Oturum" olarak takılı kalması sorunu tamamen çözüldü.
  - `session_title_updated` SSE bildirimi akış başlar başlamaz tetiklenerek sol menü ve üst breadcrumb ile tam senkron hale getirildi.

## [v3.6.0] - 2026-09-03

### ⚡ llama.cpp Sıfır Gecikmeli Düşünme (Stream Thinking) & Canlı Akış Ayrıştırıcısı
- **Sıfır Gecikmeli Durum Makinesi (`createStreamThinkingParser`):**
  - `llama.cpp` ve yerel çıkarım motorlarının (GGUF) ham metin akışındaki `<think>`, `<thought>` ve `<|thought|>` etiketlerini canlı akış anında tampon gecikmesi olmadan ayrıştıran durum makinesi mimarisi geliştirildi (`llmClient.ts`).
  - Normal metinler sıfır karakter bekletmeyle doğrudan `content` olarak akıtılırken, düşünce blokları `thinking` tipiyle SSE üzerinden arayüze iletilir.
  - Açılış ve kapanış etiketleri metinden temizlenir; modelin asıl cevabına veya ekrana `<think>` kalıntıları sızmaz.
- **OpenAI Uyumlu Ayrı Düşünce Desteği (`delta.reasoning_content`):**
  - DeepSeek-R1, vLLM ve modern llama-server tarafından gönderilen `delta.reasoning_content` alanı doğrudan yakalanır; modelin asıl cevabı düşünce kilitlenmesinde kalmaz.
- **Durdurma (AbortSignal) Entegrasyonu:**
  - İstemciden "Durdur" butonuna basıldığında `callLlm` ve sunucu tarafı fetch işlemleri iptal edilir; donanım gereksiz çalışmaya devam etmez.

### 🧠 Ajan Döngüsü & Geçmiş Arındırma (Context Sanitization)
- **Geçmiş Kirliliğinin Önlenmesi:**
  - 8 tura kadar süren çok adımlı otonom araç döngüsünde (`chat/route.ts`), LLM'e geri beslenen asistan geçmişinden düşünce blokları arındırıldı. Yerel modellerin geçmiş düşünceleri görüp halüsinasyon döngüsüne girmesi engellendi.
- **Akıllı Araç Çağrısı Tespiti (`pluginManager.ts`):**
  - Araç çağrısı tespiti yalnızca saf yanıt metnine uygulanır hale getirildi.
  - `package.json` gibi sıradan JSON kod bloklarının yanlışlıkla araç sanılıp hata vermesi engellendi; sadece açık `tool_call` etiketli veya `tool` parametreli JSON blokları çalıştırılır.

### 🎨 Web UI & Kullanıcı Deneyimi (UX) İyileştirmeleri
- **Gelişmiş Düşünme Bloğu (`ThinkBlock.tsx`):**
  - Model düşünürken canlı geçen süre sayacı eklendi (`Düşünüyor... (2.4s)`).
  - Kapalıyken dahi anlık düşünce satırının canlı önizlemesi eklendi.
  - Düşünce sürecini tek tıkla panoya kopyalama butonu eklendi.
- **Tek Tıkla Hızlı Model Değiştirici (Quick Model Selector):**
  - Sohbet kutusunun altındaki model butonuna (`qwen3.5:9b ^`) tıklandığında açılan hızlı popover menü geliştirildi. Kullanıcı tüm Ayarlar modalını açmaya gerek kalmadan modeller arasında 1 tıkla anında geçiş yapabilir.
- **Oturum Geçmişi Yükleme Düzeltmesi (`page.tsx`):**
  - Oturumlar arası geçiş yapıldığında `thinking` bloklarının ve Git diff kartlarının kaybolması sorunu çözüldü.

### 🔧 Ayarlar & Sağlayıcı Senkronizasyon Düzeltmesi
- **Hayalet Model Seçimi (Phantom Selection) Giderildi (`SettingsModal.tsx`):**
  - Sağlayıcı değiştiğinde veya modeller yüklendiğinde, seçili model yeni sağlayıcının listesinde yoksa otomatik olarak ilk geçerli modele eşitlenmesi sağlandı.
  - `settings.json` ile `providers_config.json` çift taraflı senkronize edildi (`updateProviderModel`).
  - `chat/route.ts` içine sağlayıcı-model emniyet katmanı (`effectiveModel`) eklendi.
- **Pipeline Modelleri Aktifleştirildi (`pipelineRunner.ts`):**
  - Mimar aşamasında `planning_model`, geliştirici aşamasında `code_model` kullanımı bağlandı.

---

## [v3.5.0] - 2026-09-02

### ✨ Yeni Özellikler & Web UI Mimarisi
- **Next.js 16 & Turbopack Web UI Dashboard (`web_ui/`):**
  - Modern Next.js 16 App Router, TypeScript ve Tailwind CSS tabanlı zengin web kokpiti (`http://localhost:3111`).
  - Çok turlu (multi-turn) interaktif koordinatör sohbeti, oturum yönetimi (otomatik başlıklandırma), mesaj kopyalama, yeniden deneme (Retry) ve geri alma (Undo) aksiyonları.
- **Antigravity & Cursor Birebir Eylem Akışı (Chat Action Feed):**
  - **`Edited <badge> <file> +A -R`:** Dosya değişiklikleri kompakt dil rozetleriyle (`TS`, `⚛`, `PY`, `M+`, `JSON`) ve renkli `+28 -2` diff sayılarıyla listelenir; tıklandığında satır satır Git Diff açılır.
  - **`Explored N files ›`:** Dosya okuma ve sembol keşif adımları katlanabilir temiz satırlar olarak sunulur.
  - **`Ran <command> ⌄`:** Terminal komutları Antigravity konsol kutusu (`web_ui $ npm run build`) ve anlık çıktıyla birlikte gösterilir.
  - **Antigravity Alt Girdi Kutusu:** Yuvarlatılmış modern girdi kartı, `+` bağlam butonu, `<Provider> · <Model> ⌃` model seçici hapı, mikrofon ve Durdur (`■`) / Gönder (`↑`) kontrolleri.
- **Antigravity & Cursor Tarzı Canlı Terminal Paneli (`TerminalPanel.tsx` & `child_process.spawn`):**
  - Ekranın sağ tarafına ayrılmış gerçek zamanlı **Background Task Output** siyah konsol penceresi.
  - `runStreamingCommand` ile sürecin ürettiği her bayt/satır (`stdout/stderr`), SSE olayı `terminal_chunk` ile gecikmesiz olarak doğrudan terminal paneline akar.
  - Sohbet input alanı üstünde Antigravity tarzı `⟳ 1 task running: $ npm install [Terminali Aç ⌃]` dinamik durum çubuğu.
- **Çoklu ve İşlem Sonrası Düşünme Blokları (`ThinkBlock.tsx` — Multi-Think):**
  - Yapay zekanın tüm düşünme süreçleri tek bir üst kutuda toplanmak yerine, işlem öncesi ve işlem sonrasındaki her adım için kronolojik olarak bağımsız katlanabilir **`<ThinkBlock>`** kartları olarak gösterilir.
- **Çok Adımlı Otonom Ajan Döngüsü (Multi-Step Tool Loop):**
  - Koordinatör ardışık komutları (`npm install` ➔ `npm run build` ➔ testler ➔ dosya yazma) 8 adıma kadar duraksamadan otonom zincirleme çalıştırır.
- **Token Tasarruflu LLM Çıktı Beslemesi:**
  - Kullanıcı ekranına ve terminale ham çıktı eksiksiz ve canlı yansıtılırken, LLM promptuna gereksiz token israfını ve context starvation'ı önleyen akıllı özet (hata durumunda ise tam stack trace) beslenir.
- **Satır Satır Git Diff & Discard (Geri Al) Motoru (`diffHelper.ts` & `FileChangesBlock.tsx`):**
  - Yapay zekanın değiştirdiği dosyalarda satır satır renkli Git Diff (+ yeşil, - kırmızı) görünümü.
  - Dosya bazlı `[↩️ Geri Al]` ve toplu `[↩️ Tümünü Geri Al]` disk restorasyon endpoint'i (`/api/fs/restore`).
- **`curl` & Web İstekleri Hızlandırması & Anlık HTML Arındırma:**
  - `curl` veya web isteklerinin çıktıları sohbet balonunda yavaşça akıtılmak yerine, `child_process.spawn` ile doğrudan canlı terminal paneline anında basılır.
  - LLM promptuna beslenen HTML içerikleri script, stil ve SVG çöplerinden otomatik arındırılarak modelin gereksiz token harcamadan milisaniyeler içinde doğrudan düşünme ve kodlama adımına geçmesi sağlanır.
- **Kesintisiz Oturum Yönetimi & Arka Plan Akış Koruması (Non-Destructive Background Execution):**
  - Başka bir oturuma tıklandığında veya "+ Yeni Sohbet" butonuna basıldığında devam eden yapay zeka ve terminal işlemleri **asla durdurulmaz**, arka planda çalışmasını güvenle tamamlayıp kendi oturum dosyasına yazar.
  - Sadece kullanıcı kırmızı **"Durdur"** butonuna bastığında ilgili oturumun akışı iptal edilir.
  - Boş oturumların diski ve menüyü kirletmesini önleyen **Tembel Oturum (Lazy Session Creation)** yapısına geçildi; oturum dosyası yalnızca kullanıcı ilk mesajı gönderdiğinde dinamik olarak oluşturulur ve otomatik başlıklandırılır.
- **Modeli Bellekte (VRAM) Hazırda Tutma (Keep-Alive / Warmup Modu):**
  - Ayarlar menüsüne aç/kapat toggle'ı eklendi. Aktif edildiğinde model VRAM'den boşaltılmaz (`keep_alive: -1`), her prompt yazıldığında SSD'den yeniden yükleme beklemeden 0 saniyede anında yanıt verir.
- **Genişletilmiş Eklenti & Araç Mimarisi (Full Plugin Suite):**
  - `patchPlugin.ts`: Cerrahi Arama & Değiştirme (`search_and_replace`).
  - `testRunnerPlugin.ts`: Birim Test Koşucu & Sentaks Denetçisi (`run_unit_tests`).
  - `codebaseMemoryPlugin.ts`: Bilgi Grafiği & Sembol Arama (`search_symbols`, `get_architecture_summary`).
  - `data/plugins/`: Kullanıcı tanımlı özel eklenti klasörü ve `system-stats` performans izleyici örneği.
- **TypeScript Codebase Memory MCP Köprüsü (`codebaseMemoryClient.ts`):**
  - Python'da kullanılan `codebase-memory-mcp` (v0.10.8) ikili dosyası için saf TypeScript tabanlı JSON-RPC 2.0 stdio istemcisi geliştirildi.
  - `search_graph`, `trace_path`, `get_code_snippet` ve `get_architecture` araçları hem TypeScript web motorundan hem de CLI'dan doğrudan MCP sunucusuna bağlanarak çağrı zincirlerini ve bilgi grafiğini milisaniyeler içinde sorgular.
- **32K Context & 8K Token Optimizasyonu:**
  - Ollama ve uyumlu sağlayıcılarda bağlam penceresi 32.768'e (32k), maksimum üretim 8.192'ye çıkarıldı.

---

## [v3.4.1] - 2026-08-30

### 🚀 Geliştirmeler & Hata Düzeltmeleri
- **Codebase Memory Eşzamanlılık & İzolasyon (`CodebaseGraphEngine`):**
  - IDE ve CLI projesinin aynı anda `codebase-memory-mcp` servisini kullanabilmesi için runtime/cache izolasyonu (`CBM_RUNTIME_DIR`, `CBM_CACHE_DIR`) eklendi.
  - Timeout korumalı non-blocking stdio okuma (`_readline_with_timeout`), `RLock` deadlock önleme ve zarif yerel AST fallback entegre edildi.
- **Subagent Adım Başı Doğrulama & Rol Eşleme (`SubagentEngine`):**
  - Her ajan çıktısından hemen sonra kod doğrulama ve otomatik onarım (`_verify_and_fix`) altyapısı eklendi.
  - Lider ajanın dinamik rol isimleri için akıllı şablon eşleme (`_ROLE_ALIASES`) tanımlandı.
- **Test Doğrulama & Zaman Aşımı:**
  - `test_runner.py` içindeki bağımlılık yükleme zaman aşımı süresi 240 saniyeye çıkarıldı ve log toleransı artırıldı.
- **Model Yapılandırması:**
  - Tüm ajanlar, planlayıcı ve kodlama modelleri varsayılan olarak `ollama/qwen3.8:latest` (27B) olarak güncellendi.

---

## [v3.4.0] - 2026-08-30

### ✨ Yeni Özellikler & Güvenlik
- **Context Budgeter (`ContextBudgeter`):**
  - LLM bağlam penceresi ve token bütçesini dinamik olarak yöneten, gereksiz şişmeleri engelleyen ve bellek sınırlarını optimize eden yeni bütçeleme motoru eklendi (`agent_system/core/context_budgeter.py`).
- **Git Guard (`GitGuard`):**
  - Dosya yazma, çalıştırma ve cerrahi yama adımlarında kaynak kod bütünlüğünü, dal güvenliğini ve değişiklik takibini denetleyen güvenlik katmanı entegre edildi (`agent_system/core/git_guard.py`).
- **Evrensel Çoklu LLM & Fallback Yönetimi (`LLMClient`):**
  - Çoklu sağlayıcı (Ollama, OpenRouter, DeepSeek, OpenAI vb.) geçişleri, timeout kontrolleri, akıllı hata yakalama ve otomatik fallback altyapısı güçlendirildi (`agent_system/llm/llm_client.py`).

### 🔧 Motor & Pipeline İyileştirmeleri
- **Cerrahi Diff & Kod Ayrıştırıcı Geliştirmeleri:**
  - `diff_engine.py` ve `code_parser.py` üzerinde arama-değiştirme (search/replace), blok sınır izolasyonu ve çok dilli sözdizimi doğrulamaları geliştirildi.
- **Kapsamlı Test Paketi (`test_enhancements.py`):**
  - Tüm yeni motorları, diff işlemlerini, AST analizlerini ve hata onarım akışlarını kapsayan geniş kapsamlı birim ve entegrasyon test paketi eklendi.
- **Dinamik Komut ve Oturum İyileştirmeleri:**
  - `command_registry.py`, `coordinator_agent.py`, `session_manager.py` ve `brain.py` üzerinde hafıza yönetimi ve oturum stabilite güncellemeleri yapıldı.

---

## [v3.3.0] - 2026-08-21

### ✨ Yeni Özellikler & Subagent Mimarisi
- **Dinamik Subagent ve Ajan Orkestrasyon Motoru (`SubagentEngine` & `SubagentManager`):**
  - Lider koordinatörün çalışma anında projeye özel alt uzmanları (`define_subagent`, `invoke_subagent`, `send_message`, `manage_subagents`) dinamik tanımlaması, izole bağlamda çalıştırması ve mesajlaşarak yönetmesi sağlandı.
  - `SubagentOrchestrator` ile dinamik görev ayrıştırma (decomposition) ve sonuç sentezi yeteneği eklendi.
- **Etkileşimli Çalışma Modu Seçimi (`1 / 2 / 3`):**
  - Başlangıçta (ve `/mode` komutu ile) kullanıcıya 3 bağımsız çalışma modu sunulur:
    - **`[1]` Sıralı Otonom Pipeline:** PM ➔ Mimar ➔ DEV ➔ QA ➔ Reviewer ➔ Doc ➔ Optimizer.
    - **`[2]` Dinamik Subagent Modu:** Lider orkestratör ve ihtiyaca özel dinamik alt uzman ajanlar.
    - **`[3]` İnteraktif Sohbet Modu:** NOVA ile canlı kodlama, soru-cevap ve doğrudan proje geliştirme.
- **Merkezi Slash Komutu (`/mode` / `/mod`):**
  - `/mode 1`, `/mode 2`, `/mode 3`, `/mode sequential`, `/mode subagent`, `/mode chat` parametreleri ile anlık mod geçişi ve Tab tamamlama eklendi.

---

## [v3.2.1] - 2026-08-21

### 🐛 Kritik Parser & DEV Onarımları
- **`UniversalCodeParser` Blok Sınırı İzolasyonu & Header Ayrıştırma:**
  - `prefix_text` taraması bir önceki kod bloğunun bitiş noktasıyla sınırlandırılarak bloklar arası dosya adı sızıntısı tamamen engellendi.
  - Markdown başlıklarında (`### 1.1 manifest.json`, `**lib/utils.js**`, `File: content.js`) section numaraları ve kalın yazım biçimleri için ters satır taramalı akıllı token çıkarıcı entegre edildi.
  - Whitelist filtresi ile sayısal başlıkların (`7.5`, `4.1`) ve API çağrılarının (`chrome.storage.session`, `performance.now`) yanlışlıkla dosya olarak yazılması engellendi.
- **DEV Ajanı Dosya Yazım Garantisi:**
  - DEV sistem ve görev ipuçlarına tüm diller (JS, TS, HTML, CSS, JSON, Python) için net `filepath:` yorum standartları eklendi.
  - Model dosya yazmadığı durumlarda `main.py` pipeline'ı otomatik olarak hata bağlamı enjekte ederek bir sonraki denemede dosya üretilmesini zorunlu kılar.
- **Akıllı Hibrit Onay (Smart Conditional Launch):**
  - Kullanıcı planı onayladığında gereksiz 2. LLM çağrısı bypass edilerek pipeline 0 saniyede doğrudan başlatılır.

---

## [v3.2.0] - 2026-08-21

### ✨ Yeni Özellikler & Güvenlik
- **Güvenli Oturum Silme & Kaynak Kod Koruma (`Safe Session Deletion`):**
  - `d1`, `d1-5`, `/delete session` komutları varsayılan olarak yalnızca sohbet geçmişini ve metadata kayıtlarını temizler; diske yazılmış kaynak kodları (`.js`, `.py`, `.ts`, `.html`, `.css` vb.) **korur**.
  - Proje klasörünü dosyalarıyla birlikte diskten tamamen silmek için `--files` veya `-f` parametresi zorunlu hale getirildi (Örn: `d1 -f`, `d1-5 --files`, `d1,3,5 -f`).
- **Akıllı Proje İstek Çıkarıcı (`Substantive Brief Extractor`):**
  - Çok turlu planlama aşamasında kullanıcının *"başla"*, *"evet"*, *"ve"* gibi kısa onay kelimelerini ve sistem enjeksiyonlarını otomatik ayıklayan, sohbetteki en kapsamlı ana proje isteğini ve ara talimatları birleştirerek pipeline'a aktaran akıllı çıkarım motoru eklendi.
- **Ayarlar & Model Çapraz Senkronizasyonu (`Cross-Config Sync Engine`):**
  - `/settings` menüsünden veya `settings.json` dosyasından bir model değiştirildiğinde `agents_config.json` (Ajan listesi) ve `providers_config.json` (LLM sağlayıcı listesi) dosyalarını eşzamanlı güncelleyen otomatik senkronizasyon altyapısı eklendi.
- **Giderilen Hata Denetim Rozetleri (`Visual Error State Badges`):**
  - Micro-Fix veya cerrahi yama ile başarıyla tamir edilen geçmiş hatalar terminalde Turkuaz/Yeşil `[GİDERİLEN HATA DENETİMİ]` rozetiyle, çözülememiş aktif hatalar ise Kırmızı `[AKTİF ÇÖZÜLEMEMİŞ HATA]` rozetiyle renklendirildi.

### 🐛 Hata Düzeltmeleri & İyileştirmeler
- **Python 3.13 Regex Uyumluluğu:** `UniversalCodeParser` içerisindeki karakter kümesi kaçışları Python 3.13 standartlarına uyarlanarak `FutureWarning: Possible set difference` uyarısı giderildi.
- **Prompt & Düşünme İpuçları:** `/help` ve `/resume` ekranlarına `d1 -f` ve `d1-5 --files` parametre ipuçları eklendi.

---

## [v3.1.0] - 2026-08-21

### ✨ Yeni Özellikler
- **`UniversalCodeParser` (Evrensel Çok Dilli Kod Ayrıştırıcı):**
  - C, C++, C#, Go, Rust, Java, Python, JavaScript, TypeScript, HTML, CSS, Dart, Swift, Kotlin, PHP, Ruby, Lua, Zig, SQL, Shell/Bash, PowerShell ve tüm programlama dilleri için çok katmanlı kod bloğu çıkarma motoru eklendi.
  - Uzantısız yapılandırma dosyaları (`Dockerfile`, `Makefile`, `Jenkinsfile`, `.env`, `.gitignore`, `Procfile`) otomatik olarak tanınır.
  - Tüm yorumlama biçimleri (`// filepath:`, `# filepath:`, `<!-- filepath: -->`, `/* filepath: */`, `;`, `%`) ve doğrudan dosya adı yorumları (`// main.go`, `<!-- index.html -->`) tam desteklenir.
- **Tek Tıkla Canlı Denetim Raporu (`AUDIT_LOG.md` & `full_pipeline_audit.json`):**
  - Her ajan adımı tamamlandığında proje klasörüne anında canlı ve paylaşılabilir `AUDIT_LOG.md` raporu yazılır.
  - `/logs md` ile Markdown, `/logs json` ile tam SQLite JSON dökümü alınabilir.
  - `/logs prompts` ve `/logs outputs` alt komutları ile her ajana gönderilen prompt boyutları ve üretilen dosyalar listelenebilir.
  - `/settings` menüsüne `auto_audit_log: true/false` seçeneği eklenerek bu davranışın kullanıcı tarafından açılıp kapatılabilmesi sağlandı.
- **Bağımsız Canlı Log İzleyici (`log_goruntule.bat` / `log_goruntule.sh`):**
  - Pipeline ana terminalde çalışırken çift ekran veya ikinci terminalde canlı logları, adımları, promptları ve model çıktılarını görüntüleyen bağımsız CLI aracı eklendi.
- **İnteraktif Silme & Temizleme Hub'ı (`/delete`, `/remove`, `/clear`, `/cls`):**
  - Tek tuşla interaktif silme menüsü: belirli oturum/proje silme (`/delete session <id>`), mevcut sohbet hafızasını ve ekranı temizleme (`/clear` / `/cls`), özel ajan silme (`/delete agent <id>`) ve tüm geçmişi temizleme (`/purge`).
  - `/sessions` ve `/history` kısayolları ile eski projeleri doğrudan listeleme ve `d1`, `d1-5`, `d1,3,5` ile hızlı aralık ve çoklu silme yeteneği eklendi.
- **Merkezi Komut Kayıt & Dinamik Tab Tamamlama Motoru (`CommandRegistry`):**
  - Tüm slash komutları, alt komutlar (`/logs md`, `/think on`, `/delete session`) ve takma adlar merkezi `CommandRegistry` sınıfına bağlandı.
  - `/` yazıldığında veya `Tab` tuşuna basıldığında 46+ komut ve alt komut otomatik olarak listelenir; `/help` metni dinamik olarak üretilir.

### 🏗️ Mimari & Refactoring (Clean Enterprise Architecture)
- `agent_system/` monolitik yapısı kurumsal katmanlı alt paketlere (`core`, `engines`, `agents`, `llm`, `storage`, `tests`) ayrıştırıldı:
  - `core/`: Sistem ayarları (`config.py`, `settings.py`), proje hafızası (`brain.py`), oturum ve izin yöneticileri (`session_manager.py`, `permission_manager.py`).
  - `engines/`: Kod ayıklama (`code_parser.py`), fiziksel test doğrulama (`test_runner.py`), onarım motoru (`fix_engine.py`), cerrahi diff (`diff_engine.py`), profil oluşturucu (`profiling_engine.py`), kod grafiği (`codebase_graph.py`), araştırma motoru (`reach_engine.py`).
  - `agents/`: Ajan tanımları ve sistem prompt şablonları (`agents.py`, `manage_agents.py`, `role_templates.json`).
  - `llm/`: Merkezi LLM istemcisi ve sağlayıcı konfigürasyonu (`llm_client.py`, `ollama_client.py`).
  - `storage/`: SQLite loglama ve görüntüleyici (`log_store.py`, `log_viewer.py`).
  - `tests/`: Otomatik birim ve entegrasyon testleri (`test_enhancements.py`).
- Otomatik `sys.path` mekanizması ile tüm paket içi ve geriye dönük importlar sıfır hata ile korundu.

### 🐛 Hata Düzeltmeleri
- Kod ayrıştırıcısında (parser) web uzantılarının (`js`, `html`, `css`, `ts`) atlanmasına yol açan regex filtresi evrensel kalıba dönüştürüldü.
- Windows CMD batch dosyalarında Türkçe karakter (`ı`, `ğ`) ve `timeout` yönlendirme hatalarını önlemek için ASCII ve ping tabanlı gecikme standardına geçildi.
- GitHub 100MB ikili dosya limitini aşan `codebase-memory-mcp.exe` Git geçmişinden temizlenip otomatik yükleyiciye bağlandı.

---

## [v3.0.0] - 2026-08-20

### ✨ Yeni Özellikler
- **İnteraktif Koordinatör Ajan (NOVA):** Çok turlu sohbet, iteratif gereksinim belirleme ve planlama rehberi.
- **Codebase Memory MCP & 3D Web Görselleştirici:** Fonksiyon, sınıf ve import bağlantılarını indeksleyen ve `http://localhost:9749` üzerinde görselleştiren AST grafiği.
- **Cerrahi Diff Motoru (Search/Replace):** Aider uyumlu fuzzy matching (`0.70+`) ile dosyaların tamamını baştan yazmadan cerrahi güncelleme yeteneği.
- **Akıllı QA Loop Breaker & İki Aşamalı Onarım:** Sonsuz döngüleri kıran ve hataları Micro-Fix / Escalation motoruna devreden mekanizma.
- **Ponytail Minimalist Felsefesi:** Aşırı mühendisliği (overengineering) önleyen karar merdiveni.

---

## [v2.1.0] - 2026-08-19
- İlk çoklu ajan sıralı pipeline motoru (PM, Mimar, Geliştirici, QA, Dokümantasyon).
- SQLite tabanlı temel adım loglama altyapısı.
- Güvenlik ve sandbox izin modu (`ask`, `session_allow`, `always_allow`).
