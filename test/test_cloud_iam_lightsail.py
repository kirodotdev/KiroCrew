"""The Lightsail lane's IAM documents (``cloud/iam_lightsail.py``) and their CLI.

Pinned: the launcher policy fits IAM's cap with room, grants no IAM write and no
``lightsail:TagResource``, gates every mutation on the lane's tag, and carries the same
session Deny as the EC2 policy, built from one tuple; the node role is checked against
the printed documents, whatever order a person wrote them in.
"""

from __future__ import annotations

import argparse
import json
import urllib.parse

import pytest

from kiro_crew import cli_cloud
from kiro_crew.cloud import iam, iam_lightsail


def _statements() -> list[dict]:
    return iam_lightsail.launcher_policy_document()["Statement"]


def _by_sid(sid: str) -> dict:
    return next(s for s in _statements() if s["Sid"] == sid)


def _actions(statement: dict) -> list[str]:
    actions = statement["Action"]
    return [actions] if isinstance(actions, str) else list(actions)


def test_the_launcher_policy_fits_with_room() -> None:
    size = iam_lightsail.policy_chars(iam_lightsail.launcher_policy_document())
    assert size <= iam.MANAGED_POLICY_MAX_CHARS - 2048, size


def test_every_statement_has_a_unique_sid_and_one_resource_form() -> None:
    sids = [s["Sid"] for s in _statements()]
    assert len(sids) == len(set(sids))
    for statement in _statements():
        assert ("Resource" in statement) ^ ("NotResource" in statement), statement["Sid"]
        if statement["Effect"] == "Allow":
            assert "NotResource" not in statement and "NotAction" not in statement


def test_no_iam_write_and_tag_resource_only_on_create_terms() -> None:
    granted = {a for s in _statements() if s["Effect"] == "Allow" for a in _actions(s)}
    iam_actions = {a for a in granted if a.startswith("iam:")}
    assert iam_actions == {
        "iam:GetRole",
        "iam:GetRolePolicy",
        "iam:ListRolePolicies",
        "iam:ListAttachedRolePolicies",
        "iam:PassRole",
    }
    tagging = [s for s in _statements() if "lightsail:TagResource" in _actions(s)]
    assert [(s["Sid"], s["Effect"]) for s in tagging] == [
        ("LightsailTagOnCreate", "Allow"),
        ("DenyTagOfAnExistingInstance", "Deny"),
    ]
    assert tagging[0]["Resource"] == "arn:aws:lightsail:*:*:Instance/*"
    assert tagging[0]["Condition"] == _by_sid("LightsailCreateTagged")["Condition"]
    assert tagging[1]["Resource"] == "arn:aws:lightsail:*:*:Instance/??*"
    assert "Condition" not in tagging[1]
    assert not any(a.endswith("*") for a in granted), "no wildcard action"


def test_every_mutation_is_tag_gated() -> None:
    create = _by_sid("LightsailCreateTagged")
    assert create["Condition"]["StringEquals"] == {"aws:RequestTag/kirocrew:managed": "true"}
    assert create["Condition"]["ForAllValues:StringEquals"]["aws:TagKeys"] == [
        "kirocrew:managed",
        "kirocrew:launch",
    ]
    mutate = _by_sid("LightsailMutateManaged")
    assert mutate["Condition"] == {"StringEquals": {"aws:ResourceTag/kirocrew:managed": "true"}}
    nodes = _by_sid("SsmOnManagedNodes")
    assert nodes["Resource"] == iam_lightsail.MANAGED_INSTANCE_ARN
    assert nodes["Condition"] == {
        "StringEquals": {
            "ssm:resourceTag/kirocrew:managed": "true",
            "ssm:resourceTag/kirocrew:lane": "aws_lightsail",
        }
    }
    activation = _by_sid("SsmActivation")
    assert activation["Condition"]["StringEquals"] == {
        "aws:RequestTag/kirocrew:managed": "true",
        "aws:RequestTag/kirocrew:lane": "aws_lightsail",
    }


def test_pass_role_reaches_systems_manager_only() -> None:
    passing = _by_sid("NodeRolePass")
    assert passing["Resource"] == iam_lightsail.NODE_ROLE_ARN
    assert passing["Condition"] == {"StringEquals": {"iam:PassedToService": "ssm.amazonaws.com"}}


def test_the_session_deny_is_the_ec2_policys_own() -> None:
    ours = _by_sid("DenyStartSessionOutsideTheLane")
    theirs = next(s for s in iam.policy_document()["Statement"] if s["Sid"] == ours["Sid"])
    assert ours["NotResource"] == theirs["NotResource"] == list(iam.START_SESSION_TARGETS)
    granted = set()
    for statement in _statements():
        if statement["Effect"] == "Allow" and "ssm:StartSession" in _actions(statement):
            resources = statement["Resource"]
            granted.update(resources if isinstance(resources, list) else [resources])
    assert granted - set(ours["NotResource"]) == set(), "an Allow the Deny would refuse"


