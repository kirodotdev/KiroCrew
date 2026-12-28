"""STAGE for built-in adoption: fetch a pinned tree, and verify it without trusting it.

Two fetch paths, one verification:

- **git** through the catalog's own credential-free, ``strict``-sandbox clone
  (``registry_pipeline.checkout._git_clone_or_pull`` with ``index_originated=True``),
  into ``app-sources/<name>/``;
- **archive**: the codeload tarball of the pinned commit, with redirects refused,
  a read cap and the wheel-pinned ``archiveSha256``.

Either artifact is only ever used through :func:`materialize_verified_tree`, which
copies it into a caller-owned directory and computes :func:`adoption_tree_digest`
ON THAT COPY. A staged tree that changed after it was fetched therefore fails
``tree_digest_mismatch`` and is never executed.

Nothing here names an app. Owning spec: app-kit-platform.md § Former built-in
adoption.
"""

from __future__ import annotations

import errno
import hashlib
import logging
import os
import shutil
import socket
import stat
import tarfile
import tempfile
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from kiro_crew import platform_compat
from kiro_crew.apps.builtin_adoption_pins import AdoptionPin
from kiro_crew.asset_downloader import sweep_stale_staging
from kiro_crew.atomic_write import replace_with_retry

logger = logging.getLogger(__name__)

#: Download deadline for one archive GET, seconds.
ARCHIVE_TIMEOUT = 60
#: Read cap on the archive body and on a tree's total file bytes.
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_TREE_BYTES = 64 * 1024 * 1024
#: Upper bound on the regular files one pinned tree may hold.
MAX_TREE_FILES = 5000

_CHUNK = 1024 * 1024
#: An archive's staging name is ``.<archive>`` and this, then mkstemp's random characters.
_PART = ".part-"
_MKSTEMP_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")
#: Separator of a tree-relative path: tar member names and the tree digest use "/"
#: on every OS, and ``Path.joinpath`` rebuilds a native path from its parts.
_REL_SEP = "/"

StagedKind = Literal["git", "archive"]


