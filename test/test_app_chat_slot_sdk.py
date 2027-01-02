"""``ctx.chat_slots``: an app's own dashboard chat slots, driven through one seam.

The SDK is the public door to the gateway functions behind a chat slot an app
owns: create and restore it, start or queue a turn, reserve it, stop a turn,
archive it, read its transcript, and keep an AutoNudge loop on it. What these
tests pin is what an app must not choose: which slots it may act on (its own,
stamped with its name, under its key prefix), the provenance a turn carries into
the chat runner, the containment stamp and redaction a queued message gets, the
order a stop or an archive runs in, and which AutoNudge loops it can see.

Every gateway function is replaced by a recorder at the module the SDK reads it
from; no real slot, runner or loop runs.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.apps import chat_slot_sdk
from kiro_crew.apps.chat_slot_sdk import QUEUED_TEXT_WITHHELD, ChatSlotRefused, ChatSlotSDK
from kiro_crew.apps.context import build_app_context
from kiro_crew.dashboard.chat_delivery import SOUND_AUTOMATION_META_KEY
from kiro_crew.testing.synthetic_credentials import github_classic

APP = "slot-probe"
KEY = f"{APP}-job-1"
#: Names a hang only; every awaited call here finishes on its own signal.
_BOUND = 30.0


class _Slot:
    def __init__(self, key: str = KEY, app: str | None = APP) -> None:
        self.key = key
        if app is not None:
            self._app = app
        self.task: asyncio.Task[Any] | None = None
        self.messages: list[dict[str, Any]] = []
        self.rows: list[tuple[str, str, dict[str, Any] | None]] = []
        self.pushed: list[str] = []
        self.queued: list[tuple[str, dict[str, Any], bool]] = []
        self._queue: list[Any] = []
        self._pending_steers: list[Any] = []
        self._pending_synthesis = True
        self._deferred_notes: list[Any] = []
        self.title = ""

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def append(
        self,
        role: str,
        content: str,
        cls: str = "",
        *,
        meta: dict[str, Any] | None = None,
        broadcast_user: bool = False,
    ) -> dict[str, Any]:
        self.rows.append((role, content, meta))
        if broadcast_user:
            self.pushed.append(content)
        return {"role": role, "content": content, "meta": meta or {}}

    def queue_append(self, message: str, *, meta: dict[str, Any], directive_user_origin: bool):
        self.queued.append((message, meta, directive_user_origin))
        self._queue.append(message)


class _Sessions:
    def __init__(self) -> None:
        self.stops: list[tuple[str, bool]] = []

    async def stop_turn(self, key: str, *, force: bool) -> None:
        self.stops.append((key, force))


class _Log:
    """A saved conversation log: rows and the owner each transcript records."""

    def __init__(self, rows: list[dict[str, Any]], owners: dict[str, str] | None = None) -> None:
        self.rows = rows
        self.owners = owners or {}
        self.read: list[str] = []
        self.on_lock: Any = lambda: None
        self.held = False

    @contextlib.contextmanager
    def _locked(self, key: str) -> Any:
        self.on_lock()
        self.held = True
        try:
            yield
        finally:
            self.held = False

    def _read_messages_with_rotated_head(self, key: str) -> list[dict[str, Any]]:
        assert self.held, "read outside the transcript lock"
        self.read.append(key)
        return self.rows

    def get_metadata(self, key: str) -> dict[str, Any]:
        return {"app": self.owners[key]} if key in self.owners else {}

    def delete_in_flight(self, key: str) -> bool:
        return False


class _State:
    def __init__(self, *slots: _Slot) -> None:
        self._slots = {slot.key: slot for slot in slots}
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self.sessions = _Sessions()
        self.conversation_log: _Log | None = None
        self.pushes = 0
        self.titles: list[tuple[str, str]] = []
        self.created: list[tuple[str, str]] = []
        self.frames: list[tuple[str, dict[str, Any]]] = []

    def broadcast_ws(self, kind: str, payload: dict[str, Any]) -> None:
        self.frames.append((kind, payload))

    def get_slot(self, key: str) -> _Slot | None:
        return self._slots.get(key)

    def get_or_create_slot(self, *, name: str, app: str = "") -> _Slot:
        self.created.append((name, app))
        slot = self._slots.setdefault(name, _Slot(name, app or None))
        return slot

    def push_slots_update(self) -> None:
        self.pushes += 1

    def push_slot_title(self, key: str, title: str) -> None:
        self.titles.append((key, title))


def _sdk() -> ChatSlotSDK:
    return ChatSlotSDK(APP)


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, _BOUND))


@pytest.fixture
def runner(monkeypatch):
    """A recording ``_run_chat`` and guarded turn start; the turn returns at once."""
    calls: list[dict[str, Any]] = []
    spawned: list[tuple[Any, Any]] = []

    async def _turn(state, slot, message, **kwargs):
        calls.append({"slot": slot, "message": message, **kwargs})

    def _run_chat(state, slot, message, **kwargs):
        return _turn(state, slot, message, **kwargs)

    def _spawn(state, slot, coro):
        spawned.append((state, slot))
        task = asyncio.create_task(coro)
        state._background_tasks.add(task)
        return task

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._run_chat", _run_chat)
    monkeypatch.setattr("kiro_crew.dashboard.turn_dispatch.spawn_guarded_turn", _spawn)
    return SimpleNamespace(calls=calls, spawned=spawned)


# ── presence and identity ───────────────────────────────────────────────────


@pytest.mark.parametrize(("declared", "present"), [(True, True), ("true", False), (None, False)])
def test_the_seam_is_present_only_for_a_literal_true_declaration(tmp_path, declared, present):
    permissions = {} if declared is None else {"chatSlots": declared}
    ctx = build_app_context(APP, tmp_path, permissions=permissions)
    assert (ctx.chat_slots is not None) is present
    if present:
        assert ctx.chat_slots.app_name == APP


def test_the_manifest_round_trips_the_declaration():
    from kiro_crew.apps.manifest_sections import Permissions

    assert Permissions.from_dict({"chatSlots": True}).to_dict() == {"chatSlots": True}
    assert Permissions.from_dict({"chatSlots": "true"}).chatSlots is False


@pytest.mark.parametrize(
    "key", ["", "slot-probe", "slot-probe-", "other-job-1", "slot-probe-a/b", "slot-probex-1", 7]
)
def test_a_key_outside_the_apps_prefix_is_refused(key):
    with pytest.raises(ValueError):
        _sdk().check_key(key)
    assert _sdk().is_own_key(key) is False


def test_the_longest_accepted_key_is_kept_as_spelled_and_fits_every_file_name():
    """A folded key names another slot and transcript; a long one, a file name too long.

    The longest key the seam accepts is the registry's own folded length: the
    registry keeps it as spelled, and its transcript, ``.lock`` sidecar and archive
    segment names fit a 255-byte file name. One character more is refused.
    """
    from kiro_crew.dashboard.chat_utils import _history_key_for
    from kiro_crew.dashboard.state_parts.slot_directory import _normalize_slot_key
    from kiro_crew.history_files import ARCHIVE_SEGMENT_DELIMITER, _safe_key

    longest = f"{APP}-" + "a" * (chat_slot_sdk._max_key_chars() - len(APP) - 1)
    assert _sdk().check_key(longest) == longest == _normalize_slot_key(longest)
    stem = _safe_key(_history_key_for(longest))
    archive = f"{stem}{ARCHIVE_SEGMENT_DELIMITER}20261113-000000-1000.jsonl"
    for name in (f"{stem}.jsonl", f"{stem}.jsonl.lock", archive):
        assert len(name.encode()) <= 255, name
    longer = longest + "a"
    with pytest.raises(ValueError):
        _sdk().check_key(longer)
    assert _sdk().is_own_key(longer) is False


def test_a_slot_is_owned_only_by_the_app_whose_name_it_carries():
    sdk = _sdk()
    assert sdk.owns(_Slot()) is True
    assert sdk.owns(_Slot(app="other")) is False
    assert sdk.owns(_Slot(app=None)) is False
    assert sdk.owns(None) is False


@pytest.mark.parametrize("app", ["other", None])
def test_open_refuses_a_slot_someone_else_holds_under_the_key(app):
    foreign = _Slot(app=app)
    state = _State(foreign)
    with pytest.raises(ChatSlotRefused):
        _run(_sdk().open(state, KEY))
    assert getattr(foreign, "_app", None) == app
    assert state.created == []


def test_open_creates_a_slot_stamped_with_the_app_and_reuses_its_own():
    state = _State()
    slot, created = _run(_sdk().open(state, KEY))
    assert created is True and state.created == [(KEY, APP)] and slot._app == APP
    again, created_again = _run(_sdk().open(state, KEY))
    assert again is slot and created_again is False


def test_get_answers_only_the_apps_own_slot():
    state = _State(_Slot(), _Slot(f"{APP}-job-2", app="other"))
    assert _sdk().get(state, KEY) is state.get_slot(KEY)
    assert _sdk().get(state, f"{APP}-job-2") is None


def _saved_log(owners: dict[str, str]) -> _Log:
    """A log whose saved transcripts record *owners* (slot key -> app; "" a person's)."""
    from kiro_crew.dashboard.chat_utils import _history_key_for

    return _Log([], {_history_key_for(key): owner for key, owner in owners.items()})


def test_restore_returns_a_restored_slot_only_when_it_is_the_apps(monkeypatch):
    restored: list[tuple[str, bool]] = []
    answers = {KEY: _Slot()}

    async def _rehydrate(state, key, *, adopt_closed):
        restored.append((key, adopt_closed))
        return answers[key]

    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_persistence.rehydrate_slot_from_history_async", _rehydrate
    )
    state = _State()
    state.conversation_log = _saved_log({KEY: APP, f"{APP}-job-2": "other"})
    assert _run(_sdk().restore(state, KEY, adopt_closed=True)) is answers[KEY]
    assert restored == [(KEY, True)]


