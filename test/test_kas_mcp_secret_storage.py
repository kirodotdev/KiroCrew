"""Remote MCP sign-ins kept across KAS sessions (``agent.kas_persist_mcp_sign_in``).

With the key on, the KAS handshake declares ``_meta.kiro.secretStorage`` and the
engine stores each MCP server's OAuth state through ``_kiro/secret/*`` requests.
These tests pin that the key is off by default and then declares nothing, that
``client``, ``kiro-path-client``, ``tokens`` and the organization sign-in
``session`` persist in a dedicated vault that
is neither the user Secrets vault nor agent-readable, that ``verifier`` and ``discovery`` stay in
memory, that only the engine's MCP key namespace is served, and that no stored
value reaches a log or the raw-frame recorder.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys

import pytest
from kas_stub_engine_helpers import run_stub_as_kas_engine

from kiro_crew.acp import kas_secret_storage as kss
from kiro_crew.acp import runtime_spawn_launch
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.types import ACP_BACKEND_KAS, ACP_BACKEND_KIRO, KAS_CLIENT_CAPABILITIES
from kiro_crew.config.paths import data_home, kiro_agents_dir
from kiro_crew.testing.wait import async_wait_until

_HASH = "ab" * 32
_TOKENS_KEY = f"kiro.mcp.{_HASH}.tokens"
_CLIENT_KEY = f"kiro.mcp.{_HASH}.client"
_PATH_CLIENT_KEY = f"kiro.mcp.{_HASH}.kiro-path-client"
# Key shapes copied from KAS source, not from a running engine. ``kiro-path-tokens``
# and ``first-party-document-refused`` are ``CredentialKind`` values keyed
# ``kiro.mcp.<hash>.<kind>`` in ``mcp/oauth/credential-storage-manager.ts``; the
# two client-secret keys come from ``mcp/oauth/client-secret-store.ts``. Each
# shape's source commit and first stable release are in ``KAS_KEY_SOURCES``.
KAS_KEY_SOURCES = {
    "kiro-path-tokens": "kiro-team/kiro-agent 66107e986181, first in 0.66.121",
    "first-party-document-refused": "kiro-team/kiro-agent 0b475fdfa4a2, first in 0.66.123",
    "client-secret": "kiro-team/kiro-agent e14417703eaf, first in 0.66.135",
    "client-secret-issuer": "kiro-team/kiro-agent e14417703eaf, first in 0.66.135",
}
_PATH_TOKENS_KEY = f"kiro.mcp.{_HASH}.kiro-path-tokens"
_FIRST_PARTY_REFUSED_KEY = f"kiro.mcp.{_HASH}.first-party-document-refused"
_CS_HASH = "cd" * 32
_CS_KEY_NAME = f"kiro.mcp.client-secret.{_CS_HASH}"
_ISSUER_KEY_NAME = f"kiro.mcp.client-secret-issuer.{_CS_HASH}"
_ENGINE_KINDS = (
    "client",
    "kiro-path-client",
    "tokens",
    "kiro-path-tokens",
    "verifier",
    "discovery",
    "first-party-document-refused",
)
_VERIFIER_KEY = f"kiro.mcp.{_HASH}.verifier"
_DISCOVERY_KEY = f"kiro.mcp.{_HASH}.discovery"
_IDP_SESSION_KEY = f"kiro.mcp.idp.{_HASH}.session"
_TOKEN_VALUE = (
    '{"access_token":"tok-SECRET-4f1c","token_type":"Bearer","refresh_token":"rt-SECRET-9a2e"}'
)


def _server(tmp_path) -> kss.SecretStorageServer:
    return kss.SecretStorageServer(kss.McpGrantStore(tmp_path))


# ── the server: what persists, what stays in memory, what is refused ──────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key",
    [
        _TOKENS_KEY,
        _PATH_TOKENS_KEY,
        _CLIENT_KEY,
        _PATH_CLIENT_KEY,
        _IDP_SESSION_KEY,
        _CS_KEY_NAME,
        _ISSUER_KEY_NAME,
    ],
)
async def test_client_and_tokens_outlive_the_engine_process(tmp_path, key):
    first = _server(tmp_path)
    assert await first.answer(kss.METHOD_SECRET_GET, {"key": key}) == {}
    assert await first.answer(kss.METHOD_SECRET_STORE, {"key": key, "value": _TOKEN_VALUE}) == {}

    # A new engine process gets a new server; the grant is still there.
    second = _server(tmp_path)
    assert await second.answer(kss.METHOD_SECRET_GET, {"key": key}) == {"value": _TOKEN_VALUE}

    assert await second.answer(kss.METHOD_SECRET_DELETE, {"key": key}) == {}
    assert await _server(tmp_path).answer(kss.METHOD_SECRET_GET, {"key": key}) == {}


@pytest.mark.asyncio
async def test_every_engine_key_kind_is_served_and_only_the_grants_persist(tmp_path):
    server = _server(tmp_path)
    refused = []
    for kind in _ENGINE_KINDS:
        key = f"kiro.mcp.{_HASH}.{kind}"
        try:
            await server.answer(kss.METHOD_SECRET_STORE, {"key": key, "value": kind})
        except kss.SecretStorageRefused:
            refused.append(kind)
    assert refused == []

    fresh = _server(tmp_path)
    survivors = {
        kind
        for kind in _ENGINE_KINDS
        if await fresh.answer(kss.METHOD_SECRET_GET, {"key": f"kiro.mcp.{_HASH}.{kind}"})
    }
    assert survivors == {"client", "kiro-path-client", "tokens", "kiro-path-tokens"}


_OWNER = f"kiro.mcp.owner.{'ef' * 32}."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key",
    [
        _TOKENS_KEY,
        _PATH_TOKENS_KEY,
        _CLIENT_KEY,
        _PATH_CLIENT_KEY,
        _IDP_SESSION_KEY,
        _CS_KEY_NAME,
        _ISSUER_KEY_NAME,
    ],
)
async def test_an_owner_prefixed_key_is_stored_under_the_unprefixed_key(tmp_path, key):
    owned = _OWNER + key
    first = _server(tmp_path)
    assert await first.answer(kss.METHOD_SECRET_GET, {"key": owned}) == {}
    assert await first.answer(kss.METHOD_SECRET_STORE, {"key": owned, "value": _TOKEN_VALUE}) == {}

    # One grant: an engine without the owner namespace reads the same entry.
    second = _server(tmp_path)
    assert await second.answer(kss.METHOD_SECRET_GET, {"key": key}) == {"value": _TOKEN_VALUE}
    assert await second.answer(kss.METHOD_SECRET_GET, {"key": owned}) == {"value": _TOKEN_VALUE}

    assert await second.answer(kss.METHOD_SECRET_DELETE, {"key": owned}) == {}
    assert await _server(tmp_path).answer(kss.METHOD_SECRET_GET, {"key": key}) == {}


@pytest.mark.asyncio
async def test_owner_prefixed_sign_in_kinds_stay_in_memory(tmp_path):
    server = _server(tmp_path)
    for kind in ("verifier", "discovery", "first-party-document-refused"):
        key = f"{_OWNER}kiro.mcp.{_HASH}.{kind}"
        await server.answer(kss.METHOD_SECRET_STORE, {"key": key, "value": kind})
        assert await server.answer(kss.METHOD_SECRET_GET, {"key": key}) == {"value": kind}
        assert await _server(tmp_path).answer(kss.METHOD_SECRET_GET, {"key": key}) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key",
    [
        f"{_OWNER}{_OWNER}kiro.mcp.{_HASH}.tokens",
        f"kiro.mcp.owner.{'EF' * 32}.kiro.mcp.{_HASH}.tokens",
        f"kiro.mcp.owner.{'ef' * 31}.kiro.mcp.{_HASH}.tokens",
        f"{_OWNER}kiro.auth.refreshToken",
        f"{_OWNER}kiro.mcp.{_HASH}.tokens\n",
        # A foreign or empty namespace in place of the owner one.
        f"kiro.mcp.other.{'ef' * 32}.kiro.mcp.{_HASH}.tokens",
        f"kiro.mcp.owner..kiro.mcp.{_HASH}.tokens",
        _OWNER,
        # What follows the owner prefix must itself be in the sign-in namespace.
        f"{_OWNER}kiro.mcp.{_HASH}.kiro.tokens",
        f"{_OWNER}kiro.mcp.{_HASH}.Tokens",
        f"{_OWNER}kiro.mcp.idp.{_HASH}.tokens",
        f"{_OWNER}crew.mcp.client-secret.{_CS_HASH}",
        f"{_OWNER}crew.mcp.client-secret-removed.{_CS_HASH}.{'ab' * 32}",
    ],
)
async def test_a_malformed_owner_prefix_is_refused(tmp_path, key):
    with pytest.raises(kss.SecretStorageRefused):
        await _server(tmp_path).answer(kss.METHOD_SECRET_GET, {"key": key})
    assert not (tmp_path / "kas").exists()


@pytest.mark.asyncio
async def test_the_kiro_cli_3_12_kiro_path_sign_in_is_served(tmp_path):
    # Kiro Crew 0.15.0.4 on kiro-cli 3.12.0 refused this key with
    # "key kind 'kiro-path-tokens' is outside the MCP sign-in namespace", so
    # the sign-in of a server on the Kiro callback path failed.
    owned = f"kiro.mcp.owner.{'5e' * 32}.kiro.mcp.{'7c' * 32}.kiro-path-tokens"

    async def answer(server, method, params):
        try:
            return await server.answer(method, params)
        except kss.SecretStorageRefused as exc:
            return f"refused: {exc}"

    first = _server(tmp_path)
    assert await answer(first, kss.METHOD_SECRET_GET, {"key": owned}) == {}
    assert await answer(first, kss.METHOD_SECRET_STORE, {"key": owned, "value": _TOKEN_VALUE}) == {}
    second = _server(tmp_path)
    assert await answer(second, kss.METHOD_SECRET_GET, {"key": owned}) == {"value": _TOKEN_VALUE}


def _registration(client_id: str, **fields: object) -> str:
    """A ``client`` value shaped like the engine's."""
    return json.dumps({"client_id": client_id, "client_name": "Kiro", **fields})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [{}, {"created_at": 2}, {"client_secret": "new"}],
    ids=["as-read", "stored-later", "changed"],
)
async def test_a_client_registration_moves_to_the_path_client_key(tmp_path, fields):
    old, changed = _registration("C1"), "client_secret" in fields
    moved = _registration("C1", **fields)
    first = _server(tmp_path)
    await first.answer(kss.METHOD_SECRET_STORE, {"key": _CLIENT_KEY, "value": old})
    await first.answer(kss.METHOD_SECRET_STORE, {"key": _TOKENS_KEY, "value": _TOKEN_VALUE})

    engine = _server(tmp_path)
    assert await engine.answer(kss.METHOD_SECRET_GET, {"key": _PATH_CLIENT_KEY}) == {}
    assert await engine.answer(kss.METHOD_SECRET_GET, {"key": _CLIENT_KEY}) == {"value": old}
    await engine.answer(kss.METHOD_SECRET_STORE, {"key": _PATH_CLIENT_KEY, "value": moved})
    await engine.answer(kss.METHOD_SECRET_DELETE, {"key": _CLIENT_KEY})

    # A changed registration is another one, so the tokens keep the one they have.
    later = _server(tmp_path)
    kept = {"value": old} if changed else {}
    assert await later.answer(kss.METHOD_SECRET_GET, {"key": _CLIENT_KEY}) == kept
    assert await later.answer(kss.METHOD_SECRET_GET, {"key": _PATH_CLIENT_KEY}) == {"value": moved}
    assert await later.answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY}) == {
        "value": _TOKEN_VALUE
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [_VERIFIER_KEY, _DISCOVERY_KEY, _FIRST_PARTY_REFUSED_KEY])
async def test_verifier_and_discovery_stay_in_this_process(tmp_path, key):
    server = _server(tmp_path)
    await server.answer(kss.METHOD_SECRET_STORE, {"key": key, "value": "pkce-verifier"})
    assert await server.answer(kss.METHOD_SECRET_GET, {"key": key}) == {"value": "pkce-verifier"}

    assert await _server(tmp_path).answer(kss.METHOD_SECRET_GET, {"key": key}) == {}
    assert not (tmp_path / "kas" / "mcp-grants" / ".vault" / "secrets.enc").exists()

    await server.answer(kss.METHOD_SECRET_DELETE, {"key": key})
    assert await server.answer(kss.METHOD_SECRET_GET, {"key": key}) == {}