class AdoptionRefused(Exception):
    """A deterministic or transient refusal, carrying its ``AdoptionReasonCode``."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class StagedArtifact:
    """Where STAGE left a fetched pin: a git checkout or a verified archive file."""

    kind: StagedKind
    path: Path


@dataclass(frozen=True)
class StageResult:
    """The outcome of :func:`stage_pin`. ``code`` is empty on success."""

    staged: StagedArtifact | None
    code: str = ""
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.staged is not None and not self.code


# --------------------------------------------------------------------------- #
# The tree digest (shared by STAGE, APPLY and scripts/adoption_pin.py)
# --------------------------------------------------------------------------- #


def _reserved_component(part: str) -> bool:
    from kiro_crew.constants import WINDOWS_DEVICE_STEMS

    stem = part.split(".", 1)[0].rstrip(" ").casefold()
    return part[-1] in ". " or stem in WINDOWS_DEVICE_STEMS


def _check_portable(rel: str, seen_folded: dict[str, str]) -> None:
    """Refuse a relative path that does not survive every supported filesystem."""
    if "\\" in rel or ":" in rel:
        raise AdoptionRefused("tree_unportable_name", rel)
    for part in rel.split(_REL_SEP):
        if not part or part in (".", "..") or _reserved_component(part):
            raise AdoptionRefused("tree_unportable_name", rel)
    folded = rel.casefold()
    other = seen_folded.get(folded)
    if other is not None and other != rel:
        raise AdoptionRefused("tree_unportable_name", f"{rel} collides with {other}")
    seen_folded[folded] = rel


def _walk_tree(root: Path) -> list[tuple[str, Path]]:
    """``(relative posix path, absolute path)`` for every regular file under *root*.

    Never follows a link: a symlink, a junction or any non-regular entry refuses
    the whole tree. Only the top-level ``.git`` directory is skipped. Paths are
    checked for portability and the tree for its size bounds.
    """
    from kiro_crew.platform_compat import is_link_or_junction

    if is_link_or_junction(root):
        raise AdoptionRefused("tree_has_link", ".")
    files: list[tuple[str, Path]] = []
    seen_folded: dict[str, str] = {}
    total = 0
    stack: list[tuple[Path, str]] = [(root, "")]
    while stack:
        directory, prefix = stack.pop()
        try:
            with os.scandir(directory) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            raise AdoptionRefused("tree_has_link", f"{prefix or '.'}: {exc}") from exc
        for entry in entries:
            if not prefix and entry.name == ".git":
                continue
            rel = f"{prefix}{entry.name}"
            _check_portable(rel, seen_folded)
            if entry.is_symlink() or is_link_or_junction(entry.path):
                raise AdoptionRefused("tree_has_link", rel)
            mode = entry.stat(follow_symlinks=False).st_mode
            if stat.S_ISDIR(mode):
                stack.append((Path(entry.path), f"{rel}/"))
            elif stat.S_ISREG(mode):
                files.append((rel, Path(entry.path)))
                total += entry.stat(follow_symlinks=False).st_size
                if len(files) > MAX_TREE_FILES or total > MAX_TREE_BYTES:
                    raise AdoptionRefused("tree_too_large", rel)
            else:
                raise AdoptionRefused("tree_has_link", rel)
    return files


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def digest_entries(entries: list[tuple[str, str]]) -> str:
    """The tree digest of ``(relative posix path, file sha256)`` pairs."""
    encoded = sorted((rel.encode("utf-8"), file_hash) for rel, file_hash in entries)
    return hashlib.sha256(
        b"".join(rel + b"\0" + file_hash.encode("ascii") + b"\n" for rel, file_hash in encoded)
    ).hexdigest()


def adoption_tree_digest(root: Path) -> str:
    """The path-independent digest of the app tree at *root*. Blocking.

    File modes are not part of it (Windows has none). Raises :class:`AdoptionRefused`
    for a link, an unportable name or an oversized tree.
    """
    return digest_entries([(rel, _file_sha256(path)) for rel, path in _walk_tree(root)])


# --------------------------------------------------------------------------- #
# Materializing a staged artifact into a caller-owned directory
# --------------------------------------------------------------------------- #


def _copy_checkout(source: Path, dest: Path) -> None:
    """Copy the regular files of the checkout at *source* into *dest*.

    Where a tree can be walked through descriptors, nothing is reached by name
    after the root is opened: the root's chain is pinned and every directory and
    file is opened relative to its parent without following a link, so an entry
    swapped for a link after it was listed refuses (``tree_has_link``) instead of
    being followed. Elsewhere (Windows) each file is opened without following a
    reparse point. A full disk is ``disk_full``, which is retried.
    """
    from kiro_crew.pinned_fs import supports_pinned_tree_walk

    try:
        if supports_pinned_tree_walk():
            _copy_checkout_pinned(source, dest)
        else:
            _copy_checkout_by_name(source, dest)
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise AdoptionRefused("disk_full", str(exc)) from exc
        raise


def _copy_checkout_by_name(source: Path, dest: Path) -> None:
    """The copy without a descriptor walk; a file swapped for a link refuses at its open."""
    from kiro_crew.jsonl_util import open_regular_nofollow

    for rel, path in _walk_tree(source):
        target = dest.joinpath(*rel.split(_REL_SEP))
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open_regular_nofollow(path, max_bytes=MAX_TREE_BYTES) as src:
                with open(target, "xb") as out:
                    shutil.copyfileobj(src, out, _CHUNK)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.EINVAL):  # a link, or not a regular file
                raise AdoptionRefused("tree_has_link", rel) from exc
            raise


def _open_at(name: str, dir_fd: int, flags: int, rel: str) -> int:
    """Open *name* relative to *dir_fd*; a link or a swapped entry is ``tree_has_link``."""
    try:
        return os.open(name, flags, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.ENXIO):
            raise AdoptionRefused("tree_has_link", rel) from exc
        raise


def _open_root_pinned(source: Path) -> int:
    """*source*'s directory descriptor, with no link anywhere on the chain to it."""
    from kiro_crew.config.loader import config_dir
    from kiro_crew.pinned_fs import PinnedPathRefusal, dir_flags, pin_parent

    home = config_dir()
    try:
        # Below the data home the chain is the expected one, not whatever a link
        # resolves to now, so a component swapped for a link is refused.
        expected = home.resolve().joinpath(*source.relative_to(home).parts)
    except ValueError:
        expected = Path(os.path.realpath(source))
    try:
        parent = pin_parent(str(expected.parent), what="staged checkout")
    except PinnedPathRefusal as exc:
        raise AdoptionRefused("tree_has_link", ".") from exc
    try:
        return _open_at(expected.name, parent, dir_flags(), ".")
    finally:
        os.close(parent)