@pytest.mark.parametrize("owner", ["other", "", None])
def test_restore_never_brings_back_a_transcript_the_app_does_not_own(monkeypatch, owner):
    """Another app's, a person's, or no transcript: nothing is rehydrated, nothing published."""

    async def _rehydrate(state, key, *, adopt_closed):
        raise AssertionError("a transcript this app does not own must not be rehydrated")

    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_persistence.rehydrate_slot_from_history_async", _rehydrate
    )
    state = _State()
    state.conversation_log = _saved_log({} if owner is None else {KEY: owner})
    assert _run(_sdk().restore(state, KEY, adopt_closed=True)) is None
    assert state.get_slot(KEY) is None and state.pushes == 0


@pytest.mark.parametrize("owner", ["other", ""])
def test_open_refuses_a_key_whose_saved_transcript_is_someone_elses(owner):
    state = _State()
    state.conversation_log = _saved_log({KEY: owner})
    with pytest.raises(ChatSlotRefused):
        _run(_sdk().open(state, KEY))
    assert state.created == [] and state.get_slot(KEY) is None


def test_open_creates_a_slot_over_its_own_or_no_saved_transcript():
    state = _State()
    state.conversation_log = _saved_log({KEY: APP})
    slot, created = _run(_sdk().open(state, KEY))
    assert created is True and slot._app == APP
    other = f"{APP}-job-2"
    slot, created = _run(_sdk().open(state, other))
    assert created is True and state.created[-1] == (other, APP)


# ── open(project=, model=): what POST /api/chat/slots stamps on a create ────


class _StampingState(_State):
    """A state whose create takes a model, as the registry's does."""

    def get_or_create_slot(self, *, name: str, app: str = "", model: str = "") -> _Slot:
        slot = super().get_or_create_slot(name=name, app=app)
        slot.model = model
        slot.project = ""
        return slot


class _Audit:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **row: Any) -> None:
        self.rows.append(row)


def test_open_stamps_the_judged_project_and_the_model_on_a_new_slot(tmp_path):
    project = tmp_path / "work"
    project.mkdir()
    state = _StampingState()
    slot, created = _run(_sdk().open(state, KEY, project=str(project), model="any-model-id"))
    assert created is True
    assert slot.project == os.path.realpath(project) and slot.model == "any-model-id"


def test_open_without_a_model_leaves_the_default_to_the_runner():
    state = _StampingState()
    slot, created = _run(_sdk().open(state, KEY, model=""))
    assert created is True and slot.model == ""


@pytest.mark.parametrize("model", [3, ["x"], b"x"])
def test_open_refuses_a_model_that_is_not_text_before_anything(model):
    state = _StampingState()
    with pytest.raises(ValueError):
        _run(_sdk().open(state, KEY, model=model))
    assert state.created == []


@pytest.mark.parametrize("raw", ["missing", "", 3])
def test_a_project_the_route_refuses_creates_nothing(tmp_path, raw):
    state = _StampingState()
    value = str(tmp_path / raw) if raw == "missing" else raw
    with pytest.raises(chat_slot_sdk.ChatSlotProjectRefused) as refused:
        _run(_sdk().open(state, KEY, project=value))
    assert refused.value.code == "not_a_directory"
    assert state.created == [] and state.get_slot(KEY) is None


#: The route check each case trips, and the code its refusal carries.
_REFUSAL_CODES = {
    "is_sensitive_canonical_path": "sensitive_path",
    "voice_runtime_workspace_conflict": "workspace_overlaps_data_home",
}


