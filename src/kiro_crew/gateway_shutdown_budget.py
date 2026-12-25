"""Shared shutdown budgets for the Gateway and its service managers."""

from __future__ import annotations

#: Maximum time allowed for the Gateway's cooperative shutdown.
GRACEFUL_SHUTDOWN_SECS = 10

#: Headroom for signal delivery, event-loop wakeup, cleanup, and exit.
SIGNAL_MARGIN_SECS = 10

#: How long a service keeps waiting on its own in-flight durable writes AFTER
#: the cooperative shutdown has been cancelled. The gateway's bounded wait
#: delivers exactly one cancellation, at ``GRACEFUL_SHUTDOWN_SECS``; a drain
#: that absorbed it and kept waiting turned that bound into an unbounded one
#: whenever an executor write was wedged (a network mount, an AV-held rename),
#: so only the supervisor's SIGKILL ended the process. This window is what the
#: drain still grants a slow-but-progressing write once cancelled. It is the
#: only wait the gateway's ``_shutdown`` grants past ``GRACEFUL_SHUTDOWN_SECS``:
#: the teardown that follows an interrupted drain runs in an owned task waited
#: only until that same graceful deadline. At expiry the task is cancelled and
#: not awaited, so a step that swallows cancellation cannot extend the waiter.
#: The window therefore comes out of ``SIGNAL_MARGIN_SECS``, which must still
#: hold the exit path after it.
#:
#: The gateway also cuts the AutoNudge drain after one such window. The window
#: opens only on a cancellation, so an uncut drain on a wedged write would hold
#: the gateway until the ``GRACEFUL_SHUTDOWN_SECS`` cut itself and leave nothing
#: of that bound to the teardown after it. One window before the cut and one after
#: it bound the whole drain at twice this value; the gateway cuts sooner when less
#: than one window would remain for its teardown once the second one closes.
PERSISTENCE_DRAIN_GRACE_SECS = 2

#: How long the shutdown waits for the dashboard sockets' close replies before
#: it goes on. The shutdown closes them first, so the page says offline at once,
#: and one slow tab must not spend the budget that saves the chats.
SHUTDOWN_WS_CLOSE_SECS = 1.0

#: SIGTERM-to-SIGKILL deadline shared by systemd and launchd.
TOTAL_SHUTDOWN_BUDGET_SECS = GRACEFUL_SHUTDOWN_SECS + SIGNAL_MARGIN_SECS

#: When each phase of the gateway's exit path must end, in seconds since the SIGTERM
#: that asked for the stop, or since the exit path began without one. They share one
#: clock because their own bounds add up to more than ``SIGNAL_MARGIN_SECS``; one still
#: running at its end is left behind, so the audit log and ``gateway.log`` keep a slice.
#: Child stops: past a full graceful wait, a tunnel's 5 s SIGTERM wait, its settle and SIGKILL.
EXIT_CHILDREN_END_SECS = TOTAL_SHUTDOWN_BUDGET_SECS - 3.5
#: When an app backend, a tunnel's forwarder or a Browser Harness child still running gets
#: its SIGKILL, however late its SIGTERM went out: a backend's stop has dropped its records,
#: so no later gateway could reap it, and a forwarder would keep its local port.
EXIT_BACKEND_KILL_SECS = EXIT_CHILDREN_END_SECS - 0.5
#: The other queued writes: skill ledger, session log, member event log, trace spans.
EXIT_WRITES_END_SECS = TOTAL_SHUTDOWN_BUDGET_SECS - 2.75
#: The audit log's tail, beside a ``gateway.log`` flush, so an overrun of either is logged.
EXIT_AUDIT_END_SECS = TOTAL_SHUTDOWN_BUDGET_SECS - 1.25
#: The drain that stops the log listener. The rest covers the last marks, each with a bound
#: of its own, and the exit itself.
EXIT_LOG_END_SECS = TOTAL_SHUTDOWN_BUDGET_SECS - 1.0

#: How long an in-flight update installer has, after SIGTERM, to run its own
#: rollback before it is SIGKILLed. ``cli.sh`` moves the venv aside before it
#: rebuilds it and restores it from a TERM trap; SIGKILL skips that trap and
#: strands the install. Shutdown starts this stop first and waits for it
#: before its teardown, so it takes a bounded share of
#: ``GRACEFUL_SHUTDOWN_SECS`` and leaves the rest to that teardown.
UPDATE_INSTALLER_TERM_GRACE_SECS = GRACEFUL_SHUTDOWN_SECS * 0.4

#: Reap bound after the SIGKILL escalation. SIGKILL is not catchable, so this
#: only covers the kernel tearing the group down and the pipes draining.
UPDATE_INSTALLER_KILL_REAP_SECS = GRACEFUL_SHUTDOWN_SECS * 0.1

#: The most shutdown waits for the update coordinator to stop its installer.
UPDATE_INSTALLER_STOP_SECS = UPDATE_INSTALLER_TERM_GRACE_SECS + UPDATE_INSTALLER_KILL_REAP_SECS

#: How long shutdown and the in-process restarts wait, after the sessions close, for
#: dashboard turns that were mid-reply to finish unwinding. Each one saves the text
#: its user watched stream before it ends, and the exit or exec that follows would
#: otherwise beat that save.
DASHBOARD_TURN_UNWIND_SECS = GRACEFUL_SHUTDOWN_SECS * 0.2

#: How long the dashboard restart and the update restart wait for
#: ``SessionManager.close_all()`` before they go on to the exec
#: (``restart_session_close``). It sits above close_all's own bounded steps (the
#: default 5 s turn drain, a runtime's 5 s SIGTERM grace and the 5 s provider
#: shutdown fan-out), so it cuts a close that is held, not one that is slow.
RESTART_SESSION_CLOSE_SECS = GRACEFUL_SHUTDOWN_SECS * 2
