"""The Lightsail lane's IAM documents, and the read-only check of its node role.

Three documents, all printed by ``kirocrew cloud iam-policy --lane aws_lightsail`` and
applied by the owner; the product never writes IAM (``cloud/iam.py`` explains why):

* the **launcher policy**, a customer-managed policy beside (or instead of) the EC2 one,
  for the principal behind the launch profile;
* the **node role**'s trust policy: the role a Lightsail host's Systems Manager agent runs
  under once it registers through a hybrid activation;
* the node role's **inline policy**: the agent's own calls and nothing else.

What Lightsail lets the launcher policy scope, and what it does not:

* Lightsail ARNs end in a generated id, so no name prefix can scope anything. Creating is
  gated on the request tag ``kirocrew:managed=true`` and on the tag keys the lane sets;
  deleting and closing ports on the resource tag. Its reads take no resource type.
* A tagged ``CreateInstances`` is also authorized as ``lightsail:TagResource``, so that
  action is granted, with the same request-tag condition and only the lane's two tag keys.
  Lightsail has no condition key that tells a create from a later tag call, so
  ``DenyTagOfAnExistingInstance`` tells them apart by the resource the service names. It
  rests on what the service was seen to do in December 2026, not on a documented promise:
  the create-time check names the literal ``Instance/*`` (one character after the slash),
  and a later tag call names the instance's generated id. The Deny matches a resource with
  two or more characters after the slash, so the grant is usable at create only and the
  holder cannot put ``kirocrew:managed`` on an instance that already exists (which would
  bring it under ``LightsailMutateManaged``). If the service ever names the new instance at
  create, the launch is refused with an explicit deny on ``lightsail:TagResource`` and
  nothing is created.
* ``ssm:CreateActivation`` and the ``ssm:AddTagsToResource`` a tagged activation needs take
  no resource type either, so the create is checked on ``*``. ``DenyNodeTagging`` denies
  that grant on every resource it takes otherwise (Systems Manager's own, EC2 instances and
  ECS tasks), so it tags nothing but a new activation: no managed node (which would open
  ``SsmOnManagedNodes`` to it), document, parameter or window.
* Another lane's hybrid nodes carry ``kirocrew:managed=true`` too. This lane's activations
  also set ``kirocrew:lane=aws_lightsail``, and ``SsmOnManagedNodes`` requires it, so the
  policy reaches this lane's nodes only.
* ``ssm:DeleteActivation`` and ``ssm:DescribeActivations`` reach every activation in the
  account. Deleting one stops future registrations through it, nothing more.
* A gateway that runs from a checkout ships its own source the way the EC2 lane does, to
  the launcher's ``kirocrew-src-*`` bucket. The launcher may create that bucket, block its
  public access, list it, and put and delete objects under ``lightsail/`` only, so it cannot
  replace another lane's archive; the node role may read only objects under
  ``lightsail/<its own session id>/``, so one host cannot read another's source.
* The Session Manager plugin opens a forward's data channel (``ssmmessages:OpenDataChannel``),
  and reconnects one whose connection dropped (``ssm:ResumeSession``), on the caller's own
  session only: the session's ``aws:ssmmessages:session-id`` tag must be the caller's
  ``aws:userid``.
* No IAM write: a launcher that could write the node role's policy could make it an
  administrator and register a machine of its own under it.
"""

from __future__ import annotations

import json
import shlex
import urllib.parse
from typing import Any

from kiro_crew.cloud.iam import (
    MANAGED_TAG_KEY,
    PORT_FORWARD_DOCUMENT_ARN,
    START_SESSION_TARGETS,
)

#: The role every Lightsail host's agent registers under, at the root path (the default of
#: ``aws iam create-role``), and its one inline policy.
NODE_ROLE_NAME = "kirocrew-lightsail-node"
NODE_POLICY_NAME = "kirocrew-lightsail-node"
NODE_ROLE_ARN = f"arn:aws:iam::*:role/{NODE_ROLE_NAME}"
#: A Lightsail instance's ARN up to its last part, a generated id (never a name).
_INSTANCE_ARN_PREFIX = "arn:aws:lightsail:*:*:Instance/"
#: The ARN pattern of every Lightsail instance.
LIGHTSAIL_INSTANCE_ARN = _INSTANCE_ARN_PREFIX + "*"
#: An instance the service names by its id: two or more characters after the slash. A
#: tagged create is checked on the literal ``Instance/*``, which this does not match.
LIGHTSAIL_NAMED_INSTANCE_ARN = _INSTANCE_ARN_PREFIX + "??*"
#: The ARN pattern of a hybrid-activated node (``mi-...``).
MANAGED_INSTANCE_ARN = "arn:aws:ssm:*:*:managed-instance/*"
#: The tag keys a launch sets on its instance and activation.
LAUNCH_TAG_KEY = "kirocrew:launch"
#: The tag only this lane's activations (and so its nodes) carry.
LANE_TAG_KEY = "kirocrew:lane"
LANE_TAG_VALUE = "aws_lightsail"
#: That tag as ``ssm create-activation --tags`` takes it.
LANE_TAG = f"Key={LANE_TAG_KEY},Value={LANE_TAG_VALUE}"
SSM_SERVICE = "ssm.amazonaws.com"
#: Every resource ``ssm:AddTagsToResource`` takes, as the service's authorization reference
#: lists them: its own resources, EC2 instances and ECS tasks. A tagged activation create is
#: checked on ``*``, which none of these matches.
SSM_TAGGABLE_ARNS = ["arn:aws:ssm:*:*:*", "arn:aws:ec2:*:*:instance/*", "arn:aws:ecs:*:*:task/*"]


