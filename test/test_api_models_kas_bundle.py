"""``GET /api/models`` on the KAS bundle route spawns no kiro-cli.

With ``agent.acp_backend == "kas"`` and ``agent.kas_bundle`` on, the picker is
served from the engine's own ``model`` select (recorded by the session drivers
into ``agent_sdk.kas_model_catalog``), gated on the bundle's readiness (installed
engine + Crew's vault), with the select's ``rateMultiplier`` as the credit
multiplier and a context window only where a source knows one, and without the
kiro-cli catalog's entitlement narrowing. The kiro-cli route is dispatched as
before, its readiness gate still running, except KAS's relay started on Crew's
sign-in alone once kiro-cli's gate refuses: it is served the same recording, and
nothing is spawned.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web

from kiro_crew import model_registry
from kiro_crew.acp.types import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk import engine_sign_in as _sign_in
from kiro_crew.agent_sdk import kas_model_catalog as catalog
from kiro_crew.auth.service import KasLoginService
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.dashboard.handlers import agents
from kiro_crew.dashboard.handlers import models_kas_bundle as bundle


@pytest.fixture(autouse=True)
def _isolated_registry(_floor_monkeypatch):
    # The floor's own MonkeyPatch (D11): a test's ``monkeypatch.undo()`` cannot
    # lift these, so every test starts cold and no registry write reaches disk.
    _floor_monkeypatch.setattr(catalog, "_recorded", None)
    _floor_monkeypatch.setattr(catalog, "_recorded_identity", "")
    _floor_monkeypatch.setattr(model_registry, "_CATALOG_RATES", {})
    _floor_monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", {})
    # The advertised store persists to disk when it changes; never from a test.
    _floor_monkeypatch.setattr(model_registry, "persist_advertised_models", lambda: None)
    yield
    _floor_monkeypatch.setattr(catalog, "_recorded", None)


@pytest.fixture
def ready(monkeypatch):
    """Engine installed and the vault signed in: the gate passes."""
    monkeypatch.setattr(bundle, "_bundle_installed", lambda: True)
    monkeypatch.setattr(bundle, "_engine_signed_in", lambda: True)
    monkeypatch.setattr(catalog, "vault_identity", lambda: _ID)


#: The vault identity fingerprint the ``ready`` vault names, and ``_record`` stamps.
_ID = "fingerprint-of-account-a"


def _recorded() -> list[dict] | None:
    """What the account ``_ID`` would be served."""
    return catalog.recorded_catalog_snapshot(_ID)


def _cfg(backend: str, kas_bundle: bool) -> SimpleNamespace:
    return SimpleNamespace(
        agent=SimpleNamespace(provider="acp", acp_backend=backend, kas_bundle=kas_bundle, model="")
    )


def _request() -> MagicMock:
    request = MagicMock()
    # No live providers: ``_entitled_kiro_models`` fails open and returns the rows.
    request.app = {}
    return request


def _body(resp: web.Response) -> Any:
    return json.loads(resp.body)


def _record(*rows: dict, identity: str = _ID) -> None:
    options = []
    for row in rows:
        option = {"value": row["id"], "name": row.get("name", row["id"]), "description": ""}
        if "rate" in row:
            option["_meta"] = {"kiro": {"rateMultiplier": row["rate"]}}
        options.append(option)
    assert catalog.record_catalog(
        {"configOptions": [{"id": "model", "type": "select", "options": options}]},
        ACP_BACKEND_KAS,
        identity=identity,
    )


@pytest.mark.asyncio
class TestReadiness:
    async def test_an_engine_this_host_cannot_run_is_a_coded_503(self, monkeypatch):
        monkeypatch.setattr(bundle, "_bundle_installed", lambda: False)
        monkeypatch.setattr(bundle, "_engine_installable_here", lambda: False)
        monkeypatch.setattr(bundle, "_engine_signed_in", lambda: True)
        resp = await bundle.api_models_kas_bundle(_request())
        assert resp.status == 503
        assert _body(resp)["code"] == bundle.KAS_BUNDLE_NOT_INSTALLED_CODE

    async def test_an_engine_not_installed_yet_serves_auto(self, monkeypatch):
        """The first spawn installs the pinned engine, so every page before it
        gets the cold ``auto`` list, not a 503."""
        monkeypatch.setattr(bundle, "_bundle_installed", lambda: False)
        # raising=False: if the seam is ever removed, the test fails on the
        # assertion rather than on the patch.
        monkeypatch.setattr(bundle, "_engine_installable_here", lambda: True, raising=False)
        monkeypatch.setattr(bundle, "_engine_signed_in", lambda: True)
        monkeypatch.setattr(catalog, "vault_identity", lambda: _ID)
        resp = await bundle.api_models_kas_bundle(_request())
        assert resp.status == 200
        assert [row["model_name"] for row in _body(resp)] == ["auto"]

    async def test_a_signed_out_vault_is_a_coded_503(self, monkeypatch):
        monkeypatch.setattr(bundle, "_bundle_installed", lambda: True)
        monkeypatch.setattr(bundle, "_engine_signed_in", lambda: False)
        resp = await bundle.api_models_kas_bundle(_request())
        assert resp.status == 503
        body = _body(resp)
        assert body["code"] == bundle.KAS_BUNDLE_SIGN_IN_REQUIRED_CODE
        # Not kiro-cli's code: that one renders a ``kiro-cli login`` remedy.
        assert body["code"] != agents.KIRO_PREREQUISITE_REQUIRED_CODE


@pytest.mark.asyncio
class TestTheList:
    async def test_cold_is_auto_alone_with_200(self, ready):
        resp = await bundle.api_models_kas_bundle(_request())
        assert resp.status == 200
        (row,) = _body(resp)
        assert row["model_name"] == "auto"
        assert row["context_window"] > 0
        # Unmarked: this route's cold probe sends ``models_changed`` once it records.
        assert "cold" not in row

    async def test_the_workload_route_marks_its_cold_answer(self, ready):
        """It starts no probe either, so the page has to be told to read again."""
        (row,) = _body(await bundle.api_models_kas_workload(_request()))
        assert row.get("cold") is True

    async def test_cold_starts_the_background_probe_and_a_recording_does_not(
        self, ready, monkeypatch
    ):
        from kiro_crew.dashboard.handlers import models_cold_probe

        calls: list[str] = []
        monkeypatch.setattr(
            models_cold_probe, "start_cold_model_probe", lambda _s, b: calls.append(b) or True
        )
        await bundle.api_models_kas_bundle(_request())
        assert calls == [ACP_BACKEND_KAS]
        _record({"id": "auto", "name": "Auto", "rate": 1}, {"id": "model-x", "rate": 2})
        await bundle.api_models_kas_bundle(_request())
        assert calls == [ACP_BACKEND_KAS]

    async def test_a_recording_of_auto_alone_is_served_and_read_again(self, ready, monkeypatch):
        """After a restart, a reopened chat on an engine whose model list has not
        landed answers ``auto`` alone and that is recorded; the probe still runs,
        so the account's full list replaces it instead of ``auto`` staying for good."""
        from kiro_crew.dashboard.handlers import models_cold_probe

        calls: list[str] = []
        monkeypatch.setattr(
            models_cold_probe, "start_cold_model_probe", lambda _s, b: calls.append(b) or True
        )
        _record({"id": "auto", "name": "Auto", "rate": 1})
        (row,) = _body(await bundle.api_models_kas_bundle(_request()))
        assert (row["model_name"], row["rate_multiplier"]) == ("auto", 1)
        assert calls == [ACP_BACKEND_KAS]

    async def test_recorded_rows_carry_the_multiplier_and_only_known_windows(self, ready):
        _record({"id": "auto", "name": "Auto", "rate": 1}, {"id": "model-x", "rate": 2})
        known_windows = {"model-x": None}

        def _window(model_id: str, *, live_tokens=None):
            del live_tokens
            return known_windows.get(model_id, 1_000_000)

        with patch.object(model_registry, "model_window", _window):
            resp = await bundle.api_models_kas_bundle(_request())
        assert resp.status == 200
        rows = _body(resp)
        assert [r["model_name"] for r in rows] == ["auto", "model-x"]
        assert rows[0]["rate_multiplier"] == 1.0
        assert rows[1]["rate_multiplier"] == 2.0
        assert rows[0]["context_window"] == 1_000_000
        # No source knows model-x's window: the field is omitted, never invented.
        assert "context_window" not in rows[1]

    async def test_a_row_without_a_price_has_no_multiplier_field(self, ready):
        _record({"id": "auto"})
        (row,) = _body(await bundle.api_models_kas_bundle(_request()))
        assert "rate_multiplier" not in row

    async def test_an_account_switch_during_the_persist_await_turns_the_answer_cold(
        self, ready, monkeypatch
    ):
        """The handler snapshots the rows, then awaits the advertised-store persist.
        A sign-out or sign-in landing in that await -- from any process -- makes the
        snapshot the previous account's, so it must not be served for the dashboard
        to cache again: the vault is read again after the await."""
        _record({"id": "auto", "rate": 1}, {"id": "model-a", "rate": 2})

        def _persist_then_switch() -> None:
            monkeypatch.setattr(catalog, "vault_identity", lambda: "fingerprint-of-account-b")

        with patch.object(model_registry, "persist_advertised_models", _persist_then_switch):
            resp = await bundle.api_models_kas_bundle(_request())
        assert resp.status == 200
        (row,) = _body(resp)
        assert row["model_name"] == "auto"

    async def test_an_unchanged_account_serves_the_snapshot(self, ready):
        _record({"id": "auto", "rate": 1}, {"id": "model-a", "rate": 2})
        persisted = []
        with patch.object(model_registry, "persist_advertised_models", lambda: persisted.append(1)):
            resp = await bundle.api_models_kas_bundle(_request())
        assert persisted == [1]
        assert [r["model_name"] for r in _body(resp)] == ["auto", "model-a"]

    async def test_the_rows_feed_the_acp_vocabulary_and_the_prices(self, ready):
        _record({"id": "auto", "rate": 1}, {"id": "model-x", "rate": 2})
        await bundle.api_models_kas_bundle(_request())
        namespace = agents.model_registry_namespace(ACP_BACKEND_KAS)
        assert set(model_registry.advertised_models(namespace)) >= {"auto", "model-x"}
        assert model_registry.rate_multiplier("model-x", namespace) == 2.0


