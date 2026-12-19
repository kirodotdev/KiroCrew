"""The turn-starting readiness gates accept Crew's own sign-in on the KAS bundle route.

On a host whose default harness is KAS on the engine bundle route
(``agent.kas_bundle``) there is no kiro-cli to probe: the engine is Crew's own
Node build and takes its credential from Crew's sign-in vault. The kiro-cli
readiness probe is never ready there, so a gate that consults only it refuses
every regenerate, edit-resend, rewind and ``/v1/chat/completions`` call with 503
``kiro_prerequisite_required`` although the turn would run.

These tests pin the rule: a caller whose only kiro-cli dependency is the turn it
starts passes ``harness_turn=True`` and is authorized by
:func:`kiro_readiness.kas_crew_signin_ready`; a caller that spawns kiro-cli
itself (``/api/models`` off the bundle route) keeps the kiro-cli gate, and the
check judges the session the turn runs on, not the default backend.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from chat_regenerate_cov80_helpers import state_fixture  # noqa: F401
from chat_test_helpers import pin_harness_choice

from kiro_crew.acp_backends import ACP_BACKEND_KIRO
from kiro_crew.auth.provider import NotAuthenticated
from kiro_crew.auth.refresh import RefreshBlocked, RefreshRejected
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard import chat_regenerate, chat_rewind, kiro_readiness, openai_compat
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.handlers import agents
from kiro_crew.kiro_prerequisite import KiroPrerequisiteService

_LOAD = "kiro_crew.config.loader.KiroCrewConfig.load"
_ROUTE = "kiro_crew.agent_sdk.kas_bundle.kas_bundle_route"
_INSTALLED = "kiro_crew.agent_sdk.kas_bundle.installed_bundle"
_KAS_ROUTE = "kiro_crew.agent_sdk.kas_bundle.kas_route"
_PROVIDER = "kiro_crew.auth.provider.KasAuthProvider"
_STORE = "kiro_crew.auth.bridge.default_token_store"
_RESOLVE_TARGET = "kiro_crew.acp.client._resolve_kiro_bin_for_spawn"
_PIN = "kiro_crew.crewmate_harness.crewmate_backend_pin"
_MEMBER_KEY = "dashboard:member-ann"


@pytest.fixture(autouse=True)
def _reset_refusal_warning():
    kiro_readiness._clear_refusal_warning()
    yield
    kiro_readiness._clear_refusal_warning()


def _config(member_backend: str = "kas", *, default: str = "kas", bundle: bool = True):
    return SimpleNamespace(
        agent=SimpleNamespace(
            acp_backend=default, member_acp_backend=member_backend, kas_bundle=bundle
        ),
        agents={},
    )


class _SignedOutService(KiroPrerequisiteService):
    """A kiro-cli probe that is never ready, as on a host with no kiro-cli."""

    async def session_ready(self) -> bool:
        return False

    async def verified_ready(self, *, max_age_secs: float) -> bool:
        del max_age_secs
        return False

    @property
    def probe_timed_out(self) -> bool:
        return False


def _signed_out_service() -> KiroPrerequisiteService:
    return object.__new__(_SignedOutService)


def _request(service: object, slots: dict | None = None) -> MagicMock:
    request = MagicMock()
    request.app = {
        "kiro_prerequisite_service": service,
        # No session manager: ``rerun_signs_in_via_kiro_cli`` then keeps the gate,
        # so the reruns reach ``reject_if_kiro_unverified``.
        "state": SimpleNamespace(
            kiro_prerequisite_service=service,
            _background_tasks=set(),
            _slots=slots or {},
            sessions=None,
        ),
    }
    request.match_info = {"slot": "member-ann"}
    request.path = "/api/chat/slots/member-ann/regenerate"
    return request


def _provider(current: AsyncMock) -> MagicMock:
    provider = MagicMock()
    provider.return_value.current = current
    return provider


class TestBundleTurn:
    """``_kas_bundle_turn_sync``: the session's own turn runs on an installed engine bundle."""

    def test_default_session_on_the_installed_bundle_route(self):
        with (
            patch(_LOAD, return_value=_config()),
            patch(_INSTALLED, return_value=object()),
        ):
            assert kiro_readiness._kas_bundle_turn_sync(None) is True

    def test_a_session_created_on_kiro_cli_is_not_the_bundle_turn(self):
        # The session's own pick outranks the KAS default, as allocation does.
        with (
            patch(_LOAD, return_value=_config()),
            patch("kiro_crew.members.session_backend_pick", return_value=""),
            patch(_INSTALLED, return_value=object()) as inst,
        ):
            assert kiro_readiness._kas_bundle_turn_sync(_MEMBER_KEY) is False
        inst.assert_not_called()

    def test_the_applied_config_selects_the_backend(self):
        with (
            patch(_LOAD, return_value=_config()),
            patch(_INSTALLED, return_value=object()),
        ):
            applied = _config("claude", default="claude")
            assert kiro_readiness._kas_bundle_turn_sync(None, applied) is False

    def test_the_route_flag_is_read_from_disk_as_the_harness_reads_it(self):
        # Applied config still says bundle; config.json already turned it off,
        # and the relay can run, so the spawn takes the relay.
        with (
            patch(_LOAD, return_value=_config(bundle=False)),
            patch(_KAS_ROUTE, return_value=_relay(crew_auth=False)),
            patch(_INSTALLED, return_value=object()),
        ):
            assert kiro_readiness._kas_bundle_turn_sync(None, _config()) is False

    def test_the_route_pin_is_read_from_the_applied_config(self):
        # The provider factory hands the spawn the applied config's Bot pin.
        applied = _config(bundle=False)
        with (
            patch(_LOAD, return_value=_config(bundle=False)),
            patch("kiro_crew.crewmate_harness.route_pin", return_value="") as pin,
            patch(_KAS_ROUTE, return_value=SimpleNamespace(bundle=True)),
            patch(_INSTALLED, return_value=object()),
        ):
            assert kiro_readiness._kas_bundle_turn_sync(None, applied) is True
        assert pin.call_args.args[0] is applied

    def test_member_session_on_kas_is_the_bundle_turn(self):
        with (
            patch(_LOAD, return_value=_config("kas")),
            patch(_INSTALLED, return_value=object()),
        ):
            assert kiro_readiness._kas_bundle_turn_sync(_MEMBER_KEY) is True

    def test_member_session_on_kas_under_another_default_is_the_bundle_turn(self):
        # The harness takes the bundle route from agent.kas_bundle once it is KAS,
        # so a member thread on KAS runs no kiro-cli whatever the default backend.
        with (
            patch(_LOAD, return_value=_config("kas", default="claude")),
            patch(_INSTALLED, return_value=object()),
        ):
            assert kiro_readiness._kas_bundle_turn_sync(_MEMBER_KEY) is True

    def test_default_session_under_another_default_is_not(self):
        with (
            patch(_LOAD, return_value=_config("kas", default="claude")),
            patch(_INSTALLED, return_value=object()) as inst,
        ):
            assert kiro_readiness._kas_bundle_turn_sync(None) is False
        inst.assert_not_called()

    def test_member_session_on_another_backend_is_not(self):
        # A member thread runs on agent.member_acp_backend; the default backend
        # being KAS on the bundle says nothing about the harness its rerun starts.
        with (
            patch(_LOAD, return_value=_config("claude")),
            patch(_INSTALLED, return_value=object()) as inst,
        ):
            assert kiro_readiness._kas_bundle_turn_sync(_MEMBER_KEY) is False
        inst.assert_not_called()

    def test_bundle_route_with_nothing_installed_is_not_ready(self):
        # The bundle spawn refuses with nothing installed, so a rerun would
        # rewrite history for a turn that cannot start.
        with (
            patch(_LOAD, return_value=_config()),
            patch(_INSTALLED, return_value=None),
        ):
            assert kiro_readiness._kas_bundle_turn_sync(None) is False

    def test_off_the_bundle_route_the_engine_is_not_read(self):
        # The relay route spawns kiro-cli: the kiro-cli gate decides.
        with (
            patch(_LOAD, return_value=_config(bundle=False)),
            patch(_KAS_ROUTE, return_value=_relay(crew_auth=False)),
            patch(_INSTALLED) as inst,
        ):
            assert kiro_readiness._kas_bundle_turn_sync(None) is False
        inst.assert_not_called()

    def test_the_automatic_bundle_switch_is_the_bundle_turn(self):
        # With the flag off, the harness still takes the bundle when kiro-cli's
        # relay cannot run here, so the gate follows the same route rule.
        with (
            patch(_LOAD, return_value=_config(bundle=False)),
            patch(_KAS_ROUTE, return_value=SimpleNamespace(bundle=True)),
            patch(_INSTALLED, return_value=object()),
        ):
            assert kiro_readiness._kas_bundle_turn_sync(None) is True

    def test_off_kas_the_route_is_not_resolved(self):
        with (
            patch(_LOAD, return_value=_config("claude", default="claude", bundle=False)),
            patch(_KAS_ROUTE) as route,
        ):
            assert kiro_readiness._kas_bundle_turn_sync(None) is False
        route.assert_not_called()

    def test_an_unreadable_answer_keeps_the_kiro_cli_gate(self):
        with patch(_LOAD, side_effect=OSError("nope")):
            assert kiro_readiness._kas_bundle_turn_sync(None) is False

    def test_a_crewmate_pinned_to_kiro_cli_is_not_the_bundle_turn(self):
        """The pin outranks a KAS member backend, as it does in the provider factory."""
        from kiro_crew.crewmate_harness import StartableCrewPin

        pin = StartableCrewPin(crew="ann", stored="kiro", backend="")
        with (
            patch(_LOAD, return_value=_config()),
            patch(_INSTALLED, return_value=object()),
            patch(_PIN, return_value=pin),
        ):
            assert kiro_readiness._kas_bundle_turn_sync(_MEMBER_KEY) is False

    def test_a_crewmate_pinned_to_kas_under_another_member_backend_is_the_bundle_turn(self):
        from kiro_crew.crewmate_harness import StartableCrewPin

        pin = StartableCrewPin(crew="ann", stored="kas", backend="kas")
        with (
            patch(_LOAD, return_value=_config(member_backend="", default="")),
            patch(_INSTALLED, return_value=object()),
            patch(_PIN, return_value=pin),
        ):
            assert kiro_readiness._kas_bundle_turn_sync(_MEMBER_KEY) is True

    def test_the_route_is_judged_on_the_sessions_own_pin(self):
        # The spawn judges rule 2 on the session's own Bot pin, so the route
        # probe is asked about that pin, not the installation's pick.
        with (
            patch(_LOAD, return_value=_config(bundle=False)),
            patch(_KAS_ROUTE, return_value=_relay(crew_auth=False)) as route,
            patch("kiro_crew.crewmate_harness.route_pin", return_value="kiro"),
            patch(_INSTALLED) as inst,
        ):
            assert kiro_readiness._kas_bundle_turn_sync(_MEMBER_KEY) is False
        route.assert_called_once_with("kiro")
        inst.assert_not_called()

    def test_a_pin_that_cannot_start_keeps_the_kiro_cli_gate(self):
        from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable

        with (
            patch(_LOAD, return_value=_config()),
            patch(_INSTALLED, return_value=object()),
            patch(_PIN, side_effect=CrewmateHarnessUnavailable("ann", "goose")),
        ):
            assert kiro_readiness._kas_bundle_turn_sync(_MEMBER_KEY) is False


