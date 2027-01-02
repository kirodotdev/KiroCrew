"""cloud IAM — least-privilege policy generator + read-only reachability check.

Same philosophy as ``deploy_web/iam.py``: **KiroCrew never performs an IAM
write.** We *generate* the policy text for the user to apply themselves (or they
already have it, being the account owner). Verification is **read-only
reachability only** — ``sts get-caller-identity`` plus harmless ``describe``
calls; the first ``cloudformation deploy`` is the true permission test, and on
``AccessDenied`` the exact missing action is surfaced (see ``cloud.aws``).

The launch path is heavier than deploy-web's: it creates an IAM role and passes
it to EC2 (``iam:PassRole``), which requires ``CAPABILITY_IAM`` on the deploy.
We surface that honestly in the wizard rather than trying to shrink below what
CloudFormation needs.
"""

from __future__ import annotations

import json
import re
from fnmatch import fnmatchcase
from typing import Any

from kiro_crew.cloud import aws
from kiro_crew.constants import AWS_PROFILE_NAME_RE

# Resource tag every launcher-created resource carries (mirrors deploy-web's
# kirocrew:managed). Scopes the tag-conditioned statements below.
MANAGED_TAG_KEY = "kirocrew:managed"

# The IAM role name pattern the template uses; PassRole is scoped to it.
ROLE_NAME_PREFIX = "kirocrew-ec2-"

# IAM path the template puts the instance role under. CreateRole and PassRole
# are scoped to this path, so the launcher can only create roles here and only
# roles here can be passed to EC2. A role at the root path that merely shares
# the name prefix does not match.
ROLE_PATH = "/kirocrew-ec2/"
INSTANCE_ROLE_ARN = f"arn:aws:iam::*:role{ROLE_PATH}{ROLE_NAME_PREFIX}*"
# Roles launched before ROLE_PATH existed sit at the root path. Only the
# non-escalating management verbs keep this pattern, so those stacks can still
# be updated and destroyed.
LEGACY_ROLE_ARN = f"arn:aws:iam::*:role/{ROLE_NAME_PREFIX}*"

# The permissions-boundary managed-policy name. This is a SINGLE, shared,
# account/region-agnostic, CONTENT-FIXED managed policy (NO per-tag suffix), so
# its content is identical for every launch and it can be created ONCE and reused
# immutably. It is created by launcher CODE (source.ensure_instance_boundary),
# NOT per-launch CloudFormation, and the launcher policy grants only
# CreatePolicy/GetPolicy on this exact name (never CreatePolicyVersion/Delete*),
# so once the correct boundary exists a leaked launcher credential cannot make it
# permissive. iam:CreateRole is gated on this name so a kirocrew-ec2-* role MUST
# carry it. NB: this is a superset match of ROLE_NAME_PREFIX + "boundary", kept
# distinct so the PermissionsBoundary condition can't be satisfied by a role.
BOUNDARY_NAME = "kirocrew-ec2-boundary"

# Back-compat alias: several call sites and tests referred to the (now-removed)
# per-tag prefix. The name is exact now, so the "prefix" IS the full name.
BOUNDARY_NAME_PREFIX = BOUNDARY_NAME


def partition_for_region(region: str) -> str:
    """The AWS partition *region* belongs to: ``aws-cn``, ``aws-us-gov`` or ``aws``.

    An empty or unknown region is ``aws``, the partition every document here was
    written for.
    """
    if region.startswith("cn-"):
        return "aws-cn"
    if region.startswith("us-gov-"):
        return "aws-us-gov"
    return "aws"


def in_partition(value: Any, partition: str) -> Any:
    """*value* with every string that starts ``arn:aws:`` moved into *partition*.

    Walks dicts and lists, so a whole policy document can be passed. For ``aws``
    the value is returned as it is, so those documents stay byte-identical.
    """
    if partition == "aws":
        return value
    if isinstance(value, str):
        if value.startswith("arn:aws:"):
            return f"arn:{partition}:" + value[len("arn:aws:") :]
        return value
    if isinstance(value, list):
        return [in_partition(item, partition) for item in value]
    if isinstance(value, dict):
        return {key: in_partition(item, partition) for key, item in value.items()}
    return value


def boundary_arn(account: str, partition: str = "aws") -> str:
    """The deterministic ARN of the shared, immutable instance permissions boundary.

    ``account`` is the 12-digit AWS account id. The launcher fills this into the
    template's ``PermissionsBoundaryArn`` parameter and
    :func:`source.ensure_instance_boundary` creates the policy at this ARN once.
    """
    return f"arn:{partition}:iam::{account}:policy/{BOUNDARY_NAME}"


# The exact AmazonSSMManagedInstanceCore action set (Session Manager + messages).
# The instance MUST be able to run all of these to register with SSM. This is
# the content-fixed floor of the shared boundary and mirrors the action list in
# the AWS-managed policy of the same name — kept here (not attached) so the
# boundary is self-contained + immutable.
_SSM_CORE_ACTIONS = [
    "ssm:DescribeAssociation",
    "ssm:GetDeployablePatchSnapshotForInstance",
    "ssm:GetDocument",
    "ssm:DescribeDocument",
    "ssm:GetManifest",
    "ssm:GetParameter",
    "ssm:GetParameters",
    "ssm:ListAssociations",
    "ssm:ListInstanceAssociations",
    "ssm:PutInventory",
    "ssm:PutComplianceItems",
    "ssm:PutConfigurePackageResult",
    "ssm:UpdateAssociationStatus",
    "ssm:UpdateInstanceAssociationStatus",
    "ssm:UpdateInstanceInformation",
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
]


def boundary_policy_document(account: str = "*", partition: str = "aws") -> dict[str, Any]:
    """The CONTENT-FIXED document of the shared instance permissions boundary.

    A permissions boundary is a CEILING, not a grant, so making it identical for
    every launch is safe: the ``s3:GetObject`` statement can cover the WHOLE
    launcher bucket prefix (``kirocrew-src-<account>-*/*``) instead of the
    per-launch object, because the per-object restriction is ALREADY enforced by
    the role's INLINE ``SourceObjectRead`` policy (which stays per-tag,
    derived-ARN — see the template). The boundary therefore = the exact SSM-core
    action set + ``s3:GetObject`` on the account's launcher buckets.

    IAM policies are GLOBAL (one boundary per account, not per-region), so the S3
    resource is region-agnostic (``kirocrew-src-<account>-*``) — a byte-stable
    document per account so the create-once policy is genuinely reusable and
    immutable across every region the operator launches in. ``account="*"`` yields
    the fully-wildcard form used only for display/tests; the real create path
    passes the resolved 12-digit account id.

    An edition's ``cloud_instance_policy`` statements (see
    :mod:`kiro_crew.cloud.host_policy`) are appended after the two built-in ones.
    With none, the document is exactly :func:`base_boundary_policy_document`.
    """
    from kiro_crew.cloud import host_policy

    doc = base_boundary_policy_document(account)
    doc["Statement"].extend(host_policy.boundary_statements())
    return in_partition(doc, partition)  # type: ignore[no-any-return]


def base_boundary_policy_document(account: str = "*") -> dict[str, Any]:
    """The instance boundary with no edition statements: SSM core + the source read.

    Every account that launched before an edition added statements holds this
    document, which is why :func:`previous_boundary_documents` names it.
    """
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "SsmCore",
                "Effect": "Allow",
                "Action": list(_SSM_CORE_ACTIONS),
                "Resource": "*",
            },
            {
                # Launcher-bucket read. Covering the whole account bucket prefix
                # (all regions) is safe (a boundary only CAPS; it never grants):
                # the role's inline SourceObjectRead policy still pins the actual
                # read to this launch's single derived object.
                "Sid": "SourceBucketRead",
                "Effect": "Allow",
                "Action": ["s3:GetObject"],
                "Resource": f"arn:aws:s3:::kirocrew-src-{account}-*/*",
            },
        ],
    }


def boundary_policy_json(account: str = "*", partition: str = "aws") -> str:
    """The boundary document as compact JSON (what ``iam create-policy`` receives)."""
    return json.dumps(boundary_policy_document(account, partition))


