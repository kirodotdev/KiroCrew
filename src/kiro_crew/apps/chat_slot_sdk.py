"""Chat Slot SDK -- an app creates and drives its own dashboard chat slots.

An app whose worker is a visible chat (a spec writer's conversation, embedded in
the app's page and listed under the app in the sidebar) needs what the dashboard's
own chat does: create the slot, restore its transcript after a restart, start a
turn or queue one behind a running turn, stop a turn, archive the slot, read its
transcript, and keep an AutoNudge loop on it. Each of those is a private gateway
function. This SDK is the one public door to them, and it fixes the parts an app
must not choose:

* **Identity.** A slot key must be ``<app>-<id>`` (*id* is 1 to 400 of
  ``A-Z a-z 0-9 . _ -``), the grammar ``ctx.turns`` keys use, and every slot this
  SDK opens is stamped with the app's name (``slot._app``), which the chat runner
  hands the tool gate, so ``POLICY ∩ PROFILE`` resolves with this app's profile.
  Every method that acts on a slot first checks that the slot carries THIS app's
  name and key prefix and raises :class:`ChatSlotRefused` otherwise (``start_now``
  answers the route's ``slot_not_found`` body instead), so an app cannot drive, stop,
  start early or archive a person's chat, a core session, or another app's slot that
  happens to share a key. An unscoped slot under the app's key (a chat a person opened
  with that name) is someone else's and is refused too. A former
  built-in whose pin row froze a legacy prefix may spell a key under it too, and
  that key reaches only a slot already stamped with its name.
* **Admission.** A turn runs through the gateway's own chat runner, bounded by the
  session's turn ceiling, so it passes the same admission, approval and stop paths
  a typed dashboard message does. A message sent while a turn runs is queued with
  the containment stamp every plain queue producer records, so the drain re-checks
  it against the constraints that hold when it is delivered.
* **Untrusted text.** The ``queued`` row a queued message adds is pushed to every
  connected dashboard, so it carries the text after :class:`ScrubSDK` redaction,
  never the raw message, and a redaction failure withholds it.
* **AutoNudge.** :meth:`ChatSlotSDK.nudges` and
  :meth:`ChatSlotSDK.nudge_maintenance` see only the loops on slots this app
  owns (the live slot's ``_app``, or the owner a saved transcript records), never
  a loop that merely shares the key prefix: an app name can extend another's;
  :meth:`ChatSlotSDK.arm_nudge` arms through the shared authorization chokepoint
  ``POST /api/autonudge`` uses, with ``source="app:<this app>"``.
* **Crew log.** :meth:`ChatSlotSDK.append_log_entry` appends an entry under this
  app's own type namespace to the crew log of its own live slot, bounded in size and
  in a per-app byte budget, and :meth:`ChatSlotSDK.read_log` reads back only those
  entries (``chat_slot_crew_log``), and, asked, the gateway-written entries of the core
  types a former built-in's pin row names.

Present on ``ctx.chat_slots`` only when the manifest declares
``permissions.chatSlots`` as the literal ``true`` (App Kit seam level 7). Every
slot method takes the dashboard state the gateway hands each route as
``request.app["state"]``; the AutoNudge views default to the gateway's own. The
gateway functions behind it are looked up when a method runs, so a context built
before the gateway is ready still works.

It is not a boundary against the app's own in-gateway Python, which runs trusted
and could reach these functions anyway; it is the supported surface, which keeps
working when they move, and the place the identity checks live.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, AsyncIterator, Awaitable, Callable

from kiro_crew.apps.agent_turn_sdk import _KEY_ID_RE
from kiro_crew.apps.scrub_sdk import ScrubSDK
from kiro_crew.chat_names import audited, makes_no_chat, usable
from kiro_crew.execution_context import MEMORY_MODES

if TYPE_CHECKING:
    from kiro_crew.apps.chat_slot_crew_log import SlotLogAppend, SlotLogCursor, SlotLogRead

logger = logging.getLogger(__name__)

#: Seconds a stop waits for the cancelled turn task to finish.
TURN_CANCEL_WAIT_SECS = 2.0

#: The turn actor every turn this seam starts carries, queued or direct: the one an
#: app's own ``/api/chat`` send carries, so admission charges the automation budget
#: and the crew log records the app, never a person.
_APP_TURN_ACTOR = "app"

#: The ``queued`` row's text when the message could not be redacted.
QUEUED_TEXT_WITHHELD = "[unavailable: redaction is not available]"

#: The app-isolation denial reasons the level-24 refusals record with no host route
#: wording to reuse: the seam's own checks, written through the host's writer
#: (``slot_ownership.audit_app_slot_denial``). An agent that cannot be judged records
#: the host's own ``slot_ownership.AGENT_CHECK_UNAVAILABLE``, as the new-chat route does.
LEGACY_KEY_DENIED = "a legacy slot key opens only a slot the app already holds"
STALE_SLOT_DENIED = "app's slot object is not the live slot under its key"

#: The stop reasons AutoNudge records on a loop it stopped by itself, by the name
#: :meth:`ChatSlotSDK.nudge_stop_reasons` gives each, and the ``kiro_crew.autonudge``
#: constant it reads.
_NUDGE_STOP_REASONS = {
    "stop_directive": "AUTONUDGE_STOP_REASON",
    "session_start_failures": "SESSION_START_FAILURE_REASON",
    "consecutive_failures": "CONSECUTIVE_FAILURE_REASON",
}


class ChatSlotRefused(PermissionError):
    """The slot or loop is not one of this app's own."""


class ChatSlotProjectRefused(ValueError):
    """``open(project=)`` named a directory the new-chat route refuses (seam level 21).

    *code* is the route's own: ``not_a_directory``, ``sensitive_path`` or
    ``workspace_overlaps_data_home``.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _host(module: str, name: str) -> Any:
    """``module.name``, read when called so a moved or replaced name is seen."""
    return getattr(importlib.import_module(module), name)


def _optional_host(module: str, name: str) -> Any | None:
    try:
        return _host(module, name)
    except Exception:  # noqa: BLE001 - any failure means "this gateway has none"
        return None


def _background_tasks(state: Any) -> Any:
    return getattr(state, "_background_tasks", None)


def _track(state: Any, task: asyncio.Task[Any]) -> None:
    tasks = _background_tasks(state)
    if tasks is None:
        return
    tasks.add(task)
    task.add_done_callback(tasks.discard)


def _max_key_chars() -> int:
    """The longest key this seam accepts: the length the slot registry folds a long key to.

    Below the registry's unfolding limit, so the registry keeps the key as spelled,
    and at most as long as a key the gateway itself makes, so the transcript file
    named after it, its ``.lock`` sidecar and its archive segments fit a file name.
    """
    directory = "kiro_crew.dashboard.state_parts.slot_directory"
    return (
        int(_host(directory, "_SLOT_KEY_KEEP_CHARS"))
        + 1
        + int(_host(directory, "_SLOT_KEY_HASH_CHARS"))
    )


def _live(state: Any, key: Any) -> Any:
    getter = getattr(state, "get_slot", None)
    return getter(key) if callable(getter) and isinstance(key, str) else None


async def _load_window(slot: Any) -> None:
    """Read a restored sidebar row's rows in, off the event loop (no-op otherwise)."""
    if getattr(slot, "window_pending", False) is not True:
        return
    await _host("kiro_crew.dashboard.state", "load_window_off_loop")(slot)


async def _await_cancelled(task: asyncio.Task[Any], what: str) -> None:
    """Wait a bounded time for a cancelled *task*; a slow or raising one is logged."""
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=TURN_CANCEL_WAIT_SECS)
    except (asyncio.CancelledError, asyncio.TimeoutError):
        pass
    except Exception:
        logger.debug("turn task raised while %s", what, exc_info=True)


def _with_usable_send_id(meta: dict[str, Any] | None) -> dict[str, Any] | None:
    """*meta* without its ``sendId`` when the dashboard's own check refuses it.

    ``chat_delivery.normalize_send_id``, read when called: the shape (the id
    alphabet, at most ``SEND_ID_MAX_LEN``) and a credential scan that finds nothing.
    A refused id is removed, never rewritten, as every dashboard send treats it. An id
    of the Crew API's own form is removed too (``crew_api_chat_stream``).
    """
    meta = _host("kiro_crew.dashboard.crew_api_chat_stream", "without_message_ids")(meta) or None
    if not isinstance(meta, dict) or "sendId" not in meta:
        return meta
    normalize = _host("kiro_crew.dashboard.chat_delivery", "normalize_send_id")
    if normalize(meta.get("sendId")) is not None:
        return meta
    kept = {key: value for key, value in meta.items() if key != "sendId"}
    return kept or None


