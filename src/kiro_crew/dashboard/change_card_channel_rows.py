"""A change card's rows as a messaging channel shows them: one reading per row shape.

A card's rows (``changes``) come from its kind's preview (``change_card_catalog_*``,
``change_card_hook``, ``change_card_memory``, ``change_card_mcp_server``,
``mate_capability_catalog``), and the dashboard draws each shape its own way
(``website/src/cards/CardChanges.tsx`` and the kind bodies). A channel card says the
same in text, so the owner presses on what the dashboard would show:

* ``add`` / ``remove`` lists: ``Label: + a, b; − c``. A ``before`` / ``after``
  beside them is the whole list, which the items already say.
* An MCP server's environment or headers (``PAIR_NAMES_KEY``): the names alone, as
  ``Environment: added A; changed B; removed C``. Everyone in the conversation reads
  a channel card, so the values stay on the owner's dashboard.
* An ``addition`` (a capabilities card's server or skill): the dashboard's sentence,
  where the server comes from and what runs without asking.
* A memory row (``memory_change``): the rows Apply changes, each under its heading
  ("Delete fact", "Edit fact" with the current and the new text, "Fact", ...).
* An offer the dashboard draws as tick boxes: a hook's scope ("Runs in"), a goal's
  Heartbeat, an MCP server's sharing, as what Apply stores.
* A known field's value in the dashboard's words: a cron line as its schedule, an
  approval mode as the picker names it, an import's crons, skills and files.
* Any other value as text: a list item by item, a mapping as ``key: value`` pairs,
  never a JSON dump. ``before → after`` only when there was a value before.

After the rows, two lines the dashboard draws outside them: the card's ``scope`` as
its "Affects" row (:func:`affects_text`), and an MCP server card's restart box as
what Apply does to the open chats (:func:`mcp_server_options`).

A row the dashboard keeps behind Details (``detail``) is not drawn here: the
dashboard's own card shows it only on request, and a line says it has more. Each
text is whole: a channel card that cannot carry every row is drawn with no buttons
(``change_card_channel.drawn``).

An app, skill or plugin card (:data:`DASHBOARD_WORDED_KINDS`) is worded by the
dashboard's own bodies: a state as a word, each permission under the heading that
says whether the install approves it, with what it lets the app do, a file as added
or running code. Of those cards a channel draws only the rows that read the same as
text (:data:`_PLAIN_FIELDS`); every other row is left to the dashboard, counted in
the line that says it has more, and the card's Apply and Undo stay there too
(:func:`dashboard_only_rows`, ``change_card_channel.needs_dashboard``).
"""

from __future__ import annotations

import re
from typing import Any

from kiro_crew import change_card_app_kinds as app_kinds
from kiro_crew import change_card_app_plans as app_plans
from kiro_crew import change_card_skill_kinds as skill_kinds
from kiro_crew import change_card_skill_plans as skill_plans
from kiro_crew.change_card_hook import EFFECT_FIELD, MATCHER_FIELD, SCOPE_OFFER_FIELD
from kiro_crew.change_card_mcp_server import (
    KIND_MCP_SERVER,
    OPTION_USE_NOW,
    PAIR_NAMES_KEY,
    SHARE_OFFER_FIELD,
)
from kiro_crew.change_card_memory import ROW_FIELD as MEMORY_ROW_FIELD

#: A goal card's Heartbeat offer row (``change_card_catalog_plans.GOAL_HEARTBEAT_FIELD``).
HEARTBEAT_OFFER_FIELD = "heartbeat_offer"

EMPTY = "(empty)"
ARROW = " \u2192 "
MINUS = "\u2212"