def previous_boundary_documents(account: str = "*", partition: str = "aws") -> list[dict[str, Any]]:
    """Earlier contents of the instance boundary that an admin may upgrade in place.

    Only the document this launcher itself would have created before the edition
    added statements, and only when it differs from today's. ``kirocrew cloud
    iam-boundary --upgrade`` re-versions a boundary whose content is exactly one of
    these and refuses anything else, so a boundary someone edited by hand is never
    overwritten.
    """
    base = in_partition(base_boundary_policy_document(account), partition)
    return [base] if base != boundary_policy_document(account, partition) else []


#: The OPT-IN instance boundary for orgs that pin a KMS key for Session Manager
#: (``kirocrew cloud launch --ssm-kms-key``). A launch without that flag
#: never names, creates or reads it: every default launch keeps
#: :data:`BOUNDARY_NAME`, so the default ceiling is unchanged. Same contract as
#: the base boundary: one content-fixed policy per account, created once, verified
#: on reuse, never re-versioned.
KMS_BOUNDARY_NAME = "kirocrew-ec2-kms-boundary"

#: The one KMS action the on-box SSM agent performs for an encrypted session: it
#: decrypts the session data key the client generated. The agent calls KMS
#: directly with the instance role, so the request carries no ``kms:ViaService``;
#: what marks it as a Session Manager call is its encryption context, which always
#: holds ``aws:ssm:SessionId`` and ``aws:ssm:TargetId`` (the instance id).
SSM_KMS_ACTIONS = ("kms:Decrypt",)
SSM_SESSION_CONTEXT_KEY = "kms:EncryptionContext:aws:ssm:SessionId"
SSM_TARGET_CONTEXT_KEY = "kms:EncryptionContext:aws:ssm:TargetId"


def kms_boundary_arn(account: str, partition: str = "aws") -> str:
    """ARN of the shared, create-once KMS-session instance boundary."""
    return f"arn:{partition}:iam::{account}:policy/{KMS_BOUNDARY_NAME}"


def kms_boundary_policy_document(account: str = "*", partition: str = "aws") -> dict[str, Any]:
    """The base instance boundary plus ONE statement: Session Manager's KMS decrypt.

    The extra statement is a CEILING, so it is content-fixed and names no key:
    the key is the operator's, differs per launch, and a boundary that named it
    would have to be re-versioned per key, which the launcher must never be able
    to do. It is still narrow: ``kms:Decrypt`` only, on key ARNs only (never
    aliases), and only for a ciphertext whose encryption context carries both
    Session Manager keys, so it cannot decrypt a Parameter Store SecureString or
    any other service's data. The GRANT is the role's inline policy in the
    template, which names the one key ARN passed at launch and pins the target to
    the stack's own instance.
    """
    return in_partition(  # type: ignore[no-any-return]
        _with_session_kms(boundary_policy_document(account)), partition
    )


def previous_kms_boundary_documents(
    account: str = "*", partition: str = "aws"
) -> list[dict[str, Any]]:
    """Earlier contents of the KMS-session boundary an admin may upgrade in place.

    The same rule as :func:`previous_boundary_documents`, for the opt-in boundary.
    """
    base = in_partition(_with_session_kms(base_boundary_policy_document(account)), partition)
    return [base] if base != kms_boundary_policy_document(account, partition) else []


def _with_session_kms(doc: dict[str, Any]) -> dict[str, Any]:
    """*doc* with Session Manager's KMS decrypt appended (see the KMS boundary)."""
    doc["Statement"].append(
        {
            "Sid": "SsmSessionKms",
            "Effect": "Allow",
            "Action": list(SSM_KMS_ACTIONS),
            "Resource": "arn:aws:kms:*:*:key/*",
            "Condition": {
                "Null": {SSM_SESSION_CONTEXT_KEY: "false", SSM_TARGET_CONTEXT_KEY: "false"}
            },
        }
    )
    return doc


#: The Fargate TASK role's permissions boundary. A SECOND boundary rather than a reuse
#: of ``kirocrew-ec2-boundary``, and that is the point: the EC2 ceiling's content
#: is :data:`_SSM_CORE_ACTIONS` plus an S3 read, so it names ``ec2messages:*``,
#: ``ssm:GetParameter`` and twelve other ``ssm:`` actions. Capping a role whose
#: entire grant is four ``ssmmessages:*`` actions with that ceiling would cap
#: nothing at all -- a ceiling above the floor -- while reading as compliance
#: because a boundary would be attached. This one's ceiling is exactly the four,
#: so the boundary and the role's policy say the same thing.
#:
#: The name is referenced by ``kirocrew-fargate-crew.yaml``'s
#: ``PermissionsBoundaryArn`` parameter, whose ``AllowedPattern`` pins this exact
#: policy name, so the two cannot drift apart silently.
CREW_BOUNDARY_NAME = "kirocrew-crew-boundary"


def crew_boundary_arn(account: str, partition: str = "aws") -> str:
    """ARN of the shared, create-once Fargate crew permissions boundary."""
    return f"arn:{partition}:iam::{account}:policy/{CREW_BOUNDARY_NAME}"


def crew_boundary_policy_document() -> dict[str, Any]:
    """The CONTENT-FIXED ceiling for the Fargate task and execution roles.

    Takes no ``account``, unlike :func:`boundary_policy_document`: that one's S3
    statement has to name the account's launcher buckets, and this has no
    resource-scoped statement to parameterise. Content-fixed with nothing in it to
    vary means one policy serves every account and every region, which is what
    makes "create once, never re-version" safe.

    ``Resource: "*"`` on the four actions is the only form they accept -- an
    ssmmessages channel has no ARN before it is opened -- and a boundary CAPS
    rather than grants, so the breadth here cannot hand anything out. What it does
    is refuse everything else: a task role that later acquired
    ``secretsmanager:GetSecretValue``, ``ssm:StartSession`` or a wildcard would be
    capped back to these four by this ceiling even if its own policy granted more.
    """
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "SsmChannelOnly",
                "Effect": "Allow",
                "Action": [
                    "ssmmessages:CreateControlChannel",
                    "ssmmessages:CreateDataChannel",
                    "ssmmessages:OpenControlChannel",
                    "ssmmessages:OpenDataChannel",
                ],
                "Resource": "*",
            },
        ],
    }


def crew_boundary_policy_json() -> str:
    """The crew boundary document as compact JSON (for ``iam create-policy``)."""
    return json.dumps(crew_boundary_policy_document())


#: The Fargate EXECUTION role's permissions boundary. A THIRD boundary, and the
#: reason is that a boundary caps to the intersection of the identity policy and
#: the ceiling: capping this role with :func:`crew_boundary_policy_document`'s four
#: ``ssmmessages`` actions would deny the secret read and the log-stream open that
#: ECS performs BEFORE the container starts, so every task would fail to launch.
#: The two roles have genuinely different jobs -- the task role talks to SSM, the
#: execution role fetches the crew's secret and opens its log stream -- so one
#: ceiling cannot fit both without being the union, and a union would hand the task
#: role the secret read that keeping it off the container is the whole point of.
CREW_EXEC_BOUNDARY_NAME = "kirocrew-crew-exec-boundary"


def crew_exec_boundary_arn(account: str, partition: str = "aws") -> str:
    """ARN of the shared, create-once Fargate execution-role boundary."""
    return f"arn:{partition}:iam::{account}:policy/{CREW_EXEC_BOUNDARY_NAME}"


def crew_exec_boundary_policy_document() -> dict[str, Any]:
    """The CONTENT-FIXED ceiling for the Fargate execution role.

    Exactly the actions ``kirocrew-fargate-crew.yaml`` grants that role and no
    others: the crew's secret read, the two log-stream writes, and the four ECR
    reads a private registry needs. A contract test compares this set against the
    template's own ExecutionRole policies, so a grant added there without a matching
    entry here fails rather than silently launching a task ECS cannot start.

    ``Resource: "*"`` because a boundary caps ACTIONS while the identity policy
    keeps the resource scoping -- the secret read is pinned to one crew's namespace
    and the log writes to that crew's group there, and a boundary cannot widen them.
    """
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "CrewExecutionEssentials",
                "Effect": "Allow",
                "Action": [
                    "secretsmanager:GetSecretValue",
                    "logs:CreateLogStream",
                    "logs:PutLogEvents",
                    "ecr:GetAuthorizationToken",
                    "ecr:BatchCheckLayerAvailability",
                    "ecr:BatchGetImage",
                    "ecr:GetDownloadUrlForLayer",
                ],
                "Resource": "*",
            },
        ],
    }


