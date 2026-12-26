from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew import mcp_core, session_directive
from kiro_crew.context_assembly import turn
from kiro_crew.dashboard import chat_persistence
from kiro_crew.dashboard import session_directive_apply as sda
from kiro_crew.dashboard.session_directive_apply_slot import (
    CREW_MODE_ALREADY_OFFERED,
    CREW_MODE_ALREADY_ON,
    CREW_MODE_DELIVERY_FAILED,
    CREW_MODE_NOT_DELIVERED,
    CREW_MODE_NOT_SAVED,
    CREW_MODE_SENT,
)

KEY = "dashboard:crew-offer"


@pytest.fixture(autouse=True)
def _no_live_gateway():
    from kiro_crew.mcp_tools import control

    with patch.object(control.mcp_core, "_post", return_value=None):
        yield


def _slot(**over: object) -> SimpleNamespace:
    fields = {"key": KEY, "agent": "kirocrew", "crew_mode_offered": False}
    fields.update(over)
    return SimpleNamespace(**fields)


class _Recorder:
    def __init__(self, *, clients: int = 1, saves: list[bool] | None = None) -> None:
        self.events: list[tuple[str, object]] = []
        self.kwargs: list[dict] = []
        self.clients = clients
        self.saves = list(saves or [])

    async def save(self, state, slot, **kwargs):
        self.events.append(("save", slot.crew_mode_offered))
        self.kwargs.append(kwargs)
        await asyncio.sleep(0)
        return self.saves.pop(0) if self.saves else True

    async def deliver(self, kind, payload):
        self.events.append(("deliver", (kind, payload["slot"])))
        return self.clients


def _wire(monkeypatch, recorder: _Recorder) -> SimpleNamespace:
    monkeypatch.setattr(chat_persistence, "save_slot_off_loop", recorder.save)
    return SimpleNamespace(deliver_ws_owners=recorder.deliver)


async def _apply(state, slot, *, person: bool = True, session_key: str = KEY) -> str:
    return await sda.apply_session_directive(
        state, slot, session_key, "suggest_crew_mode", {}, producer_is_user_facing=person
    )


class TestTool:
    def test_returns_an_empty_payload(self):
        result = mcp_core._call_tool_inner("suggest_crew_mode", {})
        assert session_directive.decode(result, "suggest_crew_mode") == {}

    def test_listed_with_no_parameters(self):
        descriptor = next(t for t in mcp_core._list_tools() if t["name"] == "suggest_crew_mode")
        assert descriptor["inputSchema"]["properties"] == {}
        assert "Never switch the chat yourself" in descriptor["description"]

    def test_the_reply_does_not_promise_the_card(self):
        human = session_directive.strip_marker(mcp_core._call_tool_inner("suggest_crew_mode", {}))
        assert "do not assume the person saw it" in human
        assert "never switch it yourself" in human


