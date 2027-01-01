"""Settle one ACP tool-permission request: decide it, audit it, answer it once.

A tool call reaches a surface as ``session/request_permission`` and is answered
on the wire at most once, whatever happens on the way. Deciding it is a
ladder -- floors, the hook gate, grants, an interject, a person, and the
surface's unattended refusal -- and answering it is a fixed sequence: write the
audit row, tell the model when the HOST refused (the in-band deny notice), then
approve or reject on the wire. :func:`settle` owns that whole sequence for a
surface described by a :class:`Policy`, and :func:`bail` answers a request a run
is abandoning. A caller owns none of the ordering.

The ladder, in order:

1. each floor may refuse;
2. the gate may refuse; otherwise its auto-approve becomes a :class:`Hit`;
3. the grants are walked in order (none for a call only a person may approve:
   a held Bot limit, or a call ``person_ask`` names), the gate's hit standing at
   :data:`GATE_GRANT`'s position. A low-fidelity child request under an enforced
   :class:`ChildRule` walks the rule's own grants instead and admits a hit only on
   evidence that reads no agent-authored event data. Otherwise the gate's
   auto-approve must still pass :func:`name_grant.refusal_for_event`; a refused
   name is narrated and audited and DOWNGRADES to the next stage, it never
   blocks. The first admitted hit is held;
4. the interject may tear the request down;
5. a held hit is approved; otherwise the first attended responder asks the
   person (a prompt whose window closes with nobody answering is the host's
   refusal, ``approval_expired``); otherwise the unattended refusal answers. A policy with
   :attr:`Policy.late` waits a short while for the person and then refuses the call for now
   (``approval_deferred``) with the card still open; the same call made again walks the
   whole ladder and takes a yes given since in place of a new card.

A policy with :attr:`Policy.stopping` reads it live before the first stage,
before a person is asked, and at the commit point of an approval, with nothing
awaited between that last read and the wire. The wire is handed it as well: an
ACP transport reads it again after the security floor's thread hop and under
its write lock right before the approval is written, and writes nothing once it
holds. A stop seen at any of these reads bails the request as ``stopped``: a
run that is being stopped abandons its requests, so no grant, gate hit or
person approves one, whichever await the stop landed in.

Invariants (``test/test_tool_permission.py`` pins each through this interface):

* every :func:`settle` / :func:`bail` that returns has answered the wire exactly
  once. The exceptions are deliberate: a refusal row that cannot be written under
  ``on_refusal_failure="withhold"`` raises before the wire, and a cancellation
  (or an approver error the policy lets propagate) while a person is asked
  leaves the request to the caller's teardown;
* a refusal is audited before any wire I/O: the steer is one more bounded await
  on the ACP pipe, and a backend that stops reading stdin cancels the caller at
  its turn deadline, which would leave the decision acted on and never audited
  if the row came last. An approval is audited after the wire answered, because
  its row records whether the transport floor turned it into a rejection;
* the deny notice is steered exactly when the host refused (a refusal with a
  cause), and always before the reject: while the request is unanswered the turn
  is provably in flight, which is what gets the notice queued rather than
  dropped (see ``kiro_crew.deny_notice``). A person's no and a teardown steer
  nothing, because kiro-cli's "User denied tool execution" is then the truth, or
  there is no continuing turn for a notice to correct. Where the reject takes a
  reason (KAS), a teardown's says the run was ending.

Each surface's SEL vocabulary is a row codec here (:class:`SubagentRows`,
:class:`TaskrunnerRows`), so a surface's rows are kept byte for byte while the
sequencing is shared. The module adds no output path of its own: row fields come
from the event and the codecs, SEL scrubs its text fields at write, and the
notice is built and scrubbed by ``llm_helpers._steer_host_deny``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from enum import Enum
from functools import cached_property
from types import MappingProxyType
from typing import Any, ClassVar, Literal, Protocol, TypeVar

from kiro_crew import name_grant
from kiro_crew.constants import (
    DENY_CAUSE_APPROVAL_TIMEOUT,
    DENY_CAUSE_APPROVAL_UNDELIVERABLE,
    DENY_CAUSE_BATCH_READ_WRITE,
    DENY_CAUSE_POLICY,
    DENY_CAUSE_SURFACE_POLICY,
)
from kiro_crew.deny_notice import (
    DENY_CAUSE_APPROVAL_DEFERRED,
    DENY_CAUSE_TURN_ENDED,
    host_decline_why,
    host_reject_kwargs,
)
from kiro_crew.executors import run_in_tool_gate_pool
from kiro_crew.hooks import (
    TOOL_AUTO_APPROVE,
    TOOL_DENY,
    approver_present,
    identity_grant_covers_child,
)
from kiro_crew.late_approvals import ApprovalDeferred, LateApprovals
from kiro_crew.llm_helpers import _steer_host_deny, approval_expiry_watch
from kiro_crew.permission_floor import OUTCOME_REJECTED_TRANSPORT_FLOOR, ApprovalWithdrawn
from kiro_crew.subagent_host_decision import HostSpawnDecision
from kiro_crew.tool_gate_busy import TOOL_GATE_BUSY_REASON

_T = TypeVar("_T")

#: An empty, read-only mapping: the default for every ``meta``.
EMPTY: Mapping[str, object] = MappingProxyType({})

#: The spec-hook floor's reason when the agent spec's hooks cannot be read: a
#: gate with no verdict blocks.
SPEC_HOOKS_UNREADABLE = "the agent spec's hooks could not be read"
#: The same floor's reason when a folder's turned-on ``.kiro/hooks`` files cannot
#: be read (``TurnSpecHooks.unreadable_reason``).
PROJECT_HOOK_FILES_UNREADABLE = "the project's .kiro/hooks files could not be read"


def project_hook_files_unreadable(path: str = "", reason: str = "") -> str:
    """:data:`PROJECT_HOOK_FILES_UNREADABLE` naming what did not read and why.

    *path* is relative to the project folder, so nothing outside it is named; a path
    that is not printable falls back to the plain reason, as does an empty one.
    """
    from kiro_crew.project_hooks_consent import CONSENT_RECORD

    if not path or not path.isprintable():
        return PROJECT_HOOK_FILES_UNREADABLE
    # Crew's own record of the folder choices is not a file of the project.
    owner = "Kiro Crew's" if path == CONSENT_RECORD else "the project's"
    text = f"{owner} {path} could not be read"
    return f"{text}: {reason}" if reason and reason.isprintable() else text


class Evidence(Enum):
    """What a grant's decision reads, which decides whether a low-fidelity child may have it.

    ``NONE`` reads no event data (``parent_policy=auto``, a run-scoped trust
    grant); ``IDENTITY`` reads only the request's verified ``_meta.kiro``
    server/tool pair (the gate's identity-keyed grant, as
    ``hooks.identity_grant_covers_child`` judges it); ``NAME`` reads the title or the program
    name (the gate's plain auto-approve); ``CLASSIFIER`` reads the call's content
    (the gate's read-only classification, Kiro Agent's own verdict).
    """

    NONE = "none"
    IDENTITY = "identity"
    NAME = "name"
    CLASSIFIER = "classifier"


@dataclass(frozen=True)
class Hit:
    """A grant's offer to approve.

    *reason* is the grant's label, which the row codec records (and the tier a
    refused program name is audited under). *vouch* marks the gate's grant, whose
    program names must still resolve to the programs they appear to name before
    it is honoured.
    """

    reason: str
    evidence: Evidence
    vouch: bool = False


@dataclass(frozen=True)
class Refusal:
    """A decision to refuse, and who made it.

    ``by="host"`` REQUIRES a *cause* (a ``kiro_crew.constants.DENY_CAUSE_*``):
    it is what the deny notice tells the model, because kiro-cli otherwise
    reports every rejection as "User denied tool execution". ``by="person"`` (an
    approver said no, or raised where the surface counts that as a no) and
    ``by="teardown"`` (the run is abandoning the request)
    carry none and steer no notice: kiro-cli's wording is then the truth, or moot.
    *rung* names the stage that refused, for the row codec; *reason* is the
    host's wording for the notice; *meta* is stage data a codec records.
    """

    by: Literal["host", "person", "teardown"]
    rung: str
    reason: str = ""
    cause: str | None = None
    meta: Mapping[str, object] = EMPTY

    def __post_init__(self) -> None:
        if self.by == "host" and not self.cause:
            raise ValueError(f"a host refusal needs a deny cause (rung={self.rung!r})")
        if self.by != "host" and self.cause is not None:
            raise ValueError(f"only a host refusal carries a deny cause (rung={self.rung!r})")

    @classmethod
    def host(
        cls, rung: str, reason: str, cause: str, meta: Mapping[str, object] = EMPTY
    ) -> Refusal:
        return cls("host", rung, reason, cause, meta)

    @classmethod
    def person(cls, rung: str) -> Refusal:
        return cls("person", rung)

    @classmethod
    def teardown(cls, rung: str, meta: Mapping[str, object] = EMPTY) -> Refusal:
        return cls("teardown", rung, meta=meta)


@dataclass(frozen=True)
class Notice:
    """What the wire steers before it rejects: the host's cause and wording."""

    cause: str
    reason: str


