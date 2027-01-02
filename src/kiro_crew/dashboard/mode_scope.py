"""The approval-mode scope routes: All chats, the YOLO scope, and a chat's own YOLO.

* ``POST /api/chat/all-chats-mode`` (:func:`api_all_chats_mode`): the picker's
  "All chats" pill. Body ``{"mode": <mode>, "slot": <key>}``. The mode becomes
  ``dashboard.default_approval_mode`` (the one store: the start mode of a new
  plain chat) and is applied to every open chat the owner drives
  (:func:`all_chats_targets`), a mode the owner picked in a chat included; each
  of them follows All chats from then on, until a pick in it. Approve for me goes
  only to a chat that can hold it (a KAS session the owner drives, permitted by
  policy, idle); every other chat falls back to Normal. ``"off"``
  (:data:`ALL_CHATS_OFF`, the lit pill pressed again) turns All chats off: new
  chats open on Normal, no open chat changes, and no pill is lit. The answer is
  ``{"ok": true, "mode", "applied", "later", "saved"}``. A press never waits for the
  startup restore: ``later`` is how many chats it still has to reach, once they are back
  (:mod:`~kiro_crew.dashboard.late_press`), and none of them comes back with more than
  the pressed mode. In the first moments of a start it waits for the read of what the
  last process kept, which it must be able to end (409 ``session_loading`` when that
  takes too long). ``saved`` is False when the default's
  directory sync was refused; a ``config.local.json`` that sets the default is
  refused 409 ``all_chats_overlay_owned`` before anything is written. An optional
  ``"shown"`` names the All chats mode the picker displayed: when another press
  changed it since, the press is refused 409 ``all_chats_changed`` with the mode now.
* ``POST /api/chat/yolo-scope`` (:func:`api_yolo_scope`): Settings > Security's
  YOLO card. Body ``{"scope": "off" | "gateway" | "chat"}``. ``gateway`` arms the
  process-wide grant and ends every chat's own YOLO; ``chat`` ends the gateway
  grant and lets each local chat's picker offer YOLO; ``off`` ends both.
* :func:`chat_yolo_pick`: ``POST /api/chat/mode`` with ``yolo`` on a named chat
  while the scope is per chat arms that chat's own YOLO (``chat_yolo``).

The YOLO scope is the machine owner's own. All chats is the owner's and an admitted
Shared Crew teammate's (the owner-only table, ``shared_crew.teammate_rules``, has no
row for it), audited under the teammate's own name. An app token, an internal caller
and a relayed pane are refused.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Callable

from aiohttp import web

from kiro_crew.config.sections_dashboard import ALL_CHATS_OFF, all_chats_stored
from kiro_crew.dashboard import answering_mode, chat_yolo, late_press
from kiro_crew.dashboard.teammate_writes import teammate_admission, teammate_caller

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

#: The modes the All chats pill takes. YOLO is not one: it is set in Settings.
ALL_CHATS_MODES = ("normal", "trust_reads", "approve_for_me", "trust")

_SEL_CALLER = "dashboard:all_chats"


def _owner_only(request: web.Request, code: str, *, teammate: bool = False) -> web.Response | None:
    """403 unless the machine owner's own dashboard sent *request*, or *teammate* says the
    caller already read an admitted Shared Crew teammate's check (:func:`teammate_admission`)."""
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    if (
        request.get("app")
        or request.get("internal_auth") is True
        or request.headers.get("X-Internal-Secret") is not None
        or relayed_by_pane(request)
        or not (is_host_owner_dashboard_request(request) or teammate)
    ):
        return web.json_response(
            {"ok": False, "error": "only the machine owner can change this", "code": code},
            status=403,
        )
    return None


_PICK_GEN_ATTR = "_mode_pick_gen"
_PRESS_CLAIM_ATTR = "_all_chats_claims"
_ALL_CHATS_LOCK_ATTR = "_all_chats_lock"


def _pick_gens(state: Any) -> dict[str, int]:
    gens = getattr(state, _PICK_GEN_ATTR, None)
    if not isinstance(gens, dict):
        gens = {}
        setattr(state, _PICK_GEN_ATTR, gens)
    return gens


def _press_claims(state: Any) -> dict[str, int]:
    """Per session, how many All chats presses have written it (:func:`apply_all_chats`).

    Kept apart from the pick counts, so a press never makes a later press look
    overtaken; a pick that began before a press claimed its chat is older and
    never lands over it (``Pick.is_newest``).
    """
    claims = getattr(state, _PRESS_CLAIM_ATTR, None)
    if not isinstance(claims, dict):
        claims = {}
        setattr(state, _PRESS_CLAIM_ATTR, claims)
    return claims


class Pick:
    """A pick :func:`begin_pick` started: call it to undo a refused pick."""

    def __init__(
        self, undo: Callable[[], None], newest: Callable[[], bool], gen: int | None
    ) -> None:
        self._undo = undo
        self.is_newest = newest
        #: This pick's generation in its chat; ``None`` for no pick (:data:`_NO_PICK`).
        self.gen = gen
        #: Releases the pick's saved record entries (:func:`save_widening`).
        self._saved: list[Callable[[], None]] = []

    def saved_entries(self) -> tuple[Any, ...]:
        """The chats record entries this pick saved and still holds (:func:`save_widening`)."""
        return tuple(entry for release in self._saved for entry in getattr(release, "entries", ()))

    def release(self) -> None:
        """The pick took effect or was refused: its saved entries follow live state now."""
        while self._saved:
            self._saved.pop()()

    def __call__(self) -> None:
        self.release()
        self._undo()


_NO_PICK = Pick(lambda: None, lambda: True, None)

#: The picks that widen what a chat approves on its own: saved before they take effect.
WIDENING_MODES = frozenset({"trust", "trust_reads", "approve_for_me"})

#: The answer to a widening pick whose record the disk did not take.
NOT_SAVED_CODE = "mode_not_saved"


def notify_may_not_be_saved(state: Any) -> None:
    """Ring the safety notice for an approval-mode change the disk did not confirm."""
    from kiro_crew import kept_grants

    state.notify(
        "safety", "An approval-mode change may not be saved to disk", kept_grants.NOT_SAVED
    )


def not_saved_response() -> web.Response:
    """503 for a widening pick refused because its record could not be saved."""
    return web.json_response(
        {"ok": False, "error": "the mode could not be saved; try again", "code": NOT_SAVED_CODE},
        status=503,
    )


def superseded_response() -> web.Response:
    """409 for a pick a newer one decides over."""
    return web.json_response(
        {"ok": False, "error": "a newer pick decides", "code": "pick_superseded"}, status=409
    )


async def overtaken(request: web.Request, state: Any, slot: Any, mode: str) -> bool:
    """Whether *request*, a pick of *mode* in *slot* that waited for the chat to come back
    after a restart, is older than what decides the chat now: a mode set for every chat, an All
    chats press that reaches this one, or *mode* ending in every chat.

    A press counts from when it came in, so also while it waits for its turn. Never for
    Normal: an off-switch lands whenever it comes. True to the moment it returns, so a pick
    that begins with no await after it has its place in the order.
    """
    from kiro_crew.dashboard.chat_trust_restart import ended_modes
    from kiro_crew.dashboard.tab_waits import WAITS_SINCE_KEY

    since = request.get(WAITS_SINCE_KEY)
    if since is None or mode == "normal":
        return False
    pressed = late_press.every_chat_since(state, since, all_chats=True)
    reached = pressed and await _all_chats_reaches_a_picked(slot)
    return (
        late_press.every_chat_since(state, since, all_chats=reached)
        or ended_modes(state).get(mode, 0) > since
    )


async def _all_chats_reaches_a_picked(slot: Any) -> bool:
    """Whether All chats reaches *slot* once a mode is picked in it: a person's chat that no
    Bot runs. Its creator's mode counts for nothing then: a pick ends a worker's following it.
    """
    from kiro_crew.dashboard.chat_trust_restart import _profile_modes
    from kiro_crew.dashboard.deny_override import slot_is_owners
    from kiro_crew.members import DM_SLOT_MODE

    if not slot_is_owners(slot) or slot.mode == DM_SLOT_MODE:
        return False
    return slot.key not in await asyncio.to_thread(_profile_modes, [slot])


async def refuse_yolo_off(caller: str, operation: str, resource: str) -> web.Response:
    """409 for a YOLO pick made outside Settings while YOLO is off there, audited."""
    await asyncio.to_thread(chat_yolo.audit_off_refusal, caller, operation, resource)
    return web.json_response(
        {
            "ok": False,
            "error": "YOLO is off; turn it on in Settings > Security",
            "code": chat_yolo.YOLO_OFF_CODE,
        },
        status=409,
    )