def print_command(profile: str = "", region: str = "") -> str:
    """The command that prints this lane's documents for *profile* and *region*'s account."""
    words = ["kirocrew cloud iam-policy --lane aws_lightsail"]
    words += [f"--profile {shlex.quote(profile)}"] if profile else []
    words += [f"--region {shlex.quote(region)}"] if region else []
    return " ".join(words)


#: What a Systems Manager agent on a hybrid node calls for Run Command and Session
#: Manager. Narrower than the managed ``AmazonSSMManagedInstanceCore`` set: no parameter
#: reads, no inventory, patch or compliance writes, so a node's credential read off the host
#: by a pod cannot read the account's parameters.
NODE_ACTIONS: tuple[str, ...] = (
    "ssm:UpdateInstanceInformation",
    "ssm:ListInstanceAssociations",
    "ssm:UpdateInstanceAssociationStatus",
    "ssmmessages:CreateControlChannel",
    "ssmmessages:CreateDataChannel",
    "ssmmessages:OpenControlChannel",
    "ssmmessages:OpenDataChannel",
    "ec2messages:AcknowledgeMessage",
    "ec2messages:DeleteMessage",
    "ec2messages:FailMessage",
    "ec2messages:GetEndpoint",
    "ec2messages:GetMessages",
    "ec2messages:SendReply",
)

_TAGGED = {"StringEquals": {f"aws:RequestTag/{MANAGED_TAG_KEY}": "true"}}
_OUR_TAG_KEYS = {"ForAllValues:StringEquals": {"aws:TagKeys": [MANAGED_TAG_KEY, LAUNCH_TAG_KEY]}}
_ACTIVATION_TAGS = {
    "StringEquals": {
        f"aws:RequestTag/{MANAGED_TAG_KEY}": "true",
        f"aws:RequestTag/{LANE_TAG_KEY}": LANE_TAG_VALUE,
    },
    "ForAllValues:StringEquals": {"aws:TagKeys": [MANAGED_TAG_KEY, LAUNCH_TAG_KEY, LANE_TAG_KEY]},
}


