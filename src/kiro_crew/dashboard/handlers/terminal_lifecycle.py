"""The life of a terminal session's shell child: whether it is alive, how it exited, the
failure notice a shell that died at once raises, and tearing a session down -- on a
delete, on reader EOF, when the orphan reaper finds no socket for too long, or when
``dashboard.terminal.enabled`` is switched off.

An owner of :mod:`kiro_crew.dashboard.handlers.terminal`: callers and tests import and
patch these names through that facade, which mirrors a patch into every module of the
family that holds the name.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import signal
import time
from typing import TYPE_CHECKING, Any

from kiro_crew import platform_compat
from kiro_crew.dashboard.handlers.terminal_session import (
    _enabled_cache,
    _policy_refuses_terminal,
    _read_terminal_config,
    _sel,
    _terminal_enabled,
    run_editor_open,
)
from kiro_crew.dashboard.handlers.terminal_transport import (
    _close_terminal_ws_bounded,
    _send_owner_control_frame,
)
from kiro_crew.executors import maintenance_executor, subprocess_executor
from kiro_crew.notifications.bus import NotificationPayload

if TYPE_CHECKING:
    from aiohttp import web

    from kiro_crew.dashboard.handlers.terminal_session import _TerminalSession
    from kiro_crew.notifications.bus import NotificationBus

# The facade's logger, so a log filter or capture keyed on the terminal handler's
# name sees this module's records too.
logger = logging.getLogger("kiro_crew.dashboard.handlers.terminal")


# How long a shell may run with no browser attached before the sweep ends it and
# every process it started. Long enough for a laptop that sleeps overnight to
# reattach to a remote gateway; ``dashboard.terminal.orphan_timeout_s`` overrides it.
_ORPHAN_TIMEOUT_S = 12 * 60 * 60

# A configured timeout below this is raised to it, so a typo cannot end a shell
# during an ordinary reload, which reattaches within seconds.
_ORPHAN_TIMEOUT_MIN_S = 60

# How often the sweep looks at the registry.
_ORPHAN_SWEEP_INTERVAL_S = 60


# A submitted close retains ownership of its descriptor after this wait ends.
# Repeated handler cancellation must not restart the deadline or cancel it.
_TERMINAL_FD_CLOSE_TIMEOUT_S = 5.0


# Private-use WebSocket close code: the shell is gone, so clients must close the
# tab instead of treating the close as a transient drop and redialing.
_TERMINAL_WS_CLOSE_SHELL_EXITED = 4001


# Ceiling on the wait for the child to be reaped after reader EOF. Set by
# ConPTY, which took 3.08s to report a clean ``cmd.exe`` exit dead on
# windows-latest; POSIX resolves in well under 20ms, so there the bound only
# matters for a child that never goes.
_CHILD_REAP_TIMEOUT_S = 10.0


# ConPTY has no child watcher, so its liveness is polled at this interval.
_CONPTY_STATUS_POLL_S = 0.05


def _sess_alive(sess: "_TerminalSession") -> bool:
    """Whether the session's child process is still running (either backend)."""
    if sess.winpty is not None:
        try:
            return bool(sess.winpty.isalive())
        except Exception:
            return False
    if sess.proc is not None:
        return sess.proc.returncode is None
    return False


def _sess_pid(sess: "_TerminalSession") -> int | None:
    """PID of the session's child process (either backend), or None."""
    if sess.winpty is not None:
        return sess.winpty.pid
    return sess.proc.pid if sess.proc is not None else None


