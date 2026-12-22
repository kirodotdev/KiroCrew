"""``ctx.aws_cli``: the AWS CLI an app's own code runs, through the gateway's chokepoint.

An app that works on the person's own AWS accounts needs ``deploy.engine.run_aws`` and
``aws_consent``, which are private, and a way for the CLI to read and write files under
a masked root (app-kit-platform.md § 40, "No widening knob"). The owner's ruling on that
reach (D8, option A, "align everything with the built-in version and go through the
gateway") is: aws arguments only, in the standard sandbox, only the staging directory
the gateway cut for it opened, paid-service consent kept by the gateway, all shown at
install. So this seam (App Kit level 33):

* is a declared capability: ``permissions.awsCli`` is the list of operations the app
  runs, each an entry of the frozen table in :mod:`kiro_crew.apps.aws_cli_operations`,
  shown at the trust prompt and in the CLI's install summary. ``ctx.aws_cli`` is
  ``None`` without one. Every call re-reads the live declaration, which must name that
  call's operation, and the owner's enable, from the sandbox-sealed marker
  (``host_exec_grants.host_exec_granted``).
* runs ``deploy.engine.run_aws``, by reference: the gateway resolves the ``aws`` binary
  and runs it in the standard sandbox under the cgroup ceiling, with stdin closed
  unless the gateway itself hands it a body. The argv is allowlisted, never filtered:
  only a table entry runs, with only that entry's own flags, in any position and as
  ``--name value`` or ``--name=value``. The gateway sets the call's context itself: it
  appends ``--profile`` and ``--region``, which no entry carries, from the call's own
  parameters, and for a paid call from the consent ticket.
* touches local files only inside one :meth:`AwsCliSDK.staging` directory the gateway
  cut for this app and still holds open (:mod:`kiro_crew.deploy.transfer_staging`):
  an upload's ``--body`` is opened there by the gateway, no-follow and single-linked,
  and handed to the child as its stdin; a download's output file is named there; no
  ``file://`` or ``fileb://`` parameter file is passed at all. The child sees that one
  directory as a private window, in every spelling the masks use, with the staging
  root's mask and every sibling directory still hidden.
* keeps paid-service consent on the gateway's side. An operation of a service in
  :data:`PAID_SERVICES` runs only with a :class:`ConsentTicket` the gateway issued
  this app's SDK for that service, profile and region (:meth:`AwsCliSDK.authorize`,
  ``aws_consent.refuse_and_log``: the operator's recorded grant on the keystone
  consent store and a live account check), still unexpired. Right before each paid
  call the gateway re-reads the grant, checks the live account the profile resolves
  to (the free ``sts:GetCallerIdentity``), and reads the app's own grant, the ticket
  and the consent grant once more with nothing between those reads and the dispatch,
  so a disable or a withdrawal during the probe refuses. An account that moved
  withdraws the grant, as
  ``aws_consent.authorize`` does. The grant itself is written only by the owner-gated
  consent handler. A call whose entry admits ``--expected-bucket-owner`` (and
  ``--expected-source-bucket-owner``) must pass it as the ticket's account
  (:data:`BUCKET_OWNER_REQUIRED`), so S3 refuses a bucket name another account holds.
* hardens a bucket only right after creating it (App Kit level 51, ruling D18 A). The
  four bucket-hardening puts stay off the table; :meth:`AwsCliSDK.harden_bucket` runs
  them, and versioning before them, with parameters the gateway sets itself
  (:mod:`kiro_crew.apps.aws_cli_harden`, ``deploy.engine._harden_bucket`` by
  reference), and only on a bucket a ``create-bucket`` call through this same SDK
  made within :data:`HARDEN_WINDOW_SECS`, once, and that the gateway's own
  ``head-bucket`` found absent right before that create (in us-east-1 a create of a
  bucket the account already owns answers success). The steps run under that create's
  grant and consent ticket, each checked as a paid call is, each pinned with
  ``--expected-bucket-owner`` to the ticket's account, each writing its own row,
  and the first that fails stops the run and names itself.

The CLI's stdout and stderr go through the gateway's credential redactor before the app
reads them, but for ``s3 presign``'s stdout, which is the signed share link the app asked
for. Every refusal raises :class:`AwsCliRefused` (``authorize`` answers ``None``) and
writes one Security Event Log denial row, and every admitted call (a CLI run, a staging
directory, a ticket, an identity probe) writes one allowed row naming only the operation,
the profile and any ``--bucket``, never the other arguments, both with the
app as the caller (``app:<name>``) and source ``app_context``. Nothing here names an app.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import stat
import threading
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.apps.aws_cli_operations import (
    CONFIGURE_ENTRY,
    CONFIGURE_GET_SETTINGS,
    GRANT_KEY,
    LIST_FLAGS,
    OPERATION_FLAGS,
    SCALAR_FLAGS,
    VERSION_ENTRY,
    declared_aws_operations,
    entry_of,
)

logger = logging.getLogger(__name__)

#: The manifest key under ``permissions`` that declares this capability.
PERMISSION = GRANT_KEY

#: The one operation whose stdout is handed over unredacted: its answer IS a signed
#: share link, and the redactor removes the signature and session token that make it
#: work. It makes no AWS request; a share link is what the app asked for.
PRESIGN: tuple[str, str] = ("s3", "presign")
#: The one operation that names a local file as its positional operand.
GET_OBJECT: tuple[str, str] = ("s3api", "get-object")

#: CLI service -> the ``aws_consent`` service whose grant a call of it needs.
PAID_SERVICES: dict[str, str] = {"s3": "s3", "s3api": "s3", "ce": "ce"}

#: How long a ticket stays usable after the live account check that issued it. Past
#: this the app authorizes again, and the gateway re-checks the account.
TICKET_TTL_SECS = 900.0
#: The identity probe a paid call runs first.
PROBE_TIMEOUT_SECS = 15
#: The one entry whose success makes a bucket this SDK may harden, and whose grant the
#: hardening runs under.
CREATE_BUCKET_ENTRY = "s3api create-bucket"
#: How long after its create a bucket may still be hardened: the create flow's own
#: calls in between (the owner check, the bucket policy) each take seconds.
HARDEN_WINDOW_SECS = 300.0
#: The longest bucket name S3 creates.
MAX_BUCKET_CHARS = 63
#: An S3 bucket name, the only ``--bucket`` an audit row names: an app's own value
#: never adds a ``key=value`` token of its own to the row.
BUCKET_NAME_RE = re.compile(r"[a-z0-9][a-z0-9.-]{0,62}")
#: How the CLI reports ``head-bucket`` on a name no bucket has: a 404, no body.
BUCKET_ABSENT_MARKS: tuple[str, ...] = ("(404)", "NoSuchBucket")

#: Bounds on what one call may pass.
MAX_ARGS = 256
MAX_ARG_CHARS = 8192
MAX_TIMEOUT_SECS = 3600
#: A staging prefix: a short plain name.
MAX_PREFIX_CHARS = 32

#: The body the gateway hands the child as its stdin.
STDIN_BODY = "/dev/stdin"
#: Value prefixes the CLI reads as a local parameter file, never passed.
FILE_VALUE_PREFIXES: tuple[str, ...] = ("file://", "fileb://")
#: The shorthand assignment that loads a member's value from a file.
SHORTHAND_FILE_ASSIGN = "@="
#: ``create-bucket``'s one configuration, which must name the call's own region.
LOCATION_CONSTRAINT = "LocationConstraint="
#: The owner pins a paid call must carry, set to its ticket's account, wherever its
#: entry admits them.
OWNER_FLAGS: frozenset[str] = frozenset(
    {"--expected-bucket-owner", "--expected-source-bucket-owner"}
)

#: ``refused`` codes, each the ``error`` of its denial row.
NOT_DECLARED = "not_declared"
NOT_APPROVED = "not_approved"
NOT_ENABLED = "not_enabled"
INVALID_ARGS = "invalid_args"
INVALID_PROFILE = "invalid_profile"
INVALID_REGION = "invalid_region"
OPERATION_NOT_ALLOWED = "operation_not_allowed"
OPTION_NOT_ALLOWED = "option_not_allowed"
FILE_NOT_ALLOWED = "file_not_allowed"
REGION_MISMATCH = "region_mismatch"
BUCKET_OWNER_REQUIRED = "bucket_owner_required"
CONSENT_REQUIRED = "consent_required"
CONSENT_CHANGED = "consent_changed"
ACCOUNT_CHANGED = "account_changed"
ACCOUNT_UNVERIFIED = "account_unverified"
STAGING_NOT_OWNED = "staging_not_owned"
STAGING_SHADOWED = "staging_shadowed"
INVALID_PREFIX = "invalid_prefix"
NOT_JUST_CREATED = "not_just_created"


class AwsCliRefused(PermissionError):
    """The gateway refused this AWS CLI call; nothing ran. ``reason`` is the code."""

    def __init__(self, reason: str, message: str = "") -> None:
        super().__init__(message or f"AWS CLI call refused: {reason}")
        self.reason = reason


@dataclass(frozen=True, eq=False)
class StagingDir:
    """A directory :meth:`AwsCliSDK.staging` cut, and its pinned descriptor.

    Compared by identity: only the object the gateway handed out is live.
    """

    path: Path
    dir_fd: int


@dataclass(frozen=True, eq=False)
class ConsentTicket:
    """The gateway's word that *service* may bill the account *profile* resolves to.

    Issued by :meth:`AwsCliSDK.authorize` and compared by identity. ``account`` is
    the account the live check found; ``region`` the one every call under it runs in.
    """

    service: str
    profile: str
    region: str
    account: str
    _grant: dict[str, Any] = field(repr=False)
    _expires: float = field(repr=False)


@dataclass(frozen=True, eq=False)
class CreatedBucket:
    """A bucket a ``create-bucket`` call through one SDK made, and what made it.

    Recorded only on that call's success, under the profile, region and ticket it ran
    with; :meth:`AwsCliSDK.harden_bucket` takes it once, before :data:`HARDEN_WINDOW_SECS`.
    """

    bucket: str
    profile: str
    region: str
    consent: ConsentTicket = field(repr=False)
    _expires: float = field(repr=False)


def _audit(app_name: str, operation: str, outcome: str, *, resources: str, error: str) -> None:
    """One row for one decision, the app as the caller. Best effort."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=f"app:{app_name}",
            operation=operation,
            outcome=outcome,
            source="app_context",
            resources=resources,
            error=error,
        )
    except Exception:  # noqa: BLE001 - the decision stands whether or not it is logged
        logger.debug("aws cli audit failed", exc_info=True)