# One name per case, spelled out, so the facade-patch scan resolves each rebinding.
@pytest.mark.parametrize(
    "patched", ["is_sensitive_canonical_path", "voice_runtime_workspace_conflict"]
)
def test_a_refused_project_is_audited_under_the_app(tmp_path, monkeypatch, patched):
    """The route's own check refuses it, and its audit row names the app that asked."""
    from kiro_crew.dashboard import chat_handlers

    code = _REFUSAL_CODES[patched]

    project = tmp_path / "refused"
    project.mkdir()
    audit = _Audit()
    monkeypatch.setattr(chat_handlers, "sel", lambda: audit)
    answer: Any = True if patched == "is_sensitive_canonical_path" else "overlap"
    monkeypatch.setattr(chat_handlers, patched, lambda path, backend=None: answer)
    state = _StampingState()
    with pytest.raises(chat_slot_sdk.ChatSlotProjectRefused) as refused:
        _run(_sdk().open(state, KEY, project=str(project)))
    assert refused.value.code == code
    assert [row["caller"] for row in audit.rows] == [f"app:{APP}"]
    assert state.created == [] and state.get_slot(KEY) is None


def test_an_existing_slot_keeps_its_project_and_model_and_is_not_probed(monkeypatch):
    from kiro_crew.dashboard import chat_handlers

    def no_probe(raw):
        raise AssertionError(f"probed {raw!r}")

    monkeypatch.setattr(chat_handlers, "probe_project_dir", no_probe)
    slot = _Slot()
    slot.project, slot.model = "/kept", "kept-model"
    state = _StampingState(slot)
    again, created = _run(_sdk().open(state, KEY, project="/elsewhere", model="other"))
    assert again is slot and created is False
    assert (slot.project, slot.model) == ("/kept", "kept-model") and state.created == []


def test_set_title_names_the_slot_once_when_asked():
    slot = _Slot()
    state = _State(slot)
    assert _sdk().set_title(state, slot, "Job 1") is True
    assert _sdk().set_title(state, slot, "Renamed", only_untitled=True) is False
    assert slot.title == "Job 1" and state.titles == [(KEY, "Job 1")]


def test_a_title_marks_the_slot_for_the_periodic_flush():
    """The flush saves only a dirty slot, and an idle one would keep the title in memory only."""
    slot = _Slot()
    slot._dirty = False
    state = _State(slot)
    assert _sdk().set_title(state, slot, "Job 1") is True
    assert slot._dirty is True
    slot._dirty = False
    assert _sdk().set_title(state, slot, "Again", only_untitled=True) is False
    assert slot._dirty is False


def test_a_title_is_redacted_before_it_is_pushed_and_withheld_when_it_cannot_be(monkeypatch):
    secret = github_classic(seed=160)
    slot = _Slot()
    state = _State(slot)
    assert _sdk().set_title(state, slot, f"Job {secret}") is True
    assert secret not in slot.title and slot.title.startswith("Job ")
    assert state.titles == [(KEY, slot.title)]

    def _broken(self, text):
        raise RuntimeError("policy did not compose")

    monkeypatch.setattr(chat_slot_sdk.ScrubSDK, "outbound", _broken)
    fresh = _Slot()
    fresh_state = _State(fresh)
    assert _sdk().set_title(fresh_state, fresh, "anything") is False
    assert fresh.title == "" and fresh_state.titles == []


# ── every slot operation refuses a slot that is not the app's ──────────────


@pytest.mark.parametrize(
    "call",
    [
        lambda sdk, state, slot: sdk.send(state, slot, "hi"),
        lambda sdk, state, slot: sdk.reserve(state, slot),
        lambda sdk, state, slot: sdk.discard_queued(slot),
        lambda sdk, state, slot: sdk.set_title(state, slot, "x"),
        lambda sdk, state, slot: _run(sdk.stop_turn(state, slot)),
        lambda sdk, state, slot: _run(sdk.archive(state, slot)),
        lambda sdk, state, slot: _run(
            sdk.arm_nudge(state, slot, message="go", idle_secs=60, max_cycles=1)
        ),
    ],
)
@pytest.mark.parametrize("owner", ["other", None])
def test_a_slot_the_app_does_not_own_is_refused_untouched(call, owner):
    slot = _Slot(app=owner)
    state = _State(slot)
    with pytest.raises(ChatSlotRefused):
        call(_sdk(), state, slot)
    assert slot.rows == [] and slot.queued == [] and slot._pending_synthesis is True
    assert state.get_slot(KEY) is slot and state.pushes == 0


@pytest.mark.parametrize(
    "call",
    [
        lambda sdk, state, slot: sdk.send(state, slot, "hi"),
        lambda sdk, state, slot: sdk.reserve(state, slot),
        lambda sdk, state, slot: sdk.set_title(state, slot, "x"),
        lambda sdk, state, slot: _run(sdk.stop_turn(state, slot)),
        lambda sdk, state, slot: _run(
            sdk.arm_nudge(state, slot, message="go", idle_secs=60, max_cycles=1)
        ),
    ],
)
def test_a_kept_slot_object_is_refused_once_another_slot_holds_its_key(call):
    """The gateway acts on these by key, and the key may now hold another app's slot.

    The kept object still carries this app's stamp; the slot now under its key is
    app ``slot-probe-tools``'s, whose name extends this app's.
    """
    stale = _Slot()
    replacement = _Slot(app="slot-probe-tools")
    state = _State(replacement)
    with pytest.raises(ChatSlotRefused):
        call(_sdk(), state, stale)
    assert replacement.rows == [] and replacement.queued == [] and replacement.title == ""
    assert state.get_slot(KEY) is replacement and state.pushes == 0 and state.titles == []
    assert state.sessions.stops == []


# ── turns ───────────────────────────────────────────────────────────────────


def test_send_starts_a_bounded_turn_with_the_callers_provenance(runner):
    slot = _Slot()
    state = _State(slot)
    consumed: list[bool] = []

    async def _go():
        task = _sdk().send(
            state,
            slot,
            "build it",
            meta={"files": ["a.txt"]},
            user_origin=True,
            typed=False,
            on_consumed=consumed.append,
        )
        assert task is not None and slot.task is task and task in state._background_tasks
        await task

    _run(_go())
    assert slot.rows == [("user", "build it", {"files": ["a.txt"]})]
    (call,) = runner.calls
    assert call["slot"] is slot and call["message"] == "build it"
    assert call["_directive_user_origin"] is True and call["_message_is_typed"] is False
    # The app's turn, as an app's own /api/chat send is: automation, never a person.
    assert call["_turn_actor"] == "app"
    # A person sent it: no quiet mark, so its run chimes.
    assert call["_sound_automation"] is None
    assert call["_on_consumed"] == consumed.append
    # Started through the gateway's guarded start, as /api/chat starts a turn.
    assert runner.spawned == [(state, slot)] and state.pushes == 1


