"""free-mimo-api configuration.

Everything is sourced from (in order): dataclass defaults, config.json,
environment variables. The cookie is the only required piece.
"""
from __future__ import annotations

import ipaddress
import json
import os
import secrets
from dataclasses import dataclass, field
from typing import List, Optional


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
    # 0 = disabled, 1 = auto, 2 = forced (site enum)
    web_search_status: int = 0
    # False -> /open-apis/bot/chat (v2). True -> /open-apis/react/chat (v3).
    react_mode: bool = False

    # Prompt / transcript shaping
    max_query_chars: int = 96000
    max_tool_result_chars: int = 24000
    tool_reminder: bool = True

    # Delete the per-request MiMo conversation after it finishes so history stays clean
    cleanup_conversations: bool = True

    # Continuation when the upstream reports a truncated answer
    auto_continue: bool = False
    max_continuations: int = 2
    continuation_prompt: str = "Continue exactly from where you left off. Do not repeat anything."

    # Response shaping
    include_reasoning_nonstream: bool = True
    emit_reasoning_stream: bool = False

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


def _cookie_value(name: str, value: Any) -> str:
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
                parts = [_cookie_value(item["name"], item.get("value", "")) for item in items]
                if parts:
                    return "; ".join(parts)
            elif isinstance(data, dict) and all(isinstance(v, str) for v in data.values()):
                return "; ".join(_cookie_value(k, v) for k, v in data.items())

    # Netscape cookies.txt
    if "\t" in text:
        parts = []
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            fields = line.split("\t")
            if len(fields) >= 7:
                parts.append(_cookie_value(fields[5], fields[6]))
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
            parts.append(_cookie_value(key, value))
    return "; ".join(parts)


def _load_cookie(cfg: AppConfig) -> str:
    if cfg.cookie:
        return parse_cookie_input(cfg.cookie)
    path = cfg.cookie_file
    if path and not os.path.isabs(path):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), path)
    if path and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return parse_cookie_input(f.read())
        except OSError:
            pass
    return ""


def _enforce_auth(cfg: AppConfig) -> None:
    if cfg.api_key or _is_loopback(cfg.host) or cfg.allow_unauthenticated:
        return
    key_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".api_key")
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
        except OSError:
            pass
        print(f"[security] exposed bind without api_key; generated one: {key}")
    cfg.api_key = key


def load_config() -> AppConfig:
    cfg = AppConfig()
    root = os.path.dirname(os.path.abspath(__file__))
    config_path = os.path.join(root, "config.json")
    if os.path.exists(config_path):
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            for key, value in data.items():
                if hasattr(cfg, key) and value is not None:
                    setattr(cfg, key, value)
        except Exception as exc:
            print(f"[warn] failed to load config.json: {exc}")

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
        "MIMO_WEB_SEARCH": ("web_search_status", int),
        "MIMO_REACT_MODE": ("react_mode", lambda v: v.lower() in ("1", "true", "yes")),
        "MIMO_MAX_QUERY_CHARS": ("max_query_chars", int),
        "MIMO_MAX_TOOL_RESULT_CHARS": ("max_tool_result_chars", int),
        "MIMO_TOOL_REMINDER": ("tool_reminder", lambda v: v.lower() in ("1", "true", "yes")),
        "MIMO_CLEANUP_CONVERSATIONS": ("cleanup_conversations", lambda v: v.lower() in ("1", "true", "yes")),
        "MIMO_AUTO_CONTINUE": ("auto_continue", lambda v: v.lower() in ("1", "true", "yes")),
        "MIMO_MAX_CONTINUATIONS": ("max_continuations", int),
        "MIMO_INCLUDE_REASONING": ("include_reasoning_nonstream", lambda v: v.lower() in ("1", "true", "yes")),
        "MIMO_EMIT_REASONING_STREAM": ("emit_reasoning_stream", lambda v: v.lower() in ("1", "true", "yes")),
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

    _enforce_auth(cfg)
    cfg.cookie = _load_cookie(cfg)
    return cfg


CONFIG = load_config()