_APPROVAL_MODES = {"normal": "Normal", "trust_reads": "Reads", "trust": "Trust"}
_APPROVAL_HINTS = {
    "normal": (
        "Looks things up on its own, like reading files, searching the web or running "
        "read-only shell commands, and asks you for everything else."
    ),
    "trust_reads": (
        "Looks things up on its own, including in its memory, past chats, skills and "
        "knowledge library, and asks you for everything else."
    ),
    "trust": "Works in its chat without asking you first.",
}
_IMPORT_APPROVAL_HINT = "Looks things up on its own and otherwise asks like your other bots."
_LEFT_OUT = {
    "crons": "Scheduled jobs",
    "keyResults": "Key results",
    "avatar": "Picture",
    "model": "Model preference",
    "dashboardTemplate": "Dashboard layout",
}
_NOT_INCLUDED_PRIVATE = (
    "Its memory, chat history, saved credentials, and the sender's approval settings"
)
_HOOK_CAN_STOP = (
    "Before the agent takes a step listed under \u201cRuns before\u201d, this command checks "
    "it and can stop it."
)
_EVERY_TOOL_CALL = "Every tool call"
_INHERITED = "Inherited"
#: A hook matcher made only of plain tool names, alone or joined by ``|``.
_MATCHER_TOOL_NAMES = re.compile(r"[\w@./-]+(\|[\w@./-]+)*")
_PAIR_CHANGES = ("added", "changed", "removed")
#: The dashboard's own words (``components.changeCards.scope_label``, ``scope_count_one``,
#: ``scope_count_other``, ``mcp_server_use_now``, ``mcp_server_use_now_remove``,
#: ``mcp_server_restart_cost``).
_SCOPE_LABEL = "Affects"
_SCOPE_COUNT_ONE = "Affects {count} member"
_SCOPE_COUNT_OTHER = "Affects {count} members"
_USE_NOW = "Restart open chats to use it"
_USE_NOW_REMOVE = "Restart open chats to stop using it"
_RESTART_COST = (
    "Because this server is shared, or stops being shared, pressing Apply restarts your "
    "open chats, even with the restart box unticked. A busy chat restarts when its reply ends."
)
#: The card kinds whose rows the dashboard words in its own bodies (``AppToolsBody``,
#: ``CardChanges``' value words): a channel draws only their :data:`_PLAIN_FIELDS`.
DASHBOARD_WORDED_KINDS = frozenset(app_kinds.KINDS) | frozenset(skill_kinds.KINDS)
#: The rows of those kinds whose value is plain text under a plain label, so the
#: channel's ``Label: value`` reads as the dashboard's row does.
_PLAIN_FIELDS = frozenset(
    {
        app_plans.VERSION_FIELD,
        app_plans.TRUST_FIELD,
        skill_plans.NAME_FIELD,
        skill_plans.DESCRIPTION_FIELD,
        skill_plans.FROM_FIELD,
        skill_plans.SKILL_FOLDER_FIELD,
        skill_plans.FOLDER_FIELD,
        skill_plans.APP_NAME_FIELD,
    }
)
#: A letter, digit or ``_``: a name the title holds next to one is part of a longer word.
_WORD = re.compile(r"\w")


def _mapping(value: dict[str, Any]) -> str:
    return ", ".join(f"{k}: {_nested(v)}" for k, v in value.items()) or EMPTY


def _nested(value: Any) -> str:
    """A value inside a mapping or a list, bracketed when it is a mapping itself."""
    if isinstance(value, dict):
        return f"({_mapping(value)})"
    return text_of(value)


def text_of(value: Any) -> str:
    """Any row value as plain text: never a JSON dump."""
    if value is None or value == "" or value == [] or value == {}:
        return EMPTY
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        sep = "; " if any(isinstance(v, (dict, list)) for v in value) else ", "
        return sep.join(_nested(v) for v in value)
    if isinstance(value, dict):
        return _mapping(value)
    return str(value)


def _empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _schedule(expr: str, tz_name: Any = "") -> str:
    """A cron line as the Schedule page says it, and the line itself."""
    from kiro_crew.cron import CronSchedule
    from kiro_crew.cron_service.schedule import format_schedule

    try:
        words = format_schedule(
            CronSchedule(kind="cron", cron_expr=expr), tz_name if isinstance(tz_name, str) else ""
        )
    except Exception:
        return expr
    return expr if not words or words.strip() == expr.strip() else f"{words} ({expr})"


def _reach(server: Any) -> str:
    o = server if isinstance(server, dict) else {}
    name = text_of(o.get("name"))
    if isinstance(o.get("host"), str) and o["host"]:
        return f"{name}: reaches the service at {o['host']}"
    if isinstance(o.get("command"), str) and o["command"]:
        return f"{name}: runs {o['command']} on this computer"
    return name


def _import_cron(job: Any) -> str:
    o = job if isinstance(job, dict) else {}
    expr = o.get("cron_expr")
    when = _schedule(expr, o.get("timezone")) if isinstance(expr, str) else ""
    lines = [f"{text_of(o.get('name'))}: {when} (arrives paused)"]
    for key in ("message", "script"):
        if isinstance(o.get(key), str) and o[key]:
            lines.append(o[key])
    if isinstance(o.get("timezone"), str) and o["timezone"]:
        lines.append(f"time zone {o['timezone']}")
    return "\n".join(lines)


def _import_skill(ref: Any) -> str:
    o = ref if isinstance(ref, dict) else {}
    source = o.get("source")
    app = source[4:] if isinstance(source, str) and source.startswith("app:") else ""
    name = text_of(o.get("name"))
    return f"{name} (from the {app} app)" if app else name


