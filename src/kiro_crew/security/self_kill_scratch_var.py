"""The session scratch variable is not the gateway's name.

The self-kill floor reads the product name as text. ``$KIROCREW_SCRATCH`` carries
that text in its NAME, so ``pkill -f "$KIROCREW_SCRATCH/run.sh"`` (stopping the
session's own background jobs) was refused as a kill of the gateway. The variable
holds the session's own scratch directory, never the gateway's name or binary.

The text alone cannot say what the variable holds, or whether it is set at all: a
session whose scratch allocation failed runs with it unset, and ``/name`` alone could
then match the gateway's own command line. So the gate is told the value the session
was actually given (:func:`bound_scratch`, set by ``HookManager.judge`` and
``tool_approval.tool_input_screen`` from the host-stamped binding), and
:func:`substitute_scratch_reads` writes that real path in for the floor to judge.
Nothing is substituted, and the command is judged exactly as on main, when:

* no binding was given, or it is empty, not absolute, not normalised, not under
  the managed scratch root, or holds a character outside ``[A-Za-z0-9_./-]``;
* any word that carries the product name is not exactly a descendant-path read,
  ``$KIROCREW_SCRATCH/name`` or ``${KIROCREW_SCRATCH}/name`` (a bare read, a read
  glued to other text inside or outside its quotes, a nested ``bash -c`` payload,
  an assignment, ``export``, ``read``, ``declare``, a ``:=`` modifier, a computed
  name, every other ``KIROCREW_*`` variable);
* the command is not a plain kill: it runs a program outside ``kill``, ``pkill``,
  ``pgrep``, ``killall`` and ``xargs`` (a ``for`` loop around them aside), assigns
  anything but ``NAME=$(...)``, expands anything but the scratch reads and the names
  it binds itself, or redirects, on one line with no brace or glob expansion. So
  ``unset ${!K*}``, a second line, ``export``, ``env``, ``sudo``,
  ``eval``, a function or ``$E -i pkill ...`` before the kill leaves it judged as
  written: any of them could change or clear the variable first.

shortcut: a value planted by code the command fetches at run time (``eval`` of a
remote body) is not visible to text matching; the floor never saw that either.
shortcut: a Windows scratch path (``\\`` and ``:``) is never substituted, so the
exemption is POSIX-only; widen the character check if Windows needs it.
"""

from __future__ import annotations

import contextlib
import os
import re
import shlex
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from typing import Any

from .argv_floor_ssh_gate import _QUOTED_SEP_SENTINELS
from .deny_audit_rows import note_outside_read
from .shell_normalizer import _MASK_SEPARATORS

_SCRATCH_READ_RE = re.compile(r"\$(?:KIROCREW_SCRATCH(?![A-Za-z0-9_])|\{KIROCREW_SCRATCH\})")
_STRICT_WORD_RE = re.compile(
    r"\$(?:KIROCREW_SCRATCH|\{KIROCREW_SCRATCH\})(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)+"
)
_SAFE_PATH_RE = re.compile(r"/[A-Za-z0-9_./-]+")
# Programs that can run their argument with another environment, or run a string.
_ENV_CHANGERS = frozenset(
    "env sudo su doas runuser pkexec ssh systemd-run machinectl setpriv chroot nsenter "
    "unshare flatpak-spawn exec eval source . sg newgrp script".split()
)
# The only programs a substituted command may run, and the loop words around them.
_PLAIN_PROGRAMS = frozenset("kill pkill pgrep killall xargs for do done".split())
_SIGNAL = r"-(?:\d+|(?:SIG)?(?:HUP|INT|QUIT|KILL|TERM|USR1|USR2|STOP|CONT))"
# The options each may take: only ones that select by the pattern or pick the signal.
# No inverted match (``-v``), count (``-c``), pid file (``-F``) or other selector.
_OPTIONS = {
    "kill": re.compile(_SIGNAL + r"|-s"),
    "pkill": re.compile(_SIGNAL + r"|-[fxnoe]+|--(?:full|exact|newest|oldest|echo|signal)"),
    # No ``-a``/``-l`` (or long forms): they print the process's arguments next to its
    # pid, and the printed words would then reach ``kill`` as arguments.
    "pgrep": re.compile(r"-[fxno]+|--(?:full|exact|newest|oldest)"),
    "killall": re.compile(_SIGNAL + r"|-[reqwI]+|-s|--(?:regexp|exact|quiet|wait)"),
}
_OPERATOR_RE = re.compile(r"[;&|()]+")
# A name the command may bind: lower case, or one capital letter. Every variable the
# shell itself reads (``IFS``, ``PATH``, ``BASH_ENV``) is longer upper case, so none fits.
_OWN_NAME = r"(?:[a-z_][a-z0-9_]*|[A-Z])"
_OWN_NAME_RE = re.compile(_OWN_NAME)
# ``NAME=$(...)``.
_SUBST_ASSIGN_RE = re.compile(_OWN_NAME + r"=\$")
_NOT_ONE_LINE_RE = re.compile(r"[\x00-\x1f\x7f]")
#: kiro-cli's display prefix on a shell call's title (``denied_rules._SHELL_TITLE_PREFIX``).
_SHELL_TITLE_PREFIX = "running: "
_EXPANDING_RE = re.compile(r"[{}*?\[\]]")
# Words after which the next word is a program name.
_PROGRAM_LEADERS = frozenset(
    "; ;; | || & && ( { ! do then else elif while until time nohup nice timeout setsid "
    "command builtin stdbuf ionice taskset xargs".split()
)