async def until_kept_is_read(state: Any) -> bool:
    """Hold a mode picked in one chat until the boot has read what the last process kept, for
    8 s at most; whether it has.

    That takes the first moments of a start. Before it the pick could not end what its chat
    kept without ending what every other chat did (``chat_trust_restart.note_mode_pick``).
    Called once the pick has begun (:func:`begin_pick`), so one made meanwhile is newer. When
    the wait runs out the pick goes on: Normal acts, and one that lets more run finds no
    record to be saved in and is refused (:func:`save_widening`, ``chat_yolo.arm``). One on a
    tool card is saved after it acts, so its route refuses it by this answer.
    """
    from kiro_crew.dashboard import owed_tabs, pending_modes

    return await pending_modes.until_read(state, owed_tabs.CHANGE_WAIT_SECONDS)


async def save_widening(
    state: Any,
    slots: list[Any],
    mode: str,
    *,
    owner_set: bool,
    pick: Pick | None = None,
    own_pick: bool | None = None,
    in_chat: bool = True,
) -> bool:
    """Put a widening pick of *mode* for *slots* in the chats record before it takes effect.

    The persist-then-publish step (``chat_trust_restart.propose`` through
    ``kept_grants.commit_then_publish``): False when the record could not be saved,
    and the caller refuses the pick with :func:`not_saved_response` before any
    write. *pick* releases the saved entries once the pick took effect
    (:func:`after_pick`) or was undone. A narrowing pick saves nothing first.
    """
    if mode not in WIDENING_MODES or not slots:
        return True
    from kiro_crew.approval_mode_policy import session_mode_permitted

    if not session_mode_permitted(mode):
        # The pick is refused by policy before any write: nothing to save first.
        return True
    from kiro_crew.dashboard.chat_trust_restart import propose
    from kiro_crew.dashboard.chat_utils_awaits import drained_to_thread

    release = await asyncio.to_thread(
        propose,
        state,
        slots,
        mode,
        owner_set=owner_set,
        own_pick=own_pick,
        in_chat=in_chat,
        still=None if pick is None else pick.is_newest,
    )
    if release is None:
        return False
    if pick is not None and not pick.is_newest():
        # A newer pick in the chat began while this one saved: it decides the mode. Off
        # the loop: a release that narrows the record unlinks it.
        await drained_to_thread(release)
        return False
    if pick is None or pick is _NO_PICK:
        await drained_to_thread(release)
    else:
        pick._saved.append(release)
    return True


async def undo_saved(state: Any, pick: Pick) -> None:
    """Undo the refused *pick* that :func:`save_widening` saved, and write the record without it."""
    from kiro_crew.dashboard.chat_utils_awaits import drained_to_thread

    # Off the loop: a release that narrows the record unlinks it.
    await drained_to_thread(pick.release)
    pick()
    await record_or_notify(state)


def begin_pick(state: Any, slot: Any, *, own: bool = False, order: int | None = None) -> Pick:
    """Mark that a mode pick for *slot*'s session started, before its first write.

    An All chats request in flight compares this per-session count with the one
    it read with its targets (:func:`apply_all_chats`), so a pick made in a chat
    after the press read them is newer and wins. *own* (the owner's pick) also
    marks the chat's own pick now, the mark the chats record keeps for an own
    Normal (``chat_trust_restart``). Returns the undo for a pick that
    is refused: it takes the provisional mark back once every pick sharing it was
    refused, unless one took effect since (:func:`note_own_pick`), and whose
    ``is_newest()`` says no newer pick in the chat began (:func:`after_pick`).
    *order* is for a pick with no chat: when it came in (``late_press.arrive``).
    """
    if slot is None:
        return _begin_unnamed_pick(state, order)
    gens = _pick_gens(state)
    claims = _press_claims(state)
    key = _session_of(slot)
    mine = gens[key] = gens.get(key, 0) + 1
    claimed = claims.get(key, 0)
    from kiro_crew.dashboard.chat_trust_restart import _recorded_mode, drop_proposals

    # An older pick's saved Trust for this chat is overtaken now, before this pick
    # writes: this pick's record never keeps it (the older one is refused at apply).
    drop_proposals(state, key)
    holders = _provisional_picks(state)
    # A card pick that took effect never undoes its share: a closed chat's entry goes here.
    open_keys = {_session_of(s) for s in list(getattr(state, "_slots", {}).values())}
    for stale in [k for k in holders if k not in open_keys and k != key]:
        del holders[stale]
    held: set[int] | None = None
    own_mode = getattr(slot, "_own_mode", "")
    if own:
        marked = getattr(slot, "_mode_own_pick", False) is True
        held = holders.get(key)
        if held is not None and marked:
            # The mark is still another pick's provisional one: this pick holds it too.
            held.add(mine)
        elif not marked:
            # No mark (a holder left with none is stale): this pick sets a provisional one.
            held = holders[key] = {mine}
            _set_own_pick(state, slot, True)
        else:
            held = None  # a pick that took effect set it: this one never takes it back

    def _newest() -> bool:
        return gens.get(key, 0) == mine and claims.get(key, 0) == claimed

    def _undo() -> None:
        # The provisional mark goes once no pick that set or shared it is left,
        # unless a pick took effect since (:func:`note_own_pick` drops the holders).
        if own_mode and _newest() and _recorded_mode(state, slot) == own_mode:
            # What this pick wrote before it was refused is gone: the one before it stands.
            keep_own_mode(state, slot, own_mode)
        if held is None or holders.get(key) is not held or mine not in held:
            return
        held.discard(mine)
        if not held:
            del holders[key]
            _set_own_pick(state, slot, False)

    return Pick(_undo, _newest, mine)


_PROVISIONAL_ATTR = "_mode_own_pick_provisional"


def _provisional_picks(state: Any) -> dict[str, set[int]]:
    """Per session, the picks still deciding whose provisional own-pick mark it holds."""
    holders = getattr(state, _PROVISIONAL_ATTR, None)
    if not isinstance(holders, dict):
        holders = {}
        setattr(state, _PROVISIONAL_ATTR, holders)
    return holders


def _begin_unnamed_pick(state: Any, order: int | None) -> Pick:
    """:func:`begin_pick` for a pick with no chat (every slot): newer in every chat.

    Each open chat's count moves, so an older pick or All chats press in any of them
    yields to it, and every older pick's saved entries go before it writes. What is on its
    way to a chat that is not back yields by *order*; ``None``, for YOLO, replaces no mode. Its
    ``is_newest()`` holds while no chat began a newer pick since.
    """
    from kiro_crew.dashboard.chat_trust_restart import drop_proposals

    gens = _pick_gens(state)
    claims = _press_claims(state)
    mine: dict[str, int] = {}
    claimed: dict[str, int] = {}
    for key in {_session_of(s) for s in list(getattr(state, "_slots", {}).values())}:
        mine[key] = gens[key] = gens.get(key, 0) + 1
        claimed[key] = claims.get(key, 0)
        drop_proposals(state, key)

    def _newest() -> bool:
        return all(
            gens.get(key, 0) == gen and claims.get(key, 0) == claimed[key]
            for key, gen in mine.items()
        )

    for_every_chat = late_press.modes_for_every_chat(state)
    if order is not None:
        for_every_chat[order] = True

    def _undo() -> None:
        if order is not None:
            for_every_chat.pop(order, None)

    return Pick(_undo, _newest, None)


def apply_fence(pick: Pick, slot: Any, mode: str) -> Callable[[], bool] | None:
    """The ``still_live`` a ``/api/chat/mode`` pick hands ``apply_approval_mode``.

    A pick in one chat, and a widening pick for every chat, apply only while they
    are the newest (an older request never writes over a newer one). A narrowing
    pick for every chat always applies: no pick in one chat may hold back the
    owner's every-chat off-switch.
    """
    if slot is None and mode not in WIDENING_MODES:
        return None
    return pick.is_newest


def note_own_pick(state: DashboardState, slot: Any, own: bool) -> None:
    """Mark *slot*'s session's mode as its own pick (or as following All chats).

    A pick that took effect decides the mark: no refused pick still pending
    (:func:`begin_pick`) takes it back afterwards.
    """
    _provisional_picks(state).pop(_session_of(slot), None)
    if not own:
        note_panel_pick(state, slot, "")
    _set_own_pick(state, slot, own)
    if own:
        chat_yolo.unlinked(_session_of(slot))


