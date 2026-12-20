"""Seam-supplied pre-launch checks for CLI commands.

``run_preflight_checks`` runs a sequence of already-resolved callables before
the ``gateway`` and ``token`` commands do any real work.  The public edition
supplies none (``DefaultIdentityProvider.preflight_checks()`` returns ``[]``),
so standalone startup is byte-identical to before; a companion returns its own
checks (e.g. an SSO-session freshness probe that prompts the user to refresh)
from its ``IdentityProvider.preflight_checks()``.

Checks are **callables sourced from the composed PlatformContext only** —
never ``module:function`` strings resolved from config.  An agent-writable
config that imported arbitrary callables at next start would be a code-exec
escalation, so no string-import machinery exists here by design.

A check may print to stderr or prompt the user.  ``SystemExit`` propagates so
a check can abort the launch; every other exception is logged and swallowed
per check so a broken check never blocks startup.

``expired_host_credential`` is the same seam's check before unattended work: the
cron callback asks it before a scheduled agent turn starts, and waits at most
``_CREDENTIAL_FRESHNESS_TIMEOUT_SECS`` for the answer, less when the run's own
budget is shorter.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import threading
import time
from typing import TYPE_CHECKING, Callable, Optional, Sequence

from kiro_crew.platform import current_context, safe_context_call

if TYPE_CHECKING:
    from kiro_crew.platform.interfaces import CredentialFreshness

logger = logging.getLogger(__name__)

#: How long the cron callback waits for the host sign-in reading. A probe that
#: has not answered by then holds nothing, so a wedged probe cannot stall a
#: scheduled run's start or spend its wake budget.
_CREDENTIAL_FRESHNESS_TIMEOUT_SECS = 10.0


def run_preflight_checks(checks: Optional[Sequence[Callable[[], None]]] = None) -> None:
    """Execute each pre-launch check in *checks*, in order.

    Parameters
    ----------
    checks:
        Already-resolved zero-argument callables.  If ``None``, the list is
        sourced from ``current_context().identity.preflight_checks()`` through
        the canonical ``safe_context_call`` helper (fallback ``[]``), so a
        transient context/adapter failure can never block standalone
        ``gateway``/``token`` startup — while a ``PlatformCompositionError``
        (a non-standalone host that could not compose its companion) still
        propagates fail-closed.

    ``SystemExit`` from a check propagates (a check may abort the launch);
    any other exception is logged and swallowed per check.
    """
    if checks is None:
        no_checks: list[Callable[[], None]] = []
        checks = safe_context_call(
            lambda: list(current_context().identity.preflight_checks()),
            fallback=no_checks,
            log_message="identity.preflight_checks unavailable; skipping preflight",
        )

    for check in checks:
        try:
            check()
        except SystemExit:
            raise  # allow a check to abort the launch
        except Exception:
            name = getattr(check, "__qualname__", repr(check))
            logger.warning("preflight check %s failed", name, exc_info=True)


#: The ``has_host_sign_in`` probe still running, if any, and the outcome slot it fills.
#: Every caller while it runs waits on this one probe instead of starting another.
_host_sign_in_probe: Optional[tuple[threading.Thread, dict[str, object]]] = None
#: The last answer a probe gave, and when (epoch seconds), for a caller whose wait runs out.
_host_sign_in_last: Optional[tuple[bool, float]] = None
_host_sign_in_probe_lock = threading.Lock()


def has_host_sign_in() -> bool:
    """Whether this edition's tools sign in with the host's own credential at all.

    True when ``credential_freshness()`` gives any reading (the public default
    gives ``None``). Offers ``CronJob.wait_for_host_sign_in`` to agents and on
    the Schedule page only where it means something. A probe that fails reads
    as False. One probe runs at a time per process: a call made while one runs
    waits for that probe's answer. A call that waits
    ``_CREDENTIAL_FRESHNESS_TIMEOUT_SECS`` (the bound ``expired_host_credential``
    keeps) without an answer gets the last answer a probe gave, or False when
    none has answered yet, so a wedged probe cannot stall a job listing; its
    thread is left to finish on its own. Not cached otherwise: a companion
    caches its own reading.
    """
    outcome = _host_sign_in_outcome()
    if outcome is None:
        last = _host_sign_in_last
        logger.warning(
            "the host sign-in check gave no answer within %ss; using %s",
            _CREDENTIAL_FRESHNESS_TIMEOUT_SECS,
            "no earlier answer" if last is None else f"the answer read at {last[1]:.0f}",
        )
        return False if last is None else last[0]
    return outcome.get("reading") is not None


def host_sign_in_expired_now() -> Optional[bool]:
    """Whether the host sign-in reads expired right now, or ``None`` with no answer.

    The same bounded probe as ``has_host_sign_in``. ``None`` when the probe
    did not answer within ``_CREDENTIAL_FRESHNESS_TIMEOUT_SECS`` or gave no
    reading, so a caller can keep what it showed before instead of guessing.
    """
    outcome = _host_sign_in_outcome()
    reading = None if outcome is None else outcome.get("reading")
    if reading is None:
        return None
    return bool(reading.expired)  # type: ignore[attr-defined]


def host_sign_in_probe_pending() -> bool:
    """Whether a host sign-in probe is still running, so a caller that already waited the bound need not wait again."""
    running = _host_sign_in_probe
    return running is not None and running[0].is_alive()


def _host_sign_in_outcome() -> Optional[dict[str, object]]:
    """Wait for the running probe (or start one); its outcome, or ``None`` past the bound."""
    # Callers are synchronous (a listing's worker thread, tools/list), so the
    # probe runs on a daemon thread of its own, in the context of the call that
    # started it.
    global _host_sign_in_probe
    with _host_sign_in_probe_lock:
        running = _host_sign_in_probe
        if running is not None and running[0].is_alive():
            worker, outcome = running
        else:
            worker, outcome = _start_host_sign_in_probe()
            _host_sign_in_probe = (worker, outcome)
    worker.join(_CREDENTIAL_FRESHNESS_TIMEOUT_SECS)
    if worker.is_alive():
        return None
    if "error" in outcome:
        raise outcome["error"]  # type: ignore[misc]
    return outcome


def _start_host_sign_in_probe() -> tuple[threading.Thread, dict[str, object]]:
    """Start one probe thread; it fills its outcome slot and the last known answer."""
    outcome: dict[str, object] = {}
    ctx = contextvars.copy_context()

    def _probe() -> None:
        global _host_sign_in_last
        try:
            reading = ctx.run(
                safe_context_call,
                lambda: current_context().identity.credential_freshness(),
                fallback=None,
                log_message="identity.credential_freshness unavailable; no host sign-in offered",
            )
        except BaseException as exc:  # a PlatformCompositionError still fails closed
            outcome["error"] = exc
            return
        outcome["reading"] = reading
        with _host_sign_in_probe_lock:
            # Only the current probe publishes: one whose slot was cleared (a
            # test floor's reset) does not overwrite a later answer.
            current = _host_sign_in_probe
            if current is not None and current[1] is outcome:
                _host_sign_in_last = (reading is not None, time.time())

    worker = threading.Thread(target=_probe, name="host-sign-in-probe", daemon=True)
    worker.start()
    return worker, outcome


async def expired_host_credential(
    budget: Optional[float] = None,
) -> Optional["CredentialFreshness"]:
    """The host sign-in reading when it says expired, else ``None``.

    Read from ``current_context().identity.credential_freshness()`` on a worker
    thread, since a companion's probe may run a subprocess. Through
    ``safe_context_call`` (fallback ``None``): a probe that fails holds nothing,
    while a ``PlatformCompositionError`` still propagates fail-closed. A probe
    that does not answer within ``_CREDENTIAL_FRESHNESS_TIMEOUT_SECS``, or within
    *budget* seconds when that is shorter, holds nothing either; its thread is
    left to finish on its own.
    """
    probe = asyncio.to_thread(
        safe_context_call,
        lambda: current_context().identity.credential_freshness(),
        fallback=None,
        log_message="identity.credential_freshness unavailable; not holding the run",
    )
    timeout = _CREDENTIAL_FRESHNESS_TIMEOUT_SECS
    if budget is not None:
        timeout = min(timeout, budget)
    try:
        reading = await asyncio.wait_for(probe, timeout=timeout)
    except asyncio.TimeoutError:
        logger.warning(
            "the host sign-in check gave no answer within %ss; not holding the run",
            timeout,
        )
        return None
    return reading if reading is not None and reading.expired else None
