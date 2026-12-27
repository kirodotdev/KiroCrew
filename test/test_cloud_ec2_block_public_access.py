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


def _fake(monkeypatch, *, mode=None, second=None, nat=False, calls=None, default=False):
    """Answer the discovery reads for one default VPC with IGW subnets (and a NAT one).

    The NAT gateway ``nat-1`` lives in ``subnet-pub`` (whose state is *mode*).
    *default* marks the IGW subnets as the VPC's own default subnets.
    """
    subnets = [
        _subnet("subnet-pub", "us-east-1a", mode),
        _subnet("subnet-pub2", "us-east-1c", mode if second is None else second),
    ]
    for row in subnets if default else []:
        row["DefaultForAz"] = True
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
        if args[1] == "describe-nat-gateways":
            return {"NatGateways": [{"NatGatewayId": "nat-1", "SubnetId": "subnet-pub"}]}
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


# A NAT gateway's own traffic leaves through its subnet's internet gateway, so in
# block-bidirectional mode a NAT route is dead unless the gateway's subnet is excluded.


def _nat_fake(monkeypatch, gateway_mode, calls=None):
    # Every subnet reads bidirectional except, maybe, the NAT gateway's own subnet.
    _fake(monkeypatch, mode="block-bidirectional", nat=True, calls=calls)
    real = aws.checked_json

    def fake_json(args, profile="", region="", *, action, timeout=aws.DEFAULT_TIMEOUT):
        out = real(args, profile, region, action=action, timeout=timeout)
        for row in out.get("Subnets", []) if isinstance(out, dict) else []:
            if row["SubnetId"] == "subnet-pub":
                row["BlockPublicAccessStates"] = {"InternetGatewayBlockMode": gateway_mode}
        return out

    monkeypatch.setattr(aws, "checked_json", fake_json)


def test_bidirectional_skips_a_nat_subnet_whose_gateway_is_cut_off(monkeypatch):
    calls: list = []
    _nat_fake(monkeypatch, "block-bidirectional", calls)
    with pytest.raises(aws.AWSError) as ei:
        ec2.discover_network("dev", "us-east-1")
    assert ei.value.action == "ec2:DescribeVpcBlockPublicAccessOptions"
    assert "(block-bidirectional) drops" in ei.value.summary
    assert "NAT and internet-gateway subnets of VPC vpc-1" in ei.value.summary
    assert "describe-nat-gateways" in calls


def test_bidirectional_picks_a_nat_subnet_whose_gateway_subnet_allows_egress(monkeypatch):
    # An allow-egress exclusion on the gateway's subnet makes it read block-ingress.
    _nat_fake(monkeypatch, "block-ingress")
    assert ec2.discover_network("dev", "us-east-1") == ("vpc-1", "subnet-nat", "nat")


def test_block_ingress_reads_no_nat_gateway(monkeypatch):
    calls: list = []
    _fake(monkeypatch, mode="block-ingress", nat=True, calls=calls)
    assert ec2.discover_network("dev", "us-east-1") == ("vpc-1", "subnet-nat", "nat")
    assert "describe-nat-gateways" not in calls


def test_an_explicit_nat_subnet_whose_gateway_is_cut_off_is_refused(monkeypatch):
    _nat_fake(monkeypatch, "block-bidirectional")
    with pytest.raises(aws.AWSError) as ei:
        ec2.resolve_explicit_subnet("subnet-nat", "dev", "us-east-1")
    assert ei.value.action == "ec2:DescribeVpcBlockPublicAccessOptions"
    assert "traffic from subnet subnet-nat's NAT gateway in us-east-1" in ei.value.summary


def test_an_explicit_nat_subnet_whose_gateway_subnet_allows_egress_is_kept(monkeypatch):
    _nat_fake(monkeypatch, "block-ingress")
    assert ec2.resolve_explicit_subnet("subnet-nat", "dev", "us-east-1")[2] == "nat"


@pytest.mark.parametrize("refused", ["describe-nat-gateways", "describe-subnets"])
def test_a_refused_nat_lookup_counts_as_not_cut_off(monkeypatch, refused):
    # A participant in a shared VPC cannot describe the owner's NAT gateway.
    _nat_fake(monkeypatch, "block-bidirectional")
    real = aws.checked_json
    asked: list = []

    def fake_json(args, profile="", region="", *, action, timeout=aws.DEFAULT_TIMEOUT):
        if args[1] == refused and (refused == "describe-nat-gateways" or "--subnet-ids" in args):
            if args[-1] != "subnet-nat":
                asked.append(args[1])
                raise aws.AWSError(f"{action} failed: UnauthorizedOperation", action=action)
        out = real(args, profile, region, action=action, timeout=timeout)
        if args[1] == "describe-nat-gateways":
            # A gateway subnet the rows lack, so its own read is asked for too.
            out = {"NatGateways": [{"NatGatewayId": "nat-1", "SubnetId": "subnet-far"}]}
        return out

    monkeypatch.setattr(aws, "checked_json", fake_json)
    assert ec2.resolve_explicit_subnet("subnet-nat", "dev", "us-east-1")[2] == "nat"
    assert ec2.discover_network("dev", "us-east-1") == ("vpc-1", "subnet-nat", "nat")
    assert asked == [refused, refused]


def test_the_default_vpcs_own_subnet_comes_before_a_nat_subnet(monkeypatch):
    # A NAT subnet someone added to the default VPC is not the owner's choice.
    _fake(monkeypatch, mode="off", nat=True, default=True)
    assert ec2.discover_network("dev", "us-east-1") == ("vpc-1", "subnet-pub", "igw")


def test_a_blocked_default_subnet_gives_way_to_a_nat_subnet(monkeypatch):
    _fake(monkeypatch, mode="block-ingress", nat=True, default=True)
    assert ec2.discover_network("dev", "us-east-1") == ("vpc-1", "subnet-nat", "nat")


def test_a_nat_subnet_comes_first_without_a_default_subnet(monkeypatch):
    _fake(monkeypatch, mode="off", nat=True)
    assert ec2.discover_network("dev", "us-east-1") == ("vpc-1", "subnet-nat", "nat")
