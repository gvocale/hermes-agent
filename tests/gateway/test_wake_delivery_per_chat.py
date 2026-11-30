"""A wake turn that is still running in one chat must not hold up the result of another chat (INFRA-1964).

The watcher used to await each chat's whole delivery (for a wake: the whole turn, up to 10 minutes) before it took the
next completion. Now each chat's delivery is its own task, one per chat at a time. These tests drive the real watcher
loop with a fake delivery that blocks on an event (no real sleeps beyond a few hundredths of a second).
"""

import asyncio
import queue
from types import SimpleNamespace

import pytest

from gateway.run import GatewayRunner
from gateway.restart_when_idle import queued_notice_units

pytestmark = pytest.mark.asyncio


@pytest.fixture
def registry(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    import tools.process_registry as pr_module

    monkeypatch.setattr(pr_module, "_checkpoint_path", lambda: tmp_path / "processes.json")
    reg = pr_module.ProcessRegistry()
    monkeypatch.setattr(pr_module, "process_registry", reg)
    reg.completion_queue = queue.Queue()
    return reg


def _event(chat: str, n: int = 1) -> dict:
    return {"type": "async_delegation", "delegation_id": f"deleg_{chat}_{n}",
            "session_key": f"agent:main:api_server:dm:{chat}", "parent_session_id": f"vw-{chat}",
            "status": "completed", "summary": "done"}


class Rig:
    """A runner whose per-group delivery is a fake that records start/finish and waits for a per-chat gate."""

    def __init__(self, monkeypatch):
        # The watcher waits 3 s for the platforms before its first pass: skip that wait (the 2 s loop interval is
        # passed in by each test).
        real_sleep = asyncio.sleep

        async def short_sleep(delay, *args, **kwargs):
            return await real_sleep(0 if delay == 3 else delay, *args, **kwargs)

        monkeypatch.setattr(asyncio, "sleep", short_sleep)
        from gateway import run_notifications
        monkeypatch.setattr(run_notifications, "_DELIVERY_PASS_GRACE_SECONDS", 0.02)
        self.started: list[str] = []
        self.finished: list[str] = []
        self.running: set[str] = set()
        self.max_side_by_side: dict[str, int] = {}
        self.gates: dict[str, asyncio.Event] = {}
        runner = object.__new__(GatewayRunner)
        runner._running = True
        runner._async_notices_in_delivery = []
        runner._sweep_orphaned_completion_ledgers = lambda: None
        runner._enrich_async_delegation_routing = lambda evt: None

        async def no_watch(_queue):
            return None

        async def fake_delivery(group):
            ids = [e["delegation_id"] for e in group]
            chat = group[0]["parent_session_id"]
            self.started += ids
            self.max_side_by_side[chat] = max(self.max_side_by_side.get(chat, 0),
                                              len([c for c in self.running if c == chat]) + 1)
            self.running.add(chat)
            try:
                gate = self.gates.setdefault(ids[0], asyncio.Event())
                await gate.wait()
            finally:
                self.running.discard(chat)
            self.finished += ids
            return True

        runner._drain_watch_notifications = no_watch
        runner._deliver_async_delegation_group = fake_delivery
        self.runner = runner

    def gate(self, delegation_id: str) -> asyncio.Event:
        return self.gates.setdefault(delegation_id, asyncio.Event())


async def _until(predicate, seconds=3.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + seconds
    while not predicate():
        if loop.time() > end:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.01)


async def test_a_running_wake_in_chat_a_does_not_hold_up_chat_b(registry, monkeypatch):
    rig = Rig(monkeypatch)
    gate_a, gate_b = rig.gate("deleg_a_1"), rig.gate("deleg_b_1")
    watcher = asyncio.create_task(rig.runner._async_delegation_watcher(interval=0.01))
    try:
        registry.completion_queue.put(_event("a"))
        await _until(lambda: rig.started == ["deleg_a_1"])  # chat A's wake turn is now running and stays running
        registry.completion_queue.put(_event("b"))
        await _until(lambda: "deleg_b_1" in rig.started)    # chat B starts while A still runs
        gate_b.set()
        await _until(lambda: "deleg_b_1" in rig.finished)   # and finishes while A still runs
        assert "deleg_a_1" not in rig.finished
        gate_a.set()
        await _until(lambda: "deleg_a_1" in rig.finished)
    finally:
        rig.runner._running = False
        gate_a.set(), gate_b.set()
        await asyncio.wait_for(watcher, 3)
    assert registry.completion_queue.empty()
    assert sorted(rig.finished) == ["deleg_a_1", "deleg_b_1"]  # each exactly once


async def test_two_completions_for_one_chat_give_two_turns_one_after_the_other(registry, monkeypatch):
    rig = Rig(monkeypatch)
    first, second = rig.gate("deleg_a_1"), rig.gate("deleg_a_2")
    watcher = asyncio.create_task(rig.runner._async_delegation_watcher(interval=0.01))
    try:
        registry.completion_queue.put(_event("a", 1))
        await _until(lambda: rig.started == ["deleg_a_1"])
        registry.completion_queue.put(_event("a", 2))  # arrives while the first turn runs
        await asyncio.sleep(0.15)                     # several watcher passes
        assert rig.started == ["deleg_a_1"]           # the second does not start beside the first
        # it is not lost: the watcher still holds it for the restart wait
        assert [u["id"] for u in queued_notice_units(rig.runner)].count("deleg_a_2") == 1
        first.set()
        await _until(lambda: rig.started == ["deleg_a_1", "deleg_a_2"])
        assert rig.finished == ["deleg_a_1"]          # the second started only after the first ended
        second.set()
        await _until(lambda: rig.finished == ["deleg_a_1", "deleg_a_2"])
    finally:
        rig.runner._running = False
        first.set(), second.set()
        await asyncio.wait_for(watcher, 3)
    assert rig.max_side_by_side["vw-a"] == 1
    assert registry.completion_queue.empty()
    assert queued_notice_units(rig.runner) == []


async def test_a_delivery_in_flight_keeps_counting_for_a_restart_wait(registry, monkeypatch):
    rig = Rig(monkeypatch)
    gate = rig.gate("deleg_a_1")
    watcher = asyncio.create_task(rig.runner._async_delegation_watcher(interval=0.01))
    try:
        registry.completion_queue.put(_event("a"))
        await _until(lambda: rig.started == ["deleg_a_1"])
        assert [u["id"] for u in queued_notice_units(rig.runner)] == ["deleg_a_1"]
        gate.set()
        await _until(lambda: rig.finished == ["deleg_a_1"])
        await _until(lambda: queued_notice_units(rig.runner) == [])
    finally:
        rig.runner._running = False
        gate.set()
        await asyncio.wait_for(watcher, 3)


async def test_stopping_the_watcher_waits_for_a_started_delivery(registry, monkeypatch):
    rig = Rig(monkeypatch)
    gate = rig.gate("deleg_a_1")
    watcher = asyncio.create_task(rig.runner._async_delegation_watcher(interval=0.01))
    registry.completion_queue.put(_event("a"))
    await _until(lambda: rig.started == ["deleg_a_1"])
    rig.runner._running = False
    await asyncio.sleep(0.1)
    assert not watcher.done()  # a drain waits for the turn it started
    gate.set()
    await asyncio.wait_for(watcher, 3)
    assert rig.finished == ["deleg_a_1"]


async def test_a_refused_delivery_goes_back_on_the_queue_and_does_not_block_others(registry, monkeypatch):
    rig = Rig(monkeypatch)
    outcomes = {"deleg_a_1": False}
    inner = rig.runner._deliver_async_delegation_group

    async def refusing(group):
        if outcomes.get(group[0]["delegation_id"]) is False:
            outcomes["deleg_a_1"] = True
            rig.started.append(group[0]["delegation_id"])
            return False
        return await inner(group)

    rig.runner._deliver_async_delegation_group = refusing
    rig.runner._back_off_refused_completions = lambda group: None
    rig.gate("deleg_a_1").set(), rig.gate("deleg_b_1").set()
    watcher = asyncio.create_task(rig.runner._async_delegation_watcher(interval=0.01))
    try:
        registry.completion_queue.put(_event("a"))
        registry.completion_queue.put(_event("b"))
        await _until(lambda: sorted(rig.finished) == ["deleg_a_1", "deleg_b_1"])
    finally:
        rig.runner._running = False
        await asyncio.wait_for(watcher, 3)
    assert rig.started.count("deleg_a_1") == 2  # refused once, retried, delivered once
    assert rig.finished.count("deleg_a_1") == 1
