"""Tool-step labels as a Slack thread may show them.

A tool step's label is the dashboard's derived title (``tool_call_title``): a
humanized action ("Read config/loader.py", "Git status") when the command
classifies, else the raw command. That raw fallback is written for the
operator's own screen; a Slack thread is read by everyone in the channel, so
before a label goes there it loses what describes the machine rather than the
action:

* environment assignments (``VENV=/abs/.venv;``, ``FOO=1 cmd``,
  ``export X=…``, ``sudo X=… cmd``, PowerShell ``$env:X='…';`` and cmd
  ``set X=…``), which carry paths and values, not the action;
* absolute paths: under the session's working directory they become
  relative to it, under the home directory ``~/…`` (a Windows-shaped
  directory matched in any letter case, as Windows does); any other path
  rooted in a filesystem area (``/opt``, ``/var``, ``/usr``, ``/tmp``, ...)
  becomes ``…/parent/name``, and any other drive or backslash UNC path
  ``…\\parent\\name``; a path-shaped argument that is not one (``/api/v1``)
  stays;
* this host's name.

Display only. Nothing here decides what a command does or whether it may
run; the label already says no more than the command in effect, and this
only removes detail from it. Line breaks are kept, so a caller that cuts the
label to its first line still marks that more followed.
"""

from __future__ import annotations

import os
import re
import socket
from pathlib import PurePosixPath, PureWindowsPath

#: What a label with nothing left after the scrub reads.
FALLBACK_LABEL = "Run a command"
#: Model-authored and scanned on the event loop, so only this much is read.
MAX_LABEL_INPUT_CHARS = 4096
#: Stands for this host's name. Not ``<host>``: Slack reads ``<…>`` as markup.
HOST_PLACEHOLDER = "[host]"

# A chain of assignment words where a command starts: at the start of a line,
# after a separator or an opening brace/bang, or after a word that runs the
# rest as a command. Matched whole in one pass; the lead is kept.
_ASSIGNMENTS = re.compile(
    r"(?P<lead>(?:^|[;&|({!]|\b(?:sudo|time|then|do|else|env)\b(?:[ \t]+-\S+)*)[ \t]*)"
    r"(?:(?:(?i:export)[ \t]+)?"
    # A value is either quoted or unquoted, never a mix:
    # * quoted: one or more closed segments of ONE quote kind back to back
    #   (so doubled quotes, ``'a ''b'' c'``, are one value), counted only when a word
    #   boundary follows the last closing quote: whitespace, ``;``, ``&``,
    #   ``|``, ``)`` or the end of the text (cmd: whitespace, ``&``, ``|``,
    #   ``<``, ``>`` or the line end). Quoted segments may cross lines;
    # * unquoted: escapes and plain characters, no quote at all.
    # Neither fits (an unclosed quote, a quote after plain text, text glued
    # to a closing quote): the value is empty and the rest stays visible, so
    # the closing quote of an enclosing string (``sh -c "X='1'" && rm "b"``)
    # never pairs with a later quote and hides the command between them.
    # shortcut: ``A="a"b``, ``A=x"y"`` and unclosed quotes leave their quoted
    # text visible, and a doubled quote right before an enclosing string's
    # close (``sh -c "X=""" && rm " b"``) can still pair with a later quote
    # that a space follows; use a shell-aware parser to scrub shell quoting.
    # PowerShell escapes with backtick, POSIX with backslash: combining them
    # would let a PowerShell backslash hide a backtick-escaped quote.
    # Each escape reads what follows one way only (CRLF whole, never CR then
    # LF), and segments always end at a quote, so a failed boundary gives
    # back each segment once: linear, not 2**n.
    r"(?:(?:(?i:\$env:)[A-Za-z_][A-Za-z0-9_]*[ \t]*=[ \t]*"
    r"(?:(?:(?:\"(?:[^\"`]|`(?:\r\n|\r(?!\n)|[^\r]|\Z))*\")+|(?:'[^']*')+)(?=[\s;&|)]|\Z)"
    r"|(?:`(?:\r\n|\r(?!\n)|[^\r]|\Z)|[^\s;&|\"'`])*)"
    r"|[A-Za-z_][A-Za-z0-9_]*="
    r"(?:(?:(?:\"(?:[^\"\\]|\\(?:\r\n|\r(?!\n)|[^\r]|\Z))*\")+|(?:'[^']*')+)(?=[\s;&|)]|\Z)"
    r"|(?:\\(?:\r\n|\r(?!\n)|[^\r]|\Z)|[^\s;&|\"'\\])*))[ \t]*)+"
    # cmd values stop only at unquoted, unescaped operators. A backslash is
    # ordinary here, including before a quote; only caret escapes outside it.
    # ``set "X=a ""b"" c"`` opens a quote before the name, and cmd toggles
    # quoting at each ``"``, so the same closed segments and boundary read
    # the rest. cmd quotes end at the line end, so a segment stays on its line.
    # The keyword is ``set`` or ``SET`` only: ``Set X=1 and rerun`` is prose.
    # An unquoted value also ends at a ``;`` before a space or line end, where
    # another shell's statement or a sentence goes on (``SET a=b; SELECT``);
    # cmd's own ``PATH=C:\a;C:\b`` lists put no space there.
    r"|(?:set|SET)[ \t]+(?:\"[A-Za-z_][A-Za-z0-9_]*=[^\"\n]*\"(?:\"[^\"\n]*\")*"
    r"(?=[\s&|<>]|$)"
    r"|[A-Za-z_][A-Za-z0-9_]*=(?:(?:\"[^\"\n]*\")+(?=[\s&|<>]|$)"
    r"|(?:\^(?:\r\n|\r(?!\n)|[^\r]|\Z)|;(?=[^ \t\r\n])|[^\"^&|<>;\n])*))"
    r"[ \t]*)",
    re.MULTILINE,
)
# A separator left with no command before or after it.
_DANGLING = re.compile(r"^[ \t]*(?:;|&&|\|\|)[ \t]*|(?:;|&&|\|\|)[ \t]*(?=;|&&|\|\||$)", re.M)
# An absolute path token. Not preceded by a word character, a dot, a tilde, a
# slash, a dash or a colon, so relative paths, ``~/x`` and URLs are left alone.
_ABS_PATH = re.compile(r"(?<![\w.~/:-])/[^\s'\"`;|&<>():]*")
# A Windows drive path (``C:\x``, ``C:/x``, ``\\?\C:\x``) or backslash UNC path
# (``\\host\share\x``), with the same left context and stops as ``_ABS_PATH``.
# ``//host/share`` is left to ``_ABS_PATH``: POSIX reads it as a ``//`` root.
_WIN_PATH = re.compile(
    r"(?<![\w.~/:\\-])(?:(?:\\\\[?.]\\)?[A-Za-z]:[\\/]|\\\\[^\\/\s'\"`;|&<>():]+\\[^\\/\s'\"`;|&<>():]+)"
    r"[^\s'\"`;|&<>():]*"
)
# A directory written the Windows way, which Windows matches in any case.
_WIN_SHAPED = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|//)")
#: First components that make an absolute path a filesystem location.
_FS_ROOTS = frozenset(
    {
        "home",
        "Users",
        "root",
        "local",
        "opt",
        "var",
        "srv",
        "mnt",
        "media",
        "usr",
        "tmp",
        "private",
        "Volumes",
        "data",
        "nix",
        "workspace",
        "workplace",
        "etc",
    }
)


