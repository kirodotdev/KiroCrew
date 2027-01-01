"""The KAS workflow router's types, limits and pure helpers.

:mod:`kiro_crew.kas_workflows.router` imports every name here, which keeps it the
import path callers and tests use (``router.WorkflowLaunch``,
``router.RECONNECT_INTERVAL_SECS``). Nothing here redacts: the router's redaction
sites stay in ``router.py``, the module the security posture registry names as
their sink.
"""

from __future__ import annotations

import enum
import json
import re
import weakref
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Mapping, Protocol

from kiro_crew.bounded_read import bounded_read
from kiro_crew.kas_workflows import asks, wire

if TYPE_CHECKING:
    import asyncio

    from kiro_crew.kas_workflows.router import KasWorkflowRouter

METHOD_REQUEST_PERMISSION = "session/request_permission"


#: KAS's structured question on a step session (``acp.kas_wire.METHOD_USER_INPUT``),
#: sent instead of the legacy bridge while the process announces ``userInput``.
METHOD_USER_INPUT = "_kiro/userInput"


#: Approvals held for a person at once. Past this a step's request is rejected:
#: an unattended run must not grow gateway memory without bound.
MAX_PENDING_APPROVALS = 64


#: Reconnect messages issued and not yet taken by their chat's turn; past it the
#: oldest is dropped (``router_recovery.prepare_reconnect``).
MAX_PENDING_RECONNECTS = 32


#: How long a reconnect or observe message's token is kept for its chat's turn.
#: One the turn never took (the chat was closed, the turn failed before claiming
#: a session) is dropped instead of lingering.
MARKER_TTL_SECS = 600.0


#: Longest title / command text kept for display.
_MAX_DISPLAY_CHARS = 2000


#: A plan lists every step with its agent, model and first task line.
_MAX_PLAN_CHARS = 16000


#: Option kinds a person may pick. Anything else on a request is not offered.
_OFFERED_KINDS = frozenset({"allow_once", "allow_always", "reject_once", "reject_always"})
#: The kinds a plan handoff does not offer a person: approve once or reject, as the
#: chat's own plan request (``KasWorkflowRouter._answer`` sends one once).
_STANDING_KINDS = frozenset({"allow_always", "reject_always"})


#: Control actions a person may send, and the method each maps to.
CONTROL_METHODS = {
    "pause": wire.METHOD_PAUSE,
    "resume": wire.METHOD_RESUME,
    "cancel": wire.METHOD_CANCEL,
    "delete": wire.METHOD_DELETE,
}


#: How a refused control names its verb (:meth:`KasWorkflowRouter._require`).
_VERBS = {"pause": "pause", "resume": "resume", "cancel": "stop", "delete": "delete"}


#: The message that starts a reconnect turn. Readable, because it is the user
#: turn the chat shows; the token is what authorizes it, so typing the shape by
#: hand without a token this router issued for that chat does nothing.
_RECONNECT_RE = re.compile(r"^Reconnect workflow runs \(reconnect ([0-9a-f]{32})\)\s*$")


#: The message that starts an OBSERVE turn: the chat turn that shows the model
#: turn KAS starts on its own when a run ends (:meth:`KasWorkflowRouter.prepare_observe`).
#: Same rule as a reconnect: only a token this router issued for that chat counts.
_OBSERVE_RE = re.compile(r"^\[Workflow `[^`\n]*` [a-z]+\] .* \(observe ([0-9a-f]{32})\)\s*$")


#: The word an observe row carries for a step's waking note, by severity. The
#: dashboard draws each as its own muted line (``KasTurnMarker``).
_NOTE_VERBS = {"info": "update", "warning": "waiting", "error": "error"}


#: Every word an observe row may carry; anything else is shown as "ended".
_OBSERVE_VERBS = wire.TERMINAL_RUN_STATUSES | frozenset(_NOTE_VERBS.values())


#: Observe turns waiting for their chat, and runs whose end already got one.
MAX_PENDING_OBSERVES = 32


MAX_OBSERVED_RUNS = 512


