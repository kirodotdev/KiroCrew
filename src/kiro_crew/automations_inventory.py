"""One read-only list of everything that can start work on a timer or a trigger.

Event-routing plan, Phase 1. The Automations tab of Customize (Feature Preview ``automations``)
shows, through ``GET /api/automations``, the rows of every store a trigger lives in,
so a person can see what will wake work, when, and for whom. This module only READS: it opens each store's
file, parses it with the store's own decoder where one is pure, and never takes a
store lock, writes, or creates a sidecar. A store that is missing is listed as
``missing`` with no rows; one that cannot be read is listed as ``unreadable`` with
its reason and no rows; neither stops the other stores from being listed.

Rows carry no cron message, script, command or summary text: only what identifies
the trigger (its kind, owner, target, times and state), with every free-text field
credential-redacted. A HEARTBEAT.md task's line is its name, so it is the row's
name; the route is owner-only and the owner wrote it. ``open`` is an in-app path to the page that already controls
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

import hashlib
import json
import math
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

#: The ``state`` of one store.
STORE_OK = "ok"
STORE_MISSING = "missing"
STORE_UNREADABLE = "unreadable"

#: A saved row whose service is not running in this gateway: it fires nothing.
_NOT_RUNNING = "not running ({service} is not running)"
_NOT_LOADED = "not running (AutoNudge did not load this loop)"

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
    #: The read was refused for lack of permission (a file or a folder above it),
    #: so the fix is access, not the file's contents.
    access_denied: bool = False
    rows: list[AutomationRow] = field(default_factory=list)


def _redact(text: str) -> str:
    """*text* with credentials masked by the active platform policy, as the other
    dashboard serializers mask them. The module's one redaction seam: display
    text, ids and Open links all go through it."""
    from kiro_crew.platform import redact_via_context

    return redact_via_context(text)


def _text(value: object) -> str:
    """*value* as one redacted line, at most :data:`TEXT_MAX_CHARS` long."""
    text = value if isinstance(value, str) else ("" if value is None else str(value))
    text = _redact(" ".join(text.split()))
    return text if len(text) <= TEXT_MAX_CHARS else text[: TEXT_MAX_CHARS - 1] + "…"


#: Longest stored id a row carries as is; a longer one is replaced by its digest.
_ID_MAX_CHARS = 64


def _row_id(value: object) -> str:
    """*value* as the row's id: as stored when :func:`_text` leaves it whole, else
    a digest of the full stored value. The page keys a row's open details by its
    id, so two stored ids must never become one (truncated, whitespace folded or
    redacted to the same placeholder), and an id must not carry a credential."""
    raw = value if isinstance(value, str) else ("" if value is None else str(value))
    if len(raw) <= _ID_MAX_CHARS and _text(raw) == raw:
        return raw
    return "sha256-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _stamp(value: object) -> float | None:
    """A positive, finite epoch second, else ``None``: a stored ``1e999`` decodes
    to infinity, which JSON cannot carry, and would fail the whole response."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number > 0 and math.isfinite(number) else None


def _read_bytes(path: Path) -> bytes | None:
    """The file's bytes, ``None`` when it does not exist. Other errors propagate."""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _report(
    source: str, locate: Callable[[], Path], build: Callable[[bytes], list[AutomationRow]]
) -> StoreReport:
    """Find the store with *locate*, read it and turn its bytes into rows with
    *build*; never raises. Locating can fail too (the cron store's location
    checks a marker in a directory the gateway may not search), and then only
    this store is unreadable."""
    report = StoreReport(source=source, path="")
    try:
        path = locate()
        report.path = str(path)
        raw = _read_bytes(path)
    except OSError as exc:
        report.state, report.error = STORE_UNREADABLE, _text(f"{type(exc).__name__}: {exc}")
        if not report.path and exc.filename:
            # Locating failed: name what it could not reach, so the page names
            # something to fix.
            report.path = _text(exc.filename)
        report.access_denied = isinstance(exc, PermissionError)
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
    # Who made it, as session control decides: an app, the Bot that called
    # ``cron_add``, else the session that holds it. ``member_id`` only picks who
    # runs it, so it is never the owner.
    for name in ("created_by", "owner_member_id", "session_key"):
        value = getattr(job, name, "") or ""
        if value:
            return str(value)
    return "user"


