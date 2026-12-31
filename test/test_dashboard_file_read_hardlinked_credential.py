"""A dashboard file read refuses a second hard-link name for a file the name check refuses.

The sensitive-path gate matches names. A hard link gives ``token_signing.key`` an
ordinary name with the same inode, so the name check passes it. The shared open
prefix (``_open_checked_file``) compares the opened file's identity with the masked
credential leaves and refuses a match.
"""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew import sandbox
from kiro_crew.config.paths import config_dir
from kiro_crew.dashboard.handlers import api_file_read

pytestmark = pytest.mark.skipif(not hasattr(os, "link"), reason="needs os.link")


def _make_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/api/file-read", api_file_read)
    return as_owner(app)


@pytest.fixture
def mock_sel():
    with patch("kiro_crew.sel.sel") as m:
        m.return_value = MagicMock()
        yield m.return_value


@pytest.fixture
def only_the_test_home(tmp_path, monkeypatch):
    # The helpers also walk the default homes under ``Path.home()``, which the suite does
    # not redirect, so a real credential file on the host would leak into the set.
    monkeypatch.setattr(sandbox, "_masked_crew_home_roots", lambda: [str(config_dir())])
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


@pytest.fixture
def signing_key(only_the_test_home):
    home = config_dir()
    home.mkdir(parents=True, exist_ok=True)
    key = home / "token_signing.key"
    key.write_bytes(b"inert-placeholder-signing-key-00")
    return key


@pytest.mark.asyncio
async def test_a_hard_link_to_the_signing_key_is_refused(tmp_path, mock_sel, signing_key):
    alias = tmp_path / "workplace" / "hl_key"
    alias.parent.mkdir()
    os.link(signing_key, alias)

    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/file-read", params={"path": str(alias)})
        body = await resp.text()

    assert resp.status == 400, body
    assert "inert-placeholder" not in body


@pytest.mark.asyncio
async def test_an_alias_unlinked_after_the_open_is_still_refused(
    tmp_path, monkeypatch, mock_sel, signing_key
):
    # Another process removes the alias between the open and the fstat: the leaf is back
    # at one link, and the open descriptor still reads the key.
    from kiro_crew.dashboard import handlers

    alias = tmp_path / "hl_key"
    os.link(signing_key, alias)
    real_open = handlers.files._open_rb_nofollow

    def open_then_unlink(path):
        fd = real_open(path)
        os.unlink(path)
        return fd

    monkeypatch.setattr(handlers.files, "_open_rb_nofollow", open_then_unlink)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/file-read", params={"path": str(alias)})
        body = await resp.text()

    assert resp.status == 400, body
    assert "inert-placeholder" not in body


@pytest.mark.asyncio
async def test_an_ordinary_hard_linked_file_is_still_served(tmp_path, mock_sel, signing_key):
    # A second name alone is not the signal: git, pnpm and snapshot tools make them.
    original = tmp_path / "notes.md"
    original.write_text("hello")
    os.link(original, tmp_path / "notes-link.md")

    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/file-read", params={"path": str(tmp_path / "notes-link.md")})
        body = await resp.text()

    assert resp.status == 200, body
    assert "hello" in body


def _refused(path) -> bool:
    return sandbox.credential_alias_refused(os.stat(path), str(path))


def test_a_single_link_file_at_its_own_path_is_never_compared(tmp_path, monkeypatch):
    # The common case reads one lstat and lists nothing.
    def no_list():
        raise AssertionError("listed the refused files for a single-link file")

    monkeypatch.setattr(sandbox, "_name_check_targets", no_list)
    plain = tmp_path / "notes.md"
    plain.write_text("hello")

    assert _refused(plain) is False


def test_a_symlinked_leaf_is_judged_by_its_referent(tmp_path, only_the_test_home):
    # A dotfile manager symlinks ``.env``; a hard link to the file it points at is the
    # same credential under a third name.
    home = config_dir()
    home.mkdir(parents=True, exist_ok=True)
    referent = tmp_path / "dotfiles" / "env"
    referent.parent.mkdir()
    referent.write_text("PLACEHOLDER=inert\n")
    os.symlink(referent, home / ".env")
    os.link(referent, tmp_path / "alias")

    assert _refused(tmp_path / "alias") is True


async def _read(path) -> tuple[int, str]:
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/file-read", params={"path": str(path)})
        return resp.status, await resp.text()


