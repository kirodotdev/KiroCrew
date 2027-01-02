"""App chat launch: ``permissions.chatLaunch`` and the gate on ``POST /api/chat/slots``.

An app's page opens a person's chat it declares (a key prefix, the agents, an optional
folder, the memory modes) by sending the ordinary create with ``app_launch: <app>``,
without declaring ``/api/chat/slots`` in ``permissions.api``. Pinned here:

- the declaration parses fail-closed, never reaches a core key namespace, and round-trips
  through the manifest;
- the create is admitted only inside the declaration, from a person, for an enabled
  app, with no other create option, onto no app-owned or non-chat slot and no letter-case
  alias of a live slot (both checked again at the mint) and no transcript that is
  unreadable or another app owns or launched; each
  refusal is one uniform 403 that creates nothing and is audited under the app's name;
- a key prefix is one installed app's: while another installed app declares an
  overlapping one, neither launches, so no app reaches a chat under another's prefix;
- what is admitted is the ordinary create, field for field;
- a ``resume`` (level 40) rides only with ``embed_app`` and starts only a key that holds
  nothing, from a record of the app's own kept turn: the create makes the chat and its
  record line and then the seed, saved before any claim reads it, and a failed or
  cancelled seed or any retraction leaves the key free for a retry; the chat is neither
  the launching app's nor that of an app whose key space covers it;
- adoption (E9) refuses a copy that declares more than the wheel copy does, and the
  trust disclosures name it.

Owning spec: docs/system-specs/modules/app-kit-platform.md, section 44.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import ContentTypeError, web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_ready_kiro_prerequisite

from kiro_crew.apps import chat_launch
from kiro_crew.apps.chat_launch import ChatLaunch, parse_chat_launch
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.history import ConversationLog

APP = "notes"
FOLDER_ID = "f-notes"
OTHER_FOLDER_ID = "f-other"
DECLARED: dict[str, Any] = {
    "keyPrefix": "notes-followup-",
    "agents": ["notes-reviewer", "kirocrew"],
    "folder": "Notes",
    "memoryModes": ["persistent"],
}
KEY = "notes-followup-abc123"
SESSION_KEY = f"dashboard:{KEY}"
#: *KEY* in another letter case: one transcript file with it on a case-insensitive disk.
KEY_ALIAS = "notes-followup-ABC123"


def _launch_body(**over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": KEY,
        "agent": "kirocrew",
        "memory_mode": "persistent",
        "title": "followup-pr#7",
        "folder_id": FOLDER_ID,
        "app_launch": APP,
    }
    body.update(over)
    return {k: v for k, v in body.items() if v is not None}


# --------------------------------------------------------------------------- parsing


class TestDeclaration:
    def test_a_full_declaration_parses_and_round_trips(self):
        launch = parse_chat_launch(DECLARED)
        assert launch == ChatLaunch(
            key_prefix="notes-followup-",
            agents=("notes-reviewer", "kirocrew"),
            folder="Notes",
            memory_modes=("persistent",),
        )
        assert parse_chat_launch(launch.to_dict()) == launch

    def test_folder_and_memory_modes_are_optional(self):
        launch = parse_chat_launch({"keyPrefix": "x-", "agents": ["kirocrew"]})
        assert launch is not None and launch.folder == "" and launch.memory_modes == ("persistent",)
        assert "folder" not in launch.to_dict()

    @pytest.mark.parametrize(
        "value",
        [
            None,
            True,
            "notes-",
            [],
            {},
            {**DECLARED, "keyPrefix": "notes"},  # no trailing separator
            {**DECLARED, "keyPrefix": "Notes-"},
            {**DECLARED, "keyPrefix": "notes_x-"},
            {**DECLARED, "keyPrefix": "-"},
            {**DECLARED, "keyPrefix": "a" * 64 + "-"},
            {**DECLARED, "agents": []},
            {**DECLARED, "agents": "kirocrew"},
            {**DECLARED, "agents": ["bad name"]},
            {**DECLARED, "agents": ["a"] * 17},
            {**DECLARED, "folder": 3},
            {**DECLARED, "folder": "  "},
            {**DECLARED, "folder": "a\nb"},
            {**DECLARED, "memoryModes": []},
            {**DECLARED, "memoryModes": ["forever"]},
            {**DECLARED, "memoryModes": "persistent"},
            {**DECLARED, "project": "/etc"},
        ],
    )
    def test_anything_malformed_declares_nothing(self, value):
        assert parse_chat_launch(value) is None

    @pytest.mark.parametrize(
        "prefix", ["chat-", "chat-1-", "cron-", "workflow-x-", "member-", "task-review-", "task-"]
    )
    def test_no_prefix_reaches_a_key_the_core_mints(self, prefix):
        assert parse_chat_launch({**DECLARED, "keyPrefix": prefix}) is None

    def test_the_core_prefixes_are_the_cores_own_spellings(self):
        from kiro_crew.dashboard import slot_ownership
        from kiro_crew.dashboard.session_control_parts.caller_access import OWNER_CHAT_SLOT_PREFIX
        from kiro_crew.members_parts.member_space import DM_SLOT_KEY_PREFIX

        assert chat_launch.CORE_KEY_PREFIXES == (
            OWNER_CHAT_SLOT_PREFIX,
            slot_ownership.CRON_SLOT_PREFIX,
            slot_ownership.WORKFLOW_SLOT_PREFIX,
            slot_ownership.TASK_REVIEW_SLOT_PREFIX,
            DM_SLOT_KEY_PREFIX,
        )

    def test_covers_key_is_the_prefix_plus_a_bounded_key_id(self):
        launch = parse_chat_launch(DECLARED)
        assert launch is not None
        assert launch.covers_key(KEY)
        for key in (
            "notes-followup-",
            "notes-other-1",
            "notes-followup-a b",
            "notes-followup-" + "a" * 179,
        ):
            assert not launch.covers_key(key), key

    def test_within_is_no_wider_on_every_axis(self):
        launch = parse_chat_launch(DECLARED)
        assert launch is not None and launch.within(launch)
        assert not launch.within(None)
        for wider in (
            {**DECLARED, "agents": [*DECLARED["agents"], "other"]},
            {**DECLARED, "memoryModes": ["persistent", "incognito"]},
            {**DECLARED, "folder": "Elsewhere"},
            {**DECLARED, "keyPrefix": "notes-"},
        ):
            other = parse_chat_launch(wider)
            assert other is not None and not other.within(launch), wider

    @pytest.mark.parametrize(
        ("prefix", "overlapping"),
        [
            ("notes-followup-", True),
            ("notes-", True),
            ("notes-followup-x-", True),
            ("notes-other-", False),
            ("followup-", False),
        ],
    )
    def test_two_prefixes_overlap_when_one_starts_the_other(self, prefix, overlapping):
        launch = parse_chat_launch(DECLARED)
        other = parse_chat_launch({**DECLARED, "keyPrefix": prefix})
        assert launch is not None and other is not None
        assert other.overlaps(launch) is overlapping
        assert launch.overlaps(other) is overlapping

    def test_the_manifest_carries_it_and_drops_a_malformed_one(self):
        base = {"name": APP, "version": "1.0.0", "description": "d", "author": "a"}
        manifest = AppManifest.from_dict({**base, "permissions": {"chatLaunch": DECLARED}})
        assert manifest.permissions.chatLaunch == parse_chat_launch(DECLARED)
        assert manifest.permissions.to_dict()["chatLaunch"] == parse_chat_launch(DECLARED).to_dict()
        bad = AppManifest.from_dict({**base, "permissions": {"chatLaunch": {"keyPrefix": "chat-"}}})
        assert bad.permissions.chatLaunch is None
        assert "chatLaunch" not in bad.permissions.to_dict()


#: A declaration that also asks for the key equal to the app's own name.
OWN: dict[str, Any] = {**DECLARED, "keyPrefix": f"{APP}-", "ownKey": True}


def _manifest(name: str, declared: dict[str, Any]) -> AppManifest:
    return AppManifest.from_dict(
        {
            "name": name,
            "version": "1.0.0",
            "description": "d",
            "author": "a",
            "permissions": {"chatLaunch": declared},
        }
    )


class TestOwnKey:
    """``ownKey`` admits one more key, the app's name, and only where it is declared."""

    def test_it_covers_the_apps_name_and_the_prefix_alone_does_not(self):
        own = parse_chat_launch(OWN, APP)
        assert own is not None and own.covers_key(APP) and own.covers_key(f"{APP}-1")
        for key in (f"{APP}-", "Notes", f"{APP}s", "other", f"{APP}.1", ""):
            assert not own.covers_key(key), key
        plain = parse_chat_launch({k: v for k, v in OWN.items() if k != "ownKey"}, APP)
        assert plain is not None and not plain.covers_key(APP)

    @pytest.mark.parametrize("value", [False, None, 1, "true", APP, [True]])
    def test_anything_but_true_declares_nothing(self, value):
        assert parse_chat_launch({**OWN, "ownKey": value}, APP) is None

    def test_it_is_judged_against_the_apps_own_name(self):
        assert parse_chat_launch(OWN, "other") is None
        assert parse_chat_launch({**OWN, "keyPrefix": f"{APP}-x-"}, APP) is None
        # A caller that does not know the name reads it as nothing, never as "without".
        assert parse_chat_launch(OWN) is None

    @pytest.mark.parametrize("name", ["chat", "cron", "workflow", "member", "task-review", "task"])
    def test_an_app_named_like_a_core_prefix_gets_nothing(self, name):
        assert parse_chat_launch({**OWN, "keyPrefix": f"{name}-"}, name) is None

    def test_adding_it_is_wider_and_dropping_it_is_not(self):
        own = parse_chat_launch(OWN, APP)
        plain = parse_chat_launch({k: v for k, v in OWN.items() if k != "ownKey"}, APP)
        assert own is not None and plain is not None
        assert own.within(own) and plain.within(own)
        assert not own.within(plain)

    def test_the_manifest_round_trips_it_and_an_older_payload_is_unchanged(self):
        manifest = _manifest(APP, OWN)
        assert manifest.permissions.to_dict()["chatLaunch"]["ownKey"] is True
        assert manifest.permissions.chatLaunch == parse_chat_launch(OWN, APP)
        assert _manifest("other", OWN).permissions.chatLaunch is None
        # Without the field nothing is written, so a signature made before it verifies.
        without = _manifest(APP, DECLARED).permissions.to_dict()["chatLaunch"]
        assert set(without) == {"keyPrefix", "agents", "folder", "memoryModes"}
        assert b"ownKey" in manifest.signing_payload()
        assert b"ownKey" not in _manifest(APP, DECLARED).signing_payload()

    def test_the_summary_and_the_catalog_name_the_key(self):
        from kiro_crew.apps.official_catalog import _disclosed_permissions_manifest
        from kiro_crew.apps.permissions import format_permissions_summary

        summary = format_permissions_summary(_manifest(APP, OWN))
        assert "the chat key is 'notes' or starts with 'notes-'; memory: persistent" in summary
        entry = {"name": APP, "permissions": {"chatLaunch": OWN}}
        disclosed = _disclosed_permissions_manifest(entry)
        assert disclosed is not None
        assert disclosed["permissions"]["chatLaunch"]["ownKey"] is True
        assert _disclosed_permissions_manifest({**entry, "name": "other"}) is None

    def test_the_installed_name_must_be_the_prefix_too(self, monkeypatch):
        """A tree installed under another name than its manifest's reaches nothing."""
        from kiro_crew.apps import manager

        monkeypatch.setattr(manager, "is_app_enabled", lambda _name: True)
        monkeypatch.setattr(manager, "get_app_manifest", lambda _name: _manifest(APP, OWN))
        launch = chat_launch.declared_chat_launch(APP)
        assert launch is not None and launch.own_key
        assert chat_launch.declared_chat_launch("copy-of-notes") is None

    @pytest.mark.parametrize("prefix", [f"{APP}-", f"{APP}-followup-"])
    def test_another_app_on_the_same_words_holds_it_both_ways(self, tmp_path, prefix):
        # No installed record is read, so the other app counts enabled or not.
        _install_tree(tmp_path, APP, OWN)
        _install_tree(tmp_path, "impostor-app", {**DECLARED, "keyPrefix": prefix})
        own = parse_chat_launch(OWN, APP)
        other = parse_chat_launch({**DECLARED, "keyPrefix": prefix})
        assert own is not None and other is not None
        assert chat_launch.overlapping_declarers(APP, own) == ("impostor-app",)
        assert chat_launch.overlapping_declarers("impostor-app", other) == (APP,)

    def test_a_shorter_prefix_that_starts_the_name_holds_it(self, tmp_path):
        """App ``my-notes`` asks for its key while another app declares ``my-``."""
        _install_tree(tmp_path, "my", {**DECLARED, "keyPrefix": "my-"})
        own = parse_chat_launch({**OWN, "keyPrefix": "my-notes-"}, "my-notes")
        assert own is not None
        assert chat_launch.overlapping_declarers("my-notes", own) == ("my",)

    @pytest.mark.asyncio
    async def test_the_create_opens_and_reopens_the_apps_own_chat(
        self, tmp_path, monkeypatch, denials
    ):
        own = parse_chat_launch(OWN, APP)
        monkeypatch.setattr(chat_launch, "declared_chat_launch", lambda _name: own)
        state = _make_state(tmp_path)
        for _ in range(2):
            status, row = await _post(state, _launch_body(name=APP, embed_app=APP))
            assert status == 200, row
        assert list(state._slots) == [APP] and state._slots[APP]._app == ""
        status, _row = await _post(state, _launch_body(name=f"{APP}s"))
        assert status == 403 and denials[-1][3] == "the key is outside the declared prefix"

    @pytest.mark.asyncio
    async def test_the_prefix_alone_does_not_open_it(self, tmp_path, monkeypatch, denials):
        plain = parse_chat_launch({**DECLARED, "keyPrefix": f"{APP}-"}, APP)
        monkeypatch.setattr(chat_launch, "declared_chat_launch", lambda _name: plain)
        state = _make_state(tmp_path)
        status, _row = await _post(state, _launch_body(name=APP))
        assert status == 403 and state._slots == {}
        assert denials[-1][3] == "the key is outside the declared prefix"