def _copy_file_at(dir_fd: int, name: str, target: Path, rel: str, total: int) -> int:
    """Copy one regular file opened relative to *dir_fd*; returns the new byte total."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = _open_at(name, dir_fd, flags, rel)
    try:
        src = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with src:
        if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
            raise AdoptionRefused("tree_has_link", rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "xb") as out:
            while chunk := src.read(_CHUNK):
                total += len(chunk)
                if total > MAX_TREE_BYTES:
                    raise AdoptionRefused("tree_too_large", rel)
                out.write(chunk)
    return total


def _copy_checkout_pinned(source: Path, dest: Path) -> None:
    """:func:`_copy_checkout` through directory descriptors (the walk of :func:`_walk_tree`)."""
    from kiro_crew.pinned_fs import close_all, dir_flags

    seen_folded: dict[str, str] = {}
    count = 0
    total = 0
    stack: list[tuple[int, str]] = [(_open_root_pinned(source), "")]
    try:
        while stack:
            fd, prefix = stack.pop()
            try:
                with os.scandir(fd) as it:
                    entries = sorted(it, key=lambda e: e.name)
                for entry in entries:
                    if not prefix and entry.name == ".git":
                        continue
                    rel = f"{prefix}{entry.name}"
                    _check_portable(rel, seen_folded)
                    mode = entry.stat(follow_symlinks=False).st_mode
                    if stat.S_ISDIR(mode):
                        child = _open_at(entry.name, fd, dir_flags(), rel)
                        stack.append((child, f"{rel}/"))
                    elif stat.S_ISREG(mode):
                        count += 1
                        if count > MAX_TREE_FILES:
                            raise AdoptionRefused("tree_too_large", rel)
                        target = dest.joinpath(*rel.split(_REL_SEP))
                        total = _copy_file_at(fd, entry.name, target, rel, total)
                    else:
                        raise AdoptionRefused("tree_has_link", rel)
            finally:
                os.close(fd)
    finally:
        close_all(fd for fd, _prefix in stack)


def _member_relpath(member: tarfile.TarInfo, root: str) -> str | None:
    """*member*'s path below the archive's single top-level directory, or None for it."""
    name = member.name
    if name.startswith("/") or "\\" in name or ":" in name:
        raise AdoptionRefused("tree_unportable_name", name)
    parts = PurePosixPath(name).parts
    if not parts or parts[0] != root or any(p in ("..", "") for p in parts):
        raise AdoptionRefused("tree_unportable_name", name)
    rest = "/".join(parts[1:])
    return rest or None


def _extract_archive(archive: Path, dest: Path, *, root: str) -> None:
    """Write every regular member of *archive* below *dest*, stripping *root*/.

    Members are validated and written one by one rather than through
    ``extractall``: a link, a device, an absolute or ``..`` path, or a member
    outside the single top-level directory refuses the whole archive, and the
    write never follows anything on disk (``open(..., "xb")`` in a fresh dir).
    """
    seen_folded: dict[str, str] = {}
    count = 0
    total = 0
    try:
        with tarfile.open(archive, mode="r:gz") as tar:
            for member in tar:
                if member.type in (tarfile.XHDTYPE, tarfile.XGLTYPE):
                    continue
                rel = _member_relpath(member, root)
                if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                    raise AdoptionRefused("tree_has_link", member.name)
                if rel is None:
                    if not member.isdir():
                        raise AdoptionRefused("tree_unportable_name", member.name)
                    continue
                _check_portable(rel, seen_folded)
                target = dest.joinpath(*rel.split(_REL_SEP))
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if not member.isreg():
                    raise AdoptionRefused("tree_has_link", member.name)
                count += 1
                total += member.size
                if count > MAX_TREE_FILES or total > MAX_TREE_BYTES:
                    raise AdoptionRefused("tree_too_large", member.name)
                stream = tar.extractfile(member)
                if stream is None:
                    raise AdoptionRefused("tree_has_link", member.name)
                target.parent.mkdir(parents=True, exist_ok=True)
                with stream, open(target, "xb") as out:
                    shutil.copyfileobj(stream, out, _CHUNK)
    except (tarfile.TarError, EOFError, OSError) as exc:
        if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
            raise AdoptionRefused("disk_full", str(exc)) from exc
        if isinstance(exc, FileExistsError):
            raise AdoptionRefused("tree_unportable_name", str(exc)) from exc
        raise AdoptionRefused("archive_digest_mismatch", f"unreadable archive: {exc}") from exc


def materialize_verified_tree(pin: AdoptionPin, staged: StagedArtifact, dest: Path) -> None:
    """Copy *staged* into the empty directory *dest* and verify ``treeSha256`` there.

    Blocking. Raises :class:`AdoptionRefused` (``tree_digest_mismatch`` when the copy
    is not the pinned tree). The digest is computed on *dest*, the copy the caller
    owns, so nothing between STAGE and this call can change what gets swapped in.
    """
    dest.mkdir(parents=True, exist_ok=True)
    if any(dest.iterdir()):
        raise ValueError(f"materialize destination {dest} is not empty")
    if staged.kind == "git":
        _copy_checkout(staged.path, dest)
    else:
        if _file_sha256(staged.path) != pin.archive_sha256:
            raise AdoptionRefused("archive_digest_mismatch", staged.path.name)
        _extract_archive(staged.path, dest, root=pin.archive_root)
    digest = adoption_tree_digest(dest)
    if digest != pin.tree_sha256:
        raise AdoptionRefused("tree_digest_mismatch", digest[:12])


# --------------------------------------------------------------------------- #
# STAGE: the network part
# --------------------------------------------------------------------------- #


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Refuse a redirect: codeload answers 200 for a commit, and a 3xx changes origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        raise urllib.error.HTTPError(
            req.full_url, code, f"refusing to follow a redirect to {newurl!r}", headers, fp
        )


def _open_archive(req: urllib.request.Request) -> Any:
    """Open *req* with redirects refused. THE seam the archive download goes through."""
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
    return urllib.request.build_opener(_NoRedirects).open(req, timeout=ARCHIVE_TIMEOUT)


def adoption_dir() -> Path:
    """``<home>/app-adoption/``: the ledger, staged archives and APPLY temp trees."""
    from kiro_crew.config.loader import config_dir

    return config_dir() / "app-adoption"


def _open_pin_archive(pin: AdoptionPin) -> Any:
    """The archive body of *pin*: a harness table's local file, else the codeload GET."""
    if pin.harness_archive:
        try:
            return open(pin.harness_archive, "rb")
        except OSError as exc:
            raise AdoptionRefused("network_unreachable", type(exc).__name__) from exc
    url = pin.archive_url
    if not url.startswith("https://"):
        raise AdoptionRefused("http_status", "archive URL is not https")
    request = urllib.request.Request(url, headers={"User-Agent": "kiro-crew-adoption"})
    return _open_archive(request)