@pytest.mark.asyncio
async def test_an_unknown_engine_kind_is_kept_in_memory_and_warned_once(tmp_path, caplog):
    """A kind a newer engine adds keeps the connection working, in memory only."""
    caplog.set_level(logging.WARNING, logger=kss.logger.name)
    server = _server(tmp_path)
    future = f"kiro.mcp.{_HASH}.future-kind"
    other = f"kiro.mcp.{'ef' * 32}.future-kind"
    await server.answer(kss.METHOD_SECRET_STORE, {"key": future, "value": "SECRET-v"})
    assert await server.answer(kss.METHOD_SECRET_GET, {"key": future}) == {"value": "SECRET-v"}
    await _server(tmp_path).answer(kss.METHOD_SECRET_GET, {"key": other})
    await server.answer(kss.METHOD_SECRET_GET, {"key": f"kiro.mcp.{_HASH}.another"})

    assert await _server(tmp_path).answer(kss.METHOD_SECRET_GET, {"key": future}) == {}
    assert not (tmp_path / "kas" / "mcp-grants" / ".vault" / "secrets.enc").exists()
    warnings = [
        r.getMessage()
        for r in caplog.records
        if r.name == kss.logger.name and r.levelno == logging.WARNING
    ]
    assert len(warnings) == 2
    assert "'future-kind'" in warnings[0] and "'another'" in warnings[1]
    assert "SECRET" not in caplog.text and _HASH not in caplog.text


@pytest.mark.asyncio
async def test_known_in_memory_kinds_are_not_warned_about(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger=kss.logger.name)
    server = _server(tmp_path)
    for kind in _ENGINE_KINDS:
        await server.answer(kss.METHOD_SECRET_GET, {"key": f"kiro.mcp.{_HASH}.{kind}"})
    assert [r for r in caplog.records if r.name == kss.logger.name] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params",
    [
        {"key": "kiro.auth.refreshToken"},
        {"key": f"kiro.mcp.{_HASH}.Tokens"},
        {"key": f"kiro.mcp.{_HASH}.{'a' * 33}"},
        {"key": f"kiro.mcp.{_HASH}.tok.ens"},
        {"key": f"kiro.mcp.{_HASH}."},
        {"key": f"kiro.mcp.{'AB' * 32}.kiro-path-client"},
        {"key": f"kiro.mcp.client-secret.{'CD' * 32}"},
        {"key": f"kiro.mcp.client-secret.{'cd' * 31}"},
        {"key": f"kiro.mcp.client-secret.{_CS_HASH}\n"},
        {"key": f"kiro.mcp.client-secret.{_CS_HASH}.tokens"},
        {"key": f"kiro.mcp.client-secret-issuer.{'cd' * 31}"},
        {"key": f"kiro.mcp.client-secrets.{_CS_HASH}"},
        {"key": f"x.kiro.mcp.client-secret.{_CS_HASH}"},
        {"key": f"kiro.mcp.other.{_CS_HASH}"},
        {"key": f"kiro.mcp.{'AB' * 32}.tokens"},
        {"key": f"kiro.mcp.{'ab' * 31}.tokens"},
        {"key": f"kiro.mcp.{_HASH}.tokens\n"},
        {"key": f"x.kiro.mcp.{_HASH}.tokens"},
        {"key": f"kiro.mcp.idp.{_HASH}.tokens"},
        {"key": f"kiro.mcp.idp.{_HASH}.client"},
        {"key": f"kiro.mcp.idp.{'AB' * 32}.session"},
        {"key": f"kiro.mcp.idp.{'ab' * 31}.session"},
        {"key": f"kiro.mcp.idp.{_HASH}.session\n"},
        {"key": 7},
        {},
        "not-an-object",
    ],
)
@pytest.mark.parametrize("method", sorted(kss.SECRET_METHODS))
async def test_keys_outside_the_mcp_namespace_are_refused(tmp_path, params, method):
    if isinstance(params, dict) and method == kss.METHOD_SECRET_STORE:
        params = {**params, "value": "v"}
    with pytest.raises(kss.SecretStorageRefused):
        await _server(tmp_path).answer(method, params)
    assert not (tmp_path / "kas").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "message"),
    [
        (
            f"kiro.mcp.idp.{_HASH}.client",
            "key kind 'client' is outside the MCP sign-in namespace",
        ),
        (f"kiro.mcp.{_HASH}.tokens\n", "key is outside the MCP sign-in namespace"),
        (f"kiro.mcp.{_HASH}.tok-SECRET-4f1c", "key is outside the MCP sign-in namespace"),
        (f"kiro.mcp.{_HASH}.{'a' * 33}", "key is outside the MCP sign-in namespace"),
        ("kiro.auth.refreshToken", "key is outside the MCP sign-in namespace"),
    ],
)
async def test_a_refused_key_names_its_kind_only_when_it_is_a_plain_label(tmp_path, key, message):
    with pytest.raises(kss.SecretStorageRefused) as exc:
        await _server(tmp_path).answer(kss.METHOD_SECRET_GET, {"key": key})
    assert str(exc.value) == message


