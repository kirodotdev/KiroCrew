"""The owner's Bot page sees the turns an app woke the Bot in (``crew_api_bot_wake_view``).

The wake route and its turn stand-in are ``test_crew_api_bot_wake``'s. The record is
display only: the wake session keeps its key, app, memory mode and card exemption,
and an app socket never receives the app name the record puts on the row.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from crew_api_published_credential import (  # noqa: F401 -- autouse fixture
    published_credential_holds,
)
from test_crew_api_bot_wake import BOT, GRANT, _wake, client, grants  # noqa: F401 -- fixtures
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_workers_mate_root import _fresh_roots  # noqa: F401 -- autouse fixture
from test_crew_workers_mate_root import _open_gate  # noqa: F401 -- fixture
from test_crew_workers_mate_root import MATE, _req, _row, _state
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew import crew_mode
from kiro_crew.dashboard import crew_api_bot_wake_view as wake_view
from kiro_crew.members_parts.member_space import DM_SLOT_MODE
from kiro_crew.testing.wait import async_wait_until


@pytest.fixture(autouse=True)
def _no_records():
    wake_view._reset_for_tests()
    yield
    wake_view._reset_for_tests()


def _wake_rows(state: Any) -> list[dict[str, Any]]:
    rows = state.serialize_slots()
    return [r for r in rows if str(r.get("key", "")).startswith("resp-g-w")]


@pytest.mark.asyncio
async def test_a_running_wake_row_names_no_app_and_its_session_is_unchanged(
    client,  # noqa: F811
) -> None:
    client.turn.release = asyncio.Event()

    response, body = await _wake(client)

    assert response.status == 202, body
    await async_wait_until(lambda: client.turn.entered)
    slot = client.turn.entered[0]["slot"]
    (row,) = _wake_rows(client.state)
    # The slot frame every dashboard reader gets says which Bot runs, never which app
    # woke it: that is in the owner-only list alone.
    assert row["agent"] == BOT
    assert "woken_by" not in row and "Notely" not in str(row.get("title"))
    assert wake_view.live_keys(BOT) == {slot.key}
    # The session is what it was: the grant's, card-exempt, incognito.
    assert slot._dashboard_card_exempt is True
    assert (slot._app, slot.memory_mode) == (f"local-grant:{GRANT}", "incognito")
    client.turn.release.set()
    await async_wait_until(lambda: not client.state._slots.get(slot.key))


@pytest.mark.asyncio
async def test_an_ended_wake_keeps_its_app_result_and_reply_after_its_session_goes(
    client,  # noqa: F811
) -> None:
    client.turn.rows = [("assistant", "Filed the **bug** as #12.", None)]

    response, body = await _wake(client)

    assert response.status == 202, body
    await async_wait_until(lambda: client.turn.entered)
    key = client.turn.entered[0]["slot"].key
    await async_wait_until(lambda: not client.state._slots.get(key))
    (row,) = wake_view.rows_for(BOT, {}, MATE)
    assert row["key"] == key
    assert (row["title"], row["woken_by"], row["agent"]) == ("Notely", "Notely", BOT)
    assert (row["status"], row["group"], row["wake_result"]) == ("closed", "done", "completed")
    assert row["summary"] == "Filed the **bug** as #12."
    assert (row["created_by"], row["dispatched_by"]) == (MATE, MATE)
    assert _wake_rows(client.state) == []
    # Another Bot's page lists none of it.
    assert wake_view.rows_for("writer", {}, "dm-other") == []


def test_a_second_end_of_one_wake_changes_nothing() -> None:
    slot = type("S", (), {"key": "resp-g-wa", "messages": []})()
    wake_view.started(slot.key, BOT, "Notely")
    wake_view.ended(slot, "completed")
    wake_view.ended(slot, "cancelled")

    (row,) = wake_view.rows_for(BOT, {}, MATE)
    assert row["wake_result"] == "completed"


def test_each_bot_keeps_its_newest_ended_wakes() -> None:
    for n in range(wake_view.ENDED_KEPT + 5):
        slot = type("S", (), {"key": f"resp-g-w{n}", "messages": []})()
        wake_view.started(slot.key, BOT, "Notely")
        wake_view.ended(slot, "completed")

    rows = wake_view.rows_for(BOT, {}, MATE)
    assert len(rows) == wake_view.ENDED_KEPT
    assert rows[0]["key"] == f"resp-g-w{wake_view.ENDED_KEPT + 4}"


def _mate_rows() -> list[dict[str, Any]]:
    return [
        _row(MATE, agent=BOT, agent_kind="member", mode=DM_SLOT_MODE),
        _row("resp-g-wlive", agent=BOT, running=True),
        _row("croot", agent="kirocrew-conductor"),
    ]


def _stamped_state(rows: list[dict[str, Any]]) -> Any:
    state = _state(rows)
    plain = state.serialize_slots

    def serialize_slots(**_k: Any) -> list[dict[str, Any]]:
        return plain()

    async def serialize_slots_yielding(**_k: Any) -> list[dict[str, Any]]:
        return serialize_slots()

    state.serialize_slots = serialize_slots
    state.serialize_slots_yielding = serialize_slots_yielding
    return state


@pytest.mark.asyncio
async def test_a_bot_threads_list_holds_its_running_and_ended_wakes(
    _open_gate,  # noqa: F811
) -> None:
    wake_view.started("resp-g-wlive", BOT, "Kiro Software Factory")
    ended = type("S", (), {"key": "resp-g-wdone", "messages": []})()
    wake_view.started(ended.key, BOT, "Notely")
    wake_view.ended(ended, "failed")

    resp = await _open_gate.api_crew_workers(
        _req("GET", _stamped_state(_mate_rows()), {"slot": MATE})
    )

    assert resp.status == 200, resp.text
    by_key = {w["key"]: w for w in json.loads(resp.text)["workers"]}
    assert set(by_key) == {"resp-g-wlive", "resp-g-wdone"}
    live = by_key["resp-g-wlive"]
    assert (live["title"], live["status"], live["group"]) == (
        "Kiro Software Factory",
        "working",
        "working",
    )
    done = by_key["resp-g-wdone"]
    assert (done["status"], done["wake_result"], done["summary"]) == ("closed", "failed", "")


@pytest.mark.asyncio
async def test_a_crew_mode_roots_list_holds_no_wake(_open_gate) -> None:  # noqa: F811
    wake_view.started("resp-g-wlive", BOT, "Notely")

    resp = await _open_gate.api_crew_workers(
        _req("GET", _stamped_state(_mate_rows()), {"slot": "croot"})
    )

    assert [w["key"] for w in json.loads(resp.text)["workers"]] == []


def test_a_deleted_bots_wakes_are_not_listed_for_a_bot_made_under_its_name() -> None:
    slot = type("S", (), {"key": "resp-g-wold", "messages": []})()
    wake_view.started(slot.key, BOT, "Notely")
    wake_view.ended(slot, "completed")

    wake_view.forget_bot(BOT)

    assert wake_view.rows_for(BOT, {}, MATE) == []


def test_a_wake_that_ends_after_its_bot_was_deleted_writes_no_record() -> None:
    slot = type("S", (), {"key": "resp-g-wlate", "messages": []})()
    wake_view.started(slot.key, BOT, "Notely")

    assert wake_view.forget_bot(BOT) is None
    wake_view.ended(slot, "completed")

    assert wake_view.rows_for(BOT, {}, MATE) == []
    assert wake_view.evicted(BOT) == 0


def test_the_wakes_a_bots_list_no_longer_holds_are_counted() -> None:
    for n in range(wake_view.ENDED_KEPT + 3):
        slot = type("S", (), {"key": f"resp-g-w{n}", "messages": []})()
        wake_view.started(slot.key, BOT, "Notely")
        wake_view.ended(slot, "completed")

    assert wake_view.evicted(BOT) == 3


@pytest.mark.asyncio
async def test_a_bot_threads_list_counts_the_wakes_it_no_longer_holds(
    _open_gate,  # noqa: F811
) -> None:
    for n in range(wake_view.ENDED_KEPT + 2):
        slot = type("S", (), {"key": f"resp-g-w{n}", "messages": []})()
        wake_view.started(slot.key, BOT, "Notely")
        wake_view.ended(slot, "completed")

    resp = await _open_gate.api_crew_workers(
        _req("GET", _stamped_state(_mate_rows()), {"slot": MATE})
    )

    body = json.loads(resp.text)
    assert body["wakes_omitted"] == 2
    assert sum(1 for w in body["workers"] if w.get("woken_by")) == wake_view.ENDED_KEPT


@pytest.mark.asyncio
async def test_a_closed_bot_threads_list_holds_its_wakes_and_their_count(
    _open_gate,  # noqa: F811
) -> None:
    wake_view.started("resp-g-wlive", BOT, "Notely")
    for n in range(wake_view.ENDED_KEPT + 1):
        slot = type("S", (), {"key": f"resp-g-w{n}", "messages": []})()
        wake_view.started(slot.key, BOT, "Notely")
        wake_view.ended(slot, "completed")
    crew_mode._known_mate_roots.add(MATE)
    state = _stamped_state([r for r in _mate_rows() if r["key"] != MATE])
    saved = {f"dashboard:{MATE}": {"title": "Ada", "agent": BOT}}
    state.conversation_log = SimpleNamespace(get_metadata=saved.get)

    resp = await _open_gate.api_crew_workers(_req("GET", state, {"slot": MATE}))

    body = json.loads(resp.text)
    assert body["root_closed"] is True
    woken = [w["key"] for w in body["workers"] if w.get("woken_by")]
    assert len(woken) == wake_view.ENDED_KEPT + 1 and woken[0] == "resp-g-wlive"
    assert body.get("wakes_omitted") == 1


@pytest.mark.asyncio
async def test_an_ended_wake_pushes_the_slot_list(client) -> None:  # noqa: F811
    client.turn.release = asyncio.Event()
    response, body = await _wake(client)

    assert response.status == 202, body
    await async_wait_until(lambda: client.turn.entered)
    key = client.turn.entered[0]["slot"].key
    listed: list[bool] = []
    client.state.push_slots_update.side_effect = lambda *a, **k: listed.append(
        key in client.state._slots
    )
    client.turn.release.set()
    await async_wait_until(lambda: not client.state._slots.get(key))
    # A push after the session left, so the Bot page re-reads its list.
    assert False in listed


@pytest.mark.asyncio
async def test_deleting_a_bot_drops_its_wake_records(tmp_path, monkeypatch) -> None:
    from test_agent_delete_prunes_private_copy import _delete_request, _seed

    from kiro_crew.dashboard.handlers.agents import api_kirocrew_agent_delete

    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    _seed(agents_dir)
    done = type("S", (), {"key": "resp-g-wdone", "messages": []})()
    wake_view.started(done.key, "design-crew", "Notely")
    wake_view.ended(done, "completed")
    running = type("S", (), {"key": "resp-g-wrun", "messages": []})()
    wake_view.started(running.key, "design-crew", "Notely")

    with patch("kiro_crew.agent.KIRO_AGENTS_DIR", agents_dir):
        resp = await api_kirocrew_agent_delete(_delete_request("design-crew"))

    assert resp.status == 200
    wake_view.ended(running, "completed")
    assert wake_view.rows_for("design-crew", {}, MATE) == []


@pytest.mark.asyncio
async def test_sync_prune_drops_ended_running_and_evicted_wakes(monkeypatch) -> None:
    from unittest.mock import AsyncMock, MagicMock

    from test_agent_sync_prune import _make_aim_agent

    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
    from kiro_crew.dashboard.handlers import agents

    cfg = KiroCrewConfig()
    cfg.agents = {
        BOT: KiroCrewAgentConfig(kiro_agent=BOT, source="package"),
        "keeper": KiroCrewAgentConfig(kiro_agent="keeper", source="package"),
    }
    cfg.default_agent = "keeper"
    cfg.save()
    for n in range(wake_view.ENDED_KEPT + 1):
        done = type("S", (), {"key": f"resp-g-w{n:x}", "messages": []})()
        wake_view.started(done.key, BOT, "Notely")
        wake_view.ended(done, "completed")
    running = type("S", (), {"key": "resp-g-wffff", "messages": []})()
    wake_view.started(running.key, BOT, "Notely")
    wake_view.started("resp-g-wabcd", "keeper", "Notely")
    assert wake_view.evicted(BOT) == 1
    assert wake_view.rows_for(BOT, {}, MATE)
    assert wake_view.live_keys(BOT) == {running.key}
    request = MagicMock()
    request.app = {"state": None}
    request.get.return_value = "dashboard"
    monkeypatch.setattr(agents, "list_agents", lambda: [_make_aim_agent("keeper")])
    monkeypatch.setattr(agents, "_sel", MagicMock())
    monkeypatch.setattr(agents, "_remove_member_leftovers", AsyncMock(return_value=[]))
    monkeypatch.setattr(agents, "_close_member_thread_workers", AsyncMock())

    response = await agents._do_agents_sync(request)

    assert response.status == 200, response.text
    assert json.loads(response.text)["pruned"] == [BOT]
    assert BOT not in KiroCrewConfig.load().agents
    assert wake_view.live_keys(BOT) == set()
    assert wake_view.rows_for(BOT, {}, MATE) == []
    assert wake_view.evicted(BOT) == 0
    wake_view.ended(running, "completed")
    assert wake_view.rows_for(BOT, {}, MATE) == []
    assert wake_view.live_keys("keeper") == {"resp-g-wabcd"}


@pytest.mark.asyncio
@pytest.mark.parametrize("removal", ["delete", "sync-prune"])
async def test_removing_a_bot_drops_its_wake_records_and_leaves_the_turn_running(
    client,  # noqa: F811
    monkeypatch,
    removal,
) -> None:
    from unittest.mock import AsyncMock, MagicMock

    from test_agent_delete_prunes_private_copy import _delete_request
    from test_agent_sync_prune import _make_aim_agent
    from test_crew_api_bot_wake import _ends

    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
    from kiro_crew.dashboard.handlers import agents

    cfg = KiroCrewConfig()
    cfg.agents = {
        BOT: KiroCrewAgentConfig(kiro_agent=BOT, source="package"),
        "keeper": KiroCrewAgentConfig(kiro_agent="keeper", source="package"),
    }
    cfg.default_agent = "keeper"
    cfg.save()
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: cfg)
    monkeypatch.setattr(agents, "list_agents", lambda: [_make_aim_agent("keeper")])
    monkeypatch.setattr(agents, "_remove_member_leftovers", AsyncMock(return_value=[]))
    monkeypatch.setattr(agents, "_close_member_thread_workers", AsyncMock())
    monkeypatch.setattr(agents, "_refresh_session_defaults", AsyncMock())
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )
    client.turn.release = asyncio.Event()
    response, body = await _wake(client)
    assert response.status == 202, body
    await async_wait_until(lambda: client.turn.entered)
    slot = client.turn.entered[0]["slot"]
    assert slot.running

    assert wake_view.live_keys(BOT) == {slot.key}
    task = slot.task
    client.state.sessions.stop_turn = AsyncMock()
    try:
        if removal == "delete":
            request = _delete_request(BOT)
            request.app = {"state": client.state}
            response = await agents.api_kirocrew_agent_delete(request)
        else:
            request = MagicMock()
            request.app = {"state": client.state}
            request.get.return_value = "dashboard"
            response = await agents._do_agents_sync(request)

        assert response.status == 200, response.text
        # shortcut: removal does not stop a running wake (main's behaviour); stop it once the driver admits removal race-free.
        client.state.sessions.stop_turn.assert_not_awaited()
        assert slot.running
        assert slot.task is task and not task.done() and not task.cancelling()
        assert _ends(GRANT) == []
        assert wake_view.rows_for(BOT, {}, MATE) == []
        assert wake_view.live_keys(BOT) == frozenset()
        # Removing the records changes none of the session's security properties.
        assert slot._dashboard_card_exempt is True
        assert (slot._app, slot.memory_mode) == (f"local-grant:{GRANT}", "incognito")
    finally:
        client.turn.release.set()
        await async_wait_until(lambda: slot.key not in client.state._slots)

    assert _ends(GRANT) == [(BOT, "m1", "completed")]
    assert wake_view.rows_for(BOT, {}, MATE) == []
    assert wake_view.live_keys(BOT) == frozenset()


@pytest.mark.asyncio
async def test_an_owner_ref_queued_before_its_bot_is_deleted_runs_no_turn(
    client, monkeypatch  # noqa: F811
) -> None:
    from test_crew_api_bot_wake import AS_OWNER, PRIVATE

    from kiro_crew.dashboard import crew_api_bot_wake as bot_wake

    client.turn.release = asyncio.Event()
    await _wake(client, PRIVATE, body={"ref": "m1"}, headers=AS_OWNER)
    response, body = await _wake(client, PRIVATE, body={"ref": "m2"}, headers=AS_OWNER)
    assert body["status"] == "queued"
    await async_wait_until(lambda: client.turn.entered)

    monkeypatch.setattr(bot_wake, "bot_names", lambda cfg, grant_id: [])
    client.turn.release.set()
    await async_wait_until(lambda: not bot_wake.wakes_of(client.state).pairs)

    assert len(client.turn.entered) == 1


@pytest.mark.asyncio
async def test_a_native_approval_row_carries_its_soft_confirm_and_override_marks(
    tmp_path, monkeypatch
) -> None:
    """The wake view decides the request from the slot row alone, so the row says
    when the call is an irreversible cloud command or a deny-rule override."""
    import json as _json

    from chat_test_helpers import _make_state

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("resp-g-wrisk")
    for request_id, extra in (
        ("r-soft", {"soft_confirm": "aws-s3-rb", "soft_confirm_why": "Deletes the bucket."}),
        ("r-deny", {"deny_override_rule": "rm-rf"}),
    ):
        fut = asyncio.get_running_loop().create_future()
        row = slot.append("permission", "Shell", _json.dumps({"request_id": request_id, **extra}))
        slot.register_approval(request_id, fut, row)
        info = slot.to_dict()["pending_approval_info"]
        assert info["request_id"] == request_id
        if request_id == "r-soft":
            assert (info["soft_confirm"], info["soft_confirm_why"]) == (
                "aws-s3-rb",
                "Deletes the bucket.",
            )
            assert "deny_override" not in info
        else:
            assert info["deny_override"] == "1"
        fut.set_result("rejected")
        await asyncio.sleep(0)


def test_a_reply_a_tool_call_split_is_previewed_from_its_start() -> None:
    slot = type(
        "S",
        (),
        {
            "key": "resp-g-wsplit",
            "messages": [
                {"role": "user", "content": "wake"},
                {"role": "assistant", "content": "Filed issue #12."},
                {"role": "tool", "content": "gh issue create"},
                {"role": "assistant", "content": "Sent the log too."},
            ],
        },
    )()
    wake_view.started(slot.key, BOT, "Notely")
    wake_view.ended(slot, "completed")

    (row,) = wake_view.rows_for(BOT, {}, MATE)
    assert row["summary"].startswith("Filed issue #12.")
    assert "Sent the log too." in row["summary"]


def test_a_fenced_result_is_kept_in_the_reply_preview() -> None:
    reply = 'Done.\n```json\n{"issue": 12}\n```'
    slot = type(
        "S", (), {"key": "resp-g-wcode", "messages": [{"role": "assistant", "content": reply}]}
    )()
    wake_view.started(slot.key, BOT, "Notely")
    wake_view.ended(slot, "completed")

    (row,) = wake_view.rows_for(BOT, {}, MATE)
    assert '{"issue": 12}' in row["summary"]


def test_a_policy_only_credential_is_redacted_before_the_reply_is_kept(monkeypatch) -> None:
    from kiro_crew import redaction_seams

    monkeypatch.setattr(redaction_seams, "_redaction_off", True)
    secret = "POLICY-ONLY-SECRET-123"
    parts = [f"key {secret}", "tail " * wake_view.REPLY_PREVIEW_MAX]
    scanned: list[str] = []

    def redact(text: str) -> str:
        scanned.append(text)
        return text.replace(secret, "[REDACTED]")

    monkeypatch.setattr("kiro_crew.platform.redact_via_context", redact)
    slot = type(
        "S",
        (),
        {
            "key": "resp-g-wpolicy",
            "messages": [{"role": "assistant", "content": part} for part in parts],
        },
    )()
    wake_view.started(slot.key, BOT, "Notely")
    wake_view.ended(slot, "completed")

    (row,) = wake_view.rows_for(BOT, {}, MATE)
    assert scanned == ["\n\n".join(part.strip() for part in parts)]
    assert "[REDACTED]" in row["summary"]
    assert secret not in row["summary"]
    assert len(row["summary"]) == wake_view.REPLY_PREVIEW_MAX + 1
    assert row["summary"].endswith("…")


def test_a_policy_composition_failure_keeps_no_reply(monkeypatch) -> None:
    from kiro_crew.platform import PlatformCompositionError

    def redact(text: str) -> str:
        raise PlatformCompositionError("policy unavailable")

    monkeypatch.setattr("kiro_crew.platform.redact_via_context", redact)
    slot = type(
        "S",
        (),
        {
            "key": "resp-g-wpolicyfail",
            "messages": [{"role": "assistant", "content": "POLICY-ONLY-SECRET-123"}],
        },
    )()
    with pytest.raises(PlatformCompositionError, match="policy unavailable"):
        wake_view._reply_of(slot)

    wake_view.started(slot.key, BOT, "Notely")
    wake_view.ended(slot, "completed")
    (row,) = wake_view.rows_for(BOT, {}, MATE)
    assert row["summary"] == ""


def test_a_credential_in_the_reply_is_redacted_before_it_is_kept(monkeypatch) -> None:
    from kiro_crew import redaction_seams
    from kiro_crew.testing.synthetic_credentials import github_classic

    # Even with the owner's redaction off: the list is shown to every reader.
    monkeypatch.setattr(redaction_seams, "_redaction_off", True)
    secret = github_classic(seed=41)
    slot = type(
        "S",
        (),
        {"key": "resp-g-wkey", "messages": [{"role": "assistant", "content": f"key {secret}"}]},
    )()
    wake_view.started(slot.key, BOT, "Notely")
    wake_view.ended(slot, "completed")

    (row,) = wake_view.rows_for(BOT, {}, MATE)
    assert secret not in row["summary"]
