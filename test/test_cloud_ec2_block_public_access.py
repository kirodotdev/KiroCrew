"""VPC Block Public Access steers the EC2 lane away from internet-gateway subnets.

EC2 reports each subnet's Block Public Access state with its exclusions applied. In
``block-ingress`` or ``block-bidirectional`` an internet-gateway subnet gives a host
that never reaches the internet or SSM, so the lane prefers a NAT subnet and, with
none, refuses before any stack is created. A subnet an exclusion covers reads ``off``
and is picked as before, and a row with no state keeps the earlier choice.
"""

from __future__ import annotations

import logging

import pytest

from kiro_crew.cloud import aws, ec2, sizes

_IGW = {"DestinationCidrBlock": "0.0.0.0/0", "GatewayId": "igw-1"}
_NAT = {"DestinationCidrBlock": "0.0.0.0/0", "NatGatewayId": "nat-1"}
_BOUNDARY = "arn:aws:iam::000000000000:policy/kirocrew-ec2-boundary"


def _subnet(subnet_id: str, zone: str, mode: str | None) -> dict:
    row = {"SubnetId": subnet_id, "VpcId": "vpc-1", "AvailabilityZone": zone}
    if mode is not None:
        row["BlockPublicAccessStates"] = {"InternetGatewayBlockMode": mode}
    return row


def _fake(monkeypatch, *, mode=None, second=None, nat=False, calls=None):
    """Answer the discovery reads for one default VPC with IGW subnets (and a NAT one)."""
    subnets = [
        _subnet("subnet-pub", "us-east-1a", mode),
        _subnet("subnet-pub2", "us-east-1c", mode if second is None else second),
    ]
    tables = [
        {"Routes": [_IGW], "Associations": [{"SubnetId": "subnet-pub"}]},
        {"Routes": [_IGW], "Associations": [{"SubnetId": "subnet-pub2"}]},
    ]
    if nat:
        subnets.append(_subnet("subnet-nat", "us-east-1b", mode))
        tables.append({"Routes": [_NAT], "Associations": [{"SubnetId": "subnet-nat"}]})

    def fake_json(args, profile="", region="", *, action, timeout=aws.DEFAULT_TIMEOUT):
        if calls is not None:
            calls.append(args[1])
        if args[1] == "describe-vpcs":
            return {"Vpcs": [{"VpcId": "vpc-1"}]}
        if args[1] == "describe-subnets":
            if "--subnet-ids" in args:
                return {"Subnets": [s for s in subnets if s["SubnetId"] == args[-1]]}
            return {"Subnets": subnets}
        if args[1] == "describe-route-tables":
            return {"RouteTables": tables}
        return {}

    monkeypatch.setattr(aws, "checked_json", fake_json)


def test_off_keeps_the_internet_gateway_subnet(monkeypatch):
    _fake(monkeypatch, mode="off")
    assert ec2.discover_network("dev", "us-east-1") == ("vpc-1", "subnet-pub", "igw")


@pytest.mark.parametrize("mode", ["block-ingress", "block-bidirectional"])
def test_block_with_only_internet_gateway_subnets_refuses(monkeypatch, mode):
    calls: list = []
    _fake(monkeypatch, mode=mode, calls=calls)
    with pytest.raises(aws.AWSError) as ei:
        ec2.discover_network("dev", "us-east-1")
    err = ei.value
    assert err.action == "ec2:DescribeVpcBlockPublicAccessOptions"
    assert f"VPC Block Public Access ({mode}) drops" in err.summary and "us-east-1" in err.summary
    assert "VPC vpc-1 this launch can use" in err.summary
    assert "allow-bidirectional exclusion" in err.summary and "allow-egress" in err.summary
    assert not err.summary.endswith(".") and str(err).endswith(".")
    # The state comes with the subnet rows: no new AWS call.
    assert sorted(set(calls)) == ["describe-route-tables", "describe-subnets", "describe-vpcs"]


def test_block_refusal_comes_before_any_stack(monkeypatch):
    import kiro_crew.cloud.source as source_mod

    _fake(monkeypatch, mode="block-ingress")
    deleted: list = []
    monkeypatch.setattr(ec2, "find_stack", lambda *a, **k: None)
    monkeypatch.setattr(source_mod, "ensure_instance_boundary", lambda *a, **k: _BOUNDARY)
    monkeypatch.setattr(source_mod, "upload_source", lambda *a, **k: ("b", "t1/k.tar.gz"))
    monkeypatch.setattr(source_mod, "delete_source", lambda tag, *a, **k: deleted.append(tag))
    monkeypatch.setattr(aws, "run_aws", lambda *a, **k: pytest.fail("must not create a stack"))
    with pytest.raises(aws.AWSError) as ei:
        ec2.deploy(tag="t1", tier=sizes.default_tier(), profile="dev", region="us-east-1")
    assert ei.value.action == "ec2:DescribeVpcBlockPublicAccessOptions"
    assert getattr(ei.value, "created_nothing", False) is True
    assert deleted == ["t1"]


def test_block_with_a_nat_subnet_picks_it(monkeypatch):
    _fake(monkeypatch, mode="block-ingress", nat=True)
    assert ec2.discover_network("dev", "us-east-1") == ("vpc-1", "subnet-nat", "nat")


def test_an_excluded_subnet_reads_off_and_is_picked(monkeypatch):
    # EC2 applies an allow-bidirectional exclusion to the subnet's own state.
    _fake(monkeypatch, mode="block-ingress", second="off")
    assert ec2.discover_network("dev", "us-east-1") == ("vpc-1", "subnet-pub2", "igw")


def test_a_row_with_no_state_keeps_the_earlier_choice_and_logs_once(monkeypatch, caplog):
    _fake(monkeypatch, mode=None)
    with caplog.at_level(logging.INFO, logger="kiro_crew.cloud.ec2_block_public_access"):
        assert ec2.discover_network("dev", "us-east-1") == ("vpc-1", "subnet-pub", "igw")
    lines = [r.getMessage() for r in caplog.records if "Block Public Access" in r.getMessage()]
    assert lines == [
        "EC2 reported no Block Public Access state for 2 subnet(s); " "choosing a subnet without it"
    ]


def test_an_explicit_internet_gateway_subnet_is_refused_too(monkeypatch):
    _fake(monkeypatch, mode="block-ingress")
    with pytest.raises(aws.AWSError) as ei:
        ec2.resolve_explicit_subnet("subnet-pub", "dev", "us-east-1")
    assert "traffic from subnet subnet-pub in us-east-1" in ei.value.summary


def test_an_explicit_excluded_subnet_is_kept(monkeypatch):
    _fake(monkeypatch, mode="block-ingress", second="off")
    assert ec2.resolve_explicit_subnet("subnet-pub2", "dev", "us-east-1")[2] == "igw"


def test_an_explicit_nat_subnet_is_kept(monkeypatch):
    _fake(monkeypatch, mode="block-ingress", nat=True)
    assert ec2.resolve_explicit_subnet("subnet-nat", "dev", "us-east-1")[2] == "nat"