@pytest.mark.asyncio
async def test_a_refused_secret_request_is_logged_at_warning(tmp_path, caplog):
    from kiro_crew.acp import runtime_host_requests

    class _Runtime:
        def __init__(self):
            self.errors = []

        async def send_error(self, request_id, code, message):
            self.errors.append((request_id, message))

    runtime = _Runtime()
    caplog.set_level(logging.WARNING, logger=runtime_host_requests.logger.name)
    await runtime_host_requests._answer_secret_request(
        runtime,
        _server(tmp_path),
        5,
        kss.METHOD_SECRET_GET,
        {"key": f"kiro.mcp.idp.{_HASH}.client"},
    )
    message = "key kind 'client' is outside the MCP sign-in namespace"
    assert runtime.errors == [(5, message)]
    warnings = [
        r
        for r in caplog.records
        if r.name == runtime_host_requests.logger.name and r.levelno == logging.WARNING
    ]
    assert [r.getMessage() for r in warnings] == [f"MCP grant store request refused: {message}"]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [_TOKENS_KEY, _VERIFIER_KEY])
async def test_an_oversized_or_non_string_value_is_refused(tmp_path, key):
    server = _server(tmp_path)
    too_big = "x" * (kss.MAX_VALUE_CHARS + 1)
    for value in (too_big, None, 5, {"access_token": "t"}):
        with pytest.raises(kss.SecretStorageRefused) as exc:
            await server.answer(kss.METHOD_SECRET_STORE, {"key": key, "value": value})
        assert "x" * 20 not in str(exc.value)
    assert await server.answer(kss.METHOD_SECRET_GET, {"key": key}) == {}
    exact = "x" * kss.MAX_VALUE_CHARS
    await server.answer(kss.METHOD_SECRET_STORE, {"key": key, "value": exact})
    assert await server.answer(kss.METHOD_SECRET_GET, {"key": key}) == {"value": exact}


@pytest.mark.asyncio
async def test_a_stale_process_cannot_delete_a_grant_stored_since(tmp_path):
    """Process A read the grant, B refreshed it, A's refresh fails and A clears."""
    a, b = _server(tmp_path), _server(tmp_path)
    await a.answer(kss.METHOD_SECRET_STORE, {"key": _TOKENS_KEY, "value": "v1"})
    assert await a.answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY}) == {"value": "v1"}
    assert await b.answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY}) == {"value": "v1"}
    await b.answer(kss.METHOD_SECRET_STORE, {"key": _TOKENS_KEY, "value": "v2"})

    await a.answer(kss.METHOD_SECRET_DELETE, {"key": _TOKENS_KEY})
    assert await _server(tmp_path).answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY}) == {
        "value": "v2"
    }

    # B holds the current revision, so its own clear does remove it.
    await b.answer(kss.METHOD_SECRET_DELETE, {"key": _TOKENS_KEY})
    assert await _server(tmp_path).answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY}) == {}


def _sign_in(refresh: str, saved_at: int = 0, access: str = "") -> str:
    """A ``tokens`` value shaped like the engine's: a re-save changes only the timestamps."""
    doc = {
        "access_token": access or f"at-{refresh}",
        "refresh_token": refresh,
        "created_at": saved_at,
    }
    return json.dumps(doc)


async def _store_sign_in(server: kss.SecretStorageServer, value: str) -> dict:
    return await server.answer(kss.METHOD_SECRET_STORE, {"key": _TOKENS_KEY, "value": value})


async def _saved(tmp_path) -> dict:
    return await _server(tmp_path).answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY})


@pytest.mark.asyncio
async def test_a_resave_does_not_put_back_a_refresh_token_replaced_since(tmp_path, caplog):
    """A and B read R1, A refreshes to R2, then B re-saves R1 before its own refresh."""
    caplog.set_level(logging.INFO, logger=kss.logger.name)
    await _store_sign_in(_server(tmp_path), _sign_in("R1"))
    a, b = _server(tmp_path), _server(tmp_path)
    for engine in (a, b):
        await engine.answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY})
    await _store_sign_in(a, _sign_in("R2"))

    assert await _store_sign_in(b, _sign_in("R1", saved_at=1)) == {}
    assert await _saved(tmp_path) == {"value": _sign_in("R2")}
    skipped = (
        f"MCP sign-in for server {_SERVER_ID}: sign-in not saved again: same tokens as this"
        " engine last read or saved"
    )
    assert _sign_in_lines(caplog).count(skipped) == 1


@pytest.mark.asyncio
async def test_two_refreshes_from_one_refresh_token_both_land(tmp_path):
    """Each carries newly issued tokens, so the last one is the saved sign-in."""
    await _store_sign_in(_server(tmp_path), _sign_in("R1"))
    a, b = _server(tmp_path), _server(tmp_path)
    for engine in (a, b):
        await engine.answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY})
    await _store_sign_in(a, _sign_in("R2"))
    await _store_sign_in(b, _sign_in("R3"))
    assert await _saved(tmp_path) == {"value": _sign_in("R3")}


@pytest.mark.asyncio
async def test_one_engine_saves_each_refresh_and_not_its_resaves(tmp_path):
    server = _server(tmp_path)
    assert await server.answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY}) == {}
    await _store_sign_in(server, _sign_in("R1"))
    await _store_sign_in(server, _sign_in("R1", saved_at=1))
    assert await _saved(tmp_path) == {"value": _sign_in("R1")}
    # A refresh that keeps the refresh token still brings a new access token.
    await _store_sign_in(server, _sign_in("R1", access="at-2"))
    assert await _saved(tmp_path) == {"value": _sign_in("R1", access="at-2")}
    # The recorded revision is the last write's, so this engine's clear removes it.
    await server.answer(kss.METHOD_SECRET_DELETE, {"key": _TOKENS_KEY})
    assert await _saved(tmp_path) == {}


@pytest.mark.asyncio
async def test_a_process_that_read_nothing_cannot_delete_a_grant_stored_since(tmp_path):
    a, b = _server(tmp_path), _server(tmp_path)
    assert await a.answer(kss.METHOD_SECRET_GET, {"key": _CLIENT_KEY}) == {}
    await b.answer(kss.METHOD_SECRET_STORE, {"key": _CLIENT_KEY, "value": "reg"})
    await a.answer(kss.METHOD_SECRET_DELETE, {"key": _CLIENT_KEY})
    assert await _server(tmp_path).answer(kss.METHOD_SECRET_GET, {"key": _CLIENT_KEY}) == {
        "value": "reg"
    }


@pytest.mark.asyncio
async def test_a_key_this_process_never_touched_is_deleted(tmp_path):
    await _server(tmp_path).answer(kss.METHOD_SECRET_STORE, {"key": _CLIENT_KEY, "value": "reg"})
    await _server(tmp_path).answer(kss.METHOD_SECRET_DELETE, {"key": _CLIENT_KEY})
    assert await _server(tmp_path).answer(kss.METHOD_SECRET_GET, {"key": _CLIENT_KEY}) == {}


@pytest.mark.asyncio
async def test_a_repeat_delete_cannot_erase_a_grant_stored_since(tmp_path):
    a, b = _server(tmp_path), _server(tmp_path)
    await a.answer(kss.METHOD_SECRET_STORE, {"key": _TOKENS_KEY, "value": "v1"})
    await b.answer(kss.METHOD_SECRET_STORE, {"key": _TOKENS_KEY, "value": "v2"})
    await a.answer(kss.METHOD_SECRET_DELETE, {"key": _TOKENS_KEY})
    await a.answer(kss.METHOD_SECRET_DELETE, {"key": _TOKENS_KEY})
    assert await _server(tmp_path).answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY}) == {
        "value": "v2"
    }


@pytest.mark.asyncio
async def test_an_overlapping_get_cannot_record_an_older_revision_than_a_store(tmp_path):
    """A get and a store on one key, answered in parallel tasks, stay ordered."""
    server = _server(tmp_path)
    await server.answer(kss.METHOD_SECRET_STORE, {"key": _TOKENS_KEY, "value": "v1"})
    await asyncio.gather(
        server.answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY}),
        server.answer(kss.METHOD_SECRET_STORE, {"key": _TOKENS_KEY, "value": "v2"}),
    )
    # Whatever order the two ran in, the recorded revision is the stored entry's,
    # so this process's own clear removes it.
    await server.answer(kss.METHOD_SECRET_DELETE, {"key": _TOKENS_KEY})
    assert await _server(tmp_path).answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY}) == {}


class _Writes(kss.McpGrantStore):
    """The grant store, recording the names each vault write stores."""

    def __init__(self, data_home) -> None:
        super().__init__(data_home)
        self.written: list[set[str]] = []

    async def store(self, key: str, value: str) -> str:
        self.written.append({key})
        return await super().store(key, value)

    async def store_together(self, values, again=None):
        self.written.append(set(values))
        return await super().store_together(values, again)