def note_panel_pick(state: Any, slot: Any, mode: str) -> None:
    """Note on *slot*'s chat, where the Ask Kiro Crew panel made it, what goes on after the app's
    Quit (``chat_trust_restart``): Approve for me picked in it, ``""`` for one set for All chats.
    Any other mode ends that one, so it has nothing to note."""
    for other in list(state._slots.values()):
        ours = getattr(other, "_panel_mode", None) is not None
        if ours and _session_of(other) == _session_of(slot):
            other._panel_mode = mode


def keep_own_mode(state: Any, slot: Any, mode: str) -> None:
    """The owner's pick of *mode* in *slot*'s own chat is finished. The one writer of
    ``_ChatSlot._own_mode``: any write of a mode clears it (``chat_trust_restart.clear_own_mode``).
    """
    key = _session_of(slot)
    for sharing in list(state._slots.values()):
        if _session_of(sharing) == key:
            sharing._own_mode = mode


def _set_own_pick(state: Any, slot: Any, own: bool) -> None:
    from kiro_crew.dashboard.chat_trust_restart import note_trust_changed
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    key = effective_session_key(slot)
    changed = False
    for sharing in list(state._slots.values()):
        if effective_session_key(sharing) == key and sharing._mode_own_pick != own:
            sharing._mode_own_pick = own
            changed = True
    if changed:
        note_trust_changed()


def all_chats_targets(
    state: DashboardState, pressed: Any = None, *, own_picks: bool = True
) -> list[Any]:
    """The open chats All chats reaches: plain chats the owner drives, own picks included.

    Not an app's chat, a worker that follows its creator, a crewmate chat its
    Profile seeds, a Crew Mode card's scoped trust, or any chat that is not the
    owner's (cron, channel, Slack-linked, unattended: ``slot_is_owners``).
    *own_picks* False also leaves every chat with its own pick (the old-YOLO move
    at boot, which no press asked for). *pressed* (the chat the pill was pressed
    in) is one of them like any other. A chat no list has yet (``ready_worker.unlisted``)
    is not open: the panel's next chat is dropped by the press, not switched.
    """
    from kiro_crew.dashboard.deny_override import slot_is_owners
    from kiro_crew.dashboard.ready_worker import unlisted

    out = []
    unlisted_keys = unlisted(state)
    for key, slot in list(state._slots.items()):
        if key in unlisted_keys or not slot_is_owners(slot):
            continue
        if (
            getattr(slot, "_posture_inherited", False)
            or getattr(slot, "_member_approval_seeded", False)
            or getattr(slot, "_trust_card_scoped", False)
        ):
            continue
        if not own_picks and getattr(slot, "_mode_own_pick", False) is True:
            continue
        out.append(slot)
    return out


async def _write_default(
    mode: str,
    still: Callable[[], bool] | None = None,
    expected: str | None = None,
    audit: Callable[[], None] | None = None,
) -> bool | None:
    """Write the All chats default. Returns whether its directory sync was confirmed.

    A write that fails raises and changes nothing. Once the file is replaced the
    mode is in force; a directory sync the disk then refused answers False, so
    the caller goes on and says the change may not be saved, instead of
    reporting a failure for a write that landed.

    *still*, when given, is asked under the config lock right before the write:
    False leaves the file unchanged and answers None, so a newer off-switch that
    landed while the write waited for the lock cancels the default too.
    *expected*, when given, is the All chats mode the press saw: a file that holds
    another one under the config lock (a Settings save since) answers None too.
    *audit*, when given, records the write in the worker once the file is replaced, so a
    cancel of the waiting caller still leaves the record of what landed; the worker is
    waited out on a cancel (``drained_to_thread``).
    """
    from kiro_crew.config.loader import update_config_locked
    from kiro_crew.dashboard.chat_utils_awaits import drained_to_thread
    from kiro_crew.dashboard.handlers.agents import _get_config_lock

    superseded = False

    def _mutate(data: dict) -> dict | None:
        nonlocal superseded
        if still is not None and not still():
            superseded = True
            return None
        if expected is not None and _all_chats_in(data) != expected:
            superseded = True
            return None
        section = data.get("dashboard")
        if not isinstance(section, dict):
            from kiro_crew.config.sections_dashboard import dashboard_replacing_non_object

            fresh: dict = {}
            if "dashboard" in data:
                # A non-object ``dashboard`` reads as every default-on preview off.
                fresh = dashboard_replacing_non_object(fresh)
            section = data["dashboard"] = fresh
        section["default_approval_mode"] = all_chats_stored(mode)
        return data

    def _write_durably() -> bool | None:
        from kiro_crew.atomic_write import fsync_dir
        from kiro_crew.config.loader_document import _lock_target
        from kiro_crew.config.loader_locations import config_path

        # Durable before the press is applied or answered: the file and its name,
        # in the directory the locked writer replaced it in (a symlinked config's
        # target, not the data home).
        update_config_locked(mutate=_mutate, fsync=True)
        if superseded:
            return None
        if audit is not None:
            audit()
        try:
            fsync_dir(_lock_target(config_path()).parent)
        except OSError:
            logger.warning("Could not sync the All chats default's directory", exc_info=True)
            return False
        return True

    async with _get_config_lock():
        return await drained_to_thread(_write_durably)


async def approve_for_me_eligible(state: DashboardState, slot: Any) -> bool:
    """Whether *slot* can hold Approve for me now: every check :func:`approve_for_me_on` makes.

    Asked before a press saves Approve for me for a chat (:func:`save_widening`), so
    the record never keeps it for a chat that would refuse it.
    """
    from kiro_crew.dashboard.chat_handlers import _switch_target_busy
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    if not await approve_for_me_applies(state, slot):
        return False
    session_key = effective_session_key(slot)
    provider = state.sessions.get_provider(session_key)
    return not _switch_target_busy(state, slot, session_key, provider)


async def approve_for_me_applies(state: DashboardState, slot: Any) -> bool:
    """Whether Approve for me, picked on *slot*, is in force there: its chat, the policy, the
    profiles and the engine it runs on all allow it. A turn that runs does not count."""
    from kiro_crew.agent_sdk.kas_approve_for_me import engine_supported
    from kiro_crew.dashboard.approve_for_me import (
        approve_for_me_permitted,
        offered_on,
        profile_binds,
    )

    # Imported here: chat_handlers wires the chat_api owners' names at import.
    from kiro_crew.dashboard.chat_handlers import (
        ACP_BACKENDS_APPROVE_FOR_ME,
        AcpProvider,
        _configured_backend_for_slot,
    )
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    session_key = effective_session_key(slot)
    if not (offered_on(slot) and approve_for_me_permitted() and engine_supported()):
        return False
    if profile_binds(session_key, getattr(slot, "agent", "") or ""):
        return False
    provider = state.sessions.get_provider(session_key)
    if isinstance(provider, AcpProvider):
        backend = provider.capabilities.backend
    else:
        backend = await _configured_backend_for_slot(slot)
    return backend in ACP_BACKENDS_APPROVE_FOR_ME


async def approve_for_me_on(
    state: DashboardState, slot: Any, still: Callable[[], bool] | None = None
) -> bool:
    """Turn Approve for me on for *slot* where it can run. Returns whether it did.

    *still* is asked after the eligibility read and before the write: False (a newer
    pick in the chat) leaves it as it is.
    """
    from kiro_crew.dashboard.approve_for_me import approve_for_me_keys
    from kiro_crew.dashboard.chat_handlers import _restart_for_approve_for_me
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    if not await approve_for_me_eligible(state, slot):
        return False
    if still is not None and not still():
        return False
    session_key = effective_session_key(slot)
    keys = approve_for_me_keys(state)
    if session_key in keys:
        return True
    keys.add(session_key)
    if not await _restart_for_approve_for_me(state, slot, session_key):
        keys.discard(session_key)
        return False
    return True


async def record_or_notify(state: DashboardState, yolo_saved: bool = True) -> None:
    """Write the kept-chats record before a mode pick is answered.

    A write that fails (``record_acknowledged`` False: no signing key, a full
    disk) raises the not-saved safety notice, as a grant write the disk refused
    does (``finish_approval_change``): the mode is on, a restart may not keep it.
    *yolo_saved* is whether the pick's own per-chat YOLO writes held
    (``chat_yolo.Saved``), so another chat's later write cannot clear it.
    """
    from kiro_crew import kept_grants
    from kiro_crew.dashboard.chat_trust_restart import record_acknowledged

    # The chats record, and the per-chat YOLO record the pick may have written.
    saved = await asyncio.to_thread(record_acknowledged, state)
    if not (saved and yolo_saved):
        state.notify(
            "safety", "An approval-mode change may not be saved to disk", kept_grants.NOT_SAVED
        )


