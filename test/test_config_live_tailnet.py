"""The six ``dashboard.tailscale`` settings that decide tailnet access apply with no restart.

``enabled`` and ``https_port`` move, withdraw or start trusting the tailnet origin;
``trust_identity``, ``allowed_logins``, ``pin_scope`` and ``bind_refresh_chains`` swap
the identity trust token auth judges with. A request keeps the trust it started with,
an open connection the new trust refuses, or one opened from an origin the change
withdrew, is closed, a degraded section keeps the value in force, and the governance
ceiling applies to a live value as to the boot one.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest
from multidict import CIMultiDict
from token_auth_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _make_request,
    clear_nonces,
)

from kiro_crew.config import live
from kiro_crew.config.live import ConfigChange, ConfigDeferred
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.resolution import DEGRADED_TAILSCALE
from kiro_crew.config.schema import requires_restart
from kiro_crew.config.sections_tailnet import ALLOWLIST_NOT_READ_WHOLE_ATTR
from kiro_crew.dashboard import tailnet, tailnet_live, tailnet_live_allowlist
from kiro_crew.dashboard.handlers import tailnet_mobile
from kiro_crew.dashboard.server import _resolve_tailnet_trust
from kiro_crew.dashboard.tailnet import TailnetOriginState, TailnetTrust
from kiro_crew.dashboard.token_auth import generate_token, token_auth_middleware
from kiro_crew.shared_crew import access, access_set
from kiro_crew.testing.wait import default_timeout

_SRC = Path(tailnet_live.__file__).resolve().parents[1]
_HOST = "laptop.tail1234.ts.net"
_YOU = "you@example.com"
_OTHER = "other@example.com"
_OWNER = "owner@example.com"


@pytest.fixture(autouse=True)
def _fresh_access():
    access._reset_setup_paths_for_tests()
    yield
    access._reset_setup_paths_for_tests()


@pytest.fixture()
def _whois(monkeypatch):
    """Answer whois with the login the test names; no real ``tailscale`` runs."""
    monkeypatch.setattr(tailnet, "IS_POSIX", True)
    monkeypatch.setattr(tailnet, "loopback_client_is_daemon", lambda *_a: True)
    tailnet._whois_cache.clear()

    def answer(login: str, node: str = "phone.tail.ts.net") -> None:
        payload = {"Node": {"Name": node}, "UserProfile": {"LoginName": login}}
        monkeypatch.setattr(tailnet, "_run_json_detail", MagicMock(return_value=(payload, False)))
        tailnet._whois_cache.clear()

    yield answer
    tailnet._whois_cache.clear()


def _trust(*logins: str, pin_scope: str = "node") -> TailnetTrust:
    return TailnetTrust(trust_identity=True, allowed_logins=logins, pin_scope=pin_scope)


def _request(*, forwarded: str | None = "100.64.0.5") -> MagicMock:
    """A request that keeps what token auth stores on it, as a real one does."""
    headers = CIMultiDict()
    if forwarded is not None:
        headers.add("X-Forwarded-For", forwarded)
    token = generate_token("tsuser", ttl_seconds=300)  # flake-ok: a token's lifetime, not a wait
    req = _make_request(query={"token": token})
    req.headers = headers
    store: dict[str, object] = {}
    req.__contains__.side_effect = store.__contains__
    req.__getitem__.side_effect = store.__getitem__
    req.__setitem__.side_effect = store.__setitem__
    return req


def _cfg(**tailscale: object) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    for name, value in tailscale.items():
        setattr(cfg.dashboard.tailscale, name, value)
    return cfg


def _change(new: KiroCrewConfig, *paths: str, old: KiroCrewConfig | None = None) -> ConfigChange:
    return ConfigChange(old or KiroCrewConfig(), new, frozenset(paths))


def _resolve_to(trust: TailnetTrust):
    async def resolve(_cfg: KiroCrewConfig, **_kw: object) -> TailnetTrust:
        return trust

    return resolve


class _Gate:
    """A handler that records the trust it sees, before and after the test lets it go."""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.seen: list[TailnetTrust | None] = []

    async def __call__(self, request):
        from aiohttp import web

        self.seen.append(tailnet_live.request_trust(request))
        self.entered.set()
        await self.release.wait()
        self.seen.append(tailnet_live.request_trust(request))
        return web.Response(text="ok")


def test_the_six_settings_are_live() -> None:
    for path in (*tailnet_live.TRUST_PATHS, *tailnet_live.ORIGIN_PATHS):
        assert not requires_restart(path), path


@pytest.mark.asyncio
async def test_a_request_during_the_swap_sees_the_old_or_the_new_trust_never_a_mix(
    _whois,
) -> None:
    _whois(_YOU)
    old, new = _trust(_YOU), _trust(_YOU, _OTHER, pin_scope="login")
    holder = tailnet_live.TailnetTrustHolder(old)
    mw = token_auth_middleware(tailnet_trust=holder)
    gate = _Gate()

    running = asyncio.create_task(mw(_request(), gate))
    await asyncio.wait_for(gate.entered.wait(), default_timeout())
    holder.swap(new)
    later = _Gate()
    later.release.set()
    resp = await asyncio.wait_for(mw(_request(), later), default_timeout())
    gate.release.set()
    first = await asyncio.wait_for(running, default_timeout())

    assert (first.status, resp.status) == (200, 200)
    assert gate.seen == [old, old]
    assert later.seen == [new, new]


@pytest.mark.asyncio
async def test_a_trust_change_is_built_by_the_startup_resolver_with_governance_applied() -> None:
    holder = tailnet_live.TailnetTrustHolder(TailnetTrust())
    cfg = _cfg(trust_identity=True, allowed_logins=[_YOU], pin_scope="login")
    change = _change(
        cfg, "dashboard.tailscale.trust_identity", "dashboard.tailscale.allowed_logins"
    )

    with patch.object(tailnet, "is_governance_pinned_off", return_value=False):
        await tailnet_live.apply_change({}, holder, _resolve_tailnet_trust, change)
    assert holder.current() == _trust(_YOU, pin_scope="login")

    holder.swap(TailnetTrust())
    with patch.object(tailnet, "is_governance_pinned_off", return_value=True):
        await tailnet_live.apply_change({}, holder, _resolve_tailnet_trust, change)
    assert not holder.current().enforces_identity


@pytest.mark.asyncio
@pytest.mark.parametrize("section", ["dashboard", "dashboard.tailscale"])
async def test_a_degraded_section_defers_and_keeps_the_trust_in_force(section: str) -> None:
    kept = _trust(_YOU)
    holder = tailnet_live.TailnetTrustHolder(kept)
    degraded = KiroCrewConfig(_degraded_sections=frozenset({section}))
    change = _change(degraded, "dashboard.tailscale.allowed_logins")

    with pytest.raises(ConfigDeferred):
        await tailnet_live.apply_change({}, holder, _resolve_to(TailnetTrust()), change)
    assert holder.current() is kept


@pytest.mark.asyncio
async def test_an_open_connection_from_a_removed_login_is_closed_and_the_rest_stay(
    _whois,
) -> None:
    holder = tailnet_live.TailnetTrustHolder(_trust(_YOU, _OTHER))
    mw = token_auth_middleware(tailnet_trust=holder)
    kept, removed, local = _Gate(), _Gate(), _Gate()
    kept_req, removed_req, local_req = _request(), _request(), _request(forwarded=None)

    _whois(_YOU)
    tasks = [asyncio.create_task(mw(kept_req, kept))]
    await asyncio.wait_for(kept.entered.wait(), default_timeout())
    _whois(_OTHER)
    tasks.append(asyncio.create_task(mw(removed_req, removed)))
    await asyncio.wait_for(removed.entered.wait(), default_timeout())
    tasks.append(asyncio.create_task(mw(local_req, local)))
    await asyncio.wait_for(local.entered.wait(), default_timeout())

    narrowed = _cfg(trust_identity=True, allowed_logins=[_YOU])
    change = _change(narrowed, "dashboard.tailscale.allowed_logins")
    await tailnet_live.apply_change({}, holder, _resolve_to(_trust(_YOU)), change)

    removed_req.transport.close.assert_called_once()
    kept_req.transport.close.assert_not_called()
    local_req.transport.close.assert_not_called()
    for gate in (kept, removed, local):
        gate.release.set()
    await asyncio.wait_for(asyncio.gather(*tasks), default_timeout())
    assert holder._open == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("blank_entry", [False, True], ids=["clean", "with-a-blank-entry"])
async def test_a_login_removed_live_leaves_the_shared_crew_seed_and_its_connection_closes(
    _whois, _floor_monkeypatch, blank_entry: bool
) -> None:
    """While Shared Crew's access set decides tailnet logins, a removal reaches it at once."""
    _floor_monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    tailnet_live_allowlist.reset_for_tests()
    access_set.reset_for_tests()
    try:
        access_set.install((_YOU, _OTHER), owner_login=_OWNER, owner_user_id="11")
        assert tailnet.login_allowed(_OTHER, ()), "the seed admits the login before the change"
        holder = tailnet_live.TailnetTrustHolder(_trust(_YOU, _OTHER))
        mw = token_auth_middleware(tailnet_trust=holder)
        gate, request = _Gate(), _request()
        _whois(_OTHER)
        task = asyncio.create_task(mw(request, gate))
        await asyncio.wait_for(gate.entered.wait(), default_timeout())

        narrowed = _cfg(trust_identity=True, allowed_logins=[_YOU])
        if blank_entry:
            # What the loader reads from ``[you, ""]``: the blank entry dropped, flagged.
            narrowed._read_degraded_sections = frozenset({DEGRADED_TAILSCALE})
            narrowed._read_whole_discards = frozenset()
        change = _change(narrowed, "dashboard.tailscale.allowed_logins")
        await tailnet_live.apply_change({}, holder, _resolve_to(_trust(_YOU)), change)

        assert not tailnet.login_allowed(_OTHER, ()), "the removed login left the seed"
        assert tailnet.login_allowed(_YOU, ()) and tailnet.login_allowed(_OWNER, ())
        stored = [_YOU, _OTHER] if blank_entry else [_YOU]
        assert sorted(access_set.view()["seeded"]) == sorted(stored)
        request.transport.close.assert_called_once()
        gate.release.set()
        await asyncio.wait_for(task, default_timeout())
    finally:
        tailnet_live_allowlist.reset_for_tests()
        access_set.reset_for_tests()


