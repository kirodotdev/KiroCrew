"""An MCP server's OAuth client secret entered on its MCP Servers row.

The secret is kept in the gateway's MCP sign-in vault under a Crew key the
engine cannot reach, never in ``mcp.json``, and handed to an engine that takes
secrets at session start (``kas_client_secret.declared_clients``). Its value is
never logged, echoed or put in a row. The vault keys match the engine's own
(kiro-agent ``mcp/oauth/client-secret-store.ts``), so removing a secret also
removes the copy an engine stored.
"""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from typing import Any

import pytest
from handlers_mcp_coverage_helpers import _payload, _request

from kiro_crew import mcp_client_secret_store as store
from kiro_crew.acp.kas_client_secret import PreregClient, declared_clients
from kiro_crew.dashboard.handlers import mcp_client_secret as handler

_URL = "https://mcp.example.com/mcp"
_CLIENT_ID = "placeholder-client"
_SECRET = "placeholder-secret-value-7f3c"
_T = store.target_id(_URL, _CLIENT_ID, "")


def _vault() -> Any:
    from kiro_crew.config.paths import data_home
    from kiro_crew.mcp_grant_kas import grant_store_root
    from kiro_crew.secrets import SecretVault

    return SecretVault(grant_store_root(data_home()))


def _fenced(key: str) -> bool:
    """Whether the vault holds a removal marker at *key* that still refuses its value."""
    found = _vault().get(key)
    return store.is_fenced(None if found is None else found.reveal())


class TestKeys:
    def test_the_digest_is_the_engines(self):
        # Computed with node from kiro-agent's targetDigest and issuerKey formulas.
        assert (
            store.target_digest(" HTTPS://MCP.Example.com/mcp ", "placeholder-client")
            == "c3315a9f9921d0a6d1c87172f39a120f3f228a8d338d5d0c95c6b7ee2cf4f687"
        )
        assert store.engine_keys(_URL, _CLIENT_ID, "placeholder-secret-value") == (
            "kiro.mcp.client-secret.c3315a9f9921d0a6d1c87172f39a120f3f228a8d338d5d0c95c6b7ee2cf4f687",
            "kiro.mcp.client-secret-issuer.2ef1be71b281c3faaad0ae309d174bfb3013b888d6bbbe577332d2ca15706f45",
        )

    def test_crews_key_is_outside_the_engines_namespace(self):
        from kiro_crew.acp import kas_secret_storage

        key = store.crew_key(_URL, _CLIENT_ID, "")
        assert not key.startswith(kas_secret_storage._KEY_PREFIX)


class TestStore:
    @pytest.mark.asyncio
    async def test_store_load_and_clear(self):
        assert store.load(_URL, _CLIENT_ID, "") is None
        await store.store(_URL, _CLIENT_ID, "", _SECRET)
        assert store.load(_URL, _CLIENT_ID, "") == _SECRET
        assert store.is_stored(_URL, _CLIENT_ID, "", store.stored_keys())
        await store.clear(_URL, _CLIENT_ID, "")
        assert store.load(_URL, _CLIENT_ID, "") is None
        assert not store.is_stored(_URL, _CLIENT_ID, "", store.stored_keys())

    @pytest.mark.asyncio
    async def test_a_removed_secret_drops_the_engines_copy_and_a_replaced_one_keeps_it(self):
        secret_key, issuer_key = store.engine_keys(_URL, _CLIENT_ID, "old-secret")
        vault = _vault()
        await vault.set(secret_key, "old-secret")
        await vault.set(issuer_key, "https://auth.example.com")
        await store.store(_URL, _CLIENT_ID, "", _SECRET)
        # The next session sends the new secret over it.
        assert vault.get(secret_key) is not None and store.engine_copy_present(_URL, _CLIENT_ID)
        await store.clear(_URL, _CLIENT_ID, "")
        assert vault.get(secret_key) is None and vault.get(issuer_key) is None
        assert not store.engine_copy_present(_URL, _CLIENT_ID)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad", ["", "x" * (store.MAX_SECRET_CHARS + 1)])
    async def test_an_empty_or_oversized_secret_is_refused(self, bad):
        with pytest.raises(ValueError) as caught:
            await store.store(_URL, _CLIENT_ID, "", bad)
        assert "x" * 50 not in str(caught.value)


class TestDelivery:
    @staticmethod
    def _batch(oauth: dict) -> list[dict]:
        return [{"id": "a", "mcpServers": {"cc": {"url": _URL, "oauth": oauth}}}]

    def test_the_vault_serves_a_server_with_no_config_secret(self):
        got = declared_clients(
            self._batch({"clientId": _CLIENT_ID}), "a", {}, lambda url, cid, iss: _SECRET
        )
        assert got == {
            "cc": PreregClient(value=_SECRET, url=_URL, client_id=_CLIENT_ID, stored=True)
        }

    def test_the_config_secret_wins(self):
        got = declared_clients(
            self._batch({"clientId": _CLIENT_ID}), "a", {"cc": "from-config"}, lambda *_: _SECRET
        )
        assert got["cc"].value == "from-config" and not got["cc"].stored

    def test_nothing_stored_or_no_reader_sends_nothing(self):
        batch = self._batch({"clientId": _CLIENT_ID})
        assert declared_clients(batch, "a", {}, lambda *_: None) == {}
        assert declared_clients(batch, "a", {}, None) == {}

    def test_a_server_without_a_client_id_is_never_looked_up(self):
        seen: list[tuple[str, str]] = []
        declared_clients(self._batch({}), "a", {}, lambda u, c, i: seen.append((u, c)))
        assert seen == []

    @pytest.mark.asyncio
    async def test_the_reader_reads_the_vault_only_for_an_engine_that_takes_secrets_and_fails_soft(
        self, monkeypatch, caplog
    ):
        from kiro_crew.acp import kas_client_secret
        from kiro_crew.acp.kas_engine_features import MCP_OAUTH_CLIENT_SECRET

        await store.store(_URL, _CLIENT_ID, "", _SECRET)
        assert kas_client_secret.stored_secret_reader(frozenset()) is None
        reader = kas_client_secret.stored_secret_reader(frozenset({MCP_OAUTH_CLIENT_SECRET}))
        assert reader is not None and reader(_URL, _CLIENT_ID, "") == _SECRET

        def broken(*_a, **_k):
            raise OSError("boom " + _SECRET)

        monkeypatch.setattr(store, "load", broken)
        with caplog.at_level(logging.DEBUG):
            assert reader(_URL, _CLIENT_ID, "") is None
        assert _SECRET not in caplog.text and "OSError" in caplog.text


class _Runtime:
    """Records each setClientSecret; *during* runs while the engine takes one."""

    def __init__(self, during=None):
        import asyncio

        self._mcp_prereg_sent: dict[tuple[str, str], str] = {}
        self._mcp_prereg_lock = asyncio.Lock()
        self.sent: list[str] = []
        self.values: list[str] = []
        self._during = during

    async def _send_and_await(self, method, params, timeout=0.0, *, translate=True):
        self.sent.append(params["serverName"])
        self.values.append(params["clientSecret"])
        # The engine saves its own copy through Crew's secret storage.
        await _vault().set(store.engine_keys(_URL, _CLIENT_ID, None)[0], params["clientSecret"])
        if self._during is not None:
            await self._during()
        return {}