async def all_chats_plan(
    state: DashboardState,
    pressed: Any = None,
    pressed_seen: int | None = None,
    *,
    own_picks: bool = True,
) -> list[tuple[Any, int]]:
    """The chats an All chats press reaches, each with the pick count it was read at.

    Read once, before the press saves anything (:func:`save_widening`), so the
    chats it saves are the ones it applies to, and a pick that begins in one of
    them after this read (``begin_pick``, a pick for every chat included) is newer
    and wins (:func:`apply_all_chats`). The pressed chat's count is the one read
    when the press arrived (*pressed_seen*). A crewmate chat its Profile has not
    seeded yet (a restored one, before its first turn) is still the crewmate's:
    its Profile, not All chats, sets it, so it is neither saved nor applied.
    """
    from kiro_crew.dashboard.chat_trust_restart import _profile_modes

    gens = _pick_gens(state)
    targets = [
        (
            slot,
            (
                pressed_seen
                if slot is pressed and pressed_seen is not None
                else gens.get(_session_of(slot), 0)
            ),
        )
        for slot in all_chats_targets(state, pressed, own_picks=own_picks)
    ]
    crewmates = await asyncio.to_thread(
        _profile_modes,
        [slot for slot, _ in targets if not getattr(slot, "_member_approval_seeded", False)],
    )
    return [(slot, seen) for slot, seen in targets if slot.key not in crewmates]


def plan_pick(
    state: Any, plan: list[tuple[Any, int]], also: Callable[[], bool] | None = None
) -> Pick:
    """The :class:`Pick` an All chats press saves under: newest while no planned chat moved.

    Its ``is_newest()`` holds while every chat in *plan* still has the pick count the
    plan read, so a pick that began in one of them since is never overwritten by
    the press's saved entries (:func:`save_widening`).
    """
    gens = _pick_gens(state)

    def _newest() -> bool:
        return all(gens.get(_session_of(slot), 0) == seen for slot, seen in plan) and (
            also is None or also()
        )

    return Pick(lambda: None, _newest, None)


async def apply_all_chats(
    state: DashboardState,
    mode: str,
    pressed: Any = None,
    pressed_seen: int | None = None,
    *,
    saved: Pick | None = None,
    plan: list[tuple[Any, int]] | None = None,
    saved_keys: set[str] | None = None,
    still: Callable[[], bool] | None = None,
    ends_yolo: bool = True,
    caller: str = _SEL_CALLER,
) -> int:
    """Put every chat All chats reaches on *mode*. Returns how many changed.

    Each chat goes through the picker's own write (``apply_approval_mode``) as an
    owner's press, so its workers, its stored session policy and its waiting
    cards follow exactly as they do for a pick in that chat. *plan* is the press's
    :func:`all_chats_plan`, read before it saved (read now when absent); *saved*
    holds the record entries saved for it (:func:`save_widening`), released before
    the final write so the record keeps what the chats took; *saved_keys*, when
    given, are the only chats Approve for me may turn on in (the ones saved first),
    and every other one stays on Normal; *still*, asked with each chat's own check,
    stops the rest once it answers False; *ends_yolo* is ``apply_approval_mode``'s.
    """
    from kiro_crew.dashboard.approve_for_me import approve_for_me_keys
    from kiro_crew.dashboard.chat_handlers import apply_approval_mode
    from kiro_crew.dashboard.chat_trust_restart import drop_proposals, note_trust_changed

    applied = 0
    yolo_saved = chat_yolo.Saved()
    gens = _pick_gens(state)
    targets = plan if plan is not None else await all_chats_plan(state, pressed, pressed_seen)
    for slot, seen in targets:
        base = "normal" if mode == "approve_for_me" else mode

        def _still_follows(target: Any = slot, seen: int = seen) -> bool:
            # Asked before each write: a pick that started in this chat since
            # the list was read (``begin_pick``) is newer, and wins.
            return (
                state._slots.get(target.key) is target
                and gens.get(_session_of(target), 0) == seen
                and (still is None or still())
            )

        if not _still_follows():
            continue
        # Saved and about to write: a pick that began in this chat before now is
        # older than the press, so it never lands over it (``Pick.is_newest``).
        claims = _press_claims(state)
        claim_key = _session_of(slot)
        claims[claim_key] = claims.get(claim_key, 0) + 1
        # Its saved entries go with it, so the record never keeps an older Trust
        # the press overtook; the press's own saved entries stay. Off the loop:
        # the drop waits on the chats record writer's lock.
        await asyncio.to_thread(
            drop_proposals,
            state,
            claim_key,
            keep=saved.saved_entries() if saved else (),
            still=_still_follows,
        )
        if not _still_follows():
            # A pick in this chat, or a closed chat, while the drop waited: it decides.
            continue

        if (
            mode == "approve_for_me"
            and _session_of(slot) in approve_for_me_keys(state)
            and not _holds_trust(slot)
        ):
            # Already on Approve for me: the Normal write below would end it, and a
            # running turn could not take it back. It counts as applied.
            note_own_pick(state, slot, False)
            applied += 1
            continue

        try:
            answer = await apply_approval_mode(
                state,
                mode=base,
                slot=slot,
                slot_key=slot.key,
                request_app="",
                cron_creator="",
                audit_caller=lambda _label: caller,
                still_live=_still_follows,
                owner_set=True,
                ends_yolo=ends_yolo,
            )
        except Exception:
            logger.warning("All chats could not set the mode of %s", slot.key, exc_info=True)
            continue
        if answer.status != 200 or not _still_follows():
            continue
        await asyncio.to_thread(
            chat_yolo.end,
            _session_of(slot),
            reason="all_chats",
            unless=lambda: not _still_follows(),
            saved=yolo_saved,
        )
        if (
            mode == "approve_for_me"
            and (saved_keys is None or slot.key in saved_keys)
            and _still_follows()
            and not await approve_for_me_on(state, slot, _still_follows)
        ):
            # Falls back to Normal where Approve for me cannot run.
            pass
        if _still_follows():
            # The chat follows All chats from now on, unless a newer pick in it
            # won meanwhile.
            note_own_pick(state, slot, False)
        applied += 1
    if saved is not None:
        from kiro_crew.dashboard.chat_utils_awaits import drained_to_thread

        await drained_to_thread(saved.release)  # off the loop, as every press release
    note_trust_changed()
    # Written before the press is answered, as a pick in one chat is (``after_pick``).
    await record_or_notify(state, yolo_saved.ok)
    state.push_slots_update()
    return applied


def _holds_trust(slot: Any) -> bool:
    """Whether *slot* also holds a Trust, a Reads or a scoped trust, which outranks Approve for me."""
    from kiro_crew.dashboard.slot_projection import live_trust_scope

    return (
        getattr(slot, "_trust", False) is True
        or getattr(slot, "_trust_reads", False) is True
        or bool(live_trust_scope(slot))
    )


def _session_of(slot: Any) -> str:
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    return effective_session_key(slot)


async def api_all_chats_mode(request: web.Request) -> web.Response:
    """POST /api/chat/all-chats-mode: the picker's All chats pill (module docstring)."""
    from kiro_crew.approval_mode_policy import session_mode_permitted
    from kiro_crew.dashboard.chat_handlers import read_bounded_json

    # Read once: a second read after a removal would answer None, the owner's no-fence.
    still = teammate_admission(request)
    denied = _owner_only(request, "all_chats_owner_only", teammate=still is not None)
    if denied is not None:
        return denied
    # A teammate's press is rechecked at each write, under that write's own lock.
    press = _Press(still, teammate_caller(_SEL_CALLER, request))
    state: DashboardState = request.app["state"]
    body, err = await read_bounded_json(request)
    if err is not None:
        return err
    assert body is not None
    # Before the policy is asked, so one that denies the mode from here on is newer.
    order = late_press.arrive()
    mode = body.get("mode")
    if mode not in ALL_CHATS_MODES and mode != ALL_CHATS_OFF:
        return web.json_response(
            {"ok": False, "error": "unknown mode", "code": "unknown_approval_mode"}, status=400
        )
    if mode not in ("normal", ALL_CHATS_OFF) and not session_mode_permitted(mode):
        return web.json_response(
            {"ok": False, "error": "mode disabled by policy", "code": "mode_disabled_by_policy"},
            status=403,
        )
    if chat_yolo.scope() == chat_yolo.SCOPE_GATEWAY:
        # The picker is locked while the gateway is in YOLO: Settings turns it off.
        return web.json_response(
            {"ok": False, "error": "YOLO is on for the whole gateway", "code": "gateway_yolo_on"},
            status=409,
        )
    if mode == ALL_CHATS_OFF:
        return await _take_press(state, mode, body, order, press)
    presses = late_press.modes_for_every_chat(state)
    presses[order] = False
    answer: web.Response | None = None
    try:
        answer = await _take_press(state, mode, body, order, press)
        return answer
    finally:
        # One that broke off with an error, perhaps after its mode was written, counts.
        if answer is not None and answer.status != 200:
            del presses[order]


