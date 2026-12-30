"""A fake AWS for the Lightsail lane's tests: as strict as the service, never kinder.

Every call the engine makes is first authorized against the launcher policy the product
PRINTS (``iam_lightsail.launcher_policy_document()``), by a small evaluator of exactly the
statement shapes that document uses, so a grant missing from the printed policy is a
refused call here as it is in a real account. Then the call is answered from a small world
(instances, activations, nodes, the node role, the source bucket), and the world refuses
what the service refused on a real machine, with the service's own words:

* a tagged ``CreateInstances`` is also authorized as ``lightsail:TagResource`` on the
  literal ``Instance/*``, and every later call on an instance names its generated id;
* an explicit Deny refuses before any Allow, in the service's words for it;
* ``DescribeInstanceInformation`` refuses a tag or inventory filter next to any other;
* ``PutInstancePublicPorts`` is refused while the instance is ``pending``;
* a describe of a deleted activation answers no row.

The fake clock is the world's: the engine's ``sleep`` and ``clock`` drive it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Optional

from kiro_crew.cloud import iam_lightsail
from kiro_crew.cloud.aws import AWSError

ACCOUNT = "000000000000"
REGION = "us-east-1"
PRINCIPAL = f"arn:aws:sts::{ACCOUNT}:assumed-role/launcher/session"
EC2_ID = "i-0a1b2c3d4e5f60718"
ROLE_ID = "AROAEXAMPLEROLEID0000"
#: Seconds a new instance stays ``pending`` on the fake clock.
PENDING_SECS = 12.0
#: Seconds from ``running`` to its agent coming online.
ONLINE_AFTER_SECS = 20.0

MIXED_FILTERS = (
    "An error occurred (ValidationException) when calling the DescribeInstanceInformation "
    "operation: Cannot mix tag or inventory filter with any other filter"
)
IN_TRANSITION = (
    "An error occurred (InvalidInputException) when calling the PutInstancePublicPorts "
    "operation: You cannot change the ports of an instance while it is in transition."
)


def _service_error(code: str, operation: str, text: str) -> AWSError:
    stderr = f"An error occurred ({code}) when calling the {operation} operation: {text}"
    return AWSError(f"{operation} failed: {stderr}", stderr=stderr)


def _denied(operation: str, action: str, resource: str, *, explicit: bool = False) -> AWSError:
    why = (
        "with an explicit deny in an identity-based policy"
        if explicit
        else f"because no identity-based policy allows the {action} action"
    )
    text = f"User: {PRINCIPAL} is not authorized to perform: {action} on resource: {resource} {why}"
    return _service_error("AccessDeniedException", operation, text)


# ── the policy evaluator ──


def _as_list(value: Any) -> list:
    return list(value) if isinstance(value, (list, tuple)) else [value]


def wildcard(pattern: str) -> "re.Pattern[str]":
    """*pattern* as IAM reads it: ``*`` any run of characters (``/`` and ``:`` included),
    ``?`` exactly one, everything else literal and case-sensitive."""
    parts = (".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.compile("".join(parts) + r"\Z", re.DOTALL)


def _matches(patterns: Any, value: str) -> bool:
    return any(wildcard(p).match(value) for p in _as_list(patterns))


def _condition_holds(condition: dict, ctx: dict) -> bool:
    for operator, pairs in condition.items():
        for key, wanted in pairs.items():
            wanted = _as_list(wanted)
            if operator == "StringEquals":
                if ctx.get(key) not in wanted:
                    return False
            elif operator == "StringLike":
                if not _matches(wanted, str(ctx.get(key, ""))) or key not in ctx:
                    return False
            elif operator == "ForAllValues:StringEquals":
                if any(v not in wanted for v in ctx.get(key, [])):
                    return False
            else:
                return False  # an operator this evaluator does not know never holds
    return True


def _applies(statement: dict, action: str, resource: str, ctx: dict) -> bool:
    if not _matches(statement["Action"], action):
        return False
    if "Resource" in statement and not _matches(statement["Resource"], resource):
        return False
    if "NotResource" in statement and _matches(statement["NotResource"], resource):
        return False
    return _condition_holds(statement.get("Condition", {}), ctx)


#: What :func:`decide` answers.
ALLOW = "allow"
EXPLICIT_DENY = "explicit_deny"
NO_ALLOW = "no_allow"


def decide(doc: dict, action: str, resource: str, ctx: Optional[dict] = None) -> str:
    """*doc*'s answer for *action* on *resource*: an explicit Deny first, then any Allow."""
    ctx = ctx or {}
    statements = doc["Statement"]
    if any(s["Effect"] == "Deny" and _applies(s, action, resource, ctx) for s in statements):
        return EXPLICIT_DENY
    if any(s["Effect"] == "Allow" and _applies(s, action, resource, ctx) for s in statements):
        return ALLOW
    return NO_ALLOW