@pytest.mark.asyncio
async def test_a_kept_apart_sign_in_reaches_the_vault_only_with_its_tokens(tmp_path):
    """A fresh sign-in beside a saved one leaves it in place until the new one completes."""
    vault = kss.McpGrantStore(tmp_path)
    await vault.store(_TOKENS_KEY, _sign_in("R1"))
    await vault.store(_CLIENT_KEY, "reg-1")
    saved = {key: vault.get(key) for key in (_TOKENS_KEY, _CLIENT_KEY)}
    writes = _Writes(tmp_path)
    server = kss.SecretStorageServer(writes)
    server.keep_apart((_TOKENS_KEY, _PATH_TOKENS_KEY, _CLIENT_KEY, _PATH_CLIENT_KEY))

    # The engine reads no saved sign-in, and its reset clears none of the vault's.
    assert await server.answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY}) == {}
    assert await server.answer(kss.METHOD_SECRET_GET, {"key": _CLIENT_KEY}) == {}
    for key in (_TOKENS_KEY, _PATH_TOKENS_KEY, _CLIENT_KEY, _PATH_CLIENT_KEY):
        assert await server.answer(kss.METHOD_SECRET_DELETE, {"key": key}) == {}
    assert (
        await server.answer(kss.METHOD_SECRET_STORE, {"key": _CLIENT_KEY, "value": "reg-2"}) == {}
    )
    assert await server.answer(kss.METHOD_SECRET_GET, {"key": _CLIENT_KEY}) == {"value": "reg-2"}
    assert {key: vault.get(key) for key in saved} == saved
    assert writes.written == []

    # The tokens store is the completed sign-in: it and the held registration go
    # in one vault write.
    assert await _store_sign_in(server, _sign_in("R2")) == {}
    assert writes.written == [{_CLIENT_KEY, _TOKENS_KEY}]
    assert (vault.get(_TOKENS_KEY) or ("",))[0] == _sign_in("R2")
    assert (vault.get(_CLIENT_KEY) or ("",))[0] == "reg-2"
    assert vault.get(_PATH_TOKENS_KEY) is None and vault.get(_PATH_CLIENT_KEY) is None

    # From then on the names are served from the vault, as for any process.
    await vault.store(_CLIENT_KEY, "reg-3")
    assert await server.answer(kss.METHOD_SECRET_GET, {"key": _CLIENT_KEY}) == {"value": "reg-3"}
    assert await server.answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY}) == {
        "value": _sign_in("R2")
    }


@pytest.mark.asyncio
async def test_a_process_writing_over_seen_only_never_replaces_another_writers_entry(tmp_path):
    """The engine kept for its refresh beside a second sign-in writes only over what it read."""
    vault = kss.McpGrantStore(tmp_path)
    await vault.store(_TOKENS_KEY, _sign_in("R1"))
    await vault.store(_CLIENT_KEY, "reg-1")
    server = _server(tmp_path)
    assert await server.answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY}) == {
        "value": _sign_in("R1")
    }
    server.write_over_seen_only()

    # Its refresh of the entry it read lands.
    assert await _store_sign_in(server, _sign_in("R2")) == {}
    assert (vault.get(_TOKENS_KEY) or ("",))[0] == _sign_in("R2")

    # Once another writer replaced it, its store is answered but not written.
    await vault.store(_TOKENS_KEY, _sign_in("R3"))
    assert await _store_sign_in(server, _sign_in("R4")) == {}
    assert (vault.get(_TOKENS_KEY) or ("",))[0] == _sign_in("R3")

    # A key it never read is not cleared.
    assert await server.answer(kss.METHOD_SECRET_DELETE, {"key": _CLIENT_KEY}) == {}
    assert (vault.get(_CLIENT_KEY) or ("",))[0] == "reg-1"


class _HeldWrite(kss.McpGrantStore):
    """The grant store, holding its writes until released; records each read."""

    def __init__(self, data_home) -> None:
        super().__init__(data_home)
        self.writing = asyncio.Event()
        self.release = asyncio.Event()
        self.written = False
        #: For each vault read, whether the held write had landed by then.
        self.reads_after_write: list[bool] = []

    def get(self, key: str) -> tuple[str, str] | None:
        self.reads_after_write.append(self.written)
        return super().get(key)

    def saved_client(self, names):
        self.reads_after_write.append(self.written)
        return super().saved_client(names)

    async def store_together(self, values, again=None):
        self.writing.set()
        await self.release.wait()
        revisions = await super().store_together(values, again)
        self.written = True
        return revisions


@pytest.mark.asyncio
async def test_a_held_registration_read_during_the_sign_in_write_is_the_new_one(tmp_path):
    await kss.McpGrantStore(tmp_path).store(_CLIENT_KEY, "reg-1")
    writes = _HeldWrite(tmp_path)
    server = kss.SecretStorageServer(writes)
    server.keep_apart((_TOKENS_KEY, _CLIENT_KEY))
    await server.answer(kss.METHOD_SECRET_STORE, {"key": _CLIENT_KEY, "value": "reg-2"})

    signed_in = asyncio.create_task(_store_sign_in(server, _sign_in("R2")))
    await async_wait_until(writes.writing.is_set)
    # While the write runs, a read never reaches the vault's old registration.
    assert await server.answer(kss.METHOD_SECRET_GET, {"key": _CLIENT_KEY}) == {"value": "reg-2"}
    # A registration stored meanwhile goes in the next write.
    await server.answer(kss.METHOD_SECRET_STORE, {"key": _CLIENT_KEY, "value": "reg-3"})
    assert writes.reads_after_write == []
    writes.release.set()

    await async_wait_until(signed_in.done)
    assert signed_in.result() == {}
    assert await server.answer(kss.METHOD_SECRET_GET, {"key": _CLIENT_KEY}) == {"value": "reg-3"}
    assert writes.reads_after_write == [True]
    assert (writes.get(_TOKENS_KEY) or ("",))[0] == _sign_in("R2")


class _FailingWrite(kss.McpGrantStore):
    """The grant store, whose one write fails."""

    async def store_together(self, values, again=None):
        raise OSError("disk full")


@pytest.mark.asyncio
async def test_a_kept_apart_sign_in_whose_write_fails_stays_apart(tmp_path):
    vault = kss.McpGrantStore(tmp_path)
    await vault.store(_TOKENS_KEY, _sign_in("R1"))
    await vault.store(_CLIENT_KEY, "reg-1")
    server = kss.SecretStorageServer(_FailingWrite(tmp_path))
    server.keep_apart((_TOKENS_KEY, _CLIENT_KEY))
    await server.answer(kss.METHOD_SECRET_STORE, {"key": _CLIENT_KEY, "value": "reg-2"})

    with pytest.raises(kss.SecretStorageRefused):
        await _store_sign_in(server, _sign_in("R2"))

    # Nothing reached the vault, and the process still reads its own sign-in, never
    # the new tokens beside the vault's old registration.
    assert (vault.get(_TOKENS_KEY) or ("",))[0] == _sign_in("R1")
    assert (vault.get(_CLIENT_KEY) or ("",))[0] == "reg-1"
    assert await server.answer(kss.METHOD_SECRET_GET, {"key": _CLIENT_KEY}) == {"value": "reg-2"}
    assert await server.answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY}) == {
        "value": _sign_in("R2")
    }


@pytest.mark.asyncio
async def test_two_servers_kept_apart_on_one_engine_complete_independently(tmp_path):
    """A chat engine serves many servers: one sign-in writes and releases only its own."""
    other_tokens, other_client = f"kiro.mcp.{'ef' * 32}.tokens", f"kiro.mcp.{'ef' * 32}.client"
    vault = kss.McpGrantStore(tmp_path)
    for key, value in ((_TOKENS_KEY, _sign_in("R1")), (other_tokens, _sign_in("O1"))):
        await vault.store(key, value)
    writes = _Writes(tmp_path)
    server = kss.SecretStorageServer(writes)
    server.keep_apart((_TOKENS_KEY, _CLIENT_KEY))
    server.keep_apart((other_tokens, other_client))
    for key in (_TOKENS_KEY, _CLIENT_KEY, other_tokens, other_client):
        await server.answer(kss.METHOD_SECRET_DELETE, {"key": key})
    await server.answer(kss.METHOD_SECRET_STORE, {"key": _CLIENT_KEY, "value": "reg-2"})
    await server.answer(kss.METHOD_SECRET_STORE, {"key": other_client, "value": "other-reg-2"})

    assert await _store_sign_in(server, _sign_in("R2")) == {}

    assert writes.written == [{_CLIENT_KEY, _TOKENS_KEY}]
    assert (vault.get(_TOKENS_KEY) or ("",))[0] == _sign_in("R2")
    # The other server's half-done sign-in stays in memory, its saved one untouched.
    assert (vault.get(other_tokens) or ("",))[0] == _sign_in("O1")
    assert vault.get(other_client) is None
    assert await server.answer(kss.METHOD_SECRET_GET, {"key": other_tokens}) == {}
    assert await server.answer(kss.METHOD_SECRET_GET, {"key": other_client}) == {
        "value": "other-reg-2"
    }


async def _get(server: kss.SecretStorageServer, key: str) -> dict:
    return await server.answer(kss.METHOD_SECRET_GET, {"key": key})


