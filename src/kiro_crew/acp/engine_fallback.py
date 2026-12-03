"""Model fallback the ENGINE performed, reported to Crew after the fact.

kiro-cli can move a turn onto a different model on its own, under both of its
engines: KAS (``kiro-cli acp --agent-engine v3``) when its model fallback is
enabled, and the V2 engine (``kiro-cli acp``). Either way the move happens
inside one ``session/prompt``, so Crew sees an ordinary terminal and learns of
the move only from a notice the engine sends alongside the stream. The two
engines spell that notice differently:

- KAS: a ``session_info_update`` whose ``_meta.kiro`` carries
  ``kind: "model_fallback"`` with ``{from, to?, trigger, scope, reason?,
  agentSubtaskId?}``. ``scope: "session"`` means KAS already pinned the target
  as the session's model; ``turn`` means the next prompt starts on the user's
  model again.
- V2: a ``_kiro.dev/session/update`` whose ``update`` is ``{sessionUpdate:
  "model_fallback", from, to, cause, source, promoted}``. The promotion arrives
  as a second notice with ``promoted: true`` after the answer.

This module owns both wire shapes and nothing else reads them. It turns either
into :class:`ModelFallbackNotice` values, keeps the session's resolved model in
step with what the engine ran (:class:`EngineFallbackTracker`), builds the
one transcript line a turn's walk ends with (:class:`EngineFallbackWalk`), and
cuts a refused model's text from what a turn loop collects (:class:`RefusalHopText`).

A fallback answers only the prompt it happened in. A promotion keeps the
engine on its target, so once that prompt ends Crew puts the session back on
the model it ran before the move (``llm_helpers.restore_engine_promotion``),
and no pick Crew stores ever names the fallback.

The rules follow what kiro-cli's own terminal UI shows for the same notices;
the line says the fallback answered for this turn, because Crew moves the
session back.

Crew's own fallback (``agent.fallback_model`` / ``agent.refusal_fallback_model``)
is unchanged by this module: it still acts on a turn that ENDS in an error or a
refusal. The engine's move is reported, not suppressed or second-guessed.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_MODEL_FALLBACK,
    EVENT_TOOL_CALL,
    STOP_REASON_CANCELLED,
    STOP_REASON_REFUSAL,
    STOP_REASON_STALE_RECOVER,
    STOP_REASON_TIMEOUT,
    AcpEvent,
)
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.wrapper_chain import wrapper_chain

logger = logging.getLogger(__name__)

#: ``_meta.kiro.kind`` of a KAS model-fallback notice.
KAS_KIND_MODEL_FALLBACK = "model_fallback"
#: ``update.sessionUpdate`` of a V2 model-fallback notice.
V2_SESSION_UPDATE_MODEL_FALLBACK = "model_fallback"

Cause = Literal["refused", "unavailable", "unknown"]

#: Which kiro-cli engine sent a notice. Only one rule depends on it: a V2
#: refusal hop drops the refusal it moved off (``_drop_superseded_refusal``),
#: because V2 reports that refusal on metadata before the hop and its own true
#: terminal after. KAS reports its own terminal and needs nothing.
EngineKind = Literal["kas", "v2"]

#: The engine's model-id grammar (kiro-cli ``ModelId``): alphanumerics and
#: ``._:-``, at most 1024 characters. An id is interpolated into a transcript
#: line, so a value outside the grammar rejects the whole notice rather than
#: being stripped -- a stripped value could name a different, valid model.
_MAX_MODEL_ID_LENGTH = 1024
_MODEL_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,1024}")

#: Longest id shown in a transcript line; longer ones are cut with an ellipsis.
_MAX_DISPLAY_ID_LENGTH = 64

#: Longest decline reason kept. KAS's reasons are a closed camelCase set.
_MAX_REASON_LENGTH = 64

_KAS_TRIGGER_CAUSE: dict[str, Cause] = {"refusal": "refused", "availability": "unavailable"}
_V2_CAUSES: frozenset[str] = frozenset({"refused", "unavailable"})


@dataclass(frozen=True)
class ModelFallbackNotice:
    """One engine-reported fallback decision, whichever engine sent it.

    ``to_model`` is ``None`` when the engine found nowhere to go (a reported
    decline). ``promoted`` marks the notice that makes ``to_model`` the session's
    model rather than this turn's detour; it is always a separate notice that
    follows the hop it promotes.
    """

    from_model: str
    to_model: str | None
    cause: Cause
    promoted: bool = False
    #: KAS decline reason (``noServedTarget``, ``chainExhausted``, ...), or "".
    reason: str = ""
    #: V2 target source (``backend`` / ``user``), or "".
    source: str = ""
    #: Which engine sent this (see :data:`EngineKind`). Defaults to V2, the
    #: default kiro-cli engine; :func:`normalize_kas` sets it to ``"kas"``.
    engine: EngineKind = "v2"


def parse_model_id(value: object) -> str | None:
    """A model id read from an untrusted notice, or ``None`` when it is not one.

    Accepted only as one token of the engine's grammar, and only when the
    credential scrub leaves it unchanged: a notice whose id looks like a secret
    is dropped rather than rendered with a redaction marker in it.
    """
    if not isinstance(value, str) or len(value) > _MAX_MODEL_ID_LENGTH:
        return None
    if not _MODEL_ID_RE.fullmatch(value):
        return None
    scrubbed, _ = redact_exfiltration_urls(value)
    scrubbed, _ = redact_credentials(scrubbed)
    return value if scrubbed == value else None


def _bounded_reason(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return value if re.fullmatch(r"[A-Za-z]{1,%d}" % _MAX_REASON_LENGTH, value) else ""


def normalize_kas(kiro: dict[str, Any]) -> list[ModelFallbackNotice]:
    """Read a KAS ``_meta.kiro`` of kind ``model_fallback``.

    Returns no notice for a sub-agent's move (KAS tags it with
    ``agentSubtaskId``; the parent stays on its model and the main transcript
    does not show it) or an unreadable one; the hop alone; or the hop followed
    by its promotion when ``scope`` is ``session``. An unrecognized ``trigger``
    is reported as cause ``unknown`` rather than guessed, and an unrecognized
    ``scope`` keeps the hop without a promotion, since a promotion read wrongly
    would make Crew switch the session's model after the prompt.
    """
    subtask = kiro.get("agentSubtaskId")
    if isinstance(subtask, str) and subtask:
        logger.info("Ignoring sub-agent model_fallback notice (agentSubtaskId=%.64s)", subtask)
        return []
    if subtask is not None and not isinstance(subtask, str):
        logger.warning("model_fallback notice carries a non-string agentSubtaskId")
    from_model = parse_model_id(kiro.get("from"))
    raw_to = kiro.get("to")
    to_model = None if raw_to is None else parse_model_id(raw_to)
    if from_model is None or (raw_to is not None and to_model is None):
        logger.warning("Dropping model_fallback notice with an unreadable model id")
        return []
    trigger = kiro.get("trigger")
    cause: Cause = (
        _KAS_TRIGGER_CAUSE.get(trigger, "unknown") if isinstance(trigger, str) else "unknown"
    )
    if cause == "unknown":
        logger.warning("Unrecognized model_fallback trigger from KAS: %.32r", trigger)
    hop = ModelFallbackNotice(
        from_model=from_model,
        to_model=to_model,
        cause=cause,
        reason=_bounded_reason(kiro.get("reason")),
        engine="kas",
    )
    if to_model is None:
        return [hop]
    scope = kiro.get("scope")
    if scope == "session":
        return [hop, ModelFallbackNotice(from_model, to_model, cause, promoted=True, engine="kas")]
    if scope != "turn":
        logger.warning("Unrecognized model_fallback scope from KAS; not promoting: %.32r", scope)
    return [hop]


def is_v2_model_fallback(params: object) -> bool:
    """Whether a ``_kiro.dev/session/update`` params object is a V2 fallback notice."""
    if not isinstance(params, dict):
        return False
    update = params.get("update")
    return (
        isinstance(update, dict) and update.get("sessionUpdate") == V2_SESSION_UPDATE_MODEL_FALLBACK
    )


def normalize_kiro_v2(update: dict[str, Any]) -> list[ModelFallbackNotice]:
    """Read a V2 ``model_fallback`` session update, or no notice when it is malformed.

    ``to`` is ``null`` when nothing was left to try. An absent ``promoted`` is a
    producer that predates promotion, which only ever hopped, so it reads as
    ``False``; any other non-boolean drops the notice.
    """
    from_model = parse_model_id(update.get("from"))
    raw_to = update.get("to")
    to_model = None if raw_to is None else parse_model_id(raw_to)
    if from_model is None or (raw_to is not None and to_model is None):
        logger.warning("Dropping model_fallback update with an unreadable model id")
        return []
    cause = update.get("cause")
    if cause not in _V2_CAUSES:
        logger.warning("Dropping model_fallback update with an unrecognized cause: %.32r", cause)
        return []
    promoted = update.get("promoted")
    if promoted is not None and not isinstance(promoted, bool):
        logger.warning("Dropping model_fallback update with a malformed promoted")
        return []
    source = update.get("source")
    return [
        ModelFallbackNotice(
            from_model=from_model,
            to_model=to_model,
            cause=cause,  # type: ignore[arg-type]  # narrowed by _V2_CAUSES
            promoted=promoted is True,
            source=source if source in ("backend", "user") else "",
            engine="v2",
        )
    ]


def is_unpinned_pick(model: object) -> bool:
    """Whether a model pick leaves the choice to the backend: empty or ``auto``."""
    return not isinstance(model, str) or not model.strip() or model.strip().lower() == "auto"


@dataclass
class _Hop:
    from_model: str
    to_model: str | None
    cause: Cause


WalkOutcome = Literal["answered", "cancelled", "faulted"]

#: Terminals that end a turn without an answer. Everything else that is not a
#: cancel (``end_turn``, a token limit) produced one.
_UNANSWERED_STOP_REASONS = frozenset(
    {"", STOP_REASON_REFUSAL, STOP_REASON_STALE_RECOVER, STOP_REASON_TIMEOUT}
)


def walk_outcome(stop_reason: str, *, cancelled: bool = False) -> WalkOutcome:
    """How a turn ended, for its engine-fallback line. One rule for every surface.

    The terminal stop reason decides, for both engines: ``end_turn`` answered,
    a refusal / timeout / ``error:`` / empty reason did not, a cancel cancelled.
    A promotion is NOT read as an answer: KAS pins its target at move time,
    before the target answers. The terminal is trustworthy on V2 too because
    :meth:`EngineFallbackTracker.apply` drops the refusal a V2 hop moved off
    (see ``_drop_superseded_refusal``), so the refusal fold leaves a recovered
    V2 turn's ``end_turn`` intact.
    """
    if cancelled or stop_reason == STOP_REASON_CANCELLED:
        return "cancelled"
    if stop_reason in _UNANSWERED_STOP_REASONS or stop_reason.startswith("error"):
        return "faulted"
    return "answered"


#: Shown when the engine found nowhere to go. kiro-cli's terminal UI names its
#: ``/model`` command here; Crew's equivalent is the composer's model picker.
_TRY_ANOTHER = "Try a different model from the model picker."


def same_model(a: object, b: object) -> bool:
    """Whether *a* and *b* name one model, ignoring case and padding. Empty matches nothing."""
    return bool(a) and str(a).strip().lower() == str(b or "").strip().lower()


def _serve(owner: Any, model: str) -> None:
    """Point *owner* at *model* and rebase its context stats to that model's window.

    Without the rebase, a window kept from the old model outranks the registry in
    ``backfill_context_window``, so a percentage reads against the wrong size.
    """
    if getattr(owner, "_resolved_model_id", "") == model:
        return
    owner._resolved_model_id = model
    stats = getattr(owner, "last_prompt_stats", None)
    if stats is None or not hasattr(stats, "rebase_to_window"):
        return
    from kiro_crew import model_registry  # leaf module, kept off the types import

    window = model_registry.model_window(model) if model_registry.has_known_window(model) else 0
    stats.rebase_to_window(window or 0)


def _display(model_id: str) -> str:
    if len(model_id) <= _MAX_DISPLAY_ID_LENGTH:
        return model_id
    return model_id[: _MAX_DISPLAY_ID_LENGTH - 1] + "…"


def _verb(cause: Cause) -> str:
    if cause == "unavailable":
        return "was unavailable"
    if cause == "unknown":
        return "yielded"
    return "refused"


@dataclass
class EngineFallbackWalk:
    """The engine's fallback hops in one turn, and the line that ends it."""

    hops: list[_Hop] = field(default_factory=list)
    promoted_to: str | None = None

    def record(self, notice: ModelFallbackNotice) -> None:
        to = notice.to_model
        if to is not None and to == notice.from_model:
            # Same-id move: a retry on one model, not a switch, so no hop.
            return
        if notice.promoted:
            if to is not None:
                self.promoted_to = to
            return
        self.hops.append(_Hop(notice.from_model, to, notice.cause))

    def moved(self) -> bool:
        """Whether a hop moved this turn onto another model."""
        return any(h.to_model is not None for h in self.hops)

    def last_model(self) -> str | None:
        """The model the engine ran last this turn, or ``None`` when it did not move.

        The last hop that found a target names it: a decline (no target) moves
        nothing, so it does not count. A promotion names the model the engine
        kept the session on, not necessarily the last one that ran, so it
        answers only when no hop was recorded.
        """
        for hop in reversed(self.hops):
            if hop.to_model is not None:
                return hop.to_model
        return self.promoted_to

    def line(self, outcome: WalkOutcome) -> str | None:
        """The transcript line for this turn's walk, or ``None`` when nothing moved.

        A promotion is not named: Crew moves the session back once the prompt
        ends, so the fallback answered this turn only.
        """
        if not self.hops:
            return None
        last = self.hops[-1]
        head = "; ".join(f"{_display(h.from_model)} {_verb(h.cause)}" for h in self.hops)
        if outcome == "cancelled":
            return f"{head}; cancelled."
        if last.to_model is None:
            return f"{head}. No model answered. {_TRY_ANOTHER}"
        if outcome == "faulted":
            if len(self.hops) > 1:
                return f"{head}; {_display(last.to_model)} produced no answer."
            return f"{head}. No model answered."
        return f"{head}; answered by {_display(last.to_model)} for this turn."


