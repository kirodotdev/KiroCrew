"""A claude session's seed write reaches ``.claude`` through one pin, never by name again.

The seed is ``<work_dir>/.claude/settings.local.json`` and the work dir is often a
checked-out project. The write refuses a ``.claude`` that is a link, then pins the folder
and creates, re-seeds and moves the seed aside through that pin. So a ``.claude`` swapped
for a link after the check cannot send any of the three somewhere else: each stays in
the pinned folder, is taken back there, and Crew claims nothing at the swapped name. With
no ``dir_fd`` the calls go by path under a pin that refuses the swap or the link itself.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path

import pytest
from acp_client_helpers import _native_projection_for_fake_processes  # noqa: F401 - fixture
from acp_client_helpers import _pin_the_installed_kiro_cli_version  # noqa: F401 - fixture
from acp_seed_provenance_helpers import _empty_claude_settings_tiers  # noqa: F401 - fixture

import kiro_crew.acp.client as acp_client
from conftest import requires_symlinks
from kiro_crew import platform_compat
from kiro_crew.acp import client_claude_seed, seed_provenance
from kiro_crew.acp.client import AcpClient, ClaudeAcpClient
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE
from kiro_crew.atomic_write import pinned_parent_replace_supported

_SERVED = ["global.anthropic.claude-opus-5[1m]"]
_SEED = "settings.local.json"


@pytest.fixture(autouse=True)
def _isolated_provenance(_floor_monkeypatch):
    """Per-test provenance registries and a warm advertised-model cache."""
    from kiro_crew import model_registry

    _floor_monkeypatch.setattr(seed_provenance, "_RECORDS", {})
    _floor_monkeypatch.setattr(seed_provenance, "_LIVE", {})
    _floor_monkeypatch.setattr(seed_provenance, "_SHARERS", {})
    _floor_monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", {"claude_code": _SERVED})


def _client(work_dir: Path) -> AcpClient:
    work_dir.mkdir(exist_ok=True)
    return AcpClient(work_dir=work_dir, acp_backend=ACP_BACKEND_CLAUDE, permission_mode="default")


def _outside(tmp_path: Path, held: bytes | None = None) -> Path:
    """A folder beside the work dir, holding someone else's settings file when *held*."""
    outside = tmp_path / "outside"
    outside.mkdir()
    if held is not None:
        (outside / _SEED).write_bytes(held)
    return outside


def _swap_for_a_link(folder: Path, outside: Path) -> Path:
    """Put a link to *outside* where *folder* is; the folder the seed write pinned.

    Windows refuses to rename a folder that is pinned, which keeps the name on it.
    """
    moved = folder.with_name(".claude.moved")
    try:
        folder.rename(moved)  # rename-ok: the swap under test; a refusal is handled here
    except OSError:
        return folder
    folder.symlink_to(outside, target_is_directory=True)
    return moved


def _refused(client: AcpClient) -> bool:
    """Run the seed write; whether it refused the folder with ``OSError``."""
    try:
        client._write_claude_local_settings()
    except OSError:
        return True
    return False


def _mode(folder: Path) -> str:
    return json.loads((folder / _SEED).read_text(encoding="utf-8"))["permissions"]["defaultMode"]


@requires_symlinks
@pytest.mark.parametrize("folder_is_there", [True, False], ids=["folder_there", "folder_missing"])
def test_a_folder_swapped_before_the_create_leaves_no_seed_and_no_claim(
    tmp_path, monkeypatch, folder_is_there
):
    work, outside = tmp_path / "work", _outside(tmp_path)
    client = _client(work)
    folder = work / ".claude"
    if folder_is_there:
        folder.mkdir()
    pinned: list[Path] = []
    real_held = seed_provenance.held_by_another

    def swap_after_the_folder_step(path, owner):
        if not pinned:
            pinned.append(_swap_for_a_link(folder, outside))
        return real_held(path, owner)

    monkeypatch.setattr(seed_provenance, "held_by_another", swap_after_the_folder_step)

    # The create stays in the pinned folder and is taken back, or (no ``dir_fd``) the
    # write's own pin refuses the link: either way nothing is left and nothing claimed.
    assert _refused(client)
    assert os.listdir(outside) == []
    assert not (pinned[0] / _SEED).exists()
    assert client._claude_settings_authored is False