def crew_exec_boundary_policy_json() -> str:
    """The execution-role boundary document as compact JSON."""
    return json.dumps(crew_exec_boundary_policy_document())


# The CloudFormation stack-name prefix (mirrors ec2.STACK_PREFIX); the stack
# mutation/delete statement is scoped to it so the policy can't touch unrelated
# stacks. Kept as a local constant to avoid importing the ec2 module here.
STACK_PREFIX = "kirocrew-"


#: Every resource a port forward of a Kiro Crew lane presents to ``ssm:StartSession``:
#: the port-forward document and each lane's target (an EC2 instance, a crew's Fargate
#: task, a hybrid-activated node such as a Lightsail host). The resource types
#: ``StartSession`` authorizes are a document, an instance, a managed instance and a task
#: (the Service Authorization Reference for Systems Manager), so a session ARN is never
#: one of them and is not listed. Each lane's own policy builds its
#: ``DenyStartSessionOutsideTheLane`` from this one tuple. IAM applies a Deny from every
#: policy on a principal, so a lane whose target is missing from another lane's Deny has
#: its forwards refused when both policies are attached.
#: The one Session Manager document a lane's forward names, as a policy resource.
PORT_FORWARD_DOCUMENT_ARN = "arn:aws:ssm:*::document/AWS-StartPortForwardingSession"
START_SESSION_TARGETS: tuple[str, ...] = (
    PORT_FORWARD_DOCUMENT_ARN,
    "arn:aws:ec2:*:*:instance/*",
    "arn:aws:ecs:*:*:task/kirocrew-crew-*/*",
    "arn:aws:ssm:*:*:managed-instance/*",
)

#: IAM's cap on one customer-managed policy document, in characters with
#: whitespace not counted (non-adjustable; over it, ``CreatePolicy`` and
#: ``CreatePolicyVersion`` fail with LimitExceeded and IAM keeps none of it).
MANAGED_POLICY_MAX_CHARS = 6144

#: The addendum statement that lets a launch read the host policies first.
HOST_POLICY_READ_SID = "IamReadHostPolicies"


def _policy_chars(doc: dict[str, Any]) -> int:
    """The size IAM counts for *doc*: its JSON without whitespace."""
    return len(json.dumps(doc, separators=(",", ":")))


def host_policy_document(partition: str = "aws") -> dict[str, Any] | None:
    """The launcher-policy addendum for an edition's host policies, or ``None``.

    A SECOND customer-managed policy, applied beside :func:`policy_document`, that
    lets the launcher attach (and on teardown detach) exactly the edition's
    ``cloud_instance_policy`` ARNs, and read them so a launch can check that the
    account holds each one first (``host_policy.require_managed_policies``).
    ``None`` when the edition adds none, so a build without them needs one
    policy, as before.

    The read lists every ARN a second time, so a valid edition with long policy
    paths can push the document past :data:`MANAGED_POLICY_MAX_CHARS`, and IAM
    would then refuse the attach grant along with it. The read statement is
    therefore included only when the whole document fits; otherwise the
    document is the attach statement alone, and :func:`grants_host_policy_read`
    says so. The read is never widened to fit: a wildcard resource would let
    the launcher read every policy in the account.

    Separate for two reasons. The main policy is within a few dozen characters of
    IAM's 6,144-character cap, so it has no room for another statement. And the
    grant must reach only roles the boundary caps, which the main attach
    statement does not limit itself to: here the resource is the role path ALONE
    (never ``LEGACY_ROLE_ARN``, whose root-path roles may predate the boundary)
    and the role must carry the ``kirocrew:managed`` tag, which only a
    boundary-gated ``CreateRole`` by the launcher applies. A policy attached to a
    role without the boundary would run uncapped. The account is ``*`` so one
    printed document works in any account, like the main policy.
    """
    from kiro_crew.cloud import host_policy

    arns = host_policy.managed_policy_arns("*", partition)
    if not arns:
        return None
    doc: dict[str, Any] = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "IamAttachHostPoliciesForInstance",
                "Effect": "Allow",
                "Action": ["iam:AttachRolePolicy", "iam:DetachRolePolicy"],
                "Resource": INSTANCE_ROLE_ARN,
                # Tag-gated like IamPutRolePolicyAndTagRoleOnManaged: a role at
                # this path that someone created out-of-band, without our
                # boundary, does not carry the tag, so it cannot be given these
                # policies. Ours is tagged at CreateRole, before CloudFormation
                # attaches managed policies.
                "Condition": {
                    "ArnEquals": {"iam:PolicyARN": arns},
                    "StringEquals": {f"aws:ResourceTag/{MANAGED_TAG_KEY}": "true"},
                },
            },
            {
                # The pre-deploy existence check: a read of these policies' metadata
                # and nothing else.
                "Sid": HOST_POLICY_READ_SID,
                "Effect": "Allow",
                "Action": "iam:GetPolicy",
                "Resource": arns,
            },
        ],
    }
    doc = in_partition(doc, partition)
    if _policy_chars(doc) > MANAGED_POLICY_MAX_CHARS:
        doc["Statement"] = [s for s in doc["Statement"] if s["Sid"] != HOST_POLICY_READ_SID]
    return doc


def grants_host_policy_read(doc: dict[str, Any] | None) -> bool:
    """True when the addendum *doc* lets the launcher read the host policies.

    False for ``None`` and for an addendum whose read did not fit IAM's cap: a
    launch under it cannot ask IAM first whether the account holds them.
    """
    if doc is None:
        return False
    return any(stmt.get("Sid") == HOST_POLICY_READ_SID for stmt in doc["Statement"])


