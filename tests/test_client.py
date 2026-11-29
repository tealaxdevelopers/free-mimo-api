"""MiMoClient against a scripted fake upstream (no network, no httpx needed)."""
import asyncio
import hashlib
import json
from urllib.parse import urlparse

import pytest

from mimo_api.config import CONFIG
from mimo_api.errors import MiMoError, looks_too_long
from mimo_api.mimo_client import MiMoClient, build_chat_payload
from mimo_api.prompt import Prompt
from mimo_api.stream import StreamNormalizer

ULTRA = "mimo-v2.6-pro-ultraspeed-studio"
SITE = "/open-apis"
FAST = "/fastchat/open-apis"


@pytest.fixture(autouse=True)
def _upload_context_enabled(monkeypatch):
    """These tests exercise the optional file-upload path explicitly."""
    monkeypatch.setattr(CONFIG, "upload_context", True)


# ---------------------------------------------------------------- fakes
class FakeResponse:
    def __init__(self, status=200, body=None, sse=()):
        self.status_code = status
        self._body = {} if body is None else body
        self._chunks = list(sse)
        self.closed = False

    def json(self):
        return self._body

    async def aread(self):
        return json.dumps(self._body).encode()

    async def aiter_bytes(self):
        for chunk in self._chunks:
            yield chunk

    async def aclose(self):
        self.closed = True


class FakeUpstream:
    """Scripted answers per URL path; every request is recorded as (path, json body)."""

    def __init__(self, routes):
        self.routes = {path: list(replies) for path, replies in routes.items()}
        self.requests = []
        self.urls = []
        self.headers = []

    def handle(self, url, body, headers=None):
        path = urlparse(url).path
        self.requests.append((path, body))
        self.urls.append(url)
        self.headers.append(headers or {})
        replies = self.routes.get(path)
        if not replies:
            raise AssertionError(f"unexpected request to {path}")
        return replies.pop(0) if len(replies) > 1 else replies[0]

    def paths(self):
        return [path for path, _ in self.requests]

    def bodies(self):
        return [body for _, body in self.requests]


class FakeClient:
    """Stands in for httpx.AsyncClient with the few methods MiMoClient uses."""

    def __init__(self, upstream):
        self.upstream = upstream

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def build_request(self, method, url, headers=None, json=None):
        return (url, json)

    async def send(self, request, stream=False):
        url, body = request
        return self.upstream.handle(url, body)

    async def post(self, url, headers=None, json=None):
        return self.upstream.handle(url, json, headers)

    async def put(self, url, content=None, headers=None):
        return self.upstream.handle(url, content, headers)

    async def get(self, url, headers=None):
        return self.upstream.handle(url, None)

    async def aclose(self):
        pass


def make_client(monkeypatch, upstream):
    client = MiMoClient()

    async def no_auth(force=False):
        return {}

    monkeypatch.setattr(client, "check_auth", no_auth)
    monkeypatch.setattr(client, "_client", lambda: FakeClient(upstream))
    return client


def sse(event, **data):
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")


def answer(*texts):
    return FakeResponse(
        sse=[sse("dialogId", content="7")]
        + [sse("message", content=text) for text in texts]
        + [sse("usage", promptTokens=3, completionTokens=2), sse("finish", content="stop")]
    )


def ok():
    return FakeResponse(body={"code": 0})


async def collect(client, query="hi", **kwargs):
    events = []
    async for event in client.stream_chat(query, **kwargs):
        events.append(event)
    await asyncio.gather(*list(client._cleanup_tasks))  # let the scheduled delete run
    return events


def content_of(events):
    return "".join(e["delta"] for e in events if e["type"] == "content")


# ---------------------------------------------------------------- UltraSpeed
def test_ultra_runs_end_to_end_on_the_fastchat_backend(monkeypatch):
    upstream = FakeUpstream(
        {
            FAST + "/chat/conversation/save": [ok()],
            FAST + "/bot/chat": [answer("Merhaba")],
            FAST + "/chat/conversation/delete": [ok()],
        }
    )
    client = make_client(monkeypatch, upstream)
    # web search stays off for UltraSpeed; thinking is now available on every model
    events = asyncio.run(collect(client, model=ULTRA, enable_thinking=True, web_search_status=2))

    assert upstream.paths() == [
        FAST + "/chat/conversation/save",
        FAST + "/bot/chat",
        FAST + "/chat/conversation/delete",
    ]
    save, chat, delete = upstream.bodies()
    cid = save["conversationId"]
    assert save["type"] == "chat"  # the site sends "chat" for UltraSpeed too
    assert save["title"] == "UltraSpeed"
    assert chat["conversationId"] == cid
    assert chat["modelConfig"] == {"enableThinking": True, "webSearchStatus": "disabled", "model": ULTRA}
    assert delete == [cid]
    assert content_of(events) == "Merhaba"