@pytest.mark.asyncio
class TestAKeySignIn:
    """``agent.kas_api_key_sign_in``: the engine signs in with ``KIRO_API_KEY``, so the
    gate passes and the list is kept under the key's own account key."""

    @pytest.fixture
    def signin(self, monkeypatch):
        """The engine's sign-in as ``engine_sign_in`` reads it; a test moves ``now``."""
        state = SimpleNamespace(now=_sign_in.EngineSignIn(_sign_in.API_KEY, "api-key:first"))
        monkeypatch.setattr(bundle, "_bundle_installed", lambda: True)
        monkeypatch.setattr(_sign_in, "engine_sign_in", lambda *_a, **_kw: state.now)
        return state

    async def test_the_key_passes_the_gate_and_a_cold_list_starts_the_probe(
        self, signin, monkeypatch
    ):
        """RED on main: the gate asked the vault alone and answered 503."""
        from kiro_crew.dashboard.handlers import models_cold_probe

        calls: list[str] = []
        monkeypatch.setattr(
            models_cold_probe, "start_cold_model_probe", lambda _s, b: calls.append(b) or True
        )
        resp = await bundle.api_models_kas_bundle(_request())
        assert resp.status == 200
        assert [row["model_name"] for row in _body(resp)] == ["auto"]
        assert calls == [ACP_BACKEND_KAS]

    async def test_the_keys_list_is_served_to_that_key_alone(self, signin):
        """A changed key and a sign-in stored beside the key each read as another
        account: cold, never the first key's list. A key that does not sign the engine
        in is the coded 503, and the first key coming back is served its list again."""
        _record({"id": "auto", "rate": 1}, {"id": "seat-model"}, identity="api-key:first")
        served = _body(await bundle.api_models_kas_bundle(_request()))
        assert [row["model_name"] for row in served] == ["auto", "seat-model"]

        for other in (
            _sign_in.EngineSignIn(_sign_in.API_KEY, "api-key:rotated"),
            _sign_in.EngineSignIn(_sign_in.LOGIN, "fingerprint-of-account-a", key_ignored=True),
        ):
            signin.now = other
            cold = await bundle.api_models_kas_bundle(_request())
            assert [row["model_name"] for row in _body(cold)] == ["auto"], other

        signin.now = _sign_in.EngineSignIn(_sign_in.NONE, "", key_ignored=True)
        refused = await bundle.api_models_kas_bundle(_request())
        assert refused.status == 503
        assert _body(refused)["code"] == bundle.KAS_BUNDLE_SIGN_IN_REQUIRED_CODE

        signin.now = _sign_in.EngineSignIn(_sign_in.API_KEY, "api-key:first")
        again = _body(await bundle.api_models_kas_bundle(_request()))
        assert [row["model_name"] for row in again] == ["auto", "seat-model"]


