"""One read-only list of everything that can start work on a timer or a trigger.

Event-routing plan, Phase 1. The Automations tab of Customize (Feature Preview ``automations``)
shows, through ``GET /api/automations``, the rows of every store a trigger lives in,
so a person can see what will wake work, when, and for whom. This module only READS: it opens each store's
file, parses it with the store's own decoder where one is pure, and never takes a
store lock, writes, or creates a sidecar. A store that is missing is listed as
``missing`` with no rows; one that cannot be read is listed as ``unreadable`` with
its reason and no rows; neither stops the other stores from being listed.

Rows carry no instruction, script, command or summary text: only what identifies
the trigger (its kind, owner, target, times and state), with every free-text field
credential-redacted. ``open`` is an in-app path to the page that already controls
the row (the job on the Schedule page, the chat that holds a loop, the Webhooks page), or
``None`` when no page controls it yet; the page adds no control of its own.

Stores, in display order (the ``source`` of each row):

* ``cron`` -- ``crons.json`` (``cron_service.store_location.store_path``): user,
  agent, app, workflow and Bot check-in schedules alike;
* ``autonudge`` -- ``autonudge.json``: prompt loops, structured monitors and
  conductor patrols;
* ``heartbeat`` -- the workspace's ``HEARTBEAT.md`` tasks;
* ``webhook_source`` -- the inbound webhook token store;
* ``register_hook`` -- the webhook contexts ``register_hook`` keeps in ``hooks.json``;
* ``resource_subscription`` -- MCP resource subscriptions.

MCP events subscriptions have no store: the events shim computes them from the
open Bot threads at run time (``channel_host.auto_boot``), so they are not listed.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

#: The ``state`` of one store.
STORE_OK = "ok"
STORE_MISSING = "missing"
STORE_UNREADABLE = "unreadable"

#: Longest name, owner or target string a row carries.
TEXT_MAX_CHARS = 160


@dataclass(frozen=True)
class AutomationRow:
    """One trigger, as the Automations tab lists it."""

    source: str
    id: str
    kind: str
    name: str
    owner: str
    target: str
    next_fire: float | None
    last_fire: float | None
    state: str
    open: str | None
    #: True for a trigger a feature keeps rather than a schedule the person made: a
    #: goal check-in and the stale-wake job (both left out of the Schedule page's
    #: list), and a HEARTBEAT.md task.
    managed: bool = False


@dataclass
class StoreReport:
    """What one store held when it was read."""

    source: str
    path: str
    state: str = STORE_OK
    error: str = ""
    rows: list[AutomationRow] = field(default_factory=list)


def _text(value: object) -> str:
    """*value* as one redacted line, at most :data:`TEXT_MAX_CHARS` long."""
    from kiro_crew.security.redaction import redact_credentials

    text = value if isinstance(value, str) else ("" if value is None else str(value))
    text = " ".join(text.split())
    text, _warnings = redact_credentials(text)
    return text if len(text) <= TEXT_MAX_CHARS else text[: TEXT_MAX_CHARS - 1] + "…"


def _stamp(value: object) -> float | None:
    """A positive epoch second, else ``None``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value > 0 else None


def _read_bytes(path: Path) -> bytes | None:
    """The file's bytes, ``None`` when it does not exist. Other errors propagate."""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _report(source: str, path: Path, build: Callable[[bytes], list[AutomationRow]]) -> StoreReport:
    """Read *path* and turn its bytes into rows with *build*; never raises."""
    report = StoreReport(source=source, path=str(path))
    try:
        raw = _read_bytes(path)
    except OSError as exc:
        report.state, report.error = STORE_UNREADABLE, _text(f"{type(exc).__name__}: {exc}")
        return report
    if raw is None:
        report.state = STORE_MISSING
        return report
    try:
        report.rows = build(raw)
    except Exception as exc:  # noqa: BLE001 - one bad store must not hide the others
        report.state, report.error = STORE_UNREADABLE, _text(f"{type(exc).__name__}: {exc}")
        report.rows = []
    return report


# ── crons.json ──


def _cron_kind(job: Any) -> str:
    if getattr(job, "notify_only", False):
        return "reminder"
    if getattr(job, "script", ""):
        return "script"
    if getattr(job, "command", ""):
        return "command"
    return "agent"


def _cron_owner(job: Any) -> str:
    managed = getattr(job, "managed_by", "") or ""
    if managed.startswith("goal-"):
        return f"check-in ({managed.split(':', 1)[0][len('goal-'):]})"
    if managed:
        return f"managed ({managed})"
    created = getattr(job, "created_by", "") or ""
    return created or getattr(job, "member_id", "") or "user"


