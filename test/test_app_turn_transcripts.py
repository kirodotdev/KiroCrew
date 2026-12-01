"""The gateway's record of an app's own kept turns, and the chat resume that reads it.

``app_turn_transcripts`` is the only proof ``ctx.chat_launch.prepare`` accepts that a
transcript was the app's own run (ruling D6, option A). These tests pin where it lives
(the masked member-records leaf), that every read fails closed, and that a prepare
arms a resume only from such a record, never replacing a chat's conversation, with a
denial row for every refusal and the declared folder found or made once.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import member_records, security
from kiro_crew.apps import app_turn_transcripts, chat_launch_sdk
from kiro_crew.apps.app_turn_transcripts import (
    CORRUPT,
    NOT_RECORDED,
    UNREADABLE,
    OwnershipUnknown,
)
from kiro_crew.apps.chat_launch import ChatLaunch
from kiro_crew.apps.chat_launch_sdk import ChatLaunchRefused, ChatLaunchSDK
from kiro_crew.apps.context import build_app_context
from kiro_crew.config.paths import data_home
from kiro_crew.dashboard import app_chat_launch

APP = "resume-probe"
_BOUND = 30.0
_LAUNCH = ChatLaunch(
    key_prefix="resume-probe-followup-", agents=("resume-probe--reviewer",), folder="Reviews"
)


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    home = (tmp_path / "crew").resolve()
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.delenv(member_records._IN_SANDBOX_MARKER, raising=False)
    assert data_home().resolve() == home
    return home


def _record(**overrides: Any) -> str:
    fields = {"sid": "sid-1", "provider": "acp", "cwd": "/w", "agent": "resume-probe--reviewer"}
    fields.update(overrides)
    return app_turn_transcripts.record(APP, **fields)


# ── the record ────────────────────────────────────────────────────────────────


def test_a_record_reads_back_and_lives_in_the_masked_leaf(home):
    rid = _record()
    assert app_turn_transcripts.is_record_id(rid)
    got = app_turn_transcripts.lookup(APP, rid)
    assert (got.sid, got.provider, got.cwd, got.agent) == (
        "sid-1",
        "acp",
        "/w",
        "resume-probe--reviewer",
    )
    path = app_turn_transcripts._path(APP)
    assert home / member_records.MEMBER_RECORDS_LEAF in path.parents
    assert security.is_sensitive_path(str(path))
    assert app_turn_transcripts.KIND in member_records.RECORD_KINDS


@pytest.mark.parametrize("rid", ["", "x", "A" * 32, "../../etc", None, 7])
def test_a_malformed_id_is_not_recorded(home, rid):
    with pytest.raises(OwnershipUnknown) as exc:
        app_turn_transcripts.lookup(APP, rid)  # type: ignore[arg-type]
    assert exc.value.code == NOT_RECORDED


def test_a_missing_file_or_record_is_not_recorded(home):
    with pytest.raises(OwnershipUnknown) as exc:
        app_turn_transcripts.lookup(APP, "a" * 32)
    assert exc.value.code == NOT_RECORDED
    _record()
    with pytest.raises(OwnershipUnknown) as exc:
        app_turn_transcripts.lookup(APP, "b" * 32)
    assert exc.value.code == NOT_RECORDED


@pytest.mark.parametrize("text", ["{not json", '{"records": []}', "[]", "\udcff"])
def test_an_unreadable_file_fails_closed(home, text):
    rid = _record()
    path = app_turn_transcripts._path(APP)
    path.write_bytes(text.encode("utf-8", "surrogateescape"))
    with pytest.raises(OwnershipUnknown) as exc:
        app_turn_transcripts.lookup(APP, rid)
    assert exc.value.code == UNREADABLE


@pytest.mark.parametrize("field", ["sid", "provider", "cwd", "agent", "at", "installedAt"])
def test_a_record_missing_a_field_is_corrupt(home, field):
    rid = _record()
    path = app_turn_transcripts._path(APP)
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["records"][rid][field]
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(OwnershipUnknown) as exc:
        app_turn_transcripts.lookup(APP, rid)
    assert exc.value.code == CORRUPT


def test_an_expired_record_is_dropped_and_the_newest_are_kept(home, monkeypatch):
    clock = [1_000_000.0]
    monkeypatch.setattr(app_turn_transcripts, "_now", lambda: clock[0])
    monkeypatch.setattr(app_turn_transcripts, "MAX_RECORDS", 2)
    old = _record(sid="sid-old")
    clock[0] += app_turn_transcripts.MAX_AGE_SECS
    with pytest.raises(OwnershipUnknown) as exc:
        app_turn_transcripts.lookup(APP, old)
    assert exc.value.code == NOT_RECORDED
    newest = []
    for n in range(3):
        clock[0] += 1
        newest.append(_record(sid=f"sid-{n}"))
    records = json.loads(app_turn_transcripts._path(APP).read_text(encoding="utf-8"))["records"]
    assert sorted(records) == sorted(newest[1:])


def test_a_record_of_an_earlier_install_resumes_nothing(home, monkeypatch):
    install = ["2026-12-01T00:00:00Z"]
    monkeypatch.setattr(app_turn_transcripts, "_installed_at", lambda app: install[0])
    rid = _record()
    assert app_turn_transcripts.lookup(APP, rid).installed_at == install[0]
    install[0] = "2026-12-02T00:00:00Z"
    with pytest.raises(OwnershipUnknown) as exc:
        app_turn_transcripts.lookup(APP, rid)
    assert exc.value.code == NOT_RECORDED


def test_an_unreadable_install_record_fails_closed(home, monkeypatch):
    rid = _record()

    def _boom(app: str) -> str:
        raise OSError("install record unreadable")

    monkeypatch.setattr(app_turn_transcripts, "_installed_at", _boom)
    with pytest.raises(OwnershipUnknown) as exc:
        app_turn_transcripts.lookup(APP, rid)
    assert exc.value.code == UNREADABLE


@pytest.mark.parametrize(("field", "size"), [("provider", 65), ("cwd", 4097), ("agent", 257)])
def test_a_field_past_its_bound_is_never_written_or_read(home, field, size):
    with pytest.raises(ValueError):
        _record(**{field: "x" * size})
    assert not app_turn_transcripts._path(APP).exists()
    rid = _record()
    path = app_turn_transcripts._path(APP)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["records"][rid][field] = "x" * size
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(OwnershipUnknown) as exc:
        app_turn_transcripts.lookup(APP, rid)
    assert exc.value.code == CORRUPT


def test_an_install_mark_no_install_writes_refuses_both_ways(home, monkeypatch):
    from kiro_crew.apps import manager

    rid = _record()
    huge = SimpleNamespace(installedAt="x" * 65)
    monkeypatch.setattr(manager, "_read_installed", lambda app: huge)
    with pytest.raises(ValueError):
        _record()
    with pytest.raises(OwnershipUnknown) as exc:
        app_turn_transcripts.lookup(APP, rid)
    assert exc.value.code == UNREADABLE


def test_a_malformed_session_id_is_never_written(home):
    for sid in ("", "-x", "a b", "../x"):
        with pytest.raises(ValueError):
            _record(sid=sid)
    assert not app_turn_transcripts._path(APP).exists()


def test_forget_app_drops_every_record(home):
    rid = _record()
    app_turn_transcripts.forget_app(APP)
    with pytest.raises(OwnershipUnknown):
        app_turn_transcripts.lookup(APP, rid)


# ── the prepare ───────────────────────────────────────────────────────────────


class _Sessions:
    """The manager's reserve-then-settle seed, over an in-memory map.

    ``flush_error`` fails the save. A reservation is held in ``pending`` and reaches
    ``map``, what a turn reads, only when settled as saved.
    """

    def __init__(self, *, mapped: str = "", flush_error: Exception | None = None) -> None:
        self.map: dict[str, str] = (
            {"dashboard:" + "resume-probe-followup-x": mapped} if mapped else {}
        )
        self.pending: dict[str, str] = {}
        self.seeded: list[tuple[str, str, str, str]] = []
        self.flush_error = flush_error
        self.flushes = 0

    def seed_conversation_if_unmapped(
        self, key: str, sid: str, *, provider: str = "", cwd: str = ""
    ) -> tuple[str, dict[str, Any] | None]:
        current = self.map.get(key, "")
        if current:
            return current, None
        if key in self.pending:
            return "", None
        self.seeded.append((key, sid, provider, cwd))
        self.pending[key] = sid
        return sid, {"key": key, "sid": sid}

    def settle_seeded_conversation(self, key: str, seed: dict[str, Any], *, saved: bool) -> bool:
        self.pending.pop(key, None)
        if saved and not self.map.get(key):
            self.map[key] = seed["sid"]
            return True
        return False

    async def aflush(self) -> None:
        self.flushes += 1
        if self.flush_error is not None:
            raise self.flush_error


class _State:
    def __init__(self, sessions: _Sessions | None = None) -> None:
        self._slots: dict[str, Any] = {}
        self._folders: list[dict[str, Any]] = []
        self.conversation_log = None
        self.sessions = sessions or _Sessions()
        self.folder_writes = 0

    async def mutate_folders(self, mutate: Any) -> Any:
        changed, result = mutate(self._folders)
        self.folder_writes += int(changed)
        return result


@pytest.fixture
def rows(monkeypatch) -> list[tuple[str, str, str, str]]:
    from kiro_crew.dashboard.handlers import sessions

    seen: list[tuple[str, str, str, str]] = []
    monkeypatch.setattr(
        sessions,
        "_audit_app_denial",
        lambda app, op, resource, reason: seen.append(("denied", app, op, reason)),
    )
    monkeypatch.setattr(
        sessions,
        "_audit_app_allow",
        lambda app, op, resource: seen.append(("allowed", app, op, "")),
    )
    return seen


@pytest.fixture(autouse=True)
def on_disk(_floor_monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Whether the recorded transcript is on disk, as ``session_files_resumable`` reads it."""
    from kiro_crew import session_map

    present = [True]
    _floor_monkeypatch.setattr(
        session_map, "session_files_resumable", lambda sid, provider="": present[0]
    )
    return present


