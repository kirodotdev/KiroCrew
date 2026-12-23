"""The runner-pool metrics export: Prometheus text at ``/metrics``, JSON for scripts.

``GET /metrics`` answers a ``pcs_metrics_`` bearer token an admin minted
(``POST /api/v1/admin/metrics-tokens``); it reads nothing else. ``GET
/api/v1/metrics`` is the same numbers as JSON for an admin, which the portal's
Monitoring view reads, with each pool's wait p50 and p95 over the last hour.

Every series is labelled by pool (``pool`` id, ``pool_name``) and at most one
bounded label (a lease state, a runner state, a failure reason): never a person,
a lease or a folder, so a scrape leaks no member data and series stay few.

Gauges are read from the store at scrape time. Counters and the wait histogram
are rows the store bumps as things happen (:mod:`.store_metrics`), so every
server process sharing the database reports the same totals.
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from typing import Any, Iterable, Optional

from aiohttp import web

from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools.leases import ONLINE_SECONDS
from kiro_crew.kirocrew_server.pools.runner_routes import demand_of
from kiro_crew.kirocrew_server.pools.store_metrics import WAIT_BUCKETS, WAIT_METRIC
from kiro_crew.kirocrew_server.pools.store_pools import LEASE_PARKED, LEASE_WAITING

METRICS_PATH = "/metrics"
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
#: The window of the JSON's wait percentiles.
RECENT_SECONDS = 3600.0
LEASE_STATES_EXPORTED = ("waiting", "starting", "active", "held", "saving", "parked")
RUNNER_STATES = ("online", "busy", "draining", "offline")

_HELP: dict[str, tuple[str, str]] = {
    "pcs_leases": ("gauge", "Leases by pool and state."),
    "pcs_leases_waiting": ("gauge", "Leases waiting for a runner now."),
    "pcs_lease_oldest_wait_seconds": ("gauge", "Age of the longest-waiting lease."),
    "pcs_runners": ("gauge", "Runners by pool and state."),
    "pcs_runner_capacity_slots": ("gauge", "Lease slots of the pool's online runners."),
    "pcs_runner_used_slots": ("gauge", "Lease slots in use."),
    "pcs_pool_desired_runners": ("gauge", "Runners the scale endpoint asks for."),
    "pcs_snapshot_stored_bytes": ("gauge", "Bytes of every stored workspace snapshot."),
    WAIT_METRIC: ("histogram", "Time a lease waited for a runner, request to placement."),
    "pcs_lease_failures_total": ("counter", "Failed leases by reason."),
    "pcs_holds_expired_total": ("counter", "Holds that ran out."),
    "pcs_runners_lost_total": ("counter", "Runners that went quiet holding leases."),
    "pcs_snapshot_failures_total": ("counter", "Snapshot failures by direction."),
    "pcs_runner_token_rotations_total": ("counter", "Runner token rotations."),
    "pcs_runner_auth_failures_total": ("counter", "Runner calls refused for their token."),
}
#: The label each counter's stored ``label`` column is exported as.
_COUNTER_LABEL = {"pcs_lease_failures_total": "reason", "pcs_snapshot_failures_total": "direction"}


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _labels(pairs: Iterable[tuple[str, str]]) -> str:
    inner = ",".join(f'{k}="{_escape(v)}"' for k, v in pairs)
    return "{" + inner + "}" if inner else ""


def _number(value: float) -> str:
    if math.isinf(value):
        return "+Inf"
    return repr(int(value)) if float(value).is_integer() else repr(float(value))


def snapshot(ctx: ServerContext) -> dict[str, Any]:
    """Every pool's gauges, the counters and the recent waits (runs under the store)."""
    store = ctx.store
    now = ctx.clock()
    counts = store.lease_counts()
    parked: dict[str, int] = {}
    for lease in store.runner_leases(states=(LEASE_PARKED,), limit=100000):
        parked[lease.pool_id] = parked.get(lease.pool_id, 0) + 1
    oldest: dict[str, float] = {}
    for lease in store.runner_leases(states=(LEASE_WAITING,), limit=100000):
        for pool_id in lease.pools:
            age = max(0.0, now - lease.requested_at)
            oldest[pool_id] = max(oldest.get(pool_id, 0.0), age)
    load = store.runner_lease_load()
    recent: dict[str, list[float]] = {}
    for pool_id, _class, _kind, waited in store.waits_since(now - RECENT_SECONDS):
        recent.setdefault(pool_id, []).append(waited)
    pools = []
    for pool in store.pools():
        states = dict(counts.get(pool.id, {}))
        states.pop("all", None)
        if parked.get(pool.id):
            states[LEASE_PARKED] = parked[pool.id]
        runners: dict[str, int] = {state: 0 for state in RUNNER_STATES}
        capacity = used = 0
        for runner in store.runners():
            if runner.pool_id != pool.id or runner.status != "active":
                continue
            held = load.get(runner.id, 0)
            if now - runner.last_seen_at > ONLINE_SECONDS:
                runners["offline"] += 1
                continue
            runners["online"] += 1
            if runner.draining:
                runners["draining"] += 1
            else:
                capacity += runner.capacity
            if held:
                runners["busy"] += 1
            used += held
        demand = demand_of(ctx, pool.id)
        waits = sorted(recent.get(pool.id, []))
        pools.append(
            {
                "id": pool.id,
                "name": pool.name,
                "leases": {s: int(states.get(s, 0)) for s in LEASE_STATES_EXPORTED},
                "waiting": int(states.get(LEASE_WAITING, 0)),
                "oldest_wait_seconds": round(oldest.get(pool.id, 0.0), 1),
                "runners": runners,
                "capacity_slots": capacity,
                "used_slots": used,
                "desired_runners": demand.desired_runners if demand else 0,
                "wait_p50_seconds": _percentile(waits, 0.5),
                "wait_p95_seconds": _percentile(waits, 0.95),
                "waits_last_hour": len(waits),
            }
        )
    return {
        "pools": pools,
        "snapshot_stored_bytes": store.snapshot_bytes(),
        "counters": [
            {"name": n, "pool_id": p, "label": label, "value": v}
            for n, p, label, v in store.counters()
        ],
        "at": now,
    }


