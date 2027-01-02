"""A vault entry name holding a NUL byte is refused when written.

An entry's AES-GCM associated data joins its name and its item type with a NUL
byte, so a ``secret`` named ``A<NUL>note`` would carry the associated data of the
``note`` named ``A``. Writes refuse such a name; reads are unchanged, so an entry
already stored under one still reads.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew.secrets import items
from kiro_crew.secrets.vault import SecretVault, entry_item_type

_NUL_NAMES = ("A\x00note", "A\x00login", "\x00", "KEY\x00")


def _store_bytes(vault: SecretVault) -> bytes | None:
    path = vault._store_path
    return path.read_bytes() if path.exists() else None


def _plant(vault: SecretVault, name: str, value: str) -> None:
    """Write a plain entry under *name* as a store written before this check would hold it."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = bytes(range(12))  # a fixed nonce: this is a test fixture, not a real store
    ct = AESGCM(vault._get_or_create_key()).encrypt(
        nonce, value.encode("utf-8"), vault._aad_for(name)
    )
    entry = {"nonce": nonce.hex(), "ct": ct.hex()}
    vault._write_store(lambda entries: {**entries, name: entry})


class TestAWriteRefusesANulName:
    @pytest.mark.parametrize("name", _NUL_NAMES)
    def test_set_sync(self, tmp_path: Path, name: str) -> None:
        vault = SecretVault(tmp_path)
        vault.set_sync("OTHER", "kept")
        before = _store_bytes(vault)
        with pytest.raises(ValueError):
            vault.set_sync(name, "x")
        assert _store_bytes(vault) == before
        assert vault.list_names() == ["OTHER"]

    def test_set_sync_on_an_empty_store_writes_no_store(self, tmp_path: Path) -> None:
        vault = SecretVault(tmp_path)
        with pytest.raises(ValueError):
            vault.set_sync("A\x00note", "x")
        assert _store_bytes(vault) is None

    @pytest.mark.asyncio
    async def test_async_set(self, tmp_path: Path) -> None:
        vault = SecretVault(tmp_path)
        with pytest.raises(ValueError):
            await vault.set("A\x00note", "x")
        assert vault.list_names() == []

    def test_set_many_sync_writes_none_of_the_batch(self, tmp_path: Path) -> None:
        vault = SecretVault(tmp_path)
        with pytest.raises(ValueError):
            vault.set_many_sync({"GOOD": "1", "A\x00note": "2"})
        assert vault.list_names() == []

    def test_set_many_if_absent_sync(self, tmp_path: Path) -> None:
        vault = SecretVault(tmp_path)
        with pytest.raises(ValueError):
            vault.set_many_if_absent_sync({"A\x00note": "2"})
        assert vault.list_names() == []

    def test_set_if_revision_sync(self, tmp_path: Path) -> None:
        vault = SecretVault(tmp_path)
        with pytest.raises(ValueError):
            vault.set_if_revision_sync("A\x00note", "2", None)
        assert vault.list_names() == []

    @pytest.mark.parametrize("item_type", ["secret", "note", "login"])
    @pytest.mark.asyncio
    async def test_set_item_with_revision(self, tmp_path: Path, item_type: str) -> None:
        vault = SecretVault(tmp_path)
        fields = {
            "secret": {"value": "v"},
            "note": {"text": "t"},
            "login": {"username": "u", "password": "p"},
        }[item_type]
        with pytest.raises(items.ItemError) as caught:
            await vault.set_item_with_revision("A\x00x", item_type, fields)
        assert caught.value.code == "invalid_name"
        assert vault.list_names() == []

    @pytest.mark.asyncio
    async def test_add_item_under_free_name(self, tmp_path: Path) -> None:
        vault = SecretVault(tmp_path)
        with pytest.raises(ValueError):
            await vault.add_item_under_free_name("A\x00note", "note", {"text": "t"})
        assert vault.list_names() == []

    def test_the_refusal_names_no_value(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError) as caught:
            SecretVault(tmp_path).set_sync("A\x00note", "value-not-in-the-message")
        assert "value-not-in-the-message" not in str(caught.value)


class TestTheDashboardRouteAnswers400:
    @pytest.mark.asyncio
    async def test_a_nul_name_is_a_bad_request_and_stores_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import kiro_crew.dashboard.handlers.secrets as handlers

        monkeypatch.setattr(handlers, "config_dir", lambda: str(tmp_path))
        monkeypatch.setattr(handlers, "_owner_only", AsyncMock(return_value=None))
        monkeypatch.setattr(handlers, "_channel_credential_owned", AsyncMock(return_value=None))
        request = make_mocked_request("POST", "/api/secrets")
        body = {"name": "A\x00note", "value": "x"}
        with patch.object(web.BaseRequest, "json", AsyncMock(return_value=body)):
            resp = await handlers.api_secrets_set(request)
        assert resp.status == 400
        assert json.loads(resp.text)["code"] == "invalid_name"
        assert SecretVault(tmp_path).list_names() == []


class TestLegitimateNamesAndReads:
    @pytest.mark.parametrize(
        "name",
        ["MY KEY", "clé-ünïcødé", "密钥", "team/api", "svc:prod", "a.b_c-d", "x" * 200],
    )
    def test_ordinary_names_store_and_read(self, tmp_path: Path, name: str) -> None:
        vault = SecretVault(tmp_path)
        vault.set_sync(name, "value-1")
        got = vault.get(name)
        assert got is not None and got.reveal() == "value-1"

    def test_an_entry_already_stored_under_a_nul_name_still_reads(self, tmp_path: Path) -> None:
        vault = SecretVault(tmp_path)
        _plant(vault, "OLD\x00NAME", "old-value")
        got = SecretVault(tmp_path).get("OLD\x00NAME")
        assert got is not None and got.reveal() == "old-value"

    def test_an_entry_stored_before_item_types_still_decrypts(self, tmp_path: Path) -> None:
        vault = SecretVault(tmp_path)
        _plant(vault, "LEGACY", "legacy-value")
        reread = SecretVault(tmp_path)
        got = reread.get("LEGACY")
        assert got is not None and got.reveal() == "legacy-value"
        assert (
            entry_item_type(json.loads(vault._store_path.read_text("utf-8"))["entries"]["LEGACY"])
            == "secret"
        )

    @pytest.mark.parametrize(
        ("item_type", "fields"),
        [
            ("note", {"text": "typed-note-body"}),
            ("login", {"username": "u", "password": "p", "urls": ["https://example.com"]}),
        ],
    )
    @pytest.mark.asyncio
    async def test_typed_items_round_trip(self, tmp_path: Path, item_type: str, fields) -> None:
        vault = SecretVault(tmp_path)
        revision = await vault.set_item_with_revision("ITEM", item_type, fields)
        assert revision
        got = vault.get_items_many(["ITEM"])["ITEM"]
        assert got is not None and got[0] == item_type
        assert json.loads(got[1].reveal())["text" if item_type == "note" else "password"] == (
            fields["text"] if item_type == "note" else "p"
        )
