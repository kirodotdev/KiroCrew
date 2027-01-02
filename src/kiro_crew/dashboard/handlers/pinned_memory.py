"""The gateway half of pinned memory: ``POST /api/pinned-memory``.

:func:`api_pinned_memory` is the ``pinned_memory`` tool's gateway leg: a strict
internal path, answered only for the caller's own attested session. It is the only
writer that adds or removes a chat's pins (:mod:`kiro_crew.pinned_memory`). Bound
through ``mcp_routes._deferred`` so the gateway boot path never imports it.

A pin names an existing memory of the chat's own store and is kept in the
transcript's metadata line. Each pin or unpin also appends one visible ``card`` row
of surface ``pinned`` for the person, through the chat's live window when the
dashboard holds one, else through the transcript's own append; the row is display
only.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew import pinned_memory as pm
from kiro_crew import pinned_memory_upkeep
from kiro_crew.dashboard.external_turns import EXTERNAL_TURN_CODE, external_turn_active
from kiro_crew.dashboard.handlers._shared import read_bounded_json
from kiro_crew.dashboard.shared_conversation import (
    SHARED_CONVERSATION_CODE,
    SHARED_CONVERSATION_NOTICE,
    audit_left_out,
    shared_caller,
)

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

_OPS = ("list", "pin", "unpin", "remember_and_pin")
#: The ops a starter may send for a worker it started (``chat``).
_STARTER_OPS = ("list", "pin", "unpin")
#: Ops an older caller may still send, and the op that replaced each.
#: Characters of a memory the visible row and a listing quote.
_SHORT_TEXT = 80
_LIST_TEXT = 300
#: The kinds ``remember_and_pin`` saves here; a lesson goes through the lessons route.
_REMEMBER_HERE = ("fact", "episode")

#: One lock per session, held from the read through the write, so two calls in one
#: session never build on the same list.
# shortcut: one small lock per session key for the process's life; prune idle ones if
# a gateway ever serves enough sessions for that to matter.
_session_locks: dict[str, asyncio.Lock] = {}


def reset_for_tests() -> None:
    _session_locks.clear()


def _slot(state: DashboardState, session_key: str) -> Any:
    from kiro_crew.shared_crew import memory_changes

    return memory_changes.slot_for_session(state, session_key)


def _person_asked(slot: Any) -> bool:
    """Whether a person opened *slot*'s running turn or steered a message into it."""
    from kiro_crew.dashboard.handlers.cron import _person_in_turn
    from kiro_crew.memory_origin_gate import TURN_HUMAN, classify_turn

    return slot is not None and _person_in_turn(slot, classify_turn, TURN_HUMAN)


def _conversation_log(state: DashboardState) -> Any:
    log = getattr(state, "conversation_log", None)
    if log is not None:
        return log
    from kiro_crew.history import ConversationLog

    return ConversationLog()


def _transcript_is_session_file(slot: Any, session_key: str) -> bool:
    """Whether *slot* saves its rows to the transcript *session_key* names."""
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.history_files import _safe_key

    return _safe_key(slot_history_key(slot)) == _safe_key(session_key)


def _refusal(reason: str, **extra: Any) -> web.Response:
    """A call the route answered without changing anything, named by *reason*."""
    return web.json_response({"ok": False, "reason": reason, **extra})


def _bad(error: str, code: str) -> web.Response:
    return web.json_response({"error": error, "code": code}, status=400)


def _short(text: str) -> str:
    return text if len(text) <= _SHORT_TEXT else text[: _SHORT_TEXT - 1] + "…"


