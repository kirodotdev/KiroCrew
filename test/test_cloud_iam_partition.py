"""The EC2 lane's IAM documents and template follow the launch Region's partition.

A China (``aws-cn``) or GovCloud (``aws-us-gov``) account refuses an ``arn:aws:``
resource, so ``CreatePolicy`` failed with MalformedPolicyDocument before any stack
existed. ``aws`` Regions keep the documents they had.
"""

from __future__ import annotations

import json
import re

import pytest
import yaml
from yaml_helpers import load_with

from kiro_crew.cloud import ec2, iam, source
from kiro_crew.validation import ValidationError

_ACCOUNT = "123456789012"
_KEY = "1234abcd-12ab-34cd-56ef-1234567890ab"


@pytest.mark.parametrize(
    ("region", "partition"),
    [
        ("cn-north-1", "aws-cn"),
        ("cn-northwest-1", "aws-cn"),
        ("us-gov-west-1", "aws-us-gov"),
        ("us-east-1", "aws"),
        ("eu-west-1", "aws"),
        ("", "aws"),
    ],
)
def test_the_partition_comes_from_the_region(region: str, partition: str) -> None:
    assert iam.partition_for_region(region) == partition


def test_aws_leaves_a_document_as_it_is() -> None:
    doc = iam.boundary_policy_document(_ACCOUNT)
    assert iam.in_partition(doc, "aws") is doc
    assert iam.boundary_policy_document(_ACCOUNT, "aws") == doc


def test_only_a_leading_arn_aws_prefix_moves() -> None:
    value = {
        "Resource": ["arn:aws:s3:::b/*", "*"],
        "Condition": {"StringEquals": {"aws:ResourceTag/k": "arn:aws:x"}},
        "Note": "see arn:aws:iam",
    }
    moved = iam.in_partition(value, "aws-cn")
    assert moved == {
        "Resource": ["arn:aws-cn:s3:::b/*", "*"],
        "Condition": {"StringEquals": {"aws:ResourceTag/k": "arn:aws-cn:x"}},
        "Note": "see arn:aws:iam",
    }
    assert iam.in_partition(moved, "aws-cn") == moved


@pytest.mark.parametrize("partition", ["aws-cn", "aws-us-gov"])
def test_every_boundary_names_the_partition(partition: str) -> None:
    for doc in (
        iam.boundary_policy_document(_ACCOUNT, partition),
        iam.kms_boundary_policy_document(_ACCOUNT, partition),
    ):
        text = json.dumps(doc)
        assert "arn:aws:" not in text
        assert f"arn:{partition}:" in text
    source_read = iam.boundary_policy_document(_ACCOUNT, partition)["Statement"]
    assert f"arn:{partition}:s3:::kirocrew-src-{_ACCOUNT}-*/*" in json.dumps(source_read)
    for arn in (
        iam.boundary_arn(_ACCOUNT, partition),
        iam.kms_boundary_arn(_ACCOUNT, partition),
        iam.crew_boundary_arn(_ACCOUNT, partition),
        iam.crew_exec_boundary_arn(_ACCOUNT, partition),
    ):
        assert arn.startswith(f"arn:{partition}:iam::{_ACCOUNT}:policy/kirocrew-")


@pytest.mark.parametrize("partition", ["aws-cn", "aws-us-gov"])
def test_the_launcher_policy_fits_iams_cap_outside_aws(partition: str) -> None:
    doc = iam.policy_document(partition)
    text = json.dumps(doc)
    assert "arn:aws:" not in text
    assert len(json.dumps(doc, separators=(",", ":"))) <= iam.MANAGED_POLICY_MAX_CHARS
    assert json.loads(iam.policy_json(partition)) == doc


@pytest.mark.parametrize("partition", ["aws-cn", "aws-us-gov"])
def test_a_boundary_is_created_in_the_launch_regions_partition(
    monkeypatch: pytest.MonkeyPatch, partition: str
) -> None:
    region = "cn-northwest-1" if partition == "aws-cn" else "us-gov-west-1"
    seen: list[dict] = []
    monkeypatch.setattr(source, "_require_account", lambda profile, region: _ACCOUNT)

    def ensure(**kwargs: object) -> str:
        seen.append(kwargs)
        return str(kwargs["arn"])

    monkeypatch.setattr(source, "_ensure_boundary", ensure)
    arn = source.ensure_instance_boundary("p", region)
    assert arn == f"arn:{partition}:iam::{_ACCOUNT}:policy/{iam.BOUNDARY_NAME}"
    assert seen[0]["expected"] == iam.boundary_policy_document(_ACCOUNT, partition)
    assert "arn:aws:" not in json.dumps(seen[0]["expected"])


@pytest.mark.parametrize(
    ("region", "partition"),
    [("us-east-1", "aws"), ("cn-northwest-1", "aws-cn"), ("us-gov-west-1", "aws-us-gov")],
)
def test_a_kms_key_in_the_regions_partition_passes(region: str, partition: str) -> None:
    arn = f"arn:{partition}:kms:{region}:{_ACCOUNT}:key/{_KEY}"
    assert ec2.validate_ssm_kms_key_arn(arn, region) == arn
    assert ec2.validate_ssm_kms_key_arn(f" {arn}\u200b", region) == arn


