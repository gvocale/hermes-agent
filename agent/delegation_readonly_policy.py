"""Dispatch policy for opt-in read-only subagents (INFRA-1983)."""

# Indirect execution, shell, browser, MCP, connectors and unknown tools are denied.
_READ_ONLY = frozenset({"read_file", "search_files"})


def refusal(agent, name):
    if getattr(agent, "_delegate_readonly_policy", None) == 1 and name not in _READ_ONLY:
        return "Read-only worker: this tool is not permitted; manual review required."
    return None
