"""The Owner reads of one Bot's MCP servers: ``/v1/crew/owner/bots/{slug}/mcp-servers``.

They read the servers in the Bot's own agent file through the service behind the Bot's
Capabilities page (``GET /api/agents/{name}/capabilities``). Only the servers the file adds
to the worker's own are listed. Nothing here writes the file; the writes are in
``crew_api_owner_bot_mcp_write``.

Who may call: the machine owner alone (``crew_api_owner_bot_config._bot_twin``). A server's
definition says what program this machine runs, so an app, a teammate, the entry port and
an internal caller are refused.

No answer, error or log line holds the value of an environment variable or a header. A
read says whether each one is set, and where its value is kept.
"""

from __future__ import annotations

import logging
import stat
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from aiohttp import web

from kiro_crew.agent_capabilities import (
    CapabilityError,
    _rows,
    safe_view,
)
from kiro_crew.dashboard.crew_api_owner import Handler
from kiro_crew.dashboard.crew_api_owner_bot_config import (
    _bot_twin,
    _error,
)
from kiro_crew.dashboard.handlers._bounded_read import bounded_read
from kiro_crew.platform import redact_via_context

logger = logging.getLogger(__name__)

LIST_OPERATION: Final = "crew_api.owner_bots.mcp_servers.list"
READ_OPERATION: Final = "crew_api.owner_bots.mcp_servers.read"

#: What a read shows in place of an argument or a URL that holds a credential.
MASK: Final = "[REDACTED]"

#: Each 503's text names the file the read could not use, and nothing more.
_UNREAD_BOT_FILE: Final = "the Bot's agent file could not be read"
_UNREAD_WORKER_FILE: Final = (
    "the agent file every Bot's workers share could not be read; the Bot's own file is not at fault"
)
_UNREAD_OTHER: Final = "the Bot's MCP servers could not be read"


class _Refused(Exception):
    """A refusal of the request, with the contract's code. Never carries a value."""

    def __init__(self, status: int, code: str, message: str, param: str | None = None) -> None:
        super().__init__(code)
        self.status, self.code, self.message, self.param = status, code, message, param


def _read_fields(entry: Any) -> dict[str, Any] | None:
    """The fields of *entry* a read shows or masks by; ``None`` for a wrong type."""
    from kiro_crew.agent_state import capability_launch_fields

    fields = capability_launch_fields(entry)
    if fields is None:
        return None
    oauth = entry.get("oauth")
    if isinstance(oauth, dict) and isinstance(secret := oauth.get("clientSecret"), str):
        fields["oauth"] = {"clientSecret": secret}  # masked wherever another field repeats it
    return fields


def _registered_fields(name: str, entry: dict[str, Any]) -> dict[str, Any]:
    """What starts for *entry*, an app's registration, in the fields a read shows or masks by.

    The app wrote it, so a wrong type there is not a fault of the Bot's file. The whole
    registration is masked first, while every field that names a credential still stands
    beside the others, and the launch's own reader then says what each field starts as.
    An argument that is not text shows no launch line: it starts as its JSON text, where a
    credential cannot be told from the rest.
    """
    from kiro_crew.agent_sdk.agent_specs import started_server
    from kiro_crew.mcp_cleanup import mcp_entry_is_registry_governed, mcp_entry_is_remote

    bare: dict[str, Any] = {k: entry[k] for k in ("disabled",) if k in entry}
    if mcp_entry_is_registry_governed(entry):
        return {**bare, "type": entry["type"]}  # the catalog says what starts
    args = entry.get("args")
    args = args if isinstance(args, list) else []
    if not all(isinstance(arg, str) for arg in args):
        return bare
    # Both maps, whichever is shown: a value of either is masked where it is repeated.
    maps: dict[str, Any] = {}
    try:
        for key in ("env", "headers"):
            values = entry.get(key)
            values = values if isinstance(values, dict) else {}
            maps[key] = {str(k): str(v) for k, v in values.items()}
    except RecursionError:
        return bare  # nested past what has a text
    oauth = entry.get("oauth")
    secret = oauth.get("clientSecret") if isinstance(oauth, dict) else None
    secret = secret if isinstance(secret, str) else ""
    line = {k: v for k in ("type", "command", "url") if isinstance(v := entry.get(k), str)}
    masked = safe_view({**line, **maps, "args": args, "oauth": {"clientSecret": secret}})
    if not mcp_entry_is_remote(entry):
        masked.pop("url", None)
    # The maps go in as they are: a read shows only whether each value is set, and where.
    started = started_server(name, {**masked, **maps})
    return {**bare, **maps, **started} if started else bare


