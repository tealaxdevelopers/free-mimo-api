from mimo_api.sse import SSEParser


def test_event_split_across_chunks():
    parser = SSEParser()
    out = parser.feed(b"event: message\nda") + parser.feed(b'ta: {"a": 1}\n\nevent: finish\ndata: {}\n\n')
    assert out == [{"event": "message", "data": '{"a": 1}'}, {"event": "finish", "data": "{}"}]


def test_multibyte_character_split_between_chunks():
    raw = 'data: İş\n\n'.encode("utf-8")
    cut = raw.index("İ".encode("utf-8")) + 1  # inside the two-byte character
    parser = SSEParser()
    assert parser.feed(raw[:cut]) + parser.feed(raw[cut:]) == [{"event": "message", "data": "İş"}]


def test_crlf_split_between_chunks():
    parser = SSEParser()
    assert parser.feed(b"data: x\r") == []
    assert parser.feed(b"\n\r\n") == [{"event": "message", "data": "x"}]


def test_unterminated_last_event_is_flushed():
    parser = SSEParser()
    assert parser.feed(b"event: finish\ndata: done") == []
    assert parser.finish() == [{"event": "finish", "data": "done"}]


def test_finish_keeps_events_in_the_last_buffer_separate():
    # A blank line inside the buffer that finish() drains must still end the event.
    parser = SSEParser()
    parser._buf = "data: one\n\ndata: two"
    assert parser.finish() == [{"event": "message", "data": "one"}, {"event": "message", "data": "two"}]