#: ``(slot_key, message) -> started``: starts a chat turn with *message* when the
#: chat is open and idle. The dashboard installs it (:meth:`KasWorkflowRouter.set_turn_starter`).
TurnStarter = Callable[[str, str], bool]


#: The pause reason KAS stamps on a run whose owning process died mid-run
#: (``STALE_RUNNING_PAUSE_REASON`` in kiro-agent ``workflow/run-liveness.ts``).
#: Only a run paused for exactly this reason is resumed automatically: any other
#: pause is someone's decision, and reconnecting leaves it paused.
STALE_RUNNING_PAUSE_REASON = wire.STALE_RUNNING_PAUSE_REASON


RECONNECT_REASON = "Reconnected after Kiro Agent restart"


#: Automatic reconnects: at most one per chat per interval, and at most this many
#: tries for one loss, so a run another process still holds is not chased forever.
RECONNECT_INTERVAL_SECS = 120.0


RECONNECT_MAX_TRIES = 3


#: KAS ``STALE_AFTER_MS`` (kiro-agent ``workflow/run-liveness.ts``: 4.5 x
#: ``BEAT_INTERVAL_MS`` 30s): an owner that has not touched a run's beat file
#: for this long has abandoned it. Boot recovery waits it out once (plus
#: slack), so a run the previous gateway's processes held reads stale to KAS,
#: while one a process outside this gateway still drives keeps reading live.
OWNER_ABANDON_SECS = 135.0


BOOT_RECOVERY_SLACK_SECS = 15.0


#: Boot recovery bounds: chats reattached at once, and chats per boot.
BOOT_RECOVERY_CONCURRENCY = 2


BOOT_RECOVERY_MAX_CHATS = 16


#: How long one chat's reconnect turn may take before the next chat goes.
BOOT_RECOVERY_TURN_SECS = 120.0


#: Runs remembered as already read with ``inspect``; past it an arbitrary one is forgotten
#: and may be read once more.
MAX_INSPECTED_RUNS = 500


#: Project folders boot recovery lists at most: open chats' folders first, then recent
#: projects, then the session map's.
BOOT_RECOVERY_MAX_ROOTS = 64


#: A chat's sessions its run list asks Kiro Agent about: the current one and the newest
#: earlier ones, since a run keeps the session it started under as its parent.
MAX_CHAT_SESSIONS_LISTED = 9


class KasRuntime(Protocol):
    """The slice of :class:`~kiro_crew.acp.runtime.AcpRuntime` the router drives."""

    def is_alive(self) -> bool: ...

    async def extension_request(
        self, method: str, params: dict[str, Any], *, timeout: float = ...
    ) -> dict[str, Any]: ...

    async def send_response(
        self,
        request_id: int | str,
        result: dict[str, Any],
        *,
        withdrawal_check: Callable[[], None] | None = None,
        on_written: Callable[[bytes], None] | None = None,
    ) -> None:
        """``withdrawal_check`` runs under the write lock right before the write and
        may raise to withdraw it; ``on_written`` once the pipe took the frame, before
        the drain (``AcpRuntime.send_response``)."""

    async def send_notification(self, method: str, params: dict[str, Any]) -> None: ...

    async def kill(self, *, expected: bool = False, reason: str = "") -> None: ...


RuntimeFactory = Callable[[], Awaitable[KasRuntime]]


class KasWorkflowError(RuntimeError):
    """A request the router could not complete; the message is safe to show."""


class StepNotStarted(KasWorkflowError):
    """The step has no conversation to show yet (or it is not on disk)."""


@dataclass(frozen=True)
class WorkflowLaunch:
    """A run to start on a chat's session, within the launch bounds.

    Build it with :meth:`KasWorkflowRouter.launch_request`, which checks those
    bounds, and hand it to :meth:`KasWorkflowRouter.start_in_session`.
    """

    cwd: str
    source: str
    inputs: Mapping[str, str]
    run_label: str | None = None
    #: Launch options: the run's default model and effort for its steps
    #: (``_kiro/workflow/new`` ``modelId`` / ``effortLevel``).
    model: str | None = None
    effort: str | None = None


