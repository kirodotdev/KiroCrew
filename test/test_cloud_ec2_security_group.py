"""The EC2 crew's security group lets IPv6 out exactly as it lets IPv4 out.

In a dual-stack subnet the instance gets an IPv6 address, and a download whose
name resolves to IPv6 first stays in SYN-SENT when the group allows no IPv6
egress, so the bootstrap hangs. Inbound stays as it was: no rule on the
group itself and only the optional SSH rule from the user's IPv4 CIDR.
"""

from __future__ import annotations

from typing import Any

import yaml
from yaml_helpers import load_with

from kiro_crew.cloud import ec2


class _Loader(yaml.SafeLoader):
    pass


def _tag(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> tuple[str, Any]:
    if isinstance(node, yaml.ScalarNode):
        return (suffix, loader.construct_scalar(node))
    if isinstance(node, yaml.SequenceNode):
        return (suffix, loader.construct_sequence(node, deep=True))
    return (suffix, loader.construct_mapping(node, deep=True))  # type: ignore[arg-type]


_Loader.add_multi_constructor("!", _tag)


def _resources() -> dict[str, Any]:
    return load_with(_Loader, ec2.load_template())["Resources"]


def _group() -> dict[str, Any]:
    return _resources()["InstanceSecurityGroup"]["Properties"]


def _without_cidr(rule: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in rule.items() if k not in ("CidrIp", "CidrIpv6")}


def test_every_ipv4_egress_rule_has_an_ipv6_twin() -> None:
    egress = _group()["SecurityGroupEgress"]
    v4 = [_without_cidr(r) for r in egress if r.get("CidrIp") == "0.0.0.0/0"]
    v6 = [_without_cidr(r) for r in egress if r.get("CidrIpv6") == "::/0"]
    assert v4, "the instance must still reach the internet over IPv4"
    assert v6 == v4
    assert len(egress) == len(v4) + len(v6)


def test_no_inbound_rule_admits_ipv6() -> None:
    assert "SecurityGroupIngress" not in _group()
    ingress = [
        res for res in _resources().values() if res["Type"] == "AWS::EC2::SecurityGroupIngress"
    ]
    assert ingress, "the optional SSH rule must still parse"
    for res in ingress:
        rule = res["Properties"]
        assert res["Condition"] == "HasSshCidr"
        assert rule["GroupId"] == ("Ref", "InstanceSecurityGroup")
        assert (rule["IpProtocol"], rule["FromPort"], rule["ToPort"]) == ("tcp", 22, 22)
        assert rule["CidrIp"] == ("Ref", "AllowSshCidr")
        assert "CidrIpv6" not in rule
