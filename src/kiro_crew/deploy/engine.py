"""deploy-web core engine — deterministic 6-step deploy via the ``aws`` CLI.

All AWS work shells to the ``aws`` CLI as a subprocess with ``--profile`` (never
boto3 — credential resolution stays in the external CLI process, preserving the
``sync/s3.py`` boundary and the design §6.1 non-goals). Every subprocess call
goes through :func:`run_aws`, the single chokepoint unit tests monkeypatch.

Flow (design §4):
  bucket → OAC → distribution (tagged at creation) → bucket-policy (pins the
  distribution ARN, MUST come after create-distribution) → s3 sync → invalidate
  → return the ``*.cloudfront.net`` URL.

State is stateless-by-tag (§5): re-deploy of the same logical ``site_id`` finds
the existing bucket + distribution by the ``kirocrew:site`` tag and reuses them
(idempotent), so the public URL stays stable. The physical bucket name is an
opaque ``kirocrew-web-<random>`` (no account id); idempotency never relies on
re-deriving it.
"""
from __future__ import annotations

import contextlib
import json
import logging
import ntpath
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from typing import Any, NamedTuple, Optional

from kiro_crew.name_grant_tables import _COMSPEC_SCRIPT_EXTENSIONS
from kiro_crew.platform_compat import (
    IS_LINUX,
    IS_WINDOWS,
    get_process_start_id,
    pinned_descendants,
    read_proc_stat,
    signal_pid_pinned,
    terminate_pids_pinned,
    trusted_system_bin,
)
from kiro_crew.sandbox import (
    cgroup_scope_argv,
    launch_refused_pipe,
    published_config_files,
    refused_by_config_save,
    run_limited,
    scrub_agent_denied_env,
    without_python_env,
    wrap_argv,
)
from kiro_crew.shell_quoting import WindowsCommandLine, windows_batch_command_line
from kiro_crew.subprocess_utf8 import UTF8_TEXT

logger = logging.getLogger(__name__)

# Indirection so tests can patch out the destroy disable→wait→delete polling sleep.
_sleep = time.sleep
_DESTROY_WAIT_POLLS = 80
_DESTROY_WAIT_INTERVAL = 15

BUCKET_PREFIX = "kirocrew-web-"
TAG_MANAGED = "kirocrew:managed"
TAG_SITE = "kirocrew:site"
DEFAULT_REGION = "us-west-2"
_BUCKET_RAND_BYTES = 6  # -> 12 hex chars

# AccessDenied → the exact IAM statement Sid the user must add (design §12 / Q3).
# Maps an aws action prefix to a human hint pointing at the policy Sid.
_ACTION_STATEMENT_HINTS: dict[str, str] = {
    "s3:CreateBucket": "S3BucketLevel",
    "s3:PutBucketPublicAccessBlock": "S3BucketLevel",
    "s3:PutEncryptionConfiguration": "S3BucketLevel",
    "s3:PutBucketOwnershipControls": "S3BucketLevel",
    "s3:PutBucketPolicy": "S3BucketLevel",
    "s3:GetBucketPolicy": "S3BucketLevel",
    "s3:PutBucketTagging": "S3BucketLevel",
    "s3:PutObject": "S3ObjectLevel",
    "s3:DeleteObject": "S3ObjectLevel",
    "s3:ListBucket": "S3BucketLevel",
    "cloudfront:CreateDistribution": "CloudFrontCreateList",
    "cloudfront:CreateDistributionWithTags": "CloudFrontCreateList",
    "cloudfront:CreateOriginAccessControl": "CloudFrontCreateList",
    "cloudfront:CreateInvalidation": "CloudFrontManageTagged",
    "cloudfront:GetDistribution": "CloudFrontManageTagged",
    "cloudfront:GetDistributionConfig": "CloudFrontManageTagged",
    "cloudfront:UpdateDistribution": "CloudFrontManageTagged",
    "cloudfront:DeleteDistribution": "CloudFrontManageTagged",
    "cloudfront:GetOriginAccessControl": "CloudFrontManageTagged",
    "cloudfront:DeleteOriginAccessControl": "CloudFrontManageTagged",
    "cloudfront:ListOriginAccessControls": "CloudFrontCreateList",
    "s3:DeleteBucket": "S3BucketLevel",
    "cloudfront:TagResource": "CloudFrontCreateList",
    "tag:GetResources": "DiscoveryAndIdentity",
    "sts:GetCallerIdentity": "DiscoveryAndIdentity",
}


class AWSError(Exception):
    """An ``aws`` CLI call failed. Carries a remediation hint when AccessDenied."""

    def __init__(self, message: str, *, missing_statement: Optional[str] = None) -> None:
        super().__init__(message)
        self.missing_statement = missing_statement


def random_bucket_name() -> str:
    """Opaque, collision-resistant physical bucket name. No account id (§5/Q2)."""
    return f"{BUCKET_PREFIX}{secrets.token_hex(_BUCKET_RAND_BYTES)}"


# Well-known AWS CLI install dirs, searched (after the inherited PATH) when
# resolving the binary absolutely. A Finder/Dock-launched macOS gateway inherits
# the minimal launchd PATH (``/usr/bin:/bin:/usr/sbin:/sbin``), which contains
# neither Homebrew nor the official-pkg symlink dir — so a bare ``"aws"`` fails
# ``execvp`` inside ``sandbox-exec`` with "No such file or directory", which is
# exactly why the Artifact Deploy "Verify" step failed for Homebrew users until
# the gateway was relaunched from a shell that carried the full PATH. The SSM
# session-manager-plugin installs into these same dirs, so it is resolved and
# spawn-searched through them too. A relative entry is a Windows folder under
# ``%ProgramFiles%``: see :func:`_aws_bin_dirs`.
_AWS_BIN_DIRS = (
    "/opt/homebrew/bin",  # Apple Silicon Homebrew
    "/usr/local/bin",     # Intel Homebrew + official AWS CLI v2 pkg symlink
    # The plugin's and the CLI v2's Windows installers add these to the registry
    # PATH only, which a running gateway never re-reads.
    os.path.join("Amazon", "SessionManagerPlugin", "bin"),
    os.path.join("Amazon", "AWSCLIV2"),
)
# The tools in those dirs that a child runs by name: ``aws ssm start-session``
# runs the plugin, and an ssh ``ProxyCommand`` can run either.
_AWS_BIN_DIR_TOOLS = ("session-manager-plugin", "aws")


def _aws_bin_dirs() -> tuple[str, ...]:
    """:data:`_AWS_BIN_DIRS` for this platform.

    Elsewhere only the POSIX dirs. On Windows the drive-less POSIX dirs are left
    out: there ``/usr/local/bin`` resolves against the current drive, to a folder no
    AWS installer uses. A relative dir is read under ``%ProgramFiles%`` and skipped
    while that is unset or relative; a hit there still passes the provenance check.
    """
    if sys.platform != "win32":
        return tuple(d for d in _AWS_BIN_DIRS if d.startswith("/"))
    program_files = os.environ.get("ProgramFiles", "")
    dirs = (os.path.join(program_files, d) for d in _AWS_BIN_DIRS if not d.startswith("/"))
    return tuple(d for d in dirs if os.path.isabs(d))


# ``(name, directory)`` pairs in :func:`_aws_bin_dirs` whose candidate the
# provenance chokepoint most recently REFUSED. Keyed by the pair, not the dir
# alone, because :func:`resolve_aws_tool_bin` is generic over ``name``: ``aws``
# and ``session-manager-plugin`` share one body and one install dir, so a dir can
# hold a refused ``session-manager-plugin`` next to an accepted ``aws``. A
# dir-only key would let the accepted ``aws`` clear the plugin's refusal and
# re-expose the plugin to the credential-bearing child's by-name PATH lookup.
# Written only by :func:`resolve_aws_tool_bin` (which re-runs the real validation
# on every call and clears a pair the moment that name passes in that dir again,
# so a fixed install is picked up without a gateway restart) and read only by
# :func:`aws_spawn_env`, which drops a dir refused for ANY name — see that
# function's fail-closed rule. Keeping it here is what lets ``aws_spawn_env`` stay
# filesystem-free and event-loop safe.
_REFUSED_AWS_BIN_DIRS: set[tuple[str, str]] = set()

# Fallback directories whose complete provenance chain passed during a resolver
# walk in this process, paired with the canonical path safe to publish to a
# child. The spawn-env builder reads one immutable snapshot, which keeps it
# filesystem-free while making an unchecked directory ineligible for PATH.
_TRUSTED_AWS_BIN_DIRS: tuple[tuple[str, str], ...] = ()
_WARNED_AWS_BIN_DIR_REFUSALS: set[tuple[str, str]] = set()
# ``(name, directory, path, reason)`` refusals recorded and logged; a pair's keys are
# dropped when that pair passes or its tool is gone, so a re-broken install logs again.
_WARNED_AWS_TOOL_REFUSALS: set[tuple[str, str, str, str]] = set()
_AWS_BIN_DIR_TRUST_LOCK = threading.Lock()


