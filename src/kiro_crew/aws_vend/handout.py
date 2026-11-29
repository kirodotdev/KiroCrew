"""One hand-out: a bearer and a profile in, a credential or a refusal out.

The order is the safety argument. The bearer names a live spawn; the process that
asks must run under that spawn's own process; the profile must have been
confirmed by a person in a session that is still on that spawn, alone; the host
setup is read again, with no cache, and must still resolve to the identity that
person was shown; only then is the credential read. A profile that was repointed
after the confirm is refused, not followed.

Every request leaves one record with the session, the identity and the profile.
The credential is never in it, in a log line or in a refusal.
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
        f"No AWS identity is confirmed for {profile_label(profile)} in this chat. "
        f"Call the {ACCESS_TOOL} tool on {ACCESS_SERVER} first; a person confirms the "
        "account and role, and then this command works."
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


async def hand_out(bearer: Any, profile: Any, peer_pid: Any = None) -> dict[str, Any]:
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
    if state.chat_shared(host):
        return _refuse("unknown", f"profile={profile or '-'}", SHARED_PROCESS, "shared_process")
    entry = state.confirm_for(host, profile)
    if entry is None:
        return _refuse(
            "unknown", f"profile={profile or '-'}", ask_first_line(profile), "not_confirmed"
        )
    resources = identity_resources(entry.key, profile)
    now = await resolve.identity(profile)
    if now.key != entry.key:
        # Not followed, and not named: the person confirmed another identity.
        return _refuse(
            entry.session_key,
            resources,
            f"The host setup for {profile_label(profile)} no longer resolves to the AWS "
            f"identity a person confirmed for this chat. Call the {ACCESS_TOOL} tool again.",
            "identity_changed",
        )
    try:
        granted = await resolve.credentials(profile)
    except resolve.Refused as exc:
        return _refuse(entry.session_key, resources, str(exc), "not_resolved")
    audit("ok", entry.session_key, resources)
    return {"ok": True, "credentials": granted}