async def _held_sign_in(tmp_path) -> tuple[kss.McpGrantStore, kss.SecretStorageServer, int]:
    """A saved sign-in, and an engine whose reset cleared it under a hold and re-registered."""
    vault = kss.McpGrantStore(tmp_path)
    await vault.store(_TOKENS_KEY, _sign_in("R1"))
    await vault.store(_CLIENT_KEY, "reg-1")
    server = kss.SecretStorageServer(vault)
    token = server.keep_apart((_TOKENS_KEY, _CLIENT_KEY))
    for key in (_TOKENS_KEY, _CLIENT_KEY):
        await server.answer(kss.METHOD_SECRET_DELETE, {"key": key})
    await server.answer(kss.METHOD_SECRET_STORE, {"key": _CLIENT_KEY, "value": "reg-2"})
    return vault, server, token


@pytest.mark.asyncio
async def test_a_released_hold_drops_what_it_staged_and_reads_the_vault_again(tmp_path):
    """A sign-in that ended unfinished leaves this engine reading the saved one."""
    vault, server, token = await _held_sign_in(tmp_path)
    assert await _get(server, _CLIENT_KEY) == {"value": "reg-2"}

    server.release_apart(token)
    # Read from the vault, whoever wrote it since.
    await vault.store(_CLIENT_KEY, "reg-3")
    assert await _get(server, _CLIENT_KEY) == {"value": "reg-3"}
    assert await _get(server, _TOKENS_KEY) == {"value": _sign_in("R1")}


@pytest.mark.asyncio
async def test_an_older_hold_cannot_release_a_newer_one(tmp_path):
    _, server, older = await _held_sign_in(tmp_path)
    newer = server.keep_apart((_TOKENS_KEY, _CLIENT_KEY))

    server.release_apart(older)
    assert await _get(server, _TOKENS_KEY) == {}
    assert await _get(server, _CLIENT_KEY) == {"value": "reg-2"}
    server.release_apart(newer)
    assert await _get(server, _CLIENT_KEY) == {"value": "reg-1"}


@pytest.mark.asyncio
async def test_a_release_after_the_sign_in_was_saved_changes_nothing(tmp_path):
    """The hold ended with its write: a release at the attempt's ceiling has nothing left."""
    vault, server, token = await _held_sign_in(tmp_path)
    assert await _store_sign_in(server, _sign_in("R2")) == {}
    # The next sign-in on this engine keeps the names apart again.
    server.keep_apart((_TOKENS_KEY, _CLIENT_KEY))
    await server.answer(kss.METHOD_SECRET_DELETE, {"key": _TOKENS_KEY})

    server.release_apart(token)
    assert await _get(server, _TOKENS_KEY) == {}
    assert (vault.get(_TOKENS_KEY) or ("",))[0] == _sign_in("R2")
    assert (vault.get(_CLIENT_KEY) or ("",))[0] == "reg-2"


async def _taken_over_after_its_sign_in(
    data_home, order: str
) -> tuple[kss.SecretStorageServer, int]:
    """An earlier attempt's sign-in saved around a newer hold, then the newer attempt's reset.

    Set up like :func:`_held_sign_in`. In *order* ``takeover-during-the-write`` the
    newer :meth:`keep_apart` runs while the earlier tokens store is being written;
    in ``takeover-before-the-store`` it runs before that store arrives. Either way
    the newer reset's deletes come after the store: in the first its tokens delete
    waits on that key's lock, in the second the engine queues that reset.
    Returns the server and the newer hold's token.
    """
    names = (_TOKENS_KEY, _CLIENT_KEY)
    vault = kss.McpGrantStore(data_home)
    await vault.store(_TOKENS_KEY, _sign_in("R1"))
    await vault.store(_CLIENT_KEY, "reg-1")
    writes = _HeldWrite(data_home)
    server = kss.SecretStorageServer(writes)
    server.keep_apart(names)
    for key in names:
        await server.answer(kss.METHOD_SECRET_DELETE, {"key": key})
    await server.answer(kss.METHOD_SECRET_STORE, {"key": _CLIENT_KEY, "value": "reg-2"})

    if order == "takeover-during-the-write":
        signed_in = asyncio.create_task(_store_sign_in(server, _sign_in("R2")))
        await async_wait_until(writes.writing.is_set)
        newer = server.keep_apart(names)
        writes.release.set()
        await async_wait_until(signed_in.done)
        assert signed_in.result() == {}
    else:
        newer = server.keep_apart(names)
        writes.release.set()
        assert await _store_sign_in(server, _sign_in("R2")) == {}
    for key in names:
        await server.answer(kss.METHOD_SECRET_DELETE, {"key": key})
    return server, newer


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["takeover-during-the-write", "takeover-before-the-store"])
async def test_an_earlier_sign_in_landing_after_a_takeover_leaves_the_newer_hold_on(
    tmp_path, order
):
    """The earlier sign-in is saved, and the newer attempt's reset clears only memory."""
    server, newer = await _taken_over_after_its_sign_in(tmp_path / "abandoned", order)
    vault = kss.McpGrantStore(tmp_path / "abandoned")
    assert (vault.get(_TOKENS_KEY) or ("",))[0] == _sign_in("R2")
    assert (vault.get(_CLIENT_KEY) or ("",))[0] == "reg-2"
    assert await _get(server, _TOKENS_KEY) == {}
    # The newer attempt is abandoned: its release reads the earlier sign-in.
    server.release_apart(newer)
    assert await _get(server, _TOKENS_KEY) == {"value": _sign_in("R2")}

    # The newer attempt completes instead: its own sign-in ends its hold.
    server, _ = await _taken_over_after_its_sign_in(tmp_path / "completed", order)
    assert await _store_sign_in(server, _sign_in("R3")) == {}
    assert not server.holds_apart((_TOKENS_KEY, _CLIENT_KEY))
    vault = kss.McpGrantStore(tmp_path / "completed")
    assert (vault.get(_TOKENS_KEY) or ("",))[0] == _sign_in("R3")


@pytest.mark.asyncio
async def test_a_takeover_released_during_the_earlier_write_leaves_the_server_to_that_write(
    tmp_path,
):
    """The newer attempt ended first, so the earlier write ends what is left of the hold."""
    names = (_TOKENS_KEY, _CLIENT_KEY)
    await kss.McpGrantStore(tmp_path).store(_CLIENT_KEY, "reg-1")
    writes = _HeldWrite(tmp_path)
    server = kss.SecretStorageServer(writes)
    server.keep_apart(names)
    await server.answer(kss.METHOD_SECRET_STORE, {"key": _CLIENT_KEY, "value": "reg-2"})
    signed_in = asyncio.create_task(_store_sign_in(server, _sign_in("R2")))
    await async_wait_until(writes.writing.is_set)
    newer = server.keep_apart(names)

    server.release_apart(newer)
    assert server.holds_apart(names)
    writes.release.set()
    await async_wait_until(signed_in.done)

    assert signed_in.result() == {}
    assert not server.holds_apart(names)
    assert await _get(server, _TOKENS_KEY) == {"value": _sign_in("R2")}
    assert await _get(server, _CLIENT_KEY) == {"value": "reg-2"}


@pytest.mark.asyncio
async def test_a_release_during_the_sign_in_write_leaves_that_server_to_the_write(tmp_path):
    await kss.McpGrantStore(tmp_path).store(_CLIENT_KEY, "reg-1")
    writes = _HeldWrite(tmp_path)
    server = kss.SecretStorageServer(writes)
    token = server.keep_apart((_TOKENS_KEY, _CLIENT_KEY))
    await server.answer(kss.METHOD_SECRET_STORE, {"key": _CLIENT_KEY, "value": "reg-2"})
    signed_in = asyncio.create_task(_store_sign_in(server, _sign_in("R2")))
    await async_wait_until(writes.writing.is_set)

    server.release_apart(token)
    # The new tokens are on their way: the vault's old registration is not read.
    assert await _get(server, _CLIENT_KEY) == {"value": "reg-2"}
    writes.release.set()

    await async_wait_until(signed_in.done)
    assert signed_in.result() == {}
    assert (writes.get(_TOKENS_KEY) or ("",))[0] == _sign_in("R2")
    assert (writes.get(_CLIENT_KEY) or ("",))[0] == "reg-2"


@pytest.mark.asyncio
async def test_a_release_after_the_sign_in_write_failed_keeps_that_sign_in(tmp_path):
    """The engine signed in and could not save it: the release keeps its own sign-in."""
    vault = kss.McpGrantStore(tmp_path)
    await vault.store(_TOKENS_KEY, _sign_in("R1"))
    await vault.store(_CLIENT_KEY, "reg-1")
    server = kss.SecretStorageServer(_FailingWrite(tmp_path))
    token = server.keep_apart((_TOKENS_KEY, _CLIENT_KEY))
    assert server.holds_apart((_TOKENS_KEY,))
    await server.answer(kss.METHOD_SECRET_STORE, {"key": _CLIENT_KEY, "value": "reg-2"})
    with pytest.raises(kss.SecretStorageRefused):
        await _store_sign_in(server, _sign_in("R2"))

    server.release_apart(token)
    assert await _get(server, _TOKENS_KEY) == {"value": _sign_in("R2")}
    assert await _get(server, _CLIENT_KEY) == {"value": "reg-2"}
    assert server.holds_apart((_TOKENS_KEY, _CLIENT_KEY))


