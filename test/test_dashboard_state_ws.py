"""Tests for DashboardState WebSocket subscriber methods (activity viewer).

Status refreshes live in ``test_dashboard_state_ws_status_refresh.py``, socket unregister in
``test_dashboard_state_ws_unregister.py``, shared fixtures in ``dashboard_state_ws_helpers.py``.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from dashboard_state_ws_helpers import (  # noqa: F401 -- fixtures are requested by name
    state_fixture,
    sync_event_loop,
)

from kiro_crew.dashboard.state import DashboardState


@pytest.mark.parametrize("phase", ["preparing", "global_failed", "member_failed"])
def test_status_remains_available_during_scoped_memory_recovery(
    state: DashboardState, tmp_path, phase: str
) -> None:
    from kiro_crew.learn import Lesson, LessonStore
    from kiro_crew.memory_startup import MemoryStartup

    state.lessons = LessonStore(base_dir=tmp_path / "status-lessons")
    state.lessons.save(Lesson("2026-09-08", "Keep the accepted decision", "knowledge"))
    assert state._count_lessons() == 1  # Warm the real JSONL cache before recovery.
    startup = MemoryStartup.begin()
    try:
        if phase != "preparing":
            failed_store = "default" if phase == "global_failed" else "member-alice"
            startup.fail_store(failed_store, ValueError("staged recovery failed"))
            assert startup.complete()
        snapshot = state.status_snapshot(lessons=state._count_lessons())
        assert snapshot["sessions"] == 0
        assert snapshot["lessons"] == (1 if phase == "member_failed" else None)
    finally:
        startup.stop()
        startup.release()


class TestSubagentSubscribers:
    def test_subscribe_and_unsubscribe(self, state: DashboardState) -> None:
        ws = MagicMock()
        state.subscribe_subagents(ws)
        assert ws in state._ws_subagent_subscribers
        state.unsubscribe_subagents(ws)
        assert ws not in state._ws_subagent_subscribers

    def test_unsubscribe_idempotent(self, state: DashboardState) -> None:
        ws, other = MagicMock(), MagicMock()
        state.subscribe_subagents(other)
        state.unsubscribe_subagents(ws)
        state.unsubscribe_subagents(ws)
        assert state._ws_subagent_subscribers == {other}

    def test_broadcast_sends_to_subscribed_only(self, state: DashboardState) -> None:
        ws_sub = MagicMock(closed=False)
        ws_sub.send_str = AsyncMock()
        ws_nosub = MagicMock(closed=False)
        ws_nosub.send_str = AsyncMock()
        state.subscribe_subagents(ws_sub)
        state.register_ws(ws_nosub)
        state.broadcast_ws_subagent_subscribers("subagent_chunk", {"id": "a1", "text": "hi"})
        ws_sub.send_str.assert_called_once()
        payload = json.loads(ws_sub.send_str.call_args[0][0])
        assert payload["type"] == "subagent_chunk"
        assert payload["data"]["id"] == "a1"
        ws_nosub.send_str.assert_not_called()

    def test_broadcast_noop_when_empty(self, state: DashboardState) -> None:
        ws = MagicMock(closed=False)
        ws.send_str = AsyncMock()
        state.register_ws(ws)
        state.broadcast_ws_subagent_subscribers("subagent_chunk", {"id": "a1"})
        ws.send_str.assert_not_called()
        assert not state._ws_subagent_subscribers

    def test_broadcast_ws_sends_to_all(self, state: DashboardState) -> None:
        ws1 = MagicMock(closed=False)
        ws1.send_str = AsyncMock()
        ws2 = MagicMock(closed=False)
        ws2.send_str = AsyncMock()
        state.register_ws(ws1)
        state.register_ws(ws2)
        state.broadcast_ws("subagent_spawn", {"id": "a1", "slot": "chat-1"})
        for ws in (ws1, ws2):
            ws.send_str.assert_called_once()
            payload = json.loads(ws.send_str.call_args[0][0])
            assert payload["type"] == "subagent_spawn"
            assert payload["data"] == {"id": "a1", "slot": "chat-1"}

    def test_broken_subscriber_removed(self, state: DashboardState) -> None:
        ws = MagicMock(closed=False)
        ws.send_str = MagicMock(side_effect=ConnectionResetError)
        state.subscribe_subagents(ws)
        state.broadcast_ws_subagent_subscribers("subagent_chunk", {"id": "a1"})
        assert ws not in state._ws_subagent_subscribers

    def test_closed_ws_removed_on_broadcast(self, state: DashboardState) -> None:
        ws_alive = MagicMock(closed=False)
        ws_alive.send_str = AsyncMock()
        ws_dead = MagicMock(closed=True)
        ws_dead.send_str = AsyncMock()
        state.register_ws(ws_alive)
        state.register_ws(ws_dead)
        state.broadcast_ws("test", {"x": 1})
        ws_alive.send_str.assert_called_once()
        ws_dead.send_str.assert_not_called()
        assert ws_dead not in state._ws_clients
        assert ws_alive in state._ws_clients


class TestSlotsBroadcastCarriesFolders:
    """The slots broadcast frame carries the folder tree for first paint.

    The tree has no ``history_count``: that field costs a synchronous session scan
    the broadcast hot path must never run."""

    class _DashboardWS:
        """Minimal fake WS that reads as a dashboard user and captures sends.

        ``send_str`` is an ``AsyncMock`` so the fire-and-forget
        ``asyncio.ensure_future(ws.send_str(msg))`` in ``_spawn_ws_send`` records
        the call synchronously — the same pattern the other broadcast tests use
        to inspect a frame without draining the loop."""

        def __init__(self) -> None:
            self.closed = False
            self.send_str = AsyncMock()
            self._flags = {"_is_dashboard_user": True}

        def get(self, key, default=None):
            return self._flags.get(key, default)

    def test_frame_carries_folder_tree_without_counts(self, state: DashboardState) -> None:
        state.serialize_slots = MagicMock(return_value=[{"key": "chat-1", "folder_id": "f1"}])  # type: ignore[method-assign]
        # In-memory folder tree as loaded from folders.json — no history_count.
        state._folders = [
            {"id": "f1", "name": "Work", "order": 0},
            {"id": "f2", "name": "Personal", "order": 1, "parent_id": "f1"},
        ]
        ws = self._DashboardWS()
        state.register_ws(ws)  # type: ignore[arg-type]

        state._do_slots_broadcast()

        ws.send_str.assert_called_once()
        frame = json.loads(ws.send_str.call_args[0][0])
        assert frame["type"] == "slots"
        assert frame["folders"] == state._folders
        # The expensive per-folder count must NOT ride this hot-path frame.
        assert all("history_count" not in f for f in frame["folders"])

    def test_malformed_folder_store_degrades_instead_of_crashing(
        self, state: DashboardState
    ) -> None:
        # A corrupt folders.json can leave _folders as a non-list, or a list with
        # non-dict / id-less entries. The broadcast must not crash; well-formed
        # entries survive and the rest are dropped.
        state.serialize_slots = MagicMock(return_value=[])  # type: ignore[method-assign]
        state._folders = [
            {"id": "ok", "name": "Keep", "order": 0},
            {"name": "no id", "order": 1},  # missing id -> dropped
            "not a dict",  # non-dict -> dropped
            {"id": 42, "name": "int id"},  # non-string id -> dropped
        ]
        ws = self._DashboardWS()
        state.register_ws(ws)  # type: ignore[arg-type]

        state._do_slots_broadcast()  # must not raise

        frame = json.loads(ws.send_str.call_args[0][0])
        assert frame["folders"] == [{"id": "ok", "name": "Keep", "order": 0}]

    def test_non_list_folder_store_yields_empty_tree(self, state: DashboardState) -> None:
        # A scalar/dict where a list is expected would make list() raise; the
        # coercion must yield [] instead of crashing the slot push.
        state.serialize_slots = MagicMock(return_value=[])  # type: ignore[method-assign]
        state._folders = {"corrupt": "mapping"}  # type: ignore[assignment]
        ws = self._DashboardWS()
        state.register_ws(ws)  # type: ignore[arg-type]

        state._do_slots_broadcast()  # must not raise

        frame = json.loads(ws.send_str.call_args[0][0])
        assert frame["folders"] == []

    def test_frame_carries_the_folder_generation(self, state: DashboardState) -> None:
        # The tree alone is not a change signal — this frame fires on routine
        # session activity — so the client needs the generation to tell "the
        # store changed" from "a session blinked".
        state.serialize_slots = MagicMock(return_value=[])  # type: ignore[method-assign]
        state._folders_generation = 3
        ws = self._DashboardWS()
        state.register_ws(ws)  # type: ignore[arg-type]

        state._do_slots_broadcast()

        frame = json.loads(ws.send_str.call_args[0][0])
        assert frame["foldersGeneration"] == 3

    def test_slot_activity_alone_does_not_advance_the_generation(
        self, state: DashboardState
    ) -> None:
        # THE guardrail. The client refetches whenever this number moves, so a
        # generation that crept up on ordinary slot churn would refetch the
        # session-scanning GET /api/chat/folders on every session event and land
        # that refetch over any in-flight optimistic folder edit.
        state.serialize_slots = MagicMock(return_value=[{"key": "chat-1"}])  # type: ignore[method-assign]
        state._folders = [{"id": "f1", "name": "Work", "order": 0}]
        ws = self._DashboardWS()
        state.register_ws(ws)  # type: ignore[arg-type]

        state._do_slots_broadcast()
        state.serialize_slots = MagicMock(  # type: ignore[method-assign]
            return_value=[{"key": "chat-1", "title": "renamed"}, {"key": "chat-2"}]
        )
        state._do_slots_broadcast()

        generations = [
            json.loads(call[0][0])["foldersGeneration"] for call in ws.send_str.call_args_list
        ]
        assert len(generations) == 2
        assert generations[0] == generations[1]

    @pytest.mark.asyncio
    async def test_folder_mutation_advances_the_generation(self, state: DashboardState) -> None:
        # Bumped in the mutate_folders funnel rather than at each call site, so a
        # new folder-writing endpoint cannot forget to do it.
        before = state.folders_generation()

        await state.mutate_folders(
            lambda folders: (True, folders.append({"id": "f9", "name": "New", "order": 0}))
        )

        state.serialize_slots = MagicMock(return_value=[])  # type: ignore[method-assign]
        ws = self._DashboardWS()
        state.register_ws(ws)  # type: ignore[arg-type]
        state._do_slots_broadcast()

        frame = json.loads(ws.send_str.call_args[0][0])
        assert frame["foldersGeneration"] == before + 1
        assert frame["folders"] == [{"id": "f9", "name": "New", "order": 0}]

    @pytest.mark.asyncio
    async def test_a_no_op_folder_transaction_does_not_advance_the_generation(
        self, state: DashboardState
    ) -> None:
        # `changed=False` returns before the write; nothing changed, so no client
        # should be told to refetch.
        before = state.folders_generation()

        await state.mutate_folders(lambda folders: (False, None))

        assert state.folders_generation() == before

    @pytest.mark.asyncio
    async def test_a_failed_folder_transaction_does_not_advance_the_generation(
        self, state: DashboardState
    ) -> None:
        before = state.folders_generation()
        state._folders = [{"id": "f1", "name": "Existing", "order": 0}]

        def fail_write(*_args: object) -> None:
            raise OSError("disk full")

        state._write_folders_confirmed = fail_write  # type: ignore[method-assign]

        with pytest.raises(OSError, match="disk full"):
            await state.mutate_folders(
                lambda folders: (
                    True,
                    folders.append({"id": "f2", "name": "Rolled back", "order": 1}),
                )
            )

        assert state.folders_generation() == before
        assert state._folders == [{"id": "f1", "name": "Existing", "order": 0}]

    def test_frame_carries_the_tags_generation(self, state: DashboardState) -> None:
        # the tag vocabulary and board columns change signal rides the
        # same frame, so an agent's tag write reaches an open tab.
        state.serialize_slots = MagicMock(return_value=[])  # type: ignore[method-assign]
        state._tags_generation = 4
        ws = self._DashboardWS()
        state.register_ws(ws)  # type: ignore[arg-type]

        state._do_slots_broadcast()

        frame = json.loads(ws.send_str.call_args[0][0])
        assert frame["tagsGeneration"] == 4

    def test_every_tag_and_column_save_advances_the_tags_generation(
        self, state: DashboardState
    ) -> None:
        # Bumped in the store writers, not at each handler, so a new tag or
        # column writer cannot forget it.
        state._tags = [{"id": "t1", "name": "Bug", "color": "#f00", "order": 0}]
        state._tag_boards = []
        before = state.tags_generation()

        state.save_tags()
        state.save_tags_snapshot([dict(t) for t in state._tags])
        state.save_tag_boards()
        state.save_tag_boards_snapshot([])

        assert state.tags_generation() == before + 4

    def test_a_handler_bump_advances_the_tags_generation(self, state: DashboardState) -> None:
        # An adoption or a grant minted after the vocabulary save commits
        # outside the store writers, so its handler bumps before it pushes.
        before = state.tags_generation()

        state.bump_tags_generation()

        assert state.tags_generation() == before + 1

    def test_slot_activity_alone_does_not_advance_the_tags_generation(
        self, state: DashboardState
    ) -> None:
        state.serialize_slots = MagicMock(return_value=[{"key": "chat-1"}])  # type: ignore[method-assign]
        ws = self._DashboardWS()
        state.register_ws(ws)  # type: ignore[arg-type]

        state._do_slots_broadcast()
        state.serialize_slots = MagicMock(return_value=[{"key": "chat-2"}])  # type: ignore[method-assign]
        state._do_slots_broadcast()

        generations = [
            json.loads(call[0][0])["tagsGeneration"] for call in ws.send_str.call_args_list
        ]
        assert len(generations) == 2
        assert generations[0] == generations[1]


class TestOwnerScopedBroadcast:
    """Owner-only typed broadcast + its delivery count."""

    @staticmethod
    def _ws(closed: bool = False) -> MagicMock:
        ws = MagicMock()
        ws.closed = closed
        ws.send_str = AsyncMock()
        return ws

    @pytest.mark.asyncio
    async def test_only_owner_clients_receive_the_message(self, state: DashboardState) -> None:
        owner, other = self._ws(), self._ws()
        state.register_ws(owner, owner=True)
        state.register_ws(other)
        delivered = await state.deliver_ws_owners("followup_card", {"slot": "chat-1"})
        assert delivered == 1
        assert owner.send_str.await_count or owner.send_str.call_count
        assert not (other.send_str.await_count or other.send_str.call_count)

    def test_count_excludes_non_owner_clients(self, state: DashboardState) -> None:
        state.register_ws(self._ws())
        state.register_ws(self._ws())
        assert state.ws_client_count() == 2

    @pytest.mark.asyncio
    async def test_awaited_delivery_counts_only_completed_sends(
        self, state: DashboardState
    ) -> None:
        """A socket count taken BEFORE any send runs must not count a
        peer that drops in that window as delivered. Only a send
        that completed counts."""
        good, broken = self._ws(), self._ws()
        broken.send_str = AsyncMock(side_effect=ConnectionResetError("peer gone"))
        state.register_ws(good, owner=True)
        state.register_ws(broken, owner=True)
        delivered = await state.deliver_ws_owners("followup_card", {"slot": "chat-1"})
        assert delivered == 1
        assert broken not in state._owner_ws_clients
        assert good in state._owner_ws_clients

    @pytest.mark.asyncio
    async def test_awaited_delivery_excludes_non_owner_and_closed(
        self, state: DashboardState
    ) -> None:
        """A closed socket receives nothing, and an app token in `_ws_clients`
        must never be counted as reach for owner-scoped content."""
        state.register_ws(self._ws(), owner=True)
        state.register_ws(self._ws(closed=True), owner=True)
        other = self._ws()
        state.register_ws(other)
        assert await state.deliver_ws_owners("followup_card", {"slot": "chat-1"}) == 1
        assert not (other.send_str.await_count or other.send_str.call_count)

    @pytest.mark.asyncio
    async def test_awaited_delivery_with_no_owner_clients_is_zero(
        self, state: DashboardState
    ) -> None:
        state.register_ws(self._ws())
        assert await state.deliver_ws_owners("followup_card", {"slot": "chat-1"}) == 0

    @pytest.mark.asyncio
    async def test_no_owner_clients_is_a_noop(self, state: DashboardState) -> None:
        other = self._ws()
        state.register_ws(other)
        assert await state.deliver_ws_owners("followup_card", {"slot": "chat-1"}) == 0
        assert not (other.send_str.await_count or other.send_str.call_count)


class TestSlotModel:
    def test_model_in_to_dict(self, state: DashboardState) -> None:
        slot = state.get_or_create_slot("test-1", model="claude-opus-4.5")
        assert slot.to_dict()["model"] == "claude-opus-4.5"

    def test_model_defaults_empty(self, state: DashboardState) -> None:
        slot = state.get_or_create_slot("test-2")
        assert slot.model == ""


class TestSlotEffectiveAgent:
    """`to_dict()["effective_agent"]` — the non-destructive divergence report.

    ``effective_agent`` is emitted only when another agent is known to answer; every
    "cannot tell yet" case stays empty, since a false substitution marker misleads.
    Resolution touches no filesystem: it runs in every slots frame on the event loop.
    """

    @staticmethod
    def _pin(monkeypatch, *, aliases, default_alias, materialized, ready=True):
        """Pin both in-memory snapshots, isolating from the host's real config.

        Without this the resolver reads whatever ``~/.kiro/agents`` and the last
        ``load()`` left behind, so a developer host with a real agent called
        "researcher" would answer differently from CI.
        """
        import kiro_crew.config.loader as loader

        monkeypatch.setattr(
            loader,
            "_CONFIG_AGENT_ALIAS_SNAPSHOT",
            (frozenset(aliases), default_alias, ready),
        )
        monkeypatch.setattr(loader, "_MATERIALIZED_AGENTS", frozenset(materialized))
        monkeypatch.setattr(loader, "_MATERIALIZED_AGENTS_READY", ready)

    def test_honored_alias_reports_nothing(self, monkeypatch) -> None:
        from kiro_crew.dashboard.state import _ChatSlot

        self._pin(
            monkeypatch,
            aliases={"kirocrew", "researcher"},
            default_alias="kirocrew",
            materialized=set(),
        )
        slot = _ChatSlot("s1", agent="researcher")
        d = slot.to_dict()
        assert d["effective_agent"] == ""
        # The request is never rewritten by the report.
        assert d["agent"] == "researcher"

    def test_materialized_kiro_agent_reports_nothing(self, monkeypatch) -> None:
        """An app agent lives in ~/.kiro/agents, never in config.agents."""
        from kiro_crew.dashboard.state import _ChatSlot

        self._pin(
            monkeypatch,
            aliases={"kirocrew"},
            default_alias="kirocrew",
            materialized={"mochi"},
        )
        slot = _ChatSlot("s1", agent="mochi")
        assert slot.to_dict()["effective_agent"] == ""

    def test_unresolvable_agent_names_the_fallback(self, monkeypatch) -> None:
        from kiro_crew.dashboard.state import _ChatSlot

        self._pin(
            monkeypatch,
            aliases={"kirocrew"},
            default_alias="kirocrew",
            materialized={"mochi"},
        )
        slot = _ChatSlot("s1", agent="deleted-app")
        d = slot.to_dict()
        assert d["effective_agent"] == "kirocrew"
        # Still verbatim: the marker describes, it does not normalize.
        assert d["agent"] == "deleted-app"

    def test_blank_agent_reports_nothing(self, monkeypatch) -> None:
        from kiro_crew.dashboard.state import _ChatSlot

        self._pin(
            monkeypatch,
            aliases={"kirocrew"},
            default_alias="kirocrew",
            materialized=set(),
        )
        assert _ChatSlot("s1").to_dict()["effective_agent"] == ""

    def test_cold_materialized_snapshot_reports_nothing(self, monkeypatch) -> None:
        """The boot window. A cold snapshot cannot see app agents that DO exist."""
        import kiro_crew.config.loader as loader
        from kiro_crew.dashboard.state import _ChatSlot

        self._pin(
            monkeypatch,
            aliases={"kirocrew"},
            default_alias="kirocrew",
            materialized=set(),
        )
        monkeypatch.setattr(loader, "_MATERIALIZED_AGENTS_READY", False)
        slot = _ChatSlot("s1", agent="mochi")
        assert slot.to_dict()["effective_agent"] == ""

    def test_cold_alias_snapshot_reports_nothing(self, monkeypatch) -> None:
        """No load() has published yet, so there is no fallback name to name."""
        from kiro_crew.dashboard.state import _ChatSlot

        self._pin(
            monkeypatch,
            aliases=set(),
            default_alias="",
            materialized=set(),
            ready=False,
        )
        slot = _ChatSlot("s1", agent="mochi")
        assert slot.to_dict()["effective_agent"] == ""

    def test_agent_equal_to_the_fallback_reports_nothing(self, monkeypatch) -> None:
        """Nothing diverged: the name requested IS the one answering."""
        import kiro_crew.config.loader as loader

        self._pin(
            monkeypatch,
            aliases=set(),
            default_alias="kirocrew",
            materialized=set(),
        )
        assert loader.resolve_effective_agent("kirocrew") == ""

    def test_project_declared_agent_reports_nothing(self, monkeypatch) -> None:
        """A project's own .kiro scope resolves the name; that is not divergence."""
        import kiro_crew.agent_discovery as discovery
        import kiro_crew.config.loader as loader
        from kiro_crew.dashboard.state import _ChatSlot

        self._pin(
            monkeypatch,
            aliases={"kirocrew"},
            default_alias="kirocrew",
            materialized=set(),
        )
        monkeypatch.setattr(
            discovery,
            "cached_project_agent_names",
            lambda _d: frozenset({"repo-agent"}),
        )
        slot = _ChatSlot("s1", agent="repo-agent")
        slot.project = "/some/checkout"
        assert slot.to_dict()["effective_agent"] == ""
        # Same pinning, a name the warm cache does NOT declare: now it diverges.
        other = _ChatSlot("s2", agent="gone")
        other.project = "/some/checkout"
        assert other.to_dict()["effective_agent"] == "kirocrew"
        assert loader is not None

    def test_cold_project_cache_reports_nothing(self, monkeypatch) -> None:
        """An uncached project is not evidence of absence."""
        import kiro_crew.agent_discovery as discovery
        from kiro_crew.dashboard.state import _ChatSlot

        self._pin(
            monkeypatch,
            aliases={"kirocrew"},
            default_alias="kirocrew",
            materialized=set(),
        )
        monkeypatch.setattr(discovery, "cached_project_agent_names", lambda _d: None)
        slot = _ChatSlot("s1", agent="repo-agent")
        slot.project = "/some/checkout"
        assert slot.to_dict()["effective_agent"] == ""

    def test_resolution_never_touches_the_filesystem(self, monkeypatch) -> None:
        """The loop-safety property, as a gate rather than a comment.

        Both scanning entry points are made to explode. `to_dict` runs on the
        event loop for every slots frame, so reaching either one would be a
        per-frame stall — the kind the loop-stall watchdog blames on chat.
        """
        import kiro_crew.agent_discovery as discovery
        import kiro_crew.config.loader as loader
        from kiro_crew.dashboard.state import _ChatSlot

        self._pin(
            monkeypatch,
            aliases={"kirocrew"},
            default_alias="kirocrew",
            materialized=set(),
        )

        def _boom(*_a, **_k):  # pragma: no cover - must never run
            raise AssertionError("effective-agent resolution scanned the filesystem")

        monkeypatch.setattr(loader, "refresh_materialized_agents", _boom)
        monkeypatch.setattr(loader, "_scan_materialized_index", _boom)
        monkeypatch.setattr(discovery, "project_agent_names", _boom)
        monkeypatch.setattr(discovery, "cached_project_agent_names", lambda _d: frozenset())

        slot = _ChatSlot("s1", agent="deleted-app")
        slot.project = "/some/checkout"
        assert slot.to_dict()["effective_agent"] == "kirocrew"

    def test_project_lookup_failure_reports_nothing(self, monkeypatch) -> None:
        """A broken cache read is "no evidence", never an exception into a frame."""
        import kiro_crew.agent_discovery as discovery
        from kiro_crew.dashboard.state import _ChatSlot

        self._pin(
            monkeypatch,
            aliases={"kirocrew"},
            default_alias="kirocrew",
            materialized=set(),
        )

        def _raise(_d):
            raise RuntimeError("cache exploded")

        monkeypatch.setattr(discovery, "cached_project_agent_names", _raise)
        slot = _ChatSlot("s1", agent="deleted-app")
        slot.project = "/some/checkout"
        assert slot.to_dict()["effective_agent"] == ""

    def test_load_publishes_the_alias_snapshot(self, monkeypatch) -> None:
        """`load()` is the publisher, so the resolver never reads config.json."""
        import kiro_crew.config.loader as loader

        monkeypatch.setattr(loader, "_CONFIG_AGENT_ALIAS_SNAPSHOT", (frozenset(), "", False))

        cfg = loader.KiroCrewConfig.load()
        aliases, fallback_template, ready = loader.agent_alias_snapshot()
        assert ready is True
        assert aliases == frozenset(cfg.agents)
        # The fallback is the default TEMPLATE, as the runtime resolver binds an
        # unhonored name; never a crewmate alias.
        assert fallback_template == loader.default_template(cfg)

    def test_publish_overwrites_a_richer_previous_snapshot(self, monkeypatch) -> None:
        """The degraded-defaults path must SHRINK the snapshot, not union into it.

        Leaving a stale alias published would have the resolver honor a name that
        does not load, which is the false-negative twin of a false marker.
        """
        import dataclasses

        import kiro_crew.config.loader as loader

        self._pin(
            monkeypatch,
            aliases={"kirocrew", "researcher"},
            default_alias="kirocrew",
            materialized=set(),
        )
        cfg = loader.KiroCrewConfig()
        cfg = dataclasses.replace(
            cfg,
            agents={"default": loader.KiroCrewAgentConfig(kiro_agent="kirocrew")},
            default_agent="default",
        )
        loader.publish_agent_alias_snapshot(cfg)
        aliases, fallback_template, _ = loader.agent_alias_snapshot()
        assert aliases == frozenset({"default"})
        assert fallback_template == loader.DEFAULT_KIRO_TEMPLATE
        assert loader.resolve_effective_agent("researcher") == loader.DEFAULT_KIRO_TEMPLATE

    def test_the_fallback_named_is_the_default_template_not_the_default_crewmate(
        self, monkeypatch
    ) -> None:
        """The display resolver and the runtime resolver must agree: an
        unhonored name runs `agent.default_agent` (a template) on the default
        workspace and Global memory, so the marker names that template, not the
        `default` crewmate, whose row may bind another template and a private
        store the session does not use."""
        import dataclasses

        import kiro_crew.config.loader as loader

        self._pin(
            monkeypatch,
            aliases=set(),
            default_alias="",
            materialized=set(),
        )
        cfg = dataclasses.replace(
            loader.KiroCrewConfig(),
            agents={
                "default": loader.KiroCrewAgentConfig(kiro_agent="worker"),
                "scribe": loader.KiroCrewAgentConfig(kiro_agent="scribe"),
            },
            default_agent="scribe",
            agent=dataclasses.replace(loader.KiroCrewConfig().agent, default_agent="atlas"),
        )
        loader.publish_agent_alias_snapshot(cfg)
        _aliases, fallback_template, _ = loader.agent_alias_snapshot()
        assert fallback_template == "atlas"
        assert loader.resolve_effective_agent("deleted-app") == "atlas"
        # The template itself, and both crewmate aliases, report no divergence.
        assert loader.resolve_effective_agent("atlas") == ""
        assert loader.resolve_effective_agent("default") == ""
        assert loader.resolve_effective_agent("scribe") == ""

    def test_snapshot_is_published_as_one_immutable_triple(self, monkeypatch) -> None:
        """Why the read path needs no lock, as a gate rather than a comment.

        A reader loads ONE name, so it sees either the whole old triple or the
        whole new one. Split across three globals it could pair a fresh alias set
        with a stale fallback name, and the fix for that would be a mutex acquired
        once per slot per frame on the event loop.
        """
        import kiro_crew.config.loader as loader

        monkeypatch.setattr(loader, "_CONFIG_AGENT_ALIAS_SNAPSHOT", (frozenset(), "", False))
        before = loader.agent_alias_snapshot()
        loader.publish_agent_alias_snapshot(loader.KiroCrewConfig.load())
        after = loader.agent_alias_snapshot()

        assert isinstance(after, tuple) and len(after) == 3
        assert isinstance(after[0], frozenset)
        # Swapped wholesale, so the value a reader already holds is unchanged.
        assert before == (frozenset(), "", False)
        assert after is not before