@dataclass(frozen=True)
class Answer:
    """A responder's answer: whether the person approved.

    *expired* is set when the prompt's window closed with nobody answering, so
    the refusal is the host's, not the person's.
    """

    approved: bool
    expired: bool = False
    #: The approver answered alone, with nobody asked.
    by_host: bool = False
    #: Why, for a *by_host* no: a ``DENY_CAUSE_*``, or "" when it named none.
    cause: str = ""
    #: The approver's own reason line for it, or "" for the cause's.
    why: str = ""
    #: A person was asked and said yes; False too when the approver did not say.
    by_person: bool = False

    def __bool__(self) -> bool:
        return self.approved


Outcome = Literal["approved", "auto_approved", "refused", "rejected", "floor_refused", "bailed"]

#: Why a run abandons a request (:func:`bail`): one of its limits, or a stop in
#: progress; each is a refusal rung.
BailReason = Literal["turn_limit", "credit_limit", "child_escalation_limit", "stopped"]


@dataclass(frozen=True)
class Settled:
    """How a request was answered.

    *outcome* is ``auto_approved`` (a grant), ``approved`` (a person),
    ``refused`` (the host), ``rejected`` (a person), ``floor_refused`` (an
    approval the transport floor turned into a rejection) or ``bailed`` (a
    teardown). *rung* names the stage that decided and *by* who decided it;
    *cause* is set exactly when a deny notice was handed to the wire.
    """

    outcome: Outcome
    rung: str
    by: Literal["rule", "person", "host", "teardown"]
    cause: str | None = None
    reason: str = ""
    meta: Mapping[str, object] = EMPTY

    @property
    def approved(self) -> bool:
        return self.outcome in ("approved", "auto_approved")


class Ask:
    """One permission request on its way through :func:`settle`.

    The fidelity facts are read from the event once, on first use.
    """

    def __init__(self, event: Any, wire: Wire, session_key: str, agent: str = "") -> None:
        self.event = event
        self.wire = wire
        self.session_key = session_key
        #: The agent the session runs, when the caller knows it: a session key
        #: with no execution record (a task-runner step) names its Bot this way.
        self.agent = agent
        #: Whether a rule refused the call at some point (:attr:`shown`).
        self.denied = False
        #: The deny-rule keys a deny pass waived for this call (:attr:`Policy.deny_pass`):
        #: the gate's second judgement and the wire's approval carry them.
        self.deny_waivers: frozenset[str] = frozenset()
        #: The keys this call's own pass waived, without the session overrides the
        #: first judgement carried: the audit row names only what this answer waived.
        self.deny_pass_keys: frozenset[str] = frozenset()
        #: Whether a person allowed that pass on an override card, set by the
        #: pass; False when no person answered.
        self.deny_waived_by_person = False
        #: Whether a person rejected that override card: the rule still refuses, but the
        #: wire's reject then carries no "not the user" reason.
        self.deny_card_rejected = False
        #: What passed a rule with no person (``"yolo"``, or ``"session"`` for an earlier
        #: yes to its kind), for the audit row.
        self.deny_answered_by: set[str] = set()
        #: The widest scope that person chose (``"once"`` / ``"session"``), for the audit row.
        self.deny_waiver_scope = "once"
        #: The deny-rule kinds that person's yes covers (``dashboard.session_approvals``),
        #: so another rule of one passes this call too.
        self.deny_kinds: frozenset[str] = frozenset()
        #: The held Bot limits no answer covers yet, which a rule's card then asks for too.
        self.deny_limits: tuple[str, ...] = ()
        #: Set by a pass whose grant must still hold once the second judgement
        #: allowed the call: run then, with no await before the allow, it re-checks
        #: what the grant rests on and keeps a session scope; False refuses the call.
        self.deny_commit: Callable[[], bool] | None = None
        #: The teardown rung that refused the call (:meth:`Refusal.teardown`), for the
        #: reason on the wire's reject; "" while the run goes on.
        self.ended_by = ""

    @property
    def request_id(self) -> Any:
        return self.event.request_id

    @property
    def shown(self) -> Any:
        """The event as a card and the records name it: a codex read that a rule refused, as
        the command it states (``AcpEvent.judge_as_stated_command``). What decides about the
        call reads :attr:`event`."""
        stated = getattr(self.event, "stated_input", "")
        if not (self.denied and isinstance(stated, str) and stated):
            return self.event
        event = replace(self.event)
        event.judge_as_stated_command()
        return event

    @cached_property
    def low_fidelity(self) -> bool:
        """A backend-child request whose security context is absent."""
        return bool(self.event.child_low_fidelity)

    @cached_property
    def grant_eligible(self) -> bool:
        """An unconditional grant may honour it: full fidelity, or a verified identity."""
        return bool(self.event.child_unconditional_grant_eligible)


# ── Ports ────────────────────────────────────────────────────────────────────


class Wire(Protocol):
    """Where the request is answered."""

    async def allow(self, ask: Ask, stopping: Callable[[], bool] | None = None) -> bool:
        """Approve; False when the transport floor turned the approval into a rejection.

        *stopping* is read again after each of the transport's own awaits, the
        last time right before the approval is written; once it holds, nothing is
        written and ``permission_floor.ApprovalWithdrawn`` is raised.
        """
        ...

    async def refuse(self, ask: Ask, notice: Notice | None) -> None:
        """Reject, steering *notice* first when there is one."""
        ...


class Gate(Protocol):
    """The hook gate: a synchronous verdict."""

    def judge(self, ask: Ask) -> Refusal | Hit | None: ...


class Floor(Protocol):
    """A stage before the gate that can only refuse."""

    async def refuse(self, ask: Ask) -> Refusal | None: ...


class Grant(Protocol):
    """A stage that can only offer to approve."""

    async def offer(self, ask: Ask) -> Hit | None: ...


class Interject(Protocol):
    """A last check before the answer that can only tear the request down."""

    async def refuse(self, ask: Ask) -> Refusal | None: ...


class Responder(Protocol):
    """A person, asked through some surface; *name* is the rung it answers as."""

    name: str

    @property
    def attended(self) -> bool: ...

    async def ask(self, ask: Ask) -> Answer: ...