@pytest.mark.asyncio
class TestDispatchFromApiModels:
    @pytest.fixture(autouse=True)
    def _no_crew_sign_in_relay(self, _floor_monkeypatch):
        # A refused gate asks whether the relay starts on Crew's sign-in, which
        # reads the host's sign-in stores; these cases are not that relay. The
        # floor's MonkeyPatch (D11), so a test's ``monkeypatch.undo()`` keeps it.
        _floor_monkeypatch.setattr(
            bundle, "_crew_sign_in_starts_spawn", lambda: False, raising=False
        )

    async def test_the_bundle_route_never_reaches_the_kiro_cli_gate_spawn_or_narrowing(self, ready):
        """The engine's select is the signed-in account's own list, so the kiro-cli
        catalog narrowing never runs here: after a hot switch of the backend it
        would read a RETAINED kiro-cli session's (possibly ``auto``-only) list and
        hide models the bundle account is served."""
        _record({"id": "auto", "rate": 1}, {"id": "model-x", "rate": 2})

        async def _gate_must_not_run(*args, **kwargs):
            raise AssertionError("reject_if_kiro_unverified ran on the bundle route")

        async def _spawn_must_not_run():
            raise AssertionError("kiro-cli --list-models spawned on the bundle route")

        async def _narrowing_must_not_run(request, rows):
            raise AssertionError("_entitled_kiro_models ran on the bundle route")

        with (
            patch.object(agents.KiroCrewConfig, "load", return_value=_cfg(ACP_BACKEND_KAS, True)),
            patch.object(agents, "reject_if_kiro_unverified", _gate_must_not_run),
            patch.object(agents, "_fetch_kiro_catalog", _spawn_must_not_run),
            patch.object(agents, "_entitled_kiro_models", _narrowing_must_not_run),
        ):
            resp = await agents.api_models(_request())
        assert resp.status == 200
        assert [r["model_name"] for r in _body(resp)] == ["auto", "model-x"]

    async def test_a_saved_kas_bundle_off_still_never_reaches_the_kiro_cli_gate(self, ready):
        """agent.kas_bundle is ignored: KAS runs Crew's own engine, so the kiro-cli
        gate, its spawn and its narrowing never run whatever the saved value is."""
        _record({"id": "auto", "rate": 1}, {"id": "model-x", "rate": 2})

        async def _must_not_run(*args, **kwargs):
            raise AssertionError("a kiro-cli step ran on a KAS turn")

        with (
            patch.object(agents.KiroCrewConfig, "load", return_value=_cfg(ACP_BACKEND_KAS, False)),
            patch.object(agents, "reject_if_kiro_unverified", _must_not_run),
            patch.object(agents, "_fetch_kiro_catalog", _must_not_run),
            patch.object(agents, "_entitled_kiro_models", _must_not_run),
        ):
            resp = await agents.api_models(_request())
        assert resp.status == 200
        assert [r["model_name"] for r in _body(resp)] == ["auto", "model-x"]

    async def test_the_kiro_backend_with_the_flag_on_still_takes_the_kiro_cli_gate(self):
        sentinel = web.json_response({"error": "gate", "code": "gate"}, status=503)

        async def _gate(*args, **kwargs):
            return sentinel

        with (
            patch.object(agents.KiroCrewConfig, "load", return_value=_cfg(ACP_BACKEND_KIRO, True)),
            patch.object(agents, "reject_if_kiro_unverified", _gate),
        ):
            resp = await agents.api_models(_request())
        assert resp is sentinel