def _cron_target(job: Any) -> str:
    if getattr(job, "target_session_key", ""):
        return job.target_session_key
    if getattr(job, "channel", ""):
        thread = getattr(job, "thread_ts", "") or ""
        return f"{job.channel}:{thread}" if thread else job.channel
    return f"cron-{job.id}"


def _cron_state(job: Any) -> str:
    if getattr(job, "auto_paused", False):
        return "auto-paused"
    if not getattr(job, "enabled", True):
        return "paused"
    status = getattr(job, "last_status", None)
    return f"on, last {status}" if status else "on"


def _cron_open(job: Any, check_in: bool, stale_wake: bool) -> str:
    """Where the row's controls are: a check-in's Bot profile (its Proactive
    switches), the stale-wake job's Feature Preview switch, else the job on the
    Schedule page."""
    if check_in:
        slug = str(job.managed_by).split(":", 1)[-1]
        return f"/members?member={quote(slug, safe='')}"
    if stale_wake:
        return "/settings/developer"
    return f"/schedule?job={quote(str(job.id), safe='')}"


def _cron_rows(now: float) -> Callable[[bytes], list[AutomationRow]]:
    def build(raw: bytes) -> list[AutomationRow]:
        from kiro_crew.cron_service.schedule import compute_next_run_ts
        from kiro_crew.cron_service.store import decode_jobs
        from kiro_crew.dashboard.goal_reminder import is_reminder_job
        from kiro_crew.dashboard.stale_wake import is_stale_wake_job

        jobs = decode_jobs(raw)
        if jobs is None:
            raise ValueError("not an object holding a jobs list")
        rows = []
        for job in jobs:
            check_in = is_reminder_job(job)
            stale_wake = is_stale_wake_job(job)
            rows.append(
                AutomationRow(
                    source="cron",
                    id=_text(job.id),
                    kind=_cron_kind(job),
                    name=_text(job.name),
                    owner=_text(_cron_owner(job)),
                    target=_text(_cron_target(job)),
                    next_fire=_stamp(compute_next_run_ts(job, now)),
                    last_fire=_stamp(job.last_run_ts),
                    state=_cron_state(job),
                    open=_cron_open(job, check_in, stale_wake),
                    managed=check_in or stale_wake,
                )
            )
        return rows

    return build


# ── autonudge.json ──


def _loop_kind(row: dict) -> str:
    monitor = row.get("monitor")
    monitor_kind = monitor.get("kind") if isinstance(monitor, dict) else None
    if row.get("default_patrol") is True or monitor_kind == "work-ledger":
        return "patrol"
    if isinstance(monitor_kind, str) and monitor_kind:
        return f"monitor ({monitor_kind})"
    return "loop"


def _loop_state(row: dict) -> str:
    if row.get("active") is not True:
        reason = row.get("stopped_reason")
        return f"stopped ({reason})" if isinstance(reason, str) and reason else "stopped"
    if row.get("approval_stalled") is True:
        return "held (approval)"
    if row.get("waiting_on_person") is True:
        return "held (waiting on a person)"
    return "on"


def _loop_rows(raw: bytes) -> list[AutomationRow]:
    doc = json.loads(raw.decode("utf-8"))
    loops = doc.get("loops") if isinstance(doc, dict) else None
    if not isinstance(loops, list):
        raise ValueError("not an object holding a loops list")
    rows = []
    for row in loops:
        if not isinstance(row, dict):
            continue
        slot = row.get("slot_key") if isinstance(row.get("slot_key"), str) else ""
        monitor = row.get("monitor")
        target = (monitor.get("target") if isinstance(monitor, dict) else None) or slot
        active = row.get("active") is True
        rows.append(
            AutomationRow(
                source="autonudge",
                id=_text(row.get("id")),
                kind=_loop_kind(row),
                name=_text(row.get("banner") or ""),
                owner=_text("gateway" if row.get("default_patrol") is True else slot),
                target=_text(target),
                next_fire=_stamp(row.get("next_due_ts")) if active else None,
                last_fire=_stamp(row.get("last_fire_ts")),
                state=_loop_state(row),
                open=f"/chat?slot={quote(slot, safe='')}" if slot else None,
            )
        )
    return rows


# ── HEARTBEAT.md ──


def _heartbeat_rows(raw: bytes) -> list[AutomationRow]:
    from kiro_crew import heartbeat

    content = raw.decode("utf-8")
    rows = []
    for index, (task, deliver) in enumerate(heartbeat._extract_tasks(content)):
        rows.append(
            AutomationRow(
                source="heartbeat",
                id=str(index + 1),
                kind="heartbeat task",
                name=_text(task),
                owner="HEARTBEAT.md",
                target=_text(deliver or "default"),
                next_fire=None,
                last_fire=None,
                state="on" if heartbeat.tasks_enabled() else "off (KIROCREW_HEARTBEAT_TASKS)",
                open=None,
                managed=True,
            )
        )
    return rows


