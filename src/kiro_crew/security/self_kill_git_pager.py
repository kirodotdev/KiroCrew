"""The self-protection kill floor's read of the pager a ``git grep`` opens.

``git grep`` runs a pager over its matches (``-O``, a ``-c core.pager`` /
``pager.grep``, ``GIT_PAGER`` / ``PAGER``), a command no argv position shows. The
kill floor (``argv_floor_self._self_kill_span``) asks this module whether one of
those pagers kills the product. The pagers are read by the git/tar floor's own
extractor, ``argv_floor_git_grammar._git_grep_pagers``, so both floors read git
grep's options with one function (the git/tar floor reads ``-c`` and the environment
itself); this module only walks a frame's commands to it and judges each pager with
the kill floor itself, read through ``argv_floor`` as the deny gate reads it. git's
option letters are case-sensitive (``-e`` takes a pattern, ``-E`` does not), so a frame
is also read in the case it was written in where that is known (:func:`_written_frames`),
but only where the case narrows the read (:func:`_option_cut`).
A ``git`` word counts only where its command runs it, as the Windows by-name kill reader
reads command position (``argv_rules._program_index``). No here-document body is read: every
body the here-document reader (``shell_commands.read_commands``) places is blanked first,
whatever its tag and whatever stands beside it. Not an owner of the argv floor: it
imports ``argv_floor_self``, which reaches it through a call-time import, as it reaches
``self_kill_scratch_var``.
"""

from __future__ import annotations

from collections.abc import Iterator

from . import argv_floor as _argv_floor
from . import argv_floor_self as _self_floor
from .argv_floor_git_grammar import _git_grep_pagers, _git_verb_at
from .argv_floor_git_tar_parallel import _unmasked
from .argv_floor_git_tar_programs import _git_tar_verbs
from .argv_floor_ssh_words import _env_assignment
from .argv_rules import _program_index
from .call_views import substitution_budget
from .shell_commands import read_commands
from .shell_normalizer import _CONTROL_OPERATOR_RE, _ends_argv
from .shell_normalizer_redirects import _ARRAY_ASSIGN_RE, _ARRAY_EXPAND_RE, _array_elements

_SEPARATORS = (";", "&", "|", "\n", "&&", "||")

# git grep's short options that take a value (``git grep -h``), as :func:`_option_cut`
# reads them: ``-B`` / ``-m`` a number, ``-e`` a pattern, ``-f`` a file. ``-A`` / ``-C``
# take a number too, but read as their no-value twins ``-a`` / ``-c``. ``-O`` /
# ``--open-files-in-pager`` take only attached text.
_VALUE_SHORTS = frozenset("Bbefm")
_VALUE_LONGS = frozenset(
    ("--after-context", "--before-context", "--context", "--max-count", "--max-depth", "--threads")
)


def git_grep_pager_kills(text_lower: str, cased: "str | None" = None) -> bool:
    """Whether a ``git grep`` in *text_lower* opens a pager that kills the product.

    *cased* is the command as written, when the floor has it. Every
    here-document body is blanked before it is read (:func:`_without_bodies`), so no body
    is read. Each distinct pager is charged to the gate call's substitution budget before
    it is read; past the budget the read stops and the gate refuses on the spent budget.
    """
    asked: "set[str]" = set()
    view = _without_bodies(text_lower if cased is None else cased)
    framed = _self_floor._self_frames(view.lower())
    written = _written_frames(view, framed) if cased is not None else [None] * len(framed)
    for (_source, frame), spelled in zip(framed, written):
        for pager in _frame_grep_pagers(frame, spelled):
            if not pager or pager in asked:
                continue
            asked.add(pager)
            if not substitution_budget(("git grep pager", pager))(len(pager)):
                return False
            if _self_floor._self_floor_can_fire(pager) and _argv_floor._is_self_kill(pager):
                return True
    return False


def _without_bodies(text: str) -> str:
    """*text* with every here-document body the reader places blanked, its newlines
    kept; built once, so the view stays linear in the bodies."""
    if "<<" not in text:
        return text
    spans = sorted(
        (doc.start, doc.end) for cmd in read_commands(text, heredocs=True) for doc in cmd.heredocs
    )
    view, pos = [], 0
    for start, end in spans:
        view.append(text[pos:start])
        view.append("".join(ch if ch == "\n" else " " for ch in text[max(pos, start) : end]))
        pos = max(pos, end)
    view.append(text[pos:])
    return "".join(view)


