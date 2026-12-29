"""A claude session's teardown removes the ``.claude`` folder its seed write created.

The seed is ``<work_dir>/.claude/settings.local.json``. When the work dir had no
``.claude`` folder, the seed write creates one, and the teardown that removes the seed
removes that folder too once it is empty, so a session run in a repository leaves no
new entry at its root. A folder that was already there, one made in its place, or one
that holds anything else stays, and so does a seed whose bytes are not the ones Crew
wrote. A sibling session whose create finds the folder gone makes it again.

A folder the seed write created also holds an ignore file naming the seed and itself,
so a session run in a checkout leaves ``git status`` as it was while the seed is there
(a worker's gate run in that checkout fails on a path that appears or goes). A folder
that was already there gets none.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from acp_client_helpers import _native_projection_for_fake_processes  # noqa: F401 - fixture
from acp_client_helpers import _pin_the_installed_kiro_cli_version  # noqa: F401 - fixture

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE

_SERVED = ["global.anthropic.claude-opus-5[1m]"]


@pytest.fixture(autouse=True)
def _isolated_provenance(_floor_monkeypatch):
    """Per-test provenance registries and a warm advertised-model cache."""
    from kiro_crew import model_registry
    from kiro_crew.acp import seed_provenance

    _floor_monkeypatch.setattr(seed_provenance, "_RECORDS", {})
    _floor_monkeypatch.setattr(seed_provenance, "_LIVE", {})
    _floor_monkeypatch.setattr(seed_provenance, "_SHARERS", {})
    _floor_monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", {"claude_code": _SERVED})


def _seeded(work_dir: Path) -> AcpClient:
    client = AcpClient(work_dir=work_dir, acp_backend=ACP_BACKEND_CLAUDE, permission_mode="default")
    client._write_claude_local_settings()
    assert (work_dir / ".claude" / "settings.local.json").is_file()
    return client


def _torn_down(client: AcpClient) -> None:
    """The discard-then-reset pair every production caller runs."""
    asyncio.run(client._discard_claude_settings_seed())
    client._reset_state()


def test_the_folder_the_seed_created_is_removed_with_the_seed(tmp_path):
    client = _seeded(tmp_path)

    _torn_down(client)

    assert not (tmp_path / ".claude").exists()
    assert client._claude_settings_dir_identity is None


def test_a_folder_that_was_already_there_stays(tmp_path):
    (tmp_path / ".claude").mkdir()

    _torn_down(_seeded(tmp_path))

    assert (tmp_path / ".claude").is_dir()
    assert not (tmp_path / ".claude" / "settings.local.json").exists()


def test_a_created_folder_that_holds_anything_else_stays(tmp_path):
    client = _seeded(tmp_path)
    (tmp_path / ".claude" / "commands").mkdir()

    _torn_down(client)

    assert (tmp_path / ".claude" / "commands").is_dir()
    assert not (tmp_path / ".claude" / "settings.local.json").exists()


def test_a_folder_made_in_place_of_the_created_one_stays(tmp_path):
    client = _seeded(tmp_path)
    folder = tmp_path / ".claude"
    folder.rename(tmp_path / "moved")
    folder.mkdir()
    (tmp_path / "moved" / "settings.local.json").rename(folder / "settings.local.json")

    _torn_down(client)

    assert folder.is_dir()
    assert not (folder / "settings.local.json").exists()


def test_a_sibling_starting_while_the_folder_goes_makes_it_again(tmp_path, monkeypatch):
    """The ending session's removal lands after the sibling's folder step, before its create.

    The sibling found the folder there, so the session that made it would remove it
    from under the sibling's create. The sibling's create makes it again, as its own,
    and its own teardown removes it.
    """
    from kiro_crew.acp import client_seed_ownership, seed_provenance

    removals: list[tuple[Path, tuple[int, int]]] = []
    real_remove = client_seed_ownership._remove_folder_if_empty
    monkeypatch.setattr(
        client_seed_ownership,
        "_remove_folder_if_empty",
        lambda folder, identity: removals.append((folder, identity)),
    )
    ending = _seeded(tmp_path)
    _torn_down(ending)
    assert len(removals) == 1 and (tmp_path / ".claude").is_dir()

    real_held_by_another = seed_provenance.held_by_another

    def the_ending_teardown_removes_the_folder_now(path, owner):
        while removals:
            real_remove(*removals.pop())
        return real_held_by_another(path, owner)

    monkeypatch.setattr(
        seed_provenance, "held_by_another", the_ending_teardown_removes_the_folder_now
    )
    sibling = AcpClient(
        work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE, permission_mode="default"
    )
    sibling._write_claude_local_settings()

    assert not removals
    assert sibling._claude_settings_authored is True
    assert (tmp_path / ".claude" / "settings.local.json").is_file()

    monkeypatch.setattr(client_seed_ownership, "_remove_folder_if_empty", real_remove)
    _torn_down(sibling)

    assert not (tmp_path / ".claude").exists()


def test_a_seed_whose_bytes_changed_keeps_its_file_and_folder(tmp_path):
    client = _seeded(tmp_path)
    seed = tmp_path / ".claude" / "settings.local.json"
    seed.write_text('{"permissions": {"allow": ["WebFetch(domain:example.com)"]}}\n')

    _torn_down(client)

    assert seed.read_text() == '{"permissions": {"allow": ["WebFetch(domain:example.com)"]}}\n'


#: The ignore file a folder the seed write created holds, and its bytes. Spelled out
#: here rather than imported, so the module still collects without the change.
_IGNORE_NAME = ".gitignore"
_IGNORE_BYTES = b"/settings.local.json\n/.gitignore\n"


def _ignore_file(work_dir: Path) -> Path:
    return work_dir / ".claude" / _IGNORE_NAME


def test_a_folder_the_seed_created_ignores_the_seed_and_itself(tmp_path):
    _seeded(tmp_path)

    patterns = _ignore_file(tmp_path).read_bytes().decode().splitlines()

    assert patterns == ["/settings.local.json", "/.gitignore"]


def test_a_folder_that_was_already_there_gets_no_ignore_file(tmp_path):
    (tmp_path / ".claude").mkdir()

    client = _seeded(tmp_path)

    assert not _ignore_file(tmp_path).exists()
    _torn_down(client)
    assert os.listdir(tmp_path / ".claude") == []


def test_a_created_folder_that_holds_anything_else_keeps_its_ignore_file(tmp_path):
    client = _seeded(tmp_path)
    (tmp_path / ".claude" / "settings.json").write_text("{}\n")

    _torn_down(client)

    assert sorted(os.listdir(tmp_path / ".claude")) == [".gitignore", "settings.json"]
    assert _ignore_file(tmp_path).read_bytes() == _IGNORE_BYTES


def test_an_edited_ignore_file_keeps_its_folder(tmp_path):
    client = _seeded(tmp_path)
    _ignore_file(tmp_path).write_text("/settings.local.json\n")

    _torn_down(client)

    assert _ignore_file(tmp_path).read_text() == "/settings.local.json\n"


def test_an_ignore_file_already_at_the_name_is_left_alone(tmp_path):
    from kiro_crew.acp.client_claude_seed import _write_seed_folder_ignore

    folder = tmp_path / ".claude"
    folder.mkdir()
    (folder / _IGNORE_NAME).write_text("theirs\n")

    _write_seed_folder_ignore(folder)

    assert (folder / _IGNORE_NAME).read_text() == "theirs\n"
