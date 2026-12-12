"""The data-home directories that hold provisioned Python packages.

Two directories under the data home, with different sandbox dispositions:

* :func:`gateway_site_prefix` -- ``<data home>/gateway-site``, with one subdirectory per
  interpreter version (:func:`gateway_site_dir`). The gateway unpacks
  verified wheels here and imports from here, so it is **sealed read-only to every
  sandboxed child** (``sandbox_startup_seals._resolved_gateway_site_targets``) and the gateway
  adds it to its own ``sys.path`` ahead of the ``site-packages`` entries, with a plain insert. Only the gateway writes it.

* :func:`provisioning_staging_dir` -- ``<data home>/provisioning-staging``. A
  sandboxed child downloads wheels here (the network fetch stays confined). It is
  **writable to sandboxed children** and is **never** on the gateway's ``sys.path``,
  so nothing in it is imported; the gateway verifies each wheel's hash and unpacks it
  into ``gateway-site`` (:mod:`kiro_crew.provisioning_wheels`).

The gateway's own ``site-packages`` stays writable to sandboxed steps (Dev Fleet
Pull + Build, console-script repair and ``pip install`` into the venv keep working).
What the gateway imports from ``gateway-site`` is protected two ways: the promote step
writes a manifest of the sha256 of every file it unpacked from a pinned, verified wheel
(:func:`record_manifest`), and :func:`ensure_gateway_site_on_path` checks the prefix
against it at start-up (:func:`tampered_files`). A prefix that does not match is not put
on ``sys.path`` and the mismatch goes to the security log.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

#: The manifest sits beside the prefix (``<tag>.manifest.json``), not inside it, so it is
#: never on ``sys.path``. It is under the sealed ``gateway-site`` root.
MANIFEST_SUFFIX = ".manifest.json"

#: The gateway-owned prefix: sealed read-only to sandboxed children, on the gateway's
#: own ``sys.path``. The gateway is its only writer.
GATEWAY_SITE_LEAF = "gateway-site"

#: Where a sandboxed child downloads wheels. Writable to children, never imported.
PROVISIONING_STAGING_LEAF = "provisioning-staging"


def gateway_site_prefix() -> Path:
    """``<data home>/gateway-site``: the sealed root of the gateway's import prefixes."""
    from kiro_crew.config.paths import data_home

    return data_home() / GATEWAY_SITE_LEAF


def gateway_site_dir() -> Path:
    """The prefix for THIS interpreter: ``<data home>/gateway-site/<cache tag>``.

    Keyed by ``sys.implementation.cache_tag`` (``cpython-312``) because the pinned
    wheels are built per Python version: a gateway whose interpreter changes minor
    version starts from an empty prefix and provisions again, instead of finding
    packages built for the previous one. The whole ``gateway-site`` root is
    read-only to sandboxed children.
    """
    tag = sys.implementation.cache_tag or f"py{sys.version_info[0]}{sys.version_info[1]}"
    return gateway_site_prefix() / tag


def provisioning_staging_dir(dist: str = "") -> Path:
    """``<data home>/provisioning-staging``: the child-writable wheel download area.

    With *dist*, the subdirectory one accelerator downloads into, so two provisioning
    steps that run at once never reset or promote each other's wheels.
    """
    from kiro_crew.config.paths import data_home

    root = data_home() / PROVISIONING_STAGING_LEAF
    return root / dist if dist else root


def manifest_path(prefix: Path) -> Path:
    return prefix.parent / (prefix.name + MANIFEST_SUFFIX)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_cache(rel: str) -> bool:
    # The interpreter writes bytecode next to the sources it imports; that is not
    # package content and never decides what code runs when the source file is checked.
    return "__pycache__" in rel.split("/")