@pytest.mark.asyncio
async def test_an_unreadable_list_denies_the_seed_live_and_never_writes_it(
    _floor_monkeypatch,
) -> None:
    """A list that reads as empty (a string, say) refuses seed logins but keeps them stored."""
    _floor_monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    tailnet_live_allowlist.reset_for_tests()
    access_set.reset_for_tests()
    try:
        access_set.install((_YOU, _OTHER), owner_login=_OWNER, owner_user_id="11")
        holder = tailnet_live.TailnetTrustHolder(_trust(_YOU, _OTHER))

        unreadable = _cfg(trust_identity=True, allowed_logins=[])
        unreadable._read_degraded_sections = frozenset({DEGRADED_TAILSCALE})
        unreadable._read_whole_discards = frozenset()
        change = _change(unreadable, "dashboard.tailscale.allowed_logins")
        await tailnet_live.apply_change({}, holder, _resolve_to(_trust()), change)

        assert not tailnet.login_allowed(_YOU, ()) and not tailnet.login_allowed(_OTHER, ())
        assert tailnet.login_allowed(_OWNER, ()), "the owner is admitted throughout"
        assert sorted(access_set.view()["seeded"]) == sorted([_YOU, _OTHER]), "nothing written"

        repaired = _cfg(trust_identity=True, allowed_logins=[_YOU, _OTHER])
        change = _change(repaired, "dashboard.tailscale.allowed_logins", old=unreadable)
        await tailnet_live.apply_change({}, holder, _resolve_to(_trust(_YOU, _OTHER)), change)

        assert tailnet.login_allowed(_YOU, ()) and tailnet.login_allowed(_OTHER, ())
    finally:
        tailnet_live_allowlist.reset_for_tests()
        access_set.reset_for_tests()


