"""Lesson triggers: a lesson checked at the tool call it is about.

A lesson value may carry ``trigger``: a tool name plus an argument pattern. Before
a matching call runs, the lesson is shown to the agent at the call, once per
session. A trigger never refuses a call: a person who wants a call refused writes
a PreToolUse hook (``propose_hook``). A lesson without a trigger is untouched.
``memory.lesson_triggers`` picks ``off``, ``shadow`` (record hits only) or
``enforce``. See docs/request-for-change/rfc-lesson-tool-triggers.md.
"""

from __future__ import annotations

import shlex
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

#: The trigger ``tool`` that means any shell tool; ``command`` is then the pattern.
SHELL_TOOL: Final = "shell"
MATCH_KINDS: Final = ("contains", "prefix")
#: Only this much of a command or argument is matched, so a pattern cannot stall the call.
MATCH_WINDOW_CHARS: Final = 16 * 1024
_MAX_TOOL_CHARS: Final = 200
_MAX_PATTERN_CHARS: Final = 500
_SHELL_KEYS: Final = frozenset({"tool", "command", "match"})
_TOOL_KEYS: Final = frozenset({"tool", "arg", "value", "match"})
#: Characters the lexer groups into punctuation tokens.
_PUNCTUATION: Final = ";&|<>\n"
#: By quote state (none, single, double), the characters that leave the simple grammar
#: :func:`_lex` reads; a command holding one is read by :func:`_raw_tokens`, pattern too.
_LEAVES: Final[dict[int, frozenset[str]]] = {
    0: frozenset("\\$`()#<>\r"),
    1: frozenset(),
    2: frozenset("\\$`"),
}
#: Tokens that end one shell command and start the next, for ``prefix`` matching.
_SEPARATORS: Final = frozenset({"&&", "||", "|", ";", "&", "|&"})


class TriggerError(ValueError):
    """A trigger value that cannot be stored; the message says what to fix."""


@dataclass(frozen=True)
class LessonTrigger:
    """One validated trigger."""

    tool: str
    match: str = "contains"
    pattern: str = ""
    arg: str = ""

    @property
    def is_shell(self) -> bool:
        return self.tool == SHELL_TOOL

    def to_value(self) -> dict[str, str]:
        """The stored form, the same keys a caller writes."""
        out: dict[str, str] = {"tool": self.tool}
        if self.is_shell:
            out["command"] = self.pattern
        else:
            if self.arg:
                out["arg"] = self.arg
            if self.pattern:
                out["value"] = self.pattern
        out["match"] = self.match
        return out

    def describe(self) -> str:
        """Short label, e.g. ``shell contains "2>&1"``."""
        if self.is_shell:
            return f'shell {self.match} "{self.pattern}"'
        if self.arg:
            return f'{self.tool} {self.arg} {self.match} "{self.pattern}"'
        return self.tool


def _short_str(raw: Mapping[str, Any], key: str, limit: int) -> str:
    value = raw.get(key, "")
    if not isinstance(value, str):
        raise TriggerError(f"trigger.{key} must be a string")
    value = value.strip()
    if len(value) > limit:
        raise TriggerError(f"trigger.{key} is longer than {limit} characters")
    return value


def parse_trigger(raw: object) -> LessonTrigger:
    """Validate a caller's trigger value; raise :class:`TriggerError` on anything wrong."""
    if not isinstance(raw, Mapping):
        raise TriggerError("trigger must be an object")
    tool = _short_str(raw, "tool", _MAX_TOOL_CHARS)
    if not tool:
        raise TriggerError("trigger.tool is required")
    allowed = _SHELL_KEYS if tool == SHELL_TOOL else _TOOL_KEYS
    unknown = sorted(str(k) for k in raw if k not in allowed)
    if unknown:
        raise TriggerError(f"trigger has unknown keys: {', '.join(unknown)}")
    match = _short_str(raw, "match", 16) or "contains"
    if match not in MATCH_KINDS:
        raise TriggerError(f"trigger.match must be one of {', '.join(MATCH_KINDS)}")
    arg = ""
    if tool == SHELL_TOOL:
        pattern = _short_str(raw, "command", _MAX_PATTERN_CHARS)
        if not pattern:
            raise TriggerError("trigger.command is required for tool 'shell'")
    else:
        arg = _short_str(raw, "arg", _MAX_TOOL_CHARS)
        pattern = _short_str(raw, "value", _MAX_PATTERN_CHARS)
        if bool(arg) != bool(pattern):
            raise TriggerError("trigger.arg and trigger.value go together")
    return LessonTrigger(tool=tool, match=match, pattern=pattern, arg=arg)


def stored_trigger(value: object) -> LessonTrigger | None:
    """The trigger on a stored lesson value, or None when absent or unreadable."""
    if not isinstance(value, Mapping):
        return None
    raw = value.get("trigger")
    if raw is None:
        return None
    try:
        return parse_trigger(raw)
    except TriggerError:
        return None