class Audit(Protocol):
    """Writes the audit rows; raising means a row could not be written."""

    def refused(self, ask: Ask, refusal: Refusal) -> None: ...

    def approved(self, ask: Ask, settled: Settled) -> None: ...

    def declined(self, ask: Ask, refusal: name_grant.Refusal, tier: str) -> None: ...


class Narrator:
    """A surface's own bookkeeping, called at fixed points; the base does nothing.

    :meth:`refusing` runs before a refusal is audited, :meth:`declined` before a
    refused program name is audited, and :meth:`allowed` after the wire answered
    an approval (*sent* is False when the transport floor turned it into a
    rejection) and before it is audited. A narrator may move run state (a
    counter the run's replay gates read, a watchdog stamp), not only log,
    except in :meth:`declined`: that one is the human-facing decline line, so a
    repeated platform-scope refusal skips it after the first call of a session
    while the audit row is still written for every call.
    """

    def refusing(self, ask: Ask, refusal: Refusal) -> None:
        return None

    def declined(self, ask: Ask, refusal: name_grant.Refusal) -> None:
        return None

    def allowed(self, ask: Ask, sent: bool) -> None:
        return None


#: The narrator of a surface with no bookkeeping.
SILENT = Narrator()


class _GateGrant:
    async def offer(self, ask: Ask) -> Hit | None:  # pragma: no cover - settle never calls it
        raise AssertionError("GATE_GRANT is the gate's own hit, placed by settle")


#: The gate's auto-approve's position among :attr:`Policy.grants`; listed exactly once.
GATE_GRANT: Grant = _GateGrant()


class _NoGate:
    def judge(self, ask: Ask) -> None:
        return None


#: The gate of a surface without a hook manager: no verdict and no grant.
NO_GATE: Gate = _NoGate()


@dataclass(frozen=True)
class ChildRule:
    """How a low-fidelity backend-child request is settled when the rule is enforced.

    Such a request carries no recoverable security context, so everything a name
    or content grant would judge is agent-authored. Under an enforced rule it
    walks :attr:`grants` instead of the policy's (a surface may order them
    differently for such a request), a grant on :attr:`Evidence.NONE` stands only
    when the event is eligible for an unconditional grant or the surface's mode is on
    (:attr:`Policy.mode`), one on
    :attr:`Evidence.IDENTITY` stands, and no other grant does; no program name is
    vouched for. The person is asked through :attr:`responder`, with the title
    rewritten by :attr:`annotate` so the prompt says what is missing, and with
    nobody to ask :attr:`unattended` answers.
    """

    enforced: bool = False
    grants: tuple[Grant, ...] = ()
    responder: Responder | None = None
    annotate: Callable[[str], str] | None = None
    unattended: Refusal | None = None

    @classmethod
    def ignore(cls) -> ChildRule:
        return cls()

    @classmethod
    def enforce(
        cls,
        *,
        grants: tuple[Grant, ...],
        unattended: Refusal,
        responder: Responder | None = None,
        annotate: Callable[[str], str] | None = None,
    ) -> ChildRule:
        return cls(True, grants, responder, annotate, unattended)


@dataclass(frozen=True)
class Policy:
    """A surface's permission ladder; the module docstring gives the order."""

    gate: Gate
    audit: Audit
    otherwise: Refusal
    floors: tuple[Floor, ...] = ()
    grants: tuple[Grant, ...] = (GATE_GRANT,)
    interject: Interject | None = None
    responders: tuple[Responder, ...] = ()
    child: ChildRule = field(default_factory=ChildRule.ignore)
    narrator: Narrator = SILENT
    #: Whether the run is being stopped, read live by :func:`settle` and handed
    #: to the wire with each approval; None for a surface with no stop of its own.
    stopping: Callable[[], bool] | None = None
    #: The approval mode of the chat or job this surface follows, read per request:
    #: ``"yolo"``, ``"trust"`` or ``""``. It answers what the mode answers there: a first
    #: AWS use (``person_ask.held_past_trust``), a held Bot limit under YOLO, and a
    #: low-fidelity child's request. None: no such chat.
    mode: Callable[[], str] | None = None
    #: The kinds that chat's person already said yes to for the session
    #: (``dashboard.session_approvals``). None: no such chat.
    session_kinds: Callable[[], frozenset[str]] | None = None
    #: Whether a cloud command that cannot be undone is held for this surface's
    #: attended responder (``security.soft_confirm``): set by a surface a person
    #: drives, such as a sub-agent of a dashboard chat. Never under YOLO.
    soft_confirm: bool = False
    #: Whether the live YOLO of the chat this surface follows reaches the call, read
    #: per request; it lifts the soft-confirm hold as YOLO does. None: no such chat.
    chat_yolo: Callable[[], bool] | None = None
    #: The keys of the unlocked deny rule a gate refusal names that a live YOLO
    #: reaching this surface's chat waives, or none (:func:`_deny_rule_pass`).
    #: None for a surface whose deny refusals never follow a chat's mode.
    deny_pass: Callable[[Ask, Refusal], Awaitable[frozenset[str]]] | None = None
    #: The deny-rule keys the chat this surface follows allows for this session,
    #: waived from the gate's first judgement on, as that chat's own calls are;
    #: None for a surface with no such chat.
    session_waivers: Callable[[Ask], Awaitable[frozenset[str]]] | None = None
    #: The run's open cards: a person asked for this surface is waited for a short while,
    #: then the turn goes on (:class:`kiro_crew.late_approvals.LateApprovals`). None for a
    #: surface that waits each card out.
    late: LateApprovals | None = None

    def __post_init__(self) -> None:
        if sum(grant is GATE_GRANT for grant in self.grants) != 1:
            raise ValueError("GATE_GRANT must appear exactly once in Policy.grants")
        if sum(grant is GATE_GRANT for grant in self.child.grants) > 1:
            raise ValueError("GATE_GRANT may appear at most once in ChildRule.grants")
        if self.child.enforced and self.child.unattended is None:
            raise ValueError("an enforced child rule needs its unattended refusal")


# ── The ladder ───────────────────────────────────────────────────────────────


def _gate_unjudged(waited: float) -> Refusal:
    """The gate's answer for a call no tool-gate worker ran: a hook-deny refusal."""
    return Refusal.host("hook_deny", TOOL_GATE_BUSY_REASON, DENY_CAUSE_POLICY)


#: A person's prompt that closed with nobody answering: the host declined.
_APPROVAL_EXPIRED = Refusal.host(
    "approval_expired", "the approval prompt went unanswered", DENY_CAUSE_APPROVAL_TIMEOUT
)


#: A person's prompt that stays open while the turn goes on (:attr:`Policy.late`).
_APPROVAL_DEFERRED = Refusal.host(
    "approval_deferred", "waiting for approval", DENY_CAUSE_APPROVAL_DEFERRED
)


async def settle(ask: Ask, policy: Policy) -> Settled:
    """Decide, audit and answer *ask* under *policy*; see the module docstring."""
    try:
        settled = await _settle(ask, policy)
    except ApprovalDeferred:
        if _stopping(policy):
            return await bail(ask, policy, "stopped")
        return await _refuse(ask, policy, _APPROVAL_DEFERRED)
    if policy.late is not None and settled.approved:
        policy.late.note_approved(ask.event, getattr(ask.wire, "client", None))
    return settled


