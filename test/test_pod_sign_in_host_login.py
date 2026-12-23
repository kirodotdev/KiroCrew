"""``pods.sign_in = host_login``: a pod borrows this computer's Kiro Crew sign-in by the
owner's own choice, with the ``pod_host_sign_in`` Feature Preview off.

The owner's choice (``pods.host_login_allowed``) is the consent. Only the machine
owner's own request records it; an app token may switch to ``host_login`` once it is
recorded, and is refused before. The lend's own checks are unchanged and still refuse
every caller they refused (the lend tests in ``test_pod_host_sign_in.py``). The host
half runs on a real unix socket, as in that file.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from pod_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _fake_node_toolchain,
    _isolate_pod_host_state,
    _ready_worktree,
    _systemd_backend,
    requires_posix_pod_lifecycle,
)
from test_pod_host_sign_in import POD, _token, host_socket, in_pod  # noqa: F401
from test_pod_sign_in_routes import _Request

from kiro_crew import pod_host_sign_in as phs
from kiro_crew.apps.core_route_grants import RouteGrant
from kiro_crew.auth.store import TokenStore
from kiro_crew.config.loader_credentials import CRED_POD_KIRO_API_KEY
from kiro_crew.config.sections_pods import PodsConfig, coerce_pod_sign_in
from kiro_crew.dashboard.handlers import agents, kas_login
from kiro_crew.dashboard.handlers import pod_host_sign_in as handler
from kiro_crew.dashboard.handlers import pod_sign_in as routes
from kiro_crew.dashboard.token_auth_paths import _exact_method_bypass
from kiro_crew.pod import runtime as rt
from kiro_crew.pod import sign_in as pod_sign_in
from kiro_crew.pod.config import PodConfig
from kiro_crew.testing.synthetic_credentials import synth

_KEY = "ksk_" + synth(40)

_unix_only = pytest.mark.skipif(
    sys.platform not in ("linux", "darwin"), reason="the host answers on a unix socket only"
)


def _consent(on: bool = True) -> SimpleNamespace:
    """A loaded config whose only lend facts are the preview off and *on* consent."""
    return SimpleNamespace(
        pods=SimpleNamespace(host_login_allowed=on),
        dashboard=SimpleNamespace(feature_previews={}),
    )


class TestTheSetting:
    def test_host_login_is_a_mode_and_the_consent_reads_only_a_real_true(self) -> None:
        assert coerce_pod_sign_in("host_login") == "host_login"
        assert PodsConfig().host_login_allowed is False
        for value in ("true", 1, None, [True]):
            assert PodsConfig.from_raw({"host_login_allowed": value}).host_login_allowed is False
        assert PodsConfig.from_raw({"host_login_allowed": True}).host_login_allowed is True

    def test_the_consent_turns_the_lend_on_but_never_in_lts(self) -> None:
        assert phs.owner_lend_allowed(_consent()) is True
        assert phs.owner_lend_allowed(_consent(False)) is False
        with patch("kiro_crew.edition.is_lts", return_value=True):
            assert phs.owner_lend_allowed(_consent()) is False

    @pytest.mark.parametrize("consent", [True, False])
    def test_token_auth_and_the_live_gate_follow_the_consent_with_the_preview_off(
        self, consent
    ) -> None:
        with (
            patch.object(phs, "live_preview_on", return_value=False),
            patch("kiro_crew.config.live.snapshot", return_value=_consent(consent)),
        ):
            assert phs.live_lend_on() is consent
            assert _exact_method_bypass(phs.TOKEN_ROUTE, "POST") is consent
            assert _exact_method_bypass(phs.TOKEN_ROUTE, "GET") is False

    def test_the_preview_on_path_is_unchanged(self) -> None:
        with (
            patch.object(phs, "live_preview_on", return_value=True),
            patch("kiro_crew.config.live.snapshot", return_value=_consent(False)),
        ):
            assert phs.live_lend_on() is True


@pytest.fixture
def lend_by_consent():
    """The host side with the preview OFF and the owner's consent ON."""
    with (
        patch.object(phs, "live_preview_on", return_value=False),
        patch("kiro_crew.config.live.snapshot", return_value=_consent()),
        patch(
            "kiro_crew.apps.core_route_grants.core_route_grant",
            return_value=RouteGrant(holder="dev-fleet"),
        ),
        patch("kiro_crew.pod.runtime.main_pid", return_value=os.getpid()),
        patch.object(handler, "_this_gateway_is_a_pod", return_value=False),
        patch.object(handler, "_booted_mode", return_value="host_login"),
    ):
        yield


