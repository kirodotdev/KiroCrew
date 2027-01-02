"""The file an npm Windows bin shim launches; callers import it from ``acp.launch``."""

from __future__ import annotations

import logging
import os
import re
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.acp.agent_env import agent_env_overlay
from kiro_crew.bounded_read import bounded_read
from kiro_crew.env import append_mcp_path_dirs

logger = logging.getLogger(__name__)

#: How every ``.cmd`` of npm's ``cmd-shim`` 4.1 and on (npm 7 on) begins.
_NPM_SHIM_HEAD = (
    r"""@ECHO off\s+GOTO start\s+:find_dp0\s+SET dp0=%~dp0\s+EXIT /b\s+:start\s+SETLOCAL\s+"""
    r"""CALL :find_dp0\s+"""
)

#: The ``.cmd`` npm's ``cmd-shim`` (4.1 on, so npm 7 on) writes for a
#: ``#!/usr/bin/env node`` script, whole: an edited one, or another tool's, is no match.
#: shortcut: a later cmd-shim that changes this text is no match either; add its form.
_NPM_NODE_SHIM = re.compile(
    _NPM_SHIM_HEAD + r"""IF EXIST "%dp0%\\node\.exe" \(\s+SET "_prog=%dp0%\\node\.exe"\s+"""
    r"""\) ELSE \(\s+SET "_prog=node"\s+(?:SET PATHEXT=%PATHEXT:;\.JS;=;%\s+)?\)\s+"""
    r"""endLocal & goto #_undefined_# 2>NUL \|\| title %COMSPEC% & """
    r"""(?:set PATHEXT=%PATHEXT:;\.JS;=;% & )?"%_prog%"\s+"%dp0%\\([^"%\r\n]+)" %\*\s*"""
)

#: npm's for a bin that is a Windows program, whole.
_NPM_PROGRAM_SHIM = re.compile(_NPM_SHIM_HEAD + r""""%dp0%\\([^"%\r\n]+\.exe)"\s+%\*\s*""")

#: The same as the first from yarn 1, pnpm and npm 6, whole. pnpm sets ``NODE_PATH`` first.
_OTHER_NODE_SHIM = re.compile(
    r"""(?:@SETLOCAL\s+)?(?:@IF NOT DEFINED NODE_PATH \(\s+@SET "?NODE_PATH=[^"\n]*"?\n"""
    r"""\) ELSE \(\s+@SET "?NODE_PATH=[^"\n]*"?\n\)\s+)?"""
    r"""@IF EXIST "%~dp0\\node\.exe" \(\s+"%~dp0\\node\.exe"\s+"%~dp0\\([^"%\r\n]+)" %\*\s+"""
    r"""\) ELSE \(\s+(?:@SETLOCAL\s+)?@SET PATHEXT=%PATHEXT:;\.JS;=;%\s+"""
    r"""node\s+"%~dp0\\\1" %\*\s+\)\s*"""
)


#: Far longer than any shim: pnpm's ``NODE_PATH`` names a few folders.
_SHIM_MAX_CHARS = 1 << 14