def _file_servers(spec: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """The servers *spec* holds, or ``invalid_spec`` when it is not a valid agent.

    ``autoApprove`` must be a list of names. The shared reader walks a string letter by
    letter, so ``"read"`` would read as four approvals.
    """
    from kiro_crew.agent_capabilities_fields import FieldRefusal, approval_names, transport_field

    # The rest of the file is judged by the Capabilities page's own reader.
    _rows({**spec, "mcpServers": {}}, {})
    servers = spec.get("mcpServers", {})
    if not isinstance(servers, dict):
        raise FieldRefusal("mcpServers")
    fields: dict[str, dict[str, Any]] = {}
    for name, entry in servers.items():
        read = _read_fields(entry)
        if read is None:
            raise FieldRefusal(transport_field(name, entry))
        fields[name] = read
        approval_names(name, entry)
    return fields


def _require_own_file(bot: str, template: object) -> None:
    """Refuse a Bot, bound to *template*, that has no agent file of its own.

    One look at the file's name, which follows no link. A link there, even one that leads
    nowhere, is a file the owner must fix. A regular file is left to the protected read,
    which also answers for one that is gone by then.
    """
    from kiro_crew import platform_compat
    from kiro_crew.agent_files import is_mate_service_agent
    from kiro_crew.mate_config import mate_config_path

    found = None
    if template == bot and not is_mate_service_agent(bot):
        try:
            found = platform_compat.stat_unless_absent(mate_config_path(bot), follow_symlinks=False)
        except OSError:
            raise _Refused(503, "capabilities_unavailable", _UNREAD_BOT_FILE) from None
    if found is not None and stat.S_ISLNK(found.st_mode):
        raise CapabilityError("invalid_spec")
    if found is None or not stat.S_ISREG(found.st_mode):
        raise _Refused(
            409,
            "bot_file_required",
            "this Bot shares an agent template and has no agent file of its own to hold servers",
        )


class _File:
    """One read of a Bot's agent file: its revision and its own servers. Blocking."""

    def __init__(self, bot: str, template: object) -> None:
        from kiro_crew import mate_capabilities
        from kiro_crew.agent_sdk import agent_specs
        from kiro_crew.config.paths import mate_agents_dir
        from kiro_crew.mate_worker import (
            MATE_WORKER_AGENT,
            _use_registered_app_launch_lines,
            worker_additions,
        )

        _require_own_file(bot, template)
        unread: list[Any] = []
        try:
            _path, spec = mate_capabilities._load_spec(bot, unread=unread)
        except CapabilityError:
            if unread:
                # The disk failed the read; the file itself was not refused.
                raise _Refused(503, "capabilities_unavailable", _UNREAD_BOT_FILE) from None
            raise
        fields = _file_servers(spec)
        #: The file as it was read, and every server in it, one the merge leaves out included.
        self.spec: dict[str, Any] = spec
        self.names = frozenset(fields)
        self.revision = mate_capabilities._revision(spec)
        try:
            base = agent_specs.load_agent_spec(mate_agents_dir(), MATE_WORKER_AGENT)
        except agent_specs.AgentSpecUnreadable:
            raise _Refused(503, "capabilities_unavailable", _UNREAD_WORKER_FILE) from None
        base_servers = base.get("mcpServers")
        #: The servers every Bot's workers have: one of these names is never the Bot's own.
        self.shared_names = frozenset(base_servers if isinstance(base_servers, dict) else ())
        #: The servers the worker merge takes from the Bot's file, decided by the merge itself.
        self.servers: dict[str, dict[str, Any]] = worker_additions(base, {"mcpServers": fields})[
            "mcpServers"
        ]
        # An app's server starts as the app registers it now, whatever the file says.
        written = dict(self.servers)
        _use_registered_app_launch_lines(base, {"mcpServers": self.servers})
        #: The servers whose launch line is the app's registration, not the file's.
        self.from_app = {n for n, e in self.servers.items() if e is not written[n]}
        for name in self.from_app:
            self.servers[name] = _registered_fields(name, self.servers[name])


# ── what a read shows ────────────────────────────────────────────────────────


def _values_view(values: Any, *, vault: bool, from_app: bool) -> dict[str, Any]:
    """Each name of an env or header map with whether it is set and where it is kept.

    A value the vault does not hold is kept where the launch line came from: the Bot's
    file, or the app's registration when the app's server is started as the app
    registers it, so editing the file would not change it.
    """
    from kiro_crew.mcp_gateway.secret_uri import secret_reference_keys

    values = values if isinstance(values, dict) else {}
    referenced = set(secret_reference_keys(values)) if vault else set()
    return {
        redact_via_context(name): {
            "set": bool(value),
            "stored_in": (
                "vault" if name in referenced else "app_registration" if from_app else "agent_file"
            ),
        }
        for name, value in values.items()
    }


def _view(name: str, entry: dict[str, Any], revision: str, *, from_app: bool) -> dict[str, Any]:
    from kiro_crew.mcp_cleanup import mcp_entry_is_muted

    shown = safe_view(entry)
    view: dict[str, Any] = {"object": "crew.bot_mcp_server", "name": name, "revision": revision}
    if (kind := _kind(entry)) == "url":
        view["url"] = shown.get("url") or ""
        view["headers"] = _values_view(entry.get("headers"), vault=False, from_app=from_app)
    elif kind == "command":
        view["command"] = shown["command"]
        view["args"] = shown.get("args") or []
        view["env"] = _values_view(entry.get("env"), vault=True, from_app=from_app)
    # No route here tries a server, so none can say that one works.
    view["status"] = {"state": "disabled" if mcp_entry_is_muted(entry) else "not_checked"}
    return view


def _kind(entry: Mapping[str, Any]) -> str:
    """What says what *entry* starts or reaches: ``registry``, ``url``, ``command`` or nothing.

    A ``type: registry`` entry follows the organization's catalog, whatever command or URL
    stands beside it.
    """
    from kiro_crew.mcp_cleanup import mcp_entry_is_registry_governed, mcp_entry_is_remote

    if mcp_entry_is_registry_governed(entry):
        return "registry"
    return "url" if mcp_entry_is_remote(entry) else "command" if entry.get("command") else ""


@dataclass(frozen=True)
class _Target:
    """The Bot a request names, and how its file is read."""

    bot: str
    template: object
    #: The id its running workers are known by (``members.crewmate_worker_member_id``).
    member_id: str

    def open(self) -> _File:
        """One read of the file. Blocking."""
        return _File(self.bot, self.template)

    async def read(self) -> _File:
        # The Capabilities page's pool and deadline: a drive that hangs holds neither
        # the owner's request nor the threads the rest of the gateway shares.
        return await bounded_read(lambda _name: self.open(), self.bot, what="MCP servers")


#: One route's own work, given the request and the Bot it names.
Work = Callable[[web.Request, _Target], Awaitable[web.StreamResponse]]


def _invalid_file(exc: Exception) -> _Refused:
    """The refusal of a file that is not a valid agent, with the field at fault when known.

    ``detail`` is a field's name (``mcpServers.tickets.args``), never its value.
    """
    message = "the Bot's agent file is not a valid agent; correct it first"
    if field := str(getattr(exc, "detail", "") or ""):
        message += f" (field {redact_via_context(field)})"
    return _Refused(409, "invalid_spec", message)


def owner_route_of(
    work: Work, operation: str, *, audit_required: bool = True
) -> Callable[[Handler], Handler]:
    """The builder of *work*'s Owner route, whose failures are answered without their text."""

    async def _run(request: web.Request, _twin: Handler, bot: str, cfg: Any) -> web.StreamResponse:
        refused: _Refused
        try:
            agent = cfg.agents.get(bot)
            target = _Target(
                bot, getattr(agent, "kiro_agent", ""), str(getattr(agent, "member_id", "") or "")
            )
            return await work(request, target)
        except (CapabilityError, RecursionError) as exc:
            # The protected read refused the file, or the file is not an agent. JSON nested
            # past what the parser takes is not one either.
            refused = _invalid_file(exc)
        except _Refused as exc:
            refused = exc
        except (OSError, ValueError) as exc:
            # The error can quote the file, so only its type is logged.
            logger.warning("Bot MCP servers: %s failed: %s", operation, type(exc).__name__)
            refused = _Refused(503, "capabilities_unavailable", _UNREAD_OTHER)
        return _error(request, refused.status, refused.code, refused.message, refused.param)

    return lambda twin: _bot_twin(twin, operation, _run, audit_required=audit_required)


def _read_route(
    step: Callable[[web.Request, _File], web.StreamResponse], operation: str
) -> Callable[[Handler], Handler]:
    async def _work(request: web.Request, target: _Target) -> web.StreamResponse:
        return step(request, await target.read())

    # Unrecorded like every read here, and served while the log cannot start: a removal
    # needs the revision a read gives.
    return owner_route_of(_work, operation, audit_required=False)


def _found(file: _File, name: str) -> dict[str, Any]:
    if name not in file.servers:
        raise _Refused(404, "not_found", "this Bot has no MCP server of its own by that name")
    return file.servers[name]


def _list(_request: web.Request, file: _File) -> web.Response:
    data = [
        _view(n, e, file.revision, from_app=n in file.from_app) for n, e in file.servers.items()
    ]
    return web.json_response({"object": "list", "revision": file.revision, "data": data})


def _read(request: web.Request, file: _File) -> web.Response:
    name = request.match_info["server"]
    entry = _found(file, name)
    return web.json_response(_view(name, entry, file.revision, from_app=name in file.from_app))


#: Each route's builder, given the handler of the Capabilities page's route.
list_route = _read_route(_list, LIST_OPERATION)
read_route = _read_route(_read, READ_OPERATION)