@requires_symlinks
@pytest.mark.parametrize("swap", ["before_the_move_aside", "after_the_move_aside"])
def test_a_folder_swapped_during_a_reseed_is_taken_back_and_not_claimed(
    tmp_path, monkeypatch, swap
):
    work = tmp_path / "work"
    client = _client(work)
    client._write_claude_local_settings()
    folder = work / ".claude"
    # Before the move-aside the other folder holds Crew's own bytes, so a move-aside
    # that reached it by name would take that file for the seed and overwrite it.
    # Windows holds one pin from the move-aside to the write, which refuses the swap.
    held = (folder / _SEED).read_bytes() if swap == "before_the_move_aside" else b"THEIRS"
    outside = _outside(tmp_path, held)
    pinned: list[Path] = []
    real_claim = ClaudeAcpClient._claim_pathname_if_ours

    def swap_around_the_move_aside(path, expectation, **pin):
        if swap == "before_the_move_aside" and not pinned:
            pinned.append(_swap_for_a_link(folder, outside))
        claimed = real_claim(path, expectation, **pin)
        if swap == "after_the_move_aside" and not pinned:
            pinned.append(_swap_for_a_link(folder, outside))
        return claimed

    monkeypatch.setattr(
        ClaudeAcpClient, "_claim_pathname_if_ours", staticmethod(swap_around_the_move_aside)
    )
    client._permission_mode = "acceptEdits"
    refused = _refused(client)

    assert os.listdir(outside) == [_SEED]
    assert (outside / _SEED).read_bytes() == held
    # Only a swap that happened is refused: the re-seed stayed in the pinned folder
    # and is taken back there, and Crew claims nothing at the name.
    assert refused == (pinned[0] != folder)
    assert client._claude_settings_authored is not refused
    left = b"".join(entry.read_bytes() for entry in pinned[0].iterdir())
    assert (b'"acceptEdits"' in left) is not refused
    assert (b'"default"' in left) is refused  # the earlier seed, at its name or aside


@requires_symlinks
def test_a_folder_swapped_before_the_pin_is_refused(tmp_path, monkeypatch):
    work, outside = tmp_path / "work", _outside(tmp_path)
    client = _client(work)
    folder = work / ".claude"
    folder.mkdir()
    real_render = ClaudeAcpClient._render_claude_settings_payload

    def swap_after_the_link_check(self):
        _swap_for_a_link(folder, outside)
        return real_render(self)

    monkeypatch.setattr(
        ClaudeAcpClient, "_render_claude_settings_payload", swap_after_the_link_check
    )
    with pytest.raises(OSError):
        client._write_claude_local_settings()

    assert os.listdir(outside) == []
    assert client._claude_settings_authored is False


@requires_symlinks
def test_the_move_aside_refuses_a_linked_folder(tmp_path):
    outside = _outside(tmp_path, b"crew-bytes")
    work = tmp_path / "work"
    work.mkdir()
    (work / ".claude").symlink_to(outside, target_is_directory=True)
    expectation = (len(b"crew-bytes"), seed_provenance.digest("crew-bytes"))

    claimed = ClaudeAcpClient._claim_pathname_if_ours(work / ".claude" / _SEED, expectation)

    assert claimed is None
    assert os.listdir(outside) == [_SEED]
    assert (outside / _SEED).read_bytes() == b"crew-bytes"


def test_a_platform_without_dir_fd_seeds_reseeds_and_tears_down_by_path(tmp_path, monkeypatch):
    """No ``dir_fd``: the pin is still taken and every call goes by path beneath it."""
    monkeypatch.setattr(client_claude_seed, "pinned_parent_replace_supported", lambda: False)
    client = _client(tmp_path)
    folder = tmp_path / ".claude"

    client._write_claude_local_settings()
    assert _mode(folder) == "default"
    assert sorted(os.listdir(folder)) == [".gitignore", _SEED]
    client._permission_mode = "acceptEdits"
    client._write_claude_local_settings()
    assert _mode(folder) == "acceptEdits"
    assert sorted(os.listdir(folder)) == [".gitignore", _SEED]

    asyncio.run(client._discard_claude_settings_seed())
    client._reset_state()
    assert not folder.exists()