@pytest.mark.asyncio
class TestTheCrewSignInRelay:
    """KAS's relay entered through ``kiro-cli-chat`` draws its credential from
    Crew's vault, so kiro-cli's refusal does not decide its picker: once the
    kiro-cli gate refuses, the recording is served and nothing spawns."""

    @staticmethod
    def _refused() -> web.Response:
        return web.json_response(
            {"error": "sign in", "code": agents.KIRO_PREREQUISITE_REQUIRED_CODE}, status=503
        )

    @pytest.fixture
    def relay(self, monkeypatch):
        """KAS on the relay, kiro-cli's gate refusing, the spawn on Crew's sign-in."""
        from kiro_crew.dashboard.handlers import models_cold_probe

        monkeypatch.setattr(
            "kiro_crew.crewmate_harness.models_route", lambda *a: (ACP_BACKEND_KAS, False)
        )
        monkeypatch.setattr(agents.KiroCrewConfig, "load", lambda: _cfg(ACP_BACKEND_KAS, False))
        # No kiro-cli catalog cached, so the kiro-cli path asks its gate first.
        monkeypatch.setattr(agents._catalog_cache, "models", None)
        monkeypatch.setattr(
            agents, "reject_if_kiro_unverified", AsyncMock(return_value=self._refused())
        )
        # raising=False: if the seam is ever removed, the test fails on the
        # assertion rather than on the patch.
        monkeypatch.setattr(bundle, "_crew_sign_in_starts_spawn", lambda: True, raising=False)
        monkeypatch.setattr(catalog, "vault_identity", lambda: _ID)

        async def _spawn_must_not_run():
            raise AssertionError("kiro-cli --list-models spawned on a refused gate")

        monkeypatch.setattr(agents, "_fetch_kiro_catalog", _spawn_must_not_run)
        monkeypatch.setattr(
            models_cold_probe,
            "start_cold_model_probe",
            lambda *a: pytest.fail("a cold probe spawned on the relay"),
        )

    async def test_a_refused_gate_serves_the_recording(self, relay):
        _record({"id": "auto", "rate": 1}, {"id": "model-x", "rate": 2})
        resp = await agents.api_models(_request())
        assert resp.status == 200
        assert [r["model_name"] for r in _body(resp)] == ["auto", "model-x"]

    async def test_cold_answers_auto_and_starts_no_probe(self, relay):
        (row,) = _body(await agents.api_models(_request()))
        assert row["model_name"] == "auto"

    async def test_a_cold_answer_is_marked_and_a_recorded_auto_alone_is_not(self, relay):
        """The mark is how the dashboard tells a cold ``auto`` from a list that holds
        only ``auto``: a cold one is not saved as its last-good list, and it reads again."""
        (cold,) = _body(await agents.api_models(_request()))
        assert cold.get("cold") is True
        _record({"id": "auto"})
        (row,) = _body(await agents.api_models(_request()))
        assert row["model_name"] == "auto"
        assert "cold" not in row

    @staticmethod
    def _timed_out() -> web.Response:
        """The gate's own answer when its kiro-cli check timed out."""
        from kiro_crew.dashboard import kiro_readiness

        return web.json_response(kiro_readiness._KIRO_PROBE_TIMED_OUT_RESPONSE, status=503)

    async def test_a_timed_out_check_with_nothing_recorded_keeps_the_gates_503(
        self, relay, monkeypatch
    ):
        """A timeout passes on a later read: it is a failed read the page reports,
        not a cold list, so the 503 keeps the dashboard on the list it holds and
        reading again."""
        monkeypatch.setattr(
            agents, "reject_if_kiro_unverified", AsyncMock(return_value=self._timed_out())
        )
        resp = await agents.api_models(_request())
        assert resp.status == 503
        assert _body(resp)["code"] == "kiro_probe_timed_out"

    async def test_a_timed_out_check_still_serves_a_recorded_list(self, relay, monkeypatch):
        _record({"id": "auto", "rate": 1}, {"id": "model-x", "rate": 2})
        monkeypatch.setattr(
            agents, "reject_if_kiro_unverified", AsyncMock(return_value=self._timed_out())
        )
        resp = await agents.api_models(_request())
        assert resp.status == 200
        assert [r["model_name"] for r in _body(resp)] == ["auto", "model-x"]

    async def test_a_timed_out_check_keeps_its_503_when_the_account_switches_mid_read(
        self, relay, monkeypatch
    ):
        """The recording turns cold when the vault names another account after
        the persist await: the timed-out gate's 503 stands there too."""
        _record({"id": "auto", "rate": 1}, {"id": "model-a", "rate": 2})
        monkeypatch.setattr(
            agents, "reject_if_kiro_unverified", AsyncMock(return_value=self._timed_out())
        )

        def _persist_then_switch() -> None:
            monkeypatch.setattr(catalog, "vault_identity", lambda: "fingerprint-of-account-b")

        with patch.object(model_registry, "persist_advertised_models", _persist_then_switch):
            resp = await agents.api_models(_request())
        assert resp.status == 503
        assert _body(resp)["code"] == "kiro_probe_timed_out"

    async def test_the_launcher_relay_keeps_the_refusal(self, relay, monkeypatch):
        """Through the launcher kiro-cli's own sign-in starts the relay, so the
        gate's 503 and its ``kiro-cli login`` remedy stand."""
        monkeypatch.setattr(bundle, "_crew_sign_in_starts_spawn", lambda: False)
        resp = await agents.api_models(_request())
        assert resp.status == 503
        assert _body(resp)["code"] == agents.KIRO_PREREQUISITE_REQUIRED_CODE

    async def test_a_passing_gate_keeps_the_kiro_cli_path(self, relay, monkeypatch):
        """A host signed in both ways, before the warm-up probe lands: the gate's
        own probe passes, so the kiro-cli catalog path answers, never the recording."""
        _record({"id": "auto", "rate": 1}, {"id": "model-x", "rate": 2})
        monkeypatch.setattr(agents, "reject_if_kiro_unverified", AsyncMock(return_value=None))
        monkeypatch.setattr(
            bundle, "_crew_sign_in_starts_spawn", lambda: pytest.fail("read on a passing gate")
        )
        failure = ("kiro-cli catalog failed", "model_list_unavailable")
        monkeypatch.setattr(agents._catalog_cache, "recent_failure", lambda: failure)
        resp = await agents.api_models(_request())
        assert resp.status == 503
        assert _body(resp)["code"] == "model_list_unavailable"


