"""What a Run in terminal printed, sent back to the chat the command came from.

``crew-mode.md``, "The user's answer reaches the Bot". Run in terminal (a Bot's
shell block, a run-it-yourself card, or a ``!`` command typed in the message box)
opens a NEW dock terminal tab and types the confirmed command into it. When the
host reports the run (``POST /api/chat/slots/{slot}/terminal-run`` with the tab's
``session_id``), :func:`start` watches that one tab:

* **From the command on.** The tab records the output offset at its first
  submitted line (``_TerminalSession.run_output_from``), which in a fresh tab is
  the command itself; nothing the shell printed before it is read.
* **Until it ends.** The run has ended when the tab's own Bash marks it
  (``handlers/terminal_bash_prompt.py``). Without that mark (another shell, a prompt
  hook lost on the way), it has when the shell holds the terminal's
  foreground again, reads a new line at its prompt, and the output has been
  quiet for a moment, or the shell exited. After :data:`WAIT_SECONDS` it is
  queued as still running, with the output so far, and its end is watched for
  :data:`WATCH_SECONDS` more.
* **What is sent.** Escape sequences, the shell's echo of the command and its
  prompts are dropped, the last :data:`MAX_LINES`
  lines and :data:`MAX_CHARS` characters are kept, and the exit code is the one
  the shell reported through its own end mark or an OSC 133 ``D`` mark, else none. The note scrubs
  and fences it (``mate_user_actions.terminal_line``).
* **Where it goes.** A Bot's own thread gets it as its ``[User action]`` line,
  held until the thread is idle, instead of the plain "ran" line, and after
  :data:`WAIT_SECONDS` or typing it is not watched further. Any other chat
  gets it as pending context at once, and one turn starts for it unless another
  takes it first (:mod:`terminal_run_wake`). A run whose tab was closed under it
  starts none.

POSIX only: a ConPTY or Session Environment tab, a tab opened for another chat,
or a tab already watched is not read, and the route falls back to the plain note.
Per-gateway state (the watch tasks) lives on the dashboard state object.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.dashboard import gateway_notice as gn
from kiro_crew.dashboard import terminal_run_wake
from kiro_crew.dashboard.chat_utils_injected_rows import (
    TERMINAL_RUN_ENTRY_KEY,
    TERMINAL_RUN_SOURCE,
)
from kiro_crew.dashboard.handlers.terminal_bash_prompt import run_marked_end
from kiro_crew.dashboard.handlers.terminal_session import (
    PASTE_OFF,
    PASTE_ON,
)
from kiro_crew.dashboard.handlers.terminal_session import run_editor_open as _run_editor_open
from kiro_crew.dashboard.handlers.terminal_session import shell_in_front as _shell_in_front

logger = logging.getLogger(__name__)

#: How long a run is waited for before it is reported as still running.
WAIT_SECONDS = 120.0
#: How long after that its end is still watched for.
WATCH_SECONDS = 24 * 3600.0
#: How much output one note keeps: the last lines, then the last characters.
MAX_LINES = 200
MAX_CHARS = 16 * 1024
#: How long the host's report may arrive before the tab has seen the command.
_START_SECONDS = 5.0
#: How often the tab is looked at, and how long its output must be still to count
#: as ended once the shell holds the foreground again.
_POLL_SECONDS = 0.2
#: The same look once the run was reported as still running.
_SLOW_POLL_SECONDS = 1.0
_QUIET_SECONDS = 0.4
_CONTEXT_MAX_AGE = 24 * 3600

# ESC [ … final (CSI), ESC ] … BEL / ESC \ (OSC), ESC P/X/^/_ … ESC \ (DCS and
# kin), and two-byte escapes. Matched on decoded text.
_ESCAPES = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"
    r"|\x1b[PX^_][^\x1b]*(?:\x1b\\)?"
    r"|\x1b[@-Z\\-_]"
    r"|\x1b"
)
_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_EXIT_MARK = re.compile(rb"\x1b\]133;D(?:;(-?\d{1,3}))?(?:;[^\x07\x1b]*)?(?:\x07|\x1b\\)")


@dataclass(frozen=True)
class RunOutput:
    """What one run printed, cleaned and cut, and how it ended."""

    text: str
    exit_code: int | None
    done: bool
    seconds: float
    cut: bool
    interrupted: bool = False
    #: The tab closed or its shell ended before the command did.
    closed: bool = False
    #: False when the shell never marked that its line editor took the command
    #: (a zsh with bracketed paste turned off), so its end could not be told.
    confirmed: bool = True
    #: The command left a job running: it was started, and is not known to be finished.
    background: bool = False

    def as_note(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "exit_code": self.exit_code,
            "done": self.done,
            "seconds": self.seconds,
            "cut": self.cut,
            "interrupted": self.interrupted,
            "closed": self.closed,
            "confirmed": self.confirmed,
            "background": self.background,
        }


def _tasks(state: Any) -> dict[asyncio.Task[Any], terminal_run_wake.Run]:
    tasks = getattr(state, "_terminal_run_output_tasks", None)
    if not isinstance(tasks, dict):
        tasks = {}
        state._terminal_run_output_tasks = tasks
    return tasks


def drop(state: Any, slot: Any) -> None:
    """Discard the terminal output of *slot*'s conversation, in every tab that shares
    its session, without stopping the commands."""
    from kiro_crew.dashboard import terminal_run_wake

    # A run still going, or one not reported yet, reads this when it ends.
    terminal_run_wake.discard(state, slot)
    session = terminal_run_wake.session_of(slot)
    for tab in [slot, *(getattr(state, "_slots", None) or {}).values()]:
        if tab is slot or terminal_run_wake.session_of(tab) == session:
            tab._pending_context[:] = [
                entry
                for entry in tab._pending_context
                if entry.get(TERMINAL_RUN_ENTRY_KEY) is not True
            ]


#: Erase to the end of the line (``ESC[K``, ``ESC[0K``): kept as one character so
#: it is applied where the cursor is, not dropped with the other escapes.
_ERASE_EOL = re.compile(r"\x1b\[0?K")
_ERASE = "\ue000"


def _render(line: str) -> str:
    """One output line as the terminal shows it: writes over the cursor, ``\r``
    back to column one, ``\b`` one left, an erase cuts from the cursor on."""
    buf: list[str] = []
    cursor = 0
    for ch in line:
        if ch == "\r":
            cursor = 0
        elif ch == "\b":
            cursor = max(cursor - 1, 0)
        elif ch == _ERASE:
            del buf[cursor:]
        else:
            if cursor < len(buf):
                buf[cursor] = ch
            else:
                buf.append(ch)
            cursor += 1
    return "".join(buf)


def _plain_lines(text: str) -> list[str]:
    """*text* as a terminal would show it, line by line: escapes gone, ``\r``,
    ``\b`` and erase-to-end-of-line applied."""
    text = _ESCAPES.sub("", _ERASE_EOL.sub(_ERASE, text)).replace("\r\n", "\n")
    return [_CONTROLS.sub("", _render(line)).rstrip() for line in text.split("\n")]


#: How many lines a prompt may span (a two-line prompt is common).
_PROMPT_LINES = 4


def prompt_block(before: bytes) -> list[str]:
    """The prompt the command was typed at: the last lines before it, back to a blank one."""
    lines = _plain_lines(before.decode("utf-8", errors="replace"))
    block: list[str] = []
    for line in reversed(lines):
        if block and not line.strip():
            break
        block.insert(0, line)
        if len(block) >= _PROMPT_LINES:
            break
    return [line for line in block if line.strip()]


def _shape(line: str) -> str:
    # A prompt's clock, counter or last exit status changes between prompts.
    return re.sub(r"\d", "0", line.strip())


#: The line editor turns bracketed paste on while it reads a line and off once the
#: line is accepted (bash 5.1+, zsh 5.1+), so the first "off" after the prompt is
#: where the command's own output starts.
_PASTE_ON = PASTE_ON
_PASTE_OFF = PASTE_OFF


def _prompt_after_cut(raw: bytes, prompt: list[str]) -> bool:
    """Whether the line editor's last "on" mark opens a fresh line, so the next
    prompt is drawn after it and the cut there already left it out (bash). When
    the mark ends the prompt's own line (zsh draws the prompt, then the mark),
    the prompt is still in the output and its frame must go."""
    on = raw.rfind(_PASTE_ON)
    if on < 0 or not prompt:
        return False
    before = _ESCAPES.sub("", raw[:on].decode("utf-8", errors="replace")).rstrip(" \t")
    return before.endswith("\n")


def _between_reads(raw: bytes, *, done: bool) -> bytes:
    """*raw* (from the first accepted line on) without the line editor's own reads.

    A multi-line block is accepted one line at a time: between two lines the
    editor turns paste on, redraws the next line, and turns it off again. Each
    such read is dropped, so every line's output stays. When the run is *done*,
    the last "on" with no "off" after it is the next prompt reading: the output
    ends there.
    """
    out = bytearray()
    while True:
        on = raw.find(_PASTE_ON)
        if on < 0:
            out += raw
            return bytes(out)
        off = raw.find(_PASTE_OFF, on)
        if off < 0:
            out += raw[:on] if done else raw
            return bytes(out)
        out += raw[:on]
        raw = raw[off + len(_PASTE_OFF) :]


def run_prompt(raw: bytes, before: list[str] | None) -> list[str]:
    """The prompt the run's command was typed at.

    A fresh tab often takes the command before its first prompt is drawn; then the
    prompt is in *raw*, up to where the line editor started reading (its
    bracketed-paste "on" mark before the "off" one). Otherwise it is *before*.
    """
    off = raw.find(_PASTE_OFF)
    on = raw.rfind(_PASTE_ON, 0, off) if off >= 0 else -1
    return prompt_block(raw[:on]) if on >= 0 else list(before or ())


def _drop_echo(lines: list[str], command: str) -> list[str]:
    """*lines* without the shell's leading echo of *command*.

    Only the first lines are the echo, one per command line in order; the first
    line that is not the next command line ends it, so output that merely looks
    like the command is kept.
    """
    expected = [line.strip() for line in command.splitlines() if line.strip()]
    i = 0
    while i < len(lines) and not lines[i].strip():
        i += 1
    for want in expected:
        if i < len(lines) and lines[i].strip().endswith(want):
            i += 1
        else:
            break
    return lines[i:]


def clean_output(
    raw: bytes,
    *,
    done: bool,
    prompt: list[str] | None = None,
    command: str = "",
    wrapped: bool = False,
    accepted: bool = False,
) -> tuple[str, bool]:
    """(text, cut): *raw* PTY output as plain text, cut to the caps.

    The shell's echo of *command*, and the prompt it is typed at, are dropped from
    the start: the note already carries the command. A fresh tab often takes the
    command before its first prompt is drawn, so that prompt is read from *raw*
    itself (up to where the line editor started reading) when the shell marks it
    with bracketed paste, else *prompt* is the prompt before the run. When the run
    is *done*, the shell's next prompt is dropped from the end: whole trailing
    frames of that prompt (digits ignored). *wrapped*: the tab's scrollback had
    already let the start of the output go, which counts as cut.
    """
    # *accepted*: *raw* already starts after the line editor took the command,
    # whose own mark the scrollback let go.
    off = 0 if accepted else raw.find(_PASTE_OFF)
    if not accepted:
        prompt = run_prompt(raw, prompt)
    frame_left = done
    if off >= 0:
        accepted_raw = raw if accepted else raw[off + len(_PASTE_OFF) :]
        # The cut at the last "on" mark already left a prompt drawn after it out;
        # dropping a frame again would take real output that looks like it.
        frame_left = done and not _prompt_after_cut(accepted_raw, prompt or [])
        raw = _between_reads(accepted_raw, done=done)
        lines = _plain_lines(raw.decode("utf-8", errors="replace"))
    else:
        lines = _drop_echo(_plain_lines(raw.decode("utf-8", errors="replace")), command)
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if frame_left:
        lines = _drop_prompt_frame(lines, prompt or [])
    # Scrubbed before it is cut, so a cut cannot split a secret from the marker
    # (a PEM header) the redactor finds it by.
    from kiro_crew.member_goals import scrub_text

    lines = scrub_text("\n".join(lines)).split("\n") if lines else []
    cut = wrapped or len(lines) > MAX_LINES
    lines = lines[-MAX_LINES:]
    text = "\n".join(lines)
    if len(text) > MAX_CHARS:
        text = text[-MAX_CHARS:]
        text = text.split("\n", 1)[1] if "\n" in text else text
        cut = True
    if cut:
        text = _drop_key_fragment(text)
    return text, cut


#: A line of a key or certificate body (base64, as PEM wraps it), and its footer.
_KEY_BODY = re.compile(r"^[A-Za-z0-9+/=]+$")
_KEY_END = re.compile(r"^-----END [A-Z0-9 ]+-----$")


def _drop_key_fragment(text: str) -> str:
    """*text* without a key body the cut left headless: the leading base64 lines,
    short ones included, that a PEM footer closes. Base64-looking lines no footer
    closes (commit ids) stay."""
    lines = text.split("\n")
    i = 0
    while i < len(lines) and _KEY_BODY.fullmatch(lines[i].strip()):
        i += 1
    if i < len(lines) and _KEY_END.fullmatch(lines[i].strip()):
        return "\n".join(lines[i + 1 :])
    return text


def _drop_prompt_frame(lines: list[str], prompt: list[str]) -> list[str]:
    """*lines* without the shell's next prompt at the end: one frame at most.

    The line the user types on goes when it matches the prompt's (digits ignored),
    and each line above it only while it matches the prompt's line above too. So
    a line of output that looks like the prompt is kept, and a ``cd`` that
    changes the path shown above the typing line leaves that one line.
    """
    frame = [_shape(line) for line in prompt if line.strip()]
    out = list(lines)
    for want in reversed(frame):
        if not out or _shape(out[-1]) != want:
            break
        out.pop()
        while out and not out[-1].strip():
            out.pop()
    return out


def _end_mark(raw: bytes, prompt: list[str] | None = None) -> re.Match[bytes] | None:
    """The mark the shell wrote as the run in *raw* ended, with or without its status.

    Shell integration writes an OSC 133 ``D`` mark as the command ends, right
    before the next prompt. Only the last mark counts, and only when nothing but
    that prompt follows it: a mark inside the command's own output (``cat`` of a
    recording) is not the command's status.
    """
    found = list(_EXIT_MARK.finditer(raw))
    if not found:
        return None
    mark = found[-1]
    rest = raw[mark.end() :]
    rest = rest[: rest.find(_PASTE_ON)] if _PASTE_ON in rest else rest
    after = [ln for ln in _plain_lines(rest.decode("utf-8", errors="replace")) if ln.strip()]
    frame = [line for line in prompt or () if line.strip()]
    # One prompt and nothing else, up to where its line editor starts reading:
    # what a shell writes after its own mark. Its text may differ from the last
    # prompt's (a `cd` changes the path it shows), so only its height is checked.
    return None if len(after) > max(len(frame), 1) else mark


def exit_code(raw: bytes, prompt: list[str] | None = None) -> int | None:
    """The exit code of the run in *raw*, when its shell wrote one (:func:`_end_mark`)."""
    mark = _end_mark(raw, prompt)
    return None if mark is None or mark.group(1) is None else int(mark.group(1))


def _watchable(sess: Any, slot_key: str) -> bool:
    return (
        sess is not None
        and platform_compat.IS_POSIX
        and getattr(sess, "winpty", None) is None
        and not getattr(sess, "remote", False)
        and getattr(sess, "proc", None) is not None
        and getattr(sess, "master_fd", -1) >= 0  # wokeignore:rule=master
        and getattr(sess, "chat_slot", "") == slot_key
        and not getattr(sess, "run_output_claimed", False)
    )


def _taken(sess: Any, start: int) -> bytes:
    """The tab's output from offset *start* to now, as far as it is held."""
    size = max(sess.output_bytes - start, 0)
    return bytes(sess.scrollback[-size:]) if size else b""


