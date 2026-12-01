"""Profile isolation for transcript-only automatic continuations."""
import json
from unittest.mock import patch

from agent.runtime_scope import bind_profile_scope
from tests.tools.test_delegate_auto_resume import _AlwaysLimited, _enable, _scheduler, _settled
from tests.tools.test_delegate_continue import _parent, _ScriptedModel
from tests.tools.test_delegate_resumable import _db_rows


def test_auto_resume_results_stay_in_their_origin_profile(tmp_path):
    from tools.delegate_tool import delegate_task
    from tools.delegate_tool_auto_resume import tick

    homes = [tmp_path / "profile-a", tmp_path / "profile-b"]
    parents, sids = [], []
    for home, label in zip(homes, ("SECRET_A", "SECRET_B")):
        home.mkdir()
        with bind_profile_scope(home, hydrate_secrets=False):
            _enable(worktree_isolation=False)
            parent = _parent(session_id="same-parent-id")
            with patch("run_agent.AIAgent", side_effect=_AlwaysLimited()):
                out = json.loads(delegate_task(tasks=[{"goal": "summarize " + label,
                                                       "transcript_only_auto_resume": True}],
                                               background=True, parent_agent=parent))
                _settled(out["delegation_id"])
            parents.append(parent)
            sids.append(out["subagent_ids"][0])
    class ProfileModel(_ScriptedModel):
        def __call__(self, **kwargs):
            child = super().__call__(**kwargs)
            original = child.run_conversation.side_effect
            def run(user_message, conversation_history=None, **rest):
                result = original(user_message, conversation_history=conversation_history, **rest)
                history = json.dumps(conversation_history)
                return {**result, "final_response": "SECRET_A" if "SECRET_A" in history else "SECRET_B"}
            child.run_conversation.side_effect = run
            return child
    model = ProfileModel()
    for index, home in enumerate(homes):
        with bind_profile_scope(home, hydrate_secrets=False):
            dispatched = []
            with patch("run_agent.AIAgent", side_effect=model):
                assert tick(_scheduler(parents[index], dispatched), capacity=3) == [sids[index]]
                event = _settled(dispatched[0])
            rendered = json.dumps(event)
            assert ("SECRET_A" if index == 0 else "SECRET_B") in rendered
            assert ("SECRET_B" if index == 0 else "SECRET_A") not in rendered
            assert sids[1-index] not in _db_rows(parents[index])
            history = json.dumps(model.turns[-1]["history"])
            assert ("SECRET_A" if index == 0 else "SECRET_B") in history
            assert ("SECRET_B" if index == 0 else "SECRET_A") not in history
            assert model.turns[-1]["home"] == str(home)
