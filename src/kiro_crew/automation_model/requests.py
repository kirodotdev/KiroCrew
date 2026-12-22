"""A tool's write, read as an automation request (pure and total).

:func:`request_for` turns the arguments of an existing write tool into an
:class:`AutomationRequest`: the operation, the automation it creates or names,
and the arguments themselves, untouched. It never refuses: every argument set
the tool would accept reads as some request, so routing a write through the
model can add no error of its own.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Final

from kiro_crew.automation_model.model import (
    ACTION_COMMAND,
    ACTION_NOTIFY,
    ACTION_SCRIPT,
    ACTION_TURN,
    SCOPE_BOT,
    SCOPE_OWNER,
    SCOPE_SESSION,
    TRIGGER_EVENT,
    TRIGGER_TIME,
    TRIGGER_WATCH,
    Action,
    Automation,
    Trigger,
)

OP_CREATE: Final = "create"
OP_UPDATE: Final = "update"
OP_DELETE: Final = "delete"

#: Each routed write tool: its operation and the store it lands in.
TOOLS: Final[Mapping[str, tuple[str, str]]] = MappingProxyType(
    {
        "cron_add": (OP_CREATE, "crons.json"),
        "cron_update": (OP_UPDATE, "crons.json"),
        "cron_remove": (OP_DELETE, "crons.json"),
        "monitor_start": (OP_CREATE, "autonudge.json"),
        "monitor_watch": (OP_CREATE, "autonudge.json"),
        "monitor_stop": (OP_DELETE, "autonudge.json"),
        "autonudge_stop": (OP_DELETE, "autonudge.json"),
        "register_hook": (OP_CREATE, "hooks.json"),
        "resource_subscribe": (OP_CREATE, "resource-subscriptions"),
    }
)


@dataclass(frozen=True)
class AutomationRequest:
    """One write: *op* on *store* by *tool*; ``automation`` is set for a create."""

    tool: str
    op: str
    store: str
    record_id: str
    automation: Automation | None
    args: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))


def _s(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _cron_automation(args: Mapping[str, Any], caller: str) -> Automation:
    if args.get("at") is not None:
        spec = {"kind": "at", "at_ts": args.get("at")}
    elif args.get("cron") or args.get("cron_expr"):
        spec = {"kind": "cron", "cron_expr": args.get("cron") or args.get("cron_expr")}
    else:
        spec = {"kind": "every", "every_secs": args.get("every_secs") or args.get("every")}
    spec["timezone"] = _s(args.get("timezone"))
    if args.get("command"):
        action = Action(ACTION_COMMAND, {"command": args.get("command")})
    elif args.get("script"):
        action = Action(ACTION_SCRIPT, {"script": args.get("script")})
    elif args.get("notify_only") is True:
        action = Action(ACTION_NOTIFY, {"message": _s(args.get("message"))})
    else:
        action = Action(
            ACTION_TURN, {"message": _s(args.get("message")), "agent": _s(args.get("agent"))}
        )
    member = _s(args.get("member_id"))
    return Automation(
        id="cron:",
        store="crons.json",
        record_id="",
        owner=member or caller,
        scope=SCOPE_BOT if member else SCOPE_OWNER,
        trigger=Trigger(TRIGGER_TIME, spec),
        action=action,
    )


def _watch_automation(tool: str, args: Mapping[str, Any], caller: str) -> Automation:
    if tool == "monitor_watch":
        subject = ":".join(p for p in (_s(args.get("kind")), _s(args.get("target"))) if p)
    else:
        subject = _s(args.get("watch")) or "prompt"
    return Automation(
        id="watch:",
        store="autonudge.json",
        record_id="",
        owner=caller,
        scope=SCOPE_SESSION,
        trigger=Trigger(TRIGGER_WATCH, {"subject": subject or tool}),
        action=Action(ACTION_TURN, {"message": _s(args.get("message")), "session": caller}),
    )


def _event_automation(tool: str, args: Mapping[str, Any], caller: str) -> Automation:
    if tool == "register_hook":
        source, session = "webhooks", f"hook:{_s(args.get('hook_id')).strip()}"
    else:
        source, session = f"resource:{_s(args.get('server'))}", caller
    return Automation(
        id=f"{tool}:",
        store=TOOLS[tool][1],
        record_id="",
        owner=caller,
        scope=SCOPE_SESSION,
        trigger=Trigger(TRIGGER_EVENT, {"source": source, "uri": _s(args.get("uri"))}),
        action=Action(ACTION_TURN, {"session": session}),
    )


def request_for(tool: str, args: Mapping[str, Any], *, caller: str = "") -> AutomationRequest:
    """*tool*'s write with *args* (from *caller*), as a request. Never raises for a
    known tool; *args* are carried as given."""
    op, store = TOOLS[tool]
    automation: Automation | None = None
    if op == OP_CREATE:
        if tool == "cron_add":
            automation = _cron_automation(args, caller)
        elif tool in ("monitor_start", "monitor_watch"):
            automation = _watch_automation(tool, args, caller)
        else:
            automation = _event_automation(tool, args, caller)
    record = _s(args.get("job_id")) or _s(args.get("loop_id")) or _s(args.get("watch_id"))
    return AutomationRequest(tool, op, store, record, automation, MappingProxyType(dict(args)))