@pytest.mark.asyncio
async def test_a_process_writing_over_seen_only_reads_no_entry_another_process_wrote(tmp_path):
    """The kept engine reading the new sign-in could refresh or clear it."""
    vault = kss.McpGrantStore(tmp_path)
    await vault.store(_TOKENS_KEY, _sign_in("R1"))
    server = _server(tmp_path)
    await server.answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY})
    server.write_over_seen_only()
    await vault.store(_TOKENS_KEY, _sign_in("R2"))

    assert await server.answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY}) == {}
    # Its refused refresh then clears nothing, and its re-save lands nowhere.
    assert await server.answer(kss.METHOD_SECRET_DELETE, {"key": _TOKENS_KEY}) == {}
    assert await _store_sign_in(server, _sign_in("R3")) == {}
    assert (vault.get(_TOKENS_KEY) or ("",))[0] == _sign_in("R2")


@pytest.mark.parametrize("method", [[], {}, {"m": 1}, None, 7, ["_kiro/secret/get"]])
def test_a_non_string_method_is_never_a_secret_method(method):
    assert kss.is_secret_method(method) is False


def test_the_three_secret_methods_are_recognised():
    assert all(kss.is_secret_method(m) for m in kss.SECRET_METHODS)
    assert not kss.is_secret_method("_kiro/secret/list")


# ── where the grant lives ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_grant_vault_is_not_the_secrets_vault_and_holds_no_plaintext(tmp_path):
    from kiro_crew.secrets import SecretVault

    await _server(tmp_path).answer(
        kss.METHOD_SECRET_STORE, {"key": _TOKENS_KEY, "value": _TOKEN_VALUE}
    )
    store = tmp_path / "kas" / "mcp-grants" / ".vault" / "secrets.enc"
    assert store.is_file()
    raw = store.read_text(encoding="utf-8")
    assert "SECRET" not in raw and "access_token" not in raw
    # Neither the user Secrets vault (Settings -> Secrets, cron grants) nor the
    # Kiro sign-in vault lists or holds it.
    assert SecretVault(tmp_path).list_names() == []
    assert SecretVault(tmp_path / "kas").list_names() == []
    assert not (tmp_path / ".vault").exists()
    assert not (tmp_path / "kas" / ".vault").exists()


@pytest.mark.asyncio
async def test_get_with_revision_names_the_entry_delete_if_revision_matches(tmp_path):
    from kiro_crew.secrets import SecretVault

    vault = SecretVault(tmp_path)
    assert vault.get_with_revision("n") is None
    written = await vault.set_with_revision("n", "v")
    value, revision = vault.get_with_revision("n")
    assert (value.reveal(), revision) == ("v", written)
    await vault.set("n", "v")  # same value, new ciphertext: a new revision
    assert await vault.delete_if_revision("n", revision) is False
    assert vault.get("n").reveal() == "v"


def test_the_grant_vault_is_on_the_agent_floor():
    from kiro_crew.security.paths import is_sensitive_path

    root = data_home() / "kas" / "mcp-grants" / ".vault"
    assert is_sensitive_path(str(root / "secrets.enc"))
    assert is_sensitive_path(str(root / ".vault_key"))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlink")
@pytest.mark.asyncio
async def test_a_linked_grant_directory_is_refused(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "kas").mkdir()
    (tmp_path / "kas" / "mcp-grants").symlink_to(elsewhere)
    with pytest.raises(kss.SecretStorageRefused):
        await _server(tmp_path).answer(
            kss.METHOD_SECRET_STORE, {"key": _TOKENS_KEY, "value": _TOKEN_VALUE}
        )
    assert list(elsewhere.iterdir()) == []


@pytest.mark.asyncio
async def test_a_vault_failure_is_a_value_free_refusal(tmp_path, monkeypatch, caplog):
    store = kss.McpGrantStore(tmp_path)

    def boom(name, value):
        raise ValueError(f"cannot write {tmp_path} {value}")

    monkeypatch.setattr(store._vault, "_encrypt_entry", boom)
    caplog.set_level(logging.DEBUG)
    with pytest.raises(kss.SecretStorageRefused) as exc:
        await kss.SecretStorageServer(store).answer(
            kss.METHOD_SECRET_STORE, {"key": _TOKENS_KEY, "value": _TOKEN_VALUE}
        )
    assert str(exc.value) == "MCP grant store error"
    assert "SECRET" not in caplog.text and str(tmp_path) not in caplog.text


# ── the opt-in key and the handshake ──────────────────────────────────────────


def _config_home(tmp_path, monkeypatch):
    from kiro_crew.config import loader as L

    monkeypatch.setattr(L, "config_dir", lambda: tmp_path)
    return tmp_path


def test_the_key_is_on_by_default_and_read_from_config(tmp_path, monkeypatch):
    from kiro_crew.config.loader import KiroCrewConfig

    home = _config_home(tmp_path, monkeypatch)
    assert KiroCrewConfig.load().agent.kas_persist_mcp_sign_in is True
    assert kss.persistence_enabled() is True
    (home / "config.json").write_text(json.dumps({"agent": {"default_agent": ""}}))
    assert kss.persistence_enabled() is True
    (home / "config.json").write_text(json.dumps({"agent": {"kas_persist_mcp_sign_in": True}}))
    assert kss.persistence_enabled() is True


@pytest.mark.parametrize("stored", ["true", "false", 1, 0, None, [], {}])
def test_only_a_real_true_keeps_sign_ins(tmp_path, monkeypatch, stored):
    """A stored value that is not a JSON boolean never turns storage on.

    ``_safe_bool`` would fold each of these into the true default, so a hand-edited
    ``"false"`` would start storing tokens against what the owner wrote.
    """
    from kiro_crew.config.loader import KiroCrewConfig

    home = _config_home(tmp_path, monkeypatch)
    (home / "config.json").write_text(json.dumps({"agent": {"kas_persist_mcp_sign_in": stored}}))
    assert KiroCrewConfig.load().agent.kas_persist_mcp_sign_in is False
    assert kss.persistence_enabled() is False


def test_a_false_set_after_the_default_change_turns_it_off(tmp_path, monkeypatch):
    """The opt-out holds once the one-shot adoption of the old default has run."""
    home = _config_home(tmp_path, monkeypatch)
    stored_false = json.dumps({"agent": {"kas_persist_mcp_sign_in": False}})
    (home / "config.json").write_text(stored_false)
    assert kss.persistence_enabled() is True  # the materialized old default, adopted
    (home / "config.json").write_text(stored_false)
    assert kss.persistence_enabled() is False
    assert kss.persistence_enabled() is False


@pytest.mark.asyncio
async def test_the_settings_switch_saves_an_off_the_next_load_keeps(tmp_path, monkeypatch):
    """Settings > Connections PATCHes the key. An off saved there, before the one-shot
    adoption of the old default ever ran, is still the owner's choice."""
    from unittest.mock import MagicMock

    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import api_kirocrew_config_patch

    home = _config_home(tmp_path, monkeypatch)
    (home / "config.json").write_text("{}")

    @web.middleware
    async def _owner(request, handler):
        request["user"] = "local-app"
        request["app"] = ""
        return await handler(request)

    app = web.Application(middlewares=[_owner])
    app["state"] = MagicMock(owner_id="")
    app.router.add_patch("/api/config/kirocrew", api_kirocrew_config_patch)
    async with TestClient(TestServer(app)) as client:
        response = await client.patch(
            "/api/config/kirocrew", json={"path": "agent.kas_persist_mcp_sign_in", "value": False}
        )
        assert response.status == 200, await response.text()

    assert (
        json.loads((home / "config.json").read_text())["agent"]["kas_persist_mcp_sign_in"] is False
    )
    assert kss.persistence_enabled() is False


@pytest.mark.parametrize("name", ["config.json", "config.local.json"])
def test_an_unreadable_config_file_keeps_sign_ins_in_memory(tmp_path, monkeypatch, name):
    """A file the loader cannot parse builds the true default; that must not store tokens."""
    home = _config_home(tmp_path, monkeypatch)
    if name == "config.local.json":
        (home / "config.json").write_text(json.dumps({"agent": {"default_agent": ""}}))
    (home / name).write_text('{"agent": {"kas_persist_mcp_sign_in": false')
    assert kss.persistence_enabled() is False


def test_a_config_load_that_raises_keeps_sign_ins_in_memory(monkeypatch):
    from kiro_crew.config.loader import KiroCrewConfig

    def _boom(*_a, **_k):
        raise OSError("disk gone")

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(_boom))
    assert kss.persistence_enabled() is False


