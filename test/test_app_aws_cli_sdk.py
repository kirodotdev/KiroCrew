"""``ctx.aws_cli`` (seam level 33): the AWS CLI through the gateway's chokepoint.

What is pinned, per ruling D8 A ("align everything with the built-in version and go
through the gateway"): the capability exists only for a manifest that declares its
operations in ``permissions.awsCli``, and every call re-reads that declaration and the
owner's sealed enable; the argv is an allowlist of the frozen table, each operation with
its own flags only, and the gateway sets the profile and region itself; local files are
reached only inside the call's own staging directory, opened by the gateway; a paid call
runs only under a ticket the gateway issued against the operator's recorded consent, with
the grant and the live account re-checked right before it; both output streams are
redacted but for a share link; every refusal runs nothing and writes one denial row; and
the grant is shown at install, disclosed before a store install and held to the wheel copy
at adoption.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import aws_consent, platform_compat
from kiro_crew.apps import aws_cli_operations as ops
from kiro_crew.apps import aws_cli_sdk as cli
from kiro_crew.apps import host_exec_grants, manager
from kiro_crew.apps.builtin_adoption_baseline import GrantBaseline
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.context import build_app_context
from kiro_crew.apps.manifest import AppManifest, Permissions
from kiro_crew.apps.official_catalog import _disclosed_permissions_manifest
from kiro_crew.apps.permissions import format_permissions_summary
from kiro_crew.deploy import engine
from kiro_crew.deploy import transfer_staging as staging_mod
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

APP = "cloud-app"
PROFILE = "work"
REGION = "eu-west-1"
ACCOUNT = "123456789012"


class _Rows:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


@pytest.fixture()
def rows(monkeypatch) -> list[dict[str, Any]]:
    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    return sink.rows


@pytest.fixture()
def granted(monkeypatch) -> dict[str, Any]:
    """The app declares the grant and the owner's enable marker stands; both switchable."""
    state: dict[str, Any] = {"declares": True, "enabled": True, "ops": list(ops.DECLARABLE)}

    def _manifest(name: str) -> AppManifest | None:
        if name != APP:
            return None
        perms = {"awsCli": list(state["ops"])} if state["declares"] else {}
        return AppManifest.from_dict({"name": APP, "version": "1.0.0", "permissions": perms})

    def _approved(name, family, read_declared):
        declared = read_declared() or []
        held = state.get("approved")
        return [e for e in declared if held is None or e in held]

    monkeypatch.setattr(manager, "get_app_manifest", _manifest)
    monkeypatch.setattr(manager, "staged_app_grants", _approved)
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda n: state["enabled"])
    return state


#: The account the fake CLI's identity probe answers; a test moves it.
LIVE = {"account": ACCOUNT}


@pytest.fixture()
def calls(monkeypatch) -> list[tuple[list[str], str, int, dict[str, Any]]]:
    """Every call that reaches the deploy engine's chokepoint, but the live account probe.

    The identity probe a paid call runs first answers :data:`LIVE`'s account and is
    kept apart (``calls.probes``), so each test reads the calls it made.
    """
    seen = _Calls()
    LIVE["account"] = ACCOUNT

    def _run_aws(args, profile, timeout=30, **extra):
        if list(args[:2]) == ["sts", "get-caller-identity"] and timeout == cli.PROBE_TIMEOUT_SECS:
            seen.probes.append((list(args), profile))
            if LIVE["account"] is None:
                return 255, "", "Unable to locate credentials"
            return 0, '{"Account": "%s"}' % LIVE["account"], ""
        if "stdin_fd" in extra:
            seen.body_inode = os.fstat(extra["stdin_fd"]).st_ino
            seen.bodies.append(os.pread(extra["stdin_fd"], 1024, 0))
        seen.append((list(args), profile, timeout, dict(extra)))
        return 0, '{"ok": true}', ""

    monkeypatch.setattr(engine, "run_aws", _run_aws)
    return seen


class _Calls(list):
    def __init__(self) -> None:
        super().__init__()
        self.probes: list[tuple[list[str], str]] = []
        self.bodies: list[bytes] = []
        self.body_inode: int | None = None


@pytest.fixture()
def consent(monkeypatch) -> dict[str, Any]:
    """The consent store holds an S3 grant for PROFILE; ``allow`` switches the live check."""
    state: dict[str, Any] = {
        "allow": True,
        "grant": aws_consent.Grant(
            service="s3",
            profile=PROFILE,
            region=REGION,
            account=ACCOUNT,
            arn=f"arn:aws:iam::{ACCOUNT}:user/me",
            granted_at="2026-12-01T00:00:00Z",
        ),
        "checked": [],
    }

    async def _refuse_and_log(service, *, profile, region, probe_timeout=None):
        state["checked"].append((service, profile, region))
        return state["allow"]

    def _read_grant(service):
        grant = state["grant"]
        if isinstance(grant, Exception):
            raise grant
        return grant if grant is not None and grant.service == service else None

    monkeypatch.setattr(aws_consent, "refuse_and_log", _refuse_and_log)
    monkeypatch.setattr(aws_consent, "read_grant", _read_grant)
    return state


def _sdk() -> cli.AwsCliSDK:
    return cli.AwsCliSDK(APP)


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, FALLBACK_TIMEOUT_SECS))


def _refused(rows: list[dict[str, Any]], reason: str) -> None:
    assert rows and rows[-1]["outcome"] == "denied" and rows[-1]["error"] == reason, rows
    assert rows[-1]["caller"] == f"app:{APP}" and rows[-1]["source"] == "app_context"


#: A paid call as an app passes it: the owner pinned to the ticket's account.
OWNED = ["--expected-bucket-owner", ACCOUNT]
LIST = ["s3api", "list-objects-v2", "--bucket", "b", "--output", "json", *OWNED]


# ── the declaration ─────────────────────────────────────────────────────────


def test_only_a_list_of_strings_declares_operations() -> None:
    perms = Permissions.from_dict({"awsCli": ["s3api list-objects-v2"]})
    assert perms.awsCli == ["s3api list-objects-v2"] and not perms.bad_aws_cli
    assert perms.to_dict()["awsCli"] == ["s3api list-objects-v2"]
    for value in (True, "s3api list-objects-v2", [3]):
        perms = Permissions.from_dict({"awsCli": value})
        assert perms.awsCli == [] and perms.bad_aws_cli
        assert "permissions.awsCli must be an array of strings" in perms.list_errors()


def test_an_entry_off_the_table_fails_validation() -> None:
    errors = ops.aws_cli_errors(["s3api list-objects-v2", "s3api delete-bucket"])
    assert errors and "'s3api delete-bucket'" in errors[0]
    assert ops.aws_cli_errors(["sts get-caller-identity", "sts get-caller-identity"])
    assert ops.aws_cli_errors(list(ops.DECLARABLE)) == []