async def _take_press(
    state: DashboardState, mode: str, body: dict, order: int, press: _Press
) -> web.Response:
    """An All chats press past its first checks. *order*: when it came in."""
    raw_slot = body.get("slot")
    # Every chat's pick count now, before the press awaits anything.
    arrived = dict(_pick_gens(state))
    pressed = state._slots.get(raw_slot) if isinstance(raw_slot, str) and raw_slot else None
    seen = arrived.get(_session_of(pressed), 0) if pressed is not None else None
    from kiro_crew.config.loader import overlay_pins

    if await asyncio.to_thread(overlay_pins, "dashboard", "default_approval_mode"):
        # config.local.json merges over config.json, so a press written to
        # config.json would not take effect: refused before anything is cancelled
        # or written (the Settings save's ``config_overlay_owned`` answer).
        return web.json_response(
            {
                "ok": False,
                "error": "dashboard.default_approval_mode is set in config.local.json, "
                "which overrides All chats. Change or remove it there.",
                "code": "all_chats_overlay_owned",
            },
            status=409,
        )
    from kiro_crew.dashboard import owed_tabs, pending_modes, tab_waits

    if mode != ALL_CHATS_OFF and not await pending_modes.until_read(
        state, owed_tabs.CHANGE_WAIT_SECONDS
    ):
        return tab_waits.sessions_loading()
    # One press at a time, saved and applied whole: a newer press never finishes
    # before an older one is still writing its chats.
    shown = body.get("shown")
    async with _all_chats_lock(state):
        if isinstance(shown, str):
            # The picker sends the All chats mode it displayed. Another window may
            # have changed it since, so a press that read a stale mode applies none.
            current = await asyncio.to_thread(_all_chats_now)
            if shown != current:
                return await _changed_response(current)
        expected = shown if isinstance(shown, str) else None
        from kiro_crew.dashboard.chat_utils_awaits import run_to_completion

        try:
            # Whole, from the drop through the chats: a cancel waits for it, so the
            # saved default, the record and the live chats never part.
            if mode == ALL_CHATS_OFF:
                return await run_to_completion(_press_off(state, pressed, expected, press))
            return await run_to_completion(
                _press_all_chats(
                    state, mode, pressed, seen, expected, press, arrived=arrived, order=order
                )
            )
        finally:
            if press.undo and not press.landed:
                # A drop of the old-YOLO move whose default never landed is put back.
                await _restore_move(state, press.undo)


def _access_ended() -> web.Response:
    """``deny_override.teammate_access_ended``."""
    from kiro_crew.dashboard.deny_override import teammate_access_ended

    return teammate_access_ended()


class _Press:
    """Who pressed All chats and what the press dropped: :meth:`check` rechecks a
    teammate's admission at each write, *caller* names them in the audit, *undo* is what
    the drop of the old-YOLO move changed, and *landed* is filled once the default is
    written."""

    def __init__(self, still: Callable[[], bool] | None = None, caller: str = _SEL_CALLER) -> None:
        self._still, self.caller = still, caller
        self.undo: list[Any] = []
        self.landed: list[bool] = []
        self._ended = False

    @property
    def still(self) -> Callable[[], bool] | None:
        """The check each write asks, or ``None`` for the owner's press."""
        return None if self._still is None else self.check

    def check(self) -> bool:
        """The teammate's admission now; a no is kept, so the write it refused reads as
        refused for lost access even if they are admitted again a moment later."""
        if self._still is not None and not self._still():
            self._ended = True
        return not self._ended

    def ended(self) -> bool:
        """Whether a write of this press was refused because the teammate's access ended."""
        return self._ended

    def audit(self, operation: str, outcome: str, pressed: Any) -> Callable[[], None]:
        """The press's SEL record, made by the worker once the default is written."""

        def record() -> None:
            self.landed.append(True)
            from kiro_crew.sel import sel

            try:
                sel().log_api_access(
                    caller=self.caller,
                    operation=operation,
                    outcome=outcome,
                    resources=getattr(pressed, "key", ""),
                )
            except Exception:
                logger.warning("SEL audit failed for %s", operation, exc_info=True)

        return record


_MOVE_RERUN_ATTR = "_yolo_move_reruns"


async def _restore_move(state: Any, undo: list[Any]) -> None:
    """Put back an old-YOLO move dropped for a write that did not land. Never raises.

    A move put back after the boot already looked for one still runs this boot: its
    run is started here and waits for the All chats lock the caller holds."""
    from kiro_crew import kept_grants
    from kiro_crew.dashboard import yolo_migration
    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion

    def _put_back() -> tuple[bool | None, bool]:
        back = yolo_migration.restore(undo)
        return back, bool(back) and yolo_migration.pending()

    async def _whole() -> None:
        back, owed = await asyncio.to_thread(_put_back)
        if back is False:  # None: superseded
            state.notify(
                "safety", "An approval-mode change may not be saved to disk", kept_grants.NOT_SAVED
            )
        elif owed:
            runs = getattr(state, _MOVE_RERUN_ATTR, None)
            if not isinstance(runs, set):
                runs = set()
                setattr(state, _MOVE_RERUN_ATTR, runs)
            run = asyncio.ensure_future(yolo_migration.apply_pending(state))
            runs.add(run)
            run.add_done_callback(runs.discard)

    try:
        # One task, waited out whole: a cancel cannot fall between the put-back and the
        # run it owes this boot.
        await run_to_completion(_whole())
    except Exception:
        logger.warning("Could not put the old YOLO's move back", exc_info=True)


def _all_chats_in(data: dict) -> str:
    """The All chats mode a raw config document holds, as the loader reads it."""
    from kiro_crew.config.loader_builders import _default_approval_mode_from
    from kiro_crew.config.sections_dashboard import all_chats_choice

    section = data.get("dashboard")
    raw = section.get("default_approval_mode") if isinstance(section, dict) else None
    return all_chats_choice(_default_approval_mode_from(raw))