def launcher_policy_document() -> dict[str, Any]:
    """The least-privilege customer-managed policy for the Lightsail lane's launcher."""
    statements: list[dict[str, Any]] = [
        {
            "Sid": "LightsailCreateTagged",
            "Effect": "Allow",
            "Action": "lightsail:CreateInstances",
            "Resource": "*",
            "Condition": {**_TAGGED, **_OUR_TAG_KEYS},
        },
        {
            "Sid": "LightsailTagOnCreate",
            "Effect": "Allow",
            "Action": "lightsail:TagResource",
            "Resource": LIGHTSAIL_INSTANCE_ARN,
            "Condition": {**_TAGGED, **_OUR_TAG_KEYS},
        },
        {
            "Sid": "LightsailMutateManaged",
            "Effect": "Allow",
            "Action": ["lightsail:DeleteInstance", "lightsail:PutInstancePublicPorts"],
            "Resource": LIGHTSAIL_INSTANCE_ARN,
            "Condition": {"StringEquals": {f"aws:ResourceTag/{MANAGED_TAG_KEY}": "true"}},
        },
        {
            # Reads with no resource type, so ``*`` is the only resource they take.
            "Sid": "Reads",
            "Effect": "Allow",
            "Action": [
                "lightsail:GetInstance",
                "lightsail:GetInstanceState",
                "lightsail:GetRegions",
                "lightsail:GetBundles",
                "lightsail:GetBlueprints",
                "ssm:DescribeActivations",
                "ssm:DescribeInstanceInformation",
                "ssm:GetCommandInvocation",
                "sts:GetCallerIdentity",
            ],
            "Resource": "*",
        },
        {
            "Sid": "SsmActivation",
            "Effect": "Allow",
            "Action": ["ssm:CreateActivation", "ssm:AddTagsToResource"],
            "Resource": "*",
            "Condition": _ACTIVATION_TAGS,
        },
        {
            "Sid": "SsmActivationDelete",
            "Effect": "Allow",
            "Action": "ssm:DeleteActivation",
            "Resource": "*",
        },
        {
            # Run Command and Session Manager on the lane's own nodes: the node carries
            # the activation's tags, which Systems Manager copies at registration.
            "Sid": "SsmOnManagedNodes",
            "Effect": "Allow",
            "Action": ["ssm:SendCommand", "ssm:StartSession", "ssm:DeregisterManagedInstance"],
            "Resource": MANAGED_INSTANCE_ARN,
            "Condition": {
                "StringEquals": {
                    f"ssm:resourceTag/{MANAGED_TAG_KEY}": "true",
                    f"ssm:resourceTag/{LANE_TAG_KEY}": LANE_TAG_VALUE,
                }
            },
        },
        {
            # One document per verb: StartSession never names the shell-script document.
            "Sid": "SsmRunShellScript",
            "Effect": "Allow",
            "Action": "ssm:SendCommand",
            "Resource": "arn:aws:ssm:*::document/AWS-RunShellScript",
        },
        {
            "Sid": "SsmPortForwardDocument",
            "Effect": "Allow",
            "Action": "ssm:StartSession",
            "Resource": PORT_FORWARD_DOCUMENT_ARN,
        },
        {
            # The preflight's check that the node role is exactly the printed one.
            "Sid": "NodeRoleRead",
            "Effect": "Allow",
            "Action": [
                "iam:GetRole",
                "iam:GetRolePolicy",
                "iam:ListRolePolicies",
                "iam:ListAttachedRolePolicies",
            ],
            "Resource": NODE_ROLE_ARN,
        },
        {
            # ``ssm:CreateActivation`` passes the node role to Systems Manager.
            "Sid": "NodeRolePass",
            "Effect": "Allow",
            "Action": "iam:PassRole",
            "Resource": NODE_ROLE_ARN,
            "Condition": {"StringEquals": {"iam:PassedToService": SSM_SERVICE}},
        },
        {
            # The source a checkout gateway ships (``source.upload_source``), as the EC2 lane.
            "Sid": "SourceBucket",
            "Effect": "Allow",
            "Action": ["s3:CreateBucket", "s3:PutBucketPublicAccessBlock", "s3:ListBucket"],
            "Resource": "arn:aws:s3:::kirocrew-src-*",
        },
        {
            # Only this lane's keys (:func:`source_key`): another lane's archives stay out.
            "Sid": "SourceObjects",
            "Effect": "Allow",
            "Action": ["s3:PutObject", "s3:DeleteObject", "s3:DeleteObjectVersion"],
            "Resource": f"arn:aws:s3:::kirocrew-src-*/{SOURCE_PREFIX}/*",
        },
        {
            # A bucket the owner turned versioning on for keeps a deleted archive as an
            # older version: the removal lists the key's versions and deletes each.
            "Sid": "SourceVersions",
            "Effect": "Allow",
            "Action": "s3:ListBucketVersions",
            "Resource": "arn:aws:s3:::kirocrew-src-*",
            "Condition": {"StringLike": {"s3:prefix": f"{SOURCE_PREFIX}/*"}},
        },
        {
            # The Session Manager plugin opens the forward's data channel, and resumes it
            # after a dropped connection, on the caller's own session only.
            "Sid": "SsmOwnDataChannel",
            "Effect": "Allow",
            "Action": ["ssmmessages:OpenDataChannel", "ssm:ResumeSession"],
            "Resource": "arn:aws:ssm:*:*:session/*",
            "Condition": {
                "StringEquals": {"ssm:resourceTag/aws:ssmmessages:session-id": "${aws:userid}"}
            },
        },
        {
            # The tag grant above is for the create only (see the module text).
            "Sid": "DenyTagOfAnExistingInstance",
            "Effect": "Deny",
            "Action": "lightsail:TagResource",
            "Resource": LIGHTSAIL_NAMED_INSTANCE_ARN,
        },
        {
            # Every resource the tag grant could reach, nodes among them: only the tagged
            # create of an activation, checked on ``*``, passes.
            "Sid": "DenyNodeTagging",
            "Effect": "Deny",
            "Action": "ssm:AddTagsToResource",
            "Resource": list(SSM_TAGGABLE_ARNS),
        },
        {
            # The same statement as the EC2 policy's, from the same tuple: a principal that
            # carries only this policy keeps every document but the port-forward one denied.
            "Sid": "DenyStartSessionOutsideTheLane",
            "Effect": "Deny",
            "Action": "ssm:StartSession",
            "NotResource": list(START_SESSION_TARGETS),
        },
    ]
    return {"Version": "2012-10-17", "Statement": statements}