class TestCrewSigninReady:
    """``kas_crew_signin_ready``: the bundle route AND a credential from Crew's sign-in."""

    @pytest.mark.asyncio
    async def test_a_resolvable_credential_is_ready(self):
        current = AsyncMock(return_value=object())
        with (
            patch.object(kiro_readiness, "_kas_bundle_turn_sync", return_value=True),
            patch(_STORE),
            patch(_PROVIDER, _provider(current)) as provider,
        ):
            assert await kiro_readiness.kas_crew_signin_ready(None) is True
        current.assert_awaited_once()
        # Vault only: an ambient KIRO_API_KEY must not stand in for a sign-in.
        assert provider.call_args.kwargs == {"allow_env_api_key": False}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "exc",
        [NotAuthenticated("none"), RefreshRejected("refused"), RefreshBlocked("blocked")],
    )
    async def test_no_credential_is_not_ready(self, exc):
        with (
            patch.object(kiro_readiness, "_kas_bundle_turn_sync", return_value=True),
            patch(_STORE),
            patch(_PROVIDER, _provider(AsyncMock(side_effect=exc))),
        ):
            assert await kiro_readiness.kas_crew_signin_ready(None) is False

    @pytest.mark.asyncio
    async def test_the_api_key_opt_in_is_ready_with_an_empty_vault(self):
        """``agent.kas_api_key_sign_in``: the engine signs in with the key, not the vault."""
        current = AsyncMock(side_effect=NotAuthenticated("none"))
        with (
            patch.object(kiro_readiness, "_kas_bundle_turn_sync", return_value=True),
            patch.object(kiro_readiness, "_kas_cold_turn_takes_bundle_sync", return_value=True),
            patch("kiro_crew.auth.bridge.api_key_sign_in_applies", return_value=True),
            patch(_STORE),
            patch(_PROVIDER, _provider(current)),
        ):
            assert await kiro_readiness.kas_crew_signin_ready(None) is True
        current.assert_not_called()

    @pytest.mark.asyncio
    async def test_off_the_bundle_route_the_vault_is_not_read(self):
        current = AsyncMock(return_value=object())
        with (
            patch.object(kiro_readiness, "_kas_bundle_turn_sync", return_value=False),
            patch(_PROVIDER, _provider(current)),
        ):
            assert await kiro_readiness.kas_crew_signin_ready(None) is False
        current.assert_not_called()


