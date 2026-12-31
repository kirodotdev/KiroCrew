"""Per-session state shared by every live slot on one transcript.

Two live slots are ALIASES when they resolve to one ``slot_history_key``. They then
also share one session (``session_key_for`` returns the shared ``linked_session_key``),
so one kiro-cli process and one working directory. A field that describes that session
cannot be held once per slot: a blank alias's save would write its own empty copy over
the peer's value on the shared transcript.

Such fields live in a :class:`TranscriptBinding`, and aliases hold the SAME binding
object. ``_ChatSlot.project`` reads and writes it through a property, so every
``slot.project = x`` already writes the shared cell and every ``slot.project is token``
rollback check reads it. A rollback therefore skips a peer's newer write (the identity
differs) and restores the whole group otherwise, with no per-peer rollback contract.
``_ChatSlot._project_picked`` (whether a person picked that directory),
``_ChatSlot.autocompact_pct`` (the session's compaction threshold) and
``_ChatSlot.turn_timeout_secs`` (its own turn time limit, with whether that limit has
been read back yet) are held the same way, so a value set through one alias is the
value every alias saves.

So is the agent binding, :data:`AGENT_UNIT`: the agent, the namespace it was picked
in, the conductor stamp, the workspace and the memory store. It moves as one unit: a
joining tab takes a live peer's unit when that peer holds an agent, and gives a peer
that holds none its own when it holds one (a member DM tab always gives the unit it read).
The model choice, :data:`MODEL_UNIT`, is shared the same way with its pick counters: a
joining tab takes a live peer's unit once the peer chose or read one, and gives a peer
that has done neither its own.

:func:`bind_transcript` is the one place a slot's binding is chosen. Call it after
anything that can change the slot's history key.

A slot's aliases are found by reading every live slot. The startup restore builds
hundreds of slots in a row, so it holds :func:`alias_index` open meanwhile, which looks
them up instead.
"""

from __future__ import annotations

import contextlib
import weakref
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard import refused_request

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

#: The agent binding a switch commits and a turn resolves together, so its fields
#: join, leave and seed from the saved line as one unit, never field by field.
AGENT_UNIT = ("agent", "agent_kind", "crew_mode_agent", "workspace", "memory_store")
#: The model choice every tab on the conversation runs: the model with its routing
#: flag, the reasoning effort with its overlay mark, the pick counters and deferred
#: pick compared against them, and whether the unit was chosen. One unit, like the agent's.
MODEL_UNIT = (
    "model",
    "jev_route",
    "reasoning_effort",
    "effort_overlay_clear",
    "model_pick_gen",
    "effort_pick_gen",
    "deferred_model_switch_key",
    "turn_pick_gen",
    "model_runtime_pick_gen",
    "model_set",
)