def _is_archive_staging(name: str) -> bool:
    """Whether *name* is a staging file :func:`_download_archive_sync` makes for any pin:
    ``.<archive>.part-`` and mkstemp's eight random characters."""
    archive, _, token = name.rpartition(_PART)
    return (
        archive.startswith(".")
        and archive.endswith(".tar.gz")
        and len(token) == 8
        and all(c in _MKSTEMP_CHARS for c in token)
    )


def _download_archive_sync(pin: AdoptionPin, dest: Path) -> None:
    # A process that ends mid-transfer never runs the `finally` below, for any pin.
    sweep_stale_staging(dest.parent, _is_archive_staging)
    try:
        response = _open_pin_archive(pin)
    except urllib.error.HTTPError as exc:
        code = "commit_not_found" if exc.code in (404, 410) else "http_status"
        raise AdoptionRefused(code, f"HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        timed_out = isinstance(exc.reason, (socket.timeout, TimeoutError))
        raise AdoptionRefused(
            "network_timeout" if timed_out else "network_unreachable", type(exc.reason).__name__
        ) from exc
    except (socket.timeout, TimeoutError) as exc:
        raise AdoptionRefused("network_timeout", "") from exc
    except OSError as exc:
        raise AdoptionRefused("network_unreachable", type(exc).__name__) from exc
    digest = hashlib.sha256()
    # A fresh name opened exclusively: a link planted at a guessable name is never
    # written through.
    handle, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}{_PART}")
    tmp = Path(tmp_name)
    received = 0
    try:
        with response, os.fdopen(handle, "wb") as out:
            # The lock `sweep_stale_staging` probes for; see its docstring.
            platform_compat.try_acquire_lock(handle, exclusive=True)
            while True:
                chunk = response.read(_CHUNK)
                if not chunk:
                    break
                received += len(chunk)
                if received > MAX_ARCHIVE_BYTES:
                    raise AdoptionRefused("tree_too_large", "archive exceeds the read cap")
                digest.update(chunk)
                out.write(chunk)
        if digest.hexdigest() != pin.archive_sha256:
            raise AdoptionRefused("archive_digest_mismatch", "")
        try:
            replace_with_retry(tmp, dest)
        except OSError as exc:
            # A local rename, not the download: a Windows hold on the destination
            # past the retry budget must not read as a network failure.
            code = "disk_full" if exc.errno == errno.ENOSPC else "stage_io_failed"
            raise AdoptionRefused(code, type(exc).__name__) from exc
    except (socket.timeout, TimeoutError) as exc:
        raise AdoptionRefused("network_timeout", "") from exc
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise AdoptionRefused("disk_full", "") from exc
        raise AdoptionRefused("network_unreachable", type(exc).__name__) from exc
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            logger.debug("could not remove a partial archive", exc_info=True)