def _refresh_aws_bin_dir_trust() -> None:
    """Serialize fallback checks and publish their canonical paths atomically."""
    from kiro_crew.github_runner import validate_provider_directory

    global _TRUSTED_AWS_BIN_DIRS
    with _AWS_BIN_DIR_TRUST_LOCK:
        trusted: list[tuple[str, str]] = []
        for directory in _aws_bin_dirs():
            if not directory:
                continue
            try:
                os.lstat(directory)
            except FileNotFoundError:
                logger.debug("AWS tooling directory is absent: %s", directory)
                continue
            except OSError:
                pass
            try:
                canonical = validate_provider_directory(directory)
            except ValueError as exc:
                try:
                    os.lstat(directory)
                except FileNotFoundError:
                    logger.debug("AWS tooling directory disappeared: %s", directory)
                    continue
                except OSError:
                    pass
                reason = str(exc)
                warning_key = (directory, reason)
                if warning_key in _WARNED_AWS_BIN_DIR_REFUSALS:
                    continue
                _WARNED_AWS_BIN_DIR_REFUSALS.add(warning_key)
                logger.warning(
                    "not appending AWS tooling directory %s to child PATH: %s",
                    directory,
                    reason,
                )
                continue
            trusted.append((directory, canonical))
        _TRUSTED_AWS_BIN_DIRS = tuple(trusted)


def resolve_aws_tool_bin(name: str) -> str:
    """Resolve an AWS-tooling binary to an absolute path, or the bare ``name``.

    Searches the inherited ``PATH`` first, then the well-known install dirs in
    :data:`_AWS_BIN_DIRS`, so the desktop-app gateway resolves the tool no matter
    how it was launched (Finder/Dock give a minimal PATH; a terminal launch does
    not). Falling back to the bare ``name`` preserves the prior behaviour — and
    its "not found" error — when the tool genuinely is not installed anywhere.

    Public and generic over ``name`` because ``aws`` is not the only AWS binary
    the gateway has to find in those dirs: ``session-manager-plugin`` installs
    into exactly the same ones (AWS's macOS ``.pkg`` symlinks it into
    ``/usr/local/bin``, the Homebrew cask into the brew prefix), and its probe hit
    the identical minimal-PATH gap. Both callers therefore share this one
    body rather than each re-deriving the dirs and the provenance rule.

    A hit found only through the fallback dirs (i.e. NOT reachable via the
    inherited ``PATH``, which the pre-existing bare-argv behaviour already
    trusted) is additionally routed through
    :func:`kiro_crew.github_runner.validate_provider_executable` — the repo's
    executable-provenance chokepoint — so an agent- or third-party-planted shim
    in a user-writable install dir is refused rather than executed inside the
    credential-bearing sandbox.

    A refusal ends that DIR, not the search: the remaining dirs are tried in
    order and only an exhausted list falls back to the bare name, preserving the
    prior not-found/execvp error rather than inventing a new failure mode.
    Refusing-and-stopping made one unrelated install shadow a legitimate one and
    took the whole feature down with it: on a macOS host where Homebrew is
    managed by a *second* unprivileged account (Workbrew installs as
    ``workbrew``), ``/opt/homebrew/bin/aws`` is owned by another user and is
    correctly refused — but it also sorts first, so the root-owned official-pkg
    ``/usr/local/bin/aws`` was never reached and every SSM tunnel died at gateway
    start with ``[Errno 2] No such file or directory: 'aws'``. Installing the
    official pkg, the documented remedy, could not fix it. The refused
    ``(name, dir)`` is recorded in :data:`_REFUSED_AWS_BIN_DIRS` so
    :func:`aws_spawn_env` keeps that dir off the child's ``PATH`` while any name
    there is refused; the pair is cleared when that name passes in that dir, so
    repairing the install needs no restart.
    """
    return resolve_aws_tool_bin_with_refusals(name)[0]


class AwsToolRefusal(NamedTuple):
    """One install-dir candidate the provenance check refused, and why."""

    path: str
    reason: str


def resolve_aws_tool_bin_with_refusals(
    name: str, path: str | None = None
) -> tuple[str, tuple[AwsToolRefusal, ...]]:
    """:func:`resolve_aws_tool_bin`, plus the candidates THIS walk refused.

    Same search, same validation and same :data:`_REFUSED_AWS_BIN_DIRS` updates;
    the second element only reports what the walk already decided, so a caller
    that has to explain a bare-name result can tell "nothing installed" from
    "installed but refused" and name the refusal reason. The refusals come from
    this call alone, never from the shared set, so a candidate removed since an
    earlier walk is not reported. ``path`` stands in for this process's PATH.
    """
    refusals: list[AwsToolRefusal] = []
    _refresh_aws_bin_dir_trust()
    env_path = os.environ.get("PATH", "") if path is None else path
    found = shutil.which(name, path=env_path) if env_path else None
    if found:
        # Same trust class as the pre-existing behaviour: execvp against the
        # inherited PATH already executed exactly this binary.
        return found, ()
    for directory in _aws_bin_dirs():
        if not directory:
            continue
        found = shutil.which(name, path=directory)
        if not found:
            continue
        with _AWS_BIN_DIR_TRUST_LOCK:
            resolved, refusal = _validate_tool_in_dir(name, directory, found)
        if refusal is not None:
            refusals.append(refusal)
            continue
        if resolved is None:
            continue
        return resolved, tuple(refusals)
    return name, tuple(refusals)


def _validate_tool_in_dir(
    name: str, directory: str, found: str
) -> tuple[str | None, AwsToolRefusal | None]:
    """Run the provenance check on ``found`` and record the verdict for ``(name, directory)``.

    The caller holds :data:`_AWS_BIN_DIR_TRUST_LOCK`; nothing here takes it.
    Returns ``(resolved_path, None)`` when the provenance chokepoint accepts
    ``found`` and ``(None, refusal)`` when it refuses it. Either way it updates
    :data:`_REFUSED_AWS_BIN_DIRS` for this ``(name, directory)`` and logs each
    refusal once. Keyed by name too: a sibling name passing in this dir must not
    clear THIS name's refusal.
    """
    from kiro_crew.github_runner import validate_provider_executable

    try:
        resolved = validate_provider_executable(found)
    except ValueError as exc:
        # This (name, dir) is out — for the argv head AND for the child's PATH.
        refusal = AwsToolRefusal(found, str(exc))
        _REFUSED_AWS_BIN_DIRS.add((name, directory))
        warning_key = (name, directory, found, refusal.reason)
        if warning_key not in _WARNED_AWS_TOOL_REFUSALS:
            # One key per pair, so a refusal read back names this file and reason.
            # The pair stays in the refused set throughout: an unlocked
            # tool_spawn_env read must never see it missing.
            _drop_aws_tool_warnings(name, directory)
            _WARNED_AWS_TOOL_REFUSALS.add(warning_key)
            logger.warning(
                "refusing %s at %s: failed provenance validation; trying the remaining "
                "install dirs",
                name,
                found,
            )
        return None, refusal
    _clear_aws_tool_refusal(name, directory)
    return resolved, None


def _clear_aws_tool_refusal(name: str, directory: str) -> None:
    """Forget the refusal of ``(name, directory)``; the caller holds the trust lock.

    Only for a tool that passed or is gone.
    """
    _REFUSED_AWS_BIN_DIRS.discard((name, directory))
    _drop_aws_tool_warnings(name, directory)


def _drop_aws_tool_warnings(name: str, directory: str) -> None:
    """Drop the recorded warnings of ``(name, directory)``; the caller holds the trust lock."""
    _WARNED_AWS_TOOL_REFUSALS.difference_update(
        {key for key in _WARNED_AWS_TOOL_REFUSALS if key[:2] == (name, directory)}
    )


def refused_aws_tool(name: str) -> AwsToolRefusal | None:
    """The refusal the last sweep recorded for ``name`` in the earliest dir, or None."""
    with _AWS_BIN_DIR_TRUST_LOCK:
        recorded = {
            directory: AwsToolRefusal(path, reason)
            for tool, directory, path, reason in _WARNED_AWS_TOOL_REFUSALS
            if tool == name
        }
    return next((recorded[d] for d in _aws_bin_dirs() if d in recorded), None)


class AwsToolLeftOff(NamedTuple):
    """An accepted install-dir tool that a child given :func:`tool_spawn_env` cannot find.

    ``path`` is the candidate as found in ``directory`` (a link stays the link),
    ``directory`` the fallback dir it was found in, ``reason`` why that dir is not on
    the child's PATH. ``folder_refused`` is True when the directory check itself refuses
    ``directory``, False when another tool refused in it keeps it off.
    """

    path: str
    directory: str
    reason: str
    folder_refused: bool