def _birth_memory_mode(memory_mode: str | None) -> str:
    """The memory mode *memory_mode* names, as the slot store spells it; ``""`` for none.

    ``"normal"`` is the dashboard's label for ``"persistent"``. Any other value than the
    store's three modes raises :class:`ValueError`.
    """
    if not memory_mode:
        return ""
    mode = "persistent" if memory_mode == "normal" else memory_mode
    if mode not in MEMORY_MODES:
        raise ValueError(
            f"memory_mode must be one of 'normal', 'persistent', 'incognito', 'temporary', "
            f"not {memory_mode!r}"
        )
    return mode


class ChatSlotSDK:
    """Create and drive chat slots for one app, under that app's own key prefix."""

    __slots__ = ("_app", "_scrub", "_http_app")

    def __init__(self, app_name: str, *, http_app: Any = None) -> None:
        """*http_app* is the gateway's Application, read for the dashboard state when
        an AutoNudge call is not handed one."""
        if not isinstance(app_name, str) or not app_name:
            raise ValueError("a chat slot SDK needs the app's name")
        self._app = app_name
        self._scrub = ScrubSDK()
        self._http_app = http_app

    @property
    def app_name(self) -> str:
        return self._app

    # ── identity ────────────────────────────────────────────────────────────

    def is_own_key(self, key: object) -> bool:
        """Whether *key* is spelled as one of this app's slot keys (``<app>-<id>``).

        At most :func:`_max_key_chars` long: a key the registry folds names a
        different slot and transcript than the one spelled, so every lookup by the
        spelled key would miss, and a longer key's transcript file name would not fit.
        A key under one of the app's pin row's legacy prefixes (:meth:`is_legacy_key`)
        is spelled as one of its keys too. Spelling proves nothing about ownership.
        """
        if not isinstance(key, str) or len(key) > _max_key_chars():
            return False
        return any(
            key.startswith(prefix) and _KEY_ID_RE.fullmatch(key[len(prefix) :]) is not None
            for prefix in (f"{self._app}-", *self._legacy_prefixes())
        )

    def is_legacy_key(self, key: object) -> bool:
        """Whether *key* is spelled under a legacy prefix the app's pin row froze (seam level 24).

        A former built-in opened its worker slots under a prefix of its own (a crew's
        ``crew-<id>``) before this seam existed. Its pin row carries those prefixes
        (``builtin_adoption_pins.LEGACY_SLOT_KEY_PREFIXES_KEY``), so the app keeps
        reaching the slots it already holds under them; no other app has any. Such a
        key reaches only a slot already stamped with this app's name: :meth:`open`
        never creates one under it. A key spelled ``<app>-<id>`` is never legacy, even
        when a legacy prefix also starts it.
        """
        if not isinstance(key, str) or len(key) > _max_key_chars():
            return False
        own = f"{self._app}-"
        if key.startswith(own) and _KEY_ID_RE.fullmatch(key[len(own) :]) is not None:
            return False
        return any(
            key.startswith(prefix) and _KEY_ID_RE.fullmatch(key[len(prefix) :]) is not None
            for prefix in self._legacy_prefixes()
        )

    def _legacy_prefixes(self) -> tuple[str, ...]:
        reader = _optional_host("kiro_crew.apps.builtin_adoption_pins", "legacy_slot_key_prefixes")
        if reader is None:
            return ()
        prefixes = reader(self._app)
        return tuple(p for p in prefixes if isinstance(p, str) and p and p != f"{self._app}-")

    def check_key(self, key: object) -> str:
        """*key* when it is one of this app's slot keys; else :class:`ValueError`."""
        if self.is_own_key(key):
            return key  # type: ignore[return-value]
        raise ValueError(f"slot key {key!r} is not a {self._app!r} key ({self._app}-<id>)")

    def owns(self, slot: Any) -> bool:
        """Whether *slot* is this app's: stamped with its name, under its key prefix."""
        return (
            slot is not None
            and getattr(slot, "_app", None) == self._app
            and self.is_own_key(getattr(slot, "key", None))
        )

    def _require_own(self, slot: Any) -> Any:
        if not self.owns(slot):
            raise ChatSlotRefused(f"that chat slot is not one of {self._app!r}'s own")
        return slot

    def _require_live(self, state: Any, slot: Any) -> Any:
        """*slot* when it is this app's AND the live slot under its key.

        For every call the gateway carries out by key (a turn on the key's session,
        a stop, a title push, an AutoNudge loop): an object the app kept after the
        slot was archived still carries this app's stamp, while its key may now
        hold another app's slot, since one app name can extend another's.
        """
        self._require_own(slot)
        if _live(state, slot.key) is not slot:
            raise ChatSlotRefused(f"chat slot {slot.key!r} is not the live slot under its key")
        return slot

    def _audit_denial(self, operation: str, key: object, reason: str) -> None:
        """One app-isolation SEL denial row for this app, through the host's own writer.

        ``slot_ownership.audit_app_slot_denial``, the row a dashboard route writes when it
        refuses an app a slot, named by the host *operation* the refusal stands for.
        Best-effort, as there: a log fault never changes the refusal.
        """
        audit = _host("kiro_crew.dashboard.chat_handlers", "audit_app_slot_denial")
        audit(self._app, operation, str(key or ""), reason)

    def _require_live_audited(
        self, state: Any, slot: Any, operation: str, *, foreign_reason: str = ""
    ) -> Any:
        """:meth:`_require_live`, with one SEL denial row when it refuses (seam level 24).

        The reason is the host route's for a slot that is not the app's (``foreign_reason``
        when that route words it its own way, else ``deny_app_slot_access``'s), and
        :data:`STALE_SLOT_DENIED` for an object that is still this app's but is not
        the live slot under its key.
        """
        try:
            return self._require_live(state, slot)
        except ChatSlotRefused:
            if self.owns(slot):
                reason = STALE_SLOT_DENIED
            elif foreign_reason:
                reason = foreign_reason
            elif getattr(slot, "_app", ""):
                reason = "app does not own this slot"
            else:
                reason = "app cannot access unscoped slots"
            self._audit_denial(operation, getattr(slot, "key", ""), reason)
            raise

    def _saved_meta(self, state: Any, key: str) -> dict[str, Any]:
        """The metadata line of the saved transcript under *key*; ``{}`` for none. Blocking."""
        log = getattr(state, "conversation_log", None)
        if log is None:
            return {}
        history_key = _host("kiro_crew.dashboard.chat_utils", "_history_key_for")(key)
        meta = log.get_metadata(history_key)
        return meta if isinstance(meta, dict) else {}

    def _own_saved_meta(self, state: Any, key: str) -> dict[str, Any]:
        """:meth:`_saved_meta`, refused when it names another owner. Blocking.

        Where the chat has a sandbox floor, its transcript has to name this app: the
        record tells the tier, never the owner. The file is looked for first, so one
        written meanwhile is judged by the line it came with.
        """
        from kiro_crew.chat_sandbox_floor import has_floor, has_transcript

        log = getattr(state, "conversation_log", None)
        history_key = _host("kiro_crew.dashboard.chat_utils", "_history_key_for")(key)
        floored = log is not None and has_floor(history_key) and has_transcript(log, history_key)
        meta = self._saved_meta(state, key)
        if (meta or floored) and str(meta.get("app") or "") != self._app:
            raise ChatSlotRefused(f"the saved conversation under {key!r} is not this app's")
        return meta

    def _saved_owner(self, state: Any, key: str) -> str:
        """The app a saved transcript under *key* records as its owner. Blocking."""
        return str(self._saved_meta(state, key).get("app") or "")

    def _state(self, state: Any) -> Any:
        if state is not None:
            return state
        getter = getattr(self._http_app, "get", None)
        return getter("state") if callable(getter) else None

    # ── slots ───────────────────────────────────────────────────────────────

    def get(self, state: Any, key: str) -> Any | None:
        """The live slot under *key* when it is this app's, else ``None``."""
        self.check_key(key)
        getter = getattr(state, "get_slot", None)
        slot = getter(key) if callable(getter) else None
        return slot if self.owns(slot) else None

    def slots(self, state: Any) -> list[Any]:
        """Every live slot this app owns, in the registry's order (seam level 24).

        A slot is listed when :meth:`owns` holds for it, so a slot whose key merely
        starts with this app's prefix (another app's, a person's chat under that
        name) is never listed. Live slots only: a slot idle cleanup dropped is not
        here until :meth:`restore` brings it back. Answers without blocking.
        """
        registry = getattr(state, "_slots", None) or {}
        return [slot for slot in list(registry.values()) if self.owns(slot)]

    def status(self, state: Any, key: str) -> dict[str, Any] | None:
        """A read-only status of this app's live slot *key*, with no transcript (seam level 24).

        ``None`` when no live slot under *key* is this app's. Otherwise the slot's
        state as its own sidebar row answers it (running, queued, waiting on an
        approval or a person, interrupted), its agent, workspace and model, and the
        role of each row it holds, never a row's text
        (``chat_slot_status.slot_status``). Seam level 52 adds the model's pick
        generation and whether the runtime wrote it, the backend's verdict on the model,
        and whether a retry carrying a turn's consumption callbacks is queued, never the
        entry or a callback. Seam level 130 adds ``sandbox_level``, the live process's
        wrap-reported tier: ``"off"`` for an off exit, ``""`` when not running or the
        wrap reports no tier (including a native Windows credential-mask launch).
        See ``chat_sandbox_floor.slot_sandbox_status``. Answers without blocking.
        """
        slot = self.get(state, key)
        if slot is None:
            return None
        status = _host("kiro_crew.apps.chat_slot_status", "slot_status")(slot)
        session_key = _host("kiro_crew.dashboard.chat_utils_slots", "effective_session_key")(slot)
        status.update(
            _host("kiro_crew.chat_sandbox_floor", "slot_sandbox_status")(state, session_key)
        )
        return status

    async def restore(self, state: Any, key: str, *, adopt_closed: bool) -> Any | None:
        """Bring *key*'s persisted transcript back into a cold slot; the slot, or ``None``.

        Slots live in memory, so a gateway restart or idle cleanup drops one while
        its transcript stays on disk. Call this before :meth:`open` on a key with no
        live slot, or the conversation starts empty. *adopt_closed* restores a
        transcript recorded as closed too: pass it for a slot whose lifecycle the
        app owns (idle cleanup closes those on idleness alone), and never for a key
        being created anew, which may carry an archived conversation.

        Returns the restored slot only when it is this app's. With no live slot, the
        saved transcript's recorded owner is read first (off the event loop): one
        another app or a person owns is never brought back, so nothing of it reaches
        the dashboard, and :meth:`open` refuses the key. ``None`` also when nothing
        was restored.
        """
        self.check_key(key)
        if state.get_slot(key) is None:
            if await asyncio.to_thread(self._saved_owner, state, key) != self._app:
                return None
        rehydrate = _host(
            "kiro_crew.dashboard.chat_persistence", "rehydrate_slot_from_history_async"
        )
        restored = await rehydrate(state, key, adopt_closed=adopt_closed)
        if not self.owns(restored):
            return None
        await _load_window(restored)
        return restored

    async def open(
        self,
        state: Any,
        key: str,
        *,
        hidden: bool = False,
        project: str | None = None,
        model: str | None = None,
        agent: str | None = None,
        workspace: str | None = None,
        memory_mode: str | None = None,
        sandbox: str | None = None,
    ) -> tuple[Any, bool]:
        """This app's slot under *key*, created when absent: ``(slot, created)``.

        A slot already under *key* that is not this app's (another app's, or an
        unscoped chat a person opened) raises :class:`ChatSlotRefused` and is left
        untouched: opening it would rewrite its ownership and pull its transcript
        into this app. So does a saved transcript under the key that records any
        other owner or, where the chat has a sandbox floor, none that can be read; it
        is read off the event loop when no slot is live. No await between
        the last lookup and the create, so nothing can put a slot under the key in
        between. Read the key back from ``slot.key``:
        the gateway folds it to the charset of a session file name. A slot restored
        as a sidebar row has its rows read in, off the event loop, before it is
        returned; :meth:`send` refuses one that has not. A legacy key
        (:meth:`is_legacy_key`, seam level 24) opens only a slot this app already
        holds, live or saved under its name; with neither it raises
        :class:`ChatSlotRefused` and creates nothing. Right after a gateway restart a
        saved chat of this app's may still be coming back: the call waits for it, and
        raises ``owed_tabs.ChatStillLoading`` (a ``ValueError``) when it takes too long,
        so the caller asks again.

        *hidden* creates the slot under this app's own mode, which keeps it out of
        the session lists (``apps/hidden_sessions.py``), the mode
        ``POST /api/chat/slots`` takes from an app that declares
        ``permissions.hiddenSessions``. It is asked of a new slot only, and only
        while ``may_hide_sessions`` holds for this app (read off the event loop);
        otherwise :class:`ChatSlotRefused` and nothing is created. An existing slot
        keeps the mode it has; :meth:`set_hidden` changes it.

        *project* and *model* (seam level 21) are stamped on a new slot only, as
        ``POST /api/chat/slots`` stamps a create's: *project* is judged by the same
        check that route runs (``slot_birth_project._resolved_birth_project``: a directory,
        no Windows share outside the gateway's roots, not a sensitive path, not
        overlapping the data home), off the event loop and before the last lookup,
        and a refusal raises :class:`ChatSlotProjectRefused` with the route's code
        and creates nothing; *model* must be a string, ``""`` the default, which the
        chat runner resolves at each turn as for any slot. An existing slot keeps the
        project and model it has, and neither is judged then.

        *agent* and *workspace* (seam level 24) are stamped on a new slot only too.
        *agent* is resolved by the route's own resolution
        (``slot_create._resolved_birth_bindings``, in the judged *project*'s scope),
        off the event loop and before the last lookup: one that would run the session
        as a Bot's own (``selects_bot_identity``) raises :class:`ChatSlotRefused`, is
        audited under this app, and creates nothing, and so does an agent the config
        cannot judge: a load or resolution that raises, or a load that could not read
        the rows naming the Bots (see :meth:`_judged_agent`). An
        agent nothing answers to is stamped as named, as the route stores it. With no
        *workspace*, the agent's bound workspace is stamped, the one the route derives;
        a *workspace* is stamped as named, as ``POST /api/chat/slots/{slot}/workspace``
        takes one. ``""`` or ``None`` leaves either to the slot's default.

        *memory_mode* (seam level 102) is stamped on a new slot only, as
        ``POST /api/chat/slots`` stamps a create's: ``"persistent"`` (``"normal"`` is
        accepted for it), ``"incognito"`` or ``"temporary"``; anything else raises
        :class:`ValueError` and creates nothing. ``""`` or ``None`` leaves the slot's
        default, ``"persistent"``. An existing slot keeps the mode it has, and a mode
        can only be tightened afterwards, never loosened, so the app's pick cannot
        reopen what the Gateway has already closed.

        *sandbox* (seam level 130) sets a new chat's immutable floor before
        publishing its slot. It accepts ``auto``, ``standard``, ``cc``, ``strict``
        or ``off``; a new floor cannot be looser than the gateway's request.
        A live slot, saved app metadata (even without messages), or saved floor
        makes this an existing chat. Its saved floor must already cover the
        request, otherwise ``SandboxFloorRefused(code="sandbox_floor_fixed")``
        leaves the record, cache and slot unchanged. No record means no floor.
        An omitted floor changes nothing. Legacy keys never create a record.
        A key equal to a floored chat's up to letter case is refused.
        Such a chat is never linked to another session, nor another chat to it.
        Every start restores the fixed floor; a process below it is refused with
        an instruction to open a new chat, never restarted. Where the operator
        allows an unwrapped spawn, :meth:`status` reports its unmeasured tier as
        ``sandbox_level=""``; a requested floor is not proof of an applied tier.
        """
        self.check_key(key)
        for name, value in (
            ("model", model),
            ("agent", agent),
            ("workspace", workspace),
            ("memory_mode", memory_mode),
            ("sandbox", sandbox),
        ):
            if value is not None and not isinstance(value, str):
                raise ValueError(f"{name} must be a string")
        from kiro_crew import chat_sandbox_floor as floors
        from kiro_crew.dashboard.chat_utils_awaits import run_to_completion
        from kiro_crew.dashboard.slot_ownership import live_case_alias_reason

        # Normalize the request here; the gateway minimum applies only at birth.
        requested = floors.judged_floor(sandbox, "off")
        birth_memory_mode = _birth_memory_mode(memory_mode)
        if not (named := await usable(state, key, self._app, own=True)):
            raise ValueError(audited("chat_slot_create", self._app))
        fold = _host("kiro_crew.dashboard.state_parts.slot_directory", "_normalize_slot_key")
        key = type(named)(fold(named))  # the folded key keeps the name's verdict
        existing = state.get_slot(key)
        if existing is not None:
            self._require_own(existing)
            await _load_window(existing)
            if sandbox is None:
                return existing, False
        log = state.conversation_log
        meta: dict[str, Any] = {}
        birth_project = ""
        birth_workspace = ""
        if existing is None:
            meta = await asyncio.to_thread(self._own_saved_meta, state, key)
            if self.is_legacy_key(key) and str(meta.get("app") or "") != self._app:
                # A legacy prefix is not namespaced to this app: it reaches a slot the
                # app already holds (live, or saved under its name) and mints none.
                self._audit_denial("chat_slot_create", key, LEGACY_KEY_DENIED)
                raise ChatSlotRefused(
                    f"{key!r} is a legacy key: it opens only a slot this app already holds"
                )
            # Its saved chat may be on its way back after a restart: the restore builds it.
            await _host("kiro_crew.dashboard.owed_tabs", "until_not_owed")(state, key)
            if hidden:
                may_hide = _host("kiro_crew.apps.hidden_sessions", "may_hide_sessions")
                if not await asyncio.to_thread(may_hide, self._app):
                    raise ChatSlotRefused(
                        f"{self._app!r} may not hide its chats: it must declare "
                        "permissions.hiddenSessions and be enabled and trusted"
                    )
            if project is not None:
                birth_project = await self._judged_project(project)
            if agent:
                birth_workspace = await self._judged_agent(key, agent, birth_project)

        own_key = _host("kiro_crew.dashboard.chat_utils", "_history_key_for")(key)
        provider_for = getattr(getattr(state, "sessions", None), "get_provider", None)
        provider = provider_for(own_key) if callable(provider_for) else None
        created_floor = ""

        def check_key_is_free() -> None:
            if existing is None and makes_no_chat(key):  # its chat closed meanwhile
                raise ValueError(audited("chat_slot_create", self._app))
            if log is not None and log.delete_in_flight(own_key):
                raise ChatSlotRefused("this session is being deleted; try again")
            if requested and existing is None:
                alias = live_case_alias_reason(state, key, own_key)
                if alias:
                    raise ChatSlotRefused(alias)

        def prepare() -> str:
            nonlocal created_floor
            # Read before the lock: every chat's start waits for that one.
            taken = bool(
                requested and existing is None and log is not None
            ) and floors.saved_in_another_case(log, own_key)
            with floors._WRITE_LOCK:
                saved = floors.read_floor(own_key)
                if floors.other_spelling(own_key):
                    raise ChatSlotRefused(
                        f"a chat with a sandbox floor has the key {key!r} up to letter case"
                    )
                saved_meta = self._own_saved_meta(state, key) if existing is None else meta
                known = existing is not None or provider is not None or saved_meta or saved
                # A transcript whose metadata cannot be read is still a chat.
                if known or (
                    sandbox is not None and log is not None and floors.has_transcript(log, own_key)
                ):
                    floors.check_fixed_floor(saved, requested)
                    return saved
                if self.is_legacy_key(key):
                    raise ChatSlotRefused(f"{key!r} is a legacy key: its saved chat is gone")
                floor = (
                    ""
                    if sandbox is None
                    else floors.judged_floor(
                        sandbox, _host("kiro_crew.sandbox", "configured_sandbox_mode")()
                    )
                )
                if floor and taken:
                    raise ChatSlotRefused(f"a saved chat has the key {key!r} up to letter case")
                if floor:
                    # Cache publication waits for the winning slot's mint on the loop.
                    created_floor = floor
                    return floors.save_floor(own_key, floor)
                return ""

        async def publish() -> tuple[Any, bool] | None:
            nonlocal created_floor
            async with floors.open_lock(own_key):
                if state.get_slot(key) is not existing:
                    return None
                check_key_is_free()
                try:
                    saved = await asyncio.to_thread(prepare)
                    current_meta = (
                        await asyncio.to_thread(self._saved_meta, state, key)
                        if existing is None
                        else meta
                    )
                    changed = state.get_slot(key) is not existing or current_meta != meta
                    changed |= callable(provider_for) and provider_for(own_key) is not provider
                    if changed:
                        if created_floor:
                            await asyncio.to_thread(floors.remove_floor, own_key)
                            created_floor = ""
                        return None
                    check_key_is_free()
                    if existing is not None:
                        return existing, False
                    # No await separates the final ownership check, cache and mint.
                    if saved:
                        floors.note_floor(own_key, saved)
                    elif provider is None:
                        floors._FLOORS.pop(floors._key(own_key), None)
                    # An empty model leaves the choice to the chat runner, as the
                    # route does, and an empty agent or workspace leaves the slot's
                    # own default.
                    chosen = {
                        field: value
                        for field, value in (
                            ("model", model),
                            ("agent", agent),
                            ("workspace", workspace or birth_workspace),
                            ("memory_mode", birth_memory_mode),
                        )
                        if value
                    }
                    if hidden:
                        chosen["mode"] = self._app
                    slot = state.get_or_create_slot(name=key, app=self._app, **chosen)
                    self._require_own(slot)
                    if birth_project and not getattr(slot, "project", ""):
                        slot.project = birth_project
                    return slot, True
                except Exception:
                    if created_floor:
                        await asyncio.to_thread(floors.remove_floor, own_key)
                    raise

        result = await (publish() if sandbox is None else run_to_completion(publish()))
        if result is not None:
            return result
        # The lock is released before retrying the ordinary ownership/legacy checks.
        return await self.open(
            state,
            key,
            hidden=hidden,
            project=project,
            model=model,
            agent=agent,
            workspace=workspace,
            memory_mode=memory_mode,
            sandbox=sandbox,
        )

    async def _judged_project(self, project: str) -> str:
        """*project* resolved by the new-chat route's own check, or :class:`ChatSlotProjectRefused`."""
        judge = _host("kiro_crew.dashboard.chat_handlers", "_resolved_birth_project")
        resolved, refusal = await judge(project, caller=f"app:{self._app}")
        if refusal is None:
            return str(resolved)
        _status, payload = refusal
        raise ChatSlotProjectRefused(
            str(payload.get("code") or "not_a_directory"),
            f"project refused: {payload.get('error') or 'not a directory'}",
        )

    async def _judged_agent(self, key: str, agent: str, project: str) -> str:
        """The workspace *agent* is bound to, or :class:`ChatSlotRefused`.

        Judged by the rule the new-chat route applies to an app
        (``slot_ownership.app_agent_refusal``): an agent whose bindings run as a Bot's
        own is refused, and so is one the config cannot judge. That last case fails
        closed exactly when the config load raises, the resolution raises, or the
        load could not read the rows that name the Bots (``config.json`` or
        ``config.local.json`` present but unparseable and loaded as defaults, or its
        ``agents`` section discarded on this read: ``bot_rows_unreadable``). Where the
        loader serves the endorsed copy of an unparseable file, the read succeeds and
        the agent is judged on that copy. Each refusal writes one denial row.
        """
        handlers = "kiro_crew.dashboard.chat_handlers"
        unavailable = str(_host(handlers, "AGENT_CHECK_UNAVAILABLE"))
        try:
            cfg = await asyncio.to_thread(_host(handlers, "KiroCrewConfig").load)
            resolve = _host(handlers, "_resolved_birth_bindings")
            bindings = await resolve(cfg, agent, project_dir=project or None)
        except Exception as exc:  # noqa: BLE001 - an unchecked agent is refused
            logger.warning("%s: could not resolve agent %r", self._app, agent, exc_info=True)
            self._audit_denial("chat_slot_create", key, unavailable)
            raise ChatSlotRefused(f"agent {agent!r} could not be checked") from exc
        reason = str(_host(handlers, "app_agent_refusal")(cfg, bindings) or "")
        if reason:
            self._audit_denial("chat_slot_create", key, reason)
            if reason == unavailable:
                raise ChatSlotRefused(f"agent {agent!r} could not be checked")
            raise ChatSlotRefused(reason)
        if not getattr(bindings, "requested_resolved", True):
            logger.info("%s: agent %r resolves to no agent yet; stamped as named", self._app, agent)
        return str(_host(handlers, "_workspace_name_for_dir")(cfg, bindings.workspace_dir) or "")

    def set_title(self, state: Any, slot: Any, title: str, *, only_untitled: bool = False) -> bool:
        """Title this app's *slot* and push it to the sidebar; whether it was set.

        *only_untitled* leaves a slot that already has a title alone (one the user
        renamed keeps their name). The sidebar push reaches every connected
        dashboard, so the title is stored redacted, and withheld (``False``, the
        slot untouched) when redaction fails.
        """
        self._require_live(state, slot)
        if only_untitled and getattr(slot, "_titled", False):
            return False
        try:
            scrubbed = self._scrub.outbound(str(title)).text
        except Exception:  # noqa: BLE001 - a failed scrub withholds, never passes through
            logger.warning("%s: redaction failed; withholding a slot title", self._app)
            return False
        slot.title = scrubbed
        slot._titled = True
        # The title lives on the transcript's metadata line, and the periodic flush
        # saves only a dirty slot: an idle slot would otherwise keep it in memory only.
        slot._dirty = True
        push = getattr(state, "push_slot_title", None)
        if callable(push):
            push(slot.key, slot.title)
        return True

    def set_model(self, state: Any, slot: Any, model: str) -> str:
        """Point this app's *slot*'s next turn at *model*; ``""`` once set, else why it waits.

        Seam level 24. Between turns only, as a queued ``session_set_model`` pick lands:
        a running slot, a picker transaction in flight, another alias mid-turn or a
        queued pick answers its reason and writes nothing, so the caller asks again
        later; otherwise the deferred session reset is armed, so the next turn resumes
        the conversation on *model* and the running session is never cut. A slot linked
        to a session that is not its own (a channel thread) raises
        :class:`ChatSlotRefused`, as the model picker refuses an app there. *model* is
        held to the model picker's rules for a caller that is not the owner: ``""`` is
        the default, an id the slot's harness cannot run raises ``ValueError`` and the
        "Auto (decision model)" entry raises :class:`ChatSlotRefused`
        (``chat_slot_controls.switch_model``).
        """
        self._require_live_audited(state, slot, "slot_model")
        if not isinstance(model, str):
            raise ValueError("model must be a string")
        switch = _host("kiro_crew.apps.chat_slot_controls", "switch_model")
        return str(switch(state, slot, model, app=self._app))

    def revoke_trust(self, state: Any, slot: Any) -> bool:
        """Take auto-approval off this app's *slot*; whether it held it (seam level 24).

        Only removes: the slot's trust and that of every slot sharing its session are
        cleared and the session's cached auto policy is dropped, so the next tool call
        asks again (``chat_utils_slots.revoke_slot_trust``). Nothing is granted, no
        approval mode is set, and a read-only trust or a scoped grant is left alone. A
        slot bound to a session that is not its own raises :class:`ChatSlotRefused`
        (``chat_slot_controls.revoke_trust``).
        """
        denied = str(_host("kiro_crew.dashboard.chat_handlers", "SESSION_CONTROL_DENIED"))
        self._require_live_audited(state, slot, "chat_mode", foreign_reason=denied)
        revoke = _host("kiro_crew.apps.chat_slot_controls", "revoke_trust")
        return bool(revoke(state, slot, app=self._app))

    async def set_hidden(self, state: Any, slot: Any, hidden: bool) -> bool:
        """Take this app's idle *slot* out of the session lists, or put it back; whether it moved.

        Seam level 103. ``True`` switches the slot to this app's own mode, the mode
        :meth:`open` gives a hidden chat, and ``False`` to a plain chat, through the switch
        ``PATCH /api/chat/slots/{slot}/mode`` runs (``chat_folders._switch_slot_mode``).
        Hiding is taken only while ``may_hide_sessions`` holds for this app (read off the
        event loop) and only from plain or this app's own mode. ``False`` while a turn or
        subagent work runs on the slot: nothing changes, so ask again later.
        :class:`ChatSlotRefused`, with one denial row each as the route writes, for a slot
        that is not this app's live one or whose transcript is not its own and for a member
        thread, and, when hiding, for a crew-bound slot, a slot in another mode, or an app
        that may not hide. ``False`` makes any other slot plain, as the route does.
        """
        self._require_live_audited(state, slot, "chat.slot_mode")
        if not isinstance(hidden, bool):
            raise ValueError("hidden must be a bool")
        folders = "kiro_crew.dashboard.chat_folders"
        history_key = _host(folders, "slot_history_key")(slot)
        if not _host(folders, "app_owns_transcript")(state._slots, self._app, history_key):
            self._audit_denial(
                "chat.slot_mode", slot.key, "app does not own this slot's transcript"
            )
            raise ChatSlotRefused(f"the transcript of chat slot {slot.key!r} is not this app's")
        switch = _host(folders, "_switch_slot_mode")
        status, body = await switch(
            state,
            slot.key,
            slot,
            self._app if hidden else "",
            app=self._app,
            history_key=history_key,
        )
        if status == 200:
            return True
        if body.get("code") == "session_running":
            return False
        raise ChatSlotRefused(f"chat slot {slot.key!r} was not switched: {body.get('error')}")

    def set_close_hooks(
        self,
        on_closed: Callable[[str], Awaitable[None] | None],
        on_undone: Callable[[str], Awaitable[None] | None],
    ) -> None:
        """Be told, by slot key, when one of this app's slots is closed and when that is undone.

        Seam level 24, by reference to the teardown registry under this app's name, so
        the gateway calls the pair only for a slot stamped with it. *on_closed* runs
        before a person's close (or :meth:`archive`) commits, and one that raises fails
        the close; *on_undone* runs when a close that already told the app fails after
        all. Registered together, replacing an earlier pair; the registry is process
        memory, so register again after a restart (``chat_slot_controls.set_close_hooks``).
        """
        _host("kiro_crew.apps.chat_slot_controls", "set_close_hooks")(
            self._app, on_closed, on_undone
        )

    def clear_close_hooks(self) -> None:
        """Drop this app's close hook pair (seam level 24). Safe when none is registered."""
        _host("kiro_crew.apps.chat_slot_controls", "clear_close_hooks")(self._app)

    def track(self, state: Any, task: asyncio.Task[Any]) -> None:
        """Hold *task* with the gateway's background work until it finishes.

        The gateway cancels and awaits those at shutdown, so an app's follow-up
        task on a slot (a settlement, a release) is not dropped mid-write.
        """
        _track(state, task)

    # ── turns ───────────────────────────────────────────────────────────────

    def send(
        self,
        state: Any,
        slot: Any,
        message: str,
        *,
        meta: dict[str, Any] | None = None,
        append_user: bool = True,
        user_origin: bool = False,
        typed: bool = True,
        on_consumed: Callable[[bool], None] | None = None,
        on_irreversibly_consumed: Callable[[], Awaitable[None] | None] | None = None,
        reservation: asyncio.Task[Any] | None = None,
    ) -> asyncio.Task[Any] | None:
        """Start a turn on this app's *slot*, or queue *message* behind the one running.

        Returns the turn's task, or ``None`` when the message was queued; a queued
        message carries no consumption callbacks, so a caller that needs them
        checks for ``None``. A queued message keeps *user_origin* only when it is
        also *typed*: the queue drain runs every entry as typed, so a composed
        message queued with the person's origin would pass the guards that only a
        typed message may. *reservation* is the task :meth:`reserve` returned:
        while ``slot.task`` is still that reservation it is released and the turn
        starts in its place, with no await in between. *meta*
        rides on the user row (and on the queue entry, so a queued message keeps
        it). *append_user* adds the user row before the turn; pass ``False`` when
        it is already there. *user_origin* says a person sent this text (so a
        session directive in it may act on the user's behalf) and *typed* that
        they typed it rather than composed it from a template; both default to
        the cautious answer. The app's own message (no *user_origin*) finishes
        without the turn-complete chime, and a person's message (*user_origin*,
        typed or not) finishes with it; this marks the sound only, never the actor
        or the authority.
        *on_consumed* and *on_irreversibly_consumed* are the
        chat runner's own consumption callbacks, passed through. A slot restored as
        a sidebar row must come through :meth:`open` or :meth:`restore` first, which
        read its rows in off the event loop; one that has not raises
        ``RuntimeError``. A process below the chat's fixed sandbox floor gets no message:
        the turn ends with an error row whose ``code`` is ``chat_below_sandbox_floor``.

        A ``sendId`` in *meta* is checked by the dashboard's own rule
        (``chat_delivery.normalize_send_id``, seam level 21): an id outside its
        alphabet or length, or one the credential scan would redact, is dropped
        before the user row or the queue entry carries it, as ``POST /api/chat``
        treats it as absent. It is persisted and pushed without the outbound
        redaction the message text gets, so it is never rewritten, only kept or
        dropped.
        """
        self._require_live(state, slot)
        meta = _with_usable_send_id(meta)
        if getattr(slot, "window_pending", False) is True:
            raise RuntimeError("open() the slot first: its rows are not read in yet")
        if reservation is not None and getattr(slot, "task", None) is reservation:
            slot.task = None
        if getattr(slot, "running", False):
            self._queue(
                state,
                slot,
                message,
                meta=meta,
                user_origin=user_origin and typed,
                person_sent=user_origin,
            )
            return None
        run_chat = _host("kiro_crew.dashboard.chat_runner", "_run_chat")
        spawn = _host("kiro_crew.dashboard.turn_dispatch", "spawn_guarded_turn")
        if append_user:
            # A note a restart left held on this idle slot is owed to this turn,
            # above its user row, as every direct turn starter delivers it.
            flush_restored_hold = _optional_host(
                "kiro_crew.dashboard.slot_buffers", "flush_restored_hold"
            )
            if flush_restored_hold is not None:
                flush_restored_hold(slot, logger=logger)
            # No composer drew the app's row, so an open chat is sent it now: as typed
            # when a person typed it in the app, else with the display redaction.
            _host("kiro_crew.dashboard.state", "append_and_surface")(
                state,
                slot,
                "user",
                message,
                meta=meta or None,
                broadcast_user=True,
                display_redacted=not (user_origin and typed),
            )
        turn = run_chat(
            state,
            slot,
            message,
            _directive_user_origin=user_origin,
            _message_is_typed=typed,
            _turn_actor=_APP_TURN_ACTOR,
            # Only the app's own send is known automation; a person's chimes.
            _sound_automation=None if user_origin else True,
            _on_consumed=on_consumed,
            _on_irreversibly_consumed=on_irreversibly_consumed,
        )
        # Under the operator's unattended-turn cap, as an app's own /api/chat turn
        # is: it queues behind the cap and is counted there (inert for a slot a
        # person is driving).
        capped = getattr(state, "run_background_turn", None)
        if callable(capped):
            turn = capped(slot, turn)
        # The gateway's guarded start, the one /api/chat uses: the session's turn
        # ceiling, the task held with the gateway's background work, a failure card
        # the dashboard shows, and the hand-off of a queue that a turn the cap
        # abandoned before it started leaves behind.
        task = spawn(state, slot, turn)
        slot.task = task
        state.push_slots_update()
        return task

    def _queue(
        self,
        state: Any,
        slot: Any,
        message: str,
        *,
        meta: dict[str, Any] | None,
        user_origin: bool,
        person_sent: bool,
    ) -> None:
        try:
            # An app slot is scoped, so an UNSTAMPED entry would fail the drain's
            # closed-world re-check; the stamp records the containment that held
            # at admission, as every plain queue producer does.
            containment_meta = _host("kiro_crew.dashboard.session_control", "containment_meta")
            actor_key = _host("kiro_crew.dashboard.chat_delivery", "TURN_ACTOR_META_KEY")
            sound_key = _host("kiro_crew.dashboard.chat_delivery", "SOUND_AUTOMATION_META_KEY")
            # Sound only: the app's own send drains quietly, a person's chimes. The
            # SDK sets the mark, so a caller's own copy of the key is dropped.
            entry_meta = {k: v for k, v in (meta or {}).items() if k != sound_key}
            sound = {} if person_sent else {sound_key: True}
            slot.queue_append(
                message,
                meta={
                    **entry_meta,
                    **containment_meta(state, slot),
                    actor_key: _APP_TURN_ACTOR,
                    **sound,
                },
                directive_user_origin=user_origin,
            )
        except Exception:
            logger.debug("%s: queueing a message failed", self._app, exc_info=True)
        try:
            # `queued` is not a role the slot keeps off the global push, so this
            # row reaches every connected dashboard: redacted, or withheld.
            slot.append("queued", self._redacted(message))
        except Exception:
            logger.debug("%s: the queued row could not be added", self._app, exc_info=True)
        state.push_slots_update()

    def _redacted(self, text: str) -> str:
        if not isinstance(text, str) or not text:
            return text or ""
        try:
            return self._scrub.outbound(text).text
        except Exception:  # noqa: BLE001 - a failed scrub withholds, never passes through
            logger.warning("%s: redaction failed; withholding a queued message", self._app)
            return QUEUED_TEXT_WITHHELD

    def reserve(self, state: Any, slot: Any) -> asyncio.Task[Any] | None:
        """Mark this app's idle *slot* busy for the calling task; the reservation, or ``None``.

        For a request that must validate across awaits before it starts a turn:
        while the reservation holds, every other starter sees the slot running and
        queues. A dashboard message that passed its own idle check first may still
        take ``slot.task``, so compare it with the returned reservation before
        starting the turn. When the calling task ends while it still holds the
        reservation, it is released, and anything queued meanwhile is handed to the
        gateway's queue drain. ``None`` when a turn is already running.
        """
        self._require_live(state, slot)
        if getattr(slot, "running", False):
            return None
        reservation = asyncio.current_task()
        if reservation is None:  # pragma: no cover - a route always runs in a task
            return None
        slot.task = reservation

        def _release(done: asyncio.Task[Any]) -> None:
            if getattr(slot, "task", None) is not done:
                return
            slot.task = None
            if not getattr(slot, "_queue", None):
                return
            start_next = _host("kiro_crew.dashboard.chat_runner", "_start_next_queued_turn")
            drain = asyncio.create_task(start_next(state, slot))
            slot.task = drain
            _track(state, drain)

        reservation.add_done_callback(_release)
        return reservation

    def discard_queued(self, slot: Any) -> None:
        """Drop everything that would start a successor turn on this app's *slot*.

        The chat runner's end-of-turn block runs on a cancel as on a clean finish,
        and it starts the next queued message, re-queues unconsumed steers, or runs
        a pending subagent synthesis. A stop that only ended the turn would hand the
        agent its next prompt. :meth:`stop_turn` and :meth:`archive` call this
        before they stop anything; call it yourself only to clear without stopping.

        A peer's steer held for the turn's next tool call is dropped too (the turn's
        hand-off would queue it at the head), and its sender is told, as a hard stop
        tells it.
        """
        self._require_own(slot)
        self._discard_queued(slot, self._state(None))

    def _discard_queued(self, slot: Any, state: Any) -> None:
        """:meth:`discard_queued` with the dashboard *state* a held steer's notice needs.

        A sub-agent report it drops, queued or held, has its delivery settled as the
        dashboard's own discards settle it, so a restart does not announce it again.
        """
        if getattr(slot, "_deferred_steers", None):
            try:
                self._discard_held_steers(state, slot)
            except Exception:
                logger.debug("%s: could not discard held steers", self._app, exc_info=True)
        self._forget_pending_steers(slot)
        # Reports as a Stop's hold reads them: the ledger is keyed by a report's text.
        queue_drain = "kiro_crew.dashboard.chat_turn.queue_drain"
        kind = _host("kiro_crew.dashboard.chat_utils", "SUBAGENT_COMPLETION_KIND")
        replays = _host(queue_drain, "_REPLAYS_COMPLETION_KEY")
        dropped = [
            item["content"]
            for attr in ("_queue", "_held_reports")
            for item in getattr(slot, attr, None) or ()
            if isinstance(item, dict)
            and (item.get("kind") == kind or item.get(replays) is True)
            and isinstance(item.get("content"), str)
        ]
        # ``_held_reports``: the sub-agent reports a person's Stop set aside.
        for attr in ("_queue", "_pending_steers", "_held_reports"):
            seq = getattr(slot, attr, None)
            if seq is None:
                continue
            try:
                seq.clear()
            except Exception:
                logger.debug("%s: could not clear %s", self._app, attr, exc_info=True)
        if dropped:
            try:
                _host(queue_drain, "settle_drained_subagent_notices")(state, slot, dropped)
            except Exception:
                logger.debug("%s: could not settle the dropped reports", self._app, exc_info=True)
        try:
            slot._pending_synthesis = False
        except Exception:
            logger.debug("%s: could not clear the pending synthesis", self._app, exc_info=True)

    def _forget_pending_steers(self, slot: Any) -> None:
        """Drop each pending steer with the per-text records kept beside it.

        Those records are keyed by the text alone, so one left behind is read as the
        provenance of the next steer with the same text: an automation origin on a
        person's words. A steer whose RPC is still awaiting keeps its records, which
        that call settles itself when it resumes.
        """
        in_flight = getattr(slot, "_steer_rpc_in_flight", None) or ()
        forget = _host("kiro_crew.dashboard.steer_retract", "forget_pending_steer")
        for message in list(getattr(slot, "_pending_steers", None) or ()):
            if message in in_flight:
                continue
            try:
                forget(slot, message)
            except Exception:
                logger.debug("%s: could not forget a pending steer", self._app, exc_info=True)

    def _discard_held_steers(self, state: Any, slot: Any) -> None:
        """Discard *slot*'s held steers, telling each sender, as ``turn_stop`` does."""
        containment = importlib.import_module(
            "kiro_crew.dashboard.session_control_parts.delivery_containment"
        )

        def _notify(held: Any) -> None:
            if state is None:
                return
            containment.notify_send_origin_discarded(
                state,
                entry_meta=held.origin_meta,
                target_slot=slot,
                text=held.text,
                cause=(
                    containment.SEND_DISCARD_HARD_STOP_STEER
                    if held.steer_id in slot._deferred_steer_delivered
                    else containment.SEND_DISCARD_HARD_STOP
                ),
            )

        _host("kiro_crew.dashboard.deferred_steer", "discard_all")(slot, _notify)

    async def stop_turn(self, state: Any, slot: Any) -> bool:
        """Stop the turn running on this app's *slot*, keeping the slot and its transcript.

        Drops queued work first, then asks the session to stop cooperatively
        (skipped while an automatic compaction holds the session, which would
        decline it), then cancels the turn task and waits up to
        :data:`TURN_CANCEL_WAIT_SECS` for it. Returns whether a turn was running.
        """
        self._require_live(state, slot)
        if not getattr(slot, "running", False):
            return False
        history_key = _host("kiro_crew.dashboard.chat_utils", "_history_key_for")(slot.key)
        self._discard_queued(slot, state)
        # Read before the cooperative stop's await: the turn can end during it and a
        # successor take ``slot.task``, which this stop must not cancel.
        task = getattr(slot, "task", None)
        compacting = _optional_host("kiro_crew.session_lifecycle", "compaction_in_flight")
        sessions: Any = getattr(state, "sessions", None)
        if compacting is None or not compacting(sessions, history_key):
            try:
                await sessions.stop_turn(history_key, force=False)
            except Exception:
                logger.debug("%s: cooperative stop failed", self._app, exc_info=True)
        if task is not None and not task.done():
            task.cancel()
            await _await_cancelled(task, "stopping a turn")
        return True

    async def start_now(self, state: Any, slot: Any) -> dict[str, Any]:
        """Start the turn queued for admission on this app's *slot* now (seam level 116).

        Shared Crew's Start now (``chat_slot_start_now``): the turn leaves the fair queue
        and takes a slot over the limit that held it, within the host-wide cap, of which
        all apps together hold at most one. Answers the route's JSON body: 200's
        ``started`` body, also for a turn already admitted, or ``{"error", "code"}`` with
        ``not_queued``, ``start_now_limit``, ``memory_floor`` or ``runtime_error``. A slot
        that is not this app's live slot answers ``code: slot_not_found``, as the route
        does for one an app may not act on.
        """
        try:
            own: Any = self._require_live(state, slot)
        except ChatSlotRefused:
            own = None
        run = _host("kiro_crew.apps.chat_slot_start_now", "start_now_for_app")
        result: dict[str, Any] = await run(self._app, own)
        return result

    async def archive(self, state: Any, slot: Any) -> bool:
        """Remove this app's *slot*, ending its turn, and save its transcript as closed.

        Through the gateway's own close (``close_slot``, what a tab's close button
        runs), which retires the slot's AutoNudge loop, cancels the turn, persists
        the slot as closed, tears its session down, and owns every race on the way:
        a refused save, a session deleted meanwhile, a same-key slot opened during
        the close. Queued work is dropped first, so the cancelled turn starts
        nothing. A *slot* that is not the one the registry holds under its key
        (replaced since the caller captured it) is left alone. A slot-close hook
        this app registered runs, as for a person's close.

        A running turn is cancelled BEFORE the close and waited for up to
        :data:`TURN_CANCEL_WAIT_SECS` (seam level 21). One that outlives the wait
        (a provider that suppresses cancellation) keeps the slot registered and
        open, untouched by the close, and the archive answers ``False``: the slot
        stays addressable for a retry once the turn ends, and the caller knows a
        task that can still act for it is alive. So does a turn the queue started
        on the slot during the wait, in place of the cancelled one.

        Returns ``False`` when the close did not commit, too: the gateway has put
        the slot back where the key allows, and the caller should not report the
        conversation gone.
        """
        self._require_own(slot)
        if state.get_slot(slot.key) is not slot:
            return True
        self._discard_queued(slot, state)
        task = getattr(slot, "task", None)
        if task is not None and not task.done():
            task.cancel()
            await _await_cancelled(task, "archiving a slot")
            if not task.done():
                logger.warning(
                    "%s: a cancelled turn outlived the wait; the slot stays open", self._app
                )
                return False
            if state.get_slot(slot.key) is not slot:
                return True
            # The wait is an await: a send in it may have queued work again, and the
            # queue's hand-off may already have started the next turn on this slot.
            self._discard_queued(slot, state)
            successor = getattr(slot, "task", None)
            if successor is not None and successor is not task and not successor.done():
                logger.warning(
                    "%s: a queued turn started while the cancelled one ended; the slot "
                    "stays open",
                    self._app,
                )
                return False
        close = _host("kiro_crew.dashboard.chat_handlers", "close_slot")
        try:
            await close(state, slot, slot.key)
        except Exception:
            logger.warning("%s: closing a slot did not commit", self._app, exc_info=True)
            return False
        return True

    @staticmethod
    def _app_rows(rows: Any) -> list[Any]:
        # A call's own fields are for the machine owner alone.
        clean = _host("kiro_crew.dashboard.crew_tool_data", "rows_without_tool_data")
        return list(clean(rows))

    async def transcript(self, state: Any, key: str) -> list[Any]:
        """The rows of this app's slot *key*: the live slot's, else the saved ones.

        Raw rows, as the slot holds them less what only the owner reads
        (``dashboard/crew_tool_data.META_KEY``): redact before serving them anywhere. A
        live slot under *key* that is not this app's yields ``[]``, and so does a
        saved transcript that does not record this app as its owner. Every disk
        read runs off the event loop.
        """
        self.check_key(key)
        live = state.get_slot(key)
        if live is not None:
            if not self.owns(live):
                return []
            await _load_window(live)
            if getattr(live, "messages", None):
                return self._app_rows(live.messages)
        log = getattr(state, "conversation_log", None)
        if log is None:
            return []
        history_key = _host("kiro_crew.dashboard.chat_utils", "_history_key_for")(key)

        def _read() -> list[Any]:
            # Asked unlocked first, so a key this app has no claim on makes no lock file.
            if self._saved_owner(state, key) != self._app:
                return []
            # Asked again under the hold the read runs in: a delete and recreate
            # between them would hand over another owner's rows.
            with log._locked(history_key):
                if self._saved_owner(state, key) != self._app:
                    return []
                # The rows a size rotation moved to the archive come first, as on screen.
                return self._app_rows(log._read_messages_with_rotated_head(history_key) or [])

        return await asyncio.to_thread(_read)

    # ── crew log ────────────────────────────────────────────────────────────

    async def append_log_entry(
        self, state: Any, key: str, action: str, data: dict[str, Any]
    ) -> SlotLogAppend:
        """Append one of this app's own entries to the crew log of its live slot *key*.

        Seam level 30. The entry is ``app:<this app>/<action>``, signed ``app:<this app>``,
        in the session log of the live slot under *key*, which must be this app's
        (:meth:`owns`) and run on its own session: any other slot raises
        :class:`ChatSlotRefused` and is audited. *action* is a plain name of at most 64
        characters and *data* a JSON object, else ``ValueError``. An entry that does not
        fit one crew log line, an exhausted per-app byte budget, a slot with no crew log
        yet and an append the writer refused raise ``ChatSlotLogError`` with its ``code``.
        Answers whether the entry was read back from the log, with the entry as the log
        holds it (``chat_slot_crew_log.append_entry``).
        """
        append = _host("kiro_crew.apps.chat_slot_crew_log", "append_entry")
        return await append(self, state, key, action, data)

    async def read_log(
        self,
        state: Any,
        key: str,
        *,
        since: SlotLogCursor | None = None,
        limit: int = 0,
        legacy: bool = False,
    ) -> SlotLogRead:
        """This app's own entries in the crew log of its slot *key*, oldest first (seam level 30).

        Only the entries signed with this app's name under its own type namespace, across
        every unit the slot ran under: never a turn's entry, never another app's. The
        slot is this app's when the live slot under *key* is (:meth:`owns`) or, with none
        live, when its saved conversation records this app; any other key raises
        :class:`ChatSlotRefused` and is audited. *since* is the cursor an earlier read
        returned, and the read continues after it unless it cannot do so in order
        (``restarted``). *limit* caps the entries returned (``0`` is the most a read
        returns), and a read it stops answers ``complete=False``
        (``chat_slot_crew_log.read_entries``).

        *legacy* (seam level 53) also returns, from the same units, the entries of the
        core types this app's adoption pin row names (``legacyLogEntryTypes``) that the
        gateway's own writer signed: the record a former built-in's ledger appended before
        this seam existed. Each carries its whole type as ``legacy_type``. With no such
        row, or a row naming none, it reads what a read without it reads; a pin table or
        row that cannot be read refuses the read as ``crew_log_unreadable`` and is audited.
        """
        read = _host("kiro_crew.apps.chat_slot_crew_log", "read_entries")
        most = int(_host("kiro_crew.apps.chat_slot_crew_log", "READ_LIMIT"))
        chosen = most if limit == 0 and not isinstance(limit, bool) else limit
        return await read(self, state, key, since=since, limit=chosen, legacy=legacy)

    # ── AutoNudge ───────────────────────────────────────────────────────────

    def nudges(self, state: Any = None) -> AppNudges | None:
        """The live AutoNudge loops on this app's slots, or ``None`` when it is not running.

        A loop is this app's when a live slot under its key is (``owns``); a key
        spelled under the app's prefix proves nothing, since another app's name
        can extend this one's. A loop whose slot is not live is not listed here;
        :meth:`nudge_maintenance` reads saved ownership for those. *state*
        defaults to the gateway's dashboard state. Answers without blocking, so
        it may be read on the event loop.
        """
        get_instance = _optional_host("kiro_crew.autonudge", "get_instance")
        service = get_instance() if get_instance is not None else None
        if service is None:
            return None
        return AppNudges(self, service, self._state(state))

    def nudge_stop_reasons(self) -> dict[str, str]:
        """The ``stopped_reason`` values AutoNudge writes on a loop it stopped (seam level 24).

        By reference to ``kiro_crew.autonudge``, read at each call, so an app compares
        a loop's ``stopped_reason`` with the gateway's own spelling:
        ``stop_directive`` (the session asked its own loop to stop),
        ``session_start_failures`` (its cycles kept failing to get a session) and
        ``consecutive_failures`` (its delivered cycles kept failing).
        """
        return {
            name: str(_host("kiro_crew.autonudge", constant))
            for name, constant in _NUDGE_STOP_REASONS.items()
        }

    @asynccontextmanager
    async def nudge_maintenance(self, state: Any = None) -> AsyncIterator[AppNudges]:
        """This app's loops in the AutoNudge store, serialized with startup and peers.

        For recovery work that must see durable loops while no timer can fire: a
        loop paused with ``deactivate_and_wait`` stays paused until it is removed
        or the block exits. Ownership is read once on entry: a live slot's owner,
        else the owner its saved transcript records (read off the event loop).
        """
        state = self._state(state)
        service_cls = _host("kiro_crew.autonudge", "AutoNudgeService")
        async with service_cls.maintenance_service() as view:
            keys = {
                str(getattr(loop, "slot_key", "") or "")
                for loop in view.list_all()
                if self.is_own_key(getattr(loop, "slot_key", None))
            }
            cold = [key for key in keys if _live(state, key) is None]
            saved = await asyncio.to_thread(
                lambda: {key for key in cold if self._saved_owner(state, key) == self._app}
            )
            yield AppNudges(self, view, state, maintenance=True, saved_owned=frozenset(saved))

    async def arm_nudge(
        self,
        state: Any,
        slot: Any,
        *,
        message: str,
        idle_secs: int,
        max_cycles: int,
        stop_sentinel_path: str = "",
        caller: str = "",
        max_runtime_secs: int | None = None,
    ) -> tuple[Any | None, str | None, int]:
        """Arm an AutoNudge loop on this app's *slot*: ``(loop, error, status)``.

        Through the authorization chokepoint ``POST /api/autonudge`` uses, so the
        slot-ownership checks, message limits, the sensitive stop-sentinel refusal
        and the audit row are the same; ``source`` is always ``app:<this app>``.
        *caller* is the requesting user, for the audit row. A loop is armed only
        when *error* is ``None``. When AutoNudge is not running the answer is
        ``(None, <reason>, 503)``.

        *max_runtime_secs* bounds the loop: 1 up to the owner's
        ``monitoring.max_runtime_secs`` ceiling, which is also the default, so an
        app loop always ends, ``max_cycles=0`` included. Out of range is
        ``(None, <reason>, 400)``.

        The arm commits only while *slot* is still the live slot under its key, in
        the mode it was authorized in and not closing: the chokepoint hands the
        service its own admission check, asked under the service's lock as the arm
        commits, so an app passes none of its own.
        """
        self._require_live(state, slot)
        limits = _host("kiro_crew.monitoring.limits", "runtime_ceiling_secs")
        validate = _host("kiro_crew.monitoring.limits", "validate_runtime_secs")
        try:
            runtime = (
                limits()
                if max_runtime_secs is None
                else validate(max_runtime_secs, allow_unbounded=False)
            )
        except ValueError as exc:
            return None, str(exc), 400
        get_instance = _optional_host("kiro_crew.autonudge", "get_instance")
        service = get_instance() if get_instance is not None else None
        if service is None:
            return None, "AutoNudge is not running", 503
        authorize = _host("kiro_crew.autonudge_authz", "authorize_and_add_nudge")
        loop, error, status = await authorize(
            svc=service,
            state=state,
            slot_key=slot.key,
            message=message,
            idle_secs=idle_secs,
            max_cycles=max_cycles,
            stop_sentinel_path=stop_sentinel_path,
            max_runtime_secs=runtime,
            source=f"app:{self._app}",
            caller=caller,
        )
        return loop, error, status