def test_the_apps_own_row_reaches_an_open_chat_with_the_display_redaction(runner):
    """No composer drew the app's row: one live frame, redacted; the stored row is as sent."""
    slot = _Slot()
    state = _State(slot)
    secret = github_classic(seed=7)

    async def _go():
        await _sdk().send(state, slot, f"build it with {secret}")

    _run(_go())
    (frame,) = [p for kind, p in state.frames if kind == "chat_message"]
    assert (slot.rows[0][1], "build it" in frame["content"], secret in frame["content"]) == (
        f"build it with {secret}",
        True,
        False,
    )


def test_a_row_a_person_typed_in_the_app_is_pushed_as_typed(runner):
    slot = _Slot()

    async def _go():
        await _sdk().send(_State(slot), slot, "build it", user_origin=True, typed=True)

    _run(_go())
    assert slot.pushed == ["build it"]


def test_a_sent_turn_runs_under_the_unattended_turn_cap(runner):
    """The operator's background-turn cap admits it, as it does an app's /api/chat turn."""
    slot = _Slot()
    state = _State(slot)
    capped: list[Any] = []

    async def _run_background_turn(slot_, coro):
        capped.append(slot_)
        return await coro

    state.run_background_turn = _run_background_turn  # type: ignore[attr-defined]

    async def _go():
        await _sdk().send(state, slot, "build it")

    _run(_go())
    assert capped == [slot] and len(runner.calls) == 1


def test_send_defaults_to_the_cautious_provenance_and_can_skip_the_user_row(runner):
    slot = _Slot()

    async def _go():
        await _sdk().send(_State(slot), slot, "seed", append_user=False)

    _run(_go())
    assert slot.rows == []
    assert runner.calls[0]["_directive_user_origin"] is False
    assert runner.calls[0]["_message_is_typed"] is True
    # The app's own send is known automation, so its run stays quiet.
    assert runner.calls[0]["_sound_automation"] is True


def test_a_usable_send_id_rides_the_user_row_as_sent(runner):
    slot = _Slot()

    async def _go():
        await _sdk().send(_State(slot), slot, "go", meta={"sendId": "job-1_a", "pastes": [1]})

    _run(_go())
    assert slot.rows == [("user", "go", {"sendId": "job-1_a", "pastes": [1]})]


@pytest.mark.parametrize(
    "send_id",
    ["bad/id", "", "x" * 129, 7, github_classic(seed=161), "msg_" + "0" * 32],
    ids=["shape", "empty", "too-long", "not-text", "credential", "crew-api"],
)
def test_an_unusable_send_id_is_dropped_by_the_dashboards_own_check(runner, send_id):
    """Persisted and pushed unredacted, so it is kept as sent or not at all."""
    slot = _Slot()
    other = _Slot(f"{APP}-job-2")

    async def _go():
        await _sdk().send(_State(slot), slot, "go", meta={"sendId": send_id, "pastes": [1]})
        await _sdk().send(_State(other), other, "go", meta={"sendId": send_id})

    _run(_go())
    assert slot.rows == [("user", "go", {"pastes": [1]})]
    assert other.rows == [("user", "go", None)]


def test_a_queued_message_drops_an_unusable_send_id_too(monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.dashboard.session_control.containment_meta", lambda state, slot: {}
    )
    slot = _Slot()
    state = _State(slot)
    secret = github_classic(seed=162)

    async def _go():
        busy = asyncio.get_running_loop().create_future()
        slot.task = busy  # type: ignore[assignment]
        assert _sdk().send(state, slot, "later", meta={"sendId": secret}) is None
        crew_api = {"sendId": "msg_" + "0" * 32, "sendIds": ["msg_" + "1" * 32]}
        assert _sdk().send(state, slot, "later", meta=crew_api) is None
        busy.cancel()

    _run(_go())
    assert [message for message, _meta, _origin in slot.queued] == ["later", "later"]
    for _message, meta, _origin in slot.queued:
        assert "sendId" not in meta and not meta.get("sendIds")
        assert all(secret not in str(value) for value in meta.values())


def test_a_restored_note_hold_is_delivered_above_the_user_row(runner, monkeypatch):
    order: list[str] = []
    slot = _Slot()
    real_append = slot.append

    def _append(role, content, cls="", *, meta=None, broadcast_user=False):
        order.append(f"append:{role}")
        return real_append(role, content, cls, meta=meta, broadcast_user=broadcast_user)

    slot.append = _append  # type: ignore[method-assign]
    monkeypatch.setattr(
        "kiro_crew.dashboard.slot_buffers.flush_restored_hold",
        lambda target, *, logger: order.append(f"flush:{target is slot}"),
    )

    async def _go():
        await _sdk().send(_State(slot), slot, "next")
        await _sdk().send(_State(slot), slot, "replayed", append_user=False)

    _run(_go())
    assert order == ["flush:True", "append:user"]


def test_send_starts_the_turn_its_own_reservation_held(runner):
    slot = _Slot()
    state = _State(slot)

    async def _go():
        async def _validate_then_send():
            reservation = _sdk().reserve(state, slot)
            assert slot.running
            return _sdk().send(state, slot, "decided", reservation=reservation)

        task = await asyncio.create_task(_validate_then_send())
        assert task is not None and slot.task is task
        await task

    _run(_go())
    assert [call["message"] for call in runner.calls] == ["decided"]
    assert slot.queued == []


def test_a_reservation_that_is_no_longer_the_slots_task_does_not_release_it(runner, monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.dashboard.session_control.containment_meta", lambda state, slot: {}
    )
    slot = _Slot()
    state = _State(slot)

    async def _go():
        other = asyncio.get_running_loop().create_future()
        slot.task = other  # type: ignore[assignment]
        stale = asyncio.current_task()
        assert _sdk().send(state, slot, "later", reservation=stale) is None
        assert slot.task is other
        other.cancel()

    _run(_go())
    assert runner.calls == [] and [q[0] for q in slot.queued] == ["later"]


def test_a_slot_whose_rows_are_not_read_in_is_refused_until_it_is_opened(runner, monkeypatch):
    loads: list[Any] = []

    async def _load(target):
        loads.append(target)
        target.window_pending = False

    monkeypatch.setattr("kiro_crew.dashboard.state.load_window_off_loop", _load)
    slot = _Slot()
    slot.window_pending = True
    state = _State(slot)
    with pytest.raises(RuntimeError):
        _sdk().send(state, slot, "too early")
    assert slot.rows == [] and runner.calls == []

    async def _go():
        opened, created = await _sdk().open(state, KEY)
        assert opened is slot and created is False
        await _sdk().send(state, slot, "now")

    _run(_go())
    assert loads == [slot] and [call["message"] for call in runner.calls] == ["now"]