def _carried_skill(skill: Any) -> str:
    o = skill if isinstance(skill, dict) else {}
    count = len(o["files"]) if isinstance(o.get("files"), list) else 0
    return f"{text_of(o.get('name'))} (files: {count})"


def value_of(row: dict[str, Any], value: Any, card: dict[str, Any] | None = None) -> str:
    """*value*, one side of *row*, in the words the dashboard's card uses for its field."""
    field = row.get("field")
    if field == "cron_expr" and isinstance(value, str) and value:
        return _schedule(value, (card or {}).get("timezone"))
    if field == EFFECT_FIELD and value == "can_stop":
        return _HOOK_CAN_STOP
    if field == MATCHER_FIELD and value == "":
        return _EVERY_TOOL_CALL
    if field == MATCHER_FIELD and isinstance(value, str) and _MATCHER_TOOL_NAMES.fullmatch(value):
        return " or ".join(value.split("|"))
    if field == "reasoning_effort" and value == "":
        return _INHERITED
    if field in ("approval_mode", "import_approval") and value in _APPROVAL_MODES:
        return _APPROVAL_MODES[value]
    if field == "not_included" and value == "private":
        return _NOT_INCLUDED_PRIVATE
    if isinstance(value, list):
        if field == "template_auto_approve":
            return "; ".join(_reach(v) for v in value) or EMPTY
        if field == "not_imported":
            return ", ".join(_LEFT_OUT.get(str(v), str(v)) for v in value) or EMPTY
        if field == "import_crons":
            return "\n".join(_import_cron(v) for v in value) or EMPTY
        if field == "import_skills":
            return ", ".join(_import_skill(v) for v in value) or EMPTY
        if field == "carried_skills":
            return ", ".join(_carried_skill(v) for v in value) or EMPTY
        if field == "carried_scripts":
            files = [text_of(v.get("file")) if isinstance(v, dict) else text_of(v) for v in value]
            return ", ".join(files) or EMPTY
    if field == "carried_avatar" and isinstance(value, dict):
        return f"{text_of(value.get('type'))} picture"
    return text_of(value)


def _hint(row: dict[str, Any]) -> str:
    """The line the dashboard writes under a value that grants something."""
    if row.get("field") == "approval_mode" and isinstance(row.get("after"), str):
        return _APPROVAL_HINTS.get(row["after"], "")
    if row.get("field") == "import_approval":
        return _IMPORT_APPROVAL_HINT
    return ""


def _label(row: dict[str, Any]) -> str:
    if row.get("field") == "goal" and type(row.get("number")) is int:
        return f"Goal {row['number']}"
    return str(row.get("label") or "Change")


def _labelled(label: str, value: str) -> str:
    """``label: value``, the value on its own lines when it has more than one."""
    return f"{label}:\n{value}" if "\n" in value else f"{label}: {value}"


def _list_edit(row: dict[str, Any]) -> str:
    parts = []
    if row.get("add"):
        parts.append("+ " + ", ".join(_nested(v) for v in row["add"]))
    if row.get("remove"):
        parts.append(f"{MINUS} " + ", ".join(_nested(v) for v in row["remove"]))
    return _labelled(_label(row), "; ".join(parts))


def _pair_names(row: dict[str, Any]) -> str:
    """An env or headers row as the names it touches, grouped by what Apply does."""
    named = [p for p in row[PAIR_NAMES_KEY] if isinstance(p, dict)]
    parts = []
    for change in _PAIR_CHANGES:
        names = [text_of(p.get("name")) for p in named if p.get("change") == change]
        if names:
            parts.append(f"{change} {', '.join(names)}")
    return _labelled(_label(row), "; ".join(parts) or EMPTY)


def _addition(addition: dict[str, Any]) -> str:
    name = text_of(addition.get("name"))
    if addition.get("kind") == "skill":
        return f"Give the worker the {name} skill."
    origin = addition.get("origin")
    if origin == "gateway":
        source = "This gateway already runs it, so no new code comes in."
    elif origin == "registry" and addition.get("registry_name"):
        source = (
            f"It is installed from {addition['registry_name']} "
            f"({text_of(addition.get('registry_id'))}) for this worker only."
        )
    elif origin == "registry":
        source = (
            f"It is installed from the MCP registry ({text_of(addition.get('registry_id'))}) "
            "for this worker only."
        )
    else:
        source = "It is set up on this card for this worker only."
    tools = [str(t) for t in addition.get("auto_approve") or []]
    if addition.get("auto_approve_all"):
        unasked = "Every tool runs without asking you."
    elif tools:
        unasked = f"Runs without asking you: {', '.join(tools)}."
    else:
        unasked = (
            "Adds no new grant to run a tool without asking; your current approval "
            "settings still apply."
        )
    return f"Give the worker {name}. {source} {unasked}"


