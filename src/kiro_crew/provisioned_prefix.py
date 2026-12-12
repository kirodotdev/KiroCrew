"""Where the gateway keeps the accelerator wheels it provisions, and how it imports them.

* :func:`gateway_site_dir` -- ``<data home>/gateway-site/<cache tag>``. The gateway
  unpacks hash-verified wheels here (:mod:`kiro_crew.provisioning_wheels`) and imports
  from here. ``gateway-site`` is a crew-home leaf on the ``sandbox_leaves`` READONLY
  list beside ``extras``, so a sandboxed child cannot write it and the gateway, which
  runs outside the sandbox, is its only writer. It stays readable to sandboxed Crew
  processes, which may import the accelerators.

* :func:`provisioning_staging_dir` -- ``<data home>/provisioning-staging``. A sandboxed
  child downloads wheels here, so the network fetch stays confined. It is never on the
  gateway's ``sys.path``, so nothing in it is imported.

The promote step keeps the verified wheel files beside the prefix (:func:`keep_wheels`).
At start, :func:`add_gateway_site_to_path` checks the
prefix against those wheels, each re-checked against the committed hash table
(:func:`tampered_files`): a prefix that does not match is not put on
``sys.path`` and the mismatch goes to the security log.

The gateway's own ``site-packages`` is not sealed and provisioning does not write it.
"""

from __future__ import annotations

import hashlib
import importlib.machinery
import io
import logging
import os
import stat
import sys
import threading
import uuid
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from collections.abc import Buffer

logger = logging.getLogger(__name__)

#: The crew-home leaf of the prefix. Sealed READONLY in ``sandbox_leaves``;
#: ``test_provisioned_prefix`` pins it there.
GATEWAY_SITE_LEAF = "gateway-site"

#: The verified wheels behind a prefix sit beside it (``<tag>.wheels``), never on
#: ``sys.path``, under the same sealed leaf.
WHEELS_SUFFIX = ".wheels"

#: Where a sandboxed child downloads wheels. Never imported.
PROVISIONING_STAGING_LEAF = "provisioning-staging"


def cache_tag() -> str:
    return sys.implementation.cache_tag or f"py{sys.version_info[0]}{sys.version_info[1]}"


def gateway_site_dir(home: Path | None = None) -> Path:
    """This interpreter's prefix: ``<data home>/gateway-site/<cache tag>``.

    Keyed by ``sys.implementation.cache_tag`` (``cpython-312``) because the pinned
    wheels are built per Python version: a changed minor version starts from an empty
    prefix and provisions again.
    """
    if home is None:
        from kiro_crew.config.paths import data_home

        home = data_home()
    return home / GATEWAY_SITE_LEAF / cache_tag()


def provisioning_staging_dir(dist: str = "") -> Path:
    """The wheel download area; with *dist*, the subdirectory one accelerator uses, so
    two provisioning steps never reset or promote each other's wheels."""
    from kiro_crew.config.paths import data_home

    root = data_home() / PROVISIONING_STAGING_LEAF
    return root / dist if dist else root


#: What :func:`hash_tree` records for an entry that is not a regular file or directory.
#: The promote step never creates one, so either is a change.
LINK = "link"
SPECIAL = "special"
HARDLINK = "hardlink"

#: The interpreter's bytecode cache directory name.
_CACHE_DIR = "__pycache__"


