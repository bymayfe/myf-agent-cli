# Agent-Reach (Zero-Cost Web & Code Intelligence)

> **Modül**: `agent_system/reach_engine.py`  
> **Amaç**: Ajanların dış dünyadaki dokümantasyonları, GitHub depolarını ve kütüphane API'lerini sıfır maliyetle ve virüs korumalı olarak araştırmasını sağlar.

---

## ⚡ Özellikler:

1. **Sıfır API / Token Maliyeti:** Harici ücretli Google/Bing arama API'lerine gerek kalmadan web ve GitHub'dan temiz metin içeriği çeker.
2. **Güvenlik & Virüs Kalkanı:** Sadece metin ve markdown formatları okunur; `.exe`, `.bat`, `.dll`, `.zip`, `.bin` gibi çalıştırılabilir veya arşiv dosyaları KESİNLİKLE engellenir.
3. **CLI Komutları:**
   * `/search <sorgu>` veya `/reach <sorgu>`: Anında terminal içinden araştırma yapar.