async def _settle(ask: Ask, policy: Policy) -> Settled:
    if _stopping(policy):
        return await bail(ask, policy, "stopped")
    for floor in policy.floors:
        refusal = await floor.refuse(ask)
        if refusal is not None:
            return await _refuse(ask, policy, refusal)
    if policy.session_waivers is not None and not ask.low_fidelity:
        ask.deny_waivers = await policy.session_waivers(ask)
    # The gate's path tier waits on the mc-pathres resolver on the calling
    # thread; run it on the tool-gate pool so a slow resolution parks a gate
    # worker, not the event loop. A call no worker ran is refused unjudged. Only an
    # attended responder lets a person answer it; with none, the gate judges a
    # Windows share read as before (``hooks.approver_present``).
    with approver_present(_attended(ask, policy, _low_fidelity(ask, policy))):
        verdict = await run_in_tool_gate_pool(
            policy.gate.judge, ask, on_queue_timeout=_gate_unjudged
        )
    if isinstance(verdict, Refusal):
        return await _deny_rule_pass(ask, policy, verdict) or await _refuse(ask, policy, verdict)
    low = _low_fidelity(ask, policy)
    held: Hit | None = None
    # A moved Bot's limit its worker could not carry exactly (``mate_held_rules``):
    # no grant answers a call it covers; YOLO, an earlier yes to that limit in the chat,
    # or a person can. A call no rule may approve (``person_ask``: an LTS organisation's
    # ``ask`` on a KAS web call, the AWS access tool, a Kiro Agent plan handoff) is held
    # the same way, and the followed chat's mode answers the last two.
    from kiro_crew import person_ask

    mode = _mode_of(policy)
    phrases = await person_ask.held_phrases(
        ask.event, soft_confirm=_soft_asks(ask, policy, low), allowed=_allowed_services(policy)
    )
    if mode:
        phrases = person_ask.held_past_trust(phrases)
    person_ask.answered_by_mode(ask.event, mode)
    if policy.late is not None and not mode:
        if policy.late.flagged_card_waits(ask.event, getattr(ask.wire, "client", None)):
            raise ApprovalDeferred
    bot_held = await _limits_on(ask, policy, mode) + phrases
    if not _soft_asks(ask, policy, low):
        # A cloud command that cannot be undone that this surface does not hold
        # (unattended, not opted in, or under YOLO) runs as before and leaves an
        # audit row (``security.soft_confirm``), once per call.
        from kiro_crew.security import soft_confirm

        await soft_confirm.audit_unattended(
            ask.event, session_key=ask.session_key, agent=ask.agent, surface="unattended"
        )
    for grant in () if bot_held else (policy.child.grants if low else policy.grants):
        hit = verdict if grant is GATE_GRANT else await grant.offer(ask)
        if hit is not None and await _admitted(ask, policy, hit, low):
            held = hit
            break
    if policy.interject is not None:
        teardown = await policy.interject.refuse(ask)
        if teardown is not None:
            return await _refuse(ask, policy, teardown)
    if held is not None:
        return await _allow(ask, policy, held.reason, "auto_approved", "rule")
    responder = policy.child.responder if low else _first_attended(policy.responders)
    if responder is not None and responder.attended:
        return await _ask_person(ask, policy, responder, bot_held)
    if low:
        assert policy.child.unattended is not None  # Policy.__post_init__
        return await _refuse(ask, policy, policy.child.unattended)
    return await _refuse(ask, policy, policy.otherwise)


async def _ask_person(ask: Ask, policy: Policy, responder: Responder, held: list[str]) -> Settled:
    """Settle *ask* by *responder*'s answer, telling it the limits the call is *held* under."""
    from contextlib import nullcontext

    from kiro_crew import mate_held_rules
    from kiro_crew.person_ask import FLAG_HELD_PHRASE

    if _stopping(policy):
        return await bail(ask, policy, "stopped")
    if policy.child.annotate is not None and _low_fidelity(ask, policy):
        ask.event.title = policy.child.annotate(ask.event.title)
    # The responder is asked as a person's: an approver that would answer on its own
    # (``turn_approvals._interactive_approval``) reads the held marks.
    with mate_held_rules.held_call(held) if held else nullcontext():
        answer = await _ask_late(
            ask,
            policy,
            # The flag is on the card itself (``LateApprovals.ask``): a yes there also
            # answers the same call unflagged.
            asked_for("card", *sorted(one for one in held if one != FLAG_HELD_PHRASE)),
            lambda: responder.ask(ask),
            lambda said: said.approved and not said.by_host,
        )
    if answer.approved:
        return await _allow(ask, policy, responder.name, "approved", "person")
    if answer.expired or answer.cause == DENY_CAUSE_APPROVAL_TIMEOUT:
        return await _refuse(ask, policy, _APPROVAL_EXPIRED)
    if answer.by_host:
        # Nobody said no, so the row is not the one of a person's answer.
        cause = answer.cause or DENY_CAUSE_SURFACE_POLICY
        refusal = Refusal.host("host_declined", host_decline_why(cause), cause, {"cause": cause})
        return await _refuse(ask, policy, refusal)
    return await _refuse(ask, policy, Refusal.person(responder.name))


def asked_for(*parts: str) -> str:
    """What a card asks for beside its call, as a fixed-size key no other *parts* share."""
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


async def _ask_late(
    ask: Ask,
    policy: Policy,
    kind: str,
    start: Callable[[], Awaitable[_T]],
    persons_yes: Callable[[_T], bool],
) -> _T:
    """*start*'s answer, by way of the run's open cards when it keeps any."""
    if policy.late is None or ask.low_fidelity:
        return await start()
    from kiro_crew.person_ask import flagged

    client = getattr(ask.wire, "client", None)
    said = bool(flagged(ask.event))
    return await policy.late.ask(ask.event, client, kind, start, persons_yes, said)


@dataclass(frozen=True)
class _RulePass:
    """What :attr:`Policy.deny_pass` answered, with the marks it left on the call. It can
    be kept for an hour, so it does not hold the call itself."""

    keys: frozenset[str]
    by_person: bool
    expired: bool
    scope: str
    kinds: frozenset[str]
    commit: Callable[[], bool] | None

    def __bool__(self) -> bool:
        return bool(self.keys)


async def _pass_rule(ask: Ask, policy: Policy, refusal: Refusal) -> frozenset[str]:
    """The keys :attr:`Policy.deny_pass` waives for *refusal*, marking *ask* with who said so."""
    deny_pass = policy.deny_pass
    assert deny_pass is not None  # _deny_rule_pass

    own: list[_RulePass] = []

    async def _asked() -> _RulePass:
        others = set(ask.deny_answered_by)
        with approval_expiry_watch() as causes:
            keys = await deny_pass(ask, refusal)
        by_person = ask.deny_waived_by_person and ask.deny_answered_by == others
        own.append(
            _RulePass(
                keys,
                by_person,
                not keys and DENY_CAUSE_APPROVAL_TIMEOUT in causes,
                ask.deny_waiver_scope,
                ask.deny_kinds,
                ask.deny_commit,
            )
        )
        return own[0]

    tier = str(refusal.meta.get("rule_id", "") or "")
    kind = asked_for("rule", tier, refusal.reason)
    said = await _ask_late(ask, policy, kind, _asked, lambda one: bool(one) and one.by_person)
    if not own:
        from kiro_crew.dashboard.child_deny_override import offered_key

        if await asyncio.to_thread(offered_key, tier, refusal.reason) is None:
            return frozenset()  # the owner or a policy has since barred the override
        # A yes kept from the same call made earlier: this one is marked as that was.
        ask.deny_waived_by_person = True
        ask.deny_waiver_scope = said.scope
        ask.deny_kinds |= said.kinds
        ask.deny_commit = said.commit
    return said.keys