def _written_frames(view: str, framed: "list[tuple[str, list[str]]]") -> "list[list[str] | None]":
    """Each frame of *framed* (the walk of *view* lower-cased) in the case *view* writes
    it, as the ssh floor reads a line's cased frames: *view* walked as written, and each
    frame kept where it lowers to its lowered twin word for word, else None. Walked only
    when *view* has upper case and a frame holds a ``grep`` word."""
    lowered = [words for _source, words in framed]
    if view == view.lower():
        return list(lowered)
    grep = any("grep" in word for words in lowered for word in words)
    cased = [words for _source, words in _self_floor._self_frames(view)] if grep else []
    if len(cased) != len(lowered):
        return [None] * len(lowered)
    return [
        words if [w.lower() for w in words] == low else None for words, low in zip(cased, lowered)
    ]


def _frame_grep_pagers(words: "list[str]", spelled: "list[str] | None" = None) -> "Iterator[str]":
    """The pagers (``_git_grep_pagers``) of every ``git grep`` in one kill-floor frame.

    *words* is the frame's lower-cased word list and *spelled* the same words as written,
    when known (:func:`_written_frames`; never for a frame that expands an array). A
    command ends at a :func:`_boundary`, and the text after a separator glued inside a
    word starts the next command (``f;git``, ``>f;git``, ``src&&git``, ``f;GIT_PAGER=x``);
    a word ``_argv_programs`` ends no more than that (``_ends_argv``: a comment, an empty
    word, ``(``, ``{``) ends the read of the environment only. The extractor's read ends
    after a word that ends a command, a glued separator included (``src;``, and a quoted
    ``-e 'a;'``, which looks the same). An option's value (:func:`_option_cut`), the rest
    of its word or the next word, is a pattern, a file or a number: it is not handed to
    the extractor, so neither its ``=`` tail nor its ``o`` tail is read as a pager, and
    the read ends at the first ``--`` that is no value. The ``NAME=value`` words before a
    ``git`` word are its environment and git's global options give the overrides. A ``git``
    word is read only at its command's run position (:func:`_run_positions`), so one
    behind another word (``echo git grep``, ``foo git grep``, a ``Running:`` title,
    ``echo x # git grep``) is an argument, and a command is read up to its first
    ``git grep``. Each word is read once: a ``git`` word
    an earlier verb search passed (``git -c a;git grep``) would find the same verb, and a
    ``git grep`` whose verb an earlier read passed adds only its environment and overrides.
    """
    if not any("grep" in word for word in words):
        return
    found = _array_elements(words) if any(map(_ARRAY_EXPAND_RE.match, words)) else {}
    arrays = {name: kept for name, elements in found.items() if (kept := _read_elements(elements))}
    expanded = _expanded(words, arrays) if arrays else words
    written = spelled if expanded is words else None
    env: "dict[str, list[str]]" = {}
    done = False
    # The current command's first index, its first word when that is the text after a
    # glued separator, and its run positions, read at its first ``git`` word.
    start, head, runs = 0, None, None
    # The words up to the last verb search's verb, and past the last extractor read.
    scanned = read = 0

    def _words_after(index: int) -> "Iterator[str]":
        nonlocal read
        value = False
        for k in range(index + 1, len(expanded)):
            read = k + 1
            if value:
                # An option's value, whatever it looks like: handed on empty, as no option.
                value = False
                yield ""
            elif _unmasked(expanded[k]) == "--":
                return
            else:
                spelling = expanded[k] if written is None else written[k]
                cut, value = _option_cut(spelling)
                yield expanded[k] if cut is None else cut
            if _boundary(expanded[k]) is not None:
                return

    for at, word in enumerate(expanded):
        pieces = _boundary(word)
        if pieces is not None:
            env, done, runs = {}, False, None
            start, head = (at, pieces[-1]) if pieces[-1] else (at + 1, None)
            if head is None:
                continue
            word = head
        elif _env_assignment(_unmasked(word)) is None and _ends_argv(word):
            env, done = {}, False
            continue
        if done:
            continue
        assignment = _env_assignment(_unmasked(word))
        if assignment is not None:
            env.setdefault(assignment[0], []).append(assignment[1])
        elif at >= scanned and _git_tar_verbs(word)[0]:
            if runs is None:
                runs = _run_positions(expanded, start, expanded[start] if head is None else head)
            if at - start not in runs:
                continue
            index, verb, overrides = _git_verb_at(expanded, start=at + 1)
            scanned = index
            if _unmasked(verb).lower() == "grep":
                done = True
                rest = () if index < read else _words_after(index)
                yield from _git_grep_pagers("grep", rest, overrides, env)