@pytest.mark.asyncio
async def test_with_trust_off_a_list_that_did_not_read_whole_denies_what_it_drops(
    _floor_monkeypatch,
) -> None:
    """Identity trust off and a blank entry: the dropped login is refused, nothing is written."""
    _floor_monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    tailnet_live_allowlist.reset_for_tests()
    access_set.reset_for_tests()
    try:
        access_set.install((_YOU, _OTHER), owner_login=_OWNER, owner_user_id="11")
        holder = tailnet_live.TailnetTrustHolder(TailnetTrust(trust_identity=False))
        resolve = _resolve_to(TailnetTrust(trust_identity=False))

        unread = _cfg(trust_identity=False, allowed_logins=[_YOU])
        setattr(unread.dashboard.tailscale, ALLOWLIST_NOT_READ_WHOLE_ATTR, True)
        await tailnet_live.apply_change(
            {}, holder, resolve, _change(unread, "dashboard.tailscale.allowed_logins")
        )

        assert sorted(access_set.view()["seeded"]) == sorted([_YOU, _OTHER]), "nothing written"
        assert tailnet.login_allowed(_YOU, ()) and not tailnet.login_allowed(_OTHER, ())

        repaired = _cfg(trust_identity=False, allowed_logins=[_YOU, _OTHER])
        await tailnet_live.apply_change(
            {}, holder, resolve, _change(repaired, "dashboard.tailscale.allowed_logins")
        )
        assert tailnet.login_allowed(_OTHER, ()), "the repair admits again"
    finally:
        tailnet_live_allowlist.reset_for_tests()
        access_set.reset_for_tests()


