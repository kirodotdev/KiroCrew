"""Write the notices file for the desktop backend's bundled Python environment.

``packaging/build-desktop.sh`` runs this with each bundle's own interpreter
after the prune, so it sees exactly the distributions the app ships. The file it
writes names the Python runtime and every installed distribution, each with the
license files it carries, as paths relative to the file's own directory (the
bundle root). Those license files already ship inside the bundle; this file is
the index a reader starts from.

A distribution whose wheel carries no license file takes the license text of
its source distribution from
``packaging/python-licenses/<normalized name>-<version>/``, copied there byte
for byte, and that text is written into the notices file. Any other
distribution with no license text fails the build, so a new dependency cannot
ship without one.

The runtime also links native libraries into its own extension modules and
ships no license file for them. Each one whose module ships in the bundle is
listed with its license text from ``packaging/python-licenses/runtime/<folder>/``,
copied from the license files of the python-build-standalone release, or from
the library's own source release when that release ships none for it. The code
from other projects that Python's license documentation lists as part of the
interpreter and its standard library follows the runtime's own entry, with its
texts from ``runtime/cpython/``.
"""

from __future__ import annotations

import argparse
import importlib.util
import platform
import sys
import sysconfig
from collections.abc import Iterable
from importlib.metadata import Distribution, distributions
from pathlib import Path

# Root-level file names a wheel builder gives a license file it copies into
# ``.dist-info`` without a ``License-File`` header.
_LICENSE_NAMES = ("LICENSE", "LICENCE", "COPYING")
# Subdirectories of ``.dist-info`` that hold only license files, compared in lower
# case (``licenses`` is the core-metadata 2.4 location, ``LICENSES`` the REUSE one).
_LICENSE_DIRS = ("licenses", "license_files")

# The native libraries the runtime's extension modules link, per platform, by
# module: (the library's name, its folder under ``runtime/``), and the code from
# other projects that CPython compiles into one module. A library whose
# text the platform's own ``LICENSE.txt`` carries (bzip2, Tcl and Tk on Windows)
# and an OS library (zlib, libedit and ncurses on macOS) have no entry.
_RUNTIME_LIBRARIES: dict[str, dict[str, tuple[str, str]]] = {
    "linux": {
        "_blake2": ("libb2", "libb2"),
        "_bz2": ("bzip2", "bzip2"),
        "_ctypes": ("libffi", "libffi"),
        "_curses": ("ncurses and its terminfo database", "ncurses"),
        "_curses_panel": ("ncurses and its terminfo database", "ncurses"),
        "_dbm": ("Berkeley DB", "berkeley-db"),
        "_decimal": ("mpdecimal", "mpdecimal"),
        "_hashlib": ("OpenSSL", "openssl"),
        "_lzma": ("XZ Utils", "xz"),
        "_md5": ("HACL*", "hacl-star"),
        "_random": ("the Mersenne Twister", "mersenne-twister"),
        "_sha1": ("HACL*", "hacl-star"),
        "_sha2": ("HACL*", "hacl-star"),
        "_sha3": ("HACL*", "hacl-star"),
        "_sqlite3": ("SQLite", "sqlite"),
        "_ssl": ("OpenSSL", "openssl"),
        "_tkinter": (
            "Tcl/Tk, Itcl, Thread, libtommath, Henry Spencer's regex code, NetBSD code, Info-ZIP"
            " code, TclX code, giftoppm, nanosvg, libX11, libXau, libxcb and zlib",
            "tcl-tk-x11",
        ),
        "_uuid": ("libuuid", "libuuid"),
        "audioop": ("Sun's G.711 code from SoX", "sox-g711"),
        "binascii": ("zlib", "zlib"),
        "pyexpat": ("Expat", "expat"),
        "readline": ("libedit and ncurses", "libedit-ncurses"),
        "zlib": ("zlib", "zlib"),
    },
    "darwin": {
        "_blake2": ("libb2", "libb2"),
        "_bz2": ("bzip2", "bzip2"),
        "_ctypes": ("libffi", "libffi"),
        "_decimal": ("mpdecimal", "mpdecimal"),
        "_hashlib": ("OpenSSL", "openssl"),
        "_lzma": ("XZ Utils", "xz"),
        "_md5": ("HACL*", "hacl-star"),
        "_random": ("the Mersenne Twister", "mersenne-twister"),
        "_sha1": ("HACL*", "hacl-star"),
        "_sha2": ("HACL*", "hacl-star"),
        "_sha3": ("HACL*", "hacl-star"),
        "_sqlite3": ("SQLite", "sqlite"),
        "_ssl": ("OpenSSL", "openssl"),
        "_tkinter": (
            "Tcl/Tk, Itcl, Thread, libtommath, Henry Spencer's regex code, NetBSD code, Info-ZIP"
            " code, TclX code, giftoppm, nanosvg and zlib",
            "tcl-tk",
        ),
        "_uuid": ("libuuid", "libuuid"),
        "audioop": ("Sun's G.711 code from SoX", "sox-g711"),
        "pyexpat": ("Expat", "expat"),
        "select": ("the kqueue interface code", "kqueue"),
    },
    "win32": {
        "_blake2": ("libb2", "libb2"),
        "_ctypes": ("libffi", "libffi"),
        "_decimal": ("mpdecimal", "mpdecimal"),
        "_elementtree": ("Expat", "expat"),
        "_hashlib": ("OpenSSL", "openssl"),
        "_lzma": ("XZ Utils", "xz"),
        "_md5": ("HACL*", "hacl-star"),
        "_random": ("the Mersenne Twister", "mersenne-twister"),
        "_sha1": ("HACL*", "hacl-star"),
        "_sha2": ("HACL*", "hacl-star"),
        "_sha3": ("HACL*", "hacl-star"),
        "_sqlite3": ("SQLite", "sqlite"),
        "_ssl": ("OpenSSL", "openssl"),
        "_tkinter": ("libtommath, Henry Spencer's regex code, giftoppm and zlib", "tcl-tk-windows"),
        "audioop": ("Sun's G.711 code from SoX", "sox-g711"),
        "pyexpat": ("Expat", "expat"),
        "zlib": ("zlib", "zlib"),
    },
}