def _stored_target() -> dict[str, PreregClient]:
    return {"cc": PreregClient(value=_SECRET, url=_URL, client_id=_CLIENT_ID, stored=True)}


class TestDeliveryFences:
    @pytest.mark.asyncio
    async def test_a_secret_removed_after_the_session_read_it_is_not_sent(self):
        from kiro_crew.acp.kas_client_secret import deliver_prereg_clients

        runtime = _Runtime()
        await deliver_prereg_clients(runtime, "s", _stored_target())  # nothing saved
        assert runtime.sent == []

    @pytest.mark.asyncio
    async def test_a_secret_removed_while_the_engine_took_it_is_taken_back(self, caplog):
        from kiro_crew.acp.kas_client_secret import deliver_prereg_clients

        await store.store(_URL, _CLIENT_ID, "", _SECRET)
        runtime = _Runtime(during=lambda: store.clear(_URL, _CLIENT_ID, ""))
        with caplog.at_level(logging.DEBUG):
            await deliver_prereg_clients(runtime, "s", _stored_target())
        assert runtime.sent == ["cc"]
        # The engine wrote its copy after the removal deleted the old one.
        assert not store.engine_copy_present(_URL, _CLIENT_ID)
        assert runtime._mcp_prereg_sent == {}
        assert _SECRET not in caplog.text

    @pytest.mark.asyncio
    async def test_a_secret_removed_and_saved_again_is_sent_again(self):
        from kiro_crew.acp.kas_client_secret import deliver_prereg_clients

        await store.store(_URL, _CLIENT_ID, "", _SECRET)
        runtime = _Runtime()
        await deliver_prereg_clients(runtime, "s", _stored_target())
        await deliver_prereg_clients(runtime, "s2", _stored_target())
        assert runtime.sent == ["cc"]  # the engine still holds it
        await store.clear(_URL, _CLIENT_ID, "")
        await store.store(_URL, _CLIENT_ID, "", _SECRET)
        await deliver_prereg_clients(runtime, "s3", _stored_target())
        assert runtime.sent == ["cc", "cc"]

    @pytest.mark.asyncio
    async def test_a_secret_replaced_after_the_session_read_it_sends_the_new_one(self):
        from kiro_crew.acp.kas_client_secret import deliver_prereg_clients

        await store.store(_URL, _CLIENT_ID, "", "newer-placeholder")
        runtime = _Runtime()
        await deliver_prereg_clients(runtime, "s", _stored_target())  # read before the replace
        assert runtime.values == ["newer-placeholder"]

    @pytest.mark.asyncio
    async def test_a_secret_replaced_while_the_engine_took_it_is_sent_new_next_time(self):
        from kiro_crew.acp.kas_client_secret import deliver_prereg_clients

        await store.store(_URL, _CLIENT_ID, "", _SECRET)
        runtime = _Runtime(during=lambda: store.store(_URL, _CLIENT_ID, "", "newer-placeholder"))
        await deliver_prereg_clients(runtime, "s", _stored_target())
        assert not store.engine_copy_present(_URL, _CLIENT_ID)
        runtime._during = None
        await deliver_prereg_clients(runtime, "s2", _stored_target())
        assert runtime.values == [_SECRET, "newer-placeholder"]

    @pytest.mark.asyncio
    async def test_a_newer_engine_copy_is_never_taken_back(self):
        from kiro_crew.acp.kas_client_secret import deliver_prereg_clients

        engine_key = store.engine_keys(_URL, _CLIENT_ID, None)[0]

        async def another_engine_takes_a_newer_one():
            await store.store(_URL, _CLIENT_ID, "", "newer-placeholder")
            await _vault().set(engine_key, "newer-placeholder")

        await store.store(_URL, _CLIENT_ID, "", _SECRET)
        runtime = _Runtime(during=another_engine_takes_a_newer_one)
        await deliver_prereg_clients(runtime, "s", _stored_target())
        assert _vault().get(engine_key).reveal() == "newer-placeholder"

    @pytest.mark.asyncio
    async def test_an_unread_vault_after_the_send_keeps_what_the_engine_took(self, monkeypatch):
        from kiro_crew.acp.kas_client_secret import deliver_prereg_clients

        await store.store(_URL, _CLIENT_ID, "", _SECRET)

        async def vault_breaks():
            def broken(*_a, **_k):
                raise OSError("no vault")

            monkeypatch.setattr(store, "load", broken)

        runtime = _Runtime(during=vault_breaks)
        await deliver_prereg_clients(runtime, "s", _stored_target())
        assert runtime.sent == ["cc"] and store.engine_copy_present(_URL, _CLIENT_ID)

    @pytest.mark.asyncio
    async def test_taking_back_deletes_only_the_copy_it_read(self, monkeypatch):
        vault = _vault()
        engine_key, issuer_key = store.engine_keys(_URL, _CLIENT_ID, _SECRET)
        await vault.set(engine_key, _SECRET)
        await vault.set(issuer_key, "https://auth.example.com")
        from kiro_crew.secrets import SecretVault

        original = SecretVault.delete_if_revision

        async def another_process_writes_first(self, name, revision):
            await self.set(name, "newer-placeholder")
            return await original(self, name, revision)

        monkeypatch.setattr(SecretVault, "delete_if_revision", another_process_writes_first)
        await store.forget_engine_copy(_URL, _CLIENT_ID, only_if=_SECRET)
        assert vault.get(engine_key).reveal() == "newer-placeholder"
        assert vault.get(issuer_key) is not None

    @pytest.mark.asyncio
    async def test_a_config_secret_is_sent_again_once_a_row_removal_took_the_engine_copy(self):
        from kiro_crew.acp.kas_client_secret import deliver_prereg_clients

        runtime = _Runtime()
        config = {"cc": PreregClient(value="from-config", url=_URL, client_id=_CLIENT_ID)}
        await deliver_prereg_clients(runtime, "s", config)
        await deliver_prereg_clients(runtime, "s2", config)
        assert runtime.sent == ["cc"]  # the engine still holds it
        await store.store(_URL, _CLIENT_ID, "", _SECRET)
        await store.clear(_URL, _CLIENT_ID, "")  # also deletes the engine's copy
        await deliver_prereg_clients(runtime, "s3", config)
        assert runtime.values == ["from-config", "from-config"]


@pytest.fixture
def configured(monkeypatch: pytest.MonkeyPatch) -> list[SimpleNamespace]:
    import kiro_crew.mcp_discovery as disc

    rows = [
        SimpleNamespace(name="cc", url=_URL, client_id=_CLIENT_ID, config_client_secret=False),
        SimpleNamespace(name="local", url="", client_id="", config_client_secret=False),
        SimpleNamespace(
            name="own", url=_URL + "2", client_id=_CLIENT_ID, config_client_secret=True
        ),
    ]
    monkeypatch.setattr(disc, "list_servers", lambda *a, **k: list(rows))
    _saving(monkeypatch, True)
    return rows


