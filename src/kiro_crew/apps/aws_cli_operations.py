"""The AWS CLI operations an app may declare in ``permissions.awsCli``, frozen.

Each entry is one ``aws <service> <operation>`` call that the app repository of the
former built-in builds today, with the operation flags those calls pass and nothing else.
They were read from that repository's source; the module and function of each call are
named beside it, so widening the table is a ruling, never an edit (D8, option A: the AWS
CLI takes aws arguments only). The four bucket-hardening puts the deploy engine's
``_harden_bucket`` runs for that app are core's argv, not the app's, and are not on the
table: the gateway runs them itself on a bucket the app just created
(``AwsCliSDK.harden_bucket``, ruling D18 A). An app declares
the entries it uses as ``"<service> <operation>"`` strings, the trust prompt lists them,
and every call is checked against both: the table here, and the app's own live
declaration (``apps/aws_cli_sdk.py``).

No flag on the table changes where a call runs or what it prints about itself:
``--profile``, ``--region``, ``--endpoint-url``, ``--debug``, ``--ca-bundle``,
``--no-verify-ssl`` and every ``--cli-*`` are on no entry, because the gateway sets the
call's profile and region itself. Pure data, so the manifest's validation imports it
without leaving an MCP server's pre-list import budget. Nothing here names an app id.
"""

from __future__ import annotations

from typing import Any

#: The manifest key under ``permissions``.
GRANT_KEY = "awsCli"

#: ``(service, operation) -> the flags it may carry``, each from the app's call site
#: (``backend/<module>.py`` and the function that builds the argv).
OPERATION_FLAGS: dict[tuple[str, str], frozenset[str]] = {
    # backup_parts/uploads.py _authorize_upload and _authorize_recovery_read.
    ("sts", "get-caller-identity"): frozenset({"--output"}),
    # storage_drive.py find_drive.
    ("resourcegroupstaggingapi", "get-resources"): frozenset(
        {"--output", "--resource-type-filters", "--tag-filters"}
    ),
    # costs.py fetch_month_costs.
    ("ce", "get-cost-and-usage"): frozenset(
        {"--filter", "--granularity", "--group-by", "--metrics", "--output", "--time-period"}
    ),
    # storage.py presign.
    ("s3", "presign"): frozenset({"--expires-in"}),
    # storage.py copy_object.
    ("s3api", "copy-object"): frozenset(
        {
            "--bucket",
            "--copy-source",
            "--expected-bucket-owner",
            "--expected-source-bucket-owner",
            "--key",
        }
    ),
    # storage_drive.py create_drive.
    ("s3api", "create-bucket"): frozenset({"--bucket", "--create-bucket-configuration"}),
    ("s3api", "put-bucket-versioning"): frozenset({"--bucket", "--versioning-configuration"}),
    # storage_drive.py _assert_owned_by.
    ("s3api", "head-bucket"): frozenset({"--bucket", "--expected-bucket-owner"}),
    # storage_drive.py ensure_tls_only_policy.
    ("s3api", "get-bucket-policy"): frozenset({"--bucket", "--expected-bucket-owner", "--output"}),
    ("s3api", "put-bucket-policy"): frozenset({"--bucket", "--expected-bucket-owner", "--policy"}),
    # storage.py list_section, list_library_folders, list_object_keys, delete_prefix,
    # usage and search_keys, and backup_parts/catalog.py _install_folders.
    ("s3api", "list-objects-v2"): frozenset(
        {
            "--bucket",
            "--delimiter",
            "--expected-bucket-owner",
            "--max-items",
            "--output",
            "--prefix",
            "--query",
            "--starting-token",
        }
    ),
    # storage_versions.py list_object_versions.
    ("s3api", "list-object-versions"): frozenset(
        {
            "--bucket",
            "--expected-bucket-owner",
            "--max-items",
            "--output",
            "--prefix",
            "--starting-token",
        }
    ),
    # storage.py head_object_meta.
    ("s3api", "head-object"): frozenset(
        {"--bucket", "--expected-bucket-owner", "--key", "--output"}
    ),
    # storage.py get_file and storage_staging.py get_object_head_bytes.
    ("s3api", "get-object"): frozenset(
        {"--bucket", "--expected-bucket-owner", "--key", "--output", "--range", "--version-id"}
    ),
    # storage.py put_file and create_folder.
    ("s3api", "put-object"): frozenset(
        {"--body", "--bucket", "--content-type", "--expected-bucket-owner", "--key", "--output"}
    ),
    # storage.py delete_key.
    ("s3api", "delete-object"): frozenset({"--bucket", "--expected-bucket-owner", "--key"}),
    # storage.py delete_prefix and storage_versions.py delete_object_versions.
    ("s3api", "delete-objects"): frozenset(
        {"--bucket", "--delete", "--expected-bucket-owner", "--output"}
    ),
}

