"""Bulk delete of folders that hold no live session.

``POST /api/chat/folders/cleanup`` lists (dry run) or deletes every folder whose
subtree holds no live session and no setting the person chose. These tests pin
which rows it takes, which it spares, and that only the person may call it.
The last class pins who may delete at all, on this route and on the single
``DELETE /api/chat/folders/{id}``: a dashboard session that is not the owner's
may not.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import store_unlistable

from kiro_crew.cron_service.store import _CRONS_FILE
from kiro_crew.dashboard.chat_folder_cleanup import api_chat_folders_cleanup, removable_folder_ids
from kiro_crew.dashboard.chat_folders import api_chat_folder_delete
from kiro_crew.dashboard.folder_repository import FolderRepository
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.history import ConversationLog
from kiro_crew.loop_lock import LoopBoundLock

OWNER = "U0OWNER"
#: The subject a channel allowlist link puts in its token: not the owner.
NON_OWNER = "U0NONOWNER"


def _f(fid: str, parent: str = "", order: int = 0, **extra: Any) -> dict[str, Any]:
    return {"id": fid, "name": fid, "parent_id": parent, "order": order, **extra}


def _tree() -> list[dict[str, Any]]:
    # work/            top level, person-made
    #   goal/          empty branch an agent left behind
    #     worker/
    #   busy/          one live session below
    #     lead/        <- live session filed here
    #   repo/          carries a project directory
    # Slack            channel folder
    # Travel           empty top-level folder
    return [
        _f("work", order=0),
        _f("goal", "work", 0),
        _f("worker", "goal", 0),
        _f("busy", "work", 1),
        _f("lead", "busy", 0),
        _f("repo", "work", 2, project_dir="/srv/repo"),
        _f("slack", order=1, channel="slack"),
        _f("travel", order=2),
    ]


def _slot(key: str, folder_id: str) -> _ChatSlot:
    slot = _ChatSlot(key)
    slot.folder_id = folder_id
    return slot


class TestRemovableFolderIds:
    def test_takes_empty_branches_below_the_top_level(self) -> None:
        ids = removable_folder_ids(_tree(), {"lead"}, include_top_level=False)
        assert ids == ["goal", "worker"]

    def test_top_level_is_opt_in(self) -> None:
        ids = removable_folder_ids(_tree(), {"lead"}, include_top_level=True)
        assert ids == ["goal", "worker", "travel"]

    def test_a_live_session_keeps_every_ancestor(self) -> None:
        ids = removable_folder_ids(_tree(), {"lead"}, include_top_level=True)
        assert "busy" not in ids and "lead" not in ids and "work" not in ids

    def test_once_the_live_session_is_gone_its_branch_goes_too(self) -> None:
        ids = removable_folder_ids(_tree(), set(), include_top_level=False)
        assert ids == ["goal", "worker", "busy", "lead"]

    @pytest.mark.parametrize(
        "field,value",
        [
            ("project_dir", "/srv/x"),
            ("default_agent", "kirocrew-worker"),
            ("steering_dirs", ["/srv/steer"]),
            ("tags", ["t1"]),
            ("color", "#3b82f6"),
            ("icon", "🧪"),
            ("pinned", True),
            ("skip_sessions_badge", True),
            ("channel", "discord"),
        ],
    )
    def test_a_configured_folder_is_kept_with_its_ancestors(self, field: str, value: Any) -> None:
        folders = [_f("top"), _f("mid", "top"), _f("leaf", "mid", **{field: value})]
        assert removable_folder_ids(folders, set(), include_top_level=True) == []

    def test_a_kept_child_does_not_hide_an_empty_sibling(self) -> None:
        folders = [_f("top"), _f("kept", "top", 0, tags=["t"]), _f("empty", "top", 1)]
        assert removable_folder_ids(folders, set(), include_top_level=True) == ["empty"]

    def test_a_malformed_stored_order_does_not_break_the_walk(self) -> None:
        # folders.json is loaded verbatim, so a hand edit can leave siblings
        # with orders that do not compare; the walk must still finish.
        rows = [
            _f("work"),
            {**_f("goal", "work"), "order": "2"},
            {**_f("worker", "work"), "order": None},
            {**_f("nan", "work"), "order": float("nan")},
            {**_f("flag", "work"), "order": True},
            _f("plain", "work", 1),
        ]
        assert sorted(removable_folder_ids(rows, set(), include_top_level=False)) == [
            "flag",
            "goal",
            "nan",
            "plain",
            "worker",
        ]

    def test_a_folder_a_channel_files_into_by_name_is_kept(self) -> None:
        # A channel adopts an existing folder by name without stamping it, so
        # the name its setting carries is what marks it; matched like the
        # channel lookup, ignoring case and surrounding space.
        ids = removable_folder_ids(
            _tree(), {"lead"}, include_top_level=True, kept_names=[" TRAVEL "]
        )
        assert ids == ["goal", "worker"]

    def test_a_duplicated_id_keeps_every_row_and_its_parent(self) -> None:
        # Deleting by id removes every row carrying it, so an empty row must
        # not take a configured twin (here filed under another parent) along.
        folders = [
            _f("top"),
            _f("a", "top"),
            _f("dup", "a"),
            _f("b", "top"),
            _f("dup", "b", project_dir="/srv/x"),
            _f("free", "top"),
        ]
        assert removable_folder_ids(folders, set(), include_top_level=False) == ["free"]

    def test_a_parent_cycle_keeps_the_rows_on_it(self) -> None:
        folders = [_f("a", "b"), _f("b", "a"), _f("c")]
        assert removable_folder_ids(folders, set(), include_top_level=True) == ["c"]


def _state(
    *slots: _ChatSlot,
    archived: list[dict[str, Any]] | None = None,
    job_folders: set[str] | None = None,
) -> DashboardState:
    state = MagicMock(spec=DashboardState)
    state.owner_id = OWNER
    state.crons = MagicMock()
    state.crons.chat_folder_ids_async = AsyncMock(return_value=set(job_folders or ()))
    state._folders = _tree()
    state._slots = {s.key: s for s in slots}
    state.push_slots_update = MagicMock()
    state.conversation_log = MagicMock()
    state.conversation_log.list_sessions_status.return_value = (archived or [], True)
    repo = FolderRepository(lambda: MagicMock())
    lock = LoopBoundLock()

    async def _mutate(fn: Any, on_committed: Any = None, prepare: Any = None) -> Any:
        return await repo.mutate(
            lambda: state._folders,
            lock,
            fn,
            lambda: MagicMock(name="folders.json"),
            lambda _path, _snapshot: None,
            on_committed,
            prepare,
        )

    async def _read(fn: Any) -> Any:
        return await repo.read(lambda: state._folders, lock, fn)

    state.mutate_folders = _mutate
    state.read_folders = _read
    state.folder_lock = lock
    return state


def _app(
    state: DashboardState, *, app_scope: str | None = "", member: str = "", user: str = OWNER
) -> web.Application:
    """The two delete routes behind a stand-in for token auth's claims.

    ``app_scope=""`` is a dashboard session (the owner's, or an allowlist
    link's); a name is an app; ``None`` leaves the claim absent, as token auth
    does for an internal caller acting as the person.
    """
    app = web.Application()
    app["state"] = state

    @web.middleware
    async def _scope(request: web.Request, handler: Any) -> Any:
        if app_scope is not None:
            request["app"] = app_scope
        request["user"] = user
        if member:
            request["member_chat_principal"] = member
        return await handler(request)

    app.middlewares.append(_scope)
    app.router.add_post("/api/chat/folders/cleanup", api_chat_folders_cleanup)
    app.router.add_delete("/api/chat/folders/{id}", api_chat_folder_delete)
    return app


def _ids(state: DashboardState) -> set[str]:
    return {f["id"] for f in state._folders}


class TestCleanupRoute:
    @pytest.mark.asyncio
    async def test_a_channel_configured_folder_is_not_offered(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        state = _state(_slot("chat-1-1", "lead"))
        under_lock: list[bool] = []

        def _names() -> set[str]:
            # The delete reads it inside the store lock, so a channel save that
            # adopts the folder cannot commit between this read and the delete.
            # (The dry run is a preview and reads it outside.)
            under_lock.append(state.folder_lock.locked())
            return {"travel"}

        monkeypatch.setattr("kiro_crew.dashboard.chat_folder_cleanup.channel_folder_names", _names)
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post(
                "/api/chat/folders/cleanup", json={"dry_run": True, "include_top_level": True}
            )
            body = await resp.json()
            assert body["ids"] == ["goal", "worker"]
            resp = await client.post(
                "/api/chat/folders/cleanup",
                json={"include_top_level": True, "ids": ["goal", "worker", "travel"]},
            )
            body = await resp.json()
        assert body["deleted"] == ["goal", "worker"]
        assert "travel" in _ids(state)
        assert under_lock == [False, True]

    @pytest.mark.asyncio
    async def test_a_folder_a_saved_job_files_into_is_kept(self) -> None:
        # The job keeps the folder's id; deleting it would land every later
        # run's tab unfiled, and recreating it by name would not help.
        state = _state(_slot("chat-1-1", "lead"), job_folders={"worker"})
        async with TestClient(TestServer(_app(state))) as client:
            dry = await (
                await client.post("/api/chat/folders/cleanup", json={"dry_run": True})
            ).json()
            real = await (
                await client.post("/api/chat/folders/cleanup", json={"ids": ["goal", "worker"]})
            ).json()
        assert dry["ids"] == []
        assert real["deleted"] == []
        assert {"goal", "worker"} <= _ids(state)

    @pytest.mark.asyncio
    async def test_the_default_folder_for_new_chats_is_kept(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # An empty folder picked in Settings as the default still receives every
        # later New chat; deleting it would leave them all unfiled.
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_folder_cleanup.default_session_folder_ids",
            lambda: {"worker"},
        )
        state = _state(_slot("chat-1-1", "lead"))
        async with TestClient(TestServer(_app(state))) as client:
            dry = await (
                await client.post("/api/chat/folders/cleanup", json={"dry_run": True})
            ).json()
            real = await (
                await client.post("/api/chat/folders/cleanup", json={"ids": ["goal", "worker"]})
            ).json()
        assert dry["ids"] == []
        assert real["deleted"] == []
        assert {"goal", "worker"} <= _ids(state)

    @pytest.mark.asyncio
    async def test_the_delete_reads_saved_jobs_under_the_folder_lock(self) -> None:
        # A job save that names a folder writes while holding the same lock, so
        # reading jobs under it means no save can land between read and delete.
        state = _state(_slot("chat-1-1", "lead"))
        held: list[bool] = []

        async def _jobs() -> set[str]:
            held.append(state.folder_lock.locked())
            return set()

        state.crons.chat_folder_ids_async = _jobs
        async with TestClient(TestServer(_app(state))) as client:
            await client.post("/api/chat/folders/cleanup", json={"dry_run": True})
            await client.post("/api/chat/folders/cleanup", json={"ids": ["goal", "worker"]})
        assert held == [False, True]

    @pytest.mark.asyncio
    async def test_unreadable_job_store_deletes_nothing(self) -> None:
        state = _state(_slot("chat-1-1", "lead"))
        state.crons.chat_folder_ids_async = AsyncMock(side_effect=RuntimeError("store busy"))
        before = _ids(state)
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post("/api/chat/folders/cleanup", json={"ids": ["goal", "worker"]})
            assert resp.status == 503
            assert (await resp.json())["code"] == "cron_unreadable"
        assert _ids(state) == before

    @pytest.mark.asyncio
    async def test_unreadable_channel_config_deletes_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _broken() -> set[str]:
            raise OSError("config.json unreadable")

        monkeypatch.setattr("kiro_crew.dashboard.chat_folder_cleanup.channel_folder_names", _broken)
        state = _state(_slot("chat-1-1", "lead"))
        before = _ids(state)
        async with TestClient(TestServer(_app(state))) as client:
            dry = await client.post("/api/chat/folders/cleanup", json={"dry_run": True})
            real = await client.post("/api/chat/folders/cleanup", json={"ids": ["goal", "worker"]})
            assert dry.status == 503
            assert real.status == 503
            assert (await real.json())["code"] == "config_unreadable"
        assert _ids(state) == before

    @pytest.mark.asyncio
    async def test_dry_run_lists_and_changes_nothing(self) -> None:
        state = _state(
            _slot("chat-1-1", "lead"),
            archived=[{"folder_id": "worker"}, {"folder_id": "worker"}, {"folder_id": "busy"}],
        )
        before = _ids(state)
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post("/api/chat/folders/cleanup", json={"dry_run": True})
            body = await resp.json()
        assert resp.status == 200
        assert body["ids"] == ["goal", "worker"]
        # Archived sessions are reported so the preview can say what loses its
        # folder; they do not keep the folder.
        assert body["archived"] == {"worker": 2}
        assert _ids(state) == before

    @pytest.mark.asyncio
    async def test_delete_removes_only_the_listed_rows(self) -> None:
        state = _state(_slot("chat-1-1", "lead"))
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post("/api/chat/folders/cleanup", json={"ids": ["goal", "worker"]})
            body = await resp.json()
        assert resp.status == 200
        assert body["deleted"] == ["goal", "worker"]
        assert _ids(state) == {"work", "busy", "lead", "repo", "slack", "travel"}
        state.push_slots_update.assert_called_once()

    @pytest.mark.asyncio
    async def test_delete_with_top_level(self) -> None:
        state = _state(_slot("chat-1-1", "lead"))
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post(
                "/api/chat/folders/cleanup",
                json={"include_top_level": True, "ids": ["goal", "worker", "travel"]},
            )
            body = await resp.json()
        assert body["deleted"] == ["goal", "worker", "travel"]

    @pytest.mark.asyncio
    async def test_a_session_filed_after_the_preview_keeps_its_folder(self) -> None:
        state = _state()
        async with TestClient(TestServer(_app(state))) as client:
            preview = await (
                await client.post("/api/chat/folders/cleanup", json={"dry_run": True})
            ).json()
            assert "worker" in preview["ids"]
            state._slots["chat-1-2"] = _slot("chat-1-2", "worker")
            body = await (
                await client.post("/api/chat/folders/cleanup", json={"ids": preview["ids"]})
            ).json()
        assert "worker" not in body["deleted"] and "goal" not in body["deleted"]
        assert {"goal", "worker"} <= _ids(state)

    @pytest.mark.asyncio
    async def test_a_folder_emptied_after_the_preview_is_not_deleted(self) -> None:
        # The preview showed goal/worker only; busy/lead empty out afterwards.
        state = _state(_slot("chat-1-1", "lead"))
        async with TestClient(TestServer(_app(state))) as client:
            preview = await (
                await client.post("/api/chat/folders/cleanup", json={"dry_run": True})
            ).json()
            assert preview["ids"] == ["goal", "worker"]
            del state._slots["chat-1-1"]
            body = await (
                await client.post("/api/chat/folders/cleanup", json={"ids": preview["ids"]})
            ).json()
        assert body["deleted"] == ["goal", "worker"]
        assert {"busy", "lead"} <= _ids(state)

    @pytest.mark.asyncio
    async def test_a_child_made_after_the_preview_keeps_its_parents(self) -> None:
        state = _state(_slot("chat-1-1", "lead"))
        async with TestClient(TestServer(_app(state))) as client:
            preview = await (
                await client.post("/api/chat/folders/cleanup", json={"dry_run": True})
            ).json()
            state._folders.append(_f("new", "worker"))
            body = await (
                await client.post("/api/chat/folders/cleanup", json={"ids": preview["ids"]})
            ).json()
        assert body["deleted"] == []
        assert {"goal", "worker", "new"} <= _ids(state)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [{}, {"ids": "goal"}, {"ids": [1]}])
    async def test_delete_without_previewed_ids_is_refused(self, payload: dict[str, Any]) -> None:
        state = _state()
        before = _ids(state)
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post("/api/chat/folders/cleanup", json=payload)
            body = await resp.json()
        assert resp.status == 400
        assert body["code"] == "invalid_ids"
        assert _ids(state) == before

    @pytest.mark.asyncio
    async def test_nothing_to_delete_writes_nothing(self) -> None:
        state = _state()
        state._folders = [_f("only")]
        async with TestClient(TestServer(_app(state))) as client:
            body = await (await client.post("/api/chat/folders/cleanup", json={"ids": []})).json()
        assert body["deleted"] == []
        state.push_slots_update.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_root_takes_its_whole_tree_once_its_sessions_close(self) -> None:
        # The folder menu's "Close sessions and delete": the picked top-level
        # folder and its configured child go too, nothing outside the tree is
        # offered, and the preview looks past the session about to be closed.
        state = _state(_slot("chat-1-1", "lead"))
        everything = ["work", "goal", "worker", "busy", "lead", "repo"]
        async with TestClient(TestServer(_app(state))) as client:
            dry = await (
                await client.post(
                    "/api/chat/folders/cleanup", json={"dry_run": True, "root": "work"}
                )
            ).json()
            assert dry["ids"] == everything
            # A nested root takes its own branch, never the folders above it.
            nested = await (
                await client.post(
                    "/api/chat/folders/cleanup", json={"dry_run": True, "root": "busy"}
                )
            ).json()
            assert nested["ids"] == ["busy", "lead"]
            # The close failed: the session is still live when the delete runs.
            kept = await (
                await client.post(
                    "/api/chat/folders/cleanup", json={"root": "work", "ids": everything}
                )
            ).json()
            assert kept["deleted"] == ["goal", "worker", "repo"]
            del state._slots["chat-1-1"]
            rest = await (
                await client.post(
                    "/api/chat/folders/cleanup", json={"root": "work", "ids": everything}
                )
            ).json()
        assert rest["deleted"] == ["work", "busy", "lead"]
        assert _ids(state) == {"slack", "travel"}

    @pytest.mark.asyncio
    async def test_a_root_still_keeps_a_folder_a_saved_job_files_into(self) -> None:
        state = _state(job_folders={"worker"})
        async with TestClient(TestServer(_app(state))) as client:
            dry = await (
                await client.post(
                    "/api/chat/folders/cleanup", json={"dry_run": True, "root": "work"}
                )
            ).json()
        assert dry["ids"] == ["busy", "lead", "repo"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("root", "jobs", "default", "reason"),
        [
            ("work", {"work"}, set(), "cron"),
            ("work", set(), {"work"}, "default"),
            ("slack", set(), set(), "channel"),
            ("work", {"worker"}, set(), "kept"),
            ("work", set(), set(), None),
        ],
        ids=["cron", "default", "channel", "inside", "deletable"],
    )
    async def test_a_root_preview_says_why_the_root_stays(
        self,
        monkeypatch: pytest.MonkeyPatch,
        root: str,
        jobs: set[str],
        default: set[str],
        reason: str | None,
    ) -> None:
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_folder_cleanup.default_session_folder_ids",
            lambda: default,
        )
        state = _state(job_folders=jobs)
        async with TestClient(TestServer(_app(state))) as client:
            dry = await (
                await client.post("/api/chat/folders/cleanup", json={"dry_run": True, "root": root})
            ).json()
        assert dry.get("root_kept") == reason
        assert (root in dry["ids"]) is (reason is None)

    @pytest.mark.asyncio
    async def test_a_malformed_root_is_refused(self) -> None:
        state = _state()
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post("/api/chat/folders/cleanup", json={"dry_run": True, "root": 5})
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_root"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("scope", [{"app_scope": "issue-radar"}, {"member": "member:abc"}])
    async def test_agents_are_refused(self, scope: dict[str, str]) -> None:
        state = _state()
        before = _ids(state)
        async with TestClient(TestServer(_app(state, **scope))) as client:
            resp = await client.post("/api/chat/folders/cleanup", json={})
            body = await resp.json()
        assert resp.status == 403
        assert body["code"] == "folder_delete_forbidden"
        assert _ids(state) == before


def _closer(
    state: DashboardState,
    refuse: frozenset[str] = frozenset(),
    workers: dict[str, list[str]] | None = None,
    failed_workers: dict[str, list[str]] | None = None,
) -> Any:
    """A stand-in for the person's ✕ close: pops the slot, or raises for *refuse*.

    *failed_workers* names, per key, the workers whose cascading close failed.
    """
    calls: list[str] = []

    async def _close(_state: Any, slot: Any, key: str, **_kw: Any) -> tuple[list[str], list[str]]:
        calls.append(key)
        if key in refuse:
            raise RuntimeError("history write running")
        state._slots.pop(key, None)
        return list((workers or {}).get(key, ())), list((failed_workers or {}).get(key, ()))

    _close.calls = calls  # type: ignore[attr-defined]
    return _close


class TestRootClosesItsSessions:
    """The server closes the tree's sessions itself: the panel sends their keys."""

    @pytest.mark.asyncio
    async def test_closes_the_previewed_sessions_then_deletes_the_tree(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A Bot's session is hidden from the sidebar but is still a live slot in
        # the tree; the server closes it like any other, so its folder goes too.
        state = _state(
            _slot("chat-1-1", "lead"), _slot("bot-worker", "worker"), _slot("other", "travel")
        )
        close = _closer(state, workers={"chat-1-1": ["w-1"]})
        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_as_person", close)
        everything = ["work", "goal", "worker", "busy", "lead", "repo"]
        async with TestClient(TestServer(_app(state))) as client:
            body = await (
                await client.post(
                    "/api/chat/folders/cleanup",
                    json={
                        "root": "work",
                        "ids": everything,
                        "close": ["chat-1-1", "bot-worker", "other"],
                    },
                )
            ).json()
        # "other" is outside the tree, so it is left open.
        assert close.calls == ["chat-1-1", "bot-worker"]
        assert body["closed"] == ["chat-1-1", "w-1", "bot-worker"]
        assert body["stayed_open"] == []
        assert body["deleted"] == everything
        assert "other" in state._slots

    @pytest.mark.asyncio
    async def test_a_session_that_stays_open_is_named_and_keeps_its_folders(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        state = _state(_slot("chat-1-1", "lead"), _slot("bot-worker", "worker"))
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_handlers.close_as_person",
            _closer(state, refuse=frozenset({"bot-worker"})),
        )
        everything = ["work", "goal", "worker", "busy", "lead", "repo"]
        async with TestClient(TestServer(_app(state))) as client:
            body = await (
                await client.post(
                    "/api/chat/folders/cleanup",
                    json={"root": "work", "ids": everything, "close": ["chat-1-1", "bot-worker"]},
                )
            ).json()
        assert body["stayed_open"] == ["bot-worker"]
        assert body["deleted"] == ["busy", "lead", "repo"]

    @pytest.mark.asyncio
    async def test_a_worker_that_failed_with_its_conductor_then_closed_is_not_reported_open(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The conductor's cascade fails on the worker; the worker's own close,
        # later in the list, succeeds. It must not be in both lists.
        state = _state(_slot("cond", "lead"), _slot("w-1", "worker"))
        close = _closer(state, failed_workers={"cond": ["w-1"]})
        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_as_person", close)
        everything = ["work", "goal", "worker", "busy", "lead", "repo"]
        async with TestClient(TestServer(_app(state))) as client:
            body = await (
                await client.post(
                    "/api/chat/folders/cleanup",
                    json={"root": "work", "ids": everything, "close": ["cond", "w-1"]},
                )
            ).json()
        assert close.calls == ["cond", "w-1"]
        assert body["closed"] == ["cond", "w-1"]
        assert body["stayed_open"] == []
        assert body["deleted"] == everything

    @pytest.mark.asyncio
    async def test_a_session_replaced_under_the_same_key_is_left_open(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Another window closed and resumed it: same key, new incarnation.
        replaced = _slot("chat-1-1", "lead")
        replaced._dashboard_card_identity = "inc-new"
        kept = _slot("chat-2-2", "lead")
        kept._dashboard_card_identity = "inc-2"
        state = _state(replaced, kept)
        close = _closer(state)
        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_as_person", close)
        async with TestClient(TestServer(_app(state))) as client:
            body = await (
                await client.post(
                    "/api/chat/folders/cleanup",
                    json={
                        "root": "work",
                        "close_only": True,
                        "close": ["chat-1-1", "chat-2-2"],
                        "incarnations": {"chat-1-1": "inc-old", "chat-2-2": "inc-2"},
                    },
                )
            ).json()
        assert close.calls == ["chat-2-2"]
        assert body["closed"] == ["chat-2-2"]
        assert body["stayed_open"] == []
        assert "chat-1-1" in state._slots

    @pytest.mark.asyncio
    async def test_a_session_filed_after_the_preview_is_not_closed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        state = _state(_slot("chat-1-1", "lead"), _slot("late", "worker"))
        close = _closer(state)
        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_as_person", close)
        async with TestClient(TestServer(_app(state))) as client:
            body = await (
                await client.post(
                    "/api/chat/folders/cleanup",
                    json={"root": "work", "ids": ["work", "goal", "worker"], "close": ["chat-1-1"]},
                )
            ).json()
        assert close.calls == ["chat-1-1"]
        assert "late" in state._slots
        assert body["deleted"] == []

    @pytest.mark.asyncio
    async def test_close_only_closes_and_deletes_no_folder(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        state = _state(_slot("chat-1-1", "lead"))
        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_as_person", _closer(state))
        before = _ids(state)
        async with TestClient(TestServer(_app(state))) as client:
            body = await (
                await client.post(
                    "/api/chat/folders/cleanup",
                    json={"root": "work", "close_only": True, "close": ["chat-1-1"]},
                )
            ).json()
        assert body["closed"] == ["chat-1-1"]
        assert body["deleted"] == []
        assert _ids(state) == before

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("payload", "code"),
        [
            ({"close": ["chat-1-1"], "ids": []}, "invalid_root"),
            ({"close_only": True}, "invalid_root"),
            ({"root": "work", "close": "chat-1-1", "ids": []}, "invalid_close"),
            ({"root": "work", "close": [5], "ids": []}, "invalid_close"),
            (
                {"root": "work", "close": ["chat-1-1"], "incarnations": [], "ids": []},
                "invalid_close",
            ),
        ],
        ids=[
            "close-without-root",
            "close-only-without-root",
            "close-not-a-list",
            "close-not-keys",
            "incarnations-not-a-map",
        ],
    )
    async def test_a_malformed_close_is_refused_and_closes_nothing(
        self, monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any], code: str
    ) -> None:
        state = _state(_slot("chat-1-1", "lead"))
        close = _closer(state)
        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_as_person", close)
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post("/api/chat/folders/cleanup", json=payload)
            assert resp.status == 400
            assert (await resp.json())["code"] == code
        assert close.calls == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [
            {"root": "work", "close_only": True, "close": ["chat-1-1"]},
            {"root": "work", "ids": ["work"], "close": ["chat-1-1"]},
        ],
        ids=["close-only", "close-and-delete"],
    )
    async def test_a_caller_that_is_not_the_persons_browser_closes_nothing(
        self, monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]
    ) -> None:
        # An agent tool, a sandboxed process or a script cron carries the internal
        # secret: it must use DELETE /api/chat/slots/{slot}, whose fences apply.
        state = _state(_slot("chat-1-1", "lead"))
        close = _closer(state)
        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_as_person", close)
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_folder_cleanup.is_person_browser", lambda *_a: False
        )
        before = _ids(state)
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post("/api/chat/folders/cleanup", json=payload)
            assert resp.status == 403
            assert (await resp.json())["code"] == "close_forbidden"
        assert close.calls == []
        assert "chat-1-1" in state._slots
        assert _ids(state) == before

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [
            {"root": "work", "close_only": True, "close": ["chat-1-1"]},
            {"root": "work", "ids": ["work"], "close": ["chat-1-1"]},
        ],
        ids=["close-only", "close-and-delete"],
    )
    async def test_a_dashboard_session_that_is_not_the_owner_closes_nothing(
        self, monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]
    ) -> None:
        # A channel allowlist link has the owner's empty app claim but another
        # subject: it gets owner_only here, as on DELETE /api/chat/slots/{slot}.
        state = _state(_slot("chat-1-1", "lead"))
        close = _closer(state)
        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_as_person", close)
        before = _ids(state)
        async with TestClient(TestServer(_app(state, user=NON_OWNER))) as client:
            resp = await client.post("/api/chat/folders/cleanup", json=payload)
            assert resp.status == 403
            assert (await resp.json())["code"] == "owner_only"
        assert close.calls == []
        assert "chat-1-1" in state._slots
        assert _ids(state) == before

    @pytest.mark.asyncio
    async def test_the_owner_still_closes_and_deletes(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        state = _state(_slot("chat-1-1", "lead"))
        close = _closer(state)
        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_as_person", close)
        async with TestClient(TestServer(_app(state, user=OWNER))) as client:
            resp = await client.post(
                "/api/chat/folders/cleanup",
                json={"root": "busy", "ids": ["busy", "lead"], "close": ["chat-1-1"]},
            )
            assert resp.status == 200
            body = await resp.json()
        assert close.calls == ["chat-1-1"]
        assert body["closed"] == ["chat-1-1"]
        assert body["deleted"] == ["busy", "lead"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("root", ["sub", "radar"])
    async def test_a_root_inside_a_bot_home_closes_none_of_its_sessions(
        self, monkeypatch: pytest.MonkeyPatch, root: str
    ) -> None:
        state = _bot_state()
        state._slots = {"bot-w": _slot("bot-w", "sub")}
        close = _closer(state)
        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_as_person", close)
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post(
                "/api/chat/folders/cleanup",
                json={"root": root, "close_only": True, "close": ["bot-w"]},
            )
            assert resp.status == 409
            assert (await resp.json())["code"] == "bot_home_tree"
        assert close.calls == []
        assert "bot-w" in state._slots


class TestCronChatFolderIds:
    @pytest.mark.asyncio
    async def test_reads_every_job_folder_and_fails_closed_on_a_bad_store(
        self, tmp_path: Any
    ) -> None:
        from kiro_crew.cron import CronService, CronStoreUnreadable

        svc = CronService(base_dir=tmp_path)
        svc.add_job("a", "m", every_secs=300, persistent_session=True, chat_folder_id="f1")
        svc.add_job("b", "m", every_secs=300)
        assert await svc.chat_folder_ids_async() == {"f1"}

        (tmp_path / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / _CRONS_FILE).write_text("{not json", encoding="utf-8")
        with pytest.raises(CronStoreUnreadable):
            await svc.chat_folder_ids_async()


class TestChannelFolderNames:
    @pytest.mark.parametrize("degraded", [{"*"}, {"slack"}])
    def test_a_degraded_load_raises_instead_of_reading_as_empty(
        self, monkeypatch: pytest.MonkeyPatch, degraded: set[str]
    ) -> None:
        from types import SimpleNamespace

        from kiro_crew.dashboard import chat_folder_cleanup as mod

        cfg = SimpleNamespace(degraded_sections=frozenset(degraded))
        monkeypatch.setattr(mod.KiroCrewConfig, "load", staticmethod(lambda: cfg))
        with pytest.raises(mod._ConfigUnreadable):
            mod.channel_folder_names()

    def test_reads_every_channel_s_folder_name(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from types import SimpleNamespace

        from kiro_crew.dashboard import chat_folder_cleanup as mod

        cfg = SimpleNamespace(
            degraded_sections=frozenset({"memory"}),
            slack=SimpleNamespace(session_folder=" Slack Inbox "),
            discord=SimpleNamespace(session_folder=""),
        )
        monkeypatch.setattr(mod.KiroCrewConfig, "load", staticmethod(lambda: cfg))
        assert mod.channel_folder_names() == {"slack inbox"}


class TestDefaultSessionFolderIds:
    @pytest.mark.parametrize("degraded", [{"*"}, {"dashboard"}])
    def test_a_degraded_load_raises_instead_of_reading_as_unset(
        self, monkeypatch: pytest.MonkeyPatch, degraded: set[str]
    ) -> None:
        from types import SimpleNamespace

        from kiro_crew.dashboard import chat_folder_cleanup as mod

        cfg = SimpleNamespace(degraded_sections=frozenset(degraded))
        monkeypatch.setattr(mod.KiroCrewConfig, "load", staticmethod(lambda: cfg))
        with pytest.raises(mod._ConfigUnreadable):
            mod.default_session_folder_ids()

    @pytest.mark.parametrize(("value", "expected"), [("f-1", {"f-1"}), ("", set())])
    def test_reads_the_configured_folder_id(
        self, monkeypatch: pytest.MonkeyPatch, value: str, expected: set[str]
    ) -> None:
        from types import SimpleNamespace

        from kiro_crew.dashboard import chat_folder_cleanup as mod

        cfg = SimpleNamespace(
            degraded_sections=frozenset({"memory"}),
            dashboard=SimpleNamespace(default_session_folder=value),
        )
        monkeypatch.setattr(mod.KiroCrewConfig, "load", staticmethod(lambda: cfg))
        assert mod.default_session_folder_ids() == expected


def _bot_state(**kw: Any) -> DashboardState:
    state = _state(**kw)
    state._folders = [
        {
            "id": "radar",
            "name": "Radar",
            "parent_id": "",
            "owner_app": "member:m-radar",
            "mate_home": True,
        },
        {"id": "sub", "name": "PR review", "parent_id": "radar", "owner_app": "member:m-radar"},
    ]
    return state


class TestCleanupOfBotSubfolders:
    @pytest.mark.asyncio
    async def test_the_person_is_offered_an_empty_one_and_never_the_home(self) -> None:
        state = _bot_state()
        async with TestClient(TestServer(_app(state))) as client:
            dry = await (
                await client.post(
                    "/api/chat/folders/cleanup", json={"dry_run": True, "include_top_level": True}
                )
            ).json()
        assert dry["ids"] == ["sub"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("setting", [{"icon": "rocket"}, {"color": "#ff0000"}])
    async def test_a_setting_the_bot_chose_does_not_keep_one(self, setting: dict[str, str]) -> None:
        state = _bot_state()
        state._folders[1].update(setting)
        async with TestClient(TestServer(_app(state))) as client:
            dry = await (
                await client.post("/api/chat/folders/cleanup", json={"dry_run": True})
            ).json()
        assert dry["ids"] == ["sub"]

    @pytest.mark.asyncio
    async def test_a_project_dir_keeps_one(self) -> None:
        state = _bot_state()
        state._folders[1]["project_dir"] = "/work/x"
        async with TestClient(TestServer(_app(state))) as client:
            dry = await (
                await client.post("/api/chat/folders/cleanup", json={"dry_run": True})
            ).json()
            real = await (
                await client.post("/api/chat/folders/cleanup", json={"ids": ["sub"]})
            ).json()
        assert dry["ids"] == []
        assert real["deleted"] == []
        assert "sub" in _ids(state)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("root", ["sub", "radar"])
    async def test_a_root_scope_inside_a_bot_home_removes_nothing(self, root: str) -> None:
        state = _bot_state()
        async with TestClient(TestServer(_app(state))) as client:
            dry = await (
                await client.post("/api/chat/folders/cleanup", json={"dry_run": True, "root": root})
            ).json()
            real = await (
                await client.post("/api/chat/folders/cleanup", json={"ids": ["sub"], "root": root})
            ).json()
        assert dry["ids"] == []
        assert real["deleted"] == []
        assert {"radar", "sub"} <= set(_ids(state))

    @pytest.mark.asyncio
    async def test_confirm_keeps_one_that_gained_an_archived_session(self) -> None:
        state = _bot_state()
        async with TestClient(TestServer(_app(state))) as client:
            dry = await (
                await client.post("/api/chat/folders/cleanup", json={"dry_run": True})
            ).json()
            assert dry["ids"] == ["sub"]
            state.conversation_log.list_sessions_status.return_value = (
                [{"folder_id": "sub"}],
                True,
            )
            real = await (
                await client.post("/api/chat/folders/cleanup", json={"ids": ["sub"]})
            ).json()
        assert real["deleted"] == []
        assert "sub" in _ids(state)

    @pytest.mark.asyncio
    async def test_an_internal_caller_is_offered_none(self) -> None:
        state = _bot_state()
        internal = {"X-Internal-Secret": "s", "X-Internal-Caller": "kirocrew-dashboard"}
        async with TestClient(TestServer(_app(state))) as client:
            dry = await (
                await client.post(
                    "/api/chat/folders/cleanup", json={"dry_run": True}, headers=internal
                )
            ).json()
            real = await (
                await client.post(
                    "/api/chat/folders/cleanup", json={"ids": ["sub"]}, headers=internal
                )
            ).json()
        assert dry["ids"] == []
        assert real["deleted"] == []
        assert "sub" in _ids(state)


async def _bot_state_with_a_closed_chat(tmp_path: Any) -> DashboardState:
    """The Bot's sub-folder holds one closed chat, read by a fresh log (as after a restart)."""
    state = _bot_state()
    log = ConversationLog(base_dir=tmp_path)
    await asyncio.to_thread(
        log.update_metadata,
        "dashboard:chat-9-900",
        {"title": "Review #12", "folder_id": "sub", "closed": True},
    )
    state.conversation_log = ConversationLog(base_dir=tmp_path)
    return state


class TestAStoreThatCannotBeListedDeletesNothing:
    """While the session store cannot be listed in full, the closed chats that keep
    a folder inside a Bot's home are unknown, so the cleanup deletes nothing and
    says why (503 ``history_unreadable``), as for an unreadable cron store."""

    @pytest.mark.asyncio
    async def test_a_listed_store_keeps_the_folder_its_closed_chat_names(
        self, tmp_path: Any
    ) -> None:
        state = await _bot_state_with_a_closed_chat(tmp_path)
        async with TestClient(TestServer(_app(state))) as client:
            dry = await (
                await client.post("/api/chat/folders/cleanup", json={"dry_run": True})
            ).json()
        assert dry["ids"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("body", [{"dry_run": True}, {"ids": ["sub"]}])
    async def test_the_folder_and_its_chats_stay(self, tmp_path: Any, body: dict) -> None:
        state = await _bot_state_with_a_closed_chat(tmp_path)
        async with TestClient(TestServer(_app(state))) as client:
            with store_unlistable(state.conversation_log) as refused:
                resp = await client.post("/api/chat/folders/cleanup", json=body)
                answer = (resp.status, (await resp.json())["code"])
        assert refused, "the cleanup never listed the session store"
        assert answer == (503, "history_unreadable")
        assert {"radar", "sub"} <= _ids(state)
        filed = [r["folder_id"] for r in state.conversation_log.list_sessions_indexed()]
        assert filed == ["sub"]


#: A Shared Crew teammate's subject. The owner gate admits a teammate.
TEAMMATE = "U0TEAMMATE"

#: Every way the two routes are asked to delete, or to list what would go.
_DELETE_CALLS = [
    pytest.param("DELETE", "/api/chat/folders/travel", None, id="delete-empty"),
    pytest.param("DELETE", "/api/chat/folders/repo", None, id="delete-configured"),
    pytest.param("DELETE", "/api/chat/folders/work", None, id="delete-with-subfolders"),
    pytest.param("DELETE", "/api/chat/folders/travel?if_empty=true", None, id="delete-if-empty"),
    pytest.param("DELETE", "/api/chat/folders/nope", None, id="delete-unknown-id"),
    pytest.param("POST", "/api/chat/folders/cleanup", {"dry_run": True}, id="dry-run"),
    pytest.param(
        "POST",
        "/api/chat/folders/cleanup",
        {"dry_run": True, "include_top_level": True},
        id="dry-run-top-level",
    ),
    pytest.param(
        "POST", "/api/chat/folders/cleanup", {"dry_run": True, "root": "work"}, id="dry-run-root"
    ),
    pytest.param("POST", "/api/chat/folders/cleanup", {"ids": ["goal", "worker"]}, id="real-run"),
    pytest.param(
        "POST",
        "/api/chat/folders/cleanup",
        {"include_top_level": True, "ids": ["travel"]},
        id="real-run-top-level",
    ),
    pytest.param("POST", "/api/chat/folders/cleanup", {"root": 5}, id="malformed-root"),
]


class TestOnlyTheOwnerDeletesFolders:
    """A dashboard session that is not the owner's deletes and lists no folder."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("method", "path", "body"), _DELETE_CALLS)
    async def test_a_dashboard_session_that_is_not_the_owner_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, method: str, path: str, body: Any
    ) -> None:
        # A channel allowlist link has the owner's empty app claim but another
        # subject. It may not edit a folder's steering_dirs, so it may not
        # remove the folder either.
        audit = MagicMock()
        monkeypatch.setattr("kiro_crew.sel.sel", lambda: audit)
        state = _state(_slot("chat-1-1", "lead"))
        before = [dict(f) for f in state._folders]
        async with TestClient(TestServer(_app(state, user=NON_OWNER))) as client:
            resp = await client.request(method, path, json=body)
            assert resp.status == 403
            # The whole answer: no folder id, and no word on whether one exists.
            assert await resp.json() == {
                "error": "owner authorization required",
                "code": "owner_only",
            }
        assert state._folders == before
        assert state._slots["chat-1-1"].folder_id == "lead"
        state.push_slots_update.assert_not_called()
        row = audit.log_api_access.call_args.kwargs
        operation = "chat.folder_delete" if method == "DELETE" else "chat.folder_cleanup"
        assert (row["caller"], row["operation"], row["outcome"]) == (NON_OWNER, operation, "denied")

    @pytest.mark.asyncio
    async def test_it_deletes_no_folder_inside_a_bot_home_either(self) -> None:
        # The person's browser may delete an empty folder inside a Bot's home.
        # That branch answers before the app checks, so the gate is ahead of it.
        state = _bot_state()
        before = [dict(f) for f in state._folders]
        async with TestClient(TestServer(_app(state, user=NON_OWNER))) as client:
            for fid in ("sub", "radar"):
                resp = await client.delete(f"/api/chat/folders/{fid}")
                assert resp.status == 403
                assert (await resp.json())["code"] == "owner_only"
        assert state._folders == before

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("method", "path", "body"), _DELETE_CALLS)
    async def test_an_owner_session_from_before_the_owner_was_set_must_sign_in_again(
        self, method: str, path: str, body: Any
    ) -> None:
        # The machine-local bootstrap subject, on an install that has since
        # been given an owner: the refusal says to sign in again.
        state = _state(_slot("chat-1-1", "lead"))
        before = [dict(f) for f in state._folders]
        async with TestClient(TestServer(_app(state, user="local-app"))) as client:
            resp = await client.request(method, path, json=body)
            assert resp.status == 401
            assert (await resp.json())["code"] == "stale_session_reauth"
        assert state._folders == before

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("user", "app_scope"),
        [
            pytest.param(OWNER, "", id="owner"),
            pytest.param(TEAMMATE, "", id="shared-crew-teammate"),
            pytest.param("local-app", None, id="internal-caller"),
        ],
    )
    async def test_the_owner_a_teammate_and_an_internal_caller_delete_as_before(
        self, monkeypatch: pytest.MonkeyPatch, user: str, app_scope: str | None
    ) -> None:
        # The teammate is told apart by claims the Shared Crew gate publishes;
        # the stand-in keeps the real table of routes a teammate does not get.
        monkeypatch.setattr(
            "kiro_crew.shared_crew.teammate_access.is_shared_crew_teammate",
            lambda request: request.get("user") == TEAMMATE,
        )
        state = _state(_slot("chat-1-1", "lead"))
        async with TestClient(TestServer(_app(state, user=user, app_scope=app_scope))) as client:
            resp = await client.delete("/api/chat/folders/travel")
            assert resp.status == 200
            dry = await client.post("/api/chat/folders/cleanup", json={"dry_run": True})
            assert dry.status == 200
            assert (await dry.json())["ids"] == ["goal", "worker"]
            real = await client.post("/api/chat/folders/cleanup", json={"ids": ["goal", "worker"]})
            assert real.status == 200
            assert (await real.json())["deleted"] == ["goal", "worker"]
        assert _ids(state) == {"work", "busy", "lead", "repo", "slack"}

    @pytest.mark.asyncio
    async def test_the_owner_still_deletes_an_empty_folder_inside_a_bot_home(self) -> None:
        state = _bot_state()
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.delete("/api/chat/folders/sub")
            assert resp.status == 200
        assert _ids(state) == {"radar"}

    @pytest.mark.asyncio
    async def test_an_app_keeps_its_own_refusal(self) -> None:
        # A caller with an app claim is not judged by the owner gate: it gets
        # the answer the app rules already gave it.
        state = _state()
        before = _ids(state)
        async with TestClient(TestServer(_app(state, app_scope="issue-radar"))) as client:
            resp = await client.delete("/api/chat/folders/travel")
            assert resp.status == 403
            assert (await resp.json())["code"] == "folder_not_owned"
        assert _ids(state) == before