def _prompt_again(raw: bytes, prompt: list[str]) -> bool:
    """Whether *raw* (the run's output so far) ends with the prompt the command was
    typed at, drawn again after it, digits ignored."""
    if not prompt:
        return False
    lines = [ln for ln in _plain_lines(raw.decode("utf-8", errors="replace")) if ln.strip()]
    return len(lines) >= 2 and _shape(lines[-1]) == _shape(prompt[-1])


#: One piece of a plain word: a character, a closed quote, or a variable.
_PIECE = (
    r"(?:[^\s;&|<>()`'\"\\$!]|\\[^\n]|'[^'\n]*'|\$(?:\w+|\{\w+\}|[?#@*])"
    r"|\"(?:[^\"\\`$!\n]|\\[^\n]|\$(?:\w+|\{\w+\}|[?#@*]))*\")"
)
_WORD = rf"(?!#){_PIECE}+"
#: A plain command: assignments, a name in plain letters, words, simple redirections.
_PLAIN = re.compile(
    rf"[ \t]*(?:\w+={_PIECE}*[ \t]+)*(?P<name>[\w./+~:@%-]+)"
    rf"(?:[ \t]*(?:\d?>&\d|(?:\d?>>?|&>>?|\d?<)[ \t]*{_WORD})|[ \t]+{_WORD})*[ \t]*"
)
_JOINED_BY = re.compile(r"&&|\|\||;|\|(?!&)")
#: Names a plain command may not have: the shell's reserved words, and what asks by
#: itself, runs other text or takes a command as its words.
_NOT_PLAIN = frozenset(
    "if then elif else fi for while until do done case esac select in function time coproc"
    " foreach end repeat nocorrect noglob - read vared exec source . eval builtin command"
    " trap bind".split()
)


