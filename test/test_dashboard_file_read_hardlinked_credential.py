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

from kiro_crew import sandbox, sandbox_aliases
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
    # The host's own WSL mounts stay out; a WSL case supplies its own listing.
    from kiro_crew.security import paths as gate_paths

    monkeypatch.setattr(gate_paths, "_wsl_windows_profiles", lambda **_: ((), (), ()))
    # Nor the host's own /mnt/c/Users: a WSL case turns WSL on itself.
    from kiro_crew import sandbox_probe

    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: False)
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


class _StalledScan:
    """The target list on a mount that does not answer: the scan blocks until released."""

    def __init__(self, monkeypatch):
        import threading

        self.entered = threading.Event()
        self.release = threading.Event()
        self.workers: list = []
        monkeypatch.setattr(sandbox, "_name_check_targets", self._targets)

    def _targets(self):
        import threading

        self.workers.append(threading.current_thread())
        self.entered.set()
        self.release.wait()  # released in finish(), which every test calls
        return [], [], [], []

    def finish(self) -> None:
        # Let every scan return and give its slot back before the patches are undone. The
        # threads are found by name, so one that has not reached the target list yet is
        # joined too.
        import threading

        self.release.set()
        for worker in threading.enumerate():
            if worker.name == "credential-alias-check":
                worker.join(30)
                assert not worker.is_alive(), "an alias scan outlived its test"


def _hard_linked_notes(tmp_path):
    original = tmp_path / "notes.md"
    original.write_text("hello")
    os.link(original, tmp_path / "notes-link.md")
    return tmp_path / "notes-link.md"


def test_a_scan_that_does_not_finish_in_time_is_unavailable(tmp_path, monkeypatch):
    # The caller does not wait on the mount: past the deadline the file is not served.
    stalled = _StalledScan(monkeypatch)
    monkeypatch.setattr(sandbox_aliases, "_ALIAS_SCAN_DEADLINE_SECS", 0)
    alias = _hard_linked_notes(tmp_path)
    try:
        with pytest.raises(sandbox_aliases.AliasCheckUnavailable):
            _refused(alias)
    finally:
        stalled.finish()


def test_scans_stalled_in_every_slot_make_the_next_file_unavailable(tmp_path, monkeypatch):
    # The one slot is held, as by a scan stalled on a mount: the next file gets no scan.
    import threading

    stalled = _StalledScan(monkeypatch)
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(sandbox_aliases, "_ALIAS_SCAN_SLOTS", slots)
    assert slots.acquire(blocking=False)
    alias = _hard_linked_notes(tmp_path)
    try:
        with pytest.raises(sandbox_aliases.AliasCheckUnavailable):
            _refused(alias)
    finally:
        slots.release()
        stalled.finish()

    assert stalled.workers == []


def test_a_scan_thread_that_cannot_start_gives_its_slot_back(tmp_path, monkeypatch):
    import threading

    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(sandbox_aliases, "_ALIAS_SCAN_SLOTS", slots)

    def no_thread(self):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", no_thread)
    alias = _hard_linked_notes(tmp_path)

    with pytest.raises(sandbox_aliases.AliasCheckUnavailable):
        _refused(alias)
    assert slots.acquire(blocking=False), "the failed start kept the slot"


def test_a_scan_told_to_stop_ends_its_walk(tmp_path, only_the_test_home):
    import threading

    ssh = only_the_test_home / ".ssh"
    ssh.mkdir()
    (ssh / "known_hosts").write_text("x")
    stop = threading.Event()
    stop.set()
    alias = _hard_linked_notes(tmp_path)
    info = os.stat(alias)
    found = os.stat(ssh)

    assert sandbox_aliases._tree_holds(str(ssh), found, (info.st_dev, info.st_ino), set(), stop)


@pytest.mark.asyncio
async def test_a_busy_alias_check_answers_retry_rather_than_sensitive(
    tmp_path, monkeypatch, mock_sel
):
    def unavailable(wanted, path):
        raise sandbox_aliases.AliasCheckUnavailable("busy")

    monkeypatch.setattr(sandbox_aliases, "_bounded_alias_scan", unavailable)

    status, body = await _read(_hard_linked_notes(tmp_path))

    assert status == 503, body
    assert "hello" not in body


def test_a_hard_link_to_a_relocated_scratch_index_is_refused(
    tmp_path, monkeypatch, only_the_test_home
):
    from kiro_crew.agent_scratch_trees import TREE_INDEX_FILENAME
    from kiro_crew.config import paths as config_paths

    scratch = tmp_path / "elsewhere" / "scratch"
    monkeypatch.setattr(config_paths, "scratch_root_override_path_hint", lambda: scratch)
    alias = _link_out(scratch / TREE_INDEX_FILENAME, tmp_path)

    assert _refused(alias) is True


