"""The in-flight tool call the liveness oracle judges.

:class:`ToolCallState` is what a dispatch records about its call, :class:`InFlightToolTracker`
is the rule that picks which call a stall verdict is read against, and
:func:`wait_tool_verdict` is the wait tool's declared-duration verdict. A new field a
dispatch records goes on :class:`ToolCallState`; :mod:`kiro_crew.acp.liveness`
re-exports every name here.
"""

from __future__ import annotations

import asyncio
import json
import string
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol

from kiro_crew.acp._dispatch_parts.tool_call_provenance import MAX_ACTIVE_TOOL_CALLS
from kiro_crew.acp.harness_tool_names import (
    claude_fused_mcp_tool,
    opencode_fused_mcp_tool,
    pi_fused_mcp_tool,
)
from kiro_crew.acp.liveness_command import (
    MAX_RETAINED_NAME_CHARS,
    MAX_RETAINED_TITLE_CHARS,
    bounded_command_text,
    parse_wait_seconds,
)
from kiro_crew.acp.liveness_evidence import (
    _KEEPALIVE_TOOL_NAMES,
    _MCP_SEPARATOR_RE,
    _WAIT_TOOL_NAME,
    VERDICT_UNKNOWN,
    VERDICT_WORKING,
    WAIT_TOOL_SLACK_SECS,
)
from kiro_crew.acp.liveness_interactive import INTERACTIVE_NONE
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_OPENCODE, ACP_BACKEND_PI
from kiro_crew.constants import WAIT_TOOL_MAX_SECS
from kiro_crew.session_directive import CORE_MCP_SERVER


def wait_tool_verdict(tool: ToolCallState, now: float) -> tuple[str, str] | None:
    """The oracle's wait-tool verdict, selected by *tool*'s adapter identity.

    Returns ``None`` unless :meth:`ToolCallState.is_trusted_wait` holds, so the
    caller applies its other evidence; otherwise
    :meth:`ToolCallState.declared_wait_verdict`. The model-authored title never
    selects the contract.
    """
    if not tool.is_trusted_wait():
        return None
    return tool.declared_wait_verdict(now)