def _live_sessions(
    acp_backend: str, *, engine_bundle: bool, host_auth: bool = False, spawn_route=None
) -> SimpleNamespace:
    runtime = SimpleNamespace(
        acp_backend=acp_backend,
        _kas_engine_bundle=engine_bundle,
        _kas_host_auth=host_auth,
        kas_spawn_route=spawn_route,
    )
    provider = SimpleNamespace(_runtime=runtime)
    return SimpleNamespace(get_provider=lambda key: provider if key == _MEMBER_KEY else None)


class TestLiveTurnRoute:
    """``live_turn_route``: a live session is judged by the process it runs, not the config."""

    def test_no_key_or_no_session_map_is_a_cold_start(self):
        assert kiro_readiness.live_turn_route(SimpleNamespace(), None) is None
        assert kiro_readiness.live_turn_route(SimpleNamespace(), _MEMBER_KEY) is None

    def test_no_live_provider_is_a_cold_start(self):
        state = SimpleNamespace(sessions=_live_sessions("kas", engine_bundle=True))
        assert kiro_readiness.live_turn_route(state, "dashboard:other") is None

    def test_live_bundle_process(self):
        state = SimpleNamespace(sessions=_live_sessions("kas", engine_bundle=True))
        assert kiro_readiness.live_turn_route(state, _MEMBER_KEY) is True

    @pytest.mark.parametrize(
        ("backend", "bundle"),
        [("", False), ("kas", False)],
        ids=["live-kiro-cli-session", "live-kas-relay-session"],
    )
    def test_live_session_off_the_bundle(self, backend, bundle):
        state = SimpleNamespace(sessions=_live_sessions(backend, engine_bundle=bundle))
        assert kiro_readiness.live_turn_route(state, _MEMBER_KEY) is False

    @pytest.mark.parametrize("bundle", [True, False])
    def test_the_registered_acp_provider_wrapper_is_unwrapped(self, bundle):
        """The session map holds an ``AcpProvider``; its runtime is on ``client``."""
        from kiro_crew.acp.session_provider import AcpSessionProvider
        from kiro_crew.providers.acp import AcpProvider

        inner = object.__new__(AcpSessionProvider)
        inner._runtime = SimpleNamespace(acp_backend="kas", _kas_engine_bundle=bundle)
        wrapper = object.__new__(AcpProvider)
        wrapper._client = inner
        state = SimpleNamespace(
            sessions=SimpleNamespace(get_provider=lambda key: wrapper),
        )
        assert kiro_readiness.live_turn_route(state, _MEMBER_KEY) is bundle

    def test_a_provider_with_no_readable_runtime_keeps_the_gate(self):
        state = SimpleNamespace(
            sessions=SimpleNamespace(get_provider=lambda key: SimpleNamespace())
        )
        assert kiro_readiness.live_turn_route(state, _MEMBER_KEY) is False

    def test_an_unreadable_session_map_keeps_the_gate(self):
        def boom(key):
            raise RuntimeError("closing")

        state = SimpleNamespace(sessions=SimpleNamespace(get_provider=boom))
        assert kiro_readiness.live_turn_route(state, _MEMBER_KEY) is False


