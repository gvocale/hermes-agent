"""Process-kill recovery for transcript-only automatic continuation."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

from tests.tools.test_delegate_auto_resume import _enable, _scheduler, _settled
from tests.tools.test_delegate_continue import _parent, _ScriptedModel
from tests.waiting import wait_until


import pytest


@pytest.mark.parametrize("eligible", [True, False], ids=["transcript-only", "legacy-tool-capable"])
def test_sigkill_during_worker_only_resumes_eligible(tmp_path, eligible):
    from hermes_constants import get_hermes_home
    from tools.async_delegation import recover_abandoned_delegations
    from tools.delegate_tool_auto_resume import tick

    marker = tmp_path / "entered"
    source = r'''
import json, os, time
from pathlib import Path
from unittest.mock import patch
from tests.tools.test_delegate_auto_resume import _enable
from tests.tools.test_delegate_continue import _parent, _ScriptedModel
from tools.delegate_tool import delegate_task
_enable(worktree_isolation=False)
parent = _parent()
model = _ScriptedModel()
def make(**kw):
    child = model(**kw)
    original = child.run_conversation.side_effect
    def run(**args):
        original(**args)
        with Path(os.environ['LAB_MARKER']).open('a') as output:
            output.write('entered\n')
        time.sleep(120)
    child.run_conversation.side_effect = run
    return child
with patch('run_agent.AIAgent', side_effect=make):
    out = json.loads(delegate_task(tasks=[{'goal':'summarize supplied text', 'context':'short text', 'transcript_only_auto_resume':os.environ['LAB_ELIGIBLE'] == '1'}], background=True, parent_agent=parent))
    Path(os.environ['LAB_OUT']).write_text(json.dumps(out))
    while True: time.sleep(1)
'''
    env = os.environ.copy()
    env.update(LAB_MARKER=str(marker), LAB_OUT=str(tmp_path / "dispatch.json"), HERMES_HOME=str(get_hermes_home()),
               LAB_ELIGIBLE="1" if eligible else "0")
    process = subprocess.Popen([sys.executable, "-c", source], cwd=str(Path(__file__).resolve().parents[2]), env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        wait_until(lambda: marker.exists() or process.poll() is not None, timeout=60, what="worker entry")
        if not marker.exists():
            raise AssertionError(f"child exited {process.returncode}: {process.stderr.read().decode()}")
        out = json.loads((tmp_path / "dispatch.json").read_text())
        process.kill()
        process.wait(timeout=10)
        assert process.returncode != 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
    _enable(worktree_isolation=False)
    parent, dispatched = _parent(), []
    recover_abandoned_delegations()
    with patch("run_agent.AIAgent", side_effect=_ScriptedModel()):
        resumed = tick(_scheduler(parent, dispatched), capacity=3)
        if dispatched:
            _settled(dispatched[0])
        assert tick(_scheduler(parent, dispatched), capacity=3) == []
    assert resumed == (out["subagent_ids"] if eligible else [])
    assert len(dispatched) == (1 if eligible else 0)
    assert marker.read_text().splitlines() == ["entered"]