async def _visible_row(
    state: DashboardState,
    slot: Any,
    binding: pm.Binding,
    reason: str,
    shown: str,
    pin: pm.Pin | None = None,
) -> None:
    """Append the change's display row (*reason* ``pinned`` or ``unpinned``). Never raises:
    the pin is already kept.

    A live window takes the row on the loop; with none, the transcript append runs off
    the loop, as every transcript write from a route does. The chat's mode is checked
    once more first: a chat that turned temporary gets no row.
    """
    session_key = binding.session_key
    short = _short(shown)
    text = f"{'Pinned' if reason == 'pinned' else 'Unpinned'}: {short}"
    try:
        meta = pm.row_meta(session_key, reason, text=short, pin=pin)
        if not await asyncio.to_thread(pm.still_bound, binding):
            return
        if slot is not None:
            from kiro_crew.dashboard.state import append_and_surface

            append_and_surface(state, slot, pm.ROW_ROLE, text, pm.ROW_CLASS, meta=meta)
            return
        log = _conversation_log(state)
        await asyncio.to_thread(
            lambda: log.append(session_key, pm.ROW_ROLE, text, cls=pm.ROW_CLASS, extra_meta=meta)
        )
    except Exception:
        logger.warning("pinned memory: display row for %s not written", session_key, exc_info=True)


async def api_pinned_memory(request: web.Request) -> web.Response:
    """Answer one ``pinned_memory`` call for the caller's own, attested session."""
    from kiro_crew.member_memory_auth import session_key_is_attested

    state: DashboardState = request.app["state"]
    session_key = request.headers.get("X-Session-Key", "").strip()
    attested = (
        request.get("internal_auth") is True
        and bool(session_key)
        # Attestation reads key files, so it runs off the event loop.
        and await asyncio.to_thread(session_key_is_attested, request, session_key)
    )
    if not attested:
        return web.json_response(
            {"error": "caller session is not attested", "code": "session_unattested"},
            status=403,
        )
    body, error = await read_bounded_json(request)
    if error is not None:
        return error
    assert body is not None
    op = body.get("op")
    if op not in _OPS:
        return _bad(f"op must be one of {', '.join(_OPS)}", "op_invalid")
    if await asyncio.to_thread(pm.configured_mode) == pm.MODE_OFF:
        return _refusal("off")
    if op == "list" and (shared := await shared_caller(request)):
        # A pin's text is memory, and this conversation's prompt carries no pins.
        await audit_left_out(request, shared, resources=f"pins:{body.get('chat') or 'own'}"[:200])
        return _refusal(SHARED_CONVERSATION_CODE, detail=SHARED_CONVERSATION_NOTICE)
    if op == "remember_and_pin":
        from kiro_crew.dashboard.handlers.cron import _agent_memory_writes_refusal

        refusal = await _agent_memory_writes_refusal(state, session_key, "pinned_memory")
        if refusal is not None:
            return refusal
    if "chat" in body:
        answer = await _for_worker(state, session_key, op, body)
        _audit_reach(state, session_key, op, body.get("chat"), answer)
        return answer
    async with _session_locks.setdefault(session_key, asyncio.Lock()):
        # The binding is taken once the lock is held: a call that waited behind
        # another sees the chat's mode as it is now.
        return await _answer(state, session_key, op, body)


async def _for_worker(
    state: DashboardState, session_key: str, op: str, body: dict[str, Any]
) -> web.Response:
    """*op* on the worker chat ``body["chat"]`` names, for the chat that started it."""
    first = await _worker_of(state, session_key, body.get("chat"), op)
    if isinstance(first, web.Response):
        return first
    async with _session_locks.setdefault(first[0], asyncio.Lock()):
        # Asked again under the worker's lock: who created it and which store the
        # starter reads may have changed while this call waited.
        worker = await _worker_of(state, session_key, body.get("chat"), op)
        if isinstance(worker, web.Response):
            return worker
        worker_key, starter, starter_binding = worker
        if worker_key != first[0]:
            return _refusal("not_your_worker")
        return await _answer(
            state,
            worker_key,
            op,
            body,
            starter=starter,
            starter_binding=starter_binding,
        )