def _drop_superseded_refusal(owner: Any) -> None:
    """Forget a refusal the V2 engine has just moved the turn off of.

    ``AcpPromptStats.terminal_refusal`` rewrites the prompt's terminal to
    ``refusal`` whenever a refusal was recorded on metadata this prompt, because
    Kiro ends a filtered turn ``end_turn`` after streaming its canned text. In a
    V2 refusal fallback, the recorded refusal belongs to the model being LEFT.
    On the wire it arrives as a ``_kiro.dev/metadata`` refusal, then the
    ``model_fallback`` hop, then the prompt's answer: ``stopReason: end_turn``
    when a later hop answered, ``refusal`` when none did. Left in place, the
    fold would turn that true ``end_turn`` into ``refusal`` for every consumer
    at once.

    Cleared at the HOP, not the promotion: a target that refuses too sends its
    own refusal after the hop and is folded as usual, while the promotion
    notice can reach the client later than that refusal and would wipe it. KAS
    is never cleared here; its terminal already says whether the turn was
    answered, and its refusal is not recorded on this channel.
    """
    stats = getattr(owner, "last_prompt_stats", None)
    if stats is not None and getattr(stats, "refusal", None) is not None:
        stats.refusal = None
        logger.debug("engine fallback: V2 refusal hop superseded this prompt's refusal")


