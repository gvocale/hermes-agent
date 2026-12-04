"""Deny all tools for transcript-only auto-resumable workers."""


def strip_tools(kwargs):
    """Remove wire tool declarations including SDK extra-body overrides."""
    forbidden = ("tools", "tool_choice", "functions", "function_call")
    for key in forbidden:
        kwargs.pop(key, None)
    if isinstance(kwargs.get("extra_body"), dict):
        kwargs["extra_body"] = {k: v for k, v in kwargs["extra_body"].items() if k not in forbidden}
    return kwargs


def refusal(agent, name):
    if getattr(agent, "_delegate_transcript_only_policy", None) == "v1":
        return "Transcript-only worker: tools are not permitted; manual review required."
    return None