def _cron_state(job: Any) -> str:
    # ``CronJob.health`` is the one test ``kirocrew cron list`` and ``doctor``
    # use: a one-shot its own failed run disabled is failing, not paused by
    # the person.
    # A run held for its usage limit is stored as an ``error`` but is a wait
    # (``held_for_usage_limit``), so it reads held, as the run history does.
    from kiro_crew.cron_service.model import held_for_usage_limit

    health = job.health() if callable(getattr(job, "health", None)) else None
    if health == "auto_paused":
        return "auto-paused"
    if not getattr(job, "enabled", True):
        return "failing (last run failed)" if health == "error" else "paused"
    status = getattr(job, "last_status", None)
    if held_for_usage_limit(status, getattr(job, "last_error_kind", None)):
        return "held (usage limit)"
    return _text(f"on, last {status}") if status else "on"


def _check_in_target(job: Any, bot_names: Mapping[str, str]) -> str:
    """A check-in wakes its Bot's own thread (``goal_reminder.fire`` resolves the
    Bot's DM binding at fire time), not the job's cron session."""
    slug = str(job.managed_by).split(":", 1)[-1]
    return f"Bot {bot_names.get(slug) or slug}"


def _cron_open(
    job: Any, check_in: bool, stale_wake: bool, bot_names: Mapping[str, str]
) -> str | None:
    """Where the row's controls are: a check-in's Bot profile (its Proactive
    switches), else the job on the Schedule page. The stale-wake job has no
    dashboard control (only ``kirocrew cron pause`` stops it), so it has none.

    The Members page selects a Bot by roster name, while a check-in names its Bot
    by slug: *bot_names* maps one to the other, and a slug no Bot holds has none.
    """
    if check_in:
        name = bot_names.get(str(job.managed_by).split(":", 1)[-1])
        return f"/members?member={quote(name, safe='')}" if name else None
    if stale_wake:
        return None
    return f"/schedule?job={quote(str(job.id), safe='')}"


def _cron_rows(
    now: float, bot_names: Mapping[str, str], scheduler_running: bool = True
) -> Callable[[bytes], list[AutomationRow]]:
    """*scheduler_running*: this gateway's cron timer runs. Without it no job
    fires, so each reads not running with no next fire, as loops do."""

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
                    id=_row_id(job.id),
                    kind="check-in" if check_in else _cron_kind(job),
                    name=_text(job.name),
                    owner=_text(_cron_owner(job)),
                    # shortcut: a schedule's delivery is decided at fire time from
                    # several fields (a target chat unless hidden, a channel and
                    # thread, a pin, a Crew API conversation; `cron_delivery`), and
                    # re-deriving it here would have to mirror every one of those rules. So
                    # a schedule shows no target; its Open link shows the job on
                    # the Schedule page. Upgrade when the scheduler records the
                    # destinations of each run.
                    target=_text(_check_in_target(job, bot_names)) if check_in else "",
                    next_fire=(
                        _stamp(compute_next_run_ts(job, now)) if scheduler_running else None
                    ),
                    last_fire=_stamp(job.last_run_ts),
                    state=(
                        _cron_state(job)
                        if scheduler_running
                        else _NOT_RUNNING.format(service="The cron scheduler")
                    ),
                    open=_cron_open(job, check_in, stale_wake, bot_names),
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


def _loop_state(row: Mapping[str, Any]) -> str:
    if row.get("active") is not True:
        reason = row.get("stopped_reason")
        # Stored free text, set by whoever stopped the loop: redacted and capped.
        return _text(f"stopped ({reason})") if isinstance(reason, str) and reason else "stopped"
    if row.get("approval_stalled") is True:
        return "held (approval)"
    if row.get("waiting_on_person") is True:
        return "held (waiting on a person)"
    return "on"


#: ``schedule_bridge.MOVED_REASON``, spelled here: this module reads only stores.
_MOVED_REASON = "moved_to_schedule"


