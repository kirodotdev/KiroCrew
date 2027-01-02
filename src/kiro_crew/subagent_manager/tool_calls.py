"""What a call of an MCP tool does: by the name of the tool, and by the line that it carries.

The tool belongs to another program, so its name is all that says what it does (``issue_write``),
but for one that runs what it is given. Such a tool can have any name (``ssh_exec``, ``call_aws``),
so a line under one of a few arguments is read whatever the tool is called.
"""

from __future__ import annotations

import re
import shlex
from typing import Any, NamedTuple

#: What the name of a tool says it does.
_ENDS = frozenset(
    "archive cancel comment delete deploy destroy drop erase forward invite kill post prune publish"
    " purge push put reboot remove reply reset restart revoke rm send share shutdown stop submit"
    " terminate transfer trash truncate uninstall unlink unpublish upload wipe".split()
)
#: What one puts on a code host or in a chat. Each counts with a word of the other.
_WRITES = frozenset(
    "accept add approve assign close create dispatch edit fork merge reopen request rerun resolve"
    " trigger update write".split()
)
_SENT = frozenset(
    "actions comment deployment discussion email gist issue issues label labels message milestone"
    " mr pr projects prs pull release repo repository review workflow".split()
)
#: Words that take something away only from one of these things: a page has a ``clear`` too.
_EMPTIES = frozenset("clear empty flush".split())
_HOLDS_DATA = frozenset("bucket data database db index queue table topic trash".split())
_WRITES_A_REPOSITORY = "create or update file".split()

#: A tool that runs a shell line (``execute_command``, ``start_process``, ``bash``).
_RUNS = frozenset("bash exec execute powershell run shell start terminal".split())
_LINES = frozenset("bash cmd command commands powershell process shell terminal".split())
#: One that is a client itself, so that its line begins with an operation (``kubectl``).
_CLIENTS = frozenset(
    "aws az docker gcloud gh git glab gsutil helm kubectl podman terraform".split()
)
_CALLS = frozenset("call cli command execute invoke run use".split())

#: The arguments that hold a line, more words of it, a script or what a database is told. ``_`` and
#: ``-`` in a name do not count.
_LINE_KEYS = frozenset("bashcommand clicommand cmd command commandline shellcommand".split())
_MORE_KEYS = frozenset("args arguments argv cmdargs commandargs".split())
_SQL_KEYS = frozenset("queries query sql sqlquery statement".split())
#: What the name of a tool says when it runs its query, and when that is a text to look for
#: (``search_code``, ``query_docs``). One that names a database is never told a plain question.
_ASKS_A_DATABASE = frozenset("database db execute migration query run sql".split())
_LOOKS = frozenset("docs find grep lookup search".split())
_DATABASES = frozenset("database db migration mysql postgres sql sqlite".split())
_SQL = re.compile(
    r"(?i)(?:\A|[;\r\n($]|\*/|/\*M?!\d*)[^\S\r\n]*(?:alter|begin|delete|drop|truncate|with)\b"
)
_SQL_STRING = re.compile(r"'[^']*'|\"[^\"]*\"")
#: A text whose strings end in the same place for every database. It is a set of what is sure, so a
#: comment, a backslash, other quotes (``[it's]``, ``$$``), a word in front of a string (``q'``) and
#: all other marks are not.
_SURE = re.compile(
    r"(?:(?!'{3}|\"{3})(?:'[^'\\]*'|\"[^\"\\]*\")|\b\w+\b(?!['\"])|(?!--)[\s.,;:()*=<>+%?!|-]"
    r"|/(?![*/]))*"
)
_RUNS_A_STRING = re.compile(r"(?i)\b(?:eval|exec|execute|prepare)\b")
#: Code is a shell's own where the tool or the call says so, in these lines of a notebook, and in a
#: cell of one that starts with ``%%bash``, ``%%script sh`` or ``%sh``.
_SHELLS = frozenset("bash powershell sh shell zsh".split())
_NOTEBOOK_LINE = re.compile(r"^[ \t]*(?:!|%(?:sx|system)[ \t])(.+)", re.MULTILINE)
_NOTEBOOK_CELL = re.compile(
    r"\A\s*(?:%%(?:!|sx|system|(?:script\s+)?(?:ba|z)?sh)|%sh)(?=\s)[^\n]*\n(.+)", re.DOTALL
)


class Carried(NamedTuple):
    """What a call gives its tool to run."""

    lines: list[str]
    #: Lines of a shell, and the code of another language.
    scripts: list[str]
    code: list[str]
    sql: list[str]


def _texts(value: Any) -> list[str]:
    """The texts in *value*: a list is the words of one line, or has a whole line in each place."""
    if isinstance(value, (list, tuple)):
        words = list(map(str, value))
        return words if " " in "".join(words[:1]) else [shlex.join(words)] * bool(words)
    return [value] if isinstance(value, str) and value else []


def _told(text: str) -> str:
    """*text* for a database, without its strings where it is sure what is a string."""
    sure = _SURE.fullmatch(text) and not _RUNS_A_STRING.search(text)
    return _SQL_STRING.sub("''", text) if sure else text


def carried(words: list[str], call: dict[str, Any]) -> Carried:
    """What *call* gives to the tool whose name has *words*."""
    told = {re.sub(r"[_-]", "", key).lower(): value for key, value in call.items()}
    more = " ".join(text for key in sorted(_MORE_KEYS) for text in _texts(told.get(key)))
    lines = [line for key in sorted(_LINE_KEYS) for line in _texts(told.get(key))]
    if more:
        lines = [f"{line} {more}" for line in lines]
    client = set(words) - _CALLS
    if len(client) == 1 and client <= _CLIENTS:
        name = "".join(client)
        given = lines or [more] * bool(more)
        lines = [line if line.split()[:1] == [name] else f"{name} {line}" for line in given]
    commands = told.get("commands")
    for one in commands if isinstance(commands, list) else [commands]:
        lines += _texts(one)
    scripts, code = _texts(told.get("script")), _texts(told.get("code"))
    if _SHELLS.isdisjoint([*words, str(told.get("language", "")).lower()]):
        code += scripts
        cells = [m[1] for m in map(_NOTEBOOK_CELL.match, code) if m]
        scripts += ["\n".join(_NOTEBOOK_LINE.findall(text)) for text in code] + cells
    else:
        scripts += code
    asks = not _ASKS_A_DATABASE.isdisjoint(words) and _LOOKS.isdisjoint(words)
    sure = asks and not _DATABASES.isdisjoint(words)
    sql = [
        _told(text)
        for key in sorted(_SQL_KEYS)
        for text in _texts(told.get(key))
        if key == "sql" or sure or asks and _SQL.search(text)
    ]
    return Carried(lines, scripts, code, sql)


def runs_a_line(words: list[str]) -> bool:
    return not (_RUNS.isdisjoint(words) or _LINES.isdisjoint(words))


def name_ends(words: list[str]) -> bool:
    """Whether the name of a tool says that it deletes, uploads, sends or ends something."""
    if words == _WRITES_A_REPOSITORY:
        return True
    words = re.sub(r"\b(?:merge|pull) requests?\b", "pull", " ".join(words)).split()
    ends = _ENDS - {"drop"} if "drag" in words else _ENDS  # ``browser_drag_and_drop``
    return any(
        (
            not ends.isdisjoint(words),
            not (_WRITES.isdisjoint(words) or _SENT.isdisjoint(words)),
            not (_EMPTIES.isdisjoint(words) or _HOLDS_DATA.isdisjoint(words)),
            {"compose", "down"} <= set(words),
        )
    )