@dataclass(frozen=True)
class PendingApproval:
    """One step permission request waiting for a person."""

    key: str
    request_id: int | str
    session_id: str
    workflow_id: str
    node_id: str
    title: str
    command: str | None
    options: tuple[Mapping[str, str], ...]
    plan: Mapping[str, Any] | None
    created_at: float
    runtime: "weakref.ReferenceType[Any]"
    #: The unredacted command and title, for re-deciding under a changed mode
    #: (:meth:`KasWorkflowRouter.recheck_pending`). Never sent to a client.
    raw_command: str | None = None
    raw_title: str | None = None
    #: A plan handoff: never answered by a chat's approval mode, Trust included.
    is_plan: bool = False
    #: The step named a command in a shape ``policy.resolve_step_command`` cannot
    #: read: like a plan, only a person answers it, and no grant is recorded.
    command_unreadable: bool = False
    #: The file or folder a read or write asks for (``policy.request_path``; redacted,
    #: capped), shown on the card.
    path: str | None = None
    #: KAS's plain-text plan (redacted, capped), shown on the card.
    plan_text: str | None = None
    #: What an "always" answer grants in Crew (:func:`_step_grant_key`): the
    #: exact command, or the tool when the request carries no command.
    grant_key: str | None = None
    #: The bounded part of the request the screens read
    #: (``policy.screen_snapshot``), None for a plan or one too large to keep, and
    #: the identity event admission judged it on, so the sweep and a person's
    #: answer judge it again (``router_gate._recheck_refusal``). Never sent to a client.
    raw_params: Mapping[str, Any] | None = None
    gate_event: Any = None
    #: The held Bot limits an allow covers for the owning chat's session, which the card
    #: names on each allow it offers (``router_gate._session_limits``).
    session_limits: tuple[str, ...] = ()
    #: The cloud services (``aws ec2``) it covers there too, each for every command of it
    #: that cannot be undone (``security.soft_confirm``, ``router_gate._covered_services``).
    session_services: tuple[str, ...] = ()
    #: The same for this run alone, where the run may not use the session's yeses.
    run_services: tuple[str, ...] = ()
    #: Its ``router_answers.AnswerClaim``: the only authority for answering it.
    claim: Any = field(default=None, compare=False, repr=False)

    def _card_grant(self, option: Mapping[str, str]) -> dict[str, Any] | None:
        """What picking *option* grants, as its card states it; None on a plan's card.

        ``once`` for every option of a request whose command is unreadable, and
        for an "always" allow with no :attr:`grant_key` to match on; otherwise
        :func:`_option_grant`. An allow that also covers held Bot limits or cloud
        services for the chat's session (:attr:`session_limits`,
        :attr:`session_services`) is not ``once``: it names each in ``sessionLimits``. Nor
        is one that covers cloud services for the run (:attr:`run_services`): it names each
        in ``runLimits``, and ``once`` reads ``run``.
        """
        if self.is_plan:
            return None
        kind = option.get("kind")
        if self.command_unreadable or (self.grant_key is None and kind == "allow_always"):
            grant: dict[str, Any] = {"scope": "once", "match": None}
        else:
            grant = _option_grant(kind, (self.grant_key or "").startswith("cmd:"))
        if kind not in ("allow_once", "allow_always"):
            return grant
        if self.session_limits or self.session_services:
            from kiro_crew.dashboard.session_approvals import limit_text

            if grant["scope"] == "once":
                grant["scope"] = "session"
            grant["sessionLimits"] = [
                *map(_cloud_scope, self.session_services),
                *(limit_text(limit) for limit in self.session_limits),
            ]
        elif self.run_services:
            if grant["scope"] == "once":
                grant["scope"] = "run"
            grant["runLimits"] = [*map(_cloud_scope, self.run_services)]
        return grant

    def to_payload(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "workflowId": self.workflow_id,
            "nodeId": self.node_id,
            "title": self.title,
            "path": self.path,
            "command": self.command,
            "options": [
                {**dict(o), "grant": self._card_grant(o)}
                for o in self.options
                if not (self.is_plan and o.get("kind") in _STANDING_KINDS)
            ],
            # A plan handoff carries KAS's text and, when KAS sent it, the steps
            # to add as a tree (``_meta.kiro.workflowPlan``), already neutralized.
            "plan": {"text": self.plan_text or "", **(self.plan or {})} if self.is_plan else None,
            "isPlan": self.is_plan,
            "planText": self.plan_text,
            "createdAt": self.created_at,
        }


