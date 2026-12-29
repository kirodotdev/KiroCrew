"""``ctx.aws_cli.harden_bucket`` (seam level 51): the gateway hardens a bucket just created.

What is pinned, per ruling D18 A ("the gateway offers a fixed harden-this-bucket call"):
the app may ask only to harden the bucket its own ``create-bucket`` call through the same
SDK just made, once, and every other name is refused with nothing run; the gateway runs
versioning and then the deploy engine's ``_harden_bucket`` by reference, in that order,
with every parameter its own, so nothing the caller supplies reaches the CLI but the
created bucket's name; each step writes its own Security Event Log row; the first step
that fails stops the run and names itself; and ``run`` keeps refusing every
bucket-hardening put.
"""

from __future__ import annotations

import asyncio
import inspect
import subprocess
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import aws_consent, platform_compat
from kiro_crew.apps import aws_cli_harden as harden
from kiro_crew.apps import aws_cli_operations as ops
from kiro_crew.apps import aws_cli_sdk as cli
from kiro_crew.apps import host_exec_grants, manager
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.deploy import engine
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

APP = "cloud-app"
OTHER_APP = "other-app"
PROFILE = "work"
REGION = "eu-west-1"
ACCOUNT = "123456789012"
BUCKET = "kirocrew-drive-0123456789ab"
#: The App Kit seam level that publishes ``harden_bucket``.
LEVEL = 51

VERSIONING = "s3:PutBucketVersioning"
PUBLIC_ACCESS_BLOCK = "s3:PutBucketPublicAccessBlock"
OWNERSHIP = "s3:PutBucketOwnershipControls"
ENCRYPTION = "s3:PutEncryptionConfiguration"
TAGGING = "s3:PutBucketTagging"
STEPS = (VERSIONING, PUBLIC_ACCESS_BLOCK, OWNERSHIP, ENCRYPTION, TAGGING)

#: Every argv the hardening sends, in order, with every value the gateway's own.
EXPECTED = [
    ["s3api", "put-bucket-versioning", "--bucket", BUCKET]
    + ["--versioning-configuration", "Status=Enabled"],
    ["s3api", "put-public-access-block", "--bucket", BUCKET]
    + ["--public-access-block-configuration"]
    + [
        "BlockPublicAcls=true,IgnorePublicAcls=true,"
        "BlockPublicPolicy=true,RestrictPublicBuckets=true"
    ],
    ["s3api", "put-bucket-ownership-controls", "--bucket", BUCKET]
    + ["--ownership-controls", "Rules=[{ObjectOwnership=BucketOwnerEnforced}]"],
    ["s3api", "put-bucket-encryption", "--bucket", BUCKET]
    + ["--server-side-encryption-configuration"]
    + ['{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}'],
    ["s3api", "put-bucket-tagging", "--bucket", BUCKET, "--tagging"]
    + ["TagSet=[{Key=kirocrew:managed,Value=true},{Key=kirocrew:drive,Value=default}]"],
]

#: What every step carries after its own argv: the consent ticket's account as owner.
OWNER_PIN = ["--expected-bucket-owner", ACCOUNT]

#: The four bucket-hardening puts an app's own ``run`` may never send.
HARDENING_PUTS = [list(argv) for argv in EXPECTED[1:]]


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
    """Both apps declare the whole table and the owner's enable stands; both switchable."""
    state: dict[str, Any] = {"ops": list(ops.DECLARABLE), "enabled": True}

    def _manifest(name: str) -> AppManifest | None:
        if name not in (APP, OTHER_APP):
            return None
        perms = {"awsCli": list(state["ops"])}
        return AppManifest.from_dict({"name": name, "version": "1.0.0", "permissions": perms})

    monkeypatch.setattr(manager, "get_app_manifest", _manifest)
    monkeypatch.setattr(manager, "staged_app_grants", lambda n, f, read: read() or [])
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda n: state["enabled"])
    return state


#: How the CLI answers ``head-bucket`` on a name no bucket has.
ABSENT = (254, "", "An error occurred (404) when calling the HeadBucket operation: Not Found")