def aws_tool_left_off(name: str, path: str | None = None) -> AwsToolLeftOff | None:
    """Why the accepted ``name`` is out of reach of the children that run it by name, or None.

    None when the resolver finds no accepted ``name``, or when a child spawned with
    :func:`tool_spawn_env` finds a ``name`` on its PATH. The directory is the fallback
    dir the resolver walk this call runs accepted the candidate in, not the folder of
    the file a link resolves to. Why it is left off is read from that walk and from
    the refusals earlier walks and sweeps recorded; this runs no
    :func:`refresh_aws_tool_trust` sweep. ``path`` stands in for this process's PATH
    (:func:`path_without_aws_bin_dirs` asks for a gateway started without those dirs).
    Scans the filesystem: call it off the event loop.
    """
    from kiro_crew.github_runner import validate_provider_directory

    resolved, refusals = resolve_aws_tool_bin_with_refusals(name, path)
    if not os.path.isabs(resolved):
        return None
    if shutil.which(name, path=tool_spawn_env(resolved, path).get("PATH", "")):
        return None
    walk_refused = {refusal.path for refusal in refusals}
    with _AWS_BIN_DIR_TRUST_LOCK:
        warned = set(_WARNED_AWS_TOOL_REFUSALS)
        trusted = {original for original, _canonical in _TRUSTED_AWS_BIN_DIRS}
    for directory in _aws_bin_dirs():
        found = shutil.which(name, path=directory) if directory else None
        if not found or found in walk_refused:
            continue
        if directory not in trusted:
            try:
                validate_provider_directory(directory)
            except ValueError as exc:
                return AwsToolLeftOff(found, directory, str(exc), True)
            return None
        for tool, tool_dir, tool_path, tool_reason in sorted(warned):
            if tool_dir == directory and tool != name:
                reason = f"the {tool} at {tool_path} in it was refused: {tool_reason}"
                return AwsToolLeftOff(found, directory, reason, False)
        return None
    return None


def untrusted_aws_bin_dirs() -> frozenset[str]:
    """The :func:`_aws_bin_dirs` a child's ``PATH`` must not carry, as ``normcase(normpath)``.

    A dir is in it unless the last trust check approved it and no tool in it is refused:
    the dirs :func:`tool_spawn_env` leaves off. A ``PATH`` built from another source (the
    owner's login folders, ``cloud/owner_login_path.py``) drops these too, so it cannot put
    back what the check refused. Touches no filesystem.
    """
    refused = {directory for _name, directory in _REFUSED_AWS_BIN_DIRS.copy()}
    trusted = {original for original, _canonical in _TRUSTED_AWS_BIN_DIRS}
    return frozenset(
        os.path.normcase(os.path.normpath(d))
        for d in _aws_bin_dirs()
        if d and (d in refused or d not in trusted)
    )


def path_without_aws_bin_dirs() -> str:
    """This process's PATH without the :func:`_aws_bin_dirs` entries: the PATH of a
    gateway started without them."""
    drop = {os.path.normcase(os.path.normpath(d)) for d in _aws_bin_dirs()}
    entries = os.environ.get("PATH", "").split(os.pathsep)
    kept = (e for e in entries if not e or os.path.normcase(os.path.normpath(e)) not in drop)
    return os.pathsep.join(kept)


def refresh_aws_tool_trust() -> None:
    """Validate every tool in :data:`_AWS_BIN_DIR_TOOLS` in every fallback dir.

    Run it before :func:`tool_spawn_env` for a child that runs those tools by name, so
    a refused tool's dir stays off its PATH and a repaired one is back without a
    restart. Scans the filesystem: call it off the event loop.

    Unlike :func:`resolve_aws_tool_bin_with_refusals`, which resolves one argv head
    and stops at the first dir that passes, this does not stop early: it records a
    refusal for EVERY tool refused in EVERY dir, so :func:`tool_spawn_env` keeps a
    dir off the child's PATH when any tool there is refused. Without the full
    sweep, a refused tool in a later dir could ride onto the child's PATH behind an
    accepted tool in an earlier one, where a ProxyCommand would run it by name.
    """
    _refresh_aws_bin_dir_trust()
    # The whole sweep holds the lock, so an overlapping sweep waits and its later
    # verdict is the one that stays.
    with _AWS_BIN_DIR_TRUST_LOCK:
        for directory in _aws_bin_dirs():
            if not directory:
                continue
            for name in _AWS_BIN_DIR_TOOLS:
                found = shutil.which(name, path=directory)
                if not found:
                    # A removed tool clears its refusal, so its dir is eligible for PATH again.
                    _clear_aws_tool_refusal(name, directory)
                    continue
                _validate_tool_in_dir(name, directory, found)


def resolve_aws_bin() -> str:
    """Resolve ``aws`` to an absolute path, falling back to the bare name.

    Public: this is the repo's single ``aws``-CLI resolution chokepoint, reused
    by every sibling spawn site (``cloud.aws``, ``cloud.ssm``, ``voice_reply``,
    ``dashboard.chat_voice``, the artifact-deploy skill scripts) so each one
    survives a GUI-launched gateway's minimal PATH the same way. See
    :func:`resolve_aws_tool_bin` for the search order and the provenance rule.
    """
    return resolve_aws_tool_bin("aws")


def is_aws_cli_v1(version_output: str) -> bool:
    """Whether ``aws --version`` output names AWS CLI v1.

    v1 has no ``configure list-profiles`` and refuses it on every call, so a
    caller that lists profiles reports v1 as its own cause: it is not a failure
    a retry can clear.
    """
    return version_output.lstrip().startswith("aws-cli/1.")


def aws_spawn_env(aws_bin: str) -> dict[str, str]:
    """The ``env=`` for an ``aws`` child: :func:`tool_spawn_env` of its head.

    ``aws_bin`` is the argv head the caller is about to spawn — the return value of
    :func:`resolve_aws_bin` for that same spawn. Kept as the name every ``aws``
    spawn site already imports; the widening and its fail-closed rule live in
    :func:`tool_spawn_env`, shared with the ssh children that run a user's
    ``ProxyCommand``, so the two cannot drift.
    """
    return tool_spawn_env(aws_bin)


def tool_spawn_env(argv_head: str, path: str | None = None) -> dict[str, str]:
    """This process's env with trusted :data:`_AWS_BIN_DIRS` appended to ``PATH``.

    ``path``, when given, stands in for this process's ``PATH``, for a caller asking
    what a child of a process with that ``PATH`` would get.

    ``argv_head`` is the argv head the caller is about to spawn, already resolved
    by the caller (:func:`resolve_aws_bin` for ``aws``,
    ``instances.token_mint.resolve_ssh_bin`` for ``ssh``). It is required, not
    optional: see the fail-closed rule below, which cannot be enforced without it.

    Resolving our own argv head absolutely is not sufficient for ``aws ssm
    start-session``: the CLI locates ``session-manager-plugin`` itself, by name,
    against the CHILD's inherited ``PATH`` at exec time. A GUI-launched gateway
    hands the child the minimal launchd ``PATH``, so the tunnel dies inside a
    correctly-resolved ``aws`` — the resolver cannot reach that lookup, only the
    child's environment can. Passing this as ``env=`` is therefore the
    other half of the same fix, not a duplicate of it.

    ``ssh`` has the identical gap one level further out. A tunnel, token mint or
    probe to a host whose ``~/.ssh/config`` routes through a ``ProxyCommand``
    runs that command under the ssh child's ``PATH``, and the proxies in real use
    (an SSM connect helper, ``aws ssm start-session``) look ``session-manager-plugin``
    or ``aws`` up by name — so under a GUI-launched gateway ``ssh`` exited 255
    with "session-manager-plugin is not installed" while the plugin sat in
    ``/usr/local/bin``. Those children get this same env, under this same rule.

    APPENDED, never prepended: the inherited ``PATH`` keeps first claim on every
    name, so this can only make an otherwise-unresolvable lookup succeed and can
    never re-point one the child already resolved. That is the whole trust
    argument for widening a credential-bearing child's ``PATH`` at all, and it is
    also why this is not :func:`kiro_crew.env.augmented_path`, which PREPENDS a
    broader set (``~/.local/bin``, npm/mise/volta shims) — the right search space
    for finding an MCP launcher, too wide and wrongly-ordered ahead of ``/usr/bin``
    for a child holding AWS credentials and a live tunnel to the user's box.

    **A non-absolute ``argv_head`` returns the env UNWIDENED.** This is the one case
    where "can only make an unresolvable lookup succeed" is not a safety argument
    but the hazard itself: :func:`resolve_aws_tool_bin` falls back to the bare name
    precisely when every install dir either held nothing or held a candidate
    ``validate_provider_executable`` REFUSED, and that refusal is enforced only
    by the bare name failing ``execvp`` against a ``PATH`` those dirs are absent
    from. Widening the child's ``PATH`` would put the refused binary back on it and
    hand it AWS credentials — converting a fail-closed rejection into an execution.
    So the widening is offered only to a head that was already resolved
    absolutely, where ``execvp`` performs no ``PATH`` search at all and the dirs
    can affect nothing but the CLI's own onward lookups.
    ``ssh`` meets the rule the same way from the other side: its resolver
    searches only the inherited ``PATH`` (the trust class the bare ``"ssh"`` argv
    already had), so a bare head means no ``ssh`` there, and widening would hand
    execvp an ``ssh`` found only in these dirs that nothing vetted.

    **Individually refused dirs are dropped even from a widened env.** A resolved
    absolute head does not imply every dir was clean: the resolver walks past a
    refused dir to a later good one, so a Workbrew-owned ``/opt/homebrew/bin``
    coexists with an accepted ``/usr/local/bin``. Appending the refused dir would
    re-expose exactly the shim that was just rejected to the CLI's onward
    ``session-manager-plugin`` lookup, which is the same execution the refusal
    exists to prevent. :data:`_REFUSED_AWS_BIN_DIRS` carries that decision here as
    ``(name, dir)`` pairs; a dir is dropped while ANY name in it is refused, so an
    accepted ``aws`` cannot re-admit a dir whose ``session-manager-plugin`` was
    refused. This stays a set lookup and touches no filesystem.

    **Only directory chains approved by a resolver walk are appended.** Each
    resolver call checks every fallback directory, even when the requested tool
    resolves from the inherited ``PATH``. A missing, uncheckable, or rejected
    directory is absent from :data:`_TRUSTED_AWS_BIN_DIRS`. Each approved entry
    pairs its configured spelling with the canonical path published to the
    child, so retargeting a checked link cannot redirect the child's lookup.

    Dirs already on ``PATH`` under either their configured or canonical spelling,
    a trailing separator included, are not repeated, so a terminal-launched
    gateway gets a byte-identical env and the fix is inert outside the
    minimal-PATH case it exists for.

    Unlike the resolvers above this touches no filesystem — it is a dict copy and
    a string join over ``os.environ`` — so it is safe to call directly on the
    gateway event loop, where a PATH scan would not be.
    """
    env = dict(os.environ)
    if path is not None:
        env["PATH"] = path
    if not os.path.isabs(argv_head):
        # Unresolved head: the bare name IS the provenance refusal. Leave PATH
        # alone so it keeps failing execvp, as it did before this env existed.
        return env
    current = env.get("PATH", "")
    have = {os.path.normcase(os.path.normpath(p)) for p in current.split(os.pathsep) if p}
    # Copied in one step: resolver walks in worker threads add and discard pairs.
    refused_dirs = {directory for _name, directory in _REFUSED_AWS_BIN_DIRS.copy()}
    extra: list[str] = []
    for original, canonical in _TRUSTED_AWS_BIN_DIRS:
        spellings = {os.path.normcase(os.path.normpath(p)) for p in (original, canonical)}
        if original in refused_dirs or spellings & have:
            continue
        extra.append(canonical)
        have.update(spellings)
    if extra:
        env["PATH"] = os.pathsep.join(([current] if current else []) + extra)
    return env


