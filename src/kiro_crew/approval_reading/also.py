"""What a command does besides what its name says: an option that writes, deletes or runs.

A program known for reading can still write a file or start another program. These
rules name that, so its line is never calmer than the command.
"""

from __future__ import annotations

import re
import string
from dataclasses import dataclass, field
from typing import Sequence

from .sentences import UNIQ_VALUED, WGET_KEEPS, _split
from .sentences import name as said_name
from .sentences import names as said_names

#: Variables that make a program run another one, or read settings that can.
RUNS_PROGRAM = re.compile(
    r"GIT_(?:SSH|SSH_COMMAND|EXTERNAL_DIFF|PAGER|PROXY_COMMAND|ASKPASS|EDITOR|CONFIG.*)"
    r"|RSYNC_RSH|PAGER|MANPAGER|LESSOPEN|LESSCLOSE"
)
_NOWHERE = ("", "-", "/dev/null", "/dev/stdout", "/dev/stderr")


@dataclass(frozen=True)
class Effect:
    key: str = ""
    args: dict[str, str] = field(default_factory=dict)
    #: The noun for what is lost, when something is.
    loses: str = ""
    #: The name to say when what it does cannot be read.
    unread: str = ""


def _wrote(path: str) -> list[Effect]:
    return [] if path in _NOWHERE else [Effect("s.write_file", {"path": said_name(path)})]


def _given(values: Sequence[str], short: str, *long: str) -> list[str]:
    """Every value of an option, however it is written."""
    out: list[str] = []
    for index, value in enumerate(values):
        following = "".join(values[index + 1 : index + 2])
        if value in long or (short and value == f"-{short}"):
            out.append(following)
        elif value.partition("=")[0] in long:
            out.append(value.partition("=")[2])
        elif short and not value.startswith("--"):
            cluster = re.match(rf"-[A-Za-z]*?{short}(.*)", value)
            if cluster:
                out.append(cluster[1] or following)
    return out


#: ``sed`` commands that only change the text that is printed.
_ADDRESS = r"(?:\d+|\$|/(?:\\.|[^/\\\n])*/I?)"
_SED_SAFE = re.compile(
    rf"\s*(?:(?:{_ADDRESS}(?:\s*,\s*[+~]?{_ADDRESS}|\s*,\s*[+~]\d+)?\s*!?\s*)?"
    r"(?:s(?P<d>[^\\\n\sa-zA-Z0-9])(?:\\.|(?!(?P=d))[^\\\n])*(?P=d)"
    r"(?:\\.|(?!(?P=d))[^\\\n])*(?P=d)[gpiImM0-9]*"
    r"|y/(?:\\.|[^/\\\n])*/(?:\\.|[^/\\\n])*/|[pPdDqQnNgGhHxl=])\s*)?(?:;|\n|\Z)"
)


def _sed_safe(script: str) -> bool:
    at = 0
    while at < len(script):
        found = _SED_SAFE.match(script, at)
        if not found or found.end() == at:
            return False
        at = found.end()
    return True


def _sed(values: Sequence[str]) -> list[Effect]:
    if _given(values, "f", "--file"):
        return [Effect(unread="sed")]
    scripts = _given(values, "e", "--expression")
    if not scripts:
        scripts = [v for v in values if not v.startswith("-")][:1]
    out: list[Effect] = []
    for script in scripts:
        if not _sed_safe(script):
            for path in re.findall(r"(?:^|[;\n{}/|#,0-9gpi$])\s*[wW]\s+([^\n;}]+)", script):
                out += _wrote(path.strip())
            out.append(Effect(unread="sed"))
    return out


def _tar(values: Sequence[str]) -> list[Effect]:
    words = list(values)
    if words and not words[0].startswith("-"):
        words[0] = "-" + words[0]
    out = [
        Effect(unread="tar")
        for w in words
        if w.startswith(("--to-command", "--checkpoint-action", "--use-compress-program",
                         "--rsh-command", "--info-script", "--new-volume-script"))
        or re.fullmatch(r"-[a-zA-Z]*[IF]", w)
    ][:1]  # fmt: skip
    if "--remove-files" in words:
        sources: list[str] = []
        skip = False
        for word in words:
            if skip:
                skip = False
            elif word in ("--file", "--directory", "--exclude", "-C") or re.fullmatch(
                r"-[a-zA-Z]*f", word
            ):
                skip = True
            elif not word.startswith("-"):
                sources.append(word)
        if sources:
            out.append(Effect("s.delete_tree", {"path": said_names(sources)}, "files"))
        else:
            out.append(Effect("s.delete_files", {}, "files"))
    return out


def _curl(values: Sequence[str]) -> list[Effect]:
    out: list[Effect] = []
    for short, long in (
        ("D", ("--dump-header",)),
        ("c", ("--cookie-jar",)),
        ("", ("--trace", "--trace-ascii", "--stderr", "--etag-save", "--libcurl", "--hsts",
              "--alt-svc")),
    ):  # fmt: skip
        for path in _given(values, short, *long):
            out += _wrote(path)
    if _given(values, "K", "--config"):
        out.append(Effect(unread="curl --config"))
    return out


