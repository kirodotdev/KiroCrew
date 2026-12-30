"""Whether a line that says "only looks" or "nothing changes" may be said at all.

The rule is that such a line appears only when every part is read and proven
harmless: the command, each of its options, its input, and the rest of its pipe.
One doubt, and the command gets its usual line. Nothing here claims more than that.
"""

from __future__ import annotations

import re
from typing import Sequence

from kiro_crew.security.shell_commands import ShellCommand

from .steps import _value

_BEFORE = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!", "{"})
_CLOSERS = frozenset({"}", "done", "fi", "esac"})
#: Words before a program that may write a file or hand it words that are not read here.
_CARRIERS = frozenset(
    {"env", "xargs", "nohup", "exec", "coproc", "flock", "setsid", "stdbuf", "ionice", "strace"}
)
#: A redirect that reads nothing and writes to no file.
_HARMLESS = re.compile(r"[012]?>&[012]|(?:[012]|&)?>>?/dev/null|0?</dev/null")
#: Programs that only print what they read, with every option that keeps them so.
_READERS = {
    "cat": r"-[AbeEnstTuv]+",
    "head": r"-[qv]+|-\d+|-[nc]-?\d*|\d+",
    "tail": r"-[qvfF]+|-\d+|-[nc]\+?\d*|\+?\d+",
    "grep": r"-[ivnEFGPwxcoHhlLqsarRI]+|-[ABCm]\d*|-e|--color(?:=\w+)?|--line-buffered",
    "wc": r"-[lwcmL]+",
    "sort": r"-[nrukbfhVdgM]+",
    "uniq": r"-[cdui]+",
    "cut": r"-[dfcb].*|-s|--complement",
    "tr": r"-[cdsC]+",
    "jq": r"-[rcesSMnRj]+",
}
#: Variables that only choose an account or a language, never a program to run.
_SAFE_NAME = re.compile(
    r"[a-z][a-z0-9_]*|\w*PID|AWS_(?:PROFILE|REGION|DEFAULT_REGION)"
    r"|GH_(?:TOKEN|REPO|HOST)|GITHUB_TOKEN|LC_ALL|LANG|NO_COLOR"
)


def safe_variable(name: str) -> bool:
    """Whether setting *name* leaves a command doing what it did."""
    return bool(_SAFE_NAME.fullmatch(name))


#: A word before the program that changes neither the program nor its words.
_PLAIN_BEFORE = _BEFORE | {"sudo", "time", "command", "nice", "builtin"}
#: An earlier part of the line that leaves a later program doing something else.
_REWIRES = re.compile(
    r"\bgit\b[^;&|\n]*\bconfig\b(?![^;&|\n]*--(?:get|list)\b)|\bgh\s+(?:config\s+set|alias|extension)\b"
    r"|\baws\s+configure\b|\b(?:cp|mv|ln|install|tee|rsync|curl|wget)\b[^;&|\n]*"
    r"(?:/s?bin/|/hooks/|\.gitconfig|\.git/|\.aws/|\.kube/|\.config/gh)"
    r"|>\s*\S*(?:/s?bin/|/hooks/|\.gitconfig|\.git/|\.aws/|\.kube/|\.config/gh)"
)
#: Ways other than ``name=value`` to put words with spaces or options into a variable.
_BINDS = re.compile(
    r"\bread\b|\bprintf\s+-v\b|\$\{\w+:?=|\bIFS=|\b(?:declare|typeset|local|readonly)\b"
    r"|\bfor\s+\w+\s+in\b[^;\n]*[\"']"
)


def rewired(before: str) -> bool:
    """Whether *before*, the line so far, changes what a later program does."""
    return bool(_REWIRES.search(before))


def binds_words(source: str) -> bool:
    return bool(_BINDS.search(source))


def runs_directly(before: Sequence[str]) -> bool:
    """Whether the words before a program are all known to hand it on unchanged."""
    timed = False
    for raw in before:
        name, eq, _ = raw.partition("=")
        if raw == "timeout":
            timed = True
        elif timed and re.fullmatch(r"\d+(?:\.\d+)?[smhd]?", raw):
            timed = False
        elif not (raw in _PLAIN_BEFORE or (eq and name.isidentifier() and safe_variable(name))):
            return False
    return True


def _argv(command: ShellCommand) -> list[str]:
    words = [w.raw for w in command.argv]
    while words and words[0] in _BEFORE:
        words.pop(0)
    return words


def _redirects_harmless(command: ShellCommand) -> bool:
    return all(
        _HARMLESS.fullmatch(op.raw + (target.raw if target else ""))
        for op, target in command.redirects
    )


def _plain_reader(command: ShellCommand) -> bool:
    words = list(command.argv)
    if not words or not _redirects_harmless(command):
        return False
    options = _READERS.get(words[0].raw)
    if options is None:
        return False
    operands = 0
    for word in words[1:]:
        value = _value(word)
        if value is None:
            return False
        if value.startswith("-") and value != "-":
            if not re.fullmatch(options, value):
                return False
        else:
            operands += 1
    # A second name given to ``uniq`` is the file it writes.
    return words[0].raw != "uniq" or operands <= 1


def place_of(command: ShellCommand) -> tuple[int, int]:
    """Where *command* stands in its text: the same for every reading of it."""
    return (command.steps[0].start, command.steps[-1].end) if command.steps else (-1, -1)


def calm_commands(top: Sequence[ShellCommand]) -> frozenset[tuple[int, int]]:
    """Where each command of *top* stands whose pipe leaves a calm line possible."""
    pipes: list[list[ShellCommand]] = [[]]
    inside: set[tuple[int, int]] = set()
    depth: list[bool] = []
    before: ShellCommand | None = None
    for command in top:
        words = _argv(command)
        piped = before is not None and before.separator in ("|", "|&")
        # A compound whose output goes elsewhere takes every inner command's with it.
        closes = (words[:1] and words[0] in _CLOSERS) or (not words and command.redirects)
        if closes and (command.redirects or command.separator == "|"):
            return frozenset()
        if not words and (command.separator == "|" or (piped and command.separator == "&")):
            return frozenset()
        if command.separator == "`" or words[:1] in (["alias"], ["function"]):
            return frozenset()
        if words[:1] == ["exec"] and command.redirects:
            return frozenset()
        # Words run into "(": a function's body, or a zsh qualifier that runs code.
        # Only "$(" and "<(" are read as what they are.
        if command.separator == "(" and words:
            if not (words[-1].endswith("$") or any(t is None for _, t in command.redirects)):
                return frozenset()
        if any(depth):
            inside.add(place_of(command))
        if command.separator == "(":
            consumed = bool(words) and words[-1].endswith("$")
            depth.append(consumed or any(t is None for _, t in command.redirects))
        elif command.separator == ")" and depth:
            depth.pop()
        pipes[-1].append(command)
        if command.separator != "|":
            pipes.append([])
        before = command
    found = set()
    for pipe in pipes:
        for command in pipe:
            words = _argv(command)
            if (
                words
                and place_of(command) not in inside
                and words[0] not in _CARRIERS
                and not (words[0] == "time" and words[1:2] and words[1].startswith("-"))
                and _redirects_harmless(command)
                and all(_plain_reader(other) for other in pipe if other is not command)
            ):
                found.add(place_of(command))
    return frozenset(found)


def signal_zero(program: str, values: Sequence[str], assigned: bool, raws: Sequence[str]) -> bool:
    """Whether ``kill``, ``pkill`` or ``killall`` only asks whether programs run."""
    values = list(values)
    zero = ("-0",) if program == "kill" else ("-0", "--signal=0")
    skip = 1 if values[:1] and values[0] in zero else 0
    # ``pkill -s`` is a session and ``-n`` the newest: neither is a signal there.
    pairs = {"kill": ("-s", "-n"), "killall": ("-s", "--signal"), "pkill": ("--signal",)}
    if values[1:2] == ["0"] and values[0] in pairs.get(program, ()):
        skip = 2
    targets = values[skip:]
    if not skip or not targets:
        return False
    if program != "kill":
        return all(v in ("-f", "-x") or not v.startswith("-") and "$" not in v for v in targets)
    for value, raw in zip(targets, raws[skip:]):
        # A quoted variable reaches here with its quotes.
        value = re.sub(r'^"(\$.*)"$', r"\1", value)
        # Unquoted, a variable set here can hold ``-s 9``, which undoes the 0.
        quoted = raw.startswith('"') or raw == "$!" or not assigned
        if not re.fullmatch(r"\d+|%\d+|\$!|\$\{?\w+\}?", value) or ("$" in value and not quoted):
            return False
    return True


_GH_ANY = frozenset({"--paginate", "--slurp", "-i", "--include", "--silent", "--verbose"})
_GH_VALUED = frozenset(
    {"-H", "--header", "-q", "--jq", "-t", "--template", "--cache", "--hostname", "-p", "--preview"}
)
_GH_LOOK = frozenset(
    {"-R", "--repo", "--json", "-q", "--jq", "-t", "--template", "-L", "--limit", "-s", "--state",
     "-w", "--web", "-c", "--comments", "--log", "--log-failed", "--patch", "--name-only",
     "--color", "-A", "--author", "-l", "--label", "-S", "--search", "-a", "--assignee", "-B",
     "--base", "-H", "--head", "-b", "--branch", "--workflow", "--event", "--status", "--watch",
     "--required", "--exit-status", "-v", "--verbose", "--job", "--attempt", "--files"}
)  # fmt: skip


def _gh_api(values: Sequence[str]) -> bool:
    method = ""
    fields: list[tuple[str, str]] = []
    operands: list[str] = []
    index = 0
    while index < len(values):
        value = values[index]
        name, eq, given = value.partition("=")
        if value in ("-X", "--method", "-f", "--raw-field", "-F", "--field") or (
            value in _GH_VALUED
        ):
            given = "".join(values[index + 1 : index + 2])
            name, index = value, index + 1
        elif not eq and re.match(r"-[XfFHqt].", value):
            name, given = value[:2], value[2:]
        if name in ("-X", "--method"):
            method = given.upper()
        elif name in ("-f", "--raw-field", "-F", "--field"):
            fields.append((name, given))
        elif not value.startswith("-"):
            operands.append(value)
        elif name not in _GH_VALUED and value not in _GH_ANY:
            return False
        index += 1
    typed = [f.partition("=")[2] for n, f in fields if n in ("-F", "--field")]
    # "@" makes a typed field the content of a file, which is not read here.
    if len(operands) != 1 or any(v.startswith("@") for v in typed):
        return False
    if operands[0] == "graphql":
        queries = [f.partition("=")[2] for _, f in fields if f.partition("=")[0] == "query"]
        return (
            method in ("", "GET", "POST")
            and len(queries) == 1
            and not re.search(r"mutation", queries[0], re.I)
            and "{" in queries[0]
        )
    return method == "GET" or (not method and not fields)


#: gh's own command groups; any other first word is an extension or an alias.
_GH_GROUPS = frozenset(
    {"pr", "issue", "repo", "run", "release", "workflow", "gist", "label", "ruleset", "cache",
     "secret", "variable", "auth", "search", "org", "project"}
)  # fmt: skip


def _gh(values: Sequence[str]) -> bool:
    if values[:1] == ["api"]:
        return _gh_api(values[1:])
    first = 2 if values[:1] in (["-R"], ["--repo"]) else 0
    group = next((v for v in values[first:] if not v.startswith("-")), None)
    if group is not None and group not in _GH_GROUPS and "--help" not in values:
        return False
    return all(v.partition("=")[0] in _GH_LOOK for v in values if v.startswith("-"))


#: Reads whose last word names a file that the answer is written into.
_WRITES_OUTFILE = re.compile(
    r"get-(?:object|object-torrent|export|sdk|thing-shadow|latest-configuration|configuration"
    r"|media.*|clip|snapshot-block|query-result-stream|package-version-asset|job-output"
    r"|work-unit-results|image-frame|image-set-metadata|read-set|reference|tile"
    r"|raw-message-content)|describe-input-device-thumbnail"
)


def _aws(values: Sequence[str]) -> bool:
    if any(v.startswith(("--cli-input", "file://", "fileb://")) for v in values):
        return False
    if any("=file://" in v or "=fileb://" in v for v in values):
        return False
    return not any(_WRITES_OUTFILE.fullmatch(v) for v in values)


#: ``git apply`` options that keep a check a check.
_APPLY = re.compile(
    r"--(?:check|stat|numstat|summary|verbose|reverse|index|cached|3way|recount|ignore-whitespace"
    r"|directory=.*|whitespace=\w+)|-[vR]|-[pC]\d+"
)


def proven(base: str, values: Sequence[str], assigned: bool, raws: Sequence[str]) -> bool:
    """Whether every word of a command said to only look is known to keep it so."""
    if base in ("kill", "pkill", "killall"):
        return signal_zero(base, values, assigned, raws)
    if any("`" in v or "$(" in v for v in values):
        return False
    if base == "gh":
        return _gh(values)
    if base == "aws":
        return _aws(values)
    if base == "git":
        args = list(values[2:] if values[:1] == ["-C"] else values)
        if args[:1] == ["apply"]:
            return all(_APPLY.fullmatch(v) for v in args[1:] if v.startswith("-"))
    return True
