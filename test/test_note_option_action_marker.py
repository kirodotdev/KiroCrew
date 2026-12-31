# SPDX-License-Identifier: Apache-2.0
"""A note chip's pick is a note row marked ``meta.optionAction: "note"``.

The dashboard's follow-up note chip (``<!-- option-action:note=<label> -->``) posts
its label through ``POST /api/chat/slots/{slot}/note`` with ``optionAction: "note"``.
The row it writes is the person's answer to the offer above it, so the dashboard stops
offering that reply's chips once the row exists. A held note would land below the
running turn's newer reply and answer the wrong offer, so mid-turn the route refuses.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard.chat_handlers import api_chat_slot_note
from kiro_crew.dashboard.state import DashboardState


@asynccontextmanager
async def _client(state: DashboardState):
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/note", api_chat_slot_note)
    async with TestClient(TestServer(app)) as c:
        yield c


def _note_rows(slot) -> list[dict]:
    return [m for m in slot.messages if m.get("cls") == "reconcile-note"]


def _offer(label: str) -> str:
    return f"Waiting.\n[OPTIONS: Show the log]\n<!-- option-action:note={label} -->"


def _idle_slot(tmp_path: Path, monkeypatch, key: str):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(key)
    slot._titled = True
    return state, slot


@pytest.mark.asyncio
async def test_an_immediate_chip_note_is_marked_and_a_plain_note_is_not(
    tmp_path: Path, monkeypatch
):
    state, slot = _idle_slot(tmp_path, monkeypatch, "s1")
    slot.append("assistant", _offer("Wait for the review"))
    async with _client(state) as client:
        chip = await client.post(
            "/api/chat/slots/s1/note",
            json={"content": "Wait for the review", "optionAction": "note"},
        )
        plain = await client.post("/api/chat/slots/s1/note", json={"content": "board is green"})
        assert (chip.status, plain.status) == (200, 200)
    first, second = _note_rows(slot)
    assert first["content"] == "Wait for the review"
    assert first["meta"]["optionAction"] == "note"
    assert "optionAction" not in second["meta"]


@pytest.mark.asyncio
async def test_a_chip_note_mid_turn_is_refused_and_nothing_is_held(tmp_path: Path, monkeypatch):
    state, slot = _idle_slot(tmp_path, monkeypatch, "s2")
    # A turn the person did not start (a cron or a hook) runs under the offer.
    slot.append("assistant", _offer("Wait for CI"))
    slot.drain()
    slot.task = asyncio.get_running_loop().create_future()
    try:
        async with _client(state) as client:
            chip = await client.post(
                "/api/chat/slots/s2/note",
                json={"content": "Wait for CI", "optionAction": "note"},
            )
            assert chip.status == 409
            assert (await chip.json())["code"] == "option_action_turn_running"
            assert slot._deferred_notes == []
            plain = await client.post("/api/chat/slots/s2/note", json={"content": "board is green"})
            assert plain.status == 200
            assert (await plain.json())["visibleDeferred"] is True
    finally:
        if not slot.task.done():
            slot.task.cancel()
    assert _note_rows(slot) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["close", "Note", "", True, 1, ["note"]])
async def test_any_other_option_action_is_refused_and_writes_nothing(
    tmp_path: Path, monkeypatch, value
):
    state, slot = _idle_slot(tmp_path, monkeypatch, "s3")
    async with _client(state) as client:
        resp = await client.post(
            "/api/chat/slots/s3/note",
            json={"content": "Wait for the review", "optionAction": value},
        )
        assert resp.status == 400
        assert (await resp.json())["code"] == "invalid_option_action"
    assert _note_rows(slot) == []


async def _pick(state, key: str, label: str):
    async with _client(state) as client:
        resp = await client.post(
            f"/api/chat/slots/{key}/note", json={"content": label, "optionAction": "note"}
        )
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_a_pick_from_an_older_reply_is_refused_and_writes_nothing(
    tmp_path: Path, monkeypatch
):
    state, slot = _idle_slot(tmp_path, monkeypatch, "s4")
    slot.append("assistant", _offer("Wait for CI"))
    slot.append("user", "actually, deploy it")
    slot.append("assistant", "Deploy now? [OPTIONS: Yes | No]")
    status, body = await _pick(state, "s4", "Wait for CI")
    assert (status, body["code"]) == (409, "option_action_stale")
    assert _note_rows(slot) == []


@pytest.mark.asyncio
async def test_a_pick_whose_label_the_newest_reply_does_not_offer_is_refused(
    tmp_path: Path, monkeypatch
):
    state, slot = _idle_slot(tmp_path, monkeypatch, "s5")
    slot.append("assistant", _offer("Wait for CI"))
    status, body = await _pick(state, "s5", "Wait for the review")
    assert (status, body["code"]) == (409, "option_action_stale")
    assert _note_rows(slot) == []


@pytest.mark.asyncio
async def test_a_second_pick_of_one_offer_is_refused(tmp_path: Path, monkeypatch):
    state, slot = _idle_slot(tmp_path, monkeypatch, "s6")
    slot.append("assistant", _offer("Wait for CI"))
    first, _ = await _pick(state, "s6", "Wait for CI")
    second, _ = await _pick(state, "s6", "Wait for CI")
    assert (first, second) == (200, 409)
    assert len(_note_rows(slot)) == 1


@pytest.mark.asyncio
async def test_a_newer_reply_offering_the_same_note_takes_the_pick(tmp_path: Path, monkeypatch):
    state, slot = _idle_slot(tmp_path, monkeypatch, "s7")
    slot.append("assistant", _offer("Wait for CI"))
    slot.append("user", "still red?")
    slot.append("assistant", _offer("Wait for CI"))
    status, _ = await _pick(state, "s7", "Wait for CI")
    assert status == 200
    assert len(_note_rows(slot)) == 1


async def _post_note(state, key: str, content: str) -> int:
    async with _client(state) as client:
        resp = await client.post(f"/api/chat/slots/{key}/note", json={"content": content})
        return resp.status


@pytest.mark.asyncio
async def test_a_newer_note_with_options_takes_over_from_the_offer(tmp_path: Path, monkeypatch):
    state, slot = _idle_slot(tmp_path, monkeypatch, "s10")
    slot.append("assistant", _offer("Wait for CI"))
    assert await _post_note(state, "s10", "Deploy is ready. [OPTIONS: Approve | Reject]") == 200
    status, body = await _pick(state, "s10", "Wait for CI")
    assert (status, body["code"]) == (409, "option_action_stale")
    assert [m.get("meta", {}).get("optionAction") for m in _note_rows(slot)] == [None]


@pytest.mark.asyncio
async def test_a_newer_note_without_options_leaves_the_offer_open(tmp_path: Path, monkeypatch):
    state, slot = _idle_slot(tmp_path, monkeypatch, "s11")
    slot.append("assistant", _offer("Wait for CI"))
    assert await _post_note(state, "s11", "CI is still running") == 200
    status, _ = await _pick(state, "s11", "Wait for CI")
    assert status == 200
    assert [m["meta"].get("optionAction") for m in _note_rows(slot)] == [None, "note"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ask", ["[OPTION: Approve | Reject]", "[options: Approve | Reject]", "[Option: Approve]"]
)
async def test_a_newer_note_with_any_marker_spelling_takes_over(tmp_path: Path, monkeypatch, ask):
    state, slot = _idle_slot(tmp_path, monkeypatch, "s12")
    slot.append("assistant", _offer("Wait for CI"))
    assert await _post_note(state, "s12", f"Deploy is ready.\n{ask}") == 200
    status, body = await _pick(state, "s12", "Wait for CI")
    assert (status, body["code"]) == (409, "option_action_stale")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "between",
    [
        "<!-- ordinary comment -->",
        "    <!-- option-action:note=Indented -->",
        "<!-- option-action:note=" + "x" * 300 + " -->",
    ],
)
async def test_the_tag_block_ends_where_the_dashboard_ends_it(tmp_path: Path, monkeypatch, between):
    state, slot = _idle_slot(tmp_path, monkeypatch, "s13")
    reply = f"Waiting.\n<!-- option-action:note=Old -->\n{between}\n<!-- option-action:note=New -->"
    slot.append("assistant", reply)
    old, _ = await _pick(state, "s13", "Old")
    new, _ = await _pick(state, "s13", "New")
    assert (old, new) == (409, 200)


@pytest.mark.asyncio
@pytest.mark.parametrize("sibling", ["<!-- keep-visible -->", "<!-- deliver:dashboard -->"])
async def test_a_recognised_sibling_tag_does_not_end_the_block(
    tmp_path: Path, monkeypatch, sibling
):
    state, slot = _idle_slot(tmp_path, monkeypatch, "s14")
    slot.append("assistant", f"Waiting.\n<!-- option-action:note=Wait for CI -->\n{sibling}")
    status, _ = await _pick(state, "s14", "Wait for CI")
    assert status == 200


@pytest.mark.asyncio
async def test_a_tag_inside_an_open_fence_offers_nothing(tmp_path: Path, monkeypatch):
    state, slot = _idle_slot(tmp_path, monkeypatch, "s15")
    slot.append("assistant", "Example:\n```\n<!-- option-action:note=Wait for CI -->")
    status, body = await _pick(state, "s15", "Wait for CI")
    assert (status, body["code"]) == (409, "option_action_stale")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "thinking",
    [
        "<thinking>\n- ~~~python\nprint('x')\n~~~\n</thinking>\n",
        "<thinking>\n```python\nprint('x')\n```\n</thinking>\n",
    ],
)
async def test_a_pick_past_a_thinking_block_with_a_fenced_example_is_accepted(
    tmp_path: Path, monkeypatch, thinking
):
    state, slot = _idle_slot(tmp_path, monkeypatch, "s16")
    slot.append("assistant", f"{thinking}Waiting for CI.\n<!-- option-action:note=Wait for CI -->")
    status, _ = await _pick(state, "s16", "Wait for CI")
    assert status == 200
    assert len(_note_rows(slot)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        "    <thinking>\n- ~~~python\n    </thinking>\n<!-- option-action:note=Wait for CI -->",
        "Prose <thinking>\n- ~~~python\n</thinking>\n<!-- option-action:note=Wait for CI -->",
        "<!-- option-action:note=Wait for CI -->\n<thinking>\n- ~~~python\n",
        "<!-- option-action:note=Wait for CI -->\n\n<thinking>\n- ~~~python\n",
    ],
)
async def test_a_thinking_block_the_dashboard_does_not_strip_still_vets_the_pick(
    tmp_path: Path, monkeypatch, reply
):
    state, slot = _idle_slot(tmp_path, monkeypatch, "s17")
    slot.append("assistant", reply)
    status, body = await _pick(state, "s17", "Wait for CI")
    assert (status, body["code"]) == (409, "option_action_stale")


@pytest.mark.asyncio
async def test_a_thinking_block_inside_a_closed_fence_does_not_change_the_offer(
    tmp_path: Path, monkeypatch
):
    state, slot = _idle_slot(tmp_path, monkeypatch, "s18")
    reply = "```\n<thinking>\n```\n</thinking>\n<!-- option-action:note=Wait for CI -->"
    slot.append("assistant", reply)
    status, _ = await _pick(state, "s18", "Wait for CI")
    assert status == 200
    assert len(_note_rows(slot)) == 1


STEER_ACK = "[STEERING steer-1de00aa7-2efb-4faa-b73f-626108f97554: rerun the tests]"


@pytest.mark.asyncio
@pytest.mark.parametrize("quiet", ["\u200b", STEER_ACK, "\u200b\n" + STEER_ACK])
async def test_a_say_nothing_reply_after_the_offer_still_takes_the_pick(
    tmp_path: Path, monkeypatch, quiet
):
    state, slot = _idle_slot(tmp_path, monkeypatch, "s8")
    slot.append("assistant", _offer("Wait for CI"))
    slot.append("assistant", quiet)
    status, _ = await _pick(state, "s8", "Wait for CI")
    assert status == 200
    assert len(_note_rows(slot)) == 1


@pytest.mark.asyncio
async def test_a_say_nothing_reply_that_changed_files_is_the_newest_reply(
    tmp_path: Path, monkeypatch
):
    state, slot = _idle_slot(tmp_path, monkeypatch, "s9")
    slot.append("assistant", _offer("Wait for CI"))
    slot.append("assistant", "\u200b", meta={"file_changes": [{"path": "a.py"}]})
    status, body = await _pick(state, "s9", "Wait for CI")
    assert (status, body["code"]) == (409, "option_action_stale")
    assert _note_rows(slot) == []
