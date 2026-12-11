"""Dev Fleet's reads of the user service manager pods run under, and its pinned teardown.

Kiro Crew's sandbox does not let a sandboxed process reach the user service manager,
and the Dev Fleet backend is sandboxed. So in the backend each call here goes to the
gateway's ``POST /api/apps/dev-fleet/pod-relay`` (:mod:`gateway_routes`), which runs
the same ``kiro_crew.pod.runtime`` call as its own; in the gateway, where no relay is
installed, it runs in this process. ``server.main`` installs the relay
(:func:`install_relay`).

Every call is synchronous, the shape of the ``rt`` call it replaces, and is made from
an executor thread, as those were: the relay waits for the gateway's answer on the
backend's event loop, so a call made ON that loop is refused instead of deadlocking.

A relay that cannot answer raises :class:`~kiro_crew.pod.runtime.PodError`, never
``PodBackendAbsent``: "no service manager" lets a removal go ahead without stopping
a pod, so only the gateway's own answer may say it.

What the relay admits starts nothing: reads (active pods, one unit's state, the
resource properties of running pods, a pod's journal), the backend probe, and the
teardown of a pod pinned to a checkout the caller names (:func:`reclaim`), which is
what removing that checkout's worktree does. Starting a pod runs a checkout's code
outside the sandbox, so only the owner's own request starts one
(``gateway_routes``' page routes).
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.apps.builtins.dev_fleet import runtime
from kiro_crew.pod.config import SYSTEMCTL_STOP_WAIT_SECS

#: ``(op, args) -> answer``: the gateway's JSON answer for one relayed call.
Relay = Callable[[str, dict[str, Any]], dict[str, Any]]
_relay: Relay | None = None

#: Most pods a resource read names.
_MAX_NAMES = 256
#: Most journal lines a relayed log read returns.
_MAX_JOURNAL_LINES = 2000


def install_relay(relay: Relay | None) -> None:
    """Route every call here through *relay*; ``None`` runs them in this process."""
    global _relay
    _relay = relay


def relay_installed() -> bool:
    return _relay is not None


def _relayed(op: str, args: dict[str, Any]) -> Any:
    """The value the gateway answered for *op*, or its refusal raised as the pod error."""
    assert _relay is not None
    answer = _relay(op, args)
    if answer.get("ok") is True:
        return answer.get("value")
    error = str(answer.get("error") or "the gateway's pod relay did not answer")
    if answer.get("error_type") == "absent":
        raise runtime.rt.PodBackendAbsent(error)
    raise runtime.rt.PodError(error)


def active_names(cfg: Any) -> set[str]:
    """``rt.active_names``: the worktree names with an active pod unit."""
    if _relay is None:
        return runtime.rt.active_names(cfg)
    value = _relayed("active_names", {})
    if not isinstance(value, list) or not all(isinstance(n, str) for n in value):
        raise runtime.rt.PodError("the gateway's pod relay returned an unexpected shape")
    return set(value)


def unit_state(cfg: Any, name: str) -> tuple[str, int]:
    """``rt.unit_state``: one pod unit's ``(ActiveState, NRestarts)``."""
    if _relay is None:
        return runtime.rt.unit_state(cfg, name)
    value = _relayed("unit_state", {"name": name})
    if (
        not isinstance(value, list)
        or len(value) != 2
        or not isinstance(value[0], str)
        or not isinstance(value[1], int)
        or isinstance(value[1], bool)
    ):
        raise runtime.rt.PodError("the gateway's pod relay returned an unexpected shape")
    return value[0], value[1]


def require_backend() -> None:
    """``rt.require_backend``: raises unless the pod service manager answers."""
    if _relay is None:
        runtime.rt.require_backend()
        return
    _relayed("require_backend", {})