class TranscriptBinding:
    """The cells a slot shares with every live alias on its transcript."""

    __slots__ = (
        "project",
        "assigned",
        "picked",
        "_commit",
        "autocompact_pct",
        "autocompact_set",
        "turn_timeout_secs",
        "turn_timeout_hydrated",
        "agent",
        "agent_kind",
        "crew_mode_agent",
        "workspace",
        "memory_store",
        "model",
        "jev_route",
        "reasoning_effort",
        "effort_overlay_clear",
        "model_pick_gen",
        "effort_pick_gen",
        "deferred_model_switch_key",
        "turn_pick_gen",
        "model_runtime_pick_gen",
        "model_set",
    )

    def __init__(
        self,
        project: str = "",
        assigned: bool = False,
        picked: bool = False,
        autocompact_pct: float | None = None,
        autocompact_set: bool = False,
        turn_timeout_secs: int | None = None,
        turn_timeout_hydrated: bool = False,
    ) -> None:
        self.project = project
        # Whether the group has chosen its directory: it held one, or cleared one it
        # held. A slot born linked and never seeded holds "" without choosing it.
        self.assigned = assigned
        # Whether a person picked this directory (``api_chat_slot_project``). A write
        # that changes the directory clears it; the pick route sets it after its write.
        self.picked = picked
        # (token, assigned and picked before it) for the newest provisional commit, so its
        # rollback can put ``assigned`` back. Identity-keyed, like the rollback.
        self._commit: tuple[object, bool, bool] | None = None
        # The session's compaction threshold override (percent); None follows the
        # crew's default, else the global ``session.autocompact_pct``.
        self.autocompact_pct = autocompact_pct
        # Whether anything wrote the threshold, a clear included, the way
        # ``assigned`` records a directory choice.
        self.autocompact_set = autocompact_set
        # The session's own turn time limit (seconds); None follows the global
        # ``agent.chat_turn_timeout_secs``.
        self.turn_timeout_secs = turn_timeout_secs
        # Whether anything read the limit from the transcript or set it, a clear
        # included. Until then every save carries the on-disk value forward.
        self.turn_timeout_hydrated = turn_timeout_hydrated
        # The agent unit. ``agent_kind`` is the namespace ``agent`` was chosen in:
        # "member" (a configured crew), "template" (a shared provider template), or
        # "" when chosen by name alone or restored; display provenance for the
        # picker, never an authorization input. ``crew_mode_agent`` is the agent
        # Crew Mode turned on with ("" when the chat never turned it on), stamped by
        # the switch (``crew_mode.stamp_for_switch``), so the chat stays in Crew Mode
        # after ``agent.crew_mode_agent`` changes. ``memory_store`` is the crew's
        # memory silo, "" for the global store: slot-owned metadata, so a save that
        # could not name it would return the session to the global store.
        self.agent = ""
        self.agent_kind = ""
        self.crew_mode_agent = ""
        self.workspace = "default"
        self.memory_store = ""
        # The model unit. ``model`` is a provider model id, "" to follow the default.
        # ``jev_route`` is the owner's "Auto (decision model)" pick
        # (``decisions.points.model_route``): a flag beside ``model``, never a
        # sentinel in it, since a value no provider advertises would need a filter
        # at every reader of ``model``. Any concrete pick clears it, and it is never
        # read back from the agent-editable saved line. ``reasoning_effort`` is ""
        # (provider default) or one of ``effort.EFFORT_LEVELS``, pushed live as
        # ``session/set_config_option`` on the backends in
        # ``ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION`` and as ``/effort`` on kiro-cli;
        # ``effort_overlay_clear`` marks a Default recorded with no live clear, so
        # the next spawn removes the model's level from the workspace cli.json
        # (``chat_turn.effort_overlay_mark``).
        self.model = ""
        self.jev_route = False
        self.reasoning_effort = ""
        self.effort_overlay_clear = False
        # Bumped only by explicit set-model surfaces, never by the provider backfill,
        # so the fallback restore probe tells a person's pick from a heal.
        self.model_pick_gen = 0
        # Bumped by every write that changes the level, so a queued session_set_model
        # effort sees that a newer choice landed even when it returned to its level.
        self.effort_pick_gen = 0
        # The session a pick made during a turn could not move; the turn boundary
        # lands the pick there. Runtime only: a restart starts on ``model`` anyway.
        self.deferred_model_switch_key = ""
        # The pick generation the last turn ran under: a later one is a pick the
        # session has not run yet.
        self.turn_pick_gen = 0
        # The generation a runtime write produced (the provider-switch clear), or
        # None: a reader that treats a moved generation as a person's pick skips it.
        self.model_runtime_pick_gen: int | None = None
        # Whether the unit was chosen: written through a tab, or read from a readable
        # saved line, "" included. A tab's constructor model is not a choice.
        self.model_set = False


def write_project(binding: TranscriptBinding, value: str) -> None:
    """Store *value* and keep ``assigned`` meaning "the group chose this".

    A non-empty directory is a choice, and so is "" over a held directory (a clear).
    "" over "" is not: a computed default that found no directory chose nothing. A
    ``_CommitToken`` write is provisional; :func:`rollback_project` undoes it.
    """
    if type(value) is not str:
        # Asked only then: a restored chat's directory is a plain string, and that module
        # loads every handler.
        from kiro_crew.dashboard.chat_handlers import _CommitToken

        if isinstance(value, _CommitToken):
            binding._commit = (value, binding.assigned, binding.picked)
    if value or binding.project:
        binding.assigned = True
    if value != binding.project:
        binding.picked = False
    binding.project = value


def rollback_project(slot: Any, token: str, prior: str) -> None:
    """Undo a ``_CommitToken`` commit of ``slot.project`` if it is still the value.

    Restores both the directory and whether it was chosen. A peer that wrote during
    the awaits replaced the token, so this does nothing, and that write stands.
    """
    binding = getattr(slot, "_binding", None)
    if not isinstance(binding, TranscriptBinding):
        # A slot-shaped stand-in with a plain ``project`` attribute.
        if slot.project is token:
            slot.project = prior
        return
    if binding.project is not token:
        return
    commit = binding._commit
    binding.project = prior
    if commit is not None and commit[0] is token:
        binding.assigned = commit[1]
        binding.picked = commit[2]
    binding._commit = None


