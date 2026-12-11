"""Where the extglob check reads: only what a shell may run, with fail-closed guards.

:func:`extglob_could_name_ssh_verb` reads the whole submitted text, so an extglob word in a
commit message or a file body refuses the line. This module narrows that read in one kind of
frame only: one where every command main's ``read_commands`` finds is a known data program,
a program that runs nothing it is given (``cat``, ``echo``, ``git commit``, ``gh pr create``).
In such a frame it blanks the plain argument words, the plain glued groups main split at
``(`` and the plain heredoc bodies, then runs the same matcher on what is left.

Each guard that fails leaves the frame's text as it is, so a guard can only keep a refusal:

- a rebinding token anywhere (``alias hash enable function () PATH= BASH_ENV ENV=``) refuses,
  since an allowlisted name could then run something else;
- a frame with a substitution, a backquote or a process substitution is read whole;
- a frame main cannot read, or that ends inside a quote, refuses;
- a frame with any program outside the allowlist, or past its per-program limits, is read
  whole; a nested payload (``bash -c '..'``) puts its runner in frame 0, which is then
  read whole too;
- a word is blanked only when plain: unquoted with no ``$ ` ' " \\ ; & | < > ( )``, or one
  ``'..'`` span with no newline, or one ``".."`` span with no ``$``, backquote, backslash or
  newline;
- a heredoc body is blanked only when its tag is quoted or it holds no ``$``, backquote or
  backslash, it is not arithmetic-held, no line of it equals a ``<<`` tag once quotes
  and blanks are removed, and its ``<<`` line holds only plain words and tags from the
  ``<<`` on (a word that runs past the newline moves where bash starts the body);
- a heredoc tag is read only as name characters, bare, after one backslash, or wholly in
  ``'..'`` or ``".."``, where quote removal changes nothing and main's terminator is bash's,
  and its terminator line must exist; any other spelling puts the frame in the whole-frame read;
- bodies are skipped on a frame-wide decision: one heredoc that fails a check above reads the
  whole frame, words included, because main may bound it differently from bash and move
  every later line.

Blanking keeps every newline and offset and never touches argv[0], a separator or a
redirection. What it cannot see is the same as main: a data program's output, or a body
written to a file, that a later separate command runs. An OS-level fence on connections to
this machine's own addresses is the real fix.
The ``awk`` / ``node -e`` code check is a token list (shortcut: it keeps main's two benign
rows allowed; drop both programs from the allowlist if a code word reaches an exec API
without a listed token).
"""

from __future__ import annotations

import re

from .argv_floor_self import _shell_payload_sources
from .argv_floor_ssh_extglob import extglob_could_name_ssh_verb
from .shell_commands import read_commands

#: Programs that run nothing they are given: their arguments are data.
_PLAIN = frozenset(
    "ls cat echo grep egrep fgrep head tail wc touch mkdir rmdir rm cp mv ln stat file du df"
    " diff cmp basename dirname realpath readlink chmod chown uniq cut tr nl tee cd pwd true"
    " false test jq".split()
)
#: Code that may reach an exec API (``awk``, ``node -e``): the code word must hold none.
_CODE_DENY = re.compile(
    r"require|import|constructor|global|this|eval|function|exec|spawn|system|popen|child"
    r"|fork|getline|bash|zsh|ksh|\bsh\b|\||[\[\\$`]|process(?!\.exit\b)|module|reflect|deno|bun",
    re.I,
)
_TAR_EXEC = re.compile(
    r"^-[a-z]*[IF]|^--(?:use|to-c|check|rsh|rmt|info|new-v|index|transform|xform)|:"
)
_GIT_SUB = frozenset({"commit", "add", "status", "log", "show", "diff", "grep"})
_GIT_DENY = re.compile(r"exec|cmd|command|pager|editor|program|ssh|hook|filter|^-c$|config", re.I)
_GH_VERB = frozenset({"create", "comment", "edit", "view", "list", "review"})
_REBIND = re.compile(r"\b(?:alias|hash|enable|function)\b|\(\s*\)|\bpath=|bash_env|\benv=", re.I)
_RUNS_TEXT = re.compile(r"\$\(|`|[<>]\(")
_U = r"[^\s$`'\"\\;&|<>()]"
_SIMPLE = re.compile(rf"^{_U}*(?:'[^'\n]*'|\"[^\"$`\\\n]*\")?{_U}*$")
#: A glued extglob group main split at ``(``: plain content, then a plain suffix.
_GROUP = re.compile(r"\([^\s$`'\"\\;&<>()]*\)[^\s$`'\"\\;&|<>()@!?*+]*(?=[\s;&|<>]|$)")
_TAG = re.compile(r"<<-?\s*([^\s;&|<>()]+)")
_TAG_NOISE = re.compile(r"['\"\\\s]")
#: A ``<<`` and a tag bash and main read the same: name characters, bare, after one
#: backslash, or wholly in ``'..'`` or ``".."``. Quote removal is then the identity, so
#: main's terminator is bash's; any other tag spelling reads the frame whole.
_N = r"[A-Za-z0-9_.][A-Za-z0-9_.-]*"
_TAG_WORD = re.compile(rf"<<-?[ \t]*(?:\\?{_N}|'{_N}'|\"{_N}\")(?=[\s;&|<>)]|$)")