def _loop_rows(
    raw: bytes,
    service_running: bool = True,
    loaded: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[AutomationRow]:
    """*service_running*: this gateway holds a live AutoNudge service. Without one
    no saved loop fires, so each reads not running.

    *loaded*: the loops that service accepted, by id, in the saved row's field
    names. A saved row it did not accept (one its load could not parse is kept
    in the file but arms no timer) reads not running, and an accepted one takes
    its state and deadline from the service. ``None``: the saved rows stand.

    A next fire is shown only for a loop whose state is ``on``: a stopped loop, or
    one held for an approval or a person, keeps its stored deadline but starts no
    turn at it, so showing the deadline would promise a fire that will not come.
    """
    from kiro_crew.autonudge_service.model import is_channel_key

    doc = json.loads(raw.decode("utf-8"))
    loops = doc.get("loops") if isinstance(doc, dict) else None
    if not isinstance(loops, list):
        raise ValueError("not an object holding a loops list")
    rows = []
    for row in loops:
        if not isinstance(row, dict):
            continue
        if row.get("active") is False and row.get("stopped_reason") == _MOVED_REASON:
            continue  # Carried to the quiet-time schedule: no loop of this store now.
        slot = row.get("slot_key") if isinstance(row.get("slot_key"), str) else ""
        monitor = row.get("monitor")
        target = (monitor.get("target") if isinstance(monitor, dict) else None) or slot
        row_id = row.get("id")
        live: Mapping[str, Any] | None = (
            row if loaded is None else loaded.get(row_id if isinstance(row_id, str) else "")
        )
        if not service_running:
            state = _NOT_RUNNING.format(service="AutoNudge")
        elif live is None:
            state = _NOT_LOADED
        else:
            state = _loop_state(live)
        rows.append(
            AutomationRow(
                source="autonudge",
                id=_row_id(row.get("id")),
                kind=_loop_kind(row),
                name=_text(row.get("banner") or ""),
                owner=_text("gateway" if row.get("default_patrol") is True else slot),
                target=_text(target),
                next_fire=_stamp(live.get("next_due_ts")) if live and state == "on" else None,
                last_fire=_stamp((live or row).get("last_fire_ts")),
                state=state,
                # A loop bound to a messaging session (`slack:<ts>`) has no dashboard
                # slot of that key, so it gets no link, as `_chat_link` does.
                open=(
                    f"/chat?slot={quote(slot, safe='')}"
                    if slot and not is_channel_key(slot)
                    else None
                ),
            )
        )
    return rows


def _loop_job_rows(jobs: list[Mapping[str, Any]]) -> list[AutomationRow]:
    """The loops other stores keep, as the service reads them (its bridges' views, in the
    saved row's field names): the plain loops on the quiet-time schedule and the watches
    on MCP events, rows of the same kind as a saved loop's or monitor's."""
    rows = []
    for job in jobs:
        slot = job.get("slot_key") if isinstance(job.get("slot_key"), str) else ""
        state = _loop_state(job)
        # A watch carries its monitor's kind and target, as a saved monitor row does.
        raw = job.get("monitor")
        monitor: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        target = monitor.get("target") if isinstance(monitor.get("target"), str) else ""
        rows.append(
            AutomationRow(
                source="autonudge",
                id=_row_id(job.get("id")),
                kind=_loop_kind(dict(job)),
                name=_text(job.get("banner") or ""),
                owner=_text(slot),
                target=_text(target or slot),
                next_fire=_stamp(job.get("next_due_ts")) if state == "on" else None,
                last_fire=_stamp(job.get("last_fire_ts")),
                state=state,
                open=f"/chat?slot={quote(slot, safe='')}" if slot else None,
            )
        )
    return rows


# ── HEARTBEAT.md ──


def _heartbeat_rows(raw: bytes, service_running: bool = True) -> list[AutomationRow]:
    """*service_running*: the gateway started its heartbeat service. It starts
    only after memory preparation, so a gateway still recovering runs no task."""
    from kiro_crew import heartbeat

    # As the heartbeat reads its file (`_read_heartbeat_file`): a leading BOM is
    # dropped, so a file saved as "UTF-8 with BOM" lists the tasks it runs.
    content = raw.decode("utf-8-sig").strip()
    if not heartbeat.tasks_enabled():
        state = "off (KIROCREW_HEARTBEAT_TASKS)"
    elif not service_running:
        state = _NOT_RUNNING.format(service="The heartbeat")
    else:
        state = "on"
    rows = []
    # The id follows the task, not its line: a cycle that removes a done task
    # must not hand its id (and the page's open details) to the next one. Only
    # identical task and delivery pairs are told apart by their occurrence.
    seen: dict[str, int] = {}
    for task, deliver in heartbeat._extract_tasks(content):
        digest = hashlib.sha256("\0".join((task, deliver or "")).encode("utf-8")).hexdigest()[:16]
        seen[digest] = seen.get(digest, 0) + 1
        rows.append(
            AutomationRow(
                source="heartbeat",
                id=digest if seen[digest] == 1 else f"{digest}-{seen[digest]}",
                kind="heartbeat task",
                name=_text(task),
                owner="HEARTBEAT.md",
                target=_text(deliver or "default"),
                next_fire=None,
                last_fire=None,
                state=state,
                open=None,
                managed=True,
            )
        )
    return rows


# ── webhooks ──


def _webhook_policy_refusal() -> str:
    """Why governance refuses inbound agent webhooks; ``""`` when it permits.

    Intake checks the same policy before the stored switch, so a refused source
    reads as off here too. A policy that cannot be read is named, never read as on.
    """
    from kiro_crew.webhook_sources import SOURCE_AGENT, source_refusal

    try:
        return source_refusal(SOURCE_AGENT)
    except Exception:  # noqa: BLE001 -- a read-only view must answer; the row names it
        return "policy unreadable"


def _webhook_source_row(entry: dict, switch_on: bool, refusal: str) -> AutomationRow:
    """One source, from the webhook store's own secret-free projection."""
    from kiro_crew.webhooks import LEGACY_TOKEN_ID, WebhookTokenStore

    public = WebhookTokenStore._public_entry(entry, legacy=entry.get("id") == LEGACY_TOKEN_ID)
    if refusal:
        state = _text(f"off ({refusal})")
    else:
        state = "on" if public["enabled"] and switch_on else "off"
    return AutomationRow(
        source="webhook_source",
        id=_row_id(public["id"]),
        kind="webhook source",
        name=_text(public["label"]),
        owner="owner",
        target=_text(public["agent"] or "caller's agent"),
        next_fire=None,
        # The token store records when a source last authenticated, not when it
        # started work (a signed request with no message is refused after the
        # stamp), so no last run is claimed.
        last_fire=None,
        state=state,
        open="/webhooks",
    )


def _webhook_source_rows(raw: bytes, legacy_token: bool = False) -> list[AutomationRow]:
    """Every source, decoded and validated exactly as intake reads the store
    (``webhooks.token_rows`` / ``webhooks.stored_switch``), from this one read.

    *legacy_token*: ``hooks.webhook_token`` is set, so the config-held source is
    listed too, under the same switch read. A store intake would refuse raises
    here, which lists the store unreadable with no row, legacy included.
    """
    from kiro_crew import webhooks
    from kiro_crew.user_json import loads_user_json

    doc = loads_user_json(raw.decode("utf-8"))
    entries = webhooks.token_rows(doc, webhooks.TOKENS_FILENAME)
    switch_on = webhooks.stored_switch(doc)
    refusal = _webhook_policy_refusal()
    rows = [_legacy_webhook_row(switch_on, refusal)] if legacy_token else []
    rows.extend(_webhook_source_row(entry, switch_on, refusal) for entry in entries)
    return rows


def _legacy_webhook_row(switch_on: bool, refusal: str) -> AutomationRow:
    """The config-held ``hooks.webhook_token``, which intake accepts with or
    without a token store."""
    from kiro_crew.webhooks import LEGACY_TOKEN_ID, LEGACY_TOKEN_LABEL

    return _webhook_source_row(
        {"id": LEGACY_TOKEN_ID, "label": LEGACY_TOKEN_LABEL, "enabled": True}, switch_on, refusal
    )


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
                id=_row_id(hook_id),
                kind="webhook callback",
                name=_text(hook_id),
                owner="agent (register_hook)",
                target=_text(entry.get("session_key") or f"hook:{hook_id}"),
                next_fire=None,
                # Registering is not running: the context has fired when a webhook
                # arrives, which this store does not record.
                last_fire=None,
                state="waiting",
                open="/webhooks",
            )
        )
    return rows