class AppNudges:
    """One app's view of AutoNudge: only the loops on slots it owns.

    Built by :meth:`ChatSlotSDK.nudges` over the live service and by
    :meth:`ChatSlotSDK.nudge_maintenance` over the maintenance view. A loop is
    the app's when the slot under its key is: the live slot's ``_app``, or, in
    the maintenance view, the owner the slot's saved transcript records. Any
    other loop is invisible here, and acting on one by id raises
    :class:`ChatSlotRefused`.
    """

    __slots__ = ("_sdk", "_service", "_state", "_maintenance", "_saved_owned")

    def __init__(
        self,
        sdk: ChatSlotSDK,
        service: Any,
        state: Any,
        *,
        maintenance: bool = False,
        saved_owned: frozenset[str] = frozenset(),
    ) -> None:
        self._sdk = sdk
        self._service = service
        self._state = state
        self._maintenance = maintenance
        self._saved_owned = saved_owned

    def _own(self, loop: Any) -> bool:
        key = getattr(loop, "slot_key", None) if loop is not None else None
        if not self._sdk.is_own_key(key):
            return False
        live = _live(self._state, key)
        if live is not None:
            return self._sdk.owns(live)
        return key in self._saved_owned

    def get_by_slot(self, key: str) -> Any | None:
        """The loop on this app's slot *key*, or ``None``."""
        if not self._sdk.is_own_key(key):
            return None
        loop = self._service.get_by_slot(key)
        return loop if self._own(loop) else None

    def list_all(self) -> list[Any]:
        """Every loop on one of this app's slot keys, active or not."""
        return [loop for loop in self._service.list_all() if self._own(loop)]

    def _require_loop(self, loop_id: str) -> None:
        by_id = getattr(self._service, "get_by_id", None)
        if callable(by_id):
            found = self._own(by_id(loop_id))
        else:
            found = any(str(getattr(loop, "id", "")) == loop_id for loop in self.list_all())
        if not found:
            raise ChatSlotRefused(f"AutoNudge loop {loop_id!r} is not one of this app's")

    async def remove(self, loop_id: str, *, stop_reason: str = "") -> bool:
        """Remove this app's loop *loop_id*; whether it was removed from the store.

        *stop_reason* names it in the stop line. The live service answers ``False``
        when it refused the removal (a maintenance quiesce holds the loop), and the
        loop stays stored. Inside :meth:`ChatSlotSDK.nudge_maintenance` the view
        removes under the lock it already holds, returning nothing and raising on a
        failed write, so a removal that returns is ``True``; no stop line is written
        there, so *stop_reason* is not recorded.
        """
        self._require_loop(loop_id)
        if self._maintenance:
            await self._service.remove(loop_id)
            return True
        return bool(await self._service.remove(loop_id, stop_reason=stop_reason))

    async def remove_on_slot(
        self, key: str, *, only_loop_id: str | None = None, stop_reason: str = ""
    ) -> bool:
        """Remove the loop on this app's slot *key*; whether one was removed.

        *only_loop_id* pins the removal to a loop the caller captured earlier: the
        lookup is by key, and a loop armed on the key since is someone else's run.
        A removal the service refused answers ``False``, as :meth:`remove` does.
        """
        loop = self.get_by_slot(key)
        if loop is None:
            return False
        loop_id = str(getattr(loop, "id", "") or "")
        if not loop_id or (only_loop_id is not None and loop_id != only_loop_id):
            return False
        return await self.remove(loop_id, stop_reason=stop_reason)

    async def update(
        self,
        loop_id: str,
        *,
        active: bool | None = None,
        stopped_reason: str | None = None,
    ) -> Any | None:
        """Pause or revive this app's loop *loop_id* (seam level 37); the loop, or ``None``.

        ``active=False`` pauses it. *stopped_reason* is a marker of the app's own,
        1 to 48 of ``a-z 0-9 _`` starting with a letter, recorded on the loop as
        ``app:<this app>:<marker>`` and only while the loop is still running; without
        one the host records ``manual``. ``active=True`` revives a loop stopped as a
        plain pause (``manual``) or by the host's app-disable stop (``app_disabled``),
        while this app's own live slot holds its key, and never resets a spent bound,
        so a loop stopped for any other reason, the app's own markers included, stays
        stopped: remove it and arm a new one. ``None`` when nothing was applied; a
        refused revival also writes one denial row. Through the chokepoint
        ``PATCH /api/autonudge/{id}`` uses, audited under ``app:<this app>`` before
        the write (``chat_slot_nudge_update``). Raises :class:`ChatSlotRefused` for a
        loop that is not this app's and inside :meth:`ChatSlotSDK.nudge_maintenance`,
        ``ValueError`` for a malformed call.
        """
        from kiro_crew.apps.chat_slot_nudge_update import update_own_loop

        return await update_own_loop(
            sdk=self._sdk,
            service=self._service,
            state=self._state,
            owns_loop=self._own,
            maintenance=self._maintenance,
            loop_id=loop_id,
            active=active,
            marker=stopped_reason,
        )

    async def deactivate_and_wait(self, loop_id: str, *, stopped_reason: str | None = None) -> bool:
        """Pause this app's loop *loop_id* and wait out a fire in flight; whether it was found.

        Inside :meth:`ChatSlotSDK.nudge_maintenance` the pause holds until the loop
        is removed or the block exits.
        """
        self._require_loop(loop_id)
        if self._maintenance:
            done = await self._service.deactivate_and_wait(loop_id, stopped_reason=stopped_reason)
        else:
            done = await self._service.deactivate_and_wait(loop_id)
        return bool(done)