def test_ultra_never_goes_to_the_react_endpoint(monkeypatch):
    monkeypatch.setattr(CONFIG, "react_mode", True)
    upstream = FakeUpstream(
        {
            FAST + "/chat/conversation/save": [ok()],
            FAST + "/bot/chat": [answer("x")],
            FAST + "/chat/conversation/delete": [ok()],
        }
    )
    asyncio.run(collect(make_client(monkeypatch, upstream), model=ULTRA))
    assert not any("react" in path for path in upstream.paths())


# ---------------------------------------------------------------- regular models
def test_regular_model_sends_the_sites_web_search_strings(monkeypatch):
    for requested, expected in ((None, "disabled"), (0, "disabled"), (1, "auto"), (2, "enabled"), ("enabled", "enabled")):
        upstream = FakeUpstream(
            {
                SITE + "/chat/conversation/save": [ok()],
                SITE + "/bot/chat": [answer("hi")],
                SITE + "/chat/conversation/delete": [ok()],
            }
        )
        client = make_client(monkeypatch, upstream)
        asyncio.run(collect(client, model="mimo-v2.6-flash", web_search_status=requested))
        save, chat, _ = upstream.bodies()
        assert save["type"] == "chat" and save["title"] == "API Chat"
        assert chat["modelConfig"]["webSearchStatus"] == expected
        assert chat["modelConfig"]["enableThinking"] is CONFIG.enable_thinking
        assert chat["modelConfig"]["model"] == "mimo-v2.6-flash"


def test_sampling_options_are_clamped_to_the_sites_range():
    payload = build_chat_payload(
        "hi", "cid", "m", thinking=False, web_search="disabled", temperature=1.7, top_p=-1, max_tokens=256
    )
    config = payload["modelConfig"]
    assert (config["temperature"], config["topP"], config["maxTokens"]) == (1.0, 0.0, 256)

    payload = build_chat_payload(
        "hi", "cid", "m", thinking=False, web_search="disabled", temperature="warm", max_tokens=0
    )
    assert set(payload["modelConfig"]) == {"enableThinking", "webSearchStatus", "model"}


# ---------------------------------------------------------------- one conversation per request
def test_react_404_falls_back_to_v2_in_the_same_conversation(monkeypatch):
    monkeypatch.setattr(CONFIG, "react_mode", True)
    upstream = FakeUpstream(
        {
            SITE + "/chat/conversation/save": [ok()],
            SITE + "/react/chat": [FakeResponse(status=404)],
            SITE + "/bot/chat": [answer("ok")],
            SITE + "/chat/conversation/delete": [ok()],
        }
    )
    events = asyncio.run(collect(make_client(monkeypatch, upstream)))

    # one conversation is created, both attempts use it, and it is deleted once, after the retry
    assert upstream.paths() == [
        SITE + "/chat/conversation/save",
        SITE + "/react/chat",
        SITE + "/bot/chat",
        SITE + "/chat/conversation/delete",
    ]
    save, react, bot, delete = upstream.bodies()
    cid = save["conversationId"]
    assert react["conversationId"] == bot["conversationId"] == cid
    assert delete == [cid]
    assert content_of(events) == "ok"


def test_upgrade_marker_retries_on_react_in_the_same_conversation(monkeypatch):
    upgrade = FakeResponse(sse=[sse("error", content="MiMo Studio updated, please refresh your page")])
    upstream = FakeUpstream(
        {
            SITE + "/chat/conversation/save": [ok()],
            SITE + "/bot/chat": [upgrade],
            SITE + "/react/chat": [answer("fresh")],
            SITE + "/chat/conversation/delete": [ok()],
        }
    )
    events = asyncio.run(collect(make_client(monkeypatch, upstream)))

    assert upstream.paths() == [
        SITE + "/chat/conversation/save",
        SITE + "/bot/chat",
        SITE + "/react/chat",
        SITE + "/chat/conversation/delete",
    ]
    save, bot, react, delete = upstream.bodies()
    cid = save["conversationId"]
    assert bot["conversationId"] == react["conversationId"] == delete[0] == cid
    assert bot["msgId"] != react["msgId"]
    assert content_of(events) == "fresh"