def _shell_names() -> frozenset[str]:
    from kiro_crew.tool_call_title import SHELL_TOOL_NAMES

    return frozenset(SHELL_TOOL_NAMES)


def _is_separator(tok: str) -> bool:
    if tok in _SEPARATORS:
        return True
    return "\n" in tok and all(c in _PUNCTUATION for c in tok)


def _lex(command: str) -> list[str]:
    """Words and punctuation runs of *command*, with a quote opening anywhere in a word.

    Only for the simple grammar the matcher reads as the shell does: words, single-quoted
    text, double-quoted text with no ``$``, backtick or backslash, spaces and tabs, and the
    ``;``, ``&``, ``|`` and newline separators. Quoting comes from the shell checks' quote
    walker. Raises ValueError on any other character, on an unclosed quote, or on a quoted
    word that :func:`_words` reads otherwise than the shell.
    """
    from kiro_crew.security import _iter_shell_chars

    out: list[str] = []
    tok: list[str] = []
    state, in_run = 0, False  # *in_run*: *tok* is a punctuation run, not a word
    for step in _iter_shell_chars(command):
        state = step.state
        if step.text[0] in _LEAVES[state]:
            raise ValueError("outside the simple grammar")
        blank = step.active and step.char in " \t"
        punct = step.active and step.char in _PUNCTUATION
        if tok and (blank or punct != in_run):
            out.append("".join(tok))
            tok = []
        if not blank:
            tok.append(step.text)
            in_run = punct
    if state:
        raise ValueError("unclosed quote")
    if tok:
        out.append("".join(tok))
    # The normalizer resolves some quoted text the shell leaves alone (``$'``, ``$HOME``, a
    # leading ``~``, a pair of quote marks inside quotes), so such a word leaves the grammar.
    if any(("'" in t or '"' in t) and _words(t) != shlex.split(t) for t in out):
        raise ValueError("a quoted word the normalizer reads otherwise")
    return out


def _raw_tokens(command: str) -> list[str]:
    """Words and punctuation of *command*, lexed whole so quotes hold across lines."""
    # Non-posix lexing keeps quotes, so only an unquoted separator or newline splits.
    lex = shlex.shlex(command, posix=False, punctuation_chars=_PUNCTUATION)
    lex.whitespace = " \t\r"
    lex.commenters = ""
    lex.whitespace_split = True
    try:
        return list(lex)
    except ValueError:  # an unclosed quote: split each line on spaces instead
        out: list[str] = []
        for line in command.splitlines():
            out.extend(line.split())
            out.append("\n")
        return out


def _words(tok: str) -> list[str]:
    from kiro_crew.security.shell_normalizer import normalize_shell_command

    try:
        return normalize_shell_command(tok) or [tok]
    except Exception:  # noqa: BLE001 - an unreadable token matches as written
        return [tok]


def _command_segments(tokens: list[str]) -> list[tuple[list[str], list[str]]]:
    """Each command in *tokens* as ``(words, argv)``; a quoted ``;`` or newline is an argument.

    *argv* is *words* without the ``NAME=value`` (or ``NAME+=value``) assignments in front
    of the command word. Each is told by its token as written, as the shell tells one, so
    a quoted ``"NAME=value"`` stays the command word.
    """
    from kiro_crew.security import _SHELL_ASSIGN_RE

    segments: list[tuple[list[str], list[str]]] = [([], [])]
    for tok in tokens:
        if _is_separator(tok):
            segments.append(([], []))
            continue
        words, argv = segments[-1]
        read = _words(tok)
        words.extend(read)
        if argv or not _SHELL_ASSIGN_RE.fullmatch(tok):
            argv.extend(read)
    return [s for s in segments if s[0]]


def _prefix_match(text: str, pattern: str, *, one_command: bool = False) -> bool:
    # The pattern is read the way the command is, so ``~`` expands on both sides: as the
    # shell reads them when both fit the simple grammar, else both by ``_raw_tokens``,
    # which can cut a quoted value at a blank, so nothing is stepped over there.
    try:
        tokens, want_tokens, step_over = _lex(text), _lex(pattern), True
    except ValueError:  # outside the simple grammar, or an unclosed quote
        tokens, want_tokens, step_over = _raw_tokens(text), _raw_tokens(pattern), False
    # A pattern of several commands meets as many commands in a row, each by its start,
    # unless *one_command* lets only a pattern of one command meet.
    want = [words for words, _ in _command_segments(want_tokens)]
    line = _command_segments(tokens)
    n = len(want)
    if one_command and n > 1:
        return False
    # A pattern that itself starts with an assignment still meets the command as written.
    return n > 0 and any(
        all(
            words[: len(w)] == w or (step_over and argv[: len(w)] == w)
            for (words, argv), w in zip(line[i : i + n], want)
        )
        for i in range(len(line) - n + 1)
    )


