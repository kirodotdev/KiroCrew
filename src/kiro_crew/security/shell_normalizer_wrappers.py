"""Command lines carried by the non-POSIX wrappers: ``cmd /c``, PowerShell, ``script -c``.

:func:`kiro_crew.security.shell_normalizer._nested_shell_payloads` reads the script a
POSIX shell runs (``sh -c``, ``eval``, ``env -S``); this module reads the ones these
wrappers run, so every floor that walks nested payloads reads them too:

* ``cmd /c <line>``, ``cmd /r <line>`` and ``cmd /k <line>`` (``cmd.exe`` too) run the
  rest of the line;
* ``powershell -Command <line>`` and ``pwsh -c <line>`` run their remaining arguments,
  joined, as PowerShell; any prefix of ``-command`` (``-c``, ``-com``), with ``-``,
  ``--`` or ``/``, names it;
* ``Start-Process <program> -ArgumentList a,b`` (``saps``, ``start``) runs the program
  with those arguments;
* ``script -c <line>`` (util-linux; ``-qc``, ``-qec``, ``--command``) runs the line.

Every reading only ADDS payloads, so it adds refusals and never an allow. Like ``eval``'s
argument join, the cmd / PowerShell join is made at most once per call and not at all
when *allow_join* is false, which keeps the payload walk linear (see
``_nested_shell_payloads``). Each ``Start-Process`` reads only its own command and its
payload holds no ``Start-Process``, so those payloads cannot chain either. A wrapper word
that is a data consumer's argument (``echo cmd /c x``) is read as data.
"""

from __future__ import annotations

from typing import Callable

_CMD_PROGRAMS = frozenset({"cmd"})
_POWERSHELL_PROGRAMS = frozenset({"powershell", "pwsh"})
_START_PROCESS_PROGRAMS = frozenset({"start-process", "saps", "start"})
_SCRIPT_PROGRAMS = frozenset({"script"})
_WRAPPER_PROGRAMS = _CMD_PROGRAMS | _POWERSHELL_PROGRAMS | _SCRIPT_PROGRAMS

# Start-Process parameters that name the program and its arguments.
_FILE_PATH_PARAMS = ("filepath", "path", "pspath")
_ARGUMENT_LIST_PARAMS = ("argumentlist", "args")


def _ends_command(token: str) -> bool:
    """True if *token* is, or ends with, a control operator that ends a simple command."""
    return token.endswith((";", "&", "|")) or "|" in token


def _param_name(token: str) -> "str | None":
    """The name a PowerShell parameter token spells (``-Command`` -> ``command``), or ``None``."""
    if token.startswith("--"):
        name = token[2:]
    elif token.startswith(("-", "/")):
        name = token[1:]
    else:
        return None
    return name.split(":", 1)[0] or None


def _is_powershell_command_flag(token: str) -> bool:
    """True if *token* is PowerShell's ``-Command`` in any accepted abbreviation."""
    name = _param_name(token)
    return name is not None and "command".startswith(name)


def _cmd_command_payload(token: str) -> "str | None":
    """``""`` for cmd's bare ``/c`` / ``/r`` / ``/k``, the glued text for ``/cX``, else ``None``."""
    if len(token) < 2 or token[0] != "/" or token[1] not in "crk":
        return None
    return token[2:]


def _script_command_payload(token: str) -> "str | None":
    """``""`` when *token* is ``script``'s bare command option, the glued text when it carries
    one, else ``None``.

    The tiers lowercase their input, so the option letters that take a value (``-E``,
    ``-I``, ``-O``, ``-B``, ``-T``, ``-m``) cannot be told from the flags that do not; every
    letter before ``c`` is read as a flag, which can only find more payloads.
    """
    if token.startswith("--"):
        name, eq, value = token[2:].partition("=")
        if len(name) >= 1 and "command".startswith(name):
            return value if eq else ""
        return None
    if not token.startswith("-") or len(token) < 2:
        return None
    cluster = token[1:]
    at = cluster.find("c")
    if at < 0 or (at and not cluster[:at].isalpha()):
        return None
    return cluster[at + 1 :]