def _is_plain(command: str) -> bool:
    """Whether *command* surely ends at the shell's next prompt, by its text.

    Lines of plain commands joined by ``&&``, ``||``, ``;`` or ``|``. Anything else (a
    loop, a here-document, ``$(...)``, an open quote, ``read``) may make the shell read
    more or ask through its own line editor, which looks just as its prompt does. What
    is not known here is not plain: that costs a missed turn, never an early one.
    """
    lines = [line for line in command.splitlines() if line.strip()]
    for line in lines:
        at = 0
        while True:
            part = _PLAIN.match(line, at)
            if part is None or part["name"].isdigit() or part["name"] in _NOT_PLAIN:
                return False
            if part.end() == len(line):
                break
            joined = _JOINED_BY.match(line, part.end())
            if joined is None:
                return False
            at = joined.end()
    return bool(lines)


def _after_prompt(after: bytes, prompt: list[str]) -> str:
    """What a reader (``x > >(tee log)``) printed after the run's mark, given all that came
    *after* it: that and the next prompt, on whose line it may begin."""
    lines = _plain_lines(after.decode("utf-8", errors="replace"))
    frame = [_shape(line) for line in prompt]
    for i, line in enumerate(lines):
        if frame and _shape(line).startswith(frame[-1]):
            top = i
            for want in reversed(frame[:-1]):
                if top and _shape(lines[top - 1]) == want:
                    top -= 1
            rest = line.strip()[len(frame[-1]) :].strip()
            lines[top : i + 1] = [rest] if rest else []
            return "\n".join(lines).strip("\n")
    # A prompt that changed (a `cd`) is all of it, unless there is more than its height.
    shown = [line for line in lines if line.strip()]
    return "\n".join(shown) if len(shown) > max(len(frame), 1) else ""