class _Cli(list):
    """Every call that reaches the deploy engine's chokepoint, but the gateway's probes.

    The identity probes are counted in ``probes`` and the newness probes a create runs
    first are kept in ``heads``, so each test reads the calls it made.
    """

    def __init__(self) -> None:
        super().__init__()
        self.account: str | None = ACCOUNT
        self.probes = 0
        #: Called with the identity probe's ordinal before it answers.
        self.on_probe: Any = None
        self.heads: list[list[str]] = []
        #: The newness probe's answer, or an exception to raise.
        self.head_answer: Any = ABSENT
        #: ``operation -> (returncode, stdout, stderr)`` or an exception to raise.
        self.answers: dict[str, Any] = {}
        #: Called with each argv before it answers.
        self.on_call: Any = None

    def verbs(self) -> list[str]:
        return [args[1] for args, _profile, _timeout, _extra in self]


@pytest.fixture()
def calls(monkeypatch) -> _Cli:
    seen = _Cli()

    def _run_aws(args, profile, timeout=30, **extra):
        if list(args[:2]) == ["sts", "get-caller-identity"] and timeout == cli.PROBE_TIMEOUT_SECS:
            seen.probes += 1
            if seen.on_probe is not None:
                seen.on_probe(seen.probes)
            if seen.account is None:
                return 255, "", "Unable to locate credentials"
            return 0, '{"Account": "%s"}' % seen.account, ""
        if list(args[:2]) == ["s3api", "head-bucket"] and timeout == cli.PROBE_TIMEOUT_SECS:
            seen.heads.append(list(args))
            if isinstance(seen.head_answer, BaseException):
                raise seen.head_answer
            return seen.head_answer
        seen.append((list(args), profile, timeout, dict(extra)))
        if seen.on_call is not None:
            seen.on_call(list(args))
        answer = seen.answers.get(args[1], (0, "{}", ""))
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(engine, "run_aws", _run_aws)
    return seen


def _grant(granted_at: str = "2026-12-01T00:00:00Z") -> aws_consent.Grant:
    return aws_consent.Grant(
        service="s3",
        profile=PROFILE,
        region=REGION,
        account=ACCOUNT,
        arn=f"arn:aws:iam::{ACCOUNT}:user/me",
        granted_at=granted_at,
    )


@pytest.fixture()
def consent(monkeypatch) -> dict[str, Any]:
    """The consent store holds an S3 grant for PROFILE; a test may replace it."""
    state: dict[str, Any] = {"grant": _grant()}

    async def _refuse_and_log(service, *, profile, region, probe_timeout=None):
        return True

    def _read_grant(service):
        grant = state["grant"]
        return grant if grant is not None and grant.service == service else None

    monkeypatch.setattr(aws_consent, "refuse_and_log", _refuse_and_log)
    monkeypatch.setattr(aws_consent, "read_grant", _read_grant)
    return state


def _ticket(sdk: cli.AwsCliSDK) -> cli.ConsentTicket:
    ticket = asyncio.run(
        asyncio.wait_for(sdk.authorize("s3", profile=PROFILE, region=REGION), FALLBACK_TIMEOUT_SECS)
    )
    assert ticket is not None
    return ticket


def _create(sdk: cli.AwsCliSDK, ticket: cli.ConsentTicket, bucket: str = BUCKET) -> None:
    args = ["s3api", "create-bucket", "--bucket", bucket]
    args += ["--create-bucket-configuration", f"LocationConstraint={REGION}"]
    sdk.checked(args, PROFILE, action="s3:CreateBucket", consent=ticket)


def _created(app: str = APP) -> tuple[cli.AwsCliSDK, cli.ConsentTicket]:
    sdk = cli.AwsCliSDK(app)
    ticket = _ticket(sdk)
    _create(sdk, ticket)
    return sdk, ticket


def _harden_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in rows if r["operation"] == harden.OPERATION]


def _refused(rows: list[dict[str, Any]], reason: str) -> None:
    assert rows and rows[-1]["outcome"] == "denied" and rows[-1]["error"] == reason, rows
    assert rows[-1]["operation"] == harden.OPERATION
    assert rows[-1]["caller"] == f"app:{APP}" and rows[-1]["source"] == "app_context"


# ── only the bucket this app just created ──────────────────────────────────


def test_a_bucket_nothing_created_is_refused(granted, calls, consent, rows) -> None:
    with pytest.raises(cli.AwsCliRefused) as raised:
        cli.AwsCliSDK(APP).harden_bucket(BUCKET)
    assert raised.value.reason == cli.NOT_JUST_CREATED
    assert calls == [] and calls.probes == 0
    _refused(rows, cli.NOT_JUST_CREATED)
    assert rows[-1]["resources"] == f"bucket={BUCKET}"
    # A value that is not a bucket name adds no token of its own to the row.
    with pytest.raises(cli.AwsCliRefused):
        cli.AwsCliSDK(APP).harden_bucket("x profile=other")
    assert rows[-1]["resources"] == ""


