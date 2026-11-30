"""A wake turn runs on the chat's saved, confirmed model lock, not the global default (INFRA-1974).

The wake self-post (``gateway.wake._self_post_chat_completion``) is driven for real against the adapter's real
``/v1/chat/completions`` handler on a loopback server; only ``_run_agent`` is replaced, so the tests read what the
turn would have been built with. The in-process route for served secondary profiles gets the same checks.
"""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from gateway import wake
from persistence.conversation.sessions import RuntimeLock
from tests.fixtures.storage_seed import seed_messages, seed_session
from tests.gateway.test_delegation_completion_wake import _deliver, _rows, env, home, wake_on  # noqa: F401
from tests.gateway.test_session_api import adapter, auth_adapter, session_db  # noqa: F401  (fixtures)

SESSION = "vw-wakelock"
OPTIONS = {"reasoning": {"enabled": True, "effort": "high"}}
_REPLY = ({"final_response": "ok", "completed": True}, {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0})


def _lock(session_db, session_id=SESSION, *, model="claude-fable-5-2", provider="anthropic",
          route_source="raw_request", confirmed=True):
    seed_session(session_db, session_id, "api_server")
    seed_messages(session_db, session_id, {"role": "user", "content": "hello"})
    session_db.sessions.set_runtime_lock(session_id, RuntimeLock(
        model=model, provider=provider, model_options=OPTIONS, route_source=route_source, confirmed=confirmed))


def _lock_row(session_db, session_id=SESSION):
    row = session_db.sessions.get(session_id)
    return json.dumps(row.model_config, sort_keys=True, default=str), row.model


async def _wake(adapter, session_id=SESSION, **kwargs):
    """Run the real wake self-post against the real handler; return what ``_run_agent`` was called with."""
    app = web.Application()
    app.router.add_post("/v1/chat/completions", adapter._handle_chat_completions)
    run = AsyncMock(return_value=_REPLY)
    adapter._run_agent = run
    async with TestServer(app) as server:
        adapter._host, adapter._port, adapter._api_key = "127.0.0.1", server.port, "sk-test"
        await wake._self_post_chat_completion(adapter, text="a sub-agent finished", session_id=session_id, **kwargs)
    return run


@pytest.mark.asyncio
async def test_wake_runs_on_the_saved_confirmed_lock(auth_adapter, session_db):
    _lock(session_db)
    run = await _wake(auth_adapter)
    run.assert_awaited_once()
    seen = run.await_args.kwargs
    assert seen["requested_model"] == "claude-fable-5-2"
    assert seen["requested_provider"] == "anthropic"
    assert seen["model_options"] == OPTIONS
    assert seen["route"] == {"model": "claude-fable-5-2", "provider": "anthropic"}
    assert seen["confirmed_runtime_lock"] is True
    assert seen["route_source"] == "session_model_lock"
    assert seen["session_history_delivery"] == "1"
    assert seen["user_message"] == "a sub-agent finished"


@pytest.mark.asyncio
async def test_wake_without_a_lock_keeps_the_global_default(auth_adapter, session_db):
    seed_session(session_db, SESSION, "api_server")
    run = await _wake(auth_adapter)
    seen = run.await_args.kwargs
    assert not seen.get("requested_model") and not seen.get("requested_provider")
    assert not seen.get("model_options") and not seen.get("confirmed_runtime_lock")
    assert seen.get("route") is None


@pytest.mark.asyncio
async def test_unconfirmed_lock_is_not_used_by_a_wake(auth_adapter, session_db):
    _lock(session_db, confirmed=False)
    seen = (await _wake(auth_adapter)).await_args.kwargs
    assert not seen.get("requested_model") and not seen.get("confirmed_runtime_lock")


@pytest.mark.asyncio
async def test_the_saved_lock_is_unchanged_after_a_wake(auth_adapter, session_db):
    _lock(session_db)
    before = _lock_row(session_db)
    await _wake(auth_adapter)
    assert _lock_row(session_db) == before


@pytest.mark.asyncio
async def test_a_plain_client_with_the_same_session_header_is_not_a_wake(auth_adapter, session_db):
    """Only a wake (``hermes_wake_turn``) takes the saved lock; an ordinary OpenAI client keeps today's rule."""
    import aiohttp
    _lock(session_db)
    app = web.Application()
    app.router.add_post("/v1/chat/completions", auth_adapter._handle_chat_completions)
    auth_adapter._run_agent = run = AsyncMock(return_value=_REPLY)
    async with TestServer(app) as server:
        async with aiohttp.ClientSession() as http:
            async with http.post(
                    f"http://127.0.0.1:{server.port}/v1/chat/completions",
                    headers={"Authorization": "Bearer sk-test", "X-Hermes-Session-Id": SESSION},
                    json={"model": "hermes-agent", "messages": [{"role": "user", "content": "hi"}]}) as resp:
                assert resp.status == 200
    assert not run.await_args.kwargs.get("requested_model")
    assert not run.await_args.kwargs.get("confirmed_runtime_lock")