async def _child_exit_status(sess: _TerminalSession) -> int | None:
    """Wait, bounded, for the session's child to go; return its exit status.

    ``None`` when the status is unavailable: the child outlived
    ``_CHILD_REAP_TIMEOUT_S``, or the binding could not report one. Callers
    tell a child still running from an unavailable code with ``_sess_alive``.
    """
    wp = sess.winpty
    if wp is not None:
        # Poll the non-blocking ``isalive()`` rather than pywinpty's ``wait()``,
        # whose executor thread cannot be cancelled at the deadline.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _CHILD_REAP_TIMEOUT_S
        while wp.isalive():
            if loop.time() >= deadline:
                return None
            await asyncio.sleep(_CONPTY_STATUS_POLL_S)
        return wp.exitstatus()
    proc = sess.proc
    if proc is None:
        return None
    if proc.returncode is None:
        try:
            await asyncio.wait_for(proc.wait(), timeout=_CHILD_REAP_TIMEOUT_S)
        except asyncio.TimeoutError:
            return None
    return proc.returncode


def _shell_failure_note(status: int) -> tuple[str, str, dict[str, Any]]:
    """Title, body and dashboard copy of the bell note for a shell that exited non-zero.

    The title is fixed; the body says how the shell ended, and asyncio reports
    a death by signal as a negative code, so that case names the signal
    instead. The copy names the same words in the dashboard's language. The note carries
    nothing about the session itself -- no id, shell path or directory --
    because the notification feed reaches every dashboard session, including
    ones that are not the terminal's owner.
    """
    if status < 0:
        try:
            name = signal.Signals(-status).name
        except ValueError:
            body = f"The shell was killed by signal {-status}."
            copy = {"id": "terminal_exited_signal_number", "params": {"signal": -status}}
        else:
            body = f"The shell was killed by {name}."
            copy = {"id": "terminal_exited_signal", "params": {"signal": name}}
    else:
        body = f"The shell exited with code {status}."
        copy = {"id": "terminal_exited_code", "params": {"code": status}}
    return "Terminal exited abnormally", body, copy


def _notify_shell_failed(bus: NotificationBus, sess: _TerminalSession, status: int) -> None:
    """Push one bell-feed note for a shell that exited with a non-zero code.

    The tab closes with the shell, so this note is the only place the code is
    left to read. One ``group_key`` for all sessions, so a shell dying in a
    loop stacks. Best-effort: a refusing bus is logged and the reap goes on.
    """
    title, body, copy = _shell_failure_note(status)
    try:
        bus.push(
            NotificationPayload(
                source="system",
                channel="system.terminal",
                title=title,
                body=body,
                group_key="terminal-exit",
                meta={"status": status},
                i18n=copy,
            )
        )
    except Exception:  # noqa: BLE001 -- the reap must not depend on the feed
        logger.warning(
            "terminal %s: could not publish the exit notification", sess.session_id, exc_info=True
        )


async def _handle_pty_reader_end(
    registry: dict[str, _TerminalSession | None],
    sess: _TerminalSession,
    *,
    bus: NotificationBus | None = None,
) -> None:
    """Close the tab of a session whose shell exited on its own, then reap it.

    The reader also ends on a deliberate teardown (``DELETE``, the orphan
    sweep, a dial replacing a dead entry), which raises the same ``OSError``.
    Each of those pops the registry entry or cancels this task before closing
    the fd, so the identity check below tells them apart from an exit.

    The attached window gets ``{"type": "exit", "status": N|null}`` and a 4001
    close, and removes the tab. A detached window learns nothing here: its next
    dial finds no entry, which the client already reads as a fresh session.
    """
    if registry.get(sess.session_id) is not sess:
        return  # deliberate teardown, already accounted for by its own path
    status = await _child_exit_status(sess)
    if registry.get(sess.session_id) is not sess:
        return  # teardown or replacement took the slot while status resolved
    if status is None and _sess_alive(sess):
        return  # the fd closed under a child that is still running: not an exit
    if bus is not None and status is not None and status != 0:
        # Published before any transport await so owner churn cannot lose it.
        _notify_shell_failed(bus, sess, status)
    async with sess.replace_lock:
        # Serialized with reconnect publication: a reconnect that won the lock
        # is the owner told below; one queued behind it finds the entry gone.
        if registry.get(sess.session_id) is not sess:
            return
        ws = sess.ws
        if ws is not None:
            await _send_owner_control_frame(sess, ws, {"type": "exit", "status": status})
            if sess.ws is ws:
                await _close_terminal_ws_bounded(ws, close_code=_TERMINAL_WS_CLOSE_SHELL_EXITED)
        if registry.get(sess.session_id) is not sess:
            return
        registry.pop(sess.session_id, None)
    # We run inside reader_task. On ConPTY, _kill_session cancels and awaits the
    # reader before terminating the child, which from inside that task would
    # abort the teardown before the pseudo-console is closed.
    sess.reader_task = None
    await _kill_session(sess)