def grant_refusal(app_name: str, entry: str = "") -> str:
    """Why *app_name* may not run *entry* now (any approved one for ``""``), or ``""``.

    The live manifest must declare it (:data:`NOT_DECLARED`), the owner's approved set
    must hold it (:data:`NOT_APPROVED`: an update that added it waits for the owner, as
    every staged grant does), and the owner's enable must stand. Blocking; fails closed.
    """
    try:
        from kiro_crew.apps import host_exec_grants
        from kiro_crew.apps.manager import get_app_manifest, staged_app_grants

        manifest = get_app_manifest(app_name)
        declared = declared_aws_operations(
            getattr(manifest.permissions, PERMISSION, None) if manifest is not None else None
        )
        if not declared or (entry and entry not in declared):
            return NOT_DECLARED
        approved = set(staged_app_grants(app_name, PERMISSION, lambda: declared))
        if not approved & set(declared) or (entry and entry not in approved):
            return NOT_APPROVED
        return "" if host_exec_grants.host_exec_granted(app_name) else NOT_ENABLED
    except Exception:  # noqa: BLE001 - an unreadable grant is no grant
        logger.warning("app %s: the AWS CLI grant could not be read", app_name)
        return NOT_ENABLED


def _split_argv(args: Sequence[str]) -> tuple[list[tuple[str, str | None]], list[str]]:
    """``(flags, positionals)`` of the operands after ``service operation``.

    A flag takes one value, spelled ``--name value`` or ``--name=value``, and a flag in
    :data:`LIST_FLAGS` every value up to the next flag, each its own ``(name, value)``;
    a missing value is ``None``.
    """
    flags: list[tuple[str, str | None]] = []
    positionals: list[str] = []
    i = 2
    while i < len(args):
        arg = args[i]
        if arg.startswith("--"):
            name, eq, value = arg.partition("=")
            if eq:
                flags.append((name, value))
                i += 1
            elif name in LIST_FLAGS:
                members: list[str | None] = []
                i += 1
                while i < len(args) and not args[i].startswith("--"):
                    members.append(args[i])
                    i += 1
                flags.extend((name, m) for m in members or [None])
            else:
                flags.append((name, args[i + 1] if i + 1 < len(args) else None))
                i += 2
        else:
            positionals.append(arg)
            i += 1
    return flags, positionals


