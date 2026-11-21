import json

from fastapi.testclient import TestClient

import server
from mimo_client import MiMoError


def _fake_stream(text: str):
    async def generator(query, **kwargs):
        yield {"type": "reasoning", "delta": "thinking"}
        yield {"type": "content", "delta": text}
        yield {"type": "usage", "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}
        yield {
            "type": "finish",
            "finish_reason": "stop",
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }

    return generator


def _client(monkeypatch, text: str):
    async def fake_check_auth(force: bool = False):
        return {"userName": "test"}

    monkeypatch.setattr(server.mimo_client, "check_auth", fake_check_auth)
    monkeypatch.setattr(server.mimo_client, "stream_chat", _fake_stream(text))
    return TestClient(server.app)


def test_health_and_models():
    client = TestClient(server.app)
    assert client.get("/health").json()["status"] == "healthy"
    models = client.get("/v1/models").json()
    assert models["object"] == "list"
    assert any(m["id"] == "mimo-v2.6-flash" for m in models["data"])


def test_nonstream_chat(monkeypatch):
    client = _client(monkeypatch, "hello world")
    response = client.post(
        "/v1/chat/completions",
        json={"model": "mimo-v2.6-flash", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 200
    body = response.json()
    choice = body["choices"][0]
    assert choice["message"]["content"] == "hello world"
    assert choice["message"]["reasoning_content"] == "thinking"
    assert body["usage"]["total_tokens"] == 15


def test_stream_chat(monkeypatch):
    client = _client(monkeypatch, "streamed")
    with client.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "mimo-v2.6-flash",
            "stream": True,
            "stream_options": {"include_usage": True},
            "messages": [{"role": "user", "content": "hi"}],
        },
    ) as response:
        assert response.status_code == 200
        lines = [line for line in response.iter_lines() if line]

    payloads = [json.loads(line[6:]) for line in lines if line.startswith("data: {")]
    assert payloads[0]["choices"][0]["delta"]["role"] == "assistant"
    content = "".join(
        p["choices"][0]["delta"].get("content", "") for p in payloads if p.get("choices")
    )
    assert content == "streamed"
    assert payloads[-1]["choices"][0]["finish_reason"] == "stop"
    assert any(p.get("usage", {}).get("total_tokens") == 15 for p in payloads)
    assert lines[-1] == "data: [DONE]"


def test_stream_tool_calls(monkeypatch):
    tool_text = (
        '```json\n{"tool_call": {"name": "read_file", "arguments": {"path": "main.py"}}}\n```'
    )
    client = _client(monkeypatch, tool_text)
    body = {
        "model": "mimo-v2.6-flash",
        "messages": [{"role": "user", "content": "read main.py"}],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "read",
                    "parameters": {
                        "type": "object",
                        "properties": {"path": {"type": "string"}},
                        "required": ["path"],
                    },
                },
            }
        ],
        "stream": True,
    }
    with client.stream("POST", "/v1/chat/completions", json=body) as response:
        lines = [line for line in response.iter_lines() if line.startswith("data: {")]

    payloads = [json.loads(line[6:]) for line in lines]
    tool_chunk = next(p for p in payloads if p["choices"][0]["delta"].get("tool_calls"))
    call = tool_chunk["choices"][0]["delta"]["tool_calls"][0]
    assert call["index"] == 0
    assert call["function"]["name"] == "read_file"
    assert json.loads(call["function"]["arguments"])["path"] == "main.py"
    assert payloads[-1]["choices"][0]["finish_reason"] == "tool_calls"


def test_auth_error_is_http(monkeypatch):
    async def fail(force: bool = False):
        raise MiMoError("session expired", 401, login_url="https://account.xiaomi.com")

    monkeypatch.setattr(server.mimo_client, "check_auth", fail)
    client = TestClient(server.app)
    response = client.post(
        "/v1/chat/completions",
        json={"model": "mimo-v2.6-flash", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 401
    assert response.json()["error"]["type"] == "authentication_error"


def test_tool_choice_filters_tools():
    tools = [
        {"type": "function", "function": {"name": "read_file", "parameters": {"type": "object"}}},
        {"type": "function", "function": {"name": "shell", "parameters": {"type": "object"}}},
    ]
    prepared = server._prepare(
        {
            "model": "mimo-v2.6-flash",
            "messages": [{"role": "user", "content": "hi"}],
            "tools": tools,
            "tool_choice": {"type": "function", "function": {"name": "shell"}},
        }
    )
    assert [t["function"]["name"] for t in prepared["tools"]] == ["shell"]

    prepared_none = server._prepare(
        {
            "model": "mimo-v2.6-flash",
            "messages": [{"role": "user", "content": "hi"}],
            "tools": tools,
            "tool_choice": "none",
        }
    )
    assert prepared_none["tools"] == []


def test_thinking_only_answer_becomes_content(monkeypatch):
    async def generator(query, **kwargs):
        yield {"type": "reasoning", "delta": "4"}
        yield {"type": "usage", "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6}}
        yield {"type": "finish", "finish_reason": "stop"}

    async def fake_check_auth(force: bool = False):
        return {}

    monkeypatch.setattr(server.mimo_client, "check_auth", fake_check_auth)
    monkeypatch.setattr(server.mimo_client, "stream_chat", generator)
    client = TestClient(server.app)
    response = client.post(
        "/v1/chat/completions",
        json={"model": "mimo-v2.6-flash", "messages": [{"role": "user", "content": "2+2?"}]},
    )
    message = response.json()["choices"][0]["message"]
    assert message["content"] == "4"
    assert "reasoning_content" not in message


def test_tool_call_inside_thinking_is_caught(monkeypatch):
    tool_text = '```json\n{"tool_call": {"name": "read_file", "arguments": {"path": "a.py"}}}\n```'

    async def generator(query, **kwargs):
        yield {"type": "reasoning", "delta": tool_text}
        yield {"type": "finish", "finish_reason": "stop"}

    async def fake_check_auth(force: bool = False):
        return {}

    monkeypatch.setattr(server.mimo_client, "check_auth", fake_check_auth)
    monkeypatch.setattr(server.mimo_client, "stream_chat", generator)
    client = TestClient(server.app)
    response = client.post(
        "/v1/chat/completions",
        json={
            "model": "mimo-v2.6-flash",
            "messages": [{"role": "user", "content": "read a.py"}],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "description": "read",
                        "parameters": {
                            "type": "object",
                            "properties": {"path": {"type": "string"}},
                            "required": ["path"],
                        },
                    },
                }
            ],
        },
    )
    choice = response.json()["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["tool_calls"][0]["function"]["name"] == "read_file"
    assert choice["message"]["content"] is None
