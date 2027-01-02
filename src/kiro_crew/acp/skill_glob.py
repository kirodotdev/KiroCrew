"""The paths a skill glob matches, with ``**`` read at every depth and link loops ended."""

from __future__ import annotations

import glob
import os
from collections.abc import Callable, Iterator
from pathlib import Path

#: Lists what a pattern without ``**`` matches, each with the path to probe it by.
Lister = Callable[[str], Iterator[tuple[str, str]]]


def _plain(pattern: str) -> Iterator[tuple[str, str]]:
    return ((match, match) for match in glob.iglob(pattern))


def matches(pattern: str, each: Lister = _plain) -> Iterator[tuple[str, str]]:
    """Each path *pattern* matches, as ``glob.iglob(pattern, recursive=True)`` finds it,
    paired with the path to probe it by. *each* lists one folder at a time.

    That call follows a link back to a folder above it again and again. This walk does
    not enter a folder that is already on the way down to it.
    """
    parts = Path(pattern).parts
    if "**" not in parts:
        yield from each(pattern)
        return
    at = parts.index("**")
    for folder, probe in each(str(Path(*parts[:at]))):
        if os.path.isdir(probe):
            yield from _below(folder, probe, parts[at + 1 :], each, ())


def _below(
    folder: str, probe: str, rest: tuple[str, ...], each: Lister, above: tuple[str, ...]
) -> Iterator[tuple[str, str]]:
    """What *rest* matches in *folder* and in each folder below it. *above* holds the real
    path of each folder on the way down to it."""
    real = os.path.realpath(probe)
    if real in above:
        return
    here = Path(glob.escape(folder))
    if rest:
        yield from matches(str(here.joinpath(*rest)), each)
    for child, child_probe in each(str(here / "*")):
        if os.path.isdir(child_probe):
            yield from _below(child, child_probe, rest, each, (*above, real))
        elif not rest:  # a last ``**`` names files too
            yield child, child_probe