class TestChatSlotStopState:
    """Tests for _ChatSlot._stop_state and _stopping property."""

    def test_stop_state_default_idle(self) -> None:
        from kiro_crew.dashboard.state import _ChatSlot

        slot = _ChatSlot("s1")
        assert slot._stop_state == "idle"
        assert slot._stopping is False
        assert slot._native_subagent_tracker == {}
        assert slot._native_subagent_output == {}

    def test_stopping_property_reflects_stop_state(self) -> None:
        from kiro_crew.dashboard.state import _ChatSlot

        slot = _ChatSlot("s1")
        slot._stop_state = "soft_pending"
        assert slot._stopping is True
        slot._stop_state = "killing"
        assert slot._stopping is True
        slot._stop_state = "idle"
        assert slot._stopping is False

    def test_stopping_setter_compat(self) -> None:
        from kiro_crew.dashboard.state import _ChatSlot

        slot = _ChatSlot("s1")
        slot._stopping = True
        assert slot._stop_state == "soft_pending"
        slot._stopping = False
        assert slot._stop_state == "idle"

    def test_to_dict_includes_stop_state(self) -> None:
        from kiro_crew.dashboard.state import _ChatSlot

        slot = _ChatSlot("s1")
        d = slot.to_dict()
        assert d["stop_state"] == "idle"
        slot._stop_state = "soft_pending"
        d = slot.to_dict()
        assert d["stop_state"] == "soft_pending"
        assert d["stopping"] is True


