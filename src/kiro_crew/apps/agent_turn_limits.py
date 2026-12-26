"""A pooled task's tool allowlist and budget, and what it spent (App Kit level 43).

``ctx.turns.pool().run`` (``apps/agent_turn_pool.py``) takes more from the caller than a
level-38 task did, and this module holds what it means. The owner's ruling (D14, option
A) is: the allowlist may only narrow what the app agent already has, and the result
carries the cost and the turn count and the call stops when its budget runs out.
Running a task unattended is ``agent_turn_unattended``'s, on the same controls.

* **The allowlist narrows.** ``tools`` names tools in the agent spec's vocabulary: a
  built-in (``fs_read``, kiro-cli's short ``read`` and ``@builtin/read`` alike), one MCP
  tool (``@server/tool``) or a whole server (``@server``); a wildcard is refused, so an
  entry names what it allows. It is intersected with the ``tools`` the app's own
  registered spec declares (:func:`narrow`): a name the agent does not have is dropped,
  never added, and an empty intersection refuses the call. Every permission request is
  then asked against what is left, by the identity the host read from the frame
  (``mcp_identity_trusted``, the stamped tool name), never by the model's title; a call
  that names no such identity is not on the list.
* **Nothing bypasses it.** A call the spec approves itself (``allowedTools``, a server's
  ``autoApprove``, a ``permissions`` allow rule, a ``toolsSettings`` key that does not
  only narrow, ``web_fetch.trusted`` among them, or a server the spec takes from the
  user's ``mcp.json`` or KAS powers) never reaches a permission request, so no allowlist
  could be asked of it: a task with an allowlist whose agent's spec approves any call
  itself is refused. So is one that leaves out a built-in the agent has and the harness
  runs unasked (kiro-cli's reads and searches inside the session's folder,
  :func:`unasked_left_out`).
* **The budget.** ``max_turns`` caps the agent's steps (its tool calls, counted from the
  turn's stream, the count ``stream_and_collect``'s own ``max_turns`` caps) and
  ``max_credits`` the credits the backend bills for the call, which is the cost on the
  backends a pooled turn runs on (Kiro and KAS bill in credits, never in dollars). The
  step past the cap, or any event once the billed credits reach their cap, stops the
  turn: the provider is asked to cancel, every later permission request is refused, and
  the result says which cap stopped it. The credits are every attempt's the turn's stream
  bills, a retried or continued prompt's included, the same sum the result reports. Kiro
  and KAS report a prompt's credits when the prompt closes, so the credit cap stops a
  call at the next event after that and no sooner. The result always carries the credits
  and the steps.

Every refusal writes one SEL row: the call-level ones through the pool's ``agent_turn``
denial row, a permission request's through ``_resolve_permission``, whose ``turn_floor``
is :meth:`TaskControls.floor` (``metadata.mechanism`` one of the ``MECHANISM_*`` names).
Nothing here names an app.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import re
from collections.abc import Mapping, Sequence
from typing import Any

logger = logging.getLogger(__name__)

#: The most entries one allowlist may hold.
MAX_ALLOWLIST_ENTRIES = 64
#: ``PooledTurn.stopped`` when the step cap stopped the task.
STOP_MAX_TURNS = "max_turns"
#: ``PooledTurn.stopped`` when the credit cap stopped the task.
STOP_MAX_CREDITS = "max_credits"

#: ``metadata.mechanism`` of a permission request the allowlist refused.
MECHANISM_ALLOWLIST = "turn_allowlist"
#: ... one refused because the task's budget ran out.
MECHANISM_BUDGET = "turn_budget"

#: Seconds a stopped task waits for the provider to acknowledge its cancellation.
_CANCEL_ACK_SECS = 5.0

_BUILTIN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
#: A server name, an app's own ``<app>:<server>`` (``bridges_mcp``) included.
_SERVER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_MCP_TOOL_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
#: Built-ins kiro-cli raises a permission request for on every call, as captured live
#: (``test/fixtures/acp_frames/kiro/*-live.jsonl``), so an allowlist that leaves one out
#: refuses it at the floor. Every other built-in runs without one at least inside the
#: session's folder (``fs_read``, ``grep``, ``glob``, ``code``, ``introspect``,
#: ``todo_list``, ``goal`` in those captures) or is not known to ask, so an allowlist
#: cannot leave it out (:func:`unasked_left_out`).
_ASKING_BUILTINS = frozenset(
    {"execute_bash", "fs_write", "knowledge", "use_aws", "web_fetch", "web_search", "use_subagent"}
)
#: kiro-cli's forms for "every built-in" and "everything", refused in an allowlist.
_ALL_BUILTINS = frozenset({"@builtin", "@builtin/", "@builtin/*"})
_ALL = "*"
#: ``toolsSettings`` keys that only narrow what a tool may do, or change nothing it runs
#: unasked. Any other key set to a value may run a call with no permission request
#: (``allowedPaths``, ``allowedCommands``, ``autoAllowReadonly``, ``allowReadOnly``,
#: ``allowedServices``, ``trustedAgents``, ``autoAllow``, ``web_fetch.trusted``, or one a
#: later kiro-cli adds), so a key counts as a grant by not being here.
_NARROWING_SETTINGS_KEYS = frozenset(
    {
        "deniedPaths",
        "deniedCommands",
        "deniedServices",
        "denyByDefault",
        "blocked",
        "availableAgents",
        "defaultAgent",
    }
)
#: The write tool's ``fallbackAction`` values that ask or refuse; any other may allow.
_NARROWING_FALLBACK_ACTIONS = (None, "", "interactive", "deny")
#: An unset value of a grant key, which grants nothing.
_UNSET_VALUES: tuple[object, ...] = (None, False, "", [], {})
#: Spec flags that add MCP servers from outside the spec (the user's ``mcp.json``, KAS
#: powers), whose own ``autoApprove`` lists nothing here reads; only ``False`` adds none.
_OUTSIDE_SERVER_FLAGS = ("includeMcpJson", "useLegacyMcpJson", "includePowers")
#: The ``mcp.json`` opt-in under either spelling. Crew's own readers disagree on what an
#: unset one means (``spec_fields.spec_is_toolless`` reads it as on), so only a stated
#: ``False`` keeps the user's servers out.
_MCP_JSON_FLAGS = ("includeMcpJson", "useLegacyMcpJson")


def _builtin(text: str) -> str:
    """*text* as Crew's name for a built-in (``read`` -> ``fs_read``), ``""`` when it is not one."""
    from kiro_crew.platform.tool_names import KIRO_TOOL_ALIASES, canonical_kiro_cli_tool_name

    name = canonical_kiro_cli_tool_name(text)
    name = KIRO_TOOL_ALIASES.get(name, name)
    return name if _BUILTIN_RE.fullmatch(name) else ""