def test_a_local_app_row_is_not_anchored_under_a_windows_profile(
    tmp_path, monkeypatch, only_the_test_home
):
    # The gate projects only its static rows onto WSL profiles.
    from kiro_crew.security import paths as gate_paths
    from kiro_crew.security import read_gate_disk_targets

    profile = tmp_path / "mnt" / "c" / "Users" / "someone"
    _one_wsl_profile(monkeypatch, gate_paths, profile)
    rows = gate_paths._AppMaskRows((".kiro/crew/apps/demo/secrets",), ())
    monkeypatch.setattr(gate_paths, "_app_credential_mask_rows", lambda **_: rows)

    targets = read_gate_disk_targets().targets

    assert os.path.join(str(profile), ".kiro", "crew", "apps", "demo", "secrets") not in targets
    assert any(t.startswith(str(profile)) for t in targets)


def test_the_machine_token_is_judged_at_its_configured_spelling(tmp_path, monkeypatch):
    # ``..`` after a linked folder walks up from the link's referent, as the token reader's
    # own open does; collapsing it lexically would name another file.
    from kiro_crew.agent_sdk import kas_machine
    from kiro_crew.security import disk_targets

    configured = str(tmp_path / "link" / ".." / "token")
    monkeypatch.setattr(kas_machine, "fenced_token_path", lambda: configured)

    assert disk_targets._machine_token_targets_on_disk()[0] == configured


def test_a_hard_link_to_a_relocated_scratch_temp_is_refused_and_a_lockfile_is_not(
    tmp_path, monkeypatch, only_the_test_home
):
    from kiro_crew.config import paths as config_paths

    scratch = tmp_path / "elsewhere" / "scratch"
    monkeypatch.setattr(config_paths, "scratch_root_override_path_hint", lambda: scratch)
    temp_alias = _link_out(scratch / "tmpabc123.tmp", tmp_path)
    lock = scratch / "uv.lock"
    lock.write_text("ordinary")
    os.link(lock, tmp_path / "uv-link.lock")

    assert _refused(temp_alias) is True
    assert _refused(tmp_path / "uv-link.lock") is False


def test_a_scan_told_to_stop_lists_nothing_more(monkeypatch):
    import threading

    def no_list():
        raise AssertionError("a stopped scan read the refused files")

    monkeypatch.setattr(sandbox, "_name_check_targets", no_list)
    stop = threading.Event()
    stop.set()

    assert sandbox_aliases._alias_scan((1, 2), "notes-link.md", stop) is True


def test_a_folder_ending_in_tmp_under_the_scratch_root_is_not_walked(
    tmp_path, monkeypatch, only_the_test_home
):
    from kiro_crew.config import paths as config_paths

    scratch = tmp_path / "elsewhere" / "scratch"
    monkeypatch.setattr(config_paths, "scratch_root_override_path_hint", lambda: scratch)
    output = scratch / "build.tmp" / "output"
    output.parent.mkdir(parents=True)
    output.write_text("ordinary")
    os.link(output, tmp_path / "output-link")

    assert _refused(tmp_path / "output-link") is False


@pytest.mark.asyncio
async def test_a_second_name_of_a_refused_file_is_refused_without_being_opened(
    tmp_path, monkeypatch, mock_sel, signing_key
):
    # Closing any descriptor of a file drops this process's record locks on it, so a
    # second name of a database the gateway holds open must not be opened at all.
    from kiro_crew.dashboard import handlers

    alias = tmp_path / "hl_key"
    os.link(signing_key, alias)

    def no_open(path):
        raise AssertionError(f"opened {path}")

    monkeypatch.setattr(handlers.files, "_open_rb_nofollow", no_open)

    status, body = await _read(alias)

    assert status == 400, body


def _volume_is_case_sensitive(folder) -> bool:
    probe = folder / "case-probe"
    probe.write_text("x")
    try:
        return not (folder / "CASE-PROBE").exists()
    finally:
        probe.unlink()


def test_a_hard_link_to_a_case_variant_of_a_refused_name_is_refused(tmp_path, only_the_test_home):
    # The name gate folds case, so ``~/.NPMRC`` is refused as ``~/.npmrc`` is.
    if not _volume_is_case_sensitive(only_the_test_home):
        pytest.skip("needs a case-sensitive volume")
    alias = _link_out(only_the_test_home / ".NPMRC", tmp_path)

    assert _refused(alias) is True


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX directory modes that bind the test's own user",
)
def test_an_unlistable_fixed_wsl_users_folder_refuses_a_multi_linked_file(
    tmp_path, monkeypatch, only_the_test_home
):
    # On 0.17 the gate answers an unreadable fixed folder with no profiles; this list cannot.
    from kiro_crew import sandbox_probe
    from kiro_crew.security import paths_wsl_profiles

    users = tmp_path / "mnt" / "c" / "Users"
    (users / "someone").mkdir(parents=True)
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: True)
    monkeypatch.setattr(paths_wsl_profiles, "_WSL_WINDOWS_USERS", str(users))
    alias = _hard_linked_notes(tmp_path)
    assert _refused(alias) is False  # listable: nothing is missing

    users.chmod(0o311)
    try:
        refused = _refused(alias)
    finally:
        users.chmod(0o755)

    assert refused is True


