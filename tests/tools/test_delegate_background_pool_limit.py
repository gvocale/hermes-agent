"""gio patch 3 (INFRA-1972): the background sub-agent pool has its own limit.

``delegation.max_background_delegations`` (fork default 40) sizes the pool of background delegation calls across
all chats. ``delegation.max_concurrent_children`` (10) keeps only its other meaning: the most children in ONE call.
A full pool of 10 used to make the next chat run its sub-agents inside its own turn (frozen until they ended).
"""

from __future__ import annotations

import json
import queue
import threading
import time
from types import SimpleNamespace

import pytest

from tools import async_delegation
from tools import delegate_tool_dispatch as dispatch_mod
from tools.delegate_tool_config import _get_max_concurrent_children
from tools.delegate_tool_dispatch import _Batch, _dispatch_background
from tools.process_registry import process_registry


@pytest.fixture
def pool_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_IGNORE_USER_CONFIG", raising=False)
    monkeypatch.delenv("DELEGATION_MAX_CONCURRENT_CHILDREN", raising=False)
    monkeypatch.delenv("DELEGATION_MAX_BACKGROUND_DELEGATIONS", raising=False)

    def write(section: str) -> None:
        (tmp_path / "config.yaml").write_text(f"delegation:\n{section}", encoding="utf-8")

    write("  max_concurrent_children: 10\n  worktree_isolation: false\n")
    async_delegation._reset_for_tests()
    monkeypatch.setattr(process_registry, "completion_queue", queue.Queue())
    yield write
    if async_delegation._executor is not None:
        async_delegation._executor.shutdown(wait=True)
    async_delegation._reset_for_tests()


def test_pool_limit_default_is_40_and_independent_of_children_cap(pool_home):
    from tools.delegate_tool_config import _get_max_background_delegations
    assert _get_max_background_delegations() == 40
    assert _get_max_concurrent_children() == 10
    pool_home("  max_concurrent_children: 3\n")
    assert _get_max_background_delegations() == 40
    assert _get_max_concurrent_children() == 3
    pool_home("  max_concurrent_children: 3\n  max_background_delegations: 7\n")
    assert _get_max_background_delegations() == 7
    assert _get_max_concurrent_children() == 3


def test_pool_limit_bad_value_uses_default_and_floor_is_one(pool_home):
    from tools.delegate_tool_config import _get_max_background_delegations
    pool_home("  max_background_delegations: lots\n")
    assert _get_max_background_delegations() == 40
    pool_home("  max_background_delegations: 0\n")
    assert _get_max_background_delegations() == 1


def _make_batch(session_id: str) -> _Batch:
    parent = SimpleNamespace(
        session_id=session_id, _active_children=[], _active_children_lock=threading.Lock(),
        _execution_thread_id=None, quiet_mode=True,
    )
    child = SimpleNamespace(session_id=session_id + "-child", model="test-model")
    tasks = [{"goal": "do the thing for the pool test"}]
    parent._active_children.append(child)
    return _Batch(
        task_list=tasks, children=[(0, tasks[0], child)], parent_agent=parent,
        creds={"model": "test-model"}, context=None, top_role="leaf", max_children=1,
        live_deleg_id=None, live_writers=[], live_paths=[], origin_wake_sid="wake-" + session_id,
        origin_ui_session_id="", origin_owner_transport=None,
        origin_owner_session_record=None, origin_session_history_delivery=False, overall_start=time.monotonic(),
    )


def _fill_pool(count: int, release: threading.Event) -> None:
    started = threading.Semaphore(0)

    def runner():
        started.release()
        assert release.wait(900)
        return {"status": "completed", "summary": "held"}

    for n in range(count):
        out = async_delegation.dispatch_async_delegation(
            goal=f"occupy slot {n}", context=None, toolsets=None, role="leaf", model="m",
            session_key=f"other-chat-{n}", runner=runner, max_async_children=count)
        assert out["status"] == "dispatched"
    for _ in range(count):
        assert started.acquire(timeout=10)


def _run_call(batch: _Batch, monkeypatch) -> tuple[dict, list[str]]:
    """Run ``_dispatch_background`` with child execution replaced; return (result, threads that ran the batch)."""
    ran_on: list[str] = []

    def fake_execute(unit, honor_parent_interrupt=True):
        ran_on.append(threading.current_thread().name)
        return {"results": [{"task_index": 0, "status": "completed", "summary": "ok"}], "total_duration_seconds": 0.0}

    monkeypatch.setattr(dispatch_mod, "_execute_and_aggregate", fake_execute)
    result = json.loads(_dispatch_background(batch))
    return result, ran_on


def test_eleventh_call_from_another_chat_goes_to_the_background(pool_home, monkeypatch):
    release = threading.Event()
    try:
        _fill_pool(10, release)
        assert async_delegation.active_count() == 10
        result, _ = _run_call(_make_batch("chat-eleven"), monkeypatch)
        assert result["status"] == "dispatched", result
        assert "SYNCHRONOUSLY" not in json.dumps(result)
    finally:
        release.set()


def test_pool_at_its_own_limit_still_falls_back_in_turn_with_note(pool_home, monkeypatch):
    pool_home("  max_concurrent_children: 10\n  max_background_delegations: 3\n  worktree_isolation: false\n")
    release = threading.Event()
    try:
        _fill_pool(3, release)
        result, ran_on = _run_call(_make_batch("chat-over"), monkeypatch)
        assert result["results"][0]["status"] == "completed"
        assert ran_on == [threading.current_thread().name]  # ran inside the caller's turn
        assert "SYNCHRONOUSLY" in result["note"]
        assert "delegation.max_background_delegations" in result["note"]
        assert "max_concurrent_children" not in result["note"]
    finally:
        release.set()


def test_capacity_error_names_the_new_setting(pool_home):
    release = threading.Event()
    try:
        _fill_pool(2, release)
        single = async_delegation.dispatch_async_delegation(
            goal="one more", context=None, toolsets=None, role="leaf", model="m", session_key="x",
            runner=lambda: {}, max_async_children=2)
        batch = async_delegation.dispatch_async_delegation_batch(
            goals=["one more batch goal"], context=None, toolsets=None, role="leaf", model="m", session_key="y",
            runner=lambda: {}, max_async_children=2)
        for out in (single, batch):
            assert out["status"] == "rejected"
            assert "delegation.max_background_delegations" in out["error"]
            assert "max_concurrent_children" not in out["error"]
    finally:
        release.set()


def test_one_call_is_still_limited_to_the_children_cap_and_description_is_unchanged(pool_home):
    import tools.delegate_tool as dt

    def description() -> str:
        return json.dumps(dt._build_dynamic_schema_overrides(), sort_keys=True)

    before = description()
    pool_home("  max_concurrent_children: 10\n  max_background_delegations: 99\n")
    assert description() == before
    assert "up to 10 for this user" in before
    pool_home("  max_concurrent_children: 10\n  max_background_delegations: 5\n")
    assert description() == before
    from tools.delegate_tool_tasks import _normalize_task_list
    tasks = [{"goal": f"a perfectly fine goal number {i}"} for i in range(11)]
    _, error = _normalize_task_list(None, None, tasks, None, "leaf", _get_max_concurrent_children())
    assert error and "10" in error
