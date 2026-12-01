# Third-Party Notices

Bu proje aşağıdaki açık kaynak yazılımların parçalarını veya
bağımlılıklarını kullanmaktadır. Her birinin orijinal lisansı aşağıda
belirtilmiştir.

---

## 1. RepoMapper

- **Proje**: RepoMapper — Standalone Repository Mapping Tool
- **Yazar**: pdavis68
- **Kaynak**: https://github.com/pdavis68/RepoMapper
- **Lisans**: MIT License
- **Kullanım şekli**: `third_party/repomapper/` altında vendor edilmiş
  hâlde bulunmaktadır; `repomap_engine.py` tarafından subprocess olarak
  çağrılmaktadır.
- **Değişiklikler**: Hiçbir kaynak dosyası değiştirilmemiştir; orijinal
  hâliyle kullanılmaktadır.

> **MIT License**
>
> Copyright (c) 2024 pdavis68
>
> Permission is hereby granted, free of charge, to any person obtaining a copy
> of this software and associated documentation files (the "Software"), to deal
> in the Software without restriction, including without limitation the rights
> to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
> copies of the Software, and to permit persons to whom the Software is
> furnished to do so, subject to the following conditions:
>
> The above copyright notice and this permission notice shall be included in all
> copies or substantial portions of the Software.
>
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
> IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
> FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
> AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
> LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
> OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
> SOFTWARE.

---

## 2. Aider (İlham kaynağı — kod fork'lanmamıştır)

- **Proje**: Aider — AI pair programming in your terminal
- **Kaynak**: https://github.com/Aider-AI/aider
- **Lisans**: Apache License 2.0
- **Kullanım şekli**: RepoMapper projesi, Aider'ın `repomap.py`
  algoritmasından (tree-sitter + PageRank tabanlı repo haritası)
  esinlenerek bağımsız olarak geliştirilmiştir. Bu projede Aider kaynak
  kodu doğrudan yer almamaktadır.

---

## 3. LiteLLM (pip bağımlılığı)

- **Proje**: LiteLLM — Call all LLM APIs using the OpenAI format
- **Kaynak**: https://github.com/BerriAI/litellm
- **Lisans**: MIT License
- **Kullanım şekli**: `pip install litellm` ile yüklenen standart Python
  paketi; kaynak kodu bu repoya dahil edilmemiştir.

---

## 4. MetaGPT (Prompt ilhamı — kod fork'lanmamıştır)

- **Proje**: MetaGPT — The Multi-Agent Framework
- **Kaynak**: https://github.com/geekan/MetaGPT
- **Lisans**: MIT License
- **Kullanım şekli**: `agents.py` içindeki ajan rolleri ve prompt
  şablonları, MetaGPT'nin PM/Architect/Engineer/QA rol yapısından ilham
  alınarak sıfırdan yazılmıştır. MetaGPT kaynak kodu bu repoya dahil
  edilmemiştir.

---

*Bu dosya, proje geliştiricileri tarafından manuel olarak tutulmaktadır.
Herhangi bir bağımlılık değiştiğinde güncellenmesi zorunludur.*