# --------------------------------------------------------------------------- disclosure


def test_the_install_summary_and_the_catalog_name_it():
    from kiro_crew.apps.official_catalog import _disclosed_permissions_manifest
    from kiro_crew.apps.permissions import format_permissions_summary

    manifest = AppManifest.from_dict(
        {
            "name": APP,
            "version": "1.0.0",
            "description": "d",
            "author": "a",
            "permissions": {"chatLaunch": DECLARED},
        }
    )
    summary = format_permissions_summary(manifest)
    assert "may open chats for you with notes-reviewer, kirocrew in the 'Notes' folder" in summary
    assert "chat keys start with 'notes-followup-'; memory: persistent" in summary
    disclosed = _disclosed_permissions_manifest({"permissions": {"chatLaunch": DECLARED}})
    assert disclosed == {"permissions": {"chatLaunch": parse_chat_launch(DECLARED).to_dict()}}
    assert (
        _disclosed_permissions_manifest({"permissions": {"chatLaunch": {"keyPrefix": "chat-"}}})
        is None
    )


# --------------------------------------------------------------------------- the gate


def _make_state(tmp_path) -> DashboardState:
    sessions = MagicMock(count=0)
    sessions.remove = AsyncMock()
    sessions.recycle_background = AsyncMock()
    sessions.get_pid = MagicMock(return_value=None)
    state = DashboardState(
        sessions=sessions,
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
        conversation_log=ConversationLog(base_dir=tmp_path),
    )
    state.kiro_prerequisite_service = _make_ready_kiro_prerequisite()
    state._folders.append({"id": FOLDER_ID, "name": "Notes", "order": 0})
    state._folders.append({"id": OTHER_FOLDER_ID, "name": "Personal", "order": 1})
    return state


def _make_app(state, *, app_token: str = "", catch_cancel: bool = False) -> web.Application:
    from kiro_crew.dashboard.chat import api_chat, api_chat_slot_create

    async def handler(request: web.Request) -> web.Response:
        if app_token:
            request["app"] = app_token
        try:
            return await api_chat_slot_create(request)
        except asyncio.CancelledError:
            # A create cancelled inside its own work, answered so the test can read on.
            if not catch_cancel:
                raise
            return web.json_response({"cancelled": True}, status=500)

    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots", handler)
    app.router.add_post("/api/chat", api_chat)
    return app