def staged_location(pin: AdoptionPin, kind: StagedKind) -> Path:
    """Where STAGE leaves *pin*'s artifact of *kind*: derived from the pin, never stored.

    APPLY reads the artifact only from here, so no ledger edit can point the copy
    at another file in the data home.
    """
    if kind == "git":
        return _sources_dir(pin.name)
    return adoption_dir() / f"{pin.name}-{pin.commit}.tar.gz"


def link_free_below_home(path: Path) -> bool:
    """True when no component of *path* below the data home is a link or junction."""
    from kiro_crew.config.loader import config_dir

    home = config_dir()
    try:
        rel = path.relative_to(home)
        return path.resolve() == home.resolve().joinpath(*rel.parts)
    except (OSError, ValueError, RuntimeError):
        return False


async def _git_fetch(pin: AdoptionPin, dest: Path) -> str:
    """Fetch the pinned commit into *dest* with the catalog's clone posture.

    Returns ``""`` on success, ``"commit_not_found"`` for a missing ref, or
    ``"network"`` for any other failure (the caller falls back to the archive).
    The one seam tests replace with a local bare-repository fetch.
    """
    from kiro_crew.apps.registry_pipeline.checkout import (
        _clone_origin_matches,
        _git_clone_or_pull,
        _names_a_missing_ref,
        _resolved_clone_commit,
    )

    log: list[str] = []
    pending: list[Path] = []
    try:
        error = await _git_clone_or_pull(
            pin.repository,
            "main",
            dest,
            log,
            index_originated=True,
            commit=pin.commit,
            pending_cleanup=pending,
        )
    except (OSError, ValueError) as exc:
        logger.info("adoption git fetch failed: %s", type(exc).__name__)
        return "network"
    finally:
        await _remove_moved_aside(pending)
    if error is not None:
        text = " ".join([str(error.get("error", "")), *log])
        return "commit_not_found" if _names_a_missing_ref(text) else "network"
    import asyncio

    if await asyncio.to_thread(_resolved_clone_commit, dest) != pin.commit:
        return "network"
    if not await _clone_origin_matches(dest, pin.repository):
        return "network"
    return ""


