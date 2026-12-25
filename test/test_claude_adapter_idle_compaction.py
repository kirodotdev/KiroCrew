"""claude-agent-acp's own idle compaction is off in every claude session envelope.

The adapter arms a timer of its own that sends ``/compact`` on an idle session,
whatever ``session.idle_compaction`` says, as a turn no Crew prompt started.
"""

from __future__ import annotations

import pytest

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE


def _plain(tmp_path) -> AcpClient:
    return AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)


def _zero_tools(tmp_path) -> AcpClient:
    client = _plain(tmp_path)
    client._spec_zero_tools = True
    return client


def _side_chat(tmp_path) -> AcpClient:
    client = AcpClient(
        work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE, side_read_only=True
    )
    client._claude_side_read_denies = ("Read(//etc/shadow)",)
    return client


def _incognito(tmp_path) -> AcpClient:
    client = _plain(tmp_path)
    client.memory_mode = "incognito"
    return client


def _settings(client: AcpClient) -> dict:
    return client._claude_session_meta()["claudeCode"]["options"]["settings"]


@pytest.mark.parametrize("build", [_plain, _zero_tools, _side_chat, _incognito])
def test_every_envelope_turns_the_adapters_idle_compaction_off(tmp_path, build):
    assert _settings(build(tmp_path))["idleCompaction"] is False


def test_inline_settings_cannot_turn_it_back_on_and_are_not_mutated(tmp_path):
    client = _plain(tmp_path)
    inline = {"idleCompaction": True}
    client._claude_local_settings_excluded = True
    client._claude_inline_settings = inline
    assert _settings(client)["idleCompaction"] is False
    assert inline == {"idleCompaction": True}