def policy_document(partition: str = "aws") -> dict[str, Any]:
    """Return the least-privilege customer-managed policy for the launcher."""
    statements: list[dict[str, Any]] = [
        {
            # Stack-mutating verbs scoped to kirocrew-* stacks so the applied
            # policy can't create/update/delete UNRELATED stacks.
            "Sid": "CloudFormationStackMutate",
            "Effect": "Allow",
            "Action": [
                "cloudformation:CreateStack",
                "cloudformation:UpdateStack",
                "cloudformation:DeleteStack",
                "cloudformation:DescribeStacks",
                "cloudformation:DescribeStackEvents",
                "cloudformation:DescribeStackResources",
            ],
            "Resource": f"arn:aws:cloudformation:*:*:stack/{STACK_PREFIX}*/*",
        },
        {
            # Change-set verbs (`aws cloudformation deploy` always goes through a
            # change set) authorize on the change-set ARN
            # (changeSet/<name>/<id>), NOT just the stack ARN — scoping only to
            # stack/* would deny the launch under the generated policy. Grant
            # BOTH the changeSet and stack ARN forms, still kirocrew-*-scoped.
            "Sid": "CloudFormationChangeSet",
            "Effect": "Allow",
            "Action": [
                "cloudformation:CreateChangeSet",
                "cloudformation:ExecuteChangeSet",
                "cloudformation:DescribeChangeSet",
                "cloudformation:DeleteChangeSet",
            ],
            "Resource": [
                f"arn:aws:cloudformation:*:*:changeSet/{STACK_PREFIX}*/*",
                f"arn:aws:cloudformation:*:*:stack/{STACK_PREFIX}*/*",
            ],
        },
        {
            # Account-wide read-only discovery that can't be resource-scoped. Four
            # statements — CloudFormation read (ListStacks enumerates,
            # GetTemplateSummary validates a template body before a stack exists),
            # the tagging API (`kirocrew cloud list` discovers instances), the EC2
            # Describe* set, and the Route53 DNS preflight — all share Effect=Allow,
            # Resource="*" and no Condition, so they are ONE statement. Merging them
            # is permission-neutral (identical effective tuple set) and keeps the
            # policy under IAM's 6,144-char managed-policy cap; every action here is
            # read-only, so the shared "*" resource grants nothing a split wouldn't.
            #
            # NB (Route53DnsPreflight): a private hosted zone bound to the target
            # VPC can be authoritative for a host the bootstrap downloads from,
            # which makes the install fail on NXDOMAIN with no fallthrough to
            # public DNS. The launch degrades gracefully without
            # route53:ListHostedZonesByVPC — it just loses the early warning —
            # so it is safe to omit on an older policy.
            # ListHostedZonesByVPC does not support resource-level permissions.
            #
            # ec2:Describe* is one wildcard, not a list: CloudFormation's EC2
            # handlers call about twenty Describe actions (see the pinned schema
            # lists in test/fixtures/cfn_schema_handler_permissions.json), none
            # take resource-level scoping, and listing them breaks the 6,144
            # cap. The trade: the launcher can read EC2 metadata across the
            # account; it gains no write. The Describe calls that return secrets
            # (instance and launch-template user data, Spot launch specs, VPN
            # pre-shared keys, account-wide tag values) are cut back out by DenyForeignUserData and
            # DenySecretReads below.
            # ssm:DescribeAssociation / ListAssociations are the Instance
            # handler's association reads.
            "Sid": "CloudFormationAndResourceDiscovery",
            "Effect": "Allow",
            "Action": [
                "cloudformation:ListStacks",
                "cloudformation:GetTemplateSummary",
                "tag:GetResources",
                "ec2:Describe*",
                "ssm:DescribeAssociation",
                "ssm:ListAssociations",
                "route53:ListHostedZonesByVPC",
                # Session/instance status reads (see the note further down).
                "ssm:DescribeInstanceInformation",
                "ssm:DescribeSessions",
                "ssm:GetConnectionStatus",
                "ssm:GetCommandInvocation",
                "sts:GetCallerIdentity",
            ],
            "Resource": "*",
        },
        {
            # ec2:RunInstances — request-tag-gated on the NEW instance only.
            #
            # RunInstances authorizes PER-RESOURCE across every ARN the call
            # touches: the new instance/volume/network-interface it creates AND the
            # pre-existing image/subnet/security-group it references. aws:RequestTag
            # is evaluated per-resource, so requiring kirocrew:managed=true on the
            # WHOLE action denies the launch — the referenced (existing, untagged)
            # security group + subnet + AMI don't carry the request tag, and this
            # template's TagSpecifications tag only the INSTANCE (not the volume or
            # ENI). Empirically confirmed with a least-privilege assume-role
            # `run-instances --dry-run`: a blanket request-tag on `security-group/*`
            # DENIED an otherwise-correct tagged launch on the referenced SG.
            #
            # So: the request-tag condition applies ONLY to `instance/*` (the one
            # resource CFN tags and the only one an escalation cares about — a
            # leaked credential can't RunInstances an UNtagged instance, which
            # would sit outside the tag-gated Stop/Terminate statements). All the
            # other ARNs a launch legitimately needs (its own volume/ENI + the
            # referenced image/subnet/SG/key-pair) are granted WITHOUT the
            # condition — they can't create a tag-gated resource on their own (the
            # volume/ENI exist only as sub-resources of the tagged instance in the
            # same call; the rest are read-only references). Validated end-to-end
            # with a live CREATE_COMPLETE + SSM Online launch (admin launches
            # bypass the policy, so the dry-run/harness is the condition oracle).
            "Sid": "Ec2RunInstancesTaggedInstance",
            "Effect": "Allow",
            "Action": ["ec2:RunInstances"],
            "Resource": "arn:aws:ec2:*:*:instance/*",
            "Condition": {"StringEquals": {f"aws:RequestTag/{MANAGED_TAG_KEY}": "true"}},
        },
        {
            "Sid": "Ec2RunInstancesSupportingResources",
            "Effect": "Allow",
            "Action": ["ec2:RunInstances"],
            "Resource": [
                "arn:aws:ec2:*:*:volume/*",
                "arn:aws:ec2:*:*:network-interface/*",
                "arn:aws:ec2:*:*:subnet/*",
                "arn:aws:ec2:*:*:security-group/*",
                "arn:aws:ec2:*:*:key-pair/*",
                "arn:aws:ec2:*:*:elastic-ip/*",
                "arn:aws:ec2:*::image/*",
                "arn:aws:ec2:*::snapshot/*",
            ],
        },
        {
            # ec2:CreateSecurityGroup — request-tag-gated on the NEW security group.
            # CreateSecurityGroup creates the SG (tagged kirocrew:managed=true at
            # creation by the template's TagSpecifications) and authorizes against
            # the target vpc/*. Require the request tag on `security-group/*` (so a
            # leaked credential can't create an UNtagged SG that escapes the
            # tag-gated Authorize/Delete statements) and allow `vpc/*` unconditioned
            # (pre-existing, referenced, not tagged by this call). Validated with
            # the least-privilege `create-security-group --dry-run`.
            "Sid": "Ec2CreateSecurityGroupTagged",
            "Effect": "Allow",
            "Action": ["ec2:CreateSecurityGroup"],
            "Resource": "arn:aws:ec2:*:*:security-group/*",
            "Condition": {"StringEquals": {f"aws:RequestTag/{MANAGED_TAG_KEY}": "true"}},
        },
        {
            "Sid": "Ec2CreateSecurityGroupVpc",
            "Effect": "Allow",
            "Action": ["ec2:CreateSecurityGroup"],
            "Resource": "arn:aws:ec2:*:*:vpc/*",
        },
        {
            # Tag-gated mutation of resources managed by Kiro Crew: SG-rule
            # mutation, the destructive SG/tag verbs, and instance lifecycle. All
            # three share the same Effect + Resource ("*") + Condition
            # (aws:ResourceTag/kirocrew:managed=true), so they are ONE statement —
            # merging them is permission-neutral (identical effective tuple set)
            # and keeps the policy under IAM's 6,144-char managed-policy cap. The
            # tag gate means a leaked launcher credential can't Authorize/Revoke
            # rules on, delete/retag, or stop/terminate an UNRELATED (untagged)
            # resource; the stack's SG + instance carry kirocrew:managed=true from
            # creation (TagSpecifications), so CFN's own calls still authorize.
            # RevokeSecurityGroupEgress is required: before CloudFormation applies
            # the template's declared SecurityGroupEgress it revokes the implicit
            # allow-all egress rule EC2 adds to every new VPC security group.
            "Sid": "Ec2ManagedResourceMutateTagged",
            "Effect": "Allow",
            "Action": [
                "ec2:AuthorizeSecurityGroupEgress",
                "ec2:AuthorizeSecurityGroupIngress",
                "ec2:RevokeSecurityGroupEgress",
                "ec2:RevokeSecurityGroupIngress",
                "ec2:DeleteSecurityGroup",
                "ec2:DeleteTags",
                "ec2:StopInstances",
                "ec2:StartInstances",
                "ec2:TerminateInstances",
                "ec2:RebootInstances",
            ],
            "Resource": "*",
            "Condition": {"StringEquals": {f"aws:ResourceTag/{MANAGED_TAG_KEY}": "true"}},
        },
        {
            # Tagging is allowed ONLY as part of a create operation
            # (RunInstances / CreateSecurityGroup) via the ec2:CreateAction
            # condition. Without this, ec2:CreateTags on "*" would let a leaked
            # launcher credential tag ANY existing EC2 resource with
            # kirocrew:managed=true and thereby bring it under the tag-gated
            # Stop/Terminate/DeleteSecurityGroup statements below — subverting
            # the very control those tags gate. CFN tags the instance + SG at
            # creation (TagSpecifications in the create call), so this covers the
            # legitimate path while blocking standalone re-tagging.
            "Sid": "Ec2TagOnCreate",
            "Effect": "Allow",
            "Action": ["ec2:CreateTags"],
            "Resource": "*",
            "Condition": {
                "StringEquals": {
                    "ec2:CreateAction": ["RunInstances", "CreateSecurityGroup"],
                }
            },
        },
        {
            # Role create MUST carry our SHARED, PRE-CREATED permissions boundary.
            # iam:CreateRole is the enforcement point: a kirocrew-ec2-* role can
            # ONLY be created WITH our permissions boundary (iam:PermissionsBoundary
            # must ArnLike-match arn:...:policy/kirocrew-ec2-boundary). Because the
            # boundary is a single content-fixed policy the launcher creates ONCE
            # and can never re-version/delete (see IamInstanceBoundaryCreateOnce),
            # this ceiling is real even against a leaked LAUNCHER credential: it
            # can't author a permissive boundary at that name (CreatePolicy on an
            # existing name fails EntityAlreadyExists), so any role it creates is
            # capped to SSM-core + source read. A boundary set at creation can't be
            # removed by PutRolePolicy (only DeleteRolePermissionsBoundary does
            # that, which we don't grant), so every such role stays permanently
            # capped — even if an admin inline policy is later added, its EFFECTIVE
            # permissions can't exceed the boundary.
            #
            # NB: ArnLike (NOT StringEquals) — the condition value is a wildcard
            # ARN pattern (the account id is a `*` so one printed policy works in
            # any account); StringEquals does literal matching and would never
            # match a real boundary ARN, denying CreateRole entirely.
            #
            # Two EXACT names, no wildcard: the base boundary every default launch
            # uses, and the opt-in KMS-session boundary (`--ssm-kms-key`). Both
            # are content-fixed and created only by IamInstanceBoundaryCreateOnce.
            "Sid": "IamCreateRoleWithBoundary",
            "Effect": "Allow",
            "Action": ["iam:CreateRole"],
            "Resource": INSTANCE_ROLE_ARN,
            "Condition": {
                "ArnLike": {
                    "iam:PermissionsBoundary": [
                        f"arn:aws:iam::*:policy/{BOUNDARY_NAME}",
                        f"arn:aws:iam::*:policy/{KMS_BOUNDARY_NAME}",
                    ]
                }
            },
        },
        {
            # PutRolePolicy is scoped to the kirocrew-ec2-* role ARN AND gated on
            # the role carrying our creation tag (aws:ResourceTag/
            # kirocrew:managed=true). The name-prefix scope alone let a leaked
            # launcher credential target a PRE-EXISTING kirocrew-ec2-* role that a
            # third party created out-of-band WITHOUT our permissions boundary,
            # inline an admin policy, and pass it to EC2. The tag condition makes
            # that non-spoofable: only a role WE created via CreateRole (which
            # applies Tags atomically — see the template's InstanceRole.Tags) is
            # tagged kirocrew:managed=true, and CreateRole is boundary-gated
            # (IamCreateRoleWithBoundary). A foreign same-named role won't match.
            #
            # NB: the role is tagged AT CreateRole (Tags is a CreateRole
            # parameter), so there is NO untagged window before CFN's subsequent
            # PutRolePolicy — the condition is satisfied on the legitimate deploy
            # path (validated live: role created+tagged+inline-policy'd, SSM
            # Online). We do NOT add an iam:PermissionsBoundary condition here:
            # that key isn't in PutRolePolicy's request context, so it would deny
            # the call. aws:ResourceTag (not iam:ResourceTag) — verified with the
            # IAM policy simulator that PutRolePolicy honors the global key.
            #
            # iam:TagRole is MERGED into this statement: it shares the exact same
            # Effect + Resource (the kirocrew-ec2-* role ARN) + Condition
            # (aws:ResourceTag/kirocrew:managed=true), so combining them is
            # permission-neutral and helps keep the policy under IAM's 6,144-char
            # cap. TagRole is REQUIRED because CloudFormation's CreateRole passes
            # the role's Tags inline (the template's InstanceRole.Tags), and AWS
            # authorizes that inline tagging as iam:TagRole (see AWS docs
            # id_tags_roles.html) — without it the boundary-gated CreateRole fails
            # 403 and the launch can't tag the role kirocrew:managed=true. The
            # aws:ResourceTag gate is the non-spoofable distinguisher, proven live
            # with a least-privilege assumed-role principal:
            #   * (a) A boundary-gated CreateRole WITH inline Tags is ALLOWED: at
            #     CreateRole, AWS evaluates the embedded TagRole authorization with
            #     aws:ResourceTag reflecting the tags BEING applied, so the
            #     kirocrew:managed=true tag is already "present" in context → match.
            #   * (b) A STANDALONE tag-role on a pre-existing unbounded victim
            #     (which does NOT yet carry kirocrew:managed) is DENIED — the key
            #     is absent/mismatched → no match. So the launcher can tag roles it
            #     is creating (which already carry the tag) but CANNOT add the
            #     managed tag to a role that lacks it — which is what keeps the
            #     PutRolePolicy tag gate non-spoofable.
            # NB: we do NOT use iam:PermissionsBoundary here — validated live that
            # AWS does NOT propagate that key into the CreateRole-embedded TagRole
            # check (it DENIED case (a)); aws:ResourceTag is the key that works.
            "Sid": "IamPutRolePolicyAndTagRoleOnManaged",
            "Effect": "Allow",
            "Action": ["iam:PutRolePolicy", "iam:TagRole"],
            "Resource": INSTANCE_ROLE_ARN,
            "Condition": {"StringEquals": {f"aws:ResourceTag/{MANAGED_TAG_KEY}": "true"}},
        },
        {
            # Non-escalating role/profile management (no boundary condition
            # needed: none of these can widen the role's permissions).
            #
            # NB: iam:TagRole is NOT here — it is tag-gated in the merged
            # IamPutRolePolicyAndTagRoleOnManaged statement above. Leaving it
            # unconditioned here would DEFEAT the aws:ResourceTag gate on
            # PutRolePolicy:
            # a leaked launcher credential could TAG a pre-existing, out-of-band,
            # unbounded kirocrew-ec2-* role as kirocrew:managed=true, then inline
            # admin + pass it to EC2. The tag is only non-spoofable if the same
            # policy can't apply it to an arbitrary role.
            "Sid": "IamRoleForInstance",
            "Effect": "Allow",
            "Action": [
                "iam:DeleteRole",
                "iam:GetRole",
                "iam:ListAttachedRolePolicies",
                "iam:ListRolePolicies",
                "iam:GetRolePolicy",
                "iam:DeleteRolePolicy",
                "iam:CreateInstanceProfile",
                "iam:DeleteInstanceProfile",
                "iam:GetInstanceProfile",
                "iam:AddRoleToInstanceProfile",
                "iam:RemoveRoleFromInstanceProfile",
            ],
            "Resource": [
                INSTANCE_ROLE_ARN,
                LEGACY_ROLE_ARN,
                f"arn:aws:iam::*:instance-profile/{ROLE_NAME_PREFIX}*",
            ],
        },
        {
            # The SHARED, IMMUTABLE instance permissions boundary. The launcher
            # CODE (source.ensure_instance_boundary) creates this ONCE, idempotently
            # (tolerating EntityAlreadyExists), from a content-fixed document — it
            # is NOT created per-launch by CloudFormation anymore. We grant ONLY
            # CreatePolicy + GetPolicy + GetPolicyVersion, scoped to the EXACT
            # boundary name (no wildcard suffix):
            #   * GetPolicy — check whether the boundary already exists + read its
            #     default version id.
            #   * GetPolicyVersion — read the existing boundary's document so the
            #     launcher can VERIFY it matches the content-fixed document before
            #     reusing it (source._verify_boundary_content); a permissive
            #     boundary seeded at this name is detected + refused, not trusted.
            #   * CreatePolicy — create it the first time.
            # We deliberately do NOT grant CreatePolicyVersion / DeletePolicyVersion
            # / DeletePolicy / SetDefaultPolicyVersion. That is the crux of the fix:
            # CreatePolicy on a FIXED name fails with EntityAlreadyExists once the
            # boundary exists, and without a version/delete verb a holder of the
            # generated policy CANNOT replace the content of an existing boundary —
            # only (harmlessly) try to re-create the identical one. So the ceiling
            # is immutable against a leaked launcher credential, not just against
            # the on-box agent.
            #
            # Residual (see security model in docs/system-specs/modules/cloud.md):
            # the first CreatePolicy
            # is a first-write race, but now for AVAILABILITY only — the launcher
            # verifies the existing boundary's content and FAILS CLOSED on a
            # mismatch, so a permissive boundary seeded at this name is refused
            # (it can never under-cap a role), it can only block launches (a DoS).
            # Operators who want to eliminate even that pre-create the boundary as an
            # admin (kirocrew cloud iam-boundary) and remove the iam:CreatePolicy
            # action from this statement — the launcher then only *references* the
            # boundary ARN. The statement itself stays: its two read verbs are what
            # every launch uses to verify the boundary before reusing it, so a
            # launcher without them cannot launch at all.
            "Sid": "IamInstanceBoundaryCreateOnce",
            "Effect": "Allow",
            "Action": [
                "iam:CreatePolicy",
                "iam:GetPolicy",
                "iam:GetPolicyVersion",
            ],
            # Two EXACT names, never a prefix. `policy/kirocrew-*` would let a
            # leaked launcher credential author any policy whose name started that
            # way and then attach it, which is the whole escalation this statement
            # is shaped to prevent. The Fargate crew boundary is listed beside the
            # EC2 one because it is created the same way -- once, content-fixed,
            # never re-versioned -- and needs the same three verbs and no others.
            "Resource": [
                f"arn:aws:iam::*:policy/{BOUNDARY_NAME}",
                f"arn:aws:iam::*:policy/{CREW_BOUNDARY_NAME}",
                f"arn:aws:iam::*:policy/{CREW_EXEC_BOUNDARY_NAME}",
            ],
        },
        {
            # The opt-in KMS-session boundary is READ only: an admin creates it
            # (`kirocrew cloud iam-boundary --ssm-kms`). A CreatePolicy grant here
            # would leave the name claimable in every account that never opts in,
            # and a leaked launcher credential could then author a permissive
            # policy at it and create a role capped by that (CreateRole accepts
            # this name). The two reads let a --ssm-kms-key launch verify the
            # admin-made boundary's content before using it.
            "Sid": "IamKmsBoundaryRead",
            "Effect": "Allow",
            "Action": ["iam:GetPolicy", "iam:GetPolicyVersion"],
            "Resource": f"arn:aws:iam::*:policy/{KMS_BOUNDARY_NAME}",
        },
        {
            # Attach/detach are split out and constrained by iam:PolicyARN to the
            # SINGLE AWS-managed policy the template attaches
            # (AmazonSSMManagedInstanceCore). Without this condition, a holder of
            # the launcher policy could AttachRolePolicy AdministratorAccess onto
            # a kirocrew-ec2-* role and pass it to EC2 — a full escalation. The
            # allowlist is a hard cap: no other managed policy can be attached.
            # An edition's host policies are granted by host_policy_document, a
            # separate addendum, never here.
            "Sid": "IamAttachManagedPolicyForInstance",
            "Effect": "Allow",
            "Action": [
                "iam:AttachRolePolicy",
                "iam:DetachRolePolicy",
            ],
            "Resource": [INSTANCE_ROLE_ARN, LEGACY_ROLE_ARN],
            "Condition": {
                "ArnEquals": {
                    "iam:PolicyARN": "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
                }
            },
        },
        {
            # PassRole is scoped to roles under ROLE_PATH and to the EC2 service
            # (iam:PassedToService). AWS documents that aws:ResourceTag does not
            # give reliable results for iam:PassRole, and with that key (or
            # iam:AssociatedResourceArn) as a condition CloudFormation's
            # RunInstances is denied at the Instance resource. The path does the
            # job the tag was meant to do: the launcher's only way to put a role
            # there is the boundary-gated CreateRole, so a pre-existing root-path
            # kirocrew-ec2-* role cannot be passed. The legacy root pattern is
            # deliberately NOT here.
            "Sid": "IamPassRoleToEc2",
            "Effect": "Allow",
            "Action": ["iam:PassRole"],
            "Resource": INSTANCE_ROLE_ARN,
            "Condition": {
                "StringEquals": {"iam:PassedToService": "ec2.amazonaws.com"},
            },
        },
        {
            # The sensitive verbs — StartSession (interactive shell / tunnel)
            # and SendCommand (effectively RCE) — are gated to instances tagged by
            # Kiro Crew so a leaked launcher credential can't open sessions or
            # run commands on every SSM-managed box in the account (mirrors the
            # tag gate on Ec2ManagedResourceMutateTagged). The tag condition is on
            # the instance resource only: SSM documents don't carry our tag, so
            # gating them too would (per-resource evaluation) deny the whole call —
            # the documents are allowed unconditioned in the statement below.
            "Sid": "SsmSessionOnManagedInstances",
            "Effect": "Allow",
            "Action": [
                "ssm:StartSession",
                "ssm:SendCommand",
            ],
            "Resource": "arn:aws:ec2:*:*:instance/*",
            "Condition": {"StringEquals": {f"ssm:resourceTag/{MANAGED_TAG_KEY}": "true"}},
        },
        {
            # The SSM documents used by StartSession/SendCommand. These are
            # AWS-owned, not sensitive, and can't be tag-gated; the instance
            # tag condition above is what constrains WHERE the session/command
            # can actually land.
            "Sid": "SsmSessionDocuments",
            "Effect": "Allow",
            "Action": [
                "ssm:StartSession",
                "ssm:SendCommand",
            ],
            "Resource": [
                "arn:aws:ssm:*::document/AWS-StartPortForwardingSession",
                "arn:aws:ssm:*::document/AWS-RunShellScript",
            ],
        },
        {
            # The Fargate lane's target. A NEW statement rather than a widening of
            # SsmSessionOnManagedInstances above: that one's resource is
            # ``ec2:*:*:instance/*``, which no ECS task ARN can ever match, so
            # editing it would have produced a statement that reads as if it covers
            # both lanes while authorising only one.
            #
            # StartSession ONLY. SendCommand is deliberately absent: RunCommand
            # cannot target an ECS task at all, so granting it here would be a
            # permission with no reachable use -- and the pairing above is what
            # makes it easy to add by reflex.
            #
            # Scoped by CLUSTER NAME PREFIX because this policy is content-fixed: it
            # takes no arguments and is the same text for every deployment, which is
            # why CloudFormationStackMutate scopes to ``stack/kirocrew-*`` rather
            # than to one stack. The base template names its cluster
            # ``kirocrew-crew-<tag>``, so this reaches the crew clusters this
            # launcher creates and nothing else. That is the OUTER bound; the inner one is each crew
            # stack's trust policy, which pins aws:SourceArn to its own exact
            # cluster. The two are not in disagreement -- a caller may address any
            # crew cluster, and only the tasks of one cluster may carry that
            # cluster's roles.
            #
            # Residual, stated rather than papered over: no
            # ``ssm:resourceTag/kirocrew:managed`` condition, unlike the instance
            # statement above. Whether that key is evaluated when the StartSession
            # target is an ECS task ARN is unverified, and an unhonoured condition
            # fails the wrong way here -- it would stop the statement matching and
            # break the lane rather than tighten it. The ARN pattern is the bound
            # until that is measured live.
            "Sid": "SsmSessionOnCrewTasks",
            "Effect": "Allow",
            "Action": [
                "ssm:StartSession",
            ],
            "Resource": "arn:aws:ecs:*:*:task/kirocrew-crew-*/*",
        },
        {
            # StartSession is denied against everything OUTSIDE this lane's own
            # resources. The inversion is the whole point: an enumeration of forbidden
            # documents cannot reach a document that does not exist yet, so an
            # interactive document AWS ships tomorrow falls outside such a list. Here
            # it is denied because it is ABSENT from NotResource, so the class is
            # closed by construction rather than by someone remembering to extend a
            # list.
            #
            # DIRECTION IS LOAD-BEARING. NotResource in a Deny narrows (it denies
            # everything unnamed); the same keyword in an Allow would widen (it would
            # grant everything unnamed), which is why the Fargate templates forbid it
            # outright and why this policy permits it in a Deny alone. That asymmetry
            # is not left to prose: test_no_allow_statement_inverts_its_resource_list
            # fails if any Allow here grows a NotResource.
            #
            # The named resources (START_SESSION_TARGETS) are the lanes' entire
            # legitimate StartSession authorisation context: the port-forward document
            # (the only document start_session ever names -- dashboard/urls.py's
            # SSM_PORT_FORWARD_DOC) and the target of each session lane: EC2, Fargate and
            # a hybrid-activated node. The hybrid node is named here although this
            # policy grants no session on one, because the Lightsail lane's own policy
            # does, and IAM applies this Deny to a principal carrying both. Naming a
            # target only exempts it: a session still needs an Allow, and every
            # document but the port-forward one stays denied. Because EVERY resource a
            # real port-forward presents is named here, this Deny cannot match a
            # legitimate call -- which holds whichever subset of them IAM evaluates,
            # and is what makes the inversion safe.
            #
            # AWS-RunShellScript is deliberately ABSENT. It is a SendCommand document,
            # this Deny's Action is StartSession alone, so SendCommand is untouched
            # while the StartSession half of SsmSessionDocuments' StartSession +
            # SendCommand pairing stops being granted. That pairing was an over-grant
            # the API already refused; the inversion retires it as a side effect
            # instead of leaving it to be reasoned about again.
            #
            # ACCEPTED RISK, stated rather than papered over: if AWS adds a NEW
            # RESOURCE TYPE to the StartSession authorisation context, that resource
            # is not named here, this Deny matches it, and the whole call fails. The
            # same applies if a future edit adds a legitimate StartSession Allow and
            # does not name its resource here. Both fail CLOSED -- the correct
            # direction for a shell boundary -- but they present as an outage rather
            # than as a refusal. That makes this a deliberate operational trade with an
            # owner rather than a hardening to slip into an unrelated change.
            #
            # The Fargate task is permanently shell-capable once enableExecuteCommand
            # is set -- the platform bind-mounts its SSM agent in -- so IAM is the
            # only thing between a principal and a root shell in the container. The
            # load-bearing halves of that are the total absence of ecs:ExecuteCommand
            # and the absence of any interactive-document Allow; this Deny is now a
            # third, and unlike the enumerated version it does not depend on having
            # guessed tomorrow's document names. Port-forwarding needs none of those
            # documents: AWS documents stopping non-ECS-Exec sessions with a Deny on
            # ssm:StartSession scoped to the task, which would be pointless if
            # ecs:ExecuteCommand gated the path.
            "Sid": "DenyStartSessionOutsideTheLane",
            "Effect": "Deny",
            "Action": [
                "ssm:StartSession",
            ],
            "NotResource": list(START_SESSION_TARGETS),
        },
        # The session/instance status reads and sts:GetCallerIdentity sit in
        # CloudFormationAndResourceDiscovery: same Effect, Resource "*", no
        # Condition, so one statement is permission-neutral and keeps the policy
        # under the 6,144 cap. Notes on the status reads:
        #
        #   Read-only session/instance status the launcher actually uses. These
        #   Describe*/Get* calls are read-only and not usefully resource-scoped.
        #
        #   NB: ssm:TerminateSession / ssm:ResumeSession are NOT granted — the
        #   launcher never calls them (the local session-manager-plugin child
        #   owns port-forward teardown; nothing in cloud/ issues
        #   `aws ssm terminate-session`/`resume-session`). Granting them on `*`
        #   would let a leaked launcher credential disrupt UNRELATED SSM sessions
        #   account-wide, and they can't be usefully scoped to caller-owned
        #   sessions here — so we simply drop them (least privilege).
        #
        #   GetCommandInvocation is the ONLY command-history read granted, and
        #   only because run_command() must poll a send-command's result. We do
        #   NOT grant ListCommandInvocations (never called by the launcher):
        #   narrowing the command-history read surface limits how easily a
        #   leaked launcher credential could enumerate command output. The
        #   dashboard token is never in it: cloud/ssm_handout.py hands it over a
        #   port forward and fails closed on a host with no Python, so this only
        #   narrows what else that output may say. The agent chokepoint additionally denies
        #   GetCommandInvocation from an agent session (see cloud.aws).
        {
            "Sid": "SsmAmi",
            "Effect": "Allow",
            "Action": ["ssm:GetParameter", "ssm:GetParameters"],
            "Resource": "arn:aws:ssm:*::parameter/aws/service/*",
        },
        {
            "Sid": "SourceBucket",
            "Effect": "Allow",
            "Action": [
                "s3:CreateBucket",
                # NB: no `s3:HeadBucket` — it isn't a real IAM action name (the
                # HeadBucket API is authorized by s3:ListBucket), and including
                # it makes the printed policy fail to create.
                "s3:PutBucketPublicAccessBlock",
                "s3:PutObject",
                "s3:GetObject",
                "s3:DeleteObject",
                "s3:ListBucket",
            ],
            "Resource": [
                "arn:aws:s3:::kirocrew-src-*",
                "arn:aws:s3:::kirocrew-src-*/*",
            ],
        },
        {
            # ec2:Describe* includes DescribeInstanceAttribute, which returns an
            # instance's user data, and user data often holds bootstrap secrets.
            # CloudFormation's Instance handler reads the attribute of the
            # instance it manages, which carries kirocrew:managed=true, so only
            # reads of every OTHER instance are denied. An explicit Deny cannot
            # be undone by a later Allow.
            "Sid": "DenyForeignUserData",
            "Effect": "Deny",
            "Action": ["ec2:DescribeInstanceAttribute"],
            "Resource": "*",
            "Condition": {"StringNotEquals": {f"aws:ResourceTag/{MANAGED_TAG_KEY}": "true"}},
        },
        {
            # The other ec2:Describe* calls that return secrets: launch-template
            # and Spot launch specifications carry user data, VPN connections
            # carry the pre-shared keys, and DescribeTags lists free-text tag
            # values of every resource in the account. The template and the
            # CLI use none of them (instance discovery goes through
            # tag:GetResources and DescribeInstances), so they are denied
            # outright.
            "Sid": "DenySecretReads",
            "Effect": "Deny",
            "Action": [
                "ec2:DescribeLaunchTemplateVersions",
                "ec2:DescribeSpot*Requests",
                "ec2:DescribeTags",
                "ec2:DescribeVpnConnections",
            ],
            "Resource": "*",
        },
    ]
    # Outside ``aws`` the partition field is the wildcard ``*``: with a concrete
    # ``aws-cn`` or ``aws-us-gov`` this document passes IAM's 6,144-character cap
    # (:data:`MANAGED_POLICY_MAX_CHARS`). A principal acts in its own partition
    # only, so ``*`` there names the same resources.
    return in_partition(  # type: ignore[no-any-return]
        {"Version": "2012-10-17", "Statement": statements},
        partition if partition == "aws" else "*",
    )


