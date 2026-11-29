"""Turns MiMo's SSE events into clean content / reasoning / usage events.

Pure logic, no I/O: ThinkSplitter separates inline ``<think>`` reasoning, DeltaJoiner
collapses replayed chunks, and StreamNormalizer ties them to the site's event vocabulary.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from .errors import MiMoError, UpgradeRequested, looks_too_long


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
    """Collapse MiMo's replayed stream chunks without corrupting real text.

    The upstream sometimes restarts its output mid-stream. Only two explicit shapes
    are recognised:

    * a *restart*: a chunk that repeats everything emitted so far and then continues
      (or a long chunk that repeats the beginning), and
    * a *snapshot*: the first chunk is a whole sentence that is then re-sent piece by
      piece.

    A chunk that merely shares a prefix or suffix with earlier text is real output and is
    never trimmed, so words such as "TOOL_CALL" or "three" survive intact.
    """

    REPLAY_MIN = 8  # shortest chunk treated as a restart of earlier output
    SNAPSHOT_MIN = 24  # a first chunk this long (with sentence punctuation) may be a snapshot
    SNAPSHOT_FIND_MIN = 3  # tinier chunks are never searched for inside a snapshot

    def __init__(self) -> None:
        self.acc = ""
        self._snapshot = False
        self._replay_at: Optional[int] = None  # where in acc the replay currently is

    def _extend(self, text: str) -> str:
        self.acc += text
        self._replay_at = None
        self._snapshot = False
        return text

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        if not self.acc:
            self.acc = chunk
            self._snapshot = (
                len(chunk) >= self.SNAPSHOT_MIN
                and " " in chunk
                and any(mark in chunk for mark in ".?!")
            )
            return chunk

        # 1. a replay is already in progress: keep following it
        if self._replay_at is not None:
            pos = self._replay_at
            if self.acc.startswith(chunk, pos):
                self._replay_at = pos + len(chunk)
                return ""
            tail = self.acc[pos:]
            if tail and chunk.startswith(tail):  # the replay caught up and went on
                return self._extend(chunk[len(tail):])
            self._replay_at = None
            self._snapshot = False

        # 2. a restart from the beginning
        if len(chunk) >= self.REPLAY_MIN and self.acc.startswith(chunk):
            self._replay_at = len(chunk)
            return ""
        if len(self.acc) >= self.REPLAY_MIN and chunk.startswith(self.acc):
            return self._extend(chunk[len(self.acc):])

        # 3. the first (snapshot) chunk being re-sent in pieces; checked once only
        if self._snapshot:
            self._snapshot = False
            if len(chunk) >= self.SNAPSHOT_FIND_MIN:
                pos = self.acc.find(chunk)
                if pos >= 0:
                    self._replay_at = pos + len(chunk)
                    return ""

        return self._extend(chunk)


def as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _normalize_usage(data: Dict[str, Any]) -> Dict[str, int]:
    native = data.get("nativeUsage") if isinstance(data.get("nativeUsage"), dict) else {}
    prompt = data.get("promptTokens") or data.get("prompt_tokens") or native.get("prompt_tokens") or 0
    completion = data.get("completionTokens") or data.get("completion_tokens") or native.get("completion_tokens") or 0
    total = data.get("totalTokens") or data.get("total_tokens") or native.get("total_tokens") or 0
    prompt, completion, total = as_int(prompt), as_int(completion), as_int(total)
    if not total:
        total = prompt + completion
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}


# messageType values the web client treats like the SSE event of the same name.
_MESSAGE_TYPES = frozenset({"error", "sensitive_query", "sensitive_title", "tip_ratio", "tip_truncate"})
_REASONING_TYPES = frozenset({"thinking", "reasoning"})


class StreamNormalizer:
    """Turns MiMo SSE events into ``dialog_id`` / ``content`` / ``reasoning`` / ``usage`` events.

    ``handle`` may raise MiMoError (the site reported a failure) or UpgradeRequested.
    ``emitted_any`` tells whether any answer text has been produced, i.e. whether
    retrying the request on another protocol is still safe.
    """

    def __init__(self) -> None:
        self.splitter = ThinkSplitter()
        self.joiner = DeltaJoiner()
        self.dialog_id: Optional[int] = None
        self.usage: Dict[str, int] = {}
        self.finish_reason = "stop"
        self.saw_finish = False
        self.emitted_any = False

    def _emit(self, content: str, reasoning: str) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        if reasoning:
            out.append({"type": "reasoning", "delta": reasoning})
        if content:
            out.append({"type": "content", "delta": content})
        if out:
            self.emitted_any = True
        return out

    def _text(self, text: str) -> List[Dict[str, Any]]:
        # The site frames its <think> tags with NUL characters (``<think>\0...</think>\0``);
        # they are never part of an answer and would leak into content and reasoning.
        text = text.replace("\x00", "")
        if not text:
            return []
        content, reasoning = self.splitter.feed(self.joiner.feed(text))
        return self._emit(content, reasoning)

    def _message(self, data: Dict[str, Any]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        text = data.get("content")
        if not isinstance(text, str):
            text = data.get("message") if isinstance(data.get("message"), str) else ""

        native = data.get("reasoningContent")
        if isinstance(native, str):
            native = native.replace("\x00", "")
            if native:
                out += self._emit("", native)

        kind = data.get("messageType") or data.get("type")
        if isinstance(kind, str) and kind.lower() in _REASONING_TYPES:
            # the whole text of this event is reasoning, not answer content
            return out + self._emit("", text.replace("\x00", ""))
        return out + self._text(text)

    def handle(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        name = event.get("event") or "message"
        raw = (event.get("data") or "").strip()
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except Exception:
            data = {"content": raw}
        if not isinstance(data, dict):
            data = {"content": str(data)}

        # The web client classifies a "message" by its messageType before the event name.
        message_type = data.get("messageType")
        if name == "message" and isinstance(message_type, str) and message_type in _MESSAGE_TYPES:
            name = message_type

        if name == "dialogId":
            self.dialog_id = as_int(data.get("content", data.get("dialogId")))
            return [{"type": "dialog_id", "id": self.dialog_id}]

        if name == "message":
            return self._message(data)

        if name == "usage":
            self.usage = _normalize_usage(data)
            return [{"type": "usage", "usage": self.usage}]

        if name == "finish":
            self.saw_finish = True
            hint = str(data.get("content") or data.get("finishReason") or "").lower()
            if "length" in hint or "truncat" in hint:
                self.finish_reason = "length"
            return []

        if name == "sensitive_title":
            return []  # title-only moderation; the answer itself is still usable

        if name in ("error", "sensitive_query", "quota_alert"):
            message = data.get("content") or data.get("message") or name
            if not isinstance(message, str):
                message = json.dumps(message, ensure_ascii=False)
            if name == "error" and _is_upgrade_marker(message):
                raise UpgradeRequested(message)
            code = "too_long" if name == "error" and looks_too_long(message) else None
            if name == "sensitive_query":
                code = "sensitive_query"
            raise MiMoError(f"MiMo {name}: {message}", 429 if name == "quota_alert" else 400, code=code)

        if name == "tip_truncate":
            self.finish_reason = "length"
            return []

        if name in ("tip_ratio", "web_search", "doc"):
            return []

        text = data.get("content")
        return self._text(text) if isinstance(text, str) and text else []

    def flush(self) -> List[Dict[str, Any]]:
        content, reasoning = self.splitter.flush()
        return self._emit(content, reasoning)