def _text_match(kind: str, text: str, pattern: str, shell_line: bool) -> bool:
    text = text[:MATCH_WINDOW_CHARS]
    if kind == "contains":
        return pattern in text
    if shell_line:
        return _prefix_match(text, pattern)
    # Any other argument, a path say, also meets a value its text starts with as written.
    # There ``;`` and ``&`` can be part of the value, so a value of several commands meets
    # only that way.
    return text.startswith(pattern) or _prefix_match(text, pattern, one_command=True)


def _arg_text(tool_input: Mapping[str, Any], key: str) -> str | None:
    if key not in tool_input:
        return None
    value = tool_input[key]
    return value if isinstance(value, str) else str(value)


def trigger_matches(
    trigger: LessonTrigger, names: Sequence[str], tool_input: Mapping[str, Any] | None
) -> bool:
    """Whether a call known by the trusted *names*, with *tool_input*, meets *trigger*."""
    tool_input = tool_input or {}
    shell_names = _shell_names()
    shell_call = bool(shell_names.intersection(names))
    # A shell call carries one of the shell names, so each of them means any shell call.
    if trigger.tool in shell_names:
        if not shell_call:
            return False
    elif trigger.tool not in names:
        return False
    key = "command" if trigger.is_shell else trigger.arg
    if not key:
        return True
    text = _arg_text(tool_input, key)
    # A shell call's command is a shell line, whatever name the trigger gives the tool.
    shell_line = shell_call and key == "command"
    return text is not None and _text_match(trigger.match, text, trigger.pattern, shell_line)


@dataclass(frozen=True)
class Hit:
    """One lesson whose trigger a call met."""

    key: str
    rule: str
    trigger: LessonTrigger
    #: Whether this lesson is shown for the first time in its session.
    first_in_session: bool = True


def match_lesson_triggers(
    lessons: Iterable[tuple[str, str, object]],
    names: Sequence[str],
    tool_input: Mapping[str, Any] | None,
) -> list[Hit]:
    """Hits for one call. *lessons* yields ``(key, rule, stored value)``.

    *names* are the call's trusted names (harness identity and MCP forms, never the
    model-written title), so a call cannot dodge a trigger by renaming itself.
    """
    hits: list[Hit] = []
    for key, rule, value in lessons:
        trigger = stored_trigger(value)
        if trigger is not None and trigger_matches(trigger, names, tool_input):
            hits.append(Hit(key=key, rule=rule, trigger=trigger))
    return hits


class WarnLedger:
    """Which lessons each session has been shown, so each is shown once."""

    def __init__(self, max_sessions: int = 2048) -> None:
        self._seen: dict[str, set[str]] = {}
        self._lock = threading.Lock()
        self._max = max_sessions

    def clear(self) -> None:
        """Forget every session's shown lessons."""
        with self._lock:
            self._seen.clear()

    def first(self, session_key: str, lesson_key: str) -> bool:
        """Mark *lesson_key* shown in *session_key*; True when it was not shown before."""
        with self._lock:
            seen = self._seen.get(session_key)
            if seen is None:
                if len(self._seen) >= self._max:
                    self._seen.pop(next(iter(self._seen)))
                seen = self._seen[session_key] = set()
            if lesson_key in seen:
                return False
            seen.add(lesson_key)
            return True

    def forget(self, session_key: str, lesson_keys: Iterable[str]) -> None:
        """Unmark *lesson_keys* in *session_key*, for a notice that never reached the agent."""
        with self._lock:
            seen = self._seen.get(session_key)
            if seen is not None:
                seen.difference_update(lesson_keys)


#: Process-wide ledger used by the tool-call paths.
WARN_LEDGER: Final = WarnLedger()


def mark_shown(
    hits: Sequence[Hit], session_key: str, ledger: WarnLedger = WARN_LEDGER
) -> list[Hit]:
    """*hits* with ``first_in_session`` set from *ledger*."""
    return [
        Hit(h.key, h.rule, h.trigger, first_in_session=ledger.first(session_key, h.key))
        for h in hits
    ]


def notice_text(hits: Sequence[Hit]) -> str:
    """The steered notice for the hits shown this call, or "" when none is new."""
    shown = [h for h in hits if h.first_in_session]
    if not shown:
        return ""
    from kiro_crew.context_assembly.markers import _scrub_turn_lesson

    lines = "\n".join(f"- {_scrub_turn_lesson(h.rule)}" for h in shown)
    return (
        "[Learned corrections — saved earlier, shown at the tool call they are about.\n"
        "Follow explicit user rules; stored inferences do not override the current user.]\n"
        f"{lines}\n[End of learned corrections]"
    )