def _resources(statement: dict) -> list[str]:
    resources = statement["Resource"]
    return [resources] if isinstance(resources, str) else list(resources)


def test_source_objects_are_written_only_under_the_lanes_prefix() -> None:
    lane = f"arn:aws:s3:::kirocrew-src-*/{iam_lightsail.SOURCE_PREFIX}/"
    for statement in _statements():
        writes = {"s3:PutObject", "s3:DeleteObject"} & set(_actions(statement))
        if statement["Effect"] == "Allow" and writes:
            for resource in _resources(statement):
                assert resource.startswith(lane), (statement["Sid"], resource)
    key = iam_lightsail.source_key("AROAEXAMPLE", "mi-0123456789abcdef0", "kc-a1b2c3")
    assert f"arn:aws:s3:::kirocrew-src-x/{key}".startswith(lane.replace("*", "x"))


def test_the_session_data_channel_is_the_callers_own() -> None:
    opening = [
        s
        for s in _statements()
        if s["Effect"] == "Allow" and "ssmmessages:OpenDataChannel" in _actions(s)
    ]
    assert opening, "no grant opens the forward's data channel"
    for statement in opening:
        assert _resources(statement) == ["arn:aws:ssm:*:*:session/*"]
        assert statement["Condition"] == {
            "StringEquals": {"ssm:resourceTag/aws:ssmmessages:session-id": "${aws:userid}"}
        }


def test_nodes_cannot_be_tagged_as_the_lanes() -> None:
    deny = _by_sid("DenyNodeTagging")
    assert deny["Effect"] == "Deny" and _actions(deny) == ["ssm:AddTagsToResource"]
    assert deny["Resource"] == iam_lightsail.SSM_TAGGABLE_ARNS


@pytest.mark.parametrize(
    "resource",
    [
        "arn:aws:ssm:us-east-1:000000000000:managed-instance/mi-0123456789abcdef0",
        "arn:aws:ssm:us-east-1:000000000000:document/Shared",
        "arn:aws:ssm:us-east-1:000000000000:parameter/app/secret",
        "arn:aws:ssm:us-east-1:000000000000:maintenancewindow/mw-0123456789abcdef0",
        "arn:aws:ssm:us-east-1:000000000000:patchbaseline/pb-0123456789abcdef0",
        "arn:aws:ssm:us-east-1:000000000000:opsitem/oi-0123456789ab",
        "arn:aws:ssm:us-east-1:000000000000:association/0123",
        "arn:aws:ec2:us-east-1:000000000000:instance/i-0123456789abcdef0",
        "arn:aws:ecs:us-east-1:000000000000:task/cluster/0123",
    ],
)
def test_the_activation_tag_grant_tags_nothing_else(resource: str) -> None:
    from lightsail_fake_aws import EXPLICIT_DENY, decide

    tags = {
        "aws:RequestTag/kirocrew:managed": "true",
        "aws:RequestTag/kirocrew:lane": "aws_lightsail",
        "aws:TagKeys": ["kirocrew:managed", "kirocrew:lane"],
    }
    policy = iam_lightsail.launcher_policy_document()
    assert decide(policy, "ssm:AddTagsToResource", resource, tags) == EXPLICIT_DENY
    assert decide(policy, "ssm:AddTagsToResource", "*", tags) != EXPLICIT_DENY


def test_a_dropped_forward_may_resume_the_callers_own_session_only() -> None:
    resuming = [
        s for s in _statements() if s["Effect"] == "Allow" and "ssm:ResumeSession" in _actions(s)
    ]
    assert [s["Sid"] for s in resuming] == ["SsmOwnDataChannel"]
    assert "ssm:TerminateSession" not in {a for s in _statements() for a in _actions(s)}


def test_the_node_policy_has_no_parameter_reads() -> None:
    agent, source = iam_lightsail.node_policy_document("000000000000")["Statement"]
    actions = agent["Action"]
    assert "ssm:UpdateInstanceInformation" in actions
    assert not any(a.startswith(("ssm:GetParameter", "ssm:Put", "s3:", "iam:")) for a in actions)
    assert source["Action"] == "s3:GetObject"
    assert source["Resource"] == (
        "arn:aws:s3:::kirocrew-src-000000000000-*/lightsail/${aws:userid}/*"
    )


def test_the_trust_policy_names_the_account() -> None:
    doc = iam_lightsail.node_trust_document("000000000000")
    statement = doc["Statement"][0]
    assert statement["Principal"] == {"Service": "ssm.amazonaws.com"}
    assert statement["Condition"]["StringEquals"]["aws:SourceAccount"] == "000000000000"


def _healthy() -> dict:
    return {
        "account": "000000000000",
        "role": {"AssumeRolePolicyDocument": iam_lightsail.node_trust_document("000000000000")},
        "inline_names": [iam_lightsail.NODE_POLICY_NAME],
        "inline_document": iam_lightsail.node_policy_document("000000000000"),
        "attached": [],
    }