def _option_cut(word: str) -> "tuple[str | None, bool]":
    """How git grep reads option word *word*, as written or lower-cased: what the extractor
    is handed (None: the word itself) and whether the next word is an option's value. A
    long option in ``_VALUE_LONGS`` takes the next word. A short option word is read from
    the left, as git's option parser reads it: the first letter in ``_VALUE_SHORTS`` ends
    it, its rest is that option's value and nothing left makes the next word the value;
    an ``O`` takes the rest as its pager.

    A word's case is read only where it narrows what is taken as a value, since a word a
    shell expands or a caller lower-cased can show either case: ``-E`` / ``-F`` take no
    value, while ``-A`` / ``-C`` read as ``-a`` / ``-c`` and an ``o`` may be a folded
    ``O``, so its whole word is handed on as a pager. After any of these letters, and
    after an ``E`` / ``F``, only an ``e`` / ``f`` takes a value, since an ``-A`` / ``-C``
    takes its rest as its number (``-A1m``) and an ``E`` / ``F`` may be a folded ``e`` /
    ``f`` whose rest is its value."""
    plain = _unmasked(word)
    if plain.startswith("--"):
        return None, plain in _VALUE_LONGS
    if plain[:1] != "-":
        return None, False
    pager = folded = False
    for at, letter in enumerate(plain[1:], 1):
        if letter == "O":
            break
        pager = pager or letter == "o"
        folded = folded or letter in "oaAcCEF"
        if letter in ("ef" if folded else _VALUE_SHORTS):
            return None if pager else plain[:at].lower(), at + 1 == len(plain)
    return None, False


def _run_positions(words: "list[str]", start: int, head: str) -> "set[int | None]":
    """Where the program of the command *head* opens at *start* in *words* may sit,
    counted from *start*, as ``argv_rules._program_index`` reads command position:
    assignments, keywords and the wrappers of ``argv_rules._WRAPPERS`` stepped over. The
    words are lower-cased, so a wrapper's one-letter options are read as written and
    upper-cased (``sudo -H`` takes no value and ``sudo -h`` one; ``xargs -P`` and
    ``env -C`` take one), and either reading's program counts. The words of an array
    literal (``a=(x git grep)``, read to its first ``)``) are its elements, and a
    subshell or function opener (``(``, ``f(){``) opens the command after it: both are
    read as the empty words the reader steps over. A comment (``#``) is read as a
    program, so nothing after it is one."""
    command = [head]
    for k in range(start + 1, len(words)):
        if _boundary(words[k]) is not None:
            break
        command.append(words[k])
    opened = False
    for at, word in enumerate(command):
        if opened:
            opened, command[at] = ")" not in word, ""
        elif literal := _ARRAY_ASSIGN_RE.match(word):
            opened = ")" not in literal.group(2)
        elif _env_assignment(_unmasked(word)) is None and _ends_argv(word) and word[:1] != "#":
            command[at] = ""
    upper = [word.upper() if len(word) == 2 and word[0] == "-" else word for word in command]
    return {_program_index(command, command), _program_index(command, upper)}


def _boundary(word: str) -> "list[str] | None":
    """How *word* ends a command, as :func:`_frame_grep_pagers` reads one: None when it
    does not, else its pieces split at the separators glued in it, the last of which
    opens the next command (empty when nothing follows). A separator word ends one, and
    so does a word that is no assignment and carries a ``;`` or ``|`` (``f;git``) or a
    ``&&`` (``src&&git``), the operators ``argv_rules._expand_glued_boundaries`` splits
    out of a word; a lone ``&`` stays in it, as there (``2>&1``)."""
    if word in _SEPARATORS:
        return [""]
    if _env_assignment(_unmasked(word)) is not None:
        return None
    if (_ends_argv(word) and _CONTROL_OPERATOR_RE.search(word)) or "&&" in word:
        return _CONTROL_OPERATOR_RE.split(word)
    return None