async def _remove_moved_aside(pending: list[Path]) -> None:
    """Delete the checkouts the clone moved aside, off the event loop."""
    from kiro_crew.apps.registry_pipeline.checkout import _rmtree_force_settled

    for aside in pending:
        await _rmtree_force_settled(aside)


def _sources_dir(name: str) -> Path:
    from kiro_crew.apps.registry_pipeline.recovery import app_source_dir

    return app_source_dir(name)


async def stage_pin(
    pin: AdoptionPin,
    *,
    git_available: bool,
    verify: Callable[[Path], str | None] | None = None,
    git_fetch: Callable[[AdoptionPin, Path], Awaitable[str]] | None = None,
) -> StageResult:
    """Fetch *pin* (git first when available, then the archive) and verify it.

    *verify* runs on a throwaway verified copy and returns a reason code to refuse
    with (the deterministic manifest checks), or None. Never mutates an app record.
    """
    import asyncio

    fetch = git_fetch or _git_fetch
    staged: StagedArtifact | None = None
    # A harness table's archive pin is fetched from its local file only.
    if git_available and not pin.harness_archive:
        checkout = staged_location(pin, "git")
        outcome = await fetch(pin, checkout)
        if outcome == "commit_not_found":
            return StageResult(None, "commit_not_found", "git")
        if not outcome:
            staged = StagedArtifact("git", checkout)
    if staged is None:
        archive = staged_location(pin, "archive")
        try:
            await asyncio.to_thread(_prepare_dir, archive.parent)
            await asyncio.to_thread(_download_archive_sync, pin, archive)
        except AdoptionRefused as refused:
            return StageResult(None, refused.code, "archive")
        staged = StagedArtifact("archive", archive)
    try:
        refusal = await asyncio.to_thread(_verify_staged, pin, staged, verify)
    except AdoptionRefused as refused:
        return StageResult(None, refused.code, staged.kind)
    if refusal:
        return StageResult(None, refusal, staged.kind)
    return StageResult(staged)


def _prepare_dir(path: Path) -> None:
    from kiro_crew.owner_only_files import ensure_directory

    ensure_directory(path)


def private_temp_dir(prefix: str) -> Path:
    """A fresh owner-only directory under :func:`adoption_dir`."""
    root = adoption_dir()
    _prepare_dir(root)
    path = root / f".{prefix}-{os.getpid()}-{os.urandom(4).hex()}"
    path.mkdir(mode=0o700)
    return path


def _verify_staged(
    pin: AdoptionPin, staged: StagedArtifact, verify: Callable[[Path], str | None] | None
) -> str | None:
    if not link_free_below_home(staged.path):
        raise AdoptionRefused("tree_has_link", ".")
    tmp = private_temp_dir("verify")
    try:
        tree = tmp / "tree"
        materialize_verified_tree(pin, staged, tree)
        return verify(tree) if verify is not None else None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


__all__ = [
    "ARCHIVE_TIMEOUT",
    "MAX_ARCHIVE_BYTES",
    "AdoptionRefused",
    "StageResult",
    "StagedArtifact",
    "adoption_dir",
    "adoption_tree_digest",
    "digest_entries",
    "link_free_below_home",
    "materialize_verified_tree",
    "private_temp_dir",
    "stage_pin",
    "staged_location",
]