def test_transcript_reads_a_restored_rows_window_off_the_loop_first(monkeypatch):
    loads: list[Any] = []
    slot = _Slot()

    async def _load(target):
        loads.append(target)
        target.window_pending = False
        target.messages = [{"role": "user", "content": "loaded"}]

    monkeypatch.setattr("kiro_crew.dashboard.state.load_window_off_loop", _load)
    slot.window_pending = True
    assert _run(_sdk().transcript(_State(slot), KEY)) == [{"role": "user", "content": "loaded"}]
    assert loads == [slot]


def test_a_message_sent_while_a_turn_runs_is_queued_stamped_and_redacted(monkeypatch):
    stamp = {"containment": "held-at-admission"}
    monkeypatch.setattr(
        "kiro_crew.dashboard.session_control.containment_meta", lambda state, slot: stamp
    )
    secret = "token " + github_classic(seed=161)
    slot = _Slot()
    state = _State(slot)

    async def _go():
        slot.task = asyncio.get_running_loop().create_future()  # type: ignore[assignment]
        # A caller's own actor or sound stamp never outranks the app's.
        meta = {"files": ["a"], "turnActor": "user", SOUND_AUTOMATION_META_KEY: True}
        assert _sdk().send(state, slot, secret, meta=meta, user_origin=True) is None
        slot.task.cancel()

    _run(_go())
    assert slot.queued == [(secret, {"files": ["a"], **stamp, "turnActor": "app"}, True)]
    ((role, text, _),) = slot.rows
    assert role == "queued" and "ghp_" not in text and text
    assert state.pushes == 1


@pytest.mark.parametrize(
    "user_origin, typed, kept, sound",
    [
        (True, True, True, {}),
        (True, False, False, {}),
        (False, True, False, {SOUND_AUTOMATION_META_KEY: True}),
    ],
)
def test_a_queued_message_keeps_the_persons_origin_only_when_typed(
    monkeypatch, user_origin, typed, kept, sound
):
    """The drain runs every queue entry as typed, so a composed one cannot carry the origin.

    Whether a person sent it decides only the sound: the app's own send drains quietly.
    """
    monkeypatch.setattr(
        "kiro_crew.dashboard.session_control.containment_meta", lambda state, slot: {}
    )
    slot = _Slot()

    async def _go():
        slot.task = asyncio.get_running_loop().create_future()  # type: ignore[assignment]
        _sdk().send(_State(slot), slot, "decided", user_origin=user_origin, typed=typed)
        slot.task.cancel()

    _run(_go())
    assert slot.queued == [("decided", {"turnActor": "app", **sound}, kept)]


def test_a_queued_row_is_withheld_when_redaction_fails(monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.dashboard.session_control.containment_meta", lambda state, slot: {}
    )

    def _broken(self, text):
        raise RuntimeError("policy did not compose")

    monkeypatch.setattr(chat_slot_sdk.ScrubSDK, "outbound", _broken)
    slot = _Slot()

    async def _go():
        slot.task = asyncio.get_running_loop().create_future()  # type: ignore[assignment]
        _sdk().send(_State(slot), slot, "anything")
        slot.task.cancel()

    _run(_go())
    assert slot.rows == [("queued", QUEUED_TEXT_WITHHELD, None)]


def test_a_reservation_holds_the_slot_and_hands_a_queue_to_the_drain(monkeypatch):
    drained: list[Any] = []

    async def _start_next(state, slot):
        drained.append(slot)

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._start_next_queued_turn", _start_next)
    slot = _Slot()
    state = _State(slot)

    async def _go():
        released = asyncio.Event()

        async def _validate():
            reservation = _sdk().reserve(state, slot)
            assert reservation is asyncio.current_task() and slot.running
            assert _sdk().reserve(state, slot) is None
            # Runs after the SDK's own release callback, registered first.
            reservation.add_done_callback(lambda _task: released.set())
            slot._queue.append("arrived meanwhile")

        await asyncio.create_task(_validate())
        await released.wait()
        drain = slot.task
        assert drain is not None and drain in state._background_tasks
        await drain

    _run(_go())
    assert drained == [slot]


def test_a_released_reservation_with_nothing_queued_frees_the_slot():
    slot = _Slot()

    async def _go():
        released = asyncio.Event()

        async def _validate():
            reservation = _sdk().reserve(_State(slot), slot)
            reservation.add_done_callback(lambda _task: released.set())

        await asyncio.create_task(_validate())
        await released.wait()

    _run(_go())
    assert slot.task is None


# ── stop and archive ────────────────────────────────────────────────────────


def _history_key(key: str) -> str:
    from kiro_crew.dashboard.chat_utils import _history_key_for

    return _history_key_for(key)


@pytest.mark.parametrize("compacting", [False, True])
def test_stop_turn_drops_queued_work_before_it_stops_then_cancels(monkeypatch, compacting):
    order: list[str] = []
    monkeypatch.setattr(
        "kiro_crew.session_lifecycle.compaction_in_flight",
        lambda sessions, key: order.append(f"probe:{key}") or compacting,
    )
    slot = _Slot()
    slot._queue.append("next")
    slot._pending_steers.append("steer")
    state = _State(slot)

    async def _stop(key, *, force):
        order.append(f"stop:{bool(slot._queue)}")

    state.sessions.stop_turn = _stop  # type: ignore[method-assign]

    async def _go():
        slot.task = asyncio.create_task(asyncio.Event().wait())
        stopped = await _sdk().stop_turn(state, slot)
        return stopped, slot.task.cancelled()

    stopped, cancelled = _run(_go())
    assert stopped is True and cancelled is True
    assert slot._queue == [] and slot._pending_steers == [] and slot._pending_synthesis is False
    expected = [f"probe:{_history_key(KEY)}"] + ([] if compacting else ["stop:False"])
    assert order == expected


def test_a_stop_never_cancels_a_successor_started_during_its_cooperative_stop(monkeypatch):
    """The turn ends while the session stops; a new turn takes ``slot.task`` meanwhile."""
    monkeypatch.setattr(
        "kiro_crew.session_lifecycle.compaction_in_flight", lambda sessions, key: False
    )
    slot = _Slot()
    state = _State(slot)

    async def _go():
        original = asyncio.create_task(asyncio.Event().wait())
        successor = asyncio.create_task(asyncio.Event().wait())
        slot.task = original

        async def _stop(key, *, force):
            original.cancel()
            await asyncio.wait_for(asyncio.gather(original, return_exceptions=True), _BOUND)
            slot.task = successor

        state.sessions.stop_turn = _stop  # type: ignore[method-assign]
        stopped = await _sdk().stop_turn(state, slot)
        outcome = (stopped, successor.cancelled(), successor.done())
        successor.cancel()
        await asyncio.wait_for(asyncio.gather(successor, return_exceptions=True), _BOUND)
        return outcome

    assert _run(_go()) == (True, False, False)


