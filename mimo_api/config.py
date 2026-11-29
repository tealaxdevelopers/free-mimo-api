"""free-mimo-api configuration.

Everything is sourced from (in order): dataclass defaults, config.json,
environment variables. The cookie is the only required piece.
"""
from __future__ import annotations

import ipaddress
import json
import os
import secrets
import sys
from dataclasses import dataclass, field
from typing import Any, List, Optional

# config.json, cookies.json and .api_key live next to the package, in the project root.
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULT_MODELS: List[str] = [
    "mimo-v2.6-flash",
    "mimo-v2.6-pro",
    "mimo-v2.6-pro-ultraspeed-studio",
    "mimo-v2-flash",
    "mimo-v2-flash-studio",
    "mimo-v2-pro",
    "mimo-v2-omni",
    "mimo-v2.5-pro",
    "mimo-v2.5",
    "mimo-v2.1-pro",
    "mimo-v2.1-omni",
]

# The site's web-search enum, in the order we expose it as 0 / 1 / 2.
WEB_SEARCH_MODES = ("disabled", "auto", "enabled")


def parse_web_search(value: Any) -> Optional[int]:
    """Normalize a web-search setting to 0 (disabled), 1 (auto) or 2 (enabled).

    Accepts the numeric form used by config/env, booleans, and the names the
    site itself uses. Returns None when the value is not recognized.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, str):
        text = value.strip().lower()
        if text in WEB_SEARCH_MODES:
            return WEB_SEARCH_MODES.index(text)
        if text in ("true", "on", "yes"):
            return 1
        if text in ("false", "off", "no", "none", ""):
            return 0
        try:
            number = int(text)
        except ValueError:
            return None
    else:
        try:
            number = int(value)
        except (TypeError, ValueError):
            return None
    return max(0, min(len(WEB_SEARCH_MODES) - 1, number))


@dataclass
class AppConfig:
    host: str = "127.0.0.1"
    port: int = 8787

    # Client-facing bearer token. Empty on loopback = no auth.
    api_key: Optional[str] = None
    allow_unauthenticated: bool = False

    # Upstream
    base_url: str = "https://aistudio.xiaomimimo.com"
    # Raw Cookie header, or a JSON/Netscape cookie export readable via cookie_file.
    cookie: str = ""
    cookie_file: str = "cookies.json"

    default_model: str = "mimo-v2.6-flash"
    supported_models: List[str] = field(default_factory=lambda: list(DEFAULT_MODELS))

    enable_thinking: bool = True
    # 0 = disabled, 1 = auto, 2 = enabled (sent upstream as the site's string enum)
    web_search_status: int = 0
    # False -> /open-apis/bot/chat (v2). True -> /open-apis/react/chat (v3).
    react_mode: bool = False

    # Prompt / transcript shaping.
    # Measured on /open-apis/react/chat: 102000 chars accepted, 103000 returns
    # "the text you sent is too long". The hard boundary is 102400 (100 KiB).
    max_query_chars: int = 100000  # ~1.5% margin under the measured 102400
    # UltraSpeed/fastchat has its own, smaller boundary: 49000 chars accepted,
    # 50000 returns "query is too long". Hard limit is 49152 (48 KiB).
    fastchat_max_query_chars: int = 48000
    # Upload the context layer as text file(s). The site's own upload path is used
    # (presigned PUT + parse). Plain chat may not expose file contents to the model,
    # so the inline path remains the automatic fallback.
    upload_context: bool = True
    inline_query_chars: int = 100000  # same measured inline boundary
    # Site config advertises 1M-token context and 100 MB / 50 files per upload.
    max_context_chars: int = 1000000
    # Split the context into several smaller documents. A chunk stays far below
    # the 100 KiB inline query limit, and every part gets its own readable header.
    chunk_size_chars: int = 50000
    max_context_files: int = 20  # site allows 50; keep margin

    # Progressive delivery: when the context has more files than one batch can
    # hold, send batch i/n both inline and as files. The model answers each batch
    # but signals MIMO_CONTINUE until the last one, which ends with MIMO_DONE.
    progress_batching: bool = True
    progress_batch_files: int = 2
    # grep/glob/read results listing more paths than this are processed in batches.
    tool_file_batch_size: int = 8
    context_file_name: str = "context.txt"
    max_tool_result_chars: int = 100000  # per tool result; 1M-token upstream context
    tool_reminder: bool = True
    # Responses API: send `instructions` inside the newest user message instead
    # of as a system message. Keeps it in the inline prompt, never in a file.
    responses_instructions_as_user: bool = False

    # Append incoming request headers/fingerprints to .debug_requests.log for diagnosis.
    debug_requests: bool = False

    # If MiMo moderation rejects the message (sensitive_query), retry once with the
    # IDE/CLI system prompt moved into the attached file instead of the chat message.
    system_as_file: bool = False

    # Remove MiMo conversations that went idle or were left empty by a failed request.
    # Session conversations live as long as the session (session_ttl_minutes).
    cleanup_conversations: bool = True

    # One MiMo conversation per chat session instead of one per HTTP request.
    # The session is detected from the assistant turns the client sends back, so
    # two independent chats with the same first message never share a conversation.
    session_conversations: bool = True
    session_ttl_minutes: int = 120

    # MiMo's cookie session serves one chat stream at a time. Serialising upstream
    # calls keeps parallel OpenCode chats from starving each other (empty replies).
    max_concurrent_requests: int = 1
    rate_limit_per_minute: int = 0  # 0 = off

    # Continuation when the upstream reports a truncated answer
    auto_continue: bool = False
    max_continuations: int = 2
    continuation_prompt: str = "Continue exactly from where you left off. Do not repeat anything."

    # Response shaping
    include_reasoning_nonstream: bool = True
    # Emit thinking blocks in streaming responses too. Both field names are sent
    # so OpenAI-compatible clients (OpenCode, Cline, Continue, ...) pick theirs.
    emit_reasoning_stream: bool = True
    emit_reasoning_alias: bool = True  # also send the `reasoning` delta/field

    # Transport
    request_timeout: float = 300.0
    connect_timeout: float = 20.0
    max_retries: int = 2
    proxy: Optional[str] = None


def _is_loopback(host: str) -> bool:
    h = (host or "").strip().lower()
    if h == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _cookie_pair(name: str, value: Any) -> str:
    return f"{name}={str(value).strip().strip(chr(34))}"


def parse_cookie_input(raw: str) -> str:
    """Normalize raw header / JSON export / Netscape export into one Cookie header."""
    if not raw:
        return ""
    text = raw.strip()
    if not text:
        return ""

    if text.lower().startswith("cookie:"):
        text = text[7:].strip()

    # JSON export: [{name,value}], {"cookies":[...]}, {"name":"value",...}
    if text[0] in "[{":
        try:
            data = json.loads(text)
        except Exception:
            data = None
        if data is not None:
            if isinstance(data, dict) and isinstance(data.get("cookies"), list):
                data = data["cookies"]
            if isinstance(data, list):
                items = [item for item in data if isinstance(item, dict) and item.get("name")]
                scoped = [
                    item for item in items
                    if str(item.get("domain", "")).lower().lstrip(".").endswith("xiaomimimo.com")
                ]
                if scoped:
                    items = scoped
                parts = [_cookie_pair(item["name"], item.get("value", "")) for item in items]
                if parts:
                    return "; ".join(parts)
            elif isinstance(data, dict) and all(isinstance(v, str) for v in data.values()):
                return "; ".join(_cookie_pair(k, v) for k, v in data.items())

    # Netscape cookies.txt
    if "\t" in text:
        parts = []
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            fields = line.split("\t")
            if len(fields) >= 7:
                parts.append(_cookie_pair(fields[5], fields[6]))
        if parts:
            return "; ".join(parts)

    # Raw header: normalize whitespace and strip surrounding quotes per value.
    parts = []
    for chunk in text.replace("\r", "").replace("\n", ";").split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        key, _, value = chunk.partition("=")
        key = key.strip()
        if key:
            parts.append(_cookie_pair(key, value))
    return "; ".join(parts)


def _load_cookie(cfg: AppConfig) -> str:
    if cfg.cookie:
        return parse_cookie_input(cfg.cookie)
    path = cfg.cookie_file
    if path and not os.path.isabs(path):
        path = os.path.join(PROJECT_ROOT, path)
    if path and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return parse_cookie_input(f.read())
        except OSError:
            pass
    return ""


def _enforce_auth(cfg: AppConfig) -> None:
    """Never serve a non-loopback bind without a bearer token."""
    if cfg.api_key or _is_loopback(cfg.host) or cfg.allow_unauthenticated:
        return
    key_path = os.path.join(PROJECT_ROOT, ".api_key")
    key = None
    try:
        with open(key_path, "r", encoding="utf-8") as f:
            key = f.read().strip() or None
    except OSError:
        pass
    if not key:
        key = "sk-mimo-" + secrets.token_urlsafe(32)
        try:
            with open(key_path, "w", encoding="utf-8") as f:
                f.write(key)
        except OSError as exc:
            # The key would be lost on the next start, so this is the one case where we show it.
            print(
                f"[security] could not save {key_path} ({exc}); this run uses the key {key}",
                file=sys.stderr,
            )
        else:
            # Do not print the secret itself: stdout is often collected into logs.
            print(
                f"[security] non-loopback bind without api_key: generated one and saved it to {key_path} "
                f"({key[:12]}...). Clients must send 'Authorization: Bearer <key>'.",
                file=sys.stderr,
            )
    cfg.api_key = key


def _web_search_env(value: str) -> int:
    parsed = parse_web_search(value)
    if parsed is None:
        raise ValueError(value)
    return parsed


def load_config() -> AppConfig:
    cfg = AppConfig()
    config_path = os.path.join(PROJECT_ROOT, "config.json")
    if os.path.exists(config_path):
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            for key, value in data.items():
                if hasattr(cfg, key) and value is not None:
                    setattr(cfg, key, value)
        except Exception as exc:
            print(f"[warn] failed to load config.json: {exc}", file=sys.stderr)

    env_map = {
        "HOST": ("host", str),
        "PORT": ("port", int),
        "API_KEY": ("api_key", lambda v: v.strip() or None),
        "ALLOW_UNAUTHENTICATED": ("allow_unauthenticated", lambda v: v.lower() in ("1", "true", "yes")),
        "MIMO_BASE_URL": ("base_url", str),
        "MIMO_COOKIE": ("cookie", str),
        "MIMO_COOKIE_FILE": ("cookie_file", str),
        "MIMO_MODEL": ("default_model", str),
        "MIMO_ENABLE_THINKING": ("enable_thinking", lambda v: v.lower() in ("1", "true", "yes")),
        "MIMO_WEB_SEARCH": ("web_search_status", _web_search_env),
        "MIMO_REACT_MODE": ("react_mode", lambda v: v.lower() in ("1", "true", "yes")),
        "MIMO_MAX_QUERY_CHARS": ("max_query_chars", int),
        "MIMO_FASTCHAT_MAX_QUERY_CHARS": ("fastchat_max_query_chars", int),
        "MIMO_UPLOAD_CONTEXT": ("upload_context", lambda v: v.lower() in ("1", "true", "yes")),
        "MIMO_INLINE_QUERY_CHARS": ("inline_query_chars", int),
        "MIMO_MAX_CONTEXT_CHARS": ("max_context_chars", int),
        "MIMO_CHUNK_SIZE_CHARS": ("chunk_size_chars", int),
        "MIMO_MAX_CONTEXT_FILES": ("max_context_files", int),
        "MIMO_PROGRESS_BATCHING": ("progress_batching", lambda v: v.lower() in ("1", "true", "yes")),
        "MIMO_PROGRESS_BATCH_FILES": ("progress_batch_files", int),
        "MIMO_CONTEXT_FILE_NAME": ("context_file_name", str),
        "MIMO_MAX_TOOL_RESULT_CHARS": ("max_tool_result_chars", int),
        "MIMO_TOOL_REMINDER": ("tool_reminder", lambda v: v.lower() in ("1", "true", "yes")),
        "MIMO_SYSTEM_AS_FILE": ("system_as_file", lambda v: v.lower() in ("1", "true", "yes")),
        "MIMO_DEBUG_REQUESTS": ("debug_requests", lambda v: v.lower() in ("1", "true", "yes")),
        "MIMO_RESPONSES_INSTRUCTIONS_AS_USER": (
            "responses_instructions_as_user", lambda v: v.lower() in ("1", "true", "yes")
        ),
        "MIMO_CLEANUP_CONVERSATIONS": ("cleanup_conversations", lambda v: v.lower() in ("1", "true", "yes")),
        "MIMO_SESSION_CONVERSATIONS": ("session_conversations", lambda v: v.lower() in ("1", "true", "yes")),
        "MIMO_SESSION_TTL_MINUTES": ("session_ttl_minutes", int),
        "MIMO_MAX_CONCURRENT_REQUESTS": ("max_concurrent_requests", int),
        "MIMO_RATE_LIMIT_PER_MINUTE": ("rate_limit_per_minute", int),
        "MIMO_AUTO_CONTINUE": ("auto_continue", lambda v: v.lower() in ("1", "true", "yes")),
        "MIMO_MAX_CONTINUATIONS": ("max_continuations", int),
        "MIMO_INCLUDE_REASONING": ("include_reasoning_nonstream", lambda v: v.lower() in ("1", "true", "yes")),
        "MIMO_EMIT_REASONING_STREAM": ("emit_reasoning_stream", lambda v: v.lower() in ("1", "true", "yes")),
        "MIMO_EMIT_REASONING_ALIAS": ("emit_reasoning_alias", lambda v: v.lower() in ("1", "true", "yes")),
        "MIMO_REQUEST_TIMEOUT": ("request_timeout", float),
        "MIMO_CONNECT_TIMEOUT": ("connect_timeout", float),
        "MIMO_MAX_RETRIES": ("max_retries", int),
        "MIMO_PROXY": ("proxy", lambda v: v.strip() or None),
    }
    for env_key, (attr, cast) in env_map.items():
        value = os.getenv(env_key)
        if value is not None:
            try:
                setattr(cfg, attr, cast(value))
            except Exception:
                pass

    # config.json may spell the mode by name ("auto"); keep the field numeric.
    cfg.web_search_status = parse_web_search(cfg.web_search_status) or 0

    _enforce_auth(cfg)
    cfg.cookie = _load_cookie(cfg)
    return cfg


CONFIG = load_config()
