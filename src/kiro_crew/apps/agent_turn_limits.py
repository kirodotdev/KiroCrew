"""A pooled task's tool allowlist and budget, and what it spent (App Kit level 43).

``ctx.turns.pool().run`` (``apps/agent_turn_pool.py``) takes more from the caller than a
level-38 task did, and this module holds what it means. The owner's ruling (D14, option
A) is: the allowlist may only narrow what the app agent already has, and the result
carries the cost and the turn count and the call stops when its budget runs out.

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
  ``autoApprove``, a ``permissions`` allow rule, a ``toolsSettings`` grant) never reaches
  a permission request, so no allowlist could be asked of it: a task with an allowlist
  whose agent's spec approves any call itself is refused.
* **The budget.** ``max_turns`` caps the agent's steps (its tool calls, counted from the
  turn's stream, the count ``stream_and_collect``'s own ``max_turns`` caps) and
  ``max_credits`` the credits the backend bills for the call, which is the cost on the
  backends a pooled turn runs on (Kiro and KAS bill in credits, never in dollars). The
  step past the cap, or any event once the billed credits reach their cap, stops the
  turn: the provider is asked to cancel, every later permission request is refused, and
  the result says which cap stopped it. Kiro and KAS report a prompt's credits when the
  prompt closes, so the credit cap stops a call at that point and no sooner. The result
  always carries the credits and the steps.

Every refusal writes one SEL row: the call-level ones through the pool's ``agent_turn``
denial row, a permission request's through ``_resolve_permission``, whose ``turn_floor``
is :meth:`TaskControls.floor` (``metadata.mechanism`` one of the ``MECHANISM_*`` names).
Nothing here names an app.
"""

from __future__ import annotations

import asyncio
import logging
import math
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
_SERVER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_MCP_TOOL_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
#: kiro-cli's forms for "every built-in" and "everything", refused in an allowlist.
_ALL_BUILTINS = frozenset({"@builtin", "@builtin/", "@builtin/*"})
_ALL = "*"
#: ``toolsSettings`` keys with which kiro-cli runs a call without asking.
_SETTINGS_GRANT_KEYS = frozenset(
    {"allowedPaths", "allowedCommands", "autoAllowReadonly", "allowedServices", "trustedAgents"}
)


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


