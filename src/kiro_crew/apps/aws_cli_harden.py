"""The steps ``ctx.aws_cli.harden_bucket`` runs on the bucket an app just created.

A former built-in's "Create drive" makes an S3 bucket and then locks it down with the
deploy engine's ``_harden_bucket``, a private name an app outside core cannot rely on,
and ``ctx.aws_cli`` refuses those puts: they are core's argv, not the app's. The owner's
ruling (D18, option A, "the gateway offers a fixed harden-this-bucket call") is: the app
may ask only to harden the bucket it just created, the gateway runs the steps core runs
today in today's order and sets every parameter itself, each step is audited, and a
failure stops the run and names its step. This module is that run, for
:meth:`AwsCliSDK.harden_bucket <kiro_crew.apps.aws_cli_sdk.AwsCliSDK.harden_bucket>`,
which decides whether the bucket may be hardened at all:

1. versioning on, the step a drive adds before its tags;
2. ``deploy.engine._harden_bucket``, by reference, with :data:`TAGSET`: the public
   access block (all four settings), ownership controls (ACLs off), default encryption,
   then the tags, which make the bucket discoverable, so they land last.

Every value in every argv is a constant here or in the engine, except two: the bucket,
the only name that comes from the app, which the SDK has already matched to the create
it ran, and the ``--expected-bucket-owner`` account, the consent ticket's. The
CLI's output is never handed back. Nothing here names an app.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from kiro_crew.apps.aws_cli_sdk import BUCKET_OWNER_REQUIRED
from kiro_crew.deploy import engine

#: The Security Event Log operation of every row the hardening writes.
OPERATION = "aws_cli_harden_bucket"
#: Each step's bound, the deploy engine's default.
STEP_TIMEOUT_SECS = 30
#: A step's row ``error`` when the CLI itself failed it.
STEP_FAILED = "step_failed"

#: The drive's discovery tag, beside the deploy engine's managed tag.
DRIVE_TAG_KEY = "kirocrew:drive"
DRIVE_TAG_VALUE = "default"
#: The tag set the last step writes. Fixed: the app supplies none of it.
TAGSET = (
    f"TagSet=[{{Key={engine.TAG_MANAGED},Value=true}},"
    f"{{Key={DRIVE_TAG_KEY},Value={DRIVE_TAG_VALUE}}}]"
)

#: The first step, the one the engine's hardening leaves out for its deploy buckets.
VERSIONING_ACTION = "s3:PutBucketVersioning"


def versioning_args(bucket: str) -> list[str]:
    """The versioning step's argv for *bucket*."""
    return [
        "s3api",
        "put-bucket-versioning",
        "--bucket",
        bucket,
        "--versioning-configuration",
        "Status=Enabled",
    ]


class BucketHardeningFailed(engine.AWSError):
    """A hardening step did not complete, and no step after it ran.

    ``step`` is the step's IAM action (``s3:PutEncryptionConfiguration``), ``reason``
    :data:`STEP_FAILED` when the CLI failed it or the refusal code when the gateway did,
    and ``completed`` the steps that ran before it, in order. The bucket carries no tags
    until the last step succeeds, so a stopped run leaves a bucket nothing discovers.
    """

    def __init__(
        self,
        step: str,
        reason: str,
        completed: Sequence[str],
        message: str,
        *,
        missing_statement: str | None = None,
    ) -> None:
        super().__init__(message, missing_statement=missing_statement)
        self.step = step
        self.reason = reason
        self.completed = tuple(completed)


def run_steps(
    bucket: str,
    profile: str,
    region: str,
    *,
    account: str,
    refusal: Callable[[], str],
    audit: Callable[[str, str, str], None],
) -> tuple[str, ...]:
    """Harden *bucket* under *profile* in *region*; the steps run, in order. Blocking.

    Every step carries ``--expected-bucket-owner`` *account*, the account the consent
    ticket verified, so a bucket name that another account holds by the time a step runs
    fails at S3 instead of taking the hardening config. An empty *account* refuses the
    first step with :data:`BUCKET_OWNER_REQUIRED`, so nothing runs unpinned.

    Before each step *refusal* answers why it may not run now (``""`` when it may), and
    after each step *audit* writes its row as ``(outcome, resources, error)``: ``ok``,
    ``failed`` with :data:`STEP_FAILED`, or ``denied`` with the refusal. The first step
    that does not complete raises :class:`BucketHardeningFailed`, so none after it runs.
    """
    done: list[str] = []

    def step(args: Sequence[str], step_profile: str, *, action: str) -> str:
        resources = f"step={action} bucket={bucket} profile={step_profile}"
        refused = refusal() or ("" if account else BUCKET_OWNER_REQUIRED)
        if refused:
            audit("denied", resources, refused)
            raise BucketHardeningFailed(action, refused, done, f"{action} was refused: {refused}")
        argv = [*args, "--expected-bucket-owner", account]
        if region:
            argv += ["--region", region]
        try:
            rc, out, err = engine.run_aws(argv, step_profile, STEP_TIMEOUT_SECS)
            engine.checked_output(rc, out, err, action=action)
        except engine.AWSError as exc:
            audit("failed", resources, STEP_FAILED)
            raise BucketHardeningFailed(
                action, STEP_FAILED, done, str(exc), missing_statement=exc.missing_statement
            ) from None
        except Exception as exc:  # noqa: BLE001 - a CLI that did not finish failed the step
            audit("failed", resources, STEP_FAILED)
            message = f"{action} failed: the AWS CLI did not finish ({type(exc).__name__})"
            raise BucketHardeningFailed(action, STEP_FAILED, done, message) from None
        audit("ok", resources, "")
        done.append(action)
        return ""

    step(versioning_args(bucket), profile, action=VERSIONING_ACTION)
    engine._harden_bucket(bucket, profile, TAGSET, checked=step)
    return tuple(done)


__all__ = [
    "DRIVE_TAG_KEY",
    "DRIVE_TAG_VALUE",
    "OPERATION",
    "STEP_FAILED",
    "STEP_TIMEOUT_SECS",
    "TAGSET",
    "VERSIONING_ACTION",
    "BucketHardeningFailed",
    "run_steps",
    "versioning_args",
]
