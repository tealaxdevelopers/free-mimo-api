"""OpenAI-compatible facade for MiMo Studio.

Endpoints:
  POST /v1/chat/completions   OpenAI chat + tools + streaming
  POST /v1/responses          thin Responses API shim
  GET  /v1/models             model list
  GET  /health                readiness
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import time
import uuid
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse

from . import __version__
from .config import CONFIG, parse_web_search
from .content_handler import build_prompt
from .errors import MiMoError
from .mimo_client import mimo_client
from .session_store import session_store
from .tool_service import format_tools_system_prompt, parse_all_tool_calls

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s")
logger = logging.getLogger("mimo.server")

app = FastAPI(
    title="Free MiMo API",
    description="OpenAI-compatible agent proxy for aistudio.xiaomimimo.com",
    version=__version__,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

MODEL_ALIASES = {
    "mimo": "mimo-v2.6-flash",
    "mimo-latest": "mimo-v2.6-pro",
    "mimo-v2.6": "mimo-v2.6-flash",
    "mimo-v2.6-pro-ultraspeed": "mimo-v2.6-pro-ultraspeed-studio",
    "mimo-v2.6-ultraspeed": "mimo-v2.6-pro-ultraspeed-studio",
    "mimo-v2-flash-studio": "mimo-v2-flash",
    "xiaomi/mimo-v2.6-flash": "mimo-v2.6-flash",
    "xiaomi/mimo-v2.6-pro": "mimo-v2.6-pro",
    "xiaomi/mimo-v2.6-pro-ultraspeed-studio": "mimo-v2.6-pro-ultraspeed-studio",
}


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID") or f"req_{uuid.uuid4().hex[:16]}"
    request.state.request_id = request_id
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    return response


def _error_type(status: int) -> str:
    return {
        400: "invalid_request_error",
        401: "authentication_error",
        403: "permission_error",
        404: "not_found_error",
        429: "rate_limit_error",
    }.get(status, "api_error" if status >= 500 else "invalid_request_error")


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {
                "message": str(exc.detail),
                "type": _error_type(exc.status_code),
                "param": None,
                "code": exc.status_code,
            }
        },
        headers={"X-Request-ID": getattr(request.state, "request_id", "")},
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    details = "; ".join(
        f"{' -> '.join(str(part) for part in err.get('loc', []))}: {err.get('msg', '')}"
        for err in exc.errors()
    )
    return JSONResponse(
        status_code=400,
        content={"error": {"message": details, "type": "invalid_request_error", "param": None, "code": 400}},
    )


@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception):
    logger.exception("unhandled: %s", exc)
    return JSONResponse(
        status_code=500,
        content={"error": {"message": "Internal server error", "type": "api_error", "param": None, "code": 500}},
    )


def verify_api_key(request: Request):
    if not CONFIG.api_key:
        return None
    auth = request.headers.get("Authorization", "")
    token = auth[7:].strip() if auth.startswith("Bearer ") else request.headers.get("X-API-Key", "").strip()
    if not token:
        raise HTTPException(status_code=401, detail="Missing Authorization header")
    if not hmac.compare_digest(token.encode(), CONFIG.api_key.encode()):
        raise HTTPException(status_code=401, detail="Invalid API key")
    return token


_SESSION_HEADERS = (
    "x-session-id",
    "x-opencode-session",
    "x-opencode-session-id",
    "x-mimo-session",
    "x-conversation-id",
    "x-session",
    "x-chat-id",
)


def _explicit_session_key(request: Optional[Request], body: Dict[str, Any]) -> Optional[str]:
    """Session id from the client; last resort is a hash of the first user message."""
    if request is not None:
        for header in _SESSION_HEADERS:
            value = request.headers.get(header)
            if value and value.strip():
                return session_store.session_id_key(value)
    extra = body.get("mimo") if isinstance(body.get("mimo"), dict) else {}
    raw = (
        body.get("session_id")
        or body.get("conversation_id")
        or body.get("session")
        or body.get("user")
        or extra.get("session_id")
        or extra.get("session")
    )
    key = session_store.session_id_key(raw)
    if key:
        return key

    from .session_store import first_message_key

    fallback = first_message_key(body.get("messages") or [])
    return "first:" + fallback if fallback else None


def map_model(requested: str) -> str:
    name = (requested or CONFIG.default_model).strip()
    if name in MODEL_ALIASES:
        return MODEL_ALIASES[name]
    if name in CONFIG.supported_models:
        return name
    lowered = name.lower()
    for candidate in CONFIG.supported_models:
        if candidate.lower() == lowered:
            return candidate
    # tolerate vendor prefixes such as "xiaomi/mimo-v2.6-pro"
    tail = name.split("/")[-1]
    if tail in CONFIG.supported_models:
        return tail
    return CONFIG.default_model


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _parse_extra_options(body: Dict[str, Any]) -> Dict[str, Any]:
    raw = body.get("mimo") if isinstance(body.get("mimo"), dict) else {}
    enable_thinking = raw.get("enable_thinking", raw.get("enableThinking"))
    if enable_thinking is None and "enable_thinking" in body:
        enable_thinking = body.get("enable_thinking")
    if enable_thinking is None and body.get("reasoning_effort"):
        effort = str(body.get("reasoning_effort")).lower()
        enable_thinking = effort not in ("none", "off", "minimal", "disabled")

    web_search = raw.get("web_search", raw.get("webSearchStatus"))
    if web_search is None and "web_search" in body:
        web_search = body.get("web_search")
    web_search_status = parse_web_search(web_search)  # 0/1/2, a bool, or the site's names

    return {
        "enable_thinking": enable_thinking,
        "web_search_status": web_search_status,
        "temperature": body.get("temperature"),
        "top_p": body.get("top_p"),
        "max_tokens": body.get("max_tokens"),
    }


_GREETINGS = frozenset({
    "selam", "selamlar", "merhaba", "merhabalar", "hi", "hello", "hey", "yo",
    "selam!", "merhaba!", "hi!", "hello!", "hey!",
})


def _is_greeting(messages: List[Dict[str, Any]]) -> bool:
    """A bare greeting needs no tool schemas, no context file and no agent coaching."""
    last = ""
    for msg in reversed(messages):
        if isinstance(msg, dict) and msg.get("role") == "user":
            content = msg.get("content")
            if isinstance(content, str):
                last = content.strip().lower()
            break
    if last not in _GREETINGS:
        return False
    return not any(
        isinstance(msg, dict) and msg.get("role") in ("assistant", "tool")
        for msg in messages
    )


def _prepare(
    body: Dict[str, Any], messages: Optional[List[Dict[str, Any]]] = None
) -> Dict[str, Any]:
    if messages is None:
        messages = body.get("messages") or []
    if not isinstance(messages, list) or not messages:
        raise HTTPException(status_code=400, detail="messages cannot be empty")
    tools = body.get("tools") or []
    if not isinstance(tools, list):
        tools = []
    choice = body.get("tool_choice")
    if choice == "none":
        tools = []
    elif isinstance(choice, dict):
        wanted = ((choice.get("function") or {}).get("name") or choice.get("name") or "").strip()
        if wanted:
            tools = [tool for tool in tools if ((tool.get("function") or tool).get("name") == wanted)]
    if _is_greeting(messages):
        # The IDE/CLI system prompt already defines the assistant. A plain
        # greeting needs no tool schemas or uploaded context, which would make
        # MiMo treat "selam" as a task and start poking around the project.
        tools = []

    requested_model = body.get("model") or CONFIG.default_model
    upstream_model = map_model(requested_model)
    tools_prompt = format_tools_system_prompt(tools) if tools else ""
    prompt = build_prompt(messages, tools_prompt=tools_prompt, tools=tools)
    return {
        "messages": messages,
        "tools": tools,
        "requested_model": requested_model,
        "upstream_model": upstream_model,
        "prompt": prompt,
        "options": _parse_extra_options(body),
        "stream": bool(body.get("stream", False)),
        "include_usage": bool((body.get("stream_options") or {}).get("include_usage", False)),
    }


async def _upstream_events(prep: Dict[str, Any]) -> AsyncGenerator[Dict[str, Any], None]:
    """Yield normalized upstream events, optionally continuing truncated answers."""
    prompt = prep["prompt"]
    options = dict(prep["options"])
    options["model"] = prep["upstream_model"]
    rounds = 0
    total_content = ""
    sensitive_retried = False

    while True:
        finish: Optional[Dict[str, Any]] = None
        round_content = ""
        try:
            async for event in mimo_client.stream_chat(prompt, **options):
                if event.get("type") == "content":
                    round_content += event.get("delta", "")
                    total_content += event.get("delta", "")
                elif event.get("type") == "finish":
                    finish = event
                    if event.get("dialog_id"):
                        prep["last_dialogue_id"] = event["dialog_id"]
                yield event
        except MiMoError as exc:
            if exc.code == "sensitive_query" and not round_content and not sensitive_retried:
                # MiMo's moderator rejects agent/identity text in the message.
                # Retry once with the system block in the attached file and a
                # fresh conversation so the refused turn is not in its context.
                sensitive_retried = True
                prompt = prompt.with_system_in_file()
                options.pop("conversation_id", None)
                options.pop("previous_dialogue_id", None)
                continue
            raise

        truncated = bool(finish and finish.get("finish_reason") == "length")
        if not truncated or not CONFIG.auto_continue or rounds >= CONFIG.max_continuations:
            break
        rounds += 1
        prompt = prompt.extended(
            "\n\n[ASSISTANT PARTIAL ANSWER]\n"
            + total_content
            + "\n\n[INSTRUCTION]\n"
            + CONFIG.continuation_prompt
        )


_SENTINEL = re.compile(r"MIMO_(?:CONTINUE|DONE)")


def _strip_sentinels(text: str) -> str:
    return _SENTINEL.sub("", text or "").strip()


async def _upstream_events_batched(prep: Dict[str, Any]) -> AsyncGenerator[Dict[str, Any], None]:
    """Send oversized contexts batch by batch, both inline and as uploaded files.

    Each batch asks the model for MIMO_CONTINUE until the last one, which ends
    with MIMO_DONE. Only the accumulated final answer is returned to the client.
    """
    prompt = prep["prompt"]
    tools = prep.get("tools") or []
    is_ultra = "ultraspeed" in prep["upstream_model"].lower()
    max_inline = CONFIG.fastchat_max_query_chars if is_ultra else CONFIG.max_query_chars
    batches = (
        prompt.as_batches(CONFIG.progress_batch_files, CONFIG.chunk_size_chars)
        if CONFIG.progress_batching
        else [prompt]
    )

    if len(batches) <= 1:
        async for event in _upstream_events(prep):
            yield event
        return

    total_content = ""
    total_reasoning = ""
    usage: Dict[str, int] = {}
    finish: Dict[str, Any] = {"type": "finish", "finish_reason": "stop"}

    for index, batch in enumerate(batches, 1):
        batched_prep = {**prep, "prompt": batch.with_progress(index, len(batches), max_inline)}
        content = ""
        reasoning = ""
        async for event in _upstream_events(batched_prep):
            etype = event.get("type")
            if etype == "content":
                content += event.get("delta", "")
            elif etype == "reasoning":
                reasoning += event.get("delta", "")
            elif etype == "usage" and event.get("usage"):
                usage = event["usage"]
            elif etype == "finish":
                finish = event

        # A tool call must reach the client immediately so it can be executed;
        # further batches would only add noise to that turn.
        if tools and content.strip() and _tool_calls_or_none(content, tools)[0]:
            total_content += content
            total_reasoning += reasoning
            break

        total_content += content
        total_reasoning += reasoning
        if "MIMO_DONE" in content:
            break
        # MIMO_CONTINUE (or no marker) means the proxy drives the next batch.

    answer = _strip_sentinels(total_content)
    if answer:
        yield {"type": "content", "delta": answer}
    if total_reasoning:
        yield {"type": "reasoning", "delta": _strip_sentinels(total_reasoning)}
    if usage:
        yield {"type": "usage", "usage": usage}
    if finish.get("usage"):
        finish = {**finish, "usage": usage or finish["usage"]}
    yield finish


def _tool_calls_or_none(content: str, tools: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], str]:
    if not tools or not content:
        return [], content
    calls, prose = parse_all_tool_calls(content, tools)
    return calls, prose


def _indexed(calls: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{"index": index, **call} for index, call in enumerate(calls)]


async def _complete_nonstream(prep: Dict[str, Any]) -> Dict[str, Any]:
    chat_id = f"chatcmpl-{uuid.uuid4().hex[:16]}"
    created = int(time.time())
    content = ""
    reasoning = ""
    usage: Dict[str, int] = {}
    finish_reason = "stop"

    try:
        async for event in _upstream_events_batched(prep):
            etype = event.get("type")
            if etype == "content":
                content += event.get("delta", "")
            elif etype == "reasoning":
                reasoning += event.get("delta", "")
            elif etype == "usage" and event.get("usage"):
                usage = event["usage"]
            elif etype == "finish":
                finish_reason = event.get("finish_reason") or "stop"
                if event.get("usage"):
                    usage = event["usage"]
    except MiMoError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    message: Dict[str, Any] = {"role": "assistant"}
    calls, prose = _tool_calls_or_none(content, prep["tools"])
    if prep["tools"] and not calls and not content.strip() and reasoning.strip():
        # Some MiMo answers (including tool requests) arrive entirely inside <think>.
        calls, prose = _tool_calls_or_none(reasoning, prep["tools"])
        if calls:
            reasoning = ""
            content = prose or ""
    if not calls and not content.strip() and reasoning.strip():
        content = reasoning
        reasoning = ""

    if calls:
        message["content"] = prose or None
        message["tool_calls"] = calls
        finish_reason = "tool_calls"
    else:
        message["content"] = content

    if reasoning and CONFIG.include_reasoning_nonstream:
        message["reasoning_content"] = reasoning
        if CONFIG.emit_reasoning_alias:
            message["reasoning"] = reasoning

    if not usage:
        prompt_tokens = sum(_estimate_tokens(json.dumps(m, ensure_ascii=False)) for m in prep["messages"])
        completion_tokens = _estimate_tokens(content + reasoning)
        usage = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        }

    session = prep.get("session")
    if session is not None:
        emitted = [{"role": "assistant", "content": message.get("content") or "", "tool_calls": calls}]
        await session_store.touch(
            session, prep.get("all_messages") or [], emitted, prep.get("last_dialogue_id")
        )

    return {
        "id": chat_id,
        "object": "chat.completion",
        "created": created,
        "model": prep["requested_model"],
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": usage,
    }


@app.get("/")
@app.get("/health")
async def health():
    return {
        "status": "healthy",
        "service": "Free MiMo API",
        "version": __version__,
        "upstream": CONFIG.base_url,
        "default_model": CONFIG.default_model,
        "cookie_loaded": bool(CONFIG.cookie),
        "react_mode": CONFIG.react_mode,
        "endpoints": ["/v1/chat/completions", "/v1/responses", "/v1/models"],
    }


@app.get("/v1/models")
async def list_models(auth=Depends(verify_api_key)):
    created = int(time.time())
    return {
        "object": "list",
        "data": [
            {
                "id": model,
                "object": "model",
                "created": created,
                "owned_by": "xiaomi",
                "root": model,
                "parent": None,
            }
            for model in CONFIG.supported_models
        ],
    }


@app.get("/v1/models/{model_id}")
async def retrieve_model(model_id: str, auth=Depends(verify_api_key)):
    resolved = map_model(model_id)
    if resolved not in CONFIG.supported_models:
        raise HTTPException(status_code=404, detail=f"The model '{model_id}' does not exist.")
    return {
        "id": resolved,
        "object": "model",
        "created": int(time.time()),
        "owned_by": "xiaomi",
        "root": resolved,
        "parent": None,
    }


@app.post("/v1/chat/completions")
async def chat_completions(request: Request, auth=Depends(verify_api_key)):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    all_messages = body.get("messages") or []
    if not isinstance(all_messages, list):
        all_messages = []
    from .session_store import request_fingerprint

    session_key = _explicit_session_key(request, body)
    req_fp = request_fingerprint(body)
    if CONFIG.debug_requests:
        try:
            from .config import PROJECT_ROOT

            with open(os.path.join(PROJECT_ROOT, ".debug_requests.log"), "a", encoding="utf-8") as handle:
                handle.write(json.dumps({
                    "t": time.time(),
                    "headers": {
                        k.lower(): v for k, v in request.headers.items()
                        if k.lower().startswith("x-") or k.lower() in ("authorization", "user-agent")
                    },
                    "session_key": session_key,
                    "req_fp": req_fp,
                    "roles": [m.get("role") for m in all_messages if isinstance(m, dict)],
                }, ensure_ascii=False) + "\n")
        except Exception:
            pass
    session = None
    created_session = False
    # Per-session queue + global lock: parallel retries/title requests for the
    # same chat must resolve to ONE conversation, not one each.
    async with session_store.key_lock(session_key or req_fp), session_store.creation_lock:
        if CONFIG.session_conversations:
            # Identical request arriving twice (retry / title generation) must
            # land on the session the first copy is already using.
            session = session_store.resolve_request(req_fp)
            if session is None:
                session = await session_store.resolve(all_messages, session_key)
            if session is None:
                try:
                    is_ultra = "ultraspeed" in map_model(body.get("model") or CONFIG.default_model).lower()
                    conversation_id = mimo_client.new_conversation_id()
                    await mimo_client.create_conversation(conversation_id, fastchat=is_ultra)
                    key = session_key or "auto:" + uuid.uuid4().hex[:16]
                    session = await session_store.register(
                        key, conversation_id, all_messages, fastchat=is_ultra
                    )
                    created_session = True
                except MiMoError as exc:
                    # A conversation is an optimisation, not a requirement: still answer.
                    logger.warning("MiMo conversation not created, answering without one: %s", exc.message)
            if session is not None:
                session_store.bind_request(req_fp, session)

    upstream_messages = all_messages
    if session is not None:
        # The MiMo conversation already holds earlier turns; send only what is new.
        upstream_messages = all_messages[session.processed_count:]
        if not upstream_messages:
            upstream_messages = all_messages[-1:]

    prep = _prepare(body, messages=upstream_messages)
    prep["all_messages"] = all_messages
    prep["session"] = session

    # Authenticate before opening a stream so failures are proper HTTP errors.
    try:
        await mimo_client.check_auth()
    except MiMoError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    if session is not None:
        prep["options"]["conversation_id"] = session.conversation_id
        if session.dialogue_id:
            prep["options"]["previous_dialogue_id"] = session.dialogue_id

    if CONFIG.session_conversations:
        for expired in await session_store.expire_old():
            asyncio.create_task(
                mimo_client.delete_conversation(expired.conversation_id, expired.fastchat)
            )

    async def _drop_empty_session(has_answer: bool) -> None:
        """A brand-new conversation with no answer would show up empty on MiMo's site."""
        if not (created_session and session is not None) or has_answer:
            return
        await session_store.forget(session)
        asyncio.create_task(
            mimo_client.delete_conversation(session.conversation_id, session.fastchat)
        )

    if not prep["stream"]:
        if session is not None:
            await session.lock.acquire()
        try:
            return await _complete_nonstream(prep)
        except Exception:
            await _drop_empty_session(False)  # no response reached the client
            raise
        finally:
            if session is not None:
                session.lock.release()

    chat_id = f"chatcmpl-{uuid.uuid4().hex[:16]}"
    created = int(time.time())
    model_name = prep["requested_model"]
    tools = prep["tools"]

    async def event_generator() -> AsyncGenerator[str, None]:
        full_content = ""
        full_reasoning = ""
        emitted_calls: List[Dict[str, Any]] = []
        emitted_any = False
        usage: Dict[str, int] = {}
        finish_reason = "stop"

        def chunk(delta: Dict[str, Any], finish: Optional[str] = None, extra: Optional[Dict[str, Any]] = None) -> str:
            payload = {
                "id": chat_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model_name,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }
            if extra:
                payload.update(extra)
            return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"

        locked = False
        if session is not None:
            await session.lock.acquire()
            locked = True
        try:
            yield chunk({"role": "assistant"})

            async for event in _upstream_events_batched(prep):
                if await request.is_disconnected():
                    await _drop_empty_session(emitted_any)
                    return
                etype = event.get("type")
                if etype == "content":
                    delta = event.get("delta", "")
                    full_content += delta
                    if delta:
                        emitted_any = True
                    if not tools:
                        yield chunk({"content": delta})
                elif etype == "reasoning":
                    delta = event.get("delta", "")
                    full_reasoning += delta
                    if delta:
                        emitted_any = True
                    if CONFIG.emit_reasoning_stream:
                        reasoning_delta = {"reasoning_content": delta}
                        if CONFIG.emit_reasoning_alias:
                            reasoning_delta["reasoning"] = delta
                        yield chunk(reasoning_delta)
                elif etype == "usage" and event.get("usage"):
                    usage = event["usage"]
                elif etype == "finish":
                    finish_reason = event.get("finish_reason") or "stop"
                    if event.get("usage"):
                        usage = event["usage"]

            if tools:
                source = full_content if full_content.strip() else full_reasoning
                calls, prose = _tool_calls_or_none(source, tools)
                if calls:
                    emitted_calls = calls
                    if source is full_reasoning:
                        full_reasoning = ""
                    if prose:
                        yield chunk({"content": prose})
                    yield chunk({"tool_calls": _indexed(calls)})
                    finish_reason = "tool_calls"
                else:
                    if not CONFIG.emit_reasoning_stream or source is not full_reasoning:
                        yield chunk({"content": full_content if full_content.strip() else full_reasoning})
            elif not full_content.strip() and full_reasoning.strip():
                # Preserve a thinking-only answer. When reasoning deltas were
                # already streamed, don't repeat the same text as content.
                if not CONFIG.emit_reasoning_stream:
                    yield chunk({"content": full_reasoning})
                full_content = full_reasoning
                full_reasoning = ""

            if session is not None:
                await session_store.touch(
                    session,
                    prep.get("all_messages") or [],
                    [{"role": "assistant", "content": full_content, "tool_calls": emitted_calls}],
                    prep.get("last_dialogue_id"),
                )

            final: Dict[str, Any] = {}
            if prep["include_usage"]:
                if not usage:
                    prompt_tokens = sum(_estimate_tokens(json.dumps(m, ensure_ascii=False)) for m in prep["messages"])
                    completion_tokens = _estimate_tokens(full_content + full_reasoning)
                    usage = {
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "total_tokens": prompt_tokens + completion_tokens,
                    }
                final["usage"] = usage
            yield chunk({}, finish_reason, final)
            yield "data: [DONE]\n\n"
        except MiMoError as exc:
            await _drop_empty_session(emitted_any)
            error = {"error": {"message": exc.message, "type": _error_type(exc.status_code), "code": exc.status_code}}
            yield "data: " + json.dumps(error, ensure_ascii=False) + "\n\n"
            yield "data: [DONE]\n\n"
        except Exception as exc:  # noqa: BLE001 - stream must always terminate
            logger.exception("stream failure: %s", exc)
            await _drop_empty_session(emitted_any)
            # Details stay in the log: str(exc) can carry paths and internals.
            error = {"error": {"message": "Internal server error", "type": "api_error", "code": 500}}
            yield "data: " + json.dumps(error, ensure_ascii=False) + "\n\n"
            yield "data: [DONE]\n\n"
        finally:
            if locked and session is not None:
                session.lock.release()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