def test_the_context_carries_it_only_for_a_declaring_manifest(tmp_path) -> None:
    sdk = build_app_context(APP, tmp_path, permissions={"awsCli": ["--version"]}).aws_cli
    assert isinstance(sdk, cli.AwsCliSDK)
    for perms in ({}, {"awsCli": True}, {"awsCli": []}, {"awsCli": ["s3 cp"]}):
        assert build_app_context(APP, tmp_path, permissions=perms).aws_cli is None


def test_an_operation_an_update_added_waits_for_the_owner(granted, calls, rows) -> None:
    """Declared is not enough: the owner's approved set must hold it, as for any staged grant."""
    from kiro_crew.apps.point_grants import explicit_only_grant_families, point_grant_families

    assert ops.GRANT_KEY in point_grant_families()
    assert ops.GRANT_KEY in explicit_only_grant_families()
    assert ops.aws_cli_grant_entries({"awsCli": ["--version", "s3 cp"]}) == {
        "awsCli": ["--version"]
    }
    granted["approved"] = {"sts get-caller-identity"}
    _sdk().run(["sts", "get-caller-identity"], PROFILE, 20)
    with pytest.raises(cli.AwsCliRefused) as raised:
        _sdk().run(["s3api", "delete-objects", "--bucket", "b", "--delete", "{}"], PROFILE)
    assert raised.value.reason == cli.NOT_APPROVED
    assert len(calls) == 1
    _refused(rows, cli.NOT_APPROVED)
    granted["approved"] = set()
    with pytest.raises(cli.AwsCliRefused) as raised:
        with _sdk().staging():
            pass
    assert raised.value.reason == cli.NOT_APPROVED


def test_an_approval_reaches_a_context_built_while_the_operation_waited(
    granted, calls, tmp_path
) -> None:
    """The hook context is built once: it carries the seam, and each call reads the approval."""
    from kiro_crew.apps.manager_records import approved_manifest_permissions

    granted["approved"] = set()
    info = {"name": APP, "manifest": {"permissions": {"awsCli": ["sts get-caller-identity"]}}}
    sdk = build_app_context(APP, tmp_path, permissions=approved_manifest_permissions(info)).aws_cli
    assert sdk is not None

    def refusal() -> str:
        with pytest.raises(cli.AwsCliRefused) as raised:
            sdk.run(["sts", "get-caller-identity"], PROFILE, 20)
        return raised.value.reason

    assert refusal() == cli.NOT_APPROVED
    assert calls == []
    granted["approved"] = {"sts get-caller-identity"}
    sdk.run(["sts", "get-caller-identity"], PROFILE, 20)
    assert len(calls) == 1
    granted["enabled"] = False
    assert refusal() == cli.NOT_ENABLED
    assert len(calls) == 1


def test_the_app_row_offers_a_held_operation_for_the_owner(granted) -> None:
    """The detail page reads ``awsCliGrant``; approving sends ``grantsConsent.awsCli``."""
    from kiro_crew.apps.point_grants import point_grant_families

    granted["approved"] = ["sts get-caller-identity"]
    manifest = {"permissions": {"awsCli": ["sts get-caller-identity", "s3api put-object"]}}
    assert ops.aws_cli_grant_row(APP, manifest) == {
        "awsCliGrant": {"approved": ["sts get-caller-identity"], "staged": ["s3api put-object"]}
    }
    assert ops.aws_cli_grant_row(APP, {"permissions": {}}) == {}
    assert ops.aws_cli_grant_row(APP, {"permissions": {"awsCli": ["ec2 run-instances"]}}) == {}
    assert ops.GRANT_KEY in point_grant_families(), "the enable route reads its consent"


def test_the_async_refusals_write_off_the_event_loop(granted, rows, monkeypatch) -> None:
    """``authorize`` and ``probe_identity`` never write the SEL on the loop's own thread."""
    import threading

    loop_threads: list[int] = []
    writers: list[int] = []

    def _audit(*_a, **_k):
        writers.append(threading.get_ident())

    monkeypatch.setattr(cli, "_audit", _audit)
    granted["enabled"] = False

    async def _calls():
        loop_threads.append(threading.get_ident())
        assert await _sdk().authorize("s3", profile=PROFILE, region=REGION) is None
        with pytest.raises(cli.AwsCliRefused):
            await _sdk().probe_identity(PROFILE, REGION)

    _run(_calls())
    assert len(writers) == 2 and loop_threads[0] not in writers


def test_a_call_needs_its_own_operation_declared(granted, calls, rows) -> None:
    granted["ops"] = ["sts get-caller-identity"]
    _sdk().run(["sts", "get-caller-identity"], PROFILE, 20)
    with pytest.raises(cli.AwsCliRefused) as raised:
        _sdk().run(["resourcegroupstaggingapi", "get-resources"], PROFILE)
    assert raised.value.reason == cli.NOT_DECLARED
    assert len(calls) == 1
    _refused(rows, cli.NOT_DECLARED)


# ── the frozen table ────────────────────────────────────────────────────────


def test_the_operation_table_is_the_frozen_one() -> None:
    """Widening it is a ruling, not an edit: each entry is a call the app's backend builds."""
    s3api = {
        "copy-object",
        "create-bucket",
        "delete-object",
        "delete-objects",
        "get-bucket-policy",
        "get-object",
        "head-bucket",
        "head-object",
        "list-object-versions",
        "list-objects-v2",
        "put-bucket-policy",
        "put-bucket-versioning",
        "put-object",
    }
    assert set(ops.OPERATION_FLAGS) == {  # flake-ok: the frozen allowlist, on purpose
        ("sts", "get-caller-identity"),
        ("resourcegroupstaggingapi", "get-resources"),
        ("ce", "get-cost-and-usage"),
        ("s3", "presign"),
        *(("s3api", op) for op in s3api),
    }
    assert ops.CONFIGURE_GET_SETTINGS == {  # flake-ok: the frozen settings, on purpose
        "region",
        "sso_session",
        "sso_start_url",
        "credential_process",
        "login_session",
    }


def test_every_scalar_flag_is_a_table_flag() -> None:
    """A flag left off the scalar list is checked as a structure, never the reverse."""
    assert ops.SCALAR_FLAGS <= set().union(*ops.OPERATION_FLAGS.values())
    structured = ("--delete", "--versioning-configuration", "--filter")
    for flag in (*structured, "--create-bucket-configuration"):
        assert flag not in ops.SCALAR_FLAGS