class _AliasIndex:
    """Which slots were bound on which transcript, and which hold which binding.

    Every slot is filed when :func:`bind_transcript` binds it, which happens after every
    change of its history key. A reader still tests each slot it finds here
    (:func:`_live_others`), so the entry of a slot that was closed or bound elsewhere
    since is skipped, not trusted. Bindings and slots are filed by ``id``.
    """

    __slots__ = ("_by_binding", "_by_transcript")

    def __init__(self) -> None:
        self._by_transcript: dict[str, dict[int, Any]] = {}
        self._by_binding: dict[int, dict[int, Any]] = {}

    def file(self, slot: Any, history_key: str) -> None:
        self._by_transcript.setdefault(history_key, {})[id(slot)] = slot
        self._by_binding.setdefault(id(slot._binding), {})[id(slot)] = slot

    def on_transcript(self, history_key: str) -> list[Any]:
        return list(self._by_transcript.get(history_key, {}).values())

    def holding(self, binding: TranscriptBinding) -> list[Any]:
        return list(self._by_binding.get(id(binding), {}).values())


_ALIAS_INDEXES: weakref.WeakKeyDictionary[DashboardState, _AliasIndex] = weakref.WeakKeyDictionary()


@contextlib.contextmanager
def alias_index(state: DashboardState) -> Iterator[None]:
    """While open, a slot's aliases are looked up, not searched for among every slot.

    For a caller that builds many slots in a row. The answers are the ones the search
    gives. A block inside another one uses the outer index.
    """
    if state in _ALIAS_INDEXES:
        yield
        return
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    index = _ALIAS_INDEXES[state] = _AliasIndex()
    for slot in list(state._slots.values()):
        if isinstance(getattr(slot, "_binding", None), TranscriptBinding):
            index.file(slot, slot_history_key(slot))
    try:
        yield
    finally:
        _ALIAS_INDEXES.pop(state, None)


def _index_of(state: Any) -> _AliasIndex | None:
    try:
        return _ALIAS_INDEXES.get(state)
    except TypeError:
        return None  # a stand-in with no hash, or no weak reference


def _live_others(slots: dict[str, Any], slot: Any, filed: list[Any] | None) -> list[Any]:
    """The live slots beside *slot* that carry a binding: all of them, or those in *filed*.

    A slot-shaped double in the slot table has no binding, so it is never one.
    """
    if filed is None:
        found = [other for other in list(slots.values()) if other is not slot]
    else:
        found = [o for o in filed if o is not slot and slots.get(o.key) is o]
    return [o for o in found if isinstance(getattr(o, "_binding", None), TranscriptBinding)]


def bind_transcript(state: Any, slot: _ChatSlot, *, line_pending: bool = False) -> None:
    """Point *slot* at the binding its transcript's live aliases hold.

    * Another live slot on the same history key: adopt that slot's binding. The live
      peer wins, because it holds the value the shared session runs with, except
      where it holds nothing yet: the joiner's directory, threshold or turn time
      limit then fills it, and a joiner that holds an agent gives a peer holding
      none its whole agent unit. A member DM tab always gives its unit: it read the
      member's own saved settings, which a result tab beside it may lack. A joiner
      whose model unit is chosen gives it, whole, to a peer whose unit is not.
    * No live peer, but the slot's binding is still held by a slot on another key (it
      just left an alias group): give it a private copy. It keeps its value and stops
      affecting the group it left.
    * Otherwise keep the binding.

    A channel's own tab that then holds no agent takes the one its session key names
    (:func:`_name_channel_agent`), except with *line_pending*, at the tab's construction:
    the agent on its saved line, applied next, comes first.

    Membership is derived from ``state._slots`` on every call rather than kept in a
    registry, so a closed slot can never leave a stale group behind. Inside
    :func:`alias_index` the candidates are looked up, then checked the same way.
    """
    _share_binding(state, slot)
    if not line_pending:
        _name_channel_agent(slot)


