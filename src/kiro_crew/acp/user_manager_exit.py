"""Start an agent again when its scope was refused because the user manager was exiting.

Every scoped spawn asks the account's user systemd manager for a transient scope
(``sandbox_slice.cgroup_scope_argv``). When logind stops that manager (the account's
last logout with linger off, a restart of ``user@<uid>.service``,
``loginctl terminate-user``), it kills the runtimes in its scopes, and for the few
seconds its exit runs, and for a moment after it, no new scope can be made:
``systemd-run`` exits 1 before it runs the agent. A killed chat's recovery respawns
inside exactly that window, so it fails at scope admission, although a start a few
seconds later works: under the next manager, or unscoped once the manager is gone
(the probe's existing fallback).

What ``systemd-run`` prints then depends on how far the exit got (a transaction
refused as destructive, a bus that refuses or is gone, a job cancelled), so
the refusal is not recognised by its words. It is recognised by what it means: the
start died during scope admission, before the agent ran in its scope, and the user
manager is not up (:func:`manager_unavailable`). A scope refused by a manager that
is up (a bad property, a cgroup limit, a policy) is not this case and is not retried.
:func:`settle` then waits, under a bound, while the manager reports ``stopping``.
Both start drivers start once more: ``AcpRuntime`` through
:func:`spawn_riding_out_manager_exit`, and ``AcpClient`` in the retry its
``ensure_ready`` already makes.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeDead

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime

logger = logging.getLogger("kiro_crew.acp.runtime")

#: ``is-system-running`` words of a manager that is up and answering. Any other word,
#: or none (no bus), is a manager that cannot make a scope now.
MANAGER_UP_STATES = frozenset({"running", "degraded"})

#: How long :func:`settle` waits for an exiting manager to finish. A manager stops
#: its units in parallel; one seen with every chat and MCP server in it took 6 s.
SETTLE_BOUND_S = 30.0
_SETTLE_POLL_S = 0.25
_STATE_TIMEOUT_S = 5.0

SETTLED = "settled"
NOT_EXITING = "not_exiting"
BOUND = "bound"


def manager_state() -> str:
    """``systemctl --user is-system-running``'s word, or ``""`` when it gave none."""
    # Deferred: platform_compat is heavy, and only a refused start pays for it.
    from kiro_crew.platform_compat import trusted_system_bin
    from kiro_crew.subprocess_utf8 import UTF8_TEXT

    systemctl = trusted_system_bin("systemctl")
    if systemctl is None:
        return ""
    try:
        res = subprocess.run(
            [systemctl, "--user", "is-system-running"],
            capture_output=True,
            timeout=_STATE_TIMEOUT_S,
            **UTF8_TEXT,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return (res.stdout or "").strip()


async def manager_unavailable(state: Callable[[], str] | None = None) -> bool:
    """Whether the user manager cannot make a scope now: stopping, starting, or gone.

    Read once, on a worker thread, only after a start died during scope admission.
    """
    return await asyncio.to_thread(state or manager_state) not in MANAGER_UP_STATES


def _expire_probe() -> None:
    from kiro_crew.sandbox_cgroup import expire_cgroup_scope_probe

    expire_cgroup_scope_probe()


async def settle(
    *,
    state: Callable[[], str] | None = None,
    expire: Callable[[], None] = _expire_probe,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    bound_s: float = SETTLE_BOUND_S,
    hard_refusal: Callable[[], str | None] | None = None,
) -> str:
    """Wait while the user manager reports ``stopping``; return how the wait ended.

    A manager that is not ``stopping`` at the first read is not exiting, and
    the wait is :data:`NOT_EXITING` at once. Otherwise the state is read again every
    :data:`_SETTLE_POLL_S` until it is anything else: gone (no bus, no word), or the
    next manager starting or running. That is :data:`SETTLED`, or :data:`BOUND` when
    the exit outlasts *bound_s*. Each read is one ``systemctl`` call on a worker
    thread, made only after a refused start. Every outcome then expires the cgroup
    probe's cached answer (``expire``): the refusal says the manager changed, a dead
    manager's socket files can outlive it, and the retry must see that it is gone,
    or that the next one runs, even when it was gone before the first read.

    Every start after a refused scope goes through here, so this is also where Shared
    Crew's hard-limit mode holds: with ``dashboard.shared_crew.hard_limits`` on and no
    scope possible now (:func:`hard_mode_refusal_now`), the wait raises
    :class:`~kiro_crew.shared_crew.containment.ContainmentUnavailable` instead of
    returning, so no retry starts an agent without its limits.
    """
    outcome = NOT_EXITING
    read = state or manager_state
    if await asyncio.to_thread(read) == "stopping":
        began, outcome = clock(), BOUND
        while clock() - began < bound_s:
            await sleep(_SETTLE_POLL_S)
            if await asyncio.to_thread(read) != "stopping":
                outcome = SETTLED
                break
    # Off the loop: the expiry takes the probe's lock, which a probe refresh holds.
    await asyncio.to_thread(expire)
    reason = await asyncio.to_thread(hard_refusal or hard_mode_refusal_now)
    if reason is not None:
        from kiro_crew.shared_crew.containment import ContainmentUnavailable

        raise ContainmentUnavailable(reason)
    return outcome


def hard_mode_refusal_now() -> str | None:
    """Hard mode's refusal for a start after a refused scope, or ``None``.

    Read fresh, not from the admission service's last report, which can predate the
    manager's exit: the config says whether hard mode is on, and the cgroup probe
    (just expired by :func:`settle`) whether a scope can be made now. A config that
    cannot be read refuses: a refusal costs only the retry, an unscoped start costs
    the limits.
    """
    try:
        from kiro_crew.config.sections_shared_crew import load_shared_crew_config

        hard = load_shared_crew_config().hard_limits
    except Exception:  # noqa: BLE001 - fail closed on any config error
        return "hard_limits: the Shared Crew config could not be read"
    if not hard:
        return None
    from kiro_crew.sandbox_cgroup import _probe_cgroup_scope

    available, why = _probe_cgroup_scope()
    return (
        None if available else f"hard_limits: no cgroup scope after the user manager exit ({why})"
    )


async def spawn_riding_out_manager_exit(runtime: AcpRuntime) -> None:
    """``runtime._spawn_admitted()``, started once more after a refused scope.

    Only an :class:`AcpRuntimeDead` that ``_admit_scope`` marked
    ``scope_start_refused`` is retried: the agent never ran, so a second start
    repeats no work. The retry waits for the manager to settle (:func:`settle`), and
    runs only after :meth:`~AcpRuntime._revive_after_failed_start` cleared the first
    start's death, and never on a remote-workspace handle, whose relay the failed
    start closed. A second refusal propagates, with the sandbox's own words for a
    user manager that is not running appended, so the error says how to keep it.
    """
    try:
        await runtime._spawn_admitted()
    except AcpRuntimeDead as first:
        # A remote-workspace handle's failed start closed its relay, so the next
        # handle must retry, as the engine retries in ``runtime_spawn_entry`` do.
        if not first.scope_start_refused or getattr(runtime, "_remote_workspace", None):
            raise
        outcome = await settle()
        if not await runtime._revive_after_failed_start():
            logger.warning(
                "acp_cold_start stage=scope_refused outcome=not_retried settle=%s: the failed "
                "start left a child or a reply task this runtime could not confirm stopped",
                outcome,
            )
            raise
        logger.info("acp_cold_start stage=scope_refused outcome=retry settle=%s", outcome)
        try:
            await runtime._spawn_admitted()
        except AcpRuntimeDead as second:
            if not second.scope_start_refused:
                raise
            from kiro_crew.sandbox_cgroup import _CGROUP_LINGER_REMEDY

            again = AcpRuntimeDead(f"{second}; {_CGROUP_LINGER_REMEDY}")
            again.scope_start_refused = True
            raise again from second