def _aws(args: list[str], profile: str) -> list[str]:
    """Build an ``aws`` CLI argv with an optional ``--profile`` (never a raw key)."""
    cmd = [resolve_aws_bin()] + list(args)
    if profile:
        cmd += ["--profile", profile]
    return cmd


# ``wsl.exe`` options that take a value, so the arg after one is never the ``--``.
_WSL_VALUE_OPTIONS = frozenset(
    {"-d", "--distribution", "--distribution-id", "-u", "--user", "--cd"}
)
# ``wsl.exe`` options that take none and leave the distro's command to come.
_WSL_FLAG_OPTIONS = frozenset({"--system"})


def wsl_exec_argv(argv: list[str]) -> list[str]:
    """*argv* with a ``wsl.exe`` head's ``--`` as ``-e``, so each argument reaches Linux as given.

    ``wsl.exe -d <distro> -- <command> <args>`` joins what follows ``--`` into one line
    for ``/bin/bash -c``, so an apostrophe stops the start with a syntax error, ``$HOME``
    expands and a backslash is dropped. ``-e`` runs the same argument list with no shell.
    Only a ``--`` that follows the head's own known options, with a command after it, is
    rewritten; any other shape (a bare command, ``--shell-type``, an option this table
    does not name) keeps the argv, as does every other head.
    """
    if ntpath.basename(argv[0].rstrip(". ")).casefold().removesuffix(".exe") != "wsl":
        return argv
    i = 1
    while i < len(argv):
        arg = argv[i]
        if arg == "--":
            if i + 1 < len(argv):
                return [*argv[:i], "-e", *argv[i + 1 :]]
            return argv
        if arg in _WSL_VALUE_OPTIONS:
            i += 2
        elif arg in _WSL_FLAG_OPTIONS:
            i += 1
        else:
            return argv
    return argv


def aws_spawn_command(sandboxed: list[str]) -> list[str] | WindowsCommandLine:
    """*sandboxed* as the spawn takes it: for a Windows batch-file head, one cmd.exe line.

    AWS CLI v1 installs ``aws.cmd``, and CreateProcess runs a ``.cmd`` or ``.bat``
    through ``cmd.exe``, which parses the command line again. Such a head gets the line
    :func:`~kiro_crew.shell_quoting.windows_batch_command_line` writes, for the system
    ``cmd.exe``, so each argument reaches the CLI as given. A ``wsl.exe`` head gets the
    argv :func:`wsl_exec_argv` writes. Every other head, every other platform, and a host
    with no system ``cmd.exe`` keep the argv.
    """
    # Windows drops trailing dots and spaces from a file name, so "x.cmd." runs as x.cmd.
    head = sandboxed[0].rstrip(". ")
    if IS_WINDOWS and os.path.splitext(head)[1].lower() in _COMSPEC_SCRIPT_EXTENSIONS:
        cmd_exe = trusted_system_bin("cmd")
        if cmd_exe:
            return windows_batch_command_line(cmd_exe, sandboxed)
    if IS_WINDOWS:
        return wsl_exec_argv(sandboxed)
    return sandboxed


def end_timed_out_aws(proc: subprocess.Popen[Any]) -> None:
    """End a timed-out ``aws`` call on POSIX: on Linux what runs under *proc* first, then *proc*.

    The Linux sandbox launcher forks the CLI and only waits for it, so killing *proc*
    alone leaves the CLI running. The launcher goes last because it collects the CLI:
    once it is gone, a container whose first process collects no orphans keeps the CLI
    as a zombie, which the grace of ``terminate_pids_pinned`` would wait out.
    """
    try:
        if IS_LINUX:
            with contextlib.suppress(Exception):  # a failed read must not reach the caller
                start_id = get_process_start_id(proc.pid) or ""
                tree = pinned_descendants(proc.pid)
                # No child yet: stopped, the launcher cannot fork the CLI behind the next look.
                if (
                    not tree
                    and proc.poll() is None
                    and signal_pid_pinned(proc.pid, start_id, signal.SIGSTOP)
                ):
                    for _ in range(20):  # about 100 ms: a slow read delays the stop
                        stat = read_proc_stat(proc.pid)
                        if stat is None or stat.state in ("T", "Z"):  # stands, or has exited
                            break
                        time.sleep(0.005)
                    tree = pinned_descendants(proc.pid)
                    if tree:  # it has to run to collect the CLI
                        signal_pid_pinned(proc.pid, start_id, signal.SIGCONT)
                # A ``proc_sink`` holder polls too. Uncollected now, the pid was ours at each look.
                if tree and proc.poll() is None:
                    # A helper that stays a zombie costs the whole 3 s grace. Accepted: it only
                    # delays an answer that is late already, and nothing is left running.
                    terminate_pids_pinned(list(reversed(tree)))
    finally:
        proc.kill()


