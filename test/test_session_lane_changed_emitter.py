"""The ``SessionLaneChanged`` emitter, exercised through the real HTTP routes.

Driving the dispatcher directly cannot catch a wiring mistake at a call site: a
handler that never calls it, calls it before the persist, or hands it the wrong
shape all still pass. These go through the tag and drop routes with a real
``TestClient``.

The shape is why: ``slot.tags`` holds tag IDS, while the ``status`` field that
makes an id a LANE lives on the tag object in ``state._tags``. Read as dicts, every
id classifies as not-a-lane and the event silently never fires -- invisible to a
test that passes dicts of its own making.
"""

from __future__ import annotations

import asyncio
import contextlib
from unittest.mock import patch

import chat_tags_helpers
import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state, _make_tags_app

from kiro_crew import hooks as H
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.dashboard.token_auth import MEMBER_CHAT_PRINCIPAL_KEY
from kiro_crew.hooks import (
    HOOK_EVENT_SESSION_LANE_CHANGED,
    ScriptHookResult,
    ScriptHookStore,
    set_global_hook_store,
)
from kiro_crew.testing.wait import async_wait_until

_hermetic_signing_secret = chat_tags_helpers._hermetic_signing_secret


@pytest.fixture(autouse=True)
def _reset_global_store(_floor_monkeypatch):
    """Unbind the process-global hook store, and permit the governance capability.

    Both are host dependences that made this module pass for unrelated reasons. A
    store left bound is reachable by any later test that moves a status tag, and
    ``capabilities.script_hooks`` defaults to OFF, so the fire assertions passed
    only on a host whose config enables it.

    Through ``_floor_monkeypatch``, not the shared ``monkeypatch``, which any test
    calling ``monkeypatch.undo()`` lifts wholesale.
    """
    set_global_hook_store(None)  # type: ignore[arg-type]
    _floor_monkeypatch.setattr(
        "kiro_crew.hooks._script_hooks_capability_denied",
        lambda sk="", agent="", spec_origin="", command=None: None,
    )
    yield
    set_global_hook_store(None)  # type: ignore[arg-type]


def _recording_store(tmp_path, monkeypatch, *, mock_spawn=True, matcher=""):
    """A store holding one enabled hook, and the payloads the dispatcher sends it.

    The SPAWN is mocked, not the dispatch: recording through a file the hook writes
    puts the assertion behind the OS-level sandbox, which confines the child's
    filesystem view on a runner -- so a dispatch that happened reads as one that did
    not. `test_fire_tool_hooks.py` mocks it for the same reason. `mock_spawn=False`
    keeps the real one for the capability test, whose denial precedes any subprocess.
    """
    seen: list[dict] = []

    async def _record(hook, *, context="", hook_event=None):
        seen.append(dict(hook_event or {}))
        hook.run_count += 1
        hook.last_status = "ok"
        return ScriptHookResult(hook_id=hook.id, hook_name=hook.name, event=hook.event, exit_code=0)

    if mock_spawn:
        monkeypatch.setattr("kiro_crew.hooks.run_script_hook", _record)
    # Built through the real write path, not by assigning `_hooks`. That
    # attribute is a dict keyed by id, so a list assigned to it makes every
    # reader iterate ID STRINGS -- which is exactly the production defect these
    # tests exist to catch, and a fixture that fakes the shape cannot see it.
    store = ScriptHookStore(tmp_path)
    store.create(
        {
            "name": "lane",
            "event": HOOK_EVENT_SESSION_LANE_CHANGED,
            "command": "true",
            "matcher": matcher,
            "enabled": True,
        }
    )
    set_global_hook_store(store)
    return store, seen


async def _fired(seen, *, timeout=30.0):
    """The payloads the dispatcher sent, once every dispatched task has finished.

    Drains the dispatcher's own task set rather than sleeping: a fixed sleep lets an
    ABSENCE assertion pass before the work it claims to exclude has started, so a
    dispatcher that fired late reads as one that correctly stayed silent. Copied
    before awaiting because a task's done-callback discards itself from the set.
    """
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        pending = [t for t in list(H._lane_dispatch_tasks) if not t.done()]
        if not pending:
            break
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise AssertionError(f"{len(pending)} lane dispatch task(s) still running")
        await asyncio.wait(pending, timeout=remaining)

    return seen