def _link_out(original, tmp_path):
    original.parent.mkdir(parents=True, exist_ok=True)
    original.write_text("inert-placeholder-value")
    alias = tmp_path / "alias"
    os.link(original, alias)
    return alias


@pytest.mark.asyncio
@pytest.mark.parametrize("leaf", [".local_secret", "security_policy.json"])
async def test_a_hard_link_to_a_readable_data_home_leaf_is_refused(
    tmp_path, mock_sel, only_the_test_home, leaf
):
    # Sandboxed code reads these by design, so the spawn-time set leaves them out. The
    # dashboard refuses a direct read of both, and a second name gets the same answer.
    alias = _link_out(config_dir() / leaf, tmp_path)

    status, body = await _read(alias)

    assert status == 400, body
    assert "inert-placeholder" not in body


@pytest.mark.asyncio
@pytest.mark.parametrize("leaf", [".npmrc", ".netrc", ".kube/config", ".docker/config.json"])
async def test_a_hard_link_to_a_home_credential_file_is_refused(
    tmp_path, mock_sel, only_the_test_home, leaf
):
    alias = _link_out(only_the_test_home / leaf, tmp_path)

    status, body = await _read(alias)

    assert status == 400, body
    assert "inert-placeholder" not in body


@pytest.mark.asyncio
@pytest.mark.parametrize("directory", [".ssh", ".aws"])
async def test_a_hard_link_to_a_file_in_a_refused_directory_is_refused(
    tmp_path, mock_sel, only_the_test_home, directory
):
    alias = _link_out(only_the_test_home / directory / "credentials", tmp_path)

    status, body = await _read(alias)

    assert status == 400, body
    assert "inert-placeholder" not in body


_NAMED_FILES = (
    ("crew", ".local_secret"),
    ("crew", "security_policy.json"),
    ("crew", "token_signing.key"),
    ("home", ".npmrc"),
    ("home", ".netrc"),
    ("home", ".pypirc"),
    ("home", ".git-credentials"),
    ("home", ".kube/config"),
    ("home", ".docker/config.json"),
)


def test_every_file_the_name_check_refuses_is_refused_under_another_name(
    tmp_path, only_the_test_home
):
    # Fails when one of these files is missing from the comparison, or when the name
    # check stops refusing it (then this list, not the comparison, needs changing).
    from kiro_crew.security import is_sensitive_path

    missing = []
    for index, (root, leaf) in enumerate(_NAMED_FILES):
        path = (config_dir() if root == "crew" else only_the_test_home) / leaf
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("inert")
        assert is_sensitive_path(str(path)), path
        alias = tmp_path / f"alias-{index}"
        os.link(path, alias)
        if not _refused(alias):
            missing.append(str(path))
    assert missing == []


@pytest.mark.asyncio
async def test_a_directory_member_alias_unlinked_after_the_open_is_still_refused(
    tmp_path, monkeypatch, mock_sel, only_the_test_home
):
    # The descriptor counts one link once the alias is gone, so the link count alone
    # would skip the walk; the path is looked up again instead.
    from kiro_crew.dashboard import handlers

    alias = _link_out(only_the_test_home / ".aws" / "credentials", tmp_path)
    real_open = handlers.files._open_rb_nofollow

    def open_then_unlink(path):
        fd = real_open(path)
        os.unlink(path)
        return fd

    monkeypatch.setattr(handlers.files, "_open_rb_nofollow", open_then_unlink)
    status, body = await _read(alias)

    assert status == 400, body
    assert "inert-placeholder" not in body


@pytest.mark.asyncio
async def test_a_hard_link_into_an_app_declared_mask_directory_is_refused(
    tmp_path, monkeypatch, mock_sel, only_the_test_home
):
    # An app's declared mask directory reaches the walk through the spawn-time leaf set.
    declared = "apps/demo/data/state"
    real_leaves = sandbox._hardlink_refused_leaves
    monkeypatch.setattr(
        sandbox, "_hardlink_refused_leaves", lambda: real_leaves() | frozenset({declared})
    )
    alias = _link_out(config_dir() / declared / "token", tmp_path)

    status, body = await _read(alias)

    assert status == 400, body
    assert "inert-placeholder" not in body


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX directory modes that bind the test's own user",
)
async def test_a_refused_directory_that_cannot_be_listed_refuses_a_hard_linked_read(
    tmp_path, mock_sel, only_the_test_home
):
    # Traversal without listing: the walk cannot prove the file is not inside.
    alias = _link_out(only_the_test_home / ".aws" / "credentials", tmp_path)
    aws = only_the_test_home / ".aws"
    aws.chmod(0o300)
    try:
        status, body = await _read(alias)
    finally:
        aws.chmod(0o700)

    assert status == 400, body
    assert "inert-placeholder" not in body