@pytest.fixture
def declared(monkeypatch) -> list[ChatLaunch | None]:
    holder: list[ChatLaunch | None] = [_LAUNCH]
    monkeypatch.setattr(app_chat_launch, "_declaration", lambda app: (holder[0], ()))
    return holder


def _prepare(state: Any, key: str = "resume-probe-followup-x", **kw: Any) -> Any:
    sdk = ChatLaunchSDK(APP, http_app={"state": state})
    return asyncio.run(asyncio.wait_for(sdk.prepare(key, **kw), _BOUND))


def test_control_a_recorded_turn_arms_the_chat_and_files_it(home, rows, declared):
    rid = _record(cwd="/work")
    state = _State()
    prepared = _prepare(state, resume=rid)

    assert prepared.agent == "resume-probe--reviewer" and prepared.folder_id
    assert prepared.resume_armed is True
    assert state.sessions.seeded == [("dashboard:resume-probe-followup-x", "sid-1", "acp", "/work")]
    assert state.sessions.flushes == 1
    assert [r[0] for r in rows] == ["allowed"]
    # A second prepare adopts the folder rather than making another.
    again = _prepare(state)
    assert again.folder_id == prepared.folder_id and state.folder_writes == 1


def test_a_chat_that_already_carries_a_conversation_is_never_reseeded(home, rows, declared):
    rid = _record()
    state = _State(_Sessions(mapped="sid-person"))
    prepared = _prepare(state, resume=rid)
    assert prepared.agent == "resume-probe--reviewer"
    # The caller can tell its resume was not armed: the chat keeps its own conversation.
    assert prepared.resume_armed is False
    assert state.sessions.seeded == [] and rows == []


