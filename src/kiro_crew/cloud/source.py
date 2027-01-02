"""Ship the local KiroCrew source to the instance via S3 (private-repo safe).

The public KiroCrew repo may be private, so the EC2 box can't ``git clone`` it
anonymously. Instead the launcher packages the *local* checkout into a source
tarball, uploads it to a launcher-managed S3 bucket, and the instance downloads
it with its own IAM role (no credentials on the box, no GitHub access needed).

All S3 work goes through the :mod:`cloud.aws` ``run_aws`` chokepoint. The bucket
is created once per account/region (``kirocrew-src-<account12>-<region>``) and
reused; each launch uploads to ``<tag>/kirocrew-src.tar.gz``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Any, Callable, NamedTuple, Optional

from kiro_crew import github_runner, platform_compat
from kiro_crew.cloud import aws
from kiro_crew.config.loader import config_dir
from kiro_crew.platform.update_governance import git_command_env, repo_exec_driver_reason
from kiro_crew.sel import sel
from kiro_crew.subprocess_utf8 import UTF8_TEXT

logger = logging.getLogger(__name__)

SOURCE_KEY_NAME = "kirocrew-src.tar.gz"
_BUCKET_PREFIX = "kirocrew-src-"


class StagedSource(NamedTuple):
    """A built source tarball plus the Base64 SHA256 of the bytes written to it.

    The checksum travels with the path because the two must not be derived
    independently: a digest taken from a later read of ``path`` would describe
    whatever that name resolves to at read time, which is the substitution this
    pins against.
    """

    path: Path
    sha256: str


#: Leaf, directly under the data home, that source tarballs are built in. Not a
#: name under the stdlib temp root: see :func:`_staging_dir`.
_STAGING_DIR_LEAF = "cloud-src-staging"

# Directories never shipped to the box (rebuilt there, irrelevant, or SECRET).
# The tarfile fallback (used when `git archive` is unavailable) filters by this
# set, so it MUST cover secret-bearing dirs that `.gitignore` would otherwise
# keep out of the git-archive path — notably the KiroCrew dev-mode data dir
# (contacts, lessons, minted tokens, config) that AGENTS.md places at the repo
# root.
_EXCLUDE_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "dist",
    "build",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".claude",
    ".testmondata",
    # Secret-bearing / local-only dirs — never ship these off-box.
    # ``.kiro`` is the Kiro-family base (kiro-cli SSO tokens/sessions AND
    # KiroCrew's own data home ~/.kiro/crew after the data-root move); excluding
    # the whole ``.kiro`` segment covers both. The legacy ~/.kirocrew stays
    # listed for not-yet-migrated trees.
    ".kiro",
    ".kirocrew",
    ".kirocrew-dev",
    ".aws",
    ".ssh",
    ".gnupg",
}
# Tests and design documents, by path from the source root: a host installs, builds the
# dashboard and runs without them, and they are about half of the upload.
_DEV_ONLY_PREFIXES = (
    ".github/",
    "docs/architecture/",
    "docs/decisions/",
    "docs/request-for-change/",
    "docs/system-specs/",
    "test/",
    "website/capture/",
    "website/integration/",
    "website/playwright/",
    "website/src/test/",
)
# File suffixes / names never shipped (build artifacts + credential material).
_EXCLUDE_SUFFIXES = (".pyc", ".pyo", ".pem", ".key", ".p12", ".keystore")
# .env itself plus dotted variants (.env.local, .env.production). The dot in
# the prefix keeps innocently-named files like `.environment` shippable.
_EXCLUDE_ENV_NAME = ".env"
_EXCLUDE_ENV_PREFIX = ".env."
# Well-known credential filenames that carry no telltale suffix. The tarfile
# fallback doesn't consult .gitignore (unlike git archive), so a stray
# credentials.json or SSH key at the repo root must be caught by name.
_EXCLUDE_NAMES = frozenset(
    {
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "credentials",
        "credentials.json",
        "credentials.csv",
        ".netrc",
        ".npmrc",
        ".pypirc",
    }
)


def find_repo_root() -> Optional[Path]:
    """The Kiro Crew source root, or ``None`` when this is not a checkout.

    The non-raising half of :func:`repo_root`, for callers that must *decide*
    whether source shipping is possible rather than fail when it is not — e.g. a
    dashboard launch, which has to work from a wheel/app install where there is no
    checkout to package.
    """
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "install.sh").exists() and (parent / "setup.cfg").exists():
            return parent
    return None


def repo_root() -> Path:
    """The KiroCrew source root to package (the installed package's repo).

    Walks up from this module to the directory that contains ``install.sh`` +
    ``setup.cfg`` (the repo root), so it works from an editable checkout.

    Fails closed: if no such root is found (e.g. installed as a wheel into
    site-packages), we must NOT fall back to an ancestor like the Python
    install dir — that would tar up unrelated packages and ship them to S3.
    The caller should pass an explicit ``SourceBucket``-less git-clone path or a
    real checkout in that case.
    """
    found = find_repo_root()
    if found is not None:
        return found
    raise aws.AWSError(
        "could not locate the KiroCrew source root (no install.sh + setup.cfg "
        "above this module) — source shipping needs an editable/git checkout. "
        "Run the cloud launcher from a clone, or launch without S3 source "
        "shipping (public git-clone fallback).",
        action="source:PackageLocalCheckout",
    )


def _dev_only(name: str) -> bool:
    """Whether the archive path *name* is under :data:`_DEV_ONLY_PREFIXES`."""
    return f"{name.rstrip('/')}/".startswith(_DEV_ONLY_PREFIXES)


def _exclude_filter(ti: tarfile.TarInfo) -> Optional[tarfile.TarInfo]:
    """Shared tar member filter: drop excluded dirs + credential-shaped files."""
    if _dev_only(ti.name):
        return None
    parts = set(Path(ti.name).parts)
    if parts & _EXCLUDE_DIRS:  # excluded / secret-bearing directory anywhere in path
        return None
    if ti.name.endswith(_EXCLUDE_SUFFIXES):  # credential file suffixes
        return None
    base = Path(ti.name).name
    if base == _EXCLUDE_ENV_NAME or base.startswith(_EXCLUDE_ENV_PREFIX):  # .env, .env.*
        return None
    if base in _EXCLUDE_NAMES:  # well-known credential filenames (no suffix)
        return None
    return ti


def _chain_the_launcher_owns(base: Path) -> list[Path]:
    """The directories whose state this launcher is answerable for, root-first.

    ``base`` and every directory up to and including the operator's own home, when
    ``base`` sits inside it. A directory ABOVE that home belongs to the
    administrator, or in a container to a uid not mapped into this namespace -- on a
    sandboxed host even ``/`` reads as an unmapped owner. If one of those is hostile
    then every program this account runs is already substituted and a check on one
    tarball buys nothing, while refusing there would reject an ordinary container.

    A data home the operator moved OUTSIDE their own home gets the whole chain
    instead, because that premise does not cover it: a relocated home is exactly the
    shared-host case where an ancestor can belong to a local peer.

    ``base`` may still carry a link at or above the data home -- that is the
    operator's own layout and :func:`_staging_dir` follows it -- so resolving here is
    what puts the walk on the directories that really hold the tarball. Resolving
    cannot hide a component: it replaces a link with its target, and the target's own
    ancestors then enter the chain in its place.
    """
    resolved = base.resolve()
    chain = list(reversed(resolved.parents)) + [resolved]
    try:
        home = Path.home().resolve()
    except (OSError, RuntimeError):
        return chain  # cannot place the account boundary, so check everything
    if resolved == home or home in resolved.parents:
        return [node for node in chain if node == home or home in node.parents]
    return chain


def _first_replaceable_windows(path: Path) -> Optional[tuple[Path, str]]:
    """The Windows arm of :func:`_first_replaceable`, read from the ACL.

    The same two questions the POSIX walk asks -- is an ancestor owned by a third
    account, and can anything outside the trusted set replace what is inside it --
    answered from each directory's SECURITY DESCRIPTOR because ``st_uid`` and the
    mode bits carry no information on Windows (``os.stat`` reports ``st_uid == 0``
    and ``st_mode == 0o777`` for every path).

    The per-component decision is NOT re-implemented here: it is exactly the
    relaxed-mode policy :func:`kiro_crew.github_runner.check_provider_path_component_windows`
    already applies to each parent of a provider CLI -- owner and writers must be
    the launcher, a well-known machine SID, or (here) Owner Rights -- reading the
    descriptor through :func:`kiro_crew.windows_acl.describe`. Calling it keeps ONE
    spelling of the policy, so the two walks cannot drift apart. This arm supplies
    only what differs from that walk: the chain to visit, the first-failing-node
    return shape (the function raises per component; this maps the raise to
    ``(node, reason)``), and the one extra trusted principal below.

    Without this ancestor walk, the only Windows protections on the staging path
    are the link/junction screens and the inheritable owner-only DACL on the
    staging leaf, and neither sees an ANCESTOR of the leaf renamed away and
    replaced with a real directory. On a multi-user host whose data home sits
    under a directory a local peer can write, that swap reaches the uploaded
    tarball. The walk closes it.

    ``S-1-3-4`` (Owner Rights) is trusted here where the provider-executable walk
    does not trust it: this chain runs over the data home, and
    ``ensure_data_home`` locks that home down with an inheritable owner-only DACL
    whose grants are ``(S-1-3-4, me)`` -- so the Owner-Rights full-control ACE on
    this chain is this account's OWN lockdown, not a foreign writer, and refusing
    on it would reject the ordinary locked-down home on every launch.

    Fails closed on an unverifiable launcher SID -- ``current_user_sid`` reads only
    this process's access token and returns ``None`` on failure, so there is
    nothing to compare an owner or writer against. The POSIX arm cannot reach that
    (``geteuid`` always answers); the shared function needs a non-empty ``me_sid``,
    so the guard also protects the call. Every other failure shape -- unreadable
    descriptor, non-local volume, NULL DACL, unparsable ACE, foreign owner, foreign
    writer -- is the shared function's and surfaces as its ``ValueError`` message;
    any exception it does NOT raise as a ``ValueError`` (an ``OSError`` from the
    volume probe, say) is still an uncleared descriptor and is caught and returned
    as a fail-closed ``(node, reason)`` rather than propagated.

    The volume ROOT is passed ``volume_root=True``: a drive root is not an entry
    in any directory on this host, so a plain ``DELETE`` grant on it swaps nothing
    and is not treated as a replaceability vector there, while
    ``FILE_DELETE_CHILD`` (the actual child-swap right on a root) and the other
    substitution rights still refuse. The stock ACL on a secondary NTFS volume
    grants ``Authenticated Users`` Modify -- which carries ``DELETE`` but not
    ``FILE_DELETE_CHILD`` -- on the drive root, and without this exemption a data
    home relocated directly under such a root was refused although it is safe.

    Only ancestors :func:`_chain_the_launcher_owns` returns are in scope, same as
    POSIX: a directory above the operator's home belongs to the administrator, and a
    relocated home is walked whole.
    """
    me_sid = platform_compat.current_user_sid()
    if not me_sid:
        return path, "runs under a user whose SID this host cannot verify"
    for node in _chain_the_launcher_owns(path):
        try:
            github_runner.check_provider_path_component_windows(
                node,
                label=f"'{node}'",
                me_sid=me_sid,
                strict=False,
                trust_owner_rights=True,
                # A volume root cannot itself be renamed or deleted, so a plain
                # DELETE grant on it is no swap vector -- let the shared check
                # ignore a DELETE-only writer there while still refusing
                # FILE_DELETE_CHILD / WRITE_DAC / WRITE_OWNER / GENERIC_ALL.
                volume_root=node == Path(node.anchor),
            )
        except ValueError as exc:
            # The function raises the first problem it finds on this node, label
            # first; strip the label so the caller's sentence reads "'<node>'
            # <reason>, so what it holds can be replaced...".
            reason = str(exc)
            prefix = f"'{node}' "
            return node, reason[len(prefix) :] if reason.startswith(prefix) else reason
        except Exception as exc:
            # The shared check surfaces every policy failure as a ValueError; any
            # OTHER exception (e.g. an OSError from the volume probe inside
            # describe()) is still a descriptor we could not clear. Fail closed on
            # the node with a readable reason rather than letting a raw exception
            # propagate out of the launch prologue.
            return node, f"could not be checked ({type(exc).__name__}: {exc})"
    return None


def _first_replaceable(path: Path) -> Optional[tuple[Path, str]]:
    """The outermost directory the launcher owns that another account could replace into.

    Returns that directory and why it is unsafe, or ``None`` when the chain is
    sound. Includes ``path`` itself, because replacing a directory entry needs
    permission on its PARENT rather than on the entry: the data home's own state is
    what decides whether the staging leaf inside it can be renamed away, and the
    home's ancestors decide the same for the home. Which directories are in scope is
    :func:`_chain_the_launcher_owns`.

    Two things make a directory unsafe, and its mode is only one of them.

    OWNERSHIP, first: a directory's owner can replace what is inside it whatever
    the mode says, so an ancestor owned by neither this process nor root is unsafe
    at ``0755`` exactly as much as at ``0777``. Root is trusted because a root that
    wanted to substitute the tarball does not need a directory to do it.

    Then the WRITE BITS, with the sticky exemption they carry. Under the sticky bit
    an entry may be renamed only by the entry's own owner, by the DIRECTORY's
    owner, or by root -- so sticky makes a directory safe only once its owner is
    already trusted, which is what the ownership test settles first. A sticky
    ancestor whose owner were foreign would hand that owner the same swap, which is
    why the two tests are ordered and not alternatives. WRITABLE is the mode test and
    not readable: the swap needs the write bit, and keeping the tarball unreadable is
    the leaf's own owner-only mode's job.

    Others-writable refuses on the bit alone, because "others" is every account by
    definition. GROUP-writable asks one more question first, because the bit cannot
    answer it: the same bit means a foreign writer on a shared group and nobody at
    all on a user-private one, where a group holds the operator alone.
    :func:`platform_compat.group_write_admits_another_account` settles which from
    the membership, and fails closed -- a group whose privacy cannot be PROVEN counts
    as shared. With an extended POSIX ACL that bit is the ACL mask, so the same
    question asks the named entries too.

    Root-first, so the answer is the outermost problem rather than an inner symptom
    of it. On Windows ``st_uid`` and the mode bits carry no information, so the walk
    reads each ancestor's SECURITY DESCRIPTOR instead and asks the same two
    questions from it -- see :func:`_first_replaceable_windows`.
    """
    if platform_compat.IS_WINDOWS:
        return _first_replaceable_windows(path)
    mine = os.geteuid()
    for node in _chain_the_launcher_owns(path):
        try:
            info = node.stat()
        except OSError:
            # A directory this process cannot stat is one it cannot clear either,
            # so it is the answer rather than something to walk past.
            return node, "cannot be read, so it cannot be cleared"
        if info.st_uid not in (mine, 0):
            return node, f"is owned by another account (uid {info.st_uid})"
        mode = stat.S_IMODE(info.st_mode)
        if mode & stat.S_IWOTH and not mode & stat.S_ISVTX:
            return node, f"is writable by any account and not sticky (mode {mode:04o})"
        if mode & stat.S_IWGRP and not mode & stat.S_ISVTX:
            shared = platform_compat.group_write_admits_another_account(node, info.st_gid)
            if shared is not None:
                return node, f"is writable by {shared} and not sticky (mode {mode:04o})"
    return None


def _lock_to_owner(path: Path, label: str) -> None:
    """Make ``path`` owner-only and REFUSE unless it actually is.

    Two steps, because the first cannot stand alone.

    ``platform_compat.restrict_dir_to_owner`` is the owner-only lockdown for a
    directory on both platforms and is fail-loud by contract, so a mount that
    rejects the change raises here instead of warning and letting the build carry
    on over a loose directory.

    Applying a mode is still not the same as HAVING it: a filesystem with a fixed
    permission mask -- FAT, exFAT, a CIFS mount with a permissive ``dir_mode`` --
    accepts the call and keeps its own mode, reporting success. So the mode is
    read back, and any group or other bit refuses the build. Windows mode bits
    carry no ACL information, so there the lockdown's own success is the guarantee
    and the read-back stands down rather than judging a meaningless number.

    Only for a directory this module OWNS. The data home belongs to the operator
    and is verified, never rewritten: see :func:`_staging_dir`.
    """
    try:
        platform_compat.restrict_dir_to_owner(str(path))
    except OSError as exc:
        raise aws.AWSError(
            f"cannot make the {label} '{path}' owner-only -- refusing to build the source "
            "tarball where another account could replace it.",
            action="source:PackageLocalCheckout",
        ) from exc
    if platform_compat.IS_WINDOWS:
        return
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError as exc:
        raise aws.AWSError(
            f"cannot read the mode of the {label} '{path}' -- refusing to build the source "
            "tarball without confirming it is owner-only.",
            action="source:PackageLocalCheckout",
        ) from exc
    if mode & 0o077:
        raise aws.AWSError(
            f"the {label} '{path}' is reachable by other accounts (mode {mode:04o}) -- "
            "refusing to build the source tarball there, because the AWS CLI re-opens it "
            "by name after this process closes it.",
            action="source:PackageLocalCheckout",
        )


def _staging_dir() -> Path:
    """The launcher-owned directory a source tarball is built in.

    :func:`upload_source` hands the tarball to ``s3api put-object`` as
    ``--body <path>``, so the AWS CLI re-opens it by name after this process has
    written and closed it. The stdlib temp root is the wrong place to leave a file
    across that window: ``tempfile`` resolves that root from the environment
    (``TMPDIR`` / ``TEMP`` / ``TMP``), so the staging location is whatever the
    launcher's environment says, with no guarantee it is owner-only or sticky. A
    staging root another account can write makes the closed file swappable before
    the CLI opens it, and the launch would ship a tree that was never packaged --
    the tarball is the whole source of the box's code, so a swap there is
    arbitrary code on the instance. Resolving the directory from the data home
    keeps the environment out of it, and nothing else picks names inside it.

    Checks run ROOT-FIRST, the order
    :func:`platform_compat.first_linked_ancestor` uses and for its reason: each one
    runs only after everything above it is known good. The whole chain is covered,
    because the leaf's own mode settles nothing while an outer directory can replace
    what holds it.

    A link AT OR ABOVE the data home is the operator's own layout and is followed,
    not refused. That is where this module's trust anchor sits, the same split
    :func:`atomic_write._link_trust_anchor` draws and the one
    ``docs/system-specs/modules/workflows.md`` records for the data home: a
    symlinked ``$HOME`` (``/home/u -> /local/home/u``), a dotfile-managed
    ``~/.kiro``, and a data home moved onto another disk are all supported layouts,
    and the DEFAULT data home is lexical (``Path.home() / ".kiro" / "crew"``, see
    :func:`config.paths._default_home`), so on such a host the link arrives here on
    the path every user gets. Refusing it would refuse them a launch on grounds they
    cannot satisfy without setting ``KIROCREW_HOME`` to a pre-resolved path.

    Following it costs nothing, because what makes a link above the home dangerous
    is not the link -- it is an ancestor of the REAL directory being swappable, and
    :func:`_first_replaceable` already walks the RESOLVED chain
    (:func:`_chain_the_launcher_owns` resolves ``base`` and places the account
    boundary at the resolved home). So the ownership and mode tests land on the
    directories that actually hold the tarball rather than on a lexical chain that
    may not, which is strictly more of the real hazard than the lexical reading saw.
    It also means a link at or above the home can only have been placed by the
    operator or root: planting one needs write on its parent, and a parent another
    account can write is what those tests refuse.

    Below the anchor nothing is followed. The ``cloud-src-staging`` leaf is created
    by this module and nothing else picks names inside it, so a link there was
    planted by something else and is refused -- before the ``mkdir``, which would
    otherwise build the tree under its target, and again after it, because
    ``exist_ok=True`` accepts a pre-existing link.

    The data home belongs to the operator, so it is VERIFIED and never rewritten,
    and a refusal names the command that fixes it. Only the leaf, which this module
    owns, is locked down.
    """
    base = config_dir()
    replaceable = _first_replaceable(base)
    if replaceable is not None:
        node, reason = replaceable
        # The path IS named: it is the operator's own layout, they chose it through
        # the data-home setting, and the path is what makes the message actionable.
        # The remedy is platform-specific: chmod/setfacl do not exist on Windows and
        # cannot change a DACL, so a Windows refusal would otherwise point the
        # operator at commands they cannot run.
        if platform_compat.IS_WINDOWS:
            # On these chains the offending grant is usually INHERITED from a
            # parent, and 'icacls /remove:g' does not remove an inherited ACE --
            # inheritance has to be converted to explicit ACEs first
            # ('/inheritance:d'). Moving the data home under a directory only you
            # can write avoids the ACL edit entirely.
            remedy = (
                f"Convert the directory's inherited ACL to explicit entries and remove "
                f"the foreign grant (e.g. 'icacls \"{node}\" /inheritance:d' then "
                f"'icacls \"{node}\" /remove:g <account>'), or move the data home "
                "under a directory only you can write."
            )
        else:
            remedy = (
                f"Drop the write bit ('chmod go-w {node}'), remove the ACL "
                f"('setfacl -b {node}'), or move the data home under a directory "
                "only you can write."
            )
        raise aws.AWSError(
            f"'{node}' {reason}, so what it holds can be replaced wholesale and the AWS CLI "
            f"would re-open the staged name inside the replacement -- refusing to build the "
            f"source tarball. {remedy}",
            action="source:PackageLocalCheckout",
        )
    staging = base / _STAGING_DIR_LEAF
    if platform_compat.is_link_or_junction(staging):
        raise aws.AWSError(
            f"the source staging directory '{staging}' is a link, not a real directory "
            "-- refusing to build the source tarball outside the data home.",
            action="source:PackageLocalCheckout",
        )
    # No parents=True: the leaf sits directly under the data home, which
    # ``config_dir()`` resolves and creates. A missing parent is a real error
    # here, not something to paper over with a freshly minted tree.
    #
    # ``exist_ok=True`` forgives an existing DIRECTORY and nothing else, so a
    # regular file, a socket or a fifo sitting at the leaf raises here -- before
    # the resolve check below ever runs. That refusal has to carry the staging
    # message: ``cli_cloud`` only catches ``AWSError``/``ValidationError``/
    # ``CloudActionDenied``, so a bare OSError reaches the operator as a
    # traceback that names no remedy.
    try:
        staging.mkdir(exist_ok=True)
    except OSError as exc:
        raise aws.AWSError(
            f"the source staging directory '{staging}' could not be created ({exc.strerror or exc}) "
            "-- refusing to build the source tarball. Remove whatever occupies that name, or move "
            "the data home somewhere this directory can be created.",
            action="source:PackageLocalCheckout",
        ) from exc
    # Re-check after mkdir: exist_ok=True happily accepts a pre-existing link,
    # and resolving both sides is what catches a component swapped higher up.
    if staging.resolve() != (base.resolve() / _STAGING_DIR_LEAF) or not staging.is_dir():
        raise aws.AWSError(
            f"the source staging directory '{staging}' does not resolve to a real directory "
            "inside the data home -- refusing to build the source tarball there.",
            action="source:PackageLocalCheckout",
        )
    _lock_to_owner(staging, "source staging directory")
    return staging


class _HashingWriter:
    """A write-through wrapper that digests every byte on its way to *fh*.

    The digest has to be taken from the bytes this process EMITS, not from a
    read-back of the finished file. Hashing the file afterwards would only shrink
    the substitution window from "our close until the AWS CLI's open" to "our
    close until our own re-open" -- and a window one layer down is the same
    time-of-check/time-of-use hole the ancestor walk kept losing to. Hashing at
    the write means the digest describes what :mod:`tarfile` produced, wherever
    those bytes landed, so there is no window at all.

    Only ``write`` is intercepted; everything else (``flush``, ``tell``, the name
    :mod:`gzip` reads off the underlying object) is delegated, so this stands in
    for a real binary file object without reimplementing one.
    """

    def __init__(self, fh: Any, digest: "hashlib._Hash") -> None:
        self._fh = fh
        self._digest = digest

    def write(self, data: Any) -> int:
        self._digest.update(data)
        return self._fh.write(data)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._fh, name)


def _discard_staged(handle: Any) -> None:
    """Close a staged temp *handle* and remove its name, in that order.

    The order is load-bearing on Windows, which refuses to unlink a file while a
    handle on it is open, so a name removed first would leave the handle dangling
    and the file behind. ``unlink`` acts on the directory entry, so it removes a
    link rather than whatever a link points at. A ``None`` handle is accepted so
    callers can dispose of a temp that was never minted.
    """
    if handle is None:
        return
    handle.close()
    Path(handle.name).unlink(missing_ok=True)


def _write_tar_gz(
    fh: Any, fill: Callable[[tarfile.TarFile], None], digest: Optional["hashlib._Hash"]
) -> None:
    """Write a gzip tarball through the open handle *fh* via *fill*, updating *digest*.

    The single place a final source tarball's bytes are produced, so the checksum
    :func:`upload_source` pins cannot drift from the file it describes.

    *fh* is the OPEN handle its caller still holds on a temp minted by
    :func:`tempfile.NamedTemporaryFile`, and the bytes go through that descriptor
    rather than through a fresh ``open`` of its pathname. The descriptor is the
    security boundary, not the name: the staging leaf sits under the data home,
    which a same-uid process can write, so between a mint that closes its handle
    and a write that reopens the name, that name can be made to resolve somewhere
    else -- a link to a governance file such as ``security_policy.json``, or a
    hard link to it, which a link check on the final component does not catch.
    Tarball bytes written through either would land on the target while the launch
    still reported success. ``mkstemp`` creates the temp with ``O_CREAT|O_EXCL``,
    so the handle names an inode nothing else can substitute, and writing through
    it keeps the owner-only mode the mint established.

    The file is truncated first so the handle behaves like a fresh ``wb`` open for
    a caller that reuses one, and flushed at the end so the size and the bytes are
    on disk before the caller reads either.

    *digest* is an accumulator the caller owns and reads afterwards, which is why
    it is passed in rather than returned: the producers stay ``-> Path`` and a
    caller that does not need a checksum passes ``None`` and pays nothing.
    """
    fh.seek(0)
    fh.truncate()
    sink: Any = fh if digest is None else _HashingWriter(fh, digest)
    with tarfile.open(fileobj=sink, mode="w:gz") as tar:
        fill(tar)
    fh.flush()


def _use_git_archive(root: Path, *, digest: Optional["hashlib._Hash"] = None) -> Optional[Path]:
    """Try ``git archive`` (fast, respects .gitignore). Returns the tarball or None.

    The archive is then re-filtered through the same exclusion rules as the
    tarfile fallback: git archive only ships *tracked* files, but a force-added
    ``.pem``/``.env`` would otherwise ride along — keep both paths symmetric.
    """
    out = None
    try:
        out = tempfile.NamedTemporaryFile(  # noqa: SIM115 - held open, never reopened by name
            prefix="kirocrew-src-", suffix=".tar.gz", delete=False, dir=str(_staging_dir())
        )
        # `git archive` writes to the held descriptor through stdout rather than to
        # `-o <path>`: a pathname handed to the child is a name it opens itself,
        # which is the same substitutable name a reopen would be. stderr alone is
        # piped, because stdout is spoken for.
        rc = subprocess.run(  # noqa: S603 — fixed argv, no shell
            # Plain `tar`, compressed by _refilter_archive in Python: git runs the
            # `tar.<format>.command` compressor the repository's config names, and
            # `tar.tar.gz.command` is a repo-chosen program no env pin reaches.
            ["git", "-C", str(root), "archive", "--format=tar", "HEAD"],
            env=git_command_env(),
            stdout=out,
            stderr=subprocess.PIPE,
            timeout=120,
            **UTF8_TEXT,
        )
        # fstat on the handle, not stat on the name, for the same reason.
        if rc.returncode == 0 and os.fstat(out.fileno()).st_size > 0:
            filtered = _refilter_archive(out, digest=digest)
            _discard_staged(out)
            return filtered
    except (OSError, subprocess.SubprocessError, tarfile.TarError):
        # Includes a corrupt archive from _refilter_archive — fall through to
        # the tarfile fallback rather than propagate, after cleaning up below.
        pass
    except BaseException:
        # An interrupt during the archive run is not a fallback case, so it takes
        # the same cleanup the fallback path below does and then propagates: the
        # staging dir lives under the data home, which no reboot clears, so a
        # half-written copy of the whole checkout would stay there for good.
        _discard_staged(out)
        raise
    # git archive failed (or the re-filter raised) — remove the temp file so it
    # doesn't leak, then signal the caller to use the tarfile fallback.
    _discard_staged(out)
    return None


def _refilter_archive(archive: Any, *, digest: Optional["hashlib._Hash"] = None) -> Path:
    """Rewrite a tarball keeping only members that pass :func:`_exclude_filter`.

    *archive* is the open handle its caller holds on the unfiltered tarball, read
    through that descriptor rather than reopened by name, for the reason
    :func:`_write_tar_gz` records. The caller keeps ownership of *archive* and
    disposes of it; this function owns only the filtered temp it mints.
    """
    filtered = tempfile.NamedTemporaryFile(  # noqa: SIM115 - handed to caller
        prefix="kirocrew-src-", suffix=".tar.gz", delete=False, dir=str(_staging_dir())
    )
    try:
        archive.seek(0)

        def _fill(dst: tarfile.TarFile) -> None:
            # "r:*": git now hands over a plain tar (see _use_git_archive).
            with tarfile.open(fileobj=archive, mode="r:*") as src:
                for member in src:
                    if _exclude_filter(member) is None:
                        logger.debug("excluding %s from source tarball", member.name)
                        continue
                    fh = src.extractfile(member) if member.isreg() else None
                    dst.addfile(member, fh)

        _write_tar_gz(filtered, _fill, digest)
    except BaseException:
        # A corrupt source archive (TarError) or any failure must not leak the
        # half-written filtered temp — the caller (_use_git_archive) only cleans
        # up `archive`, not this file. Remove it, then re-raise for the caller's
        # fall-through-to-tarfile-fallback handling.
        _discard_staged(filtered)
        raise
    filtered.close()
    return Path(filtered.name)


def _custom_home_rel_parts(root: Path) -> Optional[tuple]:
    """``KIROCREW_HOME``'s path parts relative to the repo root, if it's under it.

    Dev mode (AGENTS.md) allows a custom-named data dir (e.g. ``.kirocrew-dev`` or
    an arbitrary name) anywhere inside the repo. The git-archive path is protected
    by ``.gitignore``, but the tarfile fallback isn't — so exclude that dir by its
    actual (possibly nested) path, not just the hardcoded ``.kirocrew*`` entries.
    Returns e.g. ``("data", "kc-home")`` for ``root/data/kc-home``; ``None`` when
    ``KIROCREW_HOME`` is unset or resolves outside the repo (an absolute
    ``~/.kirocrew`` isn't in the tarball anyway).
    """
    raw = os.environ.get("KIROCREW_HOME")
    if not raw:
        return None
    try:
        home = Path(raw).expanduser().resolve()
        rel = home.relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    return rel.parts or None


def _tracked_attr_values(root: Path, names: list, attr: str) -> Optional[dict]:
    """``{path: value}`` of git attribute *attr* for *names*, or ``None`` if git can't say.

    ``check-attr`` reads attributes only and runs no driver.
    """
    try:
        rc = subprocess.run(  # noqa: S603 — fixed argv, no shell
            ["git", "-C", str(root), "check-attr", "-z", "--stdin", attr],
            env=git_command_env(),
            input=b"\0".join(n.encode("utf-8", "surrogateescape") for n in names) + b"\0",
            capture_output=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if rc.returncode != 0:
        return None
    # `-z` output: `<path>\0<attr>\0<value>\0` per path.
    fields = rc.stdout.decode("utf-8", "surrogateescape").split("\0")
    return dict(zip(fields[0::3], fields[2::3]))


def _tracked_paths_use_a_filter(root: Path) -> bool:
    """True when any tracked path carries a ``filter`` attribute (or git can't say).

    Fails toward True, which picks the working-tree packaging path: correct
    content either way.
    """
    names = _git_tracked_files(root)
    if not names:
        return False
    values = _tracked_attr_values(root, names, "filter")
    if values is None:
        return True
    return any(v not in ("unspecified", "unset", "") for v in values.values())


def _git_tracked_files(root: Path) -> Optional[list]:
    """The repo's tracked files (respects ``.gitignore``), or None if unavailable.

    ``git ls-files`` lists exactly what is committed/tracked — so an untracked or
    gitignored secret (``secrets.yaml``, ``.envrc``, ``local_settings.py``) is
    never returned, regardless of its name. This is what lets the tarfile
    fallback match ``git archive``'s "tracked-only" guarantee rather than being a
    best-effort denylist.
    """
    try:
        rc = subprocess.run(  # noqa: S603 — fixed argv, no shell
            ["git", "-C", str(root), "ls-files", "-z"],
            # Pins `core.fsmonitor`, which `ls-files` runs (measured on git 2.47).
            env=git_command_env(),
            capture_output=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if rc.returncode != 0:
        return None
    names = [n for n in rc.stdout.decode("utf-8", "replace").split("\0") if n]
    return names or None


def _tracked_tree_is_dirty(root: Path) -> bool:
    """True if the repo has uncommitted changes to TRACKED files.

    ``git archive HEAD`` packages the committed tree, so if the user edited a
    tracked file without committing, ``kirocrew cloud launch`` would silently
    ship stale (last-commit) code. We detect that here so ``build_source_tarball``
    can switch to the working-tree ``git ls-files`` tar path instead. Untracked
    files don't count (they're never shipped by either path anyway); only
    modified/staged/deleted TRACKED entries do. Fails safe to ``False`` (prefer
    the fast archive path) when git can't be queried.
    """
    try:
        rc = subprocess.run(  # noqa: S603 — fixed argv, no shell
            ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"],
            env=git_command_env(),
            capture_output=True,
            timeout=60,
            **UTF8_TEXT,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if rc.returncode != 0:
        return False
    return bool(rc.stdout.strip())


def _tar_fallback(root: Path, *, digest: Optional["hashlib._Hash"] = None) -> Path:
    """Build a source tarball from the repo's TRACKED files (fail-closed).

    Uses ``git ls-files`` so untracked / gitignored files (arbitrarily-named
    secrets) are never packaged — the denylist ``_exclude_filter`` is still
    applied on top as defense-in-depth against a force-added tracked secret, and
    a custom ``KIROCREW_HOME`` under the repo is dropped. If the tracked-file
    list can't be obtained (not a git repo / git absent), we FAIL CLOSED rather
    than fall back to walking the whole tree, which could ship a gitignored
    secret with an unrecognized name.
    """
    tracked = _git_tracked_files(root)
    if tracked is None:
        raise aws.AWSError(
            "cannot safely package the source without git (needed to honor "
            ".gitignore) — run `kirocrew cloud launch` from a git checkout, or "
            "launch without S3 source shipping (public git-clone fallback).",
            action="source:PackageLocalCheckout",
        )

    home_parts = _custom_home_rel_parts(root)  # e.g. ("data", "kc-home") or None

    # `git archive` leaves out `export-ignore` paths (a directory's attribute
    # reaches every file under it, which `check-attr` reports per file). This
    # path must leave out the same files, or it ships what the archive kept out.
    # Fails closed: an unanswered query packages nothing.
    # A directory's own `export-ignore` is not inherited by its files in
    # `check-attr` output, but `git archive` honours it -- so every ancestor
    # directory of a tracked path is asked too.
    # Each directory is asked BOTH bare and with a trailing `/`: a directory-only
    # pattern (`docs/ export-ignore`) matches only the slashed form in
    # `check-attr` (git 2.47), while `git archive` still leaves the tree out.
    ancestors = {str(parent.as_posix()) for rel in tracked for parent in Path(rel).parents}
    ancestors.discard(".")
    ancestor_queries = ancestors | {f"{a}/" for a in ancestors}
    export = _tracked_attr_values(root, sorted(set(tracked) | ancestor_queries), "export-ignore")
    if export is None:
        raise aws.AWSError(
            "cannot read the checkout's export-ignore attributes, so the source "
            "cannot be packaged safely",
            action="source:PackageLocalCheckout",
        )
    export_ignored = {path.rstrip("/") for path, value in export.items() if value == "set"}

    def _excluded(rel: str) -> bool:
        if rel in export_ignored or any(
            parent.as_posix() in export_ignored for parent in Path(rel).parents
        ):
            return True
        if _dev_only(rel):
            return True
        parts = Path(rel).parts
        if set(parts) & _EXCLUDE_DIRS:
            return True
        if home_parts and tuple(parts[: len(home_parts)]) == home_parts:
            return True
        base = Path(rel).name
        if rel.endswith(_EXCLUDE_SUFFIXES):
            return True
        if base == _EXCLUDE_ENV_NAME or base.startswith(_EXCLUDE_ENV_PREFIX):
            return True
        if base in _EXCLUDE_NAMES:
            return True
        return False

    out = tempfile.NamedTemporaryFile(  # noqa: SIM115 - held open, never reopened by name
        prefix="kirocrew-src-", suffix=".tar.gz", delete=False, dir=str(_staging_dir())
    )
    try:

        def _fill(tar: tarfile.TarFile) -> None:
            for rel in sorted(tracked):
                if _excluded(rel):
                    continue
                abs_path = root / rel
                if not abs_path.exists():  # tracked-but-deleted-in-worktree edge case
                    continue
                # recursive=False is REQUIRED, not just an optimization: `git ls-files`
                # lists a submodule as a single gitlink entry (its directory path).
                # tar.add() on a directory recurses by default, which would package
                # EVERY file under the submodule worktree — including untracked /
                # gitignored ones (secrets), defeating the tracked-only guarantee.
                # Each real tracked file is its own ls-files entry, so we never need
                # tar to walk a directory for us; adding non-recursively packages
                # exactly the tracked paths and skips submodule contents entirely.
                if abs_path.is_dir():
                    # A gitlink/submodule dir — don't add the directory node at all
                    # (adding it recursively would leak; adding it non-recursively
                    # just stores an empty dir entry we don't need).
                    continue
                tar.add(abs_path, arcname=rel, recursive=False)

        _write_tar_gz(out, _fill, digest)
    except BaseException:
        # An unreadable tracked file or a full disk must not leave a half-written
        # tarball behind: the staging dir lives under the data home, which no
        # reboot clears, and only the caller that gets a path back knows to
        # remove it. Drop it here, then re-raise for the caller's own handling.
        _discard_staged(out)
        raise
    out.close()
    return Path(out.name)


def build_source_tarball(root: Optional[Path] = None) -> StagedSource:
    """Package the local source tree into a gzip tarball; return it and its checksum.

    Uses ``git archive HEAD`` (fast) for a clean checkout, but if the tracked
    working tree is DIRTY (uncommitted edits to tracked files) it uses the
    ``git ls-files`` tar path instead — otherwise the launch would silently ship
    stale last-commit code. Both paths ship only tracked files.

    The returned ``sha256`` is taken from the bytes as they were written, not from
    a read-back of the finished file, and :func:`upload_source` hands it to S3 as
    ``--checksum-sha256``. That is what makes a substituted tarball a refused
    upload rather than a shipped one: see that function for why the check has to
    live at S3 rather than in a pre-flight inspection of this path. It describes
    exactly ONE attempt's bytes -- each attempt below owns its own accumulator,
    because an attempt that fails part way has already fed bytes to the one it
    was given.
    """
    root = root or repo_root()

    def _staged(path: Path, digest: "hashlib._Hash") -> StagedSource:
        return StagedSource(path, base64.b64encode(digest.digest()).decode("ascii"))

    # Every attempt below hashes into its OWN accumulator, and each digest is read
    # only for the attempt that filled it. One shared accumulator would be wrong,
    # not merely untidy: a producer that fails PART WAY through has already pushed
    # bytes through _HashingWriter (see _write_tar_gz), and _use_git_archive
    # SWALLOWS a mid-write _refilter_archive failure in order to fall through to
    # the fallback here. Those discarded bytes would then be folded into the
    # fallback's checksum, which would then describe bytes the named file does not
    # contain -- and S3 would refuse a perfectly good tarball on a
    # --checksum-sha256 mismatch.
    # `git status` and `git archive` run a repo-named `filter.<name>.clean` /
    # `.smudge` from the checkout's own config, which an agent can write and no
    # environment pin reaches. Such a tree skips both and is packaged by the
    # tracked-file tar path, whose only git call (`ls-files`) runs no driver.
    refused = repo_exec_driver_reason(str(root), git="git")  # the git spawned below
    if refused:
        logger.warning("%s; packaging the tracked files without git archive", refused)
        guarded_digest = hashlib.sha256()
        packaged = _tar_fallback(root, digest=guarded_digest)
        return _staged(packaged, guarded_digest)

    # `git archive` runs under the isolated env, which drops global config -- and
    # with it a globally configured filter like `git lfs install`'s. A tracked
    # path bound to ANY filter would then ship as its raw blob (an LFS pointer),
    # so such a tree packages the checked-out working files instead.
    if _tracked_paths_use_a_filter(root):
        logger.info("tracked files use a content filter; packaging the working tree")
        filtered_digest = hashlib.sha256()
        packaged = _tar_fallback(root, digest=filtered_digest)
        return _staged(packaged, filtered_digest)

    if _tracked_tree_is_dirty(root):
        logger.info("working tree has uncommitted tracked changes; packaging the working tree")
        dirty_digest = hashlib.sha256()
        packaged = _tar_fallback(root, digest=dirty_digest)
        return _staged(packaged, dirty_digest)

    archive_digest = hashlib.sha256()
    archive = _use_git_archive(root, digest=archive_digest)
    if archive is not None:
        logger.info("packaged source via git archive: %s", archive)
        return _staged(archive, archive_digest)

    logger.info("git archive unavailable; using tracked-file tarfile fallback")
    fallback_digest = hashlib.sha256()
    fallback = _tar_fallback(root, digest=fallback_digest)
    return _staged(fallback, fallback_digest)


def _account_id(profile: str, region: str) -> str:
    ident = aws.checked_json(
        ["sts", "get-caller-identity"], profile, region, action="sts:GetCallerIdentity"
    )
    return ident.get("Account", "") if isinstance(ident, dict) else ""


def _account_from_bucket(bucket: str) -> str:
    """Extract the 12-digit account id embedded in a ``kirocrew-src-<account>-<region>`` name.

    The launcher bucket name is the SINGLE source of truth for the account we
    pin ``--expected-bucket-owner`` to: it was resolved (fail-closed) by
    ``ensure_bucket``/``bucket_name``. Deriving the pin from the bucket string
    rather than a SECOND ``sts:get-caller-identity`` avoids the failure mode where
    a transient STS "" would silently DROP the owner pin (shipping/deleting
    without owner verification). Returns "" if the bucket isn't in the expected
    shape (e.g. the ``kirocrew-src-unknown-*`` fallback), so the caller fails
    closed instead of pinning a bogus owner.
    """
    if not bucket.startswith(_BUCKET_PREFIX):
        return ""
    # <account>-<region>: the account is the first hyphen-delimited field and is
    # always exactly 12 digits (region fields are never all-digit), so splitting
    # on the first "-" after the prefix isolates it unambiguously.
    rest = bucket[len(_BUCKET_PREFIX) :]
    candidate = rest.split("-", 1)[0]
    return candidate if candidate.isdigit() and len(candidate) == 12 else ""


def bucket_name(profile: str, region: str) -> str:
    """Deterministic per-account/region launcher bucket name."""
    account = _account_id(profile, region) or "unknown"
    return f"{_BUCKET_PREFIX}{account}-{region}"


def ensure_bucket(profile: str, region: str) -> str:
    """Create (idempotently) and return the launcher source bucket name.

    ``--expected-bucket-owner`` pins every reuse to OUR account: bucket names
    are global, so a squatter who pre-created the deterministic name would
    otherwise receive our source upload. With the pin, S3 returns 403 and we
    fail closed instead of shipping code to a stranger's bucket.
    """
    account = _account_id(profile, region)
    if not account:
        # Without the account id we can't pin --expected-bucket-owner, and the
        # deterministic global name could already belong to someone else. Fail
        # closed rather than mint an unprotected `kirocrew-src-unknown-*` bucket.
        raise aws.AWSError(
            "could not resolve the AWS account id (sts:GetCallerIdentity) — "
            "check your credentials/profile and retry.",
            action="sts:GetCallerIdentity",
        )
    bucket = f"{_BUCKET_PREFIX}{account}-{region}"
    head = ["s3api", "head-bucket", "--bucket", bucket, "--expected-bucket-owner", account]
    rc, _out, _err = aws.run_aws(head, profile, region)
    if rc != 0:
        create = ["s3api", "create-bucket", "--bucket", bucket]
        if region != "us-east-1":
            create += ["--create-bucket-configuration", f"LocationConstraint={region}"]
        aws.checked(create, profile, region, action="s3:CreateBucket")
    # Enforce the public-access block on EVERY path — freshly-created AND reused.
    # A pre-existing kirocrew-src-* bucket (older KiroCrew version, or one whose
    # BPA was later disabled) could otherwise be publicly reachable while we
    # upload (possibly proprietary) source into it. put-public-access-block is
    # idempotent, so re-asserting it on an already-blocked bucket is a no-op. We
    # FAIL CLOSED if it can't be applied rather than upload to a maybe-public
    # bucket. (SSE-S3 encryption is already the S3 default for new buckets.)
    aws.checked(
        [
            "s3api",
            "put-public-access-block",
            "--bucket",
            bucket,
            "--expected-bucket-owner",
            account,
            "--public-access-block-configuration",
            "BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true",
        ],
        profile,
        region,
        action="s3:PutBucketPublicAccessBlock",
    )
    return bucket


def _audit_iam_policy_change(operation: str, arn: str, outcome: str, error: str = "") -> None:
    """Emit a structured SEL audit event for a direct IAM-policy mutation.

    The instance permissions boundary is created/deleted via the ``aws`` CLI
    (``iam create-policy`` / ``iam delete-policy``), a privileged principal
    mutation that CloudTrail records but WITHOUT the in-app context (which
    workflow triggered it). Land who/what/target/outcome on the immutable SEL
    trail too (CWE-778). Best-effort: never let audit failure break the deploy.
    """
    try:
        sel().log_api_access(
            caller="_host",
            operation=operation,
            outcome=outcome,
            source="cloud.source",
            resources=f"policy={arn}",
            error=error,
        )
    except Exception:
        logger.debug("IAM-policy-change SEL audit unavailable", exc_info=True)


def ensure_instance_boundary(profile: str = "", region: str = "") -> str:
    """Create (once, idempotently) the shared instance permissions boundary; return its ARN.

    This is the follow-up that makes the instance permissions boundary a REAL
    ceiling against a leaked *launcher* credential (not just the on-box agent).
    The boundary is a SINGLE, content-fixed managed policy named
    ``kirocrew-ec2-boundary`` (see :mod:`cloud.iam`) — the launcher CODE creates
    it here rather than per-launch CloudFormation, so:

    * it is created ONCE and reused by every launch (idempotent — an existing
      one is never re-versioned by the launcher credential: that immutability is
      the whole point; only an exact earlier document of this launcher's is
      upgraded, and only by a caller holding ``iam:CreatePolicyVersion``);
    * the generated launcher policy grants only ``iam:CreatePolicy`` +
      ``iam:GetPolicy`` + ``iam:GetPolicyVersion`` on this exact name (no
      ``CreatePolicyVersion`` / ``Delete*``), so a leaked launcher credential
      can't replace an existing boundary's content — ``CreatePolicy`` on the fixed
      name fails ``EntityAlreadyExists``.

    Idempotency + content verification: we ``get-policy`` first; if present we
    **fetch its default version and compare it to the expected content-fixed
    document** (``iam.boundary_policy_document(account)``) and FAIL CLOSED on any
    mismatch — an existing boundary is only reused if its content is exactly ours.
    This closes the first-write-race gap: a *permissive* boundary seeded at this
    name (by an attacker who won the create race, or a hand-created one) is
    detected and refused rather than silently reused to cap nothing. If absent we
    ``create-policy`` once from the fixed document; a concurrent-create
    ``EntityAlreadyExists`` race is re-verified the same way. All calls go through
    the :func:`aws.run_aws` chokepoint.

    Residual (see security model in ``docs/system-specs/modules/cloud.md``):
    the first ``create-policy``
    is still a first-write race for *availability* — an attacker could seed a
    boundary that then fails our content check, blocking launches (a DoS, not an
    escalation: a mismatched boundary is refused, and can never under-cap a role).
    Operators who want to eliminate even that pre-create the boundary as an admin
    (``kirocrew cloud iam-boundary``) and drop the ``iam:CreatePolicy`` grant.
    """
    from kiro_crew.cloud import iam

    account = _require_account(profile, region)
    partition = iam.partition_for_region(region)
    return _ensure_boundary(
        name=iam.BOUNDARY_NAME,
        arn=iam.boundary_arn(account, partition),
        expected=iam.boundary_policy_document(account, partition),
        description=(
            "Kiro Crew EC2 instance permissions ceiling (SSM core + launcher source read)."
        ),
        profile=profile,
        region=region,
        previous=iam.previous_boundary_documents(account, partition),
    )


def ensure_instance_kms_boundary(profile: str = "", region: str = "", create: bool = False) -> str:
    """Verify (and, for the admin step only, create) the OPT-IN KMS-session boundary.

    Only a launch with ``--ssm-kms-key`` or ``kirocrew cloud iam-boundary --ssm-kms``
    reaches this: a default launch never names, creates or reads
    ``kirocrew-ec2-kms-boundary``. The content is the base instance boundary plus
    the Session Manager KMS decrypt (:func:`iam.kms_boundary_policy_document`), and
    it goes through the same verify-before-reuse :func:`_ensure_boundary`
    sequence, so a drifted policy at this name is refused, never reused.

    A launch passes ``create=False``. The launcher policy grants no
    ``iam:CreatePolicy`` on this name, because in an account that never opts in the
    name would stay unclaimed: a leaked launcher credential could create a
    permissive policy there and then a role capped by it. So only an admin creates
    it (``iam-boundary --ssm-kms`` passes ``create=True``), and a launch that finds
    it absent names that step.
    """
    from kiro_crew.cloud import iam

    account = _require_account(profile, region)
    partition = iam.partition_for_region(region)
    return _ensure_boundary(
        name=iam.KMS_BOUNDARY_NAME,
        arn=iam.kms_boundary_arn(account, partition),
        expected=iam.kms_boundary_policy_document(account, partition),
        description=(
            "Kiro Crew EC2 instance permissions ceiling (SSM core + launcher source "
            "read + KMS for encrypted Session Manager)."
        ),
        profile=profile,
        region=region,
        admin_step="" if create else "kirocrew cloud iam-boundary --ssm-kms",
        previous=iam.previous_kms_boundary_documents(account, partition),
        upgrade_step=KMS_UPGRADE_STEP,
    )


def ensure_crew_boundary(profile: str = "", region: str = "") -> str:
    """Create (once, idempotently) the shared Fargate crew boundary; return its ARN.

    The creator T3 asked for, and the reason ``kirocrew-fargate-crew.yaml`` can
    REQUIRE a boundary instead of defaulting to none. Same create-once,
    never-re-versioned contract as the instance boundary, and the SAME fail-closed
    content check (:func:`_verify_boundary_content`) reached through the same
    :func:`_ensure_boundary` sequence -- not a second copy of it. So an existing
    policy at this name is reused only when its content is exactly ours; a
    permissive one seeded there is refused rather than trusted to cap nothing.

    The document takes no account: the crew ceiling is content-fixed
    (:func:`iam.crew_boundary_policy_document`), so one policy serves every account
    and every region. The ARN still embeds the account, which is why this resolves
    it.
    """
    from kiro_crew.cloud import iam

    account = _require_account(profile, region)
    partition = iam.partition_for_region(region)
    return _ensure_boundary(
        name=iam.CREW_BOUNDARY_NAME,
        arn=iam.crew_boundary_arn(account, partition),
        expected=iam.crew_boundary_policy_document(),
        description=("Kiro Crew Fargate crew permissions ceiling (the four SSM channel actions)."),
        profile=profile,
        region=region,
    )


def ensure_crew_exec_boundary(profile: str = "", region: str = "") -> str:
    """Create (once, idempotently) the Fargate execution-role boundary; return its ARN.

    A THIRD boundary because a boundary caps to the intersection of the identity
    policy and the ceiling. The execution role fetches the crew's secret and opens
    its log stream BEFORE the container starts, so capping it with the task role's
    four ``ssmmessages`` actions denies both and the task never launches. Sizing one
    ceiling to cover both roles would instead be the union, which hands the task
    role the secret read that keeping it off the container exists to prevent.

    Same create-once contract and the same fail-closed content check as its two
    siblings, through the same :func:`_ensure_boundary`.
    """
    from kiro_crew.cloud import iam

    account = _require_account(profile, region)
    partition = iam.partition_for_region(region)
    return _ensure_boundary(
        name=iam.CREW_EXEC_BOUNDARY_NAME,
        arn=iam.crew_exec_boundary_arn(account, partition),
        expected=iam.crew_exec_boundary_policy_document(),
        description=(
            "Kiro Crew Fargate execution-role ceiling (crew secret read, log stream, ECR pull)."
        ),
        profile=profile,
        region=region,
    )


def _require_account(profile: str, region: str) -> str:
    """The caller's account id, or refuse: every boundary ARN embeds it."""
    account = _account_id(profile, region)
    if not account:
        raise aws.AWSError(
            "could not resolve the AWS account id (sts:GetCallerIdentity) — "
            "check your credentials/profile and retry.",
            action="sts:GetCallerIdentity",
        )
    return account


def _ensure_boundary(
    *,
    name: str,
    arn: str,
    expected: dict,
    description: str,
    profile: str,
    region: str,
    admin_step: str = "",
    previous: "list[dict] | tuple[dict, ...]" = (),
    upgrade_step: str = "",
) -> str:
    """Create-once-and-verify, shared by every permissions boundary this launcher owns.

    ``admin_step`` set means this caller must NOT create the boundary: an absent
    one is refused with that command named, and an existing one is still verified.
    ``previous`` lists earlier contents an admin may upgrade in place; an existing
    boundary holding one is still refused, but the refusal names ``upgrade_step``.

    ONE copy of the sequence rather than one per lane, because the ORDER here is
    the security property and not an implementation detail: an existing policy is
    verified BEFORE it is reused, a lost create race is verified on the way back,
    and only a failure that is neither of those is surfaced as an error. A second
    lane reimplementing this would be free to get that order wrong, and reusing
    first while verifying later caps nothing for the width of the window.

    IAM is a global service; ``--region`` is harmless but passed for consistency.
    """
    import json as _json

    # Already present? VERIFY its content matches our fixed document before reusing
    # it (a permissive boundary seeded at this name must NOT be trusted to cap
    # anything).
    rc, _out, read_err = aws.run_aws(["iam", "get-policy", "--policy-arn", arn], profile, region)
    if rc == 0:
        _verify_boundary_content(arn, name, expected, profile, region, previous, upgrade_step)
        return arn

    # A DENIED read is not an absent boundary, and the two need different remedies.
    # Continuing to create-policy here reports whatever THAT call is denied — the
    # create verb — so an operator who lacks only the read grant is told to add
    # `iam:CreatePolicy`, which neither fixes the launch nor is a grant they want.
    # Name the verb actually missing instead. A boundary that genuinely does not
    # exist answers NoSuchEntity rather than AccessDenied, so it still falls
    # through to the create below.
    if aws.is_access_denied(read_err):
        read_missing = aws.map_missing_action(read_err) or "iam:GetPolicy"
        summary = (
            f"could not read the permissions boundary '{name}': "
            f"{aws.grant_remedy(read_missing, read_err or '')}"
        )
        raise aws.AWSError(
            f"{summary} — {(read_err or '').strip()[:300]}",
            action="iam:GetPolicy",
            missing_action=read_missing,
            returncode=rc,
            stderr=read_err or "",
            summary=summary,
            detail=(read_err or "").strip(),
        )

    # Absent, and this caller may not create it: refuse with the admin step that
    # can. The launcher policy grants no iam:CreatePolicy on such a name, so a
    # create here would only be denied.
    if admin_step:
        lead = (
            f"could not find the permissions boundary '{name}' (an AWS admin creates "
            f"it once for this account with `{admin_step}`)"
        )
        absent = aws.service_error_code(read_err or "") == "NoSuchEntity"
        raise aws.AWSError(
            f"{lead}: {(read_err or '').strip()[:300]}",
            action="iam:GetPolicy",
            returncode=rc,
            stderr=read_err or "",
            summary=lead if absent else "",
            detail=(read_err or "").strip() if absent else "",
        )

    # Not present → create it once from the content-fixed document.
    create = [
        "iam",
        "create-policy",
        "--policy-name",
        name,
        "--description",
        description,
        "--policy-document",
        _json.dumps(expected),
    ]
    rc, _out, err = aws.run_aws(create, profile, region)
    if rc == 0:
        _audit_iam_policy_change("iam.create-policy", arn, "allowed")
        return arn
    # A concurrent launch (or a prior create) may have won the race between our
    # get-policy and create-policy — the boundary now exists, but we must VERIFY
    # its content matches ours before trusting it (the racer could have seeded a
    # permissive one). Fail closed on mismatch.
    if "EntityAlreadyExists" in (err or ""):
        _verify_boundary_content(arn, name, expected, profile, region, previous, upgrade_step)
        return arn
    # Any other failure (AccessDenied, throttling) is real — surface it with the
    # precise missing action so the user knows what to grant. The admin step is
    # named BEFORE the raw AWS text: it is the remedy for a launcher whose policy
    # has had iam:CreatePolicy removed, and a caller that keeps only the head of
    # the message still shows it.
    missing = aws.map_missing_action(err)
    hint = f" — {aws.grant_remedy(missing, err, see_policy=False)}" if missing else ""
    _audit_iam_policy_change("iam.create-policy", arn, "denied", error=(err or "").strip()[:300])
    lead = (
        f"could not create the permissions boundary '{name}' (an AWS admin can "
        "create it once for this account with `kirocrew cloud iam-boundary`)"
    )
    raise aws.AWSError(
        f"{lead}: {(err or '').strip()[:300]}{hint}",
        action="iam:CreatePolicy",
        missing_action=missing,
        returncode=rc,
        stderr=err or "",
        summary=f"{lead}{hint}" if missing else "",
        detail=(err or "").strip() if missing else "",
    )


def _verify_boundary_content(
    arn: str,
    name: str,
    expected: dict,
    profile: str,
    region: str,
    previous: "list[dict] | tuple[dict, ...]" = (),
    upgrade_step: str = "",
) -> None:
    """Fail closed unless the existing boundary's default version equals our fixed doc.

    A boundary holding exactly one of ``previous`` is first upgraded in place with
    :func:`upgrade_boundary`, which only works for a caller allowed to re-version
    it: a human terminal whose credentials hold ``iam:CreatePolicyVersion``. The
    launcher policy never grants that, so a launcher-only credential (or an agent
    session) gets the refusal naming ``upgrade_step`` instead.

    Shared by BOTH boundaries (``kirocrew-ec2-boundary`` and
    ``kirocrew-crew-boundary``) rather than copied per lane: the fail-closed
    comparison is the control that makes a create-once boundary trustworthy, so a
    second copy of it is a second place for the check to rot. The caller supplies
    the policy *name* (for the operator-facing message) and the *expected*
    document; everything else here is lane-independent.

    An existing policy at the fixed name must ONLY be reused if its content is
    exactly *expected* — otherwise a permissive boundary seeded there (first-write
    race, or a hand-created one) would silently cap nothing while the launcher
    creates/passes roles bounded by it. Fetches the default policy version and
    compares semantically (order-insensitive via canonical JSON). Raises
    :class:`aws.AWSError` on mismatch or if the content can't be read.

    A boundary holding one of ``previous`` (what this launcher created before an
    edition widened the document) is refused too, because the new launch would
    attach policies it caps away, but the message names the admin step that
    upgrades it rather than telling the operator to delete it.
    """
    actual = _read_boundary_document(arn, name, profile, region)
    if _canonical(actual) == _canonical(expected):
        return
    if any(_canonical(actual) == _canonical(doc) for doc in previous):
        try:
            upgrade_boundary(
                name=name,
                arn=arn,
                expected=expected,
                previous=previous,
                profile=profile,
                region=region,
            )
        except (aws.AWSError, aws.CloudActionDenied) as exc:
            logger.info("automatic upgrade of boundary %s refused: %s", name, exc)
            raise aws.AWSError(
                f"the permissions boundary '{name}' holds what an earlier version of "
                "Kiro Crew created, and this build's instance role needs the newer "
                "contents. An AWS admin upgrades it once for this account with "
                f"`{upgrade_step or UPGRADE_STEP}`, then retry.",
                action="iam:GetPolicyVersion",
            ) from exc
        print(
            f"Upgraded the permissions boundary '{name}' to this build's document.",
            file=sys.stderr,
        )
        return
    raise aws.AWSError(
        f"An IAM policy named '{name}' already exists in this AWS account, but its "
        "contents differ from what this version of Kiro Crew needs, so it is not "
        "used. Delete that policy (or ask your AWS admin to) and retry: Kiro Crew "
        "then creates it again, or names the admin step that does.",
        action="iam:GetPolicyVersion",
    )


def _read_boundary_document(arn: str, name: str, profile: str, region: str) -> dict:
    """The document of the boundary's DEFAULT version; refuse when it cannot be read."""
    ver = aws.checked_json(
        ["iam", "get-policy", "--policy-arn", arn],
        profile,
        region,
        action="iam:GetPolicy",
    )
    default_version = ""
    if isinstance(ver, dict):
        default_version = ver.get("Policy", {}).get("DefaultVersionId", "")
    if not default_version:
        raise aws.AWSError(
            f"could not determine the default version of the existing boundary "
            f"'{name}' — refusing to reuse an unverifiable ceiling.",
            action="iam:GetPolicy",
        )
    doc_resp = aws.checked_json(
        ["iam", "get-policy-version", "--policy-arn", arn, "--version-id", default_version],
        profile,
        region,
        action="iam:GetPolicyVersion",
    )
    actual: dict = {}
    if isinstance(doc_resp, dict):
        actual = doc_resp.get("PolicyVersion", {}).get("Document", {})
    # The CLI returns the Document as a decoded JSON object (not URL-encoded) with
    # --output json. Callers compare it canonically (sorted keys).
    return actual


def _canonical(doc: object) -> str:
    """Order-insensitive canonical JSON for semantic policy-document comparison."""
    import json as _json

    return _json.dumps(doc, sort_keys=True, separators=(",", ":"))


#: What :func:`upgrade_boundary` did: nothing to do, or a new default version.
UPGRADE_CURRENT = "current"
UPGRADE_UPGRADED = "upgraded"

#: The admin commands that upgrade, or create, each instance boundary. The KMS one
#: needs ``--ssm-kms``: without it the step touches the default boundary only.
UPGRADE_STEP = "kirocrew cloud iam-boundary --upgrade"
KMS_UPGRADE_STEP = "kirocrew cloud iam-boundary --upgrade --ssm-kms"


def upgrade_instance_boundary(profile: str = "", region: str = "", kms: bool = False) -> str:
    """Bring an existing instance boundary up to this build's document (admin only).

    The one-time step for an account whose ``kirocrew-ec2-boundary`` (or, with
    ``kms``, ``kirocrew-ec2-kms-boundary``) was created before an edition added
    ``cloud_instance_policy`` statements. Returns :data:`UPGRADE_CURRENT` or
    :data:`UPGRADE_UPGRADED`; raises :class:`aws.AWSError` otherwise.
    """
    from kiro_crew.cloud import iam

    account = _require_account(profile, region)
    partition = iam.partition_for_region(region)
    if kms:
        return upgrade_boundary(
            name=iam.KMS_BOUNDARY_NAME,
            arn=iam.kms_boundary_arn(account, partition),
            expected=iam.kms_boundary_policy_document(account, partition),
            previous=iam.previous_kms_boundary_documents(account, partition),
            profile=profile,
            region=region,
            create_step="kirocrew cloud iam-boundary --ssm-kms",
        )
    return upgrade_boundary(
        name=iam.BOUNDARY_NAME,
        arn=iam.boundary_arn(account, partition),
        expected=iam.boundary_policy_document(account, partition),
        previous=iam.previous_boundary_documents(account, partition),
        profile=profile,
        region=region,
    )


def upgrade_boundary(
    *,
    name: str,
    arn: str,
    expected: dict,
    previous: "list[dict] | tuple[dict, ...]",
    profile: str,
    region: str,
    create_step: str = "kirocrew cloud iam-boundary",
) -> str:
    """Re-version a boundary ONLY when it holds an earlier document this launcher made.

    The launcher policy grants no ``iam:CreatePolicyVersion``, and that stays true:
    this runs with an admin's credentials, from a terminal (refused in an agent
    session), and keeps the create-once property for everything else. A boundary
    whose content is neither the current document nor one of ``previous`` is
    refused unchanged: someone edited it, and overwriting it would hide that.

    The new version is created as the default and then read back through the same
    verify the launch uses, so a reported upgrade is one a launch will accept.
    """
    import json as _json

    aws.assert_human_action("iam:CreatePolicyVersion")
    rc, _out, read_err = aws.run_aws(["iam", "get-policy", "--policy-arn", arn], profile, region)
    if rc != 0:
        raise aws.AWSError(
            f"could not read the permissions boundary '{name}' to upgrade it "
            f"(create it with `{create_step}`): {(read_err or '').strip()[:300]}",
            action="iam:GetPolicy",
            missing_action=aws.map_missing_action(read_err),
            returncode=rc,
            stderr=read_err or "",
        )
    actual = _canonical(_read_boundary_document(arn, name, profile, region))
    if actual == _canonical(expected):
        return UPGRADE_CURRENT
    if not any(actual == _canonical(doc) for doc in previous):
        raise aws.AWSError(
            f"the permissions boundary '{name}' holds neither this build's document "
            "nor an earlier one this launcher created — refusing to overwrite it. "
            "Someone changed it by hand; review that change before replacing it.",
            action="iam:GetPolicyVersion",
        )
    create = [
        "iam",
        "create-policy-version",
        "--policy-arn",
        arn,
        "--policy-document",
        _json.dumps(expected),
        "--set-as-default",
    ]
    rc, _out, err = aws.run_aws(create, profile, region)
    if rc != 0:
        _audit_iam_policy_change(
            "iam.create-policy-version", arn, "denied", error=(err or "").strip()[:300]
        )
        hint = ""
        if "LimitExceeded" in (err or ""):
            hint = (
                " — the policy already has five versions; delete a non-default one "
                "(`aws iam delete-policy-version`) and retry"
            )
        else:
            missing = aws.map_missing_action(err)
            hint = f" — {aws.grant_remedy(missing, err, see_policy=False)}" if missing else ""
        raise aws.AWSError(
            f"could not upgrade the permissions boundary '{name}': "
            f"{(err or '').strip()[:300]}{hint}",
            action="iam:CreatePolicyVersion",
            missing_action=aws.map_missing_action(err),
            returncode=rc,
            stderr=err or "",
        )
    _audit_iam_policy_change("iam.create-policy-version", arn, "allowed")
    _verify_boundary_content(arn, name, expected, profile, region)
    return UPGRADE_UPGRADED


def delete_instance_boundary(profile: str = "", region: str = "") -> dict:
    """Delete the shared instance permissions boundary (admin/cleanup only).

    NOT part of normal teardown — the boundary is account-shared and long-lived
    (other launches' roles reference it). Exposed for a pristine-account cleanup
    and for tests. Returns ``{"removed": bool, "arn": str, "error": str}``. Never
    raises. NB: IAM refuses to delete a policy still attached as a boundary, so
    call this only after every kirocrew-ec2-* role is gone.
    """
    from kiro_crew.cloud import iam

    account = _account_id(profile, region)
    partition = iam.partition_for_region(region)
    if not account:
        return {"removed": False, "arn": "", "error": "could not resolve account id"}
    arn = iam.boundary_arn(account, partition)
    rc, _out, err = aws.run_aws(["iam", "delete-policy", "--policy-arn", arn], profile, region)
    if rc == 0 or "NoSuchEntity" in (err or ""):
        _audit_iam_policy_change("iam.delete-policy", arn, "allowed")
        return {"removed": True, "arn": arn, "error": ""}
    _audit_iam_policy_change("iam.delete-policy", arn, "denied", error=(err or "").strip()[:300])
    return {"removed": False, "arn": arn, "error": (err or "").strip()}


#: S3's answers to a conditional upload when the key already exists, or another upload to it
#: is running.
_KEY_TAKEN_CODES = frozenset({"PreconditionFailed", "ConditionalRequestConflict"})


class SourceKeyTaken(aws.AWSError):
    """Another launch's archive is already under this launch's key; it was kept."""


def _archive_digest(bucket: str, key: str, account: str, profile: str, region: str) -> str:
    """The SHA-256 S3 keeps for *key*, in base64; ``""`` when it cannot be read."""
    head = ["s3api", "head-object", "--bucket", bucket, "--key", key]
    head += ["--checksum-mode", "ENABLED", "--expected-bucket-owner", account]
    try:
        answer = aws.checked_json(head, profile, region, action="s3:GetObject")
    except aws.AWSError as exc:
        logger.info("could not read the source archive already at %s: %s", key, exc)
        return ""
    return str(answer.get("ChecksumSHA256") or "") if isinstance(answer, dict) else ""


def upload_source(
    tag: str, profile: str = "", region: str = "", *, new_only: bool = False, key: str = ""
) -> tuple[str, str]:
    """Build + upload the source tarball for ``tag``. Returns (bucket, key).

    ``new_only`` is for a launch with a fresh tag: S3 keeps an archive already under the
    key. One with other bytes is another launch's, and raises :class:`SourceKeyTaken`. One
    with this launch's bytes is this upload: the CLI sends again when an answer is lost,
    and the second send meets the first.

    *key* overrides the object key (``<tag>/kirocrew-src.tar.gz``) for a lane whose host
    reads only under a prefix of its own (the Lightsail lane).
    """
    bucket = ensure_bucket(profile, region)
    key = key or f"{tag}/{SOURCE_KEY_NAME}"
    # Pin the upload to OUR account too: ensure_bucket's head/create pins the
    # owner, but a delete+recreate race between that check and this upload could
    # otherwise land the (proprietary) source in a bucket squatted in another
    # account. --expected-bucket-owner makes S3 return 403 in that case so we
    # fail closed rather than ship code to a stranger. We use the low-level
    # `s3api put-object` (NOT `s3 cp`): only s3api accepts --expected-bucket-owner;
    # the high-level `aws s3` commands reject it as an unknown option. Derive the
    # account from the (fail-closed-resolved) bucket name — NOT a second
    # sts:get-caller-identity, whose transient "" would silently DROP the pin and
    # ship source without owner verification. ensure_bucket already fails closed
    # if the account can't resolve, so a well-formed bucket name here guarantees
    # a real account id; fail closed if it somehow isn't.
    account = _account_from_bucket(bucket)
    if not account:
        raise aws.AWSError(
            "could not derive the account id from the launcher bucket name "
            f"'{bucket}' — refusing to upload source without an "
            "--expected-bucket-owner pin (anti-squat safety).",
            action="s3:PutObject",
        )
    staged = build_source_tarball()
    try:
        put = [
            "s3api",
            "put-object",
            "--bucket",
            bucket,
            "--key",
            key,
            "--body",
            str(staged.path),
            # Pin the BYTES, not the path. The CLI re-opens --body by name after
            # this process wrote and closed it, so between those two moments the
            # name can come to mean a different file — and every check we could
            # run lands BEFORE the CLI's open, which is the wrong side of the
            # window. This digest was taken as the tarball was written
            # (`_write_tar_gz`), so S3 compares it against what it actually
            # received and returns an error instead of storing a tarball this
            # launcher did not build. The check therefore sits downstream of the
            # open, the one place a pre-flight inspection cannot reach.
            #
            # Deliberately NOT paired with --checksum-algorithm: that flag asks
            # the CLI to compute the digest itself, which would hash whatever it
            # re-opened and certify a substitution instead of catching it. S3
            # infers SHA256 from the header name, so the value alone is the pin.
            "--checksum-sha256",
            staged.sha256,
            "--expected-bucket-owner",
            account,
        ]
        condition = ["--if-none-match", "*"] if new_only else []
        try:
            aws.checked([*put, *condition], profile, region, action="s3:PutObject", timeout=300)
        except aws.AWSError as exc:
            # An AWS CLI from before S3's conditional writes refuses the option and sends
            # nothing. Without it the upload could replace another launch's archive.
            if condition and "Unknown options: --if-none-match" in exc.stderr:
                raise aws.AWSError(
                    "this AWS CLI is too old to upload the source safely (it does not know "
                    "`s3api put-object --if-none-match`): update the AWS CLI and launch again",
                    action="s3:PutObject",
                    returncode=exc.returncode,
                    stderr=exc.stderr,
                ) from exc
            if condition and aws.service_error_code(exc.stderr) in _KEY_TAKEN_CODES:
                stored = _archive_digest(bucket, key, account, profile, region)
                if not stored:
                    raise
                if stored != staged.sha256:
                    raise SourceKeyTaken(
                        f"another launch's source is already at {key}", action="s3:PutObject"
                    ) from exc
            else:
                raise
    finally:
        try:
            staged.path.unlink()
        except OSError:
            pass
    return bucket, key


def _stored_versions(answer: str) -> bool:
    """Whether ``delete-object``'s *answer* says the bucket keeps versions of the key."""
    try:
        said = json.loads(answer or "{}")
    except ValueError:
        return True
    return not isinstance(said, dict) or bool(said.get("VersionId") or said.get("DeleteMarker"))


def _delete_versions(
    rm: list[str], bucket: str, key: str, account: str, profile: str, region: str
) -> tuple[int, str]:
    """Delete every version and delete marker of *key*: ``(rc, stderr)`` of the first failure."""
    listing = ["s3api", "list-object-versions", "--bucket", bucket, "--prefix", key]
    listing += ["--expected-bucket-owner", account]
    try:
        data = aws.checked_json(listing, profile, region, action="s3:ListBucketVersions")
    except aws.AWSError as exc:
        return exc.returncode or 1, exc.stderr or str(exc)
    data = data if isinstance(data, dict) else {}
    rows = [*(data.get("Versions") or []), *(data.get("DeleteMarkers") or [])]
    for row in rows:
        ours = isinstance(row, dict) and row.get("Key") == key
        version = str(row.get("VersionId") or "") if ours else ""
        if version:
            rc, _out, err = aws.run_aws([*rm, "--version-id", version], profile, region)
            if rc != 0:
                return rc, err
    return 0, ""


def delete_source(
    tag: str, profile: str = "", region: str = "", *, key: str = "", all_versions: bool = False
) -> dict:
    """Remove a launch's uploaded source object (part of teardown).

    *all_versions* also deletes every stored version of the key and its delete markers,
    so a bucket the owner put versioning on keeps no copy of the archive.

    Returns ``{"removed": bool, "uri": str, "error": str}``. ``s3api delete-object``
    succeeds silently even when the key is already gone, and answers ``NoSuchBucket``
    when no launch ever uploaded source (only an upload creates the bucket): both
    count as removed, and the second also sets ``no_bucket``. The shared bucket itself
    is never deleted. Any other non-zero rc is a real failure (denied, wrong owner)
    the caller should surface — teardown must not silently leave a private source
    tarball (and its storage cost) behind.
    Never raises: the stack is already deleted by the time this runs, so a
    dangling object is a warning, not a fatal error.
    """
    from kiro_crew.cloud import ec2

    # Re-assert the tag charset here: this composes an S3 URI, and the
    # tag-is-always-validated invariant shouldn't depend on the caller.
    tag = ec2.validate_tag(tag)
    bucket = bucket_name(profile, region)
    key = key or f"{tag}/{SOURCE_KEY_NAME}"
    uri = f"s3://{bucket}/{key}"
    # Pin the delete to OUR account for the same anti-squat reason as the upload:
    # if the deterministic bucket name were recreated in another account, an
    # unpinned delete would silently succeed against the stranger's empty bucket,
    # masking the fact that our object was never cleaned up. Use the low-level
    # `s3api delete-object` — only s3api accepts --expected-bucket-owner (the
    # high-level `aws s3 rm` rejects it as an unknown option). Derive the account
    # from the bucket name (NOT a second sts:get-caller-identity, whose transient
    # "" would silently DROP the pin). If it can't be derived (bucket_name fell
    # back to `kirocrew-src-unknown-*` because the account didn't resolve), fail
    # closed with removed=False rather than issue an unpinned delete against a
    # possibly-foreign bucket.
    account = _account_from_bucket(bucket)
    if not account:
        return {
            "removed": False,
            "uri": uri,
            "error": (
                "could not resolve the account id to pin --expected-bucket-owner; "
                f"skipped unpinned delete of {uri} (anti-squat safety)."
            ),
        }
    rm = [
        "s3api",
        "delete-object",
        "--bucket",
        bucket,
        "--key",
        key,
        "--expected-bucket-owner",
        account,
    ]
    rc, _out, err = aws.run_aws(rm, profile, region)
    # The code only: a denial's message quotes the object ARN, and the tag in it may spell this.
    no_bucket = rc != 0 and aws.service_error_code(err or "") == "NoSuchBucket"
    # The delete names a version or a marker only in a bucket with versioning; elsewhere
    # nothing else is stored, and the listing needs a grant an earlier policy lacks.
    if rc == 0 and all_versions and _stored_versions(_out):
        rc, err = _delete_versions(rm, bucket, key, account, profile, region)
    removed = rc == 0 or no_bucket
    return {
        "removed": removed,
        "uri": uri,
        "error": "" if removed else (err or "").strip(),
        "no_bucket": no_bucket,
    }


def discard_source(tag: str, profile: str = "", region: str = "") -> str:
    """:func:`delete_source` for a cleanup nobody is waiting on. Never raises.

    ``""`` once the archive is gone. Else one sentence naming what may be left, also
    logged as a warning, for the caller to show the owner.
    """
    try:
        res: Any = delete_source(tag, profile, region)
    except Exception as exc:  # noqa: BLE001 - reported, never raised into a teardown
        res = {"removed": False, "uri": "", "error": str(exc)}
    if not isinstance(res, dict) or res.get("removed", True):
        return ""
    uri = str(res.get("uri") or "")
    what = uri or f"under {tag}/ in your {_BUCKET_PREFIX}* bucket"
    remedy = f"; remove it with: aws s3 rm {uri}" if uri else ""
    logger.warning(
        "Could not remove the uploaded source archive %s: %s", what, res.get("error") or "refused"
    )
    return (
        f"The source archive uploaded for {tag} could not be deleted and may still be in "
        f"S3 ({what}){remedy}"
    )
