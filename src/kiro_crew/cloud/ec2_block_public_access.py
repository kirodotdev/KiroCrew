"""Whether VPC Block Public Access cuts off a subnet's internet-gateway traffic.

VPC Block Public Access is an account setting per Region. In ``block-ingress`` or
``block-bidirectional`` mode it drops a host's traffic through an internet gateway,
except in the VPCs and subnets an ``allow-bidirectional`` exclusion names (an
``allow-egress`` exclusion lets traffic out only through a NAT gateway or an
egress-only internet gateway). A host in an internet-gateway subnet then gets a public
address but reaches neither the internet nor SSM through the internet gateway, and the
launch waits for its WaitCondition until it times out.

EC2 reports each subnet's own state (``BlockPublicAccessStates`` in
``describe-subnets``) with the exclusions and the owner's setting already applied, so
:func:`blocked_subnets` reads only the rows the lane already has: a subnet whose state
is either blocking mode is blocked. ``ec2.discover_network`` and
``ec2.resolve_explicit_subnet`` raise :func:`refusal` for one. A row with no state (an
``aws`` CLI too old to know the field) counts as not blocked, so the launch chooses as
it did before this check.

A NAT route is cut off too in ``block-bidirectional`` mode: a public NAT gateway's own
traffic leaves through the internet gateway of the gateway's subnet, so unless that
subnet has an exclusion (``allow-egress`` is enough, and then reads ``block-ingress``)
the host behind it has no way out. :func:`cut_off_nat_subnets` reads the gateway's
subnet the same way.
"""

from __future__ import annotations

import logging
from typing import Any, Iterable

from kiro_crew.cloud import aws

logger = logging.getLogger(__name__)

#: The ``action`` of the refusal: the read that shows the setting to change.
ACTION = "ec2:DescribeVpcBlockPublicAccessOptions"

_BLOCKING = frozenset({"block-ingress", "block-bidirectional"})
_BIDIRECTIONAL = "block-bidirectional"


def blocked_subnets(subnets: Iterable[dict[str, Any]]) -> tuple[str, set[str]]:
    """``(mode, ids)``: the ids of *subnets* whose internet-gateway traffic is dropped.

    *subnets* are ``describe-subnets`` rows. ``mode`` is the blocking mode, ``""``
    when no subnet is blocked.
    """
    mode, ids, unknown = "", set(), 0
    for subnet in subnets:
        states = subnet.get("BlockPublicAccessStates")
        found = states.get("InternetGatewayBlockMode") if isinstance(states, dict) else None
        if found is None:
            unknown += 1
        elif found in _BLOCKING:
            mode = str(found)
            ids.add(str(subnet.get("SubnetId", "")))
    if unknown:
        logger.info(
            "EC2 reported no Block Public Access state for %d subnet(s); "
            "choosing a subnet without it",
            unknown,
        )
    return mode, ids


def _mode(subnet: dict[str, Any]) -> str:
    states = subnet.get("BlockPublicAccessStates")
    found = states.get("InternetGatewayBlockMode") if isinstance(states, dict) else None
    return str(found) if found is not None else ""


def cut_off_nat_subnets(
    nat_ids: dict[str, str],
    subnet_rows: Iterable[dict[str, Any]],
    profile: str,
    region: str,
    *,
    whole_vpc: bool = False,
) -> set[str]:
    """The candidate subnets whose NAT gateway ``block-bidirectional`` mode cuts off.

    *nat_ids* maps a candidate subnet to the NAT gateway id its default route names
    (a route to a network interface is not looked up). *subnet_rows* are the
    ``describe-subnets`` rows already read; a gateway subnet missing from them is
    read once more. A route names a NAT gateway of its own VPC, so with *whole_vpc*
    (the rows are every subnet of the VPC) and no row reading ``block-bidirectional``
    nothing more is read. A lookup that fails counts as not cut off, as a row with no
    state does: a participant in a shared VPC cannot describe its NAT gateways.
    """
    gateways = {sid: nid for sid, nid in nat_ids.items() if nid.startswith("nat-")}
    if not gateways:
        return set()
    rows = {str(s.get("SubnetId", "")): s for s in subnet_rows}
    if whole_vpc and not any(_mode(s) == _BIDIRECTIONAL for s in rows.values()):
        return set()
    try:
        data = aws.checked_json(
            ["ec2", "describe-nat-gateways", "--nat-gateway-ids", *sorted(set(gateways.values()))],
            profile,
            region,
            action="ec2:DescribeNatGateways",
        )
        found = data.get("NatGateways", []) if isinstance(data, dict) else []
        home = {str(g.get("NatGatewayId", "")): str(g.get("SubnetId", "")) for g in found}
        missing = sorted({h for h in home.values() if h and h not in rows})
        if missing:
            more = aws.checked_json(
                ["ec2", "describe-subnets", "--subnet-ids", *missing],
                profile,
                region,
                action="ec2:DescribeSubnets",
            )
            for s in more.get("Subnets", []) if isinstance(more, dict) else []:
                rows[str(s.get("SubnetId", ""))] = s
    except aws.AWSError:
        logger.info(
            "cannot look up the NAT gateways' subnets; choosing a subnet without them",
            exc_info=True,
        )
        return set()
    return {
        sid
        for sid, nid in gateways.items()
        if _mode(rows.get(home.get(nid, ""), {})) == _BIDIRECTIONAL
    }


def refusal(region: str, mode: str, where: str) -> aws.AWSError:
    """The error that refuses internet-gateway subnets *mode* blocks, before the stack.

    *where* names what was refused (``"subnet subnet-1"``, or the internet-gateway
    subnets discovery could use). The mode is the subnet's own, so the sentence does
    not assume the Region's: a NAT route helps only when Block Public Access lets the
    NAT gateway out, which in ``block-bidirectional`` mode takes an ``allow-egress``
    exclusion on the gateway's subnet. It says nothing of SSM endpoints in the VPC.
    """
    sentence = (
        f"VPC Block Public Access ({mode}) drops internet-gateway traffic from {where} "
        f"in {region}, so a host there cannot download what it installs or reach SSM "
        "through the internet gateway: give a subnet routed to a NAT gateway that Block "
        "Public Access lets out (the Subnet ID field, or `--subnet`; in "
        "block-bidirectional mode the NAT gateway's subnet needs an allow-egress "
        "exclusion), or add an allow-bidirectional exclusion for the VPC or subnet, "
        "then retry"
    )
    return aws.AWSError(f"{sentence}.", action=ACTION, summary=sentence)