def _name_channel_agent(slot: Any) -> None:
    """Give a channel's own tab that holds no agent the one its session key was built under.

    Its saved line may be older than the channel's record of its agent, and a tab shown
    before its key was known learns the key later. An agent someone picked is never blank
    (a pick of the default stores its name), so no pick is replaced. A tab that only shows a
    run's result on the key is not the channel's own.
    """
    from kiro_crew.messaging.link import session_key_agent

    binding = getattr(slot, "_binding", None)
    if isinstance(binding, TranscriptBinding) and slot.channel_origin and not binding.agent:
        binding.agent = session_key_agent(slot.linked_session_key)


def _share_binding(state: Any, slot: _ChatSlot) -> None:
    """The join, split or keep :func:`bind_transcript` describes."""
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    own = getattr(slot, "_binding", None)
    slots = getattr(state, "_slots", None)
    if not isinstance(own, TranscriptBinding) or not isinstance(slots, dict):
        return  # a slot-shaped stand-in, or a state with no slot table
    key = slot_history_key(slot)
    index = _index_of(state)
    for other in _live_others(slots, slot, index.on_transcript(key) if index else None):
        if slot_history_key(other) == key:
            shared = other._binding
            seeded = own.assigned and not shared.assigned and own.project != shared.project
            if own.assigned and not shared.assigned:
                # The peer never chose a directory (born linked, never seeded); the
                # joiner's own value, often just read from disk, is the group's.
                shared.project = own.project
                shared.assigned = True
                shared.picked = own.picked
            if own.autocompact_set and not shared.autocompact_set:
                # The same rule for the threshold: a peer nothing wrote takes the joiner's.
                shared.autocompact_pct = own.autocompact_pct
                shared.autocompact_set = True
            if own.turn_timeout_hydrated and not shared.turn_timeout_hydrated:
                # And for the turn time limit: a peer that never read or set one
                # takes the joiner's.
                shared.turn_timeout_secs = own.turn_timeout_secs
                shared.turn_timeout_hydrated = True
            if _member_dm(slot) or (own.agent and not shared.agent):
                _copy_unit(own, shared, AGENT_UNIT)
            if own.model_set and not shared.model_set:
                # A peer that never chose or read a model takes the joiner's, whole.
                _copy_unit(own, shared, MODEL_UNIT)
            slot._binding = shared
            if index:
                index.file(slot, key)
            if seeded:
                _reset_if_running(state, slot)
            # A reset armed for the shared session (a project change still waiting
            # on teardown) belongs to the joiner too: it adopts the new directory,
            # so without the flag its turns would reuse the process in the old one.
            pending = getattr(other, "_pending_reset_history_key", None)
            if pending and not slot._pending_reset_history_key:
                from kiro_crew.dashboard.chat_utils import effective_session_key

                if pending == effective_session_key(slot):
                    slot._pending_reset_history_key = pending
                    slot._pending_reset_clears_cwd = other._pending_reset_clears_cwd
                    slot._pending_reset_project_only = getattr(
                        other, "_pending_reset_project_only", False
                    )
            return
    if _peers(state, slot):
        private = TranscriptBinding(
            project=slot._binding.project,
            assigned=slot._binding.assigned,
            picked=slot._binding.picked,
            autocompact_pct=slot._binding.autocompact_pct,
            autocompact_set=slot._binding.autocompact_set,
            turn_timeout_secs=slot._binding.turn_timeout_secs,
            turn_timeout_hydrated=slot._binding.turn_timeout_hydrated,
        )
        _copy_unit(slot._binding, private, AGENT_UNIT)
        _copy_unit(slot._binding, private, MODEL_UNIT)
        slot._binding = private
    if index:
        index.file(slot, key)


def _copy_unit(source: TranscriptBinding, target: TranscriptBinding, unit: tuple[str, ...]) -> None:
    for name in unit:
        setattr(target, name, getattr(source, name))


def _member_dm(slot: Any) -> bool:
    from kiro_crew.members import DM_SLOT_MODE

    return getattr(slot, "mode", "") == DM_SLOT_MODE


def _peers(state: Any, slot: Any) -> list[Any]:
    """Every other live slot that holds *slot*'s binding."""
    binding = getattr(slot, "_binding", None)
    slots = getattr(state, "_slots", None)
    if binding is None or not isinstance(slots, dict):
        return []
    index = _index_of(state)
    filed = index.holding(binding) if index else None
    return [other for other in _live_others(slots, slot, filed) if other._binding is binding]