class TestApplier:
    @pytest.mark.asyncio
    async def test_sent_saves_the_offer_before_the_card(self, monkeypatch):
        recorder = _Recorder()
        slot = _slot()
        result = await _apply(_wire(monkeypatch, recorder), slot)
        assert result == CREW_MODE_SENT
        assert slot.crew_mode_offered is True
        assert recorder.events == [("save", True), ("deliver", ("crew_mode_suggestion", KEY))]

    @pytest.mark.asyncio
    async def test_a_second_call_is_already_offered(self, monkeypatch):
        recorder = _Recorder()
        state = _wire(monkeypatch, recorder)
        slot = _slot()
        await _apply(state, slot)
        recorder.events.clear()
        assert await _apply(state, slot) == CREW_MODE_ALREADY_OFFERED
        assert recorder.events == []

    @pytest.mark.asyncio
    async def test_two_calls_in_one_turn_send_one_card(self, monkeypatch):
        recorder = _Recorder()
        state = _wire(monkeypatch, recorder)
        slot = _slot()
        results = await asyncio.gather(_apply(state, slot), _apply(state, slot))
        assert results == [CREW_MODE_SENT, CREW_MODE_ALREADY_OFFERED]
        assert recorder.events == [("save", True), ("deliver", ("crew_mode_suggestion", KEY))]

    @pytest.mark.asyncio
    async def test_a_conductor_mode_chat_is_told_so_first(self, monkeypatch):
        recorder = _Recorder()
        state = _wire(monkeypatch, recorder)
        for offered in (False, True):
            slot = _slot(agent="kirocrew-conductor", crew_mode_agent="kirocrew-conductor")
            slot.crew_mode_offered = offered
            assert await _apply(state, slot) == CREW_MODE_ALREADY_ON
            assert slot.crew_mode_offered is offered
        assert recorder.events == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failure", ["refused", "raised"])
    async def test_a_failed_save_sends_nothing_and_keeps_the_offer(self, monkeypatch, failure):
        recorder = _Recorder(saves=[False])
        state = _wire(monkeypatch, recorder)
        if failure == "raised":

            async def boom(state, slot, **kwargs):
                recorder.events.append(("save", slot.crew_mode_offered))
                raise OSError("disk full")

            monkeypatch.setattr(chat_persistence, "save_slot_off_loop", boom)
        slot = _slot()
        assert await _apply(state, slot) == CREW_MODE_NOT_SAVED
        assert slot.crew_mode_offered is False
        assert recorder.events == [("save", True)]

    @pytest.mark.asyncio
    async def test_a_state_with_no_owner_channel_never_spends_the_offer(self, monkeypatch):
        recorder = _Recorder()
        monkeypatch.setattr(chat_persistence, "save_slot_off_loop", recorder.save)
        slot = _slot()
        assert await _apply(SimpleNamespace(), slot) == CREW_MODE_NOT_DELIVERED
        assert slot.crew_mode_offered is False
        assert recorder.events == []

    @pytest.mark.asyncio
    async def test_no_client_gives_the_offer_back_on_disk(self, monkeypatch):
        recorder = _Recorder(clients=0)
        slot = _slot()
        assert await _apply(_wire(monkeypatch, recorder), slot) == CREW_MODE_NOT_DELIVERED
        assert slot.crew_mode_offered is False
        assert recorder.events == [
            ("save", True),
            ("deliver", ("crew_mode_suggestion", KEY)),
            ("save", False),
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failure", ["refused", "raised"])
    async def test_a_failed_restore_keeps_the_offer_spent(self, monkeypatch, failure):
        recorder = _Recorder(clients=0, saves=[True, False] if failure == "refused" else [])
        state = _wire(monkeypatch, recorder)
        if failure == "raised":

            async def second_raises(state, slot, **kwargs):
                recorder.events.append(("save", slot.crew_mode_offered))
                recorder.kwargs.append(kwargs)
                if len(recorder.kwargs) == 2:
                    raise OSError("disk full")
                return True

            monkeypatch.setattr(chat_persistence, "save_slot_off_loop", second_raises)
        slot = _slot()
        assert await _apply(state, slot) == CREW_MODE_NOT_DELIVERED
        assert slot.crew_mode_offered is True
        assert recorder.events == [
            ("save", True),
            ("deliver", ("crew_mode_suggestion", KEY)),
            ("save", False),
        ]
        assert recorder.kwargs[1] == {"force": True, "best_effort": False}

    @pytest.mark.asyncio
    async def test_a_delivery_that_raises_spends_the_offer(self, monkeypatch):
        recorder = _Recorder()
        state = _wire(monkeypatch, recorder)

        async def boom(kind, payload):
            raise RuntimeError("socket closed")

        state.deliver_ws_owners = boom
        slot = _slot()
        assert await _apply(state, slot) == CREW_MODE_DELIVERY_FAILED
        assert slot.crew_mode_offered is True
        assert recorder.events == [("save", True)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "case, answer, outcome",
        [
            ("sent", CREW_MODE_SENT, "success"),
            ("offered", CREW_MODE_ALREADY_OFFERED, "success"),
            ("on", CREW_MODE_ALREADY_ON, "success"),
            ("not_saved", CREW_MODE_NOT_SAVED, "error"),
            ("not_delivered", CREW_MODE_NOT_DELIVERED, "success"),
            ("delivery_failed", CREW_MODE_DELIVERY_FAILED, "error"),
        ],
    )
    async def test_every_answer_writes_one_audit_row(self, monkeypatch, case, answer, outcome):
        recorder = _Recorder(
            clients=0 if case == "not_delivered" else 1,
            saves=[False] if case == "not_saved" else [],
        )
        state = _wire(monkeypatch, recorder)
        if case == "delivery_failed":

            async def boom(kind, payload):
                raise RuntimeError("socket closed")

            state.deliver_ws_owners = boom
        slot = _slot(crew_mode_offered=case == "offered")
        if case == "on":
            slot = _slot(agent="kirocrew-conductor", crew_mode_agent="kirocrew-conductor")
        rows = []
        monkeypatch.setattr(sda, "_audit", lambda key, kind, out: rows.append((kind, out)))
        assert await _apply(state, slot) == answer
        assert rows == [("suggest_crew_mode", outcome)]


class TestWhoMayRaiseIt:
    @pytest.mark.asyncio
    async def test_a_turn_no_person_sent_is_refused_with_the_tab_open(self, monkeypatch):
        recorder = _Recorder()
        state = _wire(monkeypatch, recorder)
        monkeypatch.setattr(sda, "_surface_arm_refusal", lambda *a, **k: None)
        slot = _slot()
        result = await _apply(state, slot, person=False)
        assert "only works from a turn a person sent" in result
        assert slot.crew_mode_offered is False
        assert recorder.events == []

    @pytest.mark.asyncio
    async def test_a_turn_with_no_slot_is_refused(self):
        result = await _apply(None, None, session_key="slack:C1:1.0")
        assert result.startswith("Error: suggest_crew_mode only works from a dashboard chat")


@pytest.mark.parametrize("person", [True, False], ids=["person-turn", "automation-turn"])
def test_the_guidance_line_follows_who_sent_the_turn(person: bool) -> None:
    paragraphs = turn.interactive_guidance(
        interactive=True,
        session_key=KEY,
        agent=None,
        minimal_context=True,
        producer_is_user_facing=person,
    )
    assert any("suggest_crew_mode" in p for p in paragraphs) is person


class TestOnDisk:
    @staticmethod
    def _offered_on_disk(state, slot, root) -> object:
        import json

        path = state.conversation_log._path(chat_persistence.slot_history_key(slot))
        assert root.resolve() in path.resolve().parents
        return json.loads(path.read_text(encoding="utf-8").splitlines()[0]).get("crew_mode_offered")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("clients", [1, 0], ids=["sent", "no-client"])
    async def test_the_real_save_keeps_the_offer_only_if_a_client_received_it(
        self, tmp_path, monkeypatch, clients
    ):
        from chat_test_helpers import _make_state

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("crew-offer")
        slot.append("user", "hello", "", "2026-01-02T03:04:05", broadcast=False)
        seen: list[object] = []

        async def deliver(kind, payload):
            seen.append(self._offered_on_disk(state, slot, tmp_path))
            return clients

        monkeypatch.setattr(state, "deliver_ws_owners", deliver, raising=False)
        answer = await _apply(state, slot, session_key=f"dashboard:{slot.key}")

        assert seen == [True]
        if clients:
            assert answer == CREW_MODE_SENT
            assert self._offered_on_disk(state, slot, tmp_path) is True
            assert await _apply(state, slot, session_key=f"dashboard:{slot.key}") == (
                CREW_MODE_ALREADY_OFFERED
            )
            assert seen == [True]
        else:
            assert answer == CREW_MODE_NOT_DELIVERED
            assert self._offered_on_disk(state, slot, tmp_path) is None