@dataclass
class RefusalHopText:
    """What a refusal hop does to the text a turn loop collects and delivers.

    On a content-filter refusal kiro-cli streams the refused model's text, then a
    ``model_fallback`` hop (``cause: refused``, not a promotion), then the
    fallback's answer (``test/fixtures/acp_frames/kiro/refusal-fallback-live.jsonl``).
    The text since the last tool call is the refused model's, so the hop cuts it;
    text before that call is an earlier model call's and stays. When no model
    writes text after the hop and the turn ends ``refusal``, the cut text is put
    back, so the reply is not empty. A loop keeps one beside its text and passes
    every event through :meth:`fold` before it reads the event.
    """

    #: Where the text after the last tool call starts.
    start: int = 0
    #: What the last refusal hop cut, until a model writes text after it.
    kept: str = ""

    def fold(self, event: Any, text: str) -> str:
        """The collected *text* once *event* is applied to it."""
        if self.kept and text[self.start :].strip():
            self.kept = ""  # a model answered after the hop
        if event.kind == EVENT_TOOL_CALL:
            self.start = len(text)
        elif event.kind == EVENT_MODEL_FALLBACK:
            notice = event.model_fallback
            if notice is not None and not notice.promoted and notice.cause == "refused":
                if text[self.start :].strip():
                    self.kept = text[self.start :]
                text = text[: self.start]
        elif event.kind == EVENT_COMPLETE and self.kept:
            if event.stop_reason == STOP_REASON_REFUSAL:
                text, self.kept = text + self.kept, ""
        return text