#: Options kept from a step's permission request; the kinds offered are a handful.
_MAX_OFFERED_OPTIONS = 16
#: Longest option name a card shows.
_MAX_OPTION_NAME = 200


def _offered_options(params: Mapping[str, Any]) -> tuple[Mapping[str, str], ...]:
    """The options a person may pick, capped in count; an option whose id is over
    ``asks.MAX_ID_CHARS`` is dropped, since an id is answered back whole."""
    out: list[Mapping[str, str]] = []
    for raw in wire.as_list(params.get("options"))[:_MAX_OFFERED_OPTIONS]:
        item = wire.as_mapping(raw)
        if item is None:
            continue
        option_id = wire.as_str(item.get("optionId"))
        if option_id is not None and len(option_id) > asks.MAX_ID_CHARS:
            continue
        kind = wire.as_str(item.get("kind"))
        if option_id is None or kind not in _OFFERED_KINDS:
            continue
        name = wire.as_str(item.get("name")) or option_id
        # Kept raw over a bounded window; ``router.py`` redacts it, then caps it
        # (the card shows it), since every redactor call stays there.
        out.append({"optionId": option_id, "kind": kind, "name": name[: _MAX_OPTION_NAME * 2]})
    return tuple(out)


def _plan_meta(params: Mapping[str, Any]) -> dict[str, Any]:
    """The capped view (``asks.plan_view``) of a request's ``_meta.kiro.workflowPlan``."""
    meta = wire.as_mapping(params.get("_meta"))
    kiro = wire.as_mapping(meta.get("kiro")) if meta else None
    return asks.plan_view(wire.as_mapping(kiro.get("workflowPlan")) if kiro else None)


def _is_plan_approval(params: Mapping[str, Any]) -> bool:
    """Whether a step's request is a workflow plan handoff (``update_workflow``).

    KAS stamps such a request ``_meta.kiro.toolId: "update_workflow"`` and, when
    the plan fits, carries it as ``_meta.kiro.workflowPlan``. Either marks it.
    """
    meta = wire.as_mapping(params.get("_meta"))
    kiro = wire.as_mapping(meta.get("kiro")) if meta else None
    if kiro is None:
        return False
    return wire.as_str(kiro.get("toolId")) == wire.TOOL_UPDATE_WORKFLOW or (
        wire.as_mapping(kiro.get("workflowPlan")) is not None
    )


def _tool_call_text(tool_call: Mapping[str, Any]) -> str | None:
    """The text blocks of a request's ``toolCall.content``, joined; None when empty.

    For a plan handoff this is KAS's plain-text plan, the one copy that is
    always sent (``workflowPlan`` is dropped when the plan is too large).
    """
    parts: list[str] = []
    for raw in wire.as_list(tool_call.get("content")):
        item = wire.as_mapping(raw) or {}
        inner = wire.as_mapping(item.get("content")) or item
        if wire.as_str(inner.get("type")) == "text":
            text = wire.as_str(inner.get("text"))
            if text:
                parts.append(text)
    return "\n\n".join(parts) or None


def _reject_result(params: Mapping[str, Any], reason: str, cause: str) -> dict[str, Any]:
    """Crew's own refusal of a step's request; *reason* and *cause* reach the step's model."""
    from kiro_crew.agent_sdk.kas_workflows_driver import host_reject_meta, reject_option_id

    option_id = reject_option_id(dict(params))
    if option_id is None:
        return {"outcome": {"outcome": "cancelled"}}
    meta = host_reject_meta(dict(params), option_id, reason, cause)
    outcome = {"outcome": {"outcome": "selected", "optionId": option_id}}
    return {**outcome, "_meta": meta} if meta else outcome