def live_project_outranks_disk(state: Any, slot: Any) -> bool:
    """Whether a live alias holds a directory that a disk value must not replace.

    A restore or a seed from disk must not overwrite the directory a live peer runs
    the shared session in, which may be newer than disk, an explicit clear included.
    A binding nothing has written is not evidence: it belongs to a slot born linked
    and never seeded (a workflow or task-runner result tab), and skipping disk for it
    would lose the stored directory on the next save.
    """
    binding = getattr(slot, "_binding", None)
    if not isinstance(binding, TranscriptBinding):
        return False
    return binding.assigned and bool(_peers(state, slot))


def live_agent_outranks_disk(state: Any, slot: Any) -> bool:
    """Whether a live alias holds an agent unit that a seed from the saved line must not replace.

    Asked once, before the seed writes its first field, so the line's unit applies
    whole or not at all. A member DM tab's own read always applies: the unit it reads
    is the one it gives the group (:func:`bind_transcript`).
    """
    binding = getattr(slot, "_binding", None)
    if not isinstance(binding, TranscriptBinding) or _member_dm(slot):
        return False
    return bool(binding.agent) and bool(_peers(state, slot))


def live_model_outranks_disk(state: Any, slot: Any) -> bool:
    """Whether a live alias holds a chosen model unit a seed from the saved line must not replace.

    Asked once, before the seed writes its first field, so the line's model, effort
    and overlay mark apply together or not at all. A lone tab reads the line.
    """
    binding = getattr(slot, "_binding", None)
    if not isinstance(binding, TranscriptBinding):
        return False
    return binding.model_set and bool(_peers(state, slot))


def mark_model_read(slot: Any) -> None:
    """Record that *slot*'s model unit was read from a saved line, a "" model included."""
    binding = getattr(slot, "_binding", None)
    if isinstance(binding, TranscriptBinding):
        binding.model_set = True


def binding_tabs(state: Any, slot: Any) -> tuple[Any, ...]:
    """*slot* and every other live tab holding its binding: the tabs one pick acts for."""
    return (slot, *_peers(state, slot))


def fallback_serves_binding(state: Any, slot: Any) -> bool:
    """Whether a throttle or refusal fallback record sits on any tab holding *slot*'s binding.

    The records stay per tab while the pick generation is shared, so a writer that
    bumps the generation through one tab reads them all: otherwise the restore on the
    tab holding a record reads the bump as a pick and leaves the session on the fallback.
    *slot*'s own record counts; another tab's only while its generation snapshot is
    the shared one, as a record a later pick superseded is dropped unrestored at its
    tab's next turn.
    """
    if slot._active_fallback_model or slot._refusal_fallback_primary:
        return True
    return any(
        (tab._active_fallback_model and tab._fallback_pick_gen == slot._model_pick_gen)
        or (tab._refusal_fallback_primary and tab._refusal_pick_gen == slot._model_pick_gen)
        for tab in _peers(state, slot)
    )


def agent_holders(state: Any) -> list[TranscriptBinding]:
    """The live bindings that hold an agent, read before a tab that may join one is built.

    Read before the tab exists, so its own constructor agent does not count: a tab
    that then joins one of them (:func:`joined_agent_holder`) holds a live unit that a
    seed from the saved line must not replace, as it may be newer than the line.
    """
    slots = getattr(state, "_slots", None)
    if not isinstance(slots, dict):
        return []
    return [
        binding
        for other in list(slots.values())
        if isinstance(binding := getattr(other, "_binding", None), TranscriptBinding)
        and binding.agent
    ]


def joined_agent_holder(slot: Any, held: list[TranscriptBinding]) -> bool:
    """Whether *slot* holds one of the bindings :func:`agent_holders` returned."""
    binding = getattr(slot, "_binding", None)
    return any(binding is other for other in held)


def seed_surfaced_unit(slot: Any, line: dict, held: list[TranscriptBinding]) -> None:
    """Seed the rest of a surfaced channel tab's agent unit from its *line*.

    The tab was built with the line's agent; this names one where the line has none
    (:func:`_name_channel_agent`) and adds the namespace, the conductor stamp, the
    workspace and the store, read as a History reopen reads them. Skipped whole when
    the tab joined a live agent's unit (*held* is :func:`agent_holders` read before
    the tab was built), as the line's agent the tab was built with already gave way to
    that unit at the join.
    """
    if joined_agent_holder(slot, held):
        return
    _name_channel_agent(slot)
    if line.get("agent_kind") in ("member", "template"):
        slot.agent_kind = line["agent_kind"]
    stamp = line.get("crew_mode_agent")
    if isinstance(stamp, str) and stamp:
        slot.crew_mode_agent = stamp
    if line.get("workspace"):
        slot.workspace = line["workspace"]
    if line.get("memory_store"):
        slot.memory_store = str(line["memory_store"])


