"""Every file and folder the provider ownership check refuses on the way to one executable.

:func:`kiro_crew.github_runner.validate_provider_executable` stops at the first
component it refuses, which is all a spawn needs. A message that tells a person
what to fix needs the rest: clearing the first one alone leaves the next one
refused. This asks the same policy function about the same components, and
changes nothing about what is accepted.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

from kiro_crew import github_runner, platform_compat


class RefusedComponent(NamedTuple):
    """One reason the relaxed POSIX ownership policy refuses one component.

    ``reason`` is the policy's own wording, and ``is_file`` is true for the
    executable itself rather than a folder on the way to it. A component the
    policy refuses for two reasons is listed once per reason.
    """

    path: str
    reason: str
    is_file: bool


def _reasons(path: Path, label: str, uid: int) -> Iterator[str]:
    """Each reason the policy has for *path*: who owns it, and who can change it.

    The policy reads the owner first and stops there, so a file another account
    owns never reaches its write-bit rule. Asking again as that owner shows
    whether the write bits are refused too: an ownership change alone would
    otherwise leave the component refused.
    """
    check = github_runner.check_provider_path_component
    try:
        check(path, label=label, uid=uid, strict=False)
    except ValueError as exc:
        yield str(exc)
    else:
        return
    try:
        owner = path.stat().st_uid
    except OSError:
        return
    if owner in (0, uid):
        return
    try:
        check(path, label=label, uid=owner, strict=False)
    except ValueError as exc:
        yield str(exc)


def refused_components(candidate: str) -> tuple[RefusedComponent, ...]:
    """The executable first, then each folder the walk to it reads, that the policy refuses.

    Empty where the answer is not a list of components: off POSIX (the Windows
    check reads ACLs), for a root gateway and under the strict policy (both
    refuse for a reason no single component carries), and for a path the walk
    cannot follow.
    """
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None or geteuid() == 0 or github_runner.strict_provider_bins():
        return ()
    walk = platform_compat.traversed_components_and_links(candidate)
    if walk is None or not walk[0]:
        return ()
    *parents, resolved = walk[0]
    found: list[RefusedComponent] = []
    for path, label in [(resolved, "executable"), *((p, "executable parent") for p in parents)]:
        for reason in _reasons(path, label, geteuid()):
            found.append(RefusedComponent(str(path), reason, path == resolved))
    return tuple(found)