#: A teammate's answer whose access ended while it waited: nothing was recorded or sent.
ACCESS_ENDED = "Your access to this Crew ended, so nothing was answered."


def _alive(ref: "weakref.ReferenceType[Any] | None") -> Any:
    runtime = ref() if ref is not None else None
    return runtime if runtime is not None and runtime.is_alive() else None


#: A chat's approval modes as a step sees them. ``trust`` covers the chat's own
#: Trust, a scoped grant and the process-wide override alike.
MODE_NORMAL = "normal"


MODE_TRUST = "trust"


MODE_TRUST_READS = "trust_reads"


#: ``(from_channel) -> (mode, reason)``: the owning chat's mode NOW for a step of a
#: :attr:`RunOrigin.CHANNEL` run (*from_channel*) or of the chat's own, and the SEL provenance
#: an auto-approval under it records (``trust``, ``yolo``, ``scoped``, ...).
ModeReader = Callable[[bool], tuple[str, str]]


@dataclass(frozen=True)
class ChatModeReader:
    """A :data:`ModeReader` with the owning *chat*, whose session keeps the kinds its owner
    already allowed (``dashboard.session_approvals``)."""

    read: ModeReader
    chat: Any

    def __call__(self, from_channel: bool) -> tuple[str, str]:
        return self.read(from_channel)


class RunOrigin(enum.IntEnum):
    """Whose work a run does, so what its chat's mode answers for its steps.

    Kept with the run for its whole life (``router_gate._note_run_origin``). Falsy for the
    chat's own.
    """

    #: The chat's own: the mode answers its steps as it answers the chat's own turn.
    CHAT = 0
    #: A messaging channel's, or one whose start this gateway did not see: the mode answers
    #: an ordinary call, but not under ``--approval yolo``'s grant, and nothing that holds one.
    CHANNEL = 1
    #: A Dashboard card's, a teammate's, or an app's in a chat that is not its own: no mode
    #: answers, so every call waits for a person.
    OUTSIDE = 2


@dataclass(frozen=True)
class HeldOrigin:
    """A run's origin, the chat's own or a channel's, that holds only while *holds* answers
    True.

    A run a Shared Crew teammate's turn started, or one whose turn ran a teammate's
    words (*senders*, ``turn_sender.Senders``): *holds* asks whether each of them is
    still admitted, at every read of the run's origin (``router_gate._run_origin``), and
    the run is another's from the first read it does not. The turn that reads the run's
    end runs their words too (``KasWorkflowRouter.observe_senders``).
    """

    origin: RunOrigin
    senders: tuple[str, ...]
    holds: Callable[[], bool]


#: ``() -> RunOrigin | HeldOrigin``: whose work the owning chat's running turn does NOW;
#: read when a run is first seen (``note_chat_session``).
TurnChannelReader = Callable[[], "RunOrigin | HeldOrigin"]

#: ``() -> bool``: whether a Dashboard card's turn runs on the owning chat's session
#: NOW; read when a run is first seen (``note_chat_session``).
CardTurnReader = Callable[[], bool]

#: ``() -> bool``: whether nobody drives the owning chat's turns NOW (an app's chat
#: no person has opened, ``slot.unattended``); read when a step asks.
UnattendedReader = Callable[[], bool]

#: ``(session_id) -> bool``: whether a background job's wake that takes no Trust or YOLO
#: runs NOW on the owning chat's KAS session *session_id*, by the frames read so far;
#: read on the reader loop when a run is first noted (``note_chat_session``).
JobWakeReader = Callable[[str], bool]

#: ``() -> (agent, app, session_key)``: the owning chat's agent alias, app and the
#: session key its turns run on NOW, as its turn passes them to the tool gate, the
#: held rules and the PreToolUse hooks (``policy.step_gate``).
IdentityReader = Callable[[], tuple[str, str, str]]


