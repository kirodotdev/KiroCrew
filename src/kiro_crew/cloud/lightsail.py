"""The Amazon Lightsail calls the Lightsail lane makes, through the ``aws`` CLI.

Each function is one call (or one read the caller loops on), so the engine
(``cloud/lightsail_engine.py``) reads as the order of its calls. Every call goes through
``call`` (``aws.checked_json`` by default, read when the call is made); the engine's tests
pass a recorder.

What the lane never calls, so it can never leave a billed leftover behind: no static IP,
no snapshot, no key pair, no add-on, and no stop (a stopped Lightsail instance bills like a
running one).
"""

from __future__ import annotations

import os
import re
from typing import Any, Callable, Optional

from kiro_crew.cloud.aws import AWSError, service_error_code

Call = Callable[..., Any]

#: The one blueprint the lane launches: its agent and ``dnf`` are what the user data and
#: the install script are written for, and its default user is ``ec2-user``, the user
#: ``ssm.run_command`` runs as.
BLUEPRINT_ID = "amazon_linux_2023"
#: The user a pod host runs everything as.
RUN_AS = "ec2-user"
#: Lightsail's resource-name rule (``\w[\w\-]*\w``); a launch tag (``kc-...``) fits it.
_NAME_RE = re.compile(r"^\w[\w\-]*\w\Z")

MANAGED_TAG = "key=kirocrew:managed,value=true"


def _call(call: Optional[Call]) -> Call:
    if call is not None:
        return call
    from kiro_crew.cloud import aws

    return aws.checked_json


def instance_name(tag: str) -> str:
    """The Lightsail instance name of the launch *tag*; refuses one Lightsail would."""
    if not _NAME_RE.match(tag or ""):
        raise ValueError(f"{tag!r} is not a Lightsail instance name")
    return tag


#: A Region Lightsail is offered in, asked for the Region list when the job's own Region
#: has no Lightsail endpoint to answer.
REGIONS_HOME = "us-east-1"


def _regions(region: str, profile: str, call: Optional[Call]) -> list:
    data = _call(call)(
        ["lightsail", "get-regions", "--include-availability-zones"],
        profile,
        region,
        action="lightsail:GetRegions",
    )
    return list(data.get("regions") or []) if isinstance(data, dict) else []


def available_zones(region: str, *, profile: str, call: Optional[Call] = None) -> list[str]:
    """The zones of *region* Lightsail answers ``available`` for, in its order; ``[]`` when
    Lightsail does not offer the Region.

    A Region without Lightsail has no endpoint, so its own call fails. The list is then read
    from :data:`REGIONS_HOME`: ``[]`` when it does not name *region*, else the first error.
    """
    try:
        rows = _regions(region, profile, call)
    except AWSError:
        if region == REGIONS_HOME:
            raise
        try:
            listed = _regions(REGIONS_HOME, profile, call)
        except AWSError:
            listed = None
        if listed is None or any(isinstance(r, dict) and r.get("name") == region for r in listed):
            raise
        return []
    for row in rows:
        if isinstance(row, dict) and row.get("name") == region:
            zones = row.get("availabilityZones") or []
            return [
                str(z["zoneName"])
                for z in zones
                if isinstance(z, dict) and z.get("zoneName") and z.get("state") == "available"
            ]
    return []


def bundle_active(
    bundle_id: str, *, profile: str, region: str, call: Optional[Call] = None
) -> bool:
    """Whether *bundle_id* is an active Linux bundle in *region*."""
    data = _call(call)(["lightsail", "get-bundles"], profile, region, action="lightsail:GetBundles")
    for row in (data.get("bundles") or []) if isinstance(data, dict) else []:
        if isinstance(row, dict) and row.get("bundleId") == bundle_id:
            return row.get("isActive") is True and "LINUX_UNIX" in (
                row.get("supportedPlatforms") or []
            )
    return False


def blueprint_active(*, profile: str, region: str, call: Optional[Call] = None) -> bool:
    """Whether :data:`BLUEPRINT_ID` is active in *region*."""
    data = _call(call)(
        ["lightsail", "get-blueprints"], profile, region, action="lightsail:GetBlueprints"
    )
    for row in (data.get("blueprints") or []) if isinstance(data, dict) else []:
        if isinstance(row, dict) and row.get("blueprintId") == BLUEPRINT_ID:
            return row.get("isActive") is True
    return False