def run_aws(
    args: list[str],
    profile: str,
    timeout: int = 30,
    *,
    extra_visible_dirs: tuple[str, ...] = (),
    extra_private_dirs: tuple[str, ...] = (),
    stdin_fd: int | None = None,
) -> tuple[int, str, str]:
    """Run an ``aws`` CLI command. Returns (returncode, stdout, stderr).

    Single subprocess chokepoint — unit tests monkeypatch this. Credentials are
    resolved by the CLI's own provider chain; KiroCrew passes only the profile name.

    Since deploy-web is LLM-triggerable (chat-native skill), the invocation is
    routed through the same OS-level sandbox (:func:`wrap_argv`) as every other
    agent-triggerable subprocess. ``mode="standard"`` is used because the AWS CLI
    must read ``~/.aws`` to resolve credentials; the argv is fixed (no
    user-controlled command structure — only ``--profile`` and validated args are
    appended, and a batch-file head gets the ``cmd.exe`` line
    :func:`aws_spawn_command` quotes), so ``standard`` is the correct tier (same as
    app subprocesses).

    ``extra_visible_dirs`` re-exposes an agent-hidden tree to THIS spawn alone: a
    transfer that must land in a directory every agent sandbox masks (so a
    same-UID agent cannot swap the destination for a link) still needs the CLI
    itself to see that directory. Naming it here lifts the mask for the one
    fixed-argv child, never for the agent. ``extra_private_dirs`` is the narrower
    form for a child whose argv another party builds: each directory is re-exposed
    as a window inside the masked tree, and the tree's mask and every sibling stay
    hidden (``sandbox.wrap_argv``).

    ``stdin_fd`` becomes the child's standard input, which is how a caller uploads
    a file it has already opened and checked rather than a name the child would
    resolve again: it pairs with ``--body /dev/stdin``, so the bytes the CLI sends
    come from THAT descriptor and no path is resolved at all. The descriptor stays
    the caller's to close. Omitted, ``stdin`` is ``DEVNULL`` -- closed, not
    inherited -- so the CLI and any ``credential_process`` it spawns get no
    inherited handle, and the dedicated descriptor is the only way a body reaches
    the child.

    On Linux a call whose launch another process's config save refused under the
    sandbox pin (``kirocrew config set`` in a terminal) runs once more, with its own
    pass and pin. Nothing ran in the refused one. A second refusal, or a launch a
    signal ended, is the answer.
    """
    argv = _aws(args, profile)
    proc, refused = _run_aws_once(argv, timeout, extra_visible_dirs, extra_private_dirs, stdin_fd)
    if refused:
        logger.info(
            "aws call's launch was refused by a save of a file its sandbox pins; "
            "running it once more"
        )
        proc, _ = _run_aws_once(argv, timeout, extra_visible_dirs, extra_private_dirs, stdin_fd)
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _run_aws_once(
    argv: list[str],
    timeout: int,
    extra_visible_dirs: tuple[str, ...],
    extra_private_dirs: tuple[str, ...],
    stdin_fd: int | None,
) -> tuple[subprocess.CompletedProcess[str], bool]:
    """One sandboxed run of *argv* for :func:`run_aws`, and whether to run it again.

    The flag is ``sandbox.refused_by_config_save``'s answer for a launch that exited
    above 0: one a signal ended is never run again.
    """
    seen = published_config_files()
    sandboxed, cleanup = wrap_argv(
        argv,
        mode="standard",
        extra_visible_dirs=extra_visible_dirs,
        extra_private_dirs=extra_private_dirs,
    )
    sandboxed = cgroup_scope_argv(sandboxed)  # cgroup DoS ceiling
    # stdin is CLOSED by default rather than inherited. The CLI resolves credentials
    # through its own provider chain, which can spawn a ``credential_process`` child;
    # that child would inherit whatever this process's stdin happens to be, so an
    # inherited handle is a path for one subprocess's input to reach another. A body
    # upload passes its OWN descriptor here (paired with ``--body /dev/stdin``); every
    # other call gets ``DEVNULL``, so no inherited handle is exposed to the CLI or to
    # anything it spawns.
    stdin_arg: Any = subprocess.DEVNULL if stdin_fd is None else stdin_fd
    # The standard tier's launcher keeps the gateway-owned credentials: drop them here.
    env = scrub_agent_denied_env(without_python_env(aws_spawn_env(argv[0])))
    mark: int | None = None
    fds: tuple[int, ...] = ()
    try:
        mark, fds = launch_refused_pipe(env, cleanup)
        proc = run_limited(  # noqa: S603 — fixed argv, sandbox-wrapped (aws_spawn_command)
            aws_spawn_command(sandboxed),
            capture_output=True,
            # The CLI writes UTF-8 because it inherits the PYTHONUTF8=1 that
            # ensure_utf8_console publishes, which aws-cli v1 and v2 honour.
            # A locale decode would read that as the Windows ANSI code page.
            **UTF8_TEXT,
            timeout=timeout,
            stdin=stdin_arg,
            # The CLI finds a profile's ``credential_process`` helper by NAME on
            # the CHILD's PATH, and a desktop-app gateway hands the child the
            # minimal launchd PATH. ``run_limited`` forwards this ``env`` untouched
            # and sets no PATH of its own, so the child gets the env
            # ``cloud.aws.run_aws`` builds on too. ``aws_spawn_env`` APPENDS
            # :data:`_AWS_BIN_DIRS`, the dirs the ``aws`` head itself is resolved
            # from, after the inherited PATH; it widens only for an absolute head
            # and drops any provenance-refused dir. So it can make an unresolvable
            # lookup succeed but never re-points one the child already resolves.
            # The CLI, not this module, picks the helper, so the provenance check
            # never sees it. The sandbox still scrubs ``AWS_SECRET*`` and
            # ``AWS_SESSION*`` from this env in every mode. aws-cli v1 is Python:
            # the gateway's PYTHONPATH/PYTHONHOME would make it import the
            # gateway's packages instead.
            env=env,
            pass_fds=fds,
            # Under the Linux launcher a timeout ends the CLI it forked too, as
            # ``cloud.aws.run_aws`` does. With no launcher the child IS the CLI.
            end_on_timeout=end_timed_out_aws if IS_LINUX and cleanup else None,
        )
        refused = proc.returncode > 0 and refused_by_config_save(proc.stderr or "", seen, mark)
    finally:
        for fd in fds:
            os.close(fd)
        if mark is not None:
            os.close(mark)
        if cleanup:
            try:
                os.unlink(cleanup)
            except OSError:
                pass
    return proc, refused


def map_access_denied(stderr: str) -> Optional[str]:
    """If stderr is an AccessDenied, return the IAM statement Sid to add (else None)."""
    if not any(tok in stderr for tok in ("AccessDenied", "not authorized", "UnauthorizedOperation")):
        return None
    for action, sid in _ACTION_STATEMENT_HINTS.items():
        if action in stderr:
            return sid
    return "the deploy-web IAM policy (see §7)"


def _trimmed_stderr(err: str, limit: int = 200) -> str:
    """CLI stderr, REDACTED and then trimmed -- in that order.

    Order is the whole point. Trimming first can cut a credential in half, and a
    half token matches no redaction pattern: the fragment then survives every
    downstream pass (a response body, a SEL audit, a log line) because by the
    time a redactor sees the string, the evidence that it WAS a credential is
    gone. Redacting the full text first means the placeholder is what gets
    trimmed, so the cutoff can only shorten already-safe text.

    Callers may redact again at their own boundary; these passes are idempotent.
    """
    from kiro_crew.security import redact

    text = redact(err.strip())
    return text[:limit]


def _checked(
    args: list[str],
    profile: str,
    *,
    action: str,
    timeout: int = 30,
    extra_visible_dirs: tuple[str, ...] = (),
    stdin_fd: int | None = None,
) -> str:
    """Run an aws call, raising AWSError (with AccessDenied mapping) on failure."""
    # Forwarded only when set: ``run_aws`` is the chokepoint tests monkeypatch,
    # and a call without a visible-dir grant or a body descriptor keeps the exact
    # call shape those stubs were written against.
    extra: dict[str, Any] = {}
    if extra_visible_dirs:
        extra["extra_visible_dirs"] = extra_visible_dirs
    if stdin_fd is not None:
        extra["stdin_fd"] = stdin_fd
    rc, out, err = run_aws(args, profile, timeout=timeout, **extra)
    return checked_output(rc, out, err, action=action)


def checked_output(rc: int, out: str, err: str, *, action: str) -> str:
    """*out* for a zero exit; else :class:`AWSError`, its text redacted and trimmed."""
    if rc != 0:
        # Only attach an IAM-statement remediation hint when the failure is a
        # genuine authorization error. Client-side errors (NoRegion,
        # InvalidArgument, etc.) must NOT be reported as a missing permission.
        sid = map_access_denied(err)
        hint = f" — add `{action}` (policy statement `{sid}`) and re-run" if sid else ""
        raise AWSError(f"{action} failed: {_trimmed_stderr(err)}{hint}", missing_statement=sid)
    return out


# --- discovery (stateless-by-tag) -----------------------------------------

#: CloudFront is global: the tagging API lists distributions only in this region.
_CLOUDFRONT_TAG_REGION = "us-east-1"
_CLOUDFRONT_TAG_ACTION = f"tag:GetResources in {_CLOUDFRONT_TAG_REGION}"
#: The ``warning`` of a read that goes on when the us-east-1 lookup fails.
_UNCHECKED = f"CloudFront distributions in {_CLOUDFRONT_TAG_REGION} could not be checked: {{}}"
_TWINS = "{} distributions serve bucket {}"


def _site_distributions(buckets: dict[str, str], profile: str, region: str) -> dict[str, list[str]]:
    """ARNs by site id of the managed distributions whose origin is a bucket in *buckets*.

    Asks us-east-1, where the tagging API lists distributions; a failed or unreadable reply
    raises. Empty in us-east-1, whose own query already lists them.
    """
    if region == _CLOUDFRONT_TAG_REGION or not buckets:
        return {}
    out = _checked(
        ["resourcegroupstaggingapi", "get-resources", "--tag-filters", f"Key={TAG_MANAGED},Values=true",
         "--resource-type-filters", "cloudfront:distribution",
         "--region", _CLOUDFRONT_TAG_REGION, "--output", "json"],
        profile, action=_CLOUDFRONT_TAG_ACTION,
    )
    found: dict[str, list[str]] = {}
    try:
        for mapping in json.loads(out or "{}").get("ResourceTagMappingList", []):
            arn = mapping.get("ResourceARN", "")
            sid = {t["Key"]: t["Value"] for t in mapping.get("Tags", [])}.get(TAG_SITE, "")
            if ":distribution/" in arn and sid in buckets and _serves(arn, buckets[sid], profile):
                found.setdefault(sid, []).append(arn)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise AWSError(f"CloudFront lookup in {_CLOUDFRONT_TAG_REGION} failed: unreadable reply") from exc
    return found


def _serves(arn: str, bucket: str, profile: str) -> bool:
    """Whether the distribution *arn* exists and has *bucket* as an origin."""
    rc, reply, err = run_aws(["cloudfront", "get-distribution", "--id", arn.rsplit("/", 1)[-1],
                              "--output", "json"], profile, timeout=30)
    if rc and "NoSuchDistribution" in err:
        return False  # deleted since it was listed
    reply = checked_output(rc, reply, err, action="cloudfront:GetDistribution")
    origins = json.loads(reply)["Distribution"]["DistributionConfig"]["Origins"]["Items"]
    return any(re.fullmatch(rf"{re.escape(bucket)}\.s3(\.[a-z]{{2}}(-[a-z]+)+-\d+)?\.amazonaws\.com", o["DomainName"]) for o in origins)