@pytest.mark.parametrize(
    ("resume", "code"),
    [("f" * 32, NOT_RECORDED), ("not-an-id", NOT_RECORDED)],
)
def test_a_resume_the_gateway_never_recorded_is_refused(home, rows, declared, resume, code):
    state = _State()
    with pytest.raises(ChatLaunchRefused) as exc:
        _prepare(state, resume=resume)
    assert exc.value.code == code
    assert state.sessions.seeded == []
    assert [r[0] for r in rows] == ["denied"]


def test_an_unreadable_record_file_refuses_the_resume(home, rows, declared):
    rid = _record()
    app_turn_transcripts._path(APP).write_text("{broken", encoding="utf-8")
    with pytest.raises(ChatLaunchRefused) as exc:
        _prepare(_State(), resume=rid)
    assert exc.value.code == UNREADABLE and [r[0] for r in rows] == ["denied"]


def test_another_apps_record_is_not_this_apps(home, rows, declared):
    rid = app_turn_transcripts.record(
        "other-app", sid="sid-9", provider="acp", cwd="/w", agent="resume-probe--reviewer"
    )
    with pytest.raises(ChatLaunchRefused) as exc:
        _prepare(_State(), resume=rid)
    assert exc.value.code == NOT_RECORDED


def test_a_recorded_agent_the_declaration_does_not_name_is_refused(home, rows, declared):
    rid = _record(agent="some-other-agent")
    state = _State()
    with pytest.raises(ChatLaunchRefused) as exc:
        _prepare(state, resume=rid)
    assert exc.value.code == chat_launch_sdk.AGENT_NOT_DECLARED and state.sessions.seeded == []


