"""Extras an update adds to the shadow tree, beyond the ones it carries.

:func:`kiro_crew.platform.wheel_engine._carried_extras` keeps every extra the
replaced tree already has, so an extra a release starts recommending would never
reach anyone who updates. The memory index's extra is added here, best effort.
:func:`missing_from_tree` names what an already promoted tree lacks of the
carried extras.
"""

from __future__ import annotations

import logging
from importlib import metadata as _metadata
from pathlib import Path
from typing import Final

from kiro_crew import extras as _extras
from kiro_crew.extras import dist_name as _dist_name
from kiro_crew.platform import wheel_engine_build_child as _build_child
from kiro_crew.platform.wheel_engine_contract import (
    _PIP_INSTALL_TIMEOUT_SECS,
    WheelUpdateCancelled,
    WheelUpdateError,
    _BuildContext,
)
from kiro_crew.release_channel import distribution_name
from packaging.requirements import Requirement
from packaging.version import InvalidVersion

# The update's own logger: its log lines and tests filter on this name.
logger = logging.getLogger("kiro_crew.platform.wheel_engine")

#: The extra an update adds when the tree it replaces does not carry it yet.
MEMORY_INDEX_EXTRA: Final = "memory-index"


def add_memory_index_extra(
    shadow_pip: list[str],
    policy: list[str],
    wheel_path: Path,
    extras: tuple[str, ...],
    ctx: _BuildContext,
) -> None:
    """Add the memory index's extra to the shadow tree, best effort.

    Its usearch wheels need glibc 2.28+ on Linux, so it is no core dependency.
    This adds it from wheels only (*policy*), with the new wheel's own pins, where
    the host has them. Without a wheel, or on any other pip failure, the update
    goes on: recall then reads every memory, as it does with the index off. A
    cancel still cancels. A tree that carries the extra already is left alone.
    """
    if MEMORY_INDEX_EXTRA in extras:
        return
    try:
        # Looked up on the module, so a test that patches the build step sees it.
        _build_child._run(
            shadow_pip + ["install", "--quiet"] + policy + [f"{wheel_path}[{MEMORY_INDEX_EXTRA}]"],
            _PIP_INSTALL_TIMEOUT_SECS,
            "pip install of the memory-index extra",
            ctx=ctx,
        )
    except WheelUpdateCancelled:
        raise
    except WheelUpdateError as exc:
        logger.warning(
            "Update: the memory-index extra did not install (%s); recall keeps reading "
            "every memory. The update continues.",
            exc,
        )


def missing_from_tree(tree: Path, extras: tuple[str, ...]) -> list[str]:
    """The requirements the carried *extras* need that *tree* does not have.

    Read off *tree*'s own Kiro Crew ``Requires-Dist`` lines gated on one of
    *extras*, minus the distributions installed in *tree* at a version the pin
    allows: one installed outside its pin counts as missing. The apply reads it
    for the tree the stable link already names: an empty list lets it finish the
    handoff, anything else makes it build that release again with the extras.
    """
    found = _extras._installed(_extras.site_packages(tree))
    own = found.get(_extras.dist_name(distribution_name()))
    missing: list[str] = []
    for line in (own.requires if own is not None else None) or []:
        req = Requirement(line)
        marker, req.marker = req.marker, None
        if (
            marker is not None
            and not marker.evaluate({"extra": ""})
            and any(marker.evaluate({"extra": extra}) for extra in extras)
            and not _satisfies(found.get(_extras.dist_name(req.name)), req)
        ):
            missing.append(str(req))
    return missing


def _satisfies(dist: _metadata.Distribution | None, req: Requirement) -> bool:
    """Whether *dist* is installed at a version *req*'s specifier allows."""
    if dist is None:
        return False
    try:
        return req.specifier.contains(dist.version, prereleases=True)
    except InvalidVersion:
        return False


def carried_extra_hint(missing: list[str], extras: tuple[str, ...]) -> str:
    """The way out when a package pip could not find belongs to a carried extra
    and is not one the release requires without any extra, which no uninstall drops."""
    try:
        requires = _metadata.requires(distribution_name()) or []
    except _metadata.PackageNotFoundError:
        requires = []
    base = {_dist_name(r) for r in requires if "extra" not in r.partition(";")[2]}
    names = {_dist_name(m) for m in missing} - base
    owned = {e: {_dist_name(r) for r in _extras.requirements_for_extra(e)} for e in extras}
    owners = sorted(e for e, packages in owned.items() if names & packages)
    if not owners:
        return ""
    # Only what pip could not find: an extra's other packages may back another extra.
    packages = ", ".join(sorted(names & set().union(*(owned[e] for e in owners))))
    return (
        f". The update carries the optional extra {', '.join(owners)} because the running "
        f"install has it; to update without compiling, uninstall {packages} from the "
        "running install and the update stops carrying it"
    )
