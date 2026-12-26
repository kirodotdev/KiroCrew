"""One hand-out: a bearer and a profile in, a credential or a refusal out.

The order is the safety argument. The bearer names a live spawn; the process that
asks must run under that spawn's own process; the host setup is read, with no
cache, and the account and role it resolves to now must be one confirmed since the
gateway started, by a person in any chat or by the Trust or YOLO of a session on that
process; only then is the credential read. A yes covers the identity it was given for,
not a profile name: a profile that resolves to another identity is refused, not followed.

A chat and its sub-agents can share one process, and a request does not say which of
them asks. So a mode's yes given in any of them serves that process, and none is served
while an agent that no mode may answer for has a turn there (:func:`_follows_no_mode`).

Every request leaves one record with the session, the identity, the profile, the
session the yes was given in and, when a mode gave it, that mode. The credential is
never in it, in a log line or in a refusal.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.aws_vend import ACCESS_SERVER, ACCESS_TOOL, resolve, state
from kiro_crew.aws_vend.identity import IdentityKey, profile_label

logger = logging.getLogger(__name__)

OPERATION = "aws_handout"


def audit(
    outcome: str, caller: str, resources: str, error: str = "", operation: str = OPERATION
) -> None:
    """One security event log row for a hand-out or an access-tool answer. Never raises."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=caller or "unknown",
            operation=operation,
            outcome=outcome,
            source="aws_handout",
            resources=resources,
            error=error,
        )
    except Exception:  # noqa: BLE001 -- the record never breaks the answer
        logger.debug("aws hand-out: audit failed", exc_info=True)


def identity_resources(key: IdentityKey, profile: str) -> str:
    """The identity as one audit string: names, never a secret."""
    return (
        f"account={key.account} {key.kind}={key.name or '-'} "
        f"partition={key.partition} profile={profile or '-'}"
    )


def _refuse(caller: str, resources: str, reason: str, code: str) -> dict[str, Any]:
    audit("denied", caller, resources, code)
    return {"ok": False, "error": reason}


def ask_first_line(profile: str) -> str:
    """The refusal for an identity nobody confirmed. It names the tool to call."""
    return (
        f"Nobody has confirmed the AWS account and role that {profile_label(profile)} "
        f"resolves to now for this chat. Call the {ACCESS_TOOL} tool on {ACCESS_SERVER} "
        "first; a person, or this chat's Trust or YOLO, confirms the account and role, "
        "and then this command works."
    )


#: How far up a peer's parent chain the tree check walks before it gives up.
_MAX_TREE_DEPTH = 64

NOT_THIS_CHAT = "This shell is not one Kiro Crew gave an AWS hand-out to, or its chat has ended."
OUTSIDE_TREE = (
    "This command does not run under this chat's own agent process, so Kiro Crew "
    "hands it nothing. Run it from the chat's own shell, not detached from it."
)
SHARED_PROCESS = (
    "This chat's engine process is one that several chats share, so Kiro Crew "
    "cannot tell which chat is asking. It hands out no AWS credentials there."
)
MIXED_PROCESS = (
    "Trust or YOLO confirmed this AWS account and role, and an agent that follows neither "
    "runs on the same process now, so Kiro Crew cannot tell which of them asks. Run the "
    "command again when that agent has ended."
)