def test_a_transcript_gone_from_disk_is_refused_before_any_seed(home, rows, declared, on_disk):
    on_disk[0] = False
    state = _State()
    with pytest.raises(ChatLaunchRefused) as exc:
        _prepare(state, resume=_record())
    assert exc.value.code == chat_launch_sdk.TRANSCRIPT_GONE
    assert state.sessions.seeded == [] and [r[0] for r in rows] == ["denied"]


def test_a_seed_whose_save_fails_is_dropped_unpublished_and_refused(home, rows, declared):
    state = _State(_Sessions(flush_error=OSError("disk full")))
    with pytest.raises(ChatLaunchRefused) as exc:
        _prepare(state, resume=_record())
    assert exc.value.code == chat_launch_sdk.RESUME_NOT_SAVED
    assert state.sessions.map == {} and state.sessions.pending == {}
    assert [r[0] for r in rows] == ["denied"]


class _GatedSessions(_Sessions):
    """A save that waits for the test's word, so a second prepare overlaps it."""

    def __init__(self, *, fail: bool) -> None:
        super().__init__(flush_error=OSError("disk full") if fail else None)
        self.in_flush: asyncio.Event | None = None
        self.release: asyncio.Event | None = None

    async def aflush(self) -> None:
        assert self.in_flush is not None and self.release is not None
        self.flushes += 1
        self.in_flush.set()
        await self.release.wait()
        if self.flush_error is not None:
            raise self.flush_error


@pytest.mark.parametrize("fail", [False, True])
def test_a_second_prepare_during_a_save_is_never_armed_on_it(home, rows, declared, fail):
    first, second = _record(sid="sid-a"), _record(sid="sid-b")
    key = "resume-probe-followup-x"

    async def _main() -> tuple[Any, Any, _GatedSessions]:
        sessions = _GatedSessions(fail=fail)
        sessions.in_flush, sessions.release = asyncio.Event(), asyncio.Event()
        state = _State(sessions)
        leader = asyncio.create_task(
            ChatLaunchSDK(APP, http_app={"state": state}).prepare(key, resume=first)
        )
        await sessions.in_flush.wait()
        # Another context's SDK: the pending seed is the session map's, not one instance's.
        follower = await ChatLaunchSDK(APP, http_app={"state": state}).prepare(key, resume=second)
        sessions.release.set()
        (lead,) = await asyncio.gather(leader, return_exceptions=True)
        return lead, follower, sessions

    lead, follower, sessions = asyncio.run(asyncio.wait_for(_main(), _BOUND))
    # The follower reads no unsaved seed as armed and makes none of its own.
    assert follower.agent == "resume-probe--reviewer" and follower.resume_armed is False
    assert [s[1] for s in sessions.seeded] == ["sid-a"] and sessions.flushes == 1
    if fail:
        assert isinstance(lead, ChatLaunchRefused), lead
        assert lead.code == chat_launch_sdk.RESUME_NOT_SAVED
        assert sessions.map == {} and [r[0] for r in rows] == ["denied"]
    else:
        assert lead.resume_armed is True
        assert sessions.map == {"dashboard:resume-probe-followup-x": "sid-a"}
        assert [r[0] for r in rows] == ["allowed"]