def _drawn_prompt(raw: bytes, command: str) -> list[str]:
    """The prompt a fresh tab drew after *command* was sent, just before its echo."""
    first = command.strip().partition("\n")[0]
    lines = _plain_lines(raw.decode("utf-8", errors="replace"))
    # The terminal can echo the command by itself first, with no prompt before it.
    for i, line in enumerate(lines[: 2 * _PROMPT_LINES]):
        if line.endswith(first) and line[: -len(first)].strip():
            above = [ln for ln in lines[:i] if ln != first]
            return prompt_block("\n".join([*above, line[: -len(first)]]).encode())
    return []


def _back_at_prompt(raw: bytes, prompt: list[str], command: str) -> bool:
    """Whether the line the shell's editor reads is *prompt* again, where *command* was
    typed.

    Only at a line that starts or ends with the sign the prompt it was typed at does,
    and only after the shell's own end mark (OSC 133) or for a plain command
    (:func:`_is_plain`). The mark alone is no proof: a recording the command prints can
    hold one, with a question after it.

    shortcut: a question a function or an alias asks in a line that ends in the prompt's
    own sign counts as the prompt; have the shell mark its prompt if that is reported.
    """
    last = _plain_lines(raw.decode("utf-8", errors="replace"))[-1]
    if not prompt or not last:
        return False
    # A block's earlier lines write a mark each, so there it says nothing of the last.
    marked = "\n" not in command.strip() and _end_mark(raw, prompt) is not None
    if not (marked or _is_plain(command)):
        return False
    before, now = _shape(prompt[-1]), _shape(last)
    return (
        now == before
        or (now[-1] == before[-1] and not now[-1].isalnum())
        or (now[0] == before[0] and not now[0].isascii())
    )


