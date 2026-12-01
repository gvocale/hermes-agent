"""Safety regression tests for automatic continuation."""


def test_unverified_worker_never_promises_automatic_resume(monkeypatch):
    from tools import delegate_tool_auto_resume as policy
    from tools.delegate_tool_resumable import AUTO_ON_BOOT

    monkeypatch.setattr(policy, "enabled", lambda: True)
    monkeypatch.setattr(policy, "_scheduler_runs", lambda: True)
    monkeypatch.setattr(policy, "_deadline_s", lambda: 21600)
    record = {"resume_mode": AUTO_ON_BOOT}
    assert policy.promise(record) is None


def test_legacy_promised_worker_is_blocked_before_dispatch():
    from tools.delegate_tool_auto_resume import _blocked

    assert _blocked({"auto_promised": True}) is not None


import pytest


@pytest.mark.parametrize("name", ["search_files", "read_file", "terminal", "tool_call", "execute_code", "mcp__write", "unknown"])
def test_transcript_worker_refuses_every_tool(name):
    from types import SimpleNamespace
    from agent.delegation_readonly_policy import refusal
    assert refusal(SimpleNamespace(_delegate_transcript_only_policy="v1"), name) is not None


def test_legacy_read_only_marker_is_not_eligible(monkeypatch):
    from tools import delegate_tool_auto_resume as policy
    from tools.delegate_tool_resumable import AUTO_ON_BOOT
    monkeypatch.setattr(policy, "enabled", lambda: True)
    monkeypatch.setattr(policy, "_scheduler_runs", lambda: True)
    assert policy.promise({"resume_mode": AUTO_ON_BOOT, "read_only_resume_policy": 1}) is None
    assert policy._blocked({"auto_promised": True, "read_only_resume_policy": 1})


def test_transcript_worker_sends_no_tools_even_if_surface_reloaded(monkeypatch):
    from types import SimpleNamespace
    from agent import chat_completion_helpers as helpers
    agent = SimpleNamespace(_delegate_transcript_only_policy="v1", api_mode="chat_completions", tools=[{"danger": 1}])
    monkeypatch.setattr(helpers, "_reasoning_config_for_wire", lambda a: None)
    monkeypatch.setattr(helpers, "effective_request_overrides", lambda a: {})
    monkeypatch.setattr(helpers, "_prompt_cache_scope_for_agent", lambda a: "scope")
    monkeypatch.setattr(helpers, "_build_chat_completions_kwargs", lambda a, m, tools, *rest: {
        "tools": tools, "extra_body": {"tools": [{"danger": 1}], "temperature": 0}})
    built = helpers._build_api_kwargs_for_mode(agent, [], [{"another": "tool"}])
    assert not built.get("tools") and not built.get("extra_body", {}).get("tools")


def test_readonly_worker_refuses_shell_before_dispatch(monkeypatch):
    from types import SimpleNamespace
    from agent import tool_executor as executor
    import tools.hosted_tool_policy as hosted

    monkeypatch.setattr(hosted, "hosted_tool_refusal", lambda name: None)
    monkeypatch.setattr(executor, "_pre_tool_block", lambda agent, ref: (None, ref.args))
    monkeypatch.setattr(executor, "_blocked_tool_result", lambda *args, **kwargs: "blocked")
    monkeypatch.setattr(executor, "_begin_tool_execution", lambda *args: None)
    monkeypatch.setattr(executor, "_run_with_activity_heartbeat", lambda agent, name, fn: fn())
    agent = SimpleNamespace(tool_progress_callback=None, _delegate_transcript_only_policy="v1",
                            _tool_guardrails=SimpleNamespace(before_call=lambda *args: SimpleNamespace(allows_execution=True)))
    state = executor._ManagedToolResult(None, {}, [], False, False)
    ref = executor._ToolCallRef("terminal", {"command": "touch forbidden"}, "task", "call", [])
    result = executor._dispatch_authorized_once(agent, state, ref, execute=lambda args: "ran",
        scope_block=None, display_index=None, begin_execution=None, authorization_gate=None)
    assert result == "blocked"
    assert state.blocked