async def _deny_rule_pass(ask: Ask, policy: Policy, refusal: Refusal) -> Settled | None:
    """Allow *ask* once past the unlocked deny rule *refusal* names: under a live
    YOLO, for a kind allowed earlier in the chat's session, or on a person's override
    card (``Ask.deny_waived_by_person``).

    ``None`` when the pass does not apply: no :attr:`Policy.deny_pass`, a refusal
    that is not the gate's, no key it waives, or a call only a person may approve: an
    organisation's web ``ask``, or a held Bot limit the mode leaves where nobody can
    answer. With a person there the limit is asked too: on the rule's own card under
    Trust (``Ask.deny_limits``), else on a card of its own. A plan approval
    held for nothing else gets the pass any other call gets
    (``person_ask.held_past_trust``): a live YOLO passes it, and otherwise the owner's
    deny-rule override prompt asks. The gate judges the call again with only those keys
    waived, so any other rule still refuses and each waiver writes its
    ``deny_exception`` audit event, and the wire's approval carries the same keys to the
    transport floor. A further rule the command breaks is asked of the same pass: YOLO
    passes each it may, a person's yes covers another rule of its kind, and a rule that
    needs its own yes gets its own card. A pass no person answered leaves a cloud command
    that cannot be undone to the surface's responder, as the rest of the ladder does.
    """
    if policy.deny_pass is None or refusal.rung != "hook_deny" or ask.low_fidelity:
        return None
    from kiro_crew import person_ask

    limits = await _limits_on(ask, policy, _mode_of(policy))
    responder = _first_attended(policy.responders)
    if limits and responder is None:
        return None
    if person_ask.held_past_trust(await person_ask.held_phrases(ask.event, soft_confirm=False)):
        return None
    ask.deny_limits = tuple(limits)
    again: Refusal | Hit | None = refusal
    while isinstance(again, Refusal):
        overridable = again.rung == "hook_deny"
        keys = await _pass_rule(ask, policy, again) if overridable else frozenset()
        if not keys - ask.deny_waivers:
            # The first refusal is the caller's to settle; a later one is settled here.
            return None if again is refusal else await _refuse(ask, policy, again)
        # Added to the session overrides the first judgement already carried.
        ask.deny_pass_keys = ask.deny_pass_keys | keys
        ask.deny_waivers = ask.deny_waivers | keys
        again = await run_in_tool_gate_pool(policy.gate.judge, ask, on_queue_timeout=_gate_unjudged)
    if ask.deny_commit is not None and not ask.deny_commit():
        return await _refuse(ask, policy, refusal)
    from kiro_crew.dashboard.session_approvals import limit_kind
    from kiro_crew.security import soft_confirm

    # What no yes to the rule covered: a Bot limit its card did not name, or, when an
    # earlier yes to the rule's kind answered, this cloud service.
    left = [limit for limit in limits if limit_kind(limit) not in ask.deny_kinds]
    soft = responder is not None and _soft_asks(ask, policy, False)
    if soft and not ask.deny_waived_by_person:
        if await soft_confirm.held(ask.event, _allowed_services(policy)):
            left.append(soft_confirm.HELD_PHRASE)
    if left and responder is not None:
        return await _ask_person(ask, policy, responder, left)
    if ask.deny_waived_by_person:
        return await _allow(ask, policy, "deny_override", "approved", "person")
    if not soft:
        # No soft-confirm row holds the call here, so it leaves its audit row, as the
        # rest of the ladder writes for one (``settle``).
        await soft_confirm.audit_unattended(
            ask.event, session_key=ask.session_key, agent=ask.agent, surface="unattended"
        )
    return await _allow(ask, policy, "deny_override", "auto_approved", "rule")


async def bail(ask: Ask, policy: Policy, why: BailReason) -> Settled:
    """Answer *ask* for a run that abandons it: at a limit, or because the run is
    being stopped (*why* names which).

    Audited and rejected with no notice: the run's turn ends here, so there is no
    continuing turn for one to correct.
    """
    return await _refuse(ask, policy, Refusal.teardown(why))


def _mode_of(policy: Policy) -> str:
    """The mode of the chat or job *policy* follows now (:attr:`Policy.mode`), else ``""``."""
    return policy.mode() if policy.mode is not None else ""


def _kept_kinds(policy: Policy) -> frozenset[str]:
    """What the owner already said yes to in the followed chat's session
    (:attr:`Policy.session_kinds`): nothing while no mode answers."""
    if policy.session_kinds is None or not _mode_of(policy):
        return frozenset()
    return policy.session_kinds()


def _allowed_services(policy: Policy) -> frozenset[str]:
    """The cloud services among :func:`_kept_kinds`."""
    kinds = _kept_kinds(policy)
    return frozenset(k.partition(":")[2] for k in kinds if k.startswith("cloud:"))


async def _limits_on(ask: Ask, policy: Policy, mode: str) -> list[str]:
    """The held Bot limits on *ask* that neither YOLO nor an earlier yes answers."""
    from kiro_crew import mate_held_rules, person_ask
    from kiro_crew.dashboard.session_approvals import limit_kind

    limits = person_ask.held_past_trust(mate_held_rules.current_held()) or await asyncio.to_thread(
        mate_held_rules.held_for, ask.event, session_key=ask.session_key, agent=ask.agent
    )
    if mode == "yolo":
        return mate_held_rules.past_yolo(limits)
    kinds = _kept_kinds(policy)
    return [limit for limit in limits if limit_kind(limit) not in kinds]


def _soft_asks(ask: Ask, policy: Policy, low: bool) -> bool:
    """Whether a soft-confirm row holds *ask*: the surface opted in, a person is attached, no YOLO."""
    if not policy.soft_confirm or not _attended(ask, policy, low):
        return False
    from kiro_crew.safety_override import safety_override

    if safety_override().is_active():
        return False
    return not (policy.chat_yolo is not None and policy.chat_yolo())


def _attended(ask: Ask, policy: Policy, low: bool) -> bool:
    """Whether a responder that can ask a person is attached for *ask*."""
    responder = policy.child.responder if low else _first_attended(policy.responders)
    return responder is not None and responder.attended


def _low_fidelity(ask: Ask, policy: Policy) -> bool:
    return policy.child.enforced and ask.low_fidelity


def _stopping(policy: Policy) -> bool:
    return policy.stopping is not None and policy.stopping()


def _first_attended(responders: tuple[Responder, ...]) -> Responder | None:
    return next((responder for responder in responders if responder.attended), None)


async def _admitted(ask: Ask, policy: Policy, hit: Hit, low: bool) -> bool:
    """Whether *hit* may stand: the child rule, else the program-name check."""
    if low:
        if hit.evidence is Evidence.NONE:
            # A chat's or job's Trust or YOLO reads nothing of the request, so it answers
            # one that brought neither its arguments nor a verified identity too.
            return ask.grant_eligible or bool(_mode_of(policy))
        return hit.evidence is Evidence.IDENTITY
    if not hit.vouch:
        return True
    refused = await name_grant.refusal_for_event(ask.event)
    if refused is None:
        return True
    # The narration is the human-facing log line, so a platform-scope refusal
    # (one constant text per session) is narrated once per session, as every
    # other surface does. The audit row below is a security decision and is
    # written for every call.
    if name_grant.should_log_decline(ask.session_key, refused):
        policy.narrator.declined(ask, refused)
    policy.audit.declined(ask, refused, hit.reason)
    return False


_OUTCOME_OF: Mapping[str, Outcome] = MappingProxyType(
    {"host": "refused", "person": "rejected", "teardown": "bailed"}
)


async def _refuse(ask: Ask, policy: Policy, refusal: Refusal) -> Settled:
    policy.narrator.refusing(ask, refusal)
    policy.audit.refused(ask, refusal)
    notice = Notice(refusal.cause, refusal.reason) if refusal.cause is not None else None
    if refusal.by == "teardown":
        ask.ended_by = refusal.rung
    await ask.wire.refuse(ask, notice)
    return Settled(
        _OUTCOME_OF[refusal.by],
        refusal.rung,
        refusal.by,
        refusal.cause,
        refusal.reason,
        refusal.meta,
    )