#: The owner fields a ``set_model`` rewrites and a promotion restore puts back:
#: the pick (``_model``), kiro-cli's inherited default and a withheld pin.
_OWNER_MODEL_FIELDS = ("_model", "inherited_model", "model_pin_refused")


def owner_model_state(owner: Any) -> tuple[str, ...]:
    """*owner*'s :data:`_OWNER_MODEL_FIELDS`, ``""`` for one it does not carry."""
    values = (getattr(owner, name, "") for name in _OWNER_MODEL_FIELDS)
    return tuple(value if isinstance(value, str) else "" for value in values)


def put_owner_model_state(owner: Any, state: tuple[str, ...]) -> None:
    """Write *state* (from :func:`owner_model_state`) back onto *owner*.

    A field *owner* does not carry stays absent, so a stub or a client without
    ``inherited_model`` gains no attribute.
    """
    for name, value in zip(_OWNER_MODEL_FIELDS, state):
        if name == "_model" or hasattr(owner, name):
            setattr(owner, name, value)


@dataclass
class EngineFallbackTracker:
    """Keeps a session's model fields in step with the engine's moves.

    Held by the object that owns the session's ``_model`` (intent) and
    ``_resolved_model_id`` (what the backend runs): ``AcpSessionHandle`` and
    ``AcpClient``.

    - A turn-scoped hop sets ``_resolved_model_id`` to the target, so usage and
      turn stats (``read_effective_model``) are credited to the model that
      answered. The next prompt puts the prior value back, because the engine
      starts that prompt on the user's model.
    - A promotion keeps kiro-cli on its target after the prompt. ``_model`` and
      ``_resolved_model_id`` name the target while the session runs it, and
      :attr:`promotion` records the move with the owner's model fields from
      before it, so ``llm_helpers.restore_engine_promotion`` can put the session
      back on its own model once the prompt ends.
    """

    #: This prompt's hops, for a surface that annotates a delivered result.
    walk: EngineFallbackWalk = field(default_factory=EngineFallbackWalk)
    _turn_restore: str | None = None
    _turn_override: str = ""
    #: The engine's standing promotion, ``(from, to)``: the session runs ``to``
    #: until the restore moves it back to ``from``. A model switch clears it.
    promotion: tuple[str, str] | None = None
    #: The owner's :func:`owner_model_state` from before :attr:`promotion`.
    promoted_from_state: tuple[str, ...] = ()

    def begin_prompt(self, owner: Any) -> None:
        """Start a prompt: forget the last walk, undo its turn-scoped hop. Idempotent.

        A promotion whose switch back has not landed yet still serves this prompt, so
        the new walk starts on its target: the prompt's footer and usage row name the
        model that answers it, even once its own end switches the session back.
        """
        self.walk = EngineFallbackWalk()
        if self._turn_restore is not None:
            if getattr(owner, "_resolved_model_id", "") == self._turn_override:
                _serve(owner, self._turn_restore)
            self._turn_restore = None
            self._turn_override = ""
        if self.promotion and same_model(
            getattr(owner, "_resolved_model_id", ""), self.promotion[1]
        ):
            self.walk.promoted_to = self.promotion[1]

    def next_prompt_model(self, served: str) -> str:
        """The model the session's next prompt starts on, while it serves *served*.

        A turn-scoped hop still standing gives way to the model it moved off, as
        :meth:`begin_prompt` puts back.
        """
        if self._turn_restore is not None and served == self._turn_override:
            return self._turn_restore
        return served

    def note_model_set(self) -> None:
        """Drop the pending turn-scoped restore after a model switch lands.

        The owner's ``set_model`` calls this once the switch is recorded. The
        model it set is what the session runs next, even when that model is the
        target of the last turn's hop, so the next prompt must not put back the
        model the hop moved off.
        """
        self._turn_restore = None
        self._turn_override = ""
        self.promotion = None
        self.promoted_from_state = ()

    def drop_promotion(self, owner: Any) -> None:
        """Forget the promotion without a switch, putting *owner*'s fields back.

        For a session that left the promotion's target some other way (an agent
        switch): ``_model`` still names the target, so the fields go back to what
        they were before the promotion.
        """
        if self.promotion and self.promoted_from_state:
            put_owner_model_state(owner, self.promoted_from_state)
        self.promotion = None
        self.promoted_from_state = ()

    def apply(self, owner: Any, notices: list[ModelFallbackNotice]) -> list[ModelFallbackNotice]:
        """Apply *notices* to *owner* and return them for the event stream."""
        for notice in notices:
            self.walk.record(notice)
            to = notice.to_model
            if to is None or to == notice.from_model:
                # A decline moves nothing, and a same-id move is the backend
                # re-routing behind a tier such as ``auto``: the model the
                # session is on did not change.
                continue
            if notice.promoted:
                # A chained promotion keeps the first source, across prompts too.
                # The owner's fields are read only while no promotion stands:
                # after one, its `_model` names that promotion's target.
                prior = self.promotion
                if prior is None:
                    self.promoted_from_state = owner_model_state(owner)
                # The model the prompt started on is the one to go back to. A
                # turn-scoped hop earlier in this prompt recorded it. Without one it
                # is what the session served before this move, which names `auto`
                # where the engine names the model Auto routed to. A served value
                # that is empty or already the target cannot be that start, so the
                # engine's `from` stands then.
                served = getattr(owner, "_resolved_model_id", "")
                if (
                    self._turn_restore is None
                    and isinstance(served, str)
                    and served
                    and not same_model(served, to)
                ):
                    origin = served
                else:
                    origin = self._turn_restore or notice.from_model
                chained = prior is not None and same_model(origin, prior[1])
                source = prior[0] if prior is not None and chained else origin
                self.promotion = (source, to)
                _serve(owner, to)
                # The session runs `to` now, pinned or not. The restore puts the
                # owner's own fields back once it has moved the session off `to`.
                owner._model = to
                self._turn_restore = None
                self._turn_override = ""
                continue
            if notice.engine == "v2" and notice.cause == "refused":
                _drop_superseded_refusal(owner)
            if self._turn_restore is None:
                self._turn_restore = str(getattr(owner, "_resolved_model_id", "") or "")
            _serve(owner, to)
            self._turn_override = to
        return notices

    def events(self, owner: Any, notices: list[ModelFallbackNotice]) -> list[AcpEvent]:
        """Apply *notices* to *owner* and wrap each as an ``EVENT_MODEL_FALLBACK``.

        The one step both session owners (``AcpClient``, ``AcpSessionHandle``)
        take when a notice arrives: the model fields move first, so the usage of
        whatever answers next is credited to the model that produced it.
        """
        return [
            AcpEvent(kind=EVENT_MODEL_FALLBACK, model_fallback=notice)
            for notice in self.apply(owner, notices)
        ]


