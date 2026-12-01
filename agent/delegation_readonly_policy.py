"""Deny all tools for transcript-only auto-resumable workers."""


def refusal(agent, name):
    if getattr(agent, "_delegate_transcript_only_policy", None) == "v1":
        return "Transcript-only worker: tools are not permitted; manual review required."
    return None