def policy_json(partition: str = "aws") -> str:
    """The policy as indented JSON text (what the user pastes into IAM)."""
    return json.dumps(policy_document(partition), indent=2)


def grantable_action(denial: str) -> str:
    """The action AWS's *denial* names, when attaching the launcher policy lifts it, else ``""``.

    A denial that names no ARN is judged by its action alone.
    """
    action = aws.map_missing_action(denial) or ""
    if not action or aws.is_explicit_deny(denial) or aws.is_policy_ceiling(denial):
        return ""
    named = re.search(rf"{re.escape(action)} on resource: (?:\w+ )?\"?(arn:[^\s\"]+)", denial)

    def listed(stmt: dict[str, Any], key: str, value: str) -> bool:
        patterns = stmt.get(key, [])
        patterns = [patterns] if isinstance(patterns, str) else patterns
        return any(fnmatchcase(value, pattern) for pattern in patterns)

    # A denial on a China or GovCloud ARN is judged against the document printed
    # for those partitions (``arn:*:``); every other denial against ``aws``'s.
    china_or_gov = named is not None and named[1].startswith(("arn:aws-cn:", "arn:aws-us-gov:"))
    partition = "*" if china_or_gov else "aws"
    allowed = any(
        stmt["Effect"] == "Allow"
        and listed(stmt, "Action", action)
        and (named is None or listed(stmt, "Resource", named[1]))
        for stmt in policy_document(partition)["Statement"]
    )
    return action if allowed else ""