# ── webhooks ──


def _webhook_source_rows(raw: bytes) -> list[AutomationRow]:
    doc = json.loads(raw.decode("utf-8"))
    entries = doc.get("tokens") if isinstance(doc, dict) else doc
    if not isinstance(entries, list):
        raise ValueError("not a webhook token store")
    switch_on = not (isinstance(doc, dict) and doc.get("enabled") is False)
    rows = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        enabled = entry.get("enabled", True) is not False
        rows.append(
            AutomationRow(
                source="webhook_source",
                id=_text(entry.get("id")),
                kind="webhook source",
                name=_text(entry.get("label")),
                owner="owner",
                target=_text(entry.get("agent") or "caller's agent"),
                next_fire=None,
                last_fire=_stamp(entry.get("last_used_at")),
                state="on" if enabled and switch_on else "off",
                open="/webhooks",
            )
        )
    return rows


def _register_hook_rows(raw: bytes) -> list[AutomationRow]:
    from kiro_crew import webhooks
    from kiro_crew.user_json import loads_user_json

    doc = loads_user_json(raw.decode("utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("hooks.json is not an object")
    rows = []
    for hook_id, entry in doc.items():
        if not webhooks.is_context_registration(entry):
            continue
        rows.append(
            AutomationRow(
                source="register_hook",
                id=_text(hook_id),
                kind="webhook callback",
                name=_text(hook_id),
                owner="agent (register_hook)",
                target=_text(entry.get("session_key") or f"hook:{hook_id}"),
                next_fire=None,
                last_fire=_stamp(entry.get("registered_at")),
                state="waiting",
                open="/webhooks",
            )
        )
    return rows


# ── MCP resource subscriptions ──


def _resource_rows(raw: bytes) -> list[AutomationRow]:
    from kiro_crew.mcp_gateway.resource_subscription_store import HolderRecord

    doc = json.loads(raw.decode("utf-8"))
    holders = doc.get("holders") if isinstance(doc, dict) else None
    if not isinstance(holders, list):
        raise ValueError("not a subscription store")
    rows = []
    for entry in holders:
        record = HolderRecord.from_json(entry)
        if record is None:
            continue
        for uri in record.uris:
            rows.append(
                AutomationRow(
                    source="resource_subscription",
                    id=_text(f"{record.server}:{uri}"),
                    kind="resource subscription",
                    name=_text(uri),
                    owner=_text(record.session_key),
                    target=_text(record.server),
                    next_fire=None,
                    last_fire=None,
                    state=f"paused ({record.paused_reason})" if record.paused_reason else "on",
                    open=f"/chat?sid={quote(record.session_key, safe='')}",
                )
            )
    return rows


# ── the whole list ──


def store_paths(home: Path, workspace: Path) -> dict[str, Path]:
    """Where each store lives under the data *home* and the *workspace*."""
    from kiro_crew import webhooks
    from kiro_crew.autonudge_service.store import _NUDGES_FILE
    from kiro_crew.cron_service.store_location import store_path
    from kiro_crew.heartbeat import HEARTBEAT_FILE
    from kiro_crew.mcp_gateway.resource_subscription_store import STORE_DIR_LEAF, STORE_LEAF

    return {
        "cron": store_path(home),
        "autonudge": home / _NUDGES_FILE,
        "heartbeat": workspace / HEARTBEAT_FILE,
        "webhook_source": webhooks.WebhookTokenStore(home).path,
        "register_hook": home / webhooks.CONTEXT_REGISTRATIONS_FILENAME,
        "resource_subscription": home / STORE_DIR_LEAF / STORE_LEAF,
    }


def collect(home: Path, workspace: Path, *, now: float | None = None) -> dict[str, Any]:
    """Every store's rows and state; ``total`` is the sum of the stores' row counts."""
    stamp = time.time() if now is None else now
    paths = store_paths(home, workspace)
    builders: dict[str, Callable[[bytes], list[AutomationRow]]] = {
        "cron": _cron_rows(stamp),
        "autonudge": _loop_rows,
        "heartbeat": _heartbeat_rows,
        "webhook_source": _webhook_source_rows,
        "register_hook": _register_hook_rows,
        "resource_subscription": _resource_rows,
    }
    reports = [_report(source, paths[source], build) for source, build in builders.items()]
    rows = [asdict(row) for report in reports for row in report.rows]
    return {
        "now": stamp,
        "stores": [
            {
                "source": r.source,
                "path": r.path,
                "state": r.state,
                "error": r.error,
                "rows": len(r.rows),
            }
            for r in reports
        ],
        "rows": rows,
        "total": len(rows),
    }
