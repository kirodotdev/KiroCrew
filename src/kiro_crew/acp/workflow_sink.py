"""The seam a harness-native workflow engine's frames leave the runtime through.

A harness that brings its own workflow engine (KAS, over ``_kiro/workflow/*``)
sends two kinds of frame the session demux cannot place:

- Run lifecycle NOTIFICATIONS. They name a run and its parent session, not a
  ``sessionId`` the demux routes by, so without a sink they are broadcast to
  every registered session (or, for ``node_start``, which names the STEP's
  session, dropped).
- Permission REQUESTS on a step's session. KAS opens that session itself, so it
  is registered nowhere and the demux would auto-reject the request.

A runtime with a sink installed offers both to it first. Every runtime on a
backend with a native engine gets one at construction (:func:`sink_for`), bound
to the gateway's router (:mod:`kiro_crew.kas_workflows.router`); a runtime on any
other backend has none and behaves exactly as before. When no router exists yet
the runtime's sink builds none: it binds to the router at a switched-on chat's
session start on the runtime (:func:`routes_runs`), at the runtime's first
workflow notification, or when something else builds the router
(:func:`bind_waiting_sinks`), so a Kiro Agent runtime's start builds no router.

Contract, which the reader loop relies on:

- Every method is synchronous and returns promptly: it runs ON the reader loop,
  the single stdout demux for every multiplexed session. A sink that must wait
  (on a person, on I/O) schedules its own task.
- ``watches_notification`` returning True does not take the frame: the sink
  sees it, then the demux routes it to its session as it would without a sink.
- ``claims_step_request`` returning True transfers the protocol obligation to
  answer that request to the sink. A claimed request is never also answered by
  the runtime, so a sink that claims and then forgets strands the step.
- Exceptions are the sink's bug, not the runtime's: the reader logs and drops
  a notification whose handler raised, and auto-rejects a request whose handler
  raised, so one bad frame cannot cost the demux.
"""

from __future__ import annotations

import logging
import sys
import weakref
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    import asyncio

logger = logging.getLogger(__name__)

#: The prefix of every Kiro Agent workflow notification (``kas_workflows.wire``).
_WORKFLOW_NOTIFICATION_PREFIX = "_kiro/workflow/"

#: The router module's import path; read from ``sys.modules`` only, never imported here.
_ROUTER_MODULE = "kiro_crew.kas_workflows.router"


class WorkflowFrameSink(Protocol):
    """Receives the workflow frames a runtime cannot route to a session."""

    def claims_notification(self, method: str) -> bool:
        """Whether a session-less or step-session notification is the sink's."""

    def on_notification(self, method: str, params: dict[str, Any]) -> None:
        """Take one claimed notification. Must not block."""

    def watches_notification(self, method: str) -> bool:
        """Whether a session-routed notification is also shown to the sink.

        Unlike a claim, a watch does not take the frame: the runtime offers it
        to :meth:`on_watched_notification` and then routes it to its session as
        usual.
        """

    def on_watched_notification(self, method: str, params: dict[str, Any]) -> None:
        """See one watched notification, which still goes to its session. Must not block."""

    def holds_step_request(self, request_id: Any) -> bool:
        """Whether *request_id* is a step request the sink already owes an answer (a replay)."""

    def claims_step_request(self, session_id: str, method: str) -> bool:
        """Whether the sink will answer *method* for unregistered *session_id*."""

    def on_step_request(
        self, request_id: int | str, session_id: str, method: str, params: dict[str, Any]
    ) -> "asyncio.Task[Any] | None":
        """Take one claimed request; the sink now owes it exactly one answer.

        Returns the task that answers it, which the runtime counts against its
        answer capacity like every answer it writes itself, or None when the
        answer was given before returning.
        """