def _server_ref(text: str) -> tuple[str, str] | None:
    """``(server, tool)`` of an ``@server`` (tool ``""``) or ``@server/tool`` ref, else None."""
    if not text.startswith("@") or text.startswith("@builtin/") or text in _ALL_BUILTINS:
        return None
    server, sep, tool = text[1:].partition("/")
    return server, ("" if not sep or tool == "*" else tool)


def parse_allowlist(tools: object) -> tuple[str, ...]:
    """*tools* as canonical allowlist entries, in order, each once. ``ValueError`` otherwise.

    A built-in under Crew's name, ``@server/tool`` or ``@server``; at most
    :data:`MAX_ALLOWLIST_ENTRIES`. A wildcard (``*``, ``@builtin``, a glob) is refused.
    """
    if isinstance(tools, (str, bytes)) or not isinstance(tools, Sequence):
        raise ValueError("the tool allowlist is not a list of tool names")
    if len(tools) > MAX_ALLOWLIST_ENTRIES:
        raise ValueError(f"the tool allowlist holds more than {MAX_ALLOWLIST_ENTRIES} entries")
    out: list[str] = []
    for raw in tools:
        if not isinstance(raw, str) or raw == _ALL or raw in _ALL_BUILTINS:
            raise ValueError("a tool allowlist names its tools one by one")
        ref = _server_ref(raw)
        if ref is not None:
            server, tool = ref
            if not _SERVER_RE.fullmatch(server) or (tool and not _MCP_TOOL_RE.fullmatch(tool)):
                raise ValueError("a tool allowlist entry is not a tool name")
            entry = f"@{server}/{tool}" if tool else f"@{server}"
        else:
            entry = _builtin(raw)
            if not entry:
                raise ValueError("a tool allowlist entry is not a tool name")
        if entry not in out:
            out.append(entry)
    return tuple(out)