def create_instance(
    *,
    name: str,
    zone: str,
    bundle_id: str,
    user_data_path: str,
    tag: str,
    profile: str,
    region: str,
    call: Optional[Call] = None,
) -> None:
    """Create one IPv4-only instance with the user data in *user_data_path*.

    The user data goes in by FILE, never as an argument: it carries a one-time activation
    code, and an argument is in this process's argv for as long as the call runs. The file
    sits in a directory every agent sandbox masks, so the CLI child is granted that one
    directory (``visible_dirs``).
    """
    _call(call)(
        [
            "lightsail",
            "create-instances",
            "--instance-names",
            instance_name(name),
            "--availability-zone",
            zone,
            "--blueprint-id",
            BLUEPRINT_ID,
            "--bundle-id",
            bundle_id,
            "--ip-address-type",
            "ipv4",
            "--user-data",
            f"file://{user_data_path}",
            "--tags",
            MANAGED_TAG,
            f"key=kirocrew:launch,value={tag}",
        ],
        profile,
        region,
        action="lightsail:CreateInstances",
        visible_dirs=(os.path.dirname(user_data_path),),
    )


def close_public_ports(
    name: str, *, profile: str, region: str, call: Optional[Call] = None
) -> None:
    """Replace every firewall rule of *name* with none, IPv4 and IPv6 alike."""
    _call(call)(
        [
            "lightsail",
            "put-instance-public-ports",
            "--instance-name",
            instance_name(name),
            "--port-infos",
            "[]",
        ],
        profile,
        region,
        action="lightsail:PutInstancePublicPorts",
    )


def get_instance(
    name: str, *, profile: str, region: str, call: Optional[Call] = None
) -> Optional[dict[str, Any]]:
    """The instance *name*, or ``None`` when Lightsail answers that it does not exist."""
    try:
        data = _call(call)(
            ["lightsail", "get-instance", "--instance-name", instance_name(name)],
            profile,
            region,
            action="lightsail:GetInstance",
        )
    except AWSError as exc:
        if service_error_code(exc.stderr or "") == "NotFoundException":
            return None
        raise
    instance = data.get("instance") if isinstance(data, dict) else None
    if not isinstance(instance, dict):
        raise AWSError("Lightsail did not return the requested instance or a not-found error")
    return instance


def instance_state(name: str, *, profile: str, region: str, call: Optional[Call] = None) -> str:
    """The instance's state name (``pending``, ``running``, ...), ``""`` when unreadable."""
    data = _call(call)(
        ["lightsail", "get-instance-state", "--instance-name", instance_name(name)],
        profile,
        region,
        action="lightsail:GetInstanceState",
    )
    state = data.get("state") if isinstance(data, dict) else None
    return str(state.get("name", "")) if isinstance(state, dict) else ""


def ec2_instance_id(instance: dict[str, Any]) -> str:
    """The EC2 instance id behind a Lightsail instance, from its support code; ``""``.

    The support code reads ``<number>/i-...``. Only a principal allowed
    ``lightsail:GetInstance`` in the account can read it, which is what makes it a check
    of the host's identity (the host reads its own id from the instance metadata service).
    """
    code = str(instance.get("supportCode") or "")
    _, _, tail = code.rpartition("/")
    return tail if re.fullmatch(r"i-[0-9a-f]{8,17}", tail) else ""


def carries_tag(instance: dict[str, Any], key: str, value: str) -> bool:
    for tag in instance.get("tags") or []:
        if isinstance(tag, dict) and tag.get("key") == key and tag.get("value") == value:
            return True
    return False


def delete_instance(name: str, *, profile: str, region: str, call: Optional[Call] = None) -> bool:
    """Ask Lightsail to delete *name*; ``False`` when it is already gone."""
    try:
        _call(call)(
            [
                "lightsail",
                "delete-instance",
                "--instance-name",
                instance_name(name),
                "--force-delete-add-ons",
            ],
            profile,
            region,
            action="lightsail:DeleteInstance",
        )
    except AWSError as exc:
        if service_error_code(exc.stderr or "") == "NotFoundException":
            return False
        raise
    return True


def port_infos(instance: dict[str, Any]) -> list[dict[str, Any]]:
    """The instance's open ports as ``get-instance`` shows them (``networking.ports``)."""
    networking = instance.get("networking")
    ports = networking.get("ports") if isinstance(networking, dict) else None
    return [p for p in ports or [] if isinstance(p, dict)]


__all__ = [
    "BLUEPRINT_ID",
    "REGIONS_HOME",
    "RUN_AS",
    "available_zones",
    "blueprint_active",
    "bundle_active",
    "carries_tag",
    "close_public_ports",
    "create_instance",
    "delete_instance",
    "ec2_instance_id",
    "get_instance",
    "instance_name",
    "instance_state",
    "port_infos",
]