class TestTheRouteActuallyFiresTheEvent:
    @pytest.mark.asyncio
    async def test_moving_a_session_into_a_lane_fires_with_the_status_only_delta(
        self, tmp_path, monkeypatch
    ):
        """A lane change through PUT /tags fires once, carrying only status ids.

        The plain label moves in the same request and must NOT appear in the delta:
        emitting the whole set difference would put a non-status id into the matcher
        context, letting a hook match a tag the firing contract excludes.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        app = _make_tags_app(state)
        store, seen = _recording_store(tmp_path, monkeypatch)
        async with TestClient(TestServer(app)) as client:
            done = await (
                await client.post("/api/chat/tags", json={"name": "Done", "status": True})
            ).json()
            label = await (await client.post("/api/chat/tags", json={"name": "plain"})).json()
            slot = _ChatSlot("s1")
            state._slots["s1"] = slot
            with patch("kiro_crew.dashboard.chat_tags.save_slot_off_loop"):
                resp = await client.put(
                    "/api/chat/slots/s1/tags",
                    json={"tags": [done["id"], label["id"]]},
                )
            assert resp.status == 200

            rows = await _fired(seen)
            assert len(rows) == 1, f"expected exactly one fire, got {rows}"
            assert rows[0]["hook_event_name"] == HOOK_EVENT_SESSION_LANE_CHANGED
            assert rows[0]["added"] == [done["id"]]
            assert rows[0]["removed"] == []
            assert label["id"] not in rows[0]["added"]
            assert rows[0]["cwd"], "Test sends a cwd, so the live fire must too"
            assert store.list_all()[0].run_count == 1

    @pytest.mark.asyncio
    async def test_the_governance_capability_gate_blocks_the_fire(self, tmp_path, monkeypatch):
        """`capabilities.script_hooks` is honoured, and it is resolved from the
        FIRING session's key rather than from an empty one.

        The payload carries `session_key` so `run_script_hook` resolves the scope
        from that session's profile. Without it the scope resolves from `""`, which
        classifies as `unknown` rather than the session's own profile -- so a
        profile that disables script hooks would be bypassed by a board move.

        Asserted two ways, because a no-fire assertion alone passes for any reason
        at all: the hook does not run, AND the key the gate was asked about is the
        firing session's. The module's autouse fixture permits the capability, so
        this overrides it with a recording denial.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        asked: list[str] = []

        def _deny(
            sk: str = "", agent: str = "", spec_origin: str = "", command: str | None = None
        ) -> str:
            asked.append(sk)
            return "off"

        monkeypatch.setattr("kiro_crew.hooks._script_hooks_capability_denied", _deny)
        state = _make_state(tmp_path)
        app = _make_tags_app(state)
        store, seen = _recording_store(tmp_path, monkeypatch, mock_spawn=False)
        async with TestClient(TestServer(app)) as client:
            done = await (
                await client.post("/api/chat/tags", json={"name": "Done", "status": True})
            ).json()
            state._slots["s1"] = _ChatSlot("s1")
            with patch("kiro_crew.dashboard.chat_tags.save_slot_off_loop"):
                resp = await client.put("/api/chat/slots/s1/tags", json={"tags": [done["id"]]})
            assert resp.status == 200

            assert await _fired(seen) == [], "a denied capability must run no command"
            # `dashboard:s1`, not a bare `s1`: `effective_session_key` qualifies the
            # key by surface, and the governance scope is resolved per surface. The
            # assertion pins the qualified form because that is what the profile
            # store is keyed by -- a bare id would resolve a different scope.
            assert asked == ["dashboard:s1"], f"gate asked about {asked}, not the firing session"
            assert store.list_all()[0].last_status == "blocked"

    @pytest.mark.asyncio
    async def test_a_plain_label_alone_does_not_fire(self, tmp_path, monkeypatch):
        """The control for the test above: without a status tag there is no lane
        change, so the same route must fire nothing. Without this, a dispatcher that
        fired on EVERY tag write would pass the positive test."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        app = _make_tags_app(state)
        _store, seen = _recording_store(tmp_path, monkeypatch)
        async with TestClient(TestServer(app)) as client:
            label = await (await client.post("/api/chat/tags", json={"name": "plain"})).json()
            state._slots["s1"] = _ChatSlot("s1")
            with patch("kiro_crew.dashboard.chat_tags.save_slot_off_loop"):
                resp = await client.put("/api/chat/slots/s1/tags", json={"tags": [label["id"]]})
            assert resp.status == 200
            assert await _fired(seen) == []

    @pytest.mark.asyncio
    async def test_a_refused_persist_fires_nothing(self, tmp_path, monkeypatch):
        """A rolled-back write never fires it.

        ``save_slot_off_loop`` returning False is the session-deleted-or-rebound
        path: the handler restores the prior tags and answers 409. An emitter placed
        before the persist, or on the rollback branch's own broadcast, would fire for
        a lane change that did not happen -- and for a close-out hook that means an
        irreversible action on a move the board rejected.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        app = _make_tags_app(state)
        _store, seen = _recording_store(tmp_path, monkeypatch)
        async with TestClient(TestServer(app)) as client:
            done = await (
                await client.post("/api/chat/tags", json={"name": "Done", "status": True})
            ).json()
            state._slots["s1"] = _ChatSlot("s1")
            with patch("kiro_crew.dashboard.chat_tags.save_slot_off_loop", return_value=False):
                resp = await client.put("/api/chat/slots/s1/tags", json={"tags": [done["id"]]})
            assert resp.status == 409
            assert await _fired(seen) == []

    @pytest.mark.asyncio
    async def test_a_save_that_failed_but_was_swallowed_fires_nothing(self, tmp_path, monkeypatch):
        """An I/O error the save would have swallowed must not reach a hook.

        ``best_effort=True`` catches it, marks the slot dirty for the periodic flush
        and returns ``True``, so a dispatch keyed on that return runs close-out work
        for a lane move that never reached disk. The edit is still acknowledged and
        retried, hence the 200 and the dirty slot. Injected at the INNER write, on
        the facade whose globals the save resolves it from: a mock replacing
        ``save_slot_off_loop`` raises for every mode, so the test would pass with
        the swallowing default restored.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        app = _make_tags_app(state)
        _store, seen = _recording_store(tmp_path, monkeypatch)
        async with TestClient(TestServer(app)) as client:
            done = await (
                await client.post("/api/chat/tags", json={"name": "Done", "status": True})
            ).json()
            state._slots["s1"] = _ChatSlot("s1")
            with patch(
                "kiro_crew.dashboard.chat_persistence._save_slot_to_history",
                side_effect=OSError("disk went away"),
            ):
                resp = await client.put("/api/chat/slots/s1/tags", json={"tags": [done["id"]]})
            assert resp.status == 200
            assert await _fired(seen) == []
            assert state._slots["s1"]._dirty is True

    @pytest.mark.asyncio
    async def test_dragging_to_a_column_fires_both_directions(self, tmp_path, monkeypatch):
        """The drop route is the second emit site, and it strips as well as adds.

        Its mutual-exclusion rule removes every other status tag, so one drag is a
        two-direction transition. Both halves must reach the payload: a close-out
        hook keyed on ``*removed:<todo>;*`` is as legitimate a subscriber as one
        keyed on entering Done, and a plain label on the slot must survive the
        strip and stay out of the delta.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        app = _make_tags_app(state)
        _store, seen = _recording_store(tmp_path, monkeypatch)
        async with TestClient(TestServer(app)) as client:
            todo = await (
                await client.post("/api/chat/tags", json={"name": "Todo", "status": True})
            ).json()
            done = await (
                await client.post("/api/chat/tags", json={"name": "Done", "status": True})
            ).json()
            label = await (await client.post("/api/chat/tags", json={"name": "plain"})).json()
            slot = _ChatSlot("s1")
            slot.tags = [todo["id"], label["id"]]
            state._slots["s1"] = slot
            col = await (
                await client.post(
                    "/api/chat/tag-columns",
                    json={"tag_ids": [done["id"]], "mode": "any"},
                )
            ).json()
            with patch("kiro_crew.dashboard.chat_tags.save_slot_off_loop"):
                resp = await client.post("/api/chat/slots/s1/drop", json={"column_id": col["id"]})
            assert resp.status == 200

            rows = await _fired(seen)
            assert len(rows) == 1, f"expected exactly one fire, got {rows}"
            assert rows[0]["added"] == [done["id"]]
            assert rows[0]["removed"] == [todo["id"]]
            assert label["id"] not in rows[0]["added"] + rows[0]["removed"]

    @pytest.mark.parametrize(
        ("leg", "items", "headers", "permitted"),
        [
            ("person", {}, {}, True),
            ("internal transport", {"app": ""}, {"X-Internal-Secret": "x"}, False),
            ("app claim", {"app": "an-app"}, {}, False),
            ("crew member", {MEMBER_CHAT_PRINCIPAL_KEY: "member:store-x"}, {}, False),
        ],
    )
    def test_each_non_person_signal_alone_denies_the_dispatch(
        self, tmp_path, leg, items, headers, permitted
    ):
        state = _make_state(tmp_path)

        class _Request(dict):
            def __init__(self) -> None:
                super().__init__(items)
                self.app = {"state": state}
                self.headers = headers
                self.query = {}

        assert H._lane_dispatch_is_permitted(_Request())[0] is permitted, leg

    @pytest.mark.asyncio
    async def test_an_agent_caller_does_not_fire_the_operators_hook(self, tmp_path, monkeypatch):
        """A non-person caller moving a session must not run the operator's command.

        `chat_tag_assign` and `session_move_to_column` reach `PUT /tags` and `/drop`
        on an agent's behalf. An absent app claim does NOT make a caller the person:
        a plain agent session arrives over the internal-secret transport with none,
        and so does an admitted crew-member principal. The verdict is read through
        the same shared enumeration the two routes use for their own refusals, so
        the dispatcher agrees with the handler rather than deciding identity twice.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        app = _make_tags_app(state)
        _store, seen = _recording_store(tmp_path, monkeypatch)
        async with TestClient(TestServer(app)) as client:
            done = await (
                await client.post("/api/chat/tags", json={"name": "Done", "status": True})
            ).json()
            state._slots["s1"] = _ChatSlot("s1")

            class _AgentRequest(dict):
                def __init__(self) -> None:
                    super().__init__({"app": ""})
                    self.app = {"state": state}
                    self.headers = {"X-Internal-Secret": "x"}
                    self.query = {}

            permitted = H._lane_dispatch_is_permitted(_AgentRequest())[0]
            assert permitted is False, "an agent caller must not be permitted to fire"

            await H.dispatch_session_lane_changed_bulk(
                [("chat-agent", [], [done["id"]])],
                tags_by_id={done["id"]: done},
                session_keys={"chat-agent": "dashboard:s1"},
                request=_AgentRequest(),
            )
            assert await _fired(seen) == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("direction", ["added", "removed"])
    async def test_a_direction_matcher_fires_only_on_its_own_direction(
        self, tmp_path, monkeypatch, direction
    ):
        """A `*added:<id>;*` hook runs on entering the lane and a `*removed:<id>;*`
        hook on leaving it, through the real route and the real matcher, never both."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        app = _make_tags_app(state)
        async with TestClient(TestServer(app)) as client:
            done = await (
                await client.post("/api/chat/tags", json={"name": "Done", "status": True})
            ).json()
            _store, seen = _recording_store(
                tmp_path, monkeypatch, matcher=f"*{direction}:{done['id']};*"
            )
            state._slots["s1"] = _ChatSlot("s1")
            with patch("kiro_crew.dashboard.chat_tags.save_slot_off_loop"):
                enter = await client.put("/api/chat/slots/s1/tags", json={"tags": [done["id"]]})
                assert enter.status == 200
                entered = list(await _fired(seen))
                leave = await client.put("/api/chat/slots/s1/tags", json={"tags": []})
                assert leave.status == 200
                rows = await _fired(seen)
            if direction == "added":
                assert [r["added"] for r in entered] == [[done["id"]]]
                assert len(rows) == 1, f"the leave also fired: {rows}"
            else:
                assert entered == []
                assert [r["removed"] for r in rows] == [[done["id"]]]

    @pytest.mark.asyncio
    async def test_the_payload_carries_the_firing_sessions_key(self, tmp_path, monkeypatch):
        """`session_key` is what resolves the governance profile for the run.

        `run_script_hook` reads it to resolve the `capabilities.script_hooks` scope.
        Omitted, the scope resolves from an EMPTY key and is classified `unknown`
        rather than this session's profile, so a profile that disables script hooks
        is bypassed instead of enforced. The key has to be in the payload for the
        existing gate to do its job, which is why it is asserted here rather than
        left to that gate's own tests.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        app = _make_tags_app(state)
        _store, seen = _recording_store(tmp_path, monkeypatch)
        async with TestClient(TestServer(app)) as client:
            done = await (
                await client.post("/api/chat/tags", json={"name": "Done", "status": True})
            ).json()
            state._slots["s1"] = _ChatSlot("s1")
            with patch("kiro_crew.dashboard.chat_tags.save_slot_off_loop"):
                resp = await client.put("/api/chat/slots/s1/tags", json={"tags": [done["id"]]})
            assert resp.status == 200

            rows = await _fired(seen)
            assert len(rows) == 1
            assert rows[0].get("session_key"), "the payload carries no session_key"
            assert rows[0]["session_key"].endswith("s1")

    @pytest.mark.asyncio
    async def test_no_registered_hook_means_no_dispatch_at_all(self, tmp_path, monkeypatch):
        """Zero subscribers is the default shipping state and must cost nothing.

        With no enabled hook the dispatcher returns before the permit gate and before
        the SEL row, so a host that never registers one adds no rows and spawns no
        tasks.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        app = _make_tags_app(state)
        store = ScriptHookStore(tmp_path)
        set_global_hook_store(store)
        async with TestClient(TestServer(app)) as client:
            done = await (
                await client.post("/api/chat/tags", json={"name": "Done", "status": True})
            ).json()
            state._slots["s1"] = _ChatSlot("s1")
            with patch("kiro_crew.dashboard.chat_tags.save_slot_off_loop"):
                resp = await client.put("/api/chat/slots/s1/tags", json={"tags": [done["id"]]})
            assert resp.status == 200