def _audit_reach(
    state: DashboardState, session_key: str, op: str, chat: object, answer: web.Response
) -> None:
    """Record in the SEL whether the caller was let act on another chat's pins.

    Every ``not_your_worker`` answer is a denial; any other answer past the input
    checks means the creator fence let the call through. Never raises.
    """
    from kiro_crew.dashboard.session_control_parts.caller_access import (
        _audit,
        caller_slot_key,
    )

    if answer.status != 200:
        return
    try:
        data = json.loads(answer.text or "{}")
        denied = data.get("reason") == "not_your_worker"
        _audit(
            caller_session_key=session_key,
            operation=f"pinned_memory_{op}",
            # The caller's own words: a key it probed is recorded, at a bounded length.
            slot_key=(caller_slot_key(state, str(chat).strip()) or str(chat).strip())[:200],
            outcome="denied" if denied else "allowed",
            detail={"code": "not_your_worker"} if denied else None,
        )
    except Exception:
        logger.debug("pinned memory: reach not audited", exc_info=True)


async def pin_lesson(state: DashboardState, session_key: str, key: str) -> str:
    """Pin the lesson *key* to *session_key*'s chat, as an attested ``op=pin`` would.

    For the lessons route, which pins a lesson a person taught on its own; the caller
    has attested *session_key*. Takes this route's lock and runs every check an
    agent's own pin runs. Returns ``pinned``, ``already_pinned`` or the refusal reason.
    """
    if await asyncio.to_thread(pm.configured_mode) == pm.MODE_OFF:
        return "off"
    body = {"op": "pin", "kind": "directive", "id": key}
    async with _session_locks.setdefault(session_key, asyncio.Lock()):
        answer = await _answer(state, session_key, "pin", body)
    try:
        data = json.loads(answer.text or "{}")
    except ValueError:
        return "failed"
    if data.get("ok") is True:
        return str(data.get("outcome") or "pinned")
    return str(data.get("reason") or data.get("code") or "failed")


async def _worker_of(
    state: DashboardState, session_key: str, chat: object, op: str
) -> tuple[str, str, pm.Binding] | web.Response:
    """The worker chat *chat* names, when the attested caller started it.

    Answers ``(worker's session key, caller's slot key, caller's binding)``. The caller
    must be the slot's creator (the creator fence ``session_create`` stamps; a handoff
    does not move it), and the log that made the worker must be one of the caller's
    own (:func:`_made_by`), since a slot key can be taken again by a later chat. A
    refusal names neither the target nor any record, so a wrong key learns nothing
    about another chat. The stores are compared again under the worker's lock.
    """
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.dashboard.session_control_parts.caller_access import (
        _created_by_other,
        caller_slot_key,
    )

    if not isinstance(chat, str) or not chat.strip():
        return _bad("chat must be a session key session_create returned", "chat_invalid")
    if op not in _STARTER_OPS:
        return _bad(f"with chat, op must be one of {', '.join(_STARTER_OPS)}", "op_invalid")
    caller = caller_slot_key(state, session_key)
    if not caller:
        return _refusal("not_your_worker")
    lineage = _caller_lineage(state, caller)
    target_key = caller_slot_key(state, chat.strip())
    slot = state.get_slot(target_key) if target_key else None
    if slot is not None:
        if (
            slot.key == caller
            or _created_by_other(slot, caller)
            or not _made_by(slot.key, slot, caller, lineage)
        ):
            return _refusal("not_your_worker")
        worker_key = slot_history_key(slot)
    else:
        # A worker not held in memory (closed, or left unrestored after a restart):
        # the crew log's creation record, which no sandboxed process writes, names its
        # creator. The pin lands in its stored list and is sent at its next injection.
        worker_key = await asyncio.to_thread(_stored_worker_of, chat.strip(), caller, lineage)
        if not worker_key:
            return _refusal("not_your_worker")
    own = await _bind(session_key, _conversation_log(state))
    if isinstance(own, web.Response):
        return own
    return worker_key, caller, own