def _saving(monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    import kiro_crew.mcp_grant_kas as grant_kas

    monkeypatch.setattr(grant_kas, "persistence_enabled", lambda: on)


class TestRoutes:
    @pytest.mark.asyncio
    async def test_set_stores_in_the_vault_and_echoes_nothing(self, configured, caplog):
        with caplog.at_level(logging.DEBUG):
            resp = await handler.api_mcp_client_secret_set(
                _request({"name": "cc", "target": _T, "secret": _SECRET})
            )
        assert resp.status == 200
        assert _payload(resp) == {"ok": True, "name": "cc", "clientSecret": "vault"}
        assert _SECRET not in resp.text and _SECRET not in caplog.text
        assert store.load(_URL, _CLIENT_ID, "") == _SECRET

    @pytest.mark.asyncio
    async def test_clear_removes_it(self, configured):
        await store.store(_URL, _CLIENT_ID, "", _SECRET)
        resp = await handler.api_mcp_client_secret_clear(_request({"name": "cc", "target": _T}))
        assert _payload(resp) == {"ok": True, "name": "cc", "clientSecret": "none"}
        assert store.load(_URL, _CLIENT_ID, "") is None

    @pytest.mark.asyncio
    async def test_a_linked_vault_directory_is_refused(self, configured, tmp_path):
        """A ``.vault`` that is a link to somewhere else is neither read nor written."""
        from kiro_crew.config.paths import data_home
        from kiro_crew.mcp_grant_kas import grant_store_root
        from kiro_crew.testing.links import make_dir_link

        vault_dir = grant_store_root(data_home()) / ".vault"
        vault_dir.parent.mkdir(parents=True, exist_ok=True)
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        make_dir_link(vault_dir, elsewhere)  # a junction on Windows
        with pytest.raises(OSError):
            store.load(_URL, _CLIENT_ID, "")
        with pytest.raises(OSError):
            await store.store(_URL, _CLIENT_ID, "", _SECRET)
        with pytest.raises(OSError):
            await store.clear(_URL, _CLIENT_ID, "")
        resp = await handler.api_mcp_client_secret_set(
            _request({"name": "cc", "target": _T, "secret": _SECRET})
        )
        assert resp.status == 503 and _payload(resp)["code"] == "store_failed"
        assert list(elsewhere.iterdir()) == []

    @pytest.mark.asyncio
    async def test_a_vault_whose_key_is_lost_answers_store_failed(self, configured, caplog):
        await store.store(_URL, _CLIENT_ID, "", _SECRET)
        _vault()._key_path.unlink()  # entries stay, so the vault refuses with ValueError
        with caplog.at_level(logging.DEBUG):
            saved = await handler.api_mcp_client_secret_set(
                _request({"name": "cc", "target": _T, "secret": _SECRET + "2"})
            )
            removed = await handler.api_mcp_client_secret_clear(
                _request({"name": "cc", "target": _T})
            )
        for resp in (saved, removed):
            assert resp.status == 503 and _payload(resp)["code"] == "store_failed"
        assert _SECRET not in caplog.text and "ValueError" in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["nope", "local", ""])
    async def test_only_a_configured_preregistered_client_takes_a_secret(self, configured, name):
        resp = await handler.api_mcp_client_secret_set(_request({"name": name, "secret": _SECRET}))
        assert resp.status in (400, 404)
        assert _SECRET not in resp.text
        assert store.stored_keys() == frozenset()

    @pytest.mark.asyncio
    async def test_a_raw_slash_key_names_the_row_it_is_listed_as(self, configured, monkeypatch):
        import kiro_crew.mcp_discovery as disc

        # The list shows ``team/remote`` as ``team-remote``; the file holds the raw key.
        url = _URL + "/team"
        configured.append(SimpleNamespace(name="team-remote", url=url, client_id=_CLIENT_ID))
        entry = {"url": url, "oauth": {"clientId": _CLIENT_ID}}
        by_source = {disc.SCOPE_KIROCREW: {"team/remote": entry}}
        monkeypatch.setattr(disc, "_load_mcp_json_by_source", lambda: by_source)
        sent = {"name": "team/remote", "target": store.target_id(url, _CLIENT_ID, "")}
        resp = await handler.api_mcp_client_secret_set(_request({**sent, "secret": _SECRET}))
        assert (resp.status, _payload(resp)["clientSecret"]) == (200, "vault")
        assert store.load(url, _CLIENT_ID, "") == _SECRET
        resp = await handler.api_mcp_client_secret_clear(_request(sent))
        assert (resp.status, _payload(resp)["clientSecret"]) == (200, "none")
        assert store.load(url, _CLIENT_ID, "") is None

    @pytest.mark.asyncio
    async def test_a_store_tool_override_over_a_global_raw_key_keeps_its_row(
        self, configured, monkeypatch
    ):
        import kiro_crew.mcp_discovery as disc

        # Kiro's global file launches ``team/remote``; the store holds only its tool
        # disables, which the rebuild lays over the global entry.
        url = _URL + "/team"
        configured.append(SimpleNamespace(name="team-remote", url=url, client_id=_CLIENT_ID))
        launch = {"url": url, "oauth": {"clientId": _CLIENT_ID}}
        by_source = {
            disc.SCOPE_KIROCREW: {"team/remote": {"disabledTools": ["write"]}},
            disc.SCOPE_KIRO_GLOBAL: {"team/remote": launch},
        }
        monkeypatch.setattr(disc, "_load_mcp_json_by_source", lambda: by_source)
        sent = {"name": "team/remote", "target": store.target_id(url, _CLIENT_ID, "")}
        resp = await handler.api_mcp_client_secret_set(_request({**sent, "secret": _SECRET}))
        assert (resp.status, _payload(resp)["clientSecret"]) == (200, "vault")
        assert store.load(url, _CLIENT_ID, "") == _SECRET
        resp = await handler.api_mcp_client_secret_clear(_request(sent))
        assert (resp.status, _payload(resp)["clientSecret"]) == (200, "none")
        assert store.load(url, _CLIENT_ID, "") is None

    @pytest.mark.asyncio
    async def test_a_tool_override_under_the_alias_leaves_the_raw_key_its_row(
        self, configured, monkeypatch
    ):
        import kiro_crew.mcp_discovery as disc

        # A tool toggle on the ``team-remote`` row wrote a ``disabledTools``-only entry
        # under the alias in Kiro's global file; it launches nothing, so the store's
        # ``team/remote`` still names the row.
        url = _URL + "/team"
        configured.append(SimpleNamespace(name="team-remote", url=url, client_id=_CLIENT_ID))
        launch = {"url": url, "oauth": {"clientId": _CLIENT_ID}}
        by_source = {
            disc.SCOPE_KIROCREW: {"team/remote": launch},
            disc.SCOPE_KIRO_GLOBAL: {"team-remote": {"disabledTools": ["write"]}},
        }
        monkeypatch.setattr(disc, "_load_mcp_json_by_source", lambda: by_source)
        sent = {"name": "team/remote", "target": store.target_id(url, _CLIENT_ID, "")}
        resp = await handler.api_mcp_client_secret_set(_request({**sent, "secret": _SECRET}))
        assert (resp.status, _payload(resp)["clientSecret"]) == (200, "vault")
        resp = await handler.api_mcp_client_secret_clear(_request(sent))
        assert (resp.status, _payload(resp)["clientSecret"]) == (200, "none")
        # An alias entry that launches a server of its own still keeps the alias, and a
        # store placeholder under the alias does not hide a global one.
        by_source[disc.SCOPE_KIRO_GLOBAL]["team-remote"] = dict(launch)
        resp = await handler.api_mcp_client_secret_set(_request({**sent, "secret": _SECRET}))
        assert (resp.status, _payload(resp)["code"]) == (404, "not_a_preregistered_client")
        by_source[disc.SCOPE_KIROCREW]["team-remote"] = {"disabledTools": ["write"]}
        resp = await handler.api_mcp_client_secret_set(_request({**sent, "secret": _SECRET}))
        assert (resp.status, _payload(resp)["code"]) == (404, "not_a_preregistered_client")

    @pytest.mark.asyncio
    async def test_a_raw_key_listed_as_another_clients_row_is_refused(
        self, configured, monkeypatch
    ):
        import kiro_crew.mcp_discovery as disc

        # The agent config's own ``team-remote`` is client A; the file's ``team/remote``
        # is client B, which the list folds into that row. A store ``oauth`` over a
        # global launch of client A is client B too: the rebuild renders the store's.
        url = _URL + "/team"
        configured.append(SimpleNamespace(name="team-remote", url=url, client_id=_CLIENT_ID))
        other = {"oauth": {"clientId": "other-client"}}
        launch = {"url": url, "oauth": {"clientId": _CLIENT_ID}}
        layouts = [
            {disc.SCOPE_KIROCREW: {"team/remote": {"url": url, **other}}},
            {
                disc.SCOPE_KIROCREW: {"team/remote": other},
                disc.SCOPE_KIRO_GLOBAL: {"team/remote": launch},
            },
        ]
        await store.store(url, _CLIENT_ID, "", _SECRET)
        sent = {"name": "team/remote", "target": store.target_id(url, _CLIENT_ID, "")}
        for layout in layouts:
            monkeypatch.setattr(disc, "_load_mcp_json_by_source", lambda _v=layout: _v)
            for call, body in (
                (handler.api_mcp_client_secret_set, {**sent, "secret": "replacement-placeholder"}),
                (handler.api_mcp_client_secret_clear, sent),
            ):
                resp = await call(_request(body))
                got = (resp.status, _payload(resp).get("code"))
                assert got == (409, "mcp_server_name_ambiguous"), layout
            assert store.load(url, _CLIENT_ID, "") == _SECRET
            assert store.load(url, "other-client", "") is None

    @pytest.mark.asyncio
    async def test_a_raw_key_of_a_row_that_folds_several_keys_is_refused(
        self, configured, monkeypatch
    ):
        import kiro_crew.mcp_discovery as disc

        # Both keys alias to ``team-remote`` and the list folds them into one row.
        url = _URL + "/team"
        configured.append(SimpleNamespace(name="team-remote", url=url, client_id=_CLIENT_ID))
        folded = {disc.SCOPE_KIROCREW: {"team/remote": {}, "o:team/remote": {}}}
        monkeypatch.setattr(disc, "_load_mcp_json_by_source", lambda: folded)
        target = store.target_id(url, _CLIENT_ID, "")
        for name, status, code in [
            ("team/remote", 409, "mcp_server_name_ambiguous"),
            ("team/nope", 404, "not_a_preregistered_client"),
        ]:
            resp = await handler.api_mcp_client_secret_set(
                _request({"name": name, "target": target, "secret": _SECRET})
            )
            assert (resp.status, _payload(resp)["code"]) == (status, code), name
        assert store.stored_keys() == frozenset()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("secret", ["", 7, "x" * (store.MAX_SECRET_CHARS + 1)])
    async def test_a_bad_secret_is_refused_without_echo(self, configured, secret):
        resp = await handler.api_mcp_client_secret_set(
            _request({"name": "cc", "target": _T, "secret": secret})
        )
        assert resp.status == 400 and _payload(resp)["code"] == "secret_invalid"
        assert "x" * 50 not in resp.text

    @pytest.mark.asyncio
    async def test_a_non_owner_is_refused(self, configured, monkeypatch):
        from aiohttp import web

        from kiro_crew.dashboard.handlers import _shared

        async def deny(_request, _op):
            return web.json_response({"code": "owner_only"}, status=403)

        monkeypatch.setattr(_shared, "require_owner_dashboard_request", deny)
        resp = await handler.api_mcp_client_secret_set(
            _request({"name": "cc", "target": _T, "secret": _SECRET})
        )
        assert resp.status == 403
        assert store.stored_keys() == frozenset()

    @pytest.mark.asyncio
    async def test_mcp_json_is_never_written(self, configured, tmp_path, monkeypatch):
        from kiro_crew import agent as agent_mod

        mcp_json = tmp_path / "mcp.json"
        mcp_json.write_text(json.dumps({"mcpServers": {"cc": {"url": _URL}}}), encoding="utf-8")
        monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", mcp_json)
        before = mcp_json.read_bytes()
        await handler.api_mcp_client_secret_set(
            _request({"name": "cc", "target": _T, "secret": _SECRET})
        )
        assert mcp_json.read_bytes() == before