@pytest.mark.asyncio
class TestTheRecordingFollowsTheVault:
    """A select is what ONE account is served. The recording carries the vault
    identity its request went out under and the picker serves it only while the
    vault still names that account -- read from the vault itself, so it holds for
    a sign-in written by the dashboard's service and for ``kirocrew kas login`` /
    ``kas logout`` in a shell (another process, the same vault) alike."""

    @staticmethod
    def _token(provider: str, identity: str) -> KasToken:
        return KasToken(
            access_token="at",
            # A fixed instant far ahead: live for the whole test, no clock read.
            expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
            provider=provider,
            identity=identity,
            refresh_token="rt",
            # A social or IdC entry without one reads back as nothing
            # (``KasToken.is_storable``).
            profile_arn="arn:aws:codewhisperer:us-east-1:1:profile/x",
        )

    @pytest.fixture
    def vault(self, tmp_path, monkeypatch) -> TokenStore:
        """A real vault the handler reads through ``auth.bridge``, engine installed."""
        from kiro_crew.auth import bridge

        store = TokenStore(tmp_path)
        monkeypatch.setattr(bridge, "default_token_store", lambda: store)
        monkeypatch.setattr(bundle, "_bundle_installed", lambda: True)
        # A sign-out asks the real sign-in service to revoke; never from here.
        monkeypatch.setattr(KasLoginService, "_revoke_social", AsyncMock())
        return store

    async def _record_under_the_vault(self) -> None:
        identity = await asyncio.to_thread(catalog.vault_identity)
        assert identity
        _record({"id": "auto", "rate": 1}, {"id": "model-a", "rate": 2}, identity=identity)

    async def test_an_account_switch_turns_the_picker_cold(self, vault):
        vault.save(self._token("Google", "social"))
        await self._record_under_the_vault()
        rows = _body(await bundle.api_models_kas_bundle(_request()))
        assert [r["model_name"] for r in rows] == ["auto", "model-a"]
        # The service ``kirocrew kas logout`` / ``kas login`` build, in this test's
        # process: nothing tells the picker, the vault's identity is what it reads.
        shell = KasLoginService(vault)
        await shell.logout("social")
        result = await shell._save_token(self._token("BuilderId", "builder_id"))
        assert result["status"] == "authorized"
        (row,) = _body(await bundle.api_models_kas_bundle(_request()))
        assert row["model_name"] == "auto"
        assert "rate_multiplier" not in row

    async def test_a_sign_out_answers_sign_in_required(self, vault):
        vault.save(self._token("Google", "social"))
        await self._record_under_the_vault()
        await KasLoginService(vault).logout("social")
        resp = await bundle.api_models_kas_bundle(_request())
        assert resp.status == 503
        assert _body(resp)["code"] == bundle.KAS_BUNDLE_SIGN_IN_REQUIRED_CODE

    async def test_a_shell_sign_in_over_an_outranked_slot_turns_the_picker_cold(self, vault):
        """A second sign-in written without a sign-out first: the vault now
        resolves the higher-priority slot, which is another account."""
        vault.save(self._token("Google", "social"))
        await self._record_under_the_vault()
        await KasLoginService(vault)._save_token(self._token("BuilderId", "builder_id"))
        (row,) = _body(await bundle.api_models_kas_bundle(_request()))
        assert row["model_name"] == "auto"

    async def test_the_same_account_keeps_its_rows(self, vault):
        vault.save(self._token("Google", "social"))
        await self._record_under_the_vault()
        # A refresh rewrites the token, not the account: the fingerprint holds.
        vault.save(self._token("Google", "social"))
        rows = _body(await bundle.api_models_kas_bundle(_request()))
        assert [r["model_name"] for r in rows] == ["auto", "model-a"]