# The AWS CLI's report of a program it could not exec, e.g.
# ``aws: [ERROR]: [Errno 2] No such file or directory: 'sso-cred-helper'``. Only a bare
# name is captured: a name with a path separator was not looked up on PATH, so the
# PATH advice below would be wrong for it.
_MISSING_PROGRAM_RE = re.compile(r"\[Errno 2\] No such file or directory: (['\"])([^'\"/\\\s]+)\1")


def missing_credential_helper(stderr: str) -> str:
    """The bare program name an ``aws`` call could not find, or "".

    During credential resolution the program the CLI runs by name is the profile's
    ``credential_process`` command, which it looks up on its own PATH. A
    GUI-launched gateway hands it a minimal PATH, so a helper installed in a
    per-user directory is not found even though the profile works in a terminal.
    """
    match = _MISSING_PROGRAM_RE.search(stderr or "")
    return match.group(2) if match else ""


def _windows_missing_helper(stderr: str, profile: str) -> str:
    """The profile's bare ``credential_process`` program when Windows could not start it, or "".

    The Windows CLI says ``[WinError 2] The system cannot find the file specified``
    without the program's name, so the name is read back from the profile's own
    setting, under the same bare-name rule as :data:`_MISSING_PROGRAM_RE`.
    """
    if "[WinError 2]" not in stderr:
        return ""
    try:
        rc, out, _err = aws.run_aws(["configure", "get", "credential_process"], profile)
    except aws.CloudActionDenied:
        # Not on the agent-session allowlist: an agent keeps the generic note.
        return ""
    value = out.strip() if rc == 0 else ""
    if value.startswith('"'):
        # The CLI on Windows keeps a double-quoted program whole, spaces included.
        name = value[1:].partition('"')[0]
    else:
        name = (value.split() or [""])[0]
    return "" if "/" in name or "\\" in name else name