@pytest.fixture
def vault(tmp_path):
    home = tmp_path / "data-home"
    home.mkdir()
    with patch("kiro_crew.auth.bridge.data_home", return_value=home):
        yield home


@_unix_only
@pytest.mark.usefixtures("in_pod")
class TestTheLendAnswersByConsent:
    @pytest.mark.asyncio
    async def test_a_pod_borrows_with_the_preview_off(self, vault, lend_by_consent):
        TokenStore(vault).save(_token(client_secret="host-client-secret"))
        with patch.object(handler, "_audit") as audit:
            answer = await asyncio.to_thread(phs.fetch_answer)
        assert answer["accessToken"] == "host-access-token"
        for secret in ("host-refresh-token", "host-client-secret"):
            assert secret not in repr(answer)
        assert "host-access-token" not in repr(audit.call_args_list)

    @pytest.mark.asyncio
    async def test_without_consent_the_host_answers_not_found(self, vault, lend_by_consent):
        TokenStore(vault).save(_token())
        with patch("kiro_crew.config.live.snapshot", return_value=_consent(False)):
            status, body = await asyncio.to_thread(phs._post, phs.TOKEN_ROUTE, {"pod": POD})
        assert status == 404 and "accessToken" not in (body or {})

    @pytest.mark.asyncio
    async def test_a_process_that_is_not_the_pod_gateway_is_still_refused(
        self, vault, lend_by_consent
    ):
        TokenStore(vault).save(_token())
        with patch("kiro_crew.pod.runtime.main_pid", return_value=os.getpid() + 1):
            status, body = await asyncio.to_thread(phs._post, phs.TOKEN_ROUTE, {"pod": POD})
        assert status == 403 and body.get("code") == "not_pod_gateway"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("booted", ["host", "api_key", "none", None])
    async def test_by_consent_alone_only_a_host_login_pod_borrows(
        self, vault, lend_by_consent, booted
    ):
        # A pod the preview lent to, still running after the preview went off, stops here.
        TokenStore(vault).save(_token())
        with patch.object(handler, "_booted_mode", return_value=booted):
            status, body = await asyncio.to_thread(phs._post, phs.TOKEN_ROUTE, {"pod": POD})
        assert status == 403 and body.get("code") == "not_host_login"
        assert "accessToken" not in body

    @pytest.mark.asyncio
    async def test_no_app_grant_is_still_refused(self, vault, lend_by_consent):
        TokenStore(vault).save(_token())
        with patch("kiro_crew.apps.core_route_grants.core_route_grant", return_value=RouteGrant()):
            status, body = await asyncio.to_thread(phs._post, phs.TOKEN_ROUTE, {"pod": POD})
        assert status == 403 and body.get("code") == "app_not_enabled"


class TestTheSocketForAPod:
    @pytest.fixture
    def host_dashboard_socket(self, short_sock_dir, monkeypatch):
        import socket as socket_mod

        path = short_sock_dir / "dashboard-5476.sock"
        sock = socket_mod.socket(socket_mod.AF_UNIX)
        sock.bind(str(path))
        monkeypatch.setattr("kiro_crew.dashboard.urls.dashboard_socket_path", lambda p: path)
        monkeypatch.setattr(
            "kiro_crew.apps.core_route_grants.core_route_grant",
            lambda route, ns: RouteGrant(holder="dev-fleet"),
        )
        monkeypatch.delenv("KIROCREW_POD", raising=False)
        try:
            yield path
        finally:
            sock.close()

    @_unix_only
    def test_only_a_host_login_pod_gets_the_socket_by_consent(self, host_dashboard_socket):
        with patch.object(phs, "preview_on", return_value=False):
            assert phs.host_socket_for_pod(5476, _consent(), host_login=True) == str(
                host_dashboard_socket
            )
            assert phs.host_socket_for_pod(5476, _consent(), host_login=False) is None
            assert phs.host_socket_for_pod(5476, _consent(False), host_login=True) is None


