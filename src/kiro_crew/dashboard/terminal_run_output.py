"""What a Run in terminal printed, sent back to the chat the command came from.

``crew-mode.md``, "The user's answer reaches the Bot". Run in terminal (a Bot's
shell block, a run-it-yourself card, or a ``!`` command typed in the message box)
opens a NEW dock terminal tab and types the confirmed command into it. When the
host reports the run (``POST /api/chat/slots/{slot}/terminal-run`` with the tab's
``session_id``), :func:`start` watches that one tab:

* **From the command on.** The tab records the output offset at its first
  submitted line (``_TerminalSession.run_output_from``), which in a fresh tab is
  the command itself; nothing the shell printed before it is read.
* **Until it ends.** The run has ended when the shell holds the terminal's
  foreground again (``tcgetpgrp`` is the shell's own group) and the output has
  been quiet for a moment, or the shell exited. After :data:`WAIT_SECONDS` it is
  reported as still running, with the output so far.
* **What is sent.** Escape sequences, the shell's echo of the command and its
  prompts are dropped, the last :data:`MAX_LINES`
  lines and :data:`MAX_CHARS` characters are kept, and the exit code is the one
  the shell reported through an OSC 133 ``D`` mark, else none. The note scrubs
  and fences it (``mate_user_actions.terminal_line``).
* **Where it goes.** A Bot's own thread gets it as its ``[User action]`` line,
  held until the thread is idle, instead of the plain "ran" line. Any other chat
  gets it as pending context at once: a turn drains that queue when it starts,
  so the note rides the next turn (a queued follow-up included) and starts none.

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
from dataclasses import dataclass
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.dashboard.handlers.terminal_session import PASTE_OFF, PASTE_ON

logger = logging.getLogger(__name__)

#: How long a run is waited for before it is reported as still running.
WAIT_SECONDS = 120.0
#: How much output one note keeps: the last lines, then the last characters.
MAX_LINES = 200
MAX_CHARS = 16 * 1024
#: How long the host's report may arrive before the tab has seen the command.
_START_SECONDS = 5.0
#: How often the tab is looked at, and how long its output must be still to count
#: as ended once the shell holds the foreground again.
_POLL_SECONDS = 0.2
_QUIET_SECONDS = 0.4
_CONTEXT_SOURCE = "terminal-run"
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
_OSC_END = b"\x1b]133;D"
_EXIT_MARK = re.compile(rb"\x1b\]133;D;(-?\d{1,3})(?:;[^\x07\x1b]*)?(?:\x07|\x1b\\)")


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
        }


def _tasks(state: Any) -> set[asyncio.Task[Any]]:
    tasks = getattr(state, "_terminal_run_output_tasks", None)
    if not isinstance(tasks, set):
        tasks = set()
        state._terminal_run_output_tasks = tasks
    return tasks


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


def exit_code(raw: bytes, prompt: list[str] | None = None) -> int | None:
    """The exit code of the run in *raw*, when its shell wrote one.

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
    if len(after) > max(len(frame), 1):
        return None
    return int(mark.group(1))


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


def _shell_in_front(sess: Any) -> bool | None:
    """Whether the shell holds the terminal's foreground; None once it cannot be read."""
    try:
        fg = os.tcgetpgrp(sess.master_fd)  # wokeignore:rule=master
    except OSError:
        return None
    return fg == sess.proc.pid


def _taken(sess: Any, start: int, end: int | None = None) -> bytes:
    """The tab's output from offset *start* to *end* (default: now), as far as it is held."""
    held = bytes(sess.scrollback)
    total = sess.output_bytes
    size = max(total - start, 0)
    chunk = held[-size:] if size else b""
    if end is not None and end < total:
        chunk = chunk[: max(len(chunk) - (total - end), 0)]
    return chunk


def _prompt_again(raw: bytes, prompt: list[str]) -> bool:
    """Whether *raw* (the run's output so far) ends with the prompt the command was
    typed at, drawn again after it, digits ignored."""
    if not prompt:
        return False
    lines = [ln for ln in _plain_lines(raw.decode("utf-8", errors="replace")) if ln.strip()]
    return len(lines) >= 2 and _shape(lines[-1]) == _shape(prompt[-1])


