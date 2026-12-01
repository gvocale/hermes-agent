"""How long ``process_manage action=wait`` may block for one call.

Shared by :meth:`ProcessRegistry.wait`, which enforces the window, and by the tool's
``deadline_floor`` declaration, which lets the generic tool deadline clear that same window
instead of cutting the wait short (see ``ToolEntry.deadline_floor``).
"""

import os


_MAX_PROCESS_WAIT_SECONDS = 15


def max_wait_timeout() -> int:
    """Cap one model wait independently of the foreground terminal timeout."""
    try:
        terminal_timeout = int(os.getenv("TERMINAL_TIMEOUT", str(_MAX_PROCESS_WAIT_SECONDS)))
    except ValueError:
        return _MAX_PROCESS_WAIT_SECONDS
    return min(max(1, terminal_timeout), _MAX_PROCESS_WAIT_SECONDS)


def process_deadline_floor(args: dict) -> float | None:
    """Leave enough time for the registry's bounded wait to return its result."""
    if args.get("action") != "wait":
        return None
    max_timeout = float(max_wait_timeout())
    requested = args.get("timeout")
    if requested is None:
        return max_timeout
    try:
        requested = float(requested)
    except (TypeError, ValueError):
        return max_timeout
    return min(requested, max_timeout) if requested > 0 else None