def _stored_worker_of(chat: str, caller: str, lineage: frozenset[str]) -> str:
    """The session key of the stored chat *chat* names, when *caller* created it; else ``""``."""
    from kiro_crew.dashboard.chat_utils_slots import _history_key_for
    from kiro_crew.dashboard.session_control_parts.session_status import _creation_parent

    slot_key = chat.removeprefix("dashboard:")
    if not slot_key or slot_key == caller or _creation_parent(slot_key) != caller:
        return ""
    if not _made_by(slot_key, None, caller, lineage):
        return ""
    return _history_key_for(slot_key)


def _caller_lineage(state: DashboardState, caller: str) -> frozenset[str]:
    """The ACP session ids *caller*'s chat runs under now and ran under before. No I/O.

    Its live session id and the earlier logs its crew log chains back to
    (:func:`session_tree_projection.slot_lineage`); empty when it has no session.
    """
    from kiro_crew.crew_log import emit as crew_log_emit
    from kiro_crew.crew_log.session_tree_projection import slot_lineage

    slot = state.get_slot(caller)
    return slot_lineage(caller, crew_log_emit.session_id_of(getattr(slot, "_acp_client", None)))


def _made_by(slot_key: str, slot: Any, caller: str, lineage: frozenset[str]) -> bool:
    """Whether a log in *lineage*, the caller's own, made the worker *slot_key*. No I/O.

    The creator's slot key alone does not say it: a later chat can hold a deleted
    chat's key. A worker this process minted carries the creator's session id
    ``session_create`` froze (``_created_by_sid``); any other is matched on the
    creator's own ``session/spawned`` record, which names the creating log. So a
    starter whose creating log left the crew log does not reach that worker.
    """
    from kiro_crew.crew_log.session_tree_projection import spawned_by_lineage

    minted = ""
    if getattr(slot, "_lineage_minted", False):
        minted = str(getattr(slot, "_created_by_sid", "") or "")
    if minted:
        return minted in lineage
    return spawned_by_lineage(slot_key, caller, lineage)


async def _bind(session_key: str, log: Any) -> pm.Binding | web.Response:
    """The chat's binding, or the refusal that names why pin code may not act for it."""
    try:
        return await asyncio.to_thread(pm.chat_binding, session_key, log)
    except pm.Refused as refused:
        return _refusal(refused.reason)


def _target(body: dict[str, Any]) -> tuple[str, str] | web.Response:
    """The ``kind`` and ``id`` a pin or unpin names, or the 400 for a malformed one."""
    kind, record_id = body.get("kind"), body.get("id")
    if kind not in pm.KINDS:
        return _bad(f"kind must be one of {', '.join(pm.KINDS)}", "kind_invalid")
    if not isinstance(record_id, str):
        return _bad("id is required", "id_required")
    from kiro_crew.memory_verdicts import split_version

    # A reference copied from a recall line, ``[memory:<id>@<version>]``, names the memory.
    # shortcut: a fact key that itself ends in ``@`` and 4 hex digits loses them and the pin
    # answers not found; look the bare key up first if such keys turn up.
    record_id = split_version(record_id.strip())[0]
    if record_id.startswith("[memory:") and record_id.endswith("]"):
        record_id = record_id[len("[memory:") : -1].strip()
    if kind != "episode":
        # memory_recall names a fact or a lesson ``key:<key>``; the pin names the key.
        record_id = record_id.removeprefix("key:").strip()
    if not 1 <= len(record_id) <= 512:
        return _bad("id is required", "id_required")
    return kind, record_id


async def _open(state: DashboardState, store: str) -> Any:
    """The vector tier of *store*, prepared as recall prepares it; ``None`` when unavailable."""
    from kiro_crew.dashboard.handlers._shared import vector_memory_for_store

    try:
        return await vector_memory_for_store(state, store)
    except Exception:
        logger.warning("pinned memory: store %r unavailable", store or "Global", exc_info=True)
        return None


