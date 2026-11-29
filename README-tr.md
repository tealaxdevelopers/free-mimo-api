<div align="center">

# Free MiMo API

**[aistudio.xiaomimimo.com](https://aistudio.xiaomimimo.com/#/c) için OpenAI uyumlu agent proxy**
Cookie oturumu · streaming · gerçek tool calling · upstream API key yok

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue?logo=python)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110%2B-009688?logo=fastapi)](https://fastapi.tiangolo.com/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

🌐 **[English](README.md)** · **[Русский](README-ru.md)**

</div>

## ⚠️ Önemli: bu proxy cookie oturumu ister

> MiMo Studio'nun herkese açık bir chat API'si yok. Proxy, sitenin kullandığı
> uç noktaları **giriş yapmış bir tarayıcı oturumunun cookie'leriyle** sürer.
> Bir kez `python scripts/login_capture.py` çalıştır, giriş yap; cookie'ler
> `cookies.json` içine yazılır. Oturum ölünce API `401` döner — capture'ı
> tekrar çalıştır veya `MIMO_COOKIE` güncelle.
>
> İstekler kendi MiMo hesabının kotalarından düşer. Proxy limitleri aşmaz.

---

## Bu nedir?

`Free MiMo API`, **Xiaomi MiMo Studio**'yu standart bir **OpenAI REST API**'si
olarak açan yerel bir FastAPI sunucusudur — chat completions, streaming,
modeller ve agent tarzı tool calling.

OpenCode, Cline, Roo Code, Continue, LiteLLM veya OpenAI SDK'yı
`http://127.0.0.1:8787/v1` adresine çevir; API key olarak herhangi bir
placeholder string kullan.

MiMo bir chat ürünüdür, API değil: tek bir `query` string'i kabul eder. Proxy
IDE/CLI system prompt'larını ve kullanıcının prompt'unu **olduğu gibi mesaj**
olarak gönderir. Geçmiş turlar ve tool şemaları varsayılan olarak metin
dosyalarına bölünerek yüklenir; her parça okunabilir bir `[CONTEXT PART x/y]`
başlığı taşır ve hepsi sitenin `<mimo-files>` listesine girer. Cevaptaki tool
çağrılarını ayıklar ve OpenAI formatında döndürür.

Not: düz `/bot/chat` ve `/react/chat` uçlarında model yüklenen dosyanın içeriğini
her zaman okuyamayabilir (dosya araçları sadece MiMo Claw'da var). Bu yüzden
yükleme başarısız olursa proxy otomatik olarak satır içi yola düşer. Tamamen
satır içi davranış için `upload_context: false` yap.

---

## ✨ Özellikler

| Özellik | Detay |
|---|---|
| **OpenAI Chat Completions** | `POST /v1/chat/completions` — stream & non-stream |
| **OpenAI Responses API** | `POST /v1/responses` — yeni SDK'lar için shim |
| **Models** | `GET /v1/models`, `GET /v1/models/{id}` |
| **Tool calling** | Araç şemaları prompt'a enjekte edilir; `tool_call` blokları geri ayrıştırılır |
| **Paralel tool çağrısı** | Tek cevaptan birden fazla çağrı, index'li `tool_calls` delta'ları |
| **Tool adı eşleme** | Uydurma adlar (`cat`, `bash`, `list_files`) istemcinin gerçek araçlarına çevrilir |
| **Argüman eşleme** | `file` → `path`, `cmd` → `command` ve benzeri alias'lar |
| **Streaming tool çağrısı** | Tool varsa cevap tamponlanır; prose + `tool_calls` + `finish_reason:"tool_calls"` |
| **Reasoning ayrımı** | Satır içi `<think>...</think>` → `reasoning_content` |
| **Stream tekilleştirme** | Üst üste binen upstream delta'ları ve snapshot tekrarları birleştirilir |
| **Sadece thinking cevabı** | `content`e terfi ettirilir; istemci boş cevap almaz |
| **v2 → v3 otomatik fallback** | `/bot/chat` “MiMo Studio updated” derse istek `/react/chat` üzerinde tekrarlanır |
| **Konuşma yaşam döngüsü** | OpenCode sohbeti başına bir MiMo konuşması; sonraki turlarda aynı konuşma kullanılır |
| **Eşzamanlı istek kontrolü** | Upstream tek seferde tek akış ( semaphore ) + isteğe bağlı dakikalık hız sınırı |
| **Transcript sıkıştırma** | Uzun geçmiş ortadan kırpılır, son turlar korunur |
| **Opsiyonel auth** | Loopback'te key gerekmez; dış bind'de otomatik üretilir |
| **Windows helper** | `start.bat` sunucuyu başlatır |

---

## 🚀 Hızlı Başlangıç

```bash
git clone https://github.com/tealaxdevelopers/free-mimo-api.git
cd free-mimo-api

pip install -r requirements.txt
playwright install chromium

python scripts/login_capture.py          # bir kez giriş yap; cookies.json yazılır
cp config.example.json config.json    # Windows: copy config.example.json config.json

python -m mimo_api
```

Sunucu:

```
http://127.0.0.1:8787/v1
```

Sağlık kontrolü:

```bash
curl http://127.0.0.1:8787/health
```

Windows'ta ilk girişten sonra `start.bat`'a çift tıklamak yeterli.

---

## 🍪 Cookie kurulumu

### Seçenek 1 — Playwright ile yakalama (önerilen)

```bash
python scripts/login_capture.py
```

MiMo Studio üzerinde bir Chromium penceresi açılır. Proxy'nin kullanacağı
Xiaomi hesabıyla giriş yap. Script `/open-apis/user/mi/get` `code:0` dönene
kadar bekler, sonra şunları yazar:

- `cookies.json` — tam cookie export'u
- `cookies.txt` — kopyala-yapıştır `Cookie:` header'ı

Tarayıcı profili kalıcıdır (`.mimo_profile/`); sonraki çalıştırmalarda giriş
genellikle hazır gelir.

### Seçenek 2 — tarayıcıdan içe aktar

`xiaomimimo.com` cookie'lerini JSON (`[{name,value,...}]`), Netscape
`cookies.txt` veya düz `a=b; c=d` header'ı olarak dışa aktar, sonra proxy'ye
göster:

```bash
set MIMO_COOKIE_FILE=cookies.txt
```

Gerekli cookie'ler:

| Cookie | Görev |
|---|---|
| `xiaomichatbot_serviceToken` | oturum token'ı |
| `xiaomichatbot_ph` | gray-release / kullanıcı takibi (aynı zamanda query param olarak gider) |
| `userId` | hesap id |

Değerlerdeki çift tırnaklar otomatik temizlenir. `cookies.json` canlı token
taşıdığı için gitignore'dadır.

Oturum ölünce proxy `401 authentication_error` döner; upstream mesajında
Xiaomi login URL'si bulunur. Capture'ı tekrar çalıştır ve sunucuyu yeniden
başlat.

---

## 🔌 İstemci yapılandırması

Her OpenAI uyumlu istemci çalışır. `api_key` ayarlamadıysan API key olarak
herhangi boş olmayan bir string kullanabilirsin.

<details>
<summary><b>OpenCode</b></summary>

`opencode.json`:

```json
{
  "provider": {
    "mimo": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "Free MiMo",
      "options": {
        "baseURL": "http://127.0.0.1:8787/v1",
        "apiKey": "dummy"
      },
      "models": {
        "mimo-v2.6-flash": { "name": "MiMo V2.6 Flash" },
        "mimo-v2.6-pro": { "name": "MiMo V2.6 Pro" },
        "mimo-v2.6-pro-ultraspeed-studio": { "name": "MiMo V2.6 UltraSpeed" }
      }
    }
  }
}
```

</details>

<details>
<summary><b>OpenAI Python SDK</b></summary>

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8787/v1", api_key="dummy")

response = client.chat.completions.create(
    model="mimo-v2.6-flash",
    messages=[{"role": "user", "content": "Merhaba"}],
    stream=True,
)
for chunk in response:
    print(chunk.choices[0].delta.content or "", end="", flush=True)
```

</details>

<details>
<summary><b>Cline / Roo Code / Continue</b></summary>

- Provider: OpenAI Compatible
- Base URL: `http://127.0.0.1:8787/v1`
- API key: `dummy`
- Model: `mimo-v2.6-flash` veya `mimo-v2.6-pro`

</details>

<details>
<summary><b>LiteLLM</b></summary>

```yaml
model_list:
  - model_name: mimo
    litellm_params:
      model: openai/mimo-v2.6-flash
      api_base: http://127.0.0.1:8787/v1
      api_key: dummy
```

</details>

<details>
<summary><b>curl — non-stream</b></summary>

```bash
curl http://127.0.0.1:8787/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"mimo-v2.6-flash","messages":[{"role":"user","content":"Merhaba"}]}'
```

</details>

<details>
<summary><b>curl — stream + tools</b></summary>

```bash
curl -N http://127.0.0.1:8787/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "mimo-v2.6-pro",
    "stream": true,
    "messages": [{"role": "user", "content": "main.py dosyasını oku"}],
    "tools": [{
      "type": "function",
      "function": {
        "name": "read_file",
        "description": "Read a file",
        "parameters": {
          "type": "object",
          "properties": {"path": {"type": "string"}},
          "required": ["path"]
        }
      }
    }]
  }'
```

Beklenen stream sonu:

```
data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_...","type":"function","function":{"name":"read_file","arguments":"{\"path\": \"main.py\"}"}}]},"finish_reason":null}]}
data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}]}
data: [DONE]
```

</details>

---

## 📡 API uç noktaları

| Method | Path | Açıklama |
|---|---|---|
| `GET` | `/health` | sağlık, cookie durumu, model bilgisi |
| `GET` | `/v1/models` | desteklenen model id'leri |
| `GET` | `/v1/models/{id}` | tek model |
| `POST` | `/v1/chat/completions` | OpenAI chat, stream & tools |
| `POST` | `/v1/responses` | Responses API shim |

---

## ⚙️ Yapılandırma

`config.example.json` dosyasını `config.json` olarak kopyala ve düzenle. Her
anahtarın bir ortam değişkeni karşılığı vardır.

| Ayar | Env | Varsayılan | Açıklama |
|---|---|---|---|
| `host` | `HOST` | `127.0.0.1` | bind adresi |
| `port` | `PORT` | `8787` | bind portu |
| `api_key` | `API_KEY` | `null` | istemci bearer token'ı; dış bind'de otomatik üretilir |
| `cookie` | `MIMO_COOKIE` | — | ham `Cookie:` header'ı |
| `cookie_file` | `MIMO_COOKIE_FILE` | `cookies.json` | JSON / Netscape / düz cookie dosyası |
| `default_model` | `MIMO_MODEL` | `mimo-v2.6-flash` | upstream model |
| `enable_thinking` | `MIMO_ENABLE_THINKING` | `true` | MiMo thinking isteği |
| `web_search_status` | `MIMO_WEB_SEARCH` | `0` | `0`/`disabled` kapalı, `1`/`auto`, `2`/`enabled` zorla |
| `react_mode` | `MIMO_REACT_MODE` | `false` | `/bot/chat` yerine `/react/chat` (v3) zorla |
| `max_query_chars` | `MIMO_MAX_QUERY_CHARS` | `100000` | react inline sınırı 102400 karakter (100 KiB) |
| `fastchat_max_query_chars` | `MIMO_FASTCHAT_MAX_QUERY_CHARS` | `48000` | UltraSpeed/fastchat sınırı 49152 karakter (48 KiB) |
| `upload_context` | `MIMO_UPLOAD_CONTEXT` | `true` | geçmiş/tool katmanını metin dosyalarına yükle (başarısızsa inline'a düşer) |
| `inline_query_chars` | `MIMO_INLINE_QUERY_CHARS` | `100000` | ölçülen inline sınır; mesajın kendisi sıkıştırılmaz |
| `max_context_chars` | `MIMO_MAX_CONTEXT_CHARS` | `1000000` | toplam bağlam sınırı (site: 1M token, 100 MB / 50 dosya) |
| `context_file_name` | `MIMO_CONTEXT_FILE_NAME` | `context.txt` | tek dosya adı; bölünürse `context-01.txt`, `context-02.txt` ... |
| `chunk_size_chars` | `MIMO_CHUNK_SIZE_CHARS` | `50000` | her parçanın hedef boyutu (satır sınırında bölünür) |
| `max_context_files` | `MIMO_MAX_CONTEXT_FILES` | `20` | en fazla parça sayısı (site 50'ye izin verir) |
| `progress_batching` | `MIMO_PROGRESS_BATCHING` | `true` | bağlam çok parçalıysa parti parti gönder, `MIMO_CONTINUE`/`MIMO_DONE` takip et |
| `progress_batch_files` | `MIMO_PROGRESS_BATCH_FILES` | `2` | her partide kaç dosya/parça gidecek |
| `max_tool_result_chars` | `MIMO_MAX_TOOL_RESULT_CHARS` | `100000` | tool çıktısı başına sınır |
| `tool_reminder` | `MIMO_TOOL_REMINDER` | `true` | son tura agent hatırlatması ekle |
| `system_as_file` | `MIMO_SYSTEM_AS_FILE` | `false` | IDE/CLI system prompt'unu mesaj yerine dosyaya koy (moderasyon tetiklenirse) |
| `cleanup_conversations` | `MIMO_CLEANUP_CONVERSATIONS` | `true` | süresi dolan / boş kalan MiMo konuşmalarını sil |
| `session_conversations` | `MIMO_SESSION_CONVERSATIONS` | `true` | her sohbet için bir MiMo konuşması aç, turlarda yeniden kullan |
| `session_ttl_minutes` | `MIMO_SESSION_TTL_MINUTES` | `120` | konuşmanın son kullanımdan sonra tutulma süresi |
| `max_concurrent_requests` | `MIMO_MAX_CONCURRENT_REQUESTS` | `1` | aynı anda açık upstream akış sayısı (MiMo tek oturumda tek akış ister) |
| `rate_limit_per_minute` | `MIMO_RATE_LIMIT_PER_MINUTE` | `0` | dakikadaki upstream istek sınırı; `0` = kapalı |
| `auto_continue` | `MIMO_AUTO_CONTINUE` | `false` | kesilen cevabı sürdür |
| `max_continuations` | `MIMO_MAX_CONTINUATIONS` | `2` | sürdürme turu |
| `include_reasoning_nonstream` | `MIMO_INCLUDE_REASONING` | `true` | non-stream cevaba reasoning alanlarını ekle |
| `emit_reasoning_stream` | `MIMO_EMIT_REASONING_STREAM` | `true` | stream'de thinking delta'larını gönder (tüm modeller) |
| `emit_reasoning_alias` | `MIMO_EMIT_REASONING_ALIAS` | `true` | `reasoning_content` yanında `reasoning` alanını da gönder |
| `responses_instructions_as_user` | `MIMO_RESPONSES_INSTRUCTIONS_AS_USER` | `false` | `/v1/responses` içindeki `instructions` alanını system yerine son kullanıcı mesajına inline ekle |
| `request_timeout` | `MIMO_REQUEST_TIMEOUT` | `300` | upstream timeout, saniye |
| `max_retries` | `MIMO_MAX_RETRIES` | `2` | transport / 429 / 5xx tekrar sayısı |
| `proxy` | `MIMO_PROXY` | `null` | upstream HTTP proxy |

### İstek başına ayarlar

```json
{
  "model": "mimo-v2.6-pro",
  "reasoning_effort": "none",
  "mimo": {
    "enable_thinking": false,
    "web_search": 1
  }
}
```

- `reasoning_effort: "none" | "off" | "minimal"` thinking'i kapatır.
- `mimo.enable_thinking`, `mimo.web_search` tek istek için config'i ezer.
  `web_search`: `0`/`1`/`2` veya `disabled`/`auto`/`enabled`. UltraSpeed modelleri her zaman
  thinking ve web search olmadan çalışır.
- `tool_choice: "none"` tools'u kaldırır; isim verilirse tool listesi filtrelenir.
- `max_tokens` `maxTokens` olarak iletilir (MiMo yok sayabilir).

### Desteklenen modeller

`mimo-v2.6-flash`, `mimo-v2.6-pro`, `mimo-v2.6-pro-ultraspeed-studio`,
`mimo-v2-flash`, `mimo-v2-flash-studio`, `mimo-v2-pro`, `mimo-v2-omni`,
`mimo-v2.5-pro`, `mimo-v2.5`, `mimo-v2.1-pro`, `mimo-v2.1-omni`.

`mimo`, `mimo-latest`, `mimo-v2.6`, `xiaomi/mimo-v2.6-pro` gibi alias'lar
otomatik çözülür. Bilinmeyen adlar `default_model`'e düşer.

---

## 🧠 Tool calling nasıl çalışıyor

1. İstemci OpenAI `tools` gönderir.
2. `tool_service.format_tools_system_prompt()` şemaları ve gerekli
   `tool_call` JSON formatını **bağlam dosyasına** yazar.
3. `content_handler.build_prompt()` ikiye ayırır: IDE/CLI system mesajları +
   son kullanıcı mesajı `query` içinde kalır; önceki turlar, assistant tool
   çağrıları ve `tool` çıktıları (call id ve argümanlarıyla) dosyaya gider.
4. MiMo normal metin döndürür. `parse_all_tool_calls()` cevabı şu formatlar
   için tarar:
   - fenced JSON: ` ```json {"tool_call":{"name":...,"arguments":{...}}} ``` `
   - legacy: `TOOL_CALL: isim` + JSON
   - XML: `<invoke name="..."><parameter name="...">...</parameter></invoke>`
   - pseudo-XML: `<tool_call><function=isim><parameter=anahtar>değer</parameter></function></tool_call>`
   - `<tool_use><name>...</name>...</tool_use>`
   - çıplak `{"name":...,"arguments":...}` zarfları
5. Uydurma tool adları intent gruplarına (`read`, `write`, `edit`, `list`,
   `shell`, `search`) göre eşlenir ve gerçek istemci aracına çevrilir.
   Argüman anahtarları hedef şemaya göre yeniden yazılır.
6. Stream: tool varsa cevap tamponlanır; prose delta'sı (varsa), tüm çağrıları
   index'li taşıyan tek bir `tool_calls` delta'sı ve `finish_reason:"tool_calls"`
   ile final chunk gönderilir.

Model tool çağrısını `<think>` içine koyarsa reasoning tamponu da taranır.
Cevabın tamamı sadece thinking ise `content`e terfi ettirilir.

---

## 🏗️ Mimari

```
İstemci (OpenCode / Cline / SDK)
        │  OpenAI isteği
        ▼
┌─────────────────────────────────────┐
│           FastAPI facade            │  mimo_api/server.py
│                                     │
│  content_handler  → tek query       │
│  tool_service     → prompt + parser │
│  mimo_client      → auth, SSE, think│
│  config           → cookie + flags  │
└─────────────────────────────────────┘
        │  POST /open-apis/bot/chat     (v2)
        │  retry /open-apis/react/chat  (v3)
        │  UltraSpeed: /fastchat/open-apis/bot/chat
        ▼
   aistudio.xiaomimimo.com
```

---

## 📁 Proje yapısı

```
mimo_api/              proxy; `python -m mimo_api` ile başlar
  server.py            FastAPI uygulaması ve OpenAI tarzı uç noktalar
  mimo_client.py       MiMo iletişimi, bağlam dosyası yükleme, protokol fallback'i, konuşma yaşam döngüsü
  prompt.py            Prompt: satır içi metin veya bağlam dosyası
  stream.py            SSE olayları → temiz content/reasoning (think ayrımı, replay temizliği)
  errors.py            MiMoError ve benzerleri
  tool_service.py      tool prompt'u ve tool-call parser'ı
  content_handler.py   OpenAI mesajları → tek upstream query
  config.py            config.json / ortam değişkenleri / cookie'ler
  sse.py               artımlı SSE parser'ı
scripts/               login_capture.py, live_check.py, live_server_check.py, live_upload_check.py,
                       cleanup_conversations.py (birikmiş "API Chat" konuşmalarını temizler; --apply ile siler)
tests/                 pytest paketi (ağ gerekmez)
```

---

## 🔬 Upstream notları

MiMo Studio bundle'ından çıkarıldı:

| Adım | Uç nokta | Not |
|---|---|---|
| Oturum kontrolü | `GET /open-apis/user/mi/get` | `code:0` = giriş OK |
| Konuşma aç | `POST /open-apis/chat/conversation/save` | `{conversationId,title,type:"chat"}` |
| Chat v2 | `POST /open-apis/bot/chat?xiaomichatbot_ph=...` | varsayılan |
| Chat v3 / react | `POST /open-apis/react/chat` | reasoning/tool olay düzeni |
| UltraSpeed | `POST /fastchat/open-apis/chat/conversation/save` · `/fastchat/open-apis/bot/chat` · `/fastchat/open-apis/chat/conversation/delete` | ayrı backend; asla `react/chat` değil; konuşma `type` değeri yine `"chat"`; thinking ve web search kapalı |
| Konuşma sil | `POST /open-apis/chat/conversation/delete` | gövde `[conversationId]` |

- `webSearchStatus` string enum'dur: `"disabled" | "auto" | "enabled"`. Site satır içi `<think>`
  etiketlerini NUL karakterleriyle çerçeveler; proxy bunları temizler.
- `conversationId` ve `msgId`: `md5(uuid + ms + random32)` → 32 karakter hex.
- Chat uç noktası **imzalı değil**. Site yalnızca
  `/open-apis/user/feedback` çağrısını `X-Sign` / `X-Timestamp` /
  `X-Key-Epoch` ile imzalar.
- Her POST `?xiaomichatbot_ph=<cookie değeri>` taşır; site davranışı aynen
  kopyalandı.
- SSE olayları: `dialogId`, `message`, `usage`, `finish`, `error`,
  `sensitive_query`, `sensitive_title`, `tip_ratio`, `tip_truncate`,
  `quota_alert`, `web_search`, `doc`.
- v2 “MiMo Studio updated / refresh your page” işaretini dönerse site v3'e
  geçer. Proxy de aynısını otomatik yapar.
- `usage` upstream'den gelir; kısa promptlarda bile ~3.8k prompt token görünür
  çünkü MiMo kendi system bağlamını sayar.

---

## 🧪 Test

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

Canlı kontroller (`cookies.json` gerekir):

```bash
python scripts/live_check.py "tek cümlelik cevap ver"
python scripts/live_server_check.py
```

`scripts/live_server_check.py` OpenAI facade'ını uçtan uca dener: non-stream içerik,
stream metin, stream tool çağrısı ve usage. Gerçek oturumla doğrulandı:

- non-stream `2+2` → `"4"`
- stream `1'den 3'e say` → `1 2 3`
- stream tool prompt'u → `read_file`, `{"path":"main.py"}`
- responses shim → `output_text:"4"`
- tool sonucu devamı → tool çıktısından doğru cevap

---

## ❓ SSS

**Xiaomi hesabı gerekli mi?**
Evet. Giriş yapmış bir MiMo Studio oturumu tüm kimlik doğrulamadır. Alınacak
genel bir API key yok.

**Cookie öldü, ne yapayım?**
`python scripts/login_capture.py` tekrar çalıştır veya yeni cookie'leri dışa aktarıp
`MIMO_COOKIE` / `MIMO_COOKIE_FILE` ver. Sunucuyu yeniden başlat ki yeni cookie
yüklensin.

**Hangi modeli kullanmalıyım?**
`mimo-v2.6-flash` hızlı varsayılan. `mimo-v2.6-pro` daha güçlü.
`mimo-v2.6-pro-ultraspeed-studio` hız varyantı.

**`content` neden boş?**
Boş olmamalı: sadece thinking'ten oluşan cevaplar `content`e terfi ettirilir.
Yine boşsa istek upstream'de filtrelenmiştir (`sensitive_query`) ya da model
sadece tool çağrısı döndürmüştür; o durumda `tool_calls` doludur.

**Tool çağrıları tetiklenmiyor.**
İstemcinin gerçekten `tools` gönderdiğini, `tool_choice`'ın `"none"`
olmadığını ve tool açıklamasının net olduğunu kontrol et. Parser JSON, legacy
`TOOL_CALL:`, XML `invoke` ve `tool_use` şekillerini destekler; normal prose
içindeki belirsiz JSON bilinçli olarak yok sayılır.

**Sunucu 429 dönüyor.**
Hesabın MiMo kotası/limiti doldu. Sıfırlanmasını bekle veya farklı oturum
kullan. `quota_alert` 429'a eşlenir.

**Sunucu 403 dönüyor.**
Hesap kısıtlı (`451`/`461` upstream). Bu hesap seviyesinde bir durum, proxy
hatası değil.

**"Sorry, the text you sent is too long!" hatası alıyorum.**
Mesaj (system + kullanıcı prompt'u) hiçbir zaman sıkıştırılmaz veya dosyaya
taşınmaz; uzun olan kısım zaten geçmiş/tool katmanıdır ve `context.txt` olarak
yüklenir. Dosya yüklenemezse yalnızca bu katman sıkıştırılarak satır içi yedek
yola geçilir. `python scripts/live_upload_check.py` ile dosya yolunu deneyebilirsin.

**Görsel veya dosya eki destekliyor mu?**
İstemcinin görselleri ve dosyaları hâlâ iletilmez (“atlandı” notuyla girer). Proxy yalnızca kendi bağlam
dosyasını yükler.

**İnternete açabilir miyim?**
`api_key` ayarla. Loopback dışı bind'de boş key otomatik üretilir ve
`.api_key` dosyasına yazılır; istemciler `Authorization: Bearer <key>`
göndermelidir.

**MiMo tarafında kaç konuşma açılıyor?**
Her OpenCode sohbeti için bir tane. Proxy, istemcinin geri gönderdiği assistant
mesajlarının parmak izinden sohbeti tanır ve aynı MiMo `conversationId`'yi kullanır.
İki ayrı sohbet ilk mesajda aynı "merhaba"ı yazsa bile karışmaz; çünkü eşleştirme
yalnızca proxy'nin ürettiği benzersiz assistant cevapları üzerinden yapılır.
Sonraki turlarda yalnızca yeni mesajlar upstream'e gider; eski turlar MiMo konuşmasında
zaten durur. Süre dolan konuşmalar (`session_ttl_minutes`) silinir. İstemci başlık
(`X-MiMo-Session`, `X-OpenCode-Session`, `X-Session-ID`, `X-Conversation-ID`) veya
gövde alanı (`session_id`, `conversation_id`) ile kimliği kendisi de belirtebilir.

**`sensitive_query: I can't answer that question right now...` geliyor.**
MiMo tarafı, IDE/CLI system prompt'undaki ajan/kimlik talimatlarını moderasyona
takabilir. Proxy bunu yakalar ve **bir kez** system bloğunu ekli dosyaya alıp
yeniden dener. Kalıcı olarak dosyada tutmak istersen `system_as_file: true` yap.
Dosya eki artık sitenin kendi `<mimo-files>` formatıyla gönderiliyor.

**Aynı anda birden fazla sohbet açınca bazıları neden boş kalıyor?**
MiMo cookie oturumu aynı anda birden fazla chat akışını kaldırmaz.
`max_concurrent_requests: 1` (varsayılan) upstream isteklerini sıraya sokar;
`rate_limit_per_minute` ile dakikalık üst sınır da koyabilirsin.

---

## 🚧 Sınırlar

- Görsel, ses ve dosya yüklenmez; yalnızca metin iletilir.
- Her OpenCode sohbeti bir MiMo konuşması açar; sonraki turlar aynı konuşmayı kullanır.
- System/user mesajı query'de kalır; geçmiş/tool katmanı varsayılan olarak parçalı
  `.txt` dosyalarına yüklenir. Yükleme okunamazsa satır içi yedek kullanılır.
- `react_mode` deneyseldir; MiMo isterse v2 otomatik v3'e geçer.
- Site değişiklikleri endpoint/olay adlarını değiştirebilir; müdahale noktaları
  `mimo_api/mimo_client.py` (endpoint'ler) ve `mimo_api/stream.py` (olay adları).
- İstekler MiMo hesabının kendi kotalarından düşer.

---

## 🔒 Güvenlik notları

- Varsayılan bind `127.0.0.1`.
- `api_key` olmadan dış bind, rastgele bir key üretir ve `.api_key` dosyasına
  kaydeder; terminale yalnızca maskelenmiş bir önek yazılır.
- `cookies.json` / `cookies.txt` canlı oturum token'ı taşır ve gitignore'dadır.
  Commit etme, paylaşma.
- CORS yerel araçlar için açıktır; sunucu dışa açıldığında erişim sınırı
  `api_key`'dir.

---

## License

MIT © 2026 Tealax
