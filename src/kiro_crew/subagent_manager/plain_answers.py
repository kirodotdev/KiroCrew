"""The answers of other commands that hold no secret, so that the address of a page can carry one.

``curl x/$(uname -m)`` tells the page which kind of machine asks, and ``curl x/$(cat .env)`` sends
it a file. So this knows the commands that say what this machine is, what the date is or what a page
of an open host holds, and the programs that only cut such an answer (``… | jq -r .tag_name``). Any
other command, option, host or file is not one of them.
"""

from __future__ import annotations

import re
import shlex
from typing import NamedTuple

#: ``$(…)`` and its older form, with no other one and no group in it.
_ANSWER = re.compile(
    r"\$\((?P<body>(?:[^()`'\"\n]|'[^'\n]{0,300}'|\"[^\"`\n]{0,300}\"){1,600})\)"
    r"|`(?P<old>[^`\n$]{1,600})`"
)
_IN_SINGLE = re.compile(r"'[^'\n]*'")
_IN_QUOTES = re.compile(r"'[^'\n]*'|\"[^\"\n]*\"")
_PART = re.compile(r"(?:[^|'\"]|'[^'\n]*'|\"[^\"\n]*\")+")
_NO_WORDS = re.compile(r"2>(?:/dev/null|&1)")

#: What this machine is, a name that no file has yet, and counting.
_THIS_MACHINE = re.compile(
    r"uname(?: -[amnoprsv]+)?|arch|nproc|dpkg --print-architecture|getconf LONG_BIT"
    r"|lsb_release(?: -[acdirs]+)+|mktemp(?: -[dqu]+)*|seq(?: -?\d{1,9}){1,3}"
)
#: A word after ``date``. It reads a file with any other option.
_OF_A_DATE = re.compile(r"-u|-v.+|-I\w*|--date=.*|\+.*", re.DOTALL)
#: Hosts that say which version of a tool is the last one. What they show without a login is open to
#: everyone, and so is each page that they send a reader on to. Any other host can be one that only
#: this network can read, whatever its name is.
_OPEN_HOSTS = (
    "github.com api.github.com raw.githubusercontent.com registry.npmjs.org pypi.org"
    " files.pythonhosted.org crates.io static.crates.io static.rust-lang.org rubygems.org go.dev"
    " golang.org dl.google.com proxy.golang.org nodejs.org dl.k8s.io cdn.dl.k8s.io get.helm.sh"
    " googlechromelabs.github.io repo1.maven.org repo.maven.apache.org"
    " search.maven.org services.gradle.org packagist.org repo.packagist.org getcomposer.org"
    " releases.hashicorp.com api.releases.hashicorp.com checkpoint-api.hashicorp.com"
    " hub.docker.com registry.hub.docker.com download.docker.com formulae.brew.sh endoflife.date"
    " www.python.org deb.debian.org archive.ubuntu.com"
).split()
#: Open too, but anyone can have a page there that sends the reader on to another host.
_OPEN_BUT_LEAD_AWAY = ["gitlab.com", "storage.googleapis.com"]
#: A page of one. An option of the address can be a key (``?token=``), but for a few.
_PAGE = re.compile(
    rf"(?i)https://(?:{'|'.join(map(re.escape, _OPEN_HOSTS))}"
    rf"|(?P<leads_away>{'|'.join(map(re.escape, _OPEN_BUT_LEAD_AWAY))}))(?:/[^\s@?#]*)?"
    r"(?:[?&](?:limit|m|order|page|per_page|sort)=[\w.-]*)*"
)
_GETS = {
    "curl": re.compile(
        r"-[fsSLk46]+|--(?:fail|silent|show-error|location|compressed|ipv4|ipv6|tlsv1\.[23])"
    ),
    "wget": re.compile(r"-q|-q?O-?|-|--quiet|--output-document=-"),
}


class _Cut(NamedTuple):
    """How a program is told what to keep of its input: the words that stand alone, the options
    with a word behind them and what that one is, and the script that it takes."""

    alone: "re.Pattern[str]"
    takes: frozenset[str]
    value: "re.Pattern[str]"
    script: "re.Pattern[str] | None"


def _cut(alone: str, takes: str = "", value: str = "", script: str = "") -> _Cut:
    made = [re.compile(text, re.DOTALL) for text in (alone, value, script)]
    return _Cut(made[0], frozenset(takes.split()), made[1], made[2] if script else None)