@pytest.mark.asyncio
async def test_unroutable_lock_fails_before_a_turn_and_changes_nothing(auth_adapter, session_db):
    """A lock whose ``model_routes`` alias is gone cannot be routed: the wake is refused with the lock's own 409
    (no silent global fallback), no turn runs, the lock is untouched, and the caller keeps the result as a delivery row."""
    _lock(session_db, model="gone-alias", provider="", route_source="model_routes")
    before = _lock_row(session_db)
    app = web.Application()
    app.router.add_post("/v1/chat/completions", auth_adapter._handle_chat_completions)
    auth_adapter._run_agent = run = AsyncMock(return_value=_REPLY)
    with pytest.raises(RuntimeError, match="HTTP 409.*model_lock_unavailable"):
        async with TestServer(app) as server:
            auth_adapter._host, auth_adapter._port, auth_adapter._api_key = "127.0.0.1", server.port, "sk-test"
            await wake._self_post_chat_completion(auth_adapter, text="x", session_id=SESSION, at_most_once=True)
    run.assert_not_awaited()
    assert _lock_row(session_db) == before


@pytest.mark.asyncio
async def test_unroutable_lock_delegation_result_is_delivered_once_as_a_row(env, wake_on, monkeypatch):
    """Through the real delegation wake: the refused wake is not lost. No turn runs on any model, the wake is posted
    once, and the result is kept as exactly one delivery row (the chat's next turn reads it on its own model)."""
    env.db.sessions.set_runtime_lock(env.session_id, RuntimeLock(
        model="gone-alias", provider=None, model_options=OPTIONS, route_source="model_routes", confirmed=True))
    before = _lock_row(env.db, env.session_id)
    posts = []
    real_post = wake._self_post_chat_completion

    async def counting(*a, **kw):
        posts.append(kw)
        return await real_post(*a, **kw)

    monkeypatch.setattr(wake, "_self_post_chat_completion", counting)
    app = web.Application()
    app.router.add_post("/v1/chat/completions", env.adapter._handle_chat_completions)
    env.adapter._run_agent = run = AsyncMock(return_value=_REPLY)
    async with TestServer(app) as server:
        env.adapter._host, env.adapter._port = "127.0.0.1", server.port
        assert await _deliver(env) is True
    run.assert_not_awaited()
    assert len(posts) == 1 and posts[0].get("at_most_once") is True
    assert len([r for r in _rows(env) if r.get("display_kind") == "async_delegation_complete"]) == 1
    assert _lock_row(env.db, env.session_id) == before


@pytest.mark.asyncio
async def test_in_process_wake_uses_the_saved_lock(adapter, session_db):
    _lock(session_db)
    adapter._run_agent = run = AsyncMock(return_value=_REPLY)
    await adapter.run_internal_session_turn(session_id=SESSION, text="wake", profile="builder")
    seen = run.await_args.kwargs
    assert seen["requested_model"] == "claude-fable-5-2" and seen["requested_provider"] == "anthropic"
    assert seen["model_options"] == OPTIONS and seen["confirmed_runtime_lock"] is True


@pytest.mark.asyncio
async def test_in_process_wake_without_a_lock_keeps_the_default(adapter, session_db):
    seed_session(session_db, SESSION, "api_server")
    adapter._run_agent = run = AsyncMock(return_value=_REPLY)
    await adapter.run_internal_session_turn(session_id=SESSION, text="wake", profile="builder")
    seen = run.await_args.kwargs
    assert not seen.get("requested_model") and not seen.get("confirmed_runtime_lock")
    assert seen["route_source"] == "global"


@pytest.mark.asyncio
async def test_in_process_wake_with_an_unroutable_lock_raises_and_runs_nothing(adapter, session_db):
    _lock(session_db, model="gone-alias", provider="", route_source="model_routes")
    before = _lock_row(session_db)
    adapter._run_agent = run = AsyncMock(return_value=_REPLY)
    with pytest.raises(RuntimeError, match="cannot be routed"):
        await adapter.run_internal_session_turn(session_id=SESSION, text="wake", profile="builder")
    run.assert_not_awaited()
    assert _lock_row(session_db) == before