async def _close_terminal_fd(fd: int) -> None:
    """Submit close once, retaining queued work through cancellation or timeout."""
    loop = asyncio.get_running_loop()
    closing = loop.run_in_executor(subprocess_executor(), os.close, fd)
    deadline = loop.time() + _TERMINAL_FD_CLOSE_TIMEOUT_S
    cancelled: asyncio.CancelledError | None = None

    def report_late_close(done: asyncio.Future[None]) -> None:
        try:
            done.result()
        except (asyncio.CancelledError, OSError, RuntimeError):
            logger.warning("terminal: delayed descriptor close failed", exc_info=True)

    try:
        while not closing.done():
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise asyncio.TimeoutError
            try:
                await asyncio.wait_for(asyncio.shield(closing), timeout=remaining)
            except asyncio.CancelledError as exc:
                cancelled = exc
        closing.result()
    except asyncio.TimeoutError:
        logger.warning(
            "terminal: descriptor close still pending after %ss", _TERMINAL_FD_CLOSE_TIMEOUT_S
        )
        raise
    finally:
        if not closing.done():
            # Never retry the numeric fd: the submitted close may finish and
            # the OS may reuse it before this callback observes completion.
            closing.add_done_callback(report_late_close)
        if cancelled is not None:
            raise cancelled


