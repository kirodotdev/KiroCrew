"""Cross-process provider admission with explicit, optional quota groups.

No inferred account identity or quota; absent configuration retains the old
utility-only guard. Stable OS locks are owned by live dispatch, not a PID/TTL
estimate. Reserved capacity is not strict FIFO or preemptive priority.
"""
from __future__ import annotations

import hashlib
import json
import time
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..paths import app_home
from ..provider_products import commercial_execution_rejection
from .base import ProviderError, ProviderInterrupted
from ..state_io import _file_transaction_lock, _require_owned_paths

UTILITY_SLOTS = 2
UTILITY_MAX_WAIT_SECONDS = 15.0
_POLL_SECONDS = 0.1


class LocalAdmissionError(ProviderError):
    """No upstream request was dispatched; never cool or retry the provider."""

    category = "local_capacity"
    retryable = False
    transport_phase = "local_admission"

    def __init__(self, reason: str, wait_ms: float) -> None:
        super().__init__(reason, failover_allowed=False)
        self.local_queue_ms = wait_ms
        self.reason_code = {
            "local provider admission policy invalid": "local_policy_invalid",
            "local provider admission state unavailable": "local_state_unavailable",
            "local provider request queue capacity reached": "queue_limit_reached",
        }.get(reason, "local_admission_failed")


class LocalAdmissionInterrupted(ProviderInterrupted):
    """A host interruption before entering the adapter, with a local clock."""

    transport_phase = "local_admission"

    def __init__(self, wait_ms: float) -> None:
        super().__init__("")
        self.local_queue_ms = wait_ms


@dataclass(frozen=True)
class UtilityAdmission:
    wait_ms: float
    slots: int = UTILITY_SLOTS
    scope: str = "configured_connection"
    foreground_reserved: int = 0


@dataclass(frozen=True)
class QuotaGroup:
    id: str
    connections: tuple[str, ...]
    max_in_flight: int
    foreground_reserved: int


_POLICY_NAME = "provider_admission_policy.json"
_MAX_POLICY_BYTES = 65536


def _owned(home: Path, *paths: Path) -> None:
    for path in paths:
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise PermissionError("redirected provider admission path")
    _require_owned_paths(home, *paths)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate admission policy key")
        result[key] = value
    return result


def _identifier(value: Any) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= 128
            and value == value.strip() and all(c.isprintable() for c in value))


def _configured_group(provider: Any) -> QuotaGroup | None:
    """Read a bounded app-owned policy; no account credentials are inspected.

    Explicitly malformed configuration is a local failure, not an implicit
    unlimited quota. Edit only with all BYO/Crew processes stopped.
    """
    home = app_home()
    path = home / "data" / _POLICY_NAME
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    _owned(home, home, path.parent, path)
    if not path.is_file():
        raise ValueError("invalid admission policy path")
    with path.open("rb") as handle:
        data = handle.read(_MAX_POLICY_BYTES + 1)
    if len(data) > _MAX_POLICY_BYTES:
        raise ValueError("admission policy too large")
    raw = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique_object)
    if (not isinstance(raw, dict) or set(raw) != {"version", "groups"}
            or type(raw["version"]) is not int or raw["version"] != 1
            or not isinstance(raw["groups"], list) or len(raw["groups"]) > 128):
        raise ValueError("invalid admission policy schema")
    ids: set[str] = set()
    connections: set[str] = set()
    selected = None
    for row in raw["groups"]:
        if (not isinstance(row, dict)
                or set(row) != {"id", "connections", "max_in_flight", "foreground_reserved"}):
            raise ValueError("invalid admission group schema")
        group_id, members = row["id"], row["connections"]
        limit, reserve = row["max_in_flight"], row["foreground_reserved"]
        if (not _identifier(group_id) or group_id in ids or not isinstance(members, list)
                or not 1 <= len(members) <= 128 or not all(_identifier(m) for m in members)
                or len(set(members)) != len(members) or connections.intersection(members)
                or type(limit) is not int or not 1 <= limit <= 32
                or type(reserve) is not int or not 0 <= reserve < limit):
            raise ValueError("invalid or overlapping admission group")
        ids.add(group_id)
        connections.update(members)
        if provider.id in members:
            selected = QuotaGroup(group_id, tuple(members), limit, reserve)
    return selected