async def _records(vectors: Any, pins: pm.Pins) -> dict[tuple[str, str], pm.Record]:
    def _read() -> dict[tuple[str, str], pm.Record]:
        return {p.ref: pm.read_record(vectors, p.kind, p.id) for p in pins.pins}

    return await asyncio.to_thread(_read)


def _same_life(pin: pm.Pin, records: dict[tuple[str, str], pm.Record]) -> pm.Record | None:
    """The record *pin* names when it is live and still the life that was pinned."""
    record = records.get(pin.ref)
    if (
        record is None
        or not record.live
        or not pin.incarnation
        or record.incarnation != pin.incarnation
    ):
        return None
    return record


async def _upkeep(session_key: str, after: pm.Pins, vectors: Any) -> None:
    """Measure the block the change leaves, for the upkeep reminder.

    Never raises: the change is already kept.
    """
    try:
        chars, left_out = await asyncio.to_thread(pm.measure, after, vectors)
    except Exception:
        logger.debug("pinned memory: block not measured for %s", session_key, exc_info=True)
        return
    pinned_memory_upkeep.measured(
        session_key, chars, [f"{p.kind} {p.id}" for p in left_out], pm.HARD_CHARS
    )


def _sizes(pins: pm.Pins) -> dict[str, Any]:
    """How many memories the chat pins now."""
    return {"count": len(pins.pins)}


def _read_failed() -> web.Response:
    return web.json_response(
        {"error": "pinned memory could not be read; try again", "code": "read_failed"},
        status=503,
    )


async def _answer(
    state: DashboardState,
    session_key: str,
    op: str,
    body: dict[str, Any],
    *,
    starter: str = "",
    starter_binding: pm.Binding | None = None,
) -> web.Response:
    """Read, check and change the list; the caller holds the session's lock.

    With *starter*, the call comes from the chat that started *session_key*'s chat
    (:func:`_worker_of`): it sees and changes only the pins it made there.
    """
    slot = _slot(state, session_key)
    if slot is not None and not _transcript_is_session_file(slot, session_key):
        # Every reader (compaction, mid-turn, this route) opens the session key's
        # file, but this slot saves to another one (an unbound channel slot), so a
        # pin here could never be sent. Refused before anything is read or written.
        return _refusal("unsupported_chat")
    log = _conversation_log(state)
    binding = await _bind(session_key, log)
    if isinstance(binding, web.Response):
        return binding
    if starter and (starter_binding is None or binding.store != starter_binding.store):
        # A pin names a record of one store: a starter pins only onto a worker of its own.
        return _refusal("not_your_worker")
    if op == "remember_and_pin" and binding.mode != "persistent":
        # Incognito may list, pin and unpin existing memories; it saves none.
        return _refusal("restricted_session")
    if op == "remember_and_pin" and external_turn_active(state, starter or session_key):
        return _refusal(EXTERNAL_TURN_CODE)
    store = binding.store
    try:
        current = await asyncio.to_thread(pm.load, session_key, log)
    except Exception:
        return _read_failed()
    stale = bool(current.pins) and current.store != store
    if stale and op not in ("list", "unpin"):
        return _refusal("store_changed", count=len(current.pins))
    vectors = None if stale else await _open(state, store)
    if vectors is None and not stale:
        return _refusal("store_unavailable")
    try:
        records = await _records(vectors, current) if vectors is not None else {}
    except Exception:
        return _read_failed()
    if starter_binding is not None and not await asyncio.to_thread(pm.still_bound, starter_binding):
        # The starter's own chat turned stricter or moved store while this ran.
        return _refusal("not_your_worker")
    if op == "list":
        # Avoid measuring the pins of a chat that is already restricted.
        if not await asyncio.to_thread(pm.still_bound, binding):
            return _refusal("restricted_session")
        upkeep = {"chars": pinned_memory_upkeep.block_chars(session_key), "total": pm.HARD_CHARS}
        sent: dict[tuple[str, str], pm.Record] | None = None
        if not stale:
            try:
                upkeep["chars"], sent = await asyncio.to_thread(pm.preview, current, vectors)
            except Exception:
                # The listing still answers; the size waits for the next pin or send.
                logger.debug("pinned memory: block not measured", exc_info=True)
            if not await asyncio.to_thread(pm.still_bound, binding):
                return _refusal("restricted_session")
            if starter_binding is not None and not await asyncio.to_thread(
                pm.still_bound, starter_binding
            ):
                return _refusal("not_your_worker")
        # Pins of another store are listed by reference only, so they can be unpinned.
        # A starter sees only the pins it made on its worker, and not the worker's size.
        if starter:
            visible = replace(current, pins=tuple(p for p in current.pins if p.by == starter))
            return web.json_response({"ok": True, "pins": _listing(visible, records, sent)})
        return web.json_response(
            {"ok": True, "pins": _listing(current, records, sent), "upkeep": upkeep}
        )
    if op == "remember_and_pin":
        return await _remember_and_pin(state, slot, binding, vectors, current, records, body)
    target = _target(body)
    if isinstance(target, web.Response):
        return target
    kind, record_id = target
    if op == "unpin":
        pin = current.find(kind, record_id)
        if pin is None or (starter and pin.by != starter):
            return _refusal("not_pinned")
        if pin.by and not starter and not _person_asked(slot):
            # The worker's routine cleanup must not drop the rules its starter gave it;
            # a person removes one by asking the worker on a turn they opened.
            return _refusal("pinned_by_starter")
        after = current.without(kind, record_id)
        if not after.pins:
            after = pm.Pins(store)
        saved = await asyncio.to_thread(
            lambda: pm.save(session_key, current, after, log, binding=binding)
        )
        if not saved:
            return await _not_saved(binding)
        record = _same_life(pin, records)
        shown = (
            pm.row_text(kind, record_id, record.text)
            if record is not None
            else f"{kind} {record_id}"
        )
        await _visible_row(state, slot, binding, "unpinned", shown, pin)
        await _upkeep(session_key, after, vectors)
        return web.json_response({"ok": True, "outcome": "unpinned", **_sizes(after)})
    return await _pin(state, slot, binding, vectors, current, records, kind, record_id, starter)