def _follows_no_mode(host: Any, dashboard: Any) -> bool:
    """Whether an agent that no mode may answer for has a turn on *host*'s process now, by
    what the gateway's *dashboard* state records of it.

    A turn that a Dashboard card, an app, a channel or a teammate opened and that runs on
    the chat's or the job's own session (``deny_override.spawned_child_follows_chat_mode``),
    or a sub-agent or a workflow's step such a turn started
    (``answering_mode.run_takes_mode``, ``RunLaunch.lender``).
    """
    from kiro_crew.dashboard import answering_mode
    from kiro_crew.dashboard.chat_utils_slots import dashboard_slot_key
    from kiro_crew.dashboard.deny_override import live_run_on, spawned_child_follows_chat_mode
    from kiro_crew.dashboard.workflow_step_mode import step_launch
    from kiro_crew.runtime_ownership import session_keys_bound_to_pid

    for key in session_keys_bound_to_pid(host._process.pid):
        busy = key.startswith("cron:")
        if key.startswith("dashboard:") and callable(getattr(dashboard, "get_slot", None)):
            slot = dashboard.get_slot(dashboard_slot_key(key))
            busy = getattr(slot, "running", False) is True
        if busy and not spawned_child_follows_chat_mode(dashboard, key):
            return True
        run = live_run_on(dashboard, key) if key.startswith("subagent:") else None
        if run is not None:
            followed = answering_mode.followed_session(run, dashboard)
            if not answering_mode.run_takes_mode(run, followed):
                return True
        launch = step_launch(key, dashboard)
        if launch is not None and launch.lender is None:
            return True
    return False


def peer_in_tree(peer_pid: Any, host: Any) -> bool:
    """Whether the process that asks runs under *host*'s own agent process. Blocking.

    The bearer sits in the agent process's environment, where any process of the
    same user can read it. So the bearer alone proves nothing: the asking process
    must also descend from the process the bearer was given to. A process cannot
    move itself under another tree, which is what makes this a binding.
    A peer whose chain cannot be read, or that left the tree (started detached
    and re-parented), is not in it.
    """
    from kiro_crew import platform_compat

    process = getattr(host, "_process", None)
    root = getattr(process, "pid", None)
    # A process that has exited anchors nothing: its pid may name another by now.
    if process is None or getattr(process, "returncode", None) is not None:
        return False
    if (
        isinstance(peer_pid, bool)
        or not isinstance(peer_pid, int)
        or not isinstance(root, int)
        or peer_pid <= 1
        or root <= 1
    ):
        return False
    pid = peer_pid
    for _ in range(_MAX_TREE_DEPTH):
        if pid == root:
            return True
        pid = platform_compat.get_ppid(pid)
        if not isinstance(pid, int) or pid <= 1:
            return False
    return False


async def hand_out(
    bearer: Any, profile: Any, peer_pid: Any = None, *, dashboard: Any = None
) -> dict[str, Any]:
    """Answer one helper request. Returns ``{"ok": True, "credentials": {...}}`` or a refusal.

    *peer_pid* is the kernel's word for which process is on the other end of the
    connection (the listener reads it), never a value the request carries.
    """
    from kiro_crew.aws_consent import _PROFILE_RE

    found = state.bearer_host(bearer) if isinstance(bearer, str) else None
    if found is None:
        return _refuse("unknown", "-", NOT_THIS_CHAT, "unknown_bearer")
    host, _config = found
    if not await asyncio.to_thread(peer_in_tree, peer_pid, host):
        return _refuse("unknown", "-", OUTSIDE_TREE, "foreign_process")
    if not isinstance(profile, str) or (profile and not _PROFILE_RE.match(profile)):
        return _refuse("unknown", "-", "The profile name is not valid.", "bad_profile")
    sessions = state.sessions_on(host)
    caller = next(iter(sessions), "unknown")
    if state.chat_shared(host):
        return _refuse(caller, f"profile={profile or '-'}", SHARED_PROCESS, "shared_process")
    key = (await resolve.identity(profile)).key
    confirmed_in = state.confirmed_in(key, *sessions)
    if key is None or not confirmed_in:
        # Not followed, and not named: nothing confirmed what this resolves to now.
        return _refuse(
            caller, f"profile={profile or '-'}", ask_first_line(profile), "not_confirmed"
        )
    resources = f"{identity_resources(key, profile)} confirmed_in={confirmed_in}"
    if mode := state.confirmed_by(key, *sessions):
        resources += f" confirmed_by={mode}"
        if _follows_no_mode(host, dashboard):
            return _refuse(caller, resources, MIXED_PROCESS, "mixed_process")
    try:
        granted = await resolve.credentials(profile)
    except resolve.Refused as exc:
        return _refuse(caller, resources, str(exc), "not_resolved")
    audit("ok", caller, resources)
    return {"ok": True, "credentials": granted}