def preapproves(spec: Mapping[str, Any]) -> bool:
    """Whether *spec* lets any call run without a permission request. Fails closed.

    ``allowedTools``, a server's ``autoApprove``, a ``permissions`` rule that is not a
    deny or an ask, and a ``toolsSettings`` grant key (:data:`_SETTINGS_GRANT_KEYS`). A
    malformed value of any of them counts.
    """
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
        for entry in settings.values():
            if not isinstance(entry, dict) or any(entry.get(key) for key in _SETTINGS_GRANT_KEYS):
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
    """One pooled task's allowlist and budget, and what it spent.

    Built by the pool for every task (:meth:`build`), so the result always carries the
    credits and the steps; a task that asks for no allowlist and no cap adds no floor and
    no stream option (:attr:`gated`).
    """

    __slots__ = (
        "_app",
        "_entries",
        "_narrowed",
        "_max_turns",
        "_max_credits",
        "_provider",
        "_stats_before",
        "_stats_seen",
        "_credits_seen",
        "_credits_banked",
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
        max_turns: int | None,
        max_credits: float | None,
    ) -> None:
        self._app = app
        self._entries = entries
        self._narrowed: tuple[str, ...] | None = None
        self._max_turns = max_turns
        self._max_credits = max_credits
        self._provider: Any = None
        self._stats_before: Any = None
        # The prompt stats last read, its credits, and every earlier prompt's: a
        # continuation prompt installs fresh stats, so the task's spend is their sum.
        self._stats_seen: Any = None
        self._credits_seen = 0.0
        self._credits_banked = 0.0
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
    ) -> TaskControls:
        """The controls a call asks for; ``ValueError`` for a malformed one."""
        entries = None if tools is None else parse_allowlist(tools)
        turns = _cap(max_turns, "max_turns", integral=True)
        credits = _cap(max_credits, "max_credits", integral=False)
        return cls(
            app,
            entries,
            int(turns) if turns is not None else None,
            float(credits) if credits is not None else None,
        )

    @property
    def needs_spec(self) -> bool:
        """Whether the agent's registered spec must be read first (an allowlist)."""
        return self._entries is not None

    @property
    def gated(self) -> bool:
        """Whether every permission request is asked of :meth:`floor`."""
        return self.needs_spec or self._max_turns is not None or self._max_credits is not None

    def spec_refusal(self, agent: str, launch: str = "") -> str:
        """Why the app's own *agent* cannot run under these controls, or ``""``. Blocking.

        Reads the spec the task launches by its path: the launch copy *launch* kiro-cli
        is asked for (``agent_launch.read_launch_copy``), else the app's registered
        spec (``agent_launch``'s reader, which proves it declares *agent*), which KAS
        reads. Refuses one that approves any call itself (:func:`preapproves`), and
        narrows the allowlist to its ``tools`` (:func:`narrow`), refusing an empty
        result. The pool asks it before the task waits for a place, and the turn asks
        it again of the copy it launches, once it holds the key's claim lock, so the
        spec judged is the spec that runs.
        """
        from kiro_crew.apps import bridges
        from kiro_crew.apps.agent_launch import _read_registered_spec, read_launch_copy

        try:
            if launch:
                spec = read_launch_copy(launch)
            else:
                spec = _read_registered_spec(self._app, agent, bridges._kiro_agents_dir())
        except Exception:  # noqa: BLE001 - an unreadable spec cannot be narrowed
            logger.warning("an app agent's registered spec could not be read for its task")
            return "the agent's registered spec could not be read"
        if preapproves(spec):
            return (
                "the agent's spec approves some calls itself, so this task's allowlist "
                "could not be asked of them"
            )
        if self._entries is not None:
            self._narrowed = narrow(self._entries, spec.get("tools"))
            if not self._narrowed:
                return "none of the tools in this task's allowlist is one the agent has"
        return ""

    def bind(self, provider: Any) -> None:
        """The session this task runs on, once the gate let it start."""
        from kiro_crew.llm_helpers import _billing_stats

        self._provider = provider
        self._stats_before = _billing_stats(provider)

    def stream_options(self) -> dict[str, Any]:
        """What the turn hands ``stream_and_collect``: nothing unless :attr:`gated`."""
        return {"turn_floor": self.floor} if self.gated else {}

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

    def _live_credits(self) -> float:
        """The credits the task has been billed so far, every prompt of it summed."""
        stats = self._current_stats()
        if stats is not self._stats_seen:
            # A new prompt: the one read before it is finished, and its credits stand.
            self._credits_banked += self._credits_seen
            self._stats_seen, self._credits_seen = stats, 0.0
        if stats is not None and stats is not self._stats_before:
            try:
                value = float(getattr(stats, "credits", 0.0) or 0.0)
            except (TypeError, ValueError):
                value = 0.0
            self._credits_seen = value if math.isfinite(value) and value > 0 else 0.0
        return self._credits_banked + self._credits_seen

    def _check_budget(self) -> None:
        if self.stopped:
            # A prompt the turn sends after the stop (a timed-out continuation) is
            # cancelled as well.
            if self._current_stats() is not self._stats_stopped:
                self._cancel_turn()
            return
        if self._max_turns is not None and self.steps > self._max_turns:
            self._stop(STOP_MAX_TURNS)
        elif self._max_credits is not None and self._live_credits() >= self._max_credits:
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
        from kiro_crew.agent_sdk.drivers.acp_turn_vocab import EVENT_TOOL_CALL

        if getattr(event, "kind", None) == EVENT_TOOL_CALL:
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
            return None
        except Exception:  # noqa: BLE001 - a floor that cannot judge refuses
            logger.warning("%s: a task's limits could not be checked", self._app, exc_info=True)
            return "this task's limits could not be checked", MECHANISM_BUDGET

    def settle(self) -> None:
        """Read what the finished turn was billed. Never raises."""
        from kiro_crew.llm_helpers import provider_last_turn_usage

        if self._provider is None:
            return
        usage = provider_last_turn_usage(self._provider, since=self._stats_before, consume=False)
        try:
            credits = float(usage.credits or 0.0)
        except (TypeError, ValueError):
            credits = 0.0
        self.credits = credits if math.isfinite(credits) and credits > 0 else 0.0

    async def close(self) -> None:
        """Settle a stop's cancel, bounded. Never raises but for the caller's own cancel."""
        cancel, self._cancel = self._cancel, None
        if cancel is None:
            return
        try:
            await asyncio.wait_for(asyncio.shield(cancel), _CANCEL_ACK_SECS + 1.0)
        except Exception:  # noqa: BLE001 - the session is destroyed next
            logger.debug("%s: a stopped task's cancel did not settle", self._app)
        finally:
            if not cancel.done():
                cancel.cancel()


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
]
