"""The Owner approval routes serve a pending approval's whole tool input.

The owner decides from ``arguments.input``, so while an approval is pending it is the
input the approval card shows, whole up to ``PENDING_ARGUMENTS_MAX``, for a chat turn's
own prompt and a background job's request alike. Once the request has ended the record keeps its first
``ARGUMENTS_MAX`` characters, and the row says so: ``length`` is the whole input's
length and ``truncated`` is true.
"""

from __future__ import annotations

import asyncio

import pytest
from test_crew_api_approvals import (  # noqa: F401 -- the fixtures register by import
    AS_OWNER,
    _cancel,
    _decision,
    _hermetic_home,
    _listed,
    _native,
    _valid,
)
from test_crew_api_approvals import client as _approvals_client

from kiro_crew.dashboard import crew_api_approvals as approvals
from kiro_crew.testing.wait import async_wait_until

client = _approvals_client  # the route fixture of the approval tests

LONG = "echo " + "x" * (approvals.ARGUMENTS_MAX + 500) + "; tail-of-the-command"


async def _long_background(state, request_id: str) -> asyncio.Task:
    task = asyncio.get_running_loop().create_task(
        state.request_approval(request_id, "cron", "shell", tool_input=LONG)
    )
    await async_wait_until(
        lambda: request_id in state._pending_approvals,
        describe=lambda: f"approval {request_id!r} never registered",
    )
    return task


@pytest.mark.asyncio
async def test_a_pending_approval_carries_its_whole_input_on_both_paths(client):
    task = await _long_background(client.state, "bg-long")
    future = _native(client.state, "native-long", tool_input=LONG)
    try:
        rows = await _listed(client)
        assert len(rows) == 2
        for row in rows:
            _valid("OwnerApproval", row)
            assert row["arguments"] == {"input": LONG, "length": len(LONG), "truncated": False}
            read = await client.get(f"/v1/crew/owner/approvals/{row['id']}", headers=AS_OWNER)
            assert (await read.json())["arguments"]["input"] == LONG
    finally:
        future.cancel()
        await _cancel(task)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("size", "truncated"),
    [(approvals.PENDING_ARGUMENTS_MAX, False), (approvals.PENDING_ARGUMENTS_MAX + 1, True)],
)
async def test_a_pending_input_is_served_up_to_its_bound(client, size, truncated):
    task = asyncio.get_running_loop().create_task(
        client.state.request_approval("bg-huge", "cron", "shell", tool_input="y" * size)
    )
    await async_wait_until(
        lambda: "bg-huge" in client.state._pending_approvals,
        describe=lambda: "approval 'bg-huge' never registered",
    )
    try:
        (row,) = await _listed(client)
        assert len(row["arguments"]["input"]) == approvals.PENDING_ARGUMENTS_MAX
        assert (row["arguments"]["length"], row["arguments"]["truncated"]) == (size, truncated)
    finally:
        await _cancel(task)


@pytest.mark.asyncio
async def test_an_ended_approval_keeps_the_start_and_says_it_was_cut(client):
    task = await _long_background(client.state, "bg-long")
    try:
        (row,) = await _listed(client)
        answered = await client.post(
            _decision(row["id"]), json={"decision": "deny"}, headers=AS_OWNER
        )
        body = await answered.json()
        assert answered.status == 200, body
        assert body["arguments"] == {
            "input": LONG[: approvals.ARGUMENTS_MAX],
            "length": len(LONG),
            "truncated": True,
        }
        _valid("OwnerApproval", body)
        (kept,) = await _listed(client, state="denied")
        assert kept["arguments"] == body["arguments"]
    finally:
        await _cancel(task)
