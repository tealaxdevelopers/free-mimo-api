"""MiMo Studio upstream client.

The site is a cookie-authenticated chat product. The proxy keeps one MiMo
conversation per chat session (see ``session_store``), posts the flattened
prompt to ``/open-apis/bot/chat`` (v2) or ``/open-apis/react/chat`` (v3), and
normalizes the site's SSE events into plain content/reasoning/usage deltas.
Upstream calls are serialised because the cookie serves one chat stream at a time.

UltraSpeed models are served by a separate backend mounted under ``/fastchat``:
conversation save/delete and the chat call all use that prefix, and they never go
to ``react/chat`` (the site answers "模型名称错误"). The site's own client sends
the conversation type ``"chat"`` for UltraSpeed too.

No request signing is required by the chat endpoint: the site only signs
``/open-apis/user/feedback``. Cookies are the whole auth story.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import time
import uuid
from dataclasses import dataclass
from typing import Any, AsyncGenerator, Dict, List, Optional, Set, Tuple, Union
from urllib.parse import quote

import httpx

from .config import CONFIG, WEB_SEARCH_MODES, parse_web_search
from .errors import MiMoError, UploadError, UpgradeRequested, looks_too_long
from .prompt import Prompt, attachment_block, chunk_name
from .sse import SSEParser
from .stream import StreamNormalizer, as_int

logger = logging.getLogger("mimo.client")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
)

CHAT_PATH = "/open-apis/bot/chat"  # v2, the default
REACT_PATH = "/open-apis/react/chat"  # v3
FASTCHAT_PREFIX = "/fastchat"  # UltraSpeed backend
CONVERSATION_PATH = "/open-apis/chat/conversation"
RESOURCE_PATH = "/open-apis/resource"  # file upload


def chat_path(protocol: str) -> str:
    """Chat endpoint for ``protocol``: ``bot`` (v2), ``react`` (v3) or ``fastchat`` (UltraSpeed)."""
    if protocol == "fastchat":
        return FASTCHAT_PREFIX + CHAT_PATH
    return REACT_PATH if protocol == "react" else CHAT_PATH


def conversation_path(action: str, fastchat: bool) -> str:
    return (FASTCHAT_PREFIX if fastchat else "") + f"{CONVERSATION_PATH}/{action}"


@dataclass(frozen=True)
class _Attempt:
    """One way to send a prompt: ``inline`` text or an uploaded context ``file``."""

    kind: str
    prompt: Union[str, Prompt]
    max_chars: int = 0

    def inline_text(self) -> str:
        return self.prompt if isinstance(self.prompt, str) else self.prompt.inline(self.max_chars)


class _SwitchProtocol(Exception):
    """This endpoint cannot serve the request; retry another protocol in the same conversation."""

    def __init__(self, target: str, reason: str = "") -> None:
        super().__init__(reason or f"switching to {target}")
        self.target = target


def _conversation_id() -> str:
    seed = f"{uuid.uuid4()}_{int(time.time() * 1000)}_{random.getrandbits(32)}"
    return hashlib.md5(seed.encode("utf-8")).hexdigest()


def _is_ultra_model(model: str) -> bool:
    return "ultraspeed" in (model or "").lower()


def _cookie_value(cookie_header: str, name: str) -> str:
    for part in cookie_header.split(";"):
        key, _, value = part.strip().partition("=")
        if key.strip() == name:
            return value.strip()
    return ""


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "enabled")
    return bool(value)


def _web_search_mode(value: Any) -> str:
    """The site's web-search enum string ("disabled" / "auto" / "enabled") for 0/1/2, a bool or a name."""
    return WEB_SEARCH_MODES[parse_web_search(value) or 0]


def _unit_interval(value: Any) -> Optional[float]:
    """The site accepts temperature/topP in [0, 1]; OpenAI clients may send up to 2."""
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return None