#: The flags whose value the CLI takes as a single string (or a list of strings), never
#: as a structure: their value is never parsed as shorthand. Every other flag on the
#: table takes a structure, written as JSON or as the CLI's shorthand, and shorthand can
#: load a local file into a member (``Key@=file://<path>``), so such a value is checked
#: (``aws_cli_sdk.args_refusal``).
SCALAR_FLAGS: frozenset[str] = frozenset(
    {
        "--body",
        "--bucket",
        "--content-type",
        "--copy-source",
        "--delimiter",
        "--expected-bucket-owner",
        "--expected-source-bucket-owner",
        "--expires-in",
        "--granularity",
        "--key",
        "--max-items",
        "--metrics",
        "--output",
        "--policy",
        "--prefix",
        "--query",
        "--range",
        "--resource-type-filters",
        "--starting-token",
        "--version-id",
    }
)

#: The flags that take a list: every value up to the next flag is one member, as
#: ``--tag-filters Key=a,Values=b Key=c,Values=d`` (storage_drive.py find_drive).
LIST_FLAGS: frozenset[str] = frozenset(
    {"--group-by", "--metrics", "--resource-type-filters", "--tag-filters"}
)

#: ``aws configure get <setting>`` (accounts.py classify_profile and
#: configured_region): how a profile signs in and its region. Never a key: ``aws_secret_access_key`` and ``aws_session_token`` are
#: settings too. ``login_session`` is the line ``aws login`` writes: it names who
#: signed in and holds no secret.
CONFIGURE_GET_SETTINGS: frozenset[str] = frozenset(
    {"region", "sso_session", "sso_start_url", "credential_process", "login_session"}
)
#: The declared entry for ``aws configure get <setting>``.
CONFIGURE_ENTRY = "configure get"
#: The declared entry, and the whole argv, of ``aws --version`` (accounts.py
#: aws_cli_is_v1).
VERSION_ENTRY = "--version"

#: Every entry an app may declare, in a stable order.
DECLARABLE: tuple[str, ...] = (
    *sorted(f"{service} {operation}" for service, operation in OPERATION_FLAGS),
    CONFIGURE_ENTRY,
    VERSION_ENTRY,
)
_DECLARABLE = frozenset(DECLARABLE)


def entry_of(args: Any) -> str:
    """The declared entry *args* runs under, or ``""`` for an argv no entry covers."""
    if not isinstance(args, (list, tuple)) or not args:
        return ""
    if list(args) == [VERSION_ENTRY]:
        return VERSION_ENTRY
    if len(args) >= 2 and isinstance(args[0], str) and isinstance(args[1], str):
        entry = f"{args[0]} {args[1]}"
        return entry if entry in _DECLARABLE else ""
    return ""


def declared_aws_operations(value: Any) -> list[str]:
    """The known entries of a ``permissions.awsCli`` value, once each, in its order."""
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(e for e in value if isinstance(e, str) and e in _DECLARABLE))


def aws_cli_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_KEY` grant entries a manifest's ``permissions`` (parsed or raw) declare.

    The family is staged like every other per-entry grant: an install approves what the
    trust prompt listed, and an update that adds an operation holds it until the owner
    approves it.
    """
    raw = permissions.get(GRANT_KEY) if isinstance(permissions, dict) else None
    if not isinstance(permissions, dict):
        raw = getattr(permissions, GRANT_KEY, None)
    return {GRANT_KEY: declared_aws_operations(raw)}


def aws_cli_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``awsCliGrant`` key of an app row, absent when nothing is declared.

    ``approved`` lists the declared operations the owner's approved set holds, which is
    all the gateway runs; ``staged`` the declared ones it does not, which the detail page
    offers for approval.
    """
    permissions = (
        manifest.get("permissions")
        if isinstance(manifest, dict)
        else getattr(manifest, "permissions", None)
    )
    declared = aws_cli_grant_entries(permissions)[GRANT_KEY]
    if not declared:
        return {}
    # Deferred: this module stays pure data for the manifest's validation, and the
    # facade's family imports ``point_grants``, which reads this module.
    from kiro_crew.apps.manager import staged_app_grants  # noqa: PLC0415

    held = set(staged_app_grants(name, GRANT_KEY, lambda: declared))
    approved = [e for e in declared if e in held]
    return {"awsCliGrant": {"approved": approved, "staged": [e for e in declared if e not in held]}}


def aws_cli_errors(value: Any) -> list[str]:
    """Validation errors of ``permissions.awsCli``; empty when valid or absent."""
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(e, str) for e in value):
        return ["permissions.awsCli must be an array of strings"]
    errors = [
        f"permissions.awsCli entry is not an AWS CLI operation an app may declare: {e!r}"
        for e in value
        if e not in _DECLARABLE
    ]
    if len(set(value)) != len(value):
        errors.append("permissions.awsCli repeats an entry")
    return errors


__all__ = [
    "CONFIGURE_ENTRY",
    "CONFIGURE_GET_SETTINGS",
    "DECLARABLE",
    "GRANT_KEY",
    "LIST_FLAGS",
    "OPERATION_FLAGS",
    "SCALAR_FLAGS",
    "VERSION_ENTRY",
    "aws_cli_errors",
    "aws_cli_grant_entries",
    "aws_cli_grant_row",
    "declared_aws_operations",
    "entry_of",
]