def args_refusal(args: Any) -> str:
    """Why *args* may not run, or ``""``: their shape, then the frozen table.

    An allowlist: the operation must be a table entry, each flag one of that entry's
    own and given once, every flag given its value, no value or positional beginning
    with ``-`` (the CLI would read it as a flag), no value a parameter file, and the
    positionals the entry's own (one local file for ``get-object``, one ``s3://`` URI
    for ``presign``, none otherwise). Every check reads the argv as :func:`_split_argv`
    reads it, the spelling :func:`_canonical` writes out for the CLI, so ``--name=value``
    and ``--name value`` are one call. Where a file operand may point is checked against
    the call's staging directory by :func:`file_refusal`.
    """
    if not isinstance(args, (list, tuple)) or not args or len(args) > MAX_ARGS:
        return INVALID_ARGS
    if not all(isinstance(a, str) and "\0" not in a and len(a) <= MAX_ARG_CHARS for a in args):
        return INVALID_ARGS
    entry = entry_of(args)
    if entry == VERSION_ENTRY:
        return ""
    if entry == CONFIGURE_ENTRY:
        ok = len(args) == 3 and args[2] in CONFIGURE_GET_SETTINGS
        return "" if ok else OPERATION_NOT_ALLOWED
    if not entry:
        return OPERATION_NOT_ALLOWED
    operation = (args[0], args[1])
    names = [a.partition("=")[0] for a in args[2:] if a.startswith("--")]
    if len(names) != len(set(names)):
        return INVALID_ARGS
    flags, positionals = _split_argv(args)
    allowed = OPERATION_FLAGS[operation]
    if any(name not in allowed for name, _value in flags):
        return OPTION_NOT_ALLOWED
    values = [v for _n, v in flags] + positionals
    if any(v is None or v.startswith("-") for v in values):
        return INVALID_ARGS
    if any(str(v).lower().startswith(FILE_VALUE_PREFIXES) for v in values):
        return FILE_NOT_ALLOWED
    if any(n not in SCALAR_FLAGS and _loads_a_file(str(v)) for n, v in flags):
        return FILE_NOT_ALLOWED
    if operation == GET_OBJECT:
        return "" if len(positionals) == 1 else FILE_NOT_ALLOWED
    if operation == PRESIGN:
        ok = len(positionals) == 1 and positionals[0].startswith("s3://")
        return "" if ok else INVALID_ARGS
    return "" if not positionals else INVALID_ARGS


def _loads_a_file(value: str) -> bool:
    """Whether a structure value could make the CLI read a local file.

    The CLI reads a local file from a value two ways: a ``file://`` or ``fileb://``
    prefix (refused for every value) and, inside shorthand, a member assigned with
    ``@=`` (``Key@=file://<path>``). A value that parses as a JSON object or array is
    taken as JSON, which expands neither; any other structure value is shorthand, and
    holds neither ``@=`` nor a file prefix anywhere.
    """
    import json

    try:
        if isinstance(json.loads(value), (dict, list)):
            return False
    except ValueError:
        pass
    lowered = value.lower()
    return SHORTHAND_FILE_ASSIGN in value or any(p in lowered for p in FILE_VALUE_PREFIXES)