# ── MCP resource subscriptions ──


def _chat_link(session_key: str) -> str | None:
    """The chat page for a dashboard session key (stored as ``dashboard:chat-…``,
    while the chat page's ``sid`` is the bare slot key); none for another channel."""
    if not session_key.startswith("dashboard:"):
        return None
    return f"/chat?sid={quote(session_key.removeprefix('dashboard:'), safe='')}"


def _remote_store_raw(home: Path) -> bytes:
    """The remote (url) subscription file beside the store, ``b""`` when there is none."""
    from kiro_crew.mcp_gateway.resource_subscription_store import (
        REMOTE_STORE_LEAF,
        STORE_DIR_LEAF,
    )

    try:
        return (home / STORE_DIR_LEAF / REMOTE_STORE_LEAF).read_bytes()
    except FileNotFoundError:
        return b""


def _store_holders(raw: bytes) -> list[Any]:
    doc = json.loads(raw.decode("utf-8"))
    holders = doc.get("holders") if isinstance(doc, dict) else None
    if not isinstance(holders, list):
        raise ValueError("not a subscription store")
    return holders


def _resource_rows(
    raw: bytes,
    service_running: bool = True,
    wakes_per_day: int | None = None,
    remote_raw: bytes = b"",
    dormant: Mapping[tuple[str, str], str] | None = None,
) -> list[AutomationRow]:
    """Each held and each paused URI, in the state the subscription list itself
    shows (``resource_subscriptions._row``: a per-holder or per-URI pause, or the
    daily wake limit). *service_running*: this gateway holds a live subscription
    service; the configured switch alone is not read, since the service runs only
    while a broker is up. *wakes_per_day*: the running service's daily limit
    (0 = none); None infers no limit pause, as ``rows_for`` does.
    *dormant*: the running service's reasons for records it keeps unstarted, by
    (session, server); the store does not hold them."""
    from kiro_crew.dashboard.handlers.resource_subscriptions import rows_for
    from kiro_crew.mcp_gateway.resource_subscription_store import HolderRecord, merge_records

    # Remote records live in their own file beside the store (a build that predates
    # them never rewrites it), merged as the store merges them: a stdio and a remote
    # row under one name make this store unreadable here too, as at a service start.
    def parsed(text: bytes) -> list[Any]:
        return [
            r for r in (HolderRecord.from_json(e) for e in _store_holders(text)) if r is not None
        ]

    records = merge_records(parsed(raw), parsed(remote_raw) if remote_raw else [])
    rows = []
    for record in records:
        record.dormant_reason = (dormant or {}).get(record.key, record.dormant_reason)
    for sub in rows_for(records, wakes_per_day):
        if not service_running:
            state = _NOT_RUNNING.format(service="Resource subscriptions")
        elif sub["state"] == "paused":
            state = _text(f"paused ({sub['reason']})")
        else:
            state = "on"
        # Lossless and unique across chats: the same URI on the same server can be
        # held by two sessions, and the page keys rows by id.
        key = "\0".join((sub["session_key"], sub["server"], sub["uri"]))
        rows.append(
            AutomationRow(
                source="resource_subscription",
                id=sub["id"] or hashlib.sha256(key.encode("utf-8")).hexdigest()[:16],
                kind="resource subscription",
                name=_text(sub["uri"]),
                owner=_text(sub["session_key"]),
                target=_text(sub["server"]),
                next_fire=None,
                last_fire=None,
                state=state,
                open=_chat_link(sub["session_key"]),
            )
        )
    return rows