def node_trust_document(account: str) -> dict[str, Any]:
    """The node role's trust policy: Systems Manager, acting for *account* only."""
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"Service": SSM_SERVICE},
                "Action": "sts:AssumeRole",
                "Condition": {
                    "StringEquals": {"aws:SourceAccount": account},
                    "ArnLike": {"aws:SourceArn": f"arn:aws:ssm:*:{account}:*"},
                },
            }
        ],
    }


#: Where a host reads the source its gateway shipped: under its own session id
#: (``<role id>:<managed node id>``, the ``aws:userid`` of a hybrid node's credentials).
SOURCE_PREFIX = "lightsail"


def source_key(role_id: str, node_id: str, tag: str) -> str:
    """The object key of the source shipped to node *node_id* of launch *tag*."""
    return f"{SOURCE_PREFIX}/{role_id}:{node_id}/{tag}/kirocrew-src.tar.gz"


def node_policy_document(account: str) -> dict[str, Any]:
    """The node role's one inline policy, for *account* (its source bucket's owner)."""
    return {
        "Version": "2012-10-17",
        "Statement": [
            {"Effect": "Allow", "Action": list(NODE_ACTIONS), "Resource": "*"},
            {
                "Effect": "Allow",
                "Action": "s3:GetObject",
                "Resource": (
                    f"arn:aws:s3:::kirocrew-src-{account}-*/{SOURCE_PREFIX}/${{aws:userid}}/*"
                ),
            },
        ],
    }


def policy_chars(doc: dict[str, Any]) -> int:
    """The size IAM counts for *doc*: its JSON without whitespace."""
    return len(json.dumps(doc, separators=(",", ":")))


def _document(value: Any) -> Any:
    """A policy document as IAM answers it: an object, or URL-encoded JSON text."""
    if isinstance(value, str):
        try:
            return json.loads(urllib.parse.unquote(value))
        except ValueError:
            return None
    return value


def _normal(value: Any, parent: tuple[str, ...] = ()) -> Any:
    """Sort lists and expand scalar fields where IAM permits the list shorthand."""
    if isinstance(value, dict):
        result = {}
        for k, v in value.items():
            if k == "Sid" and parent[-1:] == ("Statement",):
                continue  # a label only: it grants nothing
            if k == "Statement" and isinstance(v, dict):
                v = [v]
            elif isinstance(v, str) and (
                k in ("Action", "Resource", "NotAction", "NotResource")
                or parent[-1:] in (("Principal",), ("NotPrincipal",))
                or parent[-2:-1] == ("Condition",)
            ):
                v = [v]
            result[k] = _normal(v, (*parent, k))
        return result
    if isinstance(value, list):
        return sorted(
            (_normal(item, parent) for item in value),
            key=lambda item: json.dumps(item, sort_keys=True),
        )
    return value


def same_document(got: Any, want: dict[str, Any]) -> bool:
    """Whether the document IAM answered grants exactly what *want* does."""
    doc = _document(got)
    if not isinstance(doc, dict):
        return False
    return _normal(doc) == _normal(want)


def node_role_problems(
    *,
    account: str,
    role: Any,
    inline_names: Any,
    inline_document: Any,
    attached: Any,
) -> list[str]:
    """What is wrong with the node role the account holds, as plain sentences; ``[]`` if none.

    The role must trust Systems Manager for this account only, hold the one inline policy
    printed here and nothing attached: a node's credential is readable by anything that
    runs as root on a host, and a pod there runs with ``sudo``.
    """
    problems: list[str] = []
    trust = role.get("AssumeRolePolicyDocument") if isinstance(role, dict) else None
    if not same_document(trust, node_trust_document(account)):
        problems.append("its trust policy is not the printed one")
    names = sorted(str(n) for n in inline_names) if isinstance(inline_names, list) else None
    if names != [NODE_POLICY_NAME]:
        problems.append(f"it must hold exactly one inline policy, {NODE_POLICY_NAME}")
    elif not same_document(inline_document, node_policy_document(account)):
        problems.append(f"its inline policy {NODE_POLICY_NAME} is not the printed one")
    if not isinstance(attached, list) or attached:
        problems.append("it must have no managed policy attached")
    return problems


__all__ = [
    "LANE_TAG",
    "LANE_TAG_KEY",
    "LANE_TAG_VALUE",
    "LAUNCH_TAG_KEY",
    "LIGHTSAIL_INSTANCE_ARN",
    "LIGHTSAIL_NAMED_INSTANCE_ARN",
    "MANAGED_INSTANCE_ARN",
    "NODE_ACTIONS",
    "NODE_POLICY_NAME",
    "NODE_ROLE_ARN",
    "NODE_ROLE_NAME",
    "SSM_TAGGABLE_ARNS",
    "launcher_policy_document",
    "node_policy_document",
    "node_role_problems",
    "node_trust_document",
    "policy_chars",
    "print_command",
    "same_document",
    "source_key",
]