def is_utility_round(session: Any, *, role: str, tools: list[dict[str, Any]]) -> bool:
    agent = getattr(session, "agent", None)
    return (role == "lead" and getattr(session, "active_workload", "chat") == "background"
            and getattr(agent, "agent_id", "") == "kirocrew-lite"
            and bool(getattr(agent, "explicit_zero_tools", False))
            and not getattr(agent, "allowed_tools", ()) and not tools)


def _targets(provider: Any) -> tuple[Path, ...]:
    home = app_home()
    # Connection ID is stable across model choices and credential revisions.
    # Separate configured connections are intentionally not inferred to share
    # an account; no API key, endpoint URL or prompt enters the lock filename.
    key = hashlib.sha256(str(provider.id).encode("utf-8")).hexdigest()
    root = home / "data" / "provider_admission" / key
    targets = tuple(root / f"utility-{i}" for i in range(UTILITY_SLOTS))
    _owned(home, home, home / "data", root.parent, root,
           *(p.with_name(p.name + ".lock") for p in targets))
    return targets


def _group_targets(group: QuotaGroup, utility: bool) -> tuple[Path, ...]:
    home = app_home()
    key = hashlib.sha256(group.id.encode("utf-8")).hexdigest()
    root = home / "data" / "provider_admission" / ("group-" + key)
    # Utilities cannot occupy reserved slots; foreground can use all slots,
    # trying reserved ones first to avoid unnecessarily blocking utilities.
    count = min(UTILITY_SLOTS, group.max_in_flight - group.foreground_reserved) if utility else group.max_in_flight
    indices = range(count) if utility else range(count - 1, -1, -1)
    targets = tuple(root / f"slot-{i}" for i in indices)
    _owned(home, home, home / "data", root.parent, root,
           *(p.with_name(p.name + ".lock") for p in targets))
    return targets


@contextmanager
def utility_admission(provider: Any, *, enabled: bool, interrupt: Callable[[], bool],
                      max_wait: float = UTILITY_MAX_WAIT_SECONDS,
                      observe: Callable[[str, float], None] | None = None) -> Iterator[UtilityAdmission | None]:
    """Legacy per-connection utility guard; foreground passes through."""
    if not enabled:
        yield None
        return
    with _admit(lambda: _targets(provider), interrupt=interrupt, max_wait=max_wait,
                observe=observe) as admission:
        yield admission


@contextmanager
def provider_admission(provider: Any, *, utility: bool, interrupt: Callable[[], bool],
                       max_wait: float = UTILITY_MAX_WAIT_SECONDS,
                       observe_utility: Callable[[str, float], None] | None = None,
                       observe_group: Callable[[str, float, QuotaGroup | None], None] | None = None
                       ) -> Iterator[UtilityAdmission | None]:
    """Single admission boundary for all normal provider rounds.

    Configured groups replace the old utility guard (the group utility subset
    already enforces its two-slot ceiling). This prevents holding one lease
    while waiting for another. No group means exactly the previous behavior.
    """
    def report(state: str, elapsed: float, group: QuotaGroup | None) -> None:
        if observe_group is not None:
            try:
                observe_group(state, elapsed, group)
            except Exception:
                pass

    if interrupt():
        report("cancelled_before_dispatch", 0.0, None)
        raise LocalAdmissionInterrupted(0.0)
    try:
        group = _configured_group(provider)
    except (OSError, ValueError, RuntimeError, RecursionError) as exc:
        report("local_policy_invalid", 0.0, None)
        raise LocalAdmissionError("local provider admission policy invalid", 0.0) from exc
    if group is None:
        with utility_admission(provider, enabled=utility, interrupt=interrupt,
                               max_wait=max_wait, observe=observe_utility) as admission:
            yield admission
        return
    with _admit(lambda: _group_targets(group, utility), interrupt=interrupt,
                max_wait=max_wait, observe=lambda state, ms: report(state, ms, group),
                scope="explicit_quota_group", reserve=group.foreground_reserved) as admission:
        yield admission