async def collect(sess: Any, *, command: str = "", wait: float | None = None) -> RunOutput | None:
    """Wait for the run in *sess* to end (or *wait*, default :data:`WAIT_SECONDS`) and
    read what it printed. None when the tab never saw the command.

    zsh takes no readiness barrier, so a fresh tab's command can be typed while
    its startup files still run; its run counts only from the line editor's
    bracketed-paste "off" mark, which says the line was accepted. A shell that
    writes those marks has ended the run once its line editor reads a new line at
    a prompt; one that writes none, once it holds the foreground again and the
    output is quiet. Any later line submitted to the tab (another command, or an
    answer the command asked for) ends the read there, reported as cut short.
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
    prompt = prompt_block(before)
    marked = os.path.basename(getattr(sess, "shell", "") or "") == "zsh"
    began = loop.time()
    accepted_at = None if marked else began
    seen_child = False
    last_bytes, last_change = sess.output_bytes, began
    done = interrupted = closed = False
    while True:
        now = loop.time()
        if getattr(sess, "run_output_next", None) is not None:
            # A line was typed into the tab. If what came before it already shows
            # the command ended (the editor read at a prompt, an end mark, the
            # prompt drawn again), the user typed at that prompt: the run is done.
            # The read still stops at the typing, so it stays private.
            before_typing = _taken(sess, start, sess.run_output_next)
            done = (
                # The editor's state when the key was typed, not the live one.
                getattr(sess, "run_editor_reading_at_next", False)
                if getattr(sess, "run_output_accepted", False)
                else _OSC_END in before_typing or _prompt_again(before_typing, prompt)
            )
            interrupted = not done
            break
        if sess.output_bytes != last_bytes:
            last_bytes, last_change = sess.output_bytes, now
        if accepted_at is None and getattr(sess, "run_output_accepted", False):
            accepted_at = now
        front = _shell_in_front(sess) if sess.master_fd >= 0 else None  # wokeignore:rule=master
        if front is None or sess.proc.returncode is not None:
            # The tab closed or its shell ended (a closed tab, a reap): the command
            # was cut off, not finished.
            closed = True
            break
        if accepted_at is not None:
            # A shell that marks its line editor has ended the run only once it
            # reads a new line at a prompt: a builtin waiting for input (`read`)
            # holds the foreground too, but draws no prompt.
            # One that writes no marks has ended it once a command it started
            # gave the terminal back, it wrote an OSC 133 end mark, or it drew its
            # prompt again (a child too quick for a poll to see). A builtin
            # waiting for input does none of these, so that run waits to the
            # deadline.
            back = (
                getattr(sess, "run_editor_reading", False)
                if getattr(sess, "run_output_accepted", False)
                else seen_child
                or _OSC_END in _taken(sess, start)
                or _prompt_again(_taken(sess, start), prompt)
            )
            if not front:
                seen_child = True
            elif back and now - last_change >= _QUIET_SECONDS:
                done = True
                break
        if now - began >= wait:
            break
        await asyncio.sleep(_POLL_SECONDS)
    end = sess.run_output_next if getattr(sess, "run_output_next", None) is not None else None
    raw = _taken(sess, start, end)
    wrapped = (end if end is not None else sess.output_bytes) - start > len(sess.scrollback)
    # The scrollback may have let go of the mark that says the command was taken
    # (a long first line of a block): what is held is then all after it.
    taken = wrapped and bool(getattr(sess, "run_output_accepted", False))
    text, cut = clean_output(
        raw, done=done, prompt=prompt, command=command, wrapped=wrapped, accepted=taken
    )
    return RunOutput(
        text=text,
        exit_code=exit_code(raw, run_prompt(raw, prompt)) if done else None,
        done=done,
        seconds=round(loop.time() - began, 1),
        cut=cut,
        interrupted=interrupted,
        closed=closed,
        confirmed=closed or done or bool(getattr(sess, "run_output_accepted", False)) or seen_child,
    )


def _queue_context(slot: Any, line: str) -> str:
    """Queue *line* as *slot*'s next-turn context: "" when seated, else why not.

    Built by the shared builder, so the per-source and credential rules every
    other producer follows apply here too.
    """
    from kiro_crew.dashboard.chat_handlers import _build_pending_context_entry

    entry, err = _build_pending_context_entry(slot, line, _CONTEXT_SOURCE, True, _CONTEXT_MAX_AGE)
    if err is not None or entry is None:
        code = ""
        try:
            code = json.loads(err.text or "{}").get("code", "") if err is not None else ""
        except (ValueError, AttributeError):
            pass
        return "secret" if code == "context_secret_shaped" else "full"
    return "" if slot.append_pending_context(entry) else "full"


def _say_not_queued(state: Any, slot: Any, why: str) -> None:
    """One notice row in the chat saying its run's output did not reach the agent."""
    from kiro_crew.dashboard import gateway_notice as gn

    token, text = (
        (
            gn.GATEWAY_NOTICE_TERMINAL_OUTPUT_NOT_QUEUED_FULL,
            gn.GATEWAY_TERMINAL_OUTPUT_NOT_QUEUED_FULL_TEXT,
        )
        if why == "full"
        else (
            gn.GATEWAY_NOTICE_TERMINAL_OUTPUT_NOT_QUEUED_SECRET,
            gn.GATEWAY_TERMINAL_OUTPUT_NOT_QUEUED_SECRET_TEXT,
        )
    )
    try:
        from kiro_crew.dashboard.state import append_and_surface

        append_and_surface(
            state, slot, "notice", text, "msg msg-warn", meta=gn.gateway_notice_meta(token)
        )
    except Exception:
        logger.debug("terminal run notice for %s not written", slot.key, exc_info=True)