def _allow_once(options: tuple[Mapping[str, str], ...]) -> str | None:
    for option in options:
        if option.get("kind") == "allow_once":
            return option.get("optionId")
    return None


#: Step grants ("Always allow" in one step) kept per step session, and sessions kept.
MAX_GRANTS_PER_STEP = 64


MAX_GRANT_SESSIONS = 512


def _cloud_scope(service: str) -> str:
    """How a card names what an allow covers of the cloud *service* (``aws ec2``)."""
    return f"{service} commands that cannot be undone"


def _option_grant(kind: str | None, has_command: bool) -> dict[str, Any]:
    """What picking an option of *kind* grants, as the card states it (gap 21).

    Crew's own Trust model, not KAS's consent scopes: an "always" allow is a
    Crew grant for THIS step instance's session (exact command, else the tool),
    never a KAS-persisted rule. A reject-always is KAS's own refusal for the
    rest of that step session.
    """
    if kind == "allow_always":
        return {"scope": "step", "match": "command" if has_command else "tool"}
    if kind == "reject_always":
        return {"scope": "step", "match": None}
    return {"scope": "once", "match": None}


#: Longest command a grant is keyed on; a longer one is never granted "always".
_MAX_GRANT_COMMAND_CHARS = 4000


def _event_command(event: Any) -> str:
    """The shell command a chat turn reads from *event*: ``extract_bash_command`` on its input.

    ``""`` for a call that is not a verified shell call or names no command.
    """
    from kiro_crew.trust_patterns import extract_bash_command

    tool_input = getattr(event, "tool_input", None)
    if not getattr(event, "is_shell", False) or not isinstance(tool_input, str) or not tool_input:
        return ""
    return extract_bash_command(tool_input) or ""


def _step_grant_key(event: Any, command: str | None) -> str | None:
    """The key an "always" grant matches on: the chat turn's own trust key for the call.

    ``trust_patterns.approval_command`` over the step's verified identity event,
    the key a chat turn's "Always" binds for the same call: a shell call's
    command (read from the event, and only when the request names that same
    command), an MCP call with no structured input on its ``(server, tool)``
    pair, a file-write built-in on the one file it names. Anything else -- a
    non-shell call with arguments, a call naming no identity -- is not grantable
    (None: allowed this once, asked again), as on a chat turn. None too when the
    key is over its cap: a key is never cut, since a cut key would cover every
    call sharing its prefix. The title is the step model's display text, never
    an identity.
    """
    from kiro_crew.trust_patterns import approval_command

    if event is None or getattr(event, "tool_input_redacted", False):
        # A redacted input is not the call that runs: nothing is grantable, as
        # on a chat turn.
        return None
    is_shell = bool(getattr(event, "is_shell", False))
    raw = getattr(event, "raw_tool_params", None)
    key = approval_command(
        getattr(event, "tool_input", "") or "",
        is_shell=is_shell,
        tool_name=getattr(event, "tool_name", "") or "",
        mcp_server_name=getattr(event, "mcp_server_name", "") or "",
        raw_tool_params=raw if isinstance(raw, dict) else None,
        # No one-file grant on a step: the chat turn offers and honours one only
        # after its off-loop link check on the path, which a step's grant does not
        # run, so a file write is allowed once and asked again.
        path_scope_trusted=False,
    )
    if not key:
        return None
    if is_shell:
        if key != command or key != _event_command(event):
            return None
        key = f"cmd:{key}"
    return key if len(key) <= _MAX_GRANT_COMMAND_CHARS else None