class _SinkUntilRouter:
    """A Kiro Agent runtime's sink while no workflow router exists.

    It builds nothing while the runtime carries only its chats' own frames. A
    switched-on chat's session start on the runtime, or the runtime's first workflow
    notification, builds the router and binds this to the router's sink for the
    runtime (:meth:`bind_router`); a router something else builds first binds it at
    once (:func:`bind_waiting_sinks`), so the router reads through every live Kiro
    Agent process as it would have from that process's start. Until it is bound the
    router knows no run of the runtime, so no step session either: nothing is
    watched and no request is claimed, which leaves each request to the reader
    loop's fail-closed answer.
    """

    def __init__(self, runtime: Any) -> None:
        self._runtime = weakref.ref(runtime)
        self._sink: WorkflowFrameSink | None = None
        #: Whether a failed router build was already logged at warning for this runtime.
        self._failure_logged = False
        _WAITING.add(self)

    def bind(self, router: Any) -> None:
        """Take *router*'s sink for this runtime, once."""
        runtime = self._runtime()
        if self._sink is None and runtime is not None:
            self._sink = router.sink_for(runtime)
        _WAITING.discard(self)

    def bind_router(self) -> bool:
        """Bind to the gateway's router, building it if none exists; whether that worked.

        A router that cannot be imported or built leaves this unbound, so the next call
        tries again; the first failure is logged at warning, later ones at debug.
        """
        if self._sink is None:
            try:
                from kiro_crew.kas_workflows.router import get_router

                self.bind(get_router())
            except Exception:  # noqa: BLE001 -- the caller goes on without a router
                log = logger.debug if self._failure_logged else logger.warning
                self._failure_logged = True
                log("KAS workflow router unavailable; runtime has no sink", exc_info=True)
        return self._sink is not None

    def claims_notification(self, method: Any) -> bool:
        if self._sink is None and not (
            isinstance(method, str)
            and method.startswith(_WORKFLOW_NOTIFICATION_PREFIX)
            and self.bind_router()
        ):
            return False
        return self._sink is not None and self._sink.claims_notification(method)

    def on_notification(self, method: str, params: dict[str, Any]) -> None:
        if self._sink is not None:
            self._sink.on_notification(method, params)

    def watches_notification(self, method: Any) -> bool:
        return self._sink is not None and self._sink.watches_notification(method)

    def on_watched_notification(self, method: str, params: dict[str, Any]) -> None:
        if self._sink is not None:
            self._sink.on_watched_notification(method, params)

    def holds_step_request(self, request_id: Any) -> bool:
        return self._sink is not None and self._sink.holds_step_request(request_id)

    def claims_step_request(self, session_id: Any, method: Any) -> bool:
        return self._sink is not None and self._sink.claims_step_request(session_id, method)

    def on_step_request(
        self, request_id: int | str, session_id: str, method: str, params: dict[str, Any]
    ) -> "asyncio.Task[Any] | None":
        if self._sink is None:
            # Never claimed while unbound; raising makes the reader loop reject it.
            raise RuntimeError("no workflow router holds this runtime's step request")
        return self._sink.on_step_request(request_id, session_id, method, params)


#: The Kiro Agent runtimes' sinks that wait for a router (:class:`_SinkUntilRouter`).
_WAITING: "weakref.WeakSet[_SinkUntilRouter]" = weakref.WeakSet()


def bind_waiting_sinks(router: Any) -> None:
    """Bind every runtime's waiting sink to *router*, the one router just built.

    Called by ``kas_workflows.router.get_router`` when it builds the router. A sink
    the router cannot give for one runtime is logged and that runtime's stand-in
    stays waiting, so it tries again at its next session start or workflow frame.
    """
    for waiting in list(_WAITING):
        try:
            waiting.bind(router)
        except Exception:  # noqa: BLE001 -- one runtime must not cost the others
            logger.warning("KAS workflow router gave no sink for a runtime", exc_info=True)


def existing_router() -> Any | None:
    """The gateway's workflow router if something already built it, else None.

    Builds nothing and imports nothing: the router module is read from
    ``sys.modules``, where any router that exists has loaded it. A module another
    thread is still importing (the gateway's start-up worker) has no ``built_router``
    yet, and counts as no router.
    """
    built = getattr(sys.modules.get(_ROUTER_MODULE), "built_router", None)
    return built() if callable(built) else None


def routes_runs(sink: WorkflowFrameSink | None) -> bool:
    """Whether a runtime whose sink is *sink* can route the runs its sessions start.

    For a stand-in it binds the stand-in to the gateway's router first, building the
    router if none exists, so call it only for a session that wants the workflow
    tools. False with no sink, and when the router cannot be imported or built, so
    a session start offers such a process no workflow tools.
    """
    if isinstance(sink, _SinkUntilRouter):
        return sink.bind_router()
    return sink is not None


def sink_for(runtime: Any, backend: str) -> WorkflowFrameSink | None:
    """The sink a new runtime for *backend* installs, or None.

    Every runtime whose harness brings its own workflow engine gets one, so a run
    parented by any session on it -- a chat the dashboard opened for the run, or
    a chat whose model started it -- routes the same way. A runtime on a backend
    without the engine never touches the router. The router is gateway state: a
    runtime started while one exists takes its sink; otherwise it gets a sink that
    builds the router only at a switched-on chat's session start or the first
    workflow notification (:class:`_SinkUntilRouter`), so a runtime's start builds
    no router.
    A router that cannot give a sink leaves the runtime on its pre-sink behaviour
    rather than failing the spawn.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_NATIVE_WORKFLOWS

    if backend not in ACP_BACKENDS_NATIVE_WORKFLOWS:
        return None
    try:
        router = existing_router()
        if router is None:
            return _SinkUntilRouter(runtime)
        sink: WorkflowFrameSink = router.sink_for(runtime)
        return sink
    except Exception:  # noqa: BLE001 -- a spawn must not fail on the router
        logger.warning("KAS workflow router unavailable; runtime has no sink", exc_info=True)
        return None