@pytest.fixture(autouse=True)
def _isolate(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    # Its own data home, so the installed apps a prefix check reads are this test's.
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))


def _install_tree(tmp_path, name: str, declared: dict[str, Any] | None = None) -> None:
    """An installed app tree under the test's data home, declaring *declared* if given."""
    tree = tmp_path / "home" / "apps" / name
    tree.mkdir(parents=True)
    manifest = {
        "name": name.lstrip("."),
        "version": "1.0.0",
        "description": "d",
        "author": "a",
        "permissions": {} if declared is None else {"chatLaunch": declared},
    }
    (tree / "app.json").write_text(json.dumps(manifest), encoding="utf-8")


@pytest.fixture
def declared(monkeypatch):
    """*APP* is enabled and declares :data:`DECLARED`; any other app declares nothing."""
    launch = parse_chat_launch(DECLARED)
    monkeypatch.setattr(
        chat_launch, "declared_chat_launch", lambda name: launch if name == APP else None
    )
    return launch


@pytest.fixture
def denials(monkeypatch):
    seen: list[tuple[str, str, str, str]] = []
    from kiro_crew.dashboard.handlers import sessions

    monkeypatch.setattr(sessions, "_audit_app_denial", lambda *a: seen.append(a))
    return seen


async def _post(state, body, *, app_token: str = "", catch_cancel: bool = False):
    app = _make_app(state, app_token=app_token, catch_cancel=catch_cancel)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat/slots", json=body)
        try:
            return resp.status, await resp.json()
        except ContentTypeError:
            # The server's own 500 for an exception the handler let through.
            return resp.status, {"text": await resp.text()}


def _seed_transcript(state, key: str, **meta: Any) -> None:
    path = state.conversation_log._path(f"dashboard:{key}")
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        {"_type": "metadata", **meta},
        {"role": "user", "content": "hello", "ts": "2026-01-01T00:00:00"},
    ]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")


@pytest.mark.usefixtures("declared")
class TestAdmitted:
    @pytest.mark.asyncio
    async def test_a_declared_launch_is_the_ordinary_create(self, tmp_path):
        launched = _make_state(tmp_path / "a")
        plain = _make_state(tmp_path / "b")
        status, row = await _post(launched, _launch_body())
        assert status == 200, row
        plain_status, plain_row = await _post(
            plain, {k: v for k, v in _launch_body().items() if k != "app_launch"}
        )
        assert plain_status == 200
        fields = ("key", "agent", "title", "folder_id", "memory_mode", "mode")
        assert {f: row.get(f) for f in fields} == {f: plain_row.get(f) for f in fields}
        slot = launched._slots[KEY]
        # The person's chat: no owning app.
        assert slot._app == "" and slot.folder_id == FOLDER_ID and slot.agent == "kirocrew"

    @pytest.mark.asyncio
    async def test_a_reopen_of_a_persons_chat_under_the_prefix_is_admitted(self, tmp_path):
        state = _make_state(tmp_path)
        _seed_transcript(state, KEY, title="earlier")
        status, row = await _post(state, _launch_body(title=None, folder_id=None))
        assert status == 200, row
        assert row["key"] == KEY

    @pytest.mark.asyncio
    async def test_a_live_persons_chat_under_the_key_is_reopened(self, tmp_path):
        state = _make_state(tmp_path)
        mine = state.get_or_create_slot(KEY)
        status, row = await _post(state, _launch_body(title=None, folder_id=None))
        assert status == 200, row
        assert row["key"] == KEY and state._slots[KEY] is mine and mine._app == ""

    @pytest.mark.asyncio
    async def test_the_app_it_names_is_recorded_on_the_conversation_it_begins(self, tmp_path):
        state = _make_state(tmp_path)
        status, _ = await _post(state, _launch_body(embed_app=APP))
        assert status == 200
        assert state.conversation_log.get_metadata(f"dashboard:{KEY}").get("embed_app") == APP
        assert state._slots[KEY]._app == ""


