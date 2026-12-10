"""A dashboard file read refuses a second hard-link name for a crew credential leaf.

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
def only_the_test_home(monkeypatch):
    # The helper also walks the default homes under ``Path.home()``, which the suite does
    # not redirect, so a real hard-linked leaf on the host would leak into the set.
    monkeypatch.setattr(sandbox, "_masked_crew_home_roots", lambda: [str(config_dir())])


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
