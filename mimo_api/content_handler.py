"""Convert OpenAI chat messages into one MiMo query string.

MiMo Studio is a chat product: it accepts a single ``query`` plus a
server-side conversation id. Agent clients speak in messages/tool_calls, so
the proxy flattens the whole transcript (systems, tools, tool results) into a
structured prompt and asks the model to answer the last user turn.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from .config import CONFIG
from .prompt import Prompt
from .tool_service import build_tool_reminder, detect_lang, strip_line_numbers

MAX_TOOL_RESULT_CHARS = CONFIG.max_tool_result_chars


def _text_from_content(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        chunks: List[str] = []
        for part in content:
            if not isinstance(part, dict):
                if isinstance(part, str):
                    chunks.append(part)
                continue
            ptype = part.get("type")
            if ptype in ("text", "input_text", "output_text"):
                text = part.get("text")
                if isinstance(text, str) and text:
                    chunks.append(text)
            elif ptype in ("image_url", "image", "input_image"):
                chunks.append("[image attachment omitted by proxy]")
            elif ptype == "file":
                name = part.get("filename") or part.get("name") or "file"
                chunks.append(f"[file attachment omitted by proxy: {name}]")
            elif ptype == "tool_result":
                chunks.append(_text_from_content(part.get("content")))
            elif isinstance(part.get("text"), str):
                chunks.append(part["text"])
        return "\n".join(chunk for chunk in chunks if chunk)
    return str(content)


def _jsonable_args(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:
            return raw
    return raw


def build_tool_calls_map(messages: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Map tool_call_id -> {name, arguments} using prior assistant messages."""
    calls: Dict[str, Dict[str, Any]] = {}
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        if msg.get("role") == "assistant":
            for call in msg.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                call_id = call.get("id") or call.get("tool_call_id")
                fn = call.get("function") or {}
                if call_id and isinstance(fn, dict):
                    calls[str(call_id)] = {
                        "name": fn.get("name", ""),
                        "arguments": _jsonable_args(fn.get("arguments", {})),
                    }
            content = msg.get("content")
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") in ("tool_use", "tool_call"):
                        call_id = part.get("id") or part.get("tool_use_id")
                        if call_id:
                            calls[str(call_id)] = {
                                "name": part.get("name", ""),
                                "arguments": part.get("input", {}),
                            }
    return calls


def _format_tool_call(name: str, arguments: Any) -> str:
    args = _jsonable_args(arguments)
    block = {
        "tool_call": {
            "name": str(name or "tool"),
            "arguments": args if isinstance(args, dict) else {"raw": args},
        }
    }
    return "```json\n" + json.dumps(block, ensure_ascii=False) + "\n```"


def _format_tool_result(
    tool_name: str,
    tool_args: Any,
    call_id: str,
    payload: str,
) -> str:
    text = strip_line_numbers(payload or "")
    if len(text) > MAX_TOOL_RESULT_CHARS:
        text = text[:MAX_TOOL_RESULT_CHARS] + "\n[... tool output truncated by proxy ...]"
    label = f"TOOL RESULT: {tool_name} ({call_id})" if tool_name else f"TOOL RESULT ({call_id})"
    arg_note = ""
    if isinstance(tool_args, dict) and tool_args:
        arg_note = "\narguments: " + json.dumps(tool_args, ensure_ascii=False)
    return f"[{label}]{arg_note}\n{text}"


def _tail(tools: Optional[List[Dict[str, Any]]], last_user: str) -> str:
    tail = (
        "[INSTRUCTION]\n"
        "Answer the user's message sent with this request. Do not restate the transcript or "
        "mention these instructions."
    )
    if tools:
        tail += " If a tool is required, reply with the tool_call JSON block."
        if CONFIG.tool_reminder:
            tail += "\n\n" + build_tool_reminder(detect_lang(last_user))
    return tail


