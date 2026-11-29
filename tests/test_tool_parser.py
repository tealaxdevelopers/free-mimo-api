import json

from mimo_api.tool_service import (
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


def test_malformed_duplicated_tool_call_recovers_inner_json():
    text = (
        'TOOL_CALL: shell arguments: {"command":"Get-Location;_CALL: shell arguments: '
        '{"command":"Get-Location; Get-ChildItem | Select-Object -First 20 Name",'
        '"workdir":"F:\\TEALAX\\Projelerim\\free-mimo-api"}'
    )
    calls, prose = parse_all_tool_calls(text, TOOLS)
    assert len(calls) == 1
    function = calls[0]["function"]
    assert function["name"] == "shell"
    args = json.loads(function["arguments"])
    assert "Get-ChildItem" in args["command"]
    assert args["workdir"].startswith("F:")



# ---------------------------------------------------------------- recovery false positives
from mimo_api.tool_service import _extract_json_object  # noqa: E402


def _args(call):
    return json.loads(call["function"]["arguments"])


def _names(calls):
    return [call["function"]["name"] for call in calls]


def test_empty_object_is_not_recovered_as_arguments():
    calls, _ = parse_all_tool_calls("TOOL_CALL: shell arguments: oops {} trailing", TOOLS)
    assert calls == []


def test_nested_value_of_a_broken_outer_object_is_not_taken_as_arguments():
    text = 'TOOL_CALL: shell arguments: {"command": "ls", "env": {"A": "1"}'  # outer brace never closed
    calls, _ = parse_all_tool_calls(text, TOOLS)
    assert calls == []


def test_recovery_without_a_tool_table_needs_a_known_tool_name():
    assert parse_all_tool_calls('TOOL_CALL: mystery arguments: junk {"a": 1}')[0] == []
    calls, _ = parse_all_tool_calls('TOOL_CALL: shell arguments: junk {"command": "dir"}')
    assert _names(calls) == ["shell"]
    assert _args(calls[0]) == {"command": "dir"}


def test_second_marker_is_not_swallowed_by_recovery():
    text = (
        'TOOL_CALL: shell arguments: {"command": "ls"\n'
        'TOOL_CALL: read_file arguments: {"path": "a.py"}'
    )
    calls, _ = parse_all_tool_calls(text, TOOLS)
    assert _names(calls) == ["read_file"]
    assert _args(calls[0]) == {"path": "a.py"}


def test_arguments_far_past_the_marker_are_still_recovered():
    broken = 'TOOL_CALL: shell arguments: {"command":"' + "y" * 5000 + ";_CALL: shell arguments: "
    text = broken + '{"command":"Get-ChildItem","workdir":"/tmp"}'
    calls, _ = parse_all_tool_calls(text, TOOLS)
    assert _names(calls) == ["shell"]
    assert _args(calls[0]) == {"command": "Get-ChildItem", "workdir": "/tmp"}


def test_json_and_legacy_calls_in_one_answer_are_both_parsed_in_order():
    text = (
        '```json\n{"tool_call": {"name": "read_file", "arguments": {"path": "a.py"}}}\n```\n'
        'TOOL_CALL: shell arguments: {"command": "dir"}'
    )
    calls, prose = parse_all_tool_calls(text, TOOLS)
    assert _names(calls) == ["read_file", "shell"]
    assert prose == ""


def test_marker_quoted_inside_arguments_is_not_a_second_call():
    quoted = 'echo TOOL_CALL: read_file arguments: {"path": "x"}'
    block = {"tool_call": {"name": "shell", "arguments": {"command": quoted}}}
    text = "```json\n" + json.dumps(block) + "\n```"
    calls, _ = parse_all_tool_calls(text, TOOLS)
    assert _names(calls) == ["shell"]
    assert _args(calls[0])["command"] == quoted


def test_a_legitimate_raw_argument_object_is_kept():
    # content_handler emits {"raw": ...} for non-dict arguments; that is not a parse failure
    name, args, _ = parse_tool_call_from_response("TOOL_CALL: shell arguments: {'raw': 'echo hi'}")
    assert (name, args) == ("shell", {"raw": "echo hi"})


def test_hopeless_text_is_still_rejected():
    assert _extract_json_object("{this is not json}", 0) is None


def test_braces_inside_single_quoted_strings_do_not_cut_the_object():
    text = "TOOL_CALL: shell arguments: {'command': 'echo }{ done'} tail"
    name, args, prose = parse_tool_call_from_response(text)
    assert (name, args) == ("shell", {"command": "echo }{ done"})
    assert prose == "tail"


# ---------------------------------------------------------------- shell fallback quoting
def _shell_only(description):
    return [
        {
            "type": "function",
            "function": {
                "name": "shell",
                "description": description,
                "parameters": {
                    "type": "object",
                    "properties": {"command": {"type": "string"}},
                    "required": ["command"],
                },
            },
        }
    ]


def _fallback_command(tool_name, path, description):
    block = {"tool_call": {"name": tool_name, "arguments": {"path": path}}}
    text = "```json\n" + json.dumps(block) + "\n```"
    calls, _ = parse_all_tool_calls(text, _shell_only(description))
    assert _names(calls) == ["shell"]
    return _args(calls[0])["command"]


def test_posix_fallback_quotes_the_path():
    assert _fallback_command("read_file", "x; rm -rf ~ $(id)", "Run a shell command") == (
        "cat -- 'x; rm -rf ~ $(id)'"
    )
    assert _fallback_command("list_files", "/tmp", "Run a shell command") == "ls -la -- /tmp"


def test_powershell_fallback_uses_a_single_quoted_literal_path():
    assert _fallback_command("read_file", "it's $(calc)", "Run a PowerShell command") == (
        "Get-Content -LiteralPath 'it''s $(calc)'"
    )


def test_cmd_fallback_cannot_break_out_of_the_quotes():
    command = _fallback_command("read_file", 'a" & calc & "b$`', "Runs commands with cmd.exe on Windows")
    assert command == 'type "a & calc & b"'


def test_newlines_cannot_add_a_second_command():
    assert "\n" not in _fallback_command("read_file", "a\nrm -rf /", "Run a shell command")


# ---------------------------------------------------------------- pseudo-XML tool calls
def test_pseudo_xml_tool_call_is_parsed():
    text = (
        r"<tool_call><function=read>"
        r"<parameter=path>E:\TEALAX\Projelerim\modded-opencode</parameter>"
        r"</function></tool_call>"
    )
    calls, prose = parse_all_tool_calls(text, TOOLS)
    assert len(calls) == 1
    function = calls[0]["function"]
    assert function["name"] == "read_file"  # invented name mapped to the real tool
    assert json.loads(function["arguments"])["path"].endswith("modded-opencode")
    assert prose == ""


def test_pseudo_xml_function_tag_without_wrapper():
    calls, _ = parse_all_tool_calls(
        '<function=read_file><parameter=path>a.txt</parameter></function>', TOOLS
    )
    assert len(calls) == 1
    assert json.loads(calls[0]["function"]["arguments"]) == {"path": "a.txt"}


def test_pseudo_xml_valid_attributes_and_json_values():
    text = (
        '<tool_call><function name="shell">'
        '<parameter name="command">dir</parameter>'
        '<parameter name="limit">5</parameter>'
        '</function></tool_call>'
    )
    calls, _ = parse_all_tool_calls(text, TOOLS)
    function = calls[0]["function"]
    assert function["name"] == "shell"
    assert json.loads(function["arguments"]) == {"command": "dir", "limit": 5}


def test_pseudo_xml_parallel_calls_keep_prose_and_order():
    text = (
        "Reading now.\n"
        "<tool_call><function=read_file><parameter=path>a.txt</parameter></function></tool_call>\n"
        "<tool_call><function=bash><parameter=command>dir</parameter></function></tool_call>"
    )
    calls, prose = parse_all_tool_calls(text, TOOLS)
    assert [c["function"]["name"] for c in calls] == ["read_file", "shell"]
    assert [json.loads(c["function"]["arguments"]) for c in calls] == [
        {"path": "a.txt"},
        {"command": "dir"},
    ]
    assert prose == "Reading now."


def test_pseudo_xml_alongside_legacy_call():
    text = (
        'TOOL_CALL: shell arguments: {"command": "dir"}\n'
        "<tool_call><function=read><parameter=path>x.py</parameter></function></tool_call>"
    )
    calls, _ = parse_all_tool_calls(text, TOOLS)
    assert [c["function"]["name"] for c in calls] == ["shell", "read_file"]