_SED = r"(?:[sy]([/|,#@])(?:(?!\1).)*\1(?:(?!\1).)*\1[gp\d]{0,3};?\s*)+"
#: Programs that cut what they are given. A word that is none of these can be a file.
_CUTS = {
    "sort": _cut(r"-[bdfghnrtuVk\d,.]+"),
    "uniq": _cut(r"-[cdu]+"),
    "head": _cut(r"-[nc]?\d+", "-n -c", r"\d+"),
    "tail": _cut(r"-[nc]?\d+", "-n -c", r"\d+"),
    "cut": _cut(r"-[dfcb].+", "-d -f -c -b", r"[\d,-]+|[^\w/.]"),
    "sed": _cut(r"-[nErs]+", "-e -ne", _SED, _SED),
    "jq": _cut(r"-[cerM]+|--raw-output", script=r"(?!.*(?:env|input|\$))[.\[].*"),
    "awk": _cut(
        r"-F.+",
        "-F",
        r"[^\w/.]",
        r"(?:NR ?== ?\d+ ?|/[^/]+/ ?)?\{ ?print(?: ?\$(?:\d+|NF))? ?;?(?: ?exit)? ?\}",
    ),
}
_GREP_OPTION = re.compile(r"-[oPEFiwvhm\d]+")


def without_plain_answers(line: str) -> str:
    """*line* with ``0`` for each answer that is plain, and ``$PWD`` for ``$(pwd)``."""
    if "$(" not in line and "`" not in line:
        return line
    seen: dict[str, str] = {}

    def answer(m: "re.Match[str]") -> str:
        body = (m["body"] or m["old"]).strip()
        if body not in seen:
            seen[body] = "$PWD" if body == "pwd" else "0" if _is_plain(body) else ""
        return seen[body] or m[0]

    return _ANSWER.sub(answer, line)


def _is_plain(body: str) -> bool:
    if "||" in _IN_QUOTES.sub("", body):
        return False
    first, *others = _PART.findall(body) or [""]
    return is_plain_source(first) and all(map(is_plain_cut, others))


def _words(command: str) -> list[str]:
    """The words of *command*, or none where the shell fills one in, or a file is read or written."""
    command = _NO_WORDS.sub(" ", command).strip()
    if re.search(r"[$`]", _IN_SINGLE.sub("", command)):
        return []
    if re.search(r"[<>;&|()\n\\]", _IN_QUOTES.sub("", command)):
        return []
    try:
        return shlex.split(command)
    except ValueError:
        return []


def _goes_on_to_others(words: list[str]) -> bool:
    """Whether *words* read the page that the first one sends them on to. ``wget`` always does."""
    return words[0] == "wget" or any(
        word == "--location" or re.fullmatch(r"-\w*L\w*", word) for word in words
    )


def is_plain_source(command: str) -> bool:
    """Whether what *command* prints holds no secret."""
    words = _words(command)
    if not words:
        return False
    if words[0] in _GETS:
        pages = [w for w in words[1:] if _GETS[words[0]].fullmatch(w) is None]
        page = _PAGE.fullmatch(pages[0]) if len(pages) == 1 else None
        return page is not None and not (page["leads_away"] and _goes_on_to_others(words))
    if words[0] == "date":
        given = zip(words, words[1:])
        return all(w == "-d" or before == "-d" or _OF_A_DATE.fullmatch(w) for before, w in given)
    return _THIS_MACHINE.fullmatch(" ".join(words)) is not None


def is_plain_cut(command: str) -> bool:
    """Whether *command* only prints a part of what it is given, and reads no file."""
    words = _words(command)
    if not words:
        return False
    name, rest = words[0], words[1:]
    if name in ("grep", "egrep"):
        own = [
            word
            for before, word in zip(["", *rest], rest)
            if not (_GREP_OPTION.fullmatch(word) or before == "-m" and word.isdigit())
        ]
        return len(own) == 1  # a second one is a file
    if name == "tr":
        return True  # it takes no file
    if name not in _CUTS:
        return False
    alone, takes, value, script = _CUTS[name]
    scripts, told = [], False
    for before, word in zip(["", *rest], rest):
        if before in takes:
            if not value.fullmatch(word):
                return False
            told = told or "e" in before  # ``sed -e s/a/b/ file``
        elif word not in takes and not alone.fullmatch(word):
            scripts.append(word)
    return len(scripts) <= (script is not None and not told) and all(
        script is not None and script.fullmatch(word) for word in scripts
    )