def test_refresh_after_partial_output_fails_but_still_cleans_up(monkeypatch):
    partial = FakeResponse(sse=[sse("message", content="Hel"), sse("error", content="MiMo Studio updated")])
    upstream = FakeUpstream(
        {
            SITE + "/chat/conversation/save": [ok()],
            SITE + "/bot/chat": [partial],
            SITE + "/chat/conversation/delete": [ok()],
        }
    )
    client = make_client(monkeypatch, upstream)

    async def run():
        try:
            await collect(client)
        except MiMoError as exc:
            await asyncio.gather(*list(client._cleanup_tasks))
            return exc

    error = asyncio.run(run())
    assert error is not None and error.status_code == 502 and "partial output" in error.message
    assert upstream.paths()[-1] == SITE + "/chat/conversation/delete"
    assert SITE + "/react/chat" not in upstream.paths()


def test_a_caller_owned_conversation_is_neither_created_nor_deleted(monkeypatch):
    upstream = FakeUpstream({SITE + "/bot/chat": [answer("x")]})
    asyncio.run(collect(make_client(monkeypatch, upstream), conversation_id="mine"))
    assert upstream.paths() == [SITE + "/bot/chat"]
    assert upstream.bodies()[0]["conversationId"] == "mine"


def test_cleanup_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(CONFIG, "cleanup_conversations", False)
    upstream = FakeUpstream({SITE + "/chat/conversation/save": [ok()], SITE + "/bot/chat": [answer("x")]})
    asyncio.run(collect(make_client(monkeypatch, upstream)))
    assert upstream.paths() == [SITE + "/chat/conversation/save", SITE + "/bot/chat"]


# ---------------------------------------------------------------- cleanup bookkeeping
def test_failed_cleanup_is_logged_not_silent(monkeypatch, caplog):
    client = make_client(monkeypatch, FakeUpstream({SITE + "/chat/conversation/delete": [FakeResponse(status=500)]}))
    assert asyncio.run(client._delete_conversation("abc123")) is False
    assert "abc123" in caplog.text

    rejected = FakeResponse(body={"code": 4001, "msg": "nope"})
    client = make_client(monkeypatch, FakeUpstream({FAST + "/chat/conversation/delete": [rejected]}))
    assert asyncio.run(client._delete_conversation("def456", fastchat=True)) is False
    assert "def456" in caplog.text

    client = make_client(monkeypatch, FakeUpstream({SITE + "/chat/conversation/delete": [ok()]}))
    assert asyncio.run(client._delete_conversation("ghi789")) is True


def test_cleanup_task_is_referenced_until_it_is_done(monkeypatch):
    client = make_client(monkeypatch, FakeUpstream({SITE + "/chat/conversation/delete": [ok()]}))

    async def run():
        client._schedule_cleanup("abc", fastchat=False)
        assert len(client._cleanup_tasks) == 1
        await asyncio.gather(*list(client._cleanup_tasks))
        await asyncio.sleep(0)  # let the done-callback run
        return len(client._cleanup_tasks)

    assert asyncio.run(run()) == 0


# ---------------------------------------------------------------- stream normalizing
def event(name, **data):
    return {"event": name, "data": json.dumps(data, ensure_ascii=False)}


def run_events(*events):
    state = StreamNormalizer()
    out = []
    for item in events:
        out += state.handle(item)
    return out + state.flush()


def test_nul_framed_think_tags_do_not_leak():
    out = run_events(
        event("message", content="<think>\u0000plan"),
        event("message", content=" more</think>\u0000Answer"),
    )
    assert "".join(e["delta"] for e in out if e["type"] == "reasoning") == "plan more"
    assert content_of(out) == "Answer"
    assert not any("\u0000" in e["delta"] for e in out)


def test_message_type_is_classified_like_the_web_client():
    with pytest.raises(MiMoError) as blocked:
        run_events(event("message", messageType="sensitive_query", content="blocked"))
    assert blocked.value.status_code == 400

    state = StreamNormalizer()
    assert state.handle(event("message", messageType="tip_truncate", content="")) == []
    assert state.finish_reason == "length"

    # a moderation hit on the title alone is not fatal
    assert run_events(event("message", messageType="sensitive_title", content="x")) == []


def test_reasoning_typed_and_native_reasoning_messages():
    assert run_events(event("message", messageType="thinking", content="hmm")) == [
        {"type": "reasoning", "delta": "hmm"}
    ]
    assert run_events(event("message", reasoningContent="a", content="b")) == [
        {"type": "reasoning", "delta": "a"},
        {"type": "content", "delta": "b"},
    ]


def test_replayed_chunks_are_collapsed_in_a_real_stream():
    first = 'TOOL_CALL: shell arguments: {"command":"Get-Location;'
    out = run_events(event("message", content=first), event("message", content=first + ' ls"}'))
    assert content_of(out) == first + ' ls"}'