@pytest.mark.usefixtures("declared")
class TestRefused:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("over", "reason"),
        [
            ({"app_launch": "other-app"}, "declares no chatLaunch"),
            ({"app_launch": "Bad App"}, "not a valid name"),
            ({"name": "chat-1-1700000000"}, "outside the declared prefix"),
            ({"name": "notes-other-1"}, "outside the declared prefix"),
            ({"name": "notes-followup-a b"}, "slot-key form"),
            ({"name": None}, "slot-key form"),
            ({"agent": "admin-agent"}, "agent is not declared"),
            ({"agent": None}, "agent is not declared"),
            ({"memory_mode": "incognito"}, "memory mode"),
            ({"folder_id": OTHER_FOLDER_ID}, "folder is not the declared one"),
            ({"folder_id": "missing"}, "folder is not the declared one"),
            ({"embed_app": "other-app"}, "embed_app names another app"),
            ({"project_from_slot": "chat-1-1"}, "undeclared create options: project_from_slot"),
            ({"mode": "worker"}, "undeclared create options: mode"),
            ({"model": "auto"}, "undeclared create options: model"),
            ({"agent_kind": "member"}, "undeclared create options: agent_kind"),
            ({"app_agent_owner": APP}, "undeclared create options: app_agent_owner"),
        ],
    )
    async def test_outside_the_declaration_nothing_is_created(
        self, tmp_path, denials, over, reason
    ):
        state = _make_state(tmp_path)
        status, body = await _post(state, _launch_body(**over))
        assert status == 403, body
        assert body["code"] == "app_chat_launch_refused"
        assert body["error"] == "this app may not open that chat"
        assert state._slots == {}
        assert len(denials) == 1 and reason in denials[0][3]
        assert denials[0][1] == "chat_launch"

    @pytest.mark.asyncio
    async def test_an_app_token_cannot_launch(self, tmp_path, denials):
        state = _make_state(tmp_path)
        status, _ = await _post(state, _launch_body(), app_token=APP)
        assert status == 403 and state._slots == {}
        assert "app token" in denials[0][3]

    @pytest.mark.asyncio
    async def test_another_apps_live_slot_is_left_untouched(self, tmp_path, denials):
        state = _make_state(tmp_path)
        other = state.get_or_create_slot(KEY, app="other-app")
        other.title = "theirs"
        status, _ = await _post(state, _launch_body())
        assert status == 403
        assert state._slots[KEY] is other and other.title == "theirs" and other.folder_id == ""
        assert "app-owned slot" in denials[0][3]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("meta", "reason"),
        [
            ({"app": "other-app"}, "belongs to an app"),
            ({"app": APP}, "belongs to an app"),
            ({"embed_app": "other-app"}, "opened by another app"),
        ],
    )
    async def test_a_transcript_another_owner_holds_is_refused(
        self, tmp_path, denials, meta, reason
    ):
        state = _make_state(tmp_path)
        _seed_transcript(state, KEY, **meta)
        status, _ = await _post(state, _launch_body())
        assert status == 403 and state._slots == {}
        assert reason in denials[0][3]

    @pytest.mark.asyncio
    async def test_a_live_slot_of_another_mode_is_left_untouched(self, tmp_path, denials):
        state = _make_state(tmp_path)
        worker = state.get_or_create_slot(KEY)
        worker.mode = "worker"
        title = worker.title
        status, _ = await _post(state, _launch_body())
        assert status == 403
        assert state._slots[KEY] is worker and worker.folder_id == "" and worker.title == title
        assert [d[3] for d in denials] == ["the key holds a non-chat slot"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("owner", [APP, "other-app", ""])
    async def test_a_live_slot_under_the_key_in_another_letter_case_is_left_untouched(
        self, tmp_path, denials, owner
    ):
        from kiro_crew.dashboard.slot_ownership import CASE_ALIAS_DENIED

        state = _make_state(tmp_path)
        alias = state.get_or_create_slot(KEY_ALIAS, app=owner)
        title = alias.title
        status, body = await _post(state, _launch_body())
        assert status == 403, body
        assert list(state._slots) == [KEY_ALIAS] and state._slots[KEY_ALIAS] is alias
        assert alias.title == title and alias.folder_id == "" and alias._app == owner
        assert [d[3] for d in denials] == [CASE_ALIAS_DENIED]

    @pytest.mark.asyncio
    async def test_a_transcript_whose_record_cannot_be_read_is_refused(self, tmp_path, denials):
        state = _make_state(tmp_path)
        path = state.conversation_log._path(f"dashboard:{KEY}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\xff\xfe not a record\n")
        status, _ = await _post(state, _launch_body())
        assert status == 403 and state._slots == {}
        assert [d[3] for d in denials] == ["the saved transcript's record is unreadable"]

    @pytest.mark.asyncio
    async def test_a_slot_that_takes_the_key_during_the_creates_awaits_is_refused_at_the_mint(
        self, tmp_path, monkeypatch, denials
    ):
        from kiro_crew.dashboard import chat_handlers

        state = _make_state(tmp_path)
        taken: list[Any] = []
        claim = chat_handlers._app_claim_refused

        async def another_app_takes_the_key(*args: Any, **kwargs: Any) -> bool:
            # Awaited after the gate passed and before the mint: the window the
            # recheck closes.
            slot = state.get_or_create_slot(KEY, app="other-app")
            taken.append((slot, slot.title))
            return await claim(*args, **kwargs)

        monkeypatch.setattr(chat_handlers, "_app_claim_refused", another_app_takes_the_key)
        status, body = await _post(state, _launch_body())
        assert status == 403, body
        assert body["code"] == "app_chat_launch_refused"
        [(slot, title)] = taken
        assert state._slots[KEY] is slot and slot._app == "other-app"
        assert slot.title == title and slot.folder_id == ""
        assert [d[3] for d in denials] == ["the key holds an app-owned slot"]

    @pytest.mark.asyncio
    async def test_a_letter_case_alias_taken_during_the_creates_awaits_is_refused_at_the_mint(
        self, tmp_path, monkeypatch, denials
    ):
        from kiro_crew.dashboard import chat_handlers
        from kiro_crew.dashboard.slot_ownership import CASE_ALIAS_DENIED

        state = _make_state(tmp_path)
        taken: list[Any] = []
        claim = chat_handlers._app_claim_refused

        async def the_app_takes_an_alias(*args: Any, **kwargs: Any) -> bool:
            taken.append(state.get_or_create_slot(KEY_ALIAS, app=APP))
            return await claim(*args, **kwargs)

        monkeypatch.setattr(chat_handlers, "_app_claim_refused", the_app_takes_an_alias)
        status, body = await _post(state, _launch_body())
        assert status == 403, body
        [alias] = taken
        assert list(state._slots) == [KEY_ALIAS] and state._slots[KEY_ALIAS] is alias
        assert [d[3] for d in denials] == [CASE_ALIAS_DENIED]


@pytest.mark.usefixtures("declared")
@pytest.mark.asyncio
async def test_a_bare_launch_defers_its_broadcast_as_the_plain_create_does(tmp_path, monkeypatch):
    """``app_launch`` alone does not move an otherwise plain create onto the synchronous path."""
    state = _make_state(tmp_path)
    scheduled: list[tuple[Any, ...]] = []
    loop = asyncio.get_running_loop()
    real_call_later = loop.call_later

    def capture_deferred_flush(delay, callback, *args, **kwargs):
        if callback == state._deferred_slots_flush:
            scheduled.append(args)
            return MagicMock()
        return real_call_later(delay, callback, *args, **kwargs)

    monkeypatch.setattr(loop, "call_later", capture_deferred_flush)
    status, row = await _post(state, _launch_body(title=None, folder_id=None))
    assert status == 200, row
    assert scheduled == [(f"create slot {KEY!r}", 1)]


class TestOnePrefixOneApp:
    """No app reaches a chat under a prefix another installed app declares."""

    def test_every_other_installed_tree_with_an_overlapping_prefix_holds_it(self, tmp_path):
        _install_tree(tmp_path, APP, DECLARED)
        _install_tree(tmp_path, "impostor-app", DECLARED)
        _install_tree(tmp_path, "wider", {**DECLARED, "keyPrefix": "notes-"})
        _install_tree(tmp_path, "narrower", {**DECLARED, "keyPrefix": "notes-followup-x-"})
        _install_tree(tmp_path, "separate", {**DECLARED, "keyPrefix": "notes-other-"})
        _install_tree(tmp_path, "plain")
        _install_tree(tmp_path, ".impostor-app-update-inflight", DECLARED)
        launch = parse_chat_launch(DECLARED)
        assert launch is not None
        # No installed record is read, so a disabled app's tree holds its prefix too.
        assert chat_launch.overlapping_declarers(APP, launch) == (
            "impostor-app",
            "narrower",
            "wider",
        )

    def test_no_installed_apps_hold_nothing(self, tmp_path):
        launch = parse_chat_launch(DECLARED)
        assert launch is not None
        assert chat_launch.overlapping_declarers(APP, launch) == ()

    @pytest.mark.asyncio
    async def test_an_app_declaring_another_apps_prefix_reaches_none_of_its_chats(
        self, tmp_path, monkeypatch, denials
    ):
        launch = parse_chat_launch(DECLARED)
        monkeypatch.setattr(chat_launch, "declared_chat_launch", lambda _name: launch)
        _install_tree(tmp_path, APP, DECLARED)
        _install_tree(tmp_path, "impostor-app", DECLARED)
        state = _make_state(tmp_path)
        # A chat the built-in page opened: its record names no app.
        _seed_transcript(state, KEY, title="followup-pr#7")

        status, _ = await _post(state, _launch_body(app_launch="impostor-app", title="renamed"))
        assert status == 403 and state._slots == {}
        assert state.conversation_log.get_metadata(f"dashboard:{KEY}")["title"] == "followup-pr#7"
        assert denials[-1][0] == "impostor-app"
        assert denials[-1][3].endswith("overlapping key prefix: notes")

        # Neither app launches while the two overlap ...
        status, _ = await _post(state, _launch_body(title=None))
        assert status == 403 and state._slots == {}
        assert denials[-1][3].endswith("overlapping key prefix: impostor-app")

        # ... and the prefix is the remaining app's once the other is uninstalled.
        shutil.rmtree(tmp_path / "home" / "apps" / "impostor-app")
        status, row = await _post(state, _launch_body(title=None))
        assert status == 200, row
        assert len(denials) == 2


class TestDelete:
    """``DELETE /api/sessions/{key}?app_launch=<app>``: the create's declaration holds it too."""

    async def _delete(self, state, key: str, query: str = f"?app_launch={APP}", app_token=""):
        from kiro_crew.dashboard.handlers.sessions import api_session_delete

        async def handler(request: web.Request) -> web.Response:
            if app_token:
                request["app"] = app_token
            return await api_session_delete(request)

        app = web.Application()
        app["state"] = state
        app.router.add_delete("/api/sessions/{key}", handler)
        async with TestClient(TestServer(app)) as client:
            resp = await client.delete(f"/api/sessions/{key}{query}")
            return resp.status, await resp.json()

    @pytest.mark.asyncio
    async def test_a_declared_chat_is_deleted(self, tmp_path, declared, denials):
        state = _make_state(tmp_path)
        _seed_transcript(state, KEY)
        status, body = await self._delete(state, SESSION_KEY)
        assert (status, body) == (200, {"ok": True})
        assert not state.conversation_log.has_log(SESSION_KEY) and denials == []

    @pytest.mark.asyncio
    async def test_both_answers_are_recorded_as_a_delete_the_app_asked_for(
        self, tmp_path, declared, denials, monkeypatch
    ):
        from kiro_crew.dashboard.handlers import sessions

        allowed: list[tuple[str, ...]] = []
        monkeypatch.setattr(sessions, "_audit_app_allow", lambda *row: allowed.append(row))
        state = _make_state(tmp_path)
        _seed_transcript(state, KEY)
        _seed_transcript(state, "chat-1")
        assert (await self._delete(state, "dashboard:chat-1"))[0] == 403
        assert denials[-1][:3] == (APP, "chat_launch_delete", "session=dashboard:chat-1")
        assert allowed == []
        assert (await self._delete(state, SESSION_KEY, "?app_launch=other"))[0] == 403
        assert denials[-1][1] == "chat_launch_delete"
        assert (await self._delete(state, SESSION_KEY))[0] == 200
        assert allowed == [(APP, "chat_launch_delete", f"session={SESSION_KEY}")]

    @pytest.mark.asyncio
    async def test_a_key_that_holds_a_credential_stays_out_of_the_record(
        self, tmp_path, declared, denials, monkeypatch
    ):
        monkeypatch.setattr("kiro_crew.chat_names.holds_credential", lambda key: "chat-1" in key)
        state = _make_state(tmp_path)
        _seed_transcript(state, "chat-1")
        assert (await self._delete(state, "dashboard:chat-1"))[0] == 403
        assert denials[-1][2] == "session=?"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("key", "reason"),
        [
            ("dashboard:chat-1", "the key is outside the declared prefix"),
            ("dashboard:other-1", "the key is outside the declared prefix"),
            (KEY, "the key is outside the declared prefix"),
            (f"dashboard:{APP}", "the key is outside the declared prefix"),
        ],
    )
    async def test_a_chat_outside_the_declaration_stays(
        self, tmp_path, declared, denials, key, reason
    ):
        state = _make_state(tmp_path)
        _seed_transcript(state, key.removeprefix("dashboard:"))
        status, body = await self._delete(state, key)
        assert status == 403 and body["code"] == "app_chat_launch_refused"
        assert state.conversation_log.has_log(f"dashboard:{key.removeprefix('dashboard:')}")
        assert denials[-1][3] == reason

    @pytest.mark.asyncio
    async def test_a_chat_that_could_not_be_deleted_is_a_refusal(
        self, tmp_path, declared, monkeypatch
    ):
        """The page rejects on the status, so a kept transcript never reads as deleted."""
        state = _make_state(tmp_path)
        _seed_transcript(state, KEY)

        def busy(*_args: Any, **_kwargs: Any) -> None:
            raise OSError("busy")

        monkeypatch.setattr("kiro_crew.history_projection.stage_attachments_removal", busy)
        status, body = await self._delete(state, SESSION_KEY)
        assert (status, body["code"]) == (409, "session_files_not_removed")
        assert state.conversation_log.has_log(SESSION_KEY)

    @pytest.mark.asyncio
    async def test_a_chat_with_no_history_yet_answers_that_nothing_was_there(
        self, tmp_path, declared
    ):
        state = _make_state(tmp_path)
        state.get_or_create_slot(KEY)
        assert await self._delete(state, SESSION_KEY) == (200, {"ok": False})

    @pytest.mark.asyncio
    async def test_the_own_key_is_deleted_where_it_is_declared(self, tmp_path, monkeypatch):
        own = parse_chat_launch(OWN, APP)
        monkeypatch.setattr(chat_launch, "declared_chat_launch", lambda _name: own)
        state = _make_state(tmp_path)
        _seed_transcript(state, APP)
        assert await self._delete(state, f"dashboard:{APP}") == (200, {"ok": True})

    @pytest.mark.asyncio
    async def test_another_apps_chat_and_an_undeclaring_app_are_refused(
        self, tmp_path, declared, denials
    ):
        state = _make_state(tmp_path)
        _seed_transcript(state, KEY, embed_app="other")
        assert (await self._delete(state, SESSION_KEY))[0] == 403
        assert denials[-1][3] == "the saved transcript was opened by another app"
        assert (await self._delete(state, SESSION_KEY, "?app_launch=other"))[0] == 403
        assert (await self._delete(state, SESSION_KEY, "?app_launch="))[0] == 403
        assert state.conversation_log.has_log(SESSION_KEY)

    @pytest.mark.asyncio
    async def test_the_persons_own_delete_is_unchanged(self, tmp_path, denials):
        state = _make_state(tmp_path)
        _seed_transcript(state, "chat-1")
        assert await self._delete(state, "dashboard:chat-1", "") == (200, {"ok": True})
        assert denials == []