@pytest.mark.asyncio
async def test_a_hard_linked_project_file_is_served_beside_a_large_refused_directory(
    tmp_path, mock_sel, only_the_test_home
):
    # The walk has no file cap that turns a big directory into a refusal.
    ssh = only_the_test_home / ".ssh"
    ssh.mkdir()
    for index in range(2000):
        (ssh / f"known_{index}").write_text("x")
    original = tmp_path / "notes.md"
    original.write_text("hello")
    os.link(original, tmp_path / "notes-link.md")

    status, body = await _read(tmp_path / "notes-link.md")

    assert status == 200, body
    assert "hello" in body


def _one_wsl_profile(monkeypatch, gate_paths, profile) -> None:
    # One profile on this drive, which is not a link: it resolves to itself.
    listed = (((str(profile), str(profile)),), (), ())
    monkeypatch.setattr(gate_paths, "_wsl_windows_profiles", lambda **_: listed)


def test_a_hard_link_to_a_wsl_windows_profile_leaf_is_refused(
    tmp_path, monkeypatch, only_the_test_home
):
    # The read gate anchors every entry under each WSL Windows profile too.
    from kiro_crew.security import paths as gate_paths

    profile = tmp_path / "mnt" / "c" / "Users" / "someone"
    _one_wsl_profile(monkeypatch, gate_paths, profile)
    alias = _link_out(profile / ".kiro" / "crew" / "token_signing.key", tmp_path)

    assert _refused(alias) is True


def test_a_users_folder_that_was_not_listed_refuses_a_multi_linked_file(
    tmp_path, monkeypatch, only_the_test_home
):
    # A drive whose users folder has not answered names no profile, so the set is partial.
    from kiro_crew.security import paths as gate_paths

    fenced = str(tmp_path / "mnt" / "d" / "Users")
    monkeypatch.setattr(gate_paths, "_wsl_windows_profiles", lambda **_: ((), (), (fenced,)))
    original = tmp_path / "notes.md"
    original.write_text("hello")
    os.link(original, tmp_path / "notes-link.md")

    assert _refused(tmp_path / "notes-link.md") is True


def test_a_hard_link_under_the_os_home_override_is_refused(
    tmp_path, monkeypatch, only_the_test_home
):
    os_home = tmp_path / "pod-home"
    os_home.mkdir()
    monkeypatch.setenv("KIROCREW_OS_HOME", str(os_home))
    alias = _link_out(os_home / ".npmrc", tmp_path)

    assert _refused(alias) is True


def test_a_hard_link_to_a_keystone_publish_temp_is_refused(tmp_path, only_the_test_home):
    # The temp an atomic write renames over a keystone leaf holds the leaf's bytes.
    home = config_dir()
    home.mkdir(parents=True, exist_ok=True)
    (home / "token_signing.key").write_text("inert")
    alias = _link_out(home / "tmpabc123.tmp", tmp_path)

    assert _refused(alias) is True


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX directory modes that bind the test's own user",
)
def test_a_target_that_cannot_be_stat_ed_refuses_a_multi_linked_file(tmp_path, only_the_test_home):
    # ``~/.kube`` without search permission: its ``config`` cannot be compared.
    alias = _link_out(only_the_test_home / ".kube" / "config", tmp_path)
    kube = only_the_test_home / ".kube"
    info = os.stat(alias)
    kube.chmod(0o600)
    try:
        refused = sandbox.credential_alias_refused(info, str(alias))
    finally:
        kube.chmod(0o700)

    assert refused is True


def test_an_unreadable_target_list_refuses_a_multi_linked_file(tmp_path, monkeypatch):
    def broken():
        raise OSError("listing failed")

    monkeypatch.setattr(sandbox, "_name_check_targets", broken)
    original = tmp_path / "notes.md"
    original.write_text("hello")
    os.link(original, tmp_path / "notes-link.md")

    assert _refused(tmp_path / "notes-link.md") is True