@dataclass
class ToolCallState:
    """Snapshot of the in-flight tool call the oracle reasons about.

    ``title`` and ``command`` are bounded at construction (the point of
    retention) by ``MAX_RETAINED_TITLE_CHARS`` / ``MAX_RETAINED_COMMAND_CHARS``:
    a state is held until the call's terminal result, and a turn may hold many,
    so an unbounded backend string here would be an unbounded row.
    """

    title: str = ""
    command: str = ""  # redacted cached tool input

    def __post_init__(self) -> None:
        if len(self.title) > MAX_RETAINED_TITLE_CHARS:
            self.title = self.title[:MAX_RETAINED_TITLE_CHARS]
        self.command = bounded_command_text(self.command)
        if len(self.tool_name) > MAX_RETAINED_NAME_CHARS:
            self.tool_name = self.tool_name[:MAX_RETAINED_NAME_CHARS]
        if len(self.mcp_server_name) > MAX_RETAINED_NAME_CHARS:
            self.mcp_server_name = self.mcp_server_name[:MAX_RETAINED_NAME_CHARS]
        if len(self.silence_server) > MAX_RETAINED_NAME_CHARS:
            self.silence_server = self.silence_server[:MAX_RETAINED_NAME_CHARS]

    dispatch_ts: float = 0.0  # time.monotonic() at EVENT_TOOL_CALL
    is_shell: bool = False
    # Sticky denial of process-cleanup authority for this call. Liveness may
    # still track a likely child, but a shared runtime, a program-only match,
    # or overlap with another shell call can never later become safe merely
    # because an oracle generation was retired or a sibling exited.
    shell_cleanup_disqualified: bool = False
    # Sticky: the oracle saw another session on this call's runtime at least once,
    # so the call's shell root must name this session to be signalled
    # (``liveness_cleanup._ShellCleanupMixin._root_names_this_session``).
    shell_cleanup_shared: bool = False
    # ``boottime_now()`` at EVENT_TOOL_CALL — the SAME clock /proc dates process
    # start times against, so a child's start can be compared to its dispatch
    # without mixing clocks (see :func:`boottime_now`). Separate from
    # ``dispatch_ts``, which stays monotonic because it measures ELAPSED time (the
    # wait tool's declared duration), where excluding suspend is correct. None
    # when the clock is unavailable; every consumer must then decline to attribute
    # a process to this dispatch rather than guess.
    dispatch_boot_ts: float | None = None
    # ``steady_now()`` taken alongside ``dispatch_boot_ts``. On darwin that stamp
    # is the wall clock, which can step; this one cannot, so the pair lets the
    # oracle detect a step since dispatch before it grounds an absence claim on
    # start-time attribution. None where the platform needs no check (Linux) or
    # the caller took no such stamp — on darwin the oracle then declines to
    # attribute at all rather than trust an unvalidated wall clock.
    dispatch_steady_ts: float | None = None
    # Consumer parking banked in THIS TURN before the stamp above was taken
    # (``AcpSessionHandle._parked_total``, which is per-turn and includes the whole
    # of a human approval wait). The stamp is taken when the tool_call frame is
    # PROCESSED, and the dispatch loop is suspended at its yield for every
    # consumer-side await — an approval, an IM send, a hook — so a tool whose
    # frame queued behind one of those was already spawned by the time its stamp
    # is taken. The child cannot predate the turn, so parking-so-far bounds that
    # lag and widens the attribution window by exactly as much as the loop itself
    # measured. Left 0.0 by a dispatch path with no consumer parking.
    dispatch_parked_secs: float = 0.0
    # Trusted tool name from ``_meta.kiro.toolName`` (empty when the backend
    # does not emit ``_meta``; fail-closed). Required for established_flat
    # attribution: the narrowing applies ONLY when this matches a known
    # model-wrapping tool (see ``_MODEL_WRAPPING_TOOLS``).
    tool_name: str = ""
    # Trusted MCP server from the adapter identity channel, set only when the
    # tool_call frame's identity is provenance-verified
    # (``AcpEvent.mcp_identity_trusted``), is KAS's half-identity for a
    # ``kirocrew-core`` call, or is opencode's, pi's or claude's fused name for
    # one (:meth:`identity_of`); empty otherwise
    # (fail-closed). Read by
    # :meth:`is_trusted_wait`, and by the ``remote_flat`` scan, which reads only
    # the subtree of the server this names.
    mcp_server_name: str = ""
    # Pre-dispatch verdict of :func:`classify_interactive_command` for a shell
    # tool (one of the ``INTERACTIVE_*`` classes; ``none`` for a non-shell tool
    # or an unmatched command). The oracle itself does not read it — it is
    # carried here so the caller's window policy and its post-stall
    # classification see the same value the dispatch computed, and so a
    # detached consult never re-derives it from a different command string.
    interactive_risk: str = INTERACTIVE_NONE
    # The per-call silence timer (``acp.tool_silence``). ``silence_class`` is the
    # bound this call gets, "" for none (a shell call keeps the oracle's rules).
    # ``silence_server`` is the MCP server the harness's frame named, kept only so
    # Kiro Crew's own keepalive can be matched to a call it served; it is never an
    # identity anything trusts. ``last_activity_ts`` is when a frame attributable
    # to this call last arrived (on ``platform_compat.awake_now()``, which a host
    # sleep does not advance; the dispatch instant until one does), and
    # ``activity_parked`` is the turn's consumer park banked at that moment,
    # so the timer subtracts only parks that came after it.
    silence_class: str = ""
    silence_server: str = ""
    last_activity_ts: float = 0.0
    activity_parked: float = 0.0
    # KAS said the call runs (``kas_steer_move.note_call_status``). Its card opens
    # before the approval, so an open call without this may still wait for one.
    running: bool = False
    # A claude call's first frame may be a sub-agent's (``names_no_owner_yet``): it
    # vouches for no request until this session's own update (``agent_sdk.open_calls``).
    owner_confirmed: bool = True
    # A frame not from this session named it (``InFlightToolTracker.bar``): it
    # vouches for no request, whatever frame comes next.
    barred: bool = False
    # The latest arguments this session's own frames gave the call, the only set it
    # vouches for (``vouch``).
    vouched_args: dict | None = None
    # A claude call streams its input with no frame marked last, so only a request
    # naming the call's own id may take it (``agent_sdk.open_calls``).
    needs_own_id: bool = False

    def vouch(self, args: dict) -> None:
        """This session's own frame gave the call *args*.

        claude streams a call's input a field at a time and marks no frame as the last,
        so a set that keeps every field held, each with its value, is the same input
        grown: it replaces the held set, and a request must match the latest. A set
        inside the held one is an older frame and changes nothing. Any other set bars
        the call, as which one its harness runs is then not known.
        """

        def keeps(big: dict, small: dict) -> bool:
            return all(name in big and big[name] == value for name, value in small.items())

        held = self.vouched_args
        if held is None or keeps(args, held):
            self.vouched_args = args
            self.owner_confirmed = True
        elif not keeps(held, args):
            self.barred = True

    @staticmethod
    def identity_of(
        event: object, *, backend: str | None = None, servers: Iterable[str] = ()
    ) -> tuple[str, str]:
        """``(mcp_server_name, tool_name)`` a state retains for a dispatch *event*.

        A provenance-verified pair (``mcp_identity_trusted``) is kept as it is.
        Otherwise the server is dropped, except for these shapes, all for the
        ``kirocrew-core`` server alone. KAS names the
        server on a ``tool_call`` frame (``_meta.kiro.serverName``) but stamps
        no tool name there, so a Trust-mode call, which gets no permission
        request, never carries the tool half. When the frame's server half
        names ``kirocrew-core``, the tool half is
        then read from what KAS itself wrote about the call it runs: the Tool
        Search envelope's ``tool_id`` (``kirocrew-core::<tool>``, the id the
        engine dispatches on) or the wire title KAS stamps as
        ``@kirocrew-core/<tool>``. opencode names neither half apart: on a
        *backend* of opencode the pair is read from the fused ``kirocrew-core_<tool>``
        wire title opencode writes as the tool's id
        (:func:`~kiro_crew.acp.harness_tool_names.opencode_fused_mcp_tool`).
        pi and claude name the call only by a fused ``mcp__<server>__<tool>``:
        pi in its wire title, claude in its adapter stamp
        (``claude_mcp_tool_name``). On those backends the pair is read from it
        only when ``kirocrew-core`` is one of *servers*, the servers this
        session handed the harness, and on pi only when no other of them spells
        the same (:func:`~kiro_crew.acp.harness_tool_names.pi_fused_mcp_tool`,
        :func:`~kiro_crew.acp.harness_tool_names.claude_fused_mcp_tool`).
        The display ``title`` is never read.
        """
        server = getattr(event, "mcp_server_name", "") or ""
        tool = getattr(event, "tool_name", "") or ""
        server = server if isinstance(server, str) else ""
        tool = tool if isinstance(tool, str) else ""
        if getattr(event, "mcp_identity_trusted", False) is True:
            return server, tool
        if tool or getattr(event, "is_shell", False) or server not in ("", CORE_MCP_SERVER):
            return "", tool
        if backend == ACP_BACKEND_OPENCODE and not server:
            title = getattr(event, "wire_title", "")
            kind = getattr(event, "tool_kind", "")
            named = (
                opencode_fused_mcp_tool(title, kind, CORE_MCP_SERVER)
                if isinstance(title, str) and isinstance(kind, str)
                else ""
            )
            return (CORE_MCP_SERVER, named) if ToolCallState._is_core_tool_name(named) else ("", "")
        if backend == ACP_BACKEND_PI and not server:
            title = getattr(event, "wire_title", "")
            kind = getattr(event, "tool_kind", "")
            named = (
                pi_fused_mcp_tool(title, kind, CORE_MCP_SERVER, servers)
                if isinstance(title, str) and isinstance(kind, str)
                else ""
            )
            return (CORE_MCP_SERVER, named) if ToolCallState._is_core_tool_name(named) else ("", "")
        if backend == ACP_BACKEND_CLAUDE and not server:
            stamp = getattr(event, "claude_mcp_tool_name", "")
            named = (
                claude_fused_mcp_tool(stamp, CORE_MCP_SERVER, servers)
                if isinstance(stamp, str)
                else ""
            )
            return (CORE_MCP_SERVER, named) if ToolCallState._is_core_tool_name(named) else ("", "")
        named = ToolCallState._kas_core_tool_name(event, server_named=server == CORE_MCP_SERVER)
        return (CORE_MCP_SERVER, named) if named else ("", "")

    #: A bare MCP tool name as KAS spells it in a ``tool_id`` or a wire title.
    _CORE_TOOL_NAME_CHARS = frozenset(string.ascii_letters + string.digits + "_-")
    _CORE_TOOL_NAME_MAX = 128

    @staticmethod
    def _is_core_tool_name(name: str) -> bool:
        """True when *name* is 1-128 characters, each a letter, digit, ``_`` or ``-``."""
        return 1 <= len(name) <= ToolCallState._CORE_TOOL_NAME_MAX and all(
            c in ToolCallState._CORE_TOOL_NAME_CHARS for c in name
        )

    #: Backend-authored prefix on a kiro-cli / KAS wire title.
    _RUNNING_PREFIX = "Running: "

    @staticmethod
    def _kas_core_tool_name(event: object, *, server_named: bool) -> str:
        """The ``kirocrew-core`` tool a KAS frame names, or "" (see
        :meth:`ToolCallState.identity_of`).

        The envelope is read only when it is exactly ``{tool_id, arguments}`` (plus
        ``_meta``), the shape ``session_directive.event_input_digest`` unwraps; an
        input naming a ``tool_id`` in any other shape names nothing. Both are
        read only when the frame's own server half already says
        ``kirocrew-core``, so neither the input nor a title alone names a core
        tool.
        """
        if not server_named:
            # The input is the model's; only the harness's own server half
            # says the call went to kirocrew-core at all.
            return ""
        raw = getattr(event, "raw_tool_params", None)
        if isinstance(raw, dict) and "tool_id" in raw:
            # Any other input naming a ``tool_id`` is no envelope KAS writes, so it
            # names nothing (``permission_requests._workspace_call_arguments``).
            if set(raw) - {"_meta"} != {"tool_id", "arguments"} or not isinstance(
                raw.get("arguments"), dict
            ):
                return ""
            tool_id = raw.get("tool_id")
            prefix = f"{CORE_MCP_SERVER}::"
            if isinstance(tool_id, str) and tool_id.startswith(prefix):
                name = tool_id[len(prefix) :]
                return name if ToolCallState._is_core_tool_name(name) else ""
            return ""
        title = getattr(event, "wire_title", "")
        if not isinstance(title, str):
            return ""
        if title.startswith(ToolCallState._RUNNING_PREFIX):
            title = title[len(ToolCallState._RUNNING_PREFIX) :]
        prefix = f"@{CORE_MCP_SERVER}/"
        if not title.startswith(prefix):
            return ""
        name = title[len(prefix) :]
        return name if ToolCallState._is_core_tool_name(name) else ""

    def is_trusted_wait(self) -> bool:
        """True when the adapter-authored identity names the kirocrew-core ``wait``.

        Keys on ``mcp_server_name`` + ``tool_name``, never on ``title``, which is
        model-authored prose. ``mcp_server_name`` is set only by
        :meth:`identity_of`, so an unverified call fails closed.
        A server-qualified ``tool_name`` resolves to its last segment, the same
        normalization ``session_directive.match_tool`` applies to this field; the
        server itself is still authenticated by ``mcp_server_name`` alone.
        """
        if self.is_shell or self.mcp_server_name != CORE_MCP_SERVER:
            return False
        return _MCP_SEPARATOR_RE.split(self.tool_name)[-1] == _WAIT_TOOL_NAME

    def refine_wait_input(self, tool_input: object, now: float | None = None) -> bool:
        """Take a later frame's *tool_input* as a trusted ``wait``'s command, once.

        opencode's ``tool_call`` carries ``rawInput: {}`` and the arguments only on
        the ``in_progress`` update, so the declared seconds are unknown at dispatch.
        Only a trusted wait whose command names no seconds yet takes an input that
        names them, so a later frame cannot stretch a duration already read. With
        *now* (``time.monotonic()``), the duration is counted from that frame: it is
        the one that says the call runs, after any approval it waited on. Returns
        whether the command was taken.
        """
        if not (
            isinstance(tool_input, str)
            and self.is_trusted_wait()
            and parse_wait_seconds(self.command) is None
        ):
            return False
        command = bounded_command_text(tool_input)
        if parse_wait_seconds(command) is None:
            return False
        self.command = command
        if now is not None:
            self.dispatch_ts = now
        return True

    @staticmethod
    def _names_no_command(rendered: str) -> bool:
        """Whether a rendered shell input carries no command: empty, or a JSON
        object whose top-level ``command`` is missing, blank, or not a string or
        a list of non-blank strings. Any other text, a brace group that is not
        JSON included, is a command as it stands."""
        text = (rendered or "").strip()
        if not text:
            return True
        if not text.startswith("{"):
            return False
        try:
            payload = json.loads(text)
        except ValueError:
            return False
        if not isinstance(payload, dict):
            return False
        command = payload.get("command")
        if isinstance(command, str):
            return not command.strip()
        if isinstance(command, list):
            return not command or not all(isinstance(a, str) and a.strip() for a in command)
        return True

    def refine_shell_input(self, tool_input: object) -> bool:
        """Take a later frame's *tool_input* as a shell call's command, once.

        Some harnesses send a shell ``tool_call`` before its arguments: opencode's
        carries only ``rawInput: {"cwd": ...}`` and claude-agent-acp's ``{}``, and
        the command arrives on a ``tool_call_update``. Without it the oracle's
        match key is whatever the first rendering held (opencode's working
        directory path, which a compiler or test process under that path also
        names). Only a shell call whose retained input names no ``command`` takes
        an input that does, so a later frame cannot replace a command already read.

        The command is taken as liveness evidence only. The refinement grants no
        process-cleanup authority: before it the call could not match its own
        shell root, so the latch, set before the command so a walk running off
        the loop never reads one without the other, keeps what a tool-stall
        recovery may signal as it was. ``interactive_risk`` stays the dispatch
        frame's verdict. Returns whether the command was taken.
        """
        if not (self.is_shell and isinstance(tool_input, str)):
            return False
        if not self._names_no_command(self.command) or self._names_no_command(tool_input):
            return False
        self.shell_cleanup_disqualified = True
        self.command = bounded_command_text(tool_input)
        return True

    def is_trusted_keepalive_tool(self) -> bool:
        """True when the adapter-authored identity names a kirocrew-core tool
        that pings ``/api/session-keepalive`` while it runs.

        Same identity rule as :meth:`is_trusted_wait`: ``mcp_server_name`` must
        be the provenance-verified core server, and the title is never read.
        """
        if self.is_shell or self.mcp_server_name != CORE_MCP_SERVER:
            return False
        return _MCP_SEPARATOR_RE.split(self.tool_name)[-1] in _KEEPALIVE_TOOL_NAMES

    def declared_wait_verdict(self, now: float) -> tuple[str, str]:
        """Declared-duration contract for the kirocrew-core ``wait`` tool.

        The session is WORKING by definition until the declared sleep plus
        :data:`WAIT_TOOL_SLACK_SECS` elapses. The verdict reads only this call's
        own input and dispatch instant, never a process tree, so it is
        attributable to one session even on a shared runtime. *now* is on the
        same monotonic clock as ``dispatch_ts``. A declared duration above
        :data:`WAIT_TOOL_MAX_SECS` counts as that maximum, since the tool never
        accepts a longer one. The caller decides that this is a wait call.
        """
        secs = parse_wait_seconds(self.command)
        if secs is None:
            return VERDICT_UNKNOWN, "wait tool without parseable seconds"
        secs = min(secs, WAIT_TOOL_MAX_SECS)
        elapsed = now - self.dispatch_ts
        if elapsed < secs + WAIT_TOOL_SLACK_SECS:
            return VERDICT_WORKING, f"wait tool declared {secs}s ({elapsed:.0f}s elapsed)"
        return VERDICT_UNKNOWN, f"wait tool declared {secs}s elapsed"