def show_units(cfg: Any, names: list[str], props: tuple[str, ...] | list[str]) -> str:
    """``systemctl --user show`` of *names*' pod units for *props*: its stdout."""
    if _relay is None:
        units = [runtime.rt.pod_unit(cfg, n) for n in names]
        prop_args: list[str] = []
        for prop in props:
            prop_args.extend(["-p", prop])
        return runtime.rt.systemctl("show", *units, *prop_args, timeout=10).stdout or ""
    value = _relayed("show_units", {"names": list(names), "props": list(props)})
    if not isinstance(value, str):
        raise runtime.rt.PodError("the gateway's pod relay returned an unexpected shape")
    return value


def orphan_homes(cfg: Any) -> list[str]:
    """``rt.orphan_homes``: the pod HOMEs on disk that no live pod uses."""
    if _relay is None:
        return runtime.rt.orphan_homes(cfg)
    value = _relayed("orphan_homes", {})
    if not isinstance(value, list) or not all(isinstance(n, str) for n in value):
        raise runtime.rt.PodError("the gateway's pod relay returned an unexpected shape")
    return value


def health(cfg: Any, name: str, port: int, timeout: int = 3) -> int:
    """``rt.health``: pod *name*'s health status on *port*, its owner checked by its unit."""
    if _relay is None:
        return runtime.rt.health(cfg, name, port, timeout)
    value = _relayed("health", {"name": name, "port": port, "timeout": timeout})
    if not isinstance(value, int) or isinstance(value, bool):
        raise runtime.rt.PodError("the gateway's pod relay returned an unexpected shape")
    return value


def recent_journal(cfg: Any, name: str, lines: int = 30) -> str:
    """``rt.recent_journal``: the tail of one pod's log."""
    if _relay is None:
        return runtime.rt.recent_journal(cfg, name, lines)
    value = _relayed("recent_journal", {"name": name, "lines": lines})
    if not isinstance(value, str):
        raise runtime.rt.PodError("the gateway's pod relay returned an unexpected shape")
    return value


def reclaim(
    cfg: Any, name: str, expected_checkout: str, *, require_missing_checkout: bool = False
) -> tuple[str, str]:
    """``worktree_ops_pods._reclaim_pod_locked``, run whole where it can stop the unit.

    Relayed as one call, never as a lock held here around a relayed stop: the pod's
    name lock is a flock the gateway's stop takes again, so holding it here would
    block the very stop this waits on.
    """
    if _relay is None:
        from kiro_crew.apps.builtins.dev_fleet.worktree_ops_pods import _reclaim_pod_locked

        return _reclaim_pod_locked(
            cfg, name, expected_checkout, require_missing_checkout=require_missing_checkout
        )
    value = _relayed(
        "reclaim",
        {
            "name": name,
            "expected_checkout": expected_checkout,
            "require_missing_checkout": require_missing_checkout,
        },
    )
    if (
        not isinstance(value, list)
        or len(value) != 2
        or not all(isinstance(v, str) for v in value)
        or value[0] not in ("reclaimed", "handed_over", "foreign", "failed")
    ):
        raise runtime.rt.PodError("the gateway's pod relay returned an unexpected shape")
    return value[0], value[1]


#: How long the backend waits for each relayed call. A teardown waits for the unit's
#: stop, as ``kirocrew pod down`` does; every other call is one quick query.
RECLAIM_TIMEOUT_SECS = SYSTEMCTL_STOP_WAIT_SECS + 45
QUERY_TIMEOUT_SECS = 30


def timeout_for(op: str) -> int:
    return RECLAIM_TIMEOUT_SECS if op == "reclaim" else QUERY_TIMEOUT_SECS