def narrow(entries: Sequence[str], declared: object) -> tuple[str, ...]:
    """*entries* intersected with the ``tools`` a spec declares (*declared*); never wider.

    ``*`` in the spec keeps every entry, ``@builtin`` every built-in, ``@server`` every
    entry of that server; an allowlist ``@server`` against a spec that names some of its
    tools keeps those tools. A malformed ``tools`` value declares nothing.
    """
    everything = declared == _ALL
    builtins_all = False
    builtins: set[str] = set()
    servers: set[str] = set()
    server_tools: list[str] = []
    for raw in declared if isinstance(declared, list) else ():
        if not isinstance(raw, str):
            continue
        if raw == _ALL:
            everything = True
        elif raw in _ALL_BUILTINS:
            builtins_all = True
        elif (ref := _server_ref(raw)) is not None:
            if ref[1]:
                server_tools.append(f"@{ref[0]}/{ref[1]}")
            else:
                servers.add(ref[0])
        elif name := _builtin(raw):
            builtins.add(name)
    out: list[str] = []
    for entry in entries:
        ref = _server_ref(entry)
        if ref is None:
            kept = [entry] if everything or builtins_all or entry in builtins else []
        elif everything or ref[0] in servers:
            kept = [entry]
        elif ref[1]:
            kept = [entry] if entry in server_tools else []
        else:
            kept = [tool for tool in server_tools if tool.startswith(f"@{ref[0]}/")]
        out.extend(name for name in kept if name not in out)
    return tuple(out)


def unasked_left_out(declared: object, narrowed: Sequence[str]) -> tuple[str, ...]:
    """The built-ins the spec declares (*declared*) that run unasked and *narrowed* omits.

    Such a call never raises a permission request, so the floor never sees it and the
    allowlist cannot refuse it. A spec that declares every built-in (``*``,
    ``@builtin``) declares ones nothing here knows, and a name that is no built-in's
    cannot be told; both count. An MCP tool asks (a spec that pre-approves one is
    refused by :func:`preapproves`).
    """
    if declared == _ALL:
        return ("every built-in",)
    out: list[str] = []
    for raw in declared if isinstance(declared, list) else ():
        if not isinstance(raw, str):
            continue
        if raw == _ALL or raw in _ALL_BUILTINS:
            return ("every built-in",)
        if _server_ref(raw) is not None:
            continue
        name = _builtin(raw) or raw[:64]
        if name not in narrowed and name not in _ASKING_BUILTINS and name not in out:
            out.append(name)
    return tuple(out)