async def collect(
    sess: Any,
    *,
    command: str = "",
    wait: float | None = None,
    still_running: Callable[[RunOutput], bool] | None = None,
) -> RunOutput | None:
    """Wait for the run in *sess* to end (or *wait*, default :data:`WAIT_SECONDS`) and
    read what it printed. None when the tab never saw the command.

    zsh takes no readiness barrier, so a fresh tab's command can be typed while
    its startup files still run; its run counts only from the line editor's
    bracketed-paste "off" mark, which says the line was accepted. A shell that
    writes those marks has ended the run once its line editor reads a new line at
    a prompt; one that writes none, once the terminal is in the mode readline reads
    with (:func:`_run_editor_open`), or the same prompt is drawn again (a shell with
    no line editor). The first key typed after the command (an answer or another
    command) ends the read. With
    *still_running* the run's end is waited for all the same, and a run that
    outlasts *wait* is handed to it and watched for :data:`WATCH_SECONDS` more.

    shortcut: a command typed ahead that starts within one poll of the run's end hides
    that end, so the run is delivered when that command ends; latch the shell's return
    to its prompt in the transport if such a delay is ever reported.
    """
    wait = WAIT_SECONDS if wait is None else wait
    loop = asyncio.get_running_loop()
    began = loop.time()
    while sess.run_output_from is None:
        if loop.time() - began > _START_SECONDS or sess.master_fd < 0:  # wokeignore:rule=master
            return None
        await asyncio.sleep(_POLL_SECONDS)
    start = sess.run_output_from
    before = bytes(sess.scrollback[: max(len(sess.scrollback) - (sess.output_bytes - start), 0)])
    # Saved once, from before the command's output, and never looked for again: a later
    # line is the command's to print. A tab whose shell has drawn no prompt yet ends on
    # a fresh line, and its first one is read with the command's echo below.
    prompt = prompt_block(before) if _plain_lines(before.decode("utf-8", "replace"))[-1] else []
    shell = os.path.basename(getattr(sess, "shell", "") or "")
    marked, bash = shell == "zsh", shell == "bash"
    began = loop.time()
    accepted_at = None if marked else began
    seen_child = False
    last_bytes, last_end, last_change = sess.output_bytes, sess.run_end, began
    done = interrupted = closed = maybe_over = False
    status: int | None = None
    end: int | None = None
    poll = _POLL_SECONDS
    to_end = still_running is not None
    told, extended, exited = -1, False, 0.0

    def tell() -> None:
        """Hand over what the run has printed so far, once for each new output."""
        nonlocal told
        read_to = last_bytes if sess.run_output_next is None else sess.run_output_next
        if still_running is None or told == read_to:
            return
        out = _read(
            sess,
            start,
            prompt,
            command,
            seconds=loop.time() - began,
            interrupted=interrupted,
            seen_child=seen_child,
        )
        # A full queue takes it later.
        if still_running(out):
            told = read_to

    def ended(
        shown: tuple[bool, bytes] | None, *, quiet: bool = True, child: bool | None = None
    ) -> bool:
        """Whether the run is over. The one place that decides it, by one of two rules.

        1. This tab's own Bash marked it, which nothing a command prints can do.
        2. Without that, *shown*: whether the shell's editor reads a line, and the
           output it reads it after. Also when the marks stop, as a lost hook leaves it.
           *child*: whether a child was seen before, None where the look is not live.
        """
        nonlocal end, status, interrupted
        if run_marked_end(sess, quiet=quiet):
            end, status = sess.run_end
            interrupted = sess.run_output_next is not None and sess.run_output_next < end
            return True
        if shown is None:
            return False
        reading, raw = shown
        if to_end:
            # After Ctrl-Z the prompt is back and the command is only suspended.
            if sess.run_suspended:
                return False
            # A shell with no line editor (`dash`) shows only its prompt again.
            plain = child is not None and not (bash or marked or sess.run_output_accepted)
            return (reading and _back_at_prompt(raw, prompt, command)) or (
                plain and _is_plain(command) and _prompt_again(raw, prompt)
            )
        # A Bot's own thread gets one line and no later one, so an unsure end counts:
        # an unmarked shell's after a *child* gave the terminal back, too.
        if sess.run_output_accepted:
            return reading
        return bool(child) or b"\x1b]133;D" in raw or _prompt_again(raw, prompt)

    while True:
        now = loop.time()
        if (sess.output_bytes, sess.run_end) != (last_bytes, last_end):
            last_bytes, last_end, last_change = sess.output_bytes, sess.run_end, now
        quiet = now - last_change >= _QUIET_SECONDS
        if ended(None, quiet=quiet):
            done = True
            break
        if not interrupted and getattr(sess, "run_output_next", None) is not None:
            # A line was typed into the tab. If what came before it already shows
            # the command ended (the editor read at a prompt, the prompt drawn
            # again), the user typed at that prompt: the run is done.
            # The read still stops at the typing, so it stays private.
            # The editor's state when the key was typed, not the live one.
            done = ended((sess.run_editor_reading_at_next, sess.run_output_typed_at))
            interrupted = interrupted or not done
            maybe_over = maybe_over or sess.run_editor_reading_at_next
            if done or not to_end:
                break
        if not prompt and sess.run_output_next is None:
            raw = _taken(sess, start)
            if len(raw) == sess.output_bytes - start:  # nothing fell out of it yet
                prompt = _drawn_prompt(raw, command)
        if accepted_at is None and getattr(sess, "run_output_accepted", False):
            accepted_at = now
        front = _shell_in_front(sess) if sess.master_fd >= 0 else None  # wokeignore:rule=master
        if front is None or sess.proc.returncode is not None:
            # The command ended its own shell (`exit`, a signal to an `exec`): it
            # finished, once the reader has taken the last of its output. A closed tab
            # or a reap cut it off, unless the shell was back at its prompt.
            exited = exited or now
            last_look = wait if extended or not to_end else wait + WATCH_SECONDS
            last_look = max(began + last_look, exited + _START_SECONDS)
            if not (sess.killed or sess.reader_task is None or sess.reader_task.done()):
                if now < last_look:  # a slow browser holds the reader up
                    await asyncio.sleep(poll)
                    continue
            if to_end and maybe_over:
                # The shell read a line again before this, so the end may be another
                # command's (an `exit` typed later). What was printed goes with the
                # user's next message, once.
                tell()
                break
            if not to_end:
                done = False
            elif sess.killed:
                done = ended((sess.run_editor_reading_at_close, _taken(sess, start)))
            else:
                status = sess.proc.returncode
                done = status is not None
            closed = not done
            break
        if accepted_at is not None:
            # A shell that marks its line editor has ended the run only once it
            # reads a new line at a prompt: a builtin waiting for input (`read`)
            # holds the foreground too, but draws no prompt.
            # An unmarked shell takes the foreground between two children and for
            # `read` too, so a child seen before says nothing about the end.
            if not front:
                seen_child = True
            elif quiet:
                # A Bot's own thread keeps the shell's own word, as before.
                reading = _run_editor_open(sess) if to_end else sess.run_editor_reading
                if ended((reading, _taken(sess, start)), child=seen_child):
                    done = True
                    break
                if reading:
                    # Perhaps the prompt after all: the user's next message has it all.
                    maybe_over = True
                    tell()
        if now - began >= wait:
            tell()
            if not to_end or extended:
                break
            extended = True
            wait += WATCH_SECONDS
            poll = _SLOW_POLL_SECONDS
        await asyncio.sleep(poll)
    return _read(
        sess,
        start,
        prompt,
        command,
        seconds=loop.time() - began,
        done=done,
        interrupted=interrupted,
        closed=closed,
        seen_child=seen_child,
        status=status if done else None,
        end=end,
    )


