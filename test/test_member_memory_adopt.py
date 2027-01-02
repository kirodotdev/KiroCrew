"""A new crewmate can start from the memory store a deleted crewmate left behind.

The store is adopted by binding the new crewmate to the store's own recorded
``member_id``: nothing is copied and no identity is rewritten. It is offered only
for a store no crewmate owns, and only when named.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import unittest.mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.cli import main
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.member_memory_adopt import adopt_member_memory, ownerless_member_stores
from kiro_crew.members import member_slot_key
from kiro_crew.memory_stores import (
    DEFAULT_MEMORY_STORE,
    UnknownMemoryStore,
    active_store_names,
    memory_store_dir_for,
    provision_member_memory,
    require_member_memory_store,
)


@pytest.fixture(autouse=True)
def _owner_caller(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise the handlers past their independent owner-auth boundary."""
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )

    async def _owner(request, operation):
        return None

    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.memory_admin.require_owner_dashboard_request", _owner
    )


def _app() -> web.Application:
    from kiro_crew.dashboard.handlers import (
        api_kirocrew_agent_delete,
        api_kirocrew_agents_create,
        api_memory_ownerless_stores,
    )

    app = web.Application()
    app.router.add_post("/api/agents", api_kirocrew_agents_create)
    app.router.add_delete("/api/agents/{name}", api_kirocrew_agent_delete)
    app.router.add_get("/api/memory/ownerless-stores", api_memory_ownerless_stores)
    return app


async def _create(client: TestClient, name: str, **extra) -> web.Response:
    return await client.post("/api/agents", json={"name": name, "kiro_agent": "kirocrew", **extra})


async def _created_then_deleted(client: TestClient, name: str) -> tuple[str, str]:
    """Create *name*, delete it, and return its kept ``(store, member_id)``."""
    created = await _create(client, name)
    assert created.status == 200
    body = await created.json()
    deleted = await client.delete(f"/api/agents/{name}")
    assert deleted.status == 200
    return body["memory_store"], body["member_id"]