def test_a_name_other_than_the_one_created_is_refused(granted, calls, consent, rows) -> None:
    sdk, _ticket_ = _created()
    for other in ("kirocrew-drive-ffffffffffff", BUCKET.upper(), f"{BUCKET} ", BUCKET[:-1]):
        with pytest.raises(cli.AwsCliRefused) as raised:
            sdk.harden_bucket(other)
        assert raised.value.reason == cli.NOT_JUST_CREATED
        _refused(rows, cli.NOT_JUST_CREATED)
    assert calls.verbs() == ["create-bucket"], "nothing ran for the other names"
    assert sdk.harden_bucket(BUCKET) == STEPS, "the created one is still the app's to harden"


def test_a_bucket_another_app_created_is_refused(granted, calls, consent, rows) -> None:
    _created(OTHER_APP)
    with pytest.raises(cli.AwsCliRefused) as raised:
        cli.AwsCliSDK(APP).harden_bucket(BUCKET)
    assert raised.value.reason == cli.NOT_JUST_CREATED
    assert calls.verbs() == ["create-bucket"]
    _refused(rows, cli.NOT_JUST_CREATED)


def test_a_bucket_is_hardened_once(granted, calls, consent, rows) -> None:
    sdk, _ticket_ = _created()
    sdk.harden_bucket(BUCKET)
    ran = len(calls)
    with pytest.raises(cli.AwsCliRefused) as raised:
        sdk.harden_bucket(BUCKET)
    assert raised.value.reason == cli.NOT_JUST_CREATED
    assert len(calls) == ran
    _refused(rows, cli.NOT_JUST_CREATED)


def test_a_failed_create_leaves_nothing_to_harden(granted, calls, consent, rows) -> None:
    sdk = cli.AwsCliSDK(APP)
    ticket = _ticket(sdk)
    calls.answers["create-bucket"] = (254, "", "An error occurred (BucketAlreadyExists)")
    with pytest.raises(engine.AWSError):
        _create(sdk, ticket)
    with pytest.raises(cli.AwsCliRefused) as raised:
        sdk.harden_bucket(BUCKET)
    assert raised.value.reason == cli.NOT_JUST_CREATED
    assert calls.verbs() == ["create-bucket"]


def test_a_create_that_names_no_bucket_records_nothing(granted, calls, consent) -> None:
    sdk = cli.AwsCliSDK(APP)
    ticket = _ticket(sdk)
    args = ["s3api", "create-bucket", "--create-bucket-configuration"]
    sdk.run([*args, f"LocationConstraint={REGION}"], PROFILE, consent=ticket)
    with pytest.raises(cli.AwsCliRefused) as raised:
        sdk.harden_bucket(BUCKET)
    assert raised.value.reason == cli.NOT_JUST_CREATED


def test_a_create_older_than_the_window_is_refused(granted, calls, consent, monkeypatch) -> None:
    clock = ManualClock()
    monkeypatch.setattr(platform_compat, "deadline_now", clock.monotonic)
    sdk, _ticket_ = _created()
    clock.advance(cli.HARDEN_WINDOW_SECS)
    with pytest.raises(cli.AwsCliRefused) as raised:
        sdk.harden_bucket(BUCKET)
    assert raised.value.reason == cli.NOT_JUST_CREATED
    assert calls.verbs() == ["create-bucket"]


def test_a_create_inside_the_window_is_hardened(granted, calls, consent, monkeypatch) -> None:
    clock = ManualClock()
    monkeypatch.setattr(platform_compat, "deadline_now", clock.monotonic)
    sdk, _ticket_ = _created()
    clock.advance(cli.HARDEN_WINDOW_SECS - 1)
    assert sdk.harden_bucket(BUCKET) == STEPS


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param((0, "", ""), id="the-accounts-own"),
        pytest.param(
            (254, "", "An error occurred (403) when calling the HeadBucket operation: Forbidden"),
            id="another-accounts",
        ),
        pytest.param((254, "", "An error occurred (SlowDown): Please reduce"), id="throttled"),
        pytest.param(OSError("aws could not start"), id="probe-failed"),
    ],
)
def test_a_bucket_that_existed_before_its_create_is_refused(
    granted, calls, consent, rows, answer
) -> None:
    """In us-east-1 a create of a bucket the account already owns answers success."""
    calls.head_answer = answer
    sdk, _ticket_ = _created()
    assert calls.verbs() == ["create-bucket"], "the create itself still ran"
    with pytest.raises(cli.AwsCliRefused) as raised:
        sdk.harden_bucket(BUCKET)
    assert raised.value.reason == cli.NOT_JUST_CREATED
    assert calls.verbs() == ["create-bucket"]
    _refused(rows, cli.NOT_JUST_CREATED)