def _read(
    sess: Any,
    start: int,
    prompt: list[str],
    command: str,
    *,
    seconds: float,
    done: bool = False,
    interrupted: bool = False,
    closed: bool = False,
    seen_child: bool = False,
    status: int | None = None,
    end: int | None = None,
) -> RunOutput:
    """What the run that began at offset *start* has printed, up to the first key
    typed after its command, or to *end*, where its shell marked its end."""
    marked_end = end is not None
    typed = sess.run_output_next
    raw = _taken(sess, start) if typed is None else sess.run_output_typed_at
    upto = sess.output_bytes if typed is None else typed
    if end is not None and end < upto:
        late = "" if sess.run_background else _after_prompt(raw[-(upto - end) :], prompt)
        raw, upto = sess.run_end_held, end
        if late:
            gap = b"" if raw.endswith(b"\n") else b"\r\n"
            raw, upto = raw + gap + late.encode(), upto + len(gap) + len(late.encode())
    wrapped = upto - start > len(raw)
    # The scrollback may have let go of the mark that says the command was taken
    # (a long first line of a block): what is held is then all after it.
    taken = wrapped and bool(getattr(sess, "run_output_accepted", False))
    text, cut = clean_output(
        raw,
        # A command that exited its shell left no prompt to drop, nor is one before a mark.
        done=done and not interrupted and status is None and not marked_end,
        prompt=prompt,
        command=command,
        wrapped=wrapped,
        accepted=taken,
    )
    # After more was typed, another tool's mark may be another command's, so no code is
    # claimed from it. This tab's own marks are counted.
    code = status if done and marked_end else None
    if done and not interrupted and not marked_end:
        if status is None:
            code = exit_code(raw, run_prompt(raw, prompt))
        else:  # a signal reads as shells report it
            code = status if status >= 0 else 128 - status
    return RunOutput(
        text=text,
        exit_code=code,
        done=done,
        seconds=round(seconds, 1),
        cut=cut,
        interrupted=interrupted,
        closed=closed,
        confirmed=closed or done or bool(getattr(sess, "run_output_accepted", False)) or seen_child,
        background=marked_end and sess.run_background,
    )