def _authorized_distribution(bucket: str, site_id: str, profile: str) -> str:
    """ARN of the live distribution of *bucket* tagged for *site_id* that its policy lets read it."""
    rc, out, err = run_aws(["s3api", "get-bucket-policy", "--bucket", bucket, "--output", "json"], profile)
    if rc and "NoSuchBucketPolicy" in err:
        return ""
    out = checked_output(rc, out, err, action="s3:GetBucketPolicy")
    try:
        statements = json.loads(json.loads(out)["Policy"])["Statement"]
        arns = [st["Condition"]["StringEquals"]["AWS:SourceArn"]
                for st in statements if st.get("Sid") == "AllowCloudFrontOAC"]
        for arn in (a for a in arns if _serves(a, bucket, profile)):
            out = _checked(["cloudfront", "list-tags-for-resource", "--resource", arn, "--output", "json"],
                           profile, action="cloudfront:ListTagsForResource")
            tags = {t["Key"]: t["Value"] for t in json.loads(out)["Tags"]["Items"]}
            if tags.get(TAG_MANAGED) == "true" and tags.get(TAG_SITE) == site_id:
                return arn
        return ""
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise AWSError(f"distribution check for bucket {bucket} failed: unreadable reply") from exc


def find_site_by_tag(site_id: str, profile: str, region: str = DEFAULT_REGION, *,
                     partial_ok: bool = False) -> Optional[dict[str, str]]:
    """Resolve an existing site's bucket + distribution by the kirocrew:site tag.

    Discovery is a TRUST decision — deploy syncs with --delete, recall
    empties, destroy deletes whatever this returns. Three hardenings:
    (1) require BOTH kirocrew:site=<id> AND kirocrew:managed=true (filters
    are ANDed by get-resources), so an unrelated bucket that merely carries
    a colliding site tag is never selected; (2) the bucket must match the
    managed naming scheme (kirocrew-web-*); (3) multiple matching buckets or
    distributions are ambiguous — fail loud instead of last-match-wins,
    which could pair an arbitrary bucket with an unrelated distribution.
    Outside us-east-1 the distribution comes from :func:`_site_distributions`; with *partial_ok*
    (recall) a failed or ambiguous pairing gives the regional result and a ``warning``.

    Returns {"bucket": ..., "distribution_id": ..., "distribution_arn": ...} or None.
    """
    out = _checked(
        [
            "resourcegroupstaggingapi", "get-resources",
            "--tag-filters", f"Key={TAG_SITE},Values={site_id}",
            f"Key={TAG_MANAGED},Values=true",
            "--region", region or DEFAULT_REGION,
            "--output", "json",
        ],
        profile,
        action="tag:GetResources",
    )
    try:
        data = json.loads(out or "{}")
    except json.JSONDecodeError:
        return None
    buckets: list[str] = []
    dists: list[str] = []
    for mapping in data.get("ResourceTagMappingList", []):
        arn = mapping.get("ResourceARN", "")
        if arn.startswith("arn:aws:s3:::"):
            candidate = arn.split(":::", 1)[1]
            if not candidate.startswith(BUCKET_PREFIX):
                # tagged but not ours by naming scheme — never trust it with
                # destructive sync/empty/delete operations
                continue
            buckets.append(candidate)
        elif ":distribution/" in arn:
            dists.append(arn)
    warning = ""
    if len(buckets) == 1 and not dists:
        try:
            dists = _site_distributions({site_id: buckets[0]}, profile, region or DEFAULT_REGION).get(site_id, [])
            # The tag index can lag a new distribution: add the one the bucket policy authorizes.
            dists = list(dict.fromkeys(dists + [a for a in [_authorized_distribution(buckets[0], site_id, profile)] if a]))
        except AWSError as exc:
            if not partial_ok:
                raise
            warning = _UNCHECKED.format(exc)
        if partial_ok and len(dists) > 1:
            warning, dists = _TWINS.format(len(dists), buckets[0]), []
    if len(buckets) > 1 or len(dists) > 1:
        raise AWSError(
            f"ambiguous tag discovery for site {site_id!r}: "
            f"{len(buckets)} buckets / {len(dists)} distributions carry "
            f"{TAG_SITE}={site_id} + {TAG_MANAGED}=true — refusing to guess "
            f"(destructive operations would target the wrong resource)"
        )
    bucket = buckets[0] if buckets else ""
    dist_arn = dists[0] if dists else ""
    dist_id = dist_arn.rsplit("/", 1)[-1] if dist_arn else ""
    if not bucket and not dist_id:
        return None
    site = {"bucket": bucket, "distribution_id": dist_id, "distribution_arn": dist_arn}
    return {**site, "warning": warning} if warning else site


# --- create primitives -----------------------------------------------------

def _harden_bucket(
    bucket: str, profile: str, tagset: str, *, checked: Optional[Callable[..., str]] = None
) -> None:
    """Apply every at-rest control for a deploy bucket. Idempotent puts, so this is
    safe whether the bucket was freshly created or recovered from a partial run.

    Single source of truth on purpose: this ran as two divergent copies before, and
    a control added to one silently did not apply to the deploy path that actually
    runs. ``tagset`` is the only per-caller difference.

    ``checked`` runs each call, :func:`_checked` when omitted. The App Kit seam that
    hardens a bucket an app just created passes its own runner, which records each
    step and stops at the first that fails (``apps/aws_cli_harden.py``).
    """
    run = checked or _checked
    run(
        ["s3api", "put-public-access-block", "--bucket", bucket,
         "--public-access-block-configuration",
         "BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true"],
        profile, action="s3:PutBucketPublicAccessBlock",
    )
    run(
        ["s3api", "put-bucket-ownership-controls", "--bucket", bucket,
         "--ownership-controls", "Rules=[{ObjectOwnership=BucketOwnerEnforced}]"],
        profile, action="s3:PutBucketOwnershipControls",
    )
    run(
        ["s3api", "put-bucket-encryption", "--bucket", bucket,
         "--server-side-encryption-configuration",
         '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}'],
        profile, action="s3:PutEncryptionConfiguration",
    )
    run(
        ["s3api", "put-bucket-tagging", "--bucket", bucket, "--tagging", tagset],
        profile, action="s3:PutBucketTagging",
    )
    # Versioning is NOT enabled here, and neither is a noncurrent-version
    # lifecycle rule, even though the CloudFormation OriginBucket sets both and
    # sync_dir overwrites in place with `s3 sync --delete`.
    #
    # Teardown cannot survive it yet. `empty_bucket` runs `s3 rm --recursive`,
    # which on a versioned bucket only removes CURRENT versions (it writes delete
    # markers), so `delete-bucket` in `destroy()` would fail BucketNotEmpty --
    # after the distribution has already been deleted, leaving a half-destroyed
    # site and an orphaned bucket. The scheduled reaper takes the same path.
    #
    # Turning versioning on therefore requires, together: a version-aware purge
    # (paginated list-object-versions + batched delete-objects covering delete
    # markers) in both destroy() and the reaper, plus s3:DeleteObjectVersion and
    # s3:ListBucketVersions in the generated IAM policy -- which every existing
    # user would have to re-apply. That is its own change, not a rider on this
    # one: an unrecoverable-overwrite window is a smaller problem than a teardown
    # that strands billable infrastructure.
    #
    # No put-bucket-logging either. These buckets set ObjectOwnership
    # BucketOwnerEnforced, which disables the ACL that server access logging
    # relies on, so a log destination has to be granted to
    # logging.s3.amazonaws.com in the target's BUCKET POLICY instead. That grant
    # cannot live in this helper: put_oac_bucket_policy writes a complete policy
    # document after hardening and would overwrite it.


def create_private_bucket(bucket: str, region: str, profile: str) -> None:
    """Create a fully private bucket: BPA on, AES256 SSE, ACLs disabled (§3)."""
    create = ["s3api", "create-bucket", "--bucket", bucket, "--region", region]
    if region != "us-east-1":
        create += ["--create-bucket-configuration", f"LocationConstraint={region}"]
    _checked(create, profile, action="s3:CreateBucket")
    _harden_bucket(bucket, profile, f"TagSet=[{{Key={TAG_MANAGED},Value=true}}]")


def _oac_name_prefix(site_id: str) -> str:
    """Stable OAC-name prefix for a site, capped so the full name (prefix + '-' +
    6 hex) stays within CloudFront's 64-char Name limit. Used by both create and
    the delete-by-prefix cleanup so they always agree."""
    return f"deploy-web-{site_id}"[:57]


def _oac_name(site_id: str) -> str:
    """Unique OAC name ≤ 64 chars: capped prefix + random 6-hex suffix."""
    return f"{_oac_name_prefix(site_id)}-{secrets.token_hex(3)}"