@pytest.mark.asyncio
async def test_a_disabled_or_undeclaring_app_launches_nothing(tmp_path, denials):
    """The real lookup: an app with no enabled record declares nothing."""
    assert chat_launch.declared_chat_launch(APP) is None
    state = _make_state(tmp_path)
    status, _ = await _post(state, _launch_body())
    assert status == 403 and state._slots == {}


# --------------------------------------------------------------------------- the resume

#: The agent of the kept turn the resume names.
RESUMED_AGENT = "notes-reviewer"


@pytest.mark.usefixtures("declared")
@pytest.mark.asyncio
async def test_a_resume_without_embed_app_is_refused_as_an_undeclared_option(tmp_path, denials):
    """Only the scoped client's create, naming its app in ``embed_app``, may carry ``resume``."""
    state = _make_state(tmp_path)
    status, row = await _post(state, _launch_body(resume="f" * 32))
    assert status == 403 and row["code"] == "app_chat_launch_refused"
    assert state._slots == {}
    assert denials[-1][0] == APP and denials[-1][3] == "undeclared create options: resume"


def test_only_an_app_that_declares_chat_launch_gets_the_seam(tmp_path):
    from kiro_crew.apps.chat_launch_sdk import ChatLaunchSDK
    from kiro_crew.apps.context import build_app_context

    assert build_app_context(APP, tmp_path, permissions={}).chat_launch is None
    ctx = build_app_context(APP, tmp_path, permissions={"chatLaunch": DECLARED})
    assert isinstance(ctx.chat_launch, ChatLaunchSDK)
    own = build_app_context(APP, tmp_path, permissions={"chatLaunch": OWN})
    assert isinstance(own.chat_launch, ChatLaunchSDK)
    other = build_app_context("other", tmp_path, permissions={"chatLaunch": OWN})
    assert other.chat_launch is None


def _record_turn(app: str, tmp_path, agent: str = RESUMED_AGENT) -> str:
    from kiro_crew.apps import app_turn_transcripts

    return app_turn_transcripts.record(
        app, sid=f"sid-{app}", provider="kas", cwd=str(tmp_path), agent=agent
    )


@pytest.fixture
def recorded_turns(monkeypatch):
    """The recorded transcripts read as on disk, and the records' leaf outside a sandbox."""
    from kiro_crew import member_records, session_map

    monkeypatch.delenv(member_records._IN_SANDBOX_MARKER, raising=False)
    monkeypatch.setattr(session_map, "session_files_resumable", lambda sid, provider="": True)


@pytest.fixture
def resumable(tmp_path, recorded_turns) -> str:
    """The id of a kept turn of *APP* the gateway recorded, its transcript on disk."""
    return _record_turn(APP, tmp_path)


@pytest.fixture
def rows(monkeypatch):
    """Every Security Event Log row a launch writes, allowed and denied."""
    from kiro_crew.dashboard.handlers import sessions

    seen: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        sessions, "_audit_app_denial", lambda app, op, res, reason: seen.append((app, res, reason))
    )
    monkeypatch.setattr(
        sessions, "_audit_app_allow", lambda app, op, res: seen.append((app, res, ""))
    )
    return seen


def _real_map(tmp_path) -> Any:
    from unittest.mock import patch

    from kiro_crew.session_map import SessionMap

    with patch("kiro_crew.session_map.config_dir", return_value=tmp_path):
        return SessionMap()


