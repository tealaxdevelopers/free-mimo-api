"""Per-chat MiMo conversation registry.

OpenAI-compatible clients resend the whole transcript on every turn but do not
send a session id. A chat is identified by the assistant turns we returned
earlier: once the client echoes one of them back, the request belongs to that
chat and reuses its MiMo ``conversationId``. Two independent chats that both
start with "merhaba" stay separate because their first turns have no shared
assistant fingerprint.

An explicit id (header ``X-MiMo-Session`` / ``X-OpenCode-Session`` /
``X-Session-ID`` / ``X-Conversation-ID``, or body ``session_id`` /
``conversation_id``) overrides the automatic detection.

Only the messages added since the previous turn are sent upstream: the MiMo
conversation already holds the earlier turns server-side.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set

from .config import CONFIG


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "\n".join(parts)
    return "" if content is None else str(content)


def _hash(obj: Any) -> str:
    try:
        raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:
        raw = str(obj)
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:24]


def _arguments(value: Any) -> Any:
    """Clients echo tool arguments either as a JSON string or as a dict."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except Exception:
            return value
    return value


def _assistant_payload(message: Dict[str, Any]) -> Dict[str, Any]:
    calls: List[Dict[str, Any]] = []
    for call in message.get("tool_calls") or []:
        if not isinstance(call, dict):
            continue
        fn = call.get("function") or {}
        calls.append({"name": fn.get("name", ""), "arguments": _arguments(fn.get("arguments", {}))})
    return {"content": _text_of(message.get("content")), "tool_calls": calls}


def assistant_fingerprints(messages: Iterable[Any]) -> Set[str]:
    """Hashes of the assistant turns a client can echo back in a later request."""
    fingerprints: Set[str] = set()
    for message in messages or []:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        payload = _assistant_payload(message)
        if payload["content"] or payload["tool_calls"]:
            fingerprints.add(_hash(payload))
    return fingerprints


def prefix_signature(messages: Iterable[Any]) -> str:
    """Stable identity of the chat's beginning (first system text + first user text)."""
    parts: List[str] = []
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role in ("system", "user"):
            text = _text_of(message.get("content"))[:2000]
            if text:
                parts.append(f"{role}:{text}")
            if role == "user":
                break
    return _hash(parts)


def request_fingerprint(body: Any) -> str:
    """Identity of one client request, used to dedupe parallel retries/title calls."""
    if not isinstance(body, dict):
        return _hash(body)
    parts = {
        "messages": body.get("messages"),
        "model": body.get("model"),
        "tools": body.get("tools"),
    }
    return _hash(parts)


def first_message_key(messages: Iterable[Any]) -> str:
    """Fallback session id: hash of the first user message (or the first message)."""
    items = list(messages or [])
    chosen = None
    for msg in items:
        if isinstance(msg, dict) and msg.get("role") == "user":
            chosen = msg
            break
    if chosen is None and items:
        chosen = items[0]
    if chosen is None:
        return ""
    return _hash(chosen.get("content") if isinstance(chosen, dict) else chosen)


def history_signature(messages: Iterable[Any]) -> str:
    """Hash of the turns before the newest user message.

    Empty on a chat's first turn (never collides two identical 'merhaba' chats),
    stable from the second turn on even if the assistant reply was reformatted.
    """
    items = list(messages or [])
    last_user = -1
    for idx in range(len(items) - 1, -1, -1):
        msg = items[idx]
        if isinstance(msg, dict) and msg.get("role") == "user":
            last_user = idx
            break
    prior = items[:last_user] if last_user > 0 else []
    if not prior:
        return ""
    return _hash([
        {
            "role": msg.get("role"),
            "content": _text_of(msg.get("content")),
            "tool_calls": _assistant_payload(msg)["tool_calls"] if msg.get("role") == "assistant" else None,
        }
        for msg in prior
        if isinstance(msg, dict)
    ])