def _queue_context(slot: Any, line: str) -> tuple[dict[str, Any] | None, str]:
    """Queue *line* as *slot*'s next-turn context: the seated entry, or the notice
    token saying why it was not.

    Built by the shared builder, so the per-source and credential rules every
    other producer follows apply here too.
    """
    from kiro_crew.dashboard.chat_handlers import (
        _build_pending_context_entry,
        effective_session_key,
    )

    entry, err = _build_pending_context_entry(
        slot, line, TERMINAL_RUN_SOURCE, True, _CONTEXT_MAX_AGE
    )
    if err is not None:
        try:
            code = json.loads(err.text or "{}").get("code", "")
        except (ValueError, AttributeError):
            code = ""
        if code == "context_secret_shaped":
            return None, gn.GATEWAY_NOTICE_TERMINAL_OUTPUT_NOT_QUEUED_SECRET
    if entry is not None:
        # The slot drops it if it is bound to another session before a turn takes it.
        entry["noteSession"] = effective_session_key(slot)
        # Set here alone: the ``source`` label is any caller's to choose.
        entry[TERMINAL_RUN_ENTRY_KEY] = True
    if entry is None or not slot.append_pending_context(entry):
        return None, gn.GATEWAY_NOTICE_TERMINAL_OUTPUT_NOT_QUEUED_FULL
    return entry, ""


#: The row a chat gets when no turn starts for a run's output: its class and English text.
_NOTICES = {
    gn.GATEWAY_NOTICE_TERMINAL_OUTPUT_NOT_QUEUED_FULL: (
        "msg msg-warn",
        gn.GATEWAY_TERMINAL_OUTPUT_NOT_QUEUED_FULL_TEXT,
    ),
    gn.GATEWAY_NOTICE_TERMINAL_OUTPUT_NOT_QUEUED_SECRET: (
        "msg msg-warn",
        gn.GATEWAY_TERMINAL_OUTPUT_NOT_QUEUED_SECRET_TEXT,
    ),
    gn.GATEWAY_NOTICE_TERMINAL_OUTPUT_NOT_READ: (
        "msg msg-warn",
        gn.GATEWAY_TERMINAL_OUTPUT_NOT_READ_TEXT,
    ),
    gn.GATEWAY_NOTICE_TERMINAL_OUTPUT_WAITING: (
        "msg msg-info",
        gn.GATEWAY_TERMINAL_OUTPUT_WAITING_TEXT,
    ),
}


def say(state: Any, slot: Any, token: str) -> None:
    """One notice row in the chat saying what became of its run's output."""
    cls, text = _NOTICES[token]
    try:
        from kiro_crew.dashboard.state import append_and_surface

        append_and_surface(state, slot, "notice", text, cls, meta=gn.gateway_notice_meta(token))
    except Exception:
        logger.debug("terminal run notice for %s not written", slot.key, exc_info=True)


def say_not_read(state: Any, slot_key: str, session_id: str = "") -> None:
    """Tell chat *slot_key* its command's output will not reach the agent.

    Nothing in a Bot's own thread, whose delivery is its ``[User action]`` line, nor
    for a tab whose run a watch already reads.
    """
    from kiro_crew.dashboard.mate_thread_wakes import is_crewmate_thread

    slot = state.get_slot(slot_key)
    sess = (getattr(state, "_terminal_sessions", None) or {}).get(session_id)
    if slot is None or is_crewmate_thread(slot) or getattr(sess, "run_output_claimed", False):
        return
    say(state, slot, gn.GATEWAY_NOTICE_TERMINAL_OUTPUT_NOT_READ)


