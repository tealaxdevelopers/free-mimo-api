"""End-to-end check through the local OpenAI facade.

    python scripts/live_server_check.py [base_url]
"""
from __future__ import annotations

import json
import sys

import httpx

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8787").rstrip("/")
HEADERS = {"Content-Type": "application/json"}


def check_nonstream() -> None:
    body = {
        "model": "mimo-v2.6-flash",
        "messages": [{"role": "user", "content": "2+2 kac eder? Sadece sayiyi yaz."}],
    }
    resp = httpx.post(f"{BASE}/v1/chat/completions", headers=HEADERS, json=body, timeout=180)
    resp.raise_for_status()
    data = resp.json()
    message = data["choices"][0]["message"]
    print("[nonstream] content:", (message.get("content") or "").strip()[:200])
    print("[nonstream] finish :", data["choices"][0]["finish_reason"])
    print("[nonstream] usage  :", data["usage"])


def check_stream_tools() -> None:
    tool = {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a file from the user's project",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "File path"}},
                "required": ["path"],
            },
        },
    }
    body = {
        "model": "mimo-v2.6-flash",
        "stream": True,
        "stream_options": {"include_usage": True},
        "messages": [
            {"role": "user", "content": "main.py dosyasini okumak icin read_file aracini cagir. Sadece tool_call JSON'u dondur."}
        ],
        "tools": [tool],
    }
    tool_deltas = []
    content = []
    finish = None
    usage = None
    with httpx.stream("POST", f"{BASE}/v1/chat/completions", headers=HEADERS, json=body, timeout=180) as resp:
        resp.raise_for_status()
        for line in resp.iter_lines():
            if not line.startswith("data: "):
                continue
            payload = line[6:]
            if payload == "[DONE]":
                break
            data = json.loads(payload)
            choice = (data.get("choices") or [{}])[0]
            delta = choice.get("delta") or {}
            if delta.get("content"):
                content.append(delta["content"])
            if delta.get("tool_calls"):
                tool_deltas.extend(delta["tool_calls"])
            if choice.get("finish_reason"):
                finish = choice["finish_reason"]
            if data.get("usage"):
                usage = data["usage"]

    print("[stream] prose  :", "".join(content)[:200])
    print("[stream] finish :", finish)
    print("[stream] usage  :", usage)
    for call in tool_deltas:
        fn = call.get("function", {})
        print("[stream] tool   :", call.get("index"), fn.get("name"), fn.get("arguments"))


def check_stream_text() -> None:
    body = {
        "model": "mimo-v2.6-flash",
        "stream": True,
        "stream_options": {"include_usage": True},
        "messages": [{"role": "user", "content": "1'den 3'e kadar say. Sadece sayilari yaz."}],
    }
    content = []
    finish = None
    usage = None
    with httpx.stream("POST", f"{BASE}/v1/chat/completions", headers=HEADERS, json=body, timeout=180) as resp:
        resp.raise_for_status()
        for line in resp.iter_lines():
            if not line.startswith("data: "):
                continue
            payload = line[6:]
            if payload == "[DONE]":
                break
            data = json.loads(payload)
            choice = (data.get("choices") or [{}])[0]
            content.append((choice.get("delta") or {}).get("content") or "")
            if choice.get("finish_reason"):
                finish = choice["finish_reason"]
            if data.get("usage"):
                usage = data["usage"]
    print("[stream-text] content:", "".join(content).replace("\n", " ")[:200])
    print("[stream-text] finish :", finish)
    print("[stream-text] usage  :", usage)


if __name__ == "__main__":
    check_nonstream()
    check_stream_text()
    check_stream_tools()