def allowed(doc: dict, action: str, resource: str, ctx: Optional[dict] = None) -> bool:
    """Whether *doc* allows *action* on *resource*."""
    return decide(doc, action, resource, ctx) == ALLOW


def _tag_ctx(tags: dict) -> dict:
    ctx: dict = {f"aws:RequestTag/{k}": v for k, v in tags.items()}
    ctx["aws:TagKeys"] = list(tags)
    return ctx


def _resource_ctx(tags: dict, prefix: str = "aws:ResourceTag") -> dict:
    return {f"{prefix}/{k}": v for k, v in tags.items()}


def _parse_tags(values: list[str], *, lower: bool) -> dict:
    key, value = ("key=", ",value=") if lower else ("Key=", ",Value=")
    tags: dict = {}
    for item in values:
        if item.startswith(key) and value in item:
            k, _, v = item[len(key) :].partition(value)
            tags[k] = v
    return tags


def _after(args: list[str], flag: str) -> list[str]:
    """The values after *flag* up to the next ``--`` flag."""
    if flag not in args:
        return []
    out = []
    for item in args[args.index(flag) + 1 :]:
        if item.startswith("--"):
            break
        out.append(item)
    return out


def _arg(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


# ── the world ──


@dataclass
class Instance:
    name: str
    tags: dict
    created_at: float
    ports: list = field(default_factory=lambda: ["22/tcp", "80/tcp"])
    ports_closed_at: float = 0.0
    ec2_id: str = EC2_ID
    #: The generated id the service names the instance by once it exists.
    arn_id: str = "5f0c2a7e-0000-4000-8000-000000000000"
    #: ``get-instance``'s ``addOns`` rows (an owner may turn on automatic snapshots).
    add_ons: list = field(default_factory=list)


class World:
    """The account, as the fake ``aws`` and the fake Run Command see it."""

    def __init__(self, policy: Optional[dict] = None, node_policy: Optional[dict] = None) -> None:
        self.policy = policy if policy is not None else iam_lightsail.launcher_policy_document()
        self.node_policy = (
            node_policy if node_policy is not None else iam_lightsail.node_policy_document(ACCOUNT)
        )
        self.now = 1000.0
        self.argv: list[list[str]] = []
        self.instances: dict[str, Instance] = {}
        self.activations: dict[str, dict] = {}
        self.nodes: list[dict] = []
        self.objects: dict[str, bytes] = {}
        #: Older versions a versioned bucket keeps of a key, by key.
        self.versions: dict[str, list[str]] = {}
        self.fail: dict[tuple, AWSError] = {}
        self.role_present = True
        self.attached: list = []
        self.foreign_node = False
        self.never_online = False
        self.sticky_delete = False
        #: A service that names the new instance's id at create, not ``Instance/*``.
        self.create_names_instance = False
        #: Accepted port closes that Lightsail drops before they take effect.
        self.dropped_closes = 0
        self.crash_after: Optional[tuple[str, int]] = None
        self._seq = 0

    # the clock
    def sleep(self, secs: float) -> None:
        self.now += secs

    def clock(self) -> float:
        return self.now

    # a crash, to model a gateway restart: raised after the named call took effect
    def _maybe_crash(self, op: str) -> None:
        if self.crash_after and self.crash_after[0] == op:
            left = self.crash_after[1] - 1
            if left <= 0:
                self.crash_after = None
                raise Crash(op)
            self.crash_after = (op, left)

    def ops(self) -> list[str]:
        return [" ".join(a[:2]) for a in self.argv]

    def _authorize(self, operation: str, action: str, resource: str, ctx: dict) -> None:
        verdict = decide(self.policy, action, resource, ctx)
        if verdict != ALLOW:
            raise _denied(operation, action, resource, explicit=verdict == EXPLICIT_DENY)

    def __call__(self, args: list[str], profile: str, region: str, **kw: Any) -> Any:
        self.argv.append(list(args))
        op = tuple(args[:2])
        if op in self.fail:
            raise self.fail[op]
        handler = getattr(self, "_" + "_".join(a.replace("-", "_") for a in op))
        answer = handler(args)
        self._maybe_crash(" ".join(op))
        return answer

    def _instance_state(self, inst: Instance) -> str:
        return "pending" if self.now - inst.created_at < PENDING_SECS else "running"

    def _new_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}{self._seq:012x}"

    # sts / iam
    def _sts_get_caller_identity(self, args):
        self._authorize("GetCallerIdentity", "sts:GetCallerIdentity", "*", {})
        return {"Account": ACCOUNT, "Arn": PRINCIPAL}

    def _role_arn(self) -> str:
        return f"arn:aws:iam::{ACCOUNT}:role/{iam_lightsail.NODE_ROLE_NAME}"

    def _iam_get_role(self, args):
        self._authorize("GetRole", "iam:GetRole", self._role_arn(), {})
        if not self.role_present:
            raise _service_error("NoSuchEntity", "GetRole", "The role cannot be found.")
        return {
            "Role": {
                "RoleId": ROLE_ID,
                "AssumeRolePolicyDocument": iam_lightsail.node_trust_document(ACCOUNT),
            }
        }

    def _iam_list_role_policies(self, args):
        self._authorize("ListRolePolicies", "iam:ListRolePolicies", self._role_arn(), {})
        return {"PolicyNames": [iam_lightsail.NODE_POLICY_NAME]}

    def _iam_list_attached_role_policies(self, args):
        self._authorize(
            "ListAttachedRolePolicies", "iam:ListAttachedRolePolicies", self._role_arn(), {}
        )
        return {"AttachedPolicies": self.attached}

    def _iam_get_role_policy(self, args):
        self._authorize("GetRolePolicy", "iam:GetRolePolicy", self._role_arn(), {})
        return {"PolicyDocument": self.node_policy}

    # lightsail
    def _lightsail_get_regions(self, args):
        self._authorize("GetRegions", "lightsail:GetRegions", "*", {})
        return {
            "regions": [
                {
                    "name": REGION,
                    "availabilityZones": [{"zoneName": f"{REGION}a", "state": "available"}],
                }
            ]
        }

    def _lightsail_get_blueprints(self, args):
        self._authorize("GetBlueprints", "lightsail:GetBlueprints", "*", {})
        return {"blueprints": [{"blueprintId": "amazon_linux_2023", "isActive": True}]}

    def _lightsail_get_bundles(self, args):
        self._authorize("GetBundles", "lightsail:GetBundles", "*", {})
        return {
            "bundles": [
                {"bundleId": "xlarge_3_0", "isActive": True, "supportedPlatforms": ["LINUX_UNIX"]}
            ]
        }

    def _instance_arn(self, name: str = "") -> str:
        """The resource a call names: the literal ``Instance/*`` for a create, else the
        instance's generated id (an unknown name is checked on a made-up id)."""
        inst = self.instances.get(name)
        if not name:
            return f"arn:aws:lightsail:{REGION}:{ACCOUNT}:Instance/*"
        arn_id = inst.arn_id if inst else "00000000-0000-4000-8000-0000000000ff"
        return f"arn:aws:lightsail:{REGION}:{ACCOUNT}:Instance/{arn_id}"

    def add_instance(self, name: str, tags: Optional[dict] = None) -> Instance:
        """An instance made outside the lane (by hand, in the account)."""
        inst = Instance(
            name,
            dict(tags or {}),
            self.now,
            ec2_id=self._new_id("i-00000"),
            arn_id=self._new_arn_id(),
        )
        self.instances[name] = inst
        return inst

    def _new_arn_id(self) -> str:
        self._seq += 1
        return f"5f0c2a7e-{self._seq:04x}-4000-8000-000000000000"

    def _lightsail_create_instances(self, args):
        tags = _parse_tags(_after(args, "--tags"), lower=True)
        ctx = _tag_ctx(tags)
        self._authorize("CreateInstances", "lightsail:CreateInstances", "*", ctx)
        arn_id = self._new_arn_id()
        if tags:
            # A tagged create is also authorized as TagResource, on the literal Instance/*.
            resource = self._instance_arn()
            if self.create_names_instance:
                resource = resource[:-1] + arn_id
            self._authorize("CreateInstances", "lightsail:TagResource", resource, ctx)
        name = _arg(args, "--instance-names")
        if name in self.instances:
            raise _service_error(
                "InvalidInputException", "CreateInstances", f"Some names are already in use: {name}"
            )
        self.instances[name] = Instance(name, tags, self.now, arn_id=arn_id)
        self.user_data_file = _arg(args, "--user-data")
        return {"operations": []}

    def _lightsail_tag_resource(self, args):
        name = _arg(args, "--resource-name")
        tags = _parse_tags(_after(args, "--tags"), lower=True)
        held = self.instances[name].tags if name in self.instances else {}
        ctx = {**_tag_ctx(tags), **_resource_ctx(held)}
        self._authorize("TagResource", "lightsail:TagResource", self._instance_arn(name), ctx)
        self.instances[name].tags.update(tags)
        return {}

    def _get(self, args, operation: str) -> Instance:
        name = _arg(args, "--instance-name")
        if name not in self.instances:
            raise _service_error(
                "NotFoundException", operation, f"The Instance does not exist: {name}"
            )
        return self.instances[name]

    def _lightsail_put_instance_public_ports(self, args):
        name = _arg(args, "--instance-name")
        tags = self.instances[name].tags if name in self.instances else {}
        self._authorize(
            "PutInstancePublicPorts",
            "lightsail:PutInstancePublicPorts",
            self._instance_arn(name),
            _resource_ctx(tags),
        )
        inst = self._get(args, "PutInstancePublicPorts")
        if self._instance_state(inst) == "pending":
            raise AWSError("put-instance-public-ports failed", stderr=IN_TRANSITION)
        if self.dropped_closes:
            self.dropped_closes -= 1
            return {"operation": {"status": "Started"}}
        inst.ports = json.loads(_arg(args, "--port-infos"))
        if not inst.ports_closed_at:
            inst.ports_closed_at = self.now
        return {}

    def _lightsail_get_instance_state(self, args):
        self._authorize("GetInstanceState", "lightsail:GetInstanceState", "*", {})
        return {"state": {"name": self._instance_state(self._get(args, "GetInstanceState"))}}

    def _lightsail_get_instance(self, args):
        self._authorize("GetInstance", "lightsail:GetInstance", "*", {})
        inst = self._get(args, "GetInstance")
        return {
            "instance": {
                "name": inst.name,
                "arn": self._instance_arn(inst.name),
                "supportCode": f"123456789/{inst.ec2_id}",
                "createdAt": inst.created_at,
                "addOns": list(inst.add_ons),
                "tags": [{"key": k, "value": v} for k, v in inst.tags.items()],
                "networking": {"ports": [{"fromPort": p} for p in inst.ports]},
            }
        }

    def _lightsail_delete_instance(self, args):
        name = _arg(args, "--instance-name")
        tags = self.instances[name].tags if name in self.instances else {}
        self._authorize(
            "DeleteInstance",
            "lightsail:DeleteInstance",
            self._instance_arn(name),
            _resource_ctx(tags),
        )
        self._get(args, "DeleteInstance")
        if not self.sticky_delete:
            del self.instances[name]
        return {}

    # ssm
    def _ssm_create_activation(self, args):
        tags = _parse_tags(_after(args, "--tags"), lower=False)
        ctx = {**_tag_ctx(tags), "iam:PassedToService": "ssm.amazonaws.com"}
        self._authorize("CreateActivation", "ssm:CreateActivation", "*", ctx)
        self._authorize("CreateActivation", "ssm:AddTagsToResource", "*", ctx)
        self._authorize("CreateActivation", "iam:PassRole", self._role_arn(), ctx)
        act = f"{len(self.activations) + 1:08x}-4b5a-6978-8796-a5b4c3d2e1f0"
        self.activations[act] = {
            "ActivationId": act,
            "DefaultInstanceName": _arg(args, "--default-instance-name"),
            "RegistrationsCount": 0,
            "Tags": tags,
        }
        return {"ActivationId": act, "ActivationCode": "Zk9vQmFyQmF6UXV4MTIzNDU2Nzg5MA=="}

    def _ssm_describe_activations(self, args):
        self._authorize("DescribeActivations", "ssm:DescribeActivations", "*", {})
        flt = _arg(args, "--filters")
        key, _, value = flt.partition(",FilterValues=")
        field_name = key.replace("FilterKey=", "")
        column = {"ActivationIds": "ActivationId", "DefaultInstanceName": "DefaultInstanceName"}
        rows = [
            {
                **{k: v for k, v in a.items() if k != "Tags"},
                "Tags": [{"Key": k, "Value": v} for k, v in a["Tags"].items()],
            }
            for a in self.activations.values()
            if a.get(column[field_name]) == value
        ]
        return {"ActivationList": rows}

    def _ssm_delete_activation(self, args):
        self._authorize("DeleteActivation", "ssm:DeleteActivation", "*", {})
        self.activations.pop(_arg(args, "--activation-id"), None)
        return {}

    def register(self) -> None:
        """The host's agent registering through the newest activation (called by time)."""
        if not self.activations:
            return
        act = next(reversed(self.activations.values()))
        if act["RegistrationsCount"]:
            return
        tags = dict(act["Tags"])
        self.nodes.append(
            {
                "InstanceId": self._new_id("mi-0"),
                "ActivationId": act["ActivationId"],
                "PingStatus": "Online",
                "Tags": tags,
                "ec2_id": EC2_ID,
            }
        )
        if self.foreign_node:
            self.nodes.append(
                {
                    "InstanceId": "mi-0ffffffffffffffff",
                    "ActivationId": act["ActivationId"],
                    "PingStatus": "Online",
                    "Tags": tags,
                    "ec2_id": "i-0fffffffffffffff0",
                }
            )
        act["RegistrationsCount"] = 2 if self.foreign_node else 1

    def _settle(self) -> None:
        """Let the newest running instance's agent register once it has had the time."""
        if self.never_online:
            return
        for inst in self.instances.values():
            if self.now - inst.created_at >= PENDING_SECS + ONLINE_AFTER_SECS:
                self.register()

    def _ssm_describe_instance_information(self, args):
        self._authorize("DescribeInstanceInformation", "ssm:DescribeInstanceInformation", "*", {})
        filters = _after(args, "--filters")
        keys = [f.split(",", 1)[0].replace("Key=", "") for f in filters]
        if len(filters) > 1 and any(k.startswith(("tag:", "tag-key", "AWS:")) for k in keys):
            raise AWSError("describe-instance-information failed", stderr=MIXED_FILTERS)
        self._settle()
        rows = list(self.nodes)
        for flt in filters:
            key, _, values = flt.partition(",Values=")
            key = key.replace("Key=", "")
            wanted = values.split(",")
            if key == "ActivationIds":
                rows = [r for r in rows if r["ActivationId"] in wanted]
            elif key == "InstanceIds":
                rows = [r for r in rows if r["InstanceId"] in wanted]
            elif key.startswith("tag:"):
                rows = [r for r in rows if r["Tags"].get(key[4:]) in wanted]
            else:
                raise AWSError("bad filter", stderr=f"unknown filter key {key}")
        return {
            "InstanceInformationList": [
                {k: v for k, v in r.items() if k in ("InstanceId", "ActivationId", "PingStatus")}
                for r in rows
            ]
        }

    def _node(self, node_id: str) -> Optional[dict]:
        return next((n for n in self.nodes if n["InstanceId"] == node_id), None)

    def _ssm_deregister_managed_instance(self, args):
        node_id = _arg(args, "--instance-id")
        node = self._node(node_id) or {"Tags": {}}
        self._authorize(
            "DeregisterManagedInstance",
            "ssm:DeregisterManagedInstance",
            f"arn:aws:ssm:{REGION}:{ACCOUNT}:managed-instance/{node_id}",
            _resource_ctx(node["Tags"], "ssm:resourceTag"),
        )
        self.nodes = [n for n in self.nodes if n["InstanceId"] != node_id]
        return {}

    def authorize_command(self, node_id: str) -> None:
        """What ``ssm:SendCommand`` on *node_id* needs in the printed policy."""
        node = self._node(node_id) or {"Tags": {}}
        self._authorize(
            "SendCommand",
            "ssm:SendCommand",
            f"arn:aws:ssm:{REGION}:{ACCOUNT}:managed-instance/{node_id}",
            _resource_ctx(node["Tags"], "ssm:resourceTag"),
        )
        self._authorize(
            "SendCommand",
            "ssm:SendCommand",
            f"arn:aws:ssm:{REGION}::document/AWS-RunShellScript",
            {},
        )
        self._authorize("GetCommandInvocation", "ssm:GetCommandInvocation", "*", {})

    # s3, as ``source.upload_source`` and ``source.delete_source`` reach it
    BUCKET = f"kirocrew-src-{ACCOUNT}-{REGION}"

    def upload(self, tag: str, profile: str, region: str, *, key: str = "") -> tuple[str, str]:
        for action, resource in (
            ("s3:ListBucket", f"arn:aws:s3:::{self.BUCKET}"),
            ("s3:CreateBucket", f"arn:aws:s3:::{self.BUCKET}"),
            ("s3:PutBucketPublicAccessBlock", f"arn:aws:s3:::{self.BUCKET}"),
            ("s3:PutObject", f"arn:aws:s3:::{self.BUCKET}/{key}"),
        ):
            self._authorize("PutObject", action, resource, {})
        self.argv.append(["s3api", "put-object", "--key", key])
        self.objects[key] = b"source"
        return self.BUCKET, key

    def delete(
        self, tag: str, profile: str, region: str, *, key: str = "", all_versions: bool = False
    ) -> dict:
        self._authorize("DeleteObject", "s3:DeleteObject", f"arn:aws:s3:::{self.BUCKET}/{key}", {})
        self.argv.append(["s3api", "delete-object", "--key", key])
        self.objects.pop(key, None)
        if all_versions:
            bucket = f"arn:aws:s3:::{self.BUCKET}"
            self._authorize(
                "ListObjectVersions", "s3:ListBucketVersions", bucket, {"s3:prefix": key}
            )
            for version in self.versions.pop(key, []):
                self._authorize("DeleteObject", "s3:DeleteObjectVersion", f"{bucket}/{key}", {})
                self.argv.append(["s3api", "delete-object", "--key", key, "--version-id", version])
        return {"removed": True}

    def node_reads(self, node_id: str, key: str) -> bool:
        """Whether the node role, as node *node_id*, may read object *key* of the bucket."""
        resource = f"arn:aws:s3:::{self.BUCKET}/{key}"
        doc = json.loads(
            json.dumps(self.node_policy).replace("${aws:userid}", f"{ROLE_ID}:{node_id}")
        )
        return allowed(doc, "s3:GetObject", resource, {}) and key in self.objects


