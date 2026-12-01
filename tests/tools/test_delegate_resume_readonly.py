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


def test_transcript_worker_refuses_even_search_files():
    from types import SimpleNamespace
    from agent.delegation_readonly_policy import refusal
    assert refusal(SimpleNamespace(_delegate_transcript_only_policy="v1"), "search_files") is not None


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