def _origin_app(*, host: str = _HOST, https_port: int = 443, extra: frozenset[str] = frozenset()):
    state = TailnetOriginState(host=host, https_port=https_port, load_enabled=lambda: True)
    allowed = set(extra)
    if host:
        allowed.add(tailnet.tailnet_https_origin(host, https_port))
    return {tailnet._ORIGIN_RUNTIME_STATE_KEY: state, "allowed_origins": allowed}, state, allowed


@pytest.mark.asyncio
async def test_turning_access_off_withdraws_the_origin() -> None:
    app, state, allowed = _origin_app(extra=frozenset({"http://127.0.0.1:5476"}))
    holder = tailnet_live.TailnetTrustHolder(TailnetTrust())
    change = _change(_cfg(enabled=False), "dashboard.tailscale.enabled", old=_cfg(enabled=True))

    await tailnet_live.apply_change(app, holder, _resolve_to(TailnetTrust()), change)

    assert allowed == {"http://127.0.0.1:5476"}
    assert state.host == ""
    assert tailnet.running_tailnet_origin(app) == ("", 0)


@pytest.mark.asyncio
async def test_turning_access_off_keeps_an_origin_the_dashboard_url_also_names() -> None:
    origin = tailnet.tailnet_https_origin(_HOST, 443)
    app, _state, allowed = _origin_app()
    cfg = _cfg(enabled=False)
    cfg.dashboard.url = origin + "/"
    change = _change(cfg, "dashboard.tailscale.enabled", old=_cfg(enabled=True))

    await tailnet_live.apply_change(
        app, tailnet_live.TailnetTrustHolder(TailnetTrust()), _resolve_to(TailnetTrust()), change
    )

    assert origin in allowed


