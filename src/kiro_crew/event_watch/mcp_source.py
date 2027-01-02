"""A read-only tool of an MCP server the owner connected, as a watch source.

This one source covers every service that has a server: issues, mail, alerts. The owner
names the tool, its arguments, and where in the answer the list and each item's fields
are. :mod:`.presets` has those settings ready for some common servers.

A call goes the way a script cron's ``ctx.call_tool`` goes (``cron_script_mcp``): the same
server launch rules and sandbox, the tools the owner switched off, and the tool gate with
its deny rules and governance, which fails closed. On top of that a watch calls only a
tool that says it is read-only, asked again before every call.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from kiro_crew.event_watch.executor import run_blocking
from kiro_crew.event_watch.sources import (
    SESSION_KEY,
    PollResult,
    WatchError,
    WatchField,
    WatchItem,
    required_text,
)

ANSWER_SECONDS = 90.0
_FILTERS_MAX = 20
_OPS = ("equals", "contains", "in")
_JSON_MAX_CHARS = 8000
#: A bracket that opens JSON, not one in prose such as ``[Note]``.
_JSON_OPENS_RE = re.compile(r'\{\s*(?:["}]|\Z)|\[\s*(?:[\[{"\]]|\Z)')


def _read_only(tool: dict[str, Any]) -> bool:
    hints = tool.get("annotations")
    return (
        isinstance(hints, dict)
        and hints.get("readOnlyHint") is True
        and hints.get("destructiveHint") is not True
    )


def _refuse_own_server(server: str) -> None:
    from kiro_crew.mcp_utils import mcp_server_alias

    if mcp_server_alias(server).lower().startswith("kirocrew-"):
        raise WatchError("invalid", "Kiro Crew's own servers cannot be watched")


def at_path(value: Any, path: str) -> Any:
    """What *path* (keys and list positions joined by dots) leads to, or None."""
    for part in path.split(".") if path else ():
        if isinstance(value, dict):
            value = value.get(part)
        elif isinstance(value, list) and part.isdecimal() and int(part) < len(value):
            value = value[int(part)]
        else:
            return None
    return value


def _text(value: Any) -> str:
    if value is None or isinstance(value, (dict, list)):
        return "" if value is None else json.dumps(value, sort_keys=True, ensure_ascii=False)
    return value if isinstance(value, str) else json.dumps(value)


def parse_answer(text: str) -> Any:
    """The JSON in a tool's text: all of it, one value per line or block, or after a preamble."""
    if not text.strip():
        return []
    decoder = json.JSONDecoder()
    found: list[Any] = []
    at = 0
    while at < len(text):
        starts = [i for i in (text.find("{", at), text.find("[", at)) if i >= 0]
        if not starts:
            break
        try:
            value, at = decoder.raw_decode(text, min(starts))
        except (ValueError, RecursionError):
            if _JSON_OPENS_RE.match(text, min(starts)):
                # Cut short. What is whole inside it is only a part of the list.
                raise WatchError("invalid", "the tool's JSON is incomplete") from None
            if found:
                break
            at = min(starts) + 1
            # Prose may hold a bracket before the payload; a long text full of them is
            # not worth trying one by one.
            if at > 2000:
                break
            continue
        found.append(value)
    if not found:
        raise WatchError("invalid", "the tool did not answer with JSON")
    return found[0] if len(found) == 1 else found


def _root_list(answer: Any) -> Any:
    """The list a whole answer is.

    A server that returns a list sends one text block per item, so one item arrives as
    that item alone, and an empty list as the structured ``{"result": []}``.
    """
    if isinstance(answer, dict):
        wrapped = answer.get("result")
        return wrapped if len(answer) == 1 and isinstance(wrapped, list) else [answer]
    return answer


