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
  ``{"ok": true, "mode", "applied", "saved"}``, ``saved`` False when the default's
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

All three are the machine owner's own: an app token, an internal caller, a
Shared Crew teammate and a relayed pane are refused.
"""

from __future__ import annotations

import asyncio
import logging
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Callable

from aiohttp import web

from kiro_crew.config.sections_dashboard import ALL_CHATS_OFF, all_chats_stored
from kiro_crew.dashboard import chat_yolo

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

#: The modes the All chats pill takes. YOLO is not one: it is set in Settings.
ALL_CHATS_MODES = ("normal", "trust_reads", "approve_for_me", "trust")

_SEL_CALLER = "dashboard:all_chats"


def _owner_only(request: web.Request, code: str) -> web.Response | None:
    """403 unless the machine owner's own dashboard sent *request*."""
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    if (
        request.get("app")
        or request.get("internal_auth") is True
        or request.headers.get("X-Internal-Secret") is not None
        or relayed_by_pane(request)
        or not is_host_owner_dashboard_request(request)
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


def not_saved_response() -> web.Response:
    """503 for a widening pick refused because its record could not be saved."""
    return web.json_response(
        {"ok": False, "error": "the mode could not be saved; try again", "code": NOT_SAVED_CODE},
        status=503,
    )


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


async def save_widening(
    state: Any,
    slots: list[Any],
    mode: str,
    *,
    owner_set: bool,
    pick: Pick | None = None,
    own_pick: bool | None = None,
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

    release = await asyncio.to_thread(
        propose,
        state,
        slots,
        mode,
        owner_set=owner_set,
        own_pick=own_pick,
        still=None if pick is None else pick.is_newest,
    )
    if release is None:
        return False
    if pick is not None and not pick.is_newest():
        # A newer pick in the chat began while this one saved: it decides the mode.
        release()
        return False
    if pick is None or pick is _NO_PICK:
        release()
    else:
        pick._saved.append(release)
    return True


def begin_pick(state: Any, slot: Any, *, own: bool = False) -> Pick:
    """Mark that a mode pick for *slot*'s session started, before its first write.

    An All chats request in flight compares this per-session count with the one
    it read with its targets (:func:`apply_all_chats`), so a pick made in a chat
    after the press read them is newer and wins. *own* (the owner's pick) also
    marks the chat's own pick now, the mark the chats record keeps for an own
    Normal (``chat_trust_restart``). Returns the undo for a pick that
    is refused: it takes the provisional mark back once every pick sharing it was
    refused, unless one took effect since (:func:`note_own_pick`), and whose
    ``is_newest()`` says no newer pick in the chat began (:func:`after_pick`).
    """
    if slot is None:
        return _begin_unnamed_pick(state)
    gens = _pick_gens(state)
    claims = _press_claims(state)
    key = _session_of(slot)
    mine = gens[key] = gens.get(key, 0) + 1
    claimed = claims.get(key, 0)
    from kiro_crew.dashboard.chat_trust_restart import drop_proposals

    # An older pick's saved Trust for this chat is overtaken now, before this pick
    # writes: this pick's record never keeps it (the older one is refused at apply).
    drop_proposals(state, key)
    holders = _provisional_picks(state)
    # A card pick that took effect never undoes its share: a closed chat's entry goes here.
    open_keys = {_session_of(s) for s in list(getattr(state, "_slots", {}).values())}
    for stale in [k for k in holders if k not in open_keys and k != key]:
        del holders[stale]
    held: set[int] | None = None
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


def _begin_unnamed_pick(state: Any) -> Pick:
    """:func:`begin_pick` for a pick with no chat (every slot): newer in every chat.

    Each open chat's count moves, so an older pick or All chats press in any of them
    yields to it, and every older pick's saved entries go before it writes. Its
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

    return Pick(lambda: None, _newest, None)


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
    _set_own_pick(state, slot, own)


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
    in) is one of them like any other.
    """
    from kiro_crew.dashboard.deny_override import slot_is_owners

    out = []
    for slot in list(state._slots.values()):
        if not slot_is_owners(slot):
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
    mode: str, still: Callable[[], bool] | None = None, expected: str | None = None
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
    """
    from kiro_crew.config.loader import update_config_locked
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
        try:
            fsync_dir(_lock_target(config_path()).parent)
        except OSError:
            logger.warning("Could not sync the All chats default's directory", exc_info=True)
            return False
        return True

    async with _get_config_lock():
        return await asyncio.to_thread(_write_durably)


async def approve_for_me_eligible(state: DashboardState, slot: Any) -> bool:
    """Whether *slot* can hold Approve for me now: every check :func:`approve_for_me_on` makes.

    Asked before a press saves Approve for me for a chat (:func:`save_widening`), so
    the record never keeps it for a chat that would refuse it.
    """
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
        _switch_target_busy,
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
    if backend not in ACP_BACKENDS_APPROVE_FOR_ME:
        return False
    return not _switch_target_busy(state, slot, session_key, provider)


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
    may_raise: bool = True,
    stops: Callable[[str], bool] | None = None,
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
    stops the rest once it answers False. *may_raise* and *stops* bound what reaches
    each chat's workers (``apply_approval_mode``'s cascade).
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
                audit_caller=lambda _label: _SEL_CALLER,
                still_live=_still_follows,
                cascade_may_raise=may_raise,
                cascade_stops=stops,
                owner_set=True,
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
        saved.release()
    note_trust_changed()
    # Written before the press is answered, as a pick in one chat is (``after_pick``).
    await record_or_notify(state, yolo_saved.ok)
    state.push_slots_update()
    return applied


_WAITING_ATTR = "_all_chats_waiting"
_ARRIVING_ATTR = "_all_chats_arriving"
_SETTLED_ATTR = "_all_chats_settled"
_APPLYING_ATTR = "_all_chats_applying"
#: Set in the task of a press while it lowers chats: those writes are its own, no newer pick.
_PRESS_WRITES: ContextVar[bool] = ContextVar("all_chats_press_writes", default=False)


class _WaitingPress:
    """An All chats press made before the kept modes are back (:func:`_hold_press`).

    Made before the press awaits anything, so a chat restored or picked while the press
    is still being saved counts as it does later.
    """

    def __init__(self, state: Any, mode: str) -> None:
        self.mode = mode
        #: Per session, the pick count at the press: a chat with a newer one keeps its pick.
        self.seen = dict(_pick_gens(state))
        #: The chats open at the press, then each one the restore adds. A chat opened
        #: since is newer than the press, which does not reach it.
        self.reach: list[Any] = list(state._slots.values())
        #: The sessions picked since.
        self.since: set[str] = set()
        #: A mode was picked for every chat since: nothing is left for this press.
        self.over = False


def waiting_press(state: Any) -> _WaitingPress | None:
    press = getattr(state, _WAITING_ATTR, None)
    return press if isinstance(press, _WaitingPress) else None


def _open_presses(state: Any) -> list[_WaitingPress]:
    """The press that waits, and the one being saved now."""
    presses = (getattr(state, name, None) for name in (_WAITING_ATTR, _ARRIVING_ATTR))
    return [press for press in presses if isinstance(press, _WaitingPress)]


def note_restored(state: Any, slot: Any) -> None:
    """The restore brought *slot* back: a waiting All chats press reaches it too."""
    for press in _open_presses(state):
        press.reach.append(slot)


def note_pick_after_press(state: Any, slot: Any) -> None:
    """A mode was picked in *slot* (every chat when ``None``): newer than a waiting press."""
    if _PRESS_WRITES.get():
        return
    for press in _open_presses(state):
        if slot is None:
            press.over = True
        else:
            press.since.add(_session_of(slot))
    if slot is None:
        setattr(state, _WAITING_ATTR, None)


def press_waits_for(state: DashboardState, slot: Any) -> bool:
    """Whether a waiting All chats press is to set *slot*, so an older kept mode must not."""
    press = waiting_press(state)
    return (
        press is not None
        and _session_of(slot) not in press.since
        and any(slot is reached for reached in press.reach)
        and slot in all_chats_targets(state)
    )


def _holds_more(state: Any, slot: Any, mode: str) -> bool:
    """Whether *slot* approves more on its own now than *mode* would."""
    from kiro_crew.dashboard.approve_for_me import approve_for_me_keys

    if chat_yolo.live(_session_of(slot)):
        return True
    held = 0
    if _session_of(slot) in approve_for_me_keys(state):
        held = 1
    if _holds_trust(slot):
        held = 2 if getattr(slot, "_trust", False) is not True else 3
    return held > ("normal", "approve_for_me", "trust_reads", "trust").index(mode)


async def _hold_press(
    state: DashboardState, press: _WaitingPress, plan: list[tuple[Any, int]], saved: Pick
) -> None:
    """Keep an All chats press until the kept modes are back (:func:`apply_held_press`).

    Applied now, it would miss the chats not back yet, and a kept Trust restored later
    would stand over it. Until then it only lowers: a chat that approves more than its
    mode takes that mode now, and no chat is raised. The newest press replaces an older one.
    Under the All chats lock.
    """
    from kiro_crew.dashboard.chat_trust_restart import (
        drop_proposals,
        drop_unrestored,
        end_app_picks_below,
    )

    if press.over:
        return
    mode = press.mode
    more = [(slot, seen) for slot, seen in plan if _holds_more(state, slot, mode)]
    lowering = {_session_of(slot) for slot, _ in more}
    press.seen.update((_session_of(slot), seen) for slot, seen in plan)
    setattr(state, _WAITING_ATTR, press)
    drop_unrestored(state)
    # The record follows what the chats hold; a crash now leaves them asking.
    saved.release()
    claims = _press_claims(state)
    own = _PRESS_WRITES.set(True)
    try:
        for slot, seen in plan:
            session = _session_of(slot)
            if mode != "trust":
                end_app_picks_below(state, slot)
            if session in lowering:
                continue  # the write below claims it
            # A pick that began in this chat before the press never lands over it.
            claims[session] = claims.get(session, 0) + 1

            def _unpicked(session: str = session, seen: int = seen) -> bool:
                return _pick_gens(state).get(session, 0) == seen

            await asyncio.to_thread(drop_proposals, state, session, still=_unpicked)
        await apply_all_chats(state, mode, plan=more, may_raise=False)
    finally:
        _PRESS_WRITES.reset(own)


def start_held_press(state: DashboardState) -> None:
    """Start :func:`apply_held_press`; the boot does not wait for it.

    Approve for me may restart a chat, and closing one has no overall time limit. A press
    made meanwhile still comes after this one: it takes its place, or waits for the lock.
    """
    if not _open_presses(state):
        end_press_wait(state)
        return
    task = asyncio.create_task(apply_held_press(state), name="held-all-chats-press")
    setattr(state, _APPLYING_ATTR, task)
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


def held_press_task(state: Any) -> "asyncio.Task[None] | None":
    """The task :func:`start_held_press` started on *state*, if any."""
    task = getattr(state, _APPLYING_ATTR, None)
    return task if isinstance(task, asyncio.Task) else None


async def apply_held_press(state: DashboardState) -> None:
    """The kept modes are back, or will not come: apply the All chats press that waited.

    A chat picked since the press keeps its pick, and
    so do the workers below it. Never raises: a chat it could not set asks for approval.
    """
    async with _all_chats_lock(state):
        press = waiting_press(state)
        try:
            if press is not None:
                plan = await all_chats_plan(state)
                if waiting_press(state) is press:
                    setattr(state, _WAITING_ATTR, None)
                    reach = {id(slot) for slot in press.reach}
                    due = [
                        (slot, press.seen.get(_session_of(slot), 0))
                        for slot, _ in plan
                        if id(slot) in reach and _session_of(slot) not in press.since
                    ]
                    await apply_all_chats(
                        state, press.mode, plan=due, stops=press.since.__contains__
                    )
        except Exception:
            logger.warning("Could not apply the waiting All chats press", exc_info=True)
        finally:
            end_press_wait(state)


def end_press_wait(state: Any) -> None:
    """The restore is over, however it ended: from here a press applies at once."""
    setattr(state, _WAITING_ATTR, None)
    setattr(state, _SETTLED_ATTR, True)


def _press_must_wait(state: Any) -> bool:
    """Whether a press is held: the kept modes are not back, or an older press still waits.

    Without the second, that older press would be applied after this one, and over it.
    """
    from kiro_crew.dashboard.chat_trust_restart import restore_running

    if getattr(state, _SETTLED_ATTR, False):
        return False
    return restore_running(state) or waiting_press(state) is not None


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

    denied = _owner_only(request, "all_chats_owner_only")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    body, err = await read_bounded_json(request)
    if err is not None:
        return err
    assert body is not None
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
    raw_slot = body.get("slot")
    pressed = state._slots.get(raw_slot) if isinstance(raw_slot, str) and raw_slot else None
    # The pressed chat's pick count now, before the press awaits anything.
    seen = _pick_gens(state).get(_session_of(pressed), 0) if pressed is not None else None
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
        if mode == ALL_CHATS_OFF:
            return await _press_off(state, pressed, expected)
        return await _press_all_chats(state, mode, pressed, seen, expected)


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
    state: DashboardState, pressed: Any, expected: str | None = None
) -> web.Response:
    """The lit pill pressed again: All chats off; new chats open on Normal, no chat changes."""
    from kiro_crew import kept_grants
    from kiro_crew.dashboard import yolo_migration
    from kiro_crew.sel import sel

    # Newer than an old-YOLO move still waiting for the chats: it never runs. A drop
    # the disk refused would let a restart turn All chats back on as Trust after
    # this Off was answered, so the Off is refused and nothing is written.
    if not await asyncio.to_thread(yolo_migration.cancel):
        return not_saved_response()
    try:
        # False: the file is replaced (Off is in force) but its directory sync was
        # refused, so the answer says it may not be saved.
        wrote = await (
            _write_default(ALL_CHATS_OFF, expected=expected)
            if expected is not None
            else _write_default(ALL_CHATS_OFF)
        )
        if wrote is None and expected is not None:
            return await _changed_response()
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
    try:
        sel().log_api_access(
            caller=_SEL_CALLER,
            operation=f"all_chats_mode:{ALL_CHATS_OFF}",
            outcome="disabled",
            resources=getattr(pressed, "key", ""),
        )
    except Exception:
        logger.warning("SEL audit failed for turning All chats off", exc_info=True)
    return web.json_response({"ok": True, "mode": ALL_CHATS_OFF, "applied": 0, "saved": saved})


async def _press_all_chats(
    state: DashboardState,
    mode: str,
    pressed: Any,
    pressed_seen: int | None,
    expected: str | None = None,
) -> web.Response:
    from kiro_crew.dashboard import yolo_migration

    # Newer than an old-YOLO move still waiting for the chats: it never runs. A drop
    # the disk refused would let a restart move every chat to Trust over this press,
    # so the press is refused, as Off is, before anything is saved or written.
    if not await asyncio.to_thread(yolo_migration.cancel):
        return not_saved_response()
    held: _WaitingPress | None = None
    if _press_must_wait(state):
        # Decided once, before the first await: the restore may end while this saves.
        from kiro_crew.dashboard.chat_trust_restart import stop_following

        held = _WaitingPress(state, mode)
        setattr(state, _ARRIVING_ATTR, held)
        stop_following(state)  # a chat with a kept mode of its own is one the press reaches
    try:
        return await _press_planned(state, mode, pressed, pressed_seen, expected, held)
    finally:
        setattr(state, _ARRIVING_ATTR, None)


async def _press_planned(
    state: DashboardState,
    mode: str,
    pressed: Any,
    pressed_seen: int | None,
    expected: str | None,
    held: _WaitingPress | None,
) -> web.Response:
    plan = await all_chats_plan(state, pressed, pressed_seen)
    saved = plan_pick(state, plan)
    keeps = [slot for slot, _ in plan]
    if mode == "approve_for_me":
        # Only the chats that can hold it: every other one falls back to Normal.
        keeps = [slot for slot in keeps if await approve_for_me_eligible(state, slot)]
    if not await save_widening(state, keeps, mode, owner_set=True, pick=saved, own_pick=False):
        # Saved before it takes effect: nothing is written while the disk refuses.
        return not_saved_response()
    try:
        return await _press_saved(
            state, mode, pressed, plan, saved, {slot.key for slot in keeps}, expected, held
        )
    finally:
        saved.release()


async def _press_saved(
    state: DashboardState,
    mode: str,
    pressed: Any,
    plan: list[tuple[Any, int]],
    saved: Pick,
    saved_keys: set[str],
    expected: str | None = None,
    held: _WaitingPress | None = None,
) -> web.Response:
    from kiro_crew.sel import sel

    try:
        # False: the mode is in force but its directory sync was refused.
        wrote = await (
            _write_default(mode, expected=expected)
            if expected is not None
            else _write_default(mode)
        )
        if wrote is None and expected is not None:
            # A Settings save changed All chats after the press read it: no chat
            # takes this press, and the record drops the entries it saved now.
            saved.release()
            await record_or_notify(state)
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
    try:
        sel().log_api_access(
            caller=_SEL_CALLER,
            operation=f"all_chats_mode:{mode}",
            outcome="enabled",
            resources=getattr(pressed, "key", ""),
        )
    except Exception:
        logger.warning("SEL audit failed for the All chats mode", exc_info=True)
    if held is not None:
        await _hold_press(state, held, plan, saved)
        applied = len(plan)
    else:
        applied = await apply_all_chats(
            state, mode, pressed, saved=saved, plan=plan, saved_keys=saved_keys
        )
    return web.json_response({"ok": True, "mode": mode, "applied": applied, "saved": written})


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


async def set_yolo_scope(state: DashboardState, scope: str, *, source: str = "dashboard") -> str:
    """Move YOLO to *scope*. Returns ``""`` or an error code. MAY BLOCK briefly.

    Moves run one at a time, in the order they arrive, so an older move never
    finishes over a newer one (an older Whole gateway arming after a newer Off).
    """
    lock = getattr(state, _YOLO_SCOPE_LOCK_ATTR, None)
    if not isinstance(lock, asyncio.Lock):
        lock = asyncio.Lock()
        setattr(state, _YOLO_SCOPE_LOCK_ATTR, lock)
    async with lock:
        return await _set_yolo_scope(state, scope, source=source)


async def _set_yolo_scope(state: DashboardState, scope: str, *, source: str) -> str:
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
        )
        if answer.status != 200:
            return "mode_disabled_by_policy" if answer.status == 403 else "activation_refused"
        await asyncio.to_thread(chat_yolo.set_available, False, reason="scope_gateway", saved=saved)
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
    body, err = await read_bounded_json(request)
    if err is not None:
        return err
    assert body is not None
    scope = body.get("scope")
    if scope not in chat_yolo.SCOPES:
        return web.json_response(
            {"ok": False, "error": "unknown scope", "code": "unknown_yolo_scope"}, status=400
        )
    code = await set_yolo_scope(state, scope)
    if code:
        return web.json_response(
            {"ok": False, "error": code, "code": code},
            status=403 if code == "mode_disabled_by_policy" else 503,
        )
    return web.json_response({"ok": True, "scope": chat_yolo.scope()})


async def chat_yolo_pick(
    state: DashboardState,
    slot: Any,
    *,
    owner_set: bool,
    audit_caller: Callable[[str], str],
    pick: Pick = _NO_PICK,
) -> web.Response:
    """Turn on *slot*'s own YOLO (the picker's red YOLO item while YOLO is per chat).

    *pick* is this request's :func:`begin_pick`: the grant is refused once a newer
    pick in the chat began, so an older YOLO request never undoes a newer pick.
    """
    from kiro_crew.dashboard.chat_handlers import (
        _audit_yolo_override,
        _sweep_pending_approvals,
        end_approve_for_me,
        finish_approval_change,
    )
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
    wake_since = wake_foreign_writes(slot)
    session = _session_of(slot)
    yolo_saved = chat_yolo.Saved()
    if not await asyncio.to_thread(
        chat_yolo.arm,
        session,
        slot.key,
        pick=pick.gen or 0,
        current=pick.is_newest,
        saved=yolo_saved,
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
    await end_approve_for_me(state, sharing)
    # Each rule's stop as saved now, read off the loop before the check below: a
    # YOLO sweep answers an override card by it (``_sweep_pending_approvals``).
    from kiro_crew.security import deny_scope

    stop_of = await asyncio.to_thread(deny_scope.rule_stops_now)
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
    clear_wake_foreign(slot, since=wake_since)
    swept: set[str] = set()
    for s in sharing:
        # Only a turn the chat's YOLO reaches: a teammate's, an app's or a card's
        # turn keeps its card, as a live chat YOLO would still draw it.
        if not chat_yolo_reaches(s):
            continue
        _sweep_pending_approvals(state, s, "yolo", audit_caller, stop_of)
        swept.add(s.key)
    # Its sub-agents' override cards wait in the gateway's coordinator, not the chat;
    # a card names its chat, not its run, so none is answered while a run under the
    # chat came from a turn its YOLO does not reach (as for the ordinary cards below).
    if _runs_under_follow_chat_mode(state, session):
        sweep_yolo_override_cards(
            state,
            lambda aid: _audit_yolo_override(audit_caller, aid),
            session=session,
            stop_of=stop_of,
        )
    sweep_subagent_approvals(state, session, audit_caller)
    await finish_approval_change(state)
    # The own-pick mark is in the kept-chats record before the answer, as for any pick.
    await record_or_notify(state, yolo_saved.ok)
    await recheck_step_approvals(swept)
    return web.json_response({"ok": True, "mode": "yolo", "scope": chat_yolo.SCOPE_CHAT})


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
            if getattr(run, "_deny_follows_chat_mode", False) is not True:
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
) -> web.Response | None:
    """``POST /api/chat/mode`` before the pick's first write: the answer, or ``None`` to go on.

    A widening pick (:data:`WIDENING_MODES`) is saved in the chats record first
    (:func:`save_widening`) and refused with 503 when the disk did not take it.
    ``yolo`` while the scope is per chat arms the named chat's own YOLO and never
    the gateway grant; an unnamed chat is refused there.
    """
    if mode != "yolo":
        if slot is None:
            # Before this pick for every chat writes anything: an old picker YOLO's
            # pending move to Trust is dropped, or, already running under the All
            # chats lock, finishes first, so this newer pick lands over it.
            await cancel_old_yolo_move(state)
        slots = [slot] if slot is not None else list(getattr(state, "_slots", {}).values())
        if not await save_widening(state, slots, mode, owner_set=owner_set, pick=pick):
            if not pick.is_newest():
                return web.json_response(
                    {"ok": False, "error": "a newer pick decides", "code": "pick_superseded"},
                    status=409,
                )
            return not_saved_response()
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
        state, slot, owner_set=owner_set, audit_caller=audit_caller, pick=pick
    )


async def after_pick(
    state: DashboardState, slot: Any, *, owner_set: bool, pick: Pick = _NO_PICK
) -> None:
    """After a mode was picked in one chat: end its own YOLO, and mark the pick as its own.

    Only the owner's own pick is the chat's own; any pick in the chat ends its YOLO.
    A pick for every chat (no *slot*) ends every chat's own YOLO, as it ends the
    gateway grant; its policies are re-derived by the change callback. *pick* is
    this pick's :func:`begin_pick`: a grant a newer pick in the chat armed meanwhile
    is left alone, checked under the grant store's lock.
    """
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