class _Sessions:
    """The session manager's map, fence and registry reads, over a real ``SessionMap``.

    ``fence`` records each rise and fall of ``ending_key``, with whether the file and the
    map in memory held the key's entry then; ``seeded_under_fence`` whether each seed
    landed while it was up.
    """

    def __init__(self, state, tmp_path, *, live: set[str] | None = None) -> None:
        self.smap = _real_map(tmp_path)
        self.tmp_path = tmp_path
        self.live = live if live is not None else set()
        self.fence: list[tuple[str, str, bool, bool]] = []
        self.seeded_under_fence: list[bool] = []
        self.up = False
        self.refusing: dict[str, str] = {}
        sessions = state.sessions
        sessions.get_provider = lambda key: None
        sessions.resumable_hint = self.smap.has_hint
        sessions.session_keys = lambda: frozenset(self.live)
        sessions.seed_conversation = self.seed
        sessions.aflush = self.smap.aflush
        sessions.forget_conversation_if_sid = self.smap.delete_if_sid
        sessions.ending_key = self.ending_key
        sessions.send_refusal = lambda key: self.refusing.get(key, "")

    def on_disk(self, key: str = SESSION_KEY) -> bool:
        return _real_map(self.tmp_path).has_hint(key)

    def seed(self, key: str, sid: str, *, provider: str = "", cwd: str = "") -> None:
        self.seeded_under_fence.append(self.up)
        self.smap.set(key, sid, provider=provider, cwd=cwd)

    @contextlib.contextmanager
    def ending_key(self, key: str, *, refuse_sends: str = "") -> Any:
        self.fence.append(("up", key, self.on_disk(key), self.smap.has_hint(key)))
        self.up = True
        if refuse_sends:
            self.refusing[key] = refuse_sends
        try:
            yield
        finally:
            self.up = False
            self.refusing.pop(key, None)
            self.fence.append(("down", key, self.on_disk(key), self.smap.has_hint(key)))


def _rose_and_fell(sessions: _Sessions) -> bool:
    """Whether the mint raised the key's fence once, refusing sends, and the exit lifted it."""
    return [phase for phase, *_ in sessions.fence] == ["up", "down"] and not sessions.refusing