def test_only_a_create_asks_whether_its_bucket_is_new(granted, calls, consent) -> None:
    sdk, ticket = _created()
    assert calls.heads == [["s3api", "head-bucket", "--bucket", BUCKET, "--region", REGION]]
    owned = ["--expected-bucket-owner", ACCOUNT]
    sdk.run(["s3api", "list-objects-v2", "--bucket", BUCKET, *owned], PROFILE, consent=ticket)
    assert len(calls.heads) == 1


@pytest.mark.parametrize("bucket", [None, "", 7, [BUCKET]])
def test_a_bucket_that_is_not_a_name_is_refused(granted, calls, consent, rows, bucket) -> None:
    sdk, _ticket_ = _created()
    with pytest.raises(cli.AwsCliRefused) as raised:
        sdk.harden_bucket(bucket)
    assert raised.value.reason == cli.INVALID_ARGS
    assert calls.verbs() == ["create-bucket"]
    _refused(rows, cli.INVALID_ARGS)


@pytest.mark.parametrize(
    ("change", "reason"),
    [("disable", cli.NOT_ENABLED), ("undeclare", cli.NOT_DECLARED)],
)
def test_the_hardening_runs_only_under_the_creates_own_grant(
    granted, calls, consent, rows, change, reason
) -> None:
    sdk, _ticket_ = _created()
    if change == "disable":
        granted["enabled"] = False
    else:
        granted["ops"] = [e for e in ops.DECLARABLE if e != cli.CREATE_BUCKET_ENTRY]
    with pytest.raises(cli.AwsCliRefused) as raised:
        sdk.harden_bucket(BUCKET)
    assert raised.value.reason == reason
    assert calls.verbs() == ["create-bucket"]
    _refused(rows, reason)


# ── the gateway's own steps, in today's order ──────────────────────────────


def test_the_gateway_runs_its_fixed_steps_in_order(granted, calls, consent) -> None:
    sdk, _ticket_ = _created()
    assert sdk.harden_bucket(BUCKET) == STEPS
    hardening = calls[1:]
    assert [args for args, *_rest in hardening] == [
        [*a, *OWNER_PIN, "--region", REGION] for a in EXPECTED
    ]
    for _args, profile, timeout, extra in hardening:
        assert profile == PROFILE and timeout == harden.STEP_TIMEOUT_SECS
        assert extra == {}, "no staging window and no stdin for a hardening step"


def test_the_steps_after_versioning_are_the_engines_own(granted, calls, consent, monkeypatch):
    """By reference: the deploy engine's ``_harden_bucket`` is what runs, not a copy."""
    seen: list[tuple[list[str], str]] = []

    def _checked(args, profile, *, action, **_kwargs):
        seen.append((list(args), action))
        return ""

    monkeypatch.setattr(engine, "_checked", _checked)
    engine._harden_bucket(BUCKET, PROFILE, harden.TAGSET)
    sdk, _ticket_ = _created()
    sdk.harden_bucket(BUCKET)
    assert [args for args, _action in seen] == EXPECTED[1:]
    assert [action for _args, action in seen] == list(STEPS[1:])
    sent = [args for args, *_rest in calls[2:]]
    assert all(args[-4:] == [*OWNER_PIN, "--region", REGION] for args in sent)
    assert [args[:-4] for args in sent] == [args for args, _action in seen]


def test_no_argument_but_the_bucket_reaches_the_cli(granted, calls, consent) -> None:
    """The app names the bucket and nothing else: no policy, ACL, tag, profile or region."""
    params = list(inspect.signature(cli.AwsCliSDK.harden_bucket).parameters)
    assert params == ["self", "bucket"]
    sdk, _ticket_ = _created()
    for kwargs in (
        {"policy": '{"Statement": []}'},
        {"acl": "public-read"},
        {"tagging": "TagSet=[]"},
        {"profile": "other"},
        {"region": "us-east-1"},
        {"versioning": "Suspended"},
    ):
        with pytest.raises(TypeError):
            sdk.harden_bucket(BUCKET, **kwargs)
    with pytest.raises(TypeError):
        sdk.harden_bucket(BUCKET, "--acl public-read")
    assert calls.verbs() == ["create-bucket"], "a rejected call ran nothing"
    sdk.harden_bucket(BUCKET)
    fixed = {value for argv in EXPECTED for value in argv} | {*OWNER_PIN, "--region", REGION}
    for args, *_rest in calls[1:]:
        assert set(args) <= fixed, args
        assert not {"--acl", "--policy", "--grant-full-control"} & set(args)