def _all_chats_now() -> str:
    """The All chats mode as ``GET /api/dashboard/config`` names it: ``off`` or a mode."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.sections_dashboard import all_chats_choice

    return all_chats_choice(KiroCrewConfig.load().dashboard.default_approval_mode)


def _all_chats_lock(state: Any) -> asyncio.Lock:
    lock = getattr(state, _ALL_CHATS_LOCK_ATTR, None)
    if not isinstance(lock, asyncio.Lock):
        lock = asyncio.Lock()
        setattr(state, _ALL_CHATS_LOCK_ATTR, lock)
    return lock


async def _changed_response(current: str | None = None) -> web.Response:
    """409 ``all_chats_changed``: the press saw another All chats mode than the one in force."""
    return web.json_response(
        {
            "ok": False,
            "error": "All chats changed since the picker read it",
            "code": "all_chats_changed",
            "mode": current if current is not None else await asyncio.to_thread(_all_chats_now),
        },
        status=409,
    )


async def _press_off(
    state: DashboardState, pressed: Any, expected: str | None = None, press: _Press | None = None
) -> web.Response:
    """The lit pill pressed again: All chats off; new chats open on Normal, no chat changes."""
    from kiro_crew import kept_grants
    from kiro_crew.dashboard import yolo_migration
    from kiro_crew.dashboard.chat_utils_awaits import drained_to_thread

    press = press or _Press()
    # Newer than an old-YOLO move still waiting for the chats: it never runs. A drop
    # the disk refused would let a restart turn All chats back on as Trust after
    # this Off was answered, so the Off is refused and nothing is written.
    if not await drained_to_thread(yolo_migration.cancel, press.undo):
        return not_saved_response()
    try:
        # False: the file is replaced (Off is in force) but its directory sync was
        # refused, so the answer says it may not be saved.
        wrote = await _write_default(
            ALL_CHATS_OFF,
            still=press.still,
            expected=expected,
            audit=press.audit(f"all_chats_mode:{ALL_CHATS_OFF}", "disabled", pressed),
        )
        if wrote is None and press.ended():
            return _access_ended()
        if wrote is None and expected is not None:
            return await _changed_response()
        # Nor does an earlier press go on to raise chats that are not back yet, once Off is in
        # force: the All chats lock held here kept it from them until now.
        late_press.forget(state, WIDENING_MODES)
        saved = bool(wrote)
        if not saved:
            state.notify(
                "safety", "An approval-mode change may not be saved to disk", kept_grants.NOT_SAVED
            )
    except Exception:
        logger.warning("Could not turn All chats off", exc_info=True)
        return web.json_response(
            {"ok": False, "error": "could not save", "code": "all_chats_write_failed"},
            status=500,
        )
    return web.json_response(
        {"ok": True, "mode": ALL_CHATS_OFF, "applied": 0, "later": 0, "saved": saved}
    )


async def _press_all_chats(
    state: DashboardState,
    mode: str,
    pressed: Any,
    pressed_seen: int | None,
    expected: str | None = None,
    press: _Press | None = None,
    *,
    arrived: dict[str, int] | None = None,
    order: int | None = None,
) -> web.Response:
    """Save and apply one press. *order*, *arrived*: its place and the pick counts when it
    came in, so a pick made while the press waited is newer than it and keeps its chat."""
    from kiro_crew.dashboard import yolo_migration
    from kiro_crew.dashboard.chat_utils_awaits import drained_to_thread

    press = press or _Press()
    # Newer than an old-YOLO move still waiting for the chats: it never runs. A drop
    # the disk refused would let a restart move every chat to Trust over this press,
    # so the press is refused, as Off is, before anything is saved or written.
    if not await drained_to_thread(yolo_migration.cancel, press.undo):
        return not_saved_response()
    bots = await late_press.bots_chats(state, mode)
    # No await before the plan lists its chats: a chat that comes back is in the plan, or
    # it is one of those the late press looks after.
    late = late_press.begin(state, mode, bots, arrived, order, press.still, press.caller)
    answer: web.Response | None = None
    try:
        plan = await all_chats_plan(state, pressed, pressed_seen)
        if arrived is not None:
            # A chat that came back since a mode was set for every chat has no pick to show it.
            replaced = late_press.every_chat_since(state, late.order)
            plan = [
                (slot, seen)
                for slot, seen in plan
                if not replaced and seen == arrived.get(_session_of(slot), 0)
            ]
        if expected is not None and await asyncio.to_thread(_all_chats_now) != expected:
            # Changed while the press waited: refused with nothing saved, so a crash here
            # brings no entry back. The write asks again, under the config lock.
            answer = await _changed_response()
            return answer
        saved = plan_pick(state, plan, also=press.still)
        keeps = await _save_plan(state, mode, plan, saved)
        if keeps is None:
            # Saved before it takes effect: nothing is written while the disk refuses.
            refused = press.still is not None and not press.check()
            answer = _access_ended() if refused else not_saved_response()
            return answer
        try:
            answer = await _press_saved(
                state, mode, pressed, plan, saved, keeps, late, expected, press
            )
            return answer
        finally:
            # Off the loop: a release that narrows the record unlinks it.
            await drained_to_thread(saved.release)
    finally:
        if answer is None:
            # Broken off with an error, perhaps after its mode was written: no older press
            # goes on over it.
            late_press.forget(state)
        if answer is None or answer.status != 200:
            # Its saved entries are released by now. The chats still to come get theirs back,
            # and only then is the record written, before the refusal is answered.
            late_press.refused(state, late)
            await record_or_notify(state)


async def _save_plan(
    state: DashboardState, mode: str, plan: list[tuple[Any, int]], saved: Pick
) -> set[str] | None:
    """Put *mode* for *plan*'s chats in the chats record. Their keys, ``None`` when the disk
    did not take it."""
    keeps = [slot for slot, _ in plan]
    if mode == "approve_for_me":
        # Only the chats that can hold it: every other one falls back to Normal.
        keeps = [slot for slot in keeps if await approve_for_me_eligible(state, slot)]
    if not await save_widening(state, keeps, mode, owner_set=True, pick=saved, own_pick=False):
        return None
    return {slot.key for slot in keeps}


async def press_plan(
    state: DashboardState,
    mode: str,
    plan: list[tuple[Any, int]],
    still: Callable[[], bool],
    caller: str = _SEL_CALLER,
) -> int | None:
    """Put *plan*'s chats on *mode* for an All chats press answered earlier. How many
    changed; ``None``, with no chat changed, when the disk did not take it, a mode was picked
    in one of them meanwhile or *still*, whether the press stands, turned False. *caller*
    names who pressed in the audit. Under the All chats lock.

    A press is refused while YOLO is on for the whole gateway, so one that is on now is
    newer and stays."""
    from kiro_crew.dashboard.chat_utils_awaits import drained_to_thread

    saved = plan_pick(state, plan, also=still)
    keeps = await _save_plan(state, mode, plan, saved)
    if keeps is None:
        return None
    try:
        return await apply_all_chats(
            state,
            mode,
            saved=saved,
            plan=plan,
            saved_keys=keeps,
            still=still,
            ends_yolo=False,
            caller=caller,
        )
    finally:
        # Off the loop: a release that narrows the record unlinks it.
        await drained_to_thread(saved.release)


async def _press_saved(
    state: DashboardState,
    mode: str,
    pressed: Any,
    plan: list[tuple[Any, int]],
    saved: Pick,
    saved_keys: set[str],
    late: late_press.LatePress,
    expected: str | None = None,
    press: _Press | None = None,
) -> web.Response:
    press = press or _Press()
    try:
        # False: the mode is in force but its directory sync was refused.
        wrote = await _write_default(
            mode,
            still=press.still,
            expected=expected,
            audit=press.audit(f"all_chats_mode:{mode}", "enabled", pressed),
        )
        if wrote is None and press.ended():
            return _access_ended()
        if wrote is None and expected is not None:
            # A Settings save changed All chats after the press read it: no chat
            # takes this press.
            return await _changed_response()
        written = bool(wrote)
        if not written:
            from kiro_crew import kept_grants

            state.notify(
                "safety", "An approval-mode change may not be saved to disk", kept_grants.NOT_SAVED
            )
    except Exception:
        logger.warning("Could not save the All chats mode", exc_info=True)
        return web.json_response(
            {"ok": False, "error": "could not save", "code": "all_chats_write_failed"},
            status=500,
        )
    await late_press.in_force(state, late)
    yolo_saved = chat_yolo.Saved()
    await asyncio.to_thread(late_press.end_own_yolo, state, late, yolo_saved)
    if not yolo_saved.ok:
        await record_or_notify(state, False)
    applied = await apply_all_chats(
        state,
        mode,
        pressed,
        saved=saved,
        plan=plan,
        saved_keys=saved_keys,
        still=press.still,
        caller=press.caller,
    )
    return web.json_response(
        {
            "ok": True,
            "mode": mode,
            "applied": applied,
            "later": late.count,
            "saved": written,
        }
    )


async def cancel_old_yolo_move(state: Any) -> None:
    """YOLO was turned off: an old picker YOLO's pending move to Trust never runs.

    Under the All chats lock, as the move runs (``yolo_migration.apply_pending``),
    so the Off either follows a move already done or drops one not yet applied.
    A drop the disk refused raises the not-saved notice. Never raises.
    """
    from kiro_crew import kept_grants
    from kiro_crew.dashboard import yolo_migration

    try:
        async with _all_chats_lock(state):
            saved = await asyncio.to_thread(yolo_migration.cancel)
        if not saved:
            state.notify(
                "safety", "An approval-mode change may not be saved to disk", kept_grants.NOT_SAVED
            )
    except Exception:
        logger.warning("Could not cancel the old YOLO's move to Trust", exc_info=True)


_YOLO_SCOPE_LOCK_ATTR = "_yolo_scope_lock"


async def set_yolo_scope(
    state: DashboardState, scope: str, *, source: str = "dashboard", off_fence: int | None = None
) -> str:
    """Move YOLO to *scope*. Returns ``""`` or an error code. MAY BLOCK briefly.

    *off_fence* is ``SafetyOverride.off_epoch`` as read when the request arrived: a
    move to the whole gateway is refused after an off-switch that ran since.

    Moves run one at a time, in the order they arrive, so an older move never
    finishes over a newer one (an older Whole gateway arming after a newer Off).
    """
    lock = getattr(state, _YOLO_SCOPE_LOCK_ATTR, None)
    if not isinstance(lock, asyncio.Lock):
        lock = asyncio.Lock()
        setattr(state, _YOLO_SCOPE_LOCK_ATTR, lock)
    async with lock:
        return await _set_yolo_scope(state, scope, source=source, off_fence=off_fence)


async def _set_yolo_scope(
    state: DashboardState, scope: str, *, source: str, off_fence: int | None
) -> str:
    from kiro_crew.dashboard.chat_handlers import apply_approval_mode, finish_approval_change
    from kiro_crew.safety_override import safety_override, yolo_policy_permits

    if scope != chat_yolo.SCOPE_OFF and not yolo_policy_permits():
        return "mode_disabled_by_policy"
    saved = chat_yolo.Saved()
    if scope == chat_yolo.SCOPE_GATEWAY:
        # The picker's own all-chats YOLO write: it arms the gateway grant and
        # answers every waiting card a live YOLO would not have drawn. Armed
        # before the chats' own grants end, so no chat drops out of YOLO between.
        answer = await apply_approval_mode(
            state,
            mode="yolo",
            slot=None,
            slot_key=None,
            request_app="",
            cron_creator="",
            audit_caller=lambda _label: f"{source}:yolo_scope",
            owner_set=True,
            off_fence=off_fence,
        )
        if answer.status != 200:
            # 409 is the arm an off-switch overtook (``off_fence``).
            if answer.status == 409:
                return chat_yolo.YOLO_OFF_CODE
            return "mode_disabled_by_policy" if answer.status == 403 else "activation_refused"
        await asyncio.to_thread(chat_yolo.set_available, False, reason="scope_gateway", saved=saved)
        # Approve for me ended in every chat: on disk before the answer, with what the others
        # hold or kept.
        await record_or_notify(state)
    else:
        # Always, grant or none: an off before the boot restored a kept grant must
        # drop its record and fence the restore (``SafetyOverride.deactivate``).
        await asyncio.to_thread(safety_override().deactivate, source)
        if scope == chat_yolo.SCOPE_OFF:
            await cancel_old_yolo_move(state)
        if not await asyncio.to_thread(
            chat_yolo.set_available,
            scope == chat_yolo.SCOPE_CHAT,
            reason=f"scope_{scope}",
            saved=saved,
        ):
            # Saved before it is on: a write the disk refused, or an off since, left it off.
            await finish_approval_change(state)
            return "activation_refused"
    await finish_approval_change(state)
    if not saved.ok:
        from kiro_crew import kept_grants

        # The scope is in force; a restart may not keep it.
        state.notify("safety", "A YOLO setting may not be saved to disk", kept_grants.NOT_SAVED)
    return ""


async def api_yolo_scope(request: web.Request) -> web.Response:
    """POST /api/chat/yolo-scope: Settings > Security's YOLO card (module docstring)."""
    from kiro_crew.dashboard.chat_handlers import read_bounded_json

    denied = _owner_only(request, "yolo_scope_owner_only")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    from kiro_crew.safety_override import safety_override

    # Before any wait: an off-switch that lands first wins over this move.
    off_fence = safety_override().off_epoch
    body, err = await read_bounded_json(request)
    if err is not None:
        return err
    assert body is not None
    scope = body.get("scope")
    if scope not in chat_yolo.SCOPES:
        return web.json_response(
            {"ok": False, "error": "unknown scope", "code": "unknown_yolo_scope"}, status=400
        )
    code = await set_yolo_scope(state, scope, off_fence=off_fence)
    if code:
        return web.json_response(
            {"ok": False, "error": code, "code": code},
            status={"mode_disabled_by_policy": 403, chat_yolo.YOLO_OFF_CODE: 409}.get(code, 503),
        )
    return web.json_response({"ok": True, "scope": chat_yolo.scope()})