def _variants(path: str) -> list[str]:
    """*path* as written and resolved, in both separator styles, longest first."""
    out: set[str] = set()
    for p in (path, os.path.realpath(path) if path else ""):
        for v in (p, p.replace("\\", "/")):
            v = v.rstrip("/\\")
            if len(v) > 1:
                out.add(v)
    return sorted(out, key=len, reverse=True)


def _hostnames() -> list[str]:
    try:
        name = socket.gethostname()
    except OSError:
        return []
    names = {name, name.split(".", 1)[0]}
    return sorted((n for n in names if len(n) >= 3), key=len, reverse=True)


def _replace_prefix(text: str, prefix: str, with_sep: str, bare: str) -> str:
    """Replace *prefix* wherever it starts a path (any left context) in *text*."""
    # Either separator may follow: a Windows path is often written with ``/``
    # after a ``\``-separated root (``C:\Users\me/src/x``).
    flags = re.IGNORECASE if _WIN_SHAPED.match(prefix) else 0
    text = re.sub(re.escape(prefix) + r"[/\\]", lambda _m: with_sep, text, flags=flags)
    return re.sub(re.escape(prefix) + r"(?![\w.\-/\\])", lambda _m: bare, text, flags=flags)


def _path_label(path: str) -> str:
    # The label quotes a POSIX-shaped path (``_ABS_PATH`` matches only those),
    # so it is read as one on every host. Its root (``/``, or the ``//`` POSIX
    # keeps distinct) is not a component.
    parts = [p for p in PurePosixPath(path).parts if p.strip("/")]
    if len(parts) <= 1 or parts[0] not in _FS_ROOTS:
        return path
    return f"…/{PurePosixPath(*parts[-2:])}"


def _win_path_label(path: str) -> str:
    # A drive or UNC path is always a filesystem location. A UNC anchor names
    # a server and share, so it never stays; a drive keeps a one-part path as
    # ``_path_label`` keeps ``/tmp``.
    win = PureWindowsPath(path)
    parts = win.parts[1:]
    if len(parts) <= 1 and not win.drive.startswith("\\"):
        return path
    return "\\".join(("…", *parts[-2:]))


def slack_step_label(label: str, cwd: str = "") -> str:
    """*label* with environment assignments, absolute paths and this host removed."""
    text = (label or "")[:MAX_LABEL_INPUT_CHARS]
    if not text.strip():
        return text
    text = _ASSIGNMENTS.sub(lambda m: m.group("lead"), text)
    text = _DANGLING.sub("", text)
    # The session's own directories, anywhere they appear (``-I<cwd>/inc``,
    # ``host:<home>/x``, ``file://<home>/x``): the cwd first, as it usually
    # lies under home.
    for root in _variants(cwd) if cwd else []:
        text = _replace_prefix(text, root, "", ".")
    for home in _variants(os.path.expanduser("~")) + _variants(os.environ.get("HOME", "")):
        text = _replace_prefix(text, home, "~/", "~")
    text = _WIN_PATH.sub(lambda m: _win_path_label(m.group(0)), text)
    text = _ABS_PATH.sub(lambda m: _path_label(m.group(0)), text)
    for host in _hostnames():
        text = re.sub(rf"(?i)(?<![\w-]){re.escape(host)}(?![\w-])", HOST_PLACEHOLDER, text)
    lines = (" ".join(line.split()) for line in text.split("\n"))
    text = "\n".join(line for line in lines if line)
    text = text.strip()
    return text or FALLBACK_LABEL