async def _allow(
    ask: Ask,
    policy: Policy,
    rung: str,
    outcome: Literal["approved", "auto_approved"],
    by: Literal["rule", "person"],
) -> Settled:
    # The commit point of every approval (a grant, the gate's hit, a person's
    # yes): the stop is read here with no await before the wire, and the wire
    # reads it again after each of its own awaits, the last time right before
    # the approval is written. A stop that landed in any await of the ladder,
    # its caller or the transport bails the request.
    if _stopping(policy):
        return await bail(ask, policy, "stopped")
    try:
        sent = await ask.wire.allow(ask, policy.stopping)
    except ApprovalWithdrawn:
        return await bail(ask, policy, "stopped")
    policy.narrator.allowed(ask, sent)
    if not sent:
        # The transport's batch write guard (``acp.batch_guard``) answers a refusal
        # with ``False`` as the floor does, and has already written its own audit
        # row; it is settled as a host refusal with its cause, which the run's
        # recovery path reads, and no floor_refused approval row is written.
        take = getattr(ask.wire, "batch_refusal", None)
        reason = take(ask) if take is not None else None
        if reason:
            # The guard's cause rides its audit labels; read through the SDK, the
            # one way application code reaches the ACP layer.
            from kiro_crew import agent_sdk

            _outcome, labels = agent_sdk.batch_guard_refusal_outcome(reason)
            cause = (labels or {}).get("cause") or DENY_CAUSE_BATCH_READ_WRITE
            return Settled("refused", rung, "host", cause, reason)
    settled = Settled(outcome if sent else "floor_refused", rung, by)
    policy.audit.approved(ask, settled)
    return settled


# ── Adapters ─────────────────────────────────────────────────────────────────


class AcpWire:
    """An ACP client's permission channel: ``approve_tool`` / ``reject_tool``.

    A notice is steered through ``llm_helpers._steer_host_deny`` before the
    reject, while the request is unanswered and the turn provably in flight. That
    helper is best effort (a failed or slow steer is swallowed and the reject
    still runs) and, when cancelled mid-steer, schedules the reject itself before
    re-raising.
    """

    def __init__(self, client: Any) -> None:
        self.client = client

    async def allow(self, ask: Ask, stopping: Callable[[], bool] | None = None) -> bool:
        # The keyword reaches only a provider whose TYPE declares it takes it.
        withdrawal: dict[str, Callable[[], bool]] = {}
        if stopping is not None and getattr(type(self.client), "approval_withdrawable", False):
            withdrawal["withdraw_if"] = stopping
        waivers: dict[str, frozenset[str]] = (
            {"deny_waivers": ask.deny_waivers} if ask.deny_waivers else {}
        )
        sent = await self.client.approve_tool(ask.request_id, **withdrawal, **waivers)
        return sent is not False

    def batch_refusal(self, ask: Ask) -> str | None:
        """The batch write guard's reason for the approval it just refused, if any.

        Asked of the client itself (``take_batch_refusal``), so a provider that
        wraps the transport hands the question to the transport holding the
        reason; a client without the method has nothing to say."""
        from kiro_crew import agent_sdk

        return agent_sdk.take_batch_guard_refusal(self.client, ask.request_id)

    async def refuse(self, ask: Ask, notice: Notice | None) -> None:
        reject_kwargs: dict[str, str] = {}
        if notice is not None:
            if not ask.deny_card_rejected:
                reject_kwargs = host_reject_kwargs(ask.event, notice.reason, cause=notice.cause)
            await _steer_host_deny(
                self.client,
                ask.event,
                notice.reason,
                cause=notice.cause,
                reason_sent=bool(reject_kwargs),
            )
        elif ask.ended_by:
            # No turn goes on to read a notice, but a continued session reads this result.
            reject_kwargs = host_reject_kwargs(
                ask.event,
                f"the run was ending: {ask.ended_by.replace('_', ' ')}",
                cause=DENY_CAUSE_TURN_ENDED,
            )
        await self.client.reject_tool(ask.request_id, **reject_kwargs)


class HookGate:
    """The hook gate's verdict, from the surface's own ``on_tool_call`` consult.

    *consult* is the surface's call of ``HookManager.on_tool_call`` for an event
    (each surface attributes the caller its own way). A deny refuses under the
    policy cause with the hook's own reason; an auto-approve becomes the gate's
    hit, whose evidence is the hook's own account of what it matched: the
    identity-keyed grant only where ``identity_grant_covers_child`` says the
    request's own identity is verified.

    *consult* stays in each surface's own module: it is that surface's attribution
    of the caller, and ``test_hooks``' extraction scan and
    ``test_app_spawn_capability`` read it there.
    """

    def __init__(self, consult: Callable[[Any], Any]) -> None:
        self._consult = consult

    def judge(self, ask: Ask) -> Refusal | Hit | None:
        # The keys a YOLO pass waived, passed only when there are any, so every
        # other surface's consult is called exactly as before.
        waivers = {"deny_waivers": ask.deny_waivers} if ask.deny_waivers else {}
        result = self._consult(ask.event, **waivers)
        if result.action == TOOL_DENY:
            ask.denied = True
            meta = {"rule_id": result.tier} if result.tier else EMPTY
            return Refusal.host("hook_deny", result.reason or "", DENY_CAUSE_POLICY, meta)
        if result.action != TOOL_AUTO_APPROVE:
            return None
        if identity_grant_covers_child(result, ask.event):
            evidence = Evidence.IDENTITY
        elif result.read_only:
            evidence = Evidence.CLASSIFIER
        else:
            evidence = Evidence.NAME
        return Hit("hook_auto_approve", evidence, vouch=True)


class SpecHooks:
    """The PreToolUse hooks as a floor: the Hooks page's on every turn, with the
    agent spec's own on a turn whose backend never runs them (``spec.gated``).

    A delivered deny, or a gate with no verdict (hooks that cannot be read),
    refuses under the policy cause with the gate's own reason. *pre_tool* is
    ``hooks.permission_pre_tool_block``; *store* is read per request; *identity*
    is the caller attribution the surface gives the hook payload. The spec hooks
    also get the ACP session id of the request's wire client, when it has one.
    """

    def __init__(
        self,
        spec: Any,
        *,
        store: Callable[[], Any],
        pre_tool: Callable[..., Awaitable[str | None]],
        **identity: Any,
    ) -> None:
        self._spec = spec
        self._store = store
        self._pre_tool = pre_tool
        self._identity = identity

    async def refuse(self, ask: Ask) -> Refusal | None:
        reason: str | None
        if self._spec.unreadable:
            reason = self._spec.unreadable_reason or SPEC_HOOKS_UNREADABLE
        else:
            event = ask.event
            sid = getattr(getattr(ask.wire, "client", None), "session_id", "")
            reason = await self._pre_tool(
                self._store(),
                self._spec.hooks,
                self._spec.cwd,
                event.title,
                event.tool_input,
                tool_identity=event.tool_name,
                mcp_server=event.mcp_server_name,
                harness_tool_id=event.harness_tool_id,
                acp_session_id=sid if self._spec.hooks and isinstance(sid, str) and sid else None,
                raw_tool_params=getattr(event, "raw_tool_params", None),
                **self._identity,
            )
        if reason is None:
            return None
        return Refusal.host("spec_hook", reason, DENY_CAUSE_POLICY)


