"""One terminal session's server-side state, the registry that holds the sessions,
and the ``dashboard.terminal`` config every terminal route gates on.

An owner of :mod:`kiro_crew.dashboard.handlers.terminal`: callers and tests import and
patch these names through that facade, which mirrors a patch into every module of the
family that holds the name.
"""

from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from kiro_crew.config.loader import (  # noqa: F401 - read_config_text: served by the terminal facade
    config_local_path,
    config_path,
    read_config_text,
    read_merged_config_files,
)

try:
    import termios
except ImportError:  # pragma: no cover - Windows has none
    termios = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from aiohttp import web

    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.dashboard.terminal_run_wake import Run


# Global ceiling across ALL chats' terminal tabs. The dashboard sets no count
# cap of its own, so this is the only one. Override via config.json
# dashboard.terminal.max_sessions.
_MAX_SESSIONS = 12
# Error code for an open or create refused at that ceiling.
_TERMINAL_MAX_SESSIONS = "terminal_max_sessions"


# Bound on a ``{session_id}`` URL path param, applied by BOTH routes that read
# one. Named rather than repeated because the two call sites drifted while the
# bound was a bare literal: WS-open enforced it and DELETE did not.
_MAX_SESSION_ID_LEN = 64


def _sel():
    import kiro_crew.dashboard.handlers as _pkg  # circular import: __init__ imports terminal

    return _pkg.sel()


class _ConptyBackend(Protocol):
    """Structural type for the Windows ConPTY backend (:class:`kiro_crew.conpty.WindowsPty`).

    Declared as a Protocol rather than importing WindowsPty so this module stays
    importable on POSIX, where ``conpty`` pulls in Windows-only bindings. Typing
    the field as bare ``object`` made every ``sess.winpty.<method>()`` call an
    ``attr-defined`` error and pushed callers toward scattered ``type: ignore``
    comments; the Protocol keeps the call sites checked instead.
    """

    @property
    def pid(self) -> int: ...

    def read(self, size: int = 4096) -> bytes: ...

    def write(self, data: bytes) -> int: ...

    def resize(self, cols: int, rows: int) -> None: ...

    def isalive(self) -> bool: ...

    def exitstatus(self) -> int | None: ...

    def terminate(self, force: bool = True) -> None: ...