def _real_map(tmp_path: Path) -> Any:
    from unittest.mock import patch

    from kiro_crew.session_map import SessionMap

    with patch("kiro_crew.session_map.config_dir", return_value=tmp_path):
        return SessionMap()


class _MapSessions:
    """The manager's seed and flush over a real ``SessionMap``."""

    def __init__(self, smap: Any) -> None:
        self.smap = smap

    def seed_conversation_if_unmapped(self, key: str, sid: str, **kw: Any) -> Any:
        return self.smap.reserve_seed(key, sid, **kw)

    def settle_seeded_conversation(self, key: str, seed: dict[str, Any], *, saved: bool) -> bool:
        return self.smap.settle_seed(seed, publish=saved)

    async def aflush(self) -> None:
        await self.smap.aflush()


def test_the_persons_binding_that_lands_first_wins(home, rows, declared, tmp_path):
    smap = _real_map(tmp_path)
    smap.set("dashboard:resume-probe-followup-x", "sid-person")
    state = _State(_MapSessions(smap))  # type: ignore[arg-type]
    prepared = _prepare(state, resume=_record(sid="sid-app"))
    assert prepared.agent == "resume-probe--reviewer" and prepared.resume_armed is False
    assert smap.mapped_sid("dashboard:resume-probe-followup-x") == "sid-person"
    assert rows == []


def test_the_map_lock_is_released_before_the_seed_is_written(
    home, rows, declared, tmp_path, monkeypatch
):
    import threading

    from kiro_crew import session_map_store
    from kiro_crew.session_map import SessionMap

    smap = _real_map(tmp_path)
    free_at_write: list[bool] = []
    write = SessionMap._write_payload

    def _probe() -> None:
        got = session_map_store._MAP_LOCK.acquire(blocking=False)
        free_at_write.append(got)
        if got:
            session_map_store._MAP_LOCK.release()

    def _watched(self: Any, payload: str, seq: int) -> None:
        other = threading.Thread(target=_probe)
        other.start()
        other.join(timeout=_BOUND)
        write(self, payload, seq)

    monkeypatch.setattr(SessionMap, "_write_payload", _watched)
    state = _State(_MapSessions(smap))  # type: ignore[arg-type]
    _prepare(state, resume=_record(sid="sid-app"))
    assert free_at_write and all(free_at_write)
    assert smap.mapped_sid("dashboard:resume-probe-followup-x") == "sid-app"
    assert [r[0] for r in rows] == ["allowed"]


def _transcripts_on_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *sids: str) -> None:
    """Kiro CLI transcripts for *sids*, as ``SessionMap.get`` stats them before a resume."""
    from kiro_crew import session_map

    sessions_dir = tmp_path / "kiro-sessions"
    sessions_dir.mkdir(exist_ok=True)
    monkeypatch.setattr(session_map, "_kiro_sessions_dir", lambda: sessions_dir)
    for sid in sids:
        (sessions_dir / f"{sid}.json").write_text("{}", encoding="utf-8")
        (sessions_dir / f"{sid}.jsonl").write_text(
            "x" * (session_map._RESUMABLE_JSONL_MIN_BYTES + 8), encoding="utf-8"
        )


def test_a_chat_with_only_a_discarded_id_is_seeded_and_resumes_the_record(
    home, rows, declared, tmp_path, monkeypatch
):
    _transcripts_on_disk(tmp_path, monkeypatch, "sid-old", "sid-app")
    smap = _real_map(tmp_path)
    key = "dashboard:resume-probe-followup-x"
    smap.set(key, "sid-old")
    smap.clear_sid(key)
    # The emptied conversation still answers ``mapped_sid`` from ``discarded_sid``.
    assert smap.mapped_sid(key) == "sid-old" and smap.get(key) is None
    state = _State(_MapSessions(smap))  # type: ignore[arg-type]
    prepared = _prepare(state, resume=_record(sid="sid-app"))
    assert prepared.resume_armed is True
    # The chat's first turn resumes from ``get``: the recorded transcript.
    assert smap.get(key) == "sid-app"
    assert [r[0] for r in rows] == ["allowed"]


