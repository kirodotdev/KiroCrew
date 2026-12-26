# SPDX-License-Identifier: Apache-2.0
"""A server a codex session is not handed is recorded, and a bot is told why.

codex is handed only the session array: its own config's servers are switched off
(``acp.harness.codex``), so each server of the spec the array leaves out is a
withhold Kiro Crew decided. Beside the array's own (registry mode, a ``disabled``
switch, no transport), codex withholds a server whole when one of its tools is
switched off, because it has no deny channel for one tool (``tool_limit``). A shared
runtime start records them right after ``begin_session`` on create and on load,
without waiting for a host frame, and a bot whose workers run on codex reads them
from the spec before any session exists.
"""

from __future__ import annotations

import json

import pytest
from codex_session_mcp_helpers import _write_spec, agents_dir  # noqa: F401 - fixture
from test_mate_capability_catalog import MEMBER, WORKER
from test_mcp_spec_dropped_session import _shared_runtime

from kiro_crew import mate_capability_catalog as cat
from kiro_crew.acp import session_mcp
from kiro_crew.acp_backends import ACP_BACKEND_CODEX
from kiro_crew.providers.mirrors.codex import codex_projection


def withheld_not_delivered(*args):
    """The runtime's helper, imported per call so a tree without it fails per test."""
    from kiro_crew.acp.runtime_session_setup import withheld_not_delivered as helper

    return helper(*args)


SERVERS = {
    "jira": {"command": "jira-mcp"},
    "narrow": {"command": "narrow-mcp", "disabledTools": ["delete_[ab]*"]},
    "off": {"command": "off-mcp", "disabled": True},
}


def test_the_codex_array_names_a_server_an_unmatchable_tool_pattern_withholds(
    agents_dir, tmp_path  # noqa: F811
):
    _write_spec(agents_dir, servers=SERVERS, tools=["*"])
    projection = codex_projection("kirocrew")
    names = {e["name"] for e in projection.params["mcpServers"]}
    assert "jira" in names and not names & {"narrow", "off"}
    assert dict(projection.withheld_servers) == {"narrow": "tool_limit", "off": "switched_off"}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["create", "load"])
async def test_a_shared_runtime_codex_session_records_it_without_a_host_frame(
    tmp_path, monkeypatch, agents_dir, path  # noqa: F811
):
    from kiro_crew import agent as agent_mod

    # The spec is read from this test's own agents directory, never the machine's.
    assert agent_mod.KIRO_AGENTS_DIR == agents_dir and agents_dir.is_relative_to(tmp_path)
    monkeypatch.setattr(session_mcp, "_mcp_registry_mode", lambda: True)
    _write_spec(agents_dir, servers={"jira": {"command": "jira-mcp"}}, tools=["*"])
    rt = _shared_runtime(tmp_path, monkeypatch, ACP_BACKEND_CODEX)
    chat = tmp_path / "chat"
    chat.mkdir()
    if path == "create":
        handle = await rt.create_session(cwd=str(chat), agent="kirocrew")
    else:
        handle = await rt.load_session("", "s-1", cwd=str(chat), agent="kirocrew")
    # No frame has arrived: on codex nothing else can start it, so it does not wait.
    assert handle.mcp_session_report().payload()["withheld"] == {"jira": "registry"}


@pytest.mark.parametrize(
    "entry, code",
    [
        (None, "stub_withdrawn"),
        ({"command": "o"}, "stub_withdrawn"),
        ({"command": "o", "disabled": True}, "switched_off"),
    ],
)
def test_a_withdrawn_worker_stub_gets_the_code_the_later_spec_gives(entry, code):
    spec = {"mcpServers": {} if entry is None else {"outlook": entry}}
    assert withheld_not_delivered((), spec, frozenset({"outlook"}), []) == (("outlook", code),)


def test_a_marked_stub_outside_registry_mode_is_not_called_withheld(monkeypatch):
    monkeypatch.setattr(session_mcp, "_mcp_registry_mode", lambda: False)
    spec = {"mcpServers": {"outlook": {"command": "o", "type": "registry"}}}
    assert withheld_not_delivered((), spec, frozenset({"outlook"}), []) == ()


def test_a_whole_array_withhold_codes_no_withdrawn_stub():
    # A mirror that withheld its whole array hands back no spec; its stubs went with it.
    held = (("off", "switched_off"),)
    assert withheld_not_delivered(held, None, frozenset({"outlook"}), []) == held


def test_a_stub_the_spec_never_selects_is_not_called_tool_limited(
    agents_dir, tmp_path  # noqa: F811
):
    _write_spec(agents_dir, servers={"jira": {"command": "jira-mcp"}}, tools=["@jira"])
    (agents_dir.parent / "settings-mcp.json").write_text(
        json.dumps({"mcpServers": {"narrow": {"command": "n", "disabledTools": ["delete"]}}}),
        encoding="utf-8",
    )
    stub = {"name": "narrow", "command": "stub", "args": [], "env": []}
    projection = codex_projection("kirocrew", stub_server_names=("narrow",), stub_elements=[stub])
    assert "narrow" not in dict(projection.withheld_servers)


def test_a_name_the_final_array_carries_is_delivered():
    held = (("jira", "registry"), ("off", "switched_off"))
    servers = [{"name": "jira", "command": "j"}]
    assert withheld_not_delivered(held, {}, frozenset(), servers) == (("off", "switched_off"),)


# ── the reader: a bot whose workers run on codex is told before any session ──


def test_a_codex_bots_spec_names_a_tool_limited_server_before_any_session(monkeypatch):
    from kiro_crew import mate_worker

    spec = json.loads(json.dumps(WORKER))
    spec["tools"].append("@outlook")
    spec["mcpServers"]["outlook"] = {"command": "outlook-mcp", "disabledTools": ["send_[ab]*"]}
    monkeypatch.setattr(
        mate_worker, "crewmate_worker_backend", lambda _cfg, _m=None: ACP_BACKEND_CODEX
    )
    assert cat.spec_unusable(spec, MEMBER) == {
        "outlook": "one of its tools is switched off, and this harness cannot switch off one tool"
    }


def test_the_projection_and_the_spec_reading_agree(agents_dir, tmp_path):  # noqa: F811
    _write_spec(agents_dir, servers=SERVERS, tools=["*"])
    projection = codex_projection("kirocrew")
    spec = {"tools": ["*"], "mcpServers": json.loads(json.dumps(SERVERS))}
    from kiro_crew.acp.session_mcp_withheld import spec_withheld

    read = spec_withheld("kirocrew", spec, tool_limit_withheld=True)
    assert dict(read) == dict(projection.withheld_servers)