@pytest.mark.parametrize(
    "args",
    [
        ["s3api", "put-public-access-block", "--bucket", "b"]
        + ["--public-access-block-configuration", "BlockPublicAcls=true"],
        ["s3api", "put-bucket-ownership-controls", "--bucket", "b"]
        + ["--ownership-controls", "Rules=[{ObjectOwnership=BucketOwnerEnforced}]"],
        ["s3api", "put-bucket-encryption", "--bucket", "b"]
        + ["--server-side-encryption-configuration", "{}"],
        ["s3api", "put-bucket-tagging", "--bucket", "b", "--tagging", "TagSet=[]"],
    ],
)
def test_a_deferred_operation_is_refused(args) -> None:
    """The bucket-hardening puts core runs for the app stay off the table."""
    entry = f"{args[0]} {args[1]}"
    assert entry not in ops.DECLARABLE
    assert ops.aws_cli_errors([entry]), "a manifest declaring it fails validation"
    assert ops.declared_aws_operations([entry]) == []
    assert cli.args_refusal(args) == cli.OPERATION_NOT_ALLOWED


@pytest.mark.parametrize(
    "flag",
    ["--profile", "--region", "--endpoint-url", "--debug", "--ca-bundle", "--no-verify-ssl"],
)
def test_no_entry_carries_a_global_option(flag) -> None:
    """The gateway sets the call's context; the app never names it."""
    assert all(flag not in flags for flags in ops.OPERATION_FLAGS.values())
    assert not any(f.startswith("--cli-") for fl in ops.OPERATION_FLAGS.values() for f in fl)


@pytest.mark.parametrize(
    "args",
    [
        ["configure", "get", "aws_secret_access_key"],
        ["configure", "get", "aws_session_token"],
        ["configure", "get", "region", "--profile", "other"],
        ["configure", "export-credentials"],
        ["configure", "set", "region", "us-east-1"],
        ["sts", "get-session-token"],
        ["sts", "assume-role", "--role-arn", "x", "--role-session-name", "y"],
        ["sso", "get-role-credentials"],
        ["ecr", "get-login-password"],
        ["secretsmanager", "get-secret-value", "--secret-id", "x"],
        ["s3api", "delete-bucket", "--bucket", "b"],
        ["--debug", "s3api", "list-objects-v2"],
        ["--version", "extra"],
    ],
)
def test_a_credential_minting_or_unlisted_operation_is_refused(args) -> None:
    assert cli.args_refusal(args) == cli.OPERATION_NOT_ALLOWED


@pytest.mark.parametrize(
    "extra",
    [
        ["--profile", "other"],
        ["--profile=other"],
        ["--prof", "other"],
        ["--region", "us-east-1"],
        ["--region=us-east-1"],
        ["--endpoint-url=https://elsewhere.example.test"],
        ["--debug"],
        ["--endpoint-url", "https://elsewhere.example.test"],
        ["--no-verify-ssl"],
        ["--cli-input-json", "{}"],
        ["--body", "/x"],
    ],
)
def test_a_flag_its_entry_does_not_carry_is_refused_anywhere(extra) -> None:
    assert cli.args_refusal([*LIST, *extra]) == cli.OPTION_NOT_ALLOWED
    assert cli.args_refusal(["sts", "get-caller-identity", *extra]) == cli.OPTION_NOT_ALLOWED
    assert cli.args_refusal(["s3api", "list-objects-v2", *extra, "--bucket", "b"]) == (
        cli.OPTION_NOT_ALLOWED
    )


@pytest.mark.parametrize(
    "args, reason",
    [
        ([], cli.INVALID_ARGS),
        ("s3api list-objects-v2", cli.INVALID_ARGS),
        (["s3api", 3], cli.INVALID_ARGS),
        (["s3api", "list-objects-v2", "--bucket", "a\0b"], cli.INVALID_ARGS),
        (["s3api", "list-objects-v2", "--bucket"], cli.INVALID_ARGS),
        (["s3api", "list-objects-v2", "stray"], cli.INVALID_ARGS),
        (["s3", "presign", "/etc/passwd"], cli.INVALID_ARGS),
        (["s3api", "get-object", "--bucket", "b", "--key", "k"], cli.FILE_NOT_ALLOWED),
        (
            ["s3api", "put-bucket-policy", "--bucket", "b", "--policy", "file:///x"],
            (cli.FILE_NOT_ALLOWED),
        ),
        (
            ["s3api", "delete-objects", "--bucket", "b", "--delete=fileb://x"],
            (cli.FILE_NOT_ALLOWED),
        ),
        (
            ["s3api", "delete-objects", "--bucket", "b", "--delete"]
            + ["Objects=[{Key@=file://~/.aws/credentials}]"],
            cli.FILE_NOT_ALLOWED,
        ),
        (
            ["s3api", "put-bucket-versioning", "--bucket", "b", "--versioning-configuration"]
            + ["Status=Enabled,MFADelete=file://~/.aws/credentials"],
            cli.FILE_NOT_ALLOWED,
        ),
        (["s3api", "put-object", "--key", "--body", "--bucket", "b"], cli.INVALID_ARGS),
        (["s3api", "get-object", "--bucket", "b", "--key", "k", "-"], cli.INVALID_ARGS),
        (["s3api", "list-objects-v2", "--bucket", "b", "--prefix=-x"], cli.INVALID_ARGS),
        (
            ["ce", "get-cost-and-usage", "--filter", "Dimensions={Key@=fileb://x}"],
            cli.FILE_NOT_ALLOWED,
        ),
        (
            ["resourcegroupstaggingapi", "get-resources", "--tag-filters", "Key=a,Values=b"]
            + ["Key@=file://~/.aws/credentials"],
            cli.FILE_NOT_ALLOWED,
        ),
        (["resourcegroupstaggingapi", "get-resources", "--tag-filters"], cli.INVALID_ARGS),
    ],
)
def test_a_malformed_argv_is_refused(args, reason) -> None:
    assert cli.args_refusal(args) == reason


def test_the_built_ins_own_shapes_pass() -> None:
    for args in (
        ["--version"],
        ["configure", "get", "sso_start_url"],
        ["sts", "get-caller-identity", "--output", "json"],
        LIST,
        [*LIST, "--max-items=5", "--starting-token", "t"],
        ["s3", "presign", "s3://b/k", "--expires-in", "3600"],
        ["s3api", "get-object", "--bucket", "b", "--key", "k", "/staging/out"],
        ["s3api", "put-bucket-versioning", "--bucket", "b"]
        + ["--versioning-configuration", "Status=Enabled"],
        ["s3api", "delete-objects", "--bucket", "b", "--delete"]
        + ['{"Objects": [{"Key": "notes/a@=b.txt"}], "Quiet": true}'],
        ["s3api", "head-object", "--bucket", "b", "--key", "photos/a@=b.jpg"],
        ["resourcegroupstaggingapi", "get-resources", "--resource-type-filters", "s3:bucket"]
        + ["--tag-filters", "Key=kirocrew:drive,Values=default"]
        + ["Key=kirocrew:managed,Values=true", "--output", "json"],
        ["ce", "get-cost-and-usage", "--metrics", "UnblendedCost", "BlendedCost"],
    ):
        assert cli.args_refusal(args) == "", args