def _blankable(names: list[str]) -> set[int] | None:
    """The argv indexes that may be blanked, or None when the command is not a data
    program (its frame then keeps every byte)."""
    if not names:
        return set()
    p, args = names[0], names[1:]
    rest = set(range(1, len(names)))
    if p in _PLAIN:
        return rest
    if p == "printf":
        return None if any(n.startswith("-v") for n in args) else rest
    if p == "tar":
        return None if any(_TAR_EXEC.search(n) for n in args) else rest
    if p in ("awk", "node"):
        if p == "node" and not (len(args) >= 2 and args[0] in {"-e", "--eval", "-p"}):
            return None
        return None if any(_CODE_DENY.search(n) for n in args) else rest
    if p == "git":
        if not args or args[0] not in _GIT_SUB or any(_GIT_DENY.search(n) for n in args):
            return None
        return rest
    if p == "gh" and len(args) >= 2 and args[0] in {"pr", "issue"} and args[1] in _GH_VERB:
        return rest
    return None


def _body_blankable(doc, tags: set[str], frame: str) -> bool:
    if doc.arith_held or (not doc.quoted and re.search(r"[$`\\]", doc.body)):
        return False
    # The body starts after the line that holds its ``<<`` only when no word on that line
    # can run past its newline (``${x:-`` newline ``}``): from the ``<<`` to the line's end,
    # nothing but plain words and plain or wholly quoted tags.
    end = max(doc.start - 1, 0)
    op_line = frame[frame.rfind("\n", 0, end) + 1 : end]
    if "<<" not in op_line or doc.end >= len(frame):  # no terminator line: read whole
        return False
    rest = _TAG_WORD.sub("", op_line[op_line.index("<<") :])
    if "<<" in rest or re.search(r"[$`\\'\"]", rest):
        return False
    return all(_TAG_NOISE.sub("", line).lower() not in tags for line in doc.body.split("\n"))


def _data_spans(frame: str) -> list[tuple[int, int]]:
    """The spans to blank in *frame*: none unless every command is a data program."""
    cmds = read_commands(frame, heredocs=True)
    steps = [s for c in cmds for s in c.steps]
    if steps and steps[-1].state != 0:
        raise ValueError("the text ends inside a quote")
    plan = []
    skip_to = -1  # the end of a glued group: main reads the words after it as a new command
    for c in cmds:
        if c.steps and c.steps[0].start < skip_to or not c.steps and skip_to >= 0:
            continue
        argv = c.argv  # a property that rebuilds every word: read it once per command
        names = [w.raw for w in argv]
        if skip_to >= 0 and c.steps and not frame[skip_to : c.steps[0].start].strip(" \t"):
            ok: set[int] | None = set(range(len(names)))  # more words of the grouped command
            grouped = True
        else:
            ok, grouped = _blankable(names), False
        skip_to = -1
        if ok is None:
            return []
        group = None
        if c.separator == "(":
            if len(argv) <= (0 if grouped else 1):
                return []
            last = argv[-1]
            if (
                frame[last.end : last.end + 1] == "("
                and last.raw[-1:] in "@!?*+"
                and len(argv) - 1 in ok
            ):
                m = _GROUP.match(frame, last.end)
                if m is None:
                    return []
                group, skip_to = (last.start, m.end()), m.end()
        plan.append((argv, ok, group))
    tags = {_TAG_NOISE.sub("", m.group(1)).lower() for m in _TAG.finditer(frame)}
    # One heredoc main may bound differently from bash moves every line after it, so a
    # frame is narrowed only when all its heredocs pass; otherwise it is read whole.
    docs = [d for c in cmds for d in c.heredocs]
    if not all(_body_blankable(d, tags, frame) for d in docs):
        return []
    spans = [(d.start, d.end) for d in docs]
    for argv, ok, group in plan:
        for k in ok:
            w = argv[k]
            if group and k == len(argv) - 1:
                if _SIMPLE.match(w.raw[:-1]):
                    spans.append(group)
            elif _SIMPLE.match(w.raw) and "\n" not in w.raw:
                spans.append((w.start, w.end))
    return spans


def _blank(text: str, spans: list[tuple[int, int]]) -> str:
    chars = list(text)
    for a, b in spans:
        for k in range(max(0, a), min(len(chars), b)):
            if chars[k] != "\n":
                chars[k] = " "
    return "".join(chars)


def extglob_names_ssh_where_run(raw: str) -> bool:
    """Refuse-only: True when an extglob word a shell may run could name an ssh program."""
    if not extglob_could_name_ssh_verb(raw):
        return False
    if _REBIND.search(raw):
        return True
    low = raw.lower()
    try:
        # Frame 0 as typed (case kept for option letters); nested frames as main lowers them.
        nested = dict.fromkeys(_shell_payload_sources(low))
        for frame in [raw, *(f for f in nested if f != low)]:
            spans = [] if _RUNS_TEXT.search(frame) else _data_spans(frame)
            if extglob_could_name_ssh_verb(_blank(frame, spans) if spans else frame):
                return True
    except Exception:  # noqa: BLE001 -- a frame main cannot read refuses
        return True
    return False