def _posix(paths) -> set[str]:
    return {p.replace("\\", "/").rstrip("/") for p in paths}


def test_the_disk_targets_cover_every_target_the_read_gate_matches(
    tmp_path, monkeypatch, only_the_test_home
):
    # Drift guard: an anchor the gate adds that the on-disk list lacks fails here.
    from kiro_crew.security import paths as gate_paths
    from kiro_crew.security import paths_targets, read_gate_disk_targets
    from kiro_crew.security.paths_lists import _SENSITIVE_HOME_DIRS

    profile = tmp_path / "profile"
    _one_wsl_profile(monkeypatch, gate_paths, profile)
    monkeypatch.setenv("KIROCREW_OS_HOME", str(tmp_path / "pod-home"))
    gate = paths_targets._home_dir_targets_uncached(list(_SENSITIVE_HOME_DIRS))
    disk = read_gate_disk_targets().targets
    covered = _posix(p.casefold() for p in disk) | _posix(
        os.path.realpath(p).casefold() for p in disk
    )

    assert sorted(_posix(gate) - covered) == []


def test_a_symlinked_member_of_a_refused_directory_is_judged_by_its_referent(
    tmp_path, only_the_test_home
):
    # A dotfile manager links ``~/.ssh/id_ed25519`` to the real key elsewhere; a hard
    # link to that key is the same credential under a third name.
    key = tmp_path / "dotfiles" / "id_ed25519"
    alias = _link_out(key, tmp_path)
    ssh = only_the_test_home / ".ssh"
    ssh.mkdir()
    os.symlink(key, ssh / "id_ed25519")

    assert _refused(alias) is True


def test_a_symlinked_subdirectory_of_a_refused_directory_is_walked(tmp_path, only_the_test_home):
    keys = tmp_path / "dotfiles" / "keys"
    alias = _link_out(keys / "deploy", tmp_path)
    ssh = only_the_test_home / ".ssh"
    ssh.mkdir()
    os.symlink(keys, ssh / "keys")

    assert _refused(alias) is True


def test_a_symlink_cycle_in_a_refused_directory_ends_the_walk(tmp_path, only_the_test_home):
    ssh = only_the_test_home / ".ssh"
    ssh.mkdir()
    os.symlink(ssh, ssh / "loop")
    original = tmp_path / "notes.md"
    original.write_text("hello")
    os.link(original, tmp_path / "notes-link.md")

    assert _refused(tmp_path / "notes-link.md") is False


def _stall_the_scan(monkeypatch, release):
    # A target on a mount that does not answer: the scan blocks until the test lets it go.
    def stalled():
        release.wait(30)
        return [], []

    monkeypatch.setattr(sandbox, "_name_check_targets", stalled)


def test_a_scan_that_does_not_finish_in_time_refuses_and_frees_the_caller(tmp_path, monkeypatch):
    import threading
    import time

    release = threading.Event()
    _stall_the_scan(monkeypatch, release)
    monkeypatch.setattr(sandbox, "_ALIAS_SCAN_DEADLINE_SECS", 0.2)
    original = tmp_path / "notes.md"
    original.write_text("hello")
    os.link(original, tmp_path / "notes-link.md")
    try:
        started = time.monotonic()
        refused = _refused(tmp_path / "notes-link.md")
        waited = time.monotonic() - started
    finally:
        release.set()

    assert refused is True
    assert waited < 5


def test_scans_stalled_in_every_slot_refuse_the_next_file_at_once(tmp_path, monkeypatch):
    import threading

    release = threading.Event()
    _stall_the_scan(monkeypatch, release)
    monkeypatch.setattr(sandbox, "_ALIAS_SCAN_SLOTS", threading.BoundedSemaphore(1))
    monkeypatch.setattr(sandbox, "_ALIAS_SCAN_DEADLINE_SECS", 0.1)
    original = tmp_path / "notes.md"
    original.write_text("hello")
    os.link(original, tmp_path / "notes-link.md")
    scan_started = []
    real_scan = sandbox._alias_scan
    monkeypatch.setattr(sandbox, "_alias_scan", lambda *a: scan_started.append(a) or real_scan(*a))
    try:
        assert _refused(tmp_path / "notes-link.md") is True  # times out, holds the slot
        assert _refused(tmp_path / "notes-link.md") is True  # no slot left
    finally:
        release.set()

    assert len(scan_started) == 1