class ParentPolicyAuto:
    """``parent_policy=auto``: a grant read at run start, re-checked per request.

    It is withheld from any request *revoked* (asked per request) answers true for.
    A ``permission_mode`` deny of ``trust`` that lands while the run is going ends
    it, unless a session-wide YOLO grant, or the parent *session*'s own YOLO, is
    live (``stored_auto_permitted``).
    *trust_gated* is False when the operator's ``auto_approve_subagent_tools``
    setting is on: that grant is not a Trust and the mode policy does not reach it.
    """

    def __init__(
        self,
        parent_policy: str,
        revoked: Callable[[], bool] | None = None,
        *,
        trust_gated: bool = True,
        session: str = "",
        chat_yolo: Callable[[], bool] | None = None,
        chat_yolo_only: Callable[[], bool] | None = None,
    ) -> None:
        self._on = parent_policy == "auto"
        self._revoked = revoked
        self._trust_gated = trust_gated
        self._session = session
        self._chat_yolo = chat_yolo
        self._chat_yolo_only = chat_yolo_only

    async def offer(self, ask: Ask) -> Hit | None:
        if not self._on:
            # No inherited "auto" (the run started before the chat's own YOLO was
            # on): the chat's live YOLO, asked per request, still reaches it.
            if self._chat_yolo is not None and self._chat_yolo():
                return Hit("parent_policy_auto", Evidence.NONE)
            return None
        if self._revoked is not None and self._revoked():
            return None
        if not self._trust_gated:
            return Hit("parent_policy_auto", Evidence.NONE)
        from kiro_crew.dashboard import chat_yolo

        if chat_yolo.ended_unsynced(self._session or ""):
            # The parent chat's own YOLO, which wrote the inherited "auto", just ended.
            return None
        if (
            self._chat_yolo_only is not None
            and self._chat_yolo_only()
            and not (self._chat_yolo is not None and self._chat_yolo())
        ):
            # The inherited "auto" rests on the chat's own YOLO alone, which never
            # reaches a run a channel's, a teammate's or a cron's turn started.
            return None
        from kiro_crew.approval_mode_policy import stored_auto_permitted

        permitted = stored_auto_permitted(self._session)
        return Hit("parent_policy_auto", Evidence.NONE) if permitted else None


class ApproveForMe:
    """Kiro Agent's own verdict that it would run the call, where *allows* says the chat's
    approve-for-me reaches the run (asked per request).

    The verdict judges the call's content, so it is no grant for a request whose content
    cannot be read: never list it in :attr:`ChildRule.grants`.
    """

    def __init__(self, allows: Callable[[Any], Awaitable[bool]]) -> None:
        self._allows = allows

    async def offer(self, ask: Ask) -> Hit | None:
        if not getattr(ask.event, "kas_auto_approval", "") or not await self._allows(ask.event):
            return None
        return Hit("approve_for_me", Evidence.CLASSIFIER)


class ContextOverflow:
    """Tears the request down once the session's context passes *threshold* percent."""

    def __init__(self, client: Any, *, threshold: float) -> None:
        self._client = client
        self._threshold = threshold

    async def refuse(self, ask: Ask) -> Refusal | None:
        pct = self._client.context_usage_pct()
        if pct >= self._threshold:
            return Refusal.teardown("context_overflow", {"pct": pct})
        return None


class ApprovalWatch(Protocol):
    """Observes a person being asked: :meth:`opened` before the wait, :meth:`closed` after.

    *by* is ``""`` when a person answered and ``"host"`` when the wait ended with
    no answer (the approver raised, the wait was cancelled, or its prompt's
    window closed unanswered) or the approver answered alone (it returned a
    :class:`HostSpawnDecision`). *cause* is the host's reason code
    (``approval_timeout`` for a closed window), ``""`` when it has none.
    """

    def opened(self, ask: Ask) -> object: ...

    def closed(self, token: object, decision: str, by: str, cause: str) -> None: ...


class CallbackResponder:
    """A person, asked through a host callback.

    *approver* is looked up once per request, before the watch opens, and gives
    the callable to await with the event; the truthiness of what it returns is
    the decision, and a :class:`HostSpawnDecision` is one the host made with
    nobody asked. *attended* says whether anyone is attached. When the callable
    raises, *on_error* (when given) is called and the request is refused as one
    nobody could be asked about; without it the exception propagates, as a
    cancellation does, and the request is left to the caller's teardown.
    """

    def __init__(
        self,
        approver: Callable[[], Callable[[Any], Awaitable[object]]],
        *,
        attended: Callable[[], bool],
        name: str,
        watch: ApprovalWatch | None = None,
        on_error: Callable[[], None] | None = None,
    ) -> None:
        self._approver = approver
        self._attended = attended
        self.name = name
        self._watch = watch
        self._on_error = on_error

    @property
    def attended(self) -> bool:
        return self._attended()

    async def ask(self, ask: Ask) -> Answer:
        approve = self._approver()
        token = self._watch.opened(ask) if self._watch is not None else None
        decision, by, cause = "rejected", "host", ""
        try:
            try:
                with approval_expiry_watch() as causes:
                    answer = await approve(ask.event)
            except Exception:
                if self._on_error is None:
                    raise
                self._on_error()
                cause = DENY_CAUSE_APPROVAL_UNDELIVERABLE
                return Answer(approved=False, by_host=True, cause=cause)
            approved = bool(answer)
            if not approved and DENY_CAUSE_APPROVAL_TIMEOUT in causes:
                cause = DENY_CAUSE_APPROVAL_TIMEOUT
                return Answer(approved=False, expired=True, by_host=True)
            decision = "approved" if approved else "rejected"
            if isinstance(answer, HostSpawnDecision):
                cause = answer.cause
            elif approved or not causes:
                by = ""
            else:
                cause = causes[0]
            return Answer(approved=approved, by_host=by == "host", cause="" if approved else cause)
        finally:
            if self._watch is not None:
                self._watch.closed(token, decision, by, cause)


class RowCodec(Protocol):
    """A surface's SEL vocabulary: the keyword arguments of each row it writes."""

    @property
    def source(self) -> str: ...

    def refusal(self, ask: Ask, refusal: Refusal) -> dict[str, Any]: ...

    def approval(self, ask: Ask, settled: Settled) -> dict[str, Any]: ...

    def decline(self, ask: Ask) -> dict[str, Any]: ...


@dataclass(frozen=True)
class SelAudit:
    """The production :class:`Audit`: rows through the surface's own ``sel`` binding.

    *on_refusal_failure* has no default, so each surface states its rule for a
    refusal row that cannot be written: ``"answer"`` logs the failure on *log*
    and still answers the wire, ``"withhold"`` raises before the wire. An
    approval row is written after the wire answered, and a failure to write it
    raises. *sel* is the surface's own binding, so that surface's audit seam
    observes every row, the program-name declines included.
    """

    rows: RowCodec
    on_refusal_failure: Literal["answer", "withhold"]
    sel: Callable[[], Any]
    log: logging.Logger

    def refused(self, ask: Ask, refusal: Refusal) -> None:
        try:
            self.sel().log_tool_invocation(**self.rows.refusal(ask, refusal))
        except Exception:
            if self.on_refusal_failure == "withhold":
                raise
            self.log.exception(
                "SEL audit of "
                + self.rows.source
                + " tool rejection failed; steering and rejecting anyway so the request "
                "is still answered"
            )

    def approved(self, ask: Ask, settled: Settled) -> None:
        self.sel().log_tool_invocation(**self.rows.approval(ask, settled))

    def declined(self, ask: Ask, refusal: name_grant.Refusal, tier: str) -> None:
        name_grant.log_decline(
            source=self.rows.source,
            session_key=ask.session_key,
            event=ask.event,
            refusal=refusal,
            tier=tier,
            sel_factory=self.sel,
            **self.rows.decline(ask),
        )


