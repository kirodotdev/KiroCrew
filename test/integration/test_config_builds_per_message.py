"""A plain message builds no configuration with the runtime fabric on.

The real gateway answers a chat in this process, with only the model faked. ``off`` is
the control: there every ``KiroCrewConfig.load()`` of the same message builds one, so a
counter that saw nothing, or a message that read no setting, could not pass as ``on``.
"""

from __future__ import annotations

import json
import traceback

import pytest

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.testing.wait import default_timeout

ITEM_SECS = 180
pytestmark = [pytest.mark.integration, pytest.mark.timeout(ITEM_SECS)]


async def _say(gw, slot: str, text: str) -> None:
    """One message, read to the end of its answer."""
    resp = await gw.post("/api/chat", {"message": text, "slot": slot}, timeout=default_timeout())
    assert resp.status == 200, await resp.text()
    answer = ""
    async for raw in resp.content:
        line = raw.decode("utf-8", "replace").strip()
        if line == "data: [DONE]":
            assert answer
            return
        if line.startswith("data:"):
            event = json.loads(line[5:])
            answer += event.get("content", "") if event.get("type") == "chunk" else ""
    pytest.fail("the answer's stream ended early")


@pytest.mark.asyncio
async def test_a_plain_message_builds_no_configuration(
    gateway_boot, fabric_off_and_on, monkeypatch
) -> None:
    builds: list[str] = []
    build = KiroCrewConfig._load_resolved.__func__

    def counted(cls):
        builds.append("".join(traceback.format_stack(limit=8)[:-1]))
        return build(cls)

    async with gateway_boot() as gw:
        slot = (await gw.post_json("/api/chat/slots", {}))["key"]
        await _say(gw, slot, "hello")  # opens the chat's session, which writes files of its own
        monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(counted))
        for text in ("one", "two", "three"):
            await _say(gw, slot, text)

    if fabric_off_and_on:
        assert builds == []
    else:
        assert (
            len(builds) >= 3
        ), "the counter sees no build, so it would see none with the fabric on"
