"""The EC2 instance security group must allow IPv6 egress as well as IPv4.

On a dual-stack subnet the engine download host resolves to AAAA records and the
OS prefers IPv6. With only a ``0.0.0.0/0`` egress rule the SYN is dropped and
``kirocrew kas install`` hangs (issue 47931).
"""

from __future__ import annotations

import re
from pathlib import Path

from kiro_crew.cloud import ec2


def _instance_sg_egress() -> str:
    text = (Path(ec2.__file__).parent / "templates" / "kirocrew-ec2.yaml").read_text(
        encoding="utf-8"
    )
    block = text.split("  InstanceSecurityGroup:\n", 1)[1].split("      Tags:", 1)[0]
    return block.split("SecurityGroupEgress:", 1)[1]


def test_instance_security_group_allows_ipv4_and_ipv6_egress():
    egress = _instance_sg_egress()
    assert re.search(r"CidrIp:\s*0\.0\.0\.0/0", egress)
    assert re.search(r'CidrIpv6:\s*"?::/0"?', egress)