def test_without_dir_fd_one_pin_spans_the_move_aside_and_the_write(tmp_path, monkeypatch):
    """Two pins would let another folder take the name between the two steps."""
    monkeypatch.setattr(client_claude_seed, "pinned_parent_replace_supported", lambda: False)
    client = _client(tmp_path)
    client._write_claude_local_settings()
    pins: list[int] = []
    shared: list[int | None] = []
    real_pin = platform_compat.pin_directory
    real_claim = ClaudeAcpClient._claim_pathname_if_ours
    real_write = client_claude_seed.atomic_write

    def recording_pin(path, **options):
        pins.append(real_pin(path, **options))
        return pins[-1]

    def claim_noting_the_pin(path, expectation, **pin):
        shared.append(pin.get("parent_fd"))
        return real_claim(path, expectation, **pin)

    def write_under_the_same_pin(*args, **kwargs):
        os.fstat(shared[0])  # still open: the pin the move-aside ran under
        return real_write(*args, **kwargs)

    monkeypatch.setattr(platform_compat, "pin_directory", recording_pin)
    monkeypatch.setattr(
        ClaudeAcpClient, "_claim_pathname_if_ours", staticmethod(claim_noting_the_pin)
    )
    monkeypatch.setattr(acp_client, "atomic_write", write_under_the_same_pin)
    client._permission_mode = "acceptEdits"
    client._write_claude_local_settings()

    assert shared[0] is not None and shared[0] in pins
    assert _mode(tmp_path / ".claude") == "acceptEdits"


def test_a_folder_removed_before_the_pin_is_made_again(tmp_path, monkeypatch):
    """A sibling's teardown removes the empty folder between the folder check and the pin."""
    folder = tmp_path / ".claude"
    folder.mkdir()
    client = _client(tmp_path)
    real_pin = platform_compat.pin_directory
    removed: list[Path] = []

    def the_folder_goes_first(path, **options):
        if not removed:
            removed.append(Path(path))
            os.rmdir(path)
        return real_pin(path, **options)

    monkeypatch.setattr(platform_compat, "pin_directory", the_folder_goes_first)
    client._write_claude_local_settings()

    assert removed == [folder]
    assert _mode(folder) == "default"
    assert client._claude_settings_dir_identity is not None


@requires_symlinks
@pytest.mark.skipif(
    not pinned_parent_replace_supported(),
    reason="the name is compared with the pin only where there is a dir_fd",
)
def test_a_seed_edited_in_place_survives_the_take_back(tmp_path, monkeypatch):
    work, outside = tmp_path / "work", _outside(tmp_path)
    client = _client(work)
    real = client_claude_seed._seed_folder_still_named

    def edit_before_comparison(folder, pin):
        moved = _swap_for_a_link(folder, outside)
        with (moved / _SEED).open("ab") as handle:
            handle.write(b"!")
        return real(folder, pin)

    monkeypatch.setattr(client_claude_seed, "_seed_folder_still_named", edit_before_comparison)
    assert _refused(client)
    assert (work / ".claude.moved" / _SEED).read_bytes().endswith(b"!")
    assert os.listdir(outside) == [] and client._claude_settings_authored is False


@requires_symlinks
def test_a_pin_refused_by_a_link_drops_the_authorship_of_a_live_seed(tmp_path, monkeypatch):
    """The settings a session reads at the name are not Crew's, so it governs nothing."""
    work, outside = tmp_path / "work", _outside(tmp_path, b"THEIRS")
    client = _client(work)
    client._write_claude_local_settings()
    client._session_mcp_cache = [{"name": "crew-tools"}]
    real_render = ClaudeAcpClient._render_claude_settings_payload

    def swap_after_the_ownership_check(self):
        _swap_for_a_link(work / ".claude", outside)
        return real_render(self)

    monkeypatch.setattr(
        ClaudeAcpClient, "_render_claude_settings_payload", swap_after_the_ownership_check
    )
    assert _refused(client)

    assert client._claude_settings_authored is False
    assert client._permission_surface_governed is False
    assert client._claude_settings_claim_unrevoked is True
    assert client._session_mcp_cache is None
    assert (outside / _SEED).read_bytes() == b"THEIRS" and os.listdir(outside) == [_SEED]