def run_aws(world: World) -> Any:
    """An ``aws.run_aws`` that answers from *world*: what the real ``checked_json`` reads."""

    def run(args: list[str], profile: str = "", region: str = "", **kw: Any):
        if args[-2:] == ["--output", "json"]:  # what checked_json appends
            args = args[:-2]
        try:
            answer = world(list(args), profile, region)
        except AWSError as exc:
            return 254, "", exc.stderr
        return 0, json.dumps(answer), ""

    return run


class Crash(BaseException):
    """The gateway process dying after a call took effect (not an ``Exception``)."""


class Host:
    """Run Command on the node: the identity read, the install, the health probe."""

    def __init__(self, world: World, *, state: str = "prepared") -> None:
        self.world = world
        self.scripts: list[str] = []
        self.install_state = state
        self.install_starts = 0
        self.fail_install = ""
        self.crash_in_install = False
        self.fetched = ""
        self.fetch_ok = True

    def __call__(self, node, script, profile, region, **kw) -> Any:
        self.world.authorize_command(node)
        self.scripts.append(script)
        found = self.world._node(node)
        if "meta-data/instance-id" in script:
            out = (found["ec2_id"] if found else "") + "\n"
        elif "KCLS-STATE" in script:
            if self.install_state in ("prepared", "registering"):
                self.install_starts += 1
                self.install_state = "installing"
                self.fetch_ok = self._fetch(node, script)
                if not self.fetch_ok:
                    self.install_state = "failed: source download"
            if self.crash_in_install:
                self.crash_in_install = False
                raise Crash("install")
            if self.install_state == "installing":
                self.install_state = self.fail_install or "done"
            out = f"KCLS-STATE {self.install_state}\n"
        else:
            out = "KCLS-OK\n" if self.install_state == "done" else ""
        return SimpleNamespace(stdout=out, stderr="", exit_code=0, status="Success")

    def _fetch(self, node: str, script: str) -> bool:
        """The host taking its source: from the bucket with the node role, or a git clone."""
        import re

        found = re.search(r"--key '?([^' ]+)'?", script)
        if found is None:
            self.fetched = "clone"
            return "git clone" in script
        self.fetched = found.group(1)
        return self.world.node_reads(node, found.group(1))