# ── Row codecs ───────────────────────────────────────────────────────────────

#: The subagent's refusal rows by rung: (``error``, ``metadata.reason``). A row
#: with an error is a ``denied`` outcome, one without a ``rejected`` one.
_SUBAGENT_REFUSALS: Mapping[str, tuple[str, str]] = MappingProxyType(
    {
        "spec_hook": ("hook_deny", "spec_hook"),
        "hook_deny": ("hook_deny", ""),
        "child_unattended": ("child_origin_no_command_context", ""),
        "child": ("child_interactive_rejected", ""),
        "factory": ("", "factory_rejected"),
        "callback": ("", ""),
        "approval_expired": ("", "approval_expired"),
        "host_declined": ("", "host_declined"),
        "approval_deferred": ("", "approval_deferred"),
        "headless": ("", "no_policy_deny_default"),
        "turn_limit": ("turn_limit", ""),
        "credit_limit": ("credit_limit", ""),
        "child_escalation_limit": ("child_escalation_limit", ""),
        "stopped": ("stopped", ""),
    }
)

#: The subagent's approval rows by rung: ``metadata.reason``, if any. A row with
#: a reason is an ``auto_approved`` outcome, one without an ``approved`` one.
_SUBAGENT_APPROVALS: Mapping[str, str] = MappingProxyType(
    {
        "parent_policy_auto": "parent_policy_auto",
        "hook_auto_approve": "hook_auto_approve",
        "approve_for_me": "approve_for_me",
        # The pass of an unlocked deny rule (``_deny_rule_pass``).
        "deny_override": "deny_override",
        "child": "child_interactive_approved",
        "factory": "",
        "callback": "",
    }
)


@dataclass(frozen=True)
class SubagentRows:
    """The subagent surface's SEL rows (``source="subagent"``).

    A grant that stood for a low-fidelity child is recorded with ``child_args_unverified``
    and the verified identity it rested on, or ``unverified_child`` where a mode answered
    a request that brought none. The gate's grant there is the identity-keyed one,
    ``hook_identity_auto_approve``.
    """

    subagent_id: str
    source: ClassVar[str] = "subagent"

    def error(self, refusal: Refusal) -> str:
        return _SUBAGENT_REFUSALS[refusal.rung][0]

    def refusal(self, ask: Ask, refusal: Refusal) -> dict[str, Any]:
        error, reason = _SUBAGENT_REFUSALS[refusal.rung]
        meta = {"reason": reason, **refusal.meta} if reason else dict(refusal.meta)
        return {
            "session_key": ask.session_key,
            "source": self.source,
            "tool_name": ask.shown.title,
            "tool_kind": ask.shown.tool_kind,
            "outcome": "denied" if error else "rejected",
            "request_id": ask.request_id,
            "error": error,
            "metadata": {"subagent_id": self.subagent_id, **meta} if meta else None,
        }

    def approval(self, ask: Ask, settled: Settled) -> dict[str, Any]:
        child_grant = settled.by == "rule" and ask.low_fidelity
        reason = _SUBAGENT_APPROVALS[settled.rung]
        if child_grant and reason == "hook_auto_approve":
            reason = "hook_identity_auto_approve"
        metadata: dict[str, object] = {"subagent_id": self.subagent_id}
        if reason:
            metadata["reason"] = reason
        if settled.rung == "deny_override":
            # The fields the chat's own card records: ``answered_by`` only for a pass no
            # person clicked (``grant_override``), none for the owner's click.
            metadata.update(scope=ask.deny_waiver_scope, rule=" ".join(sorted(ask.deny_pass_keys)))
            if settled.by != "person":
                metadata["answered_by"] = " ".join(sorted(ask.deny_answered_by))
        if settled.rung == "approve_for_me":
            # As the chat's own row says it: whose verdict, and that Crew's gate ran first.
            metadata.update(by=ask.event.kas_auto_approval, decided_by="kas", crew_gate="ran")
        if child_grant:
            event = ask.event
            if ask.grant_eligible:
                metadata["child_mcp_identity"] = f"{event.mcp_server_name}/{event.tool_name}"
            else:
                metadata["unverified_child"] = "1"
            metadata["child_args_unverified"] = True
        if settled.outcome == "floor_refused":
            outcome = OUTCOME_REJECTED_TRANSPORT_FLOOR
        elif settled.rung == "deny_override" and settled.by == "person":
            outcome = "approved"
        else:
            outcome = "auto_approved" if reason else "approved"
        return {
            "session_key": ask.session_key,
            "source": self.source,
            "tool_name": ask.shown.title,
            "tool_kind": ask.shown.tool_kind,
            "outcome": outcome,
            "request_id": ask.request_id,
            "metadata": metadata,
        }

    def decline(self, ask: Ask) -> dict[str, Any]:
        return {"metadata": {"subagent_id": self.subagent_id}}


#: The task runner's refusal rows by rung: (``outcome``, ``error``, ``metadata.reason``).
_TASKRUNNER_REFUSALS: Mapping[str, tuple[str, str, str]] = MappingProxyType(
    {
        "spec_hook": ("rejected", "", "spec_hook_deny"),
        "hook_deny": ("denied", "hook_deny", ""),
        "context_overflow": ("rejected", "", "context_overflow"),
        "responder": ("rejected", "", ""),
        "approval_expired": ("rejected", "", "approval_expired"),
        "host_declined": ("rejected", "", "host_declined"),
        "approval_deferred": ("rejected", "", "approval_deferred"),
        "headless": ("rejected", "", "headless_no_authorization"),
    }
)

#: The task runner's approval rows by rung: ``metadata.reason``.
_TASKRUNNER_APPROVALS: Mapping[str, str] = MappingProxyType(
    {
        "hook_auto_approve": "hook_auto_approve",
        "run_auto_approve": "run_auto_approve",
        "responder": "interactive_approved",
    }
)


@dataclass(frozen=True)
class TaskrunnerRows:
    """The task runner's SEL rows (``source="taskrunner"``).

    Every approval is ``approved`` (or the transport floor's rejection) and
    carries the step and the run's launch surface; a refusal carries its error
    and metadata only when it has them. *run* and *task* are read when a row is
    written.
    """

    agent: str
    run: Any
    task: Any
    source: ClassVar[str] = "taskrunner"

    def refusal(self, ask: Ask, refusal: Refusal) -> dict[str, Any]:
        outcome, error, reason = _TASKRUNNER_REFUSALS[refusal.rung]
        row: dict[str, Any] = {
            "session_key": ask.session_key,
            "agent": self.agent,
            "source": self.source,
            "tool_name": ask.shown.title,
            "tool_kind": ask.shown.tool_kind,
            "outcome": outcome,
            "request_id": ask.request_id,
        }
        if error:
            row["error"] = error
        meta = {"reason": reason, **refusal.meta} if reason else dict(refusal.meta)
        if meta:
            row["metadata"] = meta
        return row

    def approval(self, ask: Ask, settled: Settled) -> dict[str, Any]:
        sent = settled.outcome != "floor_refused"
        return {
            "session_key": ask.session_key,
            "agent": self.agent,
            "source": self.source,
            "tool_name": ask.shown.title,
            "tool_kind": ask.shown.tool_kind,
            "outcome": "approved" if sent else OUTCOME_REJECTED_TRANSPORT_FLOOR,
            "request_id": ask.request_id,
            "metadata": {
                "task": self.task.index,
                "task_id": self.run.task_id,
                "reason": _TASKRUNNER_APPROVALS[settled.rung],
                # Trust provenance: which launch surface granted this run.
                "source": self.run.source,
            },
        }

    def decline(self, ask: Ask) -> dict[str, Any]:
        return {"agent": self.agent}