def _git(values: Sequence[str]) -> list[Effect]:
    args = list(values)
    if args[:1] == ["-C"]:
        args = args[2:]
    sub, rest = (args[0], args[1:]) if args else ("", [])
    paths: list[str] = []
    if sub in ("log", "diff", "show"):
        paths = _given(rest, "", "--output")
    elif sub == "archive":
        paths = _given(rest, "o", "--output")
    elif sub == "bundle" and rest[:1] == ["create"]:
        paths = [v for v in rest[1:] if not v.startswith("-")][:1]
    return [e for path in paths for e in _wrote(path)]


def also(program: str, values: Sequence[str]) -> list[Effect]:
    """What *program* writes, deletes or runs through its options."""
    words = [v for v in values if not v.startswith("-")]
    if program == "sed":
        return _sed(values)
    if program == "tar":
        return _tar(values)
    if program == "curl":
        return _curl(values)
    if program == "wget":
        logs = [*_given(values, "o", "--output-file"), *_given(values, "a", "--append-output")]
        return [e for path in logs for e in _wrote(path)]
    if program == "git":
        return _git(values)
    if program == "sort":
        return [e for path in _given(values, "o", "--output") for e in _wrote(path)]
    if program == "uniq":
        files = _split(values, UNIQ_VALUED)[1]
        return _wrote(files[1]) if len(files) > 1 else []
    if program == "awk" and "inplace" in _given(values, "i", "--include"):
        return [Effect("s.change_file", {"path": said_name(words[-1])})] if words else []
    if program == "gh":
        if words[1:2] == ["delete"] or words[:2] == ["secret", "remove"] or gh_deletes(values):
            return [Effect(loses="cloud_resource")]
        if words[:2] == ["gist", "create"]:
            return [
                Effect("d.send_file", {"path": said_name(path), "to": "GitHub"})
                for path in words[2:]
            ]
    return []


def gh_deletes(values: Sequence[str]) -> bool:
    """Whether a ``gh api`` call asks GitHub to delete."""
    if [v for v in values if not v.startswith("-")][:1] != ["api"]:
        return False
    methods = [m.upper() for m in _given(values, "X", "--method")]
    mutation = any("mutation" in v and re.search(r"delete|remove", v, re.I) for v in values)
    return "DELETE" in methods or mutation


def gh_changes(values: Sequence[str]) -> bool:
    """Whether a ``gh api`` call asks GitHub to change something."""
    methods = [m.upper() for m in _given(values, "X", "--method")]
    if methods:
        return methods[-1] != "GET"
    fields = _given(values, "f", "--raw-field") + _given(values, "F", "--field")
    fields += _given(values, "", "--input")
    if "graphql" in values:
        return gh_unread(values) or any("mutation" in v for v in fields)
    return bool(fields)


def gh_unread(values: Sequence[str]) -> bool:
    """Whether a ``gh api graphql`` call takes its query from a file, which is not
    shown here and so may change or delete anything."""
    fields = _given(values, "f", "--raw-field") + _given(values, "F", "--field")
    from_file = any(v.startswith("query=@") for v in fields)
    return "graphql" in values and bool(_given(values, "", "--input") or from_file)


#: ``wget`` options that change neither where nor how it saves.
_WGET_QUIET = frozenset({"-q", "-nv", "-v", "--quiet", "--no-verbose", "--verbose"})
_FILE_SIGNS = frozenset(string.ascii_letters + string.digits + "._+-")


def _wget_file(values: Sequence[str]) -> str:
    """The new file a plain ``wget`` of one address saves, or "" when that is not certain."""
    words = [v for v in values if v not in _WGET_QUIET]
    if len(words) != 1 or set("$`{[*?#") & set(words[0]):
        return ""
    scheme, _, rest = words[0].partition("://")
    _, slash, path = rest.partition("/")
    file = path.rpartition("/")[2]
    plain = scheme in ("http", "https", "ftp") and slash and file[:1] not in ("", ".")
    return file if plain and set(file) <= _FILE_SIGNS else ""


def wget_as_curl(values: Sequence[str]) -> list[str]:
    """``wget``'s words as ``curl`` would write them, so one reader words both."""
    file = _wget_file(values)
    if file:
        return [*(v for v in values if v not in _WGET_QUIET), WGET_KEEPS, file]
    out: list[str] = []
    saved: str | None = None
    skip = False
    for index, value in enumerate(values):
        cluster = re.fullmatch(r"-([qcNvS]*)O(.*)", value)
        if skip:
            skip = False
        elif cluster or value.partition("=")[0] == "--output-document":
            given = cluster[2] if cluster else value.partition("=")[2]
            skip = not given
            saved = given or "".join(values[index + 1 : index + 2])
        elif value in ("-o", "-a", "-P", "-t", "-T", "-U"):
            skip = True
        elif value.startswith("--") or not value.startswith("-"):
            out.append(value)
    if saved is None:
        return out if "--spider" in values else [*out, "-O"]
    return out if saved in _NOWHERE else [*out, "-o", saved]