async def chat_yolo_pick(
    state: DashboardState,
    slot: Any,
    *,
    owner_set: bool,
    audit_caller: Callable[[str], str],
    pick: Pick = _NO_PICK,
    admitted: Callable[[], bool] | None = None,
) -> web.Response:
    """Turn on *slot*'s own YOLO (the picker's red YOLO item while YOLO is per chat).

    *pick* is this request's :func:`begin_pick`: the grant is refused once a newer
    pick in the chat began, so an older YOLO request never undoes a newer pick.
    *admitted*, a Shared Crew teammate's admission, is asked with it in the arm.
    """
    from kiro_crew.dashboard.chat_handlers import (
        _audit_yolo_override,
        _sweep_pending_approvals,
        end_approve_for_me,
        finish_approval_change,
    )
    from kiro_crew.dashboard.chat_trust_restart import change_pending
    from kiro_crew.dashboard.child_deny_override import sweep_yolo_override_cards
    from kiro_crew.dashboard.deny_override import slot_is_owners
    from kiro_crew.dashboard.kas_workflow_triggers import recheck_step_approvals
    from kiro_crew.safety_override import yolo_policy_permits

    if not owner_set:
        return web.json_response(
            {"ok": False, "error": "only the owner turns on YOLO", "code": "chat_yolo_owner_only"},
            status=403,
        )
    if slot is None or not slot_is_owners(slot):
        return web.json_response(
            {
                "ok": False,
                "error": "YOLO per chat is offered only on a chat you drive here",
                "code": "chat_yolo_not_offered",
            },
            status=409,
        )
    from kiro_crew.dashboard.deny_override import clear_wake_foreign, wake_foreign_writes

    # The owner vouches for the chat as of now: a foreign write after this read keeps
    # its job-wake mark.
    wake_since = None if admitted is not None else wake_foreign_writes(slot)
    session = _session_of(slot)
    yolo_saved = chat_yolo.Saved()
    if not await asyncio.to_thread(
        chat_yolo.arm,
        session,
        slot.key,
        pick=pick.gen or 0,
        current=(pick.is_newest if admitted is None else (lambda: pick.is_newest() and admitted())),
        saved=yolo_saved,
        caller=audit_caller("dashboard:chat_yolo"),
    ):
        if not yolo_policy_permits():
            return web.json_response(
                {"ok": False, "error": "disabled by policy", "code": "mode_disabled_by_policy"},
                status=403,
            )
        return web.json_response(
            {"ok": False, "error": "YOLO could not be turned on", "code": "chat_yolo_refused"},
            status=503,
        )
    if not pick.is_newest():
        # A newer pick in this chat began while this one armed: it decides the mode,
        # so this one touches no own-pick mark and no Approve for me key, and takes
        # back its grant unless a newer pick armed one since.
        await asyncio.to_thread(chat_yolo.end, session, after_pick=pick.gen)
        return web.json_response(
            {"ok": False, "error": "a newer pick ended this YOLO", "code": "chat_yolo_superseded"},
            status=409,
        )
    note_own_pick(state, slot, True)
    sharing = [s for s in list(state._slots.values()) if _session_of(s) == session]
    # YOLO ends Approve for me in the chat, the one it kept over a restart and has not taken
    # back yet included. A Trust or Reads stays under it.
    change_pending(
        state,
        lambda kept: None if (kept.session, kept.mode) == (session, "approve_for_me") else kept,
    )
    await end_approve_for_me(state, sharing)
    # Each rule's stop as saved now and the override switch, read off the loop before
    # the check below: a YOLO sweep answers an override card by them.
    stop_of, deny_enabled = await asyncio.to_thread(_stops_and_override_switch)
    if not chat_yolo.live(session) or not pick.is_newest():
        # A newer pick in this chat (or a deny) ended the grant while this one
        # awaited: its waiting cards are not YOLO's to answer. No await from this
        # check to the end of the sweeps below, so nothing can end it between.
        return web.json_response(
            {"ok": False, "error": "a newer pick ended this YOLO", "code": "chat_yolo_superseded"},
            status=409,
        )
    from kiro_crew.dashboard.effective_mode import chat_yolo_reaches

    # The owner picked YOLO on this chat: its job wakes follow the chat's mode again.
    if wake_since is not None:
        clear_wake_foreign(slot, since=wake_since)
    swept: set[str] = set()

    def _sweep(chats: list[Any], chats_session: str) -> None:
        for s in chats:
            # Only a turn the chat's YOLO reaches: a teammate's, an app's or a card's
            # turn keeps its card, as a live chat YOLO would still draw it.
            if not chat_yolo_reaches(s):
                continue
            _sweep_pending_approvals(state, s, "yolo", audit_caller, stop_of)
            swept.add(s.key)
        # Its sub-agents' override cards wait in the gateway's coordinator, not the chat;
        # a card names its chat, not its run, so none is answered while a run under the
        # chat came from a turn its YOLO does not reach (as for the ordinary cards above).
        if _runs_under_follow_chat_mode(state, chats_session):
            sweep_yolo_override_cards(
                state,
                lambda aid: _audit_yolo_override(audit_caller, aid),
                session=chats_session,
                stop_of=stop_of,
                enabled=deny_enabled,
            )
        sweep_subagent_approvals(state, chats_session, audit_caller)

    _sweep(sharing, session)
    # And the cards already waiting in the chats this one created (``yolo_lineage``).
    for created in list(state._slots.values()):
        if chat_yolo.borrows_from(_session_of(created), session):
            _sweep([created], _session_of(created))
    await finish_approval_change(state)
    # The own-pick mark is in the kept-chats record before the answer, as for any pick.
    await record_or_notify(state, yolo_saved.ok)
    await recheck_step_approvals(swept)
    return web.json_response({"ok": True, "mode": "yolo", "scope": chat_yolo.SCOPE_CHAT})