def _conditions(raw: str, label: str) -> list[dict[str, Any]]:
    """A ``match`` / ``skip`` setting: ``[{"field": path, "equals"|"contains"|"in": value}]``."""
    if not raw:
        return []
    try:
        rows = json.loads(raw)
    except ValueError:
        raise WatchError("invalid", f"{label} is not valid JSON") from None
    rows = [rows] if isinstance(rows, dict) else rows
    if not isinstance(rows, list) or len(rows) > _FILTERS_MAX:
        raise WatchError("invalid", f"{label} is a list of up to {_FILTERS_MAX} conditions")
    for row in rows:
        ops = [op for op in _OPS if isinstance(row, dict) and op in row]
        if (
            len(ops) != 1
            or set(row) != {"field", ops[0]}
            or not isinstance(row["field"], str)
            or (ops[0] == "in" and not isinstance(row["in"], list))
        ):
            example = '{"field": "status", "equals": "open"}'
            raise WatchError("invalid", f"Each condition in {label} looks like {example}")
    return rows


def _holds(row: Any, condition: dict[str, Any]) -> bool:
    value = at_path(row, condition["field"])
    if "equals" in condition:
        return value == condition["equals"] or _text(value) == _text(condition["equals"])
    if "in" in condition:
        return value in condition["in"] or _text(value) in [_text(v) for v in condition["in"]]
    wanted = condition["contains"]
    if isinstance(value, list):
        return wanted in value
    return _text(wanted).casefold() in _text(value).casefold()


def _arguments(raw: str) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        raise WatchError("invalid", "Arguments is not valid JSON") from None
    if not isinstance(value, dict):
        raise WatchError("invalid", 'Arguments is a JSON object, such as {"limit": 25}')
    return value


def _servers(answer_by: float) -> Any:
    from kiro_crew import cron_script

    # The cache is made for a script's short process. This one lives on, and a server
    # the owner changed or switched off must not be called as it was.
    cron_script._resolve_mcp_server.cache_clear()
    return cron_script.KeptMcpServers(
        session_key=SESSION_KEY, answer_by=answer_by, remote_answer_by=answer_by
    )


def _failure(exc: Exception, server: str) -> WatchError:
    """*exc* from an MCP call as the watch's own error, its text redacted and cut."""
    from kiro_crew.monitoring.pull_request import classify_provider_error_text
    from kiro_crew.security import redact

    text = " ".join(redact(str(exc)).split())[:300]
    code = {
        "authentication": "auth",
        "authorization": "auth",
        "rate_limited": "rate_limited",
        "not_found": "not_found",
    }.get(classify_provider_error_text(text).value, "unavailable")
    # The owner's own rules and switches: only they can change what these answer.
    if any(mark in text for mark in (" is refused: ", " is switched off", " is disabled;")):
        code = "auth"
    return WatchError(code, text or f"{server} did not answer")


def read_only_tools(server: str) -> tuple[list[dict[str, str]], bool]:
    """The tools of *server* a watch may call, as ``{name, description}`` rows, and whether
    the server listed them all. Blocking."""
    _refuse_own_server(server)
    servers = _servers(time.monotonic() + ANSWER_SECONDS)
    try:
        listed, complete = servers.list_tools(server)
    except (RuntimeError, ValueError, OSError) as exc:
        raise _failure(exc, server) from exc
    finally:
        servers.close()
    rows = [
        {"name": str(tool.get("name")), "description": str(tool.get("description") or "")[:300]}
        for tool in listed
        if _read_only(tool) and tool.get("name")
    ]
    return rows, complete


def connected_servers() -> list[str]:
    """The names of the MCP servers a watch can use: Crew's own agent spec's, less ours."""
    from kiro_crew.cron_script import _crew_agent_spec

    declared = (_crew_agent_spec() or {}).get("mcpServers")
    names = []
    for name in declared if isinstance(declared, dict) else ():
        try:
            _refuse_own_server(str(name))
        except WatchError:
            continue
        names.append(str(name))
    return sorted(names)