async def _not_saved(binding: pm.Binding) -> web.Response:
    """Why a header write did not land: the chat's mode changed, or another write won."""
    if not await asyncio.to_thread(pm.still_bound, binding):
        return _refusal("restricted_session")
    return _refusal("not_saved")


def _listing(
    pins: pm.Pins,
    records: dict[tuple[str, str], pm.Record],
    sent: dict[tuple[str, str], pm.Record] | None,
) -> list[dict[str, Any]]:
    """Each pin by its stored kind and id, with the text the next send carries its rule as.

    *sent* is :func:`pinned_memory.preview`'s map, so a replaced lesson reads as the
    live lesson that carries it and ``unpin`` with the listed id still finds the pin.
    With none (another store, or the preview could not be read), each pin's own
    record of the pinned life is listed.
    """
    out = []
    for pin in pins.pins:
        record = sent.get(pin.ref) if sent is not None else _same_life(pin, records)
        text = record.text if record is not None else ""
        out.append(
            {
                "kind": pin.kind,
                "id": pin.id,
                "live": record is not None,
                "text": text if len(text) <= _LIST_TEXT else text[: _LIST_TEXT - 1] + "…",
            }
        )
    return out


async def _pin(
    state: DashboardState,
    slot: Any,
    binding: pm.Binding,
    vectors: Any,
    current: pm.Pins,
    records: dict[tuple[str, str], pm.Record],
    kind: str,
    record_id: str,
    starter: str = "",
) -> web.Response:
    """Pin one live record of the chat's own store; *starter* marks it as the starter's."""
    session_key, store = binding.session_key, binding.store
    existing = current.find(kind, record_id)
    if (
        existing is not None
        and _same_life(existing, records) is not None
        and (not starter or existing.by == starter)
    ):
        return _refusal("already_pinned", **_sizes(current))
    try:
        record = await asyncio.to_thread(pm.read_record, vectors, kind, record_id)
    except Exception:
        return web.json_response(
            {"error": "the memory could not be read; try again", "code": "read_failed"},
            status=503,
        )
    if not record.live:
        # Only the chat's own store is read, so a bot learns nothing about Global.
        return _refusal("not_in_bot_memory" if store else "not_live")
    life = record.incarnation
    if not life:
        # A record from before life ids gets one now, when a person pins it.
        if not await asyncio.to_thread(pm.still_bound, binding):
            return _refusal("restricted_session")
        life = await asyncio.to_thread(pm.life_for_pin, vectors, kind, record_id)
        if not life:
            return _refusal("no_identity")
    if existing is not None:
        # The worker pinned it first and the starter's pin takes it over, or the pin
        # names an earlier life (the record was deleted and saved again): the live one
        # takes its place, or the next send would drop it as deleted.
        pin = (
            replace(existing, by=starter)
            if existing.incarnation == life
            else pm.Pin(kind, record_id, life, time.time(), by=starter)
        )
        after = pm.Pins(store, tuple(pin if p.ref == pin.ref else p for p in current.pins))
    else:
        pin = pm.Pin(kind, record_id, life, time.time(), by=starter)
        # A list held for another store was refused before this, unless it is empty.
        after = pm.Pins(store, (*current.pins, pin))
    try:
        saved = await asyncio.to_thread(
            lambda: pm.save(
                session_key, current, after, binding.log, binding=binding, check_room=True
            )
        )
    except pm.HeaderFull:
        return _refusal("pins_full", **_sizes(current))
    if not saved:
        return await _not_saved(binding)
    await _visible_row(
        state, slot, binding, "pinned", pm.row_text(kind, record_id, record.text), pin
    )
    await _upkeep(session_key, after, vectors)
    fits: dict[str, Any] = {}
    if starter:
        try:
            fits["fits"] = await asyncio.to_thread(pm.starter_pins_fit, after, vectors, starter)
        except Exception:
            # The pin is kept; only the size answer is missing.
            logger.debug("pinned memory: fit not measured for %s", session_key, exc_info=True)
    return web.json_response(
        {
            "ok": True,
            "outcome": "pinned",
            "kind": kind,
            "id": record_id,
            **_sizes(after),
            **fits,
        }
    )