#: Attribute the session-owning object (handle or client) keeps its tracker on.
TRACKER_ATTR = "_engine_fallback"


def tracker_of(source: object) -> EngineFallbackTracker | None:
    """The tracker of the session under *source*, or ``None``.

    *source* may be the session-owning object itself or any provider wrapper
    above it (``AcpProvider`` -> ``AcpSessionProvider`` -> ``AcpSessionHandle``),
    found through the same walk the usage rows use (:func:`wrapper_chain`).
    Never raises: a reader is annotating or attributing, and a lookup failure
    must not fail the run it describes.
    """
    try:
        for node in wrapper_chain(source):
            tracker = getattr(node, TRACKER_ATTR, None)
            if isinstance(tracker, EngineFallbackTracker):
                return tracker
    except Exception:  # noqa: BLE001 - best-effort lookup on exotic wrappers
        logger.debug("engine fallback tracker lookup failed", exc_info=True)
    return None


PromotionState = Literal["serves", "stale", "pending"]


def begin_turn_without_prompt(source: object) -> None:
    """Start the walk of a turn the session's own prompt path does not start.

    A native slash command (``_kiro.dev/commands/execute``) sends no prompt, so the
    engine moves no model for it, and without this the last prompt's walk, or a
    turn-scoped hop's restore value, would name what ran it. Starting it again is
    harmless where the command does go out as a prompt. Never raises.
    """
    try:
        for node in wrapper_chain(source):
            tracker = getattr(node, TRACKER_ATTR, None)
            if isinstance(tracker, EngineFallbackTracker):
                tracker.begin_prompt(node)
                return
    except Exception:  # noqa: BLE001 - best-effort reset on exotic wrappers
        logger.debug("engine fallback walk reset failed", exc_info=True)