class McpToolSource:
    kind = "mcp_tool"
    label = "MCP server"
    min_interval_seconds = 300
    choices = {"on": ("new and changed", "new")}
    fields = (
        WatchField("server", "Server", help="Its name under MCP servers."),
        WatchField("tool", "Tool", help="Only tools that say they are read-only."),
        WatchField("arguments", "Arguments", required=False, help='JSON, such as {"limit": 25}.'),
        WatchField("items", "List", required=False, help="Where the list is, such as data.issues."),
        WatchField("id", "ID", help="Where an item's ID is, such as key."),
        WatchField(
            "version",
            "Version",
            required=False,
            help="A field that changes when the item does, such as updated.",
        ),
        WatchField("title", "Title", required=False, help="Such as fields.summary."),
        WatchField("url", "Link", required=False, help="Such as html_url."),
        WatchField("status", "Status", required=False, help="Such as status.name."),
        WatchField("on", "Wake for", required=False),
        WatchField(
            "match",
            "Only items where",
            required=False,
            help='JSON, such as [{"field": "priority", "in": ["High", "Highest"]}].',
        ),
        WatchField("skip", "Skip items where", required=False, help="The same form."),
        WatchField("actor", "Author", required=False, help="Where the last author is."),
        WatchField(
            "self", "Ignore items by", required=False, help="The account the agent writes with."
        ),
    )

    def validate(self, params: dict[str, str]) -> dict[str, str]:
        clean = required_text(params, self.fields)
        _refuse_own_server(clean["server"])
        for name in ("arguments", "match", "skip"):
            if len(clean.get(name, "")) > _JSON_MAX_CHARS:
                raise WatchError("invalid", "That setting is too long")
        _arguments(clean.get("arguments", ""))
        _conditions(clean.get("match", ""), "Only items where")
        _conditions(clean.get("skip", ""), "Skip items where")
        if clean.setdefault("on", self.choices["on"][0]) not in self.choices["on"]:
            raise WatchError("invalid", f"Wake for is one of: {', '.join(self.choices['on'])}")
        if ("actor" in clean) != ("self" in clean):
            raise WatchError("invalid", "Author and Ignore items by go together")
        return clean

    async def poll(self, params: dict[str, str], cursor: str) -> PollResult:
        return await run_blocking(self._poll, params)

    def _poll(self, params: dict[str, str]) -> PollResult:
        answer = self._call(
            params["server"], params["tool"], _arguments(params.get("arguments", ""))
        )
        rows = at_path(answer, params["items"]) if params.get("items") else _root_list(answer)
        if not isinstance(rows, list):
            raise WatchError("invalid", f"there is no list at {params.get('items')!r}")
        match = _conditions(params.get("match", ""), "Only items where")
        skip = _conditions(params.get("skip", ""), "Skip items where")
        items = []
        for row in rows:
            if not all(_holds(row, c) for c in match) or any(_holds(row, c) for c in skip):
                continue
            actor = params.get("actor")
            if actor and _text(at_path(row, actor)).casefold() == params["self"].casefold():
                continue
            found = _text(at_path(row, params["id"]))
            if not found:
                raise WatchError("invalid", f"an item has nothing at {params['id']!r}")
            field = {
                name: _text(at_path(row, params[name])) if params.get(name) else ""
                for name in ("version", "title", "url", "status")
            }
            if params.get("on") == "new":
                field["version"] = ""
            items.append(
                WatchItem(
                    found, field["version"], field["title"] or found, field["url"], field["status"]
                )
            )
        return PollResult(tuple(items))

    @staticmethod
    def _call(server: str, tool: str, arguments: dict[str, Any]) -> Any:
        from kiro_crew.cron_script import _scanned_tool_args
        from kiro_crew.sel import sel

        _refuse_own_server(server)
        servers = _servers(time.monotonic() + ANSWER_SECONDS)
        try:
            rows, complete = servers.list_tools(server, tool)
            listed = {str(t.get("name")): t for t in rows}
            if tool not in listed:
                where = "" if complete else " among the first it lists"
                raise WatchError("not_found", f"{server} has no tool called {tool}{where}")
            if not _read_only(listed[tool]):
                raise WatchError("auth", f"{tool} does not say it is read-only")
            try:
                _scanned_tool_args(server, tool, arguments)
            except ValueError as refused:
                raise WatchError("invalid", str(refused)) from None
            # Audit or refuse: nobody is watching this call.
            sel().log_tool_invocation(
                session_key=SESSION_KEY,
                source="event-watch",
                tool_name=f"mcp__{server}__{tool}",
                outcome="invoked",
                critical=True,
            )
            text = servers.call_tool(server, tool, arguments)
        except (RuntimeError, ValueError, OSError) as exc:
            raise _failure(exc, server) from exc
        finally:
            servers.close()
        return parse_answer(text)