@pytest.fixture
def owner_home(tmp_path, monkeypatch):
    """A data home, a silent audit log, one app holding the routes' grant."""
    crew = tmp_path / "crew"
    crew.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.delenv(CRED_POD_KIRO_API_KEY, raising=False)
    # A runner the container entrypoint started may carry the launch-ownership marker.
    monkeypatch.delenv("_KIROCREW_LAUNCH_CRED_KEYS", raising=False)
    monkeypatch.setattr(agents, "_config_lock", asyncio.Lock())
    rows: list[dict] = []

    class _Sel:
        def log_api_access(self, **kwargs):
            rows.append(kwargs)

    monkeypatch.setattr(kas_login, "sel", lambda: _Sel())
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: _Sel())
    monkeypatch.setattr(routes, "_app_holds", lambda app, path: app == "dev-fleet")
    monkeypatch.setattr(phs, "host_can_lend", lambda: True)
    monkeypatch.setattr(phs, "lend_grant_held", lambda: True)
    # The boot's own lookup decides: a socket exists, so preview or consent alone decides.
    monkeypatch.setattr(
        phs,
        "host_socket_for_pod",
        lambda port, cfg=None, host_login=False: (
            "/h/dashboard-1.sock"
            if phs.preview_on(cfg) or (host_login and phs.owner_lend_allowed(cfg))
            else None
        ),
    )
    yield SimpleNamespace(path=crew, rows=rows)
    os.environ.pop(CRED_POD_KIRO_API_KEY, None)


def _pods(crew) -> dict:
    path = crew / "config.json"
    return json.loads(path.read_text()).get("pods", {}) if path.exists() else {}


async def _save(body, *, app=""):
    resp = await routes.api_pod_sign_in_save(_Request(body, app=app))
    return resp.status, json.loads(resp.text)