@pytest.mark.skipif(
    os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a folder its owner cannot read",
)
def test_a_pin_refused_on_an_unreadable_folder_ends_a_sharers_validation(tmp_path):
    owner, sharer = _client(tmp_path), _client(tmp_path)
    owner._write_claude_local_settings()
    sharer._write_claude_local_settings()
    assert sharer._permission_surface_share_validated is True
    folder = tmp_path / ".claude"
    (folder / _SEED).unlink()
    folder.chmod(0o300)
    try:
        assert _refused(sharer)
    finally:
        folder.chmod(0o700)

    assert sharer._permission_surface_share_validated is False
    assert sharer._permission_surface_governed is False


@pytest.mark.skipif(
    os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a folder its owner cannot read",
)
@pytest.mark.parametrize("held", [b"THEIRS", None], ids=["someone_elses_settings", "empty"])
def test_a_pin_refused_on_another_folder_drops_the_authorship(tmp_path, monkeypatch, held):
    """The name reads something other than the seed Crew wrote, so Crew governs nothing there."""
    work = tmp_path / "work"
    client = _client(work)
    client._write_claude_local_settings()
    folder = work / ".claude"
    real_render = ClaudeAcpClient._render_claude_settings_payload

    def another_folder_after_the_ownership_check(self):
        folder.rename(work / ".claude.moved")  # rename-ok: the swap under test
        folder.mkdir()
        if held is not None:
            (folder / _SEED).write_bytes(held)
        folder.chmod(0o300)
        return real_render(self)

    monkeypatch.setattr(
        ClaudeAcpClient, "_render_claude_settings_payload", another_folder_after_the_ownership_check
    )
    try:
        assert _refused(client)
    finally:
        folder.chmod(0o700)

    assert client._claude_settings_authored is False
    assert client._permission_surface_governed is False
    assert client._claude_settings_claim_unrevoked is True
    assert os.listdir(folder) == ([_SEED] if held is not None else [])
    assert held is None or (folder / _SEED).read_bytes() == held


@pytest.mark.skipif(
    os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a folder its owner cannot read",
)
@pytest.mark.parametrize("mode", [0o300, 0o100, 0o000], ids=["mode_300", "mode_100", "mode_000"])
def test_a_pin_refused_on_the_seeds_own_folder_drops_the_authorship(tmp_path, monkeypatch, mode):
    """Without the pin Crew cannot vouch for the name, whatever a read by name answers."""
    client = _client(tmp_path)
    client._write_claude_local_settings()
    folder = tmp_path / ".claude"
    seed = (folder / _SEED).read_bytes()
    real_render = ClaudeAcpClient._render_claude_settings_payload

    def unreadable_after_the_ownership_check(self):
        folder.chmod(mode)
        return real_render(self)

    monkeypatch.setattr(
        ClaudeAcpClient, "_render_claude_settings_payload", unreadable_after_the_ownership_check
    )
    client._permission_mode = "acceptEdits"
    try:
        assert _refused(client)
    finally:
        folder.chmod(0o700)

    assert client._claude_settings_authored is False
    assert client._permission_surface_governed is False
    assert client._claude_settings_claim_unrevoked is True
    assert (folder / _SEED).read_bytes() == seed


def test_a_pin_refused_on_a_name_that_keeps_vanishing_drops_the_authorship(tmp_path, monkeypatch):
    """Nothing is at the name, so no seed of Crew's is there for a session to read."""
    client = _client(tmp_path)
    client._write_claude_local_settings()
    real_pin = platform_compat.pin_directory

    def the_folder_goes_before_every_pin(path, **options):
        shutil.rmtree(path)
        return real_pin(path, **options)

    monkeypatch.setattr(platform_compat, "pin_directory", the_folder_goes_before_every_pin)
    assert _refused(client)

    assert not (tmp_path / ".claude").exists()
    assert client._claude_settings_authored is False
    assert client._permission_surface_governed is False
    assert client._claude_settings_claim_unrevoked is True
