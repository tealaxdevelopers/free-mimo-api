from mimo_api.stream import DeltaJoiner, ThinkSplitter


def _join(chunks):
    joiner = DeltaJoiner()
    return "".join(joiner.feed(chunk) for chunk in chunks)


def test_plain_deltas_are_unchanged():
    assert _join(["Mer", "haba", ", size"]) == "Merhaba, size"


def test_short_suffix_is_preserved():
    # A one-character delta may be genuine model output; never eat it.
    assert _join(["Merhaba", "a", ", size"]) == "Merhabaa, size"


def test_replay_from_start_is_reduced_to_extension():
    first = 'TOOL_CALL: shell arguments: {"command":"Get-Location;'
    replay = first + ' Get-ChildItem"}'
    assert _join([first, replay]) == replay


def test_tool_prefix_is_not_eaten():
    first = 'TOOL_CALL: shell arguments: {"command":"Get-Location;TOOL'
    replay = first + '_CALL: shell arguments: {"command":"next"}'
    assert _join([first, replay]) == replay


def test_repeated_short_phrase_is_kept():
    assert _join(["I like cats and I like", " cats"]) == "I like cats and I like cats"


def test_full_snapshot_replay_is_dropped():
    snapshot = "Merhaba! Size nasıl yardımcı olabilirim?"
    chunks = [snapshot, "a! Size", " nasıl yardımcı ol", "abilirim", "?"]
    assert _join(chunks) == snapshot


def test_snapshot_with_real_continuation():
    assert _join(["Merhaba! Size nasıl yardımcı olabilirim?", " Bugün ne yapıyoruz?"]) == (
        "Merhaba! Size nasıl yardımcı olabilirim? Bugün ne yapıyoruz?"
    )


def test_think_splitter_survives_split_tags():
    splitter = ThinkSplitter()
    out = []
    for chunk in ["a<thi", "nk>b</thi", "nk>c"]:
        content, reasoning = splitter.feed(chunk)
        out.append((content, reasoning))
    assert out == [("a", ""), ("", "b"), ("c", "")]
    assert splitter.flush() == ("", "")


def test_suffix_lookalike_is_not_trimmed():
    # The chunk starts with "three ", which is also the tail of what was emitted, but it is real text.
    assert _join(["The answer is three four", "three X"]) == "The answer is three fourthree X"


def test_tool_call_marker_after_matching_tail_is_kept():
    first = "Reading now. TOOL_CALL"
    second = 'TOOL_CALL: shell arguments: {"command":"ls"}'
    assert _join([first, second]) == first + second


def test_chunk_found_earlier_in_the_text_is_kept_after_a_finished_replay():
    snapshot = "Hello world, this is a test."
    # the whole text is replayed from the start, then genuinely new text arrives
    chunks = [snapshot, "Hello world, this", " is a test.", " world"]
    assert _join(chunks) == snapshot + " world"


def test_snapshot_replay_that_catches_up_continues_with_new_text():
    snapshot = "Merhaba! Size nasıl yardımcı olabilirim?"
    chunks = [snapshot, "a! Size", " nasıl yardımcı olabilirim? Bugün"]
    assert _join(chunks) == snapshot + " Bugün"


def test_tiny_chunk_is_never_searched_inside_a_snapshot():
    snapshot = "Merhaba! Size nasıl yardımcı olabilirim?"
    assert _join([snapshot, "Si"]) == snapshot + "Si"