def hash_tree(root: Path) -> dict[str, str]:
    """``{relative posix path: sha256}`` of every regular file under *root* except bytecode.

    A link is recorded as ``"link"``: the promote step never creates one, so one
    seen later is a change.
    """
    found: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for name in (*dirnames, *filenames):
            full = Path(dirpath) / name
            if full.is_symlink():
                found[full.relative_to(root).as_posix()] = "link"
        for name in filenames:
            full = Path(dirpath) / name
            rel = full.relative_to(root).as_posix()
            if rel not in found and not _is_cache(rel):
                found[rel] = _sha256_file(full)
    return found


def record_manifest(prefix: Path, unpacked: dict[str, str], replaced_tops: set[str]) -> None:
    """Merge the hashes of freshly promoted files into the manifest of *prefix*.

    *unpacked* holds the files the gateway just unpacked from verified wheel bytes;
    *replaced_tops* the top-level names it replaced, whose older entries are dropped.
    Written by the gateway only, after the files are in place.
    """
    path = manifest_path(prefix)
    try:
        current = json.loads(path.read_text(encoding="utf-8")).get("files", {})
    except (OSError, ValueError, AttributeError):
        current = {}
    merged = {k: v for k, v in current.items() if k.split("/", 1)[0] not in replaced_tops}
    merged.update(unpacked)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"files": merged}, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def tampered_files(prefix: Path) -> list[str]:
    """Files under *prefix* that differ from, are missing from, or are absent in its manifest.

    An empty prefix is fine. A prefix with files and no readable manifest reports all of
    them. shortcut: hashes every provisioned file on each start (tens of MB for the
    accelerators); keep a size+mtime fast path if start-up time becomes a concern.
    """
    try:
        if not prefix.is_dir():
            return []
        actual = hash_tree(prefix)
    except OSError as exc:
        return [f"<unreadable: {exc.__class__.__name__}>"]
    try:
        expected = json.loads(manifest_path(prefix).read_text(encoding="utf-8")).get("files", {})
        if not isinstance(expected, dict):
            raise ValueError("files is not a mapping")
    except (OSError, ValueError):
        expected = {}
    bad = [f for f in actual if expected.get(f) != actual[f]]
    bad += [f for f in expected if f not in actual]
    return sorted(set(bad))


def _log_tamper(prefix: Path, bad: list[str]) -> None:
    shown = ", ".join(bad[:5]) + (f" and {len(bad) - 5} more" if len(bad) > 5 else "")
    logger.error(
        "Provisioned package prefix %s does not match the hashes recorded when it was "
        "verified (%s). It is not used; enable the accelerator again to rebuild it.",
        prefix,
        shown,
    )
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="kiro_crew.sandbox_site_prefix",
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


def ensure_gateway_site_on_path() -> Path:
    """Create this interpreter's prefix (:func:`gateway_site_dir`) and put it on
    ``sys.path`` before the main site-packages.

    Called once from the start-of-process hook (:func:`config.paths.ensure_data_home`).
    Refuses a prefix that does not match its manifest (nothing is added, the mismatch is
    logged). Idempotent: a second call neither re-creates the directory nor adds a second
    ``sys.path`` entry. Inserts plainly -- never :func:`site.addsitedir` -- so the prefix
    only adds an import location. It goes BEFORE the ``site-packages`` entries, which a
    sandboxed ``pip install`` can write: a package of the same name placed there cannot
    shadow the verified one. The prefix holds only the pinned accelerator distributions,
    so it shadows nothing the gateway ships. Best-effort on the ``mkdir``:
    a prefix that cannot be created means a later promote fails with a readable error,
    not that start-up should abort.
    """
    prefix = gateway_site_dir()
    try:
        # Owner-only, like every other directory the data home holds.
        prefix.parent.mkdir(mode=0o700, exist_ok=True)
        prefix.mkdir(mode=0o700, exist_ok=True)
    except OSError:
        if not prefix.is_dir():
            return prefix
    entry = str(prefix)
    bad = tampered_files(prefix)
    if bad:
        _log_tamper(prefix, bad)
        if entry in sys.path:
            sys.path.remove(entry)
        return prefix
    if entry not in sys.path:
        sys.path.insert(_before_site_packages(), entry)
    return prefix
