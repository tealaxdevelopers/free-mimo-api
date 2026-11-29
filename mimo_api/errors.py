"""Exceptions shared by the MiMo client and the stream normalizer."""
from __future__ import annotations

from typing import Any

# What the site answers when the query is longer than it accepts (English and Chinese variants).
_TOO_LONG_HINTS = ("too long", "过长", "太长", "超长", "长度超")


def looks_too_long(message: str) -> bool:
    text = (message or "").lower()
    return any(hint in text for hint in _TOO_LONG_HINTS)


class MiMoError(RuntimeError):
    def __init__(self, message: str, status_code: int = 502, login_url: str = "", code: Any = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.login_url = login_url
        self.code = code


class UploadError(MiMoError):
    """Uploading the context file failed; the request can still go out inline."""


class UpgradeRequested(Exception):
    """The upstream asked the client to refresh (the site's protocol changed)."""