async def _kill_session(sess: _TerminalSession) -> None:
    """Kill PTY process and close FDs for a session."""
    # Windows ConPTY backend: terminate the pseudo-console child and close its
    # handles. Offloaded to the subprocess pool so a wedged TerminateProcess /
    # ClosePseudoConsole can never stall the event loop (same rationale as the
    # POSIX os.close offload below).
    if sess.winpty is not None:
        wp = sess.winpty
        sess.winpty = None
        if sess.reader_task is not None:
            sess.reader_task.cancel()
            try:
                await sess.reader_task
            except (asyncio.CancelledError, Exception):
                pass
        loop = asyncio.get_running_loop()
        pid = getattr(wp, "pid", 0)
        # Reap the whole console tree (the shell + anything it spawned) via
        # taskkill /T so a background child can't outlive the closed terminal.
        if pid:
            try:
                await platform_compat.kill_process_tree_async(pid, platform_compat.SIGTERM)
            except (OSError, ProcessLookupError):
                pass
        # Free the pseudo-console + handles (TerminateProcess is a backstop).
        try:
            await loop.run_in_executor(
                subprocess_executor(),
                wp.terminate,  # type: ignore[attr-defined]
            )
        except (OSError, RuntimeError):
            pass
        return
    # The child goes FIRST, then the PTY's controller descriptor, and the order
    # is the fix for a real deadlock. Closing the controller end while the reader
    # task is blocked in os.read() on it behaves differently per kernel: Linux
    # hangs up the terminal end and the read returns EIO, which is what let the
    # close come first; macOS (and the BSDs) make close() wait for that
    # outstanding read, so with an interactive bash still holding the terminal
    # end the close never returned, and four PTY tests timed out at 120 s on
    # every macOS run, each parking a pool thread forever. Ending the session's
    # process tree first releases the terminal end on both, so the read returns
    # EOF, the close completes. SIGHUP is what a vanished terminal
    # delivers and the one signal an interactive shell does not ignore (it
    # ignores SIGTERM, which alone would cost the 5 s escalation wait); SIGTERM
    # follows for everything else, SIGKILL after the wait as before.
    if sess.proc is not None and sess.proc.returncode is None:
        sess.run_editor_reading_at_close = run_editor_open(sess)
        sess.killed = True
        # Route through platform_compat.kill_process_tree so the whole terminal
        # handler stays platform-portable (killpg on POSIX, taskkill /T on
        # Windows). This PTY teardown is POSIX-only in practice — api_terminal_
        # ws returns an error on Windows before any session is created — but
        # keeping a single shim call site avoids a raw-os.killpg vs shim
        # inconsistency across the module, and the tests all patch the shim.
        for sig in (platform_compat.SIGHUP, platform_compat.SIGTERM):
            try:
                # Async variants offload Windows taskkill to subprocess_executor
                # so this PTY teardown path never blocks the event loop on
                # taskkill.exe. POSIX os.killpg stays inline.
                await platform_compat.kill_process_tree_async(sess.proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                # PermissionError (EPERM): the child made the PTY its controlling
                # terminal (TIOCSCTTY) and leads a session/group we can't signal.
                # Fall through to wait()/kill the proc directly.
                pass
        try:
            await asyncio.wait_for(sess.proc.wait(), timeout=5)
        except asyncio.TimeoutError:
            try:
                await platform_compat.kill_process_tree_async(
                    sess.proc.pid, platform_compat.SIGKILL
                )
            except (ProcessLookupError, PermissionError):
                pass
            try:
                sess.proc.kill()
            except ProcessLookupError:
                pass
            # BOUNDED, because SIGKILL is not the end of the story on a PTY. A
            # shell blocked writing into a controller buffer nobody drains sits
            # in a tty write inside the kernel, and the pending SIGKILL only
            # tears it down once it leaves that sleep, which needs a READ on the
            # controller fd. The read that would free it is this session's
            # reader task, so a session whose reader has already ended (an
            # OSError on the fd, an EOF, a cancellation) hands an unbounded
            # wait() a child that cannot exit until the close further down runs.
            # That is a deadlock inside a request handler: the handler is lost
            # for the life of the process, and on the shutdown path it wedges
            # the whole teardown. Give up on the reap instead, name the pid, and
            # let the rest of teardown run: closing the controller fd is itself
            # what releases the wedged write, and the child watcher reaps the
            # exit afterwards.
            try:
                await asyncio.wait_for(sess.proc.wait(), timeout=platform_compat.REAP_TIMEOUT_SECS)
            except asyncio.TimeoutError:
                logger.warning(
                    "terminal: session %s pid %s did not exit %ss after SIGKILL; "
                    "continuing teardown without reaping it",
                    sess.session_id,
                    sess.proc.pid,
                    platform_compat.REAP_TIMEOUT_SECS,
                )
    # os.close() on a PTY controller fd can still BLOCK in the kernel when the far
    # end is wedged (uninterruptible sleep, or a child this process may not
    # signal). Run it on the dedicated subprocess pool, never the event loop, so a
    # wedged close then costs at most one pool thread instead of freezing the
    # whole gateway, and shares no workers with the orphan-reaping maintenance
    # sweep.
    try:
        if sess.master_fd >= 0:  # wokeignore:rule=master
            fd = sess.master_fd  # wokeignore:rule=master
            # Ownership transfers to the submitted close before awaiting it.
            sess.master_fd = -1  # wokeignore:rule=master
            try:
                await _close_terminal_fd(fd)
            except (OSError, RuntimeError, asyncio.TimeoutError):
                # A timed-out close stays owned by its executor work. If the
                # pool has already shut down, process exit reaps the descriptor.
                pass
    finally:
        if sess.reader_task is not None:
            sess.reader_task.cancel()
            try:
                await sess.reader_task
            except (asyncio.CancelledError, Exception):
                pass


def _orphan_timeout_s(cfg: dict) -> float:
    """Seconds a detached shell is kept, from ``dashboard.terminal.orphan_timeout_s``.

    config.json is hand-edited, so anything that is not a finite number -- a
    string, a boolean, null, NaN -- reads as the default rather than as a value
    that would reap at once or never; a number below the floor reads as the floor.
    """
    raw = cfg.get("orphan_timeout_s", _ORPHAN_TIMEOUT_S)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
        return float(_ORPHAN_TIMEOUT_S)
    return float(max(raw, _ORPHAN_TIMEOUT_MIN_S))


def _format_idle(seconds: float) -> str:
    """A detached span as a person reads it: hours when it is a whole number of
    them, else minutes, so a 90-minute timeout never reads as "1 hour"."""
    if seconds >= 3600 and int(seconds) % 3600 == 0:
        hours = int(seconds) // 3600
        return f"{hours} hour" if hours == 1 else f"{hours} hours"
    minutes = max(1, int(seconds // 60))
    return f"{minutes} minute" if minutes == 1 else f"{minutes} minutes"


def _record_orphan_reap(
    sid: str,
    pid: int | None,
    idle_s: float,
    *,
    timeout_s: float | None = None,
    max_sessions: int | None = None,
) -> None:
    """Say that a detached live shell was ended: a warning and an audit event, one
    per shell. ``timeout_s`` names the sweep's timeout; ``max_sessions`` names the
    cap a new terminal needed room under. The bell note is the caller's, through
    ``_push_reap_note``: one per sweep, however many shells it ended.

    The shell and everything it ran are gone, and the tab that held it is dropped
    silently on the next load, so these and the note are the only places the
    reason survives. Each step is best-effort: the caller must go on regardless.
    """
    if max_sessions is not None:
        why = f"to make room for a new terminal (dashboard.terminal.max_sessions={max_sessions})"
        detail = f"max_sessions={max_sessions}"
    else:
        timeout_s = _ORPHAN_TIMEOUT_S if timeout_s is None else timeout_s
        why = f"(dashboard.terminal.orphan_timeout_s={int(timeout_s)})"
        detail = f"timeout_s={int(timeout_s)}"
    logger.warning(
        "terminal %s: ended its shell (pid %s) after %s with no browser attached %s",
        sid,
        pid,
        _format_idle(idle_s),
        why,
    )
    try:
        _sel().log_api_access(
            caller="gateway",
            operation="terminal.session.reap",
            outcome="ok",
            source="dashboard",
            resources=f"session={sid},pid={pid},idle_s={int(idle_s)},{detail}",
        )
    except Exception:  # noqa: BLE001 -- teardown must not depend on the audit sink
        logger.warning("terminal %s: could not record the reap audit event", sid, exc_info=True)


def _push_reap_note(app: web.Application, body: str, meta: dict[str, int]) -> None:
    """Post a "Terminal closed" bell note. It carries no session id or path,
    because the feed reaches every dashboard session. Best-effort: the caller
    must go on regardless."""
    bus: NotificationBus | None = getattr(app.get("state"), "notification_bus", None)
    if bus is None:
        return
    try:
        bus.push(
            NotificationPayload(
                source="system",
                channel="system.terminal",
                title="Terminal closed",
                body=body,
                group_key="terminal-reaped",
                meta=meta,
            )
        )
    except Exception:  # noqa: BLE001 -- teardown must not depend on the feed
        logger.warning("terminal: could not publish the reap notification", exc_info=True)


def _timed_out_note_body(count: int, timeout_s: float) -> str:
    """The body of the one note a sweep posts for the ``count`` shells it ended."""
    if count == 1:
        ended = "A terminal shell, and everything running in it, was ended"
    else:
        ended = f"{count} terminal shells, and everything running in them, were ended"
    return (
        f"{ended} after {_format_idle(timeout_s)} with no browser attached. Raise "
        f"dashboard.terminal.orphan_timeout_s to keep detached shells longer, "
        f"or run long jobs inside tmux."
    )


def _shell_to_evict(
    registry: dict[str, _TerminalSession | None],
    max_sessions: int,
    now: float,
) -> tuple[str, _TerminalSession, float] | None:
    """At the session cap, name the live shell that has had no browser attached
    the longest, with its idle span, without removing it.

    A detached shell may belong to a browser that will never come back for it
    (another device, a closed private window); with a timeout measured in hours,
    such shells would otherwise hold every slot and refuse each new terminal
    until they expire. Never named: a reservation, a connected shell, an exited
    one, one detached for less than ``_ORPHAN_TIMEOUT_MIN_S`` (a tab mid-reload),
    or one whose reconnect is mid-takeover (``replace_lock`` held). None unless
    the registry is exactly at the cap, or when nothing qualifies; the caller's
    own cap check still decides. Above the cap (``max_sessions`` lowered while
    more shells run) one eviction would not free a slot, the caller would refuse
    anyway, and a shell ``_take_shell_to_evict`` popped would never be torn down.
    """
    if len(registry) != max_sessions:
        return None
    oldest: tuple[float, str, _TerminalSession] | None = None
    for sid, sess in registry.items():
        if sess is None or sess.last_ws_disconnect is None or sess.replace_lock.locked():
            continue
        if now - sess.last_ws_disconnect < _ORPHAN_TIMEOUT_MIN_S or not _sess_alive(sess):
            continue
        if oldest is None or sess.last_ws_disconnect < oldest[0]:
            oldest = (sess.last_ws_disconnect, sid, sess)
    if oldest is None:
        return None
    detached_at, sid, sess = oldest
    return sid, sess, now - detached_at


def _take_shell_to_evict(
    registry: dict[str, _TerminalSession | None],
    max_sessions: int,
    now: float,
) -> tuple[str, _TerminalSession, float] | None:
    """Remove from ``registry`` the shell ``_shell_to_evict`` names, and return it
    for ``_end_evicted_shell``. Synchronous, so an opener can take the slot and
    reserve its own in one step with no other opener in between.
    """
    evicted = _shell_to_evict(registry, max_sessions, now)
    if evicted is not None:
        registry.pop(evicted[0])
    return evicted


def _restore_evicted_shell(
    registry: dict[str, _TerminalSession | None],
    evicted: tuple[str, _TerminalSession, float],
) -> bool:
    """Put back, untouched, a shell ``_take_shell_to_evict`` removed for an open
    that did not go ahead. Synchronous, so no opener sees the slot in between.
    False when its id was opened afresh meanwhile, or the panel was switched off
    while it was away: the shell cannot go back, and the caller must end it with
    ``_end_evicted_shell`` instead.
    """
    sid, sess, _idle_s = evicted
    if sid in registry or not _terminal_enabled(_read_terminal_config()):
        return False
    registry[sid] = sess
    return True


async def _end_evicted_shell(
    app: web.Application,
    evicted: tuple[str, _TerminalSession, float],
    max_sessions: int,
) -> None:
    """Tear down a shell ``_take_shell_to_evict`` removed, and say why."""
    sid, sess, idle_s = evicted
    pid = _sess_pid(sess)
    await _kill_session(sess)
    _record_orphan_reap(sid, pid, idle_s, max_sessions=max_sessions)
    _push_reap_note(
        app,
        f"A terminal shell, and everything running in it, was ended to make room for "
        f"a new terminal: {max_sessions} were open, and this one had had no browser "
        f"attached the longest ({_format_idle(idle_s)}). Raise "
        f"dashboard.terminal.max_sessions to keep more shells open.",
        {"idle_s": int(idle_s)},
    )


async def _sweep_terminals(app: web.Application, now: float) -> None:
    """One sweep: tear down every session whose shell exited, or whose shell has had
    no browser attached for longer than the orphan timeout as of ``now``."""
    state = app.get("state")
    if not state or not hasattr(state, "_terminal_sessions"):
        return
    registry: dict[str, _TerminalSession | None] = state._terminal_sessions
    if not registry:
        return
    # Read per sweep, off the loop, so an edit applies without a restart. On the
    # pool reserved for periodic sweeps: every to_thread caller in the gateway
    # queues on the default executor, and browser-driven scans share the discovery
    # one, so either could starve the very sweep that ends idle shells.
    cfg = await asyncio.get_running_loop().run_in_executor(
        maintenance_executor(), _read_terminal_config
    )
    timeout_s = _orphan_timeout_s(cfg)
    reaped_idle_s: list[float] = []
    try:
        for sid, sess in list(registry.items()):
            # Earlier teardown can yield to DELETE, a new opener, or reconnect.
            if sess is None or registry.get(sid) is not sess:
                continue
            alive = _sess_alive(sess)
            detached_at = sess.last_ws_disconnect
            idle_s = now - detached_at if detached_at is not None else 0.0
            orphaned = alive and detached_at is not None and idle_s > timeout_s
            if alive and not orphaned:
                continue
            registry.pop(sid)
            pid = _sess_pid(sess)
            await _kill_session(sess)
            if orphaned:
                _record_orphan_reap(sid, pid, idle_s, timeout_s=timeout_s)
                reaped_idle_s.append(idle_s)
            else:
                logger.info("Reaped exited terminal session %s", sid)
    finally:
        # One note for the whole sweep: shells left detached together expire
        # together, and a note each would bury the bell. Posted even when a later
        # teardown raises, so the shells already ended are still announced.
        if reaped_idle_s:
            _push_reap_note(
                app,
                _timed_out_note_body(len(reaped_idle_s), timeout_s),
                {"count": len(reaped_idle_s), "idle_s": int(max(reaped_idle_s))},
            )


async def reap_orphaned_terminals(app: web.Application) -> None:
    """Background task: run ``_sweep_terminals`` every ``_ORPHAN_SWEEP_INTERVAL_S``."""
    try:
        while True:
            await asyncio.sleep(_ORPHAN_SWEEP_INTERVAL_S)
            await _sweep_terminals(app, time.monotonic())
    except asyncio.CancelledError:
        pass


async def apply_terminal_enabled(
    registry: dict[str, _TerminalSession | None], terminal_cfg: dict
) -> None:
    """Adopt a live ``dashboard.terminal.enabled`` change; switched off, end every shell.

    The routes re-read the switch at once rather than after ``_is_enabled``'s 30 s
    cache, so a tab that redials after the teardown is refused instead of handed a
    new shell. An attached socket gets the shell-exited close, so its tab closes
    rather than redials. A reservation (``None``) has no shell yet and is skipped: its
    opener reads the switch again once it publishes a shell or puts back one it displaced.
    The answer is stored too: a re-read that cannot read the file keeps it.
    """
    _enabled_cache[0] = _terminal_enabled(terminal_cfg)
    _enabled_cache[1] = float("-inf")
    if _enabled_cache[0]:
        return
    for sid, sess in list(registry.items()):
        # Earlier teardown can yield to DELETE, the sweep, or a shell exit.
        if sess is None or registry.get(sid) is not sess:
            continue
        del registry[sid]
        ws = sess.ws
        if ws is not None:
            await _close_terminal_ws_bounded(ws, close_code=_TERMINAL_WS_CLOSE_SHELL_EXITED)
        await _kill_session(sess)
        logger.info(
            "Ended terminal session %s: dashboard.terminal.enabled or boot.allow_terminal is false",
            sid,
        )


def end_shells_if_policy_refuses(app: web.Application, loop: asyncio.AbstractEventLoop) -> None:
    """Post-install hook: a ceiling that now refuses the terminal ends every open shell.

    An open shell is admitted once, when it opens, so a live policy refresh that
    turns ``boot.allow_terminal`` off would otherwise leave it running. Runs on the
    refresher thread; the teardown runs on *loop*, where the registry lives.
    """
    if not _policy_refuses_terminal():
        return
    registry = app["state"]._terminal_sessions
    # An empty config reads as "enabled", so the policy alone decides the teardown.
    future = asyncio.run_coroutine_threadsafe(apply_terminal_enabled(registry, {}), loop)
    # Waited for so a failure reaches the hook runner's incident; bounded so a stuck
    # shell exit cannot hold the refresher thread.
    future.result(timeout=60)