@dataclass
class _TerminalSession:
    """Server-side state for one PTY session."""

    session_id: str
    master_fd: int  # wokeignore:rule=master
    proc: "asyncio.subprocess.Process | None" = None
    winpty: _ConptyBackend | None = None  # WindowsPty (ConPTY) backend on Windows
    cols: int = 80
    rows: int = 24
    created_at: float = field(default_factory=time.monotonic)
    last_ws_disconnect: float | None = None  # set when WS drops, cleared on reconnect
    ws: web.WebSocketResponse | None = None
    reader_task: asyncio.Task | None = None
    scrollback: bytearray = field(default_factory=bytearray)
    last_title: str | None = None  # last title pushed to the client (dedup)
    last_cwd: str | None = None  # last cwd pushed to the client (dedup)
    # Absolute path of the shell this PTY actually launched, as _resolve_shell
    # pinned it. Reported to the client in the `ready` frame: the client mints
    # session ids and opens the socket without ever asking what got spawned, so
    # a caller that needs to know which shell will interpret the bytes it is
    # about to write (Run-in-terminal, which honors a code fence's language)
    # has no other way to find out. Reporting is deliberately one-way -- the
    # client is never given a say in WHICH shell is spawned.
    shell: str = ""
    # name -> absolute path for the shells a code fence can name, as resolved on
    # this host. Reported alongside `shell` so a caller handing a snippet to a
    # different shell can name an absolute path instead of a bare name a
    # project-local PATH entry could hijack.
    fence_shells: dict[str, str] = field(default_factory=dict)
    # (monotonic_ts, cwd) memo for the path-completion route. The title poller's
    # ``last_cwd`` is up to a second stale, which is long enough for a user to
    # `cd` and immediately request completions against the OLD directory — so
    # completion probes the shell itself and memoizes here instead (see
    # _session_cwd_cached). Cleared as soon as the client submits a line, since
    # that line may be the `cd` the memo would otherwise hide.
    cwd_probe: tuple[float, str | None] | None = None
    # Whether the title/cwd poller still has anything to recompute. A shell
    # cannot change directory, or start or finish a command, without writing to
    # the PTY — so a session that has produced no output since the last probe
    # cannot have gone stale, and probing it again would spend a process
    # introspection call (a forked `lsof` where nothing cheaper answers) to
    # re-derive a label it already has. Set on PTY output, on a submitted line,
    # and on (re)connect, where the dedup markers are cleared and both frames
    # must be pushed again.
    frames_dirty: bool = True
    # A WebSocket upgrade completes before startup has yielded the terminal back
    # to a freshly spawned login shell. Run-in-terminal callers must not release
    # queued commands until this barrier has been crossed.
    shell_ready: bool = False
    # Bash inherits a PROMPT_COMMAND that emits this randomized OSC marker once,
    # after its login profiles return. ``ready_probe`` retains the small suffix
    # needed when the marker straddles two PTY reads; the marker itself is still
    # forwarded.
    ready_marker: bytes | None = None
    ready_probe: bytearray = field(default_factory=bytearray)
    #: This tab's own Bash marks each command's end (``terminal_bash_prompt``): the token
    #: it says its id with ("" for another shell), the id, once said, and the start of a
    #: mark held back until the next read.
    end_mark_token: str = ""
    end_mark_id: str = ""
    end_mark_held: bytes = b""
    # True for a shell in a remote Session Environment workspace (the provider
    # CLI's login shell). This gateway cannot see that shell's directory or
    # files, so path and command completion answer nothing for it.
    remote: bool = False
    # The chat a LOCAL shell was opened for (its ``slot`` query), else "". Binding
    # that chat to a session environment retires the shell, so input typed into
    # it cannot keep reaching the gateway after the chat moved.
    chat_slot: str = ""
    # Run in terminal opens a fresh tab and types one command into it. The PTY
    # output offset at the first submitted line marks where that command's output
    # starts, ``run_output_next`` the offset at the next submitted line (where it
    # must end), and ``run_output_claimed`` that a watch already reads it
    # (``dashboard.terminal_run_output``).
    run_output_from: int | None = None
    #: The run's record for a Stop and a reset, from the tab's opening for a chat.
    run: Run | None = None
    run_output_next: int | None = None
    #: What the command had printed by then, as the scrollback held it: output after
    #: the typing would push it out before the run ends.
    run_output_typed_at: bytes = b""
    run_output_claimed: bool = False
    # Whether the line editor has taken that command: its bracketed-paste "off"
    # mark was seen in the output after it, checked as each read is recorded so
    # a fast command's output cannot push the mark out of the scrollback first.
    # ``run_editor_reading``: its last mark since is "on", a prompt reading a new
    # line. ``run_accept_probe`` keeps the bytes a mark split across two reads needs.
    run_output_accepted: bool = False
    #: Whether any line has ended since the command was sent (its echo does), so an
    #: unmarked shell took it. Kept here for the same reason.
    run_line_ended: bool = False
    run_editor_reading: bool = False
    #: Whether the shell read at its prompt when ``run_output_next`` was recorded.
    run_editor_reading_at_next: bool = False
    #: Ctrl-Z was typed after the command, or its end mark says it was stopped: a prompt
    #: then may leave it suspended.
    run_suspended: bool = False
    run_accept_probe: bytes = b""
    #: How many lines the run was sent as, and how many end marks came for them. No mark
    #: counts for it (any more) when it is 0: its text, typing or a stop says so.
    run_lines: int = 0
    run_marks: int = 0
    #: The last of those: the output offset it came at, the exit status, if known, and the
    #: output held up to it (a scrollback's worth and one read). None again once the run
    #: is read.
    run_end: tuple[int, int | None, bytes] | None = None
    #: Whether the line editor has taken a line since the last end mark, and how many
    #: since the command was sent (a program's own paste marks, vim's, count too).
    run_took_line: bool = False
    run_lines_taken: int = 0
    #: The gateway ended this shell (a closed tab, a sweep): it did not exit itself.
    killed: bool = False
    #: Whether the shell read at its prompt when the gateway ended it.
    run_editor_reading_at_close: bool = False
    # Serializes concurrent WS writes (reader loop + title poller + pong);
    # aiohttp's WebSocket writer is not safe for concurrent sends.
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # The sole PTY reader races its transport child against this event. Takeover
    # signals it at publication, releasing the reader even when the displaced
    # socket is blocked on its old send lock or inside flow control.
    output_send_cancel: asyncio.Event | None = None
    # The reader records and sends what it has read, and reads no more until that is
    # done: more may wait in the PTY. ``output_done_at`` is the loop time it last was.
    output_busy: bool = False
    output_done_at: float = 0.0
    # Counts PTY output bytes over the session lifetime. Reconnect uses it to
    # catch output produced while replay awaits the candidate socket.
    output_bytes: int = 0
    # Linearizes output recording and owner publication. Socket sends never hold
    # this lock except the bounded final ready frame, so a slow client cannot
    # normally stop the PTY reader from recording bytes for reconnect replay.
    output_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Serializes reconnect candidates without coupling takeover to the current
    # owner's socket writes or an in-flight PTY write.
    replace_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Serializes client-to-PTY input and resize across handlers. A displaced
    # handler may keep draining its socket after reconnect, so each operation
    # must confirm ownership while holding this lock. It also keeps a frame
    # contiguous when ``_write_all`` needs several ``os.write`` calls.
    write_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def shell_in_front(sess: _TerminalSession) -> bool | None:
    """Whether the shell holds a POSIX terminal's foreground; None when it cannot be read."""
    try:
        fg = os.tcgetpgrp(sess.master_fd)  # wokeignore:rule=master
    except (AttributeError, OSError):  # Windows has no tcgetpgrp
        return None
    return sess.proc is not None and fg == sess.proc.pid