class TestANewSessionInheritingAFolderLane:
    """``POST /api/chat/slots`` is the third emit site.

    A new session filed into a folder copies the folder's tags, and a status tag
    among them puts it in that lane with neither tag route running. Driven
    through the create route with the vocabulary built by the real tag route, for
    the id-versus-object reason in the module docstring.
    """

    @staticmethod
    async def _lane_folder(client, state, *, status: bool) -> str:
        tag = await (
            await client.post("/api/chat/tags", json={"name": "Done", "status": status})
        ).json()
        label = await (await client.post("/api/chat/tags", json={"name": "plain"})).json()
        state._folders.append(
            {"id": "f1", "name": "Review", "order": 0, "tags": [tag["id"], label["id"]]}
        )
        return tag["id"]

    @staticmethod
    def _app(state):
        from kiro_crew.dashboard.chat import api_chat_slot_create

        app = _make_tags_app(state)
        app.router.add_post("/api/chat/slots", api_chat_slot_create)
        return app

    @pytest.mark.asyncio
    async def test_inheriting_a_folder_lane_fires_once(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        _store, seen = _recording_store(tmp_path, monkeypatch)
        async with TestClient(TestServer(self._app(state))) as client:
            done = await self._lane_folder(client, state, status=True)
            resp = await client.post("/api/chat/slots", json={"name": "fresh", "folder_id": "f1"})
            assert resp.status == 200
            rows = await _fired(seen)
        assert len(rows) == 1, f"expected exactly one fire, got {rows}"
        assert rows[0]["slot"] == "fresh"
        assert rows[0]["added"] == [done]
        assert rows[0]["removed"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("case", "lane_before", "fires"),
        [
            ("status write refused", False, False),
            ("demotion committed", True, False),
            ("tag delete fails", True, True),
        ],
    )
    async def test_a_tag_write_in_flight_during_the_create_counts_as_it_ends(
        self, tmp_path, monkeypatch, case, lane_before, fires
    ):
        """The create awaits its save after it took the folder's tags, and a tag PATCH
        or DELETE can run in that gap. Each changes the live tag before its durable
        write and holds the tags lock until it has committed or put the change back,
        so the lane is the one that write ends with, not the one in flight."""
        from kiro_crew.dashboard import chat_handlers

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        _store, seen = _recording_store(tmp_path, monkeypatch)
        real_lock = chat_handlers.tags_write_lock
        real_save = chat_handlers._persisted_tag_write
        real_dispatch = chat_handlers.dispatch_session_lane_changed_bulk
        progress = {"lock_calls": 0, "calls_at_hold": None, "dispatched": False}
        writes: list[asyncio.Task] = []

        def _counted_lock(st):
            progress["lock_calls"] += 1
            return real_lock(st)

        async def _recorded_dispatch(*args, **kwargs):
            await real_dispatch(*args, **kwargs)
            progress["dispatched"] = True

        def _create_moved_on() -> bool:
            # It fired without the lock, or it came back for the lock.
            return progress["dispatched"] or progress["lock_calls"] > progress["calls_at_hold"]

        async with TestClient(TestServer(self._app(state))) as client:
            tag_id = await self._lane_folder(client, state, status=lane_before)
            tag = next(t for t in state._tags if t["id"] == tag_id)

            async def _tag_write_in_flight():
                async with real_lock(state):
                    if case == "tag delete fails":
                        state._tags.remove(tag)
                    else:
                        tag["status"] = not lane_before
                    progress["calls_at_hold"] = progress["lock_calls"]
                    await async_wait_until(_create_moved_on, describe=lambda: dict(progress))
                    if case == "tag delete fails":
                        state._tags.append(tag)
                    elif case == "status write refused":
                        tag["status"] = lane_before

            async def _save_beside_a_tag_write(*args, **kwargs):
                if not writes:
                    writes.append(asyncio.create_task(_tag_write_in_flight()))
                    await async_wait_until(
                        lambda: progress["calls_at_hold"] is not None,
                        describe=lambda: dict(progress),
                    )
                return await real_save(*args, **kwargs)

            monkeypatch.setattr(chat_handlers, "tags_write_lock", _counted_lock)
            monkeypatch.setattr(chat_handlers, "_persisted_tag_write", _save_beside_a_tag_write)
            monkeypatch.setattr(
                chat_handlers, "dispatch_session_lane_changed_bulk", _recorded_dispatch
            )
            resp = await client.post("/api/chat/slots", json={"name": "fresh", "folder_id": "f1"})
            assert resp.status == 200
            assert writes, "the create never reached its save"
            await writes[0]
            rows = await _fired(seen)
        assert [row["added"] for row in rows] == ([[tag_id]] if fires else [])

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "case", ["no lane in the folder", "already-open session", "save failed"]
    )
    async def test_a_create_that_enters_no_lane_fires_nothing(self, tmp_path, monkeypatch, case):
        """A label-only folder is no lane change, an already-open session inherits
        nothing, and a save the create swallowed is a lane entry not on disk."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        _store, seen = _recording_store(tmp_path, monkeypatch)
        async with TestClient(TestServer(self._app(state))) as client:
            if case == "already-open session":
                first = await client.post("/api/chat/slots", json={"name": "fresh"})
                assert first.status == 200
            await self._lane_folder(client, state, status=case != "no lane in the folder")
            failing_save = patch(
                "kiro_crew.dashboard.chat_persistence._save_slot_to_history",
                side_effect=OSError("disk went away"),
            )
            with failing_save if case == "save failed" else contextlib.nullcontext():
                resp = await client.post(
                    "/api/chat/slots", json={"name": "fresh", "folder_id": "f1"}
                )
            assert resp.status == 200
            assert await _fired(seen) == []
        if case == "save failed":
            assert state._slots["fresh"]._dirty is True
