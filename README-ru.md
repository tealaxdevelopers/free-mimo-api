<div align="center">

# Free MiMo API

**OpenAI-совместимый agent-прокси для [aistudio.xiaomimimo.com](https://aistudio.xiaomimimo.com/#/c)**
Cookie-сессия · streaming · настоящий tool calling · без upstream API-ключа

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue?logo=python)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110%2B-009688?logo=fastapi)](https://fastapi.tiangolo.com/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

🌐 **[English](README.md)** · **[Türkçe](README-tr.md)**

</div>

## ⚠️ Важно: прокси нужна cookie-сессия

> У MiMo Studio нет публичного chat API. Прокси использует те же эндпоинты,
> что и сайт, а аутентификация — это cookie **залогиненной браузерной
> сессии**. Один раз запусти `python scripts/login_capture.py`, войди в аккаунт, и
> cookie сохранятся в `cookies.json`. Когда сессия истекает, API отвечает
> `401` — запусти захват снова или обнови `MIMO_COOKIE`.
>
> Запросы расходуют квоты твоего аккаунта MiMo. Прокси не обходит лимиты.

---

## Что это?

`Free MiMo API` — локальный FastAPI-сервер, который оборачивает **Xiaomi MiMo
Studio** и отдаёт его как стандартный **OpenAI REST API**: chat completions,
streaming, список моделей и agent-style tool calling.

Направь OpenCode, Cline, Roo Code, Continue, LiteLLM или OpenAI SDK на
`http://127.0.0.1:8787/v1` и используй любую заглушку в качестве API-ключа.

MiMo — это чат-продукт, а не API: он принимает одну строку `query`. Прокси
схлопывает весь OpenAI-транскрипт (system prompt, tools, вызовы инструментов
ассистента, результаты инструментов) в один структурированный query, затем
вытаскивает вызовы инструментов из ответа и возвращает их в формате OpenAI.

---

## ✨ Возможности

| Возможность | Детали |
|---|---|
| **OpenAI Chat Completions** | `POST /v1/chat/completions` — stream и non-stream |
| **OpenAI Responses API** | `POST /v1/responses` — shim для новых SDK |
| **Модели** | `GET /v1/models`, `GET /v1/models/{id}` |
| **Tool calling** | Схемы инструментов внедряются в prompt; блоки `tool_call` разбираются обратно |
| **Параллельные вызовы** | Несколько вызовов из одного ответа, индексированные `tool_calls`-дельты |
| **Маппинг имён инструментов** | Выдуманные имена (`cat`, `bash`, `list_files`) переводятся в реальные инструменты клиента |
| **Маппинг аргументов** | `file` → `path`, `cmd` → `command` и похожие алиасы |
| **Streaming tool calls** | При наличии tools ответ буферизуется, затем prose + `tool_calls` + `finish_reason:"tool_calls"` |
| **Разделение reasoning** | Инлайн `<think>...</think>` → `reasoning_content` |
| **Дедупликация стрима** | Перекрывающиеся дельты upstream и повторы снапшота схлопываются |
| **Ответы только из thinking** | Повышаются до `content`, клиент не получает пустой ответ |
| **Авто-fallback v2 → v3** | Если `/bot/chat` отвечает “MiMo Studio updated”, запрос повторяется на `/react/chat` |
| **Жизненный цикл диалога** | Один диалог MiMo на запрос, удаляется после ответа |
| **Сжатие транскрипта** | Длинная история обрезается посередине, последние ходы сохраняются |
| **Опциональная auth** | На loopback ключ не нужен; на внешнем bind генерируется автоматически |
| **Windows helper** | `start.bat` запускает сервер |

---

## 🚀 Быстрый старт

```bash
git clone https://github.com/tealaxdevelopers/free-mimo-api.git
cd free-mimo-api

pip install -r requirements.txt
playwright install chromium

python scripts/login_capture.py          # войди один раз; появится cookies.json
cp config.example.json config.json    # Windows: copy config.example.json config.json

python -m mimo_api
```

Сервер:

```
http://127.0.0.1:8787/v1
```

Проверка:

```bash
curl http://127.0.0.1:8787/health
```

На Windows после первого входа достаточно двойного клика по `start.bat`.

---

## 🍪 Настройка cookie

### Вариант 1 — захват через Playwright (рекомендуется)

```bash
python scripts/login_capture.py
```

Откроется окно Chromium на MiMo Studio. Войди в тот Xiaomi-аккаунт, который
должен использовать прокси. Скрипт ждёт, пока `/open-apis/user/mi/get`
вернёт `code:0`, затем пишет:

- `cookies.json` — полный экспорт cookie
- `cookies.txt` — готовый `Cookie:` header

Профиль браузера сохраняется (`.mimo_profile/`), поэтому при следующих
запусках вход обычно уже есть.

### Вариант 2 — импорт из браузера

Экспортируй cookie для `xiaomimimo.com` в JSON (`[{name,value,...}]`),
Netscape `cookies.txt` или обычный header `a=b; c=d`, затем укажи прокси:

```bash
set MIMO_COOKIE_FILE=cookies.txt
```

Нужные cookie:

| Cookie | Назначение |
|---|---|
| `xiaomichatbot_serviceToken` | токен сессии |
| `xiaomichatbot_ph` | gray-release / трекинг пользователя (также уходит query-параметром) |
| `userId` | id аккаунта |

Кавычки вокруг значений снимаются автоматически. `cookies.json` находится в
`.gitignore`, потому что содержит живой токен сессии.

Когда сессия умирает, прокси возвращает `401 authentication_error`, а в
сообщении upstream есть ссылка на Xiaomi login. Запусти захват снова и
перезапусти сервер.

---

## 🔌 Настройка клиента

Подходит любой OpenAI-совместимый клиент. API-ключом может быть любая
непустая строка, если ты не задал `api_key`.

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
    messages=[{"role": "user", "content": "Привет"}],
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
- Model: `mimo-v2.6-flash` или `mimo-v2.6-pro`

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
  -d '{"model":"mimo-v2.6-flash","messages":[{"role":"user","content":"Привет"}]}'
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
    "messages": [{"role": "user", "content": "Прочитай main.py"}],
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

Ожидаемый хвост:

```
data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_...","type":"function","function":{"name":"read_file","arguments":"{\"path\": \"main.py\"}"}}]},"finish_reason":null}]}
data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}]}
data: [DONE]
```

</details>

---

## 📡 Эндпоинты

| Method | Path | Описание |
|---|---|---|
| `GET` | `/health` | здоровье, наличие cookie, подсказка по модели |
| `GET` | `/v1/models` | поддерживаемые id моделей |
| `GET` | `/v1/models/{id}` | одна модель |
| `POST` | `/v1/chat/completions` | OpenAI chat, stream и tools |
| `POST` | `/v1/responses` | shim Responses API |

---

## ⚙️ Конфигурация

Скопируй `config.example.json` в `config.json` и редактируй. У каждого ключа
есть переменная окружения.

| Ключ | Env | По умолчанию | Описание |
|---|---|---|---|
| `host` | `HOST` | `127.0.0.1` | адрес bind |
| `port` | `PORT` | `8787` | порт |
| `api_key` | `API_KEY` | `null` | bearer-токен клиента; генерируется на внешнем bind |
| `cookie` | `MIMO_COOKIE` | — | сырой `Cookie:` header |
| `cookie_file` | `MIMO_COOKIE_FILE` | `cookies.json` | JSON / Netscape / обычный cookie-файл |
| `default_model` | `MIMO_MODEL` | `mimo-v2.6-flash` | upstream-модель |
| `enable_thinking` | `MIMO_ENABLE_THINKING` | `true` | запрашивать thinking у MiMo |
| `web_search_status` | `MIMO_WEB_SEARCH` | `0` | `0`/`disabled` выкл, `1`/`auto`, `2`/`enabled` принудительно |
| `react_mode` | `MIMO_REACT_MODE` | `false` | принудительно `/react/chat` (v3) вместо `/bot/chat` |
| `max_query_chars` | `MIMO_MAX_QUERY_CHARS` | `96000` | лимит схлопнутого prompt |
| `upload_context` | `MIMO_UPLOAD_CONTEXT` | `true` | загружать длинный prompt текстовым файлом вместо отправки в тексте |
| `inline_query_chars` | `MIMO_INLINE_QUERY_CHARS` | `30000` | максимальный query в тексте; выше контекст уходит файлом |
| `max_context_chars` | `MIMO_MAX_CONTEXT_CHARS` | `300000` | лимит загружаемого файла контекста |
| `context_file_name` | `MIMO_CONTEXT_FILE_NAME` | `context.txt` | имя этого файла |
| `max_tool_result_chars` | `MIMO_MAX_TOOL_RESULT_CHARS` | `24000` | лимит на вывод одного инструмента |
| `tool_reminder` | `MIMO_TOOL_REMINDER` | `true` | добавить agent-напоминание в последний ход |
| `cleanup_conversations` | `MIMO_CLEANUP_CONVERSATIONS` | `true` | удалять диалог MiMo после ответа |
| `auto_continue` | `MIMO_AUTO_CONTINUE` | `false` | продолжать обрезанные ответы |
| `max_continuations` | `MIMO_MAX_CONTINUATIONS` | `2` | число раундов продолжения |
| `include_reasoning_nonstream` | `MIMO_INCLUDE_REASONING` | `true` | добавлять `reasoning_content` в non-stream |
| `emit_reasoning_stream` | `MIMO_EMIT_REASONING_STREAM` | `false` | стримить `reasoning_content`-дельты |
| `request_timeout` | `MIMO_REQUEST_TIMEOUT` | `300` | таймаут upstream, секунды |
| `max_retries` | `MIMO_MAX_RETRIES` | `2` | повторы на transport / 429 / 5xx |
| `proxy` | `MIMO_PROXY` | `null` | HTTP-прокси для upstream |

### Опции на один запрос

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

- `reasoning_effort: "none" | "off" | "minimal"` просит MiMo не думать.
- `mimo.enable_thinking`, `mimo.web_search` переопределяют конфиг на запрос.
  `web_search` принимает `0`/`1`/`2` или `disabled`/`auto`/`enabled`. Модели UltraSpeed всегда
  работают без thinking и web search.
- `tool_choice: "none"` убирает tools; именованная функция фильтрует список.
- `max_tokens` передаётся как `maxTokens` (MiMo может проигнорировать).

### Поддерживаемые модели

`mimo-v2.6-flash`, `mimo-v2.6-pro`, `mimo-v2.6-pro-ultraspeed-studio`,
`mimo-v2-flash`, `mimo-v2-flash-studio`, `mimo-v2-pro`, `mimo-v2-omni`,
`mimo-v2.5-pro`, `mimo-v2.5`, `mimo-v2.1-pro`, `mimo-v2.1-omni`.

Алиасы вроде `mimo`, `mimo-latest`, `mimo-v2.6`, `xiaomi/mimo-v2.6-pro`
разрешаются автоматически. Неизвестные имена падают на `default_model`.

---

## 🧠 Как работает tool calling

1. Клиент отправляет OpenAI `tools`.
2. `tool_service.format_tools_system_prompt()` рендерит схемы и обязательный
   формат `tool_call` JSON в system-блок.
3. `content_handler.process_messages_for_mimo()` схлопывает транскрипт:
   system-сообщения, ходы user, вызовы инструментов ассистента и выводы
   `tool` вместе с call id и аргументами.
4. MiMo отвечает обычным текстом. `parse_all_tool_calls()` ищет в ответе:
   - fenced JSON: ` ```json {"tool_call":{"name":...,"arguments":{...}}} ``` `
   - legacy: `TOOL_CALL: имя` + JSON
   - XML: `<invoke name="..."><parameter name="...">...</parameter></invoke>`
   - `<tool_use><name>...</name>...</tool_use>`
   - голые конверты `{"name":...,"arguments":...}`
5. Выдуманные имена инструментов сопоставляются с intent-группами (`read`,
   `write`, `edit`, `list`, `shell`, `search`) и заменяются реальным
   инструментом клиента. Ключи аргументов переписываются под целевую схему.
6. Stream: при наличии tools ответ буферизуется, затем отправляются prose-дельта
   (если есть), одна `tool_calls`-дельта со всеми вызовами и индексом, и
   финальный чанк с `finish_reason:"tool_calls"`.

Если модель положила вызов инструмента внутрь `<think>`, буфер рассуждений
тоже парсится. Если весь ответ состоит из thinking, он повышается до `content`.

---

## 🏗️ Архитектура

```
Клиент (OpenCode / Cline / SDK)
        │  OpenAI-запрос
        ▼
┌─────────────────────────────────────┐
│           FastAPI facade            │  mimo_api/server.py
│                                     │
│  content_handler  → один query      │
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

## 📁 Структура проекта

```
mimo_api/              сам прокси, запускается `python -m mimo_api`
  server.py            FastAPI-приложение и OpenAI-подобные эндпоинты
  mimo_client.py       транспорт MiMo, загрузка файла контекста, fallback протокола, жизненный цикл диалога
  prompt.py            Prompt: текст в запросе или файл контекста
  stream.py            SSE-события → чистый content/reasoning (think, дедупликация повторов)
  errors.py            MiMoError и родственные исключения
  tool_service.py      tool-промпт и парсер tool call
  content_handler.py   сообщения OpenAI → один upstream-запрос
  config.py            config.json / переменные окружения / cookie
  sse.py               инкрементальный SSE-парсер
scripts/               login_capture.py, live_check.py, live_server_check.py, live_upload_check.py
tests/                 набор pytest (сеть не нужна)
```

---

## 🔬 Заметки об upstream

Извлечено из бандла MiMo Studio:

| Шаг | Эндпоинт | Заметка |
|---|---|---|
| Проверка сессии | `GET /open-apis/user/mi/get` | `code:0` = вход выполнен |
| Создать диалог | `POST /open-apis/chat/conversation/save` | `{conversationId,title,type:"chat"}` |
| Чат v2 | `POST /open-apis/bot/chat?xiaomichatbot_ph=...` | по умолчанию |
| Чат v3 / react | `POST /open-apis/react/chat` | раскладка reasoning/tool-событий |
| UltraSpeed | `POST /fastchat/open-apis/chat/conversation/save` · `/fastchat/open-apis/bot/chat` · `/fastchat/open-apis/chat/conversation/delete` | отдельный бэкенд; никогда не `react/chat`; `type` диалога по-прежнему `"chat"`; thinking и web search выключены |
| Удалить диалог | `POST /open-apis/chat/conversation/delete` | тело `[conversationId]` |

- `webSearchStatus` — строковый enum: `"disabled" | "auto" | "enabled"`. Сайт обрамляет inline-теги
  `<think>` NUL-символами; прокси их вырезает.
- `conversationId` и `msgId`: `md5(uuid + ms + random32)` → 32-символьный hex.
- Эндпоинт чата **не подписывается**. Сайт подписывает только
  `/open-apis/user/feedback` через `X-Sign` / `X-Timestamp` / `X-Key-Epoch`.
- Каждый POST несёт `?xiaomichatbot_ph=<значение cookie>`, как на сайте.
- SSE-события: `dialogId`, `message`, `usage`, `finish`, `error`,
  `sensitive_query`, `sensitive_title`, `tip_ratio`, `tip_truncate`,
  `quota_alert`, `web_search`, `doc`.
- Если v2 возвращает маркер “MiMo Studio updated / refresh your page”, сайт
  повторяет запрос на v3. Прокси делает то же автоматически.
- `usage` приходит от upstream; даже короткие промпты показывают ~3.8k
  prompt-токенов, потому что MiMo считает свой system-контекст.

---

## 🧪 Тестирование

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

Живые проверки (нужен `cookies.json`):

```bash
python scripts/live_check.py "ответь одним предложением"
python scripts/live_server_check.py
```

`scripts/live_server_check.py` прогоняет OpenAI facade end-to-end: non-stream контент,
stream-текст, stream tool call и usage. Проверено на реальной сессии:

- non-stream `2+2` → `"4"`
- stream `посчитай до 3` → `1 2 3`
- stream tool prompt → `read_file` с `{"path":"main.py"}`
- responses shim → `output_text:"4"`
- продолжение после результата инструмента → корректный ответ по выводу

---

## ❓ FAQ

**Нужен ли Xiaomi-аккаунт?**
Да. Залогиненная сессия MiMo Studio — это вся аутентификация. Публичного
API-ключа получить нельзя.

**Cookie истекли — что делать?**
Запусти `python scripts/login_capture.py` снова или экспортируй свежие cookie и задай
`MIMO_COOKIE` / `MIMO_COOKIE_FILE`. Перезапусти сервер, чтобы он загрузил
новые cookie.

**Какую модель выбрать?**
`mimo-v2.6-flash` — быстрый дефолт. `mimo-v2.6-pro` — сильнее.
`mimo-v2.6-pro-ultraspeed-studio` — скоростной вариант.

**Почему `content` пустой?**
Так быть не должно: ответы только из thinking повышаются до `content`. Если
пусто всё равно, запрос отфильтрован upstream (`sensitive_query`) или модель
вернула только tool call — тогда заполнен `tool_calls`.

**Tool calls не срабатывают.**
Проверь, что клиент реально шлёт `tools`, `tool_choice` не `"none"` и описание
инструмента понятное. Парсер поддерживает JSON, legacy `TOOL_CALL:`, XML
`invoke` и `tool_use`; неоднозначный JSON в обычном тексте намеренно
игнорируется.

**Сервер отвечает 429.**
Квота или rate limit аккаунта MiMo исчерпаны. Дождись сброса или используй
другую сессию. `quota_alert` маппится в 429.

**Сервер отвечает 403.**
Аккаунт ограничен (`451`/`461` upstream). Это состояние аккаунта, не баг
прокси.

**Получаю "Sorry, the text you sent is too long!".**
MiMo отклоняет длинный текст запроса. Если prompt больше `inline_query_chars`, прокси загружает
system prompt, описания инструментов и историю текстовым файлом (`context.txt`, та же загрузка, что в
веб-интерфейсе) и автоматически переключается на это после такой ошибки. Если загрузка не удалась,
используется более короткий prompt в тексте. Проверка: `python scripts/live_upload_check.py`;
при необходимости уменьши `inline_query_chars`.

**Поддерживаются ли изображения и файлы?**
Изображения и файлы клиента по-прежнему не передаются (в prompt остаётся пометка “omitted”). Прокси
загружает только собственный файл контекста.

**Можно ли выставить наружу?**
Задай `api_key`. На внешнем bind пустой ключ генерируется автоматически и
сохраняется в `.api_key`; клиенты должны слать
`Authorization: Bearer <key>`.

**Почему один диалог на запрос?**
Прокси остаётся stateless, а транскрипт клиента — единственный источник
истины. Диалог удаляется после ответа (`cleanup_conversations`).

---

## 🚧 Ограничения

- Изображения, аудио и файлы не загружаются; передаётся только текст.
- Каждый запрос создаёт и удаляет диалог MiMo.
- Prompt больше `inline_query_chars` уходит загруженным файлом контекста; самая старая часть транскрипта
  сжимается только сверх `max_context_chars` (для текстовых попыток — `max_query_chars`).
- `react_mode` экспериментален; v2 автоматически переходит на v3, если MiMo
  просит.
- Изменения сайта могут переименовать эндпоинты или события; точки правки —
  `mimo_api/mimo_client.py` (эндпоинты) и `mimo_api/stream.py` (имена событий).
- Запросы расходуют квоты аккаунта MiMo.

---

## 🔒 Безопасность

- По умолчанию bind — `127.0.0.1`.
- Внешний bind без `api_key` генерирует случайный ключ и сохраняет его в
  `.api_key`; в терминал выводится только замаскированный префикс.
- `cookies.json` / `cookies.txt` содержат живой токен сессии и находятся в
  `.gitignore`. Не коммить и не передавай их.
- CORS открыт для локальных инструментов; при внешнем доступе граница — это
  `api_key`.

---

## License

MIT © 2026 Tealax