_HEADER = """\
THIRD-PARTY SOFTWARE NOTICES: BUNDLED PYTHON ENVIRONMENT
========================================================

This directory holds a Python runtime and the Python packages listed below.
Each entry names the license files that ship with it, relative to this
file's directory, or carries the license text itself.
"""


def _canonical(name: str) -> str:
    """The distribution's normalized name: lower case, ``-_.`` runs as one ``-``."""
    parts = name.lower().replace("_", "-").replace(".", "-").split("-")
    return "-".join(part for part in parts if part)


def license_files(dist: Distribution) -> list[Path]:
    """The license files ``dist`` installed in its ``.dist-info`` directory."""
    declared = {Path(entry).name for entry in dist.metadata.get_all("License-File") or ()}
    found = []
    for entry in dist.files or ():
        parts = entry.parts
        if not parts[0].endswith(".dist-info"):
            continue
        in_license_dir = len(parts) > 2 and parts[1].lower() in _LICENSE_DIRS
        named = len(parts) == 2 and (
            parts[1] in declared or parts[1].upper().startswith(_LICENSE_NAMES)
        )
        if in_license_dir or named:
            path = Path(dist.locate_file(entry)).resolve()
            if path.is_file():
                found.append(path)
    return sorted(found)


def render(
    dists: Iterable[Distribution],
    root: Path,
    extra_licenses: Path,
    runtime: tuple[str, Path | None],
    libraries: dict[str, tuple[str, str]],
) -> tuple[str, list[str]]:
    """The notices text, and a line for each component that has no license text.

    ``runtime`` is the interpreter's name and version and its license file;
    ``libraries`` maps each of its extension modules that ships to the native
    library it links (see ``_RUNTIME_LIBRARIES``).
    """
    root = root.resolve()
    sections = [_HEADER]
    missing = []
    name, runtime_license = runtime
    if runtime_license is None:
        missing.append(f"{name}: no LICENSE.txt in its standard library or its prefix")
    else:
        incorporated = sorted((extra_licenses / "runtime" / "cpython").iterdir())
        sections.append(
            f"{name}\n  {runtime_license.resolve().relative_to(root).as_posix()}\n"
            "  It also includes code from other projects; their license texts follow.\n\n"
            + "\n".join(p.read_text(encoding="utf-8") for p in incorporated)
        )

    modules_of: dict[tuple[str, str], list[str]] = {}
    for module, library in sorted(libraries.items()):
        modules_of.setdefault(library, []).append(module)
    for (library, folder), modules in sorted(modules_of.items()):
        texts = sorted((extra_licenses / "runtime" / folder).iterdir())
        sections.append(
            f"{library}, linked into the Python runtime ({', '.join(modules)})\n"
            "  The runtime ships no license file for it; its license text follows.\n\n"
            + "\n".join(p.read_text(encoding="utf-8") for p in texts)
        )

    by_name: dict[str, Distribution] = {}
    for dist in dists:
        by_name.setdefault(_canonical(dist.metadata["Name"]), dist)
    for key in sorted(by_name):
        dist = by_name[key]
        heading = f"{dist.metadata['Name']} {dist.version}"
        files = license_files(dist)
        if files:
            listed = "".join(f"  {p.relative_to(root).as_posix()}\n" for p in files)
            sections.append(f"{heading}\n{listed}")
            continue
        kept = extra_licenses / f"{key}-{dist.version}"
        texts = sorted(p for p in kept.iterdir() if p.is_file()) if kept.is_dir() else []
        if not texts:
            missing.append(
                f"{heading}: add its source distribution's license file under"
                f" {extra_licenses.name}/{kept.name}/"
            )
            continue
        sections.append(
            f"{heading}\n  Its wheel ships no license file; the license text of its source"
            " distribution follows.\n\n" + "\n".join(p.read_text(encoding="utf-8") for p in texts)
        )
    return "\n".join(sections), missing


def _runtime_license() -> Path | None:
    """CPython's ``LICENSE.txt``: in the standard library (POSIX) or the prefix (Windows)."""
    for directory in (Path(sysconfig.get_path("stdlib")), Path(sys.base_prefix)):
        candidate = directory / "LICENSE.txt"
        if candidate.is_file():
            return candidate
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, required=True, help="the notices file to write")
    parser.add_argument(
        "--extra-licenses",
        type=Path,
        required=True,
        help="license texts for distributions whose wheel has none, and under runtime/"
        " for the runtime's native libraries and the code it compiles in",
    )
    args = parser.parse_args(argv)
    text, missing = render(
        distributions(),
        args.output.parent,
        args.extra_licenses,
        (f"Python {platform.python_version()}", _runtime_license()),
        {
            module: library
            for module, library in _RUNTIME_LIBRARIES[sys.platform].items()
            if importlib.util.find_spec(module) is not None
        },
    )
    if missing:
        print("ERROR: no license text for:", *missing, sep="\n  ", file=sys.stderr)
        return 1
    args.output.write_text(text, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