# ── the call ────────────────────────────────────────────────────────────────


def test_a_free_call_runs_through_the_engine_and_is_recorded(granted, calls, rows) -> None:
    out = _sdk().run(["sts", "get-caller-identity"], PROFILE, 20)
    assert out == (0, '{"ok": true}', "")
    assert calls == [(["sts", "get-caller-identity"], PROFILE, 20, {})]
    assert rows[-1]["outcome"] == "allowed" and rows[-1]["operation"] == "aws_cli_run"
    assert rows[-1]["resources"] == f"op=sts get-caller-identity profile={PROFILE}"


def test_the_gateway_appends_the_region_it_was_given(granted, calls) -> None:
    _sdk().run(["resourcegroupstaggingapi", "get-resources"], PROFILE, 20, region=REGION)
    assert calls[-1][0] == ["resourcegroupstaggingapi", "get-resources", "--region", REGION]
    _sdk().run(["configure", "get", "region"], PROFILE, 20, region=REGION)
    assert calls[-1][0] == ["configure", "get", "region"], "configure reads its own region"


def test_version_runs_and_answers(granted, calls) -> None:
    assert _sdk().run(["--version"], "", 20)[0] == 0
    assert calls[-1][0] == ["--version"]


@pytest.mark.parametrize(
    "state, reason", [("declares", "not_declared"), ("enabled", "not_enabled")]
)
def test_no_grant_runs_nothing(granted, calls, rows, state, reason) -> None:
    granted[state] = False
    with pytest.raises(cli.AwsCliRefused) as raised:
        _sdk().run(["sts", "get-caller-identity"], PROFILE)
    assert raised.value.reason == reason
    assert calls == []
    _refused(rows, reason)


def test_an_unreadable_grant_is_no_grant(granted, calls, rows, monkeypatch) -> None:
    def _broken(name):
        raise OSError("unreadable")

    monkeypatch.setattr(host_exec_grants, "host_exec_granted", _broken)
    with pytest.raises(cli.AwsCliRefused):
        _sdk().run(["sts", "get-caller-identity"], PROFILE)
    assert calls == []
    _refused(rows, cli.NOT_ENABLED)


@pytest.mark.parametrize(
    "kwargs, reason",
    [
        ({"args": ["configure", "export-credentials"]}, cli.OPERATION_NOT_ALLOWED),
        ({"profile": "-bad"}, cli.INVALID_PROFILE),
        ({"region": "us east"}, cli.INVALID_REGION),
        ({"region": "eu-west-1\n"}, cli.INVALID_REGION),
        ({"timeout": 0}, cli.INVALID_ARGS),
        ({"timeout": True}, cli.INVALID_ARGS),
    ],
)
def test_a_bad_call_runs_nothing(granted, calls, rows, kwargs, reason) -> None:
    call = {"args": ["sts", "get-caller-identity"], "profile": PROFILE, **kwargs}
    with pytest.raises(cli.AwsCliRefused) as raised:
        _sdk().run(**call)
    assert raised.value.reason == reason
    assert calls == []
    _refused(rows, reason)


def test_the_clis_stderr_is_redacted_before_the_app_reads_it(granted, monkeypatch) -> None:
    from kiro_crew.testing.synthetic_credentials import github_classic

    secret = github_classic(seed=31)
    monkeypatch.setattr(engine, "run_aws", lambda *a, **k: (1, "", f"failed with {secret}"))
    _rc, _out, err = _sdk().run(["sts", "get-caller-identity"], PROFILE)
    assert secret not in err


def test_the_clis_stdout_is_redacted_but_a_share_link(granted, consent, monkeypatch) -> None:
    """The one exception is ``s3 presign``'s own answer: the same URL is redacted elsewhere.

    A presigned URL is a bearer link to one object until it expires. It carries the
    access key id, a session token and one request's signature, never the secret key, so
    it signs nothing else; the built-in copy handed its UI the same URL.
    """
    from kiro_crew.testing.synthetic_credentials import github_classic

    token = "IQoJb3JpZ2luX2VjE" + "A" * 300
    link = (
        "https://b.s3.eu-west-1.amazonaws.com/k?X-Amz-Algorithm=AWS4-HMAC-SHA256"
        f"&X-Amz-Expires=3600&X-Amz-Security-Token={token}&X-Amz-Signature=" + "a" * 64
    )
    secret = github_classic(seed=32)
    answers = {
        "get-caller-identity": f'{{"Note": "{secret}"}}',
        "presign": link,
        "head-object": f'{{"Location": "{link}"}}',
        "list-objects-v2": link,
    }

    def _run_aws(args, profile, timeout=30, **extra):
        if timeout == cli.PROBE_TIMEOUT_SECS:
            return 0, '{"Account": "%s"}' % ACCOUNT, ""
        return 0, answers[args[1]], ""

    monkeypatch.setattr(engine, "run_aws", _run_aws)
    sdk = _sdk()
    assert secret not in sdk.run(["sts", "get-caller-identity"], PROFILE)[1]
    ticket = _run(sdk.authorize("s3", profile=PROFILE, region=REGION))
    assert sdk.run(["s3", "presign", "s3://b/k"], PROFILE, consent=ticket)[1] == link
    head = ["s3api", "head-object", "--bucket", "b", "--key", "k", *OWNED]
    for args in (head, LIST):
        out = sdk.run(args, PROFILE, consent=ticket)[1]
        assert token not in out, f"{args[1]} handed the share link's token over"
    assert cli.PRESIGN == ("s3", "presign")


def test_checked_raises_the_engines_error(granted, monkeypatch) -> None:
    monkeypatch.setattr(engine, "run_aws", lambda *a, **k: (255, "", "boom"))
    with pytest.raises(engine.AWSError, match="sts:GetCallerIdentity failed: boom"):
        _sdk().checked(["sts", "get-caller-identity"], PROFILE, action="sts:GetCallerIdentity")
    assert _sdk().AWSError is engine.AWSError


# ── paid consent ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "args", [LIST, ["s3", "presign", "s3://b/k"], ["ce", "get-cost-and-usage"]]
)
def test_a_paid_call_without_a_ticket_runs_nothing(granted, calls, rows, args) -> None:
    with pytest.raises(cli.AwsCliRefused) as raised:
        _sdk().run(args, PROFILE)
    assert raised.value.reason == cli.CONSENT_REQUIRED
    assert calls == []
    _refused(rows, cli.CONSENT_REQUIRED)