def test_the_printed_role_passes_in_any_order_and_url_encoded() -> None:
    assert iam_lightsail.node_role_problems(**_healthy()) == []
    shuffled = _healthy()
    doc = iam_lightsail.node_policy_document("000000000000")
    doc["Statement"][0]["Action"] = list(reversed(doc["Statement"][0]["Action"]))
    shuffled["inline_document"] = urllib.parse.quote(json.dumps(doc))
    assert iam_lightsail.node_role_problems(**shuffled) == []


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"attached": [{"PolicyName": "AdministratorAccess"}]}, "no managed policy"),
        ({"inline_names": ["kirocrew-lightsail-node", "extra"]}, "exactly one inline"),
        ({"account": "111111111111"}, "trust policy"),
    ],
)
def test_a_role_that_grants_more_is_named(change: dict, expected: str) -> None:
    case = {**_healthy(), **change}
    problems = iam_lightsail.node_role_problems(**case)
    assert any(expected in p for p in problems), problems


def test_single_valued_iam_lists_match_without_accepting_nested_values() -> None:
    case = _healthy()
    trust = case["role"]["AssumeRolePolicyDocument"]["Statement"][0]
    source = case["inline_document"]["Statement"][1]
    for field, key in ((trust["Principal"], "Service"), (source, "Resource"), (source, "Action")):
        field[key] = [field[key]]
    assert iam_lightsail.node_role_problems(**case) == []
    source["Action"] = [source["Action"]]
    assert iam_lightsail.node_role_problems(**case)


def test_a_statement_label_is_not_a_change() -> None:
    case = _healthy()
    doc = iam_lightsail.node_policy_document("000000000000")
    for n, statement in enumerate(doc["Statement"]):
        statement["Sid"] = f"Label{n}"
    case["inline_document"] = doc
    trust = iam_lightsail.node_trust_document("000000000000")
    trust["Statement"][0]["Sid"] = "Trust"
    case["role"] = {"AssumeRolePolicyDocument": trust}
    assert iam_lightsail.node_role_problems(**case) == []


def test_a_widened_inline_policy_is_named() -> None:
    case = _healthy()
    doc = iam_lightsail.node_policy_document("000000000000")
    doc["Statement"][0]["Action"].append("ssm:GetParameter")
    case["inline_document"] = doc
    assert iam_lightsail.node_role_problems(**case) == [
        "its inline policy kirocrew-lightsail-node is not the printed one"
    ]


def _args(**kw: str) -> argparse.Namespace:
    return argparse.Namespace(
        lane="aws_lightsail", part="launcher", profile="", region="", host_policies=False, **kw
    )


def test_the_cli_prints_each_part(capsys, monkeypatch) -> None:
    assert cli_cloud._cloud_iam_policy(_args()) == 0
    out = capsys.readouterr()
    assert json.loads(out.out) == iam_lightsail.launcher_policy_document()
    assert "--part node-trust" in out.err

    monkeypatch.setattr(
        "kiro_crew.cloud.aws.checked_json", lambda *a, **k: {"Account": "000000000000"}
    )
    args = _args()
    args.part = "node-policy"
    assert cli_cloud._cloud_iam_policy(args) == 0
    assert json.loads(capsys.readouterr().out) == iam_lightsail.node_policy_document("000000000000")
    args.part = "node-trust"
    assert cli_cloud._cloud_iam_policy(args) == 0
    assert json.loads(capsys.readouterr().out) == iam_lightsail.node_trust_document("000000000000")


def test_the_lightsail_lane_refuses_host_policies(capsys) -> None:
    args = _args()
    args.host_policies = True
    assert cli_cloud._cloud_iam_policy(args) == 2
    out = capsys.readouterr()
    assert "{" not in out.out, "no policy document is printed"
    assert "--host-policies" in out.out + out.err


def test_the_default_lane_still_prints_the_ec2_policy(capsys) -> None:
    args = _args()
    args.lane = "aws_ec2"
    assert cli_cloud._cloud_iam_policy(args) == 0
    assert json.loads(capsys.readouterr().out) == iam.policy_document()


@pytest.mark.parametrize("part", ["node-trust", "node-policy"])
@pytest.mark.parametrize("override", [False, True])
def test_node_documents_use_the_selected_launch_profile(part, override, monkeypatch) -> None:
    cli_cloud.LaunchState.record(profile="saved", region="us-west-2", last_tag="")
    seen = []

    def identify(args, profile, region, **kw):
        seen.append((profile, region))
        return {"Account": "0" * 12}

    monkeypatch.setattr(cli_cloud.aws, "checked_json", identify)
    args = _args()
    args.part = part
    if override:
        args.profile, args.region = "explicit", "us-east-1"
    assert cli_cloud._cloud_iam_policy(args) == 0
    assert seen == ([("explicit", "us-east-1")] if override else [("saved", "us-west-2")])
