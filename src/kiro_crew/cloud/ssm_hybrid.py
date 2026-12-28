"""Systems Manager hybrid activations, for lanes whose machines have no instance role.

A machine that is not an EC2 instance (a Lambda MicroVM, a Lightsail instance) joins
Systems Manager by registering its agent with a one-time activation: an id and a code that
together act as a credential. Once registered it is a managed node (``mi-...``), and Run
Command and Session Manager reach it exactly as they reach an EC2 instance. Two lanes do
this; the calls they share live here.

Every call goes through ``call`` (``aws.checked_json`` by default, read when the call is
made), so a lane passes its own module's binding and its tests keep patching that one.

The activation code is a credential: whoever registers first with it gets the node. These
functions never log it, and a caller must never put it in an argument list, a record or an
error text. ``--registration-limit 1`` means one activation enrolls one machine, and the
expiry bounds how long a leaked one is worth anything.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional, Sequence

logger = logging.getLogger(__name__)

#: The tag every launcher-made resource carries (``iam.MANAGED_TAG_KEY``'s value).
MANAGED_TAG = "Key=kirocrew:managed,Value=true"

Call = Callable[..., Any]


@dataclass(frozen=True)
class Activation:
    """One hybrid activation: the id names it, the code proves the holder may use it."""

    activation_id: str
    activation_code: str


def _call(call: Optional[Call]) -> Call:
    if call is not None:
        return call
    from kiro_crew.cloud import aws

    return aws.checked_json


def _endpoint(endpoint_url: str) -> list[str]:
    return ["--endpoint-url", endpoint_url] if endpoint_url else []


def expiry_iso(minutes: int) -> str:
    """An ISO-8601 expiry *minutes* from now, in UTC, as the CLI accepts it."""
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def role_name(value: str) -> str:
    """An IAM role's name, given either its name or its ARN.

    ``arn:aws:iam::<account>:role/some/path/Name`` -> ``Name``. ``iamRole``'s pattern has
    no colon in it, so an ARN is refused with a ValidationException; a role inside a path is
    named by its last segment.
    """
    text = value.strip()
    if text.startswith("arn:"):
        _, _, after = text.partition(":role/")
        text = after or text
    return text.rstrip("/").rsplit("/", 1)[-1]


def create_activation(
    *,
    role: str,
    instance_name: str,
    tag: str,
    expiry_minutes: int,
    profile: str,
    region: str,
    endpoint_url: str = "",
    call: Optional[Call] = None,
    extra_tags: Sequence[str] = (),
) -> Activation:
    """Create one activation that registers at most one node under *role*.

    The activation carries ``kirocrew:managed=true``, ``kirocrew:launch=<tag>`` and each
    ``Key=...,Value=...`` of *extra_tags*, and Systems Manager copies an activation's tags
    onto the node that registers with it.
    """
    data = _call(call)(
        [
            "ssm",
            "create-activation",
            "--default-instance-name",
            instance_name,
            "--iam-role",
            role_name(role),
            "--registration-limit",
            "1",
            "--expiration-date",
            expiry_iso(expiry_minutes),
            # ONE argv element per tag: a second ``Key=`` inside one element is refused
            # client-side as a duplicate member, not read as the next tag.
            "--tags",
            MANAGED_TAG,
            f"Key=kirocrew:launch,Value={tag}",
            *extra_tags,
            *_endpoint(endpoint_url),
        ],
        profile,
        region,
        # ``ssm:CreateActivation`` with tags also needs ``ssm:AddTagsToResource``, which
        # the public permissions reference does not mention. Named so a denial reads.
        action="ssm:CreateActivation",
    )
    if not isinstance(data, dict) or not data.get("ActivationId"):
        from kiro_crew.cloud.aws import AWSError

        raise AWSError("ssm:CreateActivation returned no ActivationId")
    return Activation(
        activation_id=str(data["ActivationId"]),
        activation_code=str(data.get("ActivationCode", "")),
    )


def online_nodes(
    activation_id: str,
    *,
    profile: str,
    region: str,
    filters: Sequence[str] = (),
    endpoint_url: str = "",
    call: Optional[Call] = None,
) -> list[dict[str, Any]]:
    """The nodes registered through *activation_id* that report ``Online``. One read.

    Filtered on the ACTIVATION id, never on a guessed ``mi-`` id: the activation is the
    only thing the caller knew before the machine registered. *filters* adds more
    ``Key=...,Values=...`` filters (all must match). Note the member names: this call's
    filter is ``Key``/``Values``, while ``describe-activations`` takes
    ``FilterKey``/``FilterValues``.
    """
    data = _call(call)(
        [
            "ssm",
            "describe-instance-information",
            "--filters",
            f"Key=ActivationIds,Values={activation_id}",
            *filters,
            *_endpoint(endpoint_url),
        ],
        profile,
        region,
        action="ssm:DescribeInstanceInformation",
    )
    rows = (data.get("InstanceInformationList") or []) if isinstance(data, dict) else []
    return [r for r in rows if isinstance(r, dict) and r.get("PingStatus") == "Online"]


def describe_activation(
    activation_id: str,
    *,
    profile: str = "",
    region: str = "",
    endpoint_url: str = "",
    timeout: int = 60,
    call: Optional[Call] = None,
) -> Optional[dict[str, Any]]:
    """One activation as ``describe-activations`` shows it, or ``None`` when it is gone.

    ``RegistrationsCount`` tells a used activation from an unused one.
    """
    data = _call(call)(
        [
            "ssm",
            "describe-activations",
            # ``FilterKey`` / ``FilterValues``: ``key`` / ``value`` is refused client-side.
            "--filters",
            f"FilterKey=ActivationIds,FilterValues={activation_id}",
            *_endpoint(endpoint_url),
        ],
        profile,
        region,
        action="ssm:DescribeActivations",
        timeout=timeout,
    )
    if not isinstance(data, dict):
        return None
    entries = data.get("ActivationList") or []
    if not entries or not isinstance(entries[0], dict):
        return None
    return entries[0]


def delete_activation(
    activation_id: str, *, profile: str, region: str, call: Optional[Call] = None
) -> bool:
    """Delete one activation, best-effort and logged; return whether it went.

    Best-effort because the caller is usually finishing a failure or a teardown and the
    owner needs that outcome, not this one. Logged because nothing else will say so.
    Deleting an activation stops new registrations through it; a node already registered
    stays a node.
    """
    try:
        _call(call)(
            ["ssm", "delete-activation", "--activation-id", activation_id],
            profile,
            region,
            action="ssm:DeleteActivation",
        )
        return True
    except Exception as exc:  # noqa: BLE001 - see docstring
        logger.error(
            "SSM activation %s was not deleted (%s); it expires on its own and until then it "
            "is a zero-registration orphan counting against the account's limits",
            activation_id,
            exc,
        )
        return False


def deregister_node(mi_id: str, *, profile: str, region: str, call: Optional[Call] = None) -> bool:
    """Deregister one managed node, best-effort and logged; return whether it went.

    A node that outlives its machine stays listed by the account with nothing behind it,
    and once the caller's record is gone the log line is all that names it.
    """
    try:
        _call(call)(
            ["ssm", "deregister-managed-instance", "--instance-id", mi_id],
            profile,
            region,
            action="ssm:DeregisterManagedInstance",
        )
        return True
    except Exception as exc:  # noqa: BLE001 - see docstring
        logger.error(
            "SSM managed node %s was not deregistered (%s); it outlives the machine it named and "
            "the account keeps listing it until someone removes it",
            mi_id,
            exc,
        )
        return False


__all__ = [
    "Activation",
    "create_activation",
    "delete_activation",
    "deregister_node",
    "describe_activation",
    "expiry_iso",
    "online_nodes",
    "role_name",
]
