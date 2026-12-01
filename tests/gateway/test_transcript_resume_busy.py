"""Resumed transcript worker's completion behind a busy local parent."""
import json
from unittest.mock import patch

import pytest
from tests.gateway.test_session_end_delegations import _local, _admissions
from tests.gateway.test_unviewed_completion_notes import _human, _target, _turns
from tests.tools.test_delegate_auto_resume import _AlwaysLimited, _enable, _scheduler, _settled
from tests.tools.test_delegate_continue import _parent, _ScriptedModel
from persistence_assembly import close_stores_under


@pytest.mark.asyncio
async def test_resumed_worker_waits_behind_busy_parent(tmp_path, monkeypatch):
    from gateway.session_context import set_session_vars, reset_session_vars
    from tools.delegate_tool import delegate_task
    from tools.delegate_tool_auto_resume import tick

    runner, authority, ref, _actor = await _local(tmp_path, monkeypatch)
    try:
        target = _target(runner, authority, ref)
        route = authority.sessions[ref.session_id].route
        _enable(worktree_isolation=False)
        parent = _parent(session_id=target, db=authority.persistence)
        set_session_vars(platform="cli", session_key=route, session_id=target, ui_session_id=ref.session_id,
                         async_delivery=True)
        with patch("run_agent.AIAgent", side_effect=_AlwaysLimited()):
            out = json.loads(delegate_task(tasks=[{"goal": "summarize supplied text", "context": "BATCH_TOKEN",
                                                   "transcript_only_auto_resume": True}],
                                           background=True, parent_agent=parent))
            _settled(out["delegation_id"])
        _human(authority, ref, "human-first", "FIRST")
        dispatched = []
        with patch("run_agent.AIAgent", side_effect=_ScriptedModel()):
            assert tick(_scheduler(parent, dispatched), capacity=3) == out["subagent_ids"]
            event = _settled(dispatched[0])
        delivered = await runner._deliver_completion_notification("[finished] RESULT_TRANSCRIPT", event)
        assert delivered is True
        assert [r["status"] for r in _admissions(authority, ref)] == ["queued"]
        seen = _turns(runner, authority, target)
        await authority._drain(ref)
        assert len(seen) == 2 and seen[0][0] == "FIRST" and seen[1][0].startswith("[finished] RESULT_TRANSCRIPT")
        assert [r["outcome"] for r in _admissions(authority, ref)] == ["completed"]
    finally:
        reset_session_vars()
        close_stores_under(authority.persistence.scope.profile_dir)
