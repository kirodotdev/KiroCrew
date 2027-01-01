"""The gateway's record of an app's own kept turns, and the chat resume that reads it.

``app_turn_transcripts`` is the only proof ``ctx.chat_launch.prepare`` (seam level 40)
accepts that a transcript was the app's own run (ruling D6, option A). These tests pin
where it lives (the masked member-records leaf), that every read fails closed, and that a
prepare accepts a resume only from such a record and only for a key that holds nothing,
writes nothing to the session map (the page's create seeds, ``test_app_chat_launch.py``),
and leaves a denial row for every refusal and the declared folder found or made once.
"""

from __future__ import annotations

import asyncio
import contextlib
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
    fields = {"sid": "sid-1", "provider": "kas", "cwd": "/w", "agent": "resume-probe--reviewer"}
    fields.update(overrides)
    return app_turn_transcripts.record(APP, **fields)


# ── the record ────────────────────────────────────────────────────────────────


def test_a_record_reads_back_and_lives_in_the_masked_leaf(home):
    rid = _record()
    assert app_turn_transcripts.is_record_id(rid)
    got = app_turn_transcripts.lookup(APP, rid)
    assert (got.sid, got.provider, got.cwd, got.agent) == (
        "sid-1",
        "kas",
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


def test_a_claimed_record_is_one_chats_until_it_is_put_back(home, monkeypatch):
    rid = _record()
    other = _record(sid="sid-2")
    taken = app_turn_transcripts.claim(APP, rid)
    assert taken.sid == "sid-1"
    # Taken once: a second create, and every reader after it, finds nothing.
    for read in (app_turn_transcripts.claim, app_turn_transcripts.lookup):
        with pytest.raises(OwnershipUnknown) as exc:
            read(APP, rid)
        assert exc.value.code == NOT_RECORDED
    assert app_turn_transcripts.lookup(APP, other).sid == "sid-2"
    app_turn_transcripts.restore(APP, rid, taken)
    assert app_turn_transcripts.lookup(APP, rid) == taken
    # Never put back for a later install of the name, or once it has expired.
    app_turn_transcripts.claim(APP, rid)
    monkeypatch.setattr(app_turn_transcripts, "_installed_at", lambda app: "a later install")
    app_turn_transcripts.restore(APP, rid, taken)
    monkeypatch.setattr(app_turn_transcripts, "_installed_at", lambda app: taken.installed_at)
    with pytest.raises(OwnershipUnknown):
        app_turn_transcripts.lookup(APP, rid)
    monkeypatch.setattr(
        app_turn_transcripts, "_now", lambda: taken.at + app_turn_transcripts.MAX_AGE_SECS
    )
    app_turn_transcripts.restore(APP, rid, taken)
    records = json.loads(app_turn_transcripts._path(APP).read_text(encoding="utf-8"))["records"]
    assert rid not in records


def test_forget_app_drops_every_record(home):
    rid = _record()
    app_turn_transcripts.forget_app(APP)
    with pytest.raises(OwnershipUnknown):
        app_turn_transcripts.lookup(APP, rid)


# ── the prepare: it checks, and writes nothing ────────────────────────────────


class _Sessions:
    """What ``prepare`` reads of the session manager; a write would land in ``writes``."""

    def __init__(self, *, mapped: tuple[str, ...] = (), live: tuple[str, ...] = ()) -> None:
        self.mapped = set(mapped)
        self.live = set(live)
        self.writes: list[str] = []

    def resumable_hint(self, key: str) -> bool:
        return key in self.mapped

    def get_provider(self, key: str) -> None:
        return None

    def session_keys(self) -> frozenset[str]:
        return frozenset(self.live)

    def seed_conversation(self, key: str, *args: Any, **kwargs: Any) -> None:
        self.writes.append(key)

    async def aflush(self) -> None:
        self.writes.append("aflush")

    def ending_key(self, key: str) -> Any:
        self.writes.append(f"fence:{key}")
        return contextlib.nullcontext()


class _State:
    def __init__(self, sessions: _Sessions | None = None, *, saved: bool = False) -> None:
        self._slots: dict[str, Any] = {}
        self._folders: list[dict[str, Any]] = []
        self.conversation_log = (
            SimpleNamespace(has_log=lambda key: True, get_metadata_status=lambda key: ({}, True))
            if saved
            else None
        )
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


def test_control_a_recorded_turn_is_checked_answered_and_never_written(home, rows, declared):
    rid = _record(cwd="/work")
    state = _State()
    prepared = _prepare(state, resume=rid)

    assert prepared.agent == "resume-probe--reviewer" and prepared.resume == rid
    assert prepared.folder_id
    # Nothing reaches the session map: the page's create is the step that seeds.
    assert state.sessions.writes == [] and rows == []
    # A second prepare adopts the folder rather than making another.
    again = _prepare(state)
    assert again.folder_id == prepared.folder_id and state.folder_writes == 1
    assert again.agent == "" and again.resume == ""


@pytest.mark.parametrize("held", ["persons_chat", "mapped", "live", "saved"])
def test_a_resume_into_a_key_that_exists_is_refused(home, rows, declared, held):
    key = "resume-probe-followup-x"
    sessions = _Sessions(
        mapped=(f"dashboard:{key}",) if held == "mapped" else (),
        live=(f"dashboard:{key}",) if held == "live" else (),
    )
    state = _State(sessions, saved=held == "saved")
    if held == "persons_chat":
        state._slots[key] = SimpleNamespace(_app="", mode="")
    with pytest.raises(ChatLaunchRefused) as exc:
        _prepare(state, key=key, resume=_record())
    assert exc.value.code == chat_launch_sdk.KEY_TAKEN
    assert sessions.writes == [] and [r[0] for r in rows] == ["denied"]


@pytest.mark.parametrize(
    ("resume", "code"),
    [("f" * 32, NOT_RECORDED), ("not-an-id", NOT_RECORDED)],
)
def test_a_resume_the_gateway_never_recorded_is_refused(home, rows, declared, resume, code):
    state = _State()
    with pytest.raises(ChatLaunchRefused) as exc:
        _prepare(state, resume=resume)
    assert exc.value.code == code
    assert state.sessions.writes == []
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
    assert exc.value.code == chat_launch_sdk.AGENT_NOT_DECLARED and state.sessions.writes == []


def test_a_transcript_gone_from_disk_is_refused(home, rows, declared, on_disk):
    on_disk[0] = False
    state = _State()
    with pytest.raises(ChatLaunchRefused) as exc:
        _prepare(state, resume=_record())
    assert exc.value.code == chat_launch_sdk.TRANSCRIPT_GONE
    assert state.sessions.writes == [] and [r[0] for r in rows] == ["denied"]


def test_a_turn_of_another_harness_than_the_new_chats_is_refused(home, rows, declared, monkeypatch):
    async def _claude(*_args: Any, **_kwargs: Any) -> str:
        return "claude"

    monkeypatch.setattr("kiro_crew.apps.agent_launch.app_agent_turn_backend", _claude)
    rid = _record()
    with pytest.raises(ChatLaunchRefused, match="new chats run on Claude Code") as exc:
        _prepare(_State(), resume=rid)
    assert exc.value.code == chat_launch_sdk.HARNESS_DIFFERS
    assert app_turn_transcripts.lookup(APP, rid).provider == "kas" and len(rows) == 1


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


def test_sessions_that_cannot_seed_refuse_the_resume(home, rows, declared):
    state = _State()
    state.sessions = SimpleNamespace(resumable_hint=lambda key: False)  # type: ignore[assignment]
    with pytest.raises(ChatLaunchRefused) as exc:
        _prepare(state, resume=_record())
    assert exc.value.code == chat_launch_sdk.GATEWAY_UNAVAILABLE
    assert [r[0] for r in rows] == ["denied"]


def test_a_key_held_by_an_app_slot_is_refused(home, rows, declared):
    state = _State()
    state._slots["resume-probe-followup-x"] = SimpleNamespace(_app="other-app", mode="")
    with pytest.raises(ChatLaunchRefused) as exc:
        _prepare(state, resume=_record())
    assert exc.value.code == chat_launch_sdk.KEY_TAKEN and state.sessions.writes == []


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