@pytest.mark.parametrize(
    ("name", "overlay"),
    [
        ("config.local.json", {"agent": None}),
        ("config.local.json", {"agent": ["kas_persist_mcp_sign_in", False]}),
        ("config.json", {"agent": 5}),
    ],
)
def test_a_non_object_agent_section_keeps_sign_ins_in_memory(tmp_path, monkeypatch, name, overlay):
    """A non-object ``agent`` section is degraded, never read as unconfigured.

    Repaired to absent, an overlay replacing the base file's ``agent`` with
    ``null`` would drop a stored ``false`` and read as on. Preserved, the loader
    records the section as degraded and the read keeps sign-ins in memory.
    """
    home = _config_home(tmp_path, monkeypatch)
    base = {"agent": {"kas_persist_mcp_sign_in": False}} if name != "config.json" else overlay
    (home / "config.json").write_text(json.dumps(base))
    if name == "config.local.json":
        (home / name).write_text(json.dumps(overlay))
    assert kss.persistence_enabled() is False


@pytest.mark.asyncio
async def test_a_kas_handshake_with_no_config_declares_secret_storage(tmp_path, monkeypatch):
    """The default reaches the wire: a KAS spawn on an unconfigured home keeps sign-ins."""
    _config_home(tmp_path, monkeypatch)
    runtime = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
    runtime._tool_search = None
    caps = await runtime_spawn_launch._handshake_client_capabilities(runtime)
    assert caps["_meta"]["kiro"]["secretStorage"] is True
    assert runtime._mcp_secret_server is not None


def test_the_shipped_declaration_never_carries_secret_storage():
    assert "secretStorage" not in KAS_CLIENT_CAPABILITIES["_meta"]["kiro"]
    before = json.dumps(KAS_CLIENT_CAPABILITIES, sort_keys=True)
    out = kss.with_secret_storage(KAS_CLIENT_CAPABILITIES)
    assert out["_meta"]["kiro"]["secretStorage"] is True
    assert out["_meta"]["kiro"]["openExternalUrl"] is True
    assert json.dumps(KAS_CLIENT_CAPABILITIES, sort_keys=True) == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("backend", "enabled", "declared"),
    [
        (ACP_BACKEND_KAS, False, False),
        (ACP_BACKEND_KAS, True, True),
        (ACP_BACKEND_KIRO, True, False),
    ],
)
async def test_the_handshake_declares_only_when_asked_on_a_sign_in_host(
    monkeypatch, backend, enabled, declared
):
    monkeypatch.setattr(kss, "persistence_enabled", lambda: enabled)
    runtime = AcpRuntime(acp_backend=backend)
    runtime._tool_search = None
    caps = await runtime_spawn_launch._handshake_client_capabilities(runtime)
    meta = caps.get("_meta", {}).get("kiro", {})
    assert ("secretStorage" in meta) is declared
    assert (runtime._mcp_secret_server is not None) is declared
    assert "secretStorage" not in KAS_CLIENT_CAPABILITIES["_meta"]["kiro"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fabric_on", [False, True])
async def test_the_handshake_serves_an_owner_prefixed_key_with_the_fabric_on_or_off(
    tmp_path, monkeypatch, fabric_on
):
    """The spawn declares secret storage on either path, and the server it holds
    stores an owner-prefixed key under the unprefixed name."""
    _config_home(tmp_path, monkeypatch)
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1" if fabric_on else "0")
    runtime = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
    runtime._tool_search = None
    caps = await runtime_spawn_launch._handshake_client_capabilities(runtime)
    assert caps["_meta"]["kiro"]["secretStorage"] is True
    server = runtime._mcp_secret_server
    assert server is not None
    owned = _OWNER + _TOKENS_KEY
    await server.answer(kss.METHOD_SECRET_STORE, {"key": owned, "value": _TOKEN_VALUE})
    again = await kss.SecretStorageServer().answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY})
    assert again == {"value": _TOKEN_VALUE}


@pytest.mark.asyncio
async def test_a_handshake_with_the_key_off_drops_an_earlier_server(monkeypatch):
    runtime = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
    runtime._tool_search = None
    monkeypatch.setattr(kss, "persistence_enabled", lambda: True)
    await runtime_spawn_launch._handshake_client_capabilities(runtime)
    assert runtime._mcp_secret_server is not None
    monkeypatch.setattr(kss, "persistence_enabled", lambda: False)
    await runtime_spawn_launch._handshake_client_capabilities(runtime)
    assert runtime._mcp_secret_server is None


@pytest.mark.asyncio
async def test_the_default_vault_declaration_adds_no_info_line_per_start(monkeypatch, caplog):
    """On by default, so the declaration is the same answer on every start: DEBUG only."""
    monkeypatch.setattr(kss, "persistence_enabled", lambda: True)
    runtime = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
    runtime._tool_search = None
    caplog.set_level(logging.DEBUG, logger=runtime_spawn_launch.logger.name)
    await runtime_spawn_launch._handshake_client_capabilities(runtime)
    lines = [
        r
        for r in caplog.records
        if r.name == runtime_spawn_launch.logger.name
        and "sign-ins are kept in Crew's grant vault" in r.getMessage()
    ]
    assert [r.levelno for r in lines] == [logging.DEBUG]


# ── end to end through a KAS-shaped stub ──────────────────────────────────────

#: After session/new the stub stores a token grant (unless told to only read),
#: then reads it back, and records what the client answered each time.
_STUB_AGENT = """
import json, os, sys

CAPTURE = os.environ["KIROCREW_TEST_SECRET_CAPTURE"]
MODE = os.environ["KIROCREW_TEST_SECRET_MODE"]
KEY = %(key)r
VALUE = %(value)r
seen = {}

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if method == "initialize":
        seen["clientMeta"] = params.get("clientCapabilities", {}).get("_meta")
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": params.get("protocolVersion"),
            "agentCapabilities": {"loadSession": True}}})
    elif method == "session/new":
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "sessionId": "kas-stub-session", "modes": {"currentModeId": "default"}}})
        # Frames whose method is not a string: the reader must survive them
        # for the secret calls below to be answered at all.
        send({"jsonrpc": "2.0", "method": []})
        send({"jsonrpc": "2.0", "id": 899, "method": {"m": 1}})
        if MODE == "write":
            send({"jsonrpc": "2.0", "id": 901, "method": "_kiro/secret/store",
                  "params": {"key": KEY, "value": VALUE}})
        else:
            send({"jsonrpc": "2.0", "id": 902, "method": "_kiro/secret/get",
                  "params": {"key": KEY}})
    elif mid == 901 and method is None:
        seen["store"] = {k: msg[k] for k in ("result", "error") if k in msg}
        send({"jsonrpc": "2.0", "id": 902, "method": "_kiro/secret/get",
              "params": {"key": KEY}})
    elif mid == 902 and method is None:
        seen["get"] = {k: msg[k] for k in ("result", "error") if k in msg}
        seen["done"] = True
    elif mid is not None and method is not None:
        send({"jsonrpc": "2.0", "id": mid, "result": {}})
    # Published whole: the test polls this file, so it must never see a
    # truncated one.
    with open(CAPTURE + ".tmp", "w") as fh:
        json.dump(seen, fh)
    os.replace(CAPTURE + ".tmp", CAPTURE)
""" % {"key": _TOKENS_KEY, "value": _TOKEN_VALUE}

_STUB_AGENT_SPEC = {
    "name": "kirocrew",
    "description": "secret storage stub",
    "prompt": "You are a test agent.",
    "tools": [],
    "allowedTools": [],
}


@pytest.fixture
def kas_secret_stub(tmp_path, monkeypatch):
    script = tmp_path / "kas_stub.py"
    script.write_text(_STUB_AGENT)
    launcher = tmp_path / "kas-engine-stub"
    launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
    launcher.chmod(0o755)

    run_stub_as_kas_engine(monkeypatch, launcher, tmp_path / "kas-engine")
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro-home"))
    capture = tmp_path / "capture.json"
    monkeypatch.setenv("KIROCREW_TEST_SECRET_CAPTURE", str(capture))
    from kiro_crew.agent import kiro_agents_dir_path

    for agents_dir in {kiro_agents_dir(), kiro_agents_dir_path()}:
        agents_dir.mkdir(parents=True, exist_ok=True)
        (agents_dir / f"{_STUB_AGENT_SPEC['name']}.json").write_text(
            json.dumps(_STUB_AGENT_SPEC), encoding="utf-8"
        )
    return capture


async def _run_stub(tmp_path, capture, monkeypatch, mode: str) -> dict:
    monkeypatch.setenv("KIROCREW_TEST_SECRET_MODE", mode)
    if capture.exists():
        capture.unlink()
    runtime = AcpRuntime(work_dir=tmp_path / "ws", sandbox_mode="off", acp_backend=ACP_BACKEND_KAS)
    runtime.recording_allowed = True
    try:
        await runtime.spawn()
        await runtime.create_session(cwd=tmp_path / "ws")
        await async_wait_until(
            lambda: capture.exists() and json.loads(capture.read_text()).get("done"),
            off_loop=True,
            describe=lambda: capture.read_text() if capture.exists() else "no capture yet",
        )
        return json.loads(capture.read_text())
    finally:
        await runtime.kill()


