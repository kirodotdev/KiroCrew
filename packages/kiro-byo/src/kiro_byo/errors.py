"""Shared runtime exceptions with no transport dependencies."""

class ClientRequestError(RuntimeError):
    """An agent-to-client ACP request failed, timed out, or was cancelled."""


class SessionBusyError(RuntimeError):
    """A session cannot be replaced while active or stale."""


class DurableCheckpointError(RuntimeError):
    """Raised when a fail-closed (pre-execution) durable checkpoint cannot be
    committed. The turn must abort before running side-effecting tools so a
    crash cannot leave an unclassifiable unknown_side_effect."""
