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
* ``script -c <line>`` (util-linux; ``-qc``, ``-qec``, ``--command``) runs the last
  command option's line; every such option contributes a payload.

Every reading only ADDS payloads, so it adds refusals and never an allow. Like ``eval``'s
argument join, the cmd / PowerShell join is made at most once per call and not at all
when *allow_join* is false, which keeps the payload walk linear (see
``_nested_shell_payloads``). Nested ``Start-Process`` levels share one forward scan;
each emits only its own words, so launcher payloads cannot form shrinking chains.
A wrapper word that is a data consumer's argument (``echo cmd /c x``) is read as data.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

_CMD_PROGRAMS = frozenset({"cmd"})
_POWERSHELL_PROGRAMS = frozenset({"powershell", "pwsh"})
_START_PROCESS_PROGRAMS = frozenset({"start-process", "saps", "start"})
_SCRIPT_PROGRAMS = frozenset({"script"})
_WRAPPER_PROGRAMS = _CMD_PROGRAMS | _POWERSHELL_PROGRAMS | _SCRIPT_PROGRAMS

# PowerShell 7 Start-Process and common parameters: aliases, takes a value.
_START_PROCESS_PARAMS = {
    "filepath": (("pspath", "path"), True),
    "argumentlist": (("args",), True),
    "credential": (("runas",), True),
    "workingdirectory": ((), True),
    "loaduserprofile": (("lup",), False),
    "nonewwindow": (("nnw",), False),
    "passthru": ((), False),
    "redirectstandarderror": (("rse",), True),
    "redirectstandardinput": (("rsi",), True),
    "redirectstandardoutput": (("rso",), True),
    "verb": ((), True),
    "windowstyle": ((), True),
    "wait": ((), False),
    "usenewenvironment": ((), False),
    "environment": ((), True),
    "verbose": (("vb",), False),
    "debug": (("db",), False),
    "erroraction": (("ea",), True),
    "warningaction": (("wa",), True),
    "informationaction": (("infa",), True),
    "progressaction": (("proga",), True),
    "errorvariable": (("ev",), True),
    "warningvariable": (("wv",), True),
    "informationvariable": (("iv",), True),
    "outvariable": (("ov",), True),
    "outbuffer": (("ob",), True),
    "pipelinevariable": (("pv",), True),
    "whatif": (("wi",), False),
    "confirm": (("cf",), False),
}
_START_PROCESS_WORDS = frozenset(
    name + suffix for name in _START_PROCESS_PROGRAMS for suffix in ("", ".exe", ".cmd", ".bat")
)


def _start_process_parameter(name: str) -> "tuple[str, bool]":
    """Exact names/aliases win, then unique prefixes of names AND aliases.

    Unknown/ambiguous names cannot run in PowerShell. Keep the discarded-value
    reading: it preserves existing refusals without branching over invalid bindings.
    """
    for full, (aliases, takes_value) in _START_PROCESS_PARAMS.items():
        if name == full or name in aliases:
            return full, takes_value
    matches = [
        full
        for full, (aliases, _) in _START_PROCESS_PARAMS.items()
        if any(candidate.startswith(name) for candidate in (full, *aliases))
    ]
    if len(matches) == 1:
        full = matches[0]
        return full, _START_PROCESS_PARAMS[full][1]
    return "", True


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
    return name is not None and "command".startswith(name.lower())


def _cmd_line_args(args: "list[str]") -> "list[str] | None":
    """The words after ``/c``, ``/r`` or ``/k`` in a ``cmd`` argv, past other ``/x`` switches.

    cmd.exe also takes the switch glued to another switch or to the line (``/s/c``,
    ``/c"dir"``); the rest of that word is then the first word of the line. The one
    reader of cmd's switches: ``argv_rules`` and :func:`wrapper_payloads` both use it.
    """
    for i, arg in enumerate(args):
        if not arg.startswith("/"):
            return None
        low = arg.lower()
        # The earliest switch in the word starts the line; later ``/r`` etc. are its text.
        found = [at for at in (low.find(s) for s in ("/c", "/r", "/k")) if at != -1]
        if found:
            tail = arg[min(found) + 2 :]
            return ([tail] if tail else []) + args[i + 1 :]
    return None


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