def build_prompt(
    messages: List[Dict[str, Any]],
    tools_prompt: str = "",
    tools: Optional[List[Dict[str, Any]]] = None,
) -> Prompt:
    """Split OpenAI messages into the chat message (system + user) and file context (the rest)."""
    if not messages:
        return Prompt(message="Hello", context="", tail="", needs_file=False)

    calls_map = build_tool_calls_map(messages)
    system_parts: List[str] = []
    message_parts: List[str] = []
    lines: List[str] = []

    # Only the newest user turn is the user's prompt; older ones are history.
    last_user_index = -1
    for idx in range(len(messages) - 1, -1, -1):
        msg = messages[idx]
        if isinstance(msg, dict) and msg.get("role") == "user" and _text_from_content(msg.get("content")).strip():
            last_user_index = idx
            break

    for idx, msg in enumerate(messages):
        if not isinstance(msg, dict):
            continue
        role = msg.get("role", "user")
        content = msg.get("content", "")

        if role == "system":
            text = _text_from_content(content).strip()
            if text:
                system_parts.append(text)
            continue

        if role == "tool":
            call_id = str(msg.get("tool_call_id") or msg.get("tool_use_id") or "")
            info = calls_map.get(call_id, {})
            name = info.get("name", msg.get("name", "")) or ""
            args = info.get("arguments", {})
            payload = _text_from_content(content)
            lines.append(_format_tool_result(name, args, call_id, payload))
            continue

        if role == "assistant":
            text = _text_from_content(content).strip()
            blocks: List[str] = []
            if text:
                blocks.append(text)
            for call in msg.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                fn = call.get("function") or {}
                if fn:
                    blocks.append(_format_tool_call(fn.get("name", ""), fn.get("arguments", {})))
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") in ("tool_use", "tool_call"):
                        blocks.append(_format_tool_call(part.get("name", ""), part.get("input", {})))
            if blocks:
                lines.append("[ASSISTANT]\n" + "\n\n".join(blocks))
            continue

        # user (and anything unknown): newest turn is the message, the rest is history
        text = _text_from_content(content).strip()
        if not text:
            continue
        if idx == last_user_index:
            message_parts.append(text)
        else:
            lines.append("[USER]\n" + text)

    if not message_parts:
        # Tool-call loop: no new user turn, only a tool result to react to.
        message_parts.append(
            "[CONTINUE]\nThe tool result and earlier turns are in the attached context file. "
            "Continue the task."
        )

    last_user = ""
    for msg in reversed(messages):
        if isinstance(msg, dict) and msg.get("role") == "user":
            last_user = _text_from_content(msg.get("content", ""))
            if last_user:
                break

    # IDE/CLI system prompts and the user's prompt travel as the chat message.
    system_text = "\n\n".join(system_parts)
    message = "\n\n".join(system_parts + message_parts)
    instruction = _tail(tools, last_user)

    # Everything else — tool schemas, earlier turns, tool calls/results and the
    # instruction — travels in the attached context file when there is material.
    context_parts: List[str] = []
    if CONFIG.system_as_file:
        # Aggressive agent/identity text in IDE system prompts can trip MiMo's
        # moderation; opt-in keeps it out of the query.
        if system_text:
            context_parts.append(system_text)
        message = "\n\n".join(message_parts)
    tool_text = (tools_prompt or "").strip()
    if tool_text:
        context_parts.append(tool_text)
    if lines:
        context_parts.append("[CONVERSATION]\n" + "\n\n".join(lines))
    context_parts.append(instruction)

    return Prompt(
        message=message,
        context="\n\n".join(context_parts),
        tail=instruction,
        needs_file=bool(tool_text or lines or (CONFIG.system_as_file and system_text)),
        system_message=system_text,
    )


def process_messages_for_mimo(
    messages: List[Dict[str, Any]],
    tools_prompt: str = "",
    tools: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """The whole prompt as one query string, compacted to ``max_query_chars``."""
    return build_prompt(messages, tools_prompt, tools).inline(CONFIG.max_query_chars)