# ---------------------------------------------------------------- long prompts: context file
STORE = "https://storage.example/bucket/context.txt?sig=abc"
TOO_LONG = (
    "Sorry, the text you sent is too long! I suggest you simplify the content appropriately "
    "or send it in parts. Thank you for your understanding."
)
CONVERSATION = {
    "save": SITE + "/chat/conversation/save",
    "chat": SITE + "/bot/chat",
    "delete": SITE + "/chat/conversation/delete",
}


def big_prompt(chars):
    """System + user in the message; the long history/tools in the file context."""
    return Prompt(
        message="[SYSTEM INSTRUCTIONS]\nBe brief.\n\n[USER]\nWhat is it?",
        context="[CONVERSATION]\n" + "x" * chars
        + "\n\n[INSTRUCTION]\nAnswer the user's message sent with this request.",
        tail="[INSTRUCTION]\nAnswer the user's message sent with this request.",
        needs_file=True,
    )


def small_prompt():
    """A plain chat: nothing but the message, so no file is uploaded."""
    return Prompt(
        message="[SYSTEM INSTRUCTIONS]\nBe brief.\n\n[USER]\n" + "x" * 100,
        context="",
        tail="[INSTRUCTION]\nAnswer the user's message sent with this request.",
        needs_file=False,
    )


def upload_routes():
    info = {"uploadUrl": STORE, "resourceUrl": "https://cdn.example/context.txt", "objectName": "obj/context.txt"}
    return {
        SITE + "/resource/genUploadInfo": [FakeResponse(body={"code": 0, "data": info})],
        "/bucket/context.txt": [FakeResponse(status=200)],
        SITE + "/resource/parse": [FakeResponse(body={"code": 0, "data": {"id": "doc-1", "tokenUsage": 321}})],
    }


def chat_routes(*chat_replies):
    return {
        CONVERSATION["save"]: [ok()],
        CONVERSATION["chat"]: list(chat_replies),
        CONVERSATION["delete"]: [ok()],
    }


def chat_bodies(upstream):
    return [body for path, body in upstream.requests if path == CONVERSATION["chat"]]


def test_fastchat_uses_its_smaller_inline_budget(monkeypatch):
    monkeypatch.setattr(CONFIG, "upload_context", False)
    prompt = Prompt(message="hi", context="x" * 200000, needs_file=True)
    client = MiMoClient()
    plan = client._plan(prompt, CONFIG.fastchat_max_query_chars)
    budgets = [attempt.max_chars for attempt in plan]
    assert budgets[0] == CONFIG.fastchat_max_query_chars
    assert all(budget <= CONFIG.fastchat_max_query_chars for budget in budgets)
    assert max(len(attempt.inline_text()) for attempt in plan) <= CONFIG.fastchat_max_query_chars + 100


def test_long_prompt_is_attached_as_a_context_file(monkeypatch):
    monkeypatch.setattr(CONFIG, "inline_query_chars", 5000)
    upstream = FakeUpstream({**upload_routes(), **chat_routes(answer("done"))})
    client = make_client(monkeypatch, upstream)
    events = asyncio.run(collect(client, big_prompt(20000), web_search_status=2))

    assert upstream.paths() == [
        SITE + "/resource/genUploadInfo",
        "/bucket/context.txt",
        SITE + "/resource/parse",
        CONVERSATION["save"],
        CONVERSATION["chat"],
        CONVERSATION["delete"],
    ]
    info, stored, _, _, chat, _ = upstream.bodies()
    assert info == {"fileName": "context.txt", "fileContentMd5": hashlib.md5(stored).hexdigest()}
    assert stored.startswith(b"[CONVERSATION]") and b"x" * 1000 in stored
    put_headers = upstream.headers[1]  # straight to object storage: nothing from the site session
    assert "Cookie" not in put_headers and "Origin" not in put_headers
    assert put_headers["content-md5"] == info["fileContentMd5"]
    parse_url = upstream.urls[2]
    assert "fileUrl=https%3A%2F%2Fcdn.example%2Fcontext.txt" in parse_url
    assert "objectName=obj%2Fcontext.txt" in parse_url and "model=mimo-v2.6-flash" in parse_url

    media = chat["multiMedias"][0]
    assert (media["mediaType"], media["status"], media["name"]) == ("file", "completed", "context.txt")
    assert (media["url"], media["objectName"], media["tokenUsage"]) == ("doc-1", "obj/context.txt", 321)
    assert media["fileUrl"] == "https://cdn.example/context.txt" and media["size"] == len(stored)
    assert chat["modelConfig"]["webSearchStatus"] == "disabled"  # the site does the same with attachments
    assert "context.txt" in chat["query"] and "What is it?" in chat["query"]
    assert "Be brief." in chat["query"] and "x" * 100 not in chat["query"]
    assert "<mimo-files>" in chat["query"]
    assert "Please download the files before answering" in chat["query"]
    assert '"name": "context.txt"' in chat["query"]
    assert content_of(events) == "done"