@dataclass
class _StartProcessLevel:
    program: list[str] = field(default_factory=list)
    rest: list[str] = field(default_factory=list)
    arguments: list[str] = field(default_factory=list)
    # Split argument continuations retain their order only within this value token.
    argument_end: int = -1
    # Parameter and last word of its value; -1 takes the whole next token.
    value: "tuple[str, int] | None" = None


def _start_process_payloads(
    tokens: "list[str]", start: int, program_basename: "Callable[[str], str]", nest: bool
) -> "tuple[list[str], int]":
    """Read nested launchers in one forward pass, without copying ancestor suffixes.

    With *nest* false a launcher word is dropped and its words stay in the enclosing
    level: the flat reading, which keeps a launcher word that is only data (``-ArgumentList
    x,start``) from splitting the program from its words. :func:`wrapper_payloads` takes
    both readings, so each only adds payloads.

    Each level owns disjoint words, emitted as program, positionals, then arguments.
    A launcher opens a level rather than entering a payload for the walk to re-read;
    a command terminator closes that level and resumes its parent. Split a value's
    commas/spaces once. Parameters inside that value consume their own next word,
    while an unsplit parameter's next token remains its complete value.
    """
    levels = [_StartProcessLevel()]
    payloads: list[str] = []

    def finish() -> None:
        level = levels.pop()
        line = " ".join(level.program + level.rest + level.arguments)
        if line:
            payloads.append(line)

    ordinal = 0
    i = start
    while i < len(tokens):
        token = tokens[i]
        words = [part for atom in token.split() for part in atom.split(",")]
        split_value = "," in token or any(char.isspace() for char in token)
        i += 1
        first = ordinal
        end = ordinal + len(words) - 1
        for raw in words:
            at = ordinal
            ordinal += 1
            raw = raw.strip("'\"")
            level = levels[-1]
            if level.value is not None and 0 <= level.value[1] < at:
                level.value = None
            name = _param_name(raw.lower()) if level.value is None and raw.startswith("-") else None
            # Dequoting loses whether an operator was literal. Bound values and
            # split value tokens cannot prove a command boundary; keep reading.
            last = (
                not split_value
                and not (name is not None and ":" in raw)
                and level.value is None
                and _ends_command(raw)
            )
            word = raw.rstrip(";&|").strip("'\"") if last else raw
            if name is not None:
                parameter, takes_value = _start_process_parameter(name)
                _, colon, word = word.partition(":")
                if takes_value:
                    # Whole parameters bind the next token. Inside a split value,
                    # bind one part, never the remaining comma run. A leading
                    # colon parameter still owns its original token's value.
                    bound = (
                        (end if at == first else at) if colon else (-1 if first == end else at + 1)
                    )
                    level.value = (parameter, bound)
                if colon and not word and takes_value:
                    # ``-FilePath: x``: an empty colon binds the next word, read here as a
                    # parameter instead when it is one, so a value never hides a name.
                    after = at - first + 1
                    nxt = words[after] if after < len(words) else "".join(tokens[i : i + 1])
                    if not nxt.strip("'\"").startswith("-"):
                        level.value = (parameter, -1 if first == end else at + 1)
                if not colon or not takes_value:
                    word = ""
            if word:
                if level.value is None:
                    into: list[str] | None = (
                        level.arguments if at <= level.argument_end else level.rest
                    )
                else:
                    parameter, bound = level.value
                    if bound < 0:
                        level.value = (parameter, end)
                    if parameter == "argumentlist":
                        level.argument_end = end
                    into = (
                        level.program
                        if parameter == "filepath"
                        else level.arguments if parameter == "argumentlist" else None
                    )
                if into is not None:
                    if program_basename(word).lower() not in _START_PROCESS_WORDS:
                        into.append(word)
                    elif nest:
                        levels.append(_StartProcessLevel())
            if last:
                finish()
                if not levels:
                    return payloads, i
        # A comma-space list (``-ArgumentList '-m', 'x', 'y'``) is one PowerShell
        # value: a trailing or leading comma keeps the binding open for the next token.
        value = levels[-1].value if levels else None
        nxt = tokens[i] if i < len(tokens) else ""
        if value is not None and value[0] == "argumentlist" and value[1] == end:
            if token.rstrip().endswith(",") or nxt.lstrip().startswith(","):
                levels[-1].value = (value[0], -1)
    while levels:
        finish()
    return payloads, i


