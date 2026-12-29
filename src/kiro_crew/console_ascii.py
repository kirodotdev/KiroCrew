"""Plain ASCII spellings of the CLI's symbols when Windows stdout is not a terminal.

``ensure_utf8_console()`` makes Python write UTF-8, but PowerShell decodes a
native command it captures or redirects (``$x = kirocrew doctor``,
``| Out-String``, ``> out.txt``) with ``[Console]::OutputEncoding``, the OEM
code page by default, so every ``⚠️``, ``→`` or ``✗`` comes back as mojibake.
A Windows console, and any output on Linux or macOS, keeps the symbols.
"""

from __future__ import annotations

import argparse
import re
import sys
from typing import Any, Iterable, Sequence

from kiro_crew import platform_compat

# Only the status symbols: punctuation such as quotes and dashes also occurs in
# data the CLI relays (JSON, memory entries, a model's reply), so it is kept.
_ASCII_SPELLINGS = {
    "⚠": "[!]",  # warning sign
    "→": "->",
    "←": "<-",
    "─": "-",  # box-drawing rule
    "✓": "OK",  # check mark
    "✔": "OK",  # heavy check mark
    "✅": "OK",  # check mark button
    "✗": "X",  # ballot x
    "✘": "X",  # heavy ballot x
    "❌": "X",  # cross mark
    "⏭": ">>",  # skip
    "⏹": "-",  # not running, not applicable
    "➖": "-",  # not checked
    "ℹ": "[i]",  # information
    "⛔": "X",  # no entry
    "⏸": "||",  # paused
    "⏳": "...",  # hourglass
    "⬇": "[v]",  # download
    "↪": "->",
    "•": "*",  # bullet
    "≥": ">=",
}
# Emoji the CLI decorates a line with. Dropped, with the space after them, only where it
# puts one; anywhere else it is part of a name (a folder ``C:\My 📁 Crew``) and stays.
_DECORATIONS = "👻🛡🔄🔒🔓🔐🔑🔧🔨🔍🔗📋📦📄📂📁📡🌐💾💡🧹🗑"
_DECORATION = re.compile(
    r"(^[ \t]*"  # the start of a line
    r"|^ *(?:config dir|janitor|ledgers): +"  # after a label the CLI decorates
    r"|: (?=🔒 auto-approve withheld by )"
    r"|^(?:Kiro Crew [\w.+-]+|Bye!) )"  # after a title (``Kiro Crew Doctor 👻``)
    "[" + _DECORATIONS + "]\\ufe0f? ?",
    re.MULTILINE,
)
# A symbol's own emoji variation selector goes with it; another emoji keeps its own.
_SYMBOL = re.compile("([" + "".join(_ASCII_SPELLINGS) + "])\\ufe0f?")
# Commands whose stdout carries the CLI's own status report. Any other command can
# print stored content there (``artifact show``, ``memory show``, a chat reply).
_STATUS_COMMANDS = frozenset(
    {
        "app",
        "config",
        "desktop",
        "doctor",
        "gateway",
        "restart",
        "restore",
        "resume",
        "security",
        "service",
        "setup",
        "snapshot",
        "status",
        "stop",
        "update",
    }
)


def to_ascii_symbols(text: str) -> str:
    """``text`` with each CLI symbol spelled in plain ASCII; other characters kept."""
    text = _DECORATION.sub(r"\1", text)
    return _SYMBOL.sub(lambda match: _ASCII_SPELLINGS[match.group(1)], text)


def _wants_machine_output(args: argparse.Namespace, argv: Sequence[str]) -> bool:
    """True for a run that prints machine-readable output (``--json``, ``--format csv``).

    Read from the parsed ``args``, so an abbreviation argparse accepted (``--js``,
    ``--form csv``) counts; ``argv`` still catches a command that parses its own
    arguments. Every ``--format`` other than the human-readable ``text`` and ``md``
    is an export.
    """
    options = vars(args)
    if any(name.startswith("json") and value for name, value in options.items()):
        return True
    formats = [options.get("format")]
    formats += [value for flag, value in zip(argv, argv[1:]) if flag == "--format"]
    formats += [arg.partition("=")[2] for arg in argv if arg.startswith("--format=")]
    return any(arg.startswith("--json") for arg in argv) or any(
        value not in (None, "text", "md") for value in formats
    )


class AsciiSymbolStream:
    """A text stream that writes the CLI's symbols in their ASCII spelling.

    Everything but ``write`` and ``writelines`` goes to the wrapped stream, so
    ``flush``, ``isatty``, ``reconfigure`` and ``buffer`` behave as before.
    """

    def __init__(self, stream: Any) -> None:
        self._stream = stream

    def write(self, text: str) -> int:
        self._stream.write(to_ascii_symbols(text))
        return len(text)

    def writelines(self, lines: Iterable[str]) -> None:
        for line in lines:
            self.write(line)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def _is_terminal(stream: Any) -> bool:
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def use_ascii_symbols_off_windows_terminal(
    args: argparse.Namespace, argv: Sequence[str] = ()
) -> None:
    """On Windows, wrap a stdout or stderr that is not a terminal in :class:`AsciiSymbolStream`.

    Only a :data:`_STATUS_COMMANDS` command gets its stdout wrapped; any other
    keeps stdout byte for byte and gets only its stderr wrapped. A no-op on
    POSIX, for a terminal, for an absent stream (``pythonw``), for a stream
    already wrapped, and for a run that asks for JSON or another export, whose
    contents a reader parses and must get byte for byte. Runs after
    ``ensure_utf8_console()``.
    """
    if not platform_compat.IS_WINDOWS or _wants_machine_output(args, argv):
        return
    command = getattr(args, "command", None)
    # ``config get`` prints a stored value, which must reach its reader unchanged.
    value = command == "config" and getattr(args, "config_action", None) == "get"
    status = command in _STATUS_COMMANDS and not value
    for name in ("stdout", "stderr") if status else ("stderr",):
        stream = getattr(sys, name, None)
        # Only the process's own stream: one a caller swapped in (a capture, a
        # ``redirect_stdout``) reads the text in Python, not through a code page.
        if stream is None or stream is not getattr(sys, f"__{name}__", None):
            continue
        if _is_terminal(stream):
            continue
        setattr(sys, name, AsciiSymbolStream(stream))