def _promotion_holder(
    source: object,
) -> tuple[Any, EngineFallbackTracker, PromotionState] | None:
    """The session owner and its tracker while a promotion is recorded, or ``None``.

    The state says what the session does with the promotion's target: it still
    ``serves`` it; it left it (``stale``), through a model change that did not
    pass through ``set_model``; or an agent switch's model is still to be
    judged (``pending``), which the handle does as its next prompt starts
    (``_served_default_after_set_mode``, which ends the promotion when the
    switch named a model). A turn-scoped hop after the promotion leaves it
    serving: the next prompt goes back to it.
    """
    for node in wrapper_chain(source):
        tracker = getattr(node, TRACKER_ATTR, None)
        if not isinstance(tracker, EngineFallbackTracker):
            continue
        if not tracker.promotion:
            return None
        if getattr(node, "_mode_model_unjudged", False) is True:
            return node, tracker, "pending"
        served = getattr(node, "_resolved_model_id", None)
        if served is None or same_model(
            tracker.next_prompt_model(str(served)), tracker.promotion[1]
        ):
            return node, tracker, "serves"
        return node, tracker, "stale"
    return None


def standing_promotion(
    source: object, *, before_prompt: bool = False
) -> tuple[Any, EngineFallbackTracker, tuple[str, str]] | None:
    """The session owner, its tracker and its promotion, while the session still serves it.

    *source* is the owner or any provider wrapper above it, as for
    :func:`tracker_of`. A stale promotion (:func:`_promotion_holder`) is not
    standing, and neither is a pending one *before_prompt*: the prompt's own
    start judges the agent switch first. After a prompt a switch still pending
    named no model, so the session still runs the target. Never raises.
    """
    try:
        held = _promotion_holder(source)
        if held is not None:
            owner, tracker, state = held
            promotion = tracker.promotion
            serves = state == "serves" or (state == "pending" and not before_prompt)
            if serves and promotion:
                return owner, tracker, promotion
    except Exception:  # noqa: BLE001 - best-effort lookup on exotic wrappers
        logger.debug("engine fallback promotion lookup failed", exc_info=True)
    return None