# ── every step audited; the first failure stops the run ────────────────────


def test_each_step_writes_its_own_row(granted, calls, consent, rows) -> None:
    sdk, _ticket_ = _created()
    sdk.harden_bucket(BUCKET)
    steps = _harden_rows(rows)
    assert [r["resources"] for r in steps] == [
        f"step={step} bucket={BUCKET} profile={PROFILE}" for step in STEPS
    ]
    for row in steps:
        assert row["outcome"] == "ok" and row["error"] == ""
        assert row["caller"] == f"app:{APP}" and row["source"] == "app_context"


def test_no_account_to_pin_runs_no_step(monkeypatch) -> None:
    """An empty owner account refuses the first step: nothing is sent unpinned."""
    sent: list[list[str]] = []
    audited: list[tuple[str, str, str]] = []
    monkeypatch.setattr(engine, "run_aws", lambda argv, *_a, **_k: sent.append(argv))
    with pytest.raises(harden.BucketHardeningFailed) as caught:
        harden.run_steps(
            BUCKET,
            PROFILE,
            REGION,
            account="",
            refusal=lambda: "",
            audit=lambda *row: audited.append(row),
        )
    assert caught.value.step == VERSIONING and caught.value.completed == ()
    assert caught.value.reason == cli.BUCKET_OWNER_REQUIRED
    assert sent == []
    assert [outcome for outcome, *_rest in audited] == ["denied"]


def test_every_step_checks_the_live_account_first(granted, calls, consent) -> None:
    sdk, _ticket_ = _created()
    before = calls.probes
    sdk.harden_bucket(BUCKET)
    assert calls.probes - before == len(STEPS)


@pytest.mark.parametrize("failing", range(len(STEPS)))
def test_a_failed_step_stops_the_run_and_names_it(granted, calls, consent, rows, failing):
    sdk, _ticket_ = _created()
    verb = EXPECTED[failing][1]
    calls.answers[verb] = (254, "", f"An error occurred (AccessDenied) calling {verb}")
    with pytest.raises(sdk.HardeningFailed) as raised:
        sdk.harden_bucket(BUCKET)
    failed = raised.value
    assert isinstance(failed, engine.AWSError) and isinstance(failed, sdk.AWSError)
    assert failed.step == STEPS[failing] and failed.reason == harden.STEP_FAILED
    assert failed.completed == STEPS[:failing]
    assert STEPS[failing] in str(failed)
    assert calls.verbs()[1:] == [argv[1] for argv in EXPECTED[: failing + 1]], "none after it"
    steps = _harden_rows(rows)
    assert [r["outcome"] for r in steps] == ["ok"] * failing + ["failed"]
    assert steps[-1]["error"] == harden.STEP_FAILED
    assert steps[-1]["resources"].startswith(f"step={STEPS[failing]} ")
    with pytest.raises(cli.AwsCliRefused):
        sdk.harden_bucket(BUCKET)


def test_a_cli_that_does_not_finish_fails_its_step(granted, calls, consent, rows) -> None:
    sdk, _ticket_ = _created()
    calls.answers["put-bucket-ownership-controls"] = subprocess.TimeoutExpired(["aws"], 30)
    with pytest.raises(sdk.HardeningFailed) as raised:
        sdk.harden_bucket(BUCKET)
    assert raised.value.step == OWNERSHIP and raised.value.completed == STEPS[:2]
    assert "TimeoutExpired" in str(raised.value)
    assert "put-bucket-encryption" not in calls.verbs()
    assert _harden_rows(rows)[-1]["outcome"] == "failed"


def test_a_consent_changed_mid_run_stops_it_at_the_next_step(granted, calls, consent, rows):
    sdk, _ticket_ = _created()

    def _replace(args: list[str]) -> None:
        if args[1] == "put-public-access-block":
            consent["grant"] = _grant(granted_at="2026-12-01T01:00:00Z")

    calls.on_call = _replace
    with pytest.raises(sdk.HardeningFailed) as raised:
        sdk.harden_bucket(BUCKET)
    assert raised.value.step == OWNERSHIP and raised.value.reason == cli.CONSENT_CHANGED
    assert raised.value.completed == STEPS[:2]
    assert calls.verbs()[1:] == ["put-bucket-versioning", "put-public-access-block"]
    last = _harden_rows(rows)[-1]
    assert last["outcome"] == "denied" and last["error"] == cli.CONSENT_CHANGED
    assert last["resources"].startswith(f"step={OWNERSHIP} ")


