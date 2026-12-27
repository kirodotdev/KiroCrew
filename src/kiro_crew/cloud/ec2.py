"""EC2 lifecycle for the cloud launcher — provision / status / stop / start / destroy.

Every AWS interaction goes through :mod:`kiro_crew.cloud.aws` (the ``run_aws``
chokepoint). Provisioning is a **CloudFormation** stack (``kirocrew-ec2.yaml``):
one atomic, rollback-safe deploy; ``destroy`` is a single ``delete-stack`` that
removes *every* resource the launch created (instance, role, instance profile,
security group, EBS volume). Nothing is left behind — this is the clean
uninstall/remove-from-AWS path.

Discovery is **stateless-by-tag** (like deploy-web): every resource carries
``kirocrew:managed=true`` + ``kirocrew:instance=<tag>``, and the stack itself is
named deterministically, so ``status``/``stop``/``start``/``destroy`` find the
right stack without relying on a local cache that could drift.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from kiro_crew import __version__, code_fingerprint, platform_compat, release_channel
from kiro_crew.cloud import (
    aws,
    ec2_block_public_access,
    ec2_failure,
    github_tag_probe,
    iam,
    release_dashboard,
    sizes,
)
from kiro_crew.cloud.ec2_failure import CREATE_REFUSED_ACTIONS, CREATE_REJECTED_CODES
from kiro_crew.deploy import profiles as profiles_mod
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.validation import FieldSpec, ValidationError, sanitize_string, validate_field

logger = logging.getLogger(__name__)

# Physical stack naming: kirocrew-<tag>. The tag is charset-validated.
STACK_PREFIX = "kirocrew-"
MANAGED_TAG_KEY = "kirocrew:managed"
INSTANCE_TAG_KEY = "kirocrew:instance"

# Terminal CloudFormation stack states.
_COMPLETE_STATES = {"CREATE_COMPLETE", "UPDATE_COMPLETE"}
_FAILED_STATES = {
    "CREATE_FAILED",
    "ROLLBACK_COMPLETE",
    "ROLLBACK_FAILED",
    "DELETE_FAILED",
    "UPDATE_ROLLBACK_FAILED",
}
_DISCOVERABLE_STACK_STATES = sorted(
    _COMPLETE_STATES
    | _FAILED_STATES
    | {
        "CREATE_IN_PROGRESS",
        "DELETE_FAILED",
        "IMPORT_COMPLETE",
        "IMPORT_IN_PROGRESS",
        "IMPORT_ROLLBACK_COMPLETE",
        "IMPORT_ROLLBACK_FAILED",
        "IMPORT_ROLLBACK_IN_PROGRESS",
        "REVIEW_IN_PROGRESS",
        "ROLLBACK_IN_PROGRESS",
        "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS",
        "UPDATE_IN_PROGRESS",
        "UPDATE_ROLLBACK_COMPLETE",
        "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS",
        "UPDATE_ROLLBACK_IN_PROGRESS",
    }
)

# deploy waits can take many minutes (instance boot + dnf + npm build + pip).
# Give the aws CLI a ceiling above the template WaitCondition timeout (1500s).
_DEPLOY_TIMEOUT = 1800
_POLL_TIMEOUT = 60

# --- input validation (values flow into subprocess argv) -------------------
# Cap at 51 chars: the template names the IAM role/instance-profile
# `kirocrew-ec2-${StackTag}` (13-char prefix), and IAM role names max out at 64,
# so 13 + 51 = 64. A longer tag would fail role creation at deploy time.
_TAG_RE = re.compile(r"^[a-zA-Z0-9-]{1,51}\Z")
_TAG_SPEC = FieldSpec(name="tag", type=str, max_len=51, pattern=_TAG_RE)
_REGION_RE = re.compile(r"^[a-z]{2}-[a-z]+-\d+\Z")
_REGION_SPEC = FieldSpec(name="region", type=str, max_len=32, pattern=_REGION_RE)
# The profile charset ('+' admitted for IAM Identity Center derived names,
# leading '-' excluded so a value is never option-shaped, \Z anchor)
# is deploy/profiles.py's PROFILE_SPEC, aliased rather than re-spelled here
# (same idiom as deploy/handlers_sites.py; cloud/ already depends on deploy via the
# shared aws-bin resolver in cloud/aws.py).
_PROFILE_SPEC = profiles_mod.PROFILE_SPEC
_CIDR_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}/\d{1,2}\Z")
_CIDR_SPEC = FieldSpec(name="allow_ssh_cidr", type=str, max_len=18, pattern=_CIDR_RE)
# repo/ref reach a `git clone --branch '<ref>' '<repo>'` in the instance
# UserData; charset-validate them so a crafted value can't break out of the
# single quotes and run as root on the box (defense in depth even though these
# are not CLI-wired today).
_REPO_RE = re.compile(r"^[A-Za-z0-9_.:/@+-]{1,255}\Z")
_REPO_SPEC = FieldSpec(name="repo", type=str, max_len=255, pattern=_REPO_RE)
_REF_RE = re.compile(r"^[A-Za-z0-9_./-]{1,128}\Z")
_REF_SPEC = FieldSpec(name="ref", type=str, max_len=128, pattern=_REF_RE)
#: Where the template's public-repo fallback clones from when no ``repo`` is
#: passed: the ``KirocrewRepo`` default of ``kirocrew-ec2.yaml``, spelled here
#: too because the release-tag probe below must ask the SAME remote the
#: instance will clone (``test_launch_engine_ref.py::TestPublicRepoUrl`` pins the two
#: spellings together).
PUBLIC_REPO_URL = "https://github.com/kirodotdev/KiroCrew.git"
#: Budget for one tag-probe round trip to that remote. A launch already
#: waits minutes on CloudFormation, so a slow answer costs little; a hung one
#: must not hang the launch, and a miss is never worse than today's ``main``.
_REF_PROBE_TIMEOUT_SECONDS = 15.0
# EC2 subnet ids are `subnet-` + 8 (EC2-Classic era) or 17 hex chars.
_SUBNET_ID_RE = re.compile(r"^subnet-[0-9a-f]{8,17}\Z")
_SUBNET_ID_SPEC = FieldSpec(name="subnet_id", type=str, max_len=24, pattern=_SUBNET_ID_RE)
# `--ami`: EC2 image ids are `ami-` + 8 or 17 lowercase hex chars. Mirrored by
# the template's CustomAmiId AllowedPattern.
_AMI_ID_RE = re.compile(r"^ami-[0-9a-f]{8,17}\Z")
_AMI_ID_SPEC = FieldSpec(name="ami", type=str, required=True, max_len=21, pattern=_AMI_ID_RE)
# `--extra-packages`: each name is expanded into the root user-data script, so
# the charset is an allowlist with no shell metacharacters, and a name must
# start alphanumeric so it can never be read as a dnf option. The total-length
# cap bounds the UserData growth (EC2's 16 KB decoded limit; the template's
# ExtraPackages MaxLength mirrors EXTRA_PACKAGES_MAX_LEN).
_EXTRA_PACKAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,99}\Z")
EXTRA_PACKAGES_MAX_LEN = 256


def validate_ami_id(ami_id: str) -> str:
    """Return ``ami_id`` if it is a well-formed EC2 image id, else raise."""
    return validate_field(ami_id, _AMI_ID_SPEC) or ""


# `--ssm-kms-key`: a FULL KMS key ARN, the one key the instance role is
# granted for encrypted Session Manager. Aliases, wildcards, other services and
# bare key ids are refused: the value becomes an IAM Resource, so it must name
# exactly one key. Key ids are UUIDs or multi-Region `mrk-<hex>` ids. A China or
# GovCloud key passes through validate_ssm_kms_key_arn's partition step; the
# boundary and its KMS ceiling are built in the launch region's partition. The
# template's SsmKmsKeyArn AllowedPattern mirrors this.
_SSM_KMS_KEY_RE = re.compile(
    r"^arn:aws:kms:[a-z]{2}(-[a-z]+)+-[0-9]:[0-9]{12}:key/(mrk-[0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\Z"
)
_SSM_KMS_KEY_SPEC = FieldSpec(
    name="ssm-kms-key", type=str, required=True, max_len=128, pattern=_SSM_KMS_KEY_RE
)


def validate_ssm_kms_key_arn(arn: str, region: str = "") -> str:
    """Return ``arn`` if it is one full KMS key ARN in *region*'s partition, else raise.

    In an ``aws`` Region this is the rule as it always was. In a China or GovCloud
    Region the key must carry that partition (``arn:aws-cn:``, ``arn:aws-us-gov:``):
    the boundary's KMS ceiling is built there, so a key from another partition
    would be capped to nothing. The rest of the ARN is checked in its
    ``arn:aws:`` spelling against the same pattern, and the sanitized value is
    returned.
    """
    partition = iam.partition_for_region(region)
    if partition == "aws":
        return validate_field(arn, _SSM_KMS_KEY_SPEC) or ""
    prefix = f"arn:{partition}:"
    cleaned = sanitize_string(arn) if isinstance(arn, str) else arn
    if not isinstance(cleaned, str) or not cleaned.startswith(prefix):
        raise ValidationError(
            _SSM_KMS_KEY_SPEC.name, f"must be a {partition} KMS key ARN ({prefix}kms:...)"
        )
    checked = validate_field("arn:aws:" + cleaned[len(prefix) :], _SSM_KMS_KEY_SPEC) or ""
    return prefix + checked[len("arn:aws:") :]


def normalize_extra_packages(raw: str) -> str:
    """Validate a comma/space-separated package list; return it space-joined.

    Duplicates are dropped (first occurrence wins). Raises
    :class:`ValidationError` for any name outside the allowlist charset or a
    joined value longer than :data:`EXTRA_PACKAGES_MAX_LEN`.
    """
    names: list[str] = []
    for name in re.split(r"[, ]+", raw or ""):
        if not name:
            continue
        if not _EXTRA_PACKAGE_RE.match(name):
            raise ValidationError(
                "extra_packages",
                f"{name!r} is not a valid package name "
                "(letters, digits and . _ + - only; must start with a letter or digit)",
            )
        if name not in names:
            names.append(name)
    joined = " ".join(names)
    if len(joined) > EXTRA_PACKAGES_MAX_LEN:
        raise ValidationError(
            "extra_packages", f"list is {len(joined)} characters (at most {EXTRA_PACKAGES_MAX_LEN})"
        )
    return joined


def _validate_cidr(cidr: str) -> str:
    """Charset- + range-validate a CIDR (octets 0-255, mask 0-32).

    Charset first (so only safe chars ever reach argv), then a precise
    ``ipaddress`` range check for an early, clear error instead of a late,
    opaque CloudFormation failure.
    """
    import ipaddress

    val = validate_field(cidr, _CIDR_SPEC) or ""
    if not val:
        return ""
    try:
        net = ipaddress.ip_network(val, strict=False)
    except ValueError as exc:
        raise ValidationError("allow_ssh_cidr", f"invalid CIDR: {exc}") from None
    # SSH ingress on a personal box should be your own address, and SSM needs
    # no inbound access at all — so require /16 or narrower and hard-refuse
    # anything wider (a /15 is 130k+ hosts; /8 is 16M). Prefer /32.
    if net.prefixlen < 16:
        raise ValidationError(
            "allow_ssh_cidr",
            f"{val} opens SSH to {net.num_addresses:,} addresses (/{net.prefixlen}); "
            "use /16 or narrower (ideally your own IP/32), or omit it entirely — "
            "SSM needs no inbound access",
        )
    if net.prefixlen < 24:
        logger.warning(
            "allow_ssh_cidr %s opens SSH to a wide range (/%d) — prefer your own "
            "IP/32 (SSM needs no inbound access at all)",
            val,
            net.prefixlen,
        )
    # Return the NORMALIZED network (host bits cleared): `1.2.3.4/24` becomes
    # `1.2.3.0/24`. ip_network(strict=False) accepts host bits, but passing an
    # un-normalized CIDR to an SG ingress rule is ambiguous/non-canonical — emit
    # the canonical form so the rule is exactly what the range implies.
    return str(net)


def _template_path() -> Path:
    return Path(__file__).parent / "templates" / "kirocrew-ec2.yaml"


def load_template() -> str:
    """Read the bundled CloudFormation template text."""
    return _template_path().read_text(encoding="utf-8")


def stack_name(tag: str) -> str:
    """Deterministic stack name for a discovery tag."""
    return f"{STACK_PREFIX}{tag}"


def validate_profile(profile: str) -> str:
    return validate_field(profile, _PROFILE_SPEC) or ""


#: The infix a GovCloud Region carries (``us-gov-west-1``); it is checked as the
#: Region without it (``us-west-1``), so the rest meets the same rule.
_GOV_INFIX = "-gov-"


def validate_region(region: str) -> str:
    try:
        return validate_field(region, _REGION_SPEC) or ""
    except ValidationError:
        if not (isinstance(region, str) and region.startswith("us" + _GOV_INFIX)):
            raise
    checked = validate_field("us-" + region[len("us" + _GOV_INFIX) :], _REGION_SPEC) or ""
    return "us" + _GOV_INFIX + checked[len("us-") :]


def validate_tag(tag: str) -> str:
    val = validate_field(tag, _TAG_SPEC)
    if not val:
        raise ValidationError("tag", "required")
    return val


def validate_subnet_id(subnet_id: str) -> str:
    return validate_field(subnet_id, _SUBNET_ID_SPEC) or ""


#: A CloudFormation stack id: ``arn:<partition>:cloudformation:<region>:<account>:stack/<name>/<uuid>``.
_STACK_ID_RE = re.compile(
    r"^arn:aws[a-z-]*:cloudformation:([a-z]{2}-[a-z]+-\d+):\d{12}:stack/([A-Za-z0-9-]{1,128})/"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z"
)


def validate_stack_id(stack_id: str, tag: str, region: str = "") -> str:
    """*stack_id* when it is the id of a stack named for *tag* in *region*; else raises.

    The id names one stack only: a stack deleted and rebuilt under the same name gets a
    new one, so a call by id never reaches the rebuilt stack. A stored id that names
    another stack or Region is refused rather than followed.
    """
    match = _STACK_ID_RE.match(stack_id) if isinstance(stack_id, str) else None
    # A GovCloud stack id is read with its Region's ``-gov-`` infix taken out, as
    # validate_region reads the Region.
    gov = False
    if match is None and isinstance(stack_id, str):
        read = stack_id.replace(f":cloudformation:us{_GOV_INFIX}", ":cloudformation:us-", 1)
        match = _STACK_ID_RE.match(read) if read != stack_id else None
        gov = match is not None
    if match is None or match.group(2) != stack_name(tag):
        raise ValidationError("stack_id", f"not the id of stack {stack_name(tag)}")
    in_region = "us" + _GOV_INFIX + match.group(1)[len("us-") :] if gov else match.group(1)
    if region and in_region != region:
        raise ValidationError("stack_id", f"not a stack in {region}")
    return stack_id


def by_id(stack_id: str) -> dict[str, str]:
    """``stack_id=`` for a call by id; nothing when there is none, so a call by name is
    made exactly as before the id existed."""
    return {"stack_id": stack_id} if stack_id else {}


def _stack_ref(tag: str, stack_id: str, region: str) -> str:
    """What ``--stack-name`` gets: the checked *stack_id* when there is one, else the name."""
    return validate_stack_id(stack_id, tag, region) if stack_id else stack_name(tag)


@dataclass
class DeployResult:
    """Outcome of a launch."""

    tag: str
    stack_name: str
    region: str
    instance_id: str = ""
    public_dns: str = ""
    status: str = ""
    reused: bool = False
    dry_run: bool = False
    argv: list[str] = field(default_factory=list)
    stack_id: str = ""


# --- network auto-discovery (so the user never picks a VPC/subnet) ----------


def azs_offering_instance_type(instance_type: str, profile: str, region: str) -> set[str]:
    """AZ names that offer ``instance_type`` (empty set = could not determine).

    Not every AZ offers every instance type (e.g. us-east-1e lacks t4g.xlarge),
    so the subnet we pick MUST be in an AZ that offers the chosen type.
    """
    data = aws.checked_json(
        [
            "ec2",
            "describe-instance-type-offerings",
            "--location-type",
            "availability-zone",
            "--filters",
            f"Name=instance-type,Values={instance_type}",
        ],
        profile,
        region,
        action="ec2:DescribeInstanceTypeOfferings",
    )
    offerings = data.get("InstanceTypeOfferings", []) if isinstance(data, dict) else []
    return {o.get("Location", "") for o in offerings if o.get("Location")}


# Hosts the bootstrap MUST resolve to build the box. Keep in sync with the
# UserData in templates/kirocrew-ec2.yaml; a test holds the engine host equal to
# the host of agent.kas_bundle_url's default.
_BOOTSTRAP_DOWNLOAD_HOSTS = (
    "kas.crew.kiro.dev",  # Kiro Crew's pinned KAS engine bundle
    "nodejs.org",  # Node >= NODE_MIN tarball
)


def _zone_shadows_host(zone: str, host: str) -> bool:
    """True when a hosted zone named ``zone`` is authoritative for ``host``.

    A private hosted zone owns its apex **and every subdomain**, so
    ``kiro.dev`` shadows ``kas.crew.kiro.dev``.
    Matching is done on label boundaries so ``xkiro.dev`` does not match — a
    plain ``endswith`` would produce false positives.
    """
    zone = zone.rstrip(".").lower()
    host = host.rstrip(".").lower()
    if not zone or not host:
        return False
    return host == zone or host.endswith("." + zone)


def shadowed_download_hosts(vpc_id: str, profile: str, region: str) -> list[tuple[str, str]]:
    """``(host, zone)`` pairs where a private hosted zone hides a download host.

    A private hosted zone bound to the VPC is authoritative for its whole
    domain: a lookup under it that finds no record returns NXDOMAIN **without
    falling through to public DNS**, so the bootstrap would die minutes in on a
    name that resolves fine everywhere else.

    The failure is deterministic — retries do not help. One read-only call here
    turns it into a pre-launch error.

    Returns an empty list when the check cannot be performed (for example the
    launch role predates ``route53:ListHostedZonesByVPC``): a missing optional
    permission must never block a launch that would otherwise succeed.
    """
    try:
        data = aws.checked_json(
            [
                "route53",
                "list-hosted-zones-by-vpc",
                "--vpc-id",
                vpc_id,
                "--vpc-region",
                region,
            ],
            profile,
            region,
            action="route53:ListHostedZonesByVPC",
        )
    except aws.AWSError:
        # Non-fatal by design — see the docstring.
        logger.info("could not list private hosted zones for %s; skipping DNS preflight", vpc_id)
        return []

    summaries = data.get("HostedZoneSummaries", []) if isinstance(data, dict) else []
    hits: list[tuple[str, str]] = []
    for host in _BOOTSTRAP_DOWNLOAD_HOSTS:
        for zone in summaries:
            name = zone.get("Name", "") if isinstance(zone, dict) else ""
            if _zone_shadows_host(name, host):
                hits.append((host, name.rstrip(".")))
                break
    return hits


def assert_download_hosts_resolvable(vpc_id: str, profile: str, region: str) -> None:
    """Fail fast when a private hosted zone shadows a bootstrap download host.

    Raises :class:`aws.AWSError` naming the zone, the host, and the ``--subnet``
    remedy. See :func:`shadowed_download_hosts` for why this is worth a check.
    """
    hits = shadowed_download_hosts(vpc_id, profile, region)
    if not hits:
        return
    detail = "; ".join(f"{host} is inside private zone {zone}" for host, zone in hits)
    raise aws.AWSError(
        f"VPC {vpc_id} has a private hosted zone that shadows a host the bootstrap must download "
        f"from ({detail}). Launch into a VPC without that zone by giving one of its subnets "
        "(the Subnet ID field, or `--subnet <subnet-id>`), or remove the zone from this VPC, "
        "then retry. Inside this VPC that name resolves to NXDOMAIN instead of falling through to "
        "public DNS, so the install would fail several minutes from now with a misleading error.",
        action="route53:ListHostedZonesByVPC",
    )


def assert_ami_matches_tier(ami_id: str, tier: sizes.SizeTier, profile: str, region: str) -> None:
    """Refuse an ``--ami`` built for another architecture than ``tier`` runs.

    The template boots ``CustomAmiId`` on ``tier.instance_type`` as given, so a
    mismatch fails only at the Instance resource, after the role and instance
    profile exist. Raises :class:`aws.AWSError` naming both architectures and the
    sizes that fit the image. A read that fails decides nothing: the launch goes
    on and CloudFormation judges the image.
    """
    try:
        data = aws.checked_json(
            ["ec2", "describe-images", "--image-ids", ami_id],
            profile,
            region,
            action="ec2:DescribeImages",
        )
    except aws.AWSError as exc:
        logger.info("could not read the architecture of %s: %s", ami_id, exc)
        return
    images = data.get("Images", []) if isinstance(data, dict) else []
    arch = images[0].get("Architecture", "") if images else ""
    if arch in ("", tier.arch):
        return
    fits = " / ".join(t.key for t in sizes.all_tiers() if t.arch == arch)
    remedy = f"use an {tier.arch} AMI"
    if fits:
        remedy = f"pick an {arch} size (--size {fits}) or an {tier.arch} AMI"
    raise aws.AWSError(
        f"AMI {ami_id} is built for {arch}, but the {tier.label} size "
        f"({tier.instance_type}) runs {tier.arch}: {remedy}, then retry.",
        action="ec2:DescribeImages",
    )


def discover_network(
    profile: str,
    region: str,
    instance_type: str = "",
    on_fallback: Optional[Callable[[str], None]] = None,
    skip_zones: frozenset[str] = frozenset(),
) -> tuple[str, str, str]:
    """Resolve a (vpc_id, subnet_id, egress_kind) to launch into.

    ``egress_kind`` is ``"nat"`` or ``"igw"`` — the caller uses it to decide
    whether the instance needs a public IP (IGW egress requires one; a NAT
    subnet must NOT get one).

    Prefers the account's **default VPC** and a public subnet within it. When an
    ``instance_type`` is given, the subnet is chosen in an AZ that actually
    offers that type (avoids the "not supported in this AZ" launch failure).
    The chosen subnet must also have a **verified internet-egress route**
    (internet gateway or NAT in its effective route table) — a public-IP flag
    alone doesn't guarantee reachability, and a subnet without egress would hang
    the launch until the WaitCondition times out. Raises :class:`aws.AWSError`
    with actionable text if no default VPC, no AZ-compatible subnet, or no
    egress-capable subnet is available.

    With no default VPC it falls back to the Region's only VPC, a choice the user
    did not make, so ``on_fallback`` is then called with one sentence naming the
    VPC, subnet and egress picked and how to choose another.

    ``skip_zones`` leaves out subnets in those AZs: ``deploy`` passes the zones
    EC2 already said have no capacity for the size.

    An internet-gateway subnet whose traffic VPC Block Public Access drops is never
    picked; with no NAT subnet left that is a refusal (``ec2_block_public_access``).
    """
    vpcs = aws.checked_json(
        ["ec2", "describe-vpcs", "--filters", "Name=isDefault,Values=true"],
        profile,
        region,
        action="ec2:DescribeVpcs",
    )
    vpc_list = vpcs.get("Vpcs", []) if isinstance(vpcs, dict) else []
    fallback = not vpc_list
    if fallback:
        # Fall back to any VPC if there is exactly one.
        allv = aws.checked_json(
            ["ec2", "describe-vpcs"], profile, region, action="ec2:DescribeVpcs"
        )
        vpc_list = allv.get("Vpcs", []) if isinstance(allv, dict) else []
        if len(vpc_list) != 1:
            raise aws.AWSError(
                f"no default VPC in {region}, and {len(vpc_list)} other VPCs, so Kiro Crew can't "
                "pick one. Give a subnet with internet access (the Subnet ID field, or `--subnet`)"
                " or create a default VPC (`aws ec2 create-default-vpc`), then retry.",
                action="ec2:DescribeVpcs",
            )
    vpc_id = vpc_list[0]["VpcId"]

    subnets = aws.checked_json(
        ["ec2", "describe-subnets", "--filters", f"Name=vpc-id,Values={vpc_id}"],
        profile,
        region,
        action="ec2:DescribeSubnets",
    )
    subnet_list = subnets.get("Subnets", []) if isinstance(subnets, dict) else []
    if not subnet_list:
        raise aws.AWSError(f"VPC {vpc_id} has no subnets", action="ec2:DescribeSubnets")

    # Constrain to AZs that offer the instance type (if we can determine them).
    ok_azs: set[str] = set()
    if instance_type:
        try:
            ok_azs = azs_offering_instance_type(instance_type, profile, region)
        except aws.AWSError:
            ok_azs = set()  # non-fatal — fall back to any subnet

    def _az_ok(s: dict[str, Any]) -> bool:
        az = s.get("AvailabilityZone", "")
        return (not ok_azs or az in ok_azs) and az not in skip_zones

    candidates = [s for s in subnet_list if _az_ok(s)]
    if not candidates:
        raise aws.AWSError(
            f"no subnet in an AZ that offers {instance_type} — try a different size or region.",
            action="ec2:DescribeInstanceTypeOfferings",
        )

    # The box needs outbound internet (dnf/npm/pip + SSM). A default route alone
    # isn't enough — the egress KIND matters: a NAT route works from a private
    # subnet, but an internet-gateway route only works with a public IP on the
    # ENI. The template requests AssociatePublicIpAddress, so an IGW subnet works
    # even without MapPublicIpOnLaunch — but we still must not pick a subnet whose
    # only "egress" is an IGW when the launch can't get a public IP. Prefer, in
    # order: NAT (always works) > IGW (works via the associated public IP).
    nat_ids: dict = {}
    egress, dead = _subnet_egress_kinds(vpc_id, profile, region, nat_ids)  # {subnet: "igw"|"nat"}

    def _picked(subnet_id: str, kind: str) -> tuple[str, str, str]:
        if fallback and on_fallback is not None:
            via = "NAT" if kind == "nat" else "an internet gateway"
            on_fallback(
                f"No default VPC in {region}, so this launch uses the only VPC there, "
                f"{vpc_id}, with subnet {subnet_id} (internet through {via}). This launch "
                "goes on; to use another network next time, give a subnet ID (the Subnet "
                "ID field, or --subnet)."
            )
        return vpc_id, subnet_id, kind

    nat = [s for s in candidates if egress.get(s["SubnetId"]) == "nat"]
    cut = ec2_block_public_access.cut_off_nat_subnets(
        {s["SubnetId"]: nat_ids.get(s["SubnetId"], "") for s in nat},
        subnet_list,
        profile,
        region,
        whole_vpc=True,
    )
    nat = [s for s in nat if s["SubnetId"] not in cut]
    igw = [s for s in candidates if egress.get(s["SubnetId"]) == "igw"]
    mode, blocked = ec2_block_public_access.blocked_subnets(igw)
    open_igw = [s for s in igw if s["SubnetId"] not in blocked]
    # Prefer one that also auto-assigns a public IP, but the template's
    # conditional AssociatePublicIpAddress makes any IGW subnet workable.
    open_igw.sort(key=lambda s: not s.get("MapPublicIpOnLaunch"))
    # The default VPC's own default subnets come first: a NAT subnet someone added
    # to that VPC (another team's private subnet, say) is not the owner's choice,
    # and its NAT gateway or route can go away without a word to the owner.
    own = [s for s in open_igw if s.get("DefaultForAz")]
    if own and not fallback:
        return _picked(own[0]["SubnetId"], "igw")
    if nat:
        return _picked(nat[0]["SubnetId"], "nat")
    if open_igw:
        return _picked(open_igw[0]["SubnetId"], "igw")
    if igw or cut:
        raise ec2_block_public_access.refusal(
            region,
            mode or "block-bidirectional",
            f"the {'NAT and ' if cut else ''}internet-gateway subnets of VPC {vpc_id} "
            "this launch can use",
        )
    blackholed = [
        f"{s['SubnetId']} -> {dead[s['SubnetId']]}" for s in candidates if s["SubnetId"] in dead
    ]
    dead_note = (
        " Default routes whose target is no longer available (route state blackhole): "
        f"{', '.join(blackholed)}; point each at a working NAT or internet gateway."
        if blackholed
        else ""
    )
    raise aws.AWSError(
        f"no subnet in VPC {vpc_id} has a verified internet egress route (internet "
        f"gateway or NAT).{dead_note} Kiro Crew needs outbound access to install packages and "
        "reach SSM. Add or repair an internet gateway or NAT default route, or give a "
        "subnet that has one (the Subnet ID field, or `--subnet`), then retry.",
        action="ec2:DescribeRouteTables",
    )


def resolve_explicit_subnet(
    subnet_id: str, profile: str, region: str, instance_type: str = ""
) -> tuple[str, str, str]:
    """Resolve a user-chosen ``--subnet`` to ``(vpc_id, subnet_id, egress_kind)``.

    The explicit path skips VPC discovery entirely (the point of the flag:
    launching into a dedicated VPC that auto-discovery would never pick while a
    default VPC exists) but keeps the launch-time guarantees discover_network
    provides: the subnet must exist, its AZ must offer ``instance_type``, and it
    must have a verified internet-egress route (NAT or IGW) — a subnet without
    egress would hang the launch until the WaitCondition timeout, so fail fast
    with actionable text instead.
    """
    data = aws.checked_json(
        ["ec2", "describe-subnets", "--subnet-ids", subnet_id],
        profile,
        region,
        action="ec2:DescribeSubnets",
    )
    subnet_list = data.get("Subnets", []) if isinstance(data, dict) else []
    if not subnet_list:
        raise aws.AWSError(
            f"subnet {subnet_id} not found in {region}: check the Subnet ID and Region (--region).",
            action="ec2:DescribeSubnets",
        )
    subnet = subnet_list[0]
    vpc_id = subnet.get("VpcId", "")
    az = subnet.get("AvailabilityZone", "")
    if instance_type:
        try:
            ok_azs = azs_offering_instance_type(instance_type, profile, region)
        except aws.AWSError:
            ok_azs = set()  # non-fatal — same fallback as discover_network
        if ok_azs and az not in ok_azs:
            raise aws.AWSError(
                f"subnet {subnet_id} is in {az}, which does not offer "
                f"{instance_type} — pick a subnet in one of "
                f"{', '.join(sorted(ok_azs))}, or a different size.",
                action="ec2:DescribeInstanceTypeOfferings",
            )
    nat_ids: dict = {}
    egress, dead = _subnet_egress_kinds(vpc_id, profile, region, nat_ids)
    if subnet_id in dead:
        raise aws.AWSError(
            f"subnet {subnet_id}'s default route points to {dead[subnet_id]}, which is no "
            "longer available (route state blackhole), so the subnet has no internet "
            "egress. Leave the subnet unset to let Kiro Crew pick one automatically, choose "
            "another subnet, or point the route at a working NAT or internet gateway, then "
            "retry.",
            action="ec2:DescribeRouteTables",
        )
    if subnet_id not in egress:
        raise aws.AWSError(
            f"subnet {subnet_id} has no verified internet egress route (NAT or "
            "internet gateway). Kiro Crew needs outbound access to install "
            "packages and reach SSM — leave the subnet unset to let Kiro Crew "
            "pick one automatically, choose a subnet with a NAT or internet-gateway "
            "route, or add a NAT (or IGW) default route to this subnet's route table, "
            "then retry.",
            action="ec2:DescribeRouteTables",
        )
    if egress[subnet_id] == "igw":
        mode, blocked = ec2_block_public_access.blocked_subnets([subnet])
        if blocked:
            raise ec2_block_public_access.refusal(region, mode, f"subnet {subnet_id}")
    elif ec2_block_public_access.cut_off_nat_subnets(
        {subnet_id: nat_ids.get(subnet_id, "")}, [subnet], profile, region
    ):
        raise ec2_block_public_access.refusal(
            region, "block-bidirectional", f"subnet {subnet_id}'s NAT gateway"
        )
    return vpc_id, subnet_id, egress[subnet_id]


def _subnet_egress_kinds(
    vpc_id: str, profile: str, region: str, nat_ids: Optional[dict] = None
) -> tuple[dict, dict]:
    """Map subnet id -> egress kind (``"nat"`` or ``"igw"``) for subnets in ``vpc_id``.

    A subnet uses its explicitly-associated route table, else the VPC main route
    table. NAT is distinguished from IGW because reachability differs: a NAT
    default route gives outbound access from a private subnet, whereas an
    internet-gateway route only works when the instance has a public IP. Subnets
    with no active 0.0.0.0/0 route are omitted (no egress).

    The second map holds, for a subnet without egress whose 0.0.0.0/0 NAT or IGW
    route is not active (``blackhole``: its target was deleted, or its IGW
    detached), that target, so a refusal can name the dead route.

    *nat_ids*, when given, is filled with each NAT subnet's route target (the NAT
    gateway or network interface id) for the Block Public Access check.
    """
    rts = aws.checked_json(
        ["ec2", "describe-route-tables", "--filters", f"Name=vpc-id,Values={vpc_id}"],
        profile,
        region,
        action="ec2:DescribeRouteTables",
    )
    rt_list = rts.get("RouteTables", []) if isinstance(rts, dict) else []

    def _egress_kind(rt: dict[str, Any]) -> tuple[Optional[str], str]:
        # NAT wins over IGW if both somehow present (private-subnet semantics).
        # For a NAT route the second value is its target, not a dead route.
        kind = None
        dead = ""
        for route in rt.get("Routes", []):
            if route.get("DestinationCidrBlock", "") != "0.0.0.0/0":
                continue
            nat = route.get("NatGatewayId") or route.get("NetworkInterfaceId")
            igw = route.get("GatewayId", "")
            if route.get("State", "active") != "active":
                dead = nat or (igw if igw.startswith("igw-") else "")
                continue
            if nat:
                return "nat", nat
            if igw.startswith("igw-"):
                kind = "igw"
        return kind, dead

    main_kind: Optional[str] = None
    # A subnet's EXPLICIT route-table association overrides the main table — even
    # when that explicit table has NO egress. So track which subnets are
    # explicitly bound (regardless of egress) separately from their egress kind:
    # an explicitly-bound no-egress subnet must be EXCLUDED from the main-table
    # fallback, not silently treated as having the main table's egress (which
    # would let discover_network pick a dead subnet and hang to WaitCondition).
    main_dead = ""
    main_nat = ""
    explicit_kind: dict = {}
    dead: dict = {}
    explicitly_bound: set = set()
    for rt in rt_list:
        kind, dead_target = _egress_kind(rt)
        nat_target = dead_target if kind == "nat" else ""
        if nat_target:
            dead_target = ""
        for assoc in rt.get("Associations", []):
            if assoc.get("Main"):
                main_kind, main_dead, main_nat = kind, dead_target, nat_target
            subnet_id = assoc.get("SubnetId")
            if subnet_id:
                explicitly_bound.add(subnet_id)
                if kind:
                    explicit_kind[subnet_id] = kind
                    if nat_target and nat_ids is not None:
                        nat_ids[subnet_id] = nat_target
                elif dead_target:
                    dead[subnet_id] = dead_target

    result: dict = dict(explicit_kind)
    if main_kind or main_dead:
        # Only subnets with NO explicit association fall back to the main table.
        subnets = aws.checked_json(
            ["ec2", "describe-subnets", "--filters", f"Name=vpc-id,Values={vpc_id}"],
            profile,
            region,
            action="ec2:DescribeSubnets",
        )
        for s in subnets.get("Subnets", []) if isinstance(subnets, dict) else []:
            sid = s.get("SubnetId", "")
            if sid and sid not in explicitly_bound:
                if main_kind:
                    result[sid] = main_kind
                    if main_nat and nat_ids is not None:
                        nat_ids[sid] = main_nat
                else:
                    dead[sid] = main_dead
    return result, dead


def release_tag_exists(ref: str, repo: str = "") -> Optional[bool]:
    """Whether ``repo`` (default: the public repo) carries the tag ``ref``.

    One ``git ls-remote --exit-code`` against the remote, with a short timeout,
    run from the trusted git's own directory rather than the gateway's working
    directory: the gateway may be sitting inside a repository the agent can
    write to, and a ``.git/config`` there (``url.*.insteadOf`` onto an
    ``ext::`` transport) would otherwise decide
    what the probe runs. Repository-local config has no env switch — git finds
    it by walking up from ``cwd`` — so ``GIT_CEILING_DIRECTORIES`` names that
    same directory and the walk never climbs past it; the only ``.git/config``
    git could then honour sits where the agent cannot write. Everything the
    environment CAN switch off (inherited ``GIT_*``, global and system config,
    the credential prompt) is :func:`code_fingerprint.hardened_git_env`, the
    gateway's one hardened-git recipe. ``git`` itself comes from
    :func:`platform_compat.trusted_git_bin`, never a bare ``PATH`` lookup: the
    gateway's ``PATH`` can lead with an agent-writable directory, and a shim
    there would run with the gateway's privileges on every packaged launch.
    With no trusted ``git`` the default public repo is asked over HTTPS instead
    (:func:`github_tag_probe.public_tag_exists`, no spawn); a fork cannot be, and
    answers ``False``. A definite "no" (exit 2, HTTP 404) answers ``False``; a probe
    that could not tell (no network, a refused certificate, a 128 from the remote, a
    timeout) answers ``None``. Neither asks the instance to clone a tag that may not
    be there, which would fail the boot in the stack.
    """
    git = platform_compat.trusted_git_bin()
    if git is None:
        if repo in ("", PUBLIC_REPO_URL):
            return github_tag_probe.public_tag_exists(ref, _REF_PROBE_TIMEOUT_SECONDS)
        logger.warning("no trusted git on this machine; cannot probe %s for tag %s", repo, ref)
        return False
    # Git for Windows selects Schannel in the system gitconfig hardened_git_env
    # masks; without it git checks revocation strictly and a TLS-inspecting proxy
    # fails this probe. The key picks a TLS library and names no program.
    tls = ["-c", "http.sslBackend=schannel"] if platform_compat.IS_WINDOWS else []
    argv = [
        git,
        *tls,
        "ls-remote",
        "--exit-code",
        "--tags",
        "--",
        repo or PUBLIC_REPO_URL,
        f"refs/tags/{ref}",
    ]
    trusted_dir = Path(git).resolve().parent
    try:
        proc = subprocess.run(
            argv,
            cwd=trusted_dir,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_REF_PROBE_TIMEOUT_SECONDS,
            env=code_fingerprint.hardened_git_env(GIT_CEILING_DIRECTORIES=str(trusted_dir)),
            check=False,
            **UTF8_TEXT,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("could not probe %s for tag %s: %s", repo or PUBLIC_REPO_URL, ref, exc)
        return None
    if proc.returncode != 0:
        logger.warning(
            "tag %s not found on %s (git ls-remote exit %d)",
            ref,
            repo or PUBLIC_REPO_URL,
            proc.returncode,
        )
        # --exit-code makes 2 "the remote has no such ref"; anything else is an error.
        return False if proc.returncode == 2 else None
    return True


def resolve_public_ref(repo: str = "") -> str:
    """The git ref the public-repo clone should install for THIS build.

    The template's ``KirocrewRef`` defaults to ``main``, which is right for a
    checkout that ships its own source and wrong for a packaged install: the
    instance then runs whatever ``main`` is while this machine runs a release,
    and the remote-crew version gate (``apps.version.versions_compatible``)
    refuses the pair on ``major.minor``. So a packaged install pins the first release tag
    its own version names (:func:`release_channel.release_refs`, likeliest
    first) that the remote confirms it has. Returns ``""`` — "let the template
    default stand" — when no tag maps onto the version (a nightly) or the
    remote carries none of them (a fork, a build stamped before its tag was
    pushed); the WARNING says which, and the launch proceeds. When a probe could
    not tell (no network, a refused certificate) and no tag was confirmed, raises
    :class:`aws.AWSError` naming the fix, before anything is created: installing
    ``main`` there would be a guess the user never made.
    """
    refs = release_channel.release_refs()
    if not refs:
        logger.warning(
            "no release tag maps onto Kiro Crew %s; the instance will run main", __version__
        )
        return ""
    undecided = False
    for ref in refs:
        found = release_tag_exists(ref, repo)
        if found:
            return ref
        undecided = undecided or found is None
    if undecided:
        raise aws.AWSError(
            # The dashboard's launch job keeps 400 characters of this.
            f"Could not check GitHub for release tag {' / '.join(refs)}. The launch stopped"
            " before creating anything: the cloud crew would install main instead, which may"
            f" not pair with Kiro Crew {__version__}. Let this machine reach api.github.com"
            " over HTTPS (add your proxy's certificate to the system certificate store, or"
            " set HTTPS_PROXY), or install git, then launch again."
        )
    logger.warning(
        "could not confirm release tag %s for this Kiro Crew %s, so the cloud crew will install"
        " the development build from main, which this Kiro Crew may refuse to pair with",
        " / ".join(refs),
        __version__,
    )
    return ""


def _account_of_policy_arn(arn: str) -> str:
    """The account id field of an IAM policy ARN (``arn:aws:iam::<account>:policy/...``)."""
    parts = arn.split(":")
    if len(parts) < 6 or not re.fullmatch(r"[0-9]{12}", parts[4]):
        raise aws.AWSError(
            f"could not read the account id from the boundary ARN {arn!r}",
            action="iam:GetPolicy",
        )
    return parts[4]


def build_deploy_argv(
    *,
    tag: str,
    tier: sizes.SizeTier,
    vpc_id: str,
    subnet_id: str,
    associate_public_ip: str = "true",
    permissions_boundary_arn: str,
    repo: str = "",
    ref: str = "",
    allow_ssh_cidr: str = "",
    source_bucket: str = "",
    source_key: str = "",
    ami_id: str = "",
    extra_packages: str = "",
    ssm_kms_key_arn: str = "",
    extra_managed_policy_arns: tuple[str, ...] = (),
    dashboard_wheel_url: str = "",
    dashboard_wheel_sha256: str = "",
    create: bool = False,
) -> list[str]:
    """Assemble the exact ``aws cloudformation deploy`` argv (also the dry-run output).

    ``create`` gives the ``create-stack`` argv for the same stack instead, with the same
    template, capability, tags and parameters (:func:`_create_new_stack`). Its parameters
    are one JSON argument: in the CLI's shorthand a comma inside a value ends the value.

    ``permissions_boundary_arn`` is the ARN of the SHARED, pre-created immutable
    instance permissions boundary (``source.ensure_instance_boundary`` creates it
    once); it fills the template's ``PermissionsBoundaryArn`` parameter so the
    InstanceRole is capped by it instead of a per-launch CFN-authored boundary.

    ``ami_id`` / ``extra_packages`` (``--ami`` / ``--extra-packages``) are
    emitted only when set, so a stock launch's argv is unchanged. The same holds
    for ``ssm_kms_key_arn`` (``--ssm-kms-key``): set, it adds ``SsmKmsKeyArn``
    and the caller passes the KMS-session boundary ARN; unset, nothing changes.
    ``extra_managed_policy_arns`` (the edition's ``cloud_instance_policy``) fills
    ``ExtraManagedPolicyArns`` only when non-empty, for the same reason.
    ``dashboard_wheel_url`` / ``dashboard_wheel_sha256`` (``release_dashboard.signed_wheel``)
    fill ``DashboardWheelUrl`` / ``DashboardWheelSha256`` only when both are set.
    """
    overrides = [
        f"InstanceType={tier.instance_type}",
        f"Architecture={tier.arch}",
        f"VolumeSizeGb={tier.disk_gb}",
        f"VpcId={vpc_id}",
        f"SubnetId={subnet_id}",
        f"AssociatePublicIp={associate_public_ip}",
        f"StackTag={tag}",
        f"PermissionsBoundaryArn={permissions_boundary_arn}",
    ]
    # Prefer the S3 source (private-repo safe); else pass git repo/ref fallback.
    if source_bucket:
        overrides.append(f"SourceBucket={source_bucket}")
        overrides.append(f"SourceKey={source_key}")
    if repo:
        overrides.append(f"KirocrewRepo={repo}")
    if ref:
        overrides.append(f"KirocrewRef={ref}")
    if allow_ssh_cidr:
        overrides.append(f"AllowSshCidr={allow_ssh_cidr}")
    if ami_id:
        overrides.append(f"CustomAmiId={ami_id}")
    if extra_packages:
        overrides.append(f"ExtraPackages={extra_packages}")
    if ssm_kms_key_arn:
        overrides.append(f"SsmKmsKeyArn={ssm_kms_key_arn}")
    if extra_managed_policy_arns:
        overrides.append(f"ExtraManagedPolicyArns={','.join(extra_managed_policy_arns)}")
    if dashboard_wheel_url and dashboard_wheel_sha256:
        overrides.append(f"DashboardWheelUrl={dashboard_wheel_url}")
        overrides.append(f"DashboardWheelSha256={dashboard_wheel_sha256}")
    if create:
        pairs = [override.partition("=") for override in overrides]
        return [
            "cloudformation",
            "create-stack",
            "--stack-name",
            stack_name(tag),
            "--template-body",
            f"file://{_template_path()}",
            "--capabilities",
            "CAPABILITY_NAMED_IAM",
            "--tags",
            f"Key={MANAGED_TAG_KEY},Value=true",
            f"Key={INSTANCE_TAG_KEY},Value={tag}",
            "--parameters",
            json.dumps([{"ParameterKey": k, "ParameterValue": v} for k, _, v in pairs]),
        ]
    return [
        "cloudformation",
        "deploy",
        "--stack-name",
        stack_name(tag),
        "--template-file",
        str(_template_path()),
        "--capabilities",
        "CAPABILITY_NAMED_IAM",
        "--tags",
        f"{MANAGED_TAG_KEY}=true",
        f"{INSTANCE_TAG_KEY}={tag}",
        "--parameter-overrides",
        *overrides,
    ]


def _network_in_another_zone(
    tag: str,
    tier: sizes.SizeTier,
    profile: str,
    region: str,
    refused_zones: list[str],
    notify: Optional[Callable[[str], None]],
    stack_id: str = "",
) -> Optional[tuple[str, str, str]]:
    """Delete the stack EC2 refused for capacity and pick a subnet in another zone.

    The delete goes to *stack_id*, the stack this launch just created. A launch that
    updates by name (no ``create_only``, the CLI) keeps no id and deletes by name.
    ``None`` when the delete does not confirm or no untried zone has a subnet.
    """
    try:
        if not destroy(tag, profile, region, stack_id=stack_id).get("destroyed"):
            return None
        picked = discover_network(
            profile, region, tier.instance_type, skip_zones=frozenset(refused_zones)
        )
    except aws.AWSError as exc:
        logger.info("no other zone to retry %s in: %s", tier.instance_type, exc)
        return None
    if notify is not None:
        notify(
            f"AWS has no {tier.instance_type} capacity in {refused_zones[-1]} right now, "
            f"so this launch is trying again in subnet {picked[1]}."
        )
    return picked


def deploy(
    *,
    tag: str,
    tier: sizes.SizeTier,
    profile: str = "",
    region: str = "",
    subnet_id: str = "",
    repo: str = "",
    ref: str = "",
    allow_ssh_cidr: str = "",
    ship_source: Optional[bool] = None,
    disable_rollback: bool = False,
    dry_run: bool = False,
    proc_sink: Optional[Any] = None,
    ami_id: str = "",
    extra_packages: str = "",
    ssm_kms_key_arn: str = "",
    on_network_fallback: Optional[Callable[[str], None]] = None,
    cancelled: Optional[Callable[[], bool]] = None,
    on_main_fallback: Optional[Callable[[str], None]] = None,
    create_only: bool = False,
    on_tag_checked: Optional[Callable[[], None]] = None,
    on_stack_id: Optional[Callable[[str], None]] = None,
) -> DeployResult:
    """Provision (or update) the KiroCrew stack. Idempotent by stack name.

    ``create_only`` is for a launch that drew a fresh tag: a stack that already has the
    name is another launch's, so it raises :class:`TagInUse` and changes nothing. The
    stack is made by a call that refuses an existing name (:func:`_create_new_stack`),
    so one that takes the name after the lookup is refused too.
    ``on_tag_checked`` is called once the lookup found no stack with the name.
    ``on_stack_id`` (with ``create_only``) gets the id the create call answered with,
    before the wait for the stack. Before a retry in another zone creates a new stack it
    gets ``""`` (the refused one is deleted), then the new stack's id. A create whose
    answer was lost gives no id: it is not deleted by name, and not retried.

    By default the local source is packaged and uploaded only when Kiro Crew is
    running from a checkout; packaged installs use the template's public-repo
    clone path. Explicit ``ship_source=True`` remains fail-closed when no checkout
    exists. ``subnet_id`` pins the launch to an explicit subnet (validated by
    :func:`resolve_explicit_subnet`) instead of auto-discovery. ``dry_run``
    returns the exact argv without calling AWS. ``proc_sink`` is forwarded to
    :func:`aws.run_aws` for the (long) deploy call so a caller running deploy on
    a background thread can terminate the child on Ctrl+C. ``ami_id`` and
    ``extra_packages`` customize the box (see :func:`validate_ami_id` and
    :func:`normalize_extra_packages`); empty means the stock image and packages.
    ``ssm_kms_key_arn`` (``--ssm-kms-key``, see :func:`validate_ssm_kms_key_arn`)
    opts in to encrypted Session Manager: the role gets the opt-in KMS-session
    boundary and an inline grant on exactly that key. Empty means the default
    boundary and no KMS grant, byte-identical to a launch before the flag existed.
    ``on_network_fallback`` is handed to :func:`discover_network`, so a caller can
    show which network a launch with no default VPC picked before the stack exists.
    ``on_main_fallback`` gets one sentence when the public-repo clone keeps the
    template's ``main`` because no release tag was confirmed.
    ``cancelled`` is asked right before the first create, before a capacity refusal
    is retried in another zone and again after the refused stack is deleted: once it
    answers True, no new stack is created (after a refusal, the refusal is raised).
    """
    try:
        if not dry_run:
            aws.assert_human_action("cloudformation:CreateStack")
        tag = validate_tag(tag)
        profile = validate_profile(profile)
        region = validate_region(region)
        if subnet_id:
            subnet_id = validate_subnet_id(subnet_id)
        if allow_ssh_cidr:
            allow_ssh_cidr = _validate_cidr(allow_ssh_cidr)
        if repo:
            repo = validate_field(repo, _REPO_SPEC) or ""
        if ref:
            ref = validate_field(ref, _REF_SPEC) or ""
        if ami_id:
            ami_id = validate_ami_id(ami_id)
        extra_packages = normalize_extra_packages(extra_packages)
        if ssm_kms_key_arn:
            ssm_kms_key_arn = validate_ssm_kms_key_arn(ssm_kms_key_arn, region)
        from kiro_crew.cloud import host_policy

        # Check the edition's instance-role additions before anything reaches AWS: an
        # invalid descriptor, or one that cannot be read, refuses the launch, dry run
        # included. Every later read refuses the same way, so none can launch an
        # instance without the required policies.
        host_policy.instance_policy()
        # The first AWS call. Nothing is asked of CloudFormation before it, so any failure
        # up to and in it (a bad value, a refused, throttled or signed-out lookup) created
        # nothing.
        existing = None if dry_run else find_stack(tag, profile, region)
    except Exception as exc:
        raise _created_nothing(exc)
    reused = existing is not None
    if reused and create_only:
        raise _created_nothing(TagInUse(tag))
    if not dry_run and on_tag_checked is not None:
        on_tag_checked()

    from kiro_crew.cloud import host_policy
    from kiro_crew.cloud import source as source_mod

    try:
        # Still before any create call: a failure here (no checkout read, the release
        # lookup unreachable) created nothing either.
        if ship_source is None:
            ship_source = source_mod.find_repo_root() is not None
            if not ship_source:
                logger.info("no checkout found; the instance will clone the public repo")
        # A public-repo clone with no explicit ref would install the template's
        # `main`; pin this build's release tag instead so the instance can talk to
        # this machine. The dry run stays offline (the probe is a network round
        # trip), so its argv shows the ref only when the caller passed one.
        # The same clone of a confirmed release tag of the public repository takes that
        # release's signed prebuilt dashboard instead of building it on the instance.
        dashboard_wheel_url = dashboard_wheel_sha256 = ""
        if not ship_source and not ref and not dry_run:
            ref = resolve_public_ref(repo)
            if ref:
                logger.info("the instance will install release tag %s", ref)
                if repo in ("", PUBLIC_REPO_URL):
                    dashboard_wheel_url, dashboard_wheel_sha256 = release_dashboard.signed_wheel(
                        _REF_PROBE_TIMEOUT_SECONDS
                    )
                if dashboard_wheel_sha256:
                    logger.info("the instance will install the release's signed prebuilt dashboard")
                else:
                    logger.info("the instance will build the dashboard")
            elif on_main_fallback is not None:
                on_main_fallback(
                    f"No release tag of Kiro Crew {__version__} was confirmed, so the cloud crew "
                    "installs the development build from main, which may not pair with this "
                    "Kiro Crew."
                )
    except Exception as exc:
        raise _created_nothing(exc)

    if dry_run:
        # For the dry run we can't hit AWS for the VPC or account id, so show
        # placeholders the real run will resolve. The argv shape is what matters
        # for review/tests.
        argv = build_deploy_argv(
            tag=tag,
            tier=tier,
            vpc_id="<auto>",
            subnet_id=subnet_id or "<auto>",
            associate_public_ip="<auto>",
            permissions_boundary_arn="<auto>",
            repo=repo,
            ref=ref,
            allow_ssh_cidr=allow_ssh_cidr,
            source_bucket="<auto>" if ship_source else "",
            source_key=f"{tag}/kirocrew-src.tar.gz" if ship_source else "",
            ami_id=ami_id,
            extra_packages=extra_packages,
            ssm_kms_key_arn=ssm_kms_key_arn,
            extra_managed_policy_arns=tuple(
                host_policy.managed_policy_arns("<account>", iam.partition_for_region(region))
            ),
        )
        return DeployResult(
            tag=tag,
            stack_name=stack_name(tag),
            region=region,
            status="DRY_RUN",
            dry_run=True,
            argv=argv,
        )

    # Ensure the SHARED, immutable instance permissions boundary exists (created
    # once by launcher code, not per-launch CFN — see source.ensure_instance_boundary
    # / cloud.iam). Every launch references it by its deterministic ARN; the
    # InstanceRole is capped by it. Done before the source upload so a
    # boundary-create failure (e.g. missing iam:CreatePolicy) surfaces before we
    # ship anything to S3.
    #
    # `--ssm-kms-key` selects the opt-in KMS-session boundary instead;
    # without it the default boundary is the only one named, created or read.
    # Everything up to the deploy call creates no stack for this launch (the shared
    # boundary is account-wide and kept, and the uploaded source is removed on the way
    # out), so a failure there is marked as having created nothing.
    try:
        if ssm_kms_key_arn:
            boundary_arn = source_mod.ensure_instance_kms_boundary(profile, region)
        else:
            boundary_arn = source_mod.ensure_instance_boundary(profile, region)
        # The edition's host policies, in the account the boundary ARN names (the one
        # this launch resolved). Read once, before anything is uploaded, so the argv
        # below cannot disagree with the check at the top or fail after the upload.
        extra_managed_policy_arns = tuple(
            host_policy.managed_policy_arns(
                _account_of_policy_arn(boundary_arn), iam.partition_for_region(region)
            )
        )
        # A policy the account lacks would fail the role's attach with IAM's raw 404
        # after the upload; refuse here instead, naming it.
        host_policy.require_managed_policies(extra_managed_policy_arns, profile, region)

        # Package + upload the local source so the box installs from S3 (no GitHub
        # access needed). Fall back to a git clone only if source shipping is off.
        source_bucket = source_key = ""
        if ship_source:
            try:
                once: dict[str, Any] = {"new_only": True} if create_only else {}
                source_bucket, source_key = source_mod.upload_source(tag, profile, region, **once)
            except source_mod.SourceKeyTaken as exc:
                raise TagInUse(tag) from exc
    except Exception as exc:
        raise _created_nothing(exc)

    def _cleanup_uploaded_source(failure: BaseException) -> BaseException:
        # A failed launch must leave nothing behind in S3 either (the object is
        # otherwise only removed on destroy). Best-effort. NB: the shared boundary
        # is intentionally NOT removed here — it's account-wide, reused by every
        # launch, and immutable; teardown leaves it in place.
        if ship_source and source_key:
            left = source_mod.discard_source(tag, profile, region)
            if left:  # ``run_launch`` keeps it on the job for the dashboard
                setattr(failure, "source_left", left)
        return failure

    explicit_subnet = bool(subnet_id)
    # Any failure from here to a successful deploy orphans the uploaded source —
    # network discovery/validation included — so clean it up on the way out.
    try:
        if subnet_id:
            vpc_id, subnet_id, egress_kind = resolve_explicit_subnet(
                subnet_id, profile, region, tier.instance_type
            )
        else:
            vpc_id, subnet_id, egress_kind = discover_network(
                profile, region, tier.instance_type, on_fallback=on_network_fallback
            )
        # Both paths above settle on a VPC; check the resolver BEFORE provisioning
        # anything. A private hosted zone that shadows a download host makes the
        # bootstrap fail deterministically minutes later, blaming the wrong layer.
        assert_download_hosts_resolvable(vpc_id, profile, region)
    except Exception as exc:
        raise _created_nothing(_cleanup_uploaded_source(exc))
    refused_zones: list[str] = []  # zones EC2 said have no capacity for the size
    first_attempt = True
    while True:
        argv = build_deploy_argv(
            tag=tag,
            tier=tier,
            vpc_id=vpc_id,
            subnet_id=subnet_id,
            # A NAT-routed (private) subnet must NOT get a public IP — it is unused
            # surface and can violate SCPs that deny RunInstances-with-public-IP.
            # An IGW subnet REQUIRES one for egress.
            associate_public_ip="false" if egress_kind == "nat" else "true",
            permissions_boundary_arn=boundary_arn,
            repo="" if ship_source else repo,
            ref="" if ship_source else ref,
            allow_ssh_cidr=allow_ssh_cidr,
            source_bucket=source_bucket,
            source_key=source_key,
            ami_id=ami_id,
            extra_packages=extra_packages,
            ssm_kms_key_arn=ssm_kms_key_arn,
            extra_managed_policy_arns=extra_managed_policy_arns,
            dashboard_wheel_url=dashboard_wheel_url,
            dashboard_wheel_sha256=dashboard_wheel_sha256,
            create=create_only,
        )
        # `cloudformation deploy` blocks until the stack settles (WaitCondition gates
        # on the gateway being healthy). "No changes" exits 0 with a message on reuse.
        if disable_rollback:
            argv = [*argv, "--disable-rollback"]
        created_id = ""
        if first_attempt and cancelled is not None and cancelled():
            stopped = aws.AWSError("the launch was cancelled before its stack was created")
            raise _created_nothing(_cleanup_uploaded_source(stopped))
        if create_only:
            rc, out, err, created_id = _create_new_stack(
                argv, tag, profile, region, proc_sink=proc_sink, on_stack_id=on_stack_id
            )
        else:
            rc, out, err = aws.run_aws(
                argv, profile, region, timeout=_DEPLOY_TIMEOUT, proc_sink=proc_sink
            )
        if rc == 0 or "No changes to deploy" in (out + err):
            break
        # The `aws cloudformation deploy` error is generic ("Failed to
        # create/update the stack"); the real cause is in the stack's FAILED
        # events (which include the on-box bootstrap log tail).
        # With no id, the stack under the name may be another launch's: nothing is read.
        unread = create_only and not created_id
        if create_only:
            # On a retry too: the stack refused before it was confirmed deleted.
            refused_create = unread and aws.service_error_code(err) in CREATE_REJECTED_CODES
        else:
            refused_create = first_attempt and aws.map_missing_action(err) in CREATE_REFUSED_ACTIONS
        first_attempt = False
        failures = [] if unread else get_stack_failures(tag, profile, region, **by_id(created_id))
        zone = ec2_failure.capacity_zone(failures)
        repeat = zone in refused_zones
        if zone is not None and not repeat:
            refused_zones.append(zone)
        picked = None
        # A new stack on a subnet the launcher picked moves to an untried zone; each
        # pass skips one more zone. --keep-on-failure keeps the stack, so no retry.
        stop = cancelled if cancelled is not None else (lambda: False)
        if zone and not repeat and not (reused or explicit_subnet or disable_rollback or stop()):
            picked = _network_in_another_zone(
                tag, tier, profile, region, refused_zones, on_network_fallback, created_id
            )
            # The delete takes minutes; a cancel in that time launches nothing new.
            if picked is not None and stop():
                picked = None
            if picked is not None and on_stack_id is not None:
                # The refused stack is deleted: its id names nothing of this launch now,
                # and the next create's id replaces it. A clear that cannot be kept
                # raises here, so no create runs while the deleted id is on record.
                on_stack_id("")
        if picked is None:
            # Also when the create's answer was lost: without the source a stack that did
            # start fails and rolls back, instead of running with no record that names it.
            error = ec2_failure.deploy_error(
                rc=rc,
                err=err,
                failures=failures,
                tier=tier,
                extra_managed_policy_arns=extra_managed_policy_arns,
                capacity_zones=refused_zones if zone is not None else [],
                explicit_subnet=explicit_subnet,
            )
            _cleanup_uploaded_source(error)
            raise _created_nothing(error) if refused_create else error
        vpc_id, subnet_id, egress_kind = picked

    st = describe(tag, profile, region, **by_id(created_id))
    return DeployResult(
        tag=tag,
        stack_name=stack_name(tag),
        region=region,
        instance_id=st.get("instance_id", ""),
        public_dns=st.get("public_dns", ""),
        status=st.get("stack_status", ""),
        reused=reused,
        argv=argv,
        stack_id=str(st.get("stack_id") or ""),
    )


def _create_new_stack(
    argv: list[str],
    tag: str,
    profile: str,
    region: str,
    *,
    proc_sink: Optional[Any],
    on_stack_id: Optional[Callable[[str], None]],
) -> tuple[int, str, str, str]:
    """Run the ``create-stack`` *argv*, then wait for that stack by its id.

    Returns ``(rc, stdout, stderr, stack_id)``. ``create-stack`` refuses a name that
    exists (:class:`TagInUse`), where ``cloudformation deploy`` would update that stack,
    and its answer names the new stack. *on_stack_id* gets the id before the wait, so a
    restart minutes into it still finds the stack. The id is ``""`` when nothing was
    created or the answer was lost (a timeout): no lookup by name fills it in.
    """
    # The CLI sends a request again when its answer is lost on the network. The token
    # makes that second send the same request, not a refusal of our own stack's name.
    token = ["--client-request-token", uuid.uuid4().hex]
    # ``proc_sink`` gets the wait only: a cancel that ended this short call would lose
    # the id of a stack AWS is already creating.
    rc, out, err = aws.run_aws(
        [*argv, *token, "--output", "json"], profile, region, timeout=_POLL_TIMEOUT
    )
    if rc != 0:
        if aws.service_error_code(err) == "AlreadyExistsException":
            # The uploaded source stays: its key is the tag, so the other launch reads it.
            raise _created_nothing(TagInUse(tag))
        return rc, out, err, ""
    try:
        stack_id = validate_stack_id(json.loads(out)["StackId"], tag, region)
    except (ValueError, KeyError, TypeError, ValidationError):
        return 1, out, f"CloudFormation did not name the stack it created for {tag}", ""
    if on_stack_id is not None:
        on_stack_id(stack_id)
    rc, out, err = aws.run_aws(
        ["cloudformation", "wait", "stack-create-complete", "--stack-name", stack_id],
        profile,
        region,
        timeout=_DEPLOY_TIMEOUT,
        proc_sink=proc_sink,
    )
    return rc, out, err, stack_id


# --- discovery / status -----------------------------------------------------


class TagInUse(RuntimeError):
    """A fresh launch's tag names a stack or source archive that already exists.

    Nothing was changed.
    """

    def __init__(self, tag: str) -> None:
        super().__init__(f"the name {stack_name(tag)} is already in use; launch again")


def _created_nothing(exc: BaseException) -> BaseException:
    """Mark *exc*: this launch created no stack (``LaunchJob.created_nothing``)."""
    try:
        setattr(exc, "created_nothing", True)
    except (AttributeError, TypeError):  # pragma: no cover - an exception without a dict
        pass
    return exc


#: CloudFormation's answer for a stack that does not exist (``find_stack``).
_STACK_NOT_FOUND = re.compile(r"Stack with id \S+ does not exist")


def find_stack(
    tag: str, profile: str = "", region: str = "", *, stack_id: str = ""
) -> Optional[dict[str, Any]]:
    """Return the CloudFormation stack summary for ``tag``, or None if absent.

    With *stack_id* the lookup names that one stack, never a later one under the same
    name. A deleted stack stays readable by its id as ``DELETE_COMPLETE``, which is
    absent here; an id of another account (the profile now points elsewhere) is an
    error from AWS, never absent.

    Only a genuine "does not exist" is reported as absent (``None``). Any other
    non-zero exit — throttling, network, expired SSO, or ``AccessDenied`` on
    ``cloudformation:DescribeStacks`` — is raised as an :class:`aws.AWSError`, so
    callers like :func:`destroy` never mistake a transient failure for "already
    gone" and falsely report that a still-billing stack was removed.
    """
    ref = _stack_ref(tag, stack_id, region)
    rc, out, err = aws.run_aws(
        ["cloudformation", "describe-stacks", "--stack-name", ref, "--output", "json"],
        profile,
        region,
        timeout=_POLL_TIMEOUT,
    )
    if rc != 0:
        # CloudFormation's ValidationError for a stack that truly does not exist names
        # the stack; only that means "absent". An expired SSO session also says "does
        # not exist" ("Token for ... does not exist"), and must raise like any failure.
        if _STACK_NOT_FOUND.search(err):
            return None
        missing = aws.map_missing_action(err)
        lead = f"could not query stack {stack_name(tag)}"
        summary = f"{lead}: {aws.grant_remedy(missing, err)}" if missing else ""
        cause = err.strip()[:300]
        raise aws.AWSError(
            f"{summary} — {cause}" if summary else f"{lead}: {cause}",
            action="cloudformation:DescribeStacks",
            missing_action=missing,
            returncode=rc,
            stderr=err,
            summary=summary,
            detail=err.strip() if summary else "",
        )
    stack = ec2_failure.described_stack(out, stack_name(tag))
    if stack_id and stack.get("StackStatus") == "DELETE_COMPLETE":
        return None
    # A stack merely NAMED kirocrew-<tag> isn't necessarily ours — verify the
    # kirocrew:managed tag. A same-named but UNTAGGED stack is a collision with
    # something we didn't create: raise (not return None), because "None" means
    # "absent" to deploy() and would make it run `cloudformation deploy` against
    # the foreign stack. Raising makes every caller (deploy/destroy/stop/start/
    # status) abort instead.
    tags = {t.get("Key"): t.get("Value") for t in stack.get("Tags", [])}
    if tags.get(MANAGED_TAG_KEY) != "true":
        raise aws.AWSError(
            f"a CloudFormation stack named {stack_name(tag)} already exists but is NOT tagged "
            f"{MANAGED_TAG_KEY}=true — refusing to touch it (Kiro Crew didn't create it). Remove "
            "it, launch again from the dashboard (it picks a new name), or use a different --tag.",
            action="cloudformation:DescribeStacks",
        )
    # Also require the instance tag to match THIS tag. A managed stack that
    # merely shares the kirocrew- name prefix but carries a different
    # kirocrew:instance value is not this launch's stack — destroy/stop/start
    # must not act on it. (The stack is looked up by name, so this guards against
    # a managed stack whose instance tag was changed or that a companion tool
    # created under the same prefix.)
    inst = tags.get(INSTANCE_TAG_KEY)
    if inst is not None and inst != tag:
        raise aws.AWSError(
            f"stack {stack_name(tag)} is {MANAGED_TAG_KEY}=true but its {INSTANCE_TAG_KEY} tag is "
            f"'{inst}', not '{tag}' — refusing to touch it (it isn't this launch's stack). Launch "
            "again from the dashboard (it picks a new name), or pass the correct --tag.",
            action="cloudformation:DescribeStacks",
        )
    return stack


def get_stack_failures(
    tag: str, profile: str = "", region: str = "", *, stack_id: str = ""
) -> list[dict[str, str]]:
    """Return the FAILED stack events (most-relevant first) for a failed deploy.

    By *stack_id* when given, so they are never another stack's under the same name.

    Turns the opaque ``aws cloudformation deploy`` error into the actual root
    cause. Each entry is ``{resource, status, reason}``. For a WaitCondition
    failure the ``reason`` includes the on-box bootstrap log tail (folded in by
    the template's ``fail()``), so the user sees exactly what went wrong on the
    instance even though CloudFormation already terminated it.
    """
    rc, out, _err = aws.run_aws(
        [
            "cloudformation",
            "describe-stack-events",
            "--stack-name",
            _stack_ref(tag, stack_id, region),
            "--output",
            "json",
        ],
        profile,
        region,
        timeout=_POLL_TIMEOUT,
    )
    if rc != 0:
        return []
    try:
        events = json.loads(out or "{}").get("StackEvents", [])
    except json.JSONDecodeError:
        return []
    # The generic cascade lines CloudFormation adds to siblings ("failed to
    # create: [WaitCondition]", "creation cancelled") are usually the NEWEST
    # events, so they'd sort to the front and bury the real root cause. Collect
    # specific and generic reasons separately, then concatenate specific-first
    # so a consumer reading failures[0] always gets the most useful reason.
    generic_reasons = {
        "",
        "Resource creation cancelled",
        "The following resource(s) failed to create: [WaitCondition].",
    }
    specific: list[dict[str, str]] = []
    generic: list[dict[str, str]] = []
    for ev in events:  # events are newest-first
        status = ev.get("ResourceStatus", "")
        if "FAILED" not in status:
            continue
        reason = ev.get("ResourceStatusReason", "") or ""
        entry = {
            "resource": ev.get("LogicalResourceId", ""),
            "status": status,
            "reason": reason,
        }
        (generic if reason in generic_reasons else specific).append(entry)
    # Drop generic noise entirely when a specific reason exists; otherwise keep
    # the generic ones so the caller still has something to report.
    return specific if specific else generic


def list_stack_events(tag: str, profile: str = "", region: str = "") -> list[dict[str, str]]:
    """Return stack events oldest-first: ``{id, resource, status, reason, physical_id}``.

    Used by the launcher to stream live progress during ``deploy`` so the user
    sees each resource come up (and the failure reason) instead of a spinner.
    """
    rc, out, _err = aws.run_aws(
        [
            "cloudformation",
            "describe-stack-events",
            "--stack-name",
            stack_name(tag),
            "--output",
            "json",
        ],
        profile,
        region,
        timeout=_POLL_TIMEOUT,
    )
    if rc != 0:
        return []
    try:
        events = json.loads(out or "{}").get("StackEvents", [])
    except json.JSONDecodeError:
        return []
    out_events: list[dict[str, str]] = []
    for ev in reversed(events):  # oldest first
        out_events.append(
            {
                "id": ev.get("EventId", ""),
                "resource": ev.get("LogicalResourceId", ""),
                "status": ev.get("ResourceStatus", ""),
                "reason": ev.get("ResourceStatusReason", "") or "",
                "physical_id": ev.get("PhysicalResourceId", "") or "",
            }
        )
    return out_events


def _outputs(stack: dict[str, Any]) -> dict[str, str]:
    return {o["OutputKey"]: o.get("OutputValue", "") for o in stack.get("Outputs", [])}


def describe(
    tag: str, profile: str = "", region: str = "", *, stack_id: str = ""
) -> dict[str, Any]:
    """Full status for one instance: stack state + outputs + live EC2 state.

    By *stack_id* when given (:func:`find_stack`).
    """
    tag = validate_tag(tag)
    profile = validate_profile(profile)
    region = validate_region(region)
    stack = find_stack(tag, profile, region, **by_id(stack_id))
    if not stack:
        return {"tag": tag, "exists": False}

    outs = _outputs(stack)
    params = {p["ParameterKey"]: p.get("ParameterValue", "") for p in stack.get("Parameters") or []}
    instance_id = outs.get("InstanceId", "")
    result: dict[str, Any] = {
        "tag": tag,
        "exists": True,
        "stack_name": stack.get("StackName", stack_name(tag)),
        "stack_id": str(stack.get("StackId") or ""),
        "stack_status": stack.get("StackStatus", ""),
        "instance_id": instance_id,
        "public_dns": outs.get("PublicDnsName", ""),
        "region": outs.get("Region", region),
        # Shared with other crews and outside the stack, so deleting it keeps both.
        "boundary_policy": params.get("PermissionsBoundaryArn", "").rsplit("/", 1)[-1],
        "source_bucket": params.get("SourceBucket", ""),
    }
    if instance_id:
        result["instance_state"] = _instance_state(instance_id, profile, region)
    return result


def _instance_state(instance_id: str, profile: str, region: str) -> str:
    """The state name; ``""`` when EC2 has no such instance; ``"unknown"`` when unread.

    For an instance EC2 does not return, ``--output text`` prints the literal ``None``;
    a failed call, or one that printed nothing, says nothing about the instance.
    """
    rc, out, _err = aws.run_aws(
        [
            "ec2",
            "describe-instances",
            "--instance-ids",
            instance_id,
            "--query",
            "Reservations[0].Instances[0].State.Name",
            "--output",
            "text",
        ],
        profile,
        region,
        timeout=_POLL_TIMEOUT,
    )
    if rc != 0:
        return "unknown"
    state = out.strip()
    return "" if state == "None" else state or "unknown"


def list_instances(profile: str = "", region: str = "") -> list[dict[str, Any]]:
    """List all launcher-managed instances live by tag (stateless-by-tag)."""
    profile = validate_profile(profile)
    region = validate_region(region)
    data = aws.checked_json(
        [
            "resourcegroupstaggingapi",
            "get-resources",
            "--tag-filters",
            f"Key={MANAGED_TAG_KEY},Values=true",
            "--resource-type-filters",
            "ec2:instance",
        ],
        profile,
        region,
        action="tag:GetResources",
    )
    out: list[dict[str, Any]] = []
    for mapping in data.get("ResourceTagMappingList", []) if isinstance(data, dict) else []:
        arn = mapping.get("ResourceARN", "")
        tags = {t["Key"]: t["Value"] for t in mapping.get("Tags", [])}
        tag = tags.get(INSTANCE_TAG_KEY, "")
        instance_id = arn.rsplit("/", 1)[-1] if "/" in arn else ""
        state = _instance_state(instance_id, profile, region) if instance_id else ""
        # The tagging API keeps returning an instance after it is gone; only
        # surface live ones (running/stopped/pending/stopping/...), not
        # terminated/shutting-down or one EC2 does not have at all ("").
        if state in ("", "terminated", "shutting-down"):
            continue
        out.append({"tag": tag, "instance_id": instance_id, "instance_state": state})
    return sorted(out, key=lambda r: r["tag"])


def list_stacks(profile: str = "", region: str = "") -> list[dict[str, Any]]:
    """List KiroCrew CloudFormation stacks by deterministic stack prefix."""
    profile = validate_profile(profile)
    region = validate_region(region)
    data = aws.checked_json(
        [
            "cloudformation",
            "list-stacks",
            "--stack-status-filter",
            *_DISCOVERABLE_STACK_STATES,
            "--output",
            "json",
        ],
        profile,
        region,
        action="cloudformation:ListStacks",
    )
    out: list[dict[str, Any]] = []
    summaries = data.get("StackSummaries", []) if isinstance(data, dict) else []
    for summary in summaries:
        name = str(summary.get("StackName", ""))
        if not name.startswith(STACK_PREFIX):
            continue
        tag = name[len(STACK_PREFIX) :]
        if not tag:
            continue
        out.append(
            {
                "tag": tag,
                "stack_name": name,
                "stack_status": str(summary.get("StackStatus", "")),
            }
        )
    return sorted(out, key=lambda r: r["tag"])


def live_instance_tags(profile: str = "", region: str = "") -> set[str]:
    """The ``kirocrew:instance`` tag of every launcher-managed instance that still exists.

    One filtered ``describe-instances`` whatever the number of stacks, so a stack's
    name never vouches for it: a stack named ``kirocrew-<tag>`` whose instance was
    terminated, or that Kiro Crew never made, has no live instance carrying both tags.
    """
    profile = validate_profile(profile)
    region = validate_region(region)
    data = aws.checked_json(
        [
            "ec2",
            "describe-instances",
            "--filters",
            f"Name=tag:{MANAGED_TAG_KEY},Values=true",
            "Name=instance-state-name,Values=pending,running,stopping,stopped",
        ],
        profile,
        region,
        action="ec2:DescribeInstances",
    )
    tags: set[str] = set()
    for reservation in data.get("Reservations", []) if isinstance(data, dict) else []:
        for instance in reservation.get("Instances", []):
            for pair in instance.get("Tags", []):
                if pair.get("Key") == INSTANCE_TAG_KEY and pair.get("Value"):
                    tags.add(pair["Value"])
    return tags


# --- pause / resume ---------------------------------------------------------


def _instance_id_for(tag: str, profile: str, region: str) -> str:
    st = describe(tag, profile, region)
    if not st.get("exists"):
        raise aws.AWSError(f"no KiroCrew instance found for tag '{tag}'")
    iid = st.get("instance_id", "")
    if not iid:
        raise aws.AWSError(f"instance for '{tag}' has no instance id (stack still creating?)")
    return iid


def stop(tag: str, profile: str = "", region: str = "") -> dict[str, Any]:
    """Stop the instance (pauses compute billing; EBS still bills)."""
    aws.assert_human_action("ec2:StopInstances")
    tag = validate_tag(tag)
    profile = validate_profile(profile)
    region = validate_region(region)
    iid = _instance_id_for(tag, profile, region)
    aws.checked(
        ["ec2", "stop-instances", "--instance-ids", iid],
        profile,
        region,
        action="ec2:StopInstances",
    )
    return {"tag": tag, "instance_id": iid, "action": "stop"}


def start(tag: str, profile: str = "", region: str = "") -> dict[str, Any]:
    """Start a stopped instance."""
    aws.assert_human_action("ec2:StartInstances")
    tag = validate_tag(tag)
    profile = validate_profile(profile)
    region = validate_region(region)
    iid = _instance_id_for(tag, profile, region)
    aws.checked(
        ["ec2", "start-instances", "--instance-ids", iid],
        profile,
        region,
        action="ec2:StartInstances",
    )
    return {"tag": tag, "instance_id": iid, "action": "start"}


# --- destroy (full uninstall / remove from AWS) -----------------------------


def build_destroy_argv(tag: str, stack_ref: str = "") -> list[str]:
    """The exact ``delete-stack`` argv (also the dry-run output); *stack_ref* is the id."""
    return ["cloudformation", "delete-stack", "--stack-name", stack_ref or stack_name(tag)]


def destroy(
    tag: str,
    profile: str = "",
    region: str = "",
    *,
    wait: bool = True,
    dry_run: bool = False,
    stack_id: str = "",
) -> dict[str, Any]:
    """Full teardown: ``delete-stack`` removes every resource the launch created.

    With *stack_id* the lookup, the delete and the wait all name that one stack, so a
    stack rebuilt under the same name is never deleted (:func:`find_stack`).

    This is the clean uninstall/remove-from-AWS path — instance, IAM role +
    instance profile, security group, and EBS volume all go away. Idempotent:
    deleting an already-gone stack is a no-op success.

    ``dry_run`` returns the argv without calling AWS. When ``wait`` is true this
    blocks on :func:`wait_for_delete` and returns its verdict as ``destroyed``:
    ``False`` means the wait did not confirm ``DELETE_COMPLETE``
    (``DELETE_FAILED``, the timeout, or any other failed ``wait`` call). That
    outcome is returned, never raised.
    """
    if not dry_run:
        aws.assert_human_action("cloudformation:DeleteStack")
    tag = validate_tag(tag)
    profile = validate_profile(profile)
    region = validate_region(region)

    argv = build_destroy_argv(tag, _stack_ref(tag, stack_id, region))
    if dry_run:
        return {
            "tag": tag,
            "stack_name": stack_name(tag),
            "action": "destroy",
            "dry_run": True,
            "argv": argv,
        }

    stack = find_stack(tag, profile, region, **by_id(stack_id))
    if not stack:
        return {
            "tag": tag,
            "stack_name": stack_name(tag),
            "action": "destroy",
            "destroyed": True,
            "already_absent": True,
        }

    aws.checked(argv, profile, region, action="cloudformation:DeleteStack", timeout=_POLL_TIMEOUT)
    if not wait:
        return {
            "tag": tag,
            "stack_name": stack_name(tag),
            "action": "destroy",
            "destroyed": True,
            "waited": False,
        }

    final = wait_for_delete(tag, profile, region, **by_id(stack_id))
    return {
        "tag": tag,
        "stack_name": stack_name(tag),
        "action": "destroy",
        "destroyed": final,
        "waited": True,
    }


def wait_for_delete(tag: str, profile: str = "", region: str = "", *, stack_id: str = "") -> bool:
    """Block until the stack (*stack_id* when given) is gone. Returns True on DELETE_COMPLETE."""
    ref = _stack_ref(tag, stack_id, region)
    rc, _out, _err = aws.run_aws(
        ["cloudformation", "wait", "stack-delete-complete", "--stack-name", ref],
        profile,
        region,
        timeout=_DEPLOY_TIMEOUT,
    )
    # `wait` exits 0 when the stack reaches DELETE_COMPLETE (including "not found").
    return rc == 0


def wait_for_create(tag: str, profile: str = "", region: str = "", *, stack_id: str = "") -> bool:
    """Block until a stack being created (*stack_id* when given) settles.

    Returns True on CREATE_COMPLETE.
    """
    ref = _stack_ref(tag, stack_id, region)
    rc, _out, _err = aws.run_aws(
        ["cloudformation", "wait", "stack-create-complete", "--stack-name", ref],
        profile,
        region,
        timeout=_DEPLOY_TIMEOUT,
    )
    return rc == 0