def test_a_ticket_from_the_gateways_check_runs_the_paid_call(granted, calls, consent, rows) -> None:
    sdk = _sdk()
    ticket = _run(sdk.authorize("s3", profile=PROFILE, region=REGION))
    assert ticket is not None and ticket.account == ACCOUNT
    assert consent["checked"] == [("s3", PROFILE, REGION)]
    assert rows[-1]["operation"] == "aws_cli_authorize" and rows[-1]["outcome"] == "allowed"
    sdk.run(LIST, PROFILE, consent=ticket)
    assert calls[-1][0] == [*LIST, "--region", REGION], "the call runs in the ticket's region"


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["s3api", "put-object", "--bucket", "b", "--key", "k"], id="unpinned"),
        pytest.param(
            ["s3api", "delete-object", "--bucket", "b", "--key", "k"]
            + ["--expected-bucket-owner", "210987654321"],
            id="another-account",
        ),
        pytest.param(
            ["s3api", "copy-object", "--bucket", "b", "--key", "k", "--copy-source", "s/k", *OWNED],
            id="copy-source-unpinned",
        ),
    ],
)
def test_a_bucket_call_must_pin_the_tickets_account_as_owner(
    granted, calls, consent, rows, args
) -> None:
    """A stale bucket name another account took fails at S3, never takes the owner's data."""
    sdk = _sdk()
    ticket = _run(sdk.authorize("s3", profile=PROFILE, region=REGION))
    with pytest.raises(cli.AwsCliRefused) as raised:
        sdk.run(args, PROFILE, consent=ticket)
    assert raised.value.reason == cli.BUCKET_OWNER_REQUIRED
    assert calls == [] and calls.probes == []
    _refused(rows, cli.BUCKET_OWNER_REQUIRED)
    assert rows[-1]["resources"] == f"op={args[0]} {args[1]} profile={PROFILE} bucket=b"


def test_a_call_that_pins_the_tickets_account_runs_and_its_row_names_the_bucket(
    granted, calls, consent, rows
) -> None:
    sdk = _sdk()
    ticket = _run(sdk.authorize("s3", profile=PROFILE, region=REGION))
    copy = ["s3api", "copy-object", "--bucket", "b", "--key", "k", "--copy-source", "s/k"]
    copy += [*OWNED, "--expected-source-bucket-owner", ACCOUNT]
    sdk.run(copy, PROFILE, consent=ticket)
    assert calls[-1][0] == [*copy, "--region", REGION]
    assert rows[-1]["outcome"] == "allowed"
    assert rows[-1]["resources"] == f"op=s3api copy-object profile={PROFILE} bucket=b"
    # A value that is not a bucket name adds no token of its own to the row.
    forged = ["s3api", "head-object", "--bucket", "x profile=other", "--key", "k"]
    with pytest.raises(cli.AwsCliRefused):
        sdk.run(forged, PROFILE, consent=ticket)
    assert rows[-1]["resources"] == f"op=s3api head-object profile={PROFILE}"


def test_a_paid_call_runs_only_in_its_tickets_region(granted, calls, consent, rows) -> None:
    sdk = _sdk()
    ticket = _run(sdk.authorize("s3", profile=PROFILE, region=REGION))
    with pytest.raises(cli.AwsCliRefused) as raised:
        sdk.run(LIST, PROFILE, region="us-east-1", consent=ticket)
    assert raised.value.reason == cli.REGION_MISMATCH
    create = ["s3api", "create-bucket", "--bucket", "b", "--create-bucket-configuration"]
    with pytest.raises(cli.AwsCliRefused) as raised:
        sdk.run([*create, "LocationConstraint=us-east-2"], PROFILE, consent=ticket)
    assert raised.value.reason == cli.REGION_MISMATCH
    assert calls == []
    _refused(rows, cli.REGION_MISMATCH)
    sdk.run([*create, f"LocationConstraint={REGION}"], PROFILE, region=REGION, consent=ticket)
    assert calls[-1][0][-2:] == ["--region", REGION]


def test_a_refused_consent_issues_no_ticket(granted, calls, consent, rows) -> None:
    consent["allow"] = False
    assert _run(_sdk().authorize("s3", profile=PROFILE, region=REGION)) is None
    _refused(rows, cli.CONSENT_REQUIRED)


@pytest.mark.parametrize(
    "service, profile, region",
    [
        ("polly", PROFILE, REGION),
        ("s3", "-bad", REGION),
        ("ce\n", PROFILE, REGION),
        ("s3", PROFILE, "us east"),
    ],
)
def test_authorize_refuses_a_bad_request(granted, consent, rows, service, profile, region):
    assert _run(_sdk().authorize(service, profile=profile, region=region)) is None
    assert consent["checked"] == []
    _refused(rows, cli.INVALID_ARGS)


def test_a_grant_replaced_while_the_check_runs_issues_no_ticket(
    granted, consent, rows, monkeypatch
) -> None:
    replaced = aws_consent.Grant(
        service="s3",
        profile=PROFILE,
        region=REGION,
        account="210987654321",
        arn="arn:aws:iam::210987654321:user/me",
        granted_at="2026-12-01T01:00:00Z",
    )

    async def _check_then_replace(service, *, profile, region, probe_timeout=None):
        consent["grant"] = replaced
        return True

    monkeypatch.setattr(aws_consent, "refuse_and_log", _check_then_replace)
    assert _run(_sdk().authorize("s3", profile=PROFILE, region=REGION)) is None
    _refused(rows, cli.CONSENT_CHANGED)


def test_a_ticket_covers_only_its_service_and_profile(granted, calls, consent, rows) -> None:
    sdk = _sdk()
    ticket = _run(sdk.authorize("s3", profile=PROFILE, region=REGION))
    for args, profile in ((["ce", "get-cost-and-usage"], PROFILE), (LIST, "other")):
        with pytest.raises(cli.AwsCliRefused):
            sdk.run(args, profile, consent=ticket)
        _refused(rows, cli.CONSENT_REQUIRED)
    assert calls == []


def test_a_ticket_another_sdk_issued_or_one_built_by_hand_is_refused(
    granted, calls, consent
) -> None:
    other = _run(_sdk().authorize("s3", profile=PROFILE, region=REGION))
    forged = cli.ConsentTicket(
        service="s3",
        profile=PROFILE,
        region=REGION,
        account=ACCOUNT,
        _grant=consent["grant"].to_dict(),
        _expires=float("inf"),
    )
    for ticket in (other, forged):
        with pytest.raises(cli.AwsCliRefused) as raised:
            _sdk().run(LIST, PROFILE, consent=ticket)
        assert raised.value.reason == cli.CONSENT_REQUIRED
    assert calls == []