def build_chat_payload(
    query: str,
    conversation_id: str,
    model: str,
    *,
    thinking: bool,
    web_search: str,
    temperature: Optional[float] = None,
    top_p: Optional[float] = None,
    max_tokens: Optional[int] = None,
    previous_dialogue_id: Optional[int] = None,
    multi_medias: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    model_config: Dict[str, Any] = {
        "enableThinking": thinking,
        "webSearchStatus": web_search,
        "model": model,
    }
    temp, top = _unit_interval(temperature), _unit_interval(top_p)
    if temperature is not None and temp is not None:
        model_config["temperature"] = temp
    if top_p is not None and top is not None:
        model_config["topP"] = top
    if max_tokens is not None and as_int(max_tokens) > 0:
        model_config["maxTokens"] = as_int(max_tokens)

    payload: Dict[str, Any] = {
        "msgId": _conversation_id(),
        "conversationId": conversation_id,
        "query": query,
        "isEditedQuery": False,
        "modelConfig": model_config,
        "multiMedias": list(multi_medias or []),
    }
    if previous_dialogue_id is not None:
        payload["previousDialogueId"] = as_int(previous_dialogue_id)
    return payload


class MiMoClient:
    def __init__(self) -> None:
        self.base_url = CONFIG.base_url.rstrip("/")
        self._auth_checked_at = 0.0
        self.react_enabled: Optional[bool] = None
        # Lowered when MiMo refuses an inline query as too long (see _learn_limit).
        self._learned_limit: Optional[int] = None
        # Strong references: asyncio only keeps weak ones, so a pending cleanup could be collected.
        self._cleanup_tasks: Set["asyncio.Task[bool]"] = set()
        # MiMo's cookie session serves one chat stream at a time. Parallel requests
        # otherwise leave some chats empty / unanswered (the reference proxy does the same).
        self._semaphore = asyncio.Semaphore(max(1, CONFIG.max_concurrent_requests))
        self._rate_timestamps: List[float] = []
        self._rate_lock = asyncio.Lock()

    # ---------------------------------------------------------------- concurrency
    async def _acquire_slot(self) -> None:
        await self._semaphore.acquire()
        limit = max(0, CONFIG.rate_limit_per_minute)
        if not limit:
            return
        while True:
            async with self._rate_lock:
                now = time.time()
                self._rate_timestamps[:] = [t for t in self._rate_timestamps if now - t < 60]
                if len(self._rate_timestamps) < limit:
                    self._rate_timestamps.append(now)
                    return
                delay = 60 - (now - self._rate_timestamps[0]) + 0.05
            await asyncio.sleep(max(delay, 0.05))

    def _release_slot(self) -> None:
        self._semaphore.release()

    # ---------------------------------------------------------------- public lifecycle
    def new_conversation_id(self) -> str:
        return _conversation_id()

    async def create_conversation(
        self, conversation_id: str, title: str = "API Chat", fastchat: bool = False
    ) -> None:
        await self.check_auth()
        await self._save_conversation(conversation_id, title=title, fastchat=fastchat)

    async def delete_conversation(self, conversation_id: str, fastchat: bool = False) -> bool:
        return await self._delete_conversation(conversation_id, fastchat=fastchat)

    # ---------------------------------------------------------------- transport
    def _headers(self, accept: str) -> Dict[str, str]:
        return {
            "User-Agent": USER_AGENT,
            "Accept": accept,
            "Accept-Language": "en-US,en;q=0.9",
            "Content-Type": "application/json",
            "Origin": self.base_url,
            "Referer": self.base_url + "/",
            "x-timeZone": "Europe/Istanbul",
            "Cookie": CONFIG.cookie,
        }

    def _url(self, path: str) -> str:
        url = self.base_url + path
        tracker = _cookie_value(CONFIG.cookie, "xiaomichatbot_ph")
        if tracker:
            url += ("&" if "?" in url else "?") + "xiaomichatbot_ph=" + quote(tracker, safe="")
        return url

    def _client(self) -> httpx.AsyncClient:
        timeout = httpx.Timeout(CONFIG.request_timeout, connect=CONFIG.connect_timeout)
        return httpx.AsyncClient(proxy=CONFIG.proxy, timeout=timeout, follow_redirects=False)

    @staticmethod
    def _backoff(attempt: int) -> float:
        return (0.5 * (2 ** attempt)) + random.uniform(0.1, 0.4)

    @staticmethod
    async def _close(client: Any, resp: Any = None) -> None:
        try:
            if resp is not None:
                await resp.aclose()
        finally:
            await client.aclose()

    async def _read_error(self, resp: httpx.Response) -> MiMoError:
        body_text = ""
        try:
            body_text = (await resp.aread()).decode("utf-8", errors="replace")
        except Exception:
            pass
        payload: Dict[str, Any] = {}
        try:
            payload = json.loads(body_text) if body_text else {}
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        login_url = payload.get("loginUrl") or data.get("loginUrl") or ""
        message = (
            payload.get("msg")
            or payload.get("message")
            or data.get("msg")
            or body_text[:500]
            or f"HTTP {resp.status_code}"
        )
        status = resp.status_code
        if status in (401, 302) or login_url:
            return MiMoError("MiMo session expired or missing. Re-export cookies.", 401, login_url=str(login_url or ""), code=payload.get("code"))
        if status in (451, 461):
            return MiMoError(f"MiMo account restricted (HTTP {status}).", 403, code=payload.get("code"))
        if status == 429:
            return MiMoError("MiMo rate limit / quota reached.", 429, code=payload.get("code"))
        if status >= 500:
            return MiMoError(f"MiMo upstream error HTTP {status}: {message}", 502, code=payload.get("code"))
        code = "too_long" if looks_too_long(str(message)) else payload.get("code")
        return MiMoError(f"MiMo rejected the request HTTP {status}: {message}", 400, code=code)

    async def check_auth(self, force: bool = False) -> Dict[str, Any]:
        if not CONFIG.cookie:
            raise MiMoError("MIMO_COOKIE is empty. Run scripts/login_capture.py or set the cookie.", 401)
        now = time.time()
        if not force and self._auth_checked_at and now - self._auth_checked_at < 300:
            return {"ok": True}
        async with self._client() as client:
            try:
                resp = await client.get(self._url("/open-apis/user/mi/get"), headers=self._headers("application/json"))
            except httpx.HTTPError as exc:
                raise MiMoError(f"MiMo connection failed: {exc}", 502) from exc
            if resp.status_code != 200:
                raise await self._read_error(resp)
            try:
                payload = resp.json()
            except Exception:
                raise MiMoError("MiMo user endpoint returned non-JSON.", 502)
            if as_int(payload.get("code")) != 0:
                raise MiMoError(
                    payload.get("msg") or "MiMo session invalid.",
                    401,
                    login_url=str(payload.get("loginUrl") or ""),
                    code=payload.get("code"),
                )
            self._auth_checked_at = now
            data = payload.get("data") or {}
            if isinstance(data, dict) and "reactEnabled" in data:
                self.react_enabled = bool(data.get("reactEnabled"))
            return data

    # ---------------------------------------------------------------- conversations
    async def _save_conversation(
        self,
        conversation_id: str,
        title: str = "API Chat",
        fastchat: bool = False,
    ) -> None:
        # The site's own client sends type "chat" for UltraSpeed as well; "ultra" is only a
        # local marker it puts on the result.
        payload = {"conversationId": conversation_id, "title": title, "type": "chat"}
        async with self._client() as client:
            try:
                resp = await client.post(
                    self._url(conversation_path("save", fastchat)),
                    headers=self._headers("application/json"),
                    json=payload,
                )
            except httpx.HTTPError as exc:
                raise MiMoError(f"MiMo connection failed: {exc}", 502) from exc
            if resp.status_code != 200:
                raise await self._read_error(resp)
            try:
                body = resp.json()
            except Exception:
                return
            code = as_int(body.get("code")) if isinstance(body, dict) else 0
            if code not in (0, 200):
                status = 401 if code in (302, 401) else (403 if code in (451, 461) else 502)
                raise MiMoError(
                    f"MiMo conversation save failed: {body.get('msg') or body.get('message') or code}",
                    status,
                    login_url=str(body.get("loginUrl") or ""),
                    code=code,
                )

    async def _delete_conversation(self, conversation_id: str, fastchat: bool = False) -> bool:
        """Best-effort delete; failures are logged (a silent failure would pile conversations up)."""
        try:
            async with self._client() as client:
                resp = await client.post(
                    self._url(conversation_path("delete", fastchat)),
                    headers=self._headers("application/json"),
                    json=[conversation_id],
                )
        except Exception as exc:
            logger.warning("conversation cleanup failed for %s: %s", conversation_id, exc)
            return False
        if resp.status_code != 200:
            logger.warning("conversation cleanup for %s returned HTTP %s", conversation_id, resp.status_code)
            return False
        try:
            body = resp.json()
        except Exception:
            return True
        code = as_int(body.get("code")) if isinstance(body, dict) else 0
        if code not in (0, 200):
            message = body.get("msg") or body.get("message") or ""
            logger.warning("conversation cleanup for %s rejected: code=%s %s", conversation_id, code, message)
            return False
        return True

    def _schedule_cleanup(self, conversation_id: str, fastchat: bool) -> None:
        try:
            task = asyncio.get_running_loop().create_task(self._delete_conversation(conversation_id, fastchat))
        except RuntimeError as exc:  # no running loop (interpreter shutting down)
            logger.debug("conversation cleanup not scheduled: %s", exc)
            return
        self._cleanup_tasks.add(task)
        task.add_done_callback(self._cleanup_tasks.discard)

    # ---------------------------------------------------------------- file upload
    @staticmethod
    def _envelope(resp: Any, step: str) -> Dict[str, Any]:
        """The ``data`` object of a MiMo JSON reply; anything else is an UploadError."""
        if resp.status_code != 200:
            raise UploadError(f"MiMo {step} failed: HTTP {resp.status_code}", 502)
        try:
            body = resp.json()
        except Exception:
            raise UploadError(f"MiMo {step} returned non-JSON.", 502) from None
        if isinstance(body, dict) and "code" in body and as_int(body.get("code")) not in (0, 200):
            raise UploadError(f"MiMo {step} rejected: {body.get('msg') or body.get('message') or body.get('code')}", 502)
        data = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else body
        return data if isinstance(data, dict) else {}

    async def _upload_text(self, name: str, text: str, model: str) -> Dict[str, Any]:
        """Upload ``text`` the way the site's own composer does and return its ``multiMedias`` entry.

        1. genUploadInfo -> presigned upload slot   2. PUT the bytes to object storage
        3. parse -> MiMo reads the document and returns its id / token usage.
        """
        data = text.encode("utf-8")
        md5 = hashlib.md5(data).hexdigest()
        json_headers = self._headers("application/json")
        try:
            async with self._client() as client:
                info = self._envelope(
                    await client.post(
                        self._url(RESOURCE_PATH + "/genUploadInfo"),
                        headers=json_headers,
                        json={"fileName": name, "fileContentMd5": md5},
                    ),
                    "upload slot",
                )
                upload_url, resource_url, object_name = (
                    info.get("uploadUrl"), info.get("resourceUrl"), info.get("objectName")
                )
                if not (upload_url and resource_url and object_name):
                    raise UploadError("MiMo upload slot reply is missing uploadUrl/resourceUrl/objectName.", 502)

                # Presigned storage URL: no cookies, no site headers, only what the site sends.
                stored = await client.put(
                    upload_url,
                    content=data,
                    headers={"Content-Type": "application/octet-stream", "content-md5": md5},
                )
                if stored.status_code >= 300:
                    raise UploadError(f"Context file upload failed: HTTP {stored.status_code}", 502)

                parse_path = (
                    f"{RESOURCE_PATH}/parse?fileUrl={quote(resource_url, safe='')}"
                    f"&objectName={quote(object_name, safe='')}&model={quote(model, safe='')}"
                )
                parsed = self._envelope(
                    await client.post(self._url(parse_path), headers=json_headers, json={}), "file parse"
                )
        except httpx.HTTPError as exc:
            raise UploadError(f"Context file upload failed: {exc}", 502) from exc

        parse_id = parsed.get("id")
        if not parse_id:
            raise UploadError("MiMo parsed the context file but returned no id.", 502)
        logger.info("uploaded %s (%d chars, tokenUsage=%s)", name, len(text), parsed.get("tokenUsage"))

        media: Dict[str, Any] = {
            "mediaType": "file",
            "fileUrl": resource_url,
            "compressedVideoUrl": "",
            "audioTrackUrl": "",
            "objectUrl": "",
            "name": name,
            "size": len(data),
            "uploadProgress": 100,
            "status": "completed",
            "objectName": object_name,
            "url": parse_id,
        }
        if parsed.get("tokenUsage") is not None:
            media["tokenUsage"] = parsed["tokenUsage"]
        return media

    # ---------------------------------------------------------------- chat
    def _inline_limit(self) -> int:
        """Largest query sent inline: the configured size, lowered if MiMo ever refused one."""
        learned = self._learned_limit
        return min(CONFIG.inline_query_chars, learned) if learned else CONFIG.inline_query_chars

    def _learn_limit(self, attempt: _Attempt) -> None:
        refused = len(attempt.inline_text())
        self._learned_limit = max(2000, min(self._inline_limit(), int(refused * 0.75)))

    def _plan(self, query: Union[str, Prompt], max_inline: Optional[int] = None) -> List[_Attempt]:
        """Ways to send the prompt, best first. A recoverable failure moves on to the next one.

        ``max_inline`` is endpoint-specific: fastchat accepts far less than react.
        The system/user message stays in ``query``; history/tools go into files.
        """
        if isinstance(query, str):
            return [_Attempt("inline", query)]
        max_inline = max_inline or CONFIG.max_query_chars
        limit = min(self._inline_limit(), max_inline)
        full = _Attempt("inline", query, max_inline)
        if not CONFIG.upload_context or not query.has_context:
            shrunk = max(2000, min(limit, int(len(full.inline_text()) * 0.6)))
            return [full, _Attempt("inline", query, shrunk)]
        # Primary path: message inline, context as files. Inline is only a fallback.
        as_file = _Attempt("file", query, CONFIG.max_context_chars)
        return [as_file, full, _Attempt("inline", query, max(2000, limit))]

    @staticmethod
    def _recoverable(attempt: _Attempt, exc: MiMoError) -> bool:
        if exc.code == "too_long" or isinstance(exc, UploadError):
            return True
        return attempt.kind == "file" and exc.status_code == 400  # e.g. the model refuses attachments

    async def stream_chat(
        self,
        query: Union[str, Prompt],
        model: Optional[str] = None,
        enable_thinking: Optional[bool] = None,
        web_search_status: Optional[Any] = None,
        temperature: Optional[float] = None,
        top_p: Optional[float] = None,
        conversation_id: Optional[str] = None,
        previous_dialogue_id: Optional[int] = None,
        max_tokens: Optional[int] = None,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """Stream one answer, serialised against other upstream chat requests."""
        await self._acquire_slot()
        try:
            async for event in self._stream_unlocked(
                query,
                model=model,
                enable_thinking=enable_thinking,
                web_search_status=web_search_status,
                temperature=temperature,
                top_p=top_p,
                conversation_id=conversation_id,
                previous_dialogue_id=previous_dialogue_id,
                max_tokens=max_tokens,
            ):
                yield event
        finally:
            self._release_slot()

    async def _stream_unlocked(
        self,
        query: Union[str, Prompt],
        model: Optional[str] = None,
        enable_thinking: Optional[bool] = None,
        web_search_status: Optional[Any] = None,
        temperature: Optional[float] = None,
        top_p: Optional[float] = None,
        conversation_id: Optional[str] = None,
        previous_dialogue_id: Optional[int] = None,
        max_tokens: Optional[int] = None,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """Stream one answer.

        ``query`` is plain text or a Prompt. A Prompt's context (history, tools, results) is
        uploaded as a file while its system/user message stays inline; if that fails, the
        smaller inline way is tried (each attempt in its own conversation, deleted afterwards).
        """
        await self.check_auth()

        model_name = model or CONFIG.default_model
        is_ultra = _is_ultra_model(model_name)
        thinking = CONFIG.enable_thinking if enable_thinking is None else _truthy(enable_thinking)
        web_search = _web_search_mode(CONFIG.web_search_status if web_search_status is None else web_search_status)
        if is_ultra:
            # The stock UI disables web search on UltraSpeed; thinking is kept
            # on so reasoning deltas are available for every model.
            web_search = "disabled"
        options = dict(
            temperature=temperature,
            top_p=top_p,
            max_tokens=max_tokens,
            previous_dialogue_id=previous_dialogue_id,
            conversation_id=conversation_id,
        )

        attempts = self._plan(
            query,
            CONFIG.fastchat_max_query_chars if is_ultra else CONFIG.max_query_chars,
        )
        for index, attempt in enumerate(attempts):
            emitted = False
            try:
                async for event in self._chat_once(attempt, model_name, is_ultra, thinking, web_search, **options):
                    if event.get("type") in ("content", "reasoning"):
                        emitted = True
                    yield event
                return
            except MiMoError as exc:
                if emitted or index == len(attempts) - 1 or not self._recoverable(attempt, exc):
                    raise
                if exc.code == "too_long" and attempt.kind == "inline":
                    self._learn_limit(attempt)
                logger.warning("%s attempt failed (%s); trying another way to send the prompt", attempt.kind, exc.message)

    async def _chat_once(
        self,
        attempt: _Attempt,
        model_name: str,
        is_ultra: bool,
        thinking: bool,
        web_search: str,
        *,
        temperature: Optional[float],
        top_p: Optional[float],
        max_tokens: Optional[int],
        previous_dialogue_id: Optional[int],
        conversation_id: Optional[str],
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """One attempt. It creates and owns its conversation (retries and protocol fallbacks
        reuse it) and deletes it when done, unless the caller supplied ``conversation_id``."""
        media: List[Dict[str, Any]] = []
        if attempt.kind == "file":
            assert isinstance(attempt.prompt, Prompt)
            chunks, query_text = attempt.prompt.as_file(
                attempt.max_chars,
                CONFIG.context_file_name,
                CONFIG.chunk_size_chars,
                CONFIG.max_context_files,
            )
            # Before any conversation exists, so a failed upload leaves nothing to clean up.
            media: List[Dict[str, Any]] = []
            for index, chunk in enumerate(chunks):
                file_name = chunk_name(CONFIG.context_file_name, index, len(chunks))
                media.append(await self._upload_text(file_name, chunk, model_name))
            # MiMo's own composer prepends this block; every uploaded part is listed.
            query_text = query_text + "\n\n" + attachment_block(media)
            web_search = "disabled"  # the site switches web search off whenever files are attached
        else:
            query_text = attempt.inline_text()

        owns_conversation = conversation_id is None
        cid = conversation_id or _conversation_id()
        payload = build_chat_payload(
            query_text,
            cid,
            model_name,
            thinking=thinking,
            web_search=web_search,
            temperature=temperature,
            top_p=top_p,
            max_tokens=max_tokens,
            previous_dialogue_id=previous_dialogue_id,
            multi_medias=media,
        )
        if owns_conversation:
            await self._save_conversation(cid, title="UltraSpeed" if is_ultra else "API Chat", fastchat=is_ultra)

        try:
            async for event in self._stream_with_fallback(payload, is_ultra):
                yield event
        finally:
            # Only after every protocol attempt is over: a retry on the same cid must still find it.
            if owns_conversation and CONFIG.cleanup_conversations:
                self._schedule_cleanup(cid, fastchat=is_ultra)

    async def _stream_with_fallback(
        self, payload: Dict[str, Any], is_ultra: bool
    ) -> AsyncGenerator[Dict[str, Any], None]:
        if is_ultra:
            protocol = "fastchat"
        elif CONFIG.react_mode or self.react_enabled is True:
            protocol = "react"
        else:
            protocol = "bot"

        tried: Set[str] = set()
        while True:
            tried.add(protocol)
            attempt = {**payload, "msgId": _conversation_id()}
            try:
                async for event in self._stream_protocol(protocol, attempt):
                    yield event
                return
            except _SwitchProtocol as switch:
                if switch.target in tried:
                    raise MiMoError(f"MiMo endpoint unavailable: {switch}", 502) from None
                logger.info("%s; retrying on %s", switch, chat_path(switch.target))
                protocol = switch.target

    async def _open_stream(self, protocol: str, payload: Dict[str, Any]) -> Tuple[Any, Any]:
        url = self._url(chat_path(protocol))
        headers = self._headers("text/event-stream")
        last_error: Optional[Exception] = None
        for attempt in range(CONFIG.max_retries + 1):
            client = self._client()
            try:
                request = client.build_request("POST", url, headers=headers, json=payload)
                resp = await client.send(request, stream=True)
                if resp.status_code in (429, 502, 503, 504) and attempt < CONFIG.max_retries:
                    await self._close(client, resp)
                    await asyncio.sleep(self._backoff(attempt))
                    continue
                if resp.status_code == 404 and protocol == "react":
                    await self._close(client, resp)
                    raise _SwitchProtocol("bot", "react endpoint returned 404")
                if resp.status_code != 200:
                    error = await self._read_error(resp)
                    await self._close(client, resp)
                    raise error
                return client, resp
            except (MiMoError, _SwitchProtocol):
                await self._close(client)
                raise
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.PoolTimeout) as exc:
                last_error = exc
                await self._close(client)
                if attempt < CONFIG.max_retries:
                    await asyncio.sleep(self._backoff(attempt))
                    continue
                raise MiMoError(f"MiMo network failure: {exc}", 502) from exc
            except httpx.HTTPError as exc:
                await self._close(client)
                raise MiMoError(f"MiMo request failed: {exc}", 502) from exc
        raise MiMoError(f"MiMo request failed: {last_error}", 502)

    async def _stream_protocol(
        self, protocol: str, payload: Dict[str, Any]
    ) -> AsyncGenerator[Dict[str, Any], None]:
        client, resp = await self._open_stream(protocol, payload)
        parser = SSEParser()
        state = StreamNormalizer()
        refresh: Optional[UpgradeRequested] = None
        try:
            try:
                async for chunk in resp.aiter_bytes():
                    for event in parser.feed(chunk):
                        for out in state.handle(event):
                            yield out
                for event in parser.finish():
                    for out in state.handle(event):
                        yield out
            except UpgradeRequested as exc:
                refresh = exc
        finally:
            await self._close(client, resp)

        if refresh is not None:
            if protocol == "bot" and not state.emitted_any:
                raise _SwitchProtocol("react", "v2 chat requested a refresh")
            if state.emitted_any:
                raise MiMoError("MiMo requested a protocol refresh after partial output.", 502)
            raise MiMoError("MiMo requested a protocol refresh this endpoint cannot satisfy.", 502)

        for out in state.flush():
            yield out

        if not state.saw_finish and not state.usage:
            logger.debug("MiMo stream ended without an explicit finish event")

        yield {
            "type": "finish",
            "finish_reason": state.finish_reason,
            "dialog_id": state.dialog_id,
            "usage": state.usage or None,
        }


mimo_client = MiMoClient()