def _percentile(values: list[float], q: float) -> Optional[float]:
    if not values:
        return None
    if len(values) == 1:
        return round(values[0], 1)
    cuts = statistics.quantiles(values, n=100, method="inclusive")
    return round(cuts[min(98, max(0, int(q * 100) - 1))], 1)


def prometheus(data: dict[str, Any]) -> str:
    """``data`` (:func:`snapshot`) as the Prometheus text exposition format."""
    names = {p["id"]: p["name"] for p in data["pools"]}
    lines: dict[str, list[str]] = defaultdict(list)

    def add(metric: str, pool_id: str, value: float, *extra: tuple[str, str]) -> None:
        pairs = [("pool", pool_id), ("pool_name", names.get(pool_id, ""))] if pool_id else []
        lines[metric].append(f"{metric}{_labels([*pairs, *extra])} {_number(value)}")

    for pool in data["pools"]:
        for state, n in pool["leases"].items():
            add("pcs_leases", pool["id"], n, ("state", state))
        add("pcs_leases_waiting", pool["id"], pool["waiting"])
        add("pcs_lease_oldest_wait_seconds", pool["id"], pool["oldest_wait_seconds"])
        for state, n in pool["runners"].items():
            add("pcs_runners", pool["id"], n, ("state", state))
        add("pcs_runner_capacity_slots", pool["id"], pool["capacity_slots"])
        add("pcs_runner_used_slots", pool["id"], pool["used_slots"])
        add("pcs_pool_desired_runners", pool["id"], pool["desired_runners"])
    lines["pcs_snapshot_stored_bytes"].append(
        f"pcs_snapshot_stored_bytes {_number(data['snapshot_stored_bytes'])}"
    )
    buckets: dict[str, dict[str, float]] = {}
    for row in data["counters"]:
        name, pool_id, label, value = row["name"], row["pool_id"], row["label"], row["value"]
        if name == WAIT_METRIC + "_bucket":
            buckets.setdefault(pool_id, {})[label] = value
        elif name in (WAIT_METRIC + "_count", WAIT_METRIC + "_sum"):
            buckets.setdefault(pool_id, {})[name] = value
        elif name in _HELP:
            extra = (_COUNTER_LABEL[name], label) if name in _COUNTER_LABEL else None
            add(name, pool_id, value, *([extra] if extra else []))
    for pool_id, seen in sorted(buckets.items()):
        for bound in WAIT_BUCKETS:
            add(WAIT_METRIC + "_bucket", pool_id, seen.get(repr(bound), 0.0), ("le", repr(bound)))
        count = seen.get(WAIT_METRIC + "_count", 0.0)
        add(WAIT_METRIC + "_bucket", pool_id, count, ("le", "+Inf"))
        add(WAIT_METRIC + "_sum", pool_id, seen.get(WAIT_METRIC + "_sum", 0.0))
        add(WAIT_METRIC + "_count", pool_id, count)
    out: list[str] = []
    for metric, (kind, text) in _HELP.items():
        out.append(f"# HELP {metric} {text}")
        out.append(f"# TYPE {metric} {kind}")
        out.extend(lines.get(metric, []))
        if kind == "histogram":
            out.extend(lines.get(metric + "_bucket", []))
            out.extend(lines.get(metric + "_sum", []))
            out.extend(lines.get(metric + "_count", []))
    return "\n".join(out) + "\n"


class MetricsExport:
    """``GET /metrics`` for a scraper holding a ``pcs_metrics_`` token."""

    def __init__(self, ctx: ServerContext) -> None:
        self.ctx = ctx

    def install(self, app: web.Application) -> None:
        app.router.add_get(METRICS_PATH, self.scrape)

    async def scrape(self, request: web.Request) -> web.StreamResponse:
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        store = self.ctx.store
        found = (
            await store.call(store.metrics_token_for, token.strip())
            if scheme.lower() == "bearer" and token.strip()
            else None
        )
        if found is None:
            return web.Response(
                status=401,
                text="a metrics token is required\n",
                headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"},
            )
        data = await store.call(snapshot, self.ctx)
        return web.Response(
            body=prometheus(data).encode("utf-8"),
            headers={"Content-Type": CONTENT_TYPE, "Cache-Control": "no-store"},
        )


__all__ = ["CONTENT_TYPE", "METRICS_PATH", "MetricsExport", "prometheus", "snapshot"]