def _literal_list_tokens(tokens: "list[str]", start: int, end: int) -> "list[str] | None":
    """An additional reading of literal PowerShell lists, including split-token values.

    Dequoting cannot prove whether parentheses were syntax or data. Keep the original
    reading too; this one groups each list once, with its delimiters read as spaces.
    """
    result: list[str] = []
    parts: list[str] = []
    depth = 0
    found = False
    for token in tokens[start:end]:
        opens = token.count("(")
        found |= bool(opens)
        depth = max(0, depth + opens - token.count(")"))
        parts.append(token.replace("@(", "(").replace("(", " ").replace(")", " "))
        if depth == 0:
            result.append(" ".join(parts))
            parts.clear()
    if parts:
        result.append(" ".join(parts))
    return result if found else None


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
    script_armed = False
    script_value_at = -1
    skip_to = 0
    for i, token in enumerate(tokens):
        # A command value belongs to script, even when it names another wrapper or
        # ends in an operator. Only its surrounding argv can end this invocation.
        if script_armed and i != script_value_at:
            command = _script_command_payload(token)
            if command is not None:
                if command:
                    payloads.append(command)
                elif i + 1 < len(tokens):
                    payloads.append(tokens[i + 1])
                    script_value_at = i + 1
            elif _ends_command(token):
                script_armed = False
        base = program_basename(token)
        base = base[:-4] if base.lower().endswith((".exe", ".cmd", ".bat")) else base
        base = base.lower()  # Windows names its programs in any case
        # A launcher inside a command already read opened its own level there; every
        # other wrapper is still read, since that reading cannot prove where it ended.
        if base in _START_PROCESS_PROGRAMS and i >= skip_to and not is_data_word(i):
            armed = None
            # The nested and the flat reading; neither payload holds a launcher word.
            nested, skip_to = _start_process_payloads(tokens, i + 1, program_basename, True)
            flat, flat_end = _start_process_payloads(tokens, i + 1, program_basename, False)
            skip_to = max(skip_to, flat_end)
            seen = set(nested)
            for line in nested + [line for line in flat if line not in seen]:
                _add_joined(line)
            literal = _literal_list_tokens(tokens, i + 1, skip_to)
            if literal is not None:
                seen.update(flat)
                for nest in (True, False):
                    lines, _ = _start_process_payloads(literal, 0, program_basename, nest)
                    for line in lines:
                        if line not in seen:
                            seen.add(line)
                            _add_joined(line)
            continue
        if base in _WRAPPER_PROGRAMS and not is_data_word(i):
            if base in _SCRIPT_PROGRAMS:
                script_armed = True
                armed = None
            else:
                armed = base
            continue
        if armed in _CMD_PROGRAMS:
            rest = _cmd_line_args([token])
            glued = None if rest is None else "".join(rest)
        elif armed in _POWERSHELL_PROGRAMS:
            glued = "" if _is_powershell_command_flag(token) else None
        else:
            glued = None
        if glued is not None:
            if glued:
                payloads.append(glued)
            elif i + 1 < len(tokens):
                payloads.append(tokens[i + 1])
            # cmd and PowerShell run the words that follow up to the end of their
            # command (``cmd /c x && git y`` runs ``x`` only), joined once per frame
            # and not in a joined frame, as ``eval``'s join is. A lone word after a
            # bare flag is already its payload.
            if allow_join and not joined:
                words = [glued] if glued else []
                # By index: a slice would copy the rest of the batch for every flag.
                for at in range(i + 1, len(tokens)):
                    word = tokens[at]
                    last = _ends_command(word)
                    word = word.rstrip(";&|") if last else word
                    if word:
                        words.append(word)
                    if last:
                        break
                if len(words) > 1:
                    joined = True
                    _add_joined(" ".join(words))
            armed = None
        elif _ends_command(token):
            armed = None
    return payloads