class _AllocationSessions(_MapSessions):
    """The manager's seed through ``SessionAllocationService`` itself, over a real map."""

    def __init__(self, smap: Any) -> None:
        super().__init__(smap)
        self._owner = SimpleNamespace(_fold_key=lambda key: key, _session_map=smap)
        self._sessions: dict[str, Any] = {}
        self._allocation_reservations: dict[str, set[object]] = {}

    def seed_conversation_if_unmapped(self, key: str, sid: str, **kw: Any) -> Any:
        from kiro_crew.session_allocation import SessionAllocationService

        return SessionAllocationService.seed_conversation_if_unmapped(
            self, key, sid, **kw  # type: ignore[arg-type]
        )

    def settle_seeded_conversation(self, key: str, seed: dict[str, Any], *, saved: bool) -> bool:
        from kiro_crew.session_allocation import SessionAllocationService

        return SessionAllocationService.settle_seeded_conversation(
            self, key, seed, saved=saved  # type: ignore[arg-type]
        )

    def resumable_sid(self, key: str) -> str | None:
        """The read ``get_or_create`` makes for a turn's resume id (``SessionMap.get``)."""
        from kiro_crew.session_allocation import SessionAllocationService

        return SessionAllocationService.resumable_sid(self, key)  # type: ignore[arg-type]


class _GatedAllocationSessions(_AllocationSessions):
    """The allocation boundary over a real map, with a save that waits for the test."""

    def __init__(self, smap: Any, *, fail: bool) -> None:
        super().__init__(smap)
        self.fail = fail
        self.in_flush: asyncio.Event | None = None
        self.release: asyncio.Event | None = None

    async def aflush(self) -> None:
        assert self.in_flush is not None and self.release is not None
        self.in_flush.set()
        await self.release.wait()
        if self.fail:
            raise OSError("disk full")
        await self.smap.aflush()


@pytest.mark.parametrize("owner", ["reservation", "live"])
def test_a_turn_already_running_or_starting_keeps_the_chat(home, rows, declared, tmp_path, owner):
    smap = _real_map(tmp_path)
    sessions = _AllocationSessions(smap)
    key = "dashboard:resume-probe-followup-x"
    if owner == "reservation":
        # A first turn mid-start: it read no resume and will register its own sid.
        sessions._allocation_reservations[key] = {object()}
    else:
        sessions._sessions[key] = object()
    prepared = _prepare(_State(sessions), resume=_record(sid="sid-app"))  # type: ignore[arg-type]
    assert prepared.resume_armed is False
    assert not smap.has_hint(key)
    assert rows == []


def test_an_unowned_key_is_seeded_through_the_allocation_boundary(home, rows, declared, tmp_path):
    smap = _real_map(tmp_path)
    sessions = _AllocationSessions(smap)
    sessions._allocation_reservations["dashboard:another-key"] = {object()}
    prepared = _prepare(_State(sessions), resume=_record(sid="sid-app"))  # type: ignore[arg-type]
    assert prepared.resume_armed is True
    assert smap.mapped_sid("dashboard:resume-probe-followup-x") == "sid-app"


@pytest.mark.parametrize("fail", [False, True])
def test_a_first_message_during_the_save_never_reads_the_seed(
    home, rows, declared, tmp_path, monkeypatch, fail
):
    _transcripts_on_disk(tmp_path, monkeypatch, "sid-app")
    smap = _real_map(tmp_path)
    key = "dashboard:resume-probe-followup-x"
    rid = _record(sid="sid-app")

    async def _main() -> tuple[str | None, Any]:
        sessions = _GatedAllocationSessions(smap, fail=fail)
        sessions.in_flush, sessions.release = asyncio.Event(), asyncio.Event()
        prepare = asyncio.create_task(
            ChatLaunchSDK(APP, http_app={"state": _State(sessions)}).prepare(  # type: ignore[arg-type]
                "resume-probe-followup-x", resume=rid
            )
        )
        await sessions.in_flush.wait()
        # The person's first message lands now: its allocation takes the key's
        # reservation, then reads the resume id as ``get_or_create`` does.
        sessions._allocation_reservations[key] = {object()}
        during = sessions.resumable_sid(key)
        sessions.release.set()
        (outcome,) = await asyncio.gather(prepare, return_exceptions=True)
        return during, outcome

    during, outcome = asyncio.run(asyncio.wait_for(_main(), _BOUND))
    # It read no id, so its turn starts a fresh session, whether the save lands or fails.
    assert during is None
    if fail:
        assert isinstance(outcome, ChatLaunchRefused), outcome
        assert outcome.code == chat_launch_sdk.RESUME_NOT_SAVED
        assert [r[0] for r in rows] == ["denied"]
    else:
        # Saved, but a turn began meanwhile: dropped, never published under it.
        assert outcome.resume_armed is False and rows == []
    assert not smap.has_hint(key)
    # The fresh session registers its own id, and the file never keeps the seed.
    smap.set(key, "sid-fresh")
    smap.flush()
    assert smap.mapped_sid(key) == "sid-fresh"
    assert "sid-app" not in smap._path.read_text(encoding="utf-8")