def line_editor_reading(sess: _TerminalSession) -> bool:
    """Whether the tab's own shell reads a line in its editor, by the terminal's mode.

    The mode is the live terminal's, so nothing a command prints can fake it. A line
    editor turns line mode and echo off, and bash's readline CR-to-NL too. A running
    command, ``read`` and ``read -n`` keep at least one of them on, whatever they print.
    A ``read -e`` opens readline too; the caller tells it apart.
    """
    if termios is None or shell_in_front(sess) is not True:
        return False
    try:
        mode = termios.tcgetattr(sess.master_fd)  # wokeignore:rule=master
    except (termios.error, OSError, ValueError):
        return False
    if mode[3] & (termios.ICANON | termios.ECHO):
        return False
    return os.path.basename(sess.shell) == "zsh" or not mode[0] & termios.ICRNL


def run_part_done(sess: _TerminalSession) -> bool:
    """Whether this tab's own end marks came for some lines of the run, but not for all:
    also once typing has ended their count."""
    return 0 < sess.run_marks != sess.run_lines


def run_editor_open(sess: _TerminalSession) -> bool:
    """Whether the tab's shell took the command and reads a line again now.

    A shell that writes bracketed-paste marks says so with them, too: a command it has
    not taken yet waits at a prompt that is reading. Not known part way through a block
    while a slow browser holds the reader up: those marks may be of the prompt between
    two of its lines.
    """
    if sess.output_busy and run_part_done(sess):
        return False
    said = sess.run_editor_reading if sess.run_output_accepted else sess.run_line_ended
    return said and line_editor_reading(sess)


#: The line editor's bracketed-paste "off" mark (bash 5.1+, zsh 5.1+): written once
#: the submitted line is accepted, so the command starts after it.
PASTE_OFF = b"\x1b[?2004l"
#: Its "on" mark, written as it starts reading a line at a prompt.
PASTE_ON = b"\x1b[?2004h"


def _get_registry(request: web.Request) -> dict[str, _TerminalSession | None]:
    state: DashboardState = request.app["state"]
    return state._terminal_sessions


def _get_close_requests(request: web.Request) -> set[str]:
    """Ids a DELETE answered while their reservation was still opening.

    The opener that holds the reservation ends that shell once it is published,
    and drops the id however its open ends."""
    state: DashboardState = request.app["state"]
    return state._terminal_close_requested


def _get_config(request: web.Request) -> dict:
    """The ``dashboard.terminal`` object for a route handler; see ``_read_terminal_config``."""
    return _read_terminal_config()