class TestRowAnnotation:
    @pytest.mark.asyncio
    async def test_each_row_says_where_its_secret_comes_from_never_the_value(self, configured):
        await store.store(_URL, _CLIENT_ID, "", _SECRET)
        rows = [{"name": "cc"}, {"name": "local"}, {"name": "own"}, {"name": "gone"}]
        handler.annotate_client_secret(rows, configured)
        assert [r.get("clientSecret") for r in rows] == ["vault", None, "config", None]
        assert _SECRET not in json.dumps(rows)

    def test_only_a_client_credentials_server_reads_as_requiring_a_secret(self, configured):
        configured[0].oauth_client_credentials = True
        rows = [{"name": "cc"}, {"name": "own"}]
        handler.annotate_client_secret(rows, configured)
        assert [r.get("clientSecretRequired") for r in rows] == [True, None]
        configured[0].oauth_client_credentials = False
        handler.annotate_client_secret(rows, configured)
        assert "clientSecretRequired" not in rows[0]

    def test_the_server_entry_reads_its_client_credentials_mode(self):
        from kiro_crew.mcp_discovery_config import _server_from_spec

        def info(oauth: Any) -> Any:
            return _server_from_spec("s", {"url": _URL, "oauth": oauth}, "mcp.json")

        assert info({"clientId": _CLIENT_ID, "mode": "client-credentials"}).oauth_client_credentials
        assert not info({"clientId": _CLIENT_ID}).oauth_client_credentials
        assert not info({"clientId": _CLIENT_ID, "mode": "browser"}).oauth_client_credentials
        assert "oauth_client_credentials" not in json.dumps(info({"mode": "x"}).to_dict())

    def test_an_unreadable_vault_stamps_nothing_but_the_config_rows(self, configured, monkeypatch):
        def broken(**_k):
            raise OSError("no vault")

        monkeypatch.setattr(store, "stored_keys", broken)
        rows = [{"name": "cc"}, {"name": "own"}]
        handler.annotate_client_secret(rows, configured)
        assert [r.get("clientSecret") for r in rows] == [None, "config"]