def test_the_seed_is_on_disk_before_any_turn_can_read_it(
    home, rows, declared, tmp_path, monkeypatch
):
    from kiro_crew.session_map import SessionMap

    _transcripts_on_disk(tmp_path, monkeypatch, "sid-app")
    smap = _real_map(tmp_path)
    key = "dashboard:resume-probe-followup-x"
    sessions = _AllocationSessions(smap)
    at_write: list[tuple[bool, str | None]] = []
    write = SessionMap._write_payload

    def _watched(self: Any, payload: str, seq: int) -> None:
        at_write.append(("sid-app" in payload, sessions.resumable_sid(key)))
        write(self, payload, seq)

    monkeypatch.setattr(SessionMap, "_write_payload", _watched)
    prepared = _prepare(_State(sessions), resume=_record(sid="sid-app"))  # type: ignore[arg-type]
    # The first write carries the seed while a turn's read still finds nothing.
    assert at_write[0] == (True, None)
    assert prepared.resume_armed is True and sessions.resumable_sid(key) == "sid-app"
    assert [r[0] for r in rows] == ["allowed"]


def test_a_reserved_seed_is_unseen_until_it_is_settled(tmp_path):
    smap = _real_map(tmp_path)
    sid, seed = smap.reserve_seed("k", "sid-1")
    assert sid == "sid-1" and seed == {"key": "k", "sid": "sid-1", "provider": "", "cwd": ""}
    # No reader sees it, and no second seed takes its place while it is pending.
    assert not smap.has_hint("k") and smap.mapped_sid("k") == ""
    assert smap.reserve_seed("k", "sid-2") == ("", None)
    # Owed to the file: the next write carries it.
    smap.flush()
    assert json.loads(smap._path.read_text(encoding="utf-8"))["k"]["sid"] == "sid-1"
    assert smap.settle_seed(seed, publish=True) is True
    assert smap.mapped_sid("k") == "sid-1"
    assert smap.reserve_seed("k", "sid-2") == ("sid-1", None)


def _failing_map_sessions(smap: Any) -> Any:
    class _Failing(_MapSessions):
        async def aflush(self) -> None:
            raise OSError("disk full")

    return _Failing(smap)


def test_a_failed_seed_keeps_the_chats_slack_binding_and_thread_index(
    home, rows, declared, tmp_path
):
    smap = _real_map(tmp_path)
    key = "dashboard:resume-probe-followup-x"
    smap.set(key, "sid-old", provider="acp", cwd="/old")
    smap.set_slack_link(key, "1700000000.000100", "C0123")
    smap.clear_sid(key)
    before = dict(smap._data[key])
    state = _State(_failing_map_sessions(smap))  # type: ignore[arg-type]
    with pytest.raises(ChatLaunchRefused) as exc:
        _prepare(state, resume=_record(sid="sid-app"))
    assert exc.value.code == chat_launch_sdk.RESUME_NOT_SAVED
    assert smap._data[key] == before
    assert smap.get_session_for_thread("1700000000.000100") == key
    assert smap.get_slack_link(key)[0] == "1700000000.000100"


def test_a_failed_seed_creates_no_entry(home, rows, declared, tmp_path):
    smap = _real_map(tmp_path)
    state = _State(_failing_map_sessions(smap))  # type: ignore[arg-type]
    with pytest.raises(ChatLaunchRefused):
        _prepare(state, resume=_record(sid="sid-app"))
    assert not smap.has_hint("dashboard:resume-probe-followup-x")
    assert smap._pending_seeds == {}


