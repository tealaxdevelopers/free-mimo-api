from mimo_api.content_handler import build_prompt, process_messages_for_mimo
from mimo_api.tool_service import format_tools_system_prompt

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
    assert "[CONTEXT]" in query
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
    from mimo_api import content_handler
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


def test_prompt_splits_message_and_context_file():
    messages = [
        {"role": "system", "content": "You are a coding agent."},
        {"role": "user", "content": "Read main.py"},
    ]
    prompt = build_prompt(messages, format_tools_system_prompt(TOOLS), TOOLS)

    inline = prompt.inline(96000)
    assert inline == process_messages_for_mimo(messages, format_tools_system_prompt(TOOLS), TOOLS)
    assert "Answer the user's message sent with this request." in inline

    # system + user go in the message; tools + history + instruction go in the file
    assert "You are a coding agent." in prompt.message
    assert "Read main.py" in prompt.message
    assert "read_file" in prompt.context and "[INSTRUCTION]" in prompt.context
    assert "You are a coding agent." not in prompt.context

    chunks, query = prompt.as_file(300000, "context.txt")
    assert chunks == [prompt.context]
    # The query is only the system + user message; the client adds the native
    # <mimo-files> block once the upload returns a real URL and size.
    assert query == prompt.message
    assert "You are a coding agent." in query and "Read main.py" in query
    assert "read_file" not in query and "[INSTRUCTION]" not in query

    from mimo_api.prompt import attachment_block

    block = attachment_block([{"name": "context.txt", "size": 123, "url": "doc-1"}])
    assert block.startswith("<mimo-files> ") and block.endswith(" </mimo-files>")
    assert "Please download the files before answering" in block
    assert '"url": "doc-1"' in block


def test_context_is_split_into_readable_labelled_chunks():
    from mimo_api.prompt import Prompt, attachment_block, chunk_name

    prompt = Prompt(message="go", context="".join(f"line-{i}\n" for i in range(500)))
    chunks, query = prompt.as_file(1000000, "context.txt", chunk_size=1000, max_files=20)
    assert len(chunks) > 1
    assert all(part.startswith("[CONTEXT PART ") for part in chunks)
    assert chunks[0].startswith("[CONTEXT PART 1/")
    assert "line-0" in chunks[0] and "line-499" in chunks[-1]
    assert query == "go"

    names = [chunk_name("context.txt", i, len(chunks)) for i in range(len(chunks))]
    assert names[0] == "context-01.txt"
    media = [{"name": name, "size": len(part), "url": f"doc-{i}"} for i, (name, part) in enumerate(zip(names, chunks))]
    block = attachment_block(media)
    assert block.count('"name":') == len(chunks)
    assert "Read every part completely" in block


def test_only_newest_user_turn_is_the_message_older_turns_go_to_file():
    messages = [
        {"role": "user", "content": "first question"},
        {"role": "assistant", "content": "first answer"},
        {"role": "user", "content": "second question"},
    ]
    prompt = build_prompt(messages)
    assert prompt.message == "second question"
    assert "first question" in prompt.context
    assert "first answer" in prompt.context
    assert prompt.needs_file is True


def test_plain_chat_has_no_context_file():
    prompt = build_prompt([{"role": "user", "content": "hi"}])
    assert prompt.message == "hi"
    assert prompt.needs_file is False
    assert prompt.context == prompt.tail  # only the closing instruction, no material to upload


def test_extended_prompt_adds_to_both_shapes():
    prompt = build_prompt([{"role": "user", "content": "hi"}]).extended("\n\nMORE")
    assert prompt.inline(96000).endswith("MORE")
    assert prompt.context.endswith("MORE")


def test_empty_conversation_is_a_plain_hello():
    assert build_prompt([]).inline(1000) == "Hello"
    assert process_messages_for_mimo([]) == "Hello"