def _scope(row: dict[str, Any]) -> str:
    raw = row.get("after")
    after: dict[str, Any] = raw if isinstance(raw, dict) else {}
    parts = []
    if after.get("bot"):
        parts.append(f"{text_of(row.get('bot_name') or after['bot'])} and its tasks")
    if after.get("folder"):
        parts.append(f"Chats working in {after['folder']}")
    return _labelled(_label(row), " and ".join(parts) if parts else "All chats")


def _interval(minutes: Any) -> str:
    m = minutes if type(minutes) is int and minutes > 0 else 60
    return f"{m} min" if m < 60 else f"{m / 60:g} hr"


def _heartbeat(row: dict[str, Any]) -> str:
    if row.get("after") is not True:
        return _labelled(_label(row), "off")
    return _labelled(_label(row), f"on. Runs about every {_interval(row.get('interval'))}.")


_MEMORY_DELETE = {"episode": "Delete experience", "directive": "Delete lesson"}
_MEMORY_EDIT = {"episode": "Edit experience", "directive": "Edit lesson"}
_MEMORY_SEND = {"episode": "Experience"}


def _memory(row: dict[str, Any], card: dict[str, Any]) -> str:
    kind = row.get("memory_kind")
    before = text_of(row.get("before"))
    if row.get("action") == "send":
        if kind == "directive":
            raw_params = card.get("params")
            members = (scope_of(card) or ([], 0, False))[0]
            params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
            to = str((members[0] if members else "") or params.get("to") or "")
            return _labelled(f"Lesson \u00b7 {to} follows it", before)
        return _labelled(_MEMORY_SEND.get(str(kind), "Fact"), before)
    if row.get("action") == "edit":
        heading = _MEMORY_EDIT.get(str(kind), "Edit fact")
        return f"{heading}:\nCurrent: {before}\nNew: {text_of(row.get('after'))}"
    return _labelled(_MEMORY_DELETE.get(str(kind), "Delete fact"), before)


_MEMORY_RANK = {"directive": 0, "episode": 1}


