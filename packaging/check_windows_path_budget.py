"""Fail a Windows payload with a file that an update could not unpack.

The installer unpacks a new version beside the installed one, in a folder named
``.0`` to ``.9`` inside the install folder, and then swaps the two
(``website/electron/build/installer-switch.nsh``). Windows refuses to create a file
whose path reaches ``MAX_PATH`` (260 characters including the terminating NUL), so
the budget for a path relative to the install root is::

    259   the longest usable path
  -  81   the install folder    C:\\Users\\<profile folder>\\AppData\\Local\\Programs\\KiroCrew Nightly
                                (9 + 32 + 40: 32 characters allowed for the profile folder)
  -   4   \\.0\\                 the folder the new version is unpacked into
  = 174

The 32 is an allowance, not a ceiling. An account name is at most 20 characters, but
its profile FOLDER is not: a profile collision names it ``name.DOMAIN``. In an install
folder longer than 81 characters (``KIRO_MAX_ROOT``) the installer unpacks nothing and
says so; the installed version stays.

Creating a directory fails sooner, past 247 characters (248 with the NUL), so a
file also fails when its DIRECTORY's path relative to the install root passes
``247 - 81 - 4 = 162``.

``--root`` is the directory to measure. ``--prefix`` is that directory's own
path relative to the install root, for a payload measured before packaging
(``resources\\backend-dist\\kirocrew-backend`` for the bundled backend); it is
empty when ``--root`` is the install root itself.

``--prune-caches`` first deletes every over-budget bytecode cache (a ``.pyc``
in a ``__pycache__`` directory, over either budget) and then measures what is left. A cache is the
one kind of file the payload can lose safely: Python compiles the module from
its source instead. The release build precompiles the gateway's import closure,
and some of those caches sit deeper than their sources; any other over-budget
file still fails the build.
"""

from __future__ import annotations

import argparse
import ntpath
import os
import sys
from collections.abc import Iterator
from pathlib import Path

MAX_USABLE_PATH = 259
#: The longest install folder with room for every packed file: ``KIRO_MAX_ROOT``.
INSTALL_ROOT_ALLOWANCE = (
    len("C:\\Users\\") + 32 + len("\\AppData\\Local\\Programs\\KiroCrew Nightly")  # brand-ok
)
UNPACK_DIRECTORY = len("\\.0\\")
RELATIVE_PATH_BUDGET = MAX_USABLE_PATH - INSTALL_ROOT_ALLOWANCE - UNPACK_DIRECTORY
MAX_USABLE_DIRECTORY = 247
DIRECTORY_BUDGET = MAX_USABLE_DIRECTORY - INSTALL_ROOT_ALLOWANCE - UNPACK_DIRECTORY


def _walk(root: Path, prefix: str) -> Iterator[tuple[str, Path]]:
    lead = prefix.strip("\\/").replace("/", "\\")
    for directory, _dirnames, filenames in os.walk(root):
        relative = Path(directory).relative_to(root).parts
        for name in filenames:
            yield "\\".join(part for part in (lead, *relative, name) if part), Path(directory, name)


def relative_paths(root: Path, prefix: str = "") -> list[str]:
    """Every file under ``root`` as a backslash path relative to the install root."""

    return [relative for relative, _path in _walk(root, prefix)]


def is_over_budget(
    relative: str, budget: int = RELATIVE_PATH_BUDGET, directory_budget: int = DIRECTORY_BUDGET
) -> bool:
    """Whether a path is longer than ``budget`` or sits in a directory longer than ``directory_budget``."""

    return len(relative) > budget or len(ntpath.dirname(relative)) > directory_budget


def over_budget(
    paths: list[str], budget: int = RELATIVE_PATH_BUDGET, directory_budget: int = DIRECTORY_BUDGET
) -> list[str]:
    """The paths over either budget, longest first."""

    return sorted(
        (path for path in paths if is_over_budget(path, budget, directory_budget)),
        key=len,
        reverse=True,
    )


def is_bytecode_cache(relative: str) -> bool:
    """Whether a Windows relative path is a ``.pyc`` inside a ``__pycache__`` directory."""

    return (
        relative.lower().endswith(".pyc")
        and ntpath.basename(ntpath.dirname(relative)).lower() == "__pycache__"
    )


def prune_over_budget_caches(
    root: Path,
    prefix: str = "",
    budget: int = RELATIVE_PATH_BUDGET,
    directory_budget: int = DIRECTORY_BUDGET,
) -> list[str]:
    """Delete each bytecode cache over either budget; return them, longest first."""

    pruned = []
    for relative, path in _walk(root, prefix):
        if is_over_budget(relative, budget, directory_budget) and is_bytecode_cache(relative):
            path.unlink()
            pruned.append(relative)
    return sorted(pruned, key=len, reverse=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--prefix", default="")
    parser.add_argument("--show", type=int, default=5)
    parser.add_argument("--prune-caches", action="store_true")
    args = parser.parse_args(argv)

    if args.prune_caches:
        pruned = prune_over_budget_caches(args.root, args.prefix)
        print(
            f"pruned {len(pruned)} bytecode cache(s) over the {RELATIVE_PATH_BUDGET}-character "
            f"budget or in a directory over {DIRECTORY_BUDGET}"
        )
        for path in pruned[: args.show]:
            print(f"  {len(path)}: {path}")
    paths = relative_paths(args.root, args.prefix)
    if not paths:
        print(f"no files under {args.root}", file=sys.stderr)
        return 1
    longest = sorted(paths, key=len, reverse=True)[: args.show]
    print(
        f"{len(paths)} file(s); longest path relative to the install root is "
        f"{len(longest[0])} characters (budget {RELATIVE_PATH_BUDGET} = {MAX_USABLE_PATH} usable "
        f"- {INSTALL_ROOT_ALLOWANCE} install folder - {UNPACK_DIRECTORY} unpack folder)"
    )
    for path in longest:
        print(f"  {len(path)}: {path}")
    deepest = max((ntpath.dirname(path) for path in paths), key=len)
    print(
        f"longest directory is {len(deepest)} characters (budget {DIRECTORY_BUDGET} = "
        f"{MAX_USABLE_DIRECTORY} - {INSTALL_ROOT_ALLOWANCE} - {UNPACK_DIRECTORY}): {deepest}"
    )
    offenders = over_budget(paths)
    if offenders:
        print(
            f"{len(offenders)} path(s) exceed the {RELATIVE_PATH_BUDGET}-character budget or the "
            f"{DIRECTORY_BUDGET}-character directory budget: the installer cannot unpack them "
            "beside an installed version.",
            file=sys.stderr,
        )
        for path in offenders[: args.show]:
            print(f"  {len(path)}: {path}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
