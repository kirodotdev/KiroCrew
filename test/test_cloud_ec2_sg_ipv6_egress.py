"""The EC2 crew's security group lets the box out over IPv4 and IPv6, and nothing in.

A declared ``SecurityGroupEgress`` replaces the group's default rules, so an
address family it leaves out is blocked. On a dual-stack subnet the OS tries
IPv6 first, and the engine download then hangs with no IPv6 egress.
"""

from __future__ import annotations

import yaml
from yaml_helpers import load_with

from kiro_crew.cloud import ec2


class _CfnLoader(yaml.SafeLoader):
    pass


_CfnLoader.add_multi_constructor("!", lambda loader, suffix, node: None)


def test_instance_security_group_allows_all_egress_on_both_families_and_no_ingress():
    template = load_with(_CfnLoader, ec2.load_template())
    group = template["Resources"]["InstanceSecurityGroup"]["Properties"]
    rules = [
        (rule["IpProtocol"], rule.get("CidrIp"), rule.get("CidrIpv6"))
        for rule in group["SecurityGroupEgress"]
    ]
    assert sorted(rules, key=str) == [("-1", "0.0.0.0/0", None), ("-1", None, "::/0")]
    assert "SecurityGroupIngress" not in group