@dataclass
class ChatSession:
    key: str
    conversation_id: str
    fastchat: bool = False
    created_at: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    processed_count: int = 0
    prefix: str = ""
    history: str = ""
    dialogue_id: Optional[int] = None
    fingerprints: Set[str] = field(default_factory=set)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class SessionStore:
    def __init__(self, ttl_seconds: Optional[int] = None) -> None:
        self.ttl = float(
            ttl_seconds if ttl_seconds is not None else CONFIG.session_ttl_minutes * 60
        )
        self._sessions: Dict[str, ChatSession] = {}
        self._by_fingerprint: Dict[str, str] = {}
        self._by_history: Dict[str, str] = {}
        self._by_request: Dict[str, str] = {}
        self._key_locks: Dict[str, asyncio.Lock] = {}
        self._lock = asyncio.Lock()
        # Resolve + create + register must be atomic: a burst of parallel requests
        # from the same chat would otherwise open one MiMo conversation each.
        self.creation_lock = asyncio.Lock()

    def key_lock(self, key: str) -> asyncio.Lock:
        """Per-session queue: two requests for one chat never create two conversations."""
        lock = self._key_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._key_locks[key] = lock
        return lock

    def resolve_request(self, fingerprint: str) -> Optional[ChatSession]:
        key = self._by_request.get(fingerprint)
        return self._sessions.get(key) if key else None

    def bind_request(self, fingerprint: str, session: ChatSession) -> None:
        if fingerprint:
            self._by_request[fingerprint] = session.key

    def session_id_key(self, value: Any) -> Optional[str]:
        if value is None:
            return None
        text = str(value).strip()
        return "id:" + text[:256] if text else None

    async def resolve(
        self, messages: Iterable[Any], explicit_key: Optional[str] = None
    ) -> Optional[ChatSession]:
        prefix = prefix_signature(messages)
        async with self._lock:
            if explicit_key:
                # The client owns the session identity. OpenCode sends the same
                # ses_* id on every turn, but its system prompt can change between
                # turns (clock, tool list, environment). Never drop a real id.
                return self._sessions.get(explicit_key)

            candidates: List[ChatSession] = []
            for fingerprint in assistant_fingerprints(messages):
                key = self._by_fingerprint.get(fingerprint)
                session = self._sessions.get(key) if key else None
                if session is not None:
                    candidates.append(session)
            if not candidates:
                # The assistant turn may have been reformatted by the client; the
                # unchanged earlier turns are still a reliable identity.
                history = history_signature(messages)
                key = self._by_history.get(history) if history else None
                session = self._sessions.get(key) if key else None
                if session is not None:
                    candidates.append(session)
            if not candidates:
                return None
            return max(candidates, key=lambda item: item.last_seen)

    async def register(
        self,
        key: str,
        conversation_id: str,
        messages: Iterable[Any],
        fastchat: bool = False,
        dialogue_id: Optional[int] = None,
    ) -> ChatSession:
        session = ChatSession(
            key=key,
            conversation_id=conversation_id,
            fastchat=fastchat,
            # Nothing has been sent upstream yet: the first request still carries
            # the full transcript. ``touch`` advances this after the answer.
            processed_count=0,
            prefix=prefix_signature(messages),
            history=history_signature(messages),
            dialogue_id=dialogue_id,
        )
        async with self._lock:
            self._sessions[key] = session
            if session.history:
                self._by_history[session.history] = key
        return session

    async def touch(
        self,
        session: ChatSession,
        messages: Iterable[Any],
        emitted: Iterable[Any],
        dialogue_id: Optional[int] = None,
    ) -> None:
        """Record what the client will echo back and how much of the transcript we consumed."""
        fingerprints = assistant_fingerprints(emitted or [])
        async with self._lock:
            current = self._sessions.get(session.key)
            if current is not session:
                return
            session.last_seen = time.time()
            session.processed_count = max(session.processed_count, len(list(messages or [])))
            history = history_signature(messages)
            if history:
                session.history = history
                self._by_history[history] = session.key
            if dialogue_id:
                session.dialogue_id = dialogue_id
            for fingerprint in fingerprints:
                session.fingerprints.add(fingerprint)
                self._by_fingerprint[fingerprint] = session.key

    def _forget(self, session: ChatSession) -> None:
        # Caller must hold self._lock.
        if self._sessions.get(session.key) is session:
            del self._sessions[session.key]
        for fingerprint in session.fingerprints:
            if self._by_fingerprint.get(fingerprint) == session.key:
                del self._by_fingerprint[fingerprint]
        if session.history and self._by_history.get(session.history) == session.key:
            del self._by_history[session.history]
        for fingerprint, key in list(self._by_request.items()):
            if key == session.key:
                del self._by_request[fingerprint]

    async def forget(self, session: ChatSession) -> None:
        async with self._lock:
            self._forget(session)

    async def expire_old(self) -> List[ChatSession]:
        now = time.time()
        expired: List[ChatSession] = []
        async with self._lock:
            for session in list(self._sessions.values()):
                if now - session.last_seen > self.ttl:
                    expired.append(session)
                    self._forget(session)
        return expired


session_store = SessionStore()
