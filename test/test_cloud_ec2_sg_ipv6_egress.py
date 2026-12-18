"""The EC2 crew's box gets out on a dual-stack subnet, and nothing gets in.

A declared ``SecurityGroupEgress`` replaces the group's default rules, so an
address family it leaves out is blocked. On a dual-stack subnet the OS tries
IPv6 first, and the engine download then hangs with no IPv6 egress, or with no
IPv6 route in the subnet: the launcher checks only the IPv4 one, so the box
sorts IPv4 first.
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


def test_bootstrap_sorts_ipv4_first_before_its_first_download_and_appends_once():
    text = ec2.load_template()
    guard = "grep -qs '^precedence ::ffff:0:0/96' /etc/gai.conf"
    append = "|| echo 'precedence ::ffff:0:0/96  100' >> /etc/gai.conf"
    assert text.count(append) == 1
    assert text.index(guard) < text.index(append) < text.index("dnf install -y")
