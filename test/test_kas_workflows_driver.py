"""The ACP-layer pieces Kiro Workflows reaches through the agent SDK."""

from __future__ import annotations

import pytest

from kiro_crew.acp import elicitation as el
from kiro_crew.acp import runtime as runtime_mod
from kiro_crew.agent_sdk import kas_workflows_driver as driver
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS


@pytest.mark.asyncio
async def test_a_query_runtime_is_a_session_less_kas_process(monkeypatch):
    spawned: list[object] = []

    async def _spawn(self):
        spawned.append(self)

    monkeypatch.setattr(runtime_mod.AcpRuntime, "spawn", _spawn)
    runtime = await driver.spawn_query_runtime("workspace-write")
    assert spawned == [runtime]
    assert runtime.acp_backend == ACP_BACKEND_KAS
    assert runtime._expect_mcp_reports is False


def test_the_user_input_method_and_its_no_answer_replies():
    assert driver.user_input_method() == el.METHOD_KAS_USER_INPUT
    assert driver.user_input_no_answer(person=True) == {
        "action": "answered",
        "answer": el.USER_INPUT_DECLINED_ANSWER,
    }
    assert driver.user_input_no_answer(person=False) == {
        "action": "answered",
        "answer": el.USER_INPUT_NO_PERSON_ANSWER,
    }


def test_each_re_exported_name_is_the_acp_layers_own_object():
    # Given: the names the driver re-exports, with the ACP modules that own them.
    from kiro_crew.acp import kas_wire, types

    owners = {
        "KIND_TURN_END": kas_wire,
        "kiro_meta": kas_wire,
        "turn_boundary": kas_wire,
        "UPDATE_AGENT_MESSAGE_CHUNK": types,
        "UPDATE_AGENT_THOUGHT_CHUNK": types,
        "UPDATE_CONFIG_OPTION": types,
        "UPDATE_SESSION_INFO": types,
        "UPDATE_TOOL_CALL": types,
        "UPDATE_TOOL_CALL_UPDATE": types,
        "UPDATE_USER_MESSAGE_CHUNK": types,
    }
    # When: each is read through the driver.
    # Then: it is the owner's object, and any other name is an AttributeError.
    for name, owner in owners.items():
        assert getattr(driver, name) is getattr(owner, name), name
    with pytest.raises(AttributeError):
        getattr(driver, "UPDATE_NOT_A_KIND")