def _file_mark(path: str) -> tuple[int, ...] | None:
    """What tells one state of the file at *path* from any later write of it, or None."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _settings_grant(entry: object) -> bool:
    """Whether one ``toolsSettings`` entry may run a call unasked. Fails closed."""
    if not isinstance(entry, dict):
        return True
    for key, value in entry.items():
        if key in _NARROWING_SETTINGS_KEYS:
            continue
        if key == "fallbackAction":
            if value not in _NARROWING_FALLBACK_ACTIONS:
                return True
        elif value not in _UNSET_VALUES:
            return True
    return False


def preapproves(spec: Mapping[str, Any]) -> bool:
    """Whether *spec* lets any call run without a permission request. Fails closed.

    ``allowedTools``, a server's ``autoApprove``, a ``permissions`` rule that is not a
    deny or an ask, a ``toolsSettings`` key that does not only narrow
    (:data:`_NARROWING_SETTINGS_KEYS`), and a flag that adds servers from outside the
    spec (:data:`_OUTSIDE_SERVER_FLAGS`), an unset ``mcp.json`` opt-in included
    (:data:`_MCP_JSON_FLAGS`). A malformed value of any of them counts.
    """
    if any(key in spec and spec[key] is not False for key in _OUTSIDE_SERVER_FLAGS):
        return True
    if not any(key in spec for key in _MCP_JSON_FLAGS):
        return True
    allowed = spec.get("allowedTools")
    if allowed is not None and allowed != []:
        return True
    servers = spec.get("mcpServers")
    if servers is not None:
        if not isinstance(servers, dict):
            return True
        for server in servers.values():
            if not isinstance(server, dict) or server.get("autoApprove") not in (None, []):
                return True
    permissions = spec.get("permissions")
    if permissions is not None:
        rules = permissions.get("rules") if isinstance(permissions, dict) else None
        if not isinstance(rules, list) or any(
            not isinstance(rule, dict) or rule.get("effect") not in ("deny", "ask")
            for rule in rules
        ):
            return True
    settings = spec.get("toolsSettings")
    if settings is not None:
        if not isinstance(settings, dict):
            return True
        if any(_settings_grant(entry) for entry in settings.values()):
            return True
    return False


def call_names(event: Any) -> tuple[str, tuple[str, ...]] | None:
    """``(server, names)`` a permission request answers to, or None when it names none.

    Only the identity the host read from the frame counts (``mcp_identity_trusted`` and
    the stamped ``tool_name``): a call with no server answers to its built-in names
    (``tool_names.builtin_names``), an MCP call to ``@server`` and ``@server/tool``.
    """
    if getattr(event, "mcp_identity_trusted", False) is not True:
        return None
    tool = getattr(event, "tool_name", "")
    server = getattr(event, "mcp_server_name", "") or ""
    if not isinstance(tool, str) or not tool or not isinstance(server, str):
        return None
    if server:
        return server, (f"@{server}", f"@{server}/{tool}")
    from kiro_crew.platform.tool_names import builtin_names

    return "", builtin_names(tool)


def on_allowlist(narrowed: Sequence[str], event: Any) -> bool:
    """Whether the call *event* asks for is one of *narrowed*, by its host-read identity."""
    names = call_names(event)
    return names is not None and any(name in narrowed for name in names[1])


def _cap(value: object, what: str, *, integral: bool) -> float | None:
    """*value* as a positive cap, ``None`` for no cap; ``ValueError`` for anything else."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{what} is not a number")
    if integral and not isinstance(value, int):
        raise ValueError(f"{what} is not a whole number")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{what} must be above 0")
    return number