@dataclass(frozen=True)
class DashboardHooks:
    """What the router may do in the dashboard besides starting turns.

    - ``notify(key, slot_key, title, body, meta)``: publish one bell note for a
      held step ask (gap 6); ``retire(key)`` marks it read once the ask is gone.
    - ``append_marker(slot_key, content, meta) -> bool``: append one notice row
      to a chat's transcript (gap 10), True when written.
    - ``changed(revision)``: the router's revision moved; called on the loop by
      every bump and must return at once (the dashboard coalesces and pushes).
    - ``transcript_changed(workflow_id, node_id)``: a step's transcript
      (``step_transcripts``) changed; called on the loop by every frame that
      changed it and must return at once (the dashboard coalesces and pushes).
    - ``mark_others_wrote(slot_key)``: the note of a run that is not the chat's own
      reached the chat with no turn to carry it (a step's note that wakes no turn),
      so the chat's ``_others_wrote`` and ``_wake_foreign_wrote`` are set.

    Every hook is best effort: a missing one or one that raises costs the
    signal, never the run.
    """

    notify: Callable[[str, str, str, str, Mapping[str, Any]], None] | None = None
    retire: Callable[[str], None] | None = None
    append_marker: Callable[[str, str, Mapping[str, Any]], bool] | None = None
    changed: Callable[[int], None] | None = None
    transcript_changed: Callable[[str, str], None] | None = None
    mark_others_wrote: Callable[[str], None] | None = None


async def _name_grant_refusal(command: str) -> Any:
    from kiro_crew.name_grant import refusal_for_command_off_loop

    return await refusal_for_command_off_loop(command)


def _read_only(command: str) -> bool:
    from kiro_crew.security.readonly_bash import command_invokes_git, is_read_only_bash

    # Trust reads never auto-approves git, as on a chat turn: git reads
    # ``.git/config``, whose ``core.fsmonitor`` / ``core.hooksPath`` name a
    # program no text classifier sees. A git command waits for a person.
    return not command_invokes_git(command) and is_read_only_bash(command)


def _audit_auto_approval(**fields: Any) -> None:
    from kiro_crew.sel import sel

    sel().log_tool_invocation(**fields)


class _RuntimeSink:
    """One runtime's view of the router: the reader loop's frames, tagged with it."""

    def __init__(self, router: "KasWorkflowRouter", runtime: Any) -> None:
        self._router = router
        self._runtime = weakref.ref(runtime)

    # Each value here is the engine's, read off the wire untyped: it is type-checked
    # BEFORE any set or dict lookup hashes it, since an unhashable one (a list, an
    # object) raising on the reader loop would end every session on the process.

    def claims_notification(self, method: Any) -> bool:
        return isinstance(method, str) and method in wire.NOTIFICATION_METHODS

    def on_notification(self, method: str, params: dict[str, Any]) -> None:
        self._router._on_notification(self._runtime, method, params)

    def watches_notification(self, method: Any) -> bool:
        # A step session's ``session/update`` feeds its tool identity (step_identity).
        return isinstance(method, str) and method in (wire.NOTIFY_SESSION_NOTIFY, "session/update")

    def on_watched_notification(self, method: str, params: dict[str, Any]) -> None:
        self._router._on_watched_notification(method, params, self._runtime)

    def holds_step_request(self, request_id: Any) -> bool:
        """Whether *request_id* is a request this runtime's step still has open (a replay)."""
        from kiro_crew.kas_workflows import router_answers

        if not isinstance(request_id, (int, str)):
            return False
        held = router_answers._open_claim(self._router, self._runtime, request_id)
        return held is not None and held.runtime() is self._runtime()

    def claims_step_request(self, session_id: Any, method: Any) -> bool:
        if not (isinstance(session_id, str) and isinstance(method, str)):
            return False
        return self._router._claims_step(self._runtime, session_id, method)

    def on_step_request(
        self, request_id: int | str, session_id: str, method: str, params: dict[str, Any]
    ) -> "asyncio.Task[Any] | None":
        return self._router._on_step_request(self._runtime, request_id, session_id, params, method)


def _gate_node_actions(nodes: list[Any], methods: frozenset[str]) -> None:
    """Drop node actions the serving Kiro Agent did not advertise, in place."""
    for node in nodes:
        if not isinstance(node, dict):
            continue
        node["actions"] = wire.gate_actions(list(node.get("actions") or []), methods, node=True)
        _gate_node_actions(node.get("children") or [], methods)
        for iteration in node.get("iterations") or []:
            if isinstance(iteration, dict):
                _gate_node_actions(iteration.get("children") or [], methods)


