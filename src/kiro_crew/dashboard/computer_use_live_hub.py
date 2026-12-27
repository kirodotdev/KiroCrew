"""The owner's Computer Use live stream, run inside the gateway.

``computer_use.live_source`` holds the rules and does no I/O; this module runs them.
One daemon thread, ``computer-use-live``, asks :meth:`LiveSource.step` what to do,
calls ``ComputerUseService.live_frame`` for each tick, and hands every frame and state
change to the event loop with ``loop.call_soon_threadsafe``. It is never the shared
subprocess pool or the computer-use dispatch pool, so a native call that does not
return holds only this thread. While it does, the source tells that window's panels
``stalled`` and every other stream's panels that the picture waits for another chat's
window (``another_window``): the hub asks it to, on the event loop, just past
``LIVE_SLOW_CALL_SECS`` after it hands each tick out, and the source tells the same when a
tick returns past the bound, also one that returns before that check. Such a stream gets
its own state back when its own next tick returns a frame or a reason of its own, never
when the held one returns.

The thread starts when an owner panel first marks a session visible
(``handlers/computer_use_live.py``) and stops itself once nobody watches and no
stream runs, so a gateway whose owner never opens the panel runs no thread at all.

Audience. Frames (``computer_use_live_frame``, through the shared ``live_frames``
codec) and the ``computer_use_live`` state event go only to the host owner's sockets
(``deliver_ws_host_owners_bytes`` and ``deliver_ws_host_owners``): an owner socket no
Shared Crew teammate opened. Nothing here writes a frame to disk or logs its bytes.

Audit. One SEL record when a stream starts and one when it stops: its id, the frames
sent, its duration and the stop reason. Never pixels, the app or a window title.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.computer_use import live_source
from kiro_crew.computer_use.live_source import (
    LIVE_RECHECK_SECS,
    LIVE_SLOW_CALL_SECS,
    REASON_DISABLED,
    REASON_NOT_ALLOWED,
    REASON_WINDOW_UNAVAILABLE,
    DrivingRegistry,
    DrivingView,
    LiveFacts,
    LiveFrame,
    LiveSource,
    OutFrame,
    Tick,
    Wait,
    held,
)
from kiro_crew.live_frames import encode_frame, frame_header

logger = logging.getLogger(__name__)

#: The one thread the stream runs on.
THREAD_NAME = "computer-use-live"
#: The binary frame's ``type`` header field.
LIVE_FRAME_TYPE = "computer_use_live_frame"
#: The state event: ``{session_key, stream, state: live|paused|ended, reason}``.
LIVE_STATE_EVENT = "computer_use_live"
#: How long after a tick is handed out the source is asked whether it is still held:
#: just past the bound, so a tick held that long reads as held.
HELD_CHECK_SECS = LIVE_SLOW_CALL_SECS + 0.1

Publish = Callable[[str, dict[str, Any]], Awaitable[int]]
SendFrame = Callable[[bytes], Awaitable[int]]


def computer_use_on() -> bool:
    """Whether Computer Use is enabled now (the keystone opt-in under its policy)."""
    try:
        from kiro_crew.computer_use import enable_state

        return enable_state.is_enabled()
    except Exception:
        logger.debug("computer use live: the enable state could not be read", exc_info=True)
        return False


def computer_use_locked() -> bool:
    """Whether a policy or this edition keeps Computer Use off whatever its switch says."""
    try:
        from kiro_crew.computer_use import enable_state

        return enable_state.locked_by_policy()
    except Exception:
        logger.debug("computer use live: the policy could not be read", exc_info=True)
        return False


def live_setting() -> Any:
    """``computer_use.live`` as the gateway holds it now; the default (off) when unread."""
    from kiro_crew.config.sections import ComputerUseLiveConfig

    try:
        from kiro_crew.config import live as live_config

        snap = live_config.snapshot()
    except Exception:
        logger.debug("computer use live: config snapshot unavailable", exc_info=True)
        return ComputerUseLiveConfig()
    live = getattr(getattr(snap, "computer_use", None), "live", None)
    return live if isinstance(live, ComputerUseLiveConfig) else ComputerUseLiveConfig()


def _shared_service() -> Any:
    from kiro_crew.computer_use.service import get_shared_service

    return get_shared_service()


class ComputerUseLiveHub:
    """The live stream's thread, its hop to the event loop, its sinks and its audit."""

    def __init__(
        self,
        *,
        registry: "DrivingRegistry | None" = None,
        service: "Callable[[], Any] | None" = None,
        clock: Callable[[], float] = time.monotonic,
        new_stream_id: "Callable[[], str] | None" = None,
        wait: "Callable[[float], object] | None" = None,
        later: "Callable[[float, Callable[[], None]], None] | None" = None,
    ) -> None:
        self._registry = registry if registry is not None else live_source.driving()
        self._service = service or _shared_service
        self._clock = clock
        self._loop: "asyncio.AbstractEventLoop | None" = None
        self._publish: "Publish | None" = None
        self._send_frame: "SendFrame | None" = None
        self._tasks: set[asyncio.Future[Any]] = set()
        self._facts_lock = threading.Lock()
        #: Held while the facts are read, so an older read never replaces a newer one.
        self._facts_reading = threading.Lock()
        #: Counts the ticks that found Computer Use off, each newer than what is cached.
        self._facts_epoch = 0
        self._facts: "LiveFacts | None" = None
        self._facts_at = float("-inf")
        self._run_lock = threading.Lock()
        self._thread: "threading.Thread | None" = None
        self._stop = threading.Event()
        extra = {"new_stream_id": new_stream_id} if new_stream_id is not None else {}
        self._source = LiveSource(
            sink=self,
            facts=self.current_facts,
            registry=self._registry,
            clock=clock,
            blocked=self._blocked,
            **extra,
        )
        self._wait = wait or self._source.woken.wait
        #: Runs a call that many seconds from now, off this thread: the tick holds it.
        self._later = later or self._call_later

    @property
    def source(self) -> LiveSource:
        return self._source

    def bind(self, publish: "Publish | None", send_frame: "SendFrame | None") -> None:
        """The two host-owner senders, from the dashboard state."""
        self._publish, self._send_frame = publish, send_frame

    # ── the routes' side, on the event loop ──

    def set_visible(self, session_key: str, visible: bool, client: str = "", run: str = "") -> None:
        """The owner's panel *client* (a card in a tab) for *session_key* opened, beat, or closed.

        *run* is the sub-agent run the card shows, if it is one's.
        """
        self._remember_loop()
        self._source.set_visible(session_key, visible, client, run)
        if visible:
            self._ensure_thread()

    def ack(self, session_key: str, stream: str, seq: int) -> bool:
        return self._source.ack(session_key, stream, seq)

    def cached_facts(self) -> "LiveFacts | None":
        """The facts read under LIVE_RECHECK_SECS ago, or None when a read is due."""
        with self._facts_lock:
            if self._facts is not None and self._clock() - self._facts_at < LIVE_RECHECK_SECS:
                return self._facts
        return None

    def current_facts(self) -> LiveFacts:
        """The start and stop facts, read again once LIVE_RECHECK_SECS passed.

        Also read again once a tick found Computer Use off (:meth:`_facts_are_older`), so
        a panel's post is never let through on what was true before that tick. Blocking
        (it reads the keystone and asks the backend), so a route calls it off the event
        loop.
        """
        with self._facts_reading:
            while True:
                cached = self.cached_facts()
                if cached is not None:
                    return cached
                epoch = self._facts_epoch
                live = live_setting()
                backend = self._backend()
                enabled = computer_use_on()
                facts = LiveFacts(
                    computer_use_enabled=enabled,
                    live_enabled=live.enabled is True,
                    max_fps=live.max_fps,
                    consent_ready=self._consent_ready(backend),
                    backend_streams=_streams(backend),
                    computer_use_locked=not enabled and computer_use_locked(),
                )
                with self._facts_lock:
                    if epoch == self._facts_epoch:
                        self._facts, self._facts_at = facts, self._clock()
                        return facts

    def _facts_are_older(self) -> None:
        """Drop the facts, and what a read under way brings: a tick saw a newer state."""
        with self._facts_lock:
            self._facts = None
            self._facts_epoch += 1

    def _blocked(self, view: DrivingView) -> str:
        """What keeps *view*'s frames back whatever it drives (``live_block``), or ``""``."""
        from kiro_crew.computer_use import desktop_agent

        key = view.scope_key or view.session_key
        try:
            # As the session's last call was judged: its key may not have been attested.
            with desktop_agent.calling(key, attested=view.attested):
                return self._service().live_block(
                    session_key=key, agent=view.agent, scope_app=view.scope_app
                )
        except Exception:
            logger.debug("computer use live: a session could not be asked about", exc_info=True)
            return ""

    def close(self) -> None:
        """End any stream and stop the thread, for a gateway that is stopping."""
        with self._run_lock:
            stop, self._thread = self._stop, None
        stop.set()
        self._source.close()
        self._source.woken.set()

    # ── the thread ──

    def run_step(self, stop: threading.Event) -> bool:
        """One pass of the thread's loop; False once the thread should end."""
        if stop.is_set():
            return False
        action = self._source.step()
        if stop.is_set():
            # close() ran while the step read its facts, so a stream the step started
            # is one close() did not see: end it here.
            self._source.close()
            return False
        if isinstance(action, Wait):
            if self._source.idle() and self._release_thread():
                return False
            self._wait(action.seconds)
            return True
        started = self._clock()
        self._later(HELD_CHECK_SECS, self._source.held_check)
        frame = self._capture(action)
        if frame.reason in (REASON_DISABLED, REASON_NOT_ALLOWED):
            self._facts_are_older()
        self._source.tick_done(action, frame, self._clock() - started)
        return True

    def _run(self, stop: threading.Event) -> None:
        try:
            while self.run_step(stop):
                pass
        except Exception:
            logger.warning("computer use live: the stream thread stopped", exc_info=True)
            with self._run_lock:
                if self._thread is threading.current_thread():
                    self._thread = None
        finally:
            self._thread_done()

    def _thread_done(self) -> None:
        """Let the backend free what its ticks built on this thread. Never raises."""
        try:
            self._service().backend.live_thread_done()
        except Exception:
            logger.debug(
                "computer use live: the backend could not release the thread", exc_info=True
            )

    def _ensure_thread(self) -> None:
        with self._run_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            stop = threading.Event()
            thread = threading.Thread(target=self._run, args=(stop,), name=THREAD_NAME, daemon=True)
            self._thread, self._stop = thread, stop
            thread.start()

    def _release_thread(self) -> bool:
        """Let the thread end when nothing is watched; a watcher that came in keeps it."""
        with self._run_lock:
            if not self._source.idle():
                return False
            if self._thread is threading.current_thread():
                self._thread = None
            return True

    def _capture(self, tick: Tick) -> LiveFrame:
        from kiro_crew.computer_use import desktop_agent

        key = tick.scope_key or tick.session_key
        try:
            # Judged as the session's last call was, on every frame.
            with desktop_agent.calling(key, attested=tick.attested):
                frame = self._service().live_frame(
                    tick.app,
                    tick.request,
                    session_key=key,
                    agent=tick.agent,
                    scope_app=tick.scope_app,
                )
        except Exception:
            logger.debug("computer use live: a frame could not be taken", exc_info=True)
            return held(REASON_WINDOW_UNAVAILABLE)
        return frame if isinstance(frame, LiveFrame) else held(REASON_WINDOW_UNAVAILABLE)

    def _backend(self) -> Any:
        """The service's backend, or None when it cannot be read."""
        try:
            return self._service().backend
        except Exception:
            logger.debug("computer use live: the backend could not be read", exc_info=True)
            return None

    def _consent_ready(self, backend: Any) -> bool:
        """Whether a model capture already raised the system's question, so a live one cannot be first."""
        if backend is None:
            return False
        needs = getattr(backend, "live_capture_needs_consent", True)
        return needs is False or self._registry.any_model_image()

    # ── LiveSink: called by the source with its lock released ──

    def frame(self, out: OutFrame) -> None:
        from kiro_crew.computer_use.screencast import app_label

        header = frame_header(
            LIVE_FRAME_TYPE,
            out.session_key,
            out.stream,
            out.seq,
            out.width,
            out.height,
            app=app_label(out.app_name),
            **({"run": out.run} if out.run else {}),
        )
        self._to_loop(self._send_frame, encode_frame(header, out.jpeg))

    def state(self, session_key: str, stream: str, state: str, reason: str) -> None:
        data = {"session_key": session_key, "stream": stream, "state": state, "reason": reason}
        self._to_loop(self._publish, LIVE_STATE_EVENT, data)

    def audit(self, event: str, record: dict[str, object]) -> None:
        resources = " ".join(f"{key}={record[key]}" for key in sorted(record))
        try:
            from kiro_crew.sel import sel

            sel().log_api_access(
                caller="dashboard",
                operation=f"computer_use_live_{event}",
                outcome="ok",
                source="dashboard",
                resources=resources,
            )
        except Exception:
            logger.debug("computer use live: the %s audit failed", event, exc_info=True)

    # ── the hop to the event loop ──

    def _remember_loop(self) -> None:
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            pass

    def _call_later(self, delay: float, call: Callable[[], None]) -> None:
        """Run *call* on the event loop *delay* seconds from now; nothing when no loop is known."""
        loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(loop.call_later, delay, call)
        except RuntimeError:
            logger.debug("computer use live: the event loop is closed; no held check")

    def _to_loop(self, send: "Callable[..., Awaitable[int]] | None", *args: Any) -> None:
        loop = self._loop
        if send is None or loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._spawn, send, args)
        except RuntimeError:
            logger.debug("computer use live: the event loop is closed; event dropped")

    def _spawn(self, send: Callable[..., Awaitable[int]], args: tuple[Any, ...]) -> None:
        try:
            task = asyncio.ensure_future(send(*args))
        except Exception:
            logger.debug("computer use live: a send could not start", exc_info=True)
            return
        self._tasks.add(task)
        task.add_done_callback(self._sent)

    def _sent(self, task: "asyncio.Future[Any]") -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.debug("computer use live: a send failed", exc_info=task.exception())