class TaskControls:
    """One pooled task's allowlist, budget and unattended approval, and what it spent.

    Built by the pool for every task (:meth:`build`), so the result always carries the
    credits and the steps; a task that asks for no allowlist, cap or unattended run adds
    no floor and no stream option (:attr:`gated`).
    """

    __slots__ = (
        "_app",
        "_entries",
        "_narrowed",
        "unattended",
        "_max_turns",
        "_max_credits",
        "root",
        "_key",
        "_agent",
        "_scope",
        "_provider",
        "_stats_before",
        "_billed_before",
        "_spec_marks",
        "_stats_stopped",
        "_seen",
        "steps",
        "credits",
        "stopped",
        "_cancel",
    )

    def __init__(
        self,
        app: str,
        entries: tuple[str, ...] | None,
        unattended: bool,
        max_turns: int | None,
        max_credits: float | None,
    ) -> None:
        self._app = app
        self._entries = entries
        self._narrowed: tuple[str, ...] | None = None
        self.unattended = unattended
        self._max_turns = max_turns
        self._max_credits = max_credits
        self.root = ""
        self._key = ""
        self._agent = ""
        self._scope = ""
        self._provider: Any = None
        # What the session's provider carried before the task's turn: its stats object
        # and the stream's running sum of an earlier turn, neither of them this task's.
        self._stats_before: Any = None
        self._billed_before: Any = None
        # The spec files the limits were judged on, as they stood when they were read.
        self._spec_marks: dict[str, tuple[int, ...] | None] = {}
        # The prompt a stop cancelled; a later prompt of the turn is cancelled too.
        self._stats_stopped: Any = None
        self._seen: set[str] = set()
        self.steps = 0
        self.credits = 0.0
        self.stopped = ""
        self._cancel: asyncio.Task[None] | None = None

    @classmethod
    def build(
        cls,
        app: str,
        *,
        tools: object = None,
        max_turns: object = None,
        max_credits: object = None,
        unattended: object = False,
    ) -> TaskControls:
        """The controls a call asks for; ``ValueError`` for a malformed one."""
        if not isinstance(unattended, bool):
            raise ValueError("unattended must be True or False")
        entries = None if tools is None else parse_allowlist(tools)
        turns = _cap(max_turns, "max_turns", integral=True)
        credits = _cap(max_credits, "max_credits", integral=False)
        return cls(
            app,
            entries,
            unattended,
            int(turns) if turns is not None else None,
            float(credits) if credits is not None else None,
        )

    @property
    def needs_spec(self) -> bool:
        """Whether the agent's registered spec must be read first (an allowlist, unattended)."""
        return self._entries is not None or self.unattended

    @property
    def gated(self) -> bool:
        """Whether every permission request is asked of :meth:`floor`."""
        return self.needs_spec or self._max_turns is not None or self._max_credits is not None

    def spec_refusal(
        self, agent: str, launch: str = "", *, harness: str | None = None, at_launch: bool = False
    ) -> str:
        """Why the app's own *agent* cannot run under these controls, or ``""``. Blocking.

        Reads the spec the task launches by its path: the launch copy *launch* kiro-cli
        is asked for (``agent_launch.read_launch_copy``), else the app's registered
        spec (``agent_launch``'s reader, which proves it declares *agent*), which KAS
        reads; an unattended task's as its session runs it
        (``agent_launch.unattended_view``). Refuses one that approves any call itself
        (:func:`preapproves`), and narrows the allowlist to its ``tools``
        (:func:`narrow`), refusing an empty result. The pool asks it before the task
        waits for a place, and the turn asks it again of the copy it launches, once it
        holds the key's claim lock, so the spec judged is the spec that runs.
        """
        from kiro_crew.apps import bridges
        from kiro_crew.apps.agent_launch import (
            _read_registered_spec,
            read_launch_copy,
            registered_spec_path,
            unattended_view,
        )

        agents_dir = bridges._kiro_agents_dir()
        paths = [str(registered_spec_path(self._app, agent, agents_dir))]
        if launch:
            paths.append(str(agents_dir / f"{launch}.json"))
        # Marked before the read, so a write during it reads as a change later.
        self._spec_marks = {path: _file_mark(path) for path in paths}
        try:
            if launch:
                spec = read_launch_copy(launch)
            else:
                spec = _read_registered_spec(self._app, agent, agents_dir)
                if self.unattended:
                    spec = unattended_view(spec)
        except Exception:  # noqa: BLE001 - an unreadable spec cannot be narrowed
            logger.warning("an app agent's registered spec could not be read for its task")
            return "the agent's registered spec could not be read"
        if preapproves(spec):
            return (
                "the agent's spec approves some calls itself, so this task's allowlist and "
                "work dir could not be asked of them"
            )
        if self._entries is not None:
            self._narrowed = narrow(self._entries, spec.get("tools"))
            if not self._narrowed:
                return "none of the tools in this task's allowlist is one the agent has"
            unasked = unasked_left_out(spec.get("tools"), self._narrowed)
            if unasked:
                return (
                    f"the agent's {', '.join(unasked)} run without a permission request, so "
                    "this task's allowlist cannot leave them out: name them in tools, or take "
                    "them out of the agent"
                )
        if self.unattended and at_launch:
            # Judged once the harness the claim lands on is known (``_gated_turn``).
            from kiro_crew.apps.agent_turn_unattended import unasked_tools_refusal

            return unasked_tools_refusal(spec.get("tools"), harness)
        return ""

    def spec_moved(self) -> str:
        """Why the spec judged by :meth:`spec_refusal` may not be the one that runs, or ``""``.

        Asked once the session has loaded its spec. Each file read for the judgment (the
        registered spec, and the launch copy kiro-cli runs) must be the very file it was,
        unwritten since: a write in between, an update of the agent or another task's
        republish of a changed copy, means the session may have loaded a spec nobody
        judged. Blocking; a file that cannot be read again counts as moved.
        """
        if not self._spec_marks:
            return "the agent's spec was never judged for this task"
        for path, mark in self._spec_marks.items():
            if mark is None or _file_mark(path) != mark:
                return "the agent's spec changed while the task started, so it was not run"
        return ""

    def hold_grant(self, key: str, ttl_secs: float) -> str:
        """Hold this task's unattended grant; why it is refused, or ``""``. Blocking."""
        from kiro_crew.apps.agent_turn_unattended import hold_task_grant

        self._scope, refused = hold_task_grant(self._app, key, ttl_secs)
        return refused

    def bind(self, provider: Any, key: str, agent: str) -> None:
        """The session this task runs on, once the gate let it start."""
        from kiro_crew.llm_helpers import _TURN_BILLED_SO_FAR_ATTR, _billing_stats

        self._provider = provider
        self._key = key
        self._agent = agent
        self._stats_before = _billing_stats(provider)
        self._billed_before = getattr(provider, _TURN_BILLED_SO_FAR_ATTR, None)

    def stream_options(self) -> dict[str, Any]:
        """What the turn hands ``stream_and_collect``: nothing unless :attr:`gated`."""
        if not self.gated:
            return {}
        if not self.unattended:
            return {"turn_floor": self.floor}
        return {"turn_floor": self.floor, "turn_withdrawal": self.withdrawal, "unattended": True}

    def withdrawal(self) -> tuple[str, str] | None:
        """The ``turn_withdrawal`` of an unattended task: its grant ended. Never raises.

        Read right before an approval the floor let through is sent, and by the
        transport under its write lock (``agent_turn_unattended.grant_ended``).
        """
        from kiro_crew.apps.agent_turn_unattended import grant_ended

        try:
            return grant_ended(self._scope)
        except Exception:  # noqa: BLE001 - an approval its grant cannot back is withdrawn
            logger.warning("%s: a task's grant could not be read", self._app)
            from kiro_crew.apps.agent_turn_unattended import MECHANISM_GRANT

            return "the app's unattended grant could not be read", MECHANISM_GRANT

    def _note_step(self, event: Any) -> None:
        call_id = getattr(event, "tool_call_id", "") or ""
        if call_id:
            if call_id in self._seen:
                return
            self._seen.add(call_id)
        self.steps += 1

    def _current_stats(self) -> Any:
        from kiro_crew.llm_helpers import _billing_stats

        return _billing_stats(self._provider)

    def _billed(self) -> float:
        """The credits the task's turn has been billed so far. Never raises.

        Every attempt the stream has finished, a retried or continued one included, and
        the live one: the sum ``stream_and_collect`` itself reports for the turn
        (``turn_usage_so_far``), so the cap counts what the result says was spent.
        """
        from kiro_crew.llm_helpers import turn_usage_so_far

        usage = turn_usage_so_far(
            self._provider, published_before=self._billed_before, stats_before=self._stats_before
        )
        try:
            credits = float(usage.credits or 0.0)
        except (TypeError, ValueError):
            return 0.0
        return credits if math.isfinite(credits) and credits > 0 else 0.0

    def _check_budget(self) -> None:
        if self.stopped:
            # A prompt the turn sends after the stop (a timed-out continuation) is
            # cancelled as well.
            if self._current_stats() is not self._stats_stopped:
                self._cancel_turn()
            return
        if self._max_turns is not None and self.steps > self._max_turns:
            self._stop(STOP_MAX_TURNS)
        elif self._max_credits is not None and self._billed() >= self._max_credits:
            self._stop(STOP_MAX_CREDITS)

    def _stop(self, why: str) -> None:
        self.stopped = why
        self._cancel_turn()

    def _cancel_turn(self) -> None:
        """Ask the provider to cancel the prompt in flight, once per prompt."""
        provider = self._provider
        if provider is None or (self._cancel is not None and not self._cancel.done()):
            return
        self._stats_stopped = self._current_stats()

        async def _cancel() -> None:
            try:
                await provider.cancel(wait_ack_timeout=_CANCEL_ACK_SECS)
            except Exception:  # noqa: BLE001 - the session is ended with the task anyway
                logger.debug("%s: a stopped task's cancel failed", self._app, exc_info=True)

        # A task of its own, so the stream keeps reading the backend's cancelled end.
        self._cancel = asyncio.get_running_loop().create_task(_cancel())

    async def observe(self, event: Any) -> None:
        """Count the agent's steps and stop the turn once its budget runs out.

        A step is a tool call, counted once per call id; :meth:`floor` counts a permission
        request whose call this did not see.
        """
        from kiro_crew.agent_sdk.context import CONTEXT_EVENT_TOOL

        if getattr(event, "kind", None) == CONTEXT_EVENT_TOOL:
            self._note_step(event)
        self._check_budget()

    async def floor(self, event: Any) -> tuple[str, str] | None:
        """The ``turn_floor`` of every permission request: a refusal, or None to go on."""
        try:
            self._note_step(event)
            self._check_budget()
            if self.stopped:
                return f"this task's budget ran out ({self.stopped})", MECHANISM_BUDGET
            if self._narrowed is not None and not on_allowlist(self._narrowed, event):
                return "this tool is not on the task's allowlist", MECHANISM_ALLOWLIST
            if not self.unattended:
                return None
            return await asyncio.to_thread(self._unattended_refusal, event)
        except Exception:  # noqa: BLE001 - a floor that cannot judge refuses
            logger.warning("%s: a task's limits could not be checked", self._app, exc_info=True)
            return "this task's limits could not be checked", MECHANISM_BUDGET

    def _unattended_refusal(self, event: Any) -> tuple[str, str] | None:
        """The unattended half of :meth:`floor` (``agent_turn_unattended``). Blocking."""
        from kiro_crew.apps.agent_turn_unattended import unattended_refusal

        return unattended_refusal(
            self._app,
            agent=self._agent,
            key=self._key,
            scope=self._scope,
            root=self.root,
            event=event,
        )

    def settle(self) -> None:
        """Read what the finished turn was billed. Never raises."""
        if self._provider is not None:
            self.credits = self._billed()

    async def close(self) -> None:
        """Settle a stop's cancel, bounded, and end the unattended grant on every path."""
        cancel, self._cancel = self._cancel, None
        try:
            if cancel is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(cancel), _CANCEL_ACK_SECS + 1.0)
                except Exception:  # noqa: BLE001 - the session is destroyed next
                    logger.debug("%s: a stopped task's cancel did not settle", self._app)
                finally:
                    if not cancel.done():
                        cancel.cancel()
        finally:
            scope, self._scope = self._scope, ""
            if scope:
                from kiro_crew.apps.worker_auto_approve import release_turn_grant

                # In memory, so it runs even while the caller is being cancelled.
                release_turn_grant(self._app, scope)


__all__ = [
    "MAX_ALLOWLIST_ENTRIES",
    "MECHANISM_ALLOWLIST",
    "MECHANISM_BUDGET",
    "STOP_MAX_CREDITS",
    "STOP_MAX_TURNS",
    "TaskControls",
    "call_names",
    "narrow",
    "on_allowlist",
    "parse_allowlist",
    "preapproves",
    "unasked_left_out",
]