def test_an_owner_disable_mid_run_stops_it_at_the_next_step(granted, calls, consent, rows):
    sdk, _ticket_ = _created()

    def _disable(args: list[str]) -> None:
        if args[1] == "put-public-access-block":
            granted["enabled"] = False

    calls.on_call = _disable
    with pytest.raises(sdk.HardeningFailed) as raised:
        sdk.harden_bucket(BUCKET)
    assert raised.value.step == OWNERSHIP and raised.value.reason == cli.NOT_ENABLED
    assert raised.value.completed == STEPS[:2]
    assert calls.verbs()[1:] == ["put-bucket-versioning", "put-public-access-block"]
    last = _harden_rows(rows)[-1]
    assert last["outcome"] == "denied" and last["error"] == cli.NOT_ENABLED


def test_a_disable_during_a_steps_identity_probe_stops_that_step(granted, calls, consent):
    sdk, _ticket_ = _created()
    third_step = calls.probes + 3

    def _disable(ordinal: int) -> None:
        if ordinal == third_step:
            granted["enabled"] = False

    calls.on_probe = _disable
    with pytest.raises(sdk.HardeningFailed) as raised:
        sdk.harden_bucket(BUCKET)
    assert raised.value.step == OWNERSHIP and raised.value.reason == cli.NOT_ENABLED
    assert "put-bucket-ownership-controls" not in calls.verbs()


def test_an_account_that_moved_hardens_nothing(granted, calls, consent, rows, monkeypatch):
    withdrawn: list[dict[str, Any]] = []
    monkeypatch.setattr(
        aws_consent, "revoke_if_matches", lambda service, **kw: withdrawn.append(kw) or True
    )
    sdk, _ticket_ = _created()
    calls.account = "210987654321"
    with pytest.raises(sdk.HardeningFailed) as raised:
        sdk.harden_bucket(BUCKET)
    assert raised.value.step == VERSIONING and raised.value.reason == cli.ACCOUNT_CHANGED
    assert raised.value.completed == ()
    assert calls.verbs() == ["create-bucket"]
    assert withdrawn and withdrawn[0]["account"] == ACCOUNT, "the drifted grant is withdrawn"
    assert _harden_rows(rows)[-1]["error"] == cli.ACCOUNT_CHANGED


# ── ctx.aws_cli still refuses the puts themselves ──────────────────────────


@pytest.mark.parametrize("args", HARDENING_PUTS, ids=lambda a: a[1])
def test_the_hardening_puts_stay_refused_after_a_hardening(granted, calls, consent, args):
    sdk, ticket = _created()
    sdk.harden_bucket(BUCKET)
    ran = len(calls)
    entry = f"{args[0]} {args[1]}"
    assert entry not in ops.DECLARABLE and ops.aws_cli_errors([entry])
    with pytest.raises(cli.AwsCliRefused) as raised:
        sdk.run(args, PROFILE, consent=ticket)
    assert raised.value.reason == cli.OPERATION_NOT_ALLOWED
    assert len(calls) == ran


def test_the_pin_tool_counts_the_method_at_its_level(monkeypatch, tmp_path: Path):
    from builtin_adoption_helpers import repository_manifest, write_tree
    from test_builtin_adoption_pins import _pin_tool

    tool = _pin_tool(monkeypatch)
    sources = {
        "call": "def f(ctx):\n    return ctx.aws_cli.harden_bucket('b')\n",
        "probe": "def f(ctx):\n    return getattr(ctx.aws_cli, 'harden_bucket', None)\n",
    }
    for name, source in sources.items():
        tree = write_tree(tmp_path / name, repository_manifest(), {"backend/x.py": source})
        uses = tool._seam_level_uses(tree)
        assert uses["ctx.aws_cli.harden_bucket"] == LEVEL and uses["ctx.aws_cli"] == 33
    source = "def f(ctx):\n    return ctx.aws_cli.run(['--version'], '')\n"
    tree = write_tree(tmp_path / "run", repository_manifest(), {"backend/x.py": source})
    assert "ctx.aws_cli.harden_bucket" not in tool._seam_level_uses(tree)