def _hold_steer(slot: _Slot, steer_id: str, *, delivered: bool = False) -> Any:
    """Hold a peer steer on *slot* for its next tool call, as ``deferred_steer.hold`` does."""
    from kiro_crew.dashboard.deferred_steer import DeferredSteer

    async def _never(*_args, **_kwargs):
        raise AssertionError("a discarded held steer must not be tried or queued")

    held = DeferredSteer(
        steer_id=steer_id,
        sender="peer-1",
        created_ts=0.0,
        attempt=_never,
        to_queue=_never,
        origin_meta={"sender": "peer-1"},
        text=f"steer {steer_id}",
    )
    if not hasattr(slot, "_deferred_steers"):
        slot._deferred_steers = []
        slot._deferred_steer_delivered = {}
        slot._deferred_steer_injected = {}
        slot._deferred_steer_receipts = {}
    slot._deferred_steers.append(held)
    if delivered:
        slot._deferred_steer_delivered[steer_id] = held.text
    return held


def _recording_discard_notices(monkeypatch) -> list[dict[str, Any]]:
    notices: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "kiro_crew.dashboard.session_control_parts.delivery_containment."
        "notify_send_origin_discarded",
        lambda state, **kwargs: notices.append(kwargs) or True,
    )
    return notices


@pytest.mark.parametrize("how", ["stop_turn", "archive"])
def test_a_stop_or_archive_discards_held_steers_and_tells_their_senders(monkeypatch, how):
    """The turn's hand-off would queue a held steer and start a successor on it."""
    from kiro_crew.dashboard.session_control_parts.delivery_containment import (
        SEND_DISCARD_HARD_STOP,
        SEND_DISCARD_HARD_STOP_STEER,
    )

    monkeypatch.setattr(
        "kiro_crew.session_lifecycle.compaction_in_flight", lambda sessions, key: False
    )
    closes = _recording_close(monkeypatch)
    notices = _recording_discard_notices(monkeypatch)
    slot = _Slot()
    _hold_steer(slot, "s1")
    _hold_steer(slot, "s2", delivered=True)
    state = _State(slot)

    async def _go():
        slot.task = asyncio.create_task(asyncio.Event().wait())
        return await getattr(_sdk(), how)(state, slot)

    assert _run(_go()) is True
    assert slot._deferred_steers == [] and slot._deferred_steer_delivered == {}
    assert [(n["text"], n["cause"], n["entry_meta"]) for n in notices] == [
        ("steer s1", SEND_DISCARD_HARD_STOP, {"sender": "peer-1"}),
        ("steer s2", SEND_DISCARD_HARD_STOP_STEER, {"sender": "peer-1"}),
    ]
    assert all(n["target_slot"] is slot for n in notices)
    assert len(closes) == (1 if how == "archive" else 0)


def test_discard_queued_drops_held_steers_without_a_state_to_notify(monkeypatch):
    """Called with no dashboard state at hand, it still drops them; no notice is owed a None."""
    notices = _recording_discard_notices(monkeypatch)
    slot = _Slot()
    _hold_steer(slot, "s1")
    _sdk().discard_queued(slot)
    assert slot._deferred_steers == [] and notices == []


def test_stop_turn_on_an_idle_slot_does_nothing():
    slot = _Slot()
    slot._queue.append("kept")
    assert _run(_sdk().stop_turn(_State(slot), slot)) is False
    assert slot._queue == ["kept"]


def _recording_close(monkeypatch, *, fail: bool = False) -> list[dict[str, Any]]:
    closes: list[dict[str, Any]] = []

    async def _close(state, slot, name):
        closes.append({"slot": slot, "name": name, "queue": list(slot._queue)})
        if fail:
            raise RuntimeError("history_save_failed")
        state._slots.pop(name, None)

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_slot", _close)
    return closes


def test_archive_drops_queued_work_then_runs_the_gateways_own_close(monkeypatch):
    closes = _recording_close(monkeypatch)
    slot = _Slot()
    slot._queue.append("next")
    state = _State(slot)
    assert _run(_sdk().archive(state, slot)) is True
    assert closes == [{"slot": slot, "name": KEY, "queue": []}]
    assert state.get_slot(KEY) is None


def test_an_archive_whose_close_did_not_commit_answers_false(monkeypatch):
    """The gateway's close rolls itself back; the archive reports it, never success."""
    closes = _recording_close(monkeypatch, fail=True)
    slot = _Slot()
    state = _State(slot)
    assert _run(_sdk().archive(state, slot)) is False
    assert [close["slot"] for close in closes] == [slot]


def test_archive_leaves_a_slot_the_registry_replaced(monkeypatch):
    closes = _recording_close(monkeypatch)
    captured = _Slot()
    replacement = _Slot()
    state = _State(replacement)
    assert _run(_sdk().archive(state, captured)) is True
    assert state.get_slot(KEY) is replacement and closes == []


def test_archive_ends_a_running_turn_before_the_close(monkeypatch):
    """The cancelled turn finishes inside the wait, so the close meets a slot with no turn."""
    seen: list[bool] = []

    async def _close(state, slot, name):
        seen.append(slot.task.done())
        state._slots.pop(name, None)

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_slot", _close)
    slot = _Slot()
    slot._queue.append("next")
    state = _State(slot)

    async def _go():
        slot.task = asyncio.create_task(asyncio.Event().wait())
        archived = await _sdk().archive(state, slot)
        return archived, slot.task.cancelled()

    assert _run(_go()) == (True, True)
    assert seen == [True] and slot._queue == [] and state.get_slot(KEY) is None


def test_a_turn_that_outlives_the_wait_keeps_the_slot_registered(monkeypatch):
    """A provider that suppresses cancellation: no close, the slot stays, a retry archives."""
    closes = _recording_close(monkeypatch)
    waited: list[str] = []

    async def _wait_ran_out(task, what):
        # The bound elapses at once: the turn below ignores its cancel until released.
        waited.append(what)

    monkeypatch.setattr(chat_slot_sdk, "_await_cancelled", _wait_ran_out)
    slot = _Slot()
    slot._queue.append("next")
    state = _State(slot)

    async def _stubborn(started: asyncio.Event, release: asyncio.Event) -> None:
        started.set()
        while not release.is_set():
            with contextlib.suppress(asyncio.CancelledError):
                await release.wait()

    async def _go():
        started, release = asyncio.Event(), asyncio.Event()
        slot.task = asyncio.create_task(_stubborn(started, release))
        # Running before the cancel, so the cancel lands inside it and is suppressed.
        await asyncio.wait_for(started.wait(), _BOUND)
        first = await _sdk().archive(state, slot)
        kept = (state.get_slot(KEY) is slot, slot.task.done(), list(closes), list(slot._queue))
        release.set()
        await asyncio.wait_for(slot.task, _BOUND)
        return first, kept, await _sdk().archive(state, slot)

    first, kept, retried = _run(_go())
    assert first is False and kept == (True, False, [], []) and waited == ["archiving a slot"]
    assert retried is True and [close["slot"] for close in closes] == [slot]
    assert state.get_slot(KEY) is None