class TestLiveRouteSignin:
    """``kas_crew_signin_ready`` with a live route ignores the configured backend."""

    @pytest.mark.asyncio
    async def test_live_route_off_the_bundle_refuses_without_reading_config(self):
        current = AsyncMock(return_value=object())
        with (
            patch.object(kiro_readiness, "_kas_bundle_turn_sync", return_value=True) as cfg,
            patch(_PROVIDER, _provider(current)),
        ):
            assert await kiro_readiness.kas_crew_signin_ready(_MEMBER_KEY, False) is False
        cfg.assert_not_called()
        current.assert_not_called()

    @pytest.mark.asyncio
    async def test_live_bundle_route_still_needs_crew_signin(self):
        current = AsyncMock(return_value=object())
        with (
            patch.object(kiro_readiness, "_kas_bundle_turn_sync", return_value=False) as cfg,
            patch(_STORE),
            patch(_PROVIDER, _provider(current)),
        ):
            assert await kiro_readiness.kas_crew_signin_ready(_MEMBER_KEY, True) is True
        cfg.assert_not_called()
        current.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_live_kiro_cli_session_under_a_kas_default_is_refused(self):
        """A retained kiro-cli session under a KAS-bundle default keeps the 503.

        The default switched to KAS while an idle kiro-cli session stayed alive:
        the rerun reuses that session, so Crew's sign-in cannot authorize it.
        """
        request = _request(_signed_out_service())
        request.app["state"].sessions = _live_sessions("", engine_bundle=False)
        current = AsyncMock(return_value=object())
        with (
            patch(_LOAD, return_value=_config()),
            patch(_INSTALLED, return_value=object()),
            patch(_STORE),
            patch(_PROVIDER, _provider(current)),
        ):
            resp = await kiro_readiness.reject_if_kiro_unverified(
                request, harness_turn=True, session_key=_MEMBER_KEY
            )
        assert resp is not None and resp.status == 503
        assert json.loads(resp.body)["code"] == "kiro_prerequisite_required"
        current.assert_not_called()


_APPLIES = "kiro_crew.auth.bridge.api_key_sign_in_applies"


