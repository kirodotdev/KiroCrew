"""Argv tests for the Windows disk, shadow-copy, boot and permission rows.

Each test reads one program's own arguments, as :mod:`kiro_crew.security.argv_rules`
hands them over: the words after the program, in the case they were written in.
The rows are the ``local-destructive-win-*`` rows of
:mod:`kiro_crew.security.denied_rules_catalog`.

The POSIX shell reader drops an unquoted backslash, so ``C:\\Windows\\System32``
would arrive as ``C:WindowsSystem32``. :func:`with_path_backslashes_as_slashes` gives
the reading these rows are matched on, where each backslash before a path-name
character is a ``/``, as it is to the Windows tools.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable

from .shell_normalizer_windows_paths import _PATH_SEPARATOR_BACKSLASH_RE

#: A drive letter alone (``D:``, ``d:\\``), the target ``format`` takes.
_DRIVE = re.compile(r"[a-z]:/?")

#: Variables that name a system folder, longest first, and the folder each names.
_SYSTEM_VARIABLES = (
    ("%programfiles(x86)%", "c:/program files (x86)"),
    ("%programfiles%", "c:/program files"),
    ("$env:programfiles", "c:/program files"),
    ("%systemroot%", "c:/windows"),
    ("$env:systemroot", "c:/windows"),
    ("%windir%", "c:/windows"),
    ("$env:windir", "c:/windows"),
    ("%systemdrive%", "c:"),
    ("$env:systemdrive", "c:"),
)

#: The system folders themselves. Only the Windows folder covers what is under it.
_SYSTEM_FOLDERS = frozenset({"c:", "c:/windows", "c:/program files", "c:/program files (x86)"})

#: A switch glued after the path by an escaped blank (``C:\\ /grant`` is one word).
_GLUED_SWITCH = re.compile(r"\s+/\S.*$")

#: The words in a diskpart line that erase or rewrite a disk, partition or volume.
_DISKPART_VERBS = (["clean"], ["format"], ["delete"], ["convert"])


#: ``icacls`` switches that change an ACL; the others only read or save one.
_ICACLS_CHANGES = (
    *("/grant", "/deny", "/remove", "/reset", "/setowner"),
    *("/setintegritylevel", "/inheritance", "/restore", "/substitute"),
)

#: ``bcdedit`` switches that remove boot entries or replace the whole store.
#: ``/deletevalue`` is left out: it is how a setting is undone (``safeboot``).
_BCDEDIT_REMOVES = frozenset({"/delete", "/import"})

#: The ``bcdedit /set`` settings that point Windows at another boot device or loader.
_BCDEDIT_BOOT_TARGETS = frozenset({"device", "osdevice", "path", "systemroot"})

#: ``bcdedit /set`` setting -> the values that turn recovery or boot-failure handling off.
_BCDEDIT_RECOVERY_OFF = {
    "recoveryenabled": frozenset({"no", "off", "false", "0"}),
    "bootstatuspolicy": frozenset(
        {"ignoreallfailures", "ignoreshutdownfailures", "ignorebootfailures"}
    ),
}


def with_path_backslashes_as_slashes(text: str) -> str:
    """*text* with each backslash before a path-name character read as ``/``.

    A backslash before a blank, a quote or a separator is left as the shell's escape.
    """
    return _PATH_SEPARATOR_BACKSLASH_RE.sub("/", text)


def _norm(word: str) -> str:
    """*word* lowercased, unquoted, with a leading ``-`` switch written as ``/``.

    The Windows tools here take ``-set`` as well as ``/set``.
    """
    low = word.lower().replace("\\", "/").strip("\"'")
    return "/" + low[1:] if low.startswith("-") else low


def is_system_path(word: str) -> bool:
    """True when *word* is the system drive's root, a Program Files folder itself, or
    the Windows folder or a path under it other than ``Windows\\Temp``.

    An app's own folder under Program Files, the temp folder and another drive's root
    are ordinary places to fix permissions, so they are not system paths here.
    """
    path = _GLUED_SWITCH.sub("", _norm(word)).rstrip("/")
    for variable, folder in _SYSTEM_VARIABLES:
        if path.startswith(variable):
            path = folder + path[len(variable) :]
            break
    # ``C:\\Windows\\Temp\\..\\System32`` is System32: resolve ``.`` and ``..`` first.
    # The drive is kept apart, so ``C:\\..\\Windows`` cannot climb above it.
    drive, rest = (path[:2], path[2:]) if re.match(r"[a-z]:", path) else ("", path)
    if rest.startswith("/") or (drive and rest):
        path = drive + posixpath.normpath("/" + rest.lstrip("/")).rstrip("/")
    if path in _SYSTEM_FOLDERS:
        return True
    return path.startswith("c:/windows/") and not (path + "/").startswith("c:/windows/temp/")


def diskpart_line_destroys(text: str) -> bool:
    """True when *text*, the whole command, names a diskpart verb that erases a disk.

    diskpart reads its commands from standard input or a ``/s`` script, never from its
    own arguments, so the verb is read off the line (``echo clean | diskpart``).
    shortcut: a ``/s`` script's file is not read, so ``diskpart /s wipe.txt`` is not
    refused; reading the file would need the gate to open files the agent names.
    """
    for chain in _split_command_chain(text.lower()):
        stages = chain.split("|")
        for at, stage in enumerate(stages):
            if "diskpart" in _line_words(stage):
                # Only what feeds diskpart's standard input, before it in the pipeline,
                # one diskpart command at a time: ``echo help clean`` asks for help, while
                # ``(echo help & echo clean)`` prints help and then runs ``clean``.
                for fed_line in re.split(r"(?<![<>])&|[,;\n]", " ".join(stages[:at])):
                    # The verb is the command's first word: ``select vdisk file=clean.vhdx``
                    # selects, and ``help clean`` asks for help.
                    if _fed_words(fed_line)[:1] in _DISKPART_VERBS:
                        return True
    return False


def _fed_words(line: str) -> "list[str]":
    """The words of the diskpart command *line* writes: after ``echo``, or in a quoted
    PowerShell string. A file another program prints (``type x.txt``) is not read, so
    its path's words are not a command.
    """
    echoed = re.search(r"\becho\b(.*)", line)
    if echoed:
        text = echoed.group(1)
    elif line.lstrip(" \t(").startswith(("'", '"')):
        # A PowerShell string written to the pipeline, not a quoted argument of a program.
        text = " ".join(a or b for a, b in re.findall(r"\"([^\"]*)\"|'([^']*)'", line))
    else:
        text = ""
    return re.findall(r"[a-z][a-z-]*", text)


def _line_words(text: str) -> "set[str]":
    """The words of *text*; a hyphenated name (``format-list``) is one word."""
    return set(re.findall(r"[a-z][a-z-]*", text))


def _split_command_chain(text: str) -> "list[str]":
    """*text* cut at ``&&``, ``||``, ``;``, ``&`` and a newline outside parentheses.

    ``(echo a && echo clean) | diskpart`` keeps the separators its group runs.
    """
    pieces, depth, start, i = [], 0, 0, 0
    while i < len(text):
        ch = text[i]
        depth += (ch == "(") - (ch == ")")
        two = text[i : i + 2]
        # The ``&`` of a redirection (``2>&1``, ``<&3``) joins, it does not separate.
        redirect = ch == "&" and i > 0 and text[i - 1] in "<>"
        if depth <= 0 and not redirect and (two in ("&&", "||") or ch in ";\n&"):
            pieces.append(text[start:i])
            i += 2 if two in ("&&", "||") else 1
            start = i
            continue
        i += 1
    pieces.append(text[start:])
    return pieces


def _switch_words(args: "list[str]") -> "list[str]":
    """Each argument's blank-separated words, normalized by :func:`_norm`.

    ``D:\\ /q`` arrives as the one word ``D: /q``: its backslash escaped the blank. The
    switch and drive tests read its words; the path tests read the whole word, since a
    quoted path holds blanks.
    """
    return [_norm(w) for a in args for w in a.split()]


def _formats_a_drive(_program: str, args: "list[str]") -> bool:
    return any(_DRIVE.fullmatch(w) for w in _switch_words(args))


def _any_call(_program: str, _args: "list[str]") -> bool:
    return True


def _wipes_free_space(_program: str, args: "list[str]") -> bool:
    return any(w == "/w" or w.startswith("/w:") for w in _switch_words(args))


def _deletes_shadows(_program: str, args: "list[str]") -> bool:
    words = [w for w in _switch_words(args) if not w.startswith("/")]
    # shortcut: ``resize shadowstorage`` can shrink storage and so delete copies, but it
    # grows it as often; it is not refused, since the target size alone cannot tell.
    return words[:1] == ["delete"]


def _wmic_deletes_shadows(_program: str, args: "list[str]") -> bool:
    words = set(_switch_words(args))
    return "delete" in words and any("shadowcopy" in w for w in words)


def _changes_boot_store(_program: str, args: "list[str]") -> bool:
    words = [_norm(a) for a in args]
    if not _BCDEDIT_REMOVES.isdisjoint(words):
        return True
    if "/set" not in words:
        return False
    # ``/set [{id}] <setting> <value>``: the value is data (a description may say "device").
    rest = words[words.index("/set") + 1 :]
    if rest[:1] and rest[0].startswith("{"):
        rest = rest[1:]
    setting, value = (rest + ["", ""])[:2]
    return setting in _BCDEDIT_BOOT_TARGETS or value in _BCDEDIT_RECOVERY_OFF.get(setting, ())


def _icacls_changes_system(_program: str, args: "list[str]") -> bool:
    paths = [a for a in args if not _norm(a).startswith("/")][:1]
    changes = any(w.startswith(_ICACLS_CHANGES) for w in _switch_words(args))
    return changes and any(is_system_path(p) for p in paths)


def _takeown_takes_system(_program: str, args: "list[str]") -> bool:
    return any(_norm(flag) == "/f" and is_system_path(path) for flag, path in zip(args, args[1:]))


#: rule id -> a test on the whole command, which must also hold for the row to refuse.
WINDOWS_LINE_TESTS: dict[str, Callable[[str], bool]] = {
    "local-destructive-win-diskpart": diskpart_line_destroys,
}

_ArgvTest = Callable[[str, "list[str]"], bool]

#: The switch that makes a native tool print its help and change nothing.
_HELP = frozenset({"/?"})

#: A PowerShell cmdlet also honours ``-WhatIf``; native tools ignore it.
_CMDLET_DRY_RUN = _HELP | {"/whatif", "/whatif:$true"}

#: The rows whose program is a PowerShell cmdlet.
_CMDLET_PROGRAMS = frozenset({"clear-disk", "format-volume"})

#: Options of these tools that take no value, so a word after one is not its value.
_KNOWN_SWITCHES = frozenset(
    {
        *("/force", "/removedata", "/removeoem", "/full", "/passthru", "/asjob"),
        *("/compress", "/uselargefrs", "/isdax", "/disableheatgathering", "/whatif"),
        # PowerShell's common switches.
        *("/verbose", "/debug", "/confirm"),
        *("/q", "/y", "/r", "/t", "/c", "/l", "/x", "/all", "/quiet", "/oldest"),
    }
)


def _unless_help(test: _ArgvTest) -> _ArgvTest:
    """*test*, except that a call asking for help (``/?``, ``-?``), or a cmdlet's
    ``-WhatIf`` dry run, only prints what it would do."""

    def tested(program: str, args: "list[str]") -> bool:
        dry_run = _CMDLET_DRY_RUN if program in _CMDLET_PROGRAMS else _HELP
        return not _asks_dry_run(args, dry_run) and test(program, args)

    return tested


def _asks_dry_run(args: "list[str]", dry_run: "frozenset[str]") -> bool:
    """True when a whole argument in *dry_run* (``/?``, ``-?``, ``-WhatIf``) is a switch.

    It is a switch only after a word that takes no value: a non-option word, a
    ``-Name:value`` word or a known switch. After ``-NewFileSystemLabel`` it is the
    label, and after an unknown option it may be that option's value, so it does not
    count; a quoted ``'Backup -WhatIf'`` is one argument and never matches.
    """
    words = [_norm(a) for a in args]
    for previous, word in zip(["", *words], words):
        if word not in dry_run:
            continue
        if not previous.startswith("/") or ":" in previous or previous in _KNOWN_SWITCHES:
            return True
    return False


#: rule id -> (the program it is about, the test on that program's arguments).
WINDOWS_PREDICATES: dict[str, tuple[str, _ArgvTest]] = {
    rule_id: (program, _unless_help(test))
    for rule_id, program, test in (
        ("local-destructive-win-format", "format", _formats_a_drive),
        ("local-destructive-win-diskpart", "diskpart", _any_call),
        ("local-destructive-win-clear-disk", "clear-disk", _any_call),
        ("local-destructive-win-format-volume", "format-volume", _any_call),
        ("local-destructive-win-cipher-wipe", "cipher", _wipes_free_space),
        ("local-destructive-win-vssadmin-delete", "vssadmin", _deletes_shadows),
        ("local-destructive-win-wmic-shadowcopy-delete", "wmic", _wmic_deletes_shadows),
        ("local-destructive-win-bcdedit-change", "bcdedit", _changes_boot_store),
        ("local-destructive-win-icacls-system", "icacls", _icacls_changes_system),
        ("local-destructive-win-takeown-system", "takeown", _takeown_takes_system),
    )
}
