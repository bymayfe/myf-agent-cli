# llama.cpp (llama-server) model ve hızlandırma ayarları

Ölçüm tarihi: 2026-12-01. Donanım: 8 GB VRAM'li GPU. llama.cpp sürümü: `dfc29b6`.
Ölçüm yöntemi: sunucuyu verilen bayraklarla başlatıp 512 token'lık kod üretme istekleri gönderen bir betik (llama-server'ın `timings` alanından token/s ve taslak kabul oranı).

## Önerilen başlatma komutları

Tüm komutlarda port 8080 kullanılır (harness'teki `llama_cpp` sağlayıcısı `http://localhost:8080/v1` adresine gider).

```bash
M=llama_server/models   # GGUF dosyalarının bulunduğu klasör

# Qwen3.5 4B (MTP) - en hızlı
llama-server -m $M/Qwen3.5-4B-MTP-Q4_K_M.gguf --port 8080 --host 127.0.0.1 \
  -ngl 99 -fa on -c 32768 -t 8 --jinja -np 1 --spec-type draft-mtp --spec-draft-n-max 4

# Qwen3.5 9B (MTP) - bench için seçilen model
llama-server -m $M/Qwen3.5-9B-MTP-Q4_K_M.gguf --port 8080 --host 127.0.0.1 \
  -ngl 99 -fa on -c 32768 -t 8 --jinja -np 1 --spec-type draft-mtp --spec-draft-n-max 3

# Qwen3.8 27B abliterated (MTP katmanı var) - en güçlü, en yavaş
llama-server -m $M/Huihui-Qwen3.8-27B-abliterated-UD-DW-Q4_K_M.gguf --port 8080 --host 127.0.0.1 \
  -ngl 24 -fa on -c 16384 -t 8 --jinja -np 1 --spec-type draft-mtp --spec-draft-n-max 3
```

## Ölçülen hızlar

| Model | Ayar | Üretim | Prompt işleme | Taslak kabul oranı | VRAM |
|---|---|---|---|---|---|
| 4B | `-ngl 99`, MTP yok | 73 tok/s | 778 tok/s | - | 3.5 GB |
| 4B | `-ngl 99`, MTP n=2 | 116 tok/s | 675 tok/s | %75 | 3.8 GB |
| 4B | `-ngl 99`, MTP n=3 | 119 tok/s | 675 tok/s | %67 | 3.8 GB |
| 4B | `-ngl 99`, **MTP n=4** | **121 tok/s** | 813 tok/s | %63 | 3.9 GB |
| 9B | `-ngl 99`, MTP yok | 43 tok/s | 694 tok/s | - | 5.8 GB |
| 9B | `-ngl 99`, MTP n=2 | 80 tok/s | 680 tok/s | %90 | 6.2 GB |
| 9B | `-ngl 99`, **MTP n=3** | **85 tok/s** | 683 tok/s | %81 | 6.2 GB |
| 9B | `-ngl 99`, MTP n=4 | 80 tok/s | 677 tok/s | %66 | 6.3 GB |
| 27B | `-ngl 20`, MTP yok | 3.3 tok/s | 41 tok/s | - | 6.0 GB |
| 27B | `-ngl 24`, MTP yok | 3.5 tok/s | 45 tok/s | - | 6.8 GB |
| 27B | `-ngl 28`, MTP yok | 3.8 tok/s | 49 tok/s | - | 7.8 GB |
| 27B | `-ngl 32`, MTP yok | çöktü (VRAM yetmedi) | | | |
| 27B | **`-ngl 24`, MTP n=3** | **6.9 tok/s** | 41 tok/s | %91 | 7.5 GB |
| 27B | `-ngl 28`, MTP n=2/3/4 | çöktü (VRAM yetmedi) | | | |

Gerçek kullanımda (harness içinde, uzun prompt'larla) hız biraz düşer:
- 9B: ~71 tok/s.
- 27B: ~5–7 tok/s.

## Bayrakların anlamı

- `-ngl N`: modelin kaç katmanının GPU'da olacağı. 99 = hepsi. 27B'nin 65 katmanı var; 8 GB'a en fazla 24 katman (MTP ile) sığıyor, kalan katmanlar CPU'da çalışır.
- `-fa on`: flash attention. Aynı hesabı daha az bellekle ve daha hızlı yapar.
- `-c`: context penceresi (token). Harness'teki ayar bununla aynı olmalı: `agent_system/llm/providers_config.json` -> `llama_cpp.model_context_windows` (27B için 16384, diğerleri 32768).
- `-t 8`: CPU thread sayısı (27B'nin CPU'daki katmanları için önemli).
- `--jinja`: modelin kendi sohbet şablonunu kullanır (düşünme açma/kapama `chat_template_kwargs.enable_thinking` ile çalışır).
- `-np 1`: tek paralel slot. MTP ile birlikte kullanılmalı.
- `--spec-type draft-mtp --spec-draft-n-max N`: MTP spekülatif çözümleme. Model her adımda N token'lık taslak üretir, ana model taslağı tek geçişte doğrular. N büyüdükçe kabul oranı düşer; en iyi değer 4B'de 4, 9B ve 27B'de 3.

## Hızlandırma kalite kaybı yaratıyor mu?

Hayır. Kullanılan hızlandırmalar çıktıyı değiştirmez:
- **MTP spekülatif çözümleme kayıpsızdır.** Taslak token'ları ana model doğrular. Ana modelin kendi seçeceği token ile uyuşmayan taslak atılır ve yerine ana modelin token'ı yazılır. Sonuç, MTP'siz koşuyla aynı dağılımdan gelir; yalnızca birden fazla token tek geçişte onaylandığı için hızlanır. Kabul oranı (%63–91) yalnızca hızı etkiler, kaliteyi etkilemez.
- **`-ngl` (GPU'ya katman taşıma) ve `-t`** yalnızca hesabın nerede yapıldığını değiştirir.
- **Flash attention** aynı matematiksel işlemi farklı sırayla yapar. Kayan nokta yuvarlamasından gelen çok küçük farklar dışında sonuç aynıdır.
- **KV cache sıkıştırılmadı** (varsayılan f16). Ek bir kuantizasyon yapılmadı.

Tek kayıp kaynağı model dosyasının kendisidir: dosyalar Q4_K_M (4-bit) kuantize indirildi. Bu, hızlandırma ayarlarından bağımsızdır ve dosya değişmeden hiçbir ayarla geri gelmez.

## Notlar

- Ollama blob'larında MTP katmanları yok; MTP için `*-MTP-*` GGUF'lar (unsloth) gerekir. 27B dosyasında `nextn` MTP katmanı zaten var.
- GPU'yu başka bir model kullanırken ölçüm yapma (8 GB VRAM paylaşılmaz; sonuçlar bozulur veya sunucu çöker).
- Düşünme (thinking) açıkken büyük model tüm çıktı bütçesini düşünmeye harcayıp boş cevap verebilir. Harness artık bu durumda bir sonraki denemeyi düşünme kapalı yapar (`llm/llm_client.py`, `ThinkBudgetExhausted`).