async def _remember_and_pin(
    state: DashboardState,
    slot: Any,
    binding: pm.Binding,
    vectors: Any,
    current: pm.Pins,
    records: dict[tuple[str, str], pm.Record],
    body: dict[str, Any],
) -> web.Response:
    """Save a memory through its writer, then pin what was saved.

    Every refusal the pin can give is checked before anything is written. A fact or
    an episode is written here; a lesson goes through the lessons route, so for a
    directive this answers ``ready`` once the checks pass and the tool writes the
    lesson and then pins the key it landed on. A pin refused after a write landed
    answers ``saved_not_pinned`` with the saved id.
    """
    kind, content = body.get("kind"), body.get("content")
    if kind not in pm.KINDS:
        return _bad(f"kind must be one of {', '.join(pm.KINDS)}", "kind_invalid")
    if not isinstance(content, str) or not content.strip():
        return _bad("content is required", "content_required")
    content = content.strip()
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.memory_sections import memory_writes_off_key

    # The config read touches the disk, so it runs off the event loop.
    config = await asyncio.to_thread(KiroCrewConfig.load)
    if memory_writes_off_key(config.memory) is not None:
        return _refusal("writes_off")
    if not await asyncio.to_thread(_room_for_one_more, binding, current, kind):
        return _refusal("pins_full", **_sizes(current))
    if kind not in _REMEMBER_HERE:
        return web.json_response({"ok": True, "outcome": "ready"})
    # The mode is checked once more right before the memory is written.
    if not await asyncio.to_thread(pm.still_bound, binding):
        return _refusal("restricted_session")
    try:
        result = await asyncio.to_thread(_write, binding, kind, content)
    except Exception:
        logger.warning("pinned memory: remember_and_pin write failed", exc_info=True)
        return _refusal("not_remembered")
    if kind == "episode" and result.outcome == "deduped":
        # Nothing was written: the store already holds this episode.
        existing = await asyncio.to_thread(_existing_episode, vectors, content)
        if not existing:
            return _refusal("already_saved")
        pinned = await _pin(state, slot, binding, vectors, current, records, kind, existing)
        if pinned.status == 200 and _ok(pinned):
            return web.json_response({**json.loads(pinned.text or "{}"), "existing": True})
        return pinned
    saved_id = (result.id or "").split(":", 1)[-1] if result.id else ""
    if not result.stored or not saved_id:
        return _refusal("not_remembered", detail=result.reason or result.outcome)
    if kind == "fact" and result.outcome == "deduped":
        # The key is a hash of the text first saved under it, and an edit keeps the
        # key, so the fact it names may now say something else.
        if not await asyncio.to_thread(_fact_says, vectors, saved_id, content):
            return _refusal("already_saved")
        pinned = await _pin(state, slot, binding, vectors, current, records, kind, saved_id)
        if pinned.status == 200 and _ok(pinned):
            return web.json_response({**json.loads(pinned.text or "{}"), "existing": True})
        return pinned
    pinned = await _pin(state, slot, binding, vectors, current, records, kind, saved_id)
    if pinned.status == 200 and _ok(pinned):
        return pinned
    return web.json_response(
        {
            "ok": False,
            "reason": "saved_not_pinned",
            "kind": kind,
            "id": saved_id,
            "detail": _reason(pinned),
        }
    )