def _memory_rows(card: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The memory rows Apply changes, in the dashboard's order."""
    ticked = [
        r
        for r in rows
        if r.get("field") == MEMORY_ROW_FIELD
        and type(r.get("index")) is int
        and r.get("included") is not False
    ]
    if card.get("kind") == "memory.send":
        ticked.sort(key=lambda r: _MEMORY_RANK.get(str(r.get("memory_kind")), 2))
    return ticked


def row_text(row: dict[str, Any], card: dict[str, Any] | None = None) -> str:
    """*row*, one of *card*'s changes, as whole channel text."""
    card = card or {}
    field = row.get("field")
    if isinstance(row.get("addition"), dict):
        return _addition(row["addition"])
    if field == MEMORY_ROW_FIELD:
        return _memory(row, card)
    if field == SCOPE_OFFER_FIELD:
        return _scope(row)
    if field == HEARTBEAT_OFFER_FIELD:
        return _heartbeat(row)
    if field == SHARE_OFFER_FIELD:
        return _labelled(_label(row), "on" if row.get("after") is True else "off")
    if isinstance(row.get(PAIR_NAMES_KEY), list):
        return _pair_names(row)
    if row.get("add") or row.get("remove"):
        return _list_edit(row)
    label = _label(row)
    if "after" not in row and "before" not in row:
        return label
    after = value_of(row, row.get("after"), card)
    before = row.get("before")
    shown = (
        after
        if "before" not in row or (_empty(before) and value_of(row, before, card) == EMPTY)
        else f"{value_of(row, before, card)}{ARROW}{after}"
    )
    if row.get("once") and isinstance(row.get("timezone"), str) and row["timezone"]:
        shown = f"{shown} ({row['timezone']})"
    hint = _hint(row)
    return _labelled(label, f"{shown}\n{hint}" if hint else shown)


def scope_of(card: dict[str, Any]) -> tuple[list[str], int, bool] | None:
    """*card*'s ``scope``: the members it names, how many it reaches, and whether the
    gateway marks that one member as the card's own subject. ``None`` without one."""
    raw = card.get("scope")
    if not isinstance(raw, dict):
        return None
    listed = raw.get("members")
    members = [m for m in listed if isinstance(m, str)] if isinstance(listed, list) else []
    count = raw["count"] if type(raw.get("count")) is int else len(members)
    return members, count, raw.get("only_this_member") is True


def _repeats_title(title: str, name: str) -> bool:
    """Whether *title* names *name* as a whole word (``scopeRepeatsTitle``)."""
    name = name.strip()
    at = title.find(name) if name else -1
    while at != -1:
        before, after = title[at - 1 : at], title[at + len(name) : at + len(name) + 1]
        if not _WORD.match(before) and not _WORD.match(after):
            return True
        at = title.find(name, at + 1)
    return False


def affects_text(card: dict[str, Any]) -> str:
    """*card*'s ``scope`` as the dashboard's "Affects" row, or ``""``.

    The dashboard's rule (``ChangeCard``): left out when it only repeats the title,
    which is when the gateway marks its one member as the card's own subject and the
    title names that member. A complete name list says how many; a count is shown
    only when some members go unnamed.
    """
    scope = scope_of(card)
    if scope is None:
        return ""
    members, count, own = scope
    if own and count == 1 and len(members) == 1:
        if _repeats_title(str(card.get("title") or ""), members[0]):
            return ""
    if members and len(members) == count:
        return f"{_SCOPE_LABEL}: {', '.join(members)}"
    counted = (_SCOPE_COUNT_ONE if count == 1 else _SCOPE_COUNT_OTHER).format(count=count)
    return f"{counted}: {', '.join(members)}" if members else counted


def _restarts_chats_anyway(card: dict[str, Any], use_now: bool) -> bool:
    """Whether Apply restarts the open chats whatever the restart box says (the
    dashboard's ``McpServerOptions``): the plan shares the server, or stops sharing it
    with the box unticked."""
    for step in (card.get("plan") or {}).get("apply") or []:
        if not isinstance(step, dict) or step.get("method") != "POST":
            continue
        raw_body = step.get("body")
        body: dict[str, Any] = raw_body if isinstance(raw_body, dict) else {}
        if step.get("path") == "/api/mcp-gateway/servers/stub" and body.get("stub") is True:
            return True
        if step.get("path") == "/api/sessions/restart" and not use_now:
            return True
    return False


def mcp_server_options(card: dict[str, Any]) -> list[str]:
    """An MCP server card's restart box, as what Apply does to the open chats, and the
    dashboard's line when Apply restarts them anyway. Empty for any other kind."""
    if card.get("kind") != KIND_MCP_SERVER:
        return []
    raw = card.get("params")
    params: dict[str, Any] = raw if isinstance(raw, dict) else {}
    use_now = params.get(OPTION_USE_NOW) is not False
    label = _USE_NOW_REMOVE if params.get("action") == "remove" else _USE_NOW
    lines = [_labelled(label, "on" if use_now else "off")]
    if _restarts_chats_anyway(card, use_now):
        lines.append(_RESTART_COST)
    return lines


def _dashboard_only(card: dict[str, Any], row: dict[str, Any]) -> bool:
    """Whether *row* of *card* is worded by the dashboard alone (the module docstring)."""
    return card.get("kind") in DASHBOARD_WORDED_KINDS and row.get("field") not in _PLAIN_FIELDS


def dashboard_only_rows(card: dict[str, Any]) -> int:
    """How many of *card*'s rows a channel leaves to the dashboard's own words."""
    return sum(
        1 for c in card.get("changes") or [] if isinstance(c, dict) and _dashboard_only(card, c)
    )


def card_rows(card: dict[str, Any]) -> tuple[list[str], int]:
    """*card*'s rows as the dashboard shows them first, and how many it keeps behind
    Details or words in its own bodies (:func:`dashboard_only_rows`). A memory card's
    rows are the ones Apply changes. Its "Affects" row and an MCP server card's
    restart box follow, as the dashboard draws them after the rows."""
    every = [c for c in card.get("changes") or [] if isinstance(c, dict)]
    rows = [c for c in every if not _dashboard_only(card, c)]
    main = [r for r in rows if not r.get("detail")]
    details = len(every) - len(main)
    if not main and rows:
        main, details = rows, len(every) - len(rows)
    left = 0
    if any(r.get("field") == MEMORY_ROW_FIELD for r in main):
        memory = _memory_rows(card, main)
        others = [r for r in main if r.get("field") != MEMORY_ROW_FIELD]
        left = len(main) - len(others) - len(memory)
        main = others + memory
    texts = [row_text(r, card) for r in main]
    if left:
        texts.append(f"Unticked, so Apply leaves them as they are: {left}")
    affects = affects_text(card)
    if affects:
        texts.append(affects)
    texts.extend(mcp_server_options(card))
    return texts, details