@pytest.mark.asyncio
async def test_a_moved_https_port_moves_the_trusted_origin() -> None:
    app, state, allowed = _origin_app()
    change = _change(_cfg(enabled=True, https_port=8443), "dashboard.tailscale.https_port")

    with patch.object(tailnet, "is_governance_pinned_off", return_value=False):
        await tailnet_live.apply_change(
            app,
            tailnet_live.TailnetTrustHolder(TailnetTrust()),
            _resolve_to(TailnetTrust()),
            change,
        )

    assert allowed == {tailnet.tailnet_https_origin(_HOST, 8443)}
    assert (state.host, state.https_port) == (_HOST, 8443)


def _open_from(
    holder: tailnet_live.TailnetTrustHolder, stack: contextlib.ExitStack, **headers: str
) -> MagicMock:
    """An open request *holder* counts, carrying *headers* (``Origin``, ``Host``)."""
    req = MagicMock()
    req.headers = CIMultiDict(headers)
    stack.enter_context(holder.holding(req))
    return req


@pytest.mark.asyncio
async def test_turning_access_off_closes_what_was_opened_from_the_origin() -> None:
    """A socket or a stream from the withdrawn origin does not stay open past the change."""
    origin = tailnet.tailnet_https_origin(_HOST, 443)
    app, _state, _allowed = _origin_app(extra=frozenset({"http://127.0.0.1:5476"}))
    holder = tailnet_live.TailnetTrustHolder(TailnetTrust())
    with contextlib.ExitStack() as stack:
        socket = _open_from(holder, stack, Origin=origin, Host=_HOST)
        stream = _open_from(holder, stack, Host=_HOST)
        local = _open_from(holder, stack, Origin="http://127.0.0.1:5476", Host="127.0.0.1:5476")
        change = _change(_cfg(enabled=False), "dashboard.tailscale.enabled", old=_cfg(enabled=True))
        await tailnet_live.apply_change(app, holder, _resolve_to(TailnetTrust()), change)

    socket.transport.close.assert_called_once()
    stream.transport.close.assert_called_once()
    local.transport.close.assert_not_called()


@pytest.mark.asyncio
async def test_a_moved_https_port_closes_the_sockets_of_the_old_origin_only() -> None:
    """The host stays trusted, so a stream that sent no ``Origin`` is admitted again anyway."""
    app, _state, _allowed = _origin_app()
    holder = tailnet_live.TailnetTrustHolder(TailnetTrust())
    with contextlib.ExitStack() as stack:
        socket = _open_from(holder, stack, Origin=tailnet.tailnet_https_origin(_HOST, 443))
        stream = _open_from(holder, stack, Host=_HOST)
        change = _change(_cfg(enabled=True, https_port=8443), "dashboard.tailscale.https_port")
        with patch.object(tailnet, "is_governance_pinned_off", return_value=False):
            await tailnet_live.apply_change(app, holder, _resolve_to(TailnetTrust()), change)

    socket.transport.close.assert_called_once()
    stream.transport.close.assert_not_called()


@pytest.mark.asyncio
async def test_turning_access_on_trusts_the_origin_before_the_save_answers() -> None:
    app, state, allowed = _origin_app(host="")
    change = _change(_cfg(enabled=True), "dashboard.tailscale.enabled")

    with (
        patch.object(tailnet, "is_governance_pinned_off", return_value=False),
        patch.object(tailnet, "self_dns_name", return_value=_HOST),
        patch.object(access, "renote_tailnet") as renote,
    ):
        await tailnet_live.apply_change(
            app,
            tailnet_live.TailnetTrustHolder(TailnetTrust()),
            _resolve_to(TailnetTrust()),
            change,
        )

    assert allowed == {tailnet.tailnet_https_origin(_HOST, 443)}
    assert state.host == _HOST and state.task is None
    assert renote.call_args.kwargs["host"] == _HOST