def _start_process_payload(
    tokens: "list[str]", start: int, program_basename: "Callable[[str], str]"
) -> "tuple[str, int]":
    """The command line ``Start-Process`` at ``tokens[start - 1]`` runs, and the index
    just past the command it reads.

    The named program first, then the other words in order, then the argument list, its
    commas read as word breaks. A parameter's value is the next word or the text after
    its colon (``-FilePath:x``). Parameter names are dropped and an unnamed parameter's
    value is kept as a word: the floors look for the program at any word of a command,
    so a stray value in front of it costs nothing. A ``Start-Process`` word is dropped
    too, so the payload holds no launcher of its own and its frame adds no reading.
    """
    program: list[str] = []
    rest: list[str] = []
    arguments: list[str] = []
    i = start
    while i < len(tokens):
        token = tokens[i]
        last = _ends_command(token)
        word = token.rstrip(";&|") if last else token
        name = _param_name(word) if word.startswith("-") else None
        i += 1
        if name is not None:
            into = None
            if any(full.startswith(name) for full in _FILE_PATH_PARAMS):
                into = program
            elif any(full.startswith(name) for full in _ARGUMENT_LIST_PARAMS):
                into = arguments
            value = word.partition(":")[2]
            if into is not None and not value and not last and i < len(tokens):
                last = _ends_command(tokens[i])
                value = tokens[i].rstrip(";&|")
                i += 1
            if into is not None and value:
                into.append(value.replace(",", " "))
        elif word and program_basename(word) not in _START_PROCESS_PROGRAMS:
            rest.append(word.replace(",", " "))
        if last:
            break
    return " ".join(program + rest + arguments), i


def wrapper_payloads(
    tokens: "list[str]",
    program_basename: "Callable[[str], str]",
    is_data_word: "Callable[[int], bool]",
    *,
    allow_join: bool = True,
    joined_out: "set[str] | None" = None,
) -> "list[str]":
    """The command lines the wrappers in *tokens* run, each a payload for the walk.

    One forward pass: a wrapper program arms its own option reading until the command
    it opens ends, and a ``Start-Process`` reads its own command once, so the cost is
    linear in the token count. *program_basename* and *is_data_word* are the reader's
    own program-word peel and data-consumer test (``echo cmd /c x`` prints words),
    passed in because this owner sits below the reader.
    """
    payloads: list[str] = []
    joined = False

    def _add_joined(line: str) -> None:
        payloads.append(line)
        if joined_out is not None:
            joined_out.add(line)

    armed: "str | None" = None
    skip_to = 0
    for i, token in enumerate(tokens):
        if i < skip_to:
            continue
        base = program_basename(token).removesuffix(".exe")
        if base in _START_PROCESS_PROGRAMS and not is_data_word(i):
            armed = None
            # Each launcher's own command, in any frame: its payload holds no launcher.
            line, skip_to = _start_process_payload(tokens, i + 1, program_basename)
            _add_joined(line)
            continue
        if base in _WRAPPER_PROGRAMS and not is_data_word(i):
            armed = base
            continue
        if armed in _CMD_PROGRAMS:
            glued = _cmd_command_payload(token)
        elif armed in _POWERSHELL_PROGRAMS:
            glued = "" if _is_powershell_command_flag(token) else None
        elif armed in _SCRIPT_PROGRAMS:
            glued = _script_command_payload(token)
        else:
            glued = None
        if glued is not None:
            if glued:
                payloads.append(glued)
            elif i + 1 < len(tokens):
                payloads.append(tokens[i + 1])
            # ``script`` runs one word; cmd and PowerShell run all the words that follow,
            # joined once per frame and not in a joined frame, as ``eval``'s join is.
            # A lone word after a bare flag is already its payload.
            more = i + (1 if glued else 2) < len(tokens)
            if armed not in _SCRIPT_PROGRAMS and allow_join and not joined and more:
                joined = True
                _add_joined(" ".join(([glued] if glued else []) + tokens[i + 1 :]))
            armed = None
        elif _ends_command(token):
            armed = None
    return payloads