@pytest.mark.parametrize("change", ["withdrawn", "replaced", "unreadable"])
def test_a_grant_changed_after_the_ticket_voids_it(granted, calls, consent, rows, change) -> None:
    sdk = _sdk()
    ticket = _run(sdk.authorize("s3", profile=PROFILE, region=REGION))
    if change == "withdrawn":
        consent["grant"] = None
    elif change == "replaced":
        consent["grant"] = aws_consent.Grant(
            service="s3",
            profile=PROFILE,
            region=REGION,
            account="210987654321",
            arn="arn:aws:iam::210987654321:user/me",
            granted_at="2026-12-01T01:00:00Z",
        )
    else:
        consent["grant"] = OSError("store unreadable")
    with pytest.raises(cli.AwsCliRefused) as raised:
        sdk.run(LIST, PROFILE, consent=ticket)
    assert raised.value.reason == cli.CONSENT_CHANGED
    assert calls == []
    _refused(rows, cli.CONSENT_CHANGED)


def test_a_withdrawal_during_the_probe_stops_the_paid_call(
    granted, consent, rows, monkeypatch
) -> None:
    dispatched = []

    def _run_aws(args, profile, timeout=30, **extra):
        if timeout == cli.PROBE_TIMEOUT_SECS:
            consent["grant"] = None  # the owner presses Withdraw while the probe runs
            return 0, '{"Account": "%s"}' % ACCOUNT, ""
        dispatched.append(args)
        return 0, "{}", ""

    sdk = _sdk()
    ticket = _run(sdk.authorize("s3", profile=PROFILE, region=REGION))
    monkeypatch.setattr(engine, "run_aws", _run_aws)
    with pytest.raises(cli.AwsCliRefused) as raised:
        sdk.run(LIST, PROFILE, consent=ticket)
    assert raised.value.reason == cli.CONSENT_CHANGED
    assert dispatched == []
    _refused(rows, cli.CONSENT_CHANGED)


def test_a_disable_during_the_probe_stops_the_paid_call(granted, consent, rows, monkeypatch):
    dispatched = []

    def _run_aws(args, profile, timeout=30, **extra):
        if timeout == cli.PROBE_TIMEOUT_SECS:
            granted["enabled"] = False  # the owner disables the app while the probe runs
            return 0, '{"Account": "%s"}' % ACCOUNT, ""
        dispatched.append(args)
        return 0, "{}", ""

    sdk = _sdk()
    ticket = _run(sdk.authorize("s3", profile=PROFILE, region=REGION))
    monkeypatch.setattr(engine, "run_aws", _run_aws)
    with pytest.raises(cli.AwsCliRefused) as raised:
        sdk.run(LIST, PROFILE, consent=ticket)
    assert raised.value.reason == cli.NOT_ENABLED
    assert dispatched == []
    _refused(rows, cli.NOT_ENABLED)


def test_every_paid_call_checks_the_live_account_first(granted, calls, consent) -> None:
    sdk = _sdk()
    ticket = _run(sdk.authorize("s3", profile=PROFILE, region=REGION))
    sdk.run(LIST, PROFILE, consent=ticket)
    sdk.run(LIST, PROFILE, consent=ticket)
    assert [p[1] for p in calls.probes] == [PROFILE, PROFILE]
    assert calls.probes[0][0][-2:] == ["--region", REGION]
    assert len(calls) == 2
    sdk.run(["sts", "get-caller-identity"], PROFILE)
    assert len(calls.probes) == 2, "a free call probes nothing"


def test_a_profile_repointed_after_the_ticket_bills_nothing(
    granted, calls, consent, rows, monkeypatch
) -> None:
    withdrawn = []
    monkeypatch.setattr(
        aws_consent, "revoke_if_matches", lambda service, **kw: withdrawn.append(kw) or True
    )
    sdk = _sdk()
    ticket = _run(sdk.authorize("s3", profile=PROFILE, region=REGION))
    LIVE["account"] = "210987654321"
    with pytest.raises(cli.AwsCliRefused) as raised:
        sdk.run(LIST, PROFILE, consent=ticket)
    assert raised.value.reason == cli.ACCOUNT_CHANGED
    assert calls == []
    assert withdrawn and withdrawn[0]["account"] == ACCOUNT
    _refused(rows, cli.ACCOUNT_CHANGED)
    LIVE["account"] = ACCOUNT
    with pytest.raises(cli.AwsCliRefused) as raised:
        sdk.run(LIST, PROFILE, consent=ticket)
    assert raised.value.reason == cli.CONSENT_REQUIRED, "the ticket died with the drift"


def test_an_account_that_cannot_be_checked_bills_nothing(granted, calls, consent, rows) -> None:
    sdk = _sdk()
    ticket = _run(sdk.authorize("s3", profile=PROFILE, region=REGION))
    LIVE["account"] = None
    with pytest.raises(cli.AwsCliRefused) as raised:
        sdk.run(LIST, PROFILE, consent=ticket)
    assert raised.value.reason == cli.ACCOUNT_UNVERIFIED
    assert calls == []
    _refused(rows, cli.ACCOUNT_UNVERIFIED)


def test_an_expired_ticket_is_refused(granted, calls, consent, monkeypatch) -> None:
    sdk = _sdk()
    clock = ManualClock()
    monkeypatch.setattr(platform_compat, "deadline_now", clock.monotonic)
    ticket = _run(sdk.authorize("s3", profile=PROFILE, region=REGION))
    clock.advance(cli.TICKET_TTL_SECS)
    with pytest.raises(cli.AwsCliRefused) as raised:
        sdk.run(LIST, PROFILE, consent=ticket)
    assert raised.value.reason == cli.CONSENT_REQUIRED
    assert calls == []


# ── local files: only the call's own staging directory ──────────────────────


@pytest.fixture()
def data_home(tmp_path, monkeypatch) -> Path:
    home = tmp_path / "crew"
    home.mkdir()
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: home)
    return home


def test_an_upload_body_is_opened_by_the_gateway(
    granted, calls, consent, data_home, monkeypatch
) -> None:
    monkeypatch.setattr(staging_mod, "cli_window_dirs", lambda path: (f"window:{path}",))
    sdk = _sdk()
    ticket = _run(sdk.authorize("s3", profile=PROFILE, region=REGION))
    with sdk.staging() as handle:
        body = handle.path / "body"
        body.write_bytes(b"payload")
        put = ["s3api", "put-object", "--bucket", "b", "--key", "k", "--body", str(body), *OWNED]
        sdk.run(put, PROFILE, staging=handle, consent=ticket)
    argv, _profile, _timeout, extra = calls[-1]
    if os.name == "nt":
        assert argv[argv.index("--body") + 1] == str(body)
        assert "stdin_fd" not in extra
    else:
        assert argv[argv.index("--body") + 1] == cli.STDIN_BODY
        assert calls.bodies == [b"payload"], "the child's stdin is the staged body"
        try:  # the gateway closed its own descriptor: the number is gone or reused
            reused = os.fstat(extra["stdin_fd"]).st_ino
        except OSError:
            reused = None
        assert reused != calls.body_inode
    assert extra["extra_private_dirs"] == (f"window:{handle.path}",)