@pytest.mark.parametrize(
    ("region", "arn"),
    [
        ("us-east-1", f"arn:aws-cn:kms:cn-northwest-1:{_ACCOUNT}:key/{_KEY}"),
        ("", f"arn:aws-us-gov:kms:us-gov-west-1:{_ACCOUNT}:key/{_KEY}"),
        ("cn-northwest-1", f"arn:aws:kms:us-east-1:{_ACCOUNT}:key/{_KEY}"),
        ("cn-northwest-1", f"arn:aws-us-gov:kms:us-gov-west-1:{_ACCOUNT}:key/{_KEY}"),
        ("cn-northwest-1", f"arn:aws-cn:kms:cn-northwest-1:{_ACCOUNT}:alias/mine"),
        ("cn-northwest-1", f"arn:aws-cn:kms:cn-northwest-1:{_ACCOUNT}:key/*"),
    ],
)
def test_a_kms_value_from_another_partition_or_not_one_key_is_refused(
    region: str, arn: str
) -> None:
    with pytest.raises(ValidationError):
        ec2.validate_ssm_kms_key_arn(arn, region)


def _allowed_pattern(param: str) -> re.Pattern[str]:
    class _Loader(yaml.SafeLoader):
        pass

    _Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    doc = load_with(_Loader, ec2.load_template())
    return re.compile(doc["Parameters"][param]["AllowedPattern"])


@pytest.mark.parametrize("partition", ["aws", "aws-cn", "aws-us-gov"])
def test_the_template_takes_each_partitions_arns(partition: str) -> None:
    assert _allowed_pattern("PermissionsBoundaryArn").fullmatch(
        iam.boundary_arn(_ACCOUNT, partition)
    )
    assert _allowed_pattern("SsmKmsKeyArn").fullmatch(
        f"arn:{partition}:kms:us-gov-west-1:{_ACCOUNT}:key/{_KEY}"
    )
    assert _allowed_pattern("ExtraManagedPolicyArns").fullmatch(
        f"arn:{partition}:iam::{_ACCOUNT}:policy/A,arn:{partition}:iam::aws:policy/B"
    )


def test_the_template_refuses_a_partition_that_is_not_one_of_the_three() -> None:
    other = f"arn:aws-xx:iam::{_ACCOUNT}:policy/{iam.BOUNDARY_NAME}"
    assert not _allowed_pattern("PermissionsBoundaryArn").fullmatch(other)
    assert not _allowed_pattern("ExtraManagedPolicyArns").fullmatch(other)


def test_the_template_builds_its_own_arns_from_the_stack_partition() -> None:
    text = ec2.load_template()
    assert '!Sub "arn:aws:' not in text
    assert "- - arn:aws:" not in text
    assert text.count("arn:${AWS::Partition}:") == 3
    assert "arn:${AWS::Partition}:s3:::${SourceBucket}/${SourceKey}" not in text


def test_a_denial_on_a_china_arn_names_the_action_the_policy_grants() -> None:
    aws_denial = (
        "An error occurred (AccessDenied) when calling the CreateStack operation: "
        f"User: arn:aws:iam::{_ACCOUNT}:user/u is not authorized to perform: "
        "cloudformation:CreateStack on resource: "
        f"arn:aws:cloudformation:us-east-1:{_ACCOUNT}:stack/kirocrew-t/x"
    )
    granted = iam.grantable_action(aws_denial)
    assert granted == "cloudformation:CreateStack"
    cn_denial = aws_denial.replace("arn:aws:", "arn:aws-cn:").replace("us-east-1", "cn-north-1")
    assert iam.grantable_action(cn_denial) == granted
    iso_denial = aws_denial.replace("arn:aws:", "arn:aws-iso:")
    assert iam.grantable_action(iso_denial) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "partition"), [("", "aws"), ("?region=cn-northwest-1", "aws-cn")]
)
async def test_the_dashboard_policy_route_follows_the_region(
    monkeypatch: pytest.MonkeyPatch, query: str, partition: str
) -> None:
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard import handlers_cloud as hc

    monkeypatch.setattr(hc, "_guard", lambda request, op: None)
    monkeypatch.setattr(hc, "_audit", lambda *a, **k: None)
    resp = await hc.api_cloud_iam_policy(
        make_mocked_request("GET", "/api/cloud/iam-policy" + query)
    )
    body = json.loads(resp.body)
    assert json.loads(body["policy"]) == iam.policy_document(partition)


@pytest.mark.parametrize(
    "region", ["us-gov-west-1", "us-gov-east-1", "us-east-1", "cn-northwest-1", "us-gov-1"]
)
def test_every_partitions_regions_pass_the_region_check(region: str) -> None:
    assert ec2.validate_region(region) == region


@pytest.mark.parametrize("region", ["us-gov-", "us-gov-west", "us-gov-west-1;x", "gov-west-1"])
def test_a_malformed_govcloud_region_is_still_refused(region: str) -> None:
    with pytest.raises(ValidationError):
        ec2.validate_region(region)


def test_a_govcloud_stack_id_is_read_in_its_region() -> None:
    uuid = "1234abcd-12ab-34cd-56ef-1234567890ab"
    stack = f"arn:aws-us-gov:cloudformation:us-gov-west-1:{_ACCOUNT}:stack/kirocrew-t1/{uuid}"
    assert ec2.validate_stack_id(stack, "t1", "us-gov-west-1") == stack
    with pytest.raises(ValidationError):
        ec2.validate_stack_id(stack, "t1", "us-west-1")
    plain = f"arn:aws:cloudformation:us-west-1:{_ACCOUNT}:stack/kirocrew-t1/{uuid}"
    with pytest.raises(ValidationError):
        ec2.validate_stack_id(plain, "t1", "us-gov-west-1")
