# 🚀 Multi-Agent Yazılım Geliştirme Sistemi (v3.20)
### Otonom Sıralı Pipeline, Laya System 1 Karar Motoru, Dinamik Subagent Orkestrasyonu, Next.js 16 Web UI & Antigravity Canlı Terminal

> **Yerel LLM (Ollama / llama-server / LM Studio) veya Bulut API (OpenRouter, Gemini, DeepSeek)** üzerinde çalışan; **Laya System 1** refleks motoru ve koordinatör rehberliğinde çoklu yapay zeka ajanlarının sıralı, test güdümlü, cerrahi ve otonom olarak uçtan uca yazılım ürettiği gelişmiş CLI & Web platformu.
> 
> **Arayüzler:** CLI Terminal (prompt_toolkit) & **Next.js 16 Web Dashboard (`http://localhost:3111`)**  
> **Cross-Platform:** Windows (PowerShell/CMD/BAT), Linux (Ubuntu/Debian/Arch/CachyOS), WSL2 ve macOS ile tam uyumlu.

---

## 📑 İçindekiler
1. [Sistem Mimarisi](#-sistem-mimarisi)
2. [Öne Çıkan Temel Özellikler](#-öne-çıkan-temel-özellikler)
3. [Modern Web UI Dashboard & Antigravity Terminal](#-modern-web-ui-dashboard--antigravity-terminal)
4. [Ajan Rolleri ve Görev Dağılımı](#-ajan-rolleri-ve-görev-dağılımı)
5. [Ponytail Minimalist Felsefesi](#-ponytail-minimalist-felsefesi)
6. [Codebase Memory Bilgi Grafiği & Web Arayüzü](#-codebase-memory-bilgi-grafiği--web-arayüzü)
7. [Cerrahi Diff Motoru (Search/Replace)](#-cerrahi-diff-motoru-searchreplace)
8. [Hata Onarım ve Akıllı Döngü Kırıcı](#-hata-onarım-ve-akıllı-döngü-kırıcı)
9. [Kurulum ve Hızlı Başlangıç (CLI & Web)](#-kurulum-ve-hızlı-başlangıç)
10. [CLI Komutları ve Kullanım Kılavuzu](#-cli-komutları-ve-kullanım-kılavuzu)
11. [Proje Dizin Yapısı](#-proje-dizin-yapısı)
12. [Yapılandırma (`settings.json` ve `providers_config.json`)](#-yapılandırma)

---

## 🏛️ Sistem Mimarisi

```
                       ┌──────────────────────────────────────────────┐
                       │     KULLANICI (Terminal - prompt_toolkit)     │
                       └──────────────────────┬───────────────────────┘
                                              │
                                              ▼
                       ┌──────────────────────────────────────────────┐
                       │       KOORDİNATÖR AJAN (NOVA / LLM)          │
                       │   - Çok turlu interaktif planlama            │
                       │   - Mevcut proje hafızasını okuma (/resume)  │
                       │   - İteratif gereksinim güncelleme & onay    │
                       └──────────────────────┬───────────────────────┘
                                              │ ##PIPELINE_START##
                                              ▼
┌─────────────────────────────────────────────────────────────────────────────────────────────────┐
│                                   OTONOM PIPELINE MOTORU                                        │
│                                                                                                 │
│  [1. PRD]               [2. Mimari (Ponytail)]    [3. Kod Üretimi & Cerrahi Diff]               │
│  Product Manager ─────▶ Software Architect ────▶ Developer (Minimalist & Standart Kütüphane)    │
│                                                          │                                      │
│                                                          ▼                                      │
│                                                  [Fiziksel Test Motoru] ─── (Sentaks/Çalıştırma)│
│                                                          │                                      │
│                                            ┌─────────────┴──────────────┐                       │
│                                       (Hata Var)                   (Başarılı)                   │
│                                            │                            │                       │
│                                            ▼                            ▼                       │
│                                   ┌─────────────────┐           [4. QA Testleri]                │
│                                   │    FixEngine    │           QA Tester (Grounded Pytest)     │
│                                   │ 1. Micro-Fix    │                   │                       │
│                                   │ 2. Deep Refactor│                   ▼                       │
│                                   │ 3. Loop Breaker │           [5. İnceleme & Optimize]        │
│                                   └─────────────────┘           Code Reviewer & Optimizer       │
│                                            ▲                            │                       │
│                                            └────────────────────────────┘                       │
│                                                                         ▼                       │
│                                                                 [6. Dokümantasyon]              │
│                                                                 Doc Writer (Kullanım Rehberi)   │
└─────────────────────────────────────────────────────────────────────────────────────────────────┘
                                                 │
                                                 ▼
               ┌──────────────────────────────────────────────────────────────────┐
               │                         ÇIKTI VE HAFIZA                          │
               │  - Proje Kaynak Kodları (`src/`, `tests/`, `main.py`)            │
               │  - `.myfcli/checkpoint.json` (Anlık Kesinti & Devam Durumu)      │
               │  - `.myfcli/logs.db` (SQLite Zaman, Prompt ve Model Metrikleri)  │
               │  - `.myfcli/agent_brain.md` (Mimari Hafıza & Kararlar)           │
               │  - Codebase Memory Graph (`http://localhost:9749`)               │
               └──────────────────────────────────────────────────────────────────┘
```

---

## ✨ Öne Çıkan Temel Özellikler

### 1. 🤖 İnteraktif Koordinatör Ajan (NOVA)
* Kullanıcıyla doğal dilde sohbet ederek proje gereksinimlerini netleştirir.
* `/resume` komutuyla geçmiş projeleri hafızadan yükleyip iteratif olarak geliştirmeye devam eder.

### 2. 🪜 Ponytail Karar Merdiveni (Anti-Overengineering)
* Ajanların gereksiz katmanlar (`DTO`, `Factory`, `Interface`) ve 15-20 parçalı mikro-dosyalar açmasını engeller.
* Standart Python kütüphanelerini (`dataclasses`, `pathlib`, `sqlite3`, `itertools`) önceliklendirir.
* Token tüketimini %50-70 azaltır, 9B gibi yerel modellerin şaşırmadan kod yazmasını sağlar.

### 3. 🌐 Canlı Codebase Memory Bilgi Grafiği & Web Görselleştirici
* Projedeki tüm fonksiyon, sınıf ve import bağlantılarını milisaniyeler içinde indeksler.
* **3D/2D Web Arayüzü (`http://localhost:9749`)** üzerinden çağrı zincirini, giriş noktalarını ve ölü kodları (`Dead Code`) görselleştirir.
* Dosya yazıldığı anda harita önbelleği otomatik yenilenir (Canlı Harita).

### 4. ✂️ Cerrahi Diff Motoru (Surgical Search/Replace)
* Dosyaların tamamını baştan yazmak yerine sadece değişen satırları Aider tarzı `<<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE` bloklarıyla cerrahi olarak düzenler.
* %90+ fuzzy matching desteğiyle boşluk veya küçük satır kaymalarına karşı dayanıklıdır.

### 5. 🛠️ Akıllı Hata Onarımı ve Döngü Kırıcı (Loop Breaker)
* **Micro-Fix (200-300 Karakter):** Küçük sentaks veya import hatalarını nokta atışı tamir eder.
* **QA Loop Breaker:** QA ile Developer arasındaki gereksiz sonsuz döngüleri (maksimum 3 tur) otomatik kırar, gerçek derleme hatalarını `FixEngine`'e devreder.

### 6. ⚡ Laya System 1 Karar ve Refleks Motoru
* Ajanlar arası anlık durum sınıflandırması ve otonom döngü kırıcı için milisaniyelik (~30ms) yerel karar modeli entegrasyonu.
* `llama_server/models/laya` dizinindeki yerel model dosyalarını otomatik tespit ederek 100% offline ve internet bağımsız çalışır.

### 7. 🛡️ Güvenlik ve İzin Yönetimi
* `ask` (Varsayılan): Her dosya yazma ve komut çalıştırmada kullanıcıdan onay ister.
* `session`: Oturum boyunca geçerli tek seferlik onay.
* Proje İçi Tam Yetki (`.myfcli/.agent_permissions.json`): Belirli projeye tam yetki verirken diğer projeleri güvende tutar.
* Global Tam Otonom Mod: Tüm projelerde kesintisiz otonom çalışma.

---

## 🖥️ Modern Web UI Dashboard & Antigravity Terminal

Projenin web kokpiti **Next.js 16 (Turbopack), TypeScript ve Tailwind CSS** ile güçlendirilmiştir:

```bash
# Web Dashboard'u Başlatma (Linux / macOS)
./web.sh

# Web Dashboard'u Başlatma (Windows)
web.bat
```
Tarayıcınızda `http://localhost:3111` adresini açarak aşağıdaki gelişmiş özellikleri kullanabilirsiniz:

* **🧠 Çok Aşamalı Düşünme Pencereleri ("Düşünce 1, 2, 3..."):** Çok turlu araç döngüsünde her akıl yürütme aşaması tek bir blokta birikmek yerine bağımsız, sıralı paneller (`Düşünce 1`, `Düşünce 2`...) olarak gösterilir. Tüm sağlayıcılarda (Ollama, DeepSeek, OpenAI, OpenRouter, Claude) sıfır hata ile evrensel çalışır.
* **⏱️ Canlı Süre Sayaçlı & Önizlemeli Düşünme Bloğu (`ThinkBlock.tsx`):** Düşünürken geçen süreyi gösteren kronometre (`Düşünce 1 düşünüyor... (2.4s)`), kapalıyken son düşünce cümlesinin canlı önizlemesi ve tek tıkla kopyalama butonu.
* **🖥️ Yetim Dev Server Tespiti & Ağaç Süreç Sonlandırıcı (`terminalManager.ts`):** `ss -tlpn` ile açık portları (`3000`, `3001` vb.) otomatik tarayıp sahiplenir; `killProcessTree` (`pkill -P` + `SIGTERM`/`SIGKILL`) ile Next.js/Vite alt süreçlerini kökten kapatır.
* **🛡️ Sakin ve Titreşimsiz Canlı Port Rozeti:** Mesaj kutusu üstündeki yanıp sönen bar kaldırıldı; yalnızca aktif portlar olduğunda sessiz, her porta özel sonlandırma (`X`) ve tarayıcıda açma bağlantısı içeren rozet sunulur.
* **🎯 Tek Tıkla Hızlı Model Değiştirici (Popover):** Girdi çubuğunun yanındaki model butonuna (`qwen3.5:9b ^`) tıklandığında açılan hızlı menü ile ayarlar penceresini açmadan anında model değiştirme.
* **🧠 14 Adımlı Otonom Ajan Döngüsü & Bağlam Arındırma:** 14 adıma kadar duraksamadan komut çalıştırma ve dosya yazma zinciri. Ajan geçmişinden düşünce blokları arındırılarak yerel modellerin halüsinasyona kapılması engellenir.
* **🎨 Antigravity Birebir Eylem Akışı & Girdi Tasarımı:** `Edited <badge> <file> +A -R`, `Explored N files ›`, `Ran <command> ⌄` ve yuvarlatılmış modern alt girdi paneli (`+`, Hızlı Model Seçici, Mic, Durdur/Gönder).
* **💻 Canlı Antigravity Terminal (Background Task Output):** `child_process.spawn` ile shell komutlarının (`npm install`, `build`, `test`, `curl`) tüm canlı çıktıları anında sağdaki konsol bölmesinde sıfır gecikmeyle akar; sekmeleri kapatma ve çalışan işlemi tek tıkla "Durdur" butonu içerir.
* **⚡ Anlık HTML & Web Çıktı Arındırma:** `curl` ile çekilen web sayfaları doğrudan terminale yansıtılırken arka planda temizlenerek yapay zekanın beklemeden düşünmeye başlaması sağlanır.
* **📊 Satır Satır Git Diff & Discard:** Yapay zekanın yazdığı kodlarda yeşil/kırmızı diff görüntüleme ve tek tıkla geri alma.
* **🛡️ Kesintisiz Arka Plan İşlemleri & Lazy Session:** Oturumlar arasında gezinirken arka planda süren işlemler asla kesilmez; boş oturumlar diski kirletmez ve ilk mesajla dinamik oluşturulur.
* **🛑 Anlık Durdurma (AbortSignal):** Kullanıcı "Durdur" butonuna bastığında sunucu tarafındaki LLM çıkarımı ve terminal işlemleri anında iptal edilir.
* **🔥 Modeli Bellekte Hazırda Tutma (Keep-Alive):** Modeli VRAM'de sürekli sıcak tutarak her istekte 0 saniyede gecikmesiz anında yanıt alma.
* **🌐 TypeScript Codebase Memory MCP Köprüsü:** Python'daki `codebase-memory-mcp` (v0.10.8) servisi ile doğrudan JSON-RPC stdio üzerinden konuşarak AST bilgi grafiğini ve çağrı zincirlerini (`search_graph`, `trace_path`, `get_architecture`) anında sorgular.
* **🧩 Genişletilmiş Eklenti Paketi:** Cerrahi Yama (`search_and_replace`), Test Koşucu (`run_unit_tests`), Bilgi Grafiği (`search_symbols`) ve `data/plugins/` özel eklenti desteği.

---

## 👥 Ajan Rolleri ve Görev Dağılımı

| Ajan | Rol İsmi | Model Rolü & Görevi |
| :--- | :--- | :--- |
| **NOVA** | Koordinatör | Kullanıcı isteklerini dinler, gereksinimleri çıkarır ve pipeline'ı yönetir. |
| **Product Manager** | Ürün Yöneticisi | Kullanıcı isteğini yapılandırılmış SMART PRD belgesine dönüştürür. |
| **Software Architect** | Yazılım Mimarı | Ponytail felsefesiyle minimalist dosya yapısı ve mimari tasarım belgesi üretir. |
| **Developer** | Yazılım Geliştirici | Mimari tasarıma göre saf, derlenebilir kod ve cerrahi diff üretir. |
| **QA Tester** | Test Mühendisi | Kodu fiziksel olarak doğrular, sentaks/import ve pytest birim testlerini yazar. |
| **Reviewer** | Kod Gözlemcisi | QA raporuna göre kodları onaylar ve `CHANGELOG.md` sürüm notlarını yazar. |
| **Optimizer** | Performans Optimizatörü | Profiling loglarını analiz eder, ölü kodları budar ve algoritmaları hızlandırır. |
| **Documentation** | Dokümantasyon Yazarı | `README.md`, `API.md` ve kullanım kılavuzlarını üretir. |
| **DevOps Engineer** | DevOps Mühendisi | `Dockerfile`, `docker-compose.yml` ve CI/CD pipeline konfigürasyonlarını yazar. |

---

## 💻 Kurulum ve Hızlı Başlangıç

### Gereksinimler
* **Python:** 3.10 veya üzeri
* **Ollama (Yerel Model için):** [ollama.com](https://ollama.com) (Örn: `ornith-1.5:9b`, `qwen2.5-coder:7b`, `qwen3.8:27b`)
* **llama.cpp (önerilen yerel motor) ve hızlandırma (MTP, GPU katmanları, ölçülen token/s):** [buraya tıkla](llama_server/LLAMA_CPP_AYARLARI.md)
* **İşletim Sistemi:** Windows 10/11, Linux (Ubuntu/Debian/Arch/Fedora), WSL2 veya macOS

---

### 🪟 Windows Kurulumu & Başlatma

1. Depoyu klonlayın:
   ```powershell
   git clone https://github.com/kullanici/CLI_Project.git
   cd CLI_Project
   ```

2. Tek tıkla başlatın:
   ```powershell
   .\baslat.bat
   ```
   *(Sanal ortam `.venv` otomatik oluşturulur, gereksinimler kurulur ve chat arayüzü açılır).*

---

### 🐧 Linux & WSL & macOS Kurulumu & Başlatma

1. Depoyu klonlayın ve başlatıcıya çalıştırma izni verin:
   ```bash
   git clone https://github.com/kullanici/CLI_Project.git
   cd CLI_Project
   chmod +x baslat.sh kod_haritasi.sh
   ```

2. Başlatın:
   ```bash
   ./launch.sh            # yeni terminal arayüzü (tui.py); motoru (web_server.py) gerekirse kendisi başlatır
   ./launch.sh --legacy   # eski REPL (chat.py)
   ./web.sh               # web arayüzü http://localhost:3111 — aynı motora bağlanır
   .venv/bin/python agent_system/tui.py --demo   # sahte motorla demo (model gerekmez)
   ```
   *(Linux ortamında `.venv`, `requirements.txt` ve `codebase-memory-mcp` Linux ikilisi otomatik olarak kurulur. Terminal ve web aynı motoru paylaşır: birinde başlatılan çalışma ve izin soruları ötekinde de görünür; durum çubuğunda "web bağlı" / başlıkta "terminal bağlı" yazar. Protokol: `docs/ENGINE_PROTOCOL.md`).*

---

## 🌐 Görsel Kod Haritasını Açma (Web UI)

Sistem çalışırken tarayıcınızda interaktif kod bilgi grafiğini görmek için:

* **Chat İçindeyken:** Doğrudan `/ui` veya `/graph ui` yazın.
* **Windows Tek Tıkla:** `kod_haritasi.bat` dosyasını çalıştırın.
* **Linux / macOS:** `./kod_haritasi.sh` komutunu çalıştırın.
* **Doğrudan Tarayıcıdan:** 👉 **`http://localhost:9749`** adresine gidin.

---

## ⌨️ CLI Slash Komutları Kılavuzu

### Çalışma Modları

| Seçim | Mod | Davranış |
| :--- | :--- | :--- |
| `1` | Sıralı Pipeline | PM → Mimar → Geliştirici → QA → Dokümantasyon zincirini çalıştırır. |
| `2` | Subagent | Lider ajanın göreve göre uzman alt ajanlar oluşturduğu orkestrasyon modudur. |
| `3` | Chat | Klasik terminal REPL'idir: her satır doğrudan sohbet isteğidir. Pipeline otomatik başlamaz; yalnızca `/run` ile açıkça başlatılır. |

Modu başlangıç menüsünden veya `/mode 1`, `/mode 2`, `/mode 3` komutlarıyla değiştirebilirsiniz. Chat istemi terminalde `myf[3:chat] >` olarak görünür.

| Komut | Açıklama |
| :--- | :--- |
| `/run` / `/start` | Mevcut istek için multi-agent pipeline'ını başlatır. |
| `/continue` / `/devam` | Yarıda kalan oturumu kaldığı ajan adımından devam ettirir. |
| `/resume` / `/sessions` | Geçmiş oturumları ve projeleri listeleyip yükler veya siler (`d1`, `d2`). |
| `/clear` / `/cls` | Terminal ekranını ve mevcut NOVA sohbet hafızasını temizler. |
| `/changes` | Chat yanıtının önerdiği ama henüz diske yazılmamış dosya değişikliklerini gösterir. |
| `/apply` | Bekleyen tüm değişiklikleri açık onay ve izin kontrolü sonrasında uygular. |
| `/apply <dosya-yolu>` | Sadece belirtilen bekleyen dosya değişikliğini uygular. |
| `/discard` | Bekleyen değişiklikleri diske yazmadan atar. |
| `/delete` / `/remove` | Oturum, Proje veya Ajan silme ve temizleme menüsünü açar. |
| `/purge` | TÜM eski oturumları ve geçici projeleri tamamen temizler/siler. |
| `/ui` | Görsel Codebase Memory Web Arayüzünü varsayılan tarayıcıda açar (`http://localhost:9749`). |
| `/graph` | Kod tabanının güncel RepoMap AST haritasını terminalde gösterir. |
| `/search <sorgu>` | Web ve GitHub üzerinde canlı dokümantasyon/paket araması yapar. |
| `/logs` | Projedeki tüm ajan çalışmalarını, süreleri ve prompt metriklerini listeler. |
| `/logs md` | Proje kök dizinine tek tıkla paylaşılabilir **`AUDIT_LOG.md`** denetim raporu üretir. |
| `/logs json` | Tüm adımları ve promptları `.myfcli/full_pipeline_audit.json` olarak dışa aktarır. |
| `/logs prompts` | Her ajana gönderilen tam prompt boyutlarını ve başlangıç zamanlarını listeler. |
| `/logs outputs` | Her ajanın ürettiği yanıt boyutlarını ve oluşturduğu dosyaları listeler. |
| `/logs step <id>` | Belirli bir adımın ürettiği tam metin ve kod bloklarını ekrana basar. |
| `/logs errors` | Yakalanan tüm sentaks, derleme ve test hatalarını gösterir. |
| `/permission` | Güvenlik ve çalıştırma izin modunu değiştirir (`ask`, `session`, `sandbox`). |
| `/think` | Derin düşünme modunu açar/kapatır (`[THINK] AÇIK/KAPALI`). |
| `/mode 1` / `/mode 2` / `/mode 3` | Sıralı Pipeline, Subagent veya terminal tabanlı Chat modunu seçer. |
| `/settings` | Model seçimi, sıcaklık, token limiti, otomatik audit ve sağlayıcı ayarlarını açar. |
| `/dir` / `/open` | Aktif proje klasörünü dosya yöneticisinde (Explorer / Finder) açar. |
| `/agents` | Aktif pipeline ajan zincirini ve modellerini listeler. |
| `/help` | Kullanılabilir tüm komutların listesini gösterir. |
| `/quit` / `/exit` | Programdan güvenli şekilde çıkar. |

---

## 📂 Proje Dizin Yapısı (Kurumsal Katmanlı Mimari)

```text
CLI_Project/
├── 🚀 baslat.bat / baslat.sh             # Tek tıkla interaktif CLI ve ajan sistemini başlatır
├── 🗺️ kod_haritasi.bat / kod_haritasi.sh # Codebase Memory 3D/2D Web Haritası (Port 9749)
├── 📊 log_goruntule.bat / log_goruntule.sh # Canlı adım, süre ve prompt izleme paneli
├── 🛠️ kur_myf.bat / install.ps1 / sh     # Otomatik ortam ve bağımlılık kurulum aracı
├── 📄 README.md, CHANGELOG.md, LICENSE
│
└── agent_system/
    ├── 💬 chat.py                        # Ana Terminal Kullanıcı Arayüzü & REPL (prompt_toolkit)
    ├── 🎯 main.py                        # Pipeline Orkestra Girişi
    ├── ⚙️ settings.json                  # Kullanıcı Ayar Dosyası
    ├── 📋 requirements.txt               # Python Bağımlılıkları
    │
    ├── 🧱 core/                          # Çekirdek Sistem Katmanı
    │   ├── config.py                     # Dinamik sistem ve çalışma ortamı ayarları
    │   ├── settings.py                   # Ayar doğrulama ve canlı güncelleme motoru
    │   ├── brain.py                      # Merkezi proje hafızası (.agent_brain.md) & cerrahi yazıcı
    │   ├── session_manager.py            # Oturum yükleme, kaydetme ve checkpoint yönetimi
    │   ├── permission_manager.py         # Güvenlik izinleri ve sandbox kalkanı
    │   └── coordinator_agent.py          # NOVA Koordinatör Ajan mantığı
    │
    ├── ⚙️ engines/                       # Uzman Çalıştırma Motorları
    │   ├── code_parser.py                # UniversalCodeParser (Tüm diller için çok katmanlı kod ayırıcı)
    │   ├── test_runner.py                # CodeVerifier (Fiziksel test, sentaks ve compile doğrulayıcı)
    │   ├── fix_engine.py                 # MicroFix & Escalation cerrahi onarım motoru
    │   ├── diff_engine.py                # Aider uyumlu fuzzy SEARCH/REPLACE cerrahi patcher
    │   ├── profiling_engine.py           # CPU/Bellek profil oluşturucu ve Stuck-Loop tespit motoru
    │   ├── codebase_graph.py             # Codebase Memory MCP istemcisi ve canlı harita
    │   └── reach_engine.py               # Web Search ve GitHub araştırma motoru
    │
    ├── 🤖 agents/                        # Ajan Yönetimi ve Şablonlar
    │   ├── agents.py                     # Ajan tanım yükleyici ve dinamik bağlam budayıcı
    │   ├── manage_agents.py              # Ajan ekleme/çıkarma/düzenleme CLI aracı
    │   ├── role_templates.json           # Ponytail minimalist sistem promptları ve rol tanımları
    │   └── agents_config.json            # Ajan model eşleştirmeleri ve çalışma sırası
    │
    ├── 🧠 llm/                           # LLM İletişim Katmanı
    │   ├── llm_client.py                 # Çoklu sağlayıcı destekli LLM çağrı motoru
    │   ├── ollama_client.py              # Yerel Ollama REST API istemcisi
    │   └── providers_config.json         # LLM sağlayıcı yapılandırmaları
    │
    ├── 📁 storage/                       # Loglama ve Denetim Katmanı
    │   ├── log_store.py                  # SQLite veritabanı (logs.db) ve anlık AUDIT_LOG.md üretici
    │   └── log_viewer.py                 # Bağımsız çift ekranlı canlı log görüntüleyici
    │
    ├── 🧪 tests/                         # Birim ve Entegrasyon Testleri
    │   └── test_enhancements.py          # Otomatik pytest test paketi
    │
    └── 📂 projects/                      # Ajanlar tarafından üretilen nihai yazılım projeleri
```

---

## ⚙️ Yapılandırma

### Role göre farklı sağlayıcı / bulut modeli

`agent_system/settings.json` içindeki rol modelleri (`planning_model`, `code_model`, `micro_fix_model`, `coordinator_model`) normalde etkin sağlayıcıya (`providers_config.json` -> `active_provider`) gider. Bir modelin başka bir sağlayıcıya gitmesi için adın başına o sağlayıcının adını ve `:` yaz:

```json
"planning_model":    "openrouter:qwen/qwen3-coder",
"code_model":        "llama_cpp:Qwen3.5-9B-MTP-Q4_K_M",
"micro_fix_model":   "ollama/qwen3.5:4b",
"coordinator_model": "nvidia:meta/llama-3.3-70b-instruct"
```

- Sağlayıcı adı `llm/providers_config.json` -> `providers` altındaki anahtarlardan biri olmalı: `ollama`, `llama_cpp`, `lm_studio`, `openrouter`, `kimi`, `nvidia`. Yeni bir sağlayıcı (başka bir sunucu, başka bir bulut API) buraya eklenince aynı biçimle kullanılabilir.
- İstek o sağlayıcının `api_base` adresine ve anahtarına gider; model adına sağlayıcının `model_prefix`'i eklenir (`openrouter:qwen/qwen3-coder` -> `openrouter/qwen/qwen3-coder`).
- Context penceresi o sağlayıcının `model_context_windows` / `default_context_window` değerinden alınır.
- Bulut sağlayıcının anahtarı ortam değişkeninde olmalı (`OPENROUTER_API_KEY`, `NVIDIA_API_KEY`, `MOONSHOT_API_KEY`). Anahtar yoksa çağrı tekrar denenmeden açık bir hatayla durur.
- Öneksiz adlar (`ollama/qwen3.5:9b`, `openai/...`) eskisi gibi etkin sağlayıcıya gider.

---

## 📄 Lisans
Bu proje **MIT Lisansı** ile lisanslanmıştır. Detaylar için `LICENSE` dosyasına bakabilirsiniz.
