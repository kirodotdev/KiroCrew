"""``oauth.mode`` and ``oauth.issuer`` on the KAS projection, gated by the engine's version.

KAS's ``oauth.mode`` is a closed enum: ``browser``, ``enterprise`` and ``auto``
from 0.66.109, ``client-credentials`` (and ``oauth.issuer``) from 0.66.149. A value
an engine does not know fails the server's config there, and no engine announces
either, so Crew sends each only to an engine whose version it knows has it. On an
older or unknown engine the block goes out exactly as it did before these keys
were sent. No engine runs here.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from kas_agents_helpers import _spec

from kiro_crew.acp import kas_agents
from kiro_crew.acp import kas_engine_features as features
from kiro_crew.acp.kas_agents import to_client_custom_agent
from kiro_crew.agent_sdk.kas_engine import oauth_version_features
from kiro_crew.mcp_oauth_projection import (
    OAUTH_CLIENT_CREDENTIALS,
    OAUTH_MODES_ENTERPRISE,
    oauth_withheld,
    wire_modes,
)

_SECRET = "placeholder-client-secret-value"
_CLIENT_ID = "placeholder-client-id"
_ISSUER = "https://auth.example.com"

EMA = frozenset({OAUTH_MODES_ENTERPRISE})
BOTH = frozenset({OAUTH_MODES_ENTERPRISE, OAUTH_CLIENT_CREDENTIALS})
SECRET_TAKEN = frozenset({features.MCP_OAUTH_CLIENT_SECRET})


@pytest.fixture(autouse=True)
def _not_registry_governed(_floor_monkeypatch):
    _floor_monkeypatch.setattr(kas_agents, "_registry_governed", lambda: False)


def _entry(oauth: dict, flags: frozenset[str] = frozenset(), **kw) -> dict:
    spec = _spec(mcpServers={"remote": {"url": "https://mcp.example.com/mcp", "oauth": oauth}})
    return to_client_custom_agent("a", spec, "p", engine_features=flags, **kw)["mcpServers"][
        "remote"
    ]


class TestVersionFeatures:
    @pytest.mark.parametrize(
        ("version", "expected"),
        [
            ("0.66.108", frozenset()),
            ("0.66.109", EMA),
            ("0.66.148", EMA),
            ("0.66.149", BOTH),
            ("0.66.157", BOTH),
            ("0.66.157-node22", BOTH),
            ("0.67.0", BOTH),
        ],
    )
    def test_each_feature_starts_at_its_release(self, version, expected):
        assert features.version_features(version) == expected

    @pytest.mark.parametrize("version", ["", None, "unknown", "v-next"])
    def test_an_unknown_version_has_none(self, version):
        assert features.version_features(version) == frozenset()

    def test_the_bundle_version_wins_over_the_relay_reading(self):
        harness = SimpleNamespace(bundle_engine_version="0.66.149", relay_engine_version="0.66.100")
        assert features.harness_version_features(harness) == BOTH
        relay = SimpleNamespace(bundle_engine_version="", relay_engine_version="0.66.120")
        assert features.harness_version_features(relay) == EMA
        assert features.harness_version_features(SimpleNamespace()) == frozenset()

    def test_a_session_handle_is_read_like_discards_mcp_oauth(self):
        handle = SimpleNamespace(kas_bundle_engine_version="", kas_relay_engine_version="0.66.150")
        assert oauth_version_features(handle) == BOTH
        provider = SimpleNamespace(client=SimpleNamespace(kas_bundle_engine_version="0.66.110"))
        assert oauth_version_features(provider) == EMA

    def test_wire_modes(self):
        assert wire_modes(frozenset()) == frozenset()
        assert wire_modes(EMA) == {"browser", "enterprise", "auto"}
        assert wire_modes(BOTH) == {"browser", "enterprise", "auto", "client-credentials"}


class TestClientCredentials:
    _BLOCK = {"mode": "client-credentials", "clientId": _CLIENT_ID, "issuer": _ISSUER}

    def test_an_engine_that_has_it_gets_mode_and_issuer(self):
        assert _entry(dict(self._BLOCK), BOTH)["oauth"] == self._BLOCK

    @pytest.mark.parametrize("flags", [frozenset(), EMA])
    def test_an_older_or_unknown_engine_gets_the_block_as_before(self, flags, caplog):
        with caplog.at_level(logging.INFO):
            entry = _entry(dict(self._BLOCK), flags)
        assert entry["oauth"] == {"clientId": _CLIENT_ID}
        assert "oauth.mode 'client-credentials' is not sent" in caplog.text

    def test_a_confidential_client_sends_its_secret_apart_and_never_logs_it(self, caplog):
        prereg: dict[str, str] = {}
        with caplog.at_level(logging.DEBUG):
            entry = _entry(
                {**self._BLOCK, "clientSecret": _SECRET},
                BOTH | SECRET_TAKEN,
                prereg_out=prereg,
            )
        assert entry["oauth"] == self._BLOCK
        assert prereg == {"remote": _SECRET}
        assert _SECRET not in repr(entry) and _SECRET not in caplog.text

    def test_a_non_string_issuer_is_not_sent(self):
        block = {"mode": "client-credentials", "clientId": _CLIENT_ID, "issuer": ["x"]}
        assert _entry(block, BOTH)["oauth"] == {
            "mode": "client-credentials",
            "clientId": _CLIENT_ID,
        }


class TestEnterprise:
    @pytest.mark.parametrize("mode", ["enterprise", "auto", "browser"])
    def test_an_engine_that_has_it_gets_the_mode(self, mode):
        assert _entry({"mode": mode}, EMA)["oauth"] == {"mode": mode}

    def test_a_mode_only_block_is_withheld_on_an_older_engine_as_before(self):
        assert "oauth" not in _entry({"mode": "enterprise"})

    def test_the_issuer_waits_for_its_own_release(self):
        block = {"mode": "enterprise", "clientId": _CLIENT_ID, "issuer": _ISSUER}
        assert _entry(dict(block), EMA)["oauth"] == {"mode": "enterprise", "clientId": _CLIENT_ID}
        assert _entry(dict(block), BOTH)["oauth"] == block

    @pytest.mark.parametrize("mode", ["Enterprise", "bogus", 3, None, ""])
    def test_a_value_the_engine_does_not_know_is_never_sent(self, mode):
        entry = _entry({"mode": mode, "clientId": _CLIENT_ID}, BOTH)
        assert entry["oauth"] == {"clientId": _CLIENT_ID}


class TestNoticeReadsTheSameRule:
    """The session notice names a block exactly when the projection sends nothing."""

    def test_withheld_follows_the_engine_features(self):
        assert oauth_withheld({"mode": "enterprise"})
        assert not oauth_withheld({"mode": "enterprise"}, features=EMA)
        assert oauth_withheld({"mode": "client-credentials"}, features=EMA)
        assert not oauth_withheld({"mode": "client-credentials"}, features=BOTH)

    def test_spec_keys_without_carrier_passes_the_features(self):
        spec = _spec(
            mcpServers={"ema": {"url": "https://mcp.example.com", "oauth": {"mode": "auto"}}}
        )
        named = kas_agents.spec_keys_without_carrier(spec, withholds_oauth_secret=True)
        assert named == ["mcpServers.ema.oauth"]
        assert (
            kas_agents.spec_keys_without_carrier(
                spec, withholds_oauth_secret=True, oauth_features=EMA
            )
            == []
        )


class TestRuntimeSeam:
    """The session setup adds the version features of the engine its harness spawned."""

    @staticmethod
    async def _seen(harness_versions: dict) -> frozenset[str]:
        from kiro_crew.acp import runtime_session_setup
        from kiro_crew.acp.harness import SessionExtras

        seen: dict = {}

        async def session_extras(agent, **kw):
            seen.update(kw)
            return SessionExtras()

        runtime = SimpleNamespace(
            _agent_capabilities={"_meta": {"kiro": {"mcpOAuthClientSecret": True}}},
            _harness=SimpleNamespace(session_extras=session_extras, **harness_versions),
            _mcp_gateway_overlay=None,
            _work_dir=None,
            _refuse_if_loader_unreachable=lambda *_a: None,
        )
        await runtime_session_setup._kas_custom_agents(runtime, "a")
        return seen["engine_features"]

    @pytest.mark.asyncio
    async def test_the_bundle_engine_adds_its_features(self):
        seen = await self._seen({"bundle_engine_version": "0.66.157"})
        assert seen == SECRET_TAKEN | BOTH

    @pytest.mark.asyncio
    async def test_an_unknown_relay_engine_adds_none(self):
        seen = await self._seen({"bundle_engine_version": "", "relay_engine_version": ""})
        assert seen == SECRET_TAKEN