def _same_chat(state: Any, slot_key: str, origin: Any) -> bool:
    """Whether *slot_key* still names the chat the run came from: a chat closed
    and opened again under the same key during the wait is another conversation."""
    slot = state.get_slot(slot_key)
    return (
        slot is not None
        and (origin is None or slot is origin)
        and not getattr(slot, "is_closing", False)
    )


async def _deliver(
    state: Any, slot_key: str, command: str, source: str, out: RunOutput, origin: Any = None
) -> bool:
    from kiro_crew.dashboard import mate_user_actions
    from kiro_crew.dashboard.mate_thread_wakes import is_crewmate_thread

    if not _same_chat(state, slot_key, origin):
        logger.info("terminal run output for %s dropped: the chat closed during the run", slot_key)
        return False
    slot = state.get_slot(slot_key)
    if is_crewmate_thread(slot):
        return mate_user_actions.note_terminal_run(
            state,
            slot_key,
            outcome=mate_user_actions.TERMINAL_RAN,
            source=source,
            reason="",
            command=command,
            output=out.as_note(),
        )
    line = mate_user_actions.terminal_line(
        mate_user_actions.TERMINAL_RAN,
        source=source,
        reason="",
        command=command,
        output=out.as_note(),
    )
    why = _queue_context(slot, line)
    logger.info(
        "terminal run output for %s %s: done=%s exit=%s, %d chars",
        slot_key,
        "queued as next-turn context" if not why else f"not queued ({why})",
        out.done,
        out.exit_code,
        len(out.text),
    )
    if why:
        _say_not_queued(state, slot, why)
    return not why


async def _watch(
    state: Any, slot_key: str, sess: Any, command: str, source: str, origin: Any = None
) -> None:
    from kiro_crew.dashboard import mate_user_actions

    try:
        out = await collect(sess, command=command)
        if out is None:
            if not _same_chat(state, slot_key, origin):
                return
            # The tab never took the command: the plain note, as before.
            mate_user_actions.note_terminal_run(
                state,
                slot_key,
                outcome=mate_user_actions.TERMINAL_RAN,
                source=source,
                reason="",
                command=command,
            )
            return
        await _deliver(state, slot_key, command, source, out, origin)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("terminal run output for %s failed", slot_key, exc_info=True)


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
        sess.run_output_claimed = True
        task = asyncio.get_running_loop().create_task(
            _watch(state, slot_key, sess, command, source, origin)
        )
        tasks = _tasks(state)
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return True
    except Exception:
        logger.debug("terminal run output watch for %s not started", slot_key, exc_info=True)
        return False
