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
from typing import Any, Dict, List, Tuple

COMPACT_MARKER = "[... earlier transcript compacted by proxy ...]\n"

# Exactly what MiMo Studio's own composer prepends when a file is attached
# (`claw.file_block.prompt` in main.*.chunk.js). Using our own wording made the
# model try to "scrape" the file and fed the moderation prompt heuristics.
SITE_FILE_PROMPT = (
    "The above is a list of files uploaded by the user. "
    "Please download the files before answering the user's question."
)


def attachment_block(media: List[Dict[str, Any]]) -> str:
    """The site's native <mimo-files> wrapper for every uploaded context file."""
    files = [{
        "name": item.get("name") or "context.txt",
        "size": item.get("size", 0),
        "url": item.get("url") or item.get("fileUrl") or "",
        "type": "txt",
    } for item in media]
    prompt = SITE_FILE_PROMPT
    if len(files) > 1:
        prompt += " Read every part completely and in order; do not skip any file."
    payload = {"files": files, "prompt": prompt}
    return "<mimo-files> " + json.dumps(payload, ensure_ascii=False) + " </mimo-files>"


def chunk_name(base: str, index: int, total: int) -> str:
    """`context.txt` for one file, `context-01.txt`, ... for several."""
    if total <= 1:
        return base
    stem, dot, ext = base.rpartition(".")
    if not dot:
        stem, ext = base, "txt"
    return f"{stem}-{index + 1:02d}.{ext}"


def split_chunks(text: str, chunk_size: int, max_files: int) -> List[str]:
    """Split on line boundaries into readable, independently labelled documents."""
    if chunk_size <= 0 or len(text) <= chunk_size:
        return [text]
    parts: List[str] = []
    current: List[str] = []
    length = 0
    for line in text.splitlines(keepends=True):
        # A single very long line (JSON, base64, a long query) must also split.
        while len(line) > chunk_size:
            if current:
                parts.append("".join(current))
                current, length = [], 0
            parts.append(line[:chunk_size])
            line = line[chunk_size:]
        if current and length + len(line) > chunk_size:
            parts.append("".join(current))
            current, length = [], 0
        current.append(line)
        length += len(line)
    if current:
        parts.append("".join(current))
    if len(parts) > max_files:
        # Too many pieces: keep the newest ones and mark what was dropped.
        parts = parts[-max_files:]
        parts[0] = COMPACT_MARKER + parts[0]
    total = len(parts)
    return [
        f"[CONTEXT PART {index + 1}/{total}]\n{part}"
        for index, part in enumerate(parts)
    ]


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

    def as_file(
        self,
        max_chars: int,
        name: str = "",
        chunk_size: int = 0,
        max_files: int = 1,
    ) -> Tuple[List[str], str]:
        """(list of file texts to upload, the message that stays inline).

        The caller adds the site's native ``<mimo-files>`` block once uploads
        return their real URLs/sizes, so no made-up pointer text is sent to MiMo.
        """
        context = self.context
        if len(context) > max_chars:
            keep = max(1000, max_chars - len(COMPACT_MARKER))
            context = COMPACT_MARKER + context[-keep:]
        return split_chunks(context, chunk_size, max_files), self.message

    def as_batches(self, max_files: int, chunk_size: int) -> List["Prompt"]:
        """Split into batches of at most MAX files; only when the limit is exceeded."""
        if not self.context:
            return [self]
        chunks = split_chunks(self.context, chunk_size, max_files * 100)
        if len(chunks) <= max_files:
            return [self]
        batches: List["Prompt"] = []
        for start in range(0, len(chunks), max_files):
            part = chunks[start:start + max_files]
            batches.append(replace(self, context="\n\n".join(part), needs_file=True))
        return batches

    def with_progress(self, index: int, total: int, inline_chars: int) -> "Prompt":
        """Batch i/n: carry the batch text inline *and* as uploaded file(s)."""
        if total <= 1:
            return self
        progress = (
            f"[BATCH {index}/{total}]\n"
            "More batches follow after this one. Reply with MIMO_CONTINUE (notes are allowed). "
            "On the final batch, reply with MIMO_DONE followed by the complete answer."
        )
        message = f"{self.message}\n\n{progress}"
        if self.context:
            message += "\n\n[BATCH CONTEXT]\n" + compact(len(message), self.context, inline_chars)
        return replace(self, message=message)

    def extended(self, extra: str) -> "Prompt":
        """The same prompt with more text appended to the closing instruction."""
        return replace(
            self,
            context=self.context + extra,
            tail=self.tail + extra,
        )
