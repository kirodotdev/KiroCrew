"""The ``.cmd`` launchers npm writes on Windows, copied from npm's ``cmd-shim``."""

from __future__ import annotations

from pathlib import Path

_START = (
    "@ECHO off\r\nGOTO start\r\n:find_dp0\r\nSET dp0=%~dp0\r\nEXIT /b\r\n:start\r\n"
    "SETLOCAL\r\nCALL :find_dp0\r\n"
)
_HEAD = (
    f"{_START}\r\n"
    'IF EXIST "%dp0%\\node.exe" (\r\n  SET "_prog=%dp0%\\node.exe"\r\n) ELSE (\r\n'
    '  SET "_prog=node"\r\n'
)
_PATHEXT = "SET PATHEXT=%PATHEXT:;.JS;=;%"
_TAIL = "endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "

#: cmd-shim 4.1 to 8 (npm 7 to 11), and cmd-shim 9. ``{}`` is the script npm names.
NPM_CMD_SHIMS = {
    "cmd-shim-8": f'{_HEAD}  {_PATHEXT}\r\n)\r\n\r\n{_TAIL}"%_prog%"  "%dp0%\\{{}}" %*\r\n',
    "cmd-shim-9": f'{_HEAD})\r\n\r\n{_TAIL}{_PATHEXT.replace("SET", "set")} & '
    '"%_prog%"  "%dp0%\\{}" %*\r\n',
}

#: What npm writes for a bin that is a Windows program.
NPM_PROGRAM_SHIM = f'{_START}"%dp0%\\{{}}"   %*\r\n'

#: The form yarn 1, pnpm and npm 6 write; pnpm sets ``NODE_PATH`` first.
OTHER_CMD_SHIM = (
    "@SETLOCAL\r\n@IF NOT DEFINED NODE_PATH (\r\n"
    '  @SET "NODE_PATH=C:\\store\\node_modules"\r\n) ELSE (\r\n'
    '  @SET "NODE_PATH=C:\\store\\node_modules;%NODE_PATH%"\r\n)\r\n'
    '@IF EXIST "%~dp0\\node.exe" (\r\n'
    '  "%~dp0\\node.exe"  "%~dp0\\{}" %*\r\n) ELSE (\r\n'
    f'  @{_PATHEXT}\r\n  node  "%~dp0\\{{}}" %*\r\n)\r\n'
)


def write_npm_cmd_shim(shim: Path, script: str, version: str = "cmd-shim-8") -> Path:
    """Write *shim* as npm would for *script*, a path relative to the shim's folder."""
    shim.parent.mkdir(parents=True, exist_ok=True)
    text = {**NPM_CMD_SHIMS, "program": NPM_PROGRAM_SHIM, "other": OTHER_CMD_SHIM}[version]
    text = text.replace("{}", script.replace("/", "\\"))
    shim.write_bytes(text.encode("utf-8"))
    return shim