def _canonical(args: Sequence[str]) -> list[str]:
    """*args* in the one spelling every check and the dispatch read.

    Each flag once, as ``--name value`` (a list flag as ``--name m1 m2``), after the
    positionals, so a ``--name=value`` token cannot reach the CLI in a form the checks
    read differently. Called only on an argv :func:`args_refusal` admitted, which
    refuses a repeated flag and a value beginning with ``-``, so every value stays a
    value once split from its flag.
    """
    if entry_of(args) in (VERSION_ENTRY, CONFIGURE_ENTRY):
        return list(args)
    flags, positionals = _split_argv(args)
    grouped: dict[str, list[str]] = {}
    for name, value in flags:
        grouped.setdefault(name, []).append(str(value))
    out = [args[0], args[1], *positionals]
    for name, values in grouped.items():
        out += [name, *values]
    return out


def _inside(path: str, staging: StagingDir) -> bool:
    """Whether *path* names an entry inside *staging*, lexically and once resolved."""
    if not os.path.isabs(path):
        return False
    root = os.path.normcase(os.path.normpath(str(staging.path)))
    real_root = os.path.normcase(os.path.realpath(str(staging.path)))
    lexical = os.path.normcase(os.path.normpath(path))
    real = os.path.normcase(os.path.realpath(path))
    return lexical.startswith(root + os.sep) and real.startswith(real_root + os.sep)


def _single_file(st: os.stat_result) -> bool:
    return stat.S_ISREG(st.st_mode) and st.st_nlink == 1