# ── the whole list ──


#: The row fields that carry stored text, each redacted and capped on the way out.
_TEXT_FIELDS = ("kind", "name", "owner", "target", "state")


def _egress_row(row: AutomationRow) -> dict[str, Any]:
    """*row* as the route sends it: the one place every row leaves through.

    Every text field passes :func:`_text`, the id :func:`_row_id`, and an Open
    link whose decoded text redaction would change is dropped (a link is built
    from a stored identifier, such as a chat slot or a job id). So a source's
    builder that forgets to redact a field cannot send it. The builders' own
    redaction is kept; applying it again changes nothing.
    """
    from urllib.parse import unquote

    out = asdict(row)
    for name in _TEXT_FIELDS:
        out[name] = _text(out[name])
    out["id"] = _row_id(out["id"])
    link = out.get("open")
    if isinstance(link, str):
        decoded = unquote(link)
        if _redact(decoded) != decoded:
            out["open"] = None
    return out


def store_paths(home: Path, workspace: Path) -> dict[str, Path]:
    """Where each store lives under the data *home* and the *workspace*."""
    return {source: locate() for source, locate in _store_locators(home, workspace).items()}


def _store_locators(home: Path, workspace: Path) -> dict[str, Callable[[], Path]]:
    """Each store's location, resolved only when called, so one that cannot be
    resolved fails its own store alone."""
    from kiro_crew import webhooks
    from kiro_crew.autonudge_service.store import _NUDGES_FILE
    from kiro_crew.cron_service.store_location import store_path
    from kiro_crew.heartbeat import HEARTBEAT_FILE
    from kiro_crew.mcp_gateway.resource_subscription_store import STORE_DIR_LEAF, STORE_LEAF

    return {
        "cron": lambda: store_path(home),
        "autonudge": lambda: home / _NUDGES_FILE,
        "heartbeat": lambda: workspace / HEARTBEAT_FILE,
        "webhook_source": lambda: webhooks.WebhookTokenStore(home).path,
        "register_hook": lambda: home / webhooks.CONTEXT_REGISTRATIONS_FILENAME,
        "resource_subscription": lambda: home / STORE_DIR_LEAF / STORE_LEAF,
    }