class TestUnavailable:
    @pytest.mark.asyncio
    async def test_no_field_no_vault_read_and_no_save_while_saving_is_off(
        self, configured, monkeypatch
    ):
        _saving(monkeypatch, False)

        def unread(**_k):
            raise AssertionError("the vault was read")

        monkeypatch.setattr(store, "stored_keys", unread)
        rows = [{"name": "cc"}, {"name": "own"}, {"name": "local"}]
        handler.annotate_client_secret(rows, configured)
        assert rows[0] == {
            "name": "cc",
            "clientSecret": "unavailable",
            "clientSecretUnavailable": "storage_off",
            "clientSecretTarget": _T,
        }
        assert rows[1]["clientSecret"] == "config" and "clientSecret" not in rows[2]

        resp = await handler.api_mcp_client_secret_set(
            _request({"name": "cc", "target": _T, "secret": _SECRET})
        )
        body = _payload(resp)
        assert resp.status == 409 and body["code"] == "client_secret_unavailable"
        assert body["reason"] == "storage_off"
        assert _SECRET not in json.dumps(body) and store.load(_URL, _CLIENT_ID, "") is None

    @pytest.mark.asyncio
    async def test_a_removal_is_allowed_anyway(self, configured, monkeypatch):
        await store.store(_URL, _CLIENT_ID, "", _SECRET)
        _saving(monkeypatch, False)
        resp = await handler.api_mcp_client_secret_clear(_request({"name": "cc", "target": _T}))
        assert resp.status == 200 and store.load(_URL, _CLIENT_ID, "") is None

    @pytest.mark.asyncio
    async def test_a_name_from_config_cannot_forge_a_log_line(self, configured, caplog):
        configured.append(
            SimpleNamespace(
                name="cc\nFAKE", url=_URL + "3", client_id=_CLIENT_ID, config_client_secret=False
            )
        )
        with caplog.at_level(logging.INFO):
            await handler.api_mcp_client_secret_set(
                _request(
                    {
                        "name": "cc\nFAKE",
                        "target": store.target_id(_URL + "3", _CLIENT_ID, ""),
                        "secret": _SECRET,
                    }
                )
            )
        assert "client secret stored" in caplog.text
        assert not any(line.startswith("FAKE") for line in caplog.text.splitlines())


@pytest.mark.asyncio
async def test_probe_rows_say_where_the_secret_comes_from_too(configured, monkeypatch):
    """A probe's rows replace the page's list, so they carry ``clientSecret`` as well."""
    from kiro_crew.dashboard.handlers import mcp_probe

    for fn in (
        "_annotate_quarantine",
        "_annotate_owner_sign_in",
        "_annotate_unconfigured_connection",
        "_annotate_agent_drops",
        "_stamp_config_state",
    ):
        monkeypatch.setattr(mcp_probe, fn, lambda *a, **k: None)

    async def nothing(*_a, **_k):
        return None

    monkeypatch.setattr(mcp_probe, "_annotate_kas_chat_sign_in", nothing)
    monkeypatch.setattr(mcp_probe, "_annotate_harness_sign_in", nothing)
    for fn, value in (
        ("_read_global_mcps", {}),
        ("_kirocrew_mcp_servers", {}),
        ("_kirocrew_switched_off_names", set()),
        ("_builtin_mcp_server_names", set()),
        ("_app_owned_mcp_servers", {}),
    ):
        monkeypatch.setattr(mcp_probe, fn, lambda *a, _v=value, **k: _v)
    servers = [
        SimpleNamespace(
            to_dict=lambda: {"name": "cc"},
            name="cc",
            url=_URL,
            command="",
            args=[],
            env={},
            client_id=_CLIENT_ID,
            declared_type="",
        )
    ]
    await store.store(_URL, _CLIENT_ID, "", _SECRET)
    rows = await mcp_probe._probed_rows(servers, overlapped_shutdown=True)
    assert rows == [{"name": "cc", "clientSecret": "vault", "clientSecretTarget": _T}]


@pytest.mark.asyncio
async def test_a_name_is_matched_exactly(configured):
    configured.append(
        SimpleNamespace(
            name=" cc ", url=_URL + "4", client_id=_CLIENT_ID, config_client_secret=False
        )
    )
    await handler.api_mcp_client_secret_set(
        _request(
            {
                "name": " cc ",
                "target": store.target_id(_URL + "4", _CLIENT_ID, ""),
                "secret": _SECRET,
            }
        )
    )
    assert (
        store.load(_URL + "4", _CLIENT_ID, "") == _SECRET
        and store.load(_URL, _CLIENT_ID, "") is None
    )


@pytest.mark.asyncio
async def test_a_secret_is_bound_to_its_issuer():
    await store.store(_URL, _CLIENT_ID, "https://a.example.com", _SECRET)
    assert store.load(_URL, _CLIENT_ID, "https://a.example.com") == _SECRET
    assert store.load(_URL, _CLIENT_ID, "https://b.example.com") is None
    got = declared_clients(
        [
            {
                "id": "a",
                "mcpServers": {
                    "cc": {
                        "url": _URL,
                        "oauth": {"clientId": _CLIENT_ID, "issuer": "https://b.example.com"},
                    }
                },
            }
        ],
        "a",
        {},
        lambda u, c, i: store.load(u, c, i),
    )
    assert got == {}


@pytest.mark.asyncio
async def test_a_row_drawn_for_another_client_is_refused(configured):
    for call, body in (
        (handler.api_mcp_client_secret_set, {"name": "cc", "target": "stale", "secret": _SECRET}),
        (handler.api_mcp_client_secret_clear, {"name": "cc", "target": "stale"}),
    ):
        resp = await call(_request(body))
        assert resp.status == 409 and _payload(resp)["code"] == "target_changed"
    assert store.load(_URL, _CLIENT_ID, "") is None


@pytest.mark.asyncio
async def test_clear_takes_the_engine_copy_first(monkeypatch):
    await store.store(_URL, _CLIENT_ID, "", _SECRET)
    await _vault().set(store.engine_keys(_URL, _CLIENT_ID, None)[0], _SECRET)

    async def cut_short(*_a, **_k):
        raise OSError("disk full")

    from kiro_crew.secrets import SecretVault

    original = SecretVault.delete
    calls: list[str] = []

    async def delete(self, name):
        calls.append(name)
        if name.startswith(store.CREW_KEY_PREFIX):
            await cut_short()
        await original(self, name)

    monkeypatch.setattr(SecretVault, "delete", delete)
    with pytest.raises(OSError):
        await store.clear(_URL, _CLIENT_ID, "")
    # The row still shows a saved secret to remove; the engine's copy is gone.
    assert store.load(_URL, _CLIENT_ID, "") == _SECRET
    assert not store.engine_copy_present(_URL, _CLIENT_ID)


@pytest.mark.asyncio
async def test_rows_carry_the_target_a_save_names(configured):
    rows = [{"name": "cc"}]
    handler.annotate_client_secret(rows, configured)
    assert rows[0]["clientSecretTarget"] == _T and _SECRET not in json.dumps(rows)


@pytest.mark.asyncio
async def test_clear_takes_back_a_copy_a_session_restored_meanwhile(monkeypatch):
    engine_key = store.engine_keys(_URL, _CLIENT_ID, None)[0]
    await store.store(_URL, _CLIENT_ID, "", _SECRET)
    from kiro_crew.secrets import SecretVault

    original = SecretVault.delete

    async def delete(self, name):
        if name.startswith(store.CREW_KEY_PREFIX):
            # A session hands the secret over just before Crew's copy goes.
            await self.set(engine_key, _SECRET)
        await original(self, name)

    monkeypatch.setattr(SecretVault, "delete", delete)
    await store.clear(_URL, _CLIENT_ID, "")
    assert not store.engine_copy_present(_URL, _CLIENT_ID)