def _open_body(path: str) -> int:
    """*path* opened read-only, refusing a link at the name or a file with another name."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    try:
        if not _single_file(os.fstat(fd)):
            raise OSError("the body is not a single-linked regular file")
    except BaseException:
        os.close(fd)
        raise
    return fd


def file_refusal(args: Sequence[str], staging: StagingDir | None) -> str:
    """Why a file operand of *args* is not inside *staging*, or ``""``. Blocking.

    ``--body`` must name a single-linked regular file inside it, and ``get-object``'s
    output file must be a name inside it that is absent or such a file. *staging* is
    a live handle of this app's, or ``None``.
    """
    if entry_of(args) in ("", VERSION_ENTRY, CONFIGURE_ENTRY):
        return ""
    flags, positionals = _split_argv(args)
    bodies = [str(v) for n, v in flags if n == "--body"]
    outputs = positionals if (args[0], args[1]) == GET_OBJECT else []
    for path in (*bodies, *outputs):
        if staging is None or not _inside(path, staging):
            return FILE_NOT_ALLOWED
    try:
        if not all(_single_file(os.lstat(path)) for path in bodies):
            return FILE_NOT_ALLOWED
        if any(os.path.lexists(p) and not _single_file(os.lstat(p)) for p in outputs):
            return FILE_NOT_ALLOWED
    except OSError:
        return FILE_NOT_ALLOWED
    return ""


def profile_refusal(profile: Any) -> str:
    """``""`` for ``""`` (the CLI's default chain) or a well-formed profile name."""
    from kiro_crew.aws_consent import _PROFILE_RE

    if profile == "":
        return ""
    return "" if isinstance(profile, str) and _PROFILE_RE.match(profile) else INVALID_PROFILE


def region_refusal(region: Any) -> str:
    """``""`` for ``""`` (the profile's own region) or a well-formed region name."""
    from kiro_crew.aws_consent import _REGION_RE

    if region == "":
        return ""
    return "" if isinstance(region, str) and _REGION_RE.fullmatch(region) else INVALID_REGION


def _timeout_refusal(timeout: Any) -> str:
    ok = isinstance(timeout, int) and not isinstance(timeout, bool)
    return "" if ok and 0 < timeout <= MAX_TIMEOUT_SECS else INVALID_ARGS


def _redacted(text: str) -> str:
    """*text* through the gateway's credential redactor, or ``""`` when it cannot run."""
    try:
        from kiro_crew.security import redact

        return redact(text) if text else text
    except Exception:  # noqa: BLE001 - withheld rather than handed over unredacted
        logger.warning("aws cli output withheld: the redactor could not run")
        return ""


def _grant_record(service: str) -> dict[str, Any] | None:
    """The consent store's record for *service*, or ``None`` when absent or unreadable."""
    from kiro_crew import aws_consent

    try:
        grant = aws_consent.read_grant(service)
    except Exception:  # noqa: BLE001 - an unreadable store is no consent
        return None
    return grant.to_dict() if grant is not None else None


def _bucket_of(args: Sequence[str]) -> str:
    """The ``--bucket`` value of an admitted argv, or ``""``."""
    flags, _positionals = _split_argv(args)
    bucket = next((v for name, v in flags if name == "--bucket"), None)
    return bucket if isinstance(bucket, str) else ""


def _owner_bound(args: Sequence[str], account: str) -> str:
    """:data:`BUCKET_OWNER_REQUIRED` unless every owner pin the entry admits is *account*.

    An entry that admits ``--expected-bucket-owner`` (and ``--expected-source-bucket-owner``
    on ``copy-object``) must carry it, set to the account the consent ticket verified, so
    a bucket name that now belongs to another account fails at S3 instead of taking or
    serving the owner's data.
    """
    allowed = OPERATION_FLAGS.get((args[0], args[1]), frozenset())
    flags, _positionals = _split_argv(args)
    given = dict(flags)
    for name in OWNER_FLAGS & allowed:
        if not account or given.get(name) != account:
            return BUCKET_OWNER_REQUIRED
    return ""


def _region_bound(args: Sequence[str], region: str) -> str:
    """:data:`REGION_MISMATCH` when ``create-bucket`` names a region other than *region*."""
    if (args[0], args[1]) != ("s3api", "create-bucket"):
        return ""
    flags, _positionals = _split_argv(args)
    for name, value in flags:
        if name == "--create-bucket-configuration" and value != LOCATION_CONSTRAINT + region:
            return REGION_MISMATCH
    return ""


class AwsCliSDK:
    """``ctx.aws_cli`` for one app, whose name the gateway gave its context."""

    #: What a refusal raises.
    Refused = AwsCliRefused

    def __init__(self, app_name: str) -> None:
        self._app = app_name
        self._lock = threading.Lock()
        # Both compared by identity (``eq=False``): only the objects handed out count.
        self._live_staging: set[StagingDir] = set()
        self._tickets: set[ConsentTicket] = set()
        # The buckets this SDK's own creates made, by name, each until hardened or stale.
        self._created: dict[str, CreatedBucket] = {}

    @property
    def AWSError(self) -> type[Exception]:  # noqa: N802 - the engine's class, by its name
        """The deploy engine's own error type, which :meth:`checked` raises."""
        from kiro_crew.deploy.engine import AWSError

        return AWSError

    @property
    def HardeningFailed(self) -> type[Exception]:  # noqa: N802 - the error class, by its name
        """What :meth:`harden_bucket` raises when a step fails, an :attr:`AWSError`."""
        from kiro_crew.apps.aws_cli_harden import BucketHardeningFailed

        return BucketHardeningFailed

    # -- refusals --

    def _refuse(self, operation: str, reason: str, *, resources: str = "") -> AwsCliRefused:
        _audit(self._app, operation, "denied", resources=resources, error=reason)
        return AwsCliRefused(reason)

    async def _audit_async(self, operation: str, outcome: str, resources: str, error: str) -> None:
        """:func:`_audit` off the event loop: the SEL write is blocking file I/O."""
        await asyncio.to_thread(
            _audit, self._app, operation, outcome, resources=resources, error=error
        )

    def _require_grant(self, operation: str, entry: str = "", resources: str = "") -> None:
        refused = grant_refusal(self._app, entry)
        if refused:
            raise self._refuse(operation, refused, resources=resources)

    # -- staging --

    @contextlib.contextmanager
    def staging(self, prefix: str = "aws-") -> Iterator[StagingDir]:
        """A private, pinned directory under the gateway's masked transfer staging root.

        The one directory :meth:`run` may show the CLI child, while this ``with``
        block is open. Removed on exit. Blocking.
        """
        from kiro_crew.deploy.transfer_staging import pinned_staging

        operation = "aws_cli_staging"
        self._require_grant(operation)
        if (
            not isinstance(prefix, str)
            or len(prefix) > MAX_PREFIX_CHARS
            or not all(c.isalnum() or c in "-_" for c in prefix)
        ):
            raise self._refuse(operation, INVALID_PREFIX)
        with pinned_staging(prefix) as (path, dir_fd):
            handle = StagingDir(path=path, dir_fd=dir_fd)
            with self._lock:
                self._live_staging.add(handle)
            _audit(self._app, operation, "allowed", resources=f"prefix={prefix}", error="")
            try:
                yield handle
            finally:
                with self._lock:
                    self._live_staging.discard(handle)

    def _window_dirs(self, staging: StagingDir | None, operation: str) -> tuple[str, ...]:
        from kiro_crew.deploy.transfer_staging import StagingShadowed, cli_window_dirs

        if staging is None:
            return ()
        with self._lock:
            live = isinstance(staging, StagingDir) and staging in self._live_staging
        if not live:
            raise self._refuse(operation, STAGING_NOT_OWNED)
        try:
            return cli_window_dirs(staging.path)
        except StagingShadowed:
            raise self._refuse(operation, STAGING_SHADOWED) from None

    # -- consent --

    async def authorize(self, service: str, *, profile: str, region: str) -> ConsentTicket | None:
        """A ticket for *service* on *profile* in *region*, or ``None``.

        ``aws_consent.refuse_and_log``: the operator's recorded grant for that profile
        and region, and a live, uncached check that the profile still resolves to the
        account the grant names. A refusal is logged and audited there, with the
        reason the operator reads, and answers ``None``; nothing is sent to the paid
        service. Must be awaited on the gateway's event loop.
        """
        from kiro_crew import aws_consent

        operation = "aws_cli_authorize"
        refused = await asyncio.to_thread(grant_refusal, self._app)
        if not refused and (
            service not in set(PAID_SERVICES.values())
            or profile_refusal(profile)
            or region_refusal(region)
        ):
            refused = INVALID_ARGS
        if refused:
            await self._audit_async(operation, "denied", f"service={service!r}", refused)
            return None
        resources = f"service={service} profile={profile}"
        # The record the live check is about to verify, read before it and again after
        # it: a grant recorded for another account while the check ran was never
        # checked against the profile, so the ticket is not issued against it.
        before = await asyncio.to_thread(_grant_record, service)
        if not await aws_consent.refuse_and_log(service, profile=profile, region=region):
            await self._audit_async(operation, "denied", resources, CONSENT_REQUIRED)
            return None
        grant = await asyncio.to_thread(aws_consent.read_grant, service)
        if grant is None or before is None or grant.to_dict() != before:
            await self._audit_async(operation, "denied", resources, CONSENT_CHANGED)
            return None
        ticket = ConsentTicket(
            service=service,
            profile=profile,
            region=region,
            account=grant.account,
            _grant=grant.to_dict(),
            _expires=platform_compat.deadline_now() + TICKET_TTL_SECS,
        )
        with self._lock:
            now = platform_compat.deadline_now()
            self._tickets = {t for t in self._tickets if t._expires > now}
            self._tickets.add(ticket)
        await self._audit_async(operation, "allowed", resources, "")
        return ticket

    def _consent_refusal(self, service: str, profile: str, region: str, ticket: Any) -> str:
        """Why *ticket* does not cover this call now, or ``""``. Blocking."""
        with self._lock:
            issued = isinstance(ticket, ConsentTicket) and ticket in self._tickets
        if not issued or ticket.service != service or ticket.profile != profile:
            return CONSENT_REQUIRED
        if region and region != ticket.region:
            return REGION_MISMATCH
        # The consent file first, then the clock, and nothing between that check and the
        # answer: a host that slept through the read may have outlived the ticket.
        record = _grant_record(service)
        if platform_compat.deadline_now() >= ticket._expires:
            return CONSENT_REQUIRED
        return "" if record == ticket._grant else CONSENT_CHANGED

    def _account_refusal(self, service: str, ticket: ConsentTicket) -> str:
        """Why the profile bills an account other than the ticket's, or ``""``. Blocking.

        The free ``sts:GetCallerIdentity`` for the ticket's profile and region, read
        right before the paid call: a profile repointed since the ticket was issued
        (``aws configure set credential_process``, another SSO role) bills another
        account, which a consent record cannot show. A moved account withdraws the
        grant compare-and-delete, as ``aws_consent.authorize`` does; a probe that
        fails refuses.
        """
        import json

        from kiro_crew import aws_consent
        from kiro_crew.deploy import engine

        probe = ["sts", "get-caller-identity", "--output", "json"]
        if ticket.region:
            probe += ["--region", ticket.region]
        try:
            rc, out, _err = engine.run_aws(probe, ticket.profile, PROBE_TIMEOUT_SECS)
            account = json.loads(out).get("Account", "") if rc == 0 else ""
        except Exception:  # noqa: BLE001 - an account that cannot be read is unverified
            account = ""
        if not isinstance(account, str) or not account:
            return ACCOUNT_UNVERIFIED
        if account == ticket.account:
            return ""
        with self._lock:
            self._tickets.discard(ticket)
        grant = ticket._grant
        try:
            aws_consent.revoke_if_matches(
                service,
                profile=str(grant.get("profile", "")),
                region=str(grant.get("region", "")),
                account=str(grant.get("account", "")),
                arn=str(grant.get("arn", "")),
                granted_at=str(grant.get("granted_at", "")),
                grant_id=str(grant.get("grant_id", "")),
            )
        except Exception:  # noqa: BLE001 - the call is refused whether or not it is withdrawn
            logger.warning("app %s: a drifted %s grant could not be withdrawn", self._app, service)
        return ACCOUNT_CHANGED

    # -- the call --

    def run(
        self,
        args: Sequence[str],
        profile: str,
        timeout: int = 30,
        *,
        region: str = "",
        staging: StagingDir | None = None,
        consent: ConsentTicket | None = None,
    ) -> tuple[int, str, str]:
        """Run ``aws <args>`` under *profile* and *region*; ``(returncode, stdout, stderr)``.

        Blocking, like the deploy engine's chokepoint: call it through
        ``asyncio.to_thread``. *profile* ``""`` is the CLI's default chain and
        *region* ``""`` the profile's own region; the gateway appends both, and a
        paid call runs in its ticket's region. *staging* is a live :meth:`staging`
        directory that holds the call's ``--body`` or output file. A call of a paid
        service needs *consent*. Raises :class:`AwsCliRefused`, having run nothing, on
        any refusal.
        """
        from kiro_crew.deploy import engine

        operation = "aws_cli_run"
        refused = args_refusal(args)
        if refused:
            raise self._refuse(operation, refused)
        # From here every check and the dispatch read the one canonical spelling.
        args = _canonical(args)
        entry = entry_of(args)
        resources = f"op={entry} profile={profile}" if isinstance(profile, str) else f"op={entry}"
        bucket = _bucket_of(args) if entry not in (VERSION_ENTRY, CONFIGURE_ENTRY) else ""
        if BUCKET_NAME_RE.fullmatch(bucket):
            resources += f" bucket={bucket}"
        refused = profile_refusal(profile) or region_refusal(region) or _timeout_refusal(timeout)
        if refused:
            raise self._refuse(operation, refused, resources=resources)
        self._require_grant(operation, entry, resources)
        service = PAID_SERVICES.get(args[0])
        if service is not None:
            refused = self._consent_refusal(service, profile, region, consent)
            if refused:
                raise self._refuse(operation, refused, resources=resources)
        windows = self._window_dirs(staging, operation)
        # ``consent`` is the issued ticket here: ``_consent_refusal`` refused anything else.
        call_region = consent.region if service is not None and consent is not None else region
        scoped = entry not in (VERSION_ENTRY, CONFIGURE_ENTRY)
        account = consent.account if service is not None and consent is not None else ""
        refused = file_refusal(args, staging) or (
            (_region_bound(args, call_region) or _owner_bound(args, account)) if scoped else ""
        )
        if refused:
            raise self._refuse(operation, refused, resources=resources)
        argv = list(args) + (["--region", call_region] if call_region and scoped else [])
        absent = False
        if service is not None and consent is not None:
            refused = self._account_refusal(service, consent)
            if not refused and entry == CREATE_BUCKET_ENTRY:
                absent = self._bucket_absent(args, profile, call_region)
            # The probes took up to their timeouts, so the app's grant, the ticket and
            # the consent grant are read once more with nothing between those reads
            # and the dispatch: a disable or a withdrawal during a probe refuses.
            refused = refused or grant_refusal(self._app, entry)
            refused = refused or self._consent_refusal(service, profile, region, consent)
            if refused:
                raise self._refuse(operation, refused, resources=resources)
        rc, out, err = self._dispatch(engine, argv, profile, timeout, windows, resources)
        if rc == 0 and absent and isinstance(consent, ConsentTicket):
            self._note_created(args, profile, call_region, consent)
        return rc, out, err

    def _dispatch(
        self,
        engine: Any,
        argv: list[str],
        profile: str,
        timeout: int,
        windows: tuple[str, ...],
        resources: str,
    ) -> tuple[int, str, str]:
        """Open the upload body, run the call, close the body, redact the answer."""
        operation = "aws_cli_run"
        extra: dict[str, Any] = {}
        if windows:
            extra["extra_private_dirs"] = windows
        body_fd = -1
        if "--body" in argv and os.name != "nt":
            # POSIX hands the child the descriptor the gateway opened and checked, so
            # the CLI resolves no name; Windows has no ``/dev/stdin`` and keeps the
            # name ``file_refusal`` checked inside the pinned staging directory. The
            # argv is canonical, so its one ``--body`` token is followed by its value.
            at = argv.index("--body") + 1
            try:
                body_fd = _open_body(argv[at])
            except OSError:
                raise self._refuse(operation, FILE_NOT_ALLOWED, resources=resources) from None
            argv[at] = STDIN_BODY
            extra["stdin_fd"] = body_fd
        _audit(self._app, operation, "allowed", resources=resources, error="")
        try:
            rc, out, err = engine.run_aws(argv, profile, timeout, **extra)
        finally:
            if body_fd >= 0:
                os.close(body_fd)
        if tuple(argv[:2]) != PRESIGN:
            out = _redacted(out)
        return rc, out, _redacted(err)

    def checked(
        self,
        args: Sequence[str],
        profile: str,
        *,
        action: str,
        timeout: int = 30,
        region: str = "",
        staging: StagingDir | None = None,
        consent: ConsentTicket | None = None,
    ) -> str:
        """:meth:`run`, raising the engine's ``AWSError`` on a non-zero exit; the stdout.

        The deploy engine's own failure text: the CLI's stderr, redacted and then
        trimmed, with an IAM remediation hint only for an authorization error.
        """
        from kiro_crew.deploy.engine import checked_output

        rc, out, err = self.run(
            args, profile, timeout, region=region, staging=staging, consent=consent
        )
        return checked_output(rc, out, err, action=action)

    # -- hardening a bucket just created --

    def _bucket_absent(self, args: Sequence[str], profile: str, region: str) -> bool:
        """Whether no bucket by the create's name exists now, as S3 answers it. Blocking.

        A create's exit 0 does not prove its bucket is new: in us-east-1 S3 answers a
        create of a bucket the account already owns with success. So right before the
        create the gateway asks ``head-bucket`` itself, and only its 404 (no such
        bucket) counts; 200 (the account's own), 403 (another account's), any other
        error and a probe that fails are all ``False``, and the create records nothing.
        """
        from kiro_crew.deploy import engine

        bucket = _bucket_of(args)
        if not bucket:
            return False
        probe = ["s3api", "head-bucket", "--bucket", bucket]
        if region:
            probe += ["--region", region]
        try:
            rc, _out, err = engine.run_aws(probe, profile, PROBE_TIMEOUT_SECS)
        except Exception:  # noqa: BLE001 - a bucket that cannot be checked is not new
            return False
        return rc != 0 and any(mark in (err or "") for mark in BUCKET_ABSENT_MARKS)

    def _note_created(
        self, args: Sequence[str], profile: str, region: str, consent: ConsentTicket
    ) -> None:
        """Record the bucket a ``create-bucket`` made new, for one hardening."""
        bucket = _bucket_of(args)
        if not bucket:
            return
        with self._lock:
            now = platform_compat.deadline_now()
            self._created = {b: c for b, c in self._created.items() if c._expires > now}
            self._created[bucket] = CreatedBucket(
                bucket=bucket,
                profile=profile,
                region=region,
                consent=consent,
                _expires=now + HARDEN_WINDOW_SECS,
            )

    def _step_refusal(self, created: CreatedBucket) -> str:
        """Why one more hardening step may not run now, or ``""``. Blocking.

        The checks :meth:`run` makes before a paid call, in its order: the app's grant
        for the create, the ticket and the consent grant, the live account, then the
        app's grant, the ticket and the consent grant once more, so an owner's disable
        or withdrawal between two steps, or during a step's identity probe, stops the
        run there.
        """
        service = PAID_SERVICES["s3api"]
        ticket = created.consent
        refused = grant_refusal(self._app, CREATE_BUCKET_ENTRY)
        refused = refused or self._consent_refusal(service, created.profile, created.region, ticket)
        refused = refused or self._account_refusal(service, ticket)
        refused = refused or grant_refusal(self._app, CREATE_BUCKET_ENTRY)
        return refused or self._consent_refusal(service, created.profile, created.region, ticket)

    def harden_bucket(self, bucket: str) -> tuple[str, ...]:
        """Lock down *bucket*, which a ``create-bucket`` call through this SDK just made.

        The gateway runs the steps itself, with every parameter its own
        (:mod:`kiro_crew.apps.aws_cli_harden`): versioning on, then the deploy engine's
        ``_harden_bucket`` (the public access block, ownership controls, default
        encryption, then the drive's tags), under the create's profile, region and
        consent ticket. Answers the steps run, each named by its IAM action. Blocking:
        call it through ``asyncio.to_thread``.

        Raises :class:`AwsCliRefused`, having run nothing, for a bucket this SDK did not
        create within :data:`HARDEN_WINDOW_SECS`, one that existed before its create, or
        one it has already hardened (:data:`NOT_JUST_CREATED`; the record is taken by
        the first attempt either way),
        and when the create's grant does not stand now. Each step writes one row; the
        first that fails raises :attr:`HardeningFailed` naming it, and none after it runs.
        """
        from kiro_crew.apps import aws_cli_harden

        operation = aws_cli_harden.OPERATION
        if not isinstance(bucket, str) or not bucket:
            raise self._refuse(operation, INVALID_ARGS)
        resources = f"bucket={bucket}" if BUCKET_NAME_RE.fullmatch(bucket) else ""
        with self._lock:
            now = platform_compat.deadline_now()
            created = self._created.pop(bucket, None)
        if created is None or created._expires <= now:
            raise self._refuse(operation, NOT_JUST_CREATED, resources=resources)
        taken: CreatedBucket = created
        self._require_grant(operation, CREATE_BUCKET_ENTRY, f"{resources} profile={taken.profile}")

        def audit(outcome: str, step_resources: str, error: str) -> None:
            _audit(self._app, operation, outcome, resources=step_resources, error=error)

        return aws_cli_harden.run_steps(
            taken.bucket,
            taken.profile,
            taken.region,
            account=taken.consent.account,
            refusal=lambda: self._step_refusal(taken),
            audit=audit,
        )

    # -- identity --

    async def probe_identity(self, profile: str, region: str, *, refresh: bool = False) -> Any:
        """Which account *profile* resolves to: ``aws_consent.probe_identity``, by reference.

        The free ``sts:GetCallerIdentity`` probe the consent cards show, cached
        briefly unless *refresh*. Its ``detail`` is already credential-redacted.
        Needs ``sts get-caller-identity`` declared; raises :class:`AwsCliRefused`
        without it.
        """
        from kiro_crew import aws_consent

        operation = "aws_cli_probe"
        refused = await asyncio.to_thread(grant_refusal, self._app, "sts get-caller-identity")
        if not refused:
            refused = profile_refusal(profile) or region_refusal(region)
        if refused:
            await self._audit_async(operation, "denied", "", refused)
            raise AwsCliRefused(refused)
        await self._audit_async(operation, "allowed", f"profile={profile}", "")
        return await aws_consent.probe_identity(profile, region, use_cache=not refresh)


__all__ = [
    "ACCOUNT_CHANGED",
    "ACCOUNT_UNVERIFIED",
    "CONSENT_CHANGED",
    "CONSENT_REQUIRED",
    "CREATE_BUCKET_ENTRY",
    "FILE_NOT_ALLOWED",
    "HARDEN_WINDOW_SECS",
    "INVALID_ARGS",
    "INVALID_PREFIX",
    "INVALID_PROFILE",
    "INVALID_REGION",
    "NOT_APPROVED",
    "NOT_DECLARED",
    "NOT_ENABLED",
    "NOT_JUST_CREATED",
    "OPERATION_NOT_ALLOWED",
    "OPTION_NOT_ALLOWED",
    "PAID_SERVICES",
    "PERMISSION",
    "PRESIGN",
    "REGION_MISMATCH",
    "STAGING_NOT_OWNED",
    "STAGING_SHADOWED",
    "TICKET_TTL_SECS",
    "AwsCliRefused",
    "AwsCliSDK",
    "ConsentTicket",
    "CreatedBucket",
    "StagingDir",
    "args_refusal",
    "file_refusal",
    "grant_refusal",
    "profile_refusal",
    "region_refusal",
]