def forget_stale_promotion(source: object) -> None:
    """Forget a promotion whose target the session has left, putting the owner's fields back.

    Nothing is switched: the session already runs another model. The owner's
    ``_model`` still names the promotion's target, so its fields go back to what
    they were before the promotion, and a pinned session names its pin and an
    unpinned one is unpinned again. Never raises.
    """
    try:
        held = _promotion_holder(source)
        if held is None:
            return
        owner, tracker, state = held
        if state == "stale":
            tracker.drop_promotion(owner)
    except Exception:  # noqa: BLE001 - best-effort repair on exotic wrappers
        logger.debug("engine fallback stale promotion repair failed", exc_info=True)


def promotion_return_model(tracker: EngineFallbackTracker) -> str:
    """The model *tracker*'s promotion goes back to, or ``""`` when it records none.

    The promotion's source, the model its prompt started on, except that an owner on
    Auto goes back to ``auto``, even when the engine named the model Auto had routed
    the refused prompt to.
    """
    if not tracker.promotion:
        return ""
    before = tracker.promoted_from_state
    if before and before[0].strip().lower() == "auto":
        return "auto"
    return tracker.promotion[0]


def engine_return_model(source: object) -> str:
    """The model the session under *source* goes back to while kiro-cli keeps it on a fallback.

    The one answer for every restore that must not mistake that fallback for the
    session's own model: the engine's own switch back, and Crew's throttle and
    refusal swaps, which record it as the model to restore. ``""`` when no promotion
    stands; such a caller then reads the model the session runs. Never raises.
    """
    try:
        standing = standing_promotion(source)
        return promotion_return_model(standing[1]) if standing else ""
    except Exception:  # noqa: BLE001 - best-effort lookup on exotic wrappers
        logger.debug("engine fallback return-model read failed", exc_info=True)
        return ""