def _stops_and_override_switch() -> tuple[Callable[..., str], bool]:
    """Each deny rule's stop as saved now, and ``agent.deny_override``. Blocking."""
    from kiro_crew.dashboard.deny_override import deny_override_enabled
    from kiro_crew.security import deny_scope

    return deny_scope.rule_stops_now(), deny_override_enabled()


def _runs_under_follow_chat_mode(state: Any, session: str) -> bool:
    """Whether every live sub-agent run under chat *session* follows the chat's mode.

    A run follows it when the turn its spawn tree started from did
    (``SubagentInfo._deny_follows_chat_mode``, set from
    ``deny_override.SPAWN_FOLLOWS_CHAT_MODE``): never a teammate's, an app's, a card's
    or a channel's turn, whatever the chat runs now. A run whose chain
    up to a chat cannot be read counts as one that does not. No run list: False.
    """
    agents = getattr(getattr(state, "subagents", None), "_agents", None)
    if agents is None:
        return False
    runs = [run for run in list(agents.values()) if not getattr(run, "done", True)]
    by_key = {
        (getattr(run, "conversation_key", "") or f"subagent:{getattr(run, 'id', '')}"): run
        for run in runs
    }
    for run in runs:
        key, seen = str(getattr(run, "parent_session_key", "") or ""), set()
        while key.startswith("subagent:") and key not in seen and key in by_key:
            seen.add(key)
            key = str(getattr(by_key[key], "parent_session_key", "") or "")
        if key.startswith("subagent:") or key == session:
            if not answering_mode.run_follows(run):
                return False
    return True


def sweep_subagent_approvals(
    state: DashboardState, session: str, audit_caller: Callable[[str], str]
) -> int:
    """Approve the ordinary tool cards *session*'s sub-agents wait on. Returns how many.

    A chat's own YOLO reaches its sub-agents, so turning it on answers the cards
    they already wait on in the gateway's coordinator, as turning YOLO on for the
    whole gateway answers every background card. Not an override card (answered
    by :func:`sweep_yolo_override_cards`), not a card only a person may answer under YOLO
    too (``approval_posture.mode_answers_card``), and nothing but a sub-agent's card of this chat whose
    running turn the chat's YOLO reaches (``effective_mode.chat_yolo_reaches``:
    never a teammate's, an app's or a card's turn).
    """
    from kiro_crew.dashboard.approval_posture import mode_answers_card, note_mode_answer
    from kiro_crew.dashboard.effective_mode import chat_yolo_reaches
    from kiro_crew.dashboard.interaction_coordinator import is_override_record
    from kiro_crew.sel import sel

    if not _runs_under_follow_chat_mode(state, session):
        # A card names its chat, not the run that asked: with any run under this
        # chat started from a turn its YOLO does not reach, no card is answered.
        return 0
    answered = 0
    for aid in list(state._approval_futures):
        fut = state._approval_futures.get(aid)
        record = state._pending_approvals.get(aid) or {}
        if fut is None or fut.done() or is_override_record(record):
            continue
        if record.get("source") != "subagent" or not mode_answers_card(record, "yolo"):
            continue
        owner = state._slots.get(str(record.get("slot") or ""))
        if owner is None or _session_of(owner) != session or not chat_yolo_reaches(owner):
            continue
        note_mode_answer(state, aid, "yolo")
        state.resolve_approval(aid, True)
        answered += 1
        try:
            sel().log_api_access(
                caller=audit_caller("dashboard:background"),
                operation="tool_approval:bulk_yolo",
                outcome="approved",
                resources=aid,
            )
        except Exception:
            logger.warning("SEL audit failed for sub-agent approval %s", aid, exc_info=True)
    return answered


async def before_pick(
    state: DashboardState,
    mode: str,
    slot: Any,
    *,
    owner_set: bool,
    audit_caller: Callable[[str], str],
    pick: Pick = _NO_PICK,
    admitted: Callable[[], bool] | None = None,
) -> web.Response | None:
    """``POST /api/chat/mode`` before the pick's first write: the answer, or ``None`` to go on.

    A widening pick (:data:`WIDENING_MODES`) is saved in the chats record first
    (:func:`save_widening`) and refused with 503 when the disk did not take it.
    ``yolo`` while the scope is per chat arms the named chat's own YOLO and never
    the gateway grant; an unnamed chat is refused there.
    """
    if slot is not None:
        await until_kept_is_read(state)
    if mode != "yolo":
        if slot is None:
            # Before this pick for every chat writes anything: an old picker YOLO's pending
            # move to Trust is dropped, or, already running under the All chats lock,
            # finishes first, so this newer pick lands over it.
            await cancel_old_yolo_move(state)
        slots = [slot] if slot is not None else list(getattr(state, "_slots", {}).values())
        from kiro_crew.dashboard.crewmate_approval import seed_before_pick

        await seed_before_pick(state, slots)
        if not await save_widening(
            state, slots, mode, owner_set=owner_set, pick=pick, in_chat=slot is not None
        ):
            return not_saved_response() if pick.is_newest() else superseded_response()
        return None
    # On the loop, as every scope read is: a lapsed timed grant's expiry
    # callback stops background jobs through this loop.
    scope = chat_yolo.scope()
    if scope == chat_yolo.SCOPE_OFF:
        # Off since the route's first check, never handed to the gateway arm: a
        # Settings Off answers yolo_off, a policy deny (or a verdict still
        # resolving, which also reads as Off) answers the policy's own 403.
        caller = audit_caller("dashboard:chat_mode")
        resource = str(getattr(slot, "key", "") or "")
        if chat_yolo.pick_refused_off(scope):
            return await refuse_yolo_off(caller, "mode_change:yolo", resource)
        from kiro_crew.dashboard.chat_handlers import _deny_approval_mode

        return await asyncio.to_thread(
            _deny_approval_mode,
            caller=caller,
            operation="mode_change:yolo",
            mode="yolo",
            resource=resource,
        )
    if scope != chat_yolo.SCOPE_CHAT:
        return None
    if slot is None:
        return web.json_response(
            {"ok": False, "error": "YOLO per chat needs a chat", "code": "slot_required"},
            status=400,
        )
    return await chat_yolo_pick(
        state,
        slot,
        owner_set=owner_set,
        audit_caller=audit_caller,
        pick=pick,
        admitted=admitted,
    )


async def after_pick(
    state: DashboardState, slot: Any, *, owner_set: bool, pick: Pick = _NO_PICK, mode: str = ""
) -> None:
    """After a mode was picked in one chat: end its own YOLO, and mark the pick as its own.

    Only the owner's own pick is the chat's own; any pick in the chat ends its YOLO.
    A pick for every chat (no *slot*) ends every chat's own YOLO, as it ends the
    gateway grant; its policies are re-derived by the change callback. *pick* is
    this pick's :func:`begin_pick`: a grant a newer pick in the chat armed meanwhile
    is left alone, checked under the grant store's lock. *mode* is the mode picked.
    """
    if owner_set and slot is not None and mode not in ("", "yolo") and pick.is_newest():
        keep_own_mode(state, slot, mode)
    # The pick is in force: its saved record entries follow the live state now.
    pick.release()
    yolo_saved = chat_yolo.Saved()
    if slot is None:
        await asyncio.to_thread(chat_yolo.end_all, reason="picked", saved=yolo_saved)
        await record_or_notify(state, yolo_saved.ok)
        return
    from kiro_crew.dashboard.chat_trust_restart import note_trust_changed

    await asyncio.to_thread(chat_yolo.end, _session_of(slot), after_pick=pick.gen, saved=yolo_saved)
    if owner_set and pick.is_newest():
        # A newer pick or an All chats press in the chat since decides its mark.
        note_own_pick(state, slot, True)
    # Approve for me lives in a key set, not a slot flag: record the change now,
    # and write the record before the pick is answered, so a crash right after
    # the answer still restores the mode it acknowledged.
    note_trust_changed()
    await record_or_notify(state, yolo_saved.ok)


async def api_yolo_migration_notice_dismiss(request: web.Request) -> web.Response:
    """POST /api/chat/yolo-migration-notice/dismiss: the owner closed the one-time banner."""
    from kiro_crew.dashboard import yolo_migration

    denied = _owner_only(request, "yolo_migration_owner_only")
    if denied is not None:
        return denied
    if not await asyncio.to_thread(yolo_migration.dismiss):
        # Still owed: the banner shows again, and a close retries.
        return web.json_response(
            {"ok": False, "error": "could not save", "code": "dismiss_not_saved"}, status=500
        )
    request.app["state"].push_slots_update()
    return web.json_response({"ok": True})
