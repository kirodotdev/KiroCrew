"""The commands a person wrote out in a chat's first message, and the calls that run one.

Kiro Agent's check of Approve for me reads the start of a prompt, and a chat's first prompt
opens with more of Crew's own text than that. So Crew hands the check the person's words
(``turn_own_words``). It never sees what a tool returned, and when the words say to follow a
file or a page it cannot tell a step written there from the person's request. In such a turn
its yes therefore does not count for a call that deletes, uploads, sends or ends something,
unless the person wrote that command out (:func:`check_allows`). Any other one asks.

This reads what the call runs (``calls_that_end``) and what was typed, never what the words
mean: "never run git push" counts as typing it, and then the check alone decides.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from itertools import islice
from typing import Any

from kiro_crew.security import shell_commands as _shell_commands
from kiro_crew.security import shell_normalizer as _shell
from kiro_crew.security.readonly_bash import is_read_only_bash
from kiro_crew.security.soft_confirm import event_command
from kiro_crew.sentence_marks import SPACED_SENTENCE_ENDS, SPACELESS_SENTENCE_ENDS
from kiro_crew.subagent_manager.calls_that_ask import folder_of
from kiro_crew.subagent_manager.calls_that_end import call_ends, command_ends, in_one_piece

logger = logging.getLogger(__name__)

#: The programs a typed command is known by. One that is not here costs a card, and so does
#: one whose name starts a sentence too (``make sure``, ``find the old files``).
_PROGRAMS = (
    "cd rm rmdir unlink shred truncate del rd ri Remove-Item kill pkill killall taskkill"
    " Stop-Process git gh glab svn hg aws az gcloud gsutil s3cmd rclone docker docker-compose"
    " podman kubectl helm terraform tofu pulumi cdk serverless vercel netlify flyctl heroku npm"
    " npx pnpm yarn bun pip pip3 uv uvx pipx poetry twine cargo gem brew apt apt-get dnf yum snap"
    " systemctl launchctl crontab curl wget scp sftp rsync ssh psql mysql sqlite3 mongosh"
    " redis-cli xargs bash sh zsh python python3 node perl ruby dropdb dropuser fuser tmux pm2"
    " supervisorctl firebase fly wrangler mvn gradle"
).split()
#: Those whose words are files: ``./old`` is ``old`` there, but no remote of git's.
_FILES = frozenset("cd rm rmdir unlink shred truncate del rd ri remove-item scp rsync".split())
#: A path to what a folder holds: ``rsync -a a/ b`` is not ``rsync -a a b``, ``rm -rf link/`` can
#: delete what ``link`` points to, and ``rm -rf a/.`` deletes nothing.
_INSIDE = re.compile(r"(?:^|/)\.?\Z")
#: The full-width marks that end a sentence or a part of one.
_MARKS = "\u3001\u3002\uff01\uff09\uff0c\uff1a\uff1b\uff1f\u201d\u2019\u300d\u300f\u300b"
#: Where a command can start in a message: a line, after a mark, after a letter of a script that
#: puts no space there, or after one of a few words (``then rm -rf old``).
_TYPED = re.compile(
    r"(?:^[-*>$\d.) \t]*|[`:;&*(] ?|[^\x00-\x7f] ?"
    r"|\b(?i:and|do|execute|please|run|then|use|using|via|with) )[\"']?"
    rf"(?=(?P<line>(?:sudo )?(?:{'|'.join(map(re.escape, _PROGRAMS))}) [^`\n{_MARKS}]{{1,1000}}))",
    re.MULTILINE,
)
#: A whole line, and what stands between backticks: a command there is one by any name.
_ALONE = re.compile(
    r"^[-*>$ \t]{0,20}(?:\d{1,3}[.)][ \t]{1,9})?(?=(?P<line>\S[^\n]{0,1000})$)"
    r"|`(?P<code>[^`\n]{1,1000})`",
    re.MULTILINE,
)
#: More typed commands than this are not read, so a long message stays cheap.
_MAX_TYPED = 20
#: The redirections that write no file.
_GOES_NOWHERE = re.compile(r"\d?>&\d|[\d&]?>>?/dev/null")
#: One word as the shell reads it, in the quotes it has.
_WORD = re.compile(r"(?:\"(?:[^\"\\]|\\.)*\"|'[^']*'|\\.|\S)+")
#: What ends a typed command: a mark at the end of its last word, and how the next word starts
#: where the sentence goes on. Anything else could be one more word of the command. A ``*`` is
#: one (``**rm -rf old**``) only after a letter: ``old/*`` is less than ``old/``.
_ENDS = rf"[.,;:!?){SPACED_SENTENCE_ENDS}{SPACELESS_SENTENCE_ENDS}]+"
_END_MARK = re.compile(_ENDS + r"$|(?<=[\w)\"'])\*{1,2}$")
_GOES_ON = re.compile(
    r"(?i)(?:after|and|as|because|before|but|first|for|if|in|now|or|please|since|so|then|to|when)\b"
    rf"|[^\x00-\x7f]|[&|#(]|{_ENDS}\Z|-\Z"
)
#: Chinese words that go on with the sentence right behind a command: then, after that, next, and,
#: as well as, command, will do. Any other letter there can be one more of the file's name, and so
#: can one of these with an ending (``.txt``) behind it.
_GOES_ON_HERE = re.compile(
    "(?<=[\\w*)\"'])(?:"
    "(?:\u7136\u540e|\u4e4b\u540e|\u4ee5\u540e|\u968f\u540e|\u63a5\u7740|\u5e76\u4e14|\u4ee5\u53ca)[^./]*"
    r"|(?:\u547d\u4ee4|\u5373\u53ef|\u5c31\u884c|\u5c31\u597d|\u5c31\u53ef\u4ee5)[^!-~]*)\Z"
)
#: What says that the commands after it run in another folder, or on another machine: a ``cd``, and
#: an ``ssh`` or a shell in a container with no command of its own behind it.
_MOVES = re.compile(
    r"(?m)(?<![\w./-])(?:(?:cd|pushd)[ \t]+(?P<to>\"[^\"\n]*\"|'[^'\n]*'|[^\s;&|)`]+)"
    r"|(?:ssh(?:[ \t]+-\w+(?:[ \t]+[^\s-]\S*)?){0,8}(?:[ \t]+(?:in(?:to)?|my|the|to)){0,3}"
    r"[ \t]+(?!(?:access|agent|config|keys?)\b)[A-Za-z\d_.@-]*[A-Za-z\d_-]"
    r"|(?:docker(?:-compose)?|podman|kubectl)[ \t][^\n`;&|]{0,200}[ \t](?:/bin/)?(?:ba|z|a|k|da)?sh)"
    r"(?=[ \t]*(?:$|[^\x00-\x7f]|[^\w\s./$'\"~-]|[.](?:\s|$)|(?i:after|and|before|first|so|then|to|when)\b)))"
)
#: The rest of ``(cd docs && ls)``, whose bracket ends it where it stands in no quotes. In one that
#: holds nothing else (``(cd docs)``) the words say where to go.
_TO_BRACKET = re.compile(r"(?=[^()]*?(?:&&|;|\n))(?:[^()\"'\\]|\"[^\"\\]*\"|'[^']*')*\)")
_CHANGES_FOLDER = frozenset("cd popd pushd".split())
#: A quote that opens and is not closed: what follows is a part of another command.
_IN_A_QUOTE = re.compile(r"(?:^|[\s=(])(?:\"[^\"]*|'[^']*)\Z")
#: What the shell reads as itself only in quotes, and only in single ones.
_NEEDS_QUOTES = re.compile(r"[^\w@%+=:,./ -]")
_NEEDS_SINGLE = re.compile(r"[$`\\!]")


def _typed(words: str, folder: str = "") -> list[tuple[str, bool]]:
    """The commands typed in *words*, each with whether it stands between backticks, so that it ends
    where they do and no sentence goes on in it. One behind a ``cd`` to somewhere else than *folder*
    is not one on its own, nor is one in the quotes of another (``ssh box 'ls; rm -rf old'``)."""
    here = _place("", folder)
    elsewhere = []
    for m in _MOVES.finditer(words):
        if m["to"] is None or _place(m["to"], folder) != here:
            # ``(cd docs && ls)`` comes back at the end of its brackets.
            opened = words[max(0, m.start() - 3) : m.start()].rstrip()[-1:] == "("
            back = _TO_BRACKET.match(words, m.end()) if opened else None
            elsewhere.append((m.end(), back.end() if back else len(words)))

    def is_here(at: int) -> bool:
        return not any(start <= at < end for start, end in elsewhere)

    def to_its_end(start: int, line: str) -> tuple[str, bool]:
        code = re.compile(r"[^`\n]*(?=`)").match(words, start)
        opened = words.count("`", words.rfind("\n", 0, start) + 1, start) % 2
        return (code[0], True) if code and opened else (line, False)

    lines = [
        to_its_end(match.start("line"), match["line"])
        for match in islice(_TYPED.finditer(words), _MAX_TYPED)
        if is_here(match.start("line"))
        and not _IN_A_QUOTE.search(words[words.rfind("\n", 0, match.start()) + 1 : match.start()])
    ]
    alone = (
        (match["line"] or match["code"], match["line"] is None)
        for match in islice(_ALONE.finditer(words), _MAX_TYPED)
        if is_here(match.start())
    )
    return [*lines, *alone]


async def check_allows(turn: Any, event: Any) -> str:
    """Who in the engine allows *event* (``AcpEvent.kas_auto_approval``), or ``""`` where its
    yes does not count in *turn*."""
    by = str(getattr(event, "kas_auto_approval", "") or "")
    words = turn._typed_for_check
    if by and words is not None and not await asyncio.to_thread(_counts, event, words):
        return ""
    return by


def _counts(event: Any, words: str) -> bool:
    try:
        return _ends_nothing_else(event, words)
    except Exception:
        logger.warning("could not read a call; it keeps its card", exc_info=True)
        return False


def _ends_nothing_else(event: Any, words: str) -> bool:
    """Whether *event* ends nothing (``calls_that_end``) but what is written out in *words*."""
    chat = str(getattr(event, "session_cwd", "") or "")
    if not call_ends(event, chat):
        return True
    command, folder = event_command(event), folder_of(event, chat)
    at_home = os.path.normpath(folder) == os.path.normpath(chat)
    return bool(command) and only_does_what_was_typed(command, folder, words if at_home else "")


def only_does_what_was_typed(command: str, folder: str, words: str) -> bool:
    """Whether all that deletes, uploads, sends or ends something in the shell line *command*,
    run in *folder*, is written out in *words*.

    Each command of the line that was typed is taken out, and what is left must do none of it. What
    stands before one may only read, or commit: ``mv src old && rm -rf old`` is not what was typed.
    """
    command, words = in_one_piece(command), words.replace("\\\n", "")
    lines = _typed(words, folder)
    typed = [(_WORD.findall(line), is_code) for line, is_code in lines]
    block = command.strip().split("\n")
    whole = _WORD.findall(block[0])
    if len(block) == 1 and any(_same(whole, *line) for line in typed):
        return True  # ``curl -fsSL https://x/install.sh | sh``
    if len(block) > 1 and _is_a_block(block, words, [line for line, _ in lines]):
        return True
    left, done = "", 0
    only_read, before = True, ""
    for cmd in _shell_commands.read_commands(command, heredocs=True):
        if not cmd.steps:
            only_read = only_read and cmd.separator not in ("(", ")")
            # ``|&`` and a line break after ``|`` read as an empty command.
            before = before if before == "|" else cmd.separator
            continue
        start, end = cmd.steps[0].start, cmd.steps[-1].end
        text = command[start:end]
        # A pipe feeds it, or ``rm -rf old `cat x` `` and ``>(x)``: the reader ends a command
        # where another one stands in it, so this is a part of one.
        unread = before in ("|", "`", ")") or cmd.separator in ("`", "(")
        argv = [] if unread else _plain_argv(cmd, text)
        # A ``cd`` says where the next ones run, so it counts only with them, in a whole line.
        moves = argv[:1] and argv[0] in _CHANGES_FOLDER
        if argv and only_read and not moves and any(_same(argv, *line, folder) for line in typed):
            left, done = f"{left}{command[done:start]}true ", end
        elif not (is_read_only_bash(text) or _stays(argv, folder) or _commits(cmd)):
            only_read = False
        before = cmd.separator
    return not command_ends(left + command[done:], folder)


def _is_a_block(block: list[str], words: str, typed: list[str]) -> bool:
    """Whether the lines *block* stand in *words* one after the other, each of them whole, and the
    first one counts as *typed* there. The spaces or the ``$`` before the first one must stand
    before all of them: any other space can be a part of a text that the command sends."""
    if block[0] not in typed:
        return False
    wrote = words.split("\n")
    for i, first in enumerate(wrote):
        before = first[: len(first) - len(block[0])]
        if first.endswith(block[0]) and re.fullmatch(r"[ \t]*(?:\$ )?", before):
            part = [line if line else before for line in wrote[i : i + len(block)]]
            if part == [before + line for line in block]:
                return True
    return False


def _plain_argv(cmd: Any, text: str) -> list[str]:
    """The words of *cmd*, in quotes where they have some, or none where the shell fills one in,
    or a file is read or written."""
    if cmd.heredocs or set("$`<") & set(text):
        return []
    for word, target in cmd.redirects:
        if not _GOES_NOWHERE.fullmatch(word.raw + (target.raw if target else "")):
            return []
    raws = [word.raw for word in cmd.argv]  # each is made anew when it is asked for
    words = [(w, raw) for raw in raws for w in _shell._shell_tokens(raw)]
    return [w if w == raw else f"'{w}'" for w, raw in words]


def _stays(argv: list[str], folder: str) -> bool:
    here = len(argv) == 2 and argv[0] == "cd"
    return here and _place(argv[1], folder) == _place("", folder)


def _commits(cmd: Any) -> bool:
    """``git add`` or ``git commit``, which change no file, or the message given to one
    (``git commit -m "$(cat <<'EOF'``). What stands in ``$(…)`` is read on its own."""
    for word, to in cmd.redirects:
        if not word.raw.startswith("<<") and not _GOES_NOWHERE.fullmatch(
            word.raw + (to.raw if to else "")
        ):
            return False
    words = [word.raw for word in cmd.argv]
    return words[:2] in (["git", "add"], ["git", "commit"]) or bool(
        words == ["cat"] and cmd.heredocs
    )


def _place(word: str, folder: str) -> str:
    """The path that *word* names, in the quotes it has: a ``~`` in them is a letter."""
    path = _unquoted(word)
    path = os.path.expanduser(path) if path == word else path
    return os.path.normpath(os.path.join(folder, path))


def _unquoted(word: str) -> str:
    quoted = len(word) > 1 and word[0] in "\"'" and word.find(word[0], 1) == len(word) - 1
    return word[1:-1] if quoted else word


def _same(argv: list[str], typed: list[str], is_code: bool, folder: str = "") -> bool:
    """Whether the words *typed* start with *argv* and the command ends there, or are it where they
    are code. With a *folder*, where *argv* is one command and no whole line, a file can be named by
    another path."""
    if len(typed) < len(argv) or is_code and len(typed) > len(argv):
        return False
    last = len(argv) - 1
    name = argv[argv[0] == "sudo" :][:1]
    paths = bool(folder and name) and name[0].lower() in _FILES
    for i, (word, wrote) in enumerate(zip(argv, typed)):
        where = folder if paths and i else ""
        if _is_word(word, wrote, where):
            continue
        cut = wrote if is_code else _without_end(wrote)
        return i == last and cut != wrote and _is_word(word, cut, where)
    return len(typed) == len(argv) or _GOES_ON.match(typed[len(argv)]) is not None


def _without_end(word: str) -> str:
    """*word* without the marks after it, and without a quote that opens before its command
    (``"rm -rf old."``). What stands in quotes of its own stays."""
    if goes_on := _GOES_ON_HERE.search(word):
        word = word[: goes_on.start()]
    while True:
        cut = _END_MARK.sub("", word)
        if cut[-1:] in ("'", '"') and cut.count(cut[-1]) % 2:
            cut = cut[:-1]
        if cut == word:
            return cut
        word = cut


def _is_word(word: str, wrote: str, folder: str) -> bool:
    """Whether *word* of a call is the word *wrote*, each in the quotes it has: in other ones it is
    only where the shell reads each letter the same. With a *folder* the word names a file there,
    so the same one by another path counts."""
    if word == wrote:
        return True
    ran, typed = _unquoted(word), _unquoted(wrote)
    one_is_quoted = (ran != word) != (typed != wrote)
    if (_NEEDS_QUOTES if one_is_quoted else _NEEDS_SINGLE).search(ran + typed):
        return False
    if ran == typed:
        return True
    # ``./box:a`` is a file, and ``box:a`` is on another machine.
    if not folder or any(w[:1] in ("-", "") or ":" in w or ".." in w for w in (ran, typed)):
        return False
    ends = [m and m[0] for m in map(_INSIDE.search, (ran, typed))]
    return ends[0] == ends[1] and _place(word, folder) == _place(wrote, folder)