@pytest.mark.asyncio
async def test_turning_access_on_before_the_daemon_is_ready_retries_in_the_background() -> None:
    app, state, allowed = _origin_app(host="")
    change = _change(_cfg(enabled=True), "dashboard.tailscale.enabled")

    with (
        patch.object(tailnet, "is_governance_pinned_off", return_value=False),
        patch.object(tailnet, "self_dns_name", return_value=None),
    ):
        await tailnet_live.apply_change(
            app,
            tailnet_live.TailnetTrustHolder(TailnetTrust()),
            _resolve_to(TailnetTrust()),
            change,
        )
        assert state.task is not None and not state.task.done()
        assert allowed == set()
        await tailnet._stop_origin_recovery(app)
    assert state.task is None


def test_renote_follows_the_settings_and_keeps_what_start_recorded() -> None:
    access.renote_tailnet(
        enabled=True, host=_HOST, identity_trust=True, identity_config_unreadable=False
    )
    assert access.setup_paths_dict()["tailscale"]["state"] == "unavailable"

    access.note_tailnet(enabled=False, host="", loopback_only=True, proof_gap=None)
    access.note_proof_gap("")
    access.renote_tailnet(
        enabled=True, host=_HOST, identity_trust=True, identity_config_unreadable=False
    )

    assert access.setup_paths_dict()["tailscale"]["state"] == "available"
    assert access.forwarded_attribution() == access.ForwardedAttribution()


def test_mobile_setup_asks_about_the_trust_in_force_not_the_one_its_request_holds() -> None:
    holder = tailnet_live.TailnetTrustHolder(TailnetTrust())
    request = _request(forwarded=None)
    request.app = {tailnet_live.TRUST_APP_KEY: holder}
    assert tailnet_live.request_trust(request) == TailnetTrust()

    holder.swap(_trust(_YOU))

    assert tailnet_live.request_trust(request) == TailnetTrust()
    assert tailnet_mobile._running_tailnet_trust_ready(request, _YOU)


def test_no_module_reads_the_trust_off_the_app_but_tailnet_live() -> None:
    """Token auth and its handlers judge by ``request_trust``; only boot writes the key."""
    readers = []
    for path in _SRC.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if path.name == "tailnet_live.py" or tailnet_live.TRUST_APP_KEY not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Constant) and node.value == tailnet_live.TRUST_APP_KEY:
                readers.append(path.relative_to(_SRC).as_posix())
    assert readers == ["dashboard/first_stage.py"]


@pytest.mark.asyncio
@pytest.mark.parametrize("watching", [True, False])
async def test_an_invite_that_turns_trust_on_asks_for_a_restart_only_with_no_watcher(
    tmp_path, watching: bool
) -> None:
    from kiro_crew.shared_crew import tailscale_allowlist, tailscale_invites

    cfg_path = tmp_path / "config.json"
    cfg_path.write_text("{}", encoding="utf-8")
    applied = AsyncMock()
    with (
        patch("kiro_crew.config.loader.config_path", return_value=cfg_path),
        patch.object(tailscale_invites, "daemon_self_reader", return_value=None),
        patch("kiro_crew.dashboard.handlers.core._hot_apply_after_write", applied),
        patch.object(live.ConfigWatch, "started", new_callable=PropertyMock, return_value=watching),
    ):
        restart = await tailscale_allowlist.write(_OTHER, add=True)

    assert restart is not watching
    applied.assert_awaited_once()
    saved = json.loads(cfg_path.read_text(encoding="utf-8"))["dashboard"]["tailscale"]
    assert (saved["enabled"], saved["trust_identity"], saved["allowed_logins"]) == (
        True,
        True,
        [_OTHER],
    )
