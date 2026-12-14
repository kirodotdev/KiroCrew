"""With the runtime fabric off, a stored ``chat_runtime_sharing`` preview runs main's rules.

Each table below is main's answer, printed by running main (41b3bb88f3c) over the
same inputs; the head with the switch off must answer the same. Red on the head
before the rework (1118ae7d471): there the stored preview had no effect, a cap of
0 read as no cap, and the refusal took ``member_scope_known``.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
from unittest.mock import patch

import pytest

from kiro_crew.acp import chat_runtime_sharing as crs

#: B=41b3bb88f3c value: the table probe below, run on main.
MAIN = json.loads(
    '{"cap": [[true, -1, 1], [true, 0, 1], [true, 1, 1], [true, 8, 8], [true, 64, '
    "64], [true, 100, 100], [false, -1, 1], [false, 0, 1], [false, 1, 1], [false, 8, "
    '1], [false, 64, 1], [false, 100, 1]], "engine": [[null, false], ["0.66.103", '
    'false], ["0.66.104", true], ["0.66.117", true], ["1.0.0", true], ["garbage", '
    'false]], "key": {"acp_backend": "kas", "agent": "", "agent_env": [], '
    '"extra_env": [], "forward_ssh_auth_sock": false, "harness_pin": "", '
    '"kas_telemetry": true, "launch_agent": "", "mcp_gateway_overlay": "", '
    '"mcp_gateway_socket": "", "member_id": "", "memory_mode": "persistent", '
    '"memory_store": "", "model": "", "reasoning_effort": "", "sandbox_mode": "auto",'
    ' "spawn_identity": "", "spawn_sandbox_mode": "", "spec_generation": "", '
    '"tool_search": [], "tool_surface_pinned": false, "tree_root": '
    '"dashboard:chat-1", "work_dir": "/w"}, "key_fields": ["work_dir", "agent", '
    '"model", "sandbox_mode", "spawn_sandbox_mode", "extra_env", "acp_backend", '
    '"tool_search", "memory_mode", "mcp_gateway_overlay", "mcp_gateway_socket", '
    '"reasoning_effort", "spawn_identity", "spec_generation", '
    '"forward_ssh_auth_sock", "launch_agent", "harness_pin", "agent_env", '
    '"kas_telemetry", "tree_root", "member_id", "memory_store", '
    '"tool_surface_pinned"], "min_engine": [0, 66, 104], "reason": {"backend": '
    '["backend_not_chat_shareable", false], "env": ["backend_not_chat_shareable", '
    'false], "harness": ["backend_not_chat_shareable", false], "kas_engine": '
    '["kas_engine_not_shareable", false], "member": ["backend_not_chat_shareable", '
    'false], "member_root": ["backend_not_chat_shareable", false], "memory": '
    '["backend_not_chat_shareable", false], "ok": ["backend_not_chat_shareable", '
    'false], "origin cron:nightly-digest": ["backend_not_chat_shareable", false], '
    '"origin dashboard:chat-1-1790000000": ["backend_not_chat_shareable", false], '
    '"origin myapp-agent-1": ["backend_not_chat_shareable", false], "origin '
    'slack:C1:1700000000.1": ["backend_not_chat_shareable", false], "origin '
    'wf:run-1:1": ["backend_not_chat_shareable", false], "origin+member_root '
    'cron:nightly-digest": ["backend_not_chat_shareable", false], "origin+member_root'
    ' dashboard:chat-1-1790000000": ["backend_not_chat_shareable", false], '
    '"origin+member_root myapp-agent-1": ["backend_not_chat_shareable", false], '
    '"origin+member_root slack:C1:1700000000.1": ["backend_not_chat_shareable", '
    'false], "origin+member_root wf:run-1:1": ["backend_not_chat_shareable", false], '
    '"registry": ["mcp_registry_governed", false], "sharing_disabled": '
    '["sharing_disabled", false]}}'
)

_BASE = dict(
    session_key="dashboard:chat-1-1790000000",
    memory_mode="persistent",
    sharing_enabled=True,
    backend="kiro",
    member_context=False,
    remote_workspace=False,
    kas_engine_ready=True,
    member_shares_root=False,
    harness_enabled=True,
)
_ROWS: dict[str, dict] = {
    "ok": {},
    "sharing_disabled": {"sharing_enabled": False},
    "backend": {"backend": "nope"},
    "harness": {"harness_enabled": False},
    "kas_engine": {"backend": "kas", "kas_engine_ready": False},
    "registry": {"backend": "kas", "_governed": True},
    "env": {"remote_workspace": True},
    "memory": {"memory_mode": "temporary"},
    "member": {"member_context": True},
    "member_root": {"member_context": True, "member_shares_root": True},
}
for _origin in (
    "dashboard:chat-1-1790000000",
    "cron:nightly-digest",
    "slack:C1:1700000000.1",
    "wf:run-1:1",
    "myapp-agent-1",
):
    _ROWS["origin " + _origin] = {"session_key": _origin}
    _ROWS["origin+member_root " + _origin] = {
        "session_key": _origin,
        "member_context": True,
        "member_shares_root": True,
    }


@pytest.fixture(autouse=True)
def _fabric_off(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


@pytest.mark.parametrize("sharing, configured, cap", MAIN["cap"])
def test_the_cap_is_mains(sharing, configured, cap):
    assert crs.chat_runtime_cap(sharing_enabled=sharing, configured=configured) == cap


def test_the_engine_floor_is_mains():
    assert list(crs.KAS_CHAT_SHARING_MIN_ENGINE) == MAIN["min_engine"]
    assert [[v, crs.engine_shares_chats(v)] for v, _ in MAIN["engine"]] == MAIN["engine"]


@pytest.mark.parametrize("row", sorted(_ROWS))
def test_each_refusal_is_mains(row):
    args = dict(_BASE)
    overrides = dict(_ROWS[row])
    governed = overrides.pop("_governed", False)
    args.update(overrides)
    with patch("kiro_crew.kas_registry_loopback.host_is_registry_governed", return_value=governed):
        got = [crs.chat_sharing_ineligible_reason(**args), crs.eligible_for_chat_sharing(**args)]
    assert got == MAIN["reason"][row]


def test_the_key_is_mains():
    kw = dict(
        tool_search=None,
        memory_mode="persistent",
        mcp_gateway_overlay=None,
        mcp_gateway_socket=None,
        work_dir="/w",
        agent="kirocrew",
        model="m",
        sandbox_mode="auto",
        extra_env={},
        acp_backend="kas",
        reasoning_effort="",
        spec_generation="g",
        launch_agent="",
        sandbox_tier="auto",
        forward_ssh=False,
        account_era="acct",
        tree_root="dashboard:chat-1",
        member_id="",
        memory_store="",
    )
    params = inspect.signature(crs.ChatRuntimeKey.build).parameters
    key = crs.ChatRuntimeKey.build(**{a: v for a, v in kw.items() if a in params})
    assert [f.name for f in dataclasses.fields(key)] == MAIN["key_fields"]
    assert json.loads(json.dumps(dataclasses.asdict(key), default=repr)) == MAIN["key"]
