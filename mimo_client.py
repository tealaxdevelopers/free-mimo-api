"""MiMo Studio upstream client.

The site is a cookie-authenticated chat product. The proxy creates one
conversation per OpenAI request, posts the flattened prompt to
``/open-apis/bot/chat`` (or ``/open-apis/react/chat``), and normalizes the
site's SSE events into plain content/reasoning/usage deltas.

No request signing is required by the chat endpoint: the site only signs
``/open-apis/user/feedback``. Cookies are the whole auth story.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import re
import time
import uuid
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple
from urllib.parse import quote

import httpx

from config import CONFIG
from sse import SSEParser

logger = logging.getLogger("mimo.client")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
)


class MiMoError(RuntimeError):
    def __init__(self, message: str, status_code: int = 502, login_url: str = "", code: Any = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.login_url = login_url
        self.code = code


class _ReactRetry(Exception):
    """v2 endpoint asked the client to refresh; retry on the v3 react endpoint."""


def _is_upgrade_marker(message: str) -> bool:
    compact = re.sub(r"\s+", "", message or "").lower()
    return (
        "mimostudioupdated" in compact
        or "refreshyourpage" in compact
        or "平台升级" in (message or "")
    )


class ThinkSplitter:
    """Incrementally separates inline ``<think>...</think>`` reasoning."""

    OPEN = "<think"
    CLOSE = "</think"

    def __init__(self) -> None:
        self._buf = ""
        self._thinking = False

    @staticmethod
    def _safe_prefix(buf: str, marker: str) -> int:
        for n in range(min(len(marker) - 1, len(buf)), 0, -1):
            if buf.endswith(marker[:n]):
                return n
        return 0

    def feed(self, chunk: str) -> Tuple[str, str]:
        if not chunk:
            return "", ""
        self._buf += chunk
        content: List[str] = []
        reasoning: List[str] = []

        while self._buf:
            marker = self.CLOSE if self._thinking else self.OPEN
            idx = self._buf.find(marker)
            if idx < 0:
                hold = self._safe_prefix(self._buf, marker)
                if hold:
                    piece, self._buf = self._buf[:-hold], self._buf[-hold:]
                else:
                    piece, self._buf = self._buf, ""
                if piece:
                    (reasoning if self._thinking else content).append(piece)
                break

            if idx:
                piece = self._buf[:idx]
                (reasoning if self._thinking else content).append(piece)
                self._buf = self._buf[idx:]

            end = self._buf.find(">")
            if end < 0:
                break
            self._buf = self._buf[end + 1:]
            self._thinking = not self._thinking

        return "".join(content), "".join(reasoning)

    def flush(self) -> Tuple[str, str]:
        rest = self._buf
        self._buf = ""
        if not rest:
            return "", ""
        return ("", rest) if self._thinking else (rest, "")


class DeltaJoiner:
    """Turn MiMo's overlapping stream chunks into clean deltas.

    The upstream occasionally replays text instead of continuing it:

    * ``"Merhaba"`` → ``"a"`` → ``", size"`` (one duplicated boundary char)
    * a complete first sentence followed by a replay of its tail

    The joiner suppresses suffix/prefix overlap and detects a long complete
    first chunk (a snapshot) whose replay chunks are substrings of it.
    """

    SNAPSHOT_MIN_CHARS = 24

    def __init__(self) -> None:
        self.acc = ""
        self.snapshot = False

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        if not self.acc:
            self.acc = chunk
            self.snapshot = (
                len(chunk) >= self.SNAPSHOT_MIN_CHARS
                and " " in chunk
                and any(mark in chunk for mark in ".?!")
            )
            return chunk

        if self.snapshot:
            if chunk in self.acc:
                return ""
            self.snapshot = False

        limit = min(len(self.acc), len(chunk))
        overlap = 0
        for size in range(limit, 0, -1):
            if self.acc.endswith(chunk[:size]):
                overlap = size
                break

        if overlap == len(chunk):
            return ""

        new_text = chunk[overlap:]
        self.acc += new_text
        return new_text


def _conversation_id() -> str:
    seed = f"{uuid.uuid4()}_{int(time.time() * 1000)}_{random.getrandbits(32)}"
    return hashlib.md5(seed.encode("utf-8")).hexdigest()


def _cookie_value(cookie_header: str, name: str) -> str:
    for part in cookie_header.split(";"):
        key, _, value = part.strip().partition("=")
        if key.strip() == name:
            return value.strip()
    return ""


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "enabled")
    return bool(value)


def _normalize_usage(data: Dict[str, Any]) -> Dict[str, int]:
    native = data.get("nativeUsage") if isinstance(data.get("nativeUsage"), dict) else {}
    prompt = data.get("promptTokens") or data.get("prompt_tokens") or native.get("prompt_tokens") or 0
    completion = data.get("completionTokens") or data.get("completion_tokens") or native.get("completion_tokens") or 0
    total = data.get("totalTokens") or data.get("total_tokens") or native.get("total_tokens") or 0
    prompt, completion, total = _as_int(prompt), _as_int(completion), _as_int(total)
    if not total:
        total = prompt + completion
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}


class MiMoClient:
    def __init__(self) -> None:
        self.base_url = CONFIG.base_url.rstrip("/")
        self._auth_checked_at = 0.0
        self.react_enabled: Optional[bool] = None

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
        return MiMoError(f"MiMo rejected the request HTTP {status}: {message}", 400, code=payload.get("code"))

    async def check_auth(self, force: bool = False) -> Dict[str, Any]:
        if not CONFIG.cookie:
            raise MiMoError("MIMO_COOKIE is empty. Run login_capture.py or set the cookie.", 401)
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
            if _as_int(payload.get("code")) != 0:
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

    async def _save_conversation(self, conversation_id: str, title: str = "API Chat") -> None:
        payload = {"conversationId": conversation_id, "title": title, "type": "chat"}
        async with self._client() as client:
            try:
                resp = await client.post(
                    self._url("/open-apis/chat/conversation/save"),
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
            code = _as_int(body.get("code"))
            if code not in (0, 200):
                status = 401 if code in (302, 401) else (403 if code in (451, 461) else 502)
                raise MiMoError(
                    f"MiMo conversation save failed: {body.get('msg') or body.get('message') or code}",
                    status,
                    login_url=str(body.get("loginUrl") or ""),
                    code=code,
                )

    async def _delete_conversation(self, conversation_id: str) -> None:
        try:
            async with self._client() as client:
                await client.post(
                    self._url("/open-apis/chat/conversation/delete"),
                    headers=self._headers("application/json"),
                    json=[conversation_id],
                )
        except Exception:
            pass

    # ---------------------------------------------------------------- chat
    async def stream_chat(
        self,
        query: str,
        model: Optional[str] = None,
        enable_thinking: Optional[bool] = None,
        web_search_status: Optional[int] = None,
        temperature: Optional[float] = None,
        top_p: Optional[float] = None,
        conversation_id: Optional[str] = None,
        previous_dialogue_id: Optional[int] = None,
        max_tokens: Optional[int] = None,
        _force_react: bool = False,
        _force_v2: bool = False,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        await self.check_auth()

        cid = conversation_id or _conversation_id()
        cleanup = conversation_id is None and CONFIG.cleanup_conversations
        if not conversation_id:
            await self._save_conversation(cid)

        model_config: Dict[str, Any] = {
            "enableThinking": CONFIG.enable_thinking if enable_thinking is None else _truthy(enable_thinking),
            "webSearchStatus": CONFIG.web_search_status if web_search_status is None else int(web_search_status),
            "model": model or CONFIG.default_model,
        }
        if temperature is not None:
            model_config["temperature"] = float(temperature)
        if top_p is not None:
            model_config["topP"] = float(top_p)
        if max_tokens is not None:
            model_config["maxTokens"] = int(max_tokens)

        payload: Dict[str, Any] = {
            "msgId": _conversation_id(),
            "conversationId": cid,
            "query": query,
            "isEditedQuery": False,
            "modelConfig": model_config,
            "multiMedias": [],
        }
        if previous_dialogue_id is not None:
            payload["previousDialogueId"] = int(previous_dialogue_id)

        use_react = (not _force_v2) and (
            CONFIG.react_mode or _force_react or self.react_enabled is True
        )
        path = "/open-apis/react/chat" if use_react else "/open-apis/bot/chat"

        headers = self._headers("text/event-stream")
        headers["Accept"] = "text/event-stream"

        last_error: Optional[Exception] = None
        for attempt in range(CONFIG.max_retries + 1):
            resp: Optional[httpx.Response] = None
            client = self._client()
            try:
                request = client.build_request("POST", self._url(path), headers=headers, json=payload)
                resp = await client.send(request, stream=True)
                if resp.status_code in (429, 502, 503, 504) and attempt < CONFIG.max_retries:
                    await resp.aclose()
                    await client.aclose()
                    delay = (0.5 * (2 ** attempt)) + random.uniform(0.1, 0.4)
                    await asyncio.sleep(delay)
                    continue
                if resp.status_code == 404 and use_react and not _force_v2:
                    await resp.aclose()
                    await client.aclose()
                    logger.info("react endpoint returned 404; falling back to /open-apis/bot/chat")
                    async for out in self.stream_chat(
                        query,
                        model=model,
                        enable_thinking=enable_thinking,
                        web_search_status=web_search_status,
                        temperature=temperature,
                        top_p=top_p,
                        previous_dialogue_id=previous_dialogue_id,
                        max_tokens=max_tokens,
                        _force_v2=True,
                    ):
                        yield out
                    return
                if resp.status_code != 200:
                    error = await self._read_error(resp)
                    await resp.aclose()
                    await client.aclose()
                    raise error
                break
            except MiMoError:
                await client.aclose()
                raise
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.PoolTimeout) as exc:
                last_error = exc
                await client.aclose()
                if attempt < CONFIG.max_retries:
                    await asyncio.sleep((0.5 * (2 ** attempt)) + random.uniform(0.1, 0.4))
                    continue
                raise MiMoError(f"MiMo network failure: {exc}", 502) from exc
            except httpx.HTTPError as exc:
                await client.aclose()
                raise MiMoError(f"MiMo request failed: {exc}", 502) from exc

        if resp is None:
            raise MiMoError(f"MiMo request failed: {last_error}", 502)

        parser = SSEParser()
        splitter = ThinkSplitter()
        joiner = DeltaJoiner()
        dialog_id: Optional[int] = None
        usage: Dict[str, int] = {}
        finish_reason = "stop"
        saw_finish = False
        emitted_any = False

        async def handle_events(events: List[Dict[str, Any]]) -> AsyncGenerator[Dict[str, Any], None]:
            nonlocal dialog_id, usage, finish_reason, saw_finish, emitted_any
            for event in events:
                name = event.get("event") or "message"
                raw = (event.get("data") or "").strip()
                if not raw:
                    continue
                try:
                    data = json.loads(raw)
                except Exception:
                    data = {"content": raw}
                if not isinstance(data, dict):
                    data = {"content": str(data)}

                if name not in (
                    "dialogId",
                    "usage",
                    "finish",
                    "error",
                    "sensitive_query",
                    "sensitive_title",
                    "tip_ratio",
                    "tip_truncate",
                    "web_search",
                    "doc",
                    "quota_alert",
                ):
                    emitted_any = True

                if name == "dialogId":
                    dialog_id = _as_int(data.get("content", data.get("dialogId")))
                    yield {"type": "dialog_id", "id": dialog_id}
                    continue

                if name == "message":
                    text = data.get("content")
                    if not isinstance(text, str):
                        text = data.get("message") if isinstance(data.get("message"), str) else ""
                    native_reasoning = data.get("reasoningContent")
                    if isinstance(native_reasoning, str) and native_reasoning:
                        yield {"type": "reasoning", "delta": native_reasoning}
                    content, reasoning = splitter.feed(joiner.feed(text))
                    if reasoning:
                        yield {"type": "reasoning", "delta": reasoning}
                    if content:
                        yield {"type": "content", "delta": content}
                    continue

                if name == "usage":
                    usage = _normalize_usage(data)
                    yield {"type": "usage", "usage": usage}
                    continue

                if name == "finish":
                    saw_finish = True
                    hint = str(data.get("content") or data.get("finishReason") or "").lower()
                    if "length" in hint or "truncat" in hint:
                        finish_reason = "length"
                    continue

                if name == "sensitive_title":
                    # title-only moderation; the answer itself is still usable
                    continue

                if name in ("error", "sensitive_query", "quota_alert"):
                    message = data.get("content") or data.get("message") or name
                    if not isinstance(message, str):
                        message = json.dumps(message, ensure_ascii=False)
                    if name == "error" and _is_upgrade_marker(message):
                        raise _ReactRetry(message)
                    raise MiMoError(f"MiMo {name}: {message}", 429 if name == "quota_alert" else 400)

                if name == "tip_truncate":
                    finish_reason = "length"
                    continue

                if name in ("tip_ratio", "web_search", "doc"):
                    continue

                text = data.get("content")
                if isinstance(text, str) and text:
                    content, reasoning = splitter.feed(joiner.feed(text))
                    if reasoning:
                        yield {"type": "reasoning", "delta": reasoning}
                    if content:
                        yield {"type": "content", "delta": content}

        retry_react = False
        try:
            try:
                async for chunk in resp.aiter_bytes():
                    async for out in handle_events(parser.feed(chunk)):
                        yield out
                async for out in handle_events(parser.finish()):
                    yield out
            except _ReactRetry:
                retry_react = True
        finally:
            try:
                await resp.aclose()
            finally:
                await client.aclose()
            if cleanup:
                try:
                    asyncio.create_task(self._delete_conversation(cid))
                except Exception as exc:  # cleanup is best-effort
                    logger.debug("conversation cleanup failed: %s", exc)

        if retry_react:
            if use_react or emitted_any:
                raise MiMoError("MiMo requested a protocol refresh after partial output.", 502)
            logger.info("v2 chat requested a refresh; retrying on /open-apis/react/chat")
            async for out in self.stream_chat(
                query,
                model=model,
                enable_thinking=enable_thinking,
                web_search_status=web_search_status,
                temperature=temperature,
                top_p=top_p,
                previous_dialogue_id=previous_dialogue_id,
                max_tokens=max_tokens,
                _force_react=True,
            ):
                yield out
            return

        tail_content, tail_reasoning = splitter.flush()
        if tail_reasoning:
            yield {"type": "reasoning", "delta": tail_reasoning}
        if tail_content:
            yield {"type": "content", "delta": tail_content}

        if not saw_finish and not usage:
            logger.debug("MiMo stream ended without an explicit finish event")

        yield {
            "type": "finish",
            "finish_reason": finish_reason,
            "dialog_id": dialog_id,
            "usage": usage or None,
        }


mimo_client = MiMoClient()
