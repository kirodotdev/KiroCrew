"""The file an npm Windows bin shim launches; callers import it from ``acp.launch``."""

from __future__ import annotations

import os
import re
from pathlib import Path

from kiro_crew.bounded_read import bounded_read

#: The ``.cmd`` npm's ``cmd-shim`` (4.1 on, so npm 7 on) writes for a
#: ``#!/usr/bin/env node`` script, whole: an edited one, or another tool's, is no match.
#: shortcut: a later cmd-shim that changes this text is no match either; add its form.
_NPM_NODE_SHIM = re.compile(
    r"""@ECHO off\s+GOTO start\s+:find_dp0\s+SET dp0=%~dp0\s+EXIT /b\s+:start\s+SETLOCAL\s+"""
    r"""CALL :find_dp0\s+IF EXIST "%dp0%\\node\.exe" \(\s+SET "_prog=%dp0%\\node\.exe"\s+"""
    r"""\) ELSE \(\s+SET "_prog=node"\s+(?:SET PATHEXT=%PATHEXT:;\.JS;=;%\s+)?\)\s+"""
    r"""endLocal & goto #_undefined_# 2>NUL \|\| title %COMSPEC% & """
    r"""(?:set PATHEXT=%PATHEXT:;\.JS;=;% & )?"%_prog%"\s+"%dp0%\\([^"%\r\n]+)" %\*\s*"""
)

#: The same from yarn 1, pnpm and npm 6, whole. pnpm sets ``NODE_PATH`` first.
_OTHER_NODE_SHIM = re.compile(
    r"""(?:@SETLOCAL\s+)?(?:@IF NOT DEFINED NODE_PATH \(\s+@SET "?NODE_PATH=[^"\n]*"?\n"""
    r"""\) ELSE \(\s+@SET "?NODE_PATH=[^"\n]*"?\n\)\s+)?"""
    r"""@IF EXIST "%~dp0\\node\.exe" \(\s+"%~dp0\\node\.exe"\s+"%~dp0\\([^"%\r\n]+)" %\*\s+"""
    r"""\) ELSE \(\s+(?:@SETLOCAL\s+)?@SET PATHEXT=%PATHEXT:;\.JS;=;%\s+"""
    r"""node\s+"%~dp0\\\1" %\*\s+\)\s*"""
)


#: Far longer than any shim: pnpm's ``NODE_PATH`` names a few folders.
_SHIM_MAX_CHARS = 1 << 14


def shim_script(shim: str, *, npm_only: bool = False) -> str | None:
    """The script the ``.cmd`` shim *shim* runs under Node, or ``None``.

    Read from the text, so it holds wherever the package is: an alias, a linked folder,
    ``node_modules/.bin``. For a shim the caller would otherwise run: trusting its text
    then gives it no more. Only a package manager's own text counts, since a person's
    wrapper may set something first. *npm_only* leaves out pnpm's, which does too.
    Blocking (reads a small file).
    """
    try:
        with open(shim, encoding="utf-8") as fh:
            text = bounded_read(fh, _SHIM_MAX_CHARS + 1)
    except (OSError, ValueError):
        return None
    if len(text) > _SHIM_MAX_CHARS:
        return None
    match = _NPM_NODE_SHIM.fullmatch(text)
    if match is None and not npm_only:
        match = _OTHER_NODE_SHIM.fullmatch(text)
    if match is None:
        return None
    here = os.path.dirname(os.path.abspath(shim))
    return os.path.normpath(os.path.join(here, match[1].replace("\\", os.sep)))


def _npm_windows_shim_target(shim: str, bin_name: str, package_target: Path) -> str | None:
    """The file an npm Windows bin shim launches, or ``None`` when *shim* is not one.

    On Windows, ``npm i -g`` cannot symlink a package's ``bin``, so it writes text
    shims into the global bin directory -- ``<bin_name>.cmd`` among them -- each
    running ``<that dir>/node_modules/<package_target>``. Python's ``CreateProcess``
    runs such a ``.cmd``, but a Node child does not: since the CVE-2024-27980 fix
    ``child_process.spawn``/``execFile`` refuse a ``.cmd`` or ``.bat`` without a shell
    (``spawn EINVAL``). A path Crew hands to a Node child to run is therefore the
    target the shim names, never the shim, with no shell in between.

    Matched by layout, not by reading the shim: a shim whose name is *bin_name* (any
    extension) sitting next to ``node_modules/<package_target>``. So it knows only the
    usual layout; :func:`shim_script` follows any.
    """
    path = Path(shim)
    if path.stem.casefold() != bin_name.casefold():
        return None
    target = path.parent / "node_modules" / package_target
    return str(target) if target.is_file() else None
