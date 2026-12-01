"""Safety regression tests for automatic continuation."""


def test_unverified_worker_never_promises_automatic_resume(monkeypatch):
    from tools import delegate_tool_auto_resume as policy
    from tools.delegate_tool_resumable import AUTO_ON_BOOT

    monkeypatch.setattr(policy, "enabled", lambda: True)
    monkeypatch.setattr(policy, "_scheduler_runs", lambda: True)
    record = {"resume_mode": AUTO_ON_BOOT}
    assert policy.promise(record) is None


def test_legacy_promised_worker_is_blocked_before_dispatch():
    from tools.delegate_tool_auto_resume import _blocked

    assert _blocked({"auto_promised": True}) is not None