def _steers(element: str) -> bool:
    """Whether an array element can read to the extractor as more than an operand: an
    option, an assignment or a ``-c`` value (``=``), a ``git`` word, the verb ``grep``,
    or a separator."""
    word = _unmasked(element)
    return (
        word.startswith("-")
        or "=" in word
        or word == "grep"
        or bool(_git_tar_verbs(word)[0])
        or _ends_argv(word)
        or _CONTROL_OPERATOR_RE.search(word) is not None
    )


def _read_elements(elements: "list[str]") -> "list[str]":
    """The elements a use of an array is read as: each one that :func:`_steers`, and the
    first of each run of the others, since a run of operands reads to the extractor as
    one operand does. Empty when none steers: such a use reads as its literal word does,
    so it is neither expanded nor charged."""
    kept: "list[str]" = []
    run = steered = False
    for element in elements:
        steers = _steers(element)
        if steers or not run:
            kept.append(element)
        run, steered = not steers, steered or steers
    return kept if steered else []


def _expanded(words: "list[str]", arrays: "dict[str, list[str]]") -> "list[str]":
    """*words* with each array use after a ``git`` word at its command's run position
    (:func:`_run_positions`; ``"${a[@]}"``, alone or with a separator glued after it,
    which becomes its own word) replaced by the elements of
    the frame's literal ``a=(...)``, as :func:`_read_elements` reads them. A frame's
    uses are charged together, once per frame, to the gate call's substitution budget,
    for the elements they insert, as the variable resolver charges a frame's ``$p``
    uses; past it no use is expanded. Only a separator word ends the ``git`` command
    here, so a quoted ``-e 'a;b'`` before the use keeps it in.
    """
    costs = {
        name: sum(len(element) + 1 for element in elements) for name, elements in arrays.items()
    }
    # Each expanded use's position, its array and the words of the separator glued after it.
    uses: "dict[int, tuple[str, list[str]]]" = {}
    in_git = False
    # The current command's first index and word and its run positions, as the frame read has them.
    start, head, runs = 0, None, None
    for at, word in enumerate(words):
        if word in _SEPARATORS:
            in_git, start, head, runs = False, at + 1, None, None
            continue
        match = _ARRAY_EXPAND_RE.match(word) if in_git else None
        rest = word[match.end() :] if match else ""
        # The use alone, or a separator glued after it (``&>`` is a redirection).
        glued = rest[:1] in "|;" or (rest[:1] == "&" and rest[1:2] != ">")
        if match and glued and arrays.get(match.group(1)):
            tail: "list[str]" = []
            if rest:
                separator = rest[:2] if rest[:2] in ("&&", "||") else rest[:1]
                remainder = rest[len(separator) :]
                tail = [separator, remainder] if remainder else [separator]
                # The command the tail's last piece opens (``&&x&& git``: the next word's).
                after = (_boundary(remainder) or [remainder])[-1]
                in_git = bool(after) and _git_tar_verbs(after)[0]
                start, head, runs = (at, after, None) if after else (at + 1, None, None)
            uses[at] = (match.group(1), tail)
            continue
        pieces = _boundary(word) or [word]
        if len(pieces) > 1:
            start, head, runs = (at, pieces[-1], None) if pieces[-1] else (at + 1, None, None)
        if not in_git and _git_tar_verbs(pieces[-1])[0]:
            if runs is None:
                runs = _run_positions(words, start, words[start] if head is None else head)
            in_git = at - start in runs
    total = sum(costs[name] for name, _tail in uses.values())
    if not (uses and substitution_budget(("git grep array", tuple(words)))(total)):
        return words
    expanded: "list[str]" = []
    for at, word in enumerate(words):
        if at not in uses:
            expanded.append(word)
            continue
        name, tail = uses[at]
        expanded += arrays[name] + tail
    return expanded