def _streams(backend: Any) -> bool:
    """Whether *backend* has its own ``live_frame`` and says it streams here.

    One that keeps the seam's ``live_frame`` answers every tick ``unsupported``, and so
    does one whose ``live_streams_here`` is False, such as the Linux driver on a Wayland
    route. The source then never starts a stream for it and each watching panel is told
    so once. A ``live_streams_here`` that raises reads as False.
    """
    if backend is None:
        return False
    from kiro_crew.computer_use.backend import ComputerUseBackend

    own = getattr(type(backend), "live_frame", None)
    if not callable(own) or own is ComputerUseBackend.live_frame:
        return False
    try:
        return backend.live_streams_here() is True
    except Exception:  # noqa: BLE001 - a backend that cannot say does not stream
        logger.debug("computer use live: live_streams_here failed", exc_info=True)
        return False


_hub: "ComputerUseLiveHub | None" = None
_hub_lock = threading.Lock()


def get_computer_use_live_hub() -> ComputerUseLiveHub:
    """The gateway's one live hub."""
    global _hub
    with _hub_lock:
        if _hub is None:
            _hub = ComputerUseLiveHub()
        return _hub


__all__ = [
    "HELD_CHECK_SECS",
    "LIVE_FRAME_TYPE",
    "LIVE_STATE_EVENT",
    "THREAD_NAME",
    "ComputerUseLiveHub",
    "computer_use_locked",
    "computer_use_on",
    "get_computer_use_live_hub",
    "live_setting",
]