def create_oac(name: str, profile: str) -> str:
    """Create an Origin Access Control (SigningBehavior=always). Returns its Id."""
    config = {
        "Name": name,
        "OriginAccessControlOriginType": "s3",
        "SigningBehavior": "always",
        "SigningProtocol": "sigv4",
    }
    out = _checked(
        ["cloudfront", "create-origin-access-control",
         "--origin-access-control-config", json.dumps(config), "--output", "json"],
        profile, action="cloudfront:CreateOriginAccessControl",
    )
    return json.loads(out)["OriginAccessControl"]["Id"]


def distribution_config(
    bucket: str, region: str, oac_id: str, response_headers_policy_id: str = ""
) -> dict[str, Any]:
    """Build the CloudFront DistributionConfig: S3 REST origin + OAC, HTTPS, index.html.

    ``response_headers_policy_id`` substitutes the managed SecurityHeadersPolicy below.
    A caller serving MUTUALLY UNTRUSTED documents from one distribution needs headers the
    managed policy does not carry, and the policy id is the only place a distribution can
    express them. Omitting it keeps the historical behaviour exactly.
    """
    origin_domain = f"{bucket}.s3.{region}.amazonaws.com"
    origin_id = f"s3-{bucket}"
    return {
        "CallerReference": secrets.token_hex(8),
        "Comment": f"deploy-web {bucket}",
        "Enabled": True,
        "DefaultRootObject": "index.html",
        "Origins": {
            "Quantity": 1,
            "Items": [{
                "Id": origin_id,
                "DomainName": origin_domain,
                "OriginAccessControlId": oac_id,
                "S3OriginConfig": {"OriginAccessIdentity": ""},
            }],
        },
        "DefaultCacheBehavior": {
            "TargetOriginId": origin_id,
            "ViewerProtocolPolicy": "redirect-to-https",
            "Compress": True,
            "CachePolicyId": "658327ea-f89d-4fab-a63d-7e88639e58f6",  # Managed-CachingOptimized
            # AWS-managed SecurityHeadersPolicy: sends Strict-Transport-Security
            # (max-age=31536000; includeSubDomains), X-Content-Type-Options
            # nosniff, X-Frame-Options SAMEORIGIN, and Referrer-Policy on every
            # response — without HSTS a MITM could downgrade the first request
            # (CWE-319). Parity with base-stack.yaml's SecurityHeadersPolicy.
            "ResponseHeadersPolicyId": response_headers_policy_id
            or "67f7725c-6f97-4210-82d7-5512b31e9d03",
        },
    }


def create_distribution(bucket: str, region: str, oac_id: str, site_id: str, profile: str,
                        tags: list[dict[str, str]] | None = None,
                        response_headers_policy_id: str = "") -> dict[str, str]:
    """Create a tagged distribution (tag-on-create, §5). Returns id/arn/domain.

    ``tags`` overrides the tag set written on create. It exists because the tags below
    are the SITE surface's, and a caller needing a different set had no way to get one:
    it had to create with these and then tag/untag afterwards, which is two more calls,
    a window in which the resource is mis-tagged, and a ``cloudfront:UntagResource``
    permission it would otherwise never need. Omitting it keeps the historical behaviour
    exactly, so every existing caller is unaffected.
    """
    payload = {
        "DistributionConfig": distribution_config(
            bucket, region, oac_id, response_headers_policy_id
        ),
        "Tags": {"Items": tags if tags is not None else [
            {"Key": TAG_MANAGED, "Value": "true"},
            {"Key": TAG_SITE, "Value": site_id},
        ]},
    }
    out = _checked(
        ["cloudfront", "create-distribution-with-tags",
         "--distribution-config-with-tags", json.dumps(payload), "--output", "json"],
        profile, action="cloudfront:CreateDistributionWithTags",
    )
    dist = json.loads(out)["Distribution"]
    return {"id": dist["Id"], "arn": dist["ARN"], "domain": dist["DomainName"]}


#: The Sid of :func:`deny_insecure_transport_statement`, so a caller merging it into an
#: existing policy can tell whether it is already there.
DENY_INSECURE_TRANSPORT_SID = "KiroCrewDenyInsecureTransport"


def deny_insecure_transport_statement(bucket: str, partition: str = "aws") -> dict:
    """A bucket-policy statement that refuses every request not sent over TLS."""
    return {
        "Sid": DENY_INSECURE_TRANSPORT_SID,
        "Effect": "Deny",
        "Principal": "*",
        "Action": "s3:*",
        "Resource": [f"arn:{partition}:s3:::{bucket}", f"arn:{partition}:s3:::{bucket}/*"],
        "Condition": {"Bool": {"aws:SecureTransport": "false"}},
    }


def put_oac_bucket_policy(bucket: str, distribution_arn: str, profile: str) -> None:
    """Write the OAC bucket policy pinning AWS:SourceArn — MUST run after create_distribution."""
    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "AllowCloudFrontOAC",
                "Effect": "Allow",
                "Principal": {"Service": "cloudfront.amazonaws.com"},
                "Action": "s3:GetObject",
                "Resource": f"arn:aws:s3:::{bucket}/*",
                "Condition": {"StringEquals": {"AWS:SourceArn": distribution_arn}},
            },
            # The control manifest lives beside the published site
            # content, so without this Deny it is world-readable through the
            # distribution (leaks local username + bucket/distribution/OAC
            # ids). Explicitly deny CloudFront the manifest and quarantine
            # keys — the reaper reads them via the S3 API (IAM role), which
            # this service-principal Deny does not affect.
            {
                "Sid": "DenyCloudFrontControlManifests",
                "Effect": "Deny",
                "Principal": {"Service": "cloudfront.amazonaws.com"},
                "Action": "s3:GetObject",
                "Resource": [
                    f"arn:aws:s3:::{bucket}/*/.kirocrew-deploy.json",
                    f"arn:aws:s3:::{bucket}/_quarantine/*",
                ],
            },
            # TLS only, as base-stack.yaml's DenyInsecureTransport. CloudFront OAC
            # and the deploy's own AWS CLI calls both use HTTPS, so neither is denied.
            deny_insecure_transport_statement(bucket),
        ],
    }
    _checked(
        ["s3api", "put-bucket-policy", "--bucket", bucket, "--policy", json.dumps(policy)],
        profile, action="s3:PutBucketPolicy",
    )


def sync_dir(src_dir: str, bucket: str, profile: str) -> None:
    # --no-follow-symlinks: never upload a symlink's target (defense-in-depth
    # against an in-dir symlink pointing at a sensitive file slipping past the
    # handler's is_sensitive_path guard).
    _checked(["s3", "sync", src_dir, f"s3://{bucket}", "--delete", "--no-follow-symlinks"],
             profile, action="s3:PutObject", timeout=120)


def invalidate(distribution_id: str, profile: str) -> None:
    _checked(["cloudfront", "create-invalidation", "--distribution-id", distribution_id,
              "--paths", "/*"], profile, action="cloudfront:CreateInvalidation")


def distribution_status(distribution_id: str, profile: str) -> tuple[str, str]:
    """Return (status, domain) read live from the distribution (§5 live status)."""
    out = _checked(["cloudfront", "get-distribution", "--id", distribution_id, "--output", "json"],
                   profile, action="cloudfront:GetDistribution")
    dist = json.loads(out)["Distribution"]
    return dist.get("Status", ""), dist.get("DomainName", "")


# --- orchestration ---------------------------------------------------------

def deploy(site_id: str, src_dir: str, profile: str, region: str = DEFAULT_REGION) -> dict[str, Any]:
    """Idempotent deploy of ``src_dir`` to the site ``site_id``. Returns a result dict.

    First deploy: create bucket → OAC → distribution → bucket-policy → sync → invalidate.
    Re-deploy (site exists by tag): reuse bucket+distribution, re-write the bucket
    policy (so an existing site carries the current statements), sync + invalidate.
    """
    region = region or DEFAULT_REGION
    existing = find_site_by_tag(site_id, profile, region)

    if existing and existing.get("bucket") and existing.get("distribution_id"):
        bucket = existing["bucket"]
        dist_id = existing["distribution_id"]
        if existing.get("distribution_arn"):
            put_oac_bucket_policy(bucket, existing["distribution_arn"], profile)
        sync_dir(src_dir, bucket, profile)
        invalidate(dist_id, profile)
        status, domain = distribution_status(dist_id, profile)
        return {"site_id": site_id, "bucket": bucket, "distribution_id": dist_id,
                "url": f"https://{domain}/", "status": status, "reused": True}

    # Partial-deploy recovery (§5): a prior run created + tagged the bucket but
    # failed before the distribution existed. Reuse that bucket rather than
    # allocating a new random one (which would orphan the existing tagged bucket).
    if existing and existing.get("bucket"):
        bucket = existing["bucket"]
    else:
        # First deploy — fresh infra. Retry bucket creation on a global-name 409.
        bucket = ""
        for _ in range(5):
            candidate = random_bucket_name()
            rc, _out, err = run_aws(
                ["s3api", "create-bucket", "--bucket", candidate, "--region", region]
                + ([] if region == "us-east-1"
                   else ["--create-bucket-configuration", f"LocationConstraint={region}"]),
                profile,
            )
            if rc == 0:
                bucket = candidate
                break
            if "BucketAlreadyExists" in err or "BucketAlreadyOwnedByYou" in err:
                continue
            sid = map_access_denied(err)
            raise AWSError(f"s3:CreateBucket failed: {_trimmed_stderr(err)}", missing_statement=sid)
        if not bucket:
            raise AWSError("could not allocate a unique bucket name after retries")

    # Harden the bucket (BPA / ownership / encryption / tag / versioning /
    # lifecycle / access logging) through the one shared helper.
    _harden_bucket(
        bucket, profile,
        f"TagSet=[{{Key={TAG_MANAGED},Value=true}},{{Key={TAG_SITE},Value={site_id}}}]",
    )

    oac_id = create_oac(_oac_name(site_id), profile)
    dist = create_distribution(bucket, region, oac_id, site_id, profile)
    # Ordering gotcha (§4): bucket policy MUST follow create-distribution (needs the ARN).
    put_oac_bucket_policy(bucket, dist["arn"], profile)
    sync_dir(src_dir, bucket, profile)
    invalidate(dist["id"], profile)
    return {"site_id": site_id, "bucket": bucket, "distribution_id": dist["id"],
            "oac_id": oac_id,
            "url": f"https://{dist['domain']}/", "status": "InProgress", "reused": False}