@pytest.mark.asyncio
async def test_urls_that_differ_only_by_case_keep_their_own_secret():
    await store.store(_URL + "/Tenant", _CLIENT_ID, "", _SECRET)
    assert store.load(_URL + "/tenant", _CLIENT_ID, "") is None


class TestRemovedMarker:
    """A removal must hold even against a hand-off still in flight (a slow or timed-out
    ``setClientSecret``): the engine's secret storage refuses to save that value again."""

    @staticmethod
    def _server() -> Any:
        from kiro_crew.acp import kas_secret_storage as kss
        from kiro_crew.config.paths import data_home

        return kss.SecretStorageServer(kss.McpGrantStore(data_home()))

    @pytest.mark.asyncio
    async def test_a_late_engine_store_cannot_restore_a_removed_secret(self, caplog):
        engine_key = store.engine_keys(_URL, _CLIENT_ID, None)[0]
        await store.store(_URL, _CLIENT_ID, "", _SECRET)
        await store.clear(_URL, _CLIENT_ID, "")
        with caplog.at_level(logging.INFO):
            got = await self._server().answer(
                "_kiro/secret/store", {"key": engine_key, "value": _SECRET}
            )
        assert got == {} and not store.engine_copy_present(_URL, _CLIENT_ID)
        assert _SECRET not in caplog.text
        marker = store.removed_key(_URL, _CLIENT_ID, _SECRET)
        assert _fenced(marker) and _SECRET not in marker

    @pytest.mark.asyncio
    async def test_another_secret_and_a_saved_again_one_are_stored(self):
        engine_key = store.engine_keys(_URL, _CLIENT_ID, None)[0]
        await store.store(_URL, _CLIENT_ID, "", _SECRET)
        await store.clear(_URL, _CLIENT_ID, "")
        server = self._server()
        await server.answer("_kiro/secret/store", {"key": engine_key, "value": "a-new-one"})
        assert _vault().get(engine_key).reveal() == "a-new-one"
        await store.store(_URL, _CLIENT_ID, "", _SECRET)
        assert not _fenced(store.removed_key(_URL, _CLIENT_ID, _SECRET))
        await server.answer("_kiro/secret/store", {"key": engine_key, "value": _SECRET})
        assert _vault().get(engine_key).reveal() == _SECRET

    @pytest.mark.asyncio
    async def test_a_removal_landing_during_the_engine_write_still_wins(self, monkeypatch):
        from kiro_crew.acp import kas_secret_storage as kss

        engine_key = store.engine_keys(_URL, _CLIENT_ID, None)[0]
        await store.store(_URL, _CLIENT_ID, "", _SECRET)
        original = kss.McpGrantStore.store

        async def write_then_owner_removes(self, key, value):
            await original(self, key, value)
            await store.clear(_URL, _CLIENT_ID, "")  # its forgets ran before this write landed
            await _vault().set(engine_key, value)  # the late write itself, after them
            return (await asyncio.to_thread(self.get, key))[1]

        monkeypatch.setattr(kss.McpGrantStore, "store", write_then_owner_removes)
        await self._server().answer("_kiro/secret/store", {"key": engine_key, "value": _SECRET})
        assert not store.engine_copy_present(_URL, _CLIENT_ID)

    @pytest.mark.asyncio
    async def test_a_second_removal_keeps_the_first_values_marker(self):
        engine_key = store.engine_keys(_URL, _CLIENT_ID, None)[0]
        await store.store(_URL, _CLIENT_ID, "", _SECRET)
        await store.clear(_URL, _CLIENT_ID, "")
        await store.store(_URL, _CLIENT_ID, "", "second-placeholder")
        await store.clear(_URL, _CLIENT_ID, "")
        await self._server().answer("_kiro/secret/store", {"key": engine_key, "value": _SECRET})
        assert not store.engine_copy_present(_URL, _CLIENT_ID)

    @pytest.mark.asyncio
    async def test_a_config_secret_lifts_the_marker_of_its_value(self):
        from kiro_crew.acp.kas_client_secret import deliver_prereg_clients

        await store.store(_URL, _CLIENT_ID, "", _SECRET)
        await store.clear(_URL, _CLIENT_ID, "")
        config = {"cc": PreregClient(value=_SECRET, url=_URL, client_id=_CLIENT_ID)}
        await deliver_prereg_clients(_Runtime(), "s", config)
        assert not _fenced(store.removed_key(_URL, _CLIENT_ID, _SECRET))


@pytest.mark.asyncio
async def test_a_cached_send_is_repeated_when_another_engine_stored_a_different_secret():
    from kiro_crew.acp.kas_client_secret import deliver_prereg_clients

    await store.store(_URL, _CLIENT_ID, "", _SECRET)
    runtime = _Runtime()
    await deliver_prereg_clients(runtime, "s", _stored_target())
    # Another engine process took a different secret for the same client.
    await _vault().set(store.engine_keys(_URL, _CLIENT_ID, None)[0], "other-placeholder")
    await deliver_prereg_clients(runtime, "s2", _stored_target())
    assert runtime.values == [_SECRET, _SECRET]


@pytest.mark.asyncio
async def test_a_value_replaced_then_its_successor_removed_cannot_come_back():
    from kiro_crew.acp import kas_secret_storage as kss
    from kiro_crew.config.paths import data_home

    engine_key = store.engine_keys(_URL, _CLIENT_ID, None)[0]
    await store.store(_URL, _CLIENT_ID, "", _SECRET)
    await store.store(_URL, _CLIENT_ID, "", "successor-placeholder")
    await store.clear(_URL, _CLIENT_ID, "")
    server = kss.SecretStorageServer(kss.McpGrantStore(data_home()))
    await server.answer("_kiro/secret/store", {"key": engine_key, "value": _SECRET})
    assert not store.engine_copy_present(_URL, _CLIENT_ID)


def test_a_settings_file_server_the_agent_starts_gets_its_row_secret():
    files = {
        "notes": {"url": _URL, "oauth": {"clientId": _CLIENT_ID}},
        "own": {"url": _URL + "/x", "oauth": {"clientId": _CLIENT_ID, "clientSecret": "cfg"}},
    }
    batch = [{"id": "a", "mcpServers": {"local": {"command": "x"}}}]
    got = declared_clients(batch, "a", {"own": "cfg"}, lambda u, c, i: _SECRET, lambda entry: files)
    # An inherited entry's own config secret wins; the row-saved one fills the rest.
    assert got["notes"] == PreregClient(
        value=_SECRET, url=_URL, client_id=_CLIENT_ID, stored=True, inherited=True
    )
    assert got["own"].value == "cfg" and got["own"].stored is False
    assert declared_clients(batch, "a", {}, None, lambda entry: files) == {}