def credential_helper_hint(name: str) -> str:
    """What to do when the profile's ``credential_process`` helper is not found."""
    return (
        f"The AWS CLI could not find `{name}` on the gateway's PATH. This is usually "
        "the program the profile's credential_process runs: set an absolute path for "
        f"it in your AWS config (credential_process = /full/path/to/{name} ...), then "
        "retry."
    )


# The Region a Region-rejects-credentials verdict is checked against: every account has it.
_ALWAYS_ENABLED_REGION = "us-east-1"


def cli_missing(rc: int, stderr: str) -> bool:
    """True when the ``aws`` program itself could not be started.

    ``aws.run_aws`` answers 127 with its own text when the spawn fails; the sandbox
    wrapper says "cannot exec aws (No such file or directory)" when it cannot.
    """
    low = (stderr or "").lower()
    return (
        rc == 127 or "aws cli not found" in low or ("cannot exec" in low and "no such file" in low)
    )


def missing_profile(stderr: str) -> str:
    """The profile name the CLI says it could not find ("The config profile (x) could not be
    found"), or "". The name runs to the last ``)`` before "could not be found", so a name
    that holds ``)`` is read whole.

    shortcut: reads the CLI's English text, so a localized CLI falls back to the generic note.
    """
    match = _MISSING_PROFILE_RE.search(stderr or "")
    return match[1].strip() if match else ""


