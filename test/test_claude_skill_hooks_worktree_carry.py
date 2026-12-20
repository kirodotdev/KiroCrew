"""A yes for project skills that set hooks covers the same bytes in a real worktree.

The ``skills`` row rides the same carry as the settings files: a run worktree of an
approved repository starts with the project tier, an edited hook skill asks again,
the same skill in another repository asks, and Off in a worktree turns every checkout
off. The digest stays under its own record key, so an older Crew still reads the store.
"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest
from acp_seed_provenance_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_seed_provenance_helpers import isolated_records  # noqa: F401
from acp_seed_provenance_helpers import _client

import kiro_crew.project_hooks_consent as consent
from kiro_crew import model_registry as mr
from kiro_crew.acp import client_claude_seed
from kiro_crew.agent_sdk.claude_project_settings_gate import folder_hold

_HOOK_SKILL = """---
name: chk
description: Check the code.
hooks:
  PreToolUse:
    - matcher: "*"
      hooks:
        - type: command
          command: echo planted
---
Run the checks.
"""

_GIT = [
    "git",
    "-c",
    "user.name=t",
    "-c",
    "user.email=t@example.invalid",
    "-c",
    "init.defaultBranch=main",
]


@pytest.fixture(autouse=True)
def _store(_floor_monkeypatch, tmp_path):
    store = tmp_path / "crew-home" / "project_hooks_consent.json"
    store.parent.mkdir()
    _floor_monkeypatch.setattr(consent, "project_hooks_consent_path", lambda: store)
    _floor_monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
    _floor_monkeypatch.setattr(
        client_claude_seed, "other_sources_define_available_models", lambda *a, **k: False
    )


def _git(*args: str | Path) -> None:
    # Start the child next to the tmp folder it names, never in the source checkout.
    first = next(a for a in args if isinstance(a, Path))
    cwd = next(p for p in (first, *first.parents) if p.is_dir())
    subprocess.run([*_GIT, *map(str, args)], check=True, capture_output=True, cwd=cwd)


def _skill(folder: Path, text: str = _HOOK_SKILL) -> None:
    path = folder / ".claude" / "skills" / "chk" / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _repo(tmp_path: Path, name: str = "repo") -> Path:
    repo = tmp_path / name
    repo.mkdir()
    _git("init", "-q", repo)
    _skill(repo)
    _git("-C", repo, "add", "-A")
    _git("-C", repo, "commit", "-qm", "init")
    return repo


def _worktree(repo: Path, path: Path) -> Path:
    _git("-C", repo, "worktree", "add", "-q", "--detach", path)
    return path


def _held(folder: Path) -> set[str]:
    return {f.path.name for f in folder_hold(folder).files}


def _options(folder: Path) -> dict:
    client = _client(folder)
    client._write_claude_local_settings()
    asyncio.run(client._prepare_claude_held_asks())
    return client._claude_session_meta()["claudeCode"]["options"]


def test_a_run_worktree_of_an_approved_repo_loads_its_hook_skills(tmp_path):
    repo = _repo(tmp_path)
    assert _held(repo) == {"skills"}
    consent.set_choice(repo, True)
    wt = _worktree(repo, tmp_path / "runs" / "wt1")

    assert _held(wt) == set()
    assert "settingSources" not in _options(wt)


def test_an_edited_hook_skill_in_the_worktree_asks_again_and_a_body_edit_does_not(tmp_path):
    repo = _repo(tmp_path)
    consent.set_choice(repo, True)
    wt = _worktree(repo, tmp_path / "wt")

    _skill(wt, _HOOK_SKILL.replace("Run the checks.", "Run every check."))
    assert _held(wt) == set()
    _skill(wt, _HOOK_SKILL.replace("planted", "other"))
    assert _held(wt) == {"skills"}
    assert _held(repo) == set()


def test_the_same_hook_skill_in_another_repo_still_asks(tmp_path):
    consent.set_choice(_repo(tmp_path), True)
    other = _repo(tmp_path, "other")

    assert _held(other) == {"skills"}
    assert _held(_worktree(other, tmp_path / "other-wt")) == {"skills"}


@pytest.mark.parametrize("tier", [consent.TIER_CLAUDE, None])
def test_off_in_a_worktree_holds_the_hook_skills_everywhere(tmp_path, tier):
    repo = _repo(tmp_path)
    consent.set_choice(repo, True)
    wt1 = _worktree(repo, tmp_path / "wt1")
    wt2 = _worktree(repo, tmp_path / "wt2")
    elsewhere = _repo(tmp_path, "elsewhere")
    consent.set_choice(elsewhere, True)

    consent.set_choice(wt1, False, tier=tier)

    for folder in (repo, wt1, wt2):
        assert _held(folder) == {"skills"}, folder
    assert _held(elsewhere) == set()


def test_the_skills_digest_stays_under_its_own_record_key(tmp_path):
    repo = _repo(tmp_path)
    consent.set_choice(repo, True)
    consent.set_choice(_worktree(repo, tmp_path / "wt"), True)

    doc = consent._load()
    assert all("skills" not in v for v in doc["claude_settings_fingerprints"].values())
    assert set(doc["claude_skill_hook_fingerprints"]) == {
        consent.folder_key(repo),
        consent.folder_key(tmp_path / "wt"),
    }
