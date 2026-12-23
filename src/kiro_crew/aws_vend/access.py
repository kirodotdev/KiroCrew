"""The gateway's answer to one ``aws_access`` call.

The tool's handler is a thin call to this. Nothing is confirmed here unless the
permission gate recorded an approval for this very call: same session, same
arguments, single use (``state.take_approval``). A call that reached the
tool any other way (a pre-approved server, a harness that approves inside
itself, an approval mode that never asked the hold) finds no approval and is
refused, with no identity in the refusal.

With an approval, the host setup is read once more and must still resolve to
the identity the call was held or let through for. Only then is the identity
marked confirmed until this gateway stops, for every chat when a person said yes
and for this session alone when its mode did (``Approval.by``), and only then does
the agent learn the account and the role.

The hold (``hold.first_use``) holds each call for an identity no person confirmed: a
person, or the session's Trust or YOLO, answers it, and the record names the mode
(``confirmed_by``). For an identity a person already confirmed it lets the call
through, so any rung of the asking chat may approve it, and the record names the
session the person's yes was given in (``confirmed_in``).
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from kiro_crew.aws_vend import ACCESS_TOOL, helper, resolve, state
from kiro_crew.aws_vend.handout import SHARED_PROCESS, audit, identity_resources
from kiro_crew.aws_vend.identity import profile_label

OPERATION = "aws_access"

NO_APPROVAL = (
    "this call was not approved through Kiro Crew's permission gate, so nothing "
    "was confirmed. Where tool calls run without reaching that gate, Kiro Crew "
    "gives no AWS access."
)
NO_HANDOUT = (
    "this chat has no AWS hand-out from Kiro Crew, so Kiro Crew gives it no AWS "
    "access. Use the AWS setup this chat can already reach, if it has one."
)


def _refuse(session_key: str, resources: str, reason: str, code: str) -> dict[str, Any]:
    audit("denied", session_key, resources, code, OPERATION)
    return {"ok": False, "reason": reason, "code": code}


def _session_host(approval: state.Approval) -> Any:
    """The process driver the approving session runs on, or ``None`` when it is gone."""
    owner = approval.owner() if approval.owner is not None else None
    if owner is None:
        return None
    return getattr(owner, "_runtime", None) or owner


def confirmed_text(approval: state.Approval, config_path: str) -> str:
    """What the agent is told after a yes: names and a command prefix, no secret.

    A mode's yes (``approval.by``) is worded as the mode's, and covers this chat alone.
    """
    from kiro_crew.cloud.aws import _in_agent_session, run_aws

    region = ""
    try:
        if not _in_agent_session():
            rc, out, _ = run_aws(["configure", "get", "region"], approval.profile, "")
            if rc == 0 and re.fullmatch(r"[a-z0-9-]{1,32}", out.strip()):
                region = out.strip()
    except Exception:  # noqa: BLE001 -- a missing region must not undo the yes
        pass
    key = approval.key
    prefix = helper.command_prefix(config_path, approval.profile, region)
    who = {"yolo": "This chat's YOLO", "trust": "This chat's Trust"}.get(approval.by, "A person")
    covers = "this chat" if approval.by else "every chat"
    return (
        f"{who} confirmed this AWS account and role: account {key.account}, "
        f"{key.label}, partition {key.partition} ({profile_label(approval.profile)}).\n"
        "Put this in front of each aws command or SDK script you run in this chat:\n"
        f"  {prefix}\n"
        f"For example: {prefix} aws sts get-caller-identity\n"
        "Credentials are handed out per command and are never shown. Do not run the "
        "hand-out helper yourself or print credentials. Run the commands from this "
        "chat's own shell: a process started detached from it gets no hand-out. "
        f"The yes covers {covers} until Kiro Crew restarts. The prefix is this "
        f"chat's own: another chat calls {ACCESS_TOOL} for its own."
    )


async def answer(session_key: str, args: Any) -> dict[str, Any]:
    """Answer one tool call for *session_key* (already attested by the route)."""
    from kiro_crew.security import redact

    normal = state.normalized_args(args)
    if not session_key or normal is None:
        return _refuse(session_key, "-", "the arguments are not valid.", "bad_arguments")
    where = f"profile={normal['profile'] or '-'}"
    approval = state.take_approval(session_key, normal)
    if approval is None:
        ask = state.unresolved(normal)
        # On a host that is not served KAS runs the call unasked (``acp.kas_aws_ask``),
        # so the hold may never have seen it.
        if (ask is not None and not ask.served) or (
            ask is None and not await asyncio.to_thread(resolve.host_is_served)
        ):
            reason = f"{resolve.NOT_SERVED} {resolve.NOT_SERVED_STEP}"
            return _refuse(session_key, where, reason, "not_served")
        if ask is not None:
            return _refuse(
                session_key,
                where,
                f"{profile_label(normal['profile'])} did not resolve on this host"
                + (f" ({redact(ask.detail)[:300]})" if ask.detail else "")
                + f". {resolve.OWNER_STEP}",
                "not_resolved",
            )
        return _refuse(session_key, where, NO_APPROVAL, "no_approval")
    resources = identity_resources(approval.key, approval.profile)
    host = _session_host(approval)
    config_path = state.config_path_for(host) if host is not None else ""
    if not config_path:
        return _refuse(session_key, resources, NO_HANDOUT, "no_handout")
    if state.chat_shared(host):
        # Nothing is confirmed that could never be handed out.
        return _refuse(session_key, resources, SHARED_PROCESS, "shared_process")
    now = await resolve.identity(approval.profile)
    if now.key != approval.key:
        return _refuse(
            session_key,
            resources,
            f"the host setup for {profile_label(approval.profile)} changed after this "
            f"call was approved, so nothing was confirmed. Call {ACCESS_TOOL} again.",
            "identity_changed",
        )
    earlier = state.confirm(approval.key, session_key, approval.by)
    state.note_session(host, session_key)
    if earlier:
        resources += f" confirmed_in={earlier}"
    elif approval.by:
        resources += f" confirmed_by={approval.by}"
    audit("ok", session_key, resources, operation=OPERATION)
    return {"ok": True, "text": await asyncio.to_thread(confirmed_text, approval, config_path)}
