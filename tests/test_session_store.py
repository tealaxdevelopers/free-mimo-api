import asyncio

from mimo_api.session_store import (
    SessionStore,
    assistant_fingerprints,
    prefix_signature,
)


def _turns():
    system = {"role": "system", "content": "You are an agent"}
    first = {"role": "user", "content": "merhaba"}
    return system, first


def test_fingerprint_and_prefix_are_stable_across_turns():
    system, first = _turns()
    before = [system, first]
    after = [system, first, {"role": "assistant", "content": "Merhaba!"}, {"role": "user", "content": "devam"}]
    assert prefix_signature(before) == prefix_signature(after)
    assert len(assistant_fingerprints(after)) == 1
    assert assistant_fingerprints(before) == set()


def test_resolve_reuses_the_conversation_after_the_client_echoes_a_reply():
    async def run():
        store = SessionStore(ttl_seconds=3600)
        system, first = _turns()
        start = [system, first]
        session = await store.register("chat-a", "cid-a", start)
        reply = [{"role": "assistant", "content": "reply A"}]
        await store.touch(session, start, reply, dialogue_id=7)

        next_turn = start + reply + [{"role": "user", "content": "devam"}]
        found = await store.resolve(next_turn)
        assert found is session
        assert found.processed_count == len(start)
        assert found.dialogue_id == 7

        # A different chat with the same first message but a different reply stays separate.
        other = start + [{"role": "assistant", "content": "reply B"}, {"role": "user", "content": "devam"}]
        assert await store.resolve(other) is None

    asyncio.run(run())


def test_explicit_key_is_trusted_even_when_the_system_prompt_changes():
    async def run():
        store = SessionStore(ttl_seconds=3600)
        system, first = _turns()
        session = await store.register("id:opencode-1", "cid-1", [system, first])
        assert await store.resolve([system, first], "id:opencode-1") is session
        # OpenCode changes its system prompt between turns (clock, tools, cwd).
        # A real client session id must keep mapping to the same MiMo chat.
        changed = [{"role": "system", "content": "different system prompt"}, {"role": "user", "content": "devam"}]
        assert await store.resolve(changed, "id:opencode-1") is session
        await store.forget(session)
        assert await store.resolve([system, first], "id:opencode-1") is None

    asyncio.run(run())


def test_expire_old_removes_stale_sessions():
    async def run():
        store = SessionStore(ttl_seconds=-1)
        system, first = _turns()
        session = await store.register("chat-a", "cid-a", [system, first])
        expired = await store.expire_old()
        assert expired == [session]
        assert await store.resolve([system, first], "chat-a") is None

    asyncio.run(run())