def test_prompt_below_the_limit_is_sent_inline(monkeypatch):
    monkeypatch.setattr(CONFIG, "inline_query_chars", 5000)
    upstream = FakeUpstream(chat_routes(answer("ok")))
    asyncio.run(collect(make_client(monkeypatch, upstream), small_prompt()))
    assert not any("resource" in path for path in upstream.paths())
    chat = chat_bodies(upstream)[0]
    assert chat["multiMedias"] == [] and "x" * 100 in chat["query"]


def test_plain_text_queries_are_never_uploaded(monkeypatch):
    upstream = FakeUpstream(chat_routes(answer("ok")))
    asyncio.run(collect(make_client(monkeypatch, upstream), "x" * 50000))
    assert not any("resource" in path for path in upstream.paths())


def test_too_long_context_file_retries_inline_in_a_fresh_conversation(monkeypatch):
    monkeypatch.setattr(CONFIG, "inline_query_chars", 5000)
    too_long = FakeResponse(sse=[sse("error", content=TOO_LONG)])
    upstream = FakeUpstream({**upload_routes(), **chat_routes(too_long, too_long, answer("ok"))})
    client = make_client(monkeypatch, upstream)
    events = asyncio.run(collect(client, big_prompt(3000)))

    assert content_of(events) == "ok"
    paths = upstream.paths()
    assert [paths.count(CONVERSATION[k]) for k in ("save", "chat", "delete")] == [3, 3, 3]
    first, second, third = chat_bodies(upstream)
    assert first["multiMedias"][0]["url"] == "doc-1"  # file is tried first
    assert second["multiMedias"] == [] and third["multiMedias"] == []
    assert len(first["conversationId"]) == len(third["conversationId"])
    assert first["conversationId"] != third["conversationId"]  # refused conversations are not reused
    assert client._inline_limit() < 5000  # remembered for the next request


def test_failed_upload_falls_back_to_a_compacted_inline_prompt(monkeypatch):
    monkeypatch.setattr(CONFIG, "inline_query_chars", 5000)
    too_long = FakeResponse(sse=[sse("error", content=TOO_LONG)])
    routes = {
        SITE + "/resource/genUploadInfo": [FakeResponse(status=500)],
        **chat_routes(too_long, answer("ok")),
    }
    upstream = FakeUpstream(routes)
    events = asyncio.run(collect(make_client(monkeypatch, upstream), big_prompt(20000)))

    assert content_of(events) == "ok"
    # The failed upload never created a conversation; the two inline attempts did.
    assert upstream.paths().count(CONVERSATION["save"]) == 2
    query = chat_bodies(upstream)[1]["query"]
    assert "compacted by proxy" in query and len(query) < 5000
    assert "What is it?" in query  # the user prompt is never compacted away


def test_without_upload_a_too_long_error_retries_with_a_shorter_prompt(monkeypatch):
    monkeypatch.setattr(CONFIG, "upload_context", False)
    monkeypatch.setattr(CONFIG, "inline_query_chars", 5000)
    too_long = FakeResponse(sse=[sse("error", content=TOO_LONG)])
    upstream = FakeUpstream(chat_routes(too_long, answer("ok")))
    asyncio.run(collect(make_client(monkeypatch, upstream), big_prompt(3000)))
    first, second = (body["query"] for body in chat_bodies(upstream))
    assert len(second) < len(first) and "compacted by proxy" in second


def test_too_long_after_output_is_not_retried(monkeypatch):
    broken = FakeResponse(sse=[sse("message", content="Hel"), sse("error", content=TOO_LONG)])
    upstream = FakeUpstream({**upload_routes(), **chat_routes(broken)})
    client = make_client(monkeypatch, upstream)

    async def run():
        try:
            await collect(client, big_prompt(100))
        except MiMoError as exc:
            await asyncio.gather(*list(client._cleanup_tasks))
            return exc

    error = asyncio.run(run())
    assert error is not None and error.code == "too_long"
    assert len(chat_bodies(upstream)) == 1


def test_too_long_messages_are_recognised():
    assert looks_too_long(TOO_LONG)
    assert looks_too_long("输入内容过长")
    assert not looks_too_long("MiMo rate limit / quota reached.")