class InFlightToolTracker:
    """The in-flight tool hand-off rule, shared by the two agent loops.

    :class:`~kiro_crew.acp.session_handle.AcpSessionHandle` (main-agent
    watchdog) and ``SubagentInfo`` (sub-agent reaper) both need *which tool
    call a stall verdict is read against*; one implementation keeps them from
    drifting.

    * **dispatch** stores a call by id and makes it the judged call. A call with
      no id is judged but not stored: storing it under ``""`` would let the next
      id-less dispatch overwrite a live entry.
    * **a terminal result** drops its call; if it was judged, the NEWEST
      remaining dispatch (insertion order) becomes judged, else none. Progress
      frames change nothing.
    * **a refined shell input** (the command first named on an update) changes
      the judged call's match key; see :meth:`refine_shell`.
    * **prompt start** clears everything.

    Every operation returns whether the JUDGED call changed. When it does the
    caller must retire its liveness oracle
    (``AcpSessionHandle._retire_liveness_state`` / ``SubagentInfo``'s
    ``_stall_oracle.fresh()`` + ``_stall_gen`` bump) so a walk against the old
    command cannot write into the new one's baseline. The retirement stays with
    each caller because that machinery differs.

    The sub-agent's native child results never reach its loop, so its entry is
    overwritten by the next dispatch, the same as a single live slot.
    ``acp.client`` keeps its own ``set`` of call ids (it only asks "is any call
    open") and does not use this. ``aux`` travels beside each
    :class:`ToolCallState` unread (the main agent's pre-dispatch interactive
    classification, or ``None``).
    """

    __slots__ = ("_spent", "_calls", "_current_id", "_evicted_count", "_idless", "_max_calls")

    def __init__(self, max_calls: int | None = None) -> None:
        # Insertion order IS dispatch order, so the newest remaining call is
        # ``next(reversed(...))`` — the main agent's parallel calls can finish in
        # any order and the judged call must fall back to the most recent one
        # still open, not the oldest.
        self._calls: dict[str, tuple[ToolCallState, object]] = {}
        # The calls that vouch for no request (:meth:`spend`). None: no call does.
        self._spent: set[str] | None = set()
        self._current_id: str = ""
        # An id-less dispatch (a backend that omits a toolCallId, or a sub-agent
        # native-child call that will never get a terminal frame here) is the
        # judged call but is held HERE, not in ``_calls`` — it has no stable key
        # to pop by, so keeping it out of the running set means ``active_calls``
        # and ``any_active`` reflect only genuinely poppable calls, and the next
        # dispatch simply overwrites this slot. ``_current_id == ""`` with a
        # non-None ``_idless`` is exactly the id-less-judged state.
        self._idless: tuple[ToolCallState, object] | None = None
        # Most stored calls at once (``None``: unbounded). A backend that emits
        # distinct tool_call frames whose results never report a terminal status
        # would otherwise grow the map for the length of the turn. At the cap the
        # OLDEST call is evicted -- the one most likely never to get a terminal --
        # and the call just dispatched is always kept, so the judged call stays
        # the one actually in flight. ``_evicted_count`` counts the rows this
        # turn lost, so an emptied map does not prove that nothing is running
        # and the turn can say how many attributions it dropped.
        self._max_calls = max_calls
        self._evicted_count = 0

    @property
    def current(self) -> ToolCallState | None:
        """The :class:`ToolCallState` a stall verdict is read against, or None."""
        if self._current_id:
            entry = self._calls.get(self._current_id)
            return entry[0] if entry is not None else None
        return self._idless[0] if self._idless is not None else None

    @property
    def current_aux(self) -> object:
        """The aux payload beside the judged call (``None`` when none)."""
        if self._current_id:
            entry = self._calls.get(self._current_id)
            return entry[1] if entry is not None else None
        return self._idless[1] if self._idless is not None else None

    @property
    def current_id(self) -> str:
        """The judged call's toolCallId (``""`` when none or id-less)."""
        return self._current_id

    @property
    def any_active(self) -> bool:
        """Whether any dispatched call is still open.

        Counts only genuinely stored (poppable) calls — an id-less judged call
        is never handed the slot by a sibling's result, so it does not keep the
        running set 'active'.
        """
        return bool(self._calls)

    @property
    def evicted(self) -> bool:
        """Whether a dispatch evicted a stored call since the last :meth:`clear`.

        Once set, an empty running set does not prove that no call is running:
        the evicted call may still be live.
        """
        return self._evicted_count > 0

    @property
    def evicted_count(self) -> int:
        """Stored calls evicted at the cap since the last :meth:`clear`.

        The overflow, counted: the caller says it out loud once per turn, so a
        map that dropped rows never reads like one that was never that full.
        """
        return self._evicted_count

    @staticmethod
    def _carry_vouch(old: object, new: object) -> None:
        """A call dispatched again keeps what its earlier frames settled: a bar, the need
        for its own id, and the arguments it vouches for, which the new frame's may grow
        (``ToolCallState.vouch``).
        """
        if getattr(old, "barred", False):
            setattr(new, "barred", True)
        if getattr(old, "needs_own_id", False):
            setattr(new, "needs_own_id", True)
        held = getattr(old, "vouched_args", None)
        if held is None or not isinstance(new, ToolCallState):
            return
        given = new.vouched_args
        new.vouched_args = held
        new.owner_confirmed = True
        if given is not None:
            new.vouch(given)

    def states(self) -> list[tuple[str, ToolCallState]]:
        """Every call still open as ``(toolCallId, state)``, in dispatch order.

        The id-less judged call is included under ``""``: a per-call timer has to
        see it too, and it is the one call ``active_calls`` leaves out.
        """
        out = [(call_id, state) for call_id, (state, _aux) in self._calls.items()]
        if self._idless is not None:
            out.append(("", self._idless[0]))
        return out

    @property
    def active_calls(self) -> dict[str, tuple[ToolCallState, object]]:
        """The live ``{toolCallId: (state, aux)}`` map, read-only by convention.

        Backs ``AcpSessionHandle._active_tool_calls`` so the few call sites and
        tests that read it (membership, newest-remaining, the stored aux) keep
        working. An id-less judged call is NOT in this map (it has no key).
        Callers must not mutate it directly — the hand-off goes through
        :meth:`dispatch` / :meth:`result` / :meth:`clear`.
        """
        return self._calls

    @staticmethod
    def _may_run_shell(state: object) -> bool:
        """Whether *state* may be a shell call; one that cannot say counts as one."""
        return getattr(state, "is_shell", True) is not False

    def dispatch(self, call_id: str, state: ToolCallState, aux: object = None) -> bool:
        """Record *state* under *call_id* and make it the judged call.

        A falsy *call_id* is judged but not stored (see the class docstring):
        it takes the id-less slot, which the next dispatch overwrites and which
        never appears in ``active_calls``. Calls that overlap and may each run a
        shell lose cleanup authority: the latch is set on every one of them that
        carries ``shell_cleanup_disqualified``. Returns True — a dispatch always
        changes the judged call.
        """
        if self._may_run_shell(state):
            active_shells = [
                existing
                for existing_id, (existing, _aux) in self._calls.items()
                if existing_id != (call_id or "") and self._may_run_shell(existing)
            ]
            if self._idless is not None and self._may_run_shell(self._idless[0]):
                active_shells.append(self._idless[0])
            if active_shells:
                for shell in (state, *active_shells):
                    if hasattr(shell, "shell_cleanup_disqualified"):
                        shell.shell_cleanup_disqualified = True
        self._current_id = call_id or ""
        if call_id:
            self._idless = None
            if (
                self._max_calls is not None
                and call_id not in self._calls
                and len(self._calls) >= self._max_calls
            ):
                self._calls.pop(next(iter(self._calls)), None)
                self._evicted_count += 1
            prior = self._calls.get(call_id)
            if prior is not None:
                self._carry_vouch(prior[0], state)
            self._calls[call_id] = (state, aux)
        else:
            self._idless = (state, aux)
        return True

    def result(self, call_id: str, *, terminal: bool) -> bool:
        """Apply a tool result for *call_id*.

        A non-*terminal* (progress) frame is a no-op and returns False — the call
        is still running. A terminal frame drops the stored call; when it was the
        judged one the judged call moves to the newest remaining dispatch, or
        clears. A terminal frame for a call not in the running set (a sibling
        already gone, or a native child whose result never reached here) leaves
        a stored judged call untouched, but DOES move the slot off an id-less
        judged call — the sub-agent's own next result is how a finished native
        child stops being judged. Returns whether the judged call changed.
        """
        if not terminal:
            return False
        existed = (call_id or "") in self._calls
        self._calls.pop(call_id or "", None)
        if self._current_id:
            # A stored call is judged.
            if (call_id or "") != self._current_id:
                # A sibling finished; the judged call is untouched.
                return False
            self._current_id = next(reversed(self._calls)) if self._calls else ""
            return True
        # An id-less call is judged (``_current_id == ""``). Any terminal result
        # this agent sees (its own next completed call) hands the slot to the
        # newest call still running, or clears it — a finished native child must
        # not stay judged for the rest of the prompt.
        if self._idless is None and not existed:
            return False
        self._idless = None
        if self._calls:
            self._current_id = next(reversed(self._calls))
        return True

    def refine_shell(self, call_id: str, tool_input: object) -> bool:
        """Give the stored call *call_id* the shell command a later frame names.

        :meth:`ToolCallState.refine_shell_input` decides whether the input is
        taken. Returns whether the JUDGED call's match key changed, so a refined
        sibling leaves the caller's oracle alone.
        """
        entry = self._calls.get(call_id or "")
        if entry is None or not entry[0].refine_shell_input(tool_input):
            return False
        return call_id == self._current_id

    def spend(self, call_id: str) -> bool:
        """Let *call_id* vouch for no request of its tool until the next prompt
        (``agent_sdk.open_calls``), also when the harness repeats a frame. Past the bound
        on the calls of one turn no call of it vouches for any. Returns whether this one
        could."""
        if self.is_spent(call_id):
            return False
        assert self._spent is not None
        if len(self._spent) >= MAX_ACTIVE_TOOL_CALLS:
            self._spent = None
            return False
        self._spent.add(call_id)
        return True

    def bar(self, call_id: str) -> bool:
        """Let the open call *call_id* vouch for no request, spending none of the
        bound ``spend`` keeps. Returns whether a call of that id was open."""
        entry = self._calls.get(call_id) if call_id else None
        if entry is None:
            return False
        entry[0].barred = True
        return True

    def spend_all(self) -> None:
        """Let no call vouch for any request until the next prompt (the turn ended)."""
        self._spent = None

    def is_spent(self, call_id: str) -> bool:
        return self._spent is None or call_id in self._spent

    def clear(self) -> bool:
        """Drop every call (prompt start). Returns whether a judged call existed."""
        had = bool(self._current_id) or bool(self._calls) or self._idless is not None
        self._calls.clear()
        self._spent = set()
        self._current_id = ""
        self._idless = None
        self._evicted_count = 0
        return had


class ConsultFutureHolder(Protocol):
    """The one field :func:`~kiro_crew.acp.liveness.consult_offloaded` needs on its caller.

    Both consumers (``AcpClient`` and ``AcpSessionHandle``) track their single
    outstanding oracle walk in an attribute of this exact shape; the guard
    reads and writes it through the holder so the handle stays where each
    caller's liveness-state boundary (turn start, ``_reset_state`` /
    ``_retire_liveness_state``) can retire it.
    """

    _consult_future: asyncio.Future[tuple[str, str]] | None