def _reset_if_running(state: Any, slot: Any) -> None:
    """Arm the deferred reset when the group's directory moved under a live session.

    The session's process keeps the directory it was spawned in until teardown; the
    armed flag makes each alias's next turn describe that directory meanwhile and
    lands the reset at its next consume.
    """
    from kiro_crew.dashboard.chat_utils import effective_session_key

    sessions = getattr(state, "sessions", None)
    key = effective_session_key(slot)
    try:
        running = sessions is not None and sessions.get_provider(key) is not None
    except Exception:  # noqa: BLE001 - a probe failure must not break the join
        running = False
    if running:
        arm_project_reset(state, slot, key)


def arm_project_reset(state: Any, slot: Any, key: str, *, clears_cwd: bool = False) -> None:
    """Arm the deferred session reset on *slot* and on every live alias.

    A project change on one alias is the group's change, and the aliases run one
    session. A peer whose own flag stayed clear would reuse the process in the old
    directory while its turn describes the new one. The reset is spent on a real
    teardown, or with none once the session already runs in the chat's project and
    only project changes armed it (``_pending_reset_project_only``, kept here only
    when no other reset was owed). *clears_cwd* marks a reset armed by a project
    clear, so whichever alias consumes it retracts the stored cwd again; any other
    arm sets a project and drops the mark. An earlier refusal its agent was still to hear
    is out of date then.
    """
    for target in (slot, *_peers(state, slot)):
        nothing_owed = getattr(target, "_pending_reset_history_key", None) is None
        only_projects = getattr(target, "_pending_reset_project_only", False)
        target._pending_reset_project_only = nothing_owed or only_projects
        target._pending_reset_history_key = key
        target._pending_reset_clears_cwd = clears_cwd
        refused_request.forget(target, "set_project")


def seed_project_from_disk(state: Any, slot: Any, value: str, picked: object = False) -> None:
    """Write a stored directory onto *slot* unless a live alias's choice outranks it.

    The one entry for disk seeds (restore read and channel surfacing). When the seed
    moves a binding live aliases share, a running session keeps its old directory
    until teardown, so the deferred reset is armed for the group. *picked* is the
    line's ``project_picked`` (only ``True`` counts): whether a person picked that
    directory, restored only when the directory itself is.
    """
    if not value or live_project_outranks_disk(state, slot):
        return
    shared = bool(_peers(state, slot))
    changed = value != slot.project
    slot.project = value
    if picked is True:
        slot._project_picked = True
    if shared and changed:
        _reset_if_running(state, slot)


def seed_project_line(state: Any, slot: Any, meta: dict) -> None:
    """Seed a metadata line's directory, and the person's pick beside it."""
    seed_project_from_disk(state, slot, meta.get("project") or "", meta.get("project_picked"))


def seed_autocompact_from_disk(state: Any, slot: Any, value: float | None) -> None:
    """Write a stored threshold onto *slot* unless a live alias's outranks it.

    The disk-seed entry for the threshold, as :func:`seed_project_from_disk` is for
    the directory: a live alias's threshold, a clear included, may be newer than the
    line.
    """
    if value is None or (_peers(state, slot) and slot._binding.autocompact_set):
        return
    slot.autocompact_pct = value


def seed_turn_timeout_from_disk(state: Any, slot: Any, value: int | None) -> bool:
    """Write a stored turn time limit onto *slot* unless a live alias's outranks it.

    The disk-seed entry for the limit, as :func:`seed_autocompact_from_disk` is for
    the threshold: a live alias that holds the limit, read or set, may be newer than
    the line, so the line only fills a binding nothing holds yet. ``None`` is a
    value here (follow the global). Returns whether the line was applied.
    """
    if _peers(state, slot) and slot._turn_timeout_hydrated:
        return False
    slot.turn_timeout_secs = value
    slot._turn_timeout_hydrated = True
    return True


def mark_turn_timeout_unread(state: Any, slot: Any) -> None:
    """Mark a just-bound tab's limit as still on disk, unless a live alias holds it.

    Until the read lands, the tab's saves carry the on-disk value forward instead of
    writing "follow the global limit" over it. A live alias's limit is the
    transcript's, so the tab already holds it.
    """
    if _peers(state, slot):
        return
    slot.turn_timeout_secs = None
    slot._turn_timeout_hydrated = False