class TestTheRoutes:
    @pytest.mark.asyncio
    async def test_only_the_owner_turns_it_on_and_an_app_switches_after(self, owner_home):
        status, body = await _save({"mode": "host_login"}, app="dev-fleet")
        assert (status, body["code"]) == (403, "host_login_needs_owner")
        assert _pods(owner_home.path) == {}
        status, body = await _save({"mode": "host_login"})
        assert status == 200
        assert _pods(owner_home.path) == {"sign_in": "host_login", "host_login_allowed": True}
        assert body["usable"]["host_login"] is True and body["lend_usable"] is True
        # The app may switch away and back once the owner chose it.
        await _save({"mode": "host", "key": _KEY})
        assert (await _save({"mode": "api_key"}, app="dev-fleet"))[0] == 200
        assert (await _save({"mode": "host_login"}, app="dev-fleet"))[0] == 200
        assert _pods(owner_home.path)["sign_in"] == "host_login"
        assert any(r.get("caller") == "app:dev-fleet" for r in owner_home.rows)

    @pytest.mark.asyncio
    async def test_withdrawing_is_the_owners_and_closes_it_to_the_app(self, owner_home):
        await _save({"mode": "host_login"})
        status, body = await _save({"mode": "host", "host_login_allowed": False}, app="dev-fleet")
        assert (status, body["code"]) == (403, "host_login_needs_owner")
        status, body = await _save({"mode": "host", "host_login_allowed": False})
        assert status == 200 and body["host_login_allowed"] is False
        assert body["usable"]["host_login"] is False
        assert (await _save({"mode": "host_login"}, app="dev-fleet"))[0] == 403
        status, body = await _save({"mode": "host_login", "host_login_allowed": False})
        assert (status, body["code"]) == (400, "invalid_mode")
        status, body = await _save({"mode": "host", "host_login_allowed": True})
        assert (status, body["code"]) == (400, "invalid_host_login_allowed")

    @pytest.mark.asyncio
    async def test_the_owner_withdraws_while_an_override_pins_the_mode(self, owner_home):
        await _save({"mode": "host_login"})
        (owner_home.path / "config.local.json").write_text(
            json.dumps({"pods": {"sign_in": "host_login"}}), encoding="utf-8"
        )
        # host_login stays the mode, so this writes only the consent.
        status, body = await _save({"mode": "host_login", "host_login_allowed": False})
        assert status == 200 and body["host_login_allowed"] is False
        assert _pods(owner_home.path) == {"sign_in": "host_login", "host_login_allowed": False}
        assert body["usable"]["host_login"] is False

    @pytest.mark.asyncio
    async def test_withdrawing_while_api_key_stays_the_mode_needs_no_usable_key(self, owner_home):
        await _save({"mode": "host_login"})
        (owner_home.path / "config.local.json").write_text(
            json.dumps({"pods": {"sign_in": "api_key"}}), encoding="utf-8"
        )
        # The saved key's reference names nothing any more.
        (owner_home.path / ".env").write_text(
            f"{CRED_POD_KIRO_API_KEY}=secret://gone\n", encoding="utf-8"
        )
        status, body = await _save({"mode": "api_key", "host_login_allowed": False})
        assert status == 200, body
        assert _pods(owner_home.path)["host_login_allowed"] is False
        # Switching to api_key still needs one.
        (owner_home.path / "config.local.json").unlink()
        status, body = await _save({"mode": "api_key"})
        assert (status, body["code"]) == (409, "no_key")

    @pytest.mark.asyncio
    async def test_a_key_rotation_that_keeps_host_login_needs_no_host_sign_in(
        self, owner_home, monkeypatch
    ):
        await _save({"mode": "host_login"})
        # The owner signs this computer out, then replaces the key pods pinned to api-key use.
        monkeypatch.setattr(phs, "host_can_lend", lambda: False)
        status, body = await _save({"mode": "host_login", "key": _KEY})
        assert status == 200, body
        assert _KEY in (owner_home.path / ".env").read_text(encoding="utf-8")
        # A rotation after a withdrawal leaves the consent withdrawn.
        monkeypatch.setattr(phs, "host_can_lend", lambda: True)
        assert (await _save({"mode": "host_login", "host_login_allowed": False}))[0] == 200
        status, body = await _save({"mode": "host_login", "key": _KEY})
        assert status == 200 and body["host_login_allowed"] is False
        # Choosing host_login again, with no key, is the owner granting it again.
        status, body = await _save({"mode": "host_login"})
        assert status == 200 and body["host_login_allowed"] is True
        monkeypatch.setattr(phs, "host_can_lend", lambda: False)
        # Choosing host_login from another mode still needs the sign-in.
        assert (await _save({"mode": "host"}))[0] == 200
        status, body = await _save({"mode": "host_login"})
        assert (status, body["code"]) == (409, "host_not_signed_in")

    @pytest.mark.asyncio
    async def test_no_stored_sign_in_or_an_lts_build_refuses(self, owner_home, monkeypatch):
        monkeypatch.setattr(phs, "host_can_lend", lambda: False)
        status, body = await _save({"mode": "host_login"})
        assert (status, body["code"]) == (409, "host_not_signed_in")
        monkeypatch.setattr(phs, "host_can_lend", lambda: True)
        with patch("kiro_crew.edition.is_lts", return_value=True):
            status, body = await _save({"mode": "host_login"})
        assert (status, body["code"]) == (409, "locked")
        assert _pods(owner_home.path) == {}

    @pytest.mark.asyncio
    async def test_host_login_reads_usable_when_the_preview_lends(self, owner_home, monkeypatch):
        # A host_login boot gets the socket from the preview too, with no consent saved.
        monkeypatch.setattr(phs, "preview_on", lambda cfg: True)
        body = json.loads((await routes.api_pod_sign_in_get(_Request())).text)
        assert body["host_login_allowed"] is False
        assert body["usable"]["host_login"] is True and body["lend_usable"] is True

    @pytest.mark.asyncio
    async def test_no_host_socket_reads_the_lend_unusable(self, owner_home, monkeypatch):
        await _save({"mode": "host_login"})
        # No dashboard socket (a Windows gateway, or one serving TCP only).
        monkeypatch.setattr(
            phs, "host_socket_for_pod", lambda port, cfg=None, host_login=False: None
        )
        body = json.loads((await routes.api_pod_sign_in_get(_Request())).text)
        assert body["host_login_allowed"] is True
        assert body["usable"]["host_login"] is False and body["lend_usable"] is False

    @pytest.mark.asyncio
    async def test_the_status_facts_and_that_remove_keeps_host_login(self, owner_home):
        got = await routes.api_pod_sign_in_get(_Request())
        body = json.loads(got.text)
        assert set(body) == {
            "mode",
            "has_key",
            "host_login_allowed",
            "host_signed_in",
            "lend_preview",
            "lend_grant",
            "host_login_locked",
            "lend_usable",
            "usable",
        }
        assert body["usable"] == {"host": False, "api_key": False, "host_login": False}
        assert body["lend_usable"] is False and body["host_signed_in"] is True
        await _save({"mode": "host_login", "key": _KEY})
        resp = await routes.api_pod_sign_in_remove(_Request({}, path="/api/pods/sign-in/remove"))
        body = json.loads(resp.text)
        assert body["mode"] == "host_login" and body["has_key"] is False
        assert _KEY not in resp.text and _KEY not in repr(owner_home.rows)