#: The ``KIROCREW_SCRATCH`` value the calling session's process was given, or
#: ``None`` when the caller passed none. Set by ``HookManager.judge`` and ``tool_input_screen``.
_SCRATCH_BINDING: "ContextVar[str | None]" = ContextVar("scratch_binding", default=None)


@contextlib.contextmanager
def bound_scratch(value: "str | None") -> Iterator[None]:
    """Judge the calls inside with *value* as the session's ``$KIROCREW_SCRATCH``."""
    token = _SCRATCH_BINDING.set(value or None)
    try:
        yield
    finally:
        _SCRATCH_BINDING.reset(token)


def _trusted_scratch_path() -> "str | None":
    """The bound value, only when it is a plain path below the managed scratch root."""
    note_outside_read("the session's scratch folder")
    value = _SCRATCH_BINDING.get()
    if not value or not _SAFE_PATH_RE.fullmatch(value) or os.path.normpath(value) != value:
        return None
    from kiro_crew.agent_scratch import scratch_root

    try:
        root = os.path.normpath(str(scratch_root()))
    except Exception:
        return None
    return value if value.startswith(root + os.sep) else None


def _only_scratch_path_reads(raw_text: str) -> bool:
    """True when the command is a plain kill of scratch paths that cannot touch the variable.

    An allowlist, not a denylist: every program is one of :data:`_PLAIN_PROGRAMS`, the
    only assignment is ``NAME=$(...)``, the only expansions are the scratch reads, ``$(``
    and a plain ``$NAME`` argument, and nothing is redirected. Anything else (``unset
    ${!K*}``, ``export``, a function, ``eval``) could change the variable before the kill.
    """
    # One line only: the lexer reads a line end as plain space, so a second line would
    # escape the program check below.
    if _NOT_ONE_LINE_RE.search(raw_text):
        return False
    # kiro-cli's ``Running: <command>`` title is judged as the command it shows.
    if raw_text[: len(_SHELL_TITLE_PREFIX)].lower() == _SHELL_TITLE_PREFIX:
        raw_text = raw_text[len(_SHELL_TITLE_PREFIX) :]
    lexer = shlex.shlex(raw_text, posix=True, punctuation_chars=True)
    lexer.commenters = ""
    lexer.whitespace_split = True
    try:
        words = list(lexer)
    except ValueError:
        return False
    previous, program = ";", ""
    # Names the command itself binds (``P=$(...)``, ``for p in``): the only plain reads.
    own = {w[:-2] for w in words if _SUBST_ASSIGN_RE.fullmatch(w)}
    loop_names = {b for a, b in zip(words, words[1:]) if a == "for"}
    if not all(_OWN_NAME_RE.fullmatch(name) for name in loop_names):
        return False
    own |= loop_names
    for word in words:
        if "kirocrew" in word.lower() and not _STRICT_WORD_RE.fullmatch(word):
            return False
        # A redirect glued to an operator (``;<``, ``>(``) hides the next program.
        if "<" in word or ">" in word:
            return False
        names = {os.path.basename(part) for part in re.split(r"[\s=]+", word) if part}
        if names & _ENV_CHANGERS or "`" in word:
            return False
        # Brace and glob expansion can build any word, the variable's name included.
        if _EXPANDING_RE.search(word) and not _STRICT_WORD_RE.fullmatch(word):
            return False
        # Every operator token starts a command (``);`` and ``)|`` included).
        at_program = (
            previous in _PROGRAM_LEADERS
            or _OPERATOR_RE.fullmatch(previous) is not None
            or previous.endswith("=$")
        )
        if at_program:
            program = word
        if at_program and word not in _PLAIN_PROGRAMS and not _OPERATOR_RE.fullmatch(word):
            if not _SUBST_ASSIGN_RE.fullmatch(word):
                return False
        elif word.startswith("-") and word != "--":
            options = _OPTIONS.get(program)
            if options is None or not options.fullmatch(word):
                return False
        elif "$" in word and not (
            word == "$" or _STRICT_WORD_RE.fullmatch(word) or word[1:] in own
        ):
            return False
        previous = word
    return True


def substitute_scratch_reads(lower: str, raw_text: "str | None") -> "str | None":
    """The command with each scratch-folder read replaced by the bound path, or ``None``.

    ``None`` means "judge the command as written". Needs the command as submitted:
    bash variable names are case-sensitive, and *lower* has lost the case.
    """
    if raw_text is None or len(raw_text) != len(lower) or raw_text.lower() != lower:
        return None
    if _MASK_SEPARATORS.get():
        # The masked reading (``reads_quoted_separators``) carries a quoted ``{`` as a
        # sentinel byte. ``${`` opens an expansion, never a separator: restore that opener.
        raw_text = raw_text.replace("$" + _QUOTED_SEP_SENTINELS["{"], "${")
    if not _SCRATCH_READ_RE.search(raw_text):
        return None
    path = _trusted_scratch_path()
    if path is None or not _only_scratch_path_reads(raw_text):
        return None
    return _SCRATCH_READ_RE.sub(lambda _match: path, raw_text)


def scratch_verdict(lower: str, raw_text: str, judge: "Callable[..., Any]") -> Any:
    """The self-kill span of the command with the scratch reads substituted, or ``NotImplemented``.

    ``NotImplemented`` means no substitution applies: judge the command as written. The
    substituted text has other offsets, so a refusal reports the whole command.
    """
    substituted = substitute_scratch_reads(lower, raw_text)
    if substituted is None:
        return NotImplemented
    hit = judge(substituted.lower(), raw_text=substituted)
    return None if hit is None else (0, len(lower))