class TestSubagentProbeWiring:
    """Tests for chat_utils.wire_session_subagent_probe.

    The RSS ceiling in SessionManager consults this probe before recycling an
    idle session; the probe must reach the dashboard's sub-agent registry and
    the slot displaying the session, and both boot paths must install it.
    """

    def _installed_probe(self, state: DashboardState):
        """The installed probe: a COROUTINE function, so its queued half reads
        the task store on the store's writer thread and not on the loop the RSS
        sweep runs on."""
        import inspect

        from kiro_crew.dashboard.chat_utils import wire_session_subagent_probe

        wire_session_subagent_probe(state)
        state.sessions.set_subagent_probe.assert_called_once()
        probe = state.sessions.set_subagent_probe.call_args[0][0]
        assert inspect.iscoroutinefunction(probe)
        return probe

    @pytest.mark.asyncio
    async def test_probe_reports_running_children(self, state: DashboardState) -> None:
        state.subagents = MagicMock()
        state.subagents.running_agents_for.return_value = [{"id": "a1"}]
        state.subagents._queued_depth.return_value = 0
        probe = self._installed_probe(state)

        assert await probe("dashboard:chat-1") is True
        state.subagents.running_agents_for.assert_called_once_with("dashboard:chat-1")

    @pytest.mark.asyncio
    async def test_probe_without_a_tab_answers_from_the_registry(
        self, state: DashboardState
    ) -> None:
        """No open tab means no slot: the registry probes alone decide."""
        state.subagents = MagicMock()
        state.subagents.running_agents_for.return_value = []
        state.subagents._queued_depth.return_value = 0
        probe = self._installed_probe(state)

        assert state.get_slot("chat-1") is None
        assert await probe("dashboard:chat-1") is False

        state.subagents._queued_depth.return_value = 1
        assert await probe("dashboard:chat-1") is True

    @pytest.mark.asyncio
    async def test_probe_sees_in_flight_delivery_on_the_slot(self, state: DashboardState) -> None:
        state.subagents = MagicMock()
        state.subagents.running_agents_for.return_value = []
        state.subagents._queued_depth.return_value = 0
        slot = state.get_or_create_slot("chat-1")
        probe = self._installed_probe(state)

        assert await probe("dashboard:chat-1") is False
        slot._subagent_deliveries_inflight = 1
        assert await probe("dashboard:chat-1") is True

    @pytest.mark.asyncio
    async def test_probe_without_registry_reports_no_children(self, state: DashboardState) -> None:
        state.subagents = None
        probe = self._installed_probe(state)
        assert await probe("dashboard:chat-1") is False

    def test_both_boot_paths_install_the_probe(self) -> None:
        """start_dashboard AND start_api_server wire the probe after the state exists."""
        import inspect

        from kiro_crew.dashboard import server

        for fn in (server.start_dashboard, server.start_api_server):
            src = inspect.getsource(fn)
            assert "wire_session_subagent_probe(state)" in src, fn.__name__
            assert src.index("state = DashboardState(") < src.index(
                "wire_session_subagent_probe(state)"
            ), fn.__name__