@app.post("/v1/responses")
async def responses_shim(request: Request, auth=Depends(verify_api_key)):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    raw_input = body.get("input", "")
    if isinstance(raw_input, str):
        messages: List[Dict[str, Any]] = [{"role": "user", "content": raw_input}]
    elif isinstance(raw_input, list):
        messages = list(raw_input)
    else:
        messages = []
    if body.get("instructions"):
        instructions = str(body["instructions"])
        if CONFIG.responses_instructions_as_user:
            # Merge into the newest user turn: build_prompt keeps that turn in
            # the inline message, while earlier user turns would go to the file.
            for index in range(len(messages) - 1, -1, -1):
                msg = messages[index]
                if isinstance(msg, dict) and msg.get("role") == "user":
                    content = msg.get("content")
                    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
                    messages[index] = {**msg, "content": instructions + "\n\n" + text}
                    break
            else:
                messages.append({"role": "user", "content": instructions})
        else:
            messages = [{"role": "system", "content": instructions}] + messages

    chat_body = {
        "model": body.get("model") or CONFIG.default_model,
        "messages": messages,
        "tools": body.get("tools") or [],
        "stream": False,
    }
    prep = _prepare(chat_body)
    completion = await _complete_nonstream(prep)
    message = completion["choices"][0]["message"]

    output: List[Dict[str, Any]] = []
    text = message.get("content") or ""
    if text:
        output.append({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]})
    for call in message.get("tool_calls") or []:
        fn = call.get("function", {})
        output.append(
            {
                "type": "function_call",
                "id": call.get("id"),
                "call_id": call.get("id"),
                "name": fn.get("name", ""),
                "arguments": fn.get("arguments", "{}"),
            }
        )
    if not output:
        output.append({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": ""}]})

    return {
        "id": completion["id"],
        "object": "response",
        "created_at": completion["created"],
        "model": completion["model"],
        "output": output,
        "usage": completion.get("usage"),
        "status": "completed",
    }


def main() -> None:
    import sys

    import uvicorn

    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    print("=" * 62)
    print("  Free MiMo API  |  OpenAI-compatible agent proxy")
    print(f"  upstream : {CONFIG.base_url}")
    print(f"  listen   : http://{CONFIG.host}:{CONFIG.port}")
    print(f"  model    : {CONFIG.default_model}")
    print(f"  cookie   : {'loaded' if CONFIG.cookie else 'MISSING - run python scripts/login_capture.py'}")
    print(f"  react    : {'on' if CONFIG.react_mode else 'off'} | thinking: {'on' if CONFIG.enable_thinking else 'off'}")
    print("=" * 62)
    uvicorn.run(app, host=CONFIG.host, port=CONFIG.port, log_level="info")


if __name__ == "__main__":
    main()