def collect(
    home: Path,
    workspace: Path,
    *,
    now: float | None = None,
    legacy_webhook_token: bool = False,
    cron_running: bool = True,
    autonudge_running: bool = True,
    autonudge_loaded: Mapping[str, Mapping[str, Any]] | None = None,
    autonudge_jobs: list[Mapping[str, Any]] | None = None,
    autonudge_hidden: Collection[str] = (),
    heartbeat_running: bool = True,
    subscriptions_running: bool = True,
    subscriptions_wakes_per_day: int | None = None,
    subscriptions_dormant: Mapping[tuple[str, str], str] | None = None,
    bot_names: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Every store's rows and state; ``total`` is the sum of the stores' row counts.

    *legacy_webhook_token* says ``hooks.webhook_token`` is set in config: intake
    accepts it whether or not the token store exists, so it is a webhook source
    row either way, unless the store is unreadable, which intake refuses too.
    *cron_running*, *autonudge_running*, *heartbeat_running* and
    *subscriptions_running* say the gateway runs that service: a saved row of a
    service that is not running is listed, as not running. *autonudge_loaded* is
    what :func:`_loop_rows` takes as *loaded*, and *autonudge_jobs* every loop it reads:
    those the AutoNudge store's rows do not hold (the quiet-time schedule's,
    :func:`_loop_job_rows`) are listed with them, whether or not that file exists; a row
    the service hides (*autonudge_hidden*: one a loop job replaced) or one carried to the
    schedule (stopped ``moved_to_schedule``) is not listed. *subscriptions_wakes_per_day* is
    the running service's daily wake limit, *subscriptions_dormant* its unstarted
    records' reasons, as :func:`_resource_rows` takes them.
    The caller reads config and the
    environment; this module reads only stores. *bot_names* maps each Bot's slug
    to its roster name, for a check-in's link.
    """
    stamp = time.time() if now is None else now
    locators = _store_locators(home, workspace)
    builders: dict[str, Callable[[bytes], list[AutomationRow]]] = {
        "cron": _cron_rows(stamp, bot_names or {}, cron_running),
        "autonudge": lambda raw: _loop_rows(raw, autonudge_running, autonudge_loaded),
        "heartbeat": lambda raw: _heartbeat_rows(raw, heartbeat_running),
        "webhook_source": lambda raw: _webhook_source_rows(raw, legacy_webhook_token),
        "register_hook": _register_hook_rows,
        "resource_subscription": lambda raw: _resource_rows(
            raw,
            subscriptions_running,
            subscriptions_wakes_per_day,
            remote_raw=_remote_store_raw(home),
            dormant=subscriptions_dormant,
        ),
    }
    reports = [_report(source, locators[source], build) for source, build in builders.items()]
    loops = next(r for r in reports if r.source == "autonudge")
    jobs = _loop_job_rows(autonudge_jobs or [])
    # A loop carried to the schedule keeps its id: its job is the row now. A row carried
    # or replaced is no loop any more, whether or not its job is still there.
    gone = {row.id for row in jobs} | set(autonudge_hidden)
    loops.rows[:] = [row for row in loops.rows if row.id not in gone] + jobs
    hooks = next(r for r in reports if r.source == "webhook_source")
    if legacy_webhook_token and hooks.state == STORE_MISSING:
        # No store file: intake still accepts the config token, with the switch on.
        hooks.rows.append(_legacy_webhook_row(True, _webhook_policy_refusal()))
    rows = [_egress_row(row) for report in reports for row in report.rows]
    return {
        "now": stamp,
        "stores": [
            {
                "source": r.source,
                # A store's path and error are stored-derived text too.
                "path": _redact(r.path),
                "state": r.state,
                "error": _text(r.error),
                "access_denied": r.access_denied,
                "rows": len(r.rows),
            }
            for r in reports
        ],
        "rows": rows,
        "total": len(rows),
    }