def thread_relay(
    call: Callable[[str, dict[str, Any], int], Any], loop: asyncio.AbstractEventLoop
) -> Relay:
    """A :data:`Relay` that runs the coroutine ``call(op, args, timeout)`` on *loop*.

    The calls here are made from executor threads; the HTTP client lives on the
    backend's loop, so each call is handed to it and waited for. A call made on that
    loop's own thread would wait for itself, so it is refused.
    """

    def _relay_call(op: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            raise runtime.rt.PodError(
                f"the pod relay call {op!r} was made on the event loop; run it off the loop"
            )
        timeout = timeout_for(op)
        future = asyncio.run_coroutine_threadsafe(call(op, args, timeout), loop)
        try:
            # A margin over the HTTP call's own bound, so its answer wins the race.
            return future.result(timeout=timeout + 15)
        except Exception as exc:  # noqa: BLE001 - every failure is "no answer"
            future.cancel()
            return {
                "ok": False,
                "error_type": "relay",
                "error": f"the gateway's pod relay did not answer: {type(exc).__name__}",
            }

    return _relay_call


# -- the gateway's own service facts -----------------------------------------

#: ``(fresh) -> facts``: the ``service`` object of the gateway's pointer read, installed
#: by the sandboxed backend (``server.main``); ``None`` reads them in this process.
GatewayFacts = Callable[[bool], Awaitable["dict[str, Any] | None"]]
_gateway_facts: GatewayFacts | None = None

#: Said when the gateway's service facts cannot be read.
_FACTS_UNKNOWN_REASON = "the gateway's service state could not be read"


def install_gateway_facts(provider: GatewayFacts | None) -> None:
    """Read the gateway's service state from *provider*; ``None`` probes it here."""
    global _gateway_facts
    _gateway_facts = provider


async def _facts(*, fresh: bool = False) -> dict[str, Any] | None:
    assert _gateway_facts is not None
    try:
        return await _gateway_facts(fresh)
    except Exception:  # noqa: BLE001 - an unreadable gateway is "unknown", not a crash
        return None


async def gateway_service_active() -> bool:
    """Whether the gateway runs as a service a restart from here can drive."""
    if _gateway_facts is None:
        from kiro_crew.apps.builtins.dev_fleet import live

        return await live._gateway_service_active()
    facts = await _facts()
    return bool(facts and facts.get("active") is True)


async def gateway_service_reason() -> str | None:
    """Why the gateway service cannot be driven from here, or ``None`` when it can."""
    if _gateway_facts is None:
        from kiro_crew.apps.builtins.dev_fleet import live

        return await live._gateway_service_reason()
    facts = await _facts()
    if facts is None:
        return _FACTS_UNKNOWN_REASON
    if facts.get("active") is True:
        return None
    reason = facts.get("reason")
    return reason if isinstance(reason, str) and reason else _FACTS_UNKNOWN_REASON


async def gateway_start_id() -> str | None:
    """The running gateway's start identity, or ``None`` when it cannot be read."""
    if _gateway_facts is None:
        from kiro_crew.apps.builtins.dev_fleet import live

        return await live._cached_gateway_start_id()
    # Fresh: the restart handshake waits for this to change, so a cached pointer read
    # must not hold the old identity. The gateway answers it from its own brief cache.
    facts = await _facts(fresh=True)
    start_id = facts.get("start_id") if facts else None
    return start_id if isinstance(start_id, str) and start_id.isdigit() else None


def unconfigured_relay(reason: str) -> Relay:
    """A :data:`Relay` for a backend that has no gateway to ask: every call is refused."""

    def _refuse(op: str, args: dict[str, Any]) -> dict[str, Any]:
        return {"ok": False, "error_type": "relay", "error": reason}

    return _refuse


# -- the gateway side --------------------------------------------------------


class RelayRefused(ValueError):
    """A relayed call whose op or arguments this module does not admit."""


def _name(args: dict[str, Any]) -> str:
    name = args.get("name")
    if not isinstance(name, str):
        raise RelayRefused("'name' must be a string")
    try:
        return runtime.rt.validate_name(name)
    except runtime.rt.PodError as exc:
        raise RelayRefused(str(exc)) from exc


def _admitted(op: str, args: object) -> Callable[[Any], Any]:
    """The local call for one relayed *op*, its arguments checked; raises :class:`RelayRefused`."""
    if not isinstance(args, dict):
        raise RelayRefused("'args' must be an object")
    if op == "active_names":
        return lambda cfg: sorted(active_names(cfg))
    if op == "require_backend":
        return lambda cfg: require_backend()
    if op == "unit_state":
        name = _name(args)
        return lambda cfg: list(unit_state(cfg, name))
    if op == "orphan_homes":
        return lambda cfg: orphan_homes(cfg)
    if op == "health":
        name = _name(args)
        port, timeout = args.get("port"), args.get("timeout")
        if not (isinstance(port, int) and not isinstance(port, bool) and 0 < port < 65536):
            raise RelayRefused("'port' must be a TCP port number")
        if not (isinstance(timeout, int) and not isinstance(timeout, bool) and 0 < timeout <= 10):
            raise RelayRefused("'timeout' must be between 1 and 10 seconds")
        return lambda cfg: health(cfg, name, port, timeout)
    if op == "recent_journal":
        name = _name(args)
        lines = args.get("lines")
        if not (isinstance(lines, int) and not isinstance(lines, bool)):
            raise RelayRefused("'lines' must be an integer")
        if not 0 < lines <= _MAX_JOURNAL_LINES:
            raise RelayRefused(f"'lines' must be between 1 and {_MAX_JOURNAL_LINES}")
        return lambda cfg: runtime._redact(recent_journal(cfg, name, lines))
    if op == "show_units":
        names, props = args.get("names"), args.get("props")
        if not isinstance(names, list) or not 0 < len(names) <= _MAX_NAMES:
            raise RelayRefused(f"'names' must be a list of 1 to {_MAX_NAMES} pod names")
        checked = [_name({"name": n}) for n in names]
        # Only the fleet view's own resource properties: none of them carries a
        # credential, so the answer returns none by construction.
        from kiro_crew.apps.builtins.dev_fleet.fleet_state import _POD_RES_PROPS

        if not isinstance(props, list) or not props:
            raise RelayRefused("'props' must be a non-empty list of unit properties")
        if not all(isinstance(p, str) and p in _POD_RES_PROPS for p in props):
            raise RelayRefused("each property must be one the fleet view reads")
        return lambda cfg: show_units(cfg, checked, props)
    if op == "reclaim":
        name = _name(args)
        checkout = args.get("expected_checkout")
        missing = args.get("require_missing_checkout")
        if not isinstance(checkout, str) or "\x00" in checkout or not os.path.isabs(checkout):
            raise RelayRefused("'expected_checkout' must be an absolute path")
        if not isinstance(missing, bool):
            raise RelayRefused("'require_missing_checkout' must be a boolean")
        return lambda cfg: list(reclaim(cfg, name, checkout, require_missing_checkout=missing))
    raise RelayRefused(f"{op!r} is not a relayable pod call")


def run_relayed(op: object, args: object, cfg: Any) -> dict[str, Any]:
    """Run one relayed call in this process (the gateway): the answer the backend reads.

    Raises :class:`RelayRefused` for an op or argument it does not admit. Blocking:
    the caller runs it off the loop.
    """
    if _relay is not None:
        # The gateway never installs a relay; a process that did is not the gateway.
        raise RelayRefused("the pod relay runs in the gateway only")
    if not isinstance(op, str):
        raise RelayRefused("'op' must be a string")
    local = _admitted(op, args)
    try:
        return {"ok": True, "value": local(cfg)}
    except runtime.rt.PodBackendAbsent as exc:
        return {"ok": False, "error_type": "absent", "error": runtime._redact(str(exc))}
    except runtime.rt.PodError as exc:
        return {"ok": False, "error_type": "pod", "error": runtime._redact(str(exc))}
    except Exception as exc:  # noqa: BLE001 - a failed call is an answer, not a 500
        return {
            "ok": False,
            "error_type": "error",
            "error": runtime._redact(f"{type(exc).__name__}: {exc}"),
        }


__all__ = (
    "QUERY_TIMEOUT_SECS",
    "RECLAIM_TIMEOUT_SECS",
    "Relay",
    "RelayRefused",
    "active_names",
    "gateway_service_active",
    "gateway_service_reason",
    "gateway_start_id",
    "install_gateway_facts",
    "install_relay",
    "reclaim",
    "recent_journal",
    "relay_installed",
    "require_backend",
    "run_relayed",
    "show_units",
    "thread_relay",
    "timeout_for",
    "unconfigured_relay",
    "unit_state",
)