def shim_script(shim: str, *, npm_only: bool = False, programs: bool = False) -> str | None:
    """The script the ``.cmd`` shim *shim* runs under Node, or ``None``.

    Read from the text, so it holds wherever the package is: an alias, a linked folder,
    ``node_modules/.bin``. For a shim the caller would otherwise run: trusting its text
    then gives it no more. Only a package manager's own text counts, since a person's
    wrapper may set something first. *npm_only* leaves out pnpm's, which does too.
    *programs* also answers the ``.exe`` npm's shim for a Windows program runs. Blocking
    (reads a small file).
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
    if match is None and programs:
        match = _NPM_PROGRAM_SHIM.fullmatch(text)
    if match is None:
        return None
    here = os.path.dirname(os.path.abspath(shim))
    return os.path.normpath(os.path.join(here, match[1].replace("\\", os.sep)))


def shim_node(shim: str, search_path: str, pathext: str) -> str | None:
    """The Node npm's ``.cmd`` shim *shim* would run, by full path, or ``None``.

    The ``node.exe`` beside the shim, as the shim asks first, else the ``node`` on
    *search_path*. PATH is read as ``cmd.exe`` reads it: a folder may be quoted, and
    *pathext* orders the suffixes, less the ``.JS`` npm's shim takes out. A relative
    folder would name one in the project, so it is skipped. Blocking (stats files).
    """
    candidates = [os.path.join(os.path.dirname(shim), "node.exe")]
    suffixes = (pathext or ".EXE;.BAT;.CMD").lower().split(";")
    for folder in filter(os.path.isabs, (p.strip('"') for p in search_path.split(os.pathsep))):
        candidates += (os.path.join(folder, "node" + s) for s in suffixes if s not in ("", ".js"))
    node = next(filter(os.path.isfile, candidates), None)
    return os.path.abspath(node) if node else None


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


def _npm_alias_target(shim: str, bin_name: str) -> str | None:
    """The file npm's own shim for *bin_name* runs, whatever its package folder is called.

    For ``npm i -g <alias>@npm:<package>``, whose folder is the alias. The shim's text is
    the only place that names it, and the text is untrusted: the file must exist under the
    ``node_modules`` npm installs to for that shim, by the path as written. A link there is
    followed, as Node would. ``None`` otherwise. Blocking (reads a small file).
    """
    path = Path(os.path.abspath(shim))
    if path.stem.casefold() != bin_name.casefold():
        return None
    target = shim_script(shim, npm_only=True, programs=True)
    in_project = [part.casefold() for part in path.parent.parts[-2:]] == ["node_modules", ".bin"]
    modules = path.parent.parent if in_project else path.parent / "node_modules"
    if target is None or not Path(target).is_relative_to(modules) or not Path(target).is_file():
        logger.info("%s is not a launcher npm wrote for its own folder; it runs as it is", shim)
        return None
    return target


def _npm_windows_shim_argv(
    shim: str,
    bin_name: str,
    entries: Sequence[str | Path],
    search_path: str,
    *,
    node_name: str,
    extra_env: Mapping[str, str] | None = None,
) -> list[str] | None:
    """The argv that runs what an npm Windows ``.cmd`` shim launches, without the shim.

    *entries* are the files the package may start, preferred first, each relative to
    ``node_modules`` (:func:`_npm_windows_shim_target`); with none of them there, the shim
    may be an npm alias's (:func:`_npm_alias_target`). ``None`` off Windows, with no
    *entries*, and when *shim* is not a ``.cmd``/``.bat`` npm wrote for *bin_name*.
    Otherwise a ``.exe`` target runs as it is, and a script target runs under the
    ``node.exe`` beside the shim, as the shim itself would pick, else the *node_name*
    Crew's own PATH lookup finds (*search_path*), made absolute; ``[]`` when there is none.
    ``self_served_command`` asks for ``node.exe``, never a ``node.cmd``; the Node-adapter
    ladder asks for ``node``. An alias's script runs under the Node its shim would pick
    (:func:`shim_node`), a ``node.cmd`` too, by the ``PATHEXT`` of the child: *extra_env*,
    the session's, over ``agent.env``, over the gateway's. With *extra_env*, the alias
    lookup includes the child's contributed MCP folders and returns ``[]`` if Node is
    missing. Without it, a missing Node returns ``None`` so the shim can search a
    scheduled job's own PATH. Every path returned is absolute.
    Blocking (stats files, reads config).
    """
    if not platform_compat.IS_WINDOWS or Path(shim).suffix.casefold() not in (".cmd", ".bat"):
        return None
    if not entries:
        return None
    targets = (_npm_windows_shim_target(shim, bin_name, Path(entry)) for entry in entries)
    usual = next(filter(None, targets), None)
    target = usual or _npm_alias_target(shim, bin_name)
    if target is None:
        return None
    resolved = str(Path(target).resolve())
    if Path(resolved).suffix.casefold() == ".exe":
        return [resolved]
    if usual is None:
        env = {**os.environ, **agent_env_overlay(), **(extra_env or {})}
        if extra_env is not None:
            search_path = append_mcp_path_dirs(search_path)
        node = shim_node(shim, search_path, env.get("PATHEXT", ""))
    else:
        beside = Path(shim).parent / "node.exe"
        node = str(beside) if beside.is_file() else shutil.which(node_name, path=search_path)
    if node:
        return [os.path.abspath(node), resolved]
    if usual is None and extra_env is None:
        logger.info("no Node was found for %s; it runs as it is", shim)
        return None
    return []