def _room_for_one_more(binding: pm.Binding, current: pm.Pins, kind: str) -> bool:
    """Whether the chat's metadata line has room for one more pin; ``True`` when unreadable.

    An unreadable line is left to the pin's own write, which refuses it.
    """
    metadata, readable = binding.log.get_metadata_status(binding.session_key)
    if not readable or not isinstance(metadata, dict):
        return True
    return pm.room_for_one_more(metadata, current, kind)


def _existing_episode(vectors: Any, content: str) -> str:
    """The id of the live episode whose text is *content*, else ``""``.

    The store's dedup can match on less than the whole text (the first 80 characters
    on v1), and an imported edit is kept beside the older text it starts with, so the
    lookup asks for the same text.
    """
    return str(vectors.duplicate_episode_id(content, exact_text=True) or "")


def _fact_says(vectors: Any, key: str, content: str) -> bool:
    """Whether the live fact *key* holds *content* as its value."""
    row = vectors.get_semantic(key)
    if row is None:
        return False
    try:
        value = json.loads(row.get("value_json") or "null")
    except (TypeError, ValueError):
        return False
    return isinstance(value, str) and value.strip() == content.strip()


def _ok(response: web.Response) -> bool:
    try:
        return json.loads(response.text or "{}").get("ok") is True
    except ValueError:
        return False


def _reason(response: web.Response) -> str:
    try:
        body = json.loads(response.text or "{}")
    except ValueError:
        return "refused"
    return str(body.get("reason") or body.get("code") or "refused")


def _write(binding: pm.Binding, kind: str, content: str) -> Any:
    """Write through Crew's own memory writer for *kind*, merge-only, as a move writes."""
    from kiro_crew.memory_provider.builtin import BUILTIN
    from kiro_crew.memory_provider.contract import NewItem, ProviderScope

    scope = ProviderScope(
        store_id=binding.store or "default",
        member_id=None,
        # The chat's own mode; only a persistent chat reaches this write.
        memory_mode="persistent" if binding.mode == "persistent" else "incognito",
        session_id=binding.session_key,
    )
    return BUILTIN.blocking_put(scope, NewItem(kind=kind, text=content), "")