class TestCompactCallbackWiring:
    """Tests for DashboardState.wire_session_compact_callback.

    Covers the async closure that fires after SessionManager recycles a
    dashboard session: posts a visible notice and broadcasts context_usage
    reset.  Non-dashboard session keys and missing slots short-circuit.
    """

    def _captured_callback(self, state: DashboardState):
        """Install the callback and return the closure passed to sessions."""
        state.wire_session_compact_callback()
        state.sessions.set_compact_callback.assert_called_once()
        return state.sessions.set_compact_callback.call_args[0][0]

    def test_wire_installs_callback_on_sessions(self, state: DashboardState) -> None:
        state.wire_session_compact_callback()
        state.sessions.set_compact_callback.assert_called_once()
        cb = state.sessions.set_compact_callback.call_args[0][0]
        assert callable(cb)

    def test_wire_installs_the_dashboard_seed_probe(self, state: DashboardState) -> None:
        """Without this probe ``soft`` never rotates: the coordinator answers ``unavailable``."""
        state.get_or_create_slot("chat-1")
        state.wire_session_compact_callback()
        state.sessions.set_compaction_seed_probe.assert_called_once()
        probe = state.sessions.set_compaction_seed_probe.call_args[0][0]
        assert probe("dashboard:chat-1") is True
        assert probe("slack:1726000000.000100") is False

    @pytest.mark.asyncio
    async def test_callback_ignores_non_dashboard_keys(self, state: DashboardState) -> None:
        slot = state.get_or_create_slot("chat-1")
        baseline = len(slot.messages)
        cb = self._captured_callback(state)

        await cb("heartbeat", 90.0, success=True)
        await cb("cron:daily-digest", 95.0, success=True)

        assert len(slot.messages) == baseline

    @pytest.mark.asyncio
    async def test_callback_routes_channel_keys_to_channel_notice(
        self, state: DashboardState
    ) -> None:
        """A Slack/Discord session has no slot, so the notice goes to its channel."""
        slot = state.get_or_create_slot("chat-1")
        baseline = len(slot.messages)
        cb = self._captured_callback(state)

        with patch(
            "kiro_crew.dashboard.state.deliver_channel_compaction_notice",
            new_callable=AsyncMock,
        ) as deliver:
            await cb("slack:1785370133.085469", 92.0, success=True)
            await cb("discord:kirocrew:direct:u1", 93.0, success=False)

        assert [c.args[1] for c in deliver.await_args_list] == [
            "slack:1785370133.085469",
            "discord:kirocrew:direct:u1",
        ]
        assert deliver.await_args_list[1].kwargs["success"] is False
        # The channel leg must not also write into an unrelated dashboard slot.
        assert len(slot.messages) == baseline

    @pytest.mark.asyncio
    async def test_channel_notice_failure_does_not_propagate(self, state: DashboardState) -> None:
        """The compaction already succeeded; a broken channel must not raise."""
        cb = self._captured_callback(state)

        with patch(
            "kiro_crew.dashboard.state.deliver_channel_compaction_notice",
            new_callable=AsyncMock,
            side_effect=RuntimeError("transport exploded"),
        ) as deliver:
            await cb("slack:1785370133.085469", 92.0, success=True)

        assert deliver.await_args.args[1] == "slack:1785370133.085469"

    @pytest.mark.asyncio
    async def test_callback_noop_when_slot_missing(self, state: DashboardState) -> None:
        cb = self._captured_callback(state)

        await cb("dashboard:chat-ghost", 90.0, success=True)

        assert state.get_slot("chat-ghost") is None

    @pytest.mark.asyncio
    async def test_callback_appends_assistant_notice(self, state: DashboardState) -> None:
        slot = state.get_or_create_slot("chat-1")
        before = len(slot.messages)
        cb = self._captured_callback(state)

        await cb("dashboard:chat-1", 92.0, success=True)

        assert len(slot.messages) == before + 1
        added = slot.messages[-1]
        assert added["role"] == "assistant"
        assert added["cls"] == "msg msg-a"
        assert "92" in added["content"]
        assert "Auto-compacted" in added["content"]
        # Tagged kind="compaction" so the proactive notice does not shadow the
        # follow-up [OPTIONS:] backward scan (deriveFollowUpOptions).
        assert added.get("meta", {}).get("kind") == "compaction"

    @pytest.mark.asyncio
    async def test_rotation_notice_names_the_method_and_the_history_fate(
        self, state: DashboardState
    ) -> None:
        """A ``soft`` rotation reaches the callback through the same
        ``success=True`` call as an in-place summary, but the user now has a
        different memory: the notice says which method ran and what became of the
        history older than the carried tail, where the native line would have
        called it a summary. A rotation IS a recycle to the outcome arm, so it
        arrives as ``recycled`` too; ``method`` is read first, or the restart
        wording would announce a failure the user never had."""
        slot = state.get_or_create_slot("chat-1")
        cb = self._captured_callback(state)

        await cb("dashboard:chat-1", 70.0, success=True, outcome="recycled", method="soft")
        await cb("dashboard:chat-1", 70.0, success=True, method="native")

        soft, native = [m["content"] for m in slot.messages[-2:]]
        # Screen vs memory, the restart lines' phrasing: the transcript on screen
        # is untouched, so the notice says so before it speaks of what the agent
        # still remembers. A bare "older history dropped" beside an intact
        # transcript read as a deletion.
        assert "The conversation above is still here" in soft
        assert "remembers only the recent turns" in soft
        assert "dropped" not in soft
        assert "rotated (soft)" in soft and "earlier ones are gone from its memory" in soft
        assert native == "\U0001f504 Auto-compacted at 70%."
        assert soft.startswith("Auto-compacted at 70%.")
        # Every shape stays a status notice for the frontend card: CompactionCard's
        # STATUS_LEAD_RE strips the native line's 🔄 lead, the rotation line has no
        # lead to strip, and none carries the failure wording its FAILED_LEAD_RE
        # would read as an error.
        for text in (soft, native):
            assert "failed" not in text and "timed out" not in text
        assert all(m.get("meta", {}).get("kind") == "compaction" for m in slot.messages[-2:])

    @pytest.mark.asyncio
    async def test_a_rotation_on_a_backend_with_no_compact_never_offers_it(
        self, state: DashboardState
    ) -> None:
        """On a backend with no ``/compact`` (deepseek) a rotation's restart reports
        ``restarted_uncompactable``. A successor that started still reads as the
        rotation; one that did not start gets the uncompactable failure line, which
        offers no ``/compact``."""
        from kiro_crew.dashboard.state_parts.session_events import (
            _AUTO_RESTART_UNCOMPACTABLE_FAILED_NOTICE,
        )

        slot = state.get_or_create_slot("chat-1")
        cb = self._captured_callback(state)

        for success in (True, False):
            await cb(
                "dashboard:chat-1",
                70.0,
                success=success,
                outcome="restarted_uncompactable",
                method="soft",
            )

        rotated, failed = [m["content"] for m in slot.messages[-2:]]
        assert "Session rotated (soft)" in rotated
        assert failed == _AUTO_RESTART_UNCOMPACTABLE_FAILED_NOTICE.format(pct=70.0)
        assert "/compact" not in failed

    @pytest.mark.asyncio
    async def test_every_notice_a_rotation_posts_is_marked_and_a_native_one_is_not(
        self, state: DashboardState
    ) -> None:
        """The successor's replay leaves a rotation's notices out while a rotation
        method is configured; it finds them by this marker. A native notice
        carries none, so it replays as before."""
        from kiro_crew.session_compaction_methods import (
            ROTATION_NOTICE_META_KEY,
            is_rotation_notice,
        )

        slot = state.get_or_create_slot("chat-1")
        cb = self._captured_callback(state)

        await cb("dashboard:chat-1", 70.0, success=True, outcome="recycled", method="soft")
        await cb("dashboard:chat-1", 70.0, success=False, outcome="cancelled", method="soft")
        await cb("dashboard:chat-1", 70.0, success=False, method="soft")
        await cb("dashboard:chat-1", 70.0, success=True, method="native")
        await cb("dashboard:chat-1", 70.0, success=False, outcome="recycled", method="native")

        marks = [m.get("meta", {}).get(ROTATION_NOTICE_META_KEY) for m in slot.messages[-5:]]
        assert marks == ["soft", "soft", "soft", None, None]
        assert all(m.get("meta", {}).get("kind") == "compaction" for m in slot.messages[-5:])
        # The rows the dashboard writes are the rows the replay's predicate
        # leaves out: the shape check and the writer cannot drift apart.
        assert [is_rotation_notice(m) for m in slot.messages[-5:]] == [
            True,
            True,
            True,
            False,
            False,
        ]

    @pytest.mark.asyncio
    async def test_a_native_transcript_replays_as_main_does(self, state: DashboardState) -> None:
        """A config that never sets ``soft`` writes only native notices, its
        waiting notice included, and none carries the rotation marker. Its replay
        is main's: every row admitted in order, the newest whole, nothing clipped."""
        from kiro_crew import context as ctx
        from kiro_crew.session_compaction_methods import ROTATION_NOTICE_META_KEY

        slot = state.get_or_create_slot("chat-1")
        cb = self._captured_callback(state)
        slot.append("user", "earlier question")
        slot.append("assistant", "y" * 40_000)
        await cb(
            "dashboard:chat-1",
            70.0,
            success=False,
            outcome="waiting_for_subagents",
            method="native",
        )
        await cb("dashboard:chat-1", 70.0, success=True, method="native")
        rows = slot.messages[-4:]
        assert [m.get("meta", {}).get(ROTATION_NOTICE_META_KEY) for m in rows] == [None] * 4

        replay = ctx.build_session_replay(None, "dashboard:chat-1", pending_messages=rows)

        main = "\n\n".join(f"{m['role'].title()}: {m['content']}" for m in rows)
        assert replay == main.translate(ctx._MULTIBYTE_TABLE)

    def _task_review_tab(self, state: DashboardState, monkeypatch, method: str | None):
        """A task-review tab the dashboard really published, with the manager's
        ``session.compaction_method`` pinned to *method* (``None`` leaves the
        manager double without a config). Returns its key, slot, the
        ``broadcast_context_usage`` spy and both callbacks."""
        from types import SimpleNamespace

        from kiro_crew import session_surface
        from kiro_crew.dashboard.chat_utils_slots import _sync_dashboard_slots

        monkeypatch.setattr(session_surface, "_dashboard_surfaced", frozenset())
        monkeypatch.setattr(session_surface, "_dashboard_tabs", frozenset())
        key = "taskrunner:task-7:chat:tok7"
        slot = state.get_or_create_slot("task-review-tok7", linked_session_key=key)
        _sync_dashboard_slots(state)
        if method is not None:
            state.sessions._cfg = SimpleNamespace(session=SimpleNamespace(compaction_method=method))
        broadcast = MagicMock()
        monkeypatch.setattr(state, "broadcast_context_usage", broadcast)
        cb = self._captured_callback(state)
        on_compacting = state.sessions.set_compacting_callback.call_args[0][0]
        return key, slot, broadcast, cb, on_compacting

    @pytest.mark.asyncio
    async def test_with_soft_a_rotation_reaches_a_task_review_tab(
        self, state: DashboardState, monkeypatch
    ) -> None:
        """A task-review tab is named ``task-review-<token>`` and linked to the
        ``taskrunner:`` key minted for it, which no routing of that key spells.
        The seed probe lets it rotate, so with ``soft`` set the rotation's
        waiting, cancelled and rotated notices, the context-bar reset and the
        compacting state reach that tab, where every session notice for its key
        lands (``_displaying_slot``)."""
        from kiro_crew.dashboard.compaction_seed import supports_seed

        key, slot, broadcast, cb, on_compacting = self._task_review_tab(state, monkeypatch, "soft")

        assert supports_seed(state, key) is True
        on_compacting(key, True)
        await cb(key, 70.0, success=False, outcome="waiting_for_subagents", method="soft")
        await cb(key, 70.0, success=False, outcome="cancelled", method="soft")
        await cb(key, 70.0, success=True, outcome="recycled", method="soft")

        assert slot._compacting is True
        waiting, cancelled, rotated = [m["content"] for m in slot.messages[-3:]]
        assert "waiting for its sub-agents to finish before it rotates (soft)" in waiting
        assert "before it rotated the session (soft)" in cancelled
        assert "Session rotated (soft)" in rotated
        broadcast.assert_called_once_with(slot.key, {"slot": slot.key, "pct": 0.0, "reset": True})

    @pytest.mark.asyncio
    async def test_a_rotation_keeps_its_task_review_tab_when_native_is_set_while_it_runs(
        self, state: DashboardState, monkeypatch
    ) -> None:
        """``soft`` rotated the session, but the method was set back to ``native``
        before the rotation ended. The task-review tab still gets the rotated
        notice and the context-bar reset, because the callback names the method
        that ran."""
        key, slot, broadcast, cb, on_compacting = self._task_review_tab(state, monkeypatch, "soft")

        on_compacting(key, True)
        state.sessions._cfg.session.compaction_method = "native"
        await cb(key, 70.0, success=True, outcome="recycled", method="soft")
        on_compacting(key, False)

        assert "Session rotated (soft)" in slot.messages[-1]["content"]
        assert slot._compacting is False
        broadcast.assert_called_once_with(slot.key, {"slot": slot.key, "pct": 0.0, "reset": True})

    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", ["native", None])
    async def test_with_native_a_task_review_tab_reads_as_main_does(
        self, state: DashboardState, monkeypatch, method: str | None
    ) -> None:
        """No rotation method is set, so the task-review tab gets main's ``native``
        notice, context-bar reset and compacting state, found the way main finds
        it (``_displaying_slot``), although the routed slot key names no slot for
        a ``taskrunner:`` chat key."""
        from kiro_crew.dashboard.chat_utils import dashboard_slot_key

        key, slot, broadcast, cb, on_compacting = self._task_review_tab(state, monkeypatch, method)

        assert state.get_slot(dashboard_slot_key(key)) is None
        on_compacting(key, True)
        await cb(key, 70.0, success=True)

        assert slot._compacting is True
        assert slot.messages[-1]["content"].startswith("\U0001f504 Auto-compacted at 70%")
        broadcast.assert_called_once_with(slot.key, {"slot": slot.key, "pct": 0.0, "reset": True})

    @pytest.mark.asyncio
    @pytest.mark.parametrize("changed_to", [None, "native"], ids=["same-method", "method-changed"])
    async def test_a_native_fallback_clears_the_compacting_state_on_the_tab_it_marked(
        self, state: DashboardState, monkeypatch, changed_to: str | None
    ) -> None:
        """``soft`` is set, but this compaction ran ``native`` (the rotation stepped
        aside), so its notice is native's. The end clears the compacting state on
        the task-review tab the start marked, also when ``session.compaction_method``
        changed to ``native`` while the compaction ran."""
        key, slot, _broadcast, cb, on_compacting = self._task_review_tab(state, monkeypatch, "soft")

        on_compacting(key, True)
        assert slot._compacting is True
        await cb(key, 70.0, success=True, method="native")
        if changed_to is not None:
            state.sessions._cfg.session.compaction_method = changed_to
        on_compacting(key, False)

        assert slot._compacting is False
        assert slot.messages[-1]["content"].startswith("\U0001f504 Auto-compacted at 70%")

    @pytest.mark.asyncio
    async def test_a_rotation_waiting_for_sub_agents_is_not_called_a_failure(
        self, state: DashboardState
    ) -> None:
        """A rotation holds for sub-agents that share the process, as a failed
        compaction's restart does, but nothing failed: its notice names the
        rotation and has none of the failure wording."""
        slot = state.get_or_create_slot("chat-1")
        cb = self._captured_callback(state)

        await cb(
            "dashboard:chat-1",
            70.0,
            success=False,
            outcome="waiting_for_subagents",
            method="soft",
        )
        await cb(
            "dashboard:chat-1",
            70.0,
            success=False,
            outcome="waiting_for_subagents",
            method="native",
        )

        rotation, restart = [m["content"] for m in slot.messages[-2:]]
        assert "rotates (soft)" in rotation and "waiting for its sub-agents" in rotation
        assert "failed" not in rotation
        assert restart.startswith("⏸ Context reached 70%."), "the restart line is unchanged"

    @pytest.mark.asyncio
    async def test_a_stop_during_a_rotation_names_the_rotation_not_a_summary(
        self, state: DashboardState
    ) -> None:
        """A forced Stop during a rotation's sub-agent wait settles cancelled. A
        rotation condenses nothing, so its notice names the rotation and carries
        the rotation marker; the native cancelled notice is unchanged."""
        from kiro_crew.session_compaction_methods import ROTATION_NOTICE_META_KEY

        slot = state.get_or_create_slot("chat-1")
        cb = self._captured_callback(state)

        await cb("dashboard:chat-1", 70.0, success=False, outcome="cancelled", method="soft")
        await cb("dashboard:chat-1", 70.0, success=False, outcome="cancelled", method="native")

        rotation, native = slot.messages[-2:]
        assert rotation["content"] == (
            "Stopped: Your forced Stop ended the compaction at 70% before it rotated the "
            "session (soft), so the session was restarted. The conversation above is still "
            "here, and the agent's next reply starts from a recent excerpt of it rather than "
            "the whole thing."
        )
        assert "condensing" not in rotation["content"]
        assert rotation["meta"][ROTATION_NOTICE_META_KEY] == "soft"
        assert native["content"] == (
            "⏹ Your forced Stop ended the compaction (condensing the conversation to free "
            "space) that started at 70% of the context limit, so the session was restarted. "
            "The conversation above is still here, and the agent's next reply starts from a "
            "recent excerpt of it rather than the whole thing."
        )
        assert ROTATION_NOTICE_META_KEY not in native.get("meta", {})

    @pytest.mark.asyncio
    async def test_callback_rounds_pct_in_notice(self, state: DashboardState) -> None:
        """`{pct:.0f}` format keeps the notice terse — 91.7 renders as 92."""
        state.get_or_create_slot("chat-1")
        cb = self._captured_callback(state)

        await cb("dashboard:chat-1", 91.7, success=True)

        added = state.get_slot("chat-1").messages[-1]
        assert "92%" in added["content"]

    @pytest.mark.asyncio
    async def test_an_idle_failure_claims_no_excerpt(self, state: DashboardState) -> None:
        """An idle compaction that failed or reported nothing kept the session as it was."""
        from kiro_crew.dashboard.state_parts.session_events import (
            _AUTO_COMPACT_FAILED_NOTICE,
            _AUTO_COMPACT_IDLE_FAILED_NOTICE,
            _AUTO_RECYCLE_NOTICE,
            _RESTART_MEMORY_TAIL,
        )
        from kiro_crew.session_compaction import (
            COMPACT_OUTCOME_COMPACTED_IDLE,
            COMPACT_OUTCOME_RECYCLED,
        )

        slot = state.get_or_create_slot("chat-1")
        cb = self._captured_callback(state)

        await cb(
            "dashboard:chat-1",
            60.0,
            success=False,
            outcome=COMPACT_OUTCOME_COMPACTED_IDLE,
        )
        failed = slot.messages[-1]["content"]
        assert failed == _AUTO_COMPACT_IDLE_FAILED_NOTICE.format(pct=60)
        assert failed != _AUTO_COMPACT_FAILED_NOTICE.format(pct=60)
        assert _RESTART_MEMORY_TAIL not in failed
        assert "excerpt" not in failed
        assert "nothing was changed" in failed

        # The threshold path's recycle keeps its own notice and the excerpt tail.
        await cb("dashboard:chat-1", 85.0, success=True, outcome=COMPACT_OUTCOME_RECYCLED)
        assert slot.messages[-1]["content"] == _AUTO_RECYCLE_NOTICE.format(pct=85)

    @pytest.mark.asyncio
    async def test_callback_broadcasts_context_usage_reset(self, state: DashboardState) -> None:
        ws = MagicMock(closed=False)
        ws.send_str = AsyncMock()
        state.register_ws(ws)
        state.get_or_create_slot("chat-1")
        cb = self._captured_callback(state)

        await cb("dashboard:chat-1", 92.0, success=True)

        payloads = [json.loads(c.args[0]) for c in ws.send_str.call_args_list]
        context = [p for p in payloads if p.get("type") == "context_usage"]
        assert len(context) == 1
        # reset lets the frontend drop its stored token counts too — they
        # describe the pre-compaction transcript.
        assert context[0]["data"] == {"slot": "chat-1", "pct": 0.0, "reset": True}

    @pytest.mark.asyncio
    async def test_an_idle_failure_keeps_the_context_reading(self, state: DashboardState) -> None:
        """A kept session's usage did not drop, so only real compactions reset the meter."""
        from kiro_crew.session_compaction import (
            COMPACT_OUTCOME_COMPACTED,
            COMPACT_OUTCOME_COMPACTED_IDLE,
        )

        ws = MagicMock(closed=False)
        ws.send_str = AsyncMock()
        state.register_ws(ws)
        state.get_or_create_slot("chat-1")
        state.broadcast_context_usage("chat-1", {"slot": "chat-1", "pct": 61.0})
        stored = dict(state._context_snapshots["chat-1"])
        ws.send_str.reset_mock()
        cb = self._captured_callback(state)

        def resets() -> list[dict]:
            payloads = [json.loads(c.args[0]) for c in ws.send_str.call_args_list]
            return [
                p["data"]
                for p in payloads
                if p.get("type") == "context_usage" and p["data"].get("reset")
            ]

        await cb(
            "dashboard:chat-1",
            61.0,
            success=False,
            outcome=COMPACT_OUTCOME_COMPACTED_IDLE,
        )
        assert resets() == []
        assert state._context_snapshots["chat-1"] == stored

        await cb("dashboard:chat-1", 61.0, success=True, outcome=COMPACT_OUTCOME_COMPACTED_IDLE)
        assert resets() == [{"slot": "chat-1", "pct": 0.0, "reset": True}]

        await cb("dashboard:chat-1", 92.0, success=True, outcome=COMPACT_OUTCOME_COMPACTED)
        assert len(resets()) == 2

    @pytest.mark.asyncio
    async def test_callback_broadcast_runs_even_if_append_fails(
        self, state: DashboardState, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard.state import _ChatSlot

        ws = MagicMock(closed=False)
        ws.send_str = AsyncMock()
        state.register_ws(ws)
        state.get_or_create_slot("chat-1")
        # _ChatSlot uses __slots__, so monkeypatch at the class level.
        monkeypatch.setattr(_ChatSlot, "append", MagicMock(side_effect=RuntimeError("append boom")))
        cb = self._captured_callback(state)

        await cb("dashboard:chat-1", 92.0, success=True)

        payloads = [json.loads(c.args[0]) for c in ws.send_str.call_args_list]
        context = [p for p in payloads if p.get("type") == "context_usage"]
        assert len(context) == 1

    @pytest.mark.asyncio
    async def test_callback_broadcast_failure_does_not_propagate(
        self, state: DashboardState
    ) -> None:
        slot = state.get_or_create_slot("chat-1")
        cb = self._captured_callback(state)
        # Force broadcast to raise — append should still land, callback should return cleanly
        with pytest.MonkeyPatch.context() as mp:

            def boom(*a, **kw):
                raise RuntimeError("ws boom")

            mp.setattr(state, "broadcast_ws", boom)

            await cb("dashboard:chat-1", 92.0, success=True)

        assert slot.messages[-1]["role"] == "assistant"


def test_folder_breadcrumb_walks_full_ancestry(state):
    state._folders = [
        {"id": "a", "name": "KiroCrew", "parent_id": ""},
        {"id": "b", "name": "Backend", "parent_id": "a"},
        {"id": "c", "name": "auth-refactor", "parent_id": "b"},
    ]
    assert state.folder_breadcrumb("c") == "KiroCrew › Backend › auth-refactor"


def test_folder_breadcrumb_single_root(state):
    state._folders = [{"id": "a", "name": "KiroCrew", "parent_id": ""}]
    assert state.folder_breadcrumb("a") == "KiroCrew"


def test_folder_breadcrumb_empty_or_unknown_id(state):
    state._folders = [{"id": "a", "name": "KiroCrew", "parent_id": ""}]
    assert state.folder_breadcrumb("") == ""
    assert state.folder_breadcrumb("missing") == ""


def test_folder_breadcrumb_dangling_parent(state):
    # parent_id points at a folder that does not exist — walk stops gracefully.
    state._folders = [{"id": "b", "name": "Backend", "parent_id": "gone"}]
    assert state.folder_breadcrumb("b") == "Backend"


def test_folder_breadcrumb_cycle_safe(state):
    state._folders = [
        {"id": "a", "name": "A", "parent_id": "b"},
        {"id": "b", "name": "B", "parent_id": "a"},
    ]
    # No infinite loop; each visited once.
    assert state.folder_breadcrumb("a") == "B › A"


class TestOwnerSourceStatusTransport:
    def test_public_repo_status_rides_general_frame_owner_gets_full(
        self, state: DashboardState, monkeypatch
    ) -> None:
        source_url = "https://github.com/acme/repo/pull/12"

        # A REAL slot carrying the link, so the audience views are derived the
        # way production derives them: one serialization pass, then only the
        # ``source_links`` field re-projected per audience. The chip-status cache,
        # repo visibility and the SEL audit writers are stubbed at their seams;
        # this fixture treats the repo as KNOWN public, so the dashboard-user
        # view shows status alongside the owner view.
        slot = state.get_or_create_slot("chat-1")
        slot.append("assistant", f"opened {source_url}", "msg")
        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.source_providers._session_card_chips_snapshot",
            True,
        )
        monkeypatch.setattr(
            "kiro_crew.dashboard.state._cached_check_status",
            lambda url: {"ci": "passed", "state": "OPEN"} if url == source_url else None,
        )
        monkeypatch.setattr("kiro_crew.dashboard.state._repo_is_public", lambda url: True)
        monkeypatch.setattr(
            "kiro_crew.dashboard.state._audit_public_status_grant", lambda url: None
        )
        monkeypatch.setattr(
            "kiro_crew.dashboard.state._audit_public_status_denied", lambda url: None
        )
        monkeypatch.setattr(state, "is_yolo_active", lambda: False)
        sent: list[tuple[object, dict]] = []
        monkeypatch.setattr(
            state,
            "_spawn_ws_send",
            lambda client, message: sent.append((client, json.loads(message))),
        )

        class _FakeWs:
            def __init__(self, *, dashboard_user: bool) -> None:
                self.closed = False
                self._flags = {"_is_dashboard_user": dashboard_user}

            def get(self, key, default=None):
                return self._flags.get(key, default)

        dash_ws = _FakeWs(dashboard_user=True)
        owner_ws = _FakeWs(dashboard_user=True)
        state.register_ws(dash_ws)
        state.register_ws(owner_ws, owner=True)
        sse_queue = state.register_sse()

        state.push_slots_update()

        # SSE carries the BARE list: the SSE queue has NO per-app filtering, so
        # status must never ride it (an app token on /api/stream
        # would otherwise receive credential-backed chip status). The enriched
        # list is carried separately in `_slots_list_ws` for the WS path only.
        sse_note = sse_queue.get_nowait()
        assert all(
            "ci" not in link for row in sse_note["_slots_list"] for link in row["source_links"]
        )
        assert "state" not in sse_note["_slots_list"][0]["source_links"][0]
        # The enriched WS-only list DOES carry status (delivered to WS
        # dashboard-user sockets, re-filtered for app tokens in
        # `_serialize_for_client`).
        assert sse_note["_slots_list_ws"][0]["source_links"][0]["ci"] == "passed"
        assert sse_note["_slots_list_ws"][0]["source_links"][0]["state"] == "OPEN"

        dash_messages = [message for client, message in sent if client is dash_ws]
        owner_messages = [message for client, message in sent if client is owner_ws]
        # Dashboard user (non-owner): the single general frame carries public-repo
        # status. `_send_ws_all` delivers exactly one `slots` frame to it.
        assert len(dash_messages) == 1
        assert dash_messages[0]["data"][0]["source_links"][0]["ci"] == "passed"
        assert dash_messages[0]["data"][0]["source_links"][0]["state"] == "OPEN"
        # Owner: EXACTLY ONE frame (the enriched owner frame). `_send_ws_all`
        # skips owner sockets for `slots`, so the generic frame no
        # longer backstops an owner; the owner frame is its only one and carries
        # full status.
        assert len(owner_messages) == 1
        assert owner_messages[0]["data"][0]["source_links"][0]["ci"] == "passed"
        assert owner_messages[0]["data"][0]["source_links"][0]["state"] == "OPEN"
        # Both frames come from `_slots_ws_frame`, so they must carry the SAME
        # envelope keys — asserted as set equality so a key added to one site and
        # not the other fails here instead of silently depriving an owner window.
        assert set(owner_messages[0]) == set(dash_messages[0])
        assert owner_messages[0]["folders"] == dash_messages[0]["folders"]
        assert (
            owner_messages[0]["gitlabHostsGeneration"] == dash_messages[0]["gitlabHostsGeneration"]
        )
        assert isinstance(owner_messages[0]["governanceGeneration"], int)
        assert owner_messages[0]["governanceGeneration"] == dash_messages[0]["governanceGeneration"]

    def test_broadcast_serializes_each_slot_once_and_views_match_full_passes(
        self, state: DashboardState, monkeypatch
    ) -> None:
        """The three audience frames come from ONE ``to_dict`` per slot.

        A pass per audience costs ~600 ms on the event loop for a real sidebar, read as
        ``loop_lag`` pressure. The derived views must equal a full per-audience pass.
        """
        from kiro_crew.dashboard.state import _ChatSlot

        public_url = "https://github.com/acme/public/pull/1"
        private_url = "https://github.com/acme/private/pull/2"
        slot_a = state.get_or_create_slot("chat-a")
        slot_a.append("assistant", f"opened {public_url}", "msg")
        slot_b = state.get_or_create_slot("chat-b")
        slot_b.append("assistant", f"opened {private_url} [OPTIONS: yes | no]", "msg")
        state.get_or_create_slot("chat-c")  # no links at all
        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.source_providers._session_card_chips_snapshot",
            True,
        )
        monkeypatch.setattr(
            "kiro_crew.dashboard.state._cached_check_status",
            lambda url: {"ci": "passed", "state": "OPEN"},
        )
        monkeypatch.setattr(
            "kiro_crew.dashboard.state._repo_is_public", lambda url: url == public_url
        )
        monkeypatch.setattr(
            "kiro_crew.dashboard.state._audit_public_status_grant", lambda url: None
        )
        monkeypatch.setattr(
            "kiro_crew.dashboard.state._audit_public_status_denied", lambda url: None
        )
        monkeypatch.setattr(state, "is_yolo_active", lambda: False)
        monkeypatch.setattr(state, "_spawn_ws_send", lambda client, message: None)

        # Reference: what three independent full passes produce.
        expect_bare = state.serialize_slots()
        expect_ws = state.serialize_slots(dashboard_user=True)
        expect_owner = state.serialize_slots(include_check_status=True)
        # Quick check on the fixture: the audiences really do differ, so equality
        # below is not vacuous.
        by_key = {d["key"]: d for d in expect_owner}
        assert by_key["chat-b"]["source_links"][0]["ci"] == "passed"
        assert "ci" not in {d["key"]: d for d in expect_ws}["chat-b"]["source_links"][0]
        assert "ci" in {d["key"]: d for d in expect_ws}["chat-a"]["source_links"][0]
        assert "ci" not in {d["key"]: d for d in expect_bare}["chat-a"]["source_links"][0]

        calls: list[str] = []
        real_to_dict = _ChatSlot.to_dict

        def counting_to_dict(self, **kwargs):
            calls.append(self.key)
            return real_to_dict(self, **kwargs)

        monkeypatch.setattr(_ChatSlot, "to_dict", counting_to_dict)

        bare, ws, owner = state.serialize_slot_views(owner=True)
        assert sorted(calls) == ["chat-a", "chat-b", "chat-c"]
        assert bare == expect_bare
        assert ws == expect_ws
        assert owner == expect_owner

        # No owner socket: the owner view is not built, and still one pass.
        calls.clear()
        bare2, ws2, owner2 = state.serialize_slot_views(owner=False)
        assert sorted(calls) == ["chat-a", "chat-b", "chat-c"]
        assert owner2 is None
        assert (bare2, ws2) == (expect_bare, expect_ws)

        # The broadcast itself goes through the single pass, with owner sockets
        # registered.
        class _FakeWs:
            closed = False

            def get(self, key, default=None):
                return {"_is_dashboard_user": True}.get(key, default)

        state.register_ws(_FakeWs(), owner=True)
        calls.clear()
        state.push_slots_update()
        assert sorted(calls) == ["chat-a", "chat-b", "chat-c"]

    def test_reproject_carries_over_payloads_without_a_live_slot(
        self, state: DashboardState
    ) -> None:
        """A payload whose key is not a registered slot is passed through as-is.

        Covers a slot closed between serialization and re-projection, and the
        test fixtures that stub ``serialize_slots`` with bare dicts.
        """
        payloads = [{"key": "ghost", "source_links": [{"url": "x"}]}, {"key": "nolinks"}]
        assert state._reproject_slots(payloads, dashboard_user=True) == payloads
        assert state._reproject_slots(payloads, include_check_status=True) == payloads

    def test_owner_sockets_still_receive_non_slot_broadcasts(
        self, state: DashboardState, monkeypatch
    ) -> None:
        """The `slots` exclusion must not silence an owner socket generally.

        Owner sockets get `slots` twice, so only that type is skipped. Other types have
        no owner-specific frame, so a skip keyed on the socket would drop them silently.
        """
        sent: list[tuple[object, dict]] = []
        monkeypatch.setattr(
            state,
            "_spawn_ws_send",
            lambda client, message: sent.append((client, json.loads(message))),
        )
        owner_ws = MagicMock(closed=False)
        state.register_ws(owner_ws, owner=True)

        state._broadcast({"_type": "refresh", "kinds": "crons,agents"})

        owner_messages = [message for client, message in sent if client is owner_ws]
        assert len(owner_messages) == 1
        assert owner_messages[0]["type"] == "refresh"
        assert owner_messages[0]["data"]["kinds"] == ["crons", "agents"]

    def test_app_token_frame_is_stripped_of_chip_status(self) -> None:
        # The per-app filter must remove credential-backed chip status even when
        # the general list carries it (widened for dashboard users). Slot
        # metadata stays; ci/state/mergeable go.
        from kiro_crew.dashboard.ws_event_scope import _strip_source_link_status

        slot = {
            "key": "chat-1",
            "source_links": [
                {
                    "url": "https://github.com/acme/repo/pull/12",
                    "provider": "github",
                    "number": 12,
                    "ci": "passed",
                    "state": "merged",
                    "mergeable": "MERGEABLE",
                    "mergeStateStatus": "CLEAN",
                }
            ],
        }
        cleaned = _strip_source_link_status(slot)
        link = cleaned["source_links"][0]
        assert link["url"].endswith("/pull/12")
        assert link["number"] == 12
        for k in ("ci", "state", "mergeable", "mergeStateStatus"):
            assert k not in link
        # A slot with no status is returned unchanged (identity, no copy).
        bare = {"key": "c", "source_links": [{"url": "u", "number": 1}]}
        assert _strip_source_link_status(bare) is bare

    @pytest.mark.parametrize(
        ("claims", "owner_request"),
        [
            ({"user": "U_OWNER", "app": ""}, True),
            ({"user": "U_OTHER", "app": ""}, False),
            ({"user": "U_OWNER", "app": "source-app"}, False),
        ],
    )
    @pytest.mark.asyncio
    async def test_websocket_initial_status_and_refresh_are_owner_only(
        self, monkeypatch, claims, owner_request
    ) -> None:
        from kiro_crew.dashboard import ws as dashboard_ws
        from kiro_crew.dashboard import ws_event_scope
        from kiro_crew.dashboard.handlers import source_providers

        # An app token only exists for an INSTALLED, enabled app, so that is the
        # world this test runs in. The connect path resolves enablement off-loop
        # and refuses a disabled app outright; without this the synthetic
        # ``source-app`` (absent from the real installed.json) would be rejected
        # before the initial status push this test is about.
        monkeypatch.setattr(ws_event_scope, "is_app_enabled", lambda _name: True)
        monkeypatch.setattr(ws_event_scope, "get_app_manifest", lambda _name: None)
        # The connect read PRIMES the process-wide cache, so give it a throwaway
        # dict -- monkeypatch restores the real one and no entry leaks into a
        # later test that shares the app name.
        monkeypatch.setattr(ws_event_scope, "_declared_cache", {})

        source_url = "https://github.com/acme/repo/pull/12"

        def serialize_slots(
            *, include_check_status: bool = False, dashboard_user: bool = False
        ) -> list[dict]:
            link = {"url": source_url, "provider": "github", "number": 12}
            # This connect test seeds no repo visibility, so a dashboard user
            # fails closed to a bare chip (only the owner opt-in carries status).
            if include_check_status:
                link.update({"ci": "passed", "state": "OPEN"})
            return [{"key": "chat-1", "source_links": [link]}]

        state = MagicMock()
        state.owner_id = "U_OWNER"
        state.serialize_slots.side_effect = serialize_slots
        state.send_members_subscribed = AsyncMock()
        state._yolo = False
        # Real folder list (a MagicMock attr would coerce to [] via
        # _safe_folder_tree); lets the dashboard-user branch below assert the
        # connect-time frame carries the folder tree — the frame that fixes the
        # first-paint flicker.
        state._folders = [{"id": "f1", "name": "Work", "order": 0}]
        # The snapshot is really dumped now (offender-note seam), so every
        # frame field must be JSON-serializable — a bare MagicMock return
        # value does not slip through a fake send_json unserialized.
        state.folders_generation.return_value = 7
        state.tags_generation.return_value = 7

        class Request(dict):
            def __init__(self) -> None:
                super().__init__(claims)
                # Mirror the auth middleware: it sets this POSITIVE flag so the
                # WS layer never infers trust from a falsy app claim.
                self.setdefault("is_dashboard_user", not self.get("app"))
                self.app = {"state": state}

        class FakeWebSocket:
            def __init__(self) -> None:
                self.closed = True
                self.sent: list[dict] = []
                # api_ws stores scope state on the socket via item assignment;
                # flag as a dashboard user so the WS scope gate passes through.
                self._flags: dict = {"_is_dashboard_user": True}

            def __setitem__(self, key: str, value) -> None:
                self._flags[key] = value

            def __getitem__(self, key: str):
                return self._flags[key]

            def get(self, key: str, default=None):
                return self._flags.get(key, default)

            async def prepare(self, request) -> None:
                return None

            async def send_json(self, payload: dict) -> None:
                self.sent.append(payload)

            async def send_str(self, payload: str) -> None:
                # Connect snapshot sends a pre-dumped string (offender-note
                # seam); parse back so assertions keep reading dict frames.
                self.sent.append(json.loads(payload))

            def __aiter__(self):
                return self

            async def __anext__(self):
                raise StopAsyncIteration

        fake_ws = FakeWebSocket()
        refresh = MagicMock()
        vis_refresh = MagicMock()
        monkeypatch.setattr(dashboard_ws, "_check_ws_origin", lambda request: None)
        monkeypatch.setattr(dashboard_ws, "LagTolerantWebSocketResponse", lambda **kwargs: fake_ws)
        monkeypatch.setattr(source_providers, "schedule_check_refresh", refresh)
        monkeypatch.setattr(source_providers, "schedule_visibility_refresh", vis_refresh)

        result = await dashboard_ws.api_ws(Request())  # type: ignore[arg-type]
        await asyncio.sleep(0)

        if not owner_request and not claims.get("app"):
            # A dashboard session that is neither the owner nor a teammate is
            # refused before the upgrade: no socket, no frame, and no provider
            # work, since both refreshes run the operator's credentials.
            assert result is not fake_ws
            assert result.status == 403
            assert json.loads(result.body)["code"] == "owner_only"
            state.register_ws.assert_not_called()
            refresh.assert_not_called()
            vis_refresh.assert_not_called()
            return
        assert result is fake_ws
        state.register_ws.assert_called_once_with(fake_ws, owner=owner_request)
        initial_frame = fake_ws.sent[0]
        initial_slots = initial_frame["data"]
        if owner_request:
            assert initial_slots[0]["source_links"][0]["ci"] == "passed"
            refresh.assert_called_once_with([source_url], state.push_slots_update)
            vis_refresh.assert_called_once_with([source_url], state.push_slots_update)
            # The connect-time frame is what populates the sidebar on a cold
            # load, so a dashboard user MUST receive the folder tree here — this
            # is the frame that fixes the first-paint flicker.
            assert initial_frame["folders"] == [{"id": "f1", "name": "Work", "order": 0}]
        else:
            # App token: the per-app WS scope gate filters the initial push, so
            # an app that declared no slots:* scope sees no slots at all — a
            # stronger guarantee than merely withholding check status. No
            # provider work is scheduled for it.
            assert initial_slots == []
            refresh.assert_not_called()
            vis_refresh.assert_not_called()
            # Folders never ride an app-token frame (apps don't render the tree).
            assert "folders" not in initial_frame
        state.unregister_ws.assert_called_once_with(fake_ws)

    @pytest.mark.asyncio
    async def test_non_owner_status_refresh_only_for_confirmed_public(self, monkeypatch) -> None:
        """A non-owner dashboard connection drives NEITHER a status refresh NOR
        a visibility probe, even when a confirmed-public repo is present — both
        run the operator's credentials, so only the owner's connection may
        trigger them. A session that is neither the owner nor a teammate is
        refused before the upgrade, so it never reaches either."""
        from kiro_crew.dashboard import ws as dashboard_ws
        from kiro_crew.dashboard import ws_event_scope
        from kiro_crew.dashboard.handlers import source_providers

        monkeypatch.setattr(ws_event_scope, "is_app_enabled", lambda _name: True)
        monkeypatch.setattr(ws_event_scope, "get_app_manifest", lambda _name: None)
        monkeypatch.setattr(ws_event_scope, "_declared_cache", {})

        public_url = "https://github.com/acme/public/pull/1"
        private_url = "https://github.com/acme/private/pull/2"

        def serialize_slots(
            *, include_check_status: bool = False, dashboard_user: bool = False
        ) -> list[dict]:
            return [
                {
                    "key": "chat-1",
                    "source_links": [
                        {"url": public_url, "provider": "github", "number": 1},
                        {"url": private_url, "provider": "github", "number": 2},
                    ],
                }
            ]

        state = MagicMock()
        state.owner_id = "U_OWNER"
        state.serialize_slots.side_effect = serialize_slots
        state._yolo = False
        state._folders = []

        class Request(dict):
            def __init__(self) -> None:
                super().__init__({"user": "U_OTHER", "app": ""})
                self.setdefault("is_dashboard_user", True)
                self.app = {"state": state}

        class FakeWebSocket:
            def __init__(self) -> None:
                self.closed = True
                self.sent: list[dict] = []
                self._flags: dict = {"_is_dashboard_user": True}

            def __setitem__(self, key: str, value) -> None:
                self._flags[key] = value

            def __getitem__(self, key: str):
                return self._flags[key]

            def get(self, key: str, default=None):
                return self._flags.get(key, default)

            async def prepare(self, request) -> None:
                return None

            async def send_json(self, payload: dict) -> None:
                self.sent.append(payload)

            async def send_str(self, payload: str) -> None:
                # Connect snapshot sends a pre-dumped string (offender-note
                # seam); parse back so assertions keep reading dict frames.
                self.sent.append(json.loads(payload))

            def __aiter__(self):
                return self

            async def __anext__(self):
                raise StopAsyncIteration

        fake_ws = FakeWebSocket()
        refresh = MagicMock()
        vis_refresh = MagicMock()
        monkeypatch.setattr(dashboard_ws, "_check_ws_origin", lambda request: None)
        monkeypatch.setattr(dashboard_ws, "LagTolerantWebSocketResponse", lambda **kwargs: fake_ws)
        monkeypatch.setattr(source_providers, "schedule_check_refresh", refresh)
        monkeypatch.setattr(source_providers, "schedule_visibility_refresh", vis_refresh)

        result = await dashboard_ws.api_ws(Request())  # type: ignore[arg-type]
        await asyncio.sleep(0)

        assert result is not fake_ws and result.status == 403
        state.register_ws.assert_not_called()
        # Owner-only model: a non-owner triggers NO provider work at all — not a
        # status refresh and not a visibility probe — regardless of whether a
        # repo would read public. The owner's connection populates the caches.
        vis_refresh.assert_not_called()
        refresh.assert_not_called()