def _still_open(state: Any, slot: Any, run: terminal_run_wake.Run) -> bool:
    """Whether *slot* still shows the conversation *run* began in: not closed, opened
    again under its key, reset, or bound to another session since."""
    return (
        state.get_slot(slot.key) is slot
        and not getattr(slot, "is_closing", False)
        and not run.dropped
        and terminal_run_wake.session_of(slot) == run.session
    )


async def _watch(
    state: Any,
    slot: Any,
    sess: Any,
    command: str,
    source: str,
    run: terminal_run_wake.Run,
) -> None:
    """Send *slot* what its run printed: one delivery, when the run ends.

    A run that outlasts :data:`WAIT_SECONDS` is first queued as still running, which
    starts no turn; its end takes that note back if no turn has read it. A Bot's own
    thread gets its one line at that wait's end, or at the first key typed.
    """
    from kiro_crew.dashboard import mate_user_actions
    from kiro_crew.dashboard.mate_thread_wakes import is_crewmate_thread
    from kiro_crew.dashboard.mate_welcome import app_is_stopping

    interim: list[dict[str, Any]] = []
    said: set[str] = set()

    def queue(out: RunOutput) -> dict[str, Any] | None:
        line = mate_user_actions.terminal_line(
            mate_user_actions.TERMINAL_RAN,
            source=source,
            reason="",
            command=command,
            output=out.as_note(),
        )
        entry, refused = _queue_context(slot, line)
        logger.info(
            "terminal run output for %s %s: done=%s exit=%s, %d chars",
            slot.key,
            "not queued" if refused else "queued as next-turn context",
            out.done,
            out.exit_code,
            len(out.text),
        )
        if refused and refused not in said:
            said.add(refused)
            say(state, slot, refused)
        return entry

    def take_back() -> None:
        slot._pending_context[:] = [
            entry for entry in slot._pending_context if not any(entry is old for old in interim)
        ]

    def still_running(out: RunOutput) -> bool:
        if not _still_open(state, slot, run):
            return True
        take_back()
        entry = queue(out)
        interim[:] = [] if entry is None else [entry]
        return entry is not None or gn.GATEWAY_NOTICE_TERMINAL_OUTPUT_NOT_QUEUED_FULL not in said

    try:
        bot = is_crewmate_thread(slot)
        out = await collect(sess, command=command, still_running=None if bot else still_running)
        if not _still_open(state, slot, run):
            logger.info("terminal run output for %s dropped: its chat is gone", slot.key)
            return
        if out is not None and not (bot or out.done or out.closed):
            logger.info("terminal run on %s outlasted the watch", slot.key)
            return
        take_back()
        if out is None or bot:
            # None: the tab never took the command, so a Bot gets the plain note.
            mate_user_actions.note_terminal_run(
                state,
                slot.key,
                outcome=mate_user_actions.TERMINAL_RAN,
                source=source,
                reason="",
                command=command,
                output=None if out is None else out.as_note(),
            )
            if not bot:
                say(state, slot, gn.GATEWAY_NOTICE_TERMINAL_OUTPUT_NOT_READ)
            return
        entry = queue(out)
        if entry is None:
            return
        if out.closed:
            # The person closed the tab, or a sweep ended it, under the command. A
            # stopping gateway ends every tab, and what is queued goes with it.
            if not app_is_stopping(state):
                say(state, slot, gn.GATEWAY_NOTICE_TERMINAL_OUTPUT_WAITING)
            return
        run.background = out.background
        terminal_run_wake.schedule(state, slot, entry, run)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("terminal run output for %s failed", slot.key, exc_info=True)


def start(state: Any, slot_key: str, session_id: str, *, command: str, source: str) -> bool:
    """Watch terminal *session_id* for the run *slot_key* reported. Never raises.

    False when the tab cannot be watched (see the module docstring); the caller
    then sends the plain note.
    """
    try:
        registry = getattr(state, "_terminal_sessions", None) or {}
        sess = registry.get(session_id) if isinstance(session_id, str) else None
        if sess is None or not _watchable(sess, slot_key):
            return False
        origin = state.get_slot(slot_key)
        if origin is None:
            return False
        run = sess.run
        if run is None:
            return False
        if run.slot is not origin:
            # A chat closed and opened again under this key did not send the command,
            # so it hears nothing of it.
            return True
        sess.run_output_claimed = True
        task = asyncio.get_running_loop().create_task(
            _watch(state, origin, sess, command, source, run)
        )
        tasks = _tasks(state)
        tasks[task] = run
        task.add_done_callback(tasks.pop)
        return True
    except Exception:
        logger.debug("terminal run output watch for %s not started", slot_key, exc_info=True)
        return False
