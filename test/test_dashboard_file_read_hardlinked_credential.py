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


def test_identities_name_the_leaf_whatever_its_link_count(tmp_path, signing_key):
    # An alias unlinked after a reader opened it leaves the leaf at one link, and the
    # open descriptor must still match.
    info = os.stat(signing_key)
    assert sandbox.credential_leaf_identities() == frozenset({(info.st_dev, info.st_ino)})

    os.link(signing_key, tmp_path / "alias")

    assert sandbox.credential_leaf_identities() == frozenset({(info.st_dev, info.st_ino)})


def test_a_symlinked_leaf_contributes_its_referent(tmp_path, only_the_test_home):
    # A dotfile manager symlinks ``.env``; a hard link to the file it points at is the
    # same credential under a third name.
    home = config_dir()
    home.mkdir(parents=True, exist_ok=True)
    referent = tmp_path / "dotfiles" / "env"
    referent.parent.mkdir()
    referent.write_text("PLACEHOLDER=inert\n")
    os.symlink(referent, home / ".env")
    os.link(referent, tmp_path / "alias")
    info = os.stat(referent)

    assert (info.st_dev, info.st_ino) in sandbox.credential_leaf_identities()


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


def test_every_file_the_name_check_refuses_is_in_the_identity_set(only_the_test_home):
    # Fails when one of these files is missing from the descriptor set, or when the name
    # check stops refusing it (then this list, not the set, is what needs changing).
    from kiro_crew.security import is_sensitive_path

    made = []
    for root, leaf in _NAMED_FILES:
        path = (config_dir() if root == "crew" else only_the_test_home) / leaf
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("inert")
        assert is_sensitive_path(str(path)), path
        made.append(path)
    identities = sandbox.credential_leaf_identities()

    missing = [str(p) for p in made if (p.stat().st_dev, p.stat().st_ino) not in identities]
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