# --- recall / destroy / list ----------------------------------------------

def empty_bucket(bucket: str, profile: str) -> None:
    """Remove all objects from the bucket (s3 rm --recursive)."""
    _checked(["s3", "rm", f"s3://{bucket}", "--recursive"], profile,
             action="s3:DeleteObject", timeout=120)


def recall(site_id: str, profile: str, region: str = DEFAULT_REGION) -> dict[str, Any]:
    """Fast unpublish (§5/Q5): empty objects + invalidate /*. Infra stays, reversible.

    URL → 404 in seconds-to-minutes. NOT disable-distribution (that is slow). Edge
    caches may still serve until the invalidation completes; already-downloaded
    content cannot be recalled (surfaced by the caller).
    A distribution the lookup leaves out is not invalidated; ``warning`` says why.
    """
    site = find_site_by_tag(site_id, profile, region, partial_ok=True)
    if not site:
        raise AWSError(f"no site found for '{site_id}'")
    if site.get("bucket"):
        empty_bucket(site["bucket"], profile)
    if site.get("distribution_id"):
        invalidate(site["distribution_id"], profile)
    return {"site_id": site_id, "recalled": True,
            "bucket": site.get("bucket", ""), "distribution_id": site.get("distribution_id", ""),
            **({"warning": site["warning"]} if "warning" in site else {})}


def _get_distribution_config(dist_id: str, profile: str) -> tuple[str, dict[str, Any]]:
    out = _checked(["cloudfront", "get-distribution-config", "--id", dist_id, "--output", "json"],
                   profile, action="cloudfront:GetDistributionConfig")
    data = json.loads(out)
    return data["ETag"], data["DistributionConfig"]


def _disable_distribution(dist_id: str, profile: str) -> None:
    etag, config = _get_distribution_config(dist_id, profile)
    if config.get("Enabled", True):
        config["Enabled"] = False
        _checked(["cloudfront", "update-distribution", "--id", dist_id,
                  "--distribution-config", json.dumps(config), "--if-match", etag, "--output", "json"],
                 profile, action="cloudfront:UpdateDistribution")


def _wait_until_deployed(dist_id: str, profile: str) -> None:
    """Poll until the distribution reaches Deployed (required before delete)."""
    for _ in range(_DESTROY_WAIT_POLLS):
        status, _domain = distribution_status(dist_id, profile)
        if status == "Deployed":
            return
        _sleep(_DESTROY_WAIT_INTERVAL)
    raise AWSError(f"distribution {dist_id} did not reach Deployed in time")


def _delete_distribution(dist_id: str, profile: str) -> None:
    etag, _config = _get_distribution_config(dist_id, profile)  # latest ETag after disable
    _checked(["cloudfront", "delete-distribution", "--id", dist_id, "--if-match", etag],
             profile, action="cloudfront:DeleteDistribution")


def _delete_oac_for_site(site_id: str, profile: str) -> bool:
    """Best-effort: delete the site's OAC (named deploy-web-<site_id>-*).

    The DEPLOY policy does not grant account-wide
    cloudfront:DeleteOriginAccessControl (a compromised deploy session could
    delete every OAC in the account). Cleanup is owned by the reaper role;
    when this best-effort attempt is denied, we return False so destroy()
    reports the deferred cleanup honestly instead of claiming completeness.
    Returns True when no OAC remains for the site, False when cleanup was
    skipped/denied and is deferred to the reaper.
    """
    try:
        out = _checked(["cloudfront", "list-origin-access-controls", "--output", "json"],
                       profile, action="cloudfront:ListOriginAccessControls")
        items = (json.loads(out).get("OriginAccessControlList", {}) or {}).get("Items", [])
        # Exact-suffix match — a bare prefix cross-matches overlapping
        # site ids (see reaper_lambda). Names: <prefix>-<6 hex>.
        oac_re = re.compile(re.escape(_oac_name_prefix(site_id)) + r"-[0-9a-f]{6}$")
        for item in items:
            if oac_re.fullmatch(str(item.get("Name", ""))):
                oac_id = item["Id"]
                got = _checked(["cloudfront", "get-origin-access-control", "--id", oac_id, "--output", "json"],
                               profile, action="cloudfront:GetOriginAccessControl")
                etag = json.loads(got).get("ETag", "")
                _checked(["cloudfront", "delete-origin-access-control", "--id", oac_id, "--if-match", etag],
                         profile, action="cloudfront:DeleteOriginAccessControl")
    except AWSError:
        logger.warning("deploy-web: OAC cleanup deferred to reaper for %s", site_id)
        return False
    return True


def destroy(site_id: str, profile: str, region: str = DEFAULT_REGION) -> dict[str, Any]:
    """Full teardown (§5): disable → wait Deployed → delete distribution → delete OAC →
    empty + delete bucket. Slower than recall; removes all resources/cost.
    """
    site = find_site_by_tag(site_id, profile, region)
    if not site:
        raise AWSError(f"no site found for '{site_id}'")
    dist_id = site.get("distribution_id", "")
    bucket = site.get("bucket", "")
    if dist_id:
        _disable_distribution(dist_id, profile)
        _wait_until_deployed(dist_id, profile)
        _delete_distribution(dist_id, profile)
    oac_cleaned = _delete_oac_for_site(site_id, profile)
    if bucket:
        empty_bucket(bucket, profile)
        _checked(["s3api", "delete-bucket", "--bucket", bucket], profile, action="s3:DeleteBucket")
    return {"site_id": site_id, "destroyed": True, "bucket": bucket,
            "distribution_id": dist_id, "oac_cleanup": "done" if oac_cleaned else "deferred-to-reaper"}


def list_sites(profile: str, region: str = DEFAULT_REGION) -> list[dict[str, Any]]:
    """List all deploy-web sites live by tag (§5 stateless-by-tag — no local cache).

    Groups managed resources by the kirocrew:site tag; status/domain read live
    from each distribution's Status field (outside us-east-1 the distribution comes
    from :func:`_site_distributions`; a site it cannot pair carries a ``warning``).
    """
    out = _checked(
        ["resourcegroupstaggingapi", "get-resources",
         "--tag-filters", f"Key={TAG_MANAGED},Values=true",
         "--region", region or DEFAULT_REGION, "--output", "json"],
        profile, action="tag:GetResources",
    )
    try:
        data = json.loads(out or "{}")
    except json.JSONDecodeError:
        return []
    sites: dict[str, dict[str, Any]] = {}
    for mapping in data.get("ResourceTagMappingList", []):
        arn = mapping.get("ResourceARN", "")
        tags = {t["Key"]: t["Value"] for t in mapping.get("Tags", [])}
        sid = tags.get(TAG_SITE, "")
        if not sid:
            continue
        entry = sites.setdefault(sid, {"site_id": sid, "bucket": "", "distribution_id": ""})
        if arn.startswith("arn:aws:s3:::"):
            entry["bucket"] = arn.split(":::", 1)[1]
        elif ":distribution/" in arn:
            entry["distribution_id"] = arn.rsplit("/", 1)[-1]
    ours = {s: e["bucket"] for s, e in sites.items()
            if e["bucket"].startswith(BUCKET_PREFIX) and not e["distribution_id"]}
    try:
        found = _site_distributions(ours, profile, region or DEFAULT_REGION)
    except AWSError as exc:
        found = {}
        for sid in ours:
            sites[sid]["warning"] = _UNCHECKED.format(exc)
    for sid, arns in found.items():
        if len(arns) == 1:
            sites[sid]["distribution_id"] = arns[0].rsplit("/", 1)[-1]
        else:
            sites[sid]["warning"] = _TWINS.format(len(arns), ours[sid])
    result: list[dict[str, Any]] = []
    for sid in sorted(sites):
        entry = sites[sid]
        status, domain = "", ""
        if entry["distribution_id"]:
            try:
                status, domain = distribution_status(entry["distribution_id"], profile)
            except AWSError:
                status = "unknown"
        entry["status"] = status
        entry["url"] = f"https://{domain}/" if domain else ""
        result.append(entry)
    return result
