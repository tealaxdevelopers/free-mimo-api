from content_handler import process_messages_for_mimo
from tool_service import format_tools_system_prompt

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a file",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    }
]


def test_system_tools_and_user_are_flattened():
    messages = [
        {"role": "system", "content": "You are a coding agent."},
        {"role": "user", "content": "Read main.py"},
    ]
    query = process_messages_for_mimo(messages, format_tools_system_prompt(TOOLS), TOOLS)
    assert "You are a coding agent." in query
    assert "read_file" in query
    assert "[CONVERSATION]" in query
    assert "Read main.py" in query
    assert "[INSTRUCTION]" in query


def test_tool_result_is_labeled_and_full_turn_kept():
    messages = [
        {"role": "user", "content": "open it"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": '{"path": "main.py"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "print('hi')"},
        {"role": "user", "content": "now explain"},
    ]
    query = process_messages_for_mimo(messages, "", TOOLS)
    assert "TOOL RESULT: read_file (call_1)" in query
    assert "print('hi')" in query
    assert "now explain" in query
    assert "[[tool_call]]" not in query


def test_long_transcript_is_compacted():
    import content_handler
    old = content_handler.CONFIG.max_query_chars
    content_handler.CONFIG.max_query_chars = 2000
    try:
        messages = [{"role": "user", "content": "x" * 5000}, {"role": "user", "content": "final question"}]
        query = process_messages_for_mimo(messages)
        assert "final question" in query
        assert "compacted by proxy" in query
        assert len(query) < 4000
    finally:
        content_handler.CONFIG.max_query_chars = old