class TestLiveKeySignIn:
    """A live bundle process signs in as its launch planned, whatever the setting says now."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("keyed", "expect"),
        [(False, False), (True, True), (None, True)],
        ids=["kept-vault-process", "kept-keyed-process", "no-live-process"],
    )
    async def test_a_rerun_that_may_keep_the_live_process_honours_its_launch(self, keyed, expect):
        """A rewind with sub-agents (*live_route* None) may keep the live process: the
        setting judges the cold start, and a kept vault-owned process needs the vault."""
        current = AsyncMock(side_effect=NotAuthenticated("none"))
        with (
            patch.object(kiro_readiness, "_kas_bundle_turn_sync", return_value=True),
            patch.object(kiro_readiness, "_kas_cold_turn_takes_bundle_sync", return_value=True),
            patch(_APPLIES, return_value=True),
            patch(_STORE),
            patch(_PROVIDER, _provider(current)),
        ):
            ready = await kiro_readiness.kas_crew_signin_ready(_MEMBER_KEY, None, live_keyed=keyed)
        assert ready is expect
        assert current.await_count == (0 if expect else 1)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("host_auth", "applies", "passes"),
        [(False, False, True), (True, True, False)],
        ids=["keyed-process-setting-off", "vault-process-setting-on"],
    )
    async def test_regenerate_is_judged_by_the_live_launch(self, host_auth, applies, passes):
        request = _request(_signed_out_service())
        request.app["state"].sessions = _live_sessions(
            "kas", engine_bundle=True, host_auth=host_auth
        )
        current = AsyncMock(side_effect=NotAuthenticated("none"))
        with (
            patch.object(kiro_readiness, "_stored_sign_in_registered", return_value=False),
            patch.object(kiro_readiness, "_machine_configured", return_value=False),
            patch.object(kiro_readiness, "live_kiro_identity", AsyncMock(return_value="fp")),
            patch.object(kiro_readiness, "spawned_under", return_value=True),
            patch(_APPLIES, return_value=applies),
            patch(_STORE),
            patch(_PROVIDER, _provider(current)),
        ):
            resp = await kiro_readiness.reject_if_kiro_unverified(
                request, harness_turn=True, session_key=_MEMBER_KEY
            )
        if passes:
            assert resp is None
            current.assert_not_called()
        else:
            assert resp is not None and resp.status == 503
            assert json.loads(resp.body)["code"] == "kiro_prerequisite_required"
            current.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("alive", "spared", "passes"),
        [(True, True, True), (True, False, False), (False, True, False)],
        ids=["kept", "retired-by-the-identity-sweep", "exited"],
    )
    async def test_a_keyed_process_the_turn_will_not_keep_is_judged_as_its_cold_start(
        self, alive, spared, passes
    ):
        """Its replacement cold-starts, so the setting, now off, decides the key."""
        request = _request(_signed_out_service())
        sessions = _live_sessions("kas", engine_bundle=True, host_auth=False)
        sessions.is_provider_alive = AsyncMock(return_value=alive)
        request.app["state"].sessions = sessions
        current = AsyncMock(side_effect=NotAuthenticated("none"))
        with (
            patch.object(kiro_readiness, "_stored_sign_in_registered", return_value=False),
            patch.object(kiro_readiness, "_machine_configured", return_value=False),
            patch.object(kiro_readiness, "_kas_bundle_turn_sync", return_value=True),
            patch.object(
                kiro_readiness, "live_kiro_identity", AsyncMock(return_value="fp")
            ) as identity,
            patch.object(kiro_readiness, "spawned_under", return_value=spared) as under,
            patch(_APPLIES, return_value=False) as applies,
            patch(_STORE),
            patch(_PROVIDER, _provider(current)),
        ):
            resp = await kiro_readiness.reject_if_kiro_unverified(
                request, harness_turn=True, session_key=_MEMBER_KEY
            )
        if passes:
            assert resp is None
        else:
            assert resp is not None and resp.status == 503
            assert json.loads(resp.body)["code"] == "kiro_prerequisite_required"
        assert applies.called is not passes
        if alive:
            under.assert_called_once_with(sessions.get_provider(_MEMBER_KEY), "fp")
            identity.assert_awaited_once_with(request, fresh=True)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("alive", "live", "dropped", "spared", "passes"),
        [
            (False, "fp", False, False, True),
            (True, "fp", True, False, True),
            (True, "fp", False, False, False),
            (True, "", True, False, False),
            (True, "fp", True, True, False),
        ],
        ids=["exited", "sign-in-gone", "kept", "identity-unreadable", "spared-by-the-sweep"],
    )
    async def test_a_vault_process_the_turn_will_not_keep_is_judged_as_its_cold_start(
        self, alive, live, dropped, spared, passes
    ):
        """After ``kirocrew kas logout`` the vault is empty: a replaced vault-owned process
        cold-starts keyed; a kept one, or one not provably replaced, needs the vault."""
        request = _request(_signed_out_service())
        sessions = _live_sessions("kas", engine_bundle=True, host_auth=True)
        sessions.is_provider_alive = AsyncMock(return_value=alive)
        request.app["state"].sessions = sessions
        current = AsyncMock(side_effect=NotAuthenticated("none"))
        with (
            patch.object(kiro_readiness, "_stored_sign_in_registered", return_value=False),
            patch.object(kiro_readiness, "_machine_configured", return_value=False),
            patch.object(kiro_readiness, "_kas_bundle_turn_sync", return_value=True),
            patch.object(kiro_readiness, "live_kiro_identity", AsyncMock(return_value=live)),
            patch.object(kiro_readiness, "identity_component_dropped", return_value=dropped),
            patch.object(kiro_readiness, "spawned_under", return_value=spared),
            patch.object(kiro_readiness, "_kas_cold_turn_takes_bundle_sync", return_value=True),
            patch(_APPLIES, return_value=True),
            patch(_STORE),
            patch(_PROVIDER, _provider(current)),
        ):
            resp = await kiro_readiness.reject_if_kiro_unverified(
                request, harness_turn=True, session_key=_MEMBER_KEY
            )
        if passes:
            assert resp is None
            current.assert_not_called()
        else:
            assert resp is not None and resp.status == 503
            assert json.loads(resp.body)["code"] == "kiro_prerequisite_required"
            current.assert_awaited_once()


class TestDiscardingRerun:
    """A rerun that discards the live session is judged on the configured route."""

    @pytest.mark.asyncio
    async def test_live_bundle_session_after_the_default_left_the_bundle_is_refused(self):
        """Edit-resend/rewind tear the live bundle process down; the turn cold-starts on kiro-cli."""
        request = _request(_signed_out_service())
        request.app["state"].sessions = _live_sessions("kas", engine_bundle=True)
        current = AsyncMock(return_value=object())
        with (
            patch(_LOAD, return_value=_config(default="", member_backend="")),
            patch(_STORE),
            patch(_PROVIDER, _provider(current)),
        ):
            resp = await kiro_readiness.reject_if_kiro_unverified(
                request, harness_turn=True, session_key=_MEMBER_KEY, turn_reuses_session=False
            )
        assert resp is not None and resp.status == 503
        current.assert_not_called()

    @pytest.mark.asyncio
    async def test_live_kiro_cli_session_under_a_bundle_default_passes(self):
        """The discarded kiro-cli process does not run the turn; the bundle cold start does."""
        request = _request(_signed_out_service())
        request.app["state"].sessions = _live_sessions("", engine_bundle=False)
        current = AsyncMock(return_value=object())
        with (
            patch(_LOAD, return_value=_config()),
            patch(_INSTALLED, return_value=object()),
            patch(_STORE),
            patch(_PROVIDER, _provider(current)),
        ):
            resp = await kiro_readiness.reject_if_kiro_unverified(
                request, harness_turn=True, session_key=_MEMBER_KEY, turn_reuses_session=False
            )
        assert resp is None
        current.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_rerun_that_may_keep_a_live_kiro_cli_process_is_refused(self):
        """A rewind may swap the conversation on the live kiro-cli process, so its sign-out counts."""
        request = _request(_signed_out_service())
        request.app["state"].sessions = _live_sessions("", engine_bundle=False)
        current = AsyncMock(return_value=object())
        with (
            patch(_LOAD, return_value=_config()),
            patch(_INSTALLED, return_value=object()),
            patch(_STORE),
            patch(_PROVIDER, _provider(current)),
        ):
            resp = await kiro_readiness.reject_if_kiro_unverified(
                request,
                harness_turn=True,
                session_key=_MEMBER_KEY,
                turn_reuses_session=False,
                may_keep_live_process=True,
            )
        assert resp is not None and resp.status == 503
        current.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_rerun_that_may_keep_a_live_bundle_process_still_needs_the_bundle_default(self):
        """Keeping the bundle process is fine, but the discard path cold-starts on the configured route."""
        request = _request(_signed_out_service())
        request.app["state"].sessions = _live_sessions("kas", engine_bundle=True, host_auth=True)
        current = AsyncMock(return_value=object())
        with (
            patch(_LOAD, return_value=_config(default="", member_backend="")),
            patch(_STORE),
            patch(_PROVIDER, _provider(current)),
        ):
            resp = await kiro_readiness.reject_if_kiro_unverified(
                request,
                harness_turn=True,
                session_key=_MEMBER_KEY,
                turn_reuses_session=False,
                may_keep_live_process=True,
            )
        assert resp is not None and resp.status == 503
        current.assert_not_called()


class TestGate:
    """``reject_if_kiro_unverified`` consults the Crew sign-in only for a harness turn."""

    @pytest.mark.asyncio
    async def test_harness_turn_passes_on_crew_signin_without_probing_kiro_cli(self):
        service = _signed_out_service()
        ready = AsyncMock(return_value=True)
        with (
            patch.object(kiro_readiness, "kas_crew_signin_ready", ready),
            patch.object(_SignedOutService, "verified_ready", AsyncMock(return_value=False)) as vr,
        ):
            assert (
                await kiro_readiness.reject_if_kiro_unverified(
                    _request(service), harness_turn=True, session_key=_MEMBER_KEY
                )
                is None
            )
        vr.assert_not_called()
        # The session the turn runs on is what the sign-in check judges; with no
        # live session for it, the cold-start route decides (live route None).
        ready.assert_awaited_once_with(
            _MEMBER_KEY, None, config=None, live_keyed=None, fresh=True, pod_refusal=[]
        )

    @pytest.mark.asyncio
    async def test_only_a_turn_that_rewrites_no_history_may_use_a_cached_lend(self):
        """A destructive rerun asks fresh; ``/v1/chat/completions`` may reuse a recent lend."""
        service = _signed_out_service()
        ready = AsyncMock(return_value=True)
        with (
            patch.object(kiro_readiness, "kas_crew_signin_ready", ready),
            patch.object(_SignedOutService, "verified_ready", AsyncMock(return_value=False)),
        ):
            assert (
                await kiro_readiness.reject_if_kiro_unverified(
                    _request(service),
                    harness_turn=True,
                    session_key=_MEMBER_KEY,
                    rewrites_history=False,
                )
                is None
            )
        ready.assert_awaited_once_with(
            _MEMBER_KEY, None, config=None, live_keyed=None, fresh=False, pod_refusal=[]
        )

    @pytest.mark.asyncio
    async def test_harness_turn_without_crew_signin_falls_back_to_kiro_cli(self):
        with patch.object(kiro_readiness, "kas_crew_signin_ready", AsyncMock(return_value=False)):
            resp = await kiro_readiness.reject_if_kiro_unverified(
                _request(_signed_out_service()), harness_turn=True
            )
        assert resp is not None and resp.status == 503
        assert json.loads(resp.body)["code"] == "kiro_prerequisite_required"

    @pytest.mark.asyncio
    async def test_default_caller_never_consults_the_crew_signin(self):
        ready = AsyncMock(return_value=True)
        with patch.object(kiro_readiness, "kas_crew_signin_ready", ready):
            resp = await kiro_readiness.reject_if_kiro_unverified(_request(_signed_out_service()))
        assert resp is not None and resp.status == 503
        ready.assert_not_called()


_SENTINEL_STATUS = 418


def _member_slot() -> SimpleNamespace:
    return SimpleNamespace(key="member-ann", linked_session_key="")


@pytest.mark.parametrize(
    ("module", "handler"),
    [
        (chat_regenerate, chat_regenerate.api_chat_slot_regenerate),
        (chat_regenerate, chat_regenerate.api_chat_slot_edit_resend),
        (chat_rewind, chat_rewind.api_chat_slot_rewind),
    ],
    ids=["regenerate", "edit-resend", "rewind"],
)
@pytest.mark.asyncio
async def test_destructive_reruns_gate_on_the_slots_own_session(module, handler):
    slot = _member_slot()
    gate = AsyncMock(return_value=web.json_response({}, status=_SENTINEL_STATUS))
    with patch.object(module, "reject_if_kiro_unverified", gate):
        resp = await handler(_request(_signed_out_service(), {"member-ann": slot}))
    assert resp.status == _SENTINEL_STATUS
    assert gate.await_args.kwargs.get("harness_turn") is True
    assert gate.await_args.kwargs.get("session_key") == effective_session_key(slot)
    # Edit-resend and rewind discard the live conversation before their turn, so
    # they are judged on the cold-start route; regenerate reuses the live session.
    reuses = gate.await_args.kwargs.get("turn_reuses_session", True)
    assert reuses is (handler is chat_regenerate.api_chat_slot_regenerate)
    # A rewind with sub-agents attached swaps the conversation on the live
    # process instead, so it alone is also judged on that process.
    keeps = gate.await_args.kwargs.get("may_keep_live_process", False)
    assert keeps is (handler is chat_rewind.api_chat_slot_rewind)


@pytest.mark.asyncio
async def test_destructive_rerun_of_an_unknown_slot_gates_on_the_default():
    gate = AsyncMock(return_value=web.json_response({}, status=_SENTINEL_STATUS))
    with patch.object(chat_rewind, "reject_if_kiro_unverified", gate):
        await chat_rewind.api_chat_slot_rewind(_request(_signed_out_service()))
    assert gate.await_args.kwargs.get("session_key") is None


def test_an_unreadable_slot_keeps_the_kiro_cli_gate():
    # A slot whose session cannot be named is not judged as a default-backend
    # session: the Crew sign-in is not consulted for it at all.
    state = SimpleNamespace(_slots={"broken": SimpleNamespace(messages=[])})
    assert kiro_readiness.turn_gate_target(state, "broken") == (False, None)
    assert kiro_readiness.turn_gate_target(SimpleNamespace(), "any") == (False, None)


_COMPLETION = [{"role": "user", "content": "hi"}]


def _completion_request(state, body: dict, app: str = "") -> MagicMock:
    request = MagicMock()
    request.json = AsyncMock(return_value=body)
    request.app = {"state": state, "kiro_prerequisite_service": _signed_out_service()}
    request.get = lambda k, default="": app if k == "app" else default
    request.remote = "127.0.0.1"
    request.path = "/v1/chat/completions"
    return request


def _on_kiro_cli(state) -> None:
    pin_harness_choice(acp_backend=ACP_BACKEND_KIRO)
    state.sessions._cfg = KiroCrewConfig.load()


@pytest.mark.asyncio
async def test_chat_completions_gates_on_the_target_slots_session(state):
    _on_kiro_cli(state)
    slot = state.get_or_create_slot("s1")
    request = _completion_request(state, {"id": "s1", "model": "kiro", "messages": _COMPLETION})
    gate = AsyncMock(return_value=web.json_response({}, status=503))
    with patch.object(openai_compat, "reject_if_kiro_unverified", gate):
        resp = await openai_compat.api_completions(request)
    assert resp.status == 503
    assert json.loads(resp.body)["error"]["code"] == "kiro_prerequisite_required"
    assert gate.await_args.kwargs.get("harness_turn") is True
    assert gate.await_args.kwargs.get("session_key") == effective_session_key(slot)


@pytest.mark.parametrize("present", [True, False], ids=["exists", "absent"])
@pytest.mark.asyncio
async def test_chat_completions_refuses_an_app_before_the_gate_reads_its_target(state, present):
    # An app not authorized for the slot it names is refused before the gate,
    # so the gate's answer cannot tell the app whether the slot exists.
    _on_kiro_cli(state)
    if present:
        state.get_or_create_slot("s1")._app = "other-app"
    request = _completion_request(
        state, {"id": "s1", "model": "kiro", "messages": _COMPLETION}, app="some-app"
    )
    gate = AsyncMock(return_value=web.json_response({}, status=503))
    with (
        patch.object(openai_compat, "turn_gate_target") as target,
        patch.object(openai_compat, "reject_if_kiro_unverified", gate),
    ):
        resp = await openai_compat.api_completions(request)
    assert resp.status == 403
    target.assert_not_called()
    gate.assert_not_awaited()


@pytest.mark.asyncio
async def test_chat_completions_for_a_new_slot_gates_on_its_own_session(state):
    _on_kiro_cli(state)
    request = _completion_request(state, {"model": "kiro", "messages": _COMPLETION})
    gate = AsyncMock(return_value=web.json_response({}, status=503))
    with patch.object(openai_compat, "reject_if_kiro_unverified", gate):
        resp = await openai_compat.api_completions(request)
    assert resp.status == 503
    session_key = gate.await_args.kwargs.get("session_key")
    assert isinstance(session_key, str) and "oai-" in session_key
    # The refused request leaves no ephemeral slot behind.
    assert not [k for k in state._slots if k.startswith("oai-")]


@pytest.mark.asyncio
async def test_api_models_off_the_bundle_route_never_consults_the_crew_signin():
    # Off the bundle route the catalog is kiro-cli's own --list-models output,
    # so a Crew sign-in must not open the spawn path.
    ready = AsyncMock(return_value=True)
    with (
        patch(_ROUTE, return_value=False),
        patch.object(kiro_readiness, "kas_crew_signin_ready", ready),
        patch(_RESOLVE_TARGET, AsyncMock(return_value="/usr/bin/kiro-cli")) as resolve,
    ):
        resp = await agents.api_models(_request(_signed_out_service()))
    assert resp.status == 503
    assert json.loads(resp.body)["code"] == "kiro_prerequisite_required"
    ready.assert_not_called()
    resolve.assert_not_called()


# ── the default relay route, entered through kiro-cli-chat on Crew's vault ─────


def _relay(*, crew_auth: bool):
    from kiro_crew.acp.kas_route import KasRoute

    return KasRoute(bundle=False, crew_auth=crew_auth)


class TestCrewOwnedRelayTurn:
    """``_kas_bundle_turn_sync`` passes a cold relay only when ``kas_route`` marks it ``crew_auth``."""

    def test_a_cold_crew_auth_relay_passes(self):
        with (
            patch(_LOAD, return_value=_config(bundle=False)),
            patch(_KAS_ROUTE, return_value=_relay(crew_auth=True)),
            patch(_INSTALLED) as inst,
        ):
            assert kiro_readiness._kas_bundle_turn_sync(None) is True
        # The relay installs nothing, so the engine record is not read.
        inst.assert_not_called()


class TestRelayRouteFollowsTheSpawnRule:
    """The gate reads the real ``resolve_kas_route`` on a signed-out kiro-cli host.

    A rerun cuts history only when the turn after it is served by Crew's own
    credential; any spawn that goes through kiro-cli's launcher or needs an
    engine install is refused first.
    """

    @pytest.fixture
    def host(self, monkeypatch):
        from kiro_crew.acp import kas_route

        state = {"bin": "/opt/kiro/kiro-cli", "vault": True, "sibling": True, "version": (2, 35, 2)}
        monkeypatch.delenv("KIROCREW_KIRO_BIN", raising=False)
        monkeypatch.setattr(kas_route.sys, "platform", "linux")
        monkeypatch.setattr("kiro_crew.acp.client._resolve_kiro_bin", lambda **k: state["bin"])
        monkeypatch.setattr(
            "kiro_crew.auth.bridge.vault_holds_identity", lambda *a, **k: state["vault"]
        )
        monkeypatch.setattr(
            "kiro_crew.kiro_cli.chat_sibling",
            lambda *a, **k: "/opt/kiro/kiro-cli-chat" if state["sibling"] else None,
        )
        monkeypatch.setattr(
            "kiro_crew.kiro_cli.resolved_kiro_cli_version", lambda b: state["version"]
        )
        # kiro-cli's own store is proven empty, as in the reported repro.
        monkeypatch.setattr(kas_route, "kiro_cli_signed_out", lambda **k: True)
        monkeypatch.setattr(kas_route, "sharing_preview_selects_bundle", lambda **k: False)
        monkeypatch.setattr(
            kas_route,
            "automatic_switch_allowed",
            lambda pin="": pin != kas_route.STORED_BACKEND_KIRO,
        )
        return state

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("change", "env_override", "pin", "expected"),
        [
            ({}, False, "", True),
            ({"sibling": False}, False, "", False),
            ({"sibling": False, "version": None}, False, "", False),
            ({"bin": None}, False, "", False),
            ({}, True, "", False),
            ({}, False, "kiro", False),
            ({"vault": False}, False, "", False),
        ],
        ids=[
            "kiro-cli-chat-on-the-vault",
            "launcher-below-3.0",
            "launcher-version-unreadable",
            "no-kiro-cli-no-engine",
            "operator-kiro-bin",
            "pinned-to-kiro-cli",
            "no-vault-identity",
        ],
    )
    async def test_only_the_crew_owned_relay_passes(
        self, host, monkeypatch, change, env_override, pin, expected
    ):
        host.update(change)
        if env_override:
            monkeypatch.setenv("KIROCREW_KIRO_BIN", "/opt/kiro/kiro-cli")
        current = AsyncMock(return_value=object())
        with (
            patch(_LOAD, return_value=_config(bundle=False)),
            patch("kiro_crew.crewmate_harness.route_pin", return_value=pin),
            # No engine is installed: a bundle route here would install at spawn.
            patch(_INSTALLED, return_value=None),
            patch(_STORE),
            patch(_PROVIDER, _provider(current)),
        ):
            assert await kiro_readiness.kas_crew_signin_ready(None) is expected
        assert current.await_count == (1 if expected else 0)


class TestLiveCrewOwnedRelay:
    """A live KAS relay spawned with ``host_auth`` asks Crew for its credential."""

    @pytest.mark.parametrize("host_auth", [True, False])
    def test_a_live_relay_follows_its_spawn_plan(self, host_auth):
        state = SimpleNamespace(
            sessions=_live_sessions("kas", engine_bundle=False, host_auth=host_auth)
        )
        assert kiro_readiness.live_turn_route(state, _MEMBER_KEY) is host_auth

    def test_host_auth_off_kas_keeps_the_gate(self):
        state = SimpleNamespace(sessions=_live_sessions("", engine_bundle=False, host_auth=True))
        assert kiro_readiness.live_turn_route(state, _MEMBER_KEY) is False

    def test_a_live_launcher_relay_keeps_the_gate(self):
        """A spawn through kiro-cli's launcher started on kiro-cli's sign-in, vault or not."""
        from kiro_crew.acp.kas_route import REASON_KIRO_CLI_LAUNCHER, KasRoute

        launcher = KasRoute(bundle=False, reason=REASON_KIRO_CLI_LAUNCHER, crew_auth=True)
        sessions = _live_sessions("kas", engine_bundle=False, host_auth=True, spawn_route=launcher)
        state = SimpleNamespace(sessions=sessions)
        assert kiro_readiness.live_turn_route(state, _MEMBER_KEY) is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("cold", "expected"), [(True, None), (False, 503)])
    async def test_a_rewind_on_a_live_crew_owned_relay_still_judges_the_cold_route(
        self, cold, expected
    ):
        """The discard path cold-starts, so the configured route must be Crew-owned too."""
        request = _request(_signed_out_service())
        request.app["state"].sessions = _live_sessions("kas", engine_bundle=False, host_auth=True)
        current = AsyncMock(return_value=object())
        with (
            patch.object(kiro_readiness, "_kas_bundle_turn_sync", return_value=cold),
            patch(_STORE),
            patch(_PROVIDER, _provider(current)),
        ):
            resp = await kiro_readiness.reject_if_kiro_unverified(
                request,
                harness_turn=True,
                session_key=_MEMBER_KEY,
                turn_reuses_session=False,
                may_keep_live_process=True,
            )
        assert (resp.status if resp is not None else None) == expected


class TestKeyFirstOnTheRelay:
    """``agent.kas_api_key_first`` hands the key to a bundle spawn only.

    A Crew-owned relay signs in from the vault whatever the setting says
    (``acp/harness/kas.py``), so a cold rerun there still needs the stored sign-in
    to resolve; on the bundle route the key signs the engine in.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("bundle_flag", "route", "expected"),
        [
            (False, _relay(crew_auth=True), False),
            (True, _relay(crew_auth=True), True),
            (False, SimpleNamespace(bundle=True), True),
        ],
        ids=["crew-owned-relay", "bundle-flag", "automatic-bundle"],
    )
    async def test_a_lapsed_vault_blocks_only_the_relay(self, bundle_flag, route, expected):
        current = AsyncMock(side_effect=RefreshRejected("lapsed"))
        with (
            patch(_LOAD, return_value=_config(bundle=bundle_flag)),
            patch(_KAS_ROUTE, return_value=route),
            patch(_INSTALLED, return_value=object()),
            # Key-first on: the setting applies whatever the vault holds.
            patch(_APPLIES, return_value=True),
            patch(_STORE),
            patch(_PROVIDER, _provider(current)),
        ):
            assert await kiro_readiness.kas_crew_signin_ready(None) is expected
        assert current.await_count == (0 if expected else 1)

    def test_an_unreadable_route_needs_the_vault(self):
        with patch(_LOAD, side_effect=OSError("unreadable")):
            assert kiro_readiness._kas_cold_turn_takes_bundle_sync(None) is False

    def test_the_route_pin_is_the_sessions_own(self):
        applied = _config(bundle=False)
        with (
            patch(_LOAD, return_value=_config(bundle=False)),
            patch("kiro_crew.crewmate_harness.route_pin", return_value="kiro") as pin,
            patch(_KAS_ROUTE, return_value=_relay(crew_auth=True)) as route,
        ):
            assert kiro_readiness._kas_cold_turn_takes_bundle_sync(_MEMBER_KEY, applied) is False
        assert pin.call_args.args[0] is applied
        assert pin.call_args.args[1] == _MEMBER_KEY
        route.assert_called_once_with("kiro")