@pytest.mark.asyncio
async def test_a_name_added_after_the_first_check_is_refused_on_the_descriptor(
    tmp_path, monkeypatch, mock_sel, only_the_test_home
):
    # The verdict before the open is not the last word: the descriptor is judged again.
    from kiro_crew.dashboard import handlers

    ssh = only_the_test_home / ".ssh"
    ssh.mkdir()
    alias = _hard_linked_notes(tmp_path)
    real_open = handlers.files._open_rb_nofollow

    def open_then_link(path):
        fd = real_open(path)
        os.link(path, ssh / "planted")
        return fd

    monkeypatch.setattr(handlers.files, "_open_rb_nofollow", open_then_link)

    status, body = await _read(alias)

    assert status == 400, body
    assert "hello" not in body


def test_a_temp_under_a_case_variant_of_a_keystone_parent_is_refused(tmp_path, only_the_test_home):
    if not _volume_is_case_sensitive(only_the_test_home):
        pytest.skip("needs a case-sensitive volume")
    home = config_dir()
    home.mkdir(parents=True, exist_ok=True)
    variant = home.parent / home.name.upper()
    alias = _link_out(variant / "tmpabc123.tmp", tmp_path)

    assert _refused(alias) is True


def test_the_machine_token_is_also_judged_at_its_resolved_name(tmp_path, monkeypatch):
    from kiro_crew.agent_sdk import kas_machine
    from kiro_crew.security import disk_targets

    real = tmp_path / "store" / "token"
    real.parent.mkdir()
    real.write_text("inert")
    (tmp_path / "link").symlink_to(real.parent)
    monkeypatch.setattr(kas_machine, "fenced_token_path", lambda: str(tmp_path / "link" / "token"))

    assert str(real) in disk_targets._machine_token_targets_on_disk()


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX directory modes that bind the test's own user",
)
def test_an_unlistable_credential_folder_refuses_a_multi_linked_file(tmp_path, only_the_test_home):
    # ``~/.kube`` can be searched but not listed: its case variants cannot be known.
    kube = only_the_test_home / ".kube"
    kube.mkdir()
    alias = _hard_linked_notes(tmp_path)
    assert _refused(alias) is False

    kube.chmod(0o311)
    try:
        refused = _refused(alias)
    finally:
        kube.chmod(0o755)

    assert refused is True


def test_a_case_variant_of_a_resolved_credential_name_is_refused(tmp_path, only_the_test_home):
    # A dotfile manager links ``~/.npmrc`` into its store; the gate fences the resolved name
    # too, so a differently cased file beside the referent is refused by name as well.
    if not _volume_is_case_sensitive(tmp_path):
        pytest.skip("needs a case-sensitive volume")
    store = tmp_path / "dotfiles"
    store.mkdir()
    (store / "npmrc").write_text("inert")
    (only_the_test_home / ".npmrc").symlink_to(store / "npmrc")
    alias = _link_out(store / "NPMRC", tmp_path)

    assert _refused(alias) is True


def test_a_folder_listing_keeps_only_the_names_a_refused_path_asks_for(tmp_path):
    import threading

    folder = tmp_path / "home"
    folder.mkdir()
    for name in ("npmrc", "NPMRC", "unrelated", "other"):
        (folder / name).write_text("x")
    memo = sandbox_aliases._spelling_memo((str(folder / "npmrc"),))

    kept = sandbox_aliases._matching_entries(str(folder), memo, threading.Event())

    assert {name for names in kept.values() for name in names} == {"npmrc", "NPMRC"}


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX directory modes that bind the test's own user",
)
def test_an_unlistable_folder_another_account_owns_keeps_the_literal_name(
    tmp_path, monkeypatch, only_the_test_home
):
    # A second Windows profile or /home: no agent of this user can rename inside it.
    kube = only_the_test_home / ".kube"
    kube.mkdir()
    alias = _hard_linked_notes(tmp_path)
    assert sandbox_aliases._owned_by_this_user(str(kube)) is True
    monkeypatch.setattr(sandbox, "_owned_by_this_user", lambda folder: False)

    kube.chmod(0o311)
    try:
        refused = _refused(alias)
    finally:
        kube.chmod(0o755)

    assert refused is False
