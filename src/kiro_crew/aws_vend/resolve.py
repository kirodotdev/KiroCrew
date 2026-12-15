"""Resolving the owner's host setup, in the gateway and nowhere else.

Two calls, both through the one ``aws`` chokepoint (``cloud.aws.run_aws``), where
a profile, SSO, a ``credential_process`` and ``ada`` work as in the owner's
terminal:

* :func:`identity` reads which account and role a profile resolves to
  (``sts:GetCallerIdentity``, free and read-only), with no cache: what a person
  confirms and what is handed out are compared on a fresh reading each time.
* :func:`credentials` reads the credential itself. Its output is the secret, so
  it is never logged, never kept and never put in an exception; a credential
  with no end time (a static key) is refused.

Neither runs in an agent's process: the chokepoint refuses the credential read
there, and :func:`credentials` refuses first.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any

from kiro_crew.aws_vend.identity import IdentityKey, key_from, profile_label

logger = logging.getLogger(__name__)

#: The one line an owner needs when the host setup has nothing usable.
OWNER_STEP = (
    "The owner signs in on this host the usual way in a terminal (for example "
    "with ada, SSO or `aws login`, as the default or under a profile name), and then "
    "you ask again."
)
_EXPORT_ARGS = ["configure", "export-credentials", "--format", "process"]
_EXPORT_TIMEOUT_SECS = 60
#: The fields of the ``credential_process`` answer the SDK reads.
_REQUIRED = ("AccessKeyId", "SecretAccessKey")


@dataclass(frozen=True)
class Resolved:
    """An identity reading: the key, or why there is none (already redacted)."""

    key: IdentityKey | None
    detail: str = ""
    #: ``False`` on a host this route is not approved for: no sign-in changes it.
    served: bool = True


#: Why nothing resolves on a host this route is not approved for. The agent reads
#: it in the tool's refusal; no card shows it, because such a host holds no call
#: (``hold.first_use``). No sign-in on the host changes it. It covers both ways a
#: host is not served: its policy rules the route out, or its posture could not be read.
NOT_SERVED = (
    "Kiro Crew does not hand out AWS credentials on this host; its policy does not "
    "allow it, or could not be read. The host may reach AWS another way that its "
    "administrator set up."
)
#: The agent's next step after :data:`NOT_SERVED`. It names no route: which one a
#: host has is the person's to say.
NOT_SERVED_STEP = (
    "Tell the person which command you ran and what this said, and ask which way this host uses."
)


def host_is_served() -> bool:
    """Whether this host's gateway can resolve the owner's setup for a hand-out.

    Not on a governed host, and not where a governance floor raises the sandbox
    tier: the floor confines the gateway's own ``aws`` runs like a session's, and
    whether a hand-out sits under the governance ceiling is not ruled. An answer
    that cannot be read is no.
    """
    try:
        from kiro_crew.platform.context import current_context
        from kiro_crew.sandbox_tiers import effective_sandbox_mode

        if getattr(current_context(), "governance", None) is not None:
            return False
        return effective_sandbox_mode("standard") == "standard"
    except Exception:  # noqa: BLE001 -- an unreadable posture is not served
        return False


async def identity(profile: str) -> Resolved:
    """Which identity *profile* (``""`` for the default setup) resolves to right now."""
    from kiro_crew import aws_consent

    if not await asyncio.to_thread(host_is_served):
        return Resolved(None, NOT_SERVED, served=False)
    try:
        probe = await aws_consent.probe_identity(profile, "", use_cache=False)
    except Exception as exc:  # noqa: BLE001 -- an unreadable identity is no identity
        logger.info("aws hand-out: identity probe failed: %s", type(exc).__name__)
        return Resolved(None, "The AWS identity could not be read.")
    if not probe.ok:
        return Resolved(None, probe.detail or "Credentials did not resolve.")
    key = key_from(probe.account, probe.arn)
    if key is None:
        return Resolved(None, "The AWS identity has a shape Kiro Crew does not know.")
    return Resolved(key)


class Refused(Exception):
    """The credential was not read, or may not be handed out. Carries no output."""


def _read(profile: str) -> tuple[int, str, str]:
    from kiro_crew.cloud import aws as cloud_aws

    if cloud_aws._in_agent_session():
        raise Refused("credentials are resolved by the gateway, never in an agent's process")
    return cloud_aws.run_aws(list(_EXPORT_ARGS), profile, "", timeout=_EXPORT_TIMEOUT_SECS)


async def credentials(profile: str) -> dict[str, Any]:
    """The ``credential_process`` answer for *profile*, or :class:`Refused`.

    The returned mapping is the secret. The caller writes it to the helper's
    connection and drops it. Nothing in here logs it: every failure is reported
    by a fixed sentence, plus the provider's first error line after redaction.
    """
    from kiro_crew.aws_consent import _redacted

    where = profile_label(profile)
    try:
        rc, out, err = await asyncio.to_thread(_read, profile)
    except Refused:
        raise
    except Exception as exc:  # noqa: BLE001 -- the chokepoint's refusal, or no sandbox
        logger.info("aws hand-out: the AWS CLI export could not run: %s", type(exc).__name__)
        raise Refused(f"Kiro Crew could not run the AWS CLI for {where}.") from None
    if rc != 0:
        reason = _redacted(err)
        del out
        raise Refused(
            f"Credentials for {where} did not resolve on the host"
            + (f" ({reason})" if reason else "")
            + f". {OWNER_STEP}"
        )
    try:
        answer = json.loads(out)
    except ValueError:
        answer = None
    finally:
        del out
    if not isinstance(answer, dict) or not all(
        isinstance(answer.get(name), str) and answer.get(name) for name in _REQUIRED
    ):
        raise Refused(f"The AWS CLI returned no usable credential for {where}. {OWNER_STEP}")
    if not isinstance(answer.get("Expiration"), str) or not answer["Expiration"]:
        raise Refused(
            f"The host setup for {where} is a long-lived key with no end time, which "
            "Kiro Crew does not hand out. The owner sets up a sign-in that expires "
            "(for example SSO or ada), and then you ask again."
        )
    return {
        "Version": 1,
        "AccessKeyId": answer["AccessKeyId"],
        "SecretAccessKey": answer["SecretAccessKey"],
        "SessionToken": answer.get("SessionToken") or "",
        "Expiration": answer["Expiration"],
    }