@pytest.mark.parametrize("spelling", ["split", "joined"])
def test_every_body_spelling_reaches_the_child_as_the_gateways_descriptor(
    granted, calls, consent, data_home, monkeypatch, spelling
) -> None:
    """``--body=<path>`` is the same body as ``--body <path>``: the gateway opens it."""
    monkeypatch.setattr(staging_mod, "cli_window_dirs", lambda path: (f"window:{path}",))
    sdk = _sdk()
    ticket = _run(sdk.authorize("s3", profile=PROFILE, region=REGION))
    with sdk.staging() as handle:
        body = handle.path / "body"
        body.write_bytes(b"payload")
        put = ["s3api", "put-object", "--bucket", "b", "--key", "k", *OWNED]
        put += ["--body", str(body)] if spelling == "split" else [f"--body={body}"]
        sdk.run(put, PROFILE, staging=handle, consent=ticket)
    argv = calls[-1][0]
    assert not any(a.startswith("--body=") for a in argv)
    assert argv.count("--body") == 1
    if os.name != "nt":
        assert argv[argv.index("--body") + 1] == cli.STDIN_BODY


@pytest.mark.parametrize(
    "extra",
    [
        ["--body", "/a", "--body", "/b"],
        ["--body=/a", "--body", "/b"],
        ["--body=/a", "--body=/b"],
        ["--bucket", "c"],
        ["--key=k2"],
    ],
)
def test_a_repeated_flag_is_refused(granted, calls, rows, extra) -> None:
    """The CLI keeps a repeated flag's last value, so no check may read only one of them."""
    put = ["s3api", "put-object", "--bucket", "b", "--key", "k"]
    assert cli.args_refusal([*put, *extra]) == cli.INVALID_ARGS
    with pytest.raises(cli.AwsCliRefused) as raised:
        _sdk().run([*put, *extra], PROFILE)
    assert raised.value.reason == cli.INVALID_ARGS
    _refused(rows, cli.INVALID_ARGS)
    assert calls == []


def test_a_joined_flag_reaches_the_cli_split() -> None:
    """Every check and the dispatch read one spelling: ``--name value``, each flag once."""
    assert cli._canonical(["s3api", "get-object", "--bucket=b", "/s/out", "--key", "k"]) == [
        "s3api",
        "get-object",
        "/s/out",
        "--bucket",
        "b",
        "--key",
        "k",
    ]
    tags = ["resourcegroupstaggingapi", "get-resources", "--tag-filters", "A", "B", "--output=json"]
    assert cli._canonical(tags) == [*tags[:5], "--output", "json"]


def test_a_body_or_output_outside_the_staging_directory_is_refused(
    granted, calls, consent, data_home, rows, tmp_path
) -> None:
    outdir = tmp_path / "outside"
    outdir.mkdir()
    outside = outdir / "credentials"
    outside.write_text("secret", encoding="utf-8")
    sdk = _sdk()
    ticket = _run(sdk.authorize("s3", profile=PROFILE, region=REGION))
    with sdk.staging() as handle:
        cases = [
            ["s3api", "put-object", "--bucket", "b", "--key", "k", "--body", str(outside)],
            ["s3api", "put-object", "--bucket", "b", "--key", "k", f"--body={outside}"],
            ["s3api", "put-object", "--bucket", "b", "--key", "k", "--body", cli.STDIN_BODY],
            ["s3api", "get-object", "--bucket", "b", "--key", "k", str(outside)],
        ]
        # A hard link and a directory link (a junction on Windows) need no privilege on
        # either platform; a file symlink needs one on Windows.
        os.link(outside, handle.path / "hard")
        make_dir_link(handle.path / "dir", outdir)
        names = ["hard", os.path.join("dir", "credentials")]
        if os.name == "posix":
            (handle.path / "link").symlink_to(outside)
            names.append("link")
        for name in names:
            body = str(handle.path / name)
            cases.append(["s3api", "put-object", "--bucket", "b", "--key", "k", "--body", body])
        for args in cases:
            with pytest.raises(cli.AwsCliRefused) as raised:
                sdk.run(args, PROFILE, staging=handle, consent=ticket)
            assert raised.value.reason == cli.FILE_NOT_ALLOWED, args
            _refused(rows, cli.FILE_NOT_ALLOWED)
        with pytest.raises(cli.AwsCliRefused) as raised:
            sdk.run(
                ["s3api", "get-object", "--bucket", "b", "--key", "k", str(handle.path / "o")],
                PROFILE,
                consent=ticket,
            )
        assert raised.value.reason == cli.FILE_NOT_ALLOWED, "no handle, no file"
    assert calls == []


def test_the_window_names_only_a_live_staging_directory(
    granted, calls, consent, data_home, rows, monkeypatch
) -> None:
    monkeypatch.setattr(staging_mod, "cli_window_dirs", lambda path: (f"window:{path}",))
    sdk = _sdk()
    ticket = _run(sdk.authorize("s3", profile=PROFILE, region=REGION))
    with sdk.staging("preview-") as handle:
        assert handle.path.parent == data_home / staging_mod.STAGING_DIR_LEAF
        assert rows[-1]["operation"] == "aws_cli_staging" and rows[-1]["outcome"] == "allowed"
        get = ["s3api", "get-object", "--bucket", "b", "--key", "k", str(handle.path / "out")]
        sdk.run([*get, *OWNED], PROFILE, staging=handle, consent=ticket)
    assert calls[-1][3] == {"extra_private_dirs": (f"window:{handle.path}",)}
    assert not handle.path.exists()


def test_a_staging_handle_that_is_not_live_and_owned_is_refused(
    granted, calls, consent, data_home, rows
) -> None:
    sdk = _sdk()
    ticket = _run(sdk.authorize("s3", profile=PROFILE, region=REGION))
    with sdk.staging() as handle:
        pass
    forged = cli.StagingDir(path=data_home, dir_fd=0)
    with _sdk().staging() as foreign:
        for candidate in (handle, forged, foreign):
            with pytest.raises(cli.AwsCliRefused) as raised:
                sdk.run(LIST, PROFILE, staging=candidate, consent=ticket)
            assert raised.value.reason == cli.STAGING_NOT_OWNED
            _refused(rows, cli.STAGING_NOT_OWNED)
    assert calls == []


