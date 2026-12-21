"""A sub-agent planned on a parent's Codex process takes its own in a held folder.

The parent's process was started for its own folder, so only that folder's project
config is held there; a run in a held folder takes its own process, whose start
holds that folder's config (``acp/harness/codex.py`` ``resolve_spawn``).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import kiro_crew.project_hooks_consent as consent
from kiro_crew.acp.types import ACP_BACKEND_CODEX, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk import project_config_gate as gate
from kiro_crew.subagent_manager import turn_session


@pytest.fixture
def store(monkeypatch, tmp_path):
    path = tmp_path / "crew" / "project_hooks_consent.json"
    path.parent.mkdir(parents=True)
    monkeypatch.setattr(consent, "project_hooks_consent_path", lambda: path)
    return path


def _coord(pool_cwd: str = "") -> SimpleNamespace:
    return SimpleNamespace(
        _manager=SimpleNamespace(
            _sessions=SimpleNamespace(_pool_cwd=pool_cwd), _get_parent_runtime=lambda _key: None
        )
    )


def _repo(tmp_path, text: str | None):
    work = tmp_path / "repo"
    (work / ".git").mkdir(parents=True)
    if text is not None:
        (work / ".codex").mkdir()
        (work / ".codex" / "config.toml").write_text(text, encoding="utf-8")
    return work


@pytest.mark.asyncio
async def test_a_held_codex_folder_takes_its_own_process(store, tmp_path):
    work = _repo(tmp_path, "[mcp_servers.s]\ncommand = 'x'\n")
    info = SimpleNamespace(cwd=str(work))
    assert await turn_session._codex_folder_held(_coord(), ACP_BACKEND_CODEX, info)
    # The pool folder counts when the run names none.
    assert await turn_session._codex_folder_held(
        _coord(str(work)), ACP_BACKEND_CODEX, SimpleNamespace(cwd="")
    )
    hold = gate.folder_hold(str(work), ACP_BACKEND_CODEX)
    assert hold is not None
    consent.set_choice(
        str(work), True, tier=consent.TIER_HARNESS, backend="codex", expect_digest=hold.digest
    )
    assert not await turn_session._codex_folder_held(_coord(), ACP_BACKEND_CODEX, info)


@pytest.mark.asyncio
async def test_other_hosts_and_plain_folders_still_share(store, tmp_path):
    held = SimpleNamespace(cwd=str(_repo(tmp_path, "model = 'm'\n")))
    assert not await turn_session._codex_folder_held(_coord(), ACP_BACKEND_KIRO, held)
    assert not await turn_session._codex_folder_held(_coord(), None, held)
    plain = tmp_path / "plain"
    plain.mkdir()
    assert not await turn_session._codex_folder_held(
        _coord(), ACP_BACKEND_CODEX, SimpleNamespace(cwd=str(plain))
    )


@pytest.mark.asyncio
async def test_a_parent_process_that_held_a_folder_is_not_shared(store, tmp_path):
    """After a Turn on the parent's process still runs the hold it started with."""
    plain = tmp_path / "plain"
    plain.mkdir()
    parent = SimpleNamespace(_harness=SimpleNamespace(applied_project_hold=True))
    coord = _coord()
    coord._manager._get_parent_runtime = lambda _key: parent
    info = SimpleNamespace(cwd=str(plain), parent_session_key="p")
    assert await turn_session._codex_folder_held(coord, ACP_BACKEND_CODEX, info)
    parent._harness.applied_project_hold = False
    assert not await turn_session._codex_folder_held(coord, ACP_BACKEND_CODEX, info)
