"""A running Claude chat keeps carrying CLAUDE.local.md after a Turn on.

The session's envelope left the held ``local`` source out when it was built, so Claude
Code does not read the file in that session. A Turn on saved later changes the folder,
not the running session: the steering load follows the session's own record
(``local_memory_held``), so a compaction in that chat keeps the owner's local notes.
"""

from __future__ import annotations

import asyncio
import json

import pytest
import test_claude_shared_runtime as shared
from acp_seed_provenance_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_seed_provenance_helpers import isolated_records  # noqa: F401
from acp_seed_provenance_helpers import _client

import kiro_crew.project_hooks_consent as consent
from kiro_crew import model_registry as mr
from kiro_crew.acp import client_claude_seed
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.context_assembly.inclusion import steering_resources_part
from kiro_crew.providers.acp import AcpProvider

harness = shared.harness

_HOOKS = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo x"}]}]}}


@pytest.fixture(autouse=True)
def _store(_floor_monkeypatch, tmp_path):
    store = tmp_path / "crew-home" / "project_hooks_consent.json"
    store.parent.mkdir()
    _floor_monkeypatch.setattr(consent, "project_hooks_consent_path", lambda: store)
    _floor_monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
    _floor_monkeypatch.setattr(
        client_claude_seed, "other_sources_define_available_models", lambda *a, **k: False
    )


def _held_local(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".claude").mkdir()
    (repo / ".claude" / "settings.local.json").write_text(json.dumps(_HOOKS), encoding="utf-8")
    (repo / "CLAUDE.local.md").write_text("My notes.", encoding="utf-8")
    return repo


def _carried(repo, local_memory_held) -> str:
    return steering_resources_part(
        agent=None,
        provider_type="claude_code",
        essentials="[member]",
        context_groups=None,
        project=str(repo),
        loads_project_memory=True,
        local_memory_held=local_memory_held,
    )


def test_a_turn_on_does_not_drop_claude_local_md_from_the_running_chat(tmp_path):
    repo = _held_local(tmp_path)
    client = _client(repo)
    assert client.local_memory_held is None  # no envelope built yet
    client._write_claude_local_settings()
    asyncio.run(client._prepare_claude_held_asks())
    options = client._claude_session_meta()["claudeCode"]["options"]
    assert "local" not in options["settingSources"]
    assert client.local_memory_held is True
    assert client.local_memory_state() == "held"

    consent.set_choice(str(repo), True, tier=consent.TIER_CLAUDE)  # the owner's Turn on

    # The running chat's compaction still carries the file it does not load itself.
    assert _carried(repo, client.local_memory_held) == "My notes."
    # A new session reads the folder: it now loads the local source, so no copy.
    assert _carried(repo, None) == ""


def test_an_unheld_folder_records_the_local_source_as_loaded(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "CLAUDE.local.md").write_text("My notes.", encoding="utf-8")
    client = _client(repo)
    client._write_claude_local_settings()
    asyncio.run(client._prepare_claude_held_asks())
    client._claude_session_meta()

    assert client.local_memory_held is False
    assert client.local_memory_state() == "loaded"
    assert _carried(repo, client.local_memory_held) == ""


@pytest.mark.parametrize("state", [True, False, None])
def test_a_shared_claude_chat_reads_its_own_record(harness, tmp_path, state):
    plane = shared._Plane({"sessionId": "s-1", "modes": {"currentModeId": "default"}})
    runtime = shared._claude_runtime(plane)
    session = asyncio.run(runtime.create_session(cwd=str(tmp_path), agent="kirocrew"))
    runtime._session_harness_states["s-1"]._claude_local_memory_held = state
    provider = AcpProvider.__new__(AcpProvider)
    provider._client = AcpSessionProvider(session, runtime)
    try:
        assert provider.local_memory_held is state
    finally:
        asyncio.run(runtime.terminate_session("s-1"))