def test_a_shadowed_staging_root_is_refused(
    granted, calls, consent, data_home, rows, monkeypatch
) -> None:
    def _shadowed(path):
        raise staging_mod.StagingShadowed("shadowed")

    monkeypatch.setattr(staging_mod, "cli_window_dirs", _shadowed)
    sdk = _sdk()
    ticket = _run(sdk.authorize("s3", profile=PROFILE, region=REGION))
    with sdk.staging() as handle:
        with pytest.raises(cli.AwsCliRefused) as raised:
            sdk.run(LIST, PROFILE, staging=handle, consent=ticket)
    assert raised.value.reason == cli.STAGING_SHADOWED
    assert calls == []
    _refused(rows, cli.STAGING_SHADOWED)


@pytest.mark.skipif(os.name != "posix", reason="the namespace plan is POSIX's")
def test_the_window_keeps_the_staging_root_and_its_siblings_masked() -> None:
    """Replayed into the real Linux plan: only the call's own folder opens.

    Under the test's own pinned data home, which the plan's masks are built from.

    A sibling under the same root, another call's folder or the MicroVM lane's
    control-secret folder, stays behind the root's mask, which a whole-root lift
    (``extra_visible_dirs``) would have cancelled.
    """
    from kiro_crew import sandbox, sandbox_plan

    with staging_mod.pinned_staging("call-") as (own, _fd):
        with staging_mod.pinned_staging("kirocrew-microvm-") as (sibling, _sfd):
            windows = staging_mod.cli_window_dirs(own)
            plan = sandbox_plan.namespace_payload(
                sandbox._spawn_plan(
                    sandbox_plan.BACKEND_NAMESPACE, "standard", extra_private_dirs=windows
                )
            )
            masked = {p.rstrip("/") for p in plan["sensitive_dirs"]}
            opened = {p.rstrip("/") for p in plan["private_dirs"]}
            roots = {os.path.dirname(w) for w in windows}
            assert roots & masked, "the staging root lost its mask"
            assert set(windows) & opened, "the call's own folder did not open"
            for spelling in sandbox.crew_home_visible_spellings(str(sibling)):
                assert spelling not in opened
                assert not any(spelling.startswith(w + os.sep) for w in opened)


@pytest.mark.parametrize("prefix", ["../x", "a/b", "a\\b", "x" * 40, 3])
def test_a_staging_prefix_is_a_plain_short_name(granted, data_home, rows, prefix) -> None:
    with pytest.raises(cli.AwsCliRefused) as raised:
        with _sdk().staging(prefix):
            pass
    assert raised.value.reason == cli.INVALID_PREFIX
    assert not (data_home / staging_mod.STAGING_DIR_LEAF).exists()


def test_staging_needs_the_grant(granted, data_home, rows) -> None:
    granted["enabled"] = False
    with pytest.raises(cli.AwsCliRefused):
        with _sdk().staging():
            pass
    _refused(rows, cli.NOT_ENABLED)


def test_probe_identity_is_the_consent_probe_under_the_grant(granted, rows, monkeypatch) -> None:
    seen = []

    async def _probe(profile, region, *, use_cache=True, timeout=None):
        seen.append((profile, region, use_cache))
        return aws_consent.Identity(ok=True, account=ACCOUNT)

    monkeypatch.setattr(aws_consent, "probe_identity", _probe)
    assert _run(_sdk().probe_identity(PROFILE, REGION, refresh=True)).account == ACCOUNT
    assert seen == [(PROFILE, REGION, False)]
    assert rows[-1]["operation"] == "aws_cli_probe" and rows[-1]["outcome"] == "allowed"
    granted["declares"] = False
    with pytest.raises(cli.AwsCliRefused):
        _run(_sdk().probe_identity(PROFILE, REGION))
    _refused(rows, cli.NOT_DECLARED)


# ── shown at install ────────────────────────────────────────────────────────


def _manifest(**perms: Any) -> AppManifest:
    return AppManifest.from_dict({"name": APP, "version": "1.0.0", "permissions": perms})


def test_the_install_summary_names_each_operation() -> None:
    summary = format_permissions_summary(_manifest(awsCli=["s3api list-objects-v2"]))
    assert "AWS:" in summary and "costs money" in summary
    assert "aws s3api list-objects-v2" in summary
    assert "AWS:" not in format_permissions_summary(_manifest())


def test_the_trust_prompt_discloses_the_operations_before_install() -> None:
    declared = {"awsCli": ["s3api list-objects-v2", "s3 cp", "sts get-caller-identity"]}
    disclosed = _disclosed_permissions_manifest({"permissions": declared})
    assert disclosed is not None
    assert disclosed["permissions"]["awsCli"] == [
        "s3api list-objects-v2",
        "sts get-caller-identity",
    ]
    for value in (True, "s3api list-objects-v2", []):
        disclosed = _disclosed_permissions_manifest({"permissions": {"awsCli": value}})
        assert "awsCli" not in ((disclosed or {}).get("permissions") or {})


def test_an_adopted_copy_may_declare_it_only_where_the_wheel_copy_does() -> None:
    """E9 holds the staged ``awsCli`` family to the wheel copy's operations, entry by entry."""
    from kiro_crew.apps.point_grants import grant_source

    def _baseline(**perms: Any) -> GrantBaseline:
        wheel = _manifest(**perms)
        source = grant_source(wheel)
        return GrantBaseline(permissions=wheel.permissions, grants=source, approved=source)

    adopted = _manifest(awsCli=["s3api list-objects-v2", "sts get-caller-identity"])
    assert widening_refusal(adopted, _baseline()) == "permission_widening"
    narrower = _baseline(awsCli=["sts get-caller-identity"])
    assert widening_refusal(adopted, narrower) == "permission_widening"
    assert widening_refusal(adopted, _baseline(awsCli=list(ops.DECLARABLE))) is None


def test_the_pin_tool_holds_the_grant_and_the_seam_at_level_thirty_three(
    monkeypatch, tmp_path
) -> None:
    from builtin_adoption_helpers import repository_manifest, write_tree
    from test_builtin_adoption_pins import _pin_tool

    tool = _pin_tool(monkeypatch)
    declared = repository_manifest(
        permissions={**repository_manifest()["permissions"], "awsCli": ["--version"]}
    )
    tree = write_tree(tmp_path / "declared", declared)
    assert tool._seam_level_uses(tree)["app.json permissions.awsCli"] == 33
    source = "def f(ctx):\n    return ctx.aws_cli.run(['sts', 'get-caller-identity'], '')\n"
    tree = write_tree(tmp_path / "seam", repository_manifest(), {"backend/hooks.py": source})
    assert tool._seam_level_uses(tree)["ctx.aws_cli"] == 33
    source = "PATH = '~/.aws/config'\n"
    tree = write_tree(tmp_path / "path", repository_manifest(), {"backend/hooks.py": source})
    assert "ctx.aws_cli" not in tool._seam_level_uses(tree)