def _sha256_regular_file(path: Path) -> str:
    """The sha256 of *path*, or :data:`LINK` / :data:`SPECIAL` when it is not a regular file.

    Opened without following a link and without blocking (a FIFO with no writer would
    hang a plain open), and the type is checked on that same descriptor.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return LINK if os.path.islink(path) else SPECIAL
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return SPECIAL
        if st.st_nlink > 1:
            # A second name may sit outside the sealed leaf and change the bytes later.
            return HARDLINK
        digest = hashlib.sha256()
        while chunk := os.read(fd, 1024 * 1024):
            digest.update(chunk)
        return digest.hexdigest()
    finally:
        os.close(fd)


class _SourceOnlyLoader(importlib.machinery.SourceFileLoader):
    """Compile every module from its verified source; never read or write bytecode.

    The start-up check covers the sources, not bytecode, and the interpreter would run a
    cached ``.pyc`` whose recorded source size and time still match, from the prefix's
    ``__pycache__`` or from a ``sys.pycache_prefix`` outside the sealed leaf. Raising
    for the ``.pyc`` read makes :meth:`get_code` compile the source it just hashed.
    shortcut: recompiles the accelerators' Python on every start; record ``.pyc``
    hashes too if start-up time becomes a concern.
    """

    def get_data(self, path: str) -> bytes:
        if path.endswith(tuple(importlib.machinery.BYTECODE_SUFFIXES)):
            raise OSError("bytecode is not read from the verified prefix")
        return super().get_data(path)

    def set_data(self, path: str, data: Buffer, *, _mode: int = 0o666) -> None:
        return None


def _under(path: str, entry: str) -> bool:
    return path == entry or path.startswith(entry + os.sep)


#: Per prefix entry, whether its files matched its kept pinned wheels. Set at the first
#: import of a package the prefix holds and dropped whenever the prefix is (re)added.
_VERIFIED: dict[str, bool] = {}
_VERIFIED_LOCK = threading.Lock()


def _verified(entry: str) -> bool:
    """Check the prefix once, on first use, and log a mismatch to the security log."""
    with _VERIFIED_LOCK:
        if entry not in _VERIFIED:
            prefix = Path(entry)
            bad = tampered_files(prefix)
            if bad:
                _log_tamper(prefix, bad)
            _VERIFIED[entry] = not bad
        return _VERIFIED[entry]


def _loaders() -> tuple[tuple[type, list[str]], ...]:
    return (
        (importlib.machinery.ExtensionFileLoader, importlib.machinery.EXTENSION_SUFFIXES),
        (_SourceOnlyLoader, importlib.machinery.SOURCE_SUFFIXES),
    )


class _VerifiedPrefixFinder(importlib.machinery.FileFinder):
    """The finder for the prefix root: it checks the prefix before the first module it
    serves, and serves nothing from a prefix that failed the check.

    A module the prefix does not hold returns ``None`` before any check, so the many
    imports that pass this ``sys.path`` entry on their way to ``site-packages`` cost a
    few ``stat`` calls and no hashing. The cost of the check falls on the first
    accelerator import, not on start-up.
    """

    def find_spec(
        self, fullname: str, target: object = None
    ) -> importlib.machinery.ModuleSpec | None:
        top = fullname.partition(".")[0]
        names = [top, *(top + suffix for suffix in importlib.machinery.all_suffixes())]
        if not any(os.path.lexists(os.path.join(self.path, name)) for name in names):
            return None
        if not _verified(self.path):
            return None
        return super().find_spec(fullname, target)  # type: ignore[arg-type]


def _finder_hook(entry: str) -> Callable[[str], importlib.machinery.FileFinder]:
    """A ``sys.path_hooks`` entry for *entry* and every directory under it (the
    packages' own ``__path__``), with no bytecode loader. A directory under *entry* is
    reached only through a package the root finder already served after the check."""

    def hook(path: str) -> importlib.machinery.FileFinder:
        if path == entry:
            return _VerifiedPrefixFinder(path, *_loaders())
        if not _under(path, entry):
            raise ImportError("not the verified prefix")
        return importlib.machinery.FileFinder(path, *_loaders())

    hook.kirocrew_prefix = entry  # type: ignore[attr-defined]
    return hook


def _install_finder(entry: str) -> None:
    """Make imports from *entry* use :class:`_SourceOnlyLoader`. Idempotent."""
    if not any(getattr(h, "kirocrew_prefix", None) == entry for h in sys.path_hooks):
        sys.path_hooks.insert(0, _finder_hook(entry))
    for cached in [p for p in sys.path_importer_cache if _under(p, entry)]:
        sys.path_importer_cache.pop(cached, None)


def hash_tree(root: Path) -> dict[str, str]:
    """``{relative posix path: sha256}`` of every file under *root* except bytecode caches.

    A link is recorded as :data:`LINK` and any other non-regular file as
    :data:`SPECIAL`; neither is followed or read.
    """
    found: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != _CACHE_DIR]
        for name in list(dirnames):
            full = Path(dirpath) / name
            if full.is_symlink():
                found[full.relative_to(root).as_posix()] = LINK
                dirnames.remove(name)
        for name in filenames:
            full = Path(dirpath) / name
            found[full.relative_to(root).as_posix()] = _sha256_regular_file(full)
    return found


def wheels_dir(prefix: Path) -> Path:
    """Where the verified wheels behind *prefix* are kept: ``<tag>.wheels`` beside it,
    under the same sealed leaf and never on ``sys.path``."""
    return prefix.parent / (prefix.name + WHEELS_SUFFIX)


def keep_wheels(prefix: Path, verified: list[tuple[bytes, str]]) -> None:
    """Keep the verified wheel bytes just promoted into *prefix*.

    A kept wheel of a distribution promoted again is replaced. Written by the gateway
    only, after the files are in place. The start-up check derives what *prefix* must
    hold from these wheels, so its trust comes from the committed hash table and not
    from a file beside the prefix that anyone who can write the leaf could forge.
    """
    from kiro_crew.atomic_write import replace_with_retry
    from kiro_crew.owner_only_files import mkdirs_owner_only, owner_only_opener
    from kiro_crew.provisioning_wheels import wheel_dist_key

    kept = wheels_dir(prefix)
    mkdirs_owner_only(kept)
    promoted = {wheel_dist_key(name) for _, name in verified}
    for old in kept.iterdir():
        if wheel_dist_key(old.name) in promoted:
            old.unlink(missing_ok=True)
    for data, name in verified:
        tmp = kept / f".{name}.{uuid.uuid4().hex[:8]}.tmp"
        with open(tmp, "wb", opener=owner_only_opener) as fh:
            fh.write(data)
        replace_with_retry(tmp, kept / name)


def _expected_files(prefix: Path) -> tuple[dict[str, str], list[str]]:
    """What *prefix* must hold, from its kept wheels, and the kept entries that fail.

    Each kept wheel must be a regular file whose sha256 is in the committed table;
    its members are then the files, with their hashes, the promote step unpacked.
    """
    from kiro_crew.provisioning_wheels import pinned_wheel_bytes

    expected: dict[str, str] = {}
    bad: list[str] = []
    kept = wheels_dir(prefix)
    if not kept.is_dir() or kept.is_symlink():
        return expected, ([] if not kept.exists() else [kept.name])
    for entry in sorted(kept.iterdir()):
        data = pinned_wheel_bytes(entry)
        if data is None:
            bad.append(f"{kept.name}/{entry.name}")
            continue
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            for info in zf.infolist():
                if not info.is_dir():
                    expected[info.filename] = hashlib.sha256(zf.read(info)).hexdigest()
    return expected, bad


def tampered_files(prefix: Path) -> list[str]:
    """Files under *prefix* that differ from, are missing from, or are not in the
    pinned wheels kept for it, plus any kept wheel that is not pinned.

    An empty prefix with no kept wheels is fine. shortcut: re-reads the kept wheels and
    hashes every provisioned file on each start (tens of MB for the accelerators); keep
    a size+mtime fast path if start-up time becomes a concern.
    """
    from kiro_crew.platform_compat_links import is_link_or_junction

    for path in (prefix.parent, prefix, wheels_dir(prefix)):
        if is_link_or_junction(path):
            return [f"<{path.name} is a link>"]
    try:
        if not prefix.is_dir():
            return []
        actual = hash_tree(prefix)
        expected, bad = _expected_files(prefix)
    except (OSError, zipfile.BadZipFile) as exc:
        return [f"<unreadable: {exc.__class__.__name__}>"]
    bad += [f for f in actual if expected.get(f) != actual[f]]
    bad += [f for f in expected if f not in actual]
    return sorted(set(bad))


def _log_tamper(prefix: Path, bad: list[str]) -> None:
    shown = ", ".join(bad[:5]) + (f" and {len(bad) - 5} more" if len(bad) > 5 else "")
    logger.error(
        "Provisioned package prefix %s does not match the pinned wheels it was "
        "unpacked from (%s). It is not used; enable the accelerator again to rebuild it.",
        prefix,
        shown,
    )
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="kiro_crew.provisioned_prefix",
            operation="gateway_site_tamper",
            outcome="denied",
            source="gateway",
            resources=f"prefix={prefix.name} files={shown}"[:500],
        )
    except Exception:  # noqa: BLE001 -- the refusal stands whether or not the row lands
        logger.debug("gateway-site tamper not written to the security log", exc_info=True)


def _before_site_packages() -> int:
    """Index of the first ``site-packages`` or ``dist-packages`` entry, else the end."""
    for index, item in enumerate(sys.path):
        if os.path.basename(item.rstrip("/\\")) in ("site-packages", "dist-packages"):
            return index
    return len(sys.path)


def add_gateway_site_to_path(home: Path | None = None) -> None:
    """Put this interpreter's prefix on ``sys.path`` before the ``site-packages`` entries.

    Idempotent, and only when the prefix exists. Reads no file: the prefix is checked
    against its kept pinned wheels at the first import of a package it holds
    (:class:`_VerifiedPrefixFinder`), and a prefix that fails serves nothing and is
    logged and written to the security log. A plain insert, never
    :func:`site.addsitedir`, so the prefix only adds an import location. It goes before
    ``site-packages``, which a sandboxed ``pip install`` can write, so a package of the
    same name placed there cannot shadow the verified one. The prefix holds only the
    pinned accelerator distributions, so it shadows nothing the gateway ships.
    """
    prefix = gateway_site_dir(home)
    entry = str(prefix)
    if not prefix.is_dir():
        return
    with _VERIFIED_LOCK:
        _VERIFIED.pop(entry, None)
    _install_finder(entry)
    if entry not in sys.path:
        sys.path.insert(_before_site_packages(), entry)