@pytest.mark.skipif(sys.platform == "win32", reason="the stub launcher is a POSIX shell script")
@pytest.mark.asyncio
async def test_a_new_kas_process_reuses_the_stored_grant(
    kas_secret_stub, tmp_path, monkeypatch, caplog
):
    monkeypatch.setattr(kss, "persistence_enabled", lambda: True)
    recorded: list[dict] = []

    async def record(backend, frame, wire_bytes=0):
        recorded.append(frame)

    monkeypatch.setattr("kiro_crew.acp.runtime.record_frame", record)
    caplog.set_level(logging.DEBUG)

    first = await _run_stub(tmp_path, kas_secret_stub, monkeypatch, "write")
    assert first["clientMeta"]["kiro"]["secretStorage"] is True
    assert first["store"] == {"result": {}}
    assert first["get"] == {"result": {"value": _TOKEN_VALUE}}

    second = await _run_stub(tmp_path, kas_secret_stub, monkeypatch, "read")
    assert second["get"] == {"result": {"value": _TOKEN_VALUE}}

    assert recorded, "the recorder saw no frames at all"
    assert not [f for f in recorded if kss.is_secret_method(f.get("method"))]
    assert "SECRET" not in caplog.text


@pytest.mark.skipif(sys.platform == "win32", reason="the stub launcher is a POSIX shell script")
@pytest.mark.asyncio
async def test_with_the_key_off_nothing_is_declared_or_stored(
    kas_secret_stub, tmp_path, monkeypatch
):
    monkeypatch.setattr(kss, "persistence_enabled", lambda: False)
    seen = await _run_stub(tmp_path, kas_secret_stub, monkeypatch, "write")
    assert "secretStorage" not in seen["clientMeta"]["kiro"]
    assert seen["store"]["error"]["code"] == -32601
    assert seen["get"]["error"]["code"] == -32601
    assert not (data_home() / "kas" / "mcp-grants").exists()


# ── what gateway.log says about a saved sign-in ───────────────────────────────

_SERVER_ID = _HASH[:12]


def _sign_in_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == kss.logger.name]


@pytest.mark.asyncio
async def test_the_log_says_whether_a_saved_sign_in_was_found_missing_or_stored(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger=kss.logger.name)
    first = _server(tmp_path)
    await first.answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY})
    await first.answer(kss.METHOD_SECRET_STORE, {"key": _TOKENS_KEY, "value": _TOKEN_VALUE})
    await _server(tmp_path).answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY})

    assert _sign_in_lines(caplog) == [
        f"MCP sign-in for server {_SERVER_ID}: no saved sign-in, the server will ask to sign in",
        f"MCP sign-in for server {_SERVER_ID}: sign-in saved",
        f"MCP sign-in for server {_SERVER_ID}: saved sign-in found",
    ]
    assert "SECRET" not in caplog.text and _HASH not in caplog.text


@pytest.mark.asyncio
async def test_a_repeated_get_with_the_same_answer_logs_once(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger=kss.logger.name)
    server = _server(tmp_path)
    for _ in range(3):
        await server.answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY})
    assert len(_sign_in_lines(caplog)) == 1


@pytest.mark.asyncio
async def test_the_path_tokens_entry_is_logged_like_tokens(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger=kss.logger.name)
    server = _server(tmp_path)
    await server.answer(kss.METHOD_SECRET_GET, {"key": _PATH_TOKENS_KEY})
    await server.answer(kss.METHOD_SECRET_STORE, {"key": _PATH_TOKENS_KEY, "value": _TOKEN_VALUE})
    assert _sign_in_lines(caplog) == [
        f"MCP sign-in for server {_SERVER_ID}: no saved sign-in, the server will ask to sign in",
        f"MCP sign-in for server {_SERVER_ID}: sign-in saved",
    ]


@pytest.mark.asyncio
async def test_a_client_secret_is_logged_under_its_own_label_never_its_value(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger=kss.logger.name)
    secret = "cs-SECRET-77e1"
    first = _server(tmp_path)
    await first.answer(kss.METHOD_SECRET_GET, {"key": _CS_KEY_NAME})
    await first.answer(kss.METHOD_SECRET_STORE, {"key": _CS_KEY_NAME, "value": secret})
    await _server(tmp_path).answer(kss.METHOD_SECRET_GET, {"key": _CS_KEY_NAME})
    # The issuer key holds an issuer url, not a credential: not logged.
    await first.answer(
        kss.METHOD_SECRET_STORE, {"key": _ISSUER_KEY_NAME, "value": "https://SECRET"}
    )

    await first.answer(kss.METHOD_SECRET_DELETE, {"key": _CS_KEY_NAME})
    await first.answer(kss.METHOD_SECRET_DELETE, {"key": _CS_KEY_NAME})

    label = f"MCP client secret {_CS_HASH[:12]}"
    assert _sign_in_lines(caplog) == [
        f"{label}: none saved",
        f"{label}: saved",
        f"{label}: found",
        f"{label}: cleared: it was the entry this engine last read or saved",
        f"{label}: clear skipped: this engine holds no saved secret"
        " (read none, or already cleared)",
    ]
    assert "SECRET" not in caplog.text and _CS_HASH not in caplog.text
    assert "client-se" not in caplog.text


@pytest.mark.asyncio
async def test_only_the_tokens_entry_is_logged(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger=kss.logger.name)
    server = _server(tmp_path)
    for key in (_CLIENT_KEY, _PATH_CLIENT_KEY, _VERIFIER_KEY, _DISCOVERY_KEY):
        await server.answer(kss.METHOD_SECRET_GET, {"key": key})
        await server.answer(kss.METHOD_SECRET_STORE, {"key": key, "value": "v"})
        await server.answer(kss.METHOD_SECRET_DELETE, {"key": key})
    assert _sign_in_lines(caplog) == []


@pytest.mark.asyncio
async def test_a_clear_says_whether_it_removed_this_engines_copy_or_kept_the_entry(
    tmp_path, caplog
):
    """Two engines on one vault: each clear names the branch it took."""
    caplog.set_level(logging.INFO, logger=kss.logger.name)
    a, b = _server(tmp_path), _server(tmp_path)
    await a.answer(kss.METHOD_SECRET_STORE, {"key": _TOKENS_KEY, "value": "v1"})
    await b.answer(kss.METHOD_SECRET_STORE, {"key": _TOKENS_KEY, "value": "v2"})
    caplog.clear()

    await a.answer(kss.METHOD_SECRET_DELETE, {"key": _TOKENS_KEY})
    await b.answer(kss.METHOD_SECRET_DELETE, {"key": _TOKENS_KEY})
    await b.answer(kss.METHOD_SECRET_DELETE, {"key": _TOKENS_KEY})
    await a.answer(kss.METHOD_SECRET_STORE, {"key": _TOKENS_KEY, "value": "v3"})
    await _server(tmp_path).answer(kss.METHOD_SECRET_DELETE, {"key": _TOKENS_KEY})

    prefix = f"MCP sign-in for server {_SERVER_ID}: "
    assert _sign_in_lines(caplog) == [
        prefix
        + "clear skipped: the saved sign-in is no longer the one this engine last read or saved"
        " (replaced or already cleared)",
        prefix + "cleared: it was the entry this engine last read or saved",
        prefix
        + "clear skipped: this engine holds no saved sign-in (read none, or already cleared)",
        prefix + "sign-in saved",
        prefix + "cleared without a check: this engine never read or saved it",
    ]
    assert await _server(tmp_path).answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY}) == {}


@pytest.mark.asyncio
async def test_a_saved_sign_in_that_cannot_be_read_says_so(tmp_path, monkeypatch, caplog):
    store = kss.McpGrantStore(tmp_path)

    def boom(key):
        raise ValueError(f"cannot read {tmp_path}")

    monkeypatch.setattr(store, "get", boom)
    caplog.set_level(logging.INFO, logger=kss.logger.name)
    with pytest.raises(kss.SecretStorageRefused):
        await kss.SecretStorageServer(store).answer(kss.METHOD_SECRET_GET, {"key": _TOKENS_KEY})
    assert (
        f"MCP sign-in for server {_SERVER_ID}: saved sign-in not read (store error)"
        in _sign_in_lines(caplog)
    )
    assert str(tmp_path) not in caplog.text


def test_saving_silently_off_warns_once_per_run(tmp_path, monkeypatch, caplog):
    import threading

    from kiro_crew import mcp_grant_kas

    monkeypatch.setattr(mcp_grant_kas, "_OFF_WARNING_GIVEN", threading.Event())
    home = _config_home(tmp_path, monkeypatch)
    (home / "config.json").write_text('{"agent": {"kas_persist_mcp_sign_in": false')
    caplog.set_level(logging.WARNING, logger=mcp_grant_kas.logger.name)
    for _ in range(3):
        assert kss.persistence_enabled() is False
    warnings = [
        r
        for r in caplog.records
        if r.name == mcp_grant_kas.logger.name and r.levelno == logging.WARNING
    ]
    assert len(warnings) == 1
    assert "remote MCP servers will ask to sign in again" in warnings[0].getMessage()