@contextmanager
def _admit(target_factory: Callable[[], tuple[Path, ...]], *, interrupt: Callable[[], bool],
           max_wait: float, observe: Callable[[str, float], None] | None,
           scope: str = "configured_connection", reserve: int = 0) -> Iterator[UtilityAdmission]:
    """Shared bounded, cancel-aware lease primitive for both admission scopes."""
    start = time.monotonic()
    deadline = start + max(0.0, min(float(max_wait), UTILITY_MAX_WAIT_SECONDS))

    def elapsed() -> float:
        return (time.monotonic() - start) * 1000.0

    def report(state: str) -> None:
        if observe is not None:
            try:
                observe(state, elapsed())
            except Exception:
                pass  # Optional diagnostics cannot disrupt admission or cleanup.

    def check_cancel() -> None:
        if interrupt():
            report("cancelled_before_dispatch")
            raise LocalAdmissionInterrupted(elapsed())

    check_cancel()
    try:
        targets = target_factory()
    except (OSError, ValueError, RuntimeError) as exc:
        report("local_state_unavailable")
        raise LocalAdmissionError("local provider admission state unavailable", elapsed()) from exc
    queued = False
    while True:
        check_cancel()
        for target in targets:
            check_cancel()
            lease = _file_transaction_lock(target, timeout=0.0)
            try:
                lease.__enter__()
            except TimeoutError:
                continue
            except (OSError, ValueError, RuntimeError) as exc:
                report("local_state_unavailable")
                raise LocalAdmissionError("local provider admission state unavailable", elapsed()) from exc
            try:
                # Cancellation can race the last slot becoming available.
                check_cancel()
                wait_ms = elapsed()
                report("admitted")
                check_cancel()
                yield UtilityAdmission(wait_ms, len(targets), scope, reserve)
            finally:
                # The transaction context closes the OS handle even if its
                # explicit unlock raises. Cleanup must not mask provider result.
                try:
                    lease.__exit__(None, None, None)
                except OSError:
                    report("release_error")
            return
        if not queued:
            report("queued")
            queued = True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            check_cancel()
            report("queue_limit_reached")
            raise LocalAdmissionError("local provider request queue capacity reached", elapsed())
        time.sleep(min(remaining, _POLL_SECONDS))


@dataclass
class _DispatchTicket:
    provider: Any
    thread_id: int
    purpose: str = "unspecified"
    consumed: bool = False
    active: bool = True


_DISPATCH_TICKET: ContextVar[_DispatchTicket | None] = ContextVar("provider_dispatch_ticket", default=None)


@contextmanager
def admitted_dispatch(provider: Any, *, purpose: str = "unspecified") -> Iterator[None]:
    """Single-use handoff from the round runner holding an admission lease.

    Scoped only to its synchronous call, never to tool callbacks or new worker
    threads. A reentrant/second request must independently acquire admission.
    """
    ticket = _DispatchTicket(provider, threading.get_ident(), purpose)
    token = _DISPATCH_TICKET.set(ticket)
    try:
        yield
    finally:
        ticket.active = False
        _DISPATCH_TICKET.reset(token)


@contextmanager
def registry_admission(provider: Any, interrupt: Callable[[], bool] | None = None) -> Iterator[UtilityAdmission | None]:
    """Guard registry callers that bypass the lead round (workers, review,
    compaction, specialists). No additional lease for the already admitted call.
    Only the host-proven utility classification is eligible for low priority.
    """
    ticket = _DISPATCH_TICKET.get()
    valid_ticket = (ticket is not None and ticket.active and not ticket.consumed
                    and ticket.provider is provider and ticket.thread_id == threading.get_ident())
    if valid_ticket:
        ticket.consumed = True
    rejection = commercial_execution_rejection(provider, ticket.purpose if valid_ticket else "unspecified")
    if rejection:
        error = ProviderError(rejection, failover_allowed=False)
        error.category = "policy"
        error.reason_code = "commercial_purpose_not_authorized"
        raise error
    if valid_ticket:
        if interrupt is not None and interrupt():
            raise ProviderInterrupted("")
        yield
        return
    with provider_admission(provider, utility=False, interrupt=interrupt or (lambda: False)) as admission:
        yield admission