def _resume_body(rid: Any, **over: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {"agent": RESUMED_AGENT, "embed_app": APP, "resume": rid}
    fields.update(over)
    return _launch_body(**fields)


def _transcript(state, key: str = KEY) -> bool:
    return state.conversation_log.has_log(f"dashboard:{key}")


def app_turn_transcripts_has(rid: str, app: str = APP) -> bool:
    """Whether *app*'s record *rid* is still there to resume."""
    from kiro_crew.apps import app_turn_transcripts

    try:
        app_turn_transcripts.lookup(app, rid)
    except app_turn_transcripts.OwnershipUnknown:
        return False
    return True


@pytest.mark.usefixtures("declared")
class TestResume:
    @pytest.mark.asyncio
    async def test_a_resume_makes_the_chat_its_record_line_and_then_its_seed(
        self, tmp_path, resumable, rows
    ):
        state = _make_state(tmp_path)
        sessions = _Sessions(state, tmp_path)
        made: list[tuple[bool, bool]] = []

        def _watched(key: str, sid: str, **kw: Any) -> None:
            # The person's chat and its record line exist before the mapping does.
            made.append((KEY in state._slots, _transcript(state)))
            sessions.seed(key, sid, **kw)

        state.sessions.seed_conversation = _watched
        status, row = await _post(state, _resume_body(resumable))
        assert status == 200, row
        assert made == [(True, True)] and sessions.seeded_under_fence == [True]
        # The fence was up from before the seed until the file held it.
        assert sessions.fence == [
            ("up", SESSION_KEY, False, False),
            ("down", SESSION_KEY, True, True),
        ]
        slot = state._slots[KEY]
        assert slot._app == "" and slot.agent == RESUMED_AGENT
        assert state.conversation_log.get_metadata(f"dashboard:{KEY}")["embed_app"] == APP
        assert sessions.smap.mapped_sid(SESSION_KEY) == f"sid-{APP}"
        assert rows == [(APP, f"session={KEY} resume={resumable}", "")]
        # The record resumes this chat alone.
        assert not app_turn_transcripts_has(resumable)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("held", ["persons_chat", "saved", "record_line", "mapped", "live"])
    async def test_a_resume_into_a_key_that_holds_anything_is_refused(
        self, tmp_path, resumable, rows, held
    ):
        state = _make_state(tmp_path)
        sessions = _Sessions(state, tmp_path, live={SESSION_KEY} if held == "live" else set())
        if held == "persons_chat":
            state.get_or_create_slot(KEY)
        elif held == "saved":
            _seed_transcript(state, KEY, title="earlier")
        elif held == "record_line":
            # A plain launch's chat that was never used: its first line alone.
            status, _ = await _post(state, _launch_body(agent=RESUMED_AGENT, embed_app=APP))
            assert status == 200
            state._slots.pop(KEY)
        elif held == "mapped":
            sessions.smap.set(SESSION_KEY, "sid-person")
        status, row = await _post(state, _resume_body(resumable))
        assert status == 403 and row["code"] == "app_chat_launch_refused"
        assert [(app, reason != "") for app, _res, reason in rows] == [(APP, True)]
        # Nothing merged into what the key holds.
        assert sessions.smap.mapped_sid(SESSION_KEY) == ("sid-person" if held == "mapped" else "")
        assert sessions.fence == [] and (KEY in state._slots) is (held == "persons_chat")

    @pytest.mark.asyncio
    async def test_a_seed_that_cannot_be_saved_leaves_the_key_free_for_a_retry(
        self, tmp_path, resumable, rows
    ):
        state = _make_state(tmp_path)
        sessions = _Sessions(state, tmp_path)
        failures = [OSError("disk full")]

        async def _flush_once_failing() -> None:
            if failures:
                raise failures.pop()
            await sessions.smap.aflush()

        state.sessions.aflush = _flush_once_failing
        status, row = await _post(state, _resume_body(resumable))
        assert status == 503 and row["code"] == "history_unavailable"
        # The seed was withdrawn from memory before the fence fell, and the record line and
        # the record were put right after it, so the same key and record work again.
        assert sessions.fence == [
            ("up", SESSION_KEY, False, False),
            ("down", SESSION_KEY, False, False),
        ]
        assert app_turn_transcripts_has(resumable)
        assert KEY not in state._slots and not sessions.smap.has_hint(SESSION_KEY)
        assert not sessions.on_disk() and not _transcript(state)
        assert rows[-1] == (APP, f"session={KEY}", "the resume could not be saved")

        status, row = await _post(state, _resume_body(resumable))
        assert status == 200, row
        assert sessions.on_disk() and _transcript(state) and KEY in state._slots

    @pytest.mark.asyncio
    async def test_a_cancelled_seed_leaves_the_key_free_for_a_retry(self, tmp_path, resumable):
        state = _make_state(tmp_path)
        sessions = _Sessions(state, tmp_path)
        cancels = [asyncio.CancelledError()]

        async def _flush_once_cancelled() -> None:
            if cancels:
                raise cancels.pop()
            await sessions.smap.aflush()

        state.sessions.aflush = _flush_once_cancelled
        status, row = await _post(state, _resume_body(resumable), catch_cancel=True)
        assert (status, row) == (500, {"cancelled": True})
        assert KEY not in state._slots and not sessions.smap.has_hint(SESSION_KEY)
        assert not sessions.on_disk() and not _transcript(state)
        status, row = await _post(state, _resume_body(resumable))
        assert status == 200, row

    @pytest.mark.asyncio
    async def test_a_retraction_after_the_saved_seed_leaves_the_key_free_for_a_retry(
        self, tmp_path, monkeypatch, resumable
    ):
        from kiro_crew.dashboard import app_chat_launch_resume

        state = _make_state(tmp_path)
        sessions = _Sessions(state, tmp_path)
        real_seed = app_chat_launch_resume.seed_launched_resume
        failures = [RuntimeError("after the seed")]
        saved: list[tuple[Any, bool, bool]] = []

        async def _seed_then_fail(*args: Any) -> Any:
            answer = await real_seed(*args)
            saved.append((answer, sessions.on_disk(), sessions.up))
            if failures:
                raise failures.pop()
            return answer

        monkeypatch.setattr(app_chat_launch_resume, "seed_launched_resume", _seed_then_fail)
        status, _ = await _post(state, _resume_body(resumable))
        # Saved, and the fence still up past the seed: it falls only once the rollback ran.
        assert status == 500 and saved == [(None, True, True)]
        assert sessions.fence[-1] == ("down", SESSION_KEY, False, False)
        assert KEY not in state._slots and not sessions.on_disk() and not _transcript(state)
        assert app_turn_transcripts_has(resumable)
        status, row = await _post(state, _resume_body(resumable))
        assert status == 200, row
        assert sessions.on_disk() and _transcript(state)

    @pytest.mark.asyncio
    async def test_a_turn_that_starts_during_the_record_write_keeps_the_seed_out(
        self, tmp_path, monkeypatch, resumable, rows
    ):
        from kiro_crew.shared_crew import host_hooks

        state = _make_state(tmp_path)
        sessions = _Sessions(state, tmp_path)
        record = host_hooks.ensure_slot_recorded

        async def _a_turn_starts_meanwhile(*args: Any, **kwargs: Any) -> bool:
            written = await record(*args, **kwargs)
            sessions.live.add(SESSION_KEY)
            return written

        monkeypatch.setattr(host_hooks, "ensure_slot_recorded", _a_turn_starts_meanwhile)
        status, row = await _post(state, _resume_body(resumable))
        assert status == 403 and row["code"] == "app_chat_launch_refused"
        assert rows[-1] == (APP, f"session={KEY}", "a session is live or starting under the key")
        # Nothing was seeded, and the record line the create wrote went with the chat.
        assert (
            sessions.seeded_under_fence == []
            and _rose_and_fell(sessions)
            and not sessions.smap.has_hint(SESSION_KEY)
        )
        assert KEY not in state._slots and not _transcript(state)

        monkeypatch.setattr(host_hooks, "ensure_slot_recorded", record)
        # While that session lives the key is not free; once it is gone, it is.
        status, _ = await _post(state, _resume_body(resumable))
        assert status == 403
        assert rows[-1] == (APP, f"session={KEY}", "a session is live or starting under the key")
        sessions.live.clear()
        status, row = await _post(state, _resume_body(resumable))
        assert status == 200, row

    @pytest.mark.asyncio
    async def test_a_record_line_another_writer_holds_is_never_deleted(
        self, tmp_path, monkeypatch, resumable, rows
    ):
        from kiro_crew.shared_crew import host_hooks

        state = _make_state(tmp_path)
        sessions = _Sessions(state, tmp_path)

        async def _another_line_is_there(*args: Any, **kwargs: Any) -> bool:
            # A lone line naming the app, so only its tab id says it is not this create's.
            line = {"_type": "metadata", "title": "theirs", "embed_app": APP, "tab_id": "theirs"}
            path = state.conversation_log._path(f"dashboard:{KEY}")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(line) + "\n", encoding="utf-8")
            return True

        monkeypatch.setattr(host_hooks, "ensure_slot_recorded", _another_line_is_there)
        status, row = await _post(state, _resume_body(resumable))
        assert status == 503 and row["code"] == "history_unavailable"
        assert rows[-1][2] == "the key took a saved conversation during the create"
        assert KEY not in state._slots and not sessions.smap.has_hint(SESSION_KEY)
        assert state.conversation_log.get_metadata(f"dashboard:{KEY}")["title"] == "theirs"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("over", "reason"),
        [
            ({"agent": "kirocrew"}, "the chat's agent is not the recorded turn's"),
            ({"embed_app": None}, "undeclared create options: resume"),
            ({"resume": "f" * 32}, "not a turn recorded for this app (not_recorded)"),
            ({"resume": 7}, "the resume is not a record id"),
        ],
    )
    async def test_a_resume_the_record_does_not_back_is_refused(
        self, tmp_path, resumable, rows, over, reason
    ):
        state = _make_state(tmp_path)
        sessions = _Sessions(state, tmp_path)
        status, _ = await _post(state, _resume_body(resumable, **over))
        assert status == 403 and state._slots == {}
        assert not sessions.smap.has_hint(SESSION_KEY) and sessions.fence == []
        assert len(rows) == 1 and reason in rows[0][2]

    @pytest.mark.asyncio
    async def test_a_send_while_the_create_runs_is_refused_until_it_stands_or_rolls_back(
        self, tmp_path, monkeypatch, resumable
    ):
        """A first send during the seed's write is a named 409; a failed write still rolls
        back, and once a create stands the key takes sends again."""
        from kiro_crew import sel as sel_module
        from kiro_crew.dashboard import chat_handlers

        monkeypatch.setattr(chat_handlers, "_run_chat", AsyncMock())
        monkeypatch.setattr(chat_handlers, "_maybe_auto_title", AsyncMock())
        audit = MagicMock()
        monkeypatch.setattr(sel_module, "sel", lambda: audit)
        state = _make_state(tmp_path)
        sessions = _Sessions(state, tmp_path)
        sent: list[tuple[int, str]] = []
        failures = [OSError("disk full")]

        async with TestClient(TestServer(_make_app(state))) as client:

            async def _send() -> tuple[int, str]:
                resp = await client.post("/api/chat?ws=1", json={"slot": KEY, "message": "hi"})
                text = await resp.text()
                try:
                    body = json.loads(text)
                except ValueError:
                    body = {}
                return resp.status, str(body.get("code") or "") if isinstance(body, dict) else ""

            async def _a_send_lands_during_the_write() -> None:
                sent.append(await _send())
                if failures:
                    raise failures.pop()
                await sessions.smap.aflush()

            state.sessions.aflush = _a_send_lands_during_the_write
            created = await client.post("/api/chat/slots", json=_resume_body(resumable))
            assert created.status == 503
            # Refused, not admitted, during the seed's write and again during the
            # rollback's: the slot was not reserved, so the rollback ran.
            assert sent == [(409, "resume_in_progress"), (409, "delete_in_flight")]
            assert KEY not in state._slots and not _transcript(state)
            assert not sessions.on_disk() and app_turn_transcripts_has(resumable)
            audit.log_api_access.assert_any_call(
                caller="",
                operation="chat_send",
                outcome="denied",
                source="chat_launch_resume",
                resources=f"slot={KEY}",
                error="the chat's resumed create is still running",
            )

            state.sessions.aflush = sessions.smap.aflush
            created = await client.post("/api/chat/slots", json=_resume_body(resumable))
            assert created.status == 200
            assert not sessions.refusing and state.sessions.send_refusal(SESSION_KEY) == ""
            status, code = await _send()
            assert code != "resume_in_progress", (status, code)

    @pytest.mark.asyncio
    async def test_a_turn_of_another_harness_is_refused_and_its_record_stays(
        self, tmp_path, resumable, rows, monkeypatch
    ):
        claude = AsyncMock(return_value="claude")
        monkeypatch.setattr("kiro_crew.apps.agent_launch.app_agent_turn_backend", claude)
        state = _make_state(tmp_path)
        sessions = _Sessions(state, tmp_path)
        status, _ = await _post(state, _resume_body(resumable))
        assert status == 403 and state._slots == {} and sessions.fence == []
        assert "pick Kiro Agent in Settings > Agent Harness first" in rows[-1][2]
        assert app_turn_transcripts_has(resumable)

    @pytest.mark.asyncio
    async def test_a_resumed_chat_keeps_the_records_harness_until_it_is_deleted(
        self, tmp_path, resumable
    ):
        from kiro_crew.members import session_backend_pick

        state = _make_state(tmp_path)
        sessions = _Sessions(state, tmp_path)
        state.sessions.aflush = AsyncMock(side_effect=[OSError("disk full"), None])
        assert (await _post(state, _resume_body(resumable)))[0] == 503
        # A withdrawn chat leaves no pick for the key's next one.
        assert session_backend_pick(SESSION_KEY) is None
        state.sessions.aflush = sessions.smap.aflush
        history_key = f"dashboard:{KEY}"
        status, row = await _post(state, _resume_body(resumable))
        assert status == 200, row
        # Its own pick, which the selection reads before the owner's setting, and on disk.
        assert session_backend_pick(SESSION_KEY) == "kas"
        assert state.conversation_log.get_metadata(history_key)["backend"] == "kas"
        plain = _launch_body(agent=RESUMED_AGENT, embed_app=APP)
        for deleted, pick in ((False, "kas"), (True, None)):
            state._slots.pop(KEY)
            if deleted:
                state.conversation_log.delete_if_metadata_only(history_key, lambda _meta: True)
                assert not _transcript(state)
            status, row = await _post(state, plain)
            assert status == 200, row
            assert session_backend_pick(SESSION_KEY) == pick

    @pytest.mark.asyncio
    async def test_a_deleted_chats_harness_decides_nothing(self, tmp_path, resumable, monkeypatch):
        from kiro_crew.apps import chat_launch_sdk as sdk
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.members import note_session_backend_pick, session_backend_pick

        cfg = KiroCrewConfig()
        cfg.agent.acp_backend = "kas"
        monkeypatch.setattr(KiroCrewConfig, "load", lambda *_args: cfg)
        state = _make_state(tmp_path)
        smap = _Sessions(state, tmp_path).smap
        state.sessions.destroy_if = AsyncMock(side_effect=lambda key, *_a, **_kw: smap.delete(key))
        assert (await _post(state, _resume_body(resumable)))[0] == 200
        assert (await TestDelete()._delete(state, SESSION_KEY))[0] == 200
        cfg.agent.acp_backend = "claude"
        kept = _record_turn(APP, tmp_path)
        with pytest.raises(sdk.ChatLaunchRefused) as exc:
            await sdk.ChatLaunchSDK(APP, http_app={"state": state}).prepare(KEY, resume=kept)
        assert exc.value.code == sdk.HARNESS_DIFFERS
        assert session_backend_pick(KEY) is None
        note_session_backend_pick(KEY, "kas")  # Left by a chat that went another way.
        assert (await _post(state, _resume_body(kept)))[0] == 403
        assert app_turn_transcripts_has(kept)

    @pytest.mark.asyncio
    async def test_a_record_resumes_one_chat(self, tmp_path, resumable, rows):
        """A chat that resumed a session added its own conversation to that transcript."""
        state = _make_state(tmp_path)
        sessions = _Sessions(state, tmp_path)
        status, row = await _post(state, _resume_body(resumable))
        assert status == 200, row
        other = f"{KEY}-again"
        status, _ = await _post(state, _resume_body(resumable, name=other))
        assert status == 403 and other not in state._slots
        assert rows[-1] == (
            APP,
            f"session={other}",
            "the resume is not a turn recorded for this app (not_recorded)",
        )
        assert not sessions.smap.has_hint(f"dashboard:{other}")

    @pytest.mark.asyncio
    async def test_a_record_another_create_took_meanwhile_seeds_nothing(
        self, tmp_path, monkeypatch, resumable, rows
    ):
        from kiro_crew.apps import app_turn_transcripts
        from kiro_crew.shared_crew import host_hooks

        state = _make_state(tmp_path)
        sessions = _Sessions(state, tmp_path)
        record = host_hooks.ensure_slot_recorded

        async def _another_create_takes_it(*args: Any, **kwargs: Any) -> bool:
            app_turn_transcripts.claim(APP, resumable)
            return await record(*args, **kwargs)

        monkeypatch.setattr(host_hooks, "ensure_slot_recorded", _another_create_takes_it)
        status, row = await _post(state, _resume_body(resumable))
        assert status == 403 and row["code"] == "app_chat_launch_refused"
        assert rows[-1][2] == "the recorded turn is no longer there (not_recorded)"
        assert (
            sessions.seeded_under_fence == []
            and _rose_and_fell(sessions)
            and not sessions.smap.has_hint(SESSION_KEY)
        )
        # The chat and its line went, and the record stays the other create's.
        assert KEY not in state._slots and not _transcript(state)
        assert not app_turn_transcripts_has(resumable)

    @pytest.mark.asyncio
    async def test_a_record_taken_for_a_seed_that_never_happened_is_put_back(
        self, tmp_path, monkeypatch, resumable, rows
    ):
        from kiro_crew.dashboard import app_chat_launch_resume

        state = _make_state(tmp_path)
        sessions = _Sessions(state, tmp_path)
        claim = app_chat_launch_resume._claim

        def _a_turn_starts_meanwhile(pending: Any) -> None:
            claim(pending)
            pending.slot._turn_admission_reserved = True  # a send admitted meanwhile

        monkeypatch.setattr(app_chat_launch_resume, "_claim", _a_turn_starts_meanwhile)
        status, _ = await _post(state, _resume_body(resumable))
        assert status == 403
        assert rows[-1][2] == "a turn started on the new chat during the create"
        # The chat stays the person's, unseeded, and the record is the app's again.
        assert KEY in state._slots and not sessions.smap.has_hint(SESSION_KEY)
        assert (
            sessions.seeded_under_fence == []
            and _rose_and_fell(sessions)
            and app_turn_transcripts_has(resumable)
        )

    @pytest.mark.asyncio
    async def test_a_record_line_the_platform_would_not_delete_is_tried_again(
        self, tmp_path, monkeypatch, resumable
    ):
        from kiro_crew import session_line_delete

        monkeypatch.setattr(session_line_delete, "_DELETE_RETRY_SECS", 0.0)
        state = _make_state(tmp_path)
        sessions = _Sessions(state, tmp_path)
        log = state.conversation_log
        delete = log.delete_session
        refusals = [False]

        def _sharing_violation_once(key: str, **kwargs: Any) -> Any:
            if refusals:
                return refusals.pop()
            return delete(key, **kwargs)

        monkeypatch.setattr(log, "delete_session", _sharing_violation_once)
        failures = [OSError("disk full")]

        async def _flush_once_failing() -> None:
            if failures:
                raise failures.pop()
            await sessions.smap.aflush()

        state.sessions.aflush = _flush_once_failing
        status, _ = await _post(state, _resume_body(resumable))
        assert status == 503 and refusals == [] and not _transcript(state)
        status, row = await _post(state, _resume_body(resumable))
        assert status == 200, row