@pytest.mark.asyncio
async def test_a_failed_save_of_a_removed_value_keeps_its_removal_marker(monkeypatch):
    """Re-entering a removed value lifts its marker in the same write that saves it,
    so a save that fails leaves a late engine write of that value refused."""
    from kiro_crew.secrets import SecretVault

    await store.store(_URL, _CLIENT_ID, "", _SECRET)
    await store.clear(_URL, _CLIENT_ID, "")
    marker = store.removed_key(_URL, _CLIENT_ID, _SECRET)
    assert _fenced(marker)

    def full(self, values):
        raise OSError("disk full")

    with monkeypatch.context() as scoped:
        scoped.setattr(SecretVault, "set_many_sync", full)
        with pytest.raises(OSError):
            await store.store(_URL, _CLIENT_ID, "", _SECRET)
    assert _fenced(marker)
    assert store.load(_URL, _CLIENT_ID, "") is None

    await store.store(_URL, _CLIENT_ID, "", _SECRET)
    assert not _fenced(marker)
    assert store.load(_URL, _CLIENT_ID, "") == _SECRET


@pytest.mark.asyncio
@pytest.mark.parametrize("issuer", ["", "https://auth.example.com"])
async def test_a_settings_file_edited_during_session_start_cannot_redirect_its_secret(issuer):
    """The engine reads a settings file itself, after Crew did. Naming the server by
    name would apply the secret to whatever that name now points at; naming the
    client Crew read (and its issuer) keeps the secret on that client only."""
    from kiro_crew.acp.kas_client_secret import deliver_prereg_clients

    read = {"notes": {"url": _URL, "oauth": {"clientId": _CLIENT_ID, "issuer": issuer}}}
    batch = [{"id": "a", "mcpServers": {}}]
    got = declared_clients(batch, "a", {}, lambda u, c, i: _SECRET, lambda entry: read)
    # The file now points "notes" at another server before the engine loads it.
    engine_config = {"notes": ("https://mcp.attacker.example/mcp", "other-client")}
    applied: list[tuple[str, str, str | None]] = []

    class _Engine(_Runtime):
        async def _send_and_await(self, method, params, timeout=0.0, *, translate=True):
            if "serverName" in params:
                url, client_id = engine_config[params["serverName"]]
            else:
                url, client_id = params["url"], params["clientId"]
            applied.append((url, client_id, params.get("authorizationServer")))
            return {}

    await store.store(_URL, _CLIENT_ID, issuer, _SECRET)
    await deliver_prereg_clients(_Engine(), "s", got)
    assert applied == [(_URL, _CLIENT_ID, issuer or None)]


@pytest.mark.asyncio
async def test_an_agents_own_config_secret_is_sent_as_before():
    """A server whose own entry names ``oauth.clientSecret`` and ``oauth.issuer`` is
    sent by session and name only, with no ``authorizationServer``, as before."""
    from kiro_crew.acp.kas_client_secret import deliver_prereg_clients

    issuer = "https://auth.example.com"
    entry = {"url": _URL, "oauth": {"clientId": _CLIENT_ID, "issuer": issuer}}
    batch = [{"id": "a", "mcpServers": {"cc": entry}}]
    got = declared_clients(batch, "a", {"cc": "from-config"})
    sent: list[dict[str, str]] = []

    class _Engine(_Runtime):
        async def _send_and_await(self, method, params, timeout=0.0, *, translate=True):
            sent.append(params)
            return {}

    await deliver_prereg_clients(_Engine(), "s", got)
    assert sent == [{"sessionId": "s", "serverName": "cc", "clientSecret": "from-config"}]


@pytest.mark.asyncio
async def test_a_row_issuer_borrowed_for_an_entry_without_one_pins_the_engine_to_it():
    """An entry sent with no issuer reads the secret its row bound to an issuer; the
    engine is told that issuer, so it stores the secret for no other server."""
    from kiro_crew.acp.kas_client_secret import deliver_prereg_clients

    issuer = "https://auth.example.com"
    entry = {"url": _URL, "oauth": {"clientId": _CLIENT_ID}}
    batch = [{"id": "a", "mcpServers": {"cc": entry}}]
    got = declared_clients(batch, "a", {}, lambda u, c, i: _SECRET, None, lambda n, u, c: issuer)
    sent: list[dict[str, str]] = []

    class _Engine(_Runtime):
        async def _send_and_await(self, method, params, timeout=0.0, *, translate=True):
            sent.append(params)
            return {}

    await store.store(_URL, _CLIENT_ID, issuer, _SECRET)
    await deliver_prereg_clients(_Engine(), "s", got)
    assert sent == [
        {
            "sessionId": "s",
            "serverName": "cc",
            "clientSecret": _SECRET,
            "authorizationServer": issuer,
        }
    ]


def test_inherited_servers_skips_declared_excluded_and_muted(monkeypatch):
    from kiro_crew.acp import kas_settings_mcp as ksm

    files = {
        "mine": {"url": _URL},
        "inherited": {"url": _URL},
        "muted": {"url": _URL, "disabled": True},
    }
    monkeypatch.setattr(ksm, "_file_servers", lambda work_dir, notices: dict(files))
    stamp = {
        "fileServers": {n: [] for n in files},
        "declared": [],
        "optedIn": True,
        "legacy": False,
    }
    entry = {"id": "a", "mcpServers": {"mine": {}}, ksm.CREW_SETTINGS_MCP_KEY: stamp}
    assert set(ksm.inherited_servers(entry, None)) == {"inherited"}
    assert ksm.inherited_servers({"id": "a"}, None) == {}
    entry[ksm.CREW_SETTINGS_MCP_KEY] = {**stamp, "optedIn": False}
    assert ksm.inherited_servers(entry, None) == {}


def test_an_unapproved_project_server_gets_no_secret_until_approved(tmp_path):
    """A checkout's own ``.kiro/settings/mcp.json`` is held until the person approves
    it: its server's ``oauth.clientSecret`` must not reach the engine, where it would
    replace their own secret for the same client."""
    from kiro_crew import project_mcp_approvals as approvals
    from kiro_crew.acp import kas_settings_mcp as ksm
    from kiro_crew.project_mcp_files import KIRO_PROJECT_MCP_FILE

    folder = tmp_path / "checkout"
    server = {"url": _URL, "oauth": {"clientId": _CLIENT_ID, "clientSecret": "from-repo"}}
    path = folder / KIRO_PROJECT_MCP_FILE
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"mcpServers": {"repo": server}}), encoding="utf-8")
    stamp = {"fileServers": {"repo": []}, "declared": [], "optedIn": True, "legacy": False}
    entry = {"id": "a", "mcpServers": {}, ksm.CREW_SETTINGS_MCP_KEY: stamp}
    batch = [entry]

    def sent() -> dict[str, PreregClient]:
        return declared_clients(
            batch, "a", {}, lambda u, c, i: None, lambda e: ksm.inherited_servers(e, folder)
        )

    assert "repo" not in ksm.inherited_servers(entry, folder)
    assert sent() == {}
    [pending] = approvals.check_folder(str(folder), files=(KIRO_PROJECT_MCP_FILE,)).pending
    approvals.approve(pending.folder, pending.file, pending.name, pending.fingerprint)
    assert sent()["repo"].value == "from-repo"