def _node_label(nodes: list[Any], node_id: str) -> str | None:
    """The display label of *node_id* in a row's ``nodes`` tree, if present."""
    for node in nodes:
        if not isinstance(node, dict):
            continue
        if node.get("id") == node_id:
            return str(node.get("label") or node_id)
        found = _node_label(node.get("children") or [], node_id)
        if found:
            return found
    return None


def _parse_iso(value: Any) -> float | None:
    from datetime import datetime

    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _duration_secs(started: Any, ended: Any) -> int | None:
    """Whole seconds between two ISO stamps, or None when either is unknown."""
    start, end = _parse_iso(started), _parse_iso(ended)
    if start is None or end is None or end < start:
        return None
    return int(end - start)


def _now_iso(epoch: float) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat().replace("+00:00", "Z")


#: Largest recipe definition read for the detail view, and the per-prompt cap.
MAX_DEFINITION_BYTES = 512 * 1024


MAX_PROMPT_CHARS = 4000


def _read_definition(path: str) -> Mapping[str, Any] | None:
    """A ``.workflow.json`` file's object, or None when unreadable, too large or not JSON."""
    try:
        with open(path, "rb") as handle:
            raw = bounded_read(handle, MAX_DEFINITION_BYTES + 1)
    except OSError:
        return None
    if len(raw) > MAX_DEFINITION_BYTES:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


#: Steps listed from one recipe definition at most.
MAX_PATHS_PER_DEFINITION = 500


def _strip_node_actions(nodes: list[Any]) -> None:
    """Empty every node's ``actions`` (and its iterations'), in place."""
    for node in nodes:
        if not isinstance(node, dict):
            continue
        node["actions"] = []
        _strip_node_actions(node.get("children") or [])
        for iteration in node.get("iterations") or []:
            if isinstance(iteration, dict):
                _strip_node_actions(iteration.get("children") or [])


def _kept_plan_waits(state: Mapping[str, Any]) -> list[str]:
    """Step sessions of a loaded run that hold an open request across a restart.

    On load KAS drops every request wait a dead process left behind except the
    plan approval it keeps (``pending-handoff.json``) for a top-level step, so a
    ``permission`` wait with a ``toolCallId`` on a just-loaded run is that plan.
    """
    out: list[str] = []
    for wait in wire.parse_attention(state.get("attention")):
        if wait.kind == wire.ATTENTION_PERMISSION and wait.tool_call_id and wait.session_id:
            if wait.session_id not in out:
                out.append(wait.session_id)
    return out


def _project(cwd: str) -> str:
    """*cwd* resolved and confined to the allowed project roots, before any filesystem use.

    Blocking: it reads the recent-projects file and resolves every root, so a
    coroutine runs it with ``asyncio.to_thread``.
    """
    from kiro_crew.kas_workflows.project_root import allowed_project_roots, confine_project_dir

    path = confine_project_dir(cwd, allowed_project_roots())
    if path is None:
        raise KasWorkflowError(
            "That project directory does not exist or is outside your home directory, "
            "the gateway's project directory and your recent projects."
        )
    return path


def session_binding(provider: Any) -> tuple[Any, str] | None:
    """The (runtime, ACP session id) a claimed chat provider runs on, if KAS.

    ``provider`` is what the chat turn claimed: an ``AcpProvider`` whose
    ``client`` is the :class:`~kiro_crew.acp.session_provider.AcpSessionProvider`
    for its shared process. Anything else -- another harness, a provider not
    started yet -- answers None.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_NATIVE_WORKFLOWS

    inner = getattr(provider, "client", None)
    runtime = getattr(inner, "runtime", None)
    session_id = getattr(inner, "session_id", None)
    if runtime is None or not isinstance(session_id, str) or not session_id:
        return None
    if getattr(runtime, "acp_backend", "") not in ACP_BACKENDS_NATIVE_WORKFLOWS:
        return None
    return runtime, session_id
