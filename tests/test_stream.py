from mimo_client import DeltaJoiner, ThinkSplitter


def _join(chunks):
    joiner = DeltaJoiner()
    return "".join(joiner.feed(chunk) for chunk in chunks)


def test_plain_deltas_are_unchanged():
    assert _join(["Mer", "haba", ", size"]) == "Merhaba, size"


def test_single_char_overlap_is_dropped():
    assert _join(["Merhaba", "a", ", size"]) == "Merhaba, size"


def test_word_overlap_is_dropped():
    assert _join(["Merhaba, nas", "nasılsınız?"]) == "Merhaba, nasılsınız?"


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