def test_a_turn_the_queue_started_during_the_wait_keeps_the_slot_registered(monkeypatch):
    """A send queued in the wait and its hand-off started the next turn: no close of it."""
    closes = _recording_close(monkeypatch)
    slot = _Slot()
    state = _State(slot)
    successor_gate = asyncio.Event()

    async def _wait_and_hand_off(task, what):
        # The cancelled turn ends in the wait, and the queue hands its slot the next one.
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, _BOUND)
        slot.task = asyncio.create_task(successor_gate.wait())

    monkeypatch.setattr(chat_slot_sdk, "_await_cancelled", _wait_and_hand_off)

    async def _go():
        slot.task = asyncio.create_task(asyncio.Event().wait())
        archived = await _sdk().archive(state, slot)
        successor_live = not slot.task.done()
        successor_gate.set()
        await asyncio.wait_for(slot.task, _BOUND)
        return archived, successor_live

    assert _run(_go()) == (False, True)
    assert closes == [] and state.get_slot(KEY) is slot


def test_archive_closes_a_real_slot_and_saves_its_transcript_closed(tmp_path, monkeypatch):
    """Against the gateway's real state and close: the slot leaves and its line says closed."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.history import ConversationLog

    monkeypatch.setattr("kiro_crew.autonudge._INSTANCE", None)
    state = _make_state(tmp_path)
    state.conversation_log = ConversationLog()
    sdk = _sdk()

    async def _go():
        slot, created = await sdk.open(state, KEY)
        slot.append("user", "plan the job")
        return created, slot, await sdk.archive(state, slot)

    created, slot, archived = _run(_go())
    assert created is True and archived is True
    assert state.get_slot(KEY) is None
    meta = state.conversation_log.get_metadata(slot_history_key(slot))
    assert meta.get("closed") is True and meta.get("app") == APP


# ── transcript ──────────────────────────────────────────────────────────────


def test_transcript_reads_the_live_slot_then_the_saved_log():
    live = _Slot()
    live.messages = [{"role": "user", "content": "hi"}]
    assert _run(_sdk().transcript(_State(live), KEY)) == live.messages
    state = _State()
    state.conversation_log = _Log(
        [{"role": "assistant", "content": "saved"}], {_history_key(KEY): APP}
    )
    assert _run(_sdk().transcript(state, KEY)) == [{"role": "assistant", "content": "saved"}]
    assert state.conversation_log.read == [_history_key(KEY)]


def test_a_saved_transcript_whose_owner_changes_before_the_lock_is_not_read():
    """The owner is asked again under the hold the rows are read in."""
    state = _State()
    log = _Log([{"role": "user", "content": "private"}], {_history_key(KEY): APP})
    log.on_lock = lambda: log.owners.update({_history_key(KEY): "other"})
    state.conversation_log = log
    assert _run(_sdk().transcript(state, KEY)) == []
    assert log.read == []


@pytest.mark.parametrize("owner", ["slot-probe-tools", None])
def test_a_saved_transcript_another_owner_records_is_not_read(owner):
    """``slot-probe-tools-1`` is spelled under ``slot-probe``'s prefix too."""
    key = f"{APP}-tools-1"
    owners = {_history_key(key): owner} if owner else {}
    state = _State()
    state.conversation_log = _Log([{"role": "user", "content": "private"}], owners)
    assert _run(_sdk().transcript(state, key)) == []
    assert state.conversation_log.read == []


def test_transcript_of_a_foreign_live_slot_is_empty():
    foreign = _Slot(app="other")
    foreign.messages = [{"role": "user", "content": "private"}]
    state = _State(foreign)
    state.conversation_log = _Log([{"role": "user", "content": "private"}])
    assert _run(_sdk().transcript(state, KEY)) == []
    assert state.conversation_log.read == []


# ── AutoNudge ───────────────────────────────────────────────────────────────


class _Service:
    def __init__(self, *loops: SimpleNamespace) -> None:
        self.loops = {loop.id: loop for loop in loops}
        self.removed: list[tuple[str, dict[str, Any]]] = []
        self.paused: list[str] = []
        #: What ``remove`` answers: ``False`` is the live service refusing it.
        self.removes = True

    def get_by_slot(self, key: str) -> SimpleNamespace | None:
        return next((loop for loop in self.loops.values() if loop.slot_key == key), None)

    def get_by_id(self, loop_id: str) -> SimpleNamespace | None:
        return self.loops.get(loop_id)

    def list_all(self) -> list[SimpleNamespace]:
        return list(self.loops.values())

    async def remove(self, loop_id: str, **kwargs: Any) -> bool:
        self.removed.append((loop_id, kwargs))
        return self.removes

    async def deactivate_and_wait(self, loop_id: str, **kwargs: Any) -> bool:
        self.paused.append(loop_id)
        return True


_OWN = SimpleNamespace(id="own", slot_key=KEY)
#: Spelled under this app's prefix, but the slot is another app's (``slot-probe-tools``).
_EXTENDED = SimpleNamespace(id="extended", slot_key=f"{APP}-tools-1")
_COLD = SimpleNamespace(id="cold", slot_key=f"{APP}-job-9")
_THEIRS = SimpleNamespace(id="theirs", slot_key="other-job-1")
_PERSONAL = SimpleNamespace(id="personal", slot_key="default")


def _live(monkeypatch, service: Any) -> None:
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: service)


def _slots_state() -> _State:
    return _State(
        _Slot(),
        _Slot(f"{APP}-tools-1", app="slot-probe-tools"),
        _Slot("other-job-1", app="other"),
        _Slot("default", app=None),
    )


def test_the_nudge_view_sees_only_loops_on_slots_the_app_owns(monkeypatch):
    _live(monkeypatch, _Service(_OWN, _EXTENDED, _COLD, _THEIRS, _PERSONAL))
    nudges = _sdk().nudges(_slots_state())
    assert nudges is not None
    assert nudges.list_all() == [_OWN]
    assert nudges.get_by_slot(KEY) is _OWN
    for key in (f"{APP}-tools-1", f"{APP}-job-9", "other-job-1", "default"):
        assert nudges.get_by_slot(key) is None, key


