"""The prompt the proxy builds for MiMo, split by what it actually is.

* ``message`` — the IDE/CLI system prompts and the user's prompt. Always sent
  inline in the chat ``query``; never compressed or moved into a file.
* ``context`` — earlier turns, tool definitions, tool calls/results and the
  closing instruction. Uploaded as a text file when there is anything to put
  there; the query only carries a short pointer to it.
* ``tail`` — the same closing instruction for the inline fallback (used when
  uploads are disabled or fail).

Only the context side is ever compacted. A plain chat with no tools and no
history produces no file at all.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, replace
from typing import Any, Dict, Tuple

COMPACT_MARKER = "[... earlier transcript compacted by proxy ...]\n"

# Exactly what MiMo Studio's own composer prepends when a file is attached
# (`claw.file_block.prompt` in main.*.chunk.js). Using our own wording made the
# model try to "scrape" the file and fed the moderation prompt heuristics.
SITE_FILE_PROMPT = (
    "The above is a list of files uploaded by the user. "
    "Please download the files before answering the user's question."
)


def attachment_block(media: Dict[str, Any]) -> str:
    """The site's native <mimo-files> wrapper for an uploaded context file."""
    files = [{
        "name": media.get("name") or "context.txt",
        "size": media.get("size", 0),
        "url": media.get("url") or media.get("fileUrl") or "",
        "type": "txt",
    }]
    payload = {"files": files, "prompt": SITE_FILE_PROMPT}
    return "<mimo-files> " + json.dumps(payload, ensure_ascii=False) + " </mimo-files>"


def compact(header_chars: int, text: str, max_chars: int) -> str:
    """Keep the newest part of ``text`` so ``header_chars + text`` fits the budget."""
    budget = max(1000, max_chars - header_chars - 600)
    if len(text) <= budget:
        return text
    keep = max(1000, budget - len(COMPACT_MARKER))
    return COMPACT_MARKER + text[-keep:]


@dataclass(frozen=True)
class Prompt:
    message: str  # system prompts + user prompt -> sent as the chat message
    context: str  # history + tools + tool results -> uploaded as a text file
    tail: str = ""  # closing instruction for the inline fallback
    needs_file: bool = False  # True when context contains real material, not just the instruction
    system_message: str = ""  # the IDE/CLI block, so it can be moved to the file on moderation

    def with_system_in_file(self) -> "Prompt":
        """Retry shape: the chat message keeps only the user's own prompt."""
        if not self.system_message:
            return self
        message = self.message
        if message.startswith(self.system_message):
            message = message[len(self.system_message):].lstrip("\n")
        return replace(
            self,
            message=message or self.message,
            context=self.system_message + "\n\n" + self.context,
            needs_file=True,
        )

    @property
    def has_context(self) -> bool:
        return self.needs_file and bool(self.context.strip())

    def inline(self, max_chars: int) -> str:
        """Everything inline: message first and intact, only context is compacted."""
        if not self.context:
            return "\n\n".join(part for part in (self.message, self.tail) if part)
        context = "[CONTEXT]\n" + compact(len(self.message), self.context, max_chars)
        return "\n\n".join(part for part in (self.message, context, self.tail) if part)

    def as_file(self, max_chars: int, name: str = "") -> Tuple[str, str]:
        """(text of the file to upload, the message that stays inline).

        The client adds the site's native ``<mimo-files>`` block once the upload
        returns its real URL/size, so no made-up pointer text is sent to MiMo.
        """
        context = self.context
        if len(context) > max_chars:
            keep = max(1000, max_chars - len(COMPACT_MARKER))
            context = COMPACT_MARKER + context[-keep:]
        return context, self.message

    def extended(self, extra: str) -> "Prompt":
        """The same prompt with more text appended to the closing instruction."""
        return replace(
            self,
            context=self.context + extra,
            tail=self.tail + extra,
        )