def _read_terminal_config() -> dict:
    """The ``dashboard.terminal`` object, or ``{}`` for anything malformed.

    Every level is type-checked rather than chained, and the read fails CLOSED to
    the default. config.json is hand-edited, so a non-object at any level --
    ``"dashboard": false``, a number, a string, a list, or a document that is not
    an object at all -- would make a chained ``.get`` raise ``AttributeError``,
    which is NOT in the caught set below. That surfaced as an HTTP 500 on every
    terminal route, including the per-keystroke completion one, from a single typo.

    Returning the empty default (rather than propagating) is the convention the
    nested reads already follow: a malformed value means "nothing configured",
    which is also what an absent key means.
    """
    # config.local.json is an overlay whose keys win, as the loader merges it.
    data = read_merged_config_files(config_path(), config_local_path())
    dashboard = data.get("dashboard")
    if not isinstance(dashboard, dict):
        return {}
    cfg = dashboard.get("terminal")
    return cfg if isinstance(cfg, dict) else {}


def _is_enabled(request: web.Request) -> bool:
    """Terminal panel is enabled by default. Disable via config.json:
    {"dashboard": {"terminal": {"enabled": false}}}
    Cached for 30s to avoid disk I/O per request; a config file that is there but
    cannot be read keeps the last answer, uncached, unless the readable one says off.
    """
    # The policy is read every call: a refusal installed inside the cache window binds now.
    if _policy_refuses_terminal():
        return False
    now = time.monotonic()
    if now - _enabled_cache[1] < 30:
        return _enabled_cache[0]
    result = _terminal_enabled(_get_config(request))
    for path in (config_path(), config_local_path()):
        try:
            read_merged_config_files(path, strict=True)
        except OSError:
            # There but unreadable now (another program holding it open, on Windows),
            # the file says nothing: keep the last answer unless what was read says off.
            return result and _enabled_cache[0]
        except (ValueError, RecursionError):
            pass  # malformed reads as unset, as the read above took it
    _enabled_cache[0] = result
    _enabled_cache[1] = now
    return result


def _terminal_enabled(cfg: dict) -> bool:
    """Whether a ``dashboard.terminal`` object leaves the panel on (the default).

    A security policy whose ``boot.allow_terminal`` is stated and not a JSON
    ``true`` turns it off whatever the config says.
    """
    if _policy_refuses_terminal():
        return False
    return bool(cfg.get("enabled", True))


def _policy_refuses_terminal() -> bool:
    """Whether the active security policy refuses the dashboard terminal.

    A policy that leaves ``allow_terminal`` out has no opinion (``None``). A
    lookup that fails reads as a refusal: this gate fails closed.
    """
    # Deferred import: this package never imports the platform package at module load.
    from kiro_crew.platform.context import current_context, safe_context_call

    def _read() -> bool:
        boot = getattr(current_context().governance, "boot", None)
        return boot is not None and boot.allow_terminal is False

    return safe_context_call(
        _read, fallback=True, log_message="security policy read failed; terminal refused"
    )


_enabled_cache: list = [True, 0.0]  # [value, timestamp]


def _completion_cfg(request: web.Request) -> dict:
    """The ``dashboard.terminal.completion`` object, or ``{}``.

    Type-checked at BOTH levels because config.json is hand-edited: `"terminal":
    false` would make `.get("completion")` raise on a boolean and `"completion":
    false` would make the next `.get` raise — each an HTTP 500 from a typo on a
    per-keystroke route. A non-object at either level means "nothing configured",
    which is also the default.

    Deliberately NOT memoised in ``_enabled_cache``: that slot belongs to
    ``_is_enabled``, and a second flag sharing it would cross-contaminate the two.
    Callers pay the executor-offloaded read the command tier already paid.
    """
    cfg = _get_config(request)
    if not isinstance(cfg, dict):
        return {}
    inner = cfg.get("completion")
    return inner if isinstance(inner, dict) else {}


def _completion_disabled(completion_cfg: dict) -> bool:
    """True only for a literal ``enabled: false``.

    Any other value — a JSON string, a number, null, or an absent key — degrades
    to the default (enabled). ``bool("false") is True``, so coercing would turn a
    hand-edited string into the opposite of what it reads like.
    """
    return completion_cfg.get("enabled", True) is False