def test_the_nudge_view_reads_the_gateway_state_when_given_none(monkeypatch):
    _live(monkeypatch, _Service(_OWN))
    sdk = ChatSlotSDK(APP, http_app={"state": _slots_state()})
    assert sdk.nudges().list_all() == [_OWN]
    assert ChatSlotSDK(APP).nudges().list_all() == []


def test_no_running_autonudge_is_no_view(monkeypatch):
    _live(monkeypatch, None)
    assert _sdk().nudges(_slots_state()) is None


@pytest.mark.parametrize("loop_id", ["extended", "cold", "theirs", "personal", "missing"])
def test_a_loop_on_a_slot_the_app_does_not_own_cannot_be_removed_or_paused(monkeypatch, loop_id):
    service = _Service(_OWN, _EXTENDED, _COLD, _THEIRS, _PERSONAL)
    _live(monkeypatch, service)
    nudges = _sdk().nudges(_slots_state())
    with pytest.raises(ChatSlotRefused):
        _run(nudges.remove(loop_id))
    with pytest.raises(ChatSlotRefused):
        _run(nudges.deactivate_and_wait(loop_id))
    assert service.removed == [] and service.paused == []


def test_remove_on_slot_honours_the_captured_loop(monkeypatch):
    service = _Service(_OWN, _EXTENDED)
    _live(monkeypatch, service)
    nudges = _sdk().nudges(_slots_state())
    assert _run(nudges.remove_on_slot(KEY, only_loop_id="replaced", stop_reason="x")) is False
    assert _run(nudges.remove_on_slot(KEY, only_loop_id="own", stop_reason="stopped")) is True
    assert _run(nudges.remove_on_slot(f"{APP}-tools-1")) is False
    assert service.removed == [("own", {"stop_reason": "stopped"})]


def test_a_removal_the_live_service_refused_is_not_reported_as_done(monkeypatch):
    service = _Service(_OWN)
    service.removes = False
    _live(monkeypatch, service)
    nudges = _sdk().nudges(_slots_state())
    assert _run(nudges.remove("own", stop_reason="stopped")) is False
    assert _run(nudges.remove_on_slot(KEY, only_loop_id="own", stop_reason="stopped")) is False
    assert [loop_id for loop_id, _ in service.removed] == ["own", "own"]


class _MaintenanceView:
    """The maintenance view's shape: no ``get_by_id``, and ``remove`` takes no reason."""

    def __init__(self, *loops: SimpleNamespace) -> None:
        self.loops = list(loops)
        self.removed: list[str] = []
        self.paused: list[tuple[str, str | None]] = []

    def list_all(self) -> list[SimpleNamespace]:
        return list(self.loops)

    def get_by_slot(self, key: str) -> SimpleNamespace | None:
        return next((loop for loop in self.loops if loop.slot_key == key), None)

    async def deactivate_and_wait(self, loop_id: str, *, stopped_reason: str | None = None):
        self.paused.append((loop_id, stopped_reason))
        return True

    async def remove(self, loop_id: str) -> None:
        self.removed.append(loop_id)


def test_the_maintenance_view_reads_saved_owners_and_uses_its_own_remove(monkeypatch):
    orphan = SimpleNamespace(id="orphan", slot_key=f"{APP}-job-7")
    view = _MaintenanceView(_OWN, _EXTENDED, _COLD, orphan, _THEIRS)
    state = _slots_state()
    state.conversation_log = _Log(
        [], {_history_key(f"{APP}-job-7"): APP, _history_key(f"{APP}-job-9"): "slot-probe-x"}
    )

    class _ServiceCls:
        @staticmethod
        @contextlib.asynccontextmanager
        async def maintenance_service():
            yield view

    monkeypatch.setattr("kiro_crew.autonudge.AutoNudgeService", _ServiceCls)

    async def _go():
        async with _sdk().nudge_maintenance(state) as nudges:
            assert nudges.list_all() == [_OWN, orphan]
            assert await nudges.deactivate_and_wait("orphan") is True
            assert await nudges.deactivate_and_wait("own", stopped_reason="orphaned") is True
            assert await nudges.remove("own", stop_reason="not recorded here") is True
            with pytest.raises(ChatSlotRefused):
                await nudges.remove("theirs")

    _run(_go())
    assert view.paused == [("orphan", None), ("own", "orphaned")] and view.removed == ["own"]


def test_arm_nudge_goes_through_the_shared_authorization_as_the_app(monkeypatch):
    service = _Service()
    _live(monkeypatch, service)
    monkeypatch.setattr("kiro_crew.monitoring.limits.runtime_ceiling_secs", lambda: 7200)
    seen: list[dict[str, Any]] = []

    async def _authorize(**kwargs):
        seen.append(kwargs)
        return "loop", None, 200

    monkeypatch.setattr("kiro_crew.autonudge_authz.authorize_and_add_nudge", _authorize)
    slot = _Slot()
    state = _State(slot)
    answer = _run(
        _sdk().arm_nudge(
            state,
            slot,
            message="go on",
            idle_secs=120,
            max_cycles=60,
            stop_sentinel_path="/p/STOP",
            caller="owner",
        )
    )
    assert answer == ("loop", None, 200)
    assert seen == [
        {
            "svc": service,
            "state": state,
            "slot_key": KEY,
            "message": "go on",
            "idle_secs": 120,
            "max_cycles": 60,
            "stop_sentinel_path": "/p/STOP",
            "max_runtime_secs": 7200,
            "source": f"app:{APP}",
            "caller": "owner",
        }
    ]


def test_arm_nudge_without_autonudge_arms_nothing(monkeypatch):
    _live(monkeypatch, None)

    async def _authorize(**kwargs):  # pragma: no cover - must not be reached
        raise AssertionError("armed without a service")

    monkeypatch.setattr("kiro_crew.autonudge_authz.authorize_and_add_nudge", _authorize)
    slot = _Slot()
    loop, error, status = _run(
        _sdk().arm_nudge(_State(slot), slot, message="go", idle_secs=60, max_cycles=1)
    )
    assert loop is None and error and status == 503


# ── disclosure ──────────────────────────────────────────────────────────────


def test_the_install_summary_and_the_catalog_name_the_declaration():
    from kiro_crew.apps.manifest import AppManifest, Permissions
    from kiro_crew.apps.official_catalog import _disclosed_permissions_manifest
    from kiro_crew.apps.permissions import format_permissions_summary

    manifest = AppManifest(
        name=APP,
        version="1.0.0",
        displayName="T",
        description="T",
        permissions=Permissions(chatSlots=True),
    )
    assert "its own chat sessions" in format_permissions_summary(manifest)
    assert _disclosed_permissions_manifest({"permissions": {"chatSlots": True}}) == {
        "permissions": {"chatSlots": True}
    }