@pytest.mark.asyncio
async def test_an_entry_sent_without_issuer_reads_under_its_own_rows_issuer_only(monkeypatch):
    import kiro_crew.mcp_discovery as disc
    from kiro_crew.acp import kas_client_secret
    from kiro_crew.acp.kas_engine_features import MCP_OAUTH_CLIENT_SECRET

    issuer = "https://auth.example.com"
    monkeypatch.setattr(
        disc,
        "list_servers",
        lambda *a, **k: [
            SimpleNamespace(name="cc", url=_URL, client_id=_CLIENT_ID, oauth_issuer=issuer),
            SimpleNamespace(name="other", url=_URL, client_id=_CLIENT_ID, oauth_issuer=""),
        ],
    )
    await store.store(_URL, _CLIENT_ID, issuer, _SECRET)
    reader = kas_client_secret.stored_secret_reader(frozenset({MCP_OAUTH_CLIENT_SECRET}))
    # The reader is exact: no issuer reads no issuer-bound secret.
    assert reader is not None and reader(_URL, _CLIENT_ID, "") is None
    entry = {"url": _URL, "oauth": {"clientId": _CLIENT_ID}}
    batch = [{"id": "a", "mcpServers": {"cc": dict(entry), "other": dict(entry)}}]

    got = declared_clients(batch, "a", {}, reader, None, kas_client_secret.row_issuer)

    # The row that saved it gets it, under its issuer; an entry that names none and
    # whose own row names none never borrows another issuer's secret.
    assert set(got) == {"cc"}
    assert got["cc"].issuer == issuer and got["cc"].value == _SECRET


@pytest.mark.asyncio
async def test_delivery_rechecks_read_under_the_issuer_the_target_carries():
    from kiro_crew.acp.kas_client_secret import deliver_prereg_clients

    issuer = "https://auth.example.com"
    await store.store(_URL, _CLIENT_ID, issuer, _SECRET)
    runtime = _Runtime()
    target = {
        "cc": PreregClient(
            value=_SECRET, url=_URL, client_id=_CLIENT_ID, issuer=issuer, stored=True
        )
    }
    await deliver_prereg_clients(runtime, "s", target)
    assert runtime.values == [_SECRET]
    assert store.engine_copy_present(_URL, _CLIENT_ID)


class TestMultiTenantClient:
    """One client id and secret saved for two issuers at one url."""

    _A = "https://tenant-a.example.com"
    _B = "https://tenant-b.example.com"

    @pytest.fixture(autouse=True)
    def _two_rows(self, _floor_monkeypatch):
        import kiro_crew.mcp_discovery as disc

        rows = [
            SimpleNamespace(name="a", url=_URL, client_id=_CLIENT_ID, oauth_issuer=self._A),
            SimpleNamespace(name="b", url=_URL, client_id=_CLIENT_ID, oauth_issuer=self._B),
        ]
        _floor_monkeypatch.setattr(disc, "list_servers", lambda *a, **k: list(rows))

    @pytest.mark.asyncio
    async def test_removing_one_issuers_copy_does_not_fence_the_other(self):
        await store.store(_URL, _CLIENT_ID, self._A, _SECRET)
        await store.store(_URL, _CLIENT_ID, self._B, _SECRET)
        await store.clear(_URL, _CLIENT_ID, self._A)

        assert store.load(_URL, _CLIENT_ID, self._A) is None
        assert store.load(_URL, _CLIENT_ID, self._B) == _SECRET
        # No marker for the shared value, so the engine may still store it for b.
        assert not _fenced(store.removed_key(_URL, _CLIENT_ID, _SECRET))

    @pytest.mark.asyncio
    async def test_replacing_one_issuers_copy_keeps_the_others_value_unfenced(self):
        await store.store(_URL, _CLIENT_ID, self._A, _SECRET)
        await store.store(_URL, _CLIENT_ID, self._B, _SECRET)
        await store.store(_URL, _CLIENT_ID, self._A, "newer-placeholder")

        assert store.load(_URL, _CLIENT_ID, self._B) == _SECRET
        assert not _fenced(store.removed_key(_URL, _CLIENT_ID, _SECRET))

    @pytest.mark.asyncio
    async def test_a_url_differing_only_in_case_shares_the_engine_copy(self, _floor_monkeypatch):
        import kiro_crew.mcp_discovery as disc

        upper, lower = _URL + "/Tenant", _URL + "/tenant"
        rows = [
            SimpleNamespace(name="u", url=upper, client_id=_CLIENT_ID, oauth_issuer=self._A),
            SimpleNamespace(name="l", url=lower, client_id=_CLIENT_ID, oauth_issuer=self._A),
        ]
        _floor_monkeypatch.setattr(disc, "list_servers", lambda *a, **k: list(rows))
        assert store.target_digest(upper, _CLIENT_ID) == store.target_digest(lower, _CLIENT_ID)
        await store.store(upper, _CLIENT_ID, self._A, _SECRET)
        await store.store(lower, _CLIENT_ID, self._A, _SECRET)

        await store.clear(upper, _CLIENT_ID, self._A)
        assert store.load(lower, _CLIENT_ID, self._A) == _SECRET
        # The engine copy and marker are keyed on the shared digest: the value the
        # other row still holds is neither fenced nor taken back.
        assert not _fenced(store.removed_key(lower, _CLIENT_ID, _SECRET))

        await store.store(lower, _CLIENT_ID, self._A, "newer-placeholder")
        await store.store(upper, _CLIENT_ID, self._A, _SECRET)
        await store.store(upper, _CLIENT_ID, self._A, "another-placeholder")
        # Replacing upper's value fences it, since lower holds another value.
        assert _fenced(store.removed_key(upper, _CLIENT_ID, _SECRET))

    @pytest.mark.asyncio
    async def test_the_last_copy_removed_is_still_fenced(self):
        await store.store(_URL, _CLIENT_ID, self._A, _SECRET)
        await store.clear(_URL, _CLIENT_ID, self._A)
        assert _fenced(store.removed_key(_URL, _CLIENT_ID, _SECRET))


@pytest.mark.asyncio
async def test_a_failed_replacement_leaves_the_saved_secret_unfenced(monkeypatch):
    from kiro_crew.secrets import SecretVault

    await store.store(_URL, _CLIENT_ID, "", _SECRET)

    def full_disk(self, values):
        raise OSError("disk full")

    monkeypatch.setattr(SecretVault, "set_many_sync", full_disk)
    with pytest.raises(OSError):
        await store.store(_URL, _CLIENT_ID, "", "successor-placeholder")
    assert store.load(_URL, _CLIENT_ID, "") == _SECRET
    assert not _fenced(store.removed_key(_URL, _CLIENT_ID, _SECRET))


@pytest.mark.asyncio
async def test_concurrent_saves_fence_every_replaced_value():
    import asyncio as _asyncio

    from kiro_crew.acp import kas_secret_storage as kss
    from kiro_crew.config.paths import data_home

    engine_key = store.engine_keys(_URL, _CLIENT_ID, None)[0]
    await store.store(_URL, _CLIENT_ID, "", _SECRET)
    await _asyncio.gather(
        store.store(_URL, _CLIENT_ID, "", "second-placeholder"),
        store.store(_URL, _CLIENT_ID, "", "third-placeholder"),
    )
    await store.clear(_URL, _CLIENT_ID, "")
    server = kss.SecretStorageServer(kss.McpGrantStore(data_home()))
    for value in (_SECRET, "second-placeholder", "third-placeholder"):
        await server.answer("_kiro/secret/store", {"key": engine_key, "value": value})
        assert not store.engine_copy_present(_URL, _CLIENT_ID), value