def test_a_seed_is_never_published_over_a_write_that_landed_meanwhile(tmp_path):
    smap = _real_map(tmp_path)
    _sid, seed = smap.reserve_seed("j", "sid-seed")
    smap.set("j", "sid-person")
    assert seed is not None and smap.settle_seed(seed, publish=True) is False
    assert smap.mapped_sid("j") == "sid-person"
    assert json.loads(smap._path.read_text(encoding="utf-8"))["j"]["sid"] == "sid-person"


def test_a_pending_native_fork_is_a_conversation_the_chat_keeps(home, rows, declared, tmp_path):
    smap = _real_map(tmp_path)
    key = "dashboard:resume-probe-followup-x"
    smap.set(key, "sid-old")
    smap.clear_sid(key)
    smap.set_native_fork(key, "sid-old", "msg-7")
    state = _State(_MapSessions(smap))  # type: ignore[arg-type]
    prepared = _prepare(state, resume=_record(sid="sid-app"))
    assert prepared.resume_armed is False
    assert smap.get_native_fork(key) == ("sid-old", "msg-7")
    assert smap._data[key].get("sid") == ""
    assert rows == []


def test_the_seed_fields_are_spelled_as_the_map_spells_them():
    from kiro_crew import session_map, session_map_store

    assert session_map_store._SID_SCOPED_FIELDS == (
        session_map.UNLANDED_SID_FIELD,
        session_map.HEAD_SID_FIELD,
    )
    assert session_map_store._NATIVE_FORK_FIELD == session_map.NATIVE_FORK_FIELD


@pytest.mark.parametrize(
    "key", ["chat-1", "resume-probe-followup-", "resume-probe-followup-a b", "other-x", 3]
)
def test_a_key_outside_the_declared_prefix_is_refused(home, rows, declared, key):
    with pytest.raises(ChatLaunchRefused) as exc:
        _prepare(_State(), key=key)
    assert exc.value.code == chat_launch_sdk.BAD_KEY and [r[0] for r in rows] == ["denied"]


def test_no_declaration_or_a_shared_prefix_is_refused(home, rows, declared, monkeypatch):
    declared[0] = None
    with pytest.raises(ChatLaunchRefused) as exc:
        _prepare(_State())
    assert exc.value.code == chat_launch_sdk.NOT_DECLARED
    monkeypatch.setattr(app_chat_launch, "_declaration", lambda app: (_LAUNCH, ("other-app",)))
    with pytest.raises(ChatLaunchRefused) as exc:
        _prepare(_State())
    assert exc.value.code == chat_launch_sdk.PREFIX_SHARED


def test_a_key_held_by_an_app_slot_is_refused(home, rows, declared):
    state = _State()
    state._slots["resume-probe-followup-x"] = SimpleNamespace(_app="other-app", mode="")
    with pytest.raises(ChatLaunchRefused) as exc:
        _prepare(state, resume=_record())
    assert exc.value.code == chat_launch_sdk.KEY_TAKEN and state.sessions.seeded == []


def test_a_bot_home_folder_of_the_same_name_is_never_taken(home, rows, declared, monkeypatch):
    from kiro_crew.dashboard import mate_folders

    state = _State()
    state._folders.append({"id": "bot-home", "name": "Reviews"})
    monkeypatch.setattr(
        mate_folders, "home_owner_of", lambda folders, fid: "a-bot" if fid == "bot-home" else ""
    )
    prepared = _prepare(state)
    assert prepared.folder_id and prepared.folder_id != "bot-home"
    assert [f["name"] for f in state._folders] == ["Reviews", "Reviews"]


def test_only_an_app_that_declares_chat_launch_gets_the_sdk(tmp_path):
    bare = build_app_context(APP, tmp_path, permissions={})
    assert bare.chat_launch is None
    malformed = build_app_context(APP, tmp_path, permissions={"chatLaunch": {"keyPrefix": "x"}})
    assert malformed.chat_launch is None
    declared_ctx = build_app_context(APP, tmp_path, permissions={"chatLaunch": _LAUNCH.to_dict()})
    assert isinstance(declared_ctx.chat_launch, ChatLaunchSDK)