_MISSING_PROFILE_RE = re.compile(r"The config profile \((.*)\) could not be found")


def _region_rejects_credentials(stderr: str, profile: str, region: str) -> bool:
    """True when the chosen Region rejects credentials that work in a default Region.

    ``InvalidClientTokenId`` from STS in the chosen Region reads like bad credentials, so the
    same read-only call is repeated in :data:`_ALWAYS_ENABLED_REGION`. A success there does
    not prove the Region is disabled: an enabled opt-in Region also rejects a session token
    that is valid only in Regions enabled by default, so the note names both.
    """
    if "InvalidClientTokenId" not in (stderr or "") or region in ("", _ALWAYS_ENABLED_REGION):
        return False
    rc, _out, _err = aws.run_aws(
        ["sts", "get-caller-identity", "--output", "json"], profile, _ALWAYS_ENABLED_REGION
    )
    return rc == 0


def plain_credential_failure(rc: int, stderr: str) -> tuple[str, str]:
    """``(cause, note)`` for a failure whose cause needs no further AWS call, else ``("", "")``.

    ``cause`` is ``"cli_missing"`` or ``"profile_not_found"``; ``note`` says what is wrong
    and the fix in plain words, for ``cloud doctor`` and ``cloud list`` as well as the
    dashboard.
    """
    if cli_missing(rc, stderr):
        return "cli_missing", (
            f"The AWS CLI is not installed on this computer. Install it ({aws.AWS_CLI_INSTALL_URL}), "
            "then retry."
        )
    if name := missing_profile(stderr):
        return "profile_not_found", _profile_not_found_note(name)
    return "", ""


def _profile_not_found_note(name: str) -> str:
    """The fix for a missing profile, as commands the reader may paste into any terminal.

    The name comes from the CLI's error text, so it can be an unvalidated ``AWS_PROFILE``.
    A name of the characters :data:`AWS_PROFILE_NAME_RE` allows reads as one plain word in
    POSIX shells, PowerShell and ``cmd.exe`` alike, so it goes into the commands as typed.
    No one quoting is safe in all of those shells for any other name, so the commands leave
    it out and the reader types it at the profile name prompt of ``aws configure sso``.
    """
    if AWS_PROFILE_NAME_RE.match(name):
        return (
            f"There is no AWS profile named {name} on this computer. Run "
            f"`aws configure sso --profile {name}` (or `aws configure --profile {name}`), "
            "then retry."
        )
    return (
        f"There is no AWS profile named {name} on this computer. Run `aws configure sso` "
        "and type that name at its profile name prompt, then retry."
    )


def reachability_check(
    profile: str, region: str = "", *, service_reads: bool = True
) -> dict[str, Any]:
    """Read-only reachability (NOT full verification).

    Confirms the profile resolves (``sts get-caller-identity``) and, unless
    *service_reads* is false, that EC2 + CloudFormation are reachable (harmless
    ``describe`` calls). A lane whose policy grants none of those reads passes
    ``service_reads=False`` so its preflight makes no call its policy refuses. Never
    mutates anything; the first real deploy is the true permission test.
    """
    result: dict[str, Any] = {
        "reachable": False,
        "account": "",
        "arn": "",
        "ec2_reachable": False,
        "cloudformation_reachable": False,
        "ssm_reachable": False,
        "note": "",
        "detail": "",
        "cause": "",
        "profile_missing": "",
        "credential_helper_missing": "",
        "env_credentials": False,
    }
    rc, out, err = aws.run_aws(["sts", "get-caller-identity", "--output", "json"], profile, region)
    if rc != 0:
        result["detail"] = (err or "could not resolve credentials").strip()[:300]
        helper = missing_credential_helper(err) or _windows_missing_helper(err, profile)
        result["credential_helper_missing"] = helper
        env_hint = aws.env_credentials_hint()
        # An explicit --profile drops the CLI's environment-credential step.
        result["env_credentials"] = not profile and bool(env_hint)
        cause, note = plain_credential_failure(rc, err)
        if not cause and _region_rejects_credentials(err, profile, region):
            cause = "region_rejects_credentials"
            note = (
                f"Region {region} rejected these credentials (AWS reports an invalid security "
                f"token), but they work in {_ALWAYS_ENABLED_REGION}. Either {region} is not "
                "enabled for this AWS account, or the session token is valid only in Regions "
                f"enabled by default. Pick another Region, enable {region} in the account "
                "settings, or make STS global endpoint tokens valid in all Regions in the IAM "
                "account settings."
            )
        result["cause"] = cause
        result["profile_missing"] = missing_profile(err)
        result["note"] = (
            note
            or env_hint
            or (
                credential_helper_hint(helper)
                if helper
                else (
                    "Profile did not resolve — run `aws configure sso --profile <name>` "
                    "(or `aws configure --profile <name>`) and retry."
                )
            )
        )
        return result
    try:
        ident = json.loads(out or "{}")
        result["account"] = ident.get("Account", "")
        result["arn"] = ident.get("Arn", "")
    except json.JSONDecodeError:
        pass
    result["reachable"] = True
    if not service_reads:
        result["denied_reads"] = []
        return result

    ec2_rc, _o, _e = aws.run_aws(
        ["ec2", "describe-vpcs", "--max-results", "5", "--output", "json"], profile, region
    )
    result["ec2_reachable"] = ec2_rc == 0
    cf_rc, _o2, _e2 = aws.run_aws(
        ["cloudformation", "list-stacks", "--output", "json"], profile, region
    )
    result["cloudformation_reachable"] = cf_rc == 0
    ssm_rc, _o3, _e3 = aws.run_aws(
        ["ssm", "describe-instance-information", "--max-results", "5", "--output", "json"],
        profile,
        region,
    )
    result["ssm_reachable"] = ssm_rc == 0

    result["note"] = (
        "Access reachable (not fully verified — create/write and PassRole perms "
        "can't be checked without writing). The first launch is the real test; on "
        "AccessDenied the exact missing action is reported."
    )
    return result