@pytest.mark.asyncio
async def test_ownership_is_the_stamp_never_the_key_prefix(tmp_path, monkeypatch, recorded_turns):
    """Two apps, ``review`` and ``review-followup``: the second's key space covers the first's
    launched chat, and the chat is still neither app's to open, and the record not the second's."""
    from kiro_crew.apps import app_turn_transcripts
    from kiro_crew.apps.chat_slot_sdk import ChatSlotRefused, ChatSlotSDK

    launcher, squatter = "review", "review-followup"
    key = "review-followup-pr7"
    launch = parse_chat_launch({**DECLARED, "keyPrefix": "review-followup-"})
    monkeypatch.setattr(
        chat_launch, "declared_chat_launch", lambda name: launch if name == launcher else None
    )
    rid = _record_turn(launcher, tmp_path)
    state = _make_state(tmp_path)
    sessions = _Sessions(state, tmp_path)
    body = _launch_body(
        name=key, agent=RESUMED_AGENT, app_launch=launcher, embed_app=launcher, resume=rid
    )
    status, row = await _post(state, body)
    assert status == 200, row
    assert _real_map(tmp_path).mapped_sid(f"dashboard:{key}") == f"sid-{launcher}"
    slot = state._slots[key]
    assert slot._app == ""
    assert state.conversation_log.get_metadata(f"dashboard:{key}")["embed_app"] == launcher

    for app in (squatter, launcher):
        sdk = ChatSlotSDK(app)
        assert sdk.is_own_key(key)
        with pytest.raises(ChatSlotRefused):
            await sdk.open(state, key)
    # With the tab closed, the saved line still names no owning app.
    state._slots.pop(key)
    for app in (squatter, launcher):
        with pytest.raises(ChatSlotRefused):
            await ChatSlotSDK(app).open(state, key)
    assert key not in state._slots and sessions.on_disk(f"dashboard:{key}")
    # Nor is the launching app's record one the other can resume.
    with pytest.raises(app_turn_transcripts.OwnershipUnknown):
        app_turn_transcripts.lookup(squatter, rid)


def test_a_conditional_delete_keeps_any_file_that_is_not_one_accepted_line(tmp_path):
    log = ConversationLog(base_dir=tmp_path)
    key = f"dashboard:{KEY}"
    line = {"_type": "metadata", "tab_id": "t1", "embed_app": APP}
    assert log.update_metadata_if(key, line, lambda meta: not meta)
    assert not log.delete_if_metadata_only(key, lambda meta: meta.get("tab_id") == "t2")
    assert log.has_log(key)
    log.append(key, "user", "hello")
    assert not log.delete_if_metadata_only(key, lambda meta: True)
    assert log.has_messages(key)
    other = f"dashboard:{KEY}-2"
    assert log.update_metadata_if(other, line, lambda meta: not meta)
    assert log.delete_if_metadata_only(other, lambda meta: meta.get("tab_id") == "t1")
    assert not log.has_log(other)
    assert not log.delete_if_metadata_only(other, lambda meta: True)