def fields_before_promotion(owner: object) -> dict[str, str]:
    """*owner*'s model fields from before a promotion it still records, else ``{}``.

    Until a switch back lands, ``_model`` names the promotion's target, the fallback
    kiro-cli kept the session on. A reader that hands the session's own model to the
    session replacing it (a fresh conversation, a reload) takes these instead, so
    that session is never pinned to the fallback. Keyed by field name. Never raises.
    """
    tracker = tracker_of(owner)
    if tracker is None or not tracker.promotion or not tracker.promoted_from_state:
        return {}
    return dict(zip(_OWNER_MODEL_FIELDS, tracker.promoted_from_state))


def carry_promotion(old: object, new: object) -> None:
    """Move the promotion *old* records to *new*, a handle that reloads the same session.

    A reload restores the model kiro-cli's session record names, which is the
    fallback until a switch back lands. The promotion goes with the session, so the
    next switch back runs on *new* and returns a pinned, inherited, unpinned or Auto
    chat to its own model, and *new*'s ``_model`` names the target as *old*'s did.
    Never raises.
    """
    try:
        source, target = tracker_of(old), tracker_of(new)
        if source is None or target is None or not source.promotion:
            return
        target.promotion = source.promotion
        target.promoted_from_state = source.promoted_from_state
        setattr(new, "_model", getattr(old, "_model", ""))
    except Exception:  # noqa: BLE001 - best-effort carry on exotic handles
        logger.debug("engine fallback promotion carry failed", exc_info=True)


def keep_promotion_as_pick(source: object, model: str) -> None:
    """End the promotion of a session a person picked *model* on, the model it already serves.

    For a pick that sends no switch because the session serves the pick already:
    without this, the next switch back would undo the pick. The session keeps the
    target as an explicit pick, as a landed ``set_model`` records one. Never raises.
    """
    try:
        held = _promotion_holder(source)
        if held is None:
            return
        owner, tracker, _state = held
        promotion = tracker.promotion
        if promotion and same_model(promotion[1], model):
            put_owner_model_state(owner, (promotion[1], "", ""))
            tracker.note_model_set()
    except Exception:  # noqa: BLE001 - best-effort repair on exotic wrappers
        logger.debug("engine fallback pick adoption failed", exc_info=True)


def engine_served_model(source: object) -> str:
    """The model the engine moved *source*'s last prompt onto, or ``""``.

    For a surface that shows which model ran: when the engine fell back inside
    the prompt, the session's ``served_model`` can still name the pin (a
    turn-scoped hop leaves a pinned ``_model`` alone), so this reads the walk
    instead, then the session's standing promotion, which outlives the walk
    until Crew moves the session back (a recovery prompt on the same session
    starts a new walk). ``""`` means the engine did not move the session, and
    the caller's own reading stands. Never raises.
    """
    tracker = tracker_of(source)
    if tracker is None:
        return ""
    try:
        standing = standing_promotion(source)
        return tracker.walk.last_model() or (standing[2][1] if standing else "")
    except Exception:  # noqa: BLE001 - a display read must not fail the run
        logger.debug("engine fallback served-model read failed", exc_info=True)
        return ""
