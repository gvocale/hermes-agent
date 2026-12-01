"""Actual reset handler exercises durable cancellation of a waiting child."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from tests.tools.test_delegate_auto_resume import _AlwaysLimited, _enable, _scheduler
from tests.tools.test_delegate_auto_resume_silent import _silent_stop
from tests.tools.test_delegate_continue import _parent
from tests.tools.test_delegate_resumable import _db_rows


def test_actual_reset_handler_supersedes_waiting_child(tmp_path):
    from gateway.slash_commands_session import GatewaySessionCommandsMixin
    from tools.delegate_tool_auto_resume import tick

    _enable()
    parent = _parent()
    sid, _ = _silent_stop(tmp_path, parent)
    runner = MagicMock()
    runner._session_key_for_source.return_value = "reset-key"
    runner.session_store._entries = {"reset-key": SimpleNamespace(session_id=parent.session_id)}
    runner._hm_stop_owner_turn = AsyncMock()
    runner._cleanup_old_agent_for_reset = AsyncMock()
    runner.async_session_store.reset_session = AsyncMock(return_value=SimpleNamespace(session_id="new-parent"))
    runner._fire_session_reset_hooks = AsyncMock()
    runner._fire_plugin_session_reset = AsyncMock()
    runner._reset_notice_session_info.return_value = ""
    runner._telegram_topic_new_header.return_value = ""
    runner._is_telegram_topic_lane.return_value = False
    runner.persistence = None
    source = SimpleNamespace(platform=SimpleNamespace(value="api_server"), user_id="user")
    event = SimpleNamespace(source=source, accept_interrupt=lambda: None, get_command_args=lambda: "")

    @asynccontextmanager
    async def owner_lock(*args):
        yield

    with patch("gateway.session_automation.route_owner_lock", owner_lock), \
         patch("gateway.session_automation.move_route_wakes", new=AsyncMock()), \
         patch("gateway.slash_commands_session.paused_followers", new=AsyncMock(return_value=0)), \
         patch("gateway.slash_commands_session._reset_process_scoped_tool_state"):
        asyncio.run(GatewaySessionCommandsMixin._handle_reset_command(runner, event))
    dispatched = []
    with patch("run_agent.AIAgent", side_effect=_AlwaysLimited()):
        assert tick(_scheduler(parent, dispatched), capacity=3) == []
    assert not dispatched
    assert _db_rows(parent)[sid][0] == "superseded"