class TestAdoptingAnOwnerlessStore:
    @pytest.mark.asyncio
    async def test_adoption_is_refused_when_the_kept_stores_copies_cannot_be_ended(
        self, monkeypatch
    ) -> None:
        """A copy left running into the kept store must end before a new bot owns it."""
        from kiro_crew import memory_copy_job

        async with TestClient(TestServer(_app())) as client:
            store, _member_id = await _created_then_deleted(client, "reviewer")

            def locked(*_args, **_kwargs):
                raise memory_copy_job.StoreBusy("database is locked")

            monkeypatch.setattr(memory_copy_job, "hold_file", locked)
            adopted = await _create(client, "scout", adopt_memory_store=store)
            assert adopted.status >= 400, await adopted.text()
        assert "scout" not in KiroCrewConfig.load().agents or (
            KiroCrewConfig.load().agents["scout"].memory_store != store
        )

    @pytest.mark.asyncio
    async def test_a_new_crewmate_takes_the_kept_store_and_its_identity(self) -> None:
        async with TestClient(TestServer(_app())) as client:
            store, member_id = await _created_then_deleted(client, "reviewer")

            listed = await client.get("/api/memory/ownerless-stores")
            assert listed.status == 200
            assert (await listed.json())["stores"] == [{"name": store, "former_owner": "reviewer"}]

            adopted = await _create(client, "scout", adopt_memory_store=store)
            assert adopted.status == 200, await adopted.text()
            body = await adopted.json()
            assert body["memory_store"] == store
            assert body["member_id"] == member_id

            # Once owned, it is not on offer.
            relisted = await client.get("/api/memory/ownerless-stores")
            assert (await relisted.json())["stores"] == []

        cfg = KiroCrewConfig.load()
        assert cfg.agents["scout"].memory_store == store
        assert cfg.agents["scout"].member_id == member_id
        record = cfg.memory_stores[store]
        assert record.owner_member_id == member_id
        assert record.owner_member == "scout"
        assert record.memory_version == 2
        # Every route that resolves a store through its live owner works again,
        # and routine maintenance covers it again.
        assert require_member_memory_store(cfg, "scout") == store
        assert store in active_store_names()
        # The same database, not a copy.
        assert memory_store_dir_for(store).joinpath("memory.db").is_file()

    @pytest.mark.asyncio
    async def test_the_kept_chat_thread_follows_the_new_crewmate(self) -> None:
        from kiro_crew.members import member_slot_key, read_dm_binding, write_dm_binding

        async with TestClient(TestServer(_app())) as client:
            created = await _create(client, "reviewer")
            body = await created.json()
            store, slug = body["memory_store"], body["member_id"]
            write_dm_binding(
                slug, member="reviewer", slot_key=member_slot_key(slug, store), memory_store=store
            )
            assert (await client.delete("/api/agents/reviewer")).status == 200
            # Kept, but it names no live crewmate.
            assert read_dm_binding(slug) is None
            assert (await _create(client, "scout", adopt_memory_store=store)).status == 200
        binding = read_dm_binding(slug)
        assert binding is not None and binding["member"] == "scout"

    @pytest.mark.asyncio
    async def test_the_deleted_crewmates_check_ins_stay_off_for_the_new_one(self) -> None:
        from kiro_crew import member_goals

        async with TestClient(TestServer(_app())) as client:
            body = await (await _create(client, "reviewer")).json()
            store, slug = body["memory_store"], body["member_id"]
            member_goals.set_goal(slug, "reviewer", "Review pull requests", by="user")
            member_goals.set_schedules(slug, "reviewer", {"heartbeat": True, "daily": True})
            # The delete removes the check-in jobs; the goal record stays.
            assert (await client.delete("/api/agents/reviewer")).status == 200
            assert (await _create(client, "scout", adopt_memory_store=store)).status == 200
        record = member_goals.read_goals(slug, "scout")
        assert record["goals"]
        assert not any(record["schedules"][cadence] for cadence in member_goals.CADENCES)

    @pytest.mark.asyncio
    async def test_a_live_thread_of_the_deleted_crewmate_opens_as_the_new_one(
        self, tmp_path
    ) -> None:
        from chat_test_helpers import _make_state
        from members_dm_thread_helpers import _make_members_app

        from kiro_crew.members import DM_SLOT_MODE, write_dm_binding

        state = _make_state(tmp_path)
        app = _make_members_app(state)
        for route in _app().router.routes():
            app.router.add_route(route.method, route.resource.canonical, route.handler)
        async with TestClient(TestServer(app)) as client:
            created = await _create(client, "reviewer")
            body = await created.json()
            store, slug = body["memory_store"], body["member_id"]
            key = member_slot_key(slug, store)
            write_dm_binding(slug, member="reviewer", slot_key=key, memory_store=store)
            # The deleted crewmate's thread is still open in this gateway.
            state.get_or_create_slot(key, agent="reviewer", mode=DM_SLOT_MODE)
            assert (await client.delete("/api/agents/reviewer")).status == 200

            assert (await _create(client, "scout", adopt_memory_store=store)).status == 200
            opened = await client.post(f"/api/members/{slug}/thread")
            assert opened.status == 200, await opened.text()
        slot = state.get_slot(key)
        assert slot is not None and slot.agent == "scout"

    @pytest.mark.asyncio
    async def test_a_remote_credential_that_woke_the_deleted_bot_has_no_say_over_the_new_one(
        self, tmp_path, monkeypatch
    ) -> None:
        from chat_test_helpers import _make_state
        from members_dm_thread_helpers import _make_members_app

        from kiro_crew.dashboard import remote_woken

        state = _make_state(tmp_path)
        app = _make_members_app(state)
        for route in _app().router.routes():
            app.router.add_route(route.method, route.resource.canonical, route.handler)
        async with TestClient(TestServer(app)) as client:
            store, slug = await _created_then_deleted(client, "reviewer")
            key = member_slot_key(slug, store)
            assert await remote_woken.mark(state, key, "grt_one", 0) is True
            real = remote_woken.retire

            async def still_runs(_state, _key) -> bool:
                return False

            async def disk_full(_state, _key) -> bool:
                raise OSError("disk full")

            for refuses in (still_runs, disk_full):
                monkeypatch.setattr(remote_woken, "retire", refuses)
                assert (await _create(client, "scout", adopt_memory_store=store)).status >= 400
                assert remote_woken.limited(state, f"dashboard:{key}") is True
            monkeypatch.setattr(remote_woken, "retire", real)
            assert (await _create(client, "scout", adopt_memory_store=store)).status == 200
            assert remote_woken.limited(state, f"dashboard:{key}") is False

    @pytest.mark.asyncio
    async def test_the_end_of_that_credential_pauses_no_later_bot(self, tmp_path) -> None:
        from chat_test_helpers import _make_state
        from members_dm_thread_helpers import _make_members_app

        from kiro_crew import crew_pause
        from kiro_crew.dashboard import remote_woken

        state = _make_state(tmp_path)
        app = _make_members_app(state)
        for route in _app().router.routes():
            app.router.add_route(route.method, route.resource.canonical, route.handler)
        async with TestClient(TestServer(app)) as client:
            store, slug = await _created_then_deleted(client, "reviewer")
            key = member_slot_key(slug, store)
            assert await remote_woken.mark(state, key, "grt_one", 0) is True
            crew_pause.pause(key, [], [], owner_only=True)  # the end stops what still runs
            remote_woken._change(key, lambda row: {**row, "stage": remote_woken.PAUSED_BOT})

            # Meanwhile the owner makes a Bot of the same name, and pauses it.
            body = await (await _create(client, "reviewer")).json()
            other = member_slot_key(body["member_id"], body["memory_store"])
            assert other != key and not crew_pause.holds_turn(other)
            crew_pause.pause(other, [], [])
            assert (await _create(client, "scout", adopt_memory_store=store)).status == 409

            remote_woken._change(key, lambda _row: None)  # the end is over
            assert (await _create(client, "scout", adopt_memory_store=store)).status == 200
            assert crew_pause.record(key) is None
            owners = crew_pause.record(other)
            assert owners is not None and "owner_only" not in owners

    @pytest.mark.asyncio
    async def test_an_adopt_after_a_delete_no_gateway_saw_gives_none_of_the_old_reports(
        self, tmp_path, monkeypatch
    ) -> None:
        # The CLI's delete runs with no gateway state; this gateway still holds a
        # report for the deleted Bot's thread, and that Bot's worker is still open.
        from chat_test_helpers import _make_state
        from members_dm_thread_helpers import _make_members_app

        from kiro_crew.dashboard import mate_thread_wakes as wakes
        from kiro_crew.members import DM_SLOT_MODE, write_dm_binding
        from kiro_crew.testing.wait import async_wait_until

        state = _make_state(tmp_path)
        gateway = _make_members_app(state)
        for route in _app().router.routes():
            gateway.router.add_route(route.method, route.resource.canonical, route.handler)
        async with (
            TestClient(TestServer(_app())) as no_gateway,
            TestClient(TestServer(gateway)) as client,
        ):
            created = await _create(client, "reviewer")
            body = await created.json()
            store, slug = body["memory_store"], body["member_id"]
            key = member_slot_key(slug, store)
            write_dm_binding(slug, member="reviewer", slot_key=key, memory_store=store)
            state.get_or_create_slot(key, agent="reviewer", mode=DM_SLOT_MODE)
            # No hidden turn starts, so what is held stays held where the test reads it.
            monkeypatch.setattr("kiro_crew.dashboard.mate_welcome.app_is_stopping", lambda s: True)
            worker = state.get_or_create_slot("chat-worker-old", agent="reviewer")
            worker._created_by = key
            wakes._record_report(state, key, worker.key, "worker", "PR #12 is green")
            assert (await no_gateway.delete("/api/agents/reviewer")).status == 200
            assert key in wakes._pending(state)

            assert (await _create(client, "scout", adopt_memory_store=store)).status == 200
            assert key not in wakes._pending(state)
            wakes._record_report(state, key, worker.key, "worker", "a later turn end")
            wakes._record_report(state, key, "chat-worker-new", "worker", "scout's own")
            await async_wait_until(lambda: key in wakes._pending(state))
        assert list(wakes._pending(state)[key]) == ["chat-worker-new"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("close_fails", [False, True])
    async def test_a_same_named_adopt_does_not_keep_the_deleted_bots_grant(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch, close_fails: bool
    ) -> None:
        from chat_test_helpers import _make_state
        from members_dm_thread_helpers import _make_members_app

        from kiro_crew.dashboard.chat_utils_slots import effective_session_key
        from kiro_crew.members import DM_SLOT_MODE, write_dm_binding

        state = _make_state(tmp_path)
        app = _make_members_app(state)
        for route in _app().router.routes():
            app.router.add_route(route.method, route.resource.canonical, route.handler)
        async with TestClient(TestServer(app)) as client:
            created = await _create(client, "reviewer")
            body = await created.json()
            store, slug = body["memory_store"], body["member_id"]
            key = member_slot_key(slug, store)
            write_dm_binding(slug, member="reviewer", slot_key=key, memory_store=store)
            # The deleted Bot's thread is still open, with the grant its record seeded.
            old = state.get_or_create_slot(key, agent="reviewer", mode=DM_SLOT_MODE)
            old._member_approval_seeded = True
            old._trust = True
            # A slot whose turns run on that thread's session outlives the close.
            sharing = state.get_or_create_slot("alias", agent="reviewer")
            sharing.linked_session_key = effective_session_key(old)
            sharing._trust = True
            assert (await client.delete("/api/agents/reviewer")).status == 200
            if close_fails:

                async def _refuse(*args, **kwargs):
                    raise RuntimeError("history save failed")

                monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_slot", _refuse)

            adopted = await _create(
                client, "reviewer", adopt_memory_store=store, approval_mode="normal"
            )
            if close_fails:
                # Nothing is published while the grant is still live on that key.
                assert adopted.status == 409
                assert (await adopted.json())["code"] == "member_thread_busy"
                assert "reviewer" not in KiroCrewConfig.load().agents
                assert state.get_slot(key) is old
                return
            assert adopted.status == 200, await adopted.text()
            opened = await client.post(f"/api/members/{slug}/thread")
            assert opened.status == 200, await opened.text()
        slot = state.get_slot(key)
        assert slot is not None and slot is not old
        assert slot.agent == "reviewer" and not slot._trust
        assert not sharing._trust

    @pytest.mark.asyncio
    @pytest.mark.parametrize("dm_open", [False, True])
    async def test_an_adopt_clears_every_grant_on_the_threads_session(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch, dm_open: bool
    ) -> None:
        from chat_test_helpers import _make_state
        from members_dm_thread_helpers import _make_members_app

        from kiro_crew.dashboard.chat_utils_slots import session_key_for
        from kiro_crew.members import DM_SLOT_MODE, write_dm_binding

        ended: list[str] = []
        override = unittest.mock.MagicMock()
        override.return_value.deactivate_scope.side_effect = ended.append
        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.safety_override", override)
        state = _make_state(tmp_path)
        app = _make_members_app(state)
        for route in _app().router.routes():
            app.router.add_route(route.method, route.resource.canonical, route.handler)
        async with TestClient(TestServer(app)) as client:
            created = await _create(client, "reviewer")
            body = await created.json()
            store, slug = body["memory_store"], body["member_id"]
            key = member_slot_key(slug, store)
            write_dm_binding(slug, member="reviewer", slot_key=key, memory_store=store)
            if dm_open:
                state.get_or_create_slot(key, agent="reviewer", mode=DM_SLOT_MODE)._trust = True
            # A workflow fallback linked to the thread's session outlives a closed DM.
            sharing = state.get_or_create_slot("workflow-run", agent="reviewer")
            sharing.linked_session_key = session_key_for(key)
            sharing._trust = sharing._trust_reads = True
            sharing._trust_scope = "scope-1"
            other = state.get_or_create_slot("unrelated", agent="other")
            other._trust = True
            assert (await client.delete("/api/agents/reviewer")).status == 200

            adopted = await _create(
                client, "reviewer", adopt_memory_store=store, approval_mode="normal"
            )
            assert adopted.status == 200, await adopted.text()
        assert (sharing._trust, sharing._trust_reads, sharing._trust_scope) == (False, False, "")
        assert ended == ["scope-1"]
        state.sessions.set_approval_policy.assert_any_call(session_key_for(key), "")
        assert state.get_slot(key) is None
        # A slot on another session keeps its own choice.
        assert other._trust

    @pytest.mark.asyncio
    @pytest.mark.parametrize("deleted_from", ["dashboard", "cli"])
    async def test_the_offer_names_the_bot_as_it_was_shown(self, deleted_from: str) -> None:
        async with TestClient(TestServer(_app())) as client:
            created = await _create(client, "审查员")
            body = await created.json()
            key, store = body["name"], body["memory_store"]
            # Keyed by a hash of the name; the name it showed is its label.
            assert key != "审查员"
            if deleted_from == "dashboard":
                assert (await client.delete(f"/api/agents/{key}")).status == 200
            else:
                with unittest.mock.patch("sys.argv", ["kirocrew", "agent", "delete", key]):
                    # The CLI runs its own event loop, so not on this one.
                    await asyncio.to_thread(main)
            listed = await client.get("/api/memory/ownerless-stores")
            assert (await listed.json())["stores"] == [{"name": store, "former_owner": "审查员"}]
            assert (await _create(client, "scout", adopt_memory_store=store)).status == 200
        assert KiroCrewConfig.load().memory_stores[store].former_owner == ""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("deleted_from", ["dashboard", "cli"])
    async def test_a_delete_ends_the_copies_into_the_bot_only_once_it_commits(
        self, deleted_from: str
    ) -> None:
        from kiro_crew import memory_copy_job
        from kiro_crew._sqlite_compat import sqlite3
        from kiro_crew.config import loader

        async with TestClient(TestServer(_app())) as client:
            created = await _create(client, "reviewer")
            store = (await created.json())["memory_store"]
            path = memory_store_dir_for(store) / "memory.db"
            with contextlib.closing(sqlite3.connect(str(path))) as conn:
                memory_copy_job.migrate(conn)
                conn.execute(
                    "INSERT INTO memory_copy_jobs (job_id, action_id, request_digest, "
                    "source_store, target_store, phase, started_at, updated_at, plan_json, "
                    "cursor_json) VALUES ('j1', 'a1', 'd', 'member-x', ?, 'running', 'now', "
                    "'now', '{}', '{}')",
                    (store,),
                )
                conn.commit()

            def phase() -> str:
                with contextlib.closing(sqlite3.connect(str(path))) as read:
                    return read.execute("SELECT phase FROM memory_copy_jobs").fetchone()[0]

            async def delete() -> None:
                if deleted_from == "dashboard":
                    await client.delete("/api/agents/reviewer")
                else:
                    with unittest.mock.patch(
                        "sys.argv", ["kirocrew", "agent", "delete", "reviewer"]
                    ):
                        try:
                            await asyncio.to_thread(main)
                        except (SystemExit, OSError):
                            pass

            def refuse(*args, **kwargs):
                raise OSError("disk full")

            with unittest.mock.patch.object(loader, "write_config_atomically", refuse):
                await delete()
            # The write failed: the bot is still there and so is its copy.
            assert "reviewer" in KiroCrewConfig.load().agents
            assert phase() == "running"
            await delete()
            assert "reviewer" not in KiroCrewConfig.load().agents
            assert phase() == "ended"

    @pytest.mark.asyncio
    async def test_a_same_named_create_without_asking_still_starts_fresh(self) -> None:
        async with TestClient(TestServer(_app())) as client:
            store, member_id = await _created_then_deleted(client, "reviewer")
            recreated = await _create(client, "reviewer")
            assert recreated.status == 200
            body = await recreated.json()
        assert body["memory_store"] != store
        assert body["member_id"] != member_id
        assert [row["name"] for row in ownerless_member_stores(KiroCrewConfig.load())] == [store]


class TestAdoptionIsRefused:
    @pytest.mark.asyncio
    async def test_a_store_that_has_an_owner(self) -> None:
        async with TestClient(TestServer(_app())) as client:
            owned = await _create(client, "reviewer")
            store = (await owned.json())["memory_store"]
            refused = await _create(client, "scout", adopt_memory_store=store)
            assert refused.status == 409
            assert (await refused.json())["code"] == "adopt_memory_unavailable"
        cfg = KiroCrewConfig.load()
        assert "scout" not in cfg.agents
        assert cfg.agents["reviewer"].memory_store == store
        assert cfg.memory_stores[store].owner_member == "reviewer"

    @pytest.mark.asyncio
    async def test_a_second_adopt_of_the_same_store(self) -> None:
        async with TestClient(TestServer(_app())) as client:
            store, _ = await _created_then_deleted(client, "reviewer")
            assert (await _create(client, "scout", adopt_memory_store=store)).status == 200
            again = await _create(client, "ranger", adopt_memory_store=store)
            assert again.status == 409
        cfg = KiroCrewConfig.load()
        assert "ranger" not in cfg.agents
        assert cfg.memory_stores[store].owner_member == "scout"

    @pytest.mark.asyncio
    async def test_a_store_that_does_not_exist(self) -> None:
        async with TestClient(TestServer(_app())) as client:
            refused = await _create(client, "scout", adopt_memory_store="member-nobody-0000")
            assert refused.status == 409
            assert (await refused.json())["code"] == "adopt_memory_unavailable"
        assert "scout" not in KiroCrewConfig.load().agents

    @pytest.mark.asyncio
    async def test_the_default_store(self) -> None:
        async with TestClient(TestServer(_app())) as client:
            refused = await _create(client, "scout", adopt_memory_store=DEFAULT_MEMORY_STORE)
            assert refused.status == 409
        assert "scout" not in KiroCrewConfig.load().agents

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad", ["../escape", "Work", 7, ["x"]])
    async def test_a_malformed_name(self, bad: object) -> None:
        async with TestClient(TestServer(_app())) as client:
            refused = await _create(client, "scout", adopt_memory_store=bad)
            assert refused.status == 400
            assert (await refused.json())["code"] == "invalid_adopt_memory_store"
        assert "scout" not in KiroCrewConfig.load().agents

    @pytest.mark.asyncio
    async def test_a_store_whose_database_names_another_identity(self) -> None:
        async with TestClient(TestServer(_app())) as client:
            store, _ = await _created_then_deleted(client, "reviewer")
        cfg = KiroCrewConfig.load()
        cfg.memory_stores[store].owner_member_id = "someone-else"
        cfg.save()
        cfg = KiroCrewConfig.load()
        cfg.agents["scout"] = KiroCrewAgentConfig(kiro_agent="kirocrew")
        with pytest.raises(UnknownMemoryStore, match="does not match its declaration"):
            adopt_member_memory(cfg, "scout", store)
        assert cfg.agents["scout"].member_id == ""

    @pytest.mark.asyncio
    async def test_a_store_a_legacy_crewmate_would_share_a_slug_with(self) -> None:
        async with TestClient(TestServer(_app())) as client:
            store, member_id = await _created_then_deleted(client, "reviewer")
        cfg = KiroCrewConfig.load()
        # A crewmate with no member id derives its slug from its name.
        cfg.agents[member_id] = KiroCrewAgentConfig(kiro_agent="kirocrew")
        assert [row["name"] for row in ownerless_member_stores(cfg)] == []
        cfg.agents["scout"] = KiroCrewAgentConfig(kiro_agent="kirocrew")
        with pytest.raises(UnknownMemoryStore, match="shares its identity"):
            adopt_member_memory(cfg, "scout", store)


class TestTheListing:
    @pytest.mark.asyncio
    async def test_it_is_owner_gated(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen = []

        async def _deny(request, operation):
            seen.append(operation)
            return web.json_response({"code": "owner_only"}, status=403)

        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.memory_admin.require_owner_dashboard_request", _deny
        )
        async with TestClient(TestServer(_app())) as client:
            store, _ = await _created_then_deleted(client, "reviewer")
            resp = await client.get("/api/memory/ownerless-stores")
            assert resp.status == 403
            assert store not in await resp.text()
        assert seen == ["memory.stores.ownerless"]

    def test_a_store_whose_directory_is_gone_is_not_offered(self) -> None:
        import shutil

        cfg = KiroCrewConfig.load()
        cfg.agents["reviewer"] = KiroCrewAgentConfig(kiro_agent="kirocrew")
        store = provision_member_memory(cfg, "reviewer")
        del cfg.agents["reviewer"]
        cfg.save()
        assert [row["name"] for row in ownerless_member_stores(KiroCrewConfig.load())] == [store]
        shutil.rmtree(memory_store_dir_for(store))
        assert ownerless_member_stores(KiroCrewConfig.load()) == []

    @pytest.mark.asyncio
    async def test_a_redirected_store_is_left_out_and_the_healthy_one_still_listed(self) -> None:
        import shutil

        from kiro_crew.config.loader import config_dir
        from kiro_crew.testing.links import make_dir_link

        async with TestClient(TestServer(_app())) as client:
            healthy, _ = await _created_then_deleted(client, "reviewer")
            redirected, _ = await _created_then_deleted(client, "scout")
            store_dir = memory_store_dir_for(redirected)
            elsewhere = config_dir() / "elsewhere"
            shutil.copytree(store_dir, elsewhere)
            shutil.rmtree(store_dir)
            make_dir_link(store_dir, elsewhere)

            listed = await client.get("/api/memory/ownerless-stores")
            assert listed.status == 200, await listed.text()
            assert (await listed.json())["stores"] == [
                {"name": healthy, "former_owner": "reviewer"}
            ]
        assert [row["name"] for row in ownerless_member_stores(KiroCrewConfig.load())] == [healthy]


class TestTheLockedWriteRechecks:
    """What the snapshot could not see is refused by the create's own locked write."""

    @staticmethod
    def _kept_store() -> tuple[str, str]:
        cfg = KiroCrewConfig.load()
        cfg.agents["reviewer"] = KiroCrewAgentConfig(kiro_agent="kirocrew")
        store = provision_member_memory(cfg, "reviewer")
        member_id = cfg.agents["reviewer"].member_id
        del cfg.agents["reviewer"]
        cfg.save()
        return store, member_id

    @staticmethod
    def _adopting(store: str):
        cfg = KiroCrewConfig.load()
        cfg.agents["scout"] = KiroCrewAgentConfig(kiro_agent="kirocrew")
        adopt_member_memory(cfg, "scout", store)
        return cfg

    def test_an_adopt_that_another_process_published_first_loses(self) -> None:
        from kiro_crew.memory_stores import persist_member_config

        store, _ = self._kept_store()
        late = self._adopting(store)
        early = self._adopting(store)
        early.agents["ranger"] = early.agents.pop("scout")
        early.memory_stores[store].owner_member = "ranger"
        persist_member_config(early, "ranger", create=True)
        with pytest.raises(UnknownMemoryStore, match="already bound"):
            persist_member_config(late, "scout", create=True)
        saved = KiroCrewConfig.load()
        assert "scout" not in saved.agents
        assert saved.memory_stores[store].owner_member == "ranger"

    def test_a_legacy_crewmate_written_meanwhile_with_the_same_slug(self) -> None:
        from kiro_crew.memory_stores import persist_member_config

        store, member_id = self._kept_store()
        adopting = self._adopting(store)
        other = KiroCrewConfig.load()
        other.agents[member_id] = KiroCrewAgentConfig(kiro_agent="kirocrew")
        other.save()
        with pytest.raises(UnknownMemoryStore, match="added concurrently"):
            persist_member_config(adopting, "scout", create=True)
        saved = KiroCrewConfig.load()
        assert "scout" not in saved.agents
        assert saved.memory_stores[store].owner_member == "reviewer"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failure", ["workspace", "disk"])
    async def test_a_create_that_fails_after_the_adopt_keeps_the_store(
        self, monkeypatch: pytest.MonkeyPatch, failure: str
    ) -> None:
        from kiro_crew.member_workspace import MemberWorkspaceUnavailable

        store, member_id = self._kept_store()

        def _refuse(cfg, name):
            if failure == "disk":
                raise OSError("disk I/O error")
            raise MemberWorkspaceUnavailable("workspace_unavailable", "no room")

        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.agents.provision_member_workspace", _refuse
        )
        async with TestClient(TestServer(_app())) as client:
            refused = await _create(client, "scout", adopt_memory_store=store)
            assert refused.status == 409
            # Not the store's own refusal, so the dialog keeps the pick for a retry.
            assert (await refused.json())["code"] != "adopt_memory_unavailable"
        saved = KiroCrewConfig.load()
        assert "scout" not in saved.agents
        assert saved.memory_stores[store].owner_member == "reviewer"
        assert saved.memory_stores[store].owner_member_id == member_id
        assert memory_store_dir_for(store).joinpath("memory.db").is_file()
        assert [row["name"] for row in ownerless_member_stores(saved)] == [store]

    def test_a_thread_kept_under_a_former_name_only_is_refused(self) -> None:
        from kiro_crew.members import dm_binding_path

        store, member_id = self._kept_store()
        path = dm_binding_path(member_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        # A binding with no member id, attributed by name: the name derives the slug.
        path.write_text(
            json.dumps(
                {
                    "member_id": "",
                    "member": member_id,
                    "slug": member_id,
                    "slot_key": member_slot_key(member_id, store),
                    "memory_store": store,
                }
            ),
            encoding="utf-8",
        )
        cfg = KiroCrewConfig.load()
        cfg.agents["scout"] = KiroCrewAgentConfig(kiro_agent="kirocrew")
        with pytest.raises(UnknownMemoryStore, match="kept under another name"):
            adopt_member_memory(cfg, "scout", store)


def test_a_delete_keeps_no_store_another_bot_owns():
    """Two Bots bound to one store (a config gap): deleting the one that does not own
    it neither stamps the store nor hands it back to end the owner's copies."""
    from kiro_crew.member_memory_adopt import stamp_former_owner

    doc = {"memory_stores": {"member-ana": {"memory_version": 2, "owner_member": "ana"}}}
    entry = {"memory_store": "member-ana"}
    assert stamp_former_owner(doc, entry, "bo") is None
    assert "former_owner" not in doc["memory_stores"]["member-ana"]
    assert stamp_former_owner(doc, entry, "ana") == "member-ana"
    assert doc["memory_stores"]["member-ana"]["former_owner"] == "ana"