def _host(tmp_path, *, allowed: bool = True):
    home = tmp_path / "host-crew"
    home.mkdir(exist_ok=True)
    doc = {"pods": {"sign_in": "host_login", "host_login_allowed": allowed}}
    (home / "config.json").write_text(json.dumps(doc), encoding="utf-8")
    return home


class TestTheBoot:
    @pytest.fixture(autouse=True)
    def _lend(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(phs, "lend_grant_held", lambda: True)
        _floor_monkeypatch.setattr(
            phs, "host_socket_for_pod", lambda port, cfg, host_login=False: "/h/dashboard-1.sock"
        )
        _floor_monkeypatch.setattr(phs, "host_can_lend", lambda: True)

    def test_a_host_login_pod_gets_the_socket_and_no_key(self, tmp_path) -> None:
        got = pod_sign_in.resolve({}, str(_host(tmp_path)), live_port=5476)
        assert (got.mode, got.socket, got.problem) == ("host_login", "/h/dashboard-1.sock", "")
        env = {"KIRO_API_KEY": _KEY, phs.SOCKET_ENV: "/other/dashboard-2.sock"}
        pod_sign_in.apply_to_env(env, got)
        assert env == {phs.SOCKET_ENV: "/h/dashboard-1.sock"}

    def test_no_stored_sign_in_starts_signed_out_and_says_so(self, tmp_path, monkeypatch):
        monkeypatch.setattr(phs, "host_can_lend", lambda: False)
        got = pod_sign_in.resolve({}, str(_host(tmp_path)), live_port=5476)
        assert got.problem == "host_not_signed_in"
        assert "kirocrew kas login" in got.note and "no sign-in" in got.note
        # The socket stays, so a later sign-in on the host works without a restart.
        assert got.socket

    def test_without_consent_nothing_signs_the_pod_in(self, tmp_path) -> None:
        got = pod_sign_in.resolve({"SIGN_IN": "host_login"}, str(_host(tmp_path, allowed=False)))
        assert (got.mode, got.socket, got.problem) == ("host_login", "", "not_allowed")
        env = {"KIRO_API_KEY": _KEY, phs.SOCKET_ENV: "/other/dashboard-2.sock"}
        pod_sign_in.apply_to_env(env, got)
        assert env == {}

    def test_an_lts_build_records_locked(self, tmp_path) -> None:
        with patch("kiro_crew.edition.is_lts", return_value=True):
            got = pod_sign_in.resolve({}, str(_host(tmp_path)))
        assert (got.mode, got.problem) == ("host_login", "locked")

    def test_the_cli_flag_and_the_record(self, tmp_path) -> None:
        assert pod_sign_in.from_cli(SimpleNamespace(sign_in="host-login"))[0] == {
            "SIGN_IN": "host_login"
        }
        pod_sign_in.record_applied(tmp_path, "host_login", "host_not_signed_in")
        assert pod_sign_in.applied_mode(tmp_path) == "host_login"
        assert pod_sign_in.applied_problem(tmp_path) == "host_not_signed_in"
        with pytest.raises(ValueError):
            pod_sign_in.record_applied(tmp_path, "host_login", "made_up")

    @requires_posix_pod_lifecycle
    def test_a_real_boot_records_the_problem_for_status(self, tmp_path, monkeypatch, capsys):
        from kiro_crew.pod import cli as pod_cli

        monkeypatch.setattr(phs, "host_can_lend", lambda: False)
        monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "env"))
        monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
        monkeypatch.setenv("KIRO_API_KEY", _KEY)
        c = PodConfig.load()
        rt.pin_checkout(c, "x", _ready_worktree(tmp_path, "x"))
        rt.write_env_file(c, "x", {"HOST_HOME": str(_host(tmp_path)), "SIGN_IN": "host_login"})
        seen: list[dict[str, str]] = []
        monkeypatch.setattr(rt, "derive_port", lambda cfg, n: 7811)
        monkeypatch.setattr(os, "execve", lambda path, argv, e: seen.append(e))
        rt.boot(c, "x")
        assert "KIRO_API_KEY" not in seen[0]
        assert seen[0][phs.SOCKET_ENV] == "/h/dashboard-1.sock"
        assert "no stored Kiro Crew sign-in" in capsys.readouterr().out
        monkeypatch.setattr(rt, "require_backend", lambda: None)
        monkeypatch.setattr(rt, "is_active", lambda cfg, n: False)
        pod_cli._status(c, SimpleNamespace(name="x", json=True))
        row = json.loads(capsys.readouterr().out)
        assert (row["sign_in"], row["sign_in_problem"]) == ("host_login", "host_not_signed_in")
