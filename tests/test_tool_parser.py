import json

from tool_service import (
    format_tools_system_prompt,
    parse_all_tool_calls,
    parse_tool_call_from_response,
)

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a file from disk",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "shell",
            "description": "Run a shell command",
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        },
    },
]


def test_fenced_tool_call():
    text = 'Reading now.\n```json\n{"tool_call": {"name": "read_file", "arguments": {"path": "main.py"}}}\n```'
    calls, prose = parse_all_tool_calls(text, TOOLS)
    assert len(calls) == 1
    assert calls[0]["type"] == "function"
    assert calls[0]["function"]["name"] == "read_file"
    assert json.loads(calls[0]["function"]["arguments"])["path"] == "main.py"
    assert prose == "Reading now."


def test_legacy_tool_call():
    text = 'TOOL_CALL: shell\narguments: {"command": "dir"}'
    name, args, prose = parse_tool_call_from_response(text)
    assert name == "shell"
    assert args == {"command": "dir"}
    assert prose == ""


def test_invoke_xml():
    text = '<invoke name="read_file"><parameter name="path">a.txt</parameter></invoke>'
    calls, _ = parse_all_tool_calls(text, TOOLS)
    assert calls[0]["function"]["name"] == "read_file"
    assert json.loads(calls[0]["function"]["arguments"])["path"] == "a.txt"


def test_parallel_calls():
    text = (
        '```json\n{"tool_call": {"name": "read_file", "arguments": {"path": "a"}}}\n```\n'
        '```json\n{"tool_call": {"name": "read_file", "arguments": {"path": "b"}}}\n```'
    )
    calls, _ = parse_all_tool_calls(text, TOOLS)
    assert len(calls) == 2
    assert [json.loads(c["function"]["arguments"])["path"] for c in calls] == ["a", "b"]


def test_invented_name_is_remapped():
    text = '```json\n{"tool_call": {"name": "cat", "arguments": {"file": "x.py"}}}\n```'
    calls, _ = parse_all_tool_calls(text, TOOLS)
    function = calls[0]["function"]
    assert function["name"] == "read_file"
    assert json.loads(function["arguments"]) == {"path": "x.py"}


def test_tools_prompt_contains_schema():
    prompt = format_tools_system_prompt(TOOLS)
    assert "read_file" in prompt
    assert "tool_call" in prompt
    assert "path" in prompt
