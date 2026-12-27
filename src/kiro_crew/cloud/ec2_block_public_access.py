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
"""

from __future__ import annotations

import logging
from typing import Any, Iterable

from kiro_crew.cloud import aws

logger = logging.getLogger(__name__)

#: The ``action`` of the refusal: the read that shows the setting to change.
ACTION = "ec2:DescribeVpcBlockPublicAccessOptions"

_BLOCKING = frozenset({"block-ingress", "block-bidirectional"})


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
