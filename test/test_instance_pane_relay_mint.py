"""The pane-relay mint route's refusals (RFC rfc-remote-crew-pane-relay, Phase 1a).

Minting a pane-relay capability is owner-only, refused while the
``instances.pane_relay`` setting is off, and refused unless the instance's
forward is up. These are the exit criteria the RFC names for the mint half of
Phase 1a; each is asserted on the route's own answer.

The handler and its route are new in this change, so on the base these imports
raise. Each test resolves the handler through ``_mint`` and turns an absent
handler into an assertion failure (``status == 0``), so the proof is an assertion
difference, not a collection error.
"""

from __future__ import annotations

import asyncio
import types

import pytest
from instances_helpers import _body, _enable, _FakeReq, _State


def _mint(state, monkeypatch, tmp_path, *, user="owner", pane_relay=True, query=None):
    """Call the mint handler and return (status, body). An absent handler (the
    base, before this change) answers (0, {}) so a test asserts a status
    difference rather than raising at import."""
    _enable(tmp_path, monkeypatch, pane_relay=pane_relay)
    try:
        from kiro_crew.dashboard.instance_pane_relay import (
            api_instances_pane_relay,
            init_store,
        )
    except (ImportError, AttributeError):
        return 0, {}

    req = _FakeReq(state, match={"id": "cdd2"}, user=user, query=query)
    # The store is attached while the dashboard app is built; a fake app inits it
    # the same way rather than relying on a lazy create.
    init_store(req.app)
    resp = asyncio.run(api_instances_pane_relay(req))
    return resp.status, _body(resp)


class _ConnectedForward:
    """Manager stub whose one instance reports a live, connected forward."""

    def __init__(
        self, *, connected=True, local_port=53900, remote_version=None, relay_protocol=True
    ):
        from kiro_crew import __version__

        self._connected = connected
        self._local_port = local_port
        self._relay_protocol = relay_protocol
        self._remote_version = __version__ if remote_version is None else remote_version

    async def peer_capability(self, instance_id, path):
        from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_PROTOCOL

        assert path == "/api/version"
        if self._remote_version == "":
            return False, {"code": "capability_peer_too_old"}
        reply = {"version": self._remote_version}
        if self._relay_protocol is True:
            reply["pane_relay_protocol"] = PANE_RELAY_PROTOCOL
        elif self._relay_protocol is not False:
            # Any other value is what the remote reports, verbatim.
            reply["pane_relay_protocol"] = self._relay_protocol
        return True, reply

    def status(self, instance_id):
        from kiro_crew.instances.ssh_tunnel_manager import TunnelState, TunnelStatus

        if instance_id != "cdd2":
            return None
        return TunnelStatus(
            instance_id=instance_id,
            state=TunnelState.CONNECTED if self._connected else TunnelState.DISCONNECTED,
            local_port=self._local_port if self._connected else 0,
            connected_at=1234.5,
        )


def _state(**kw):
    return _State(registry=types.SimpleNamespace(), manager=_ConnectedForward(**kw))


def test_owner_with_forward_up_mints_a_capability(tmp_path, monkeypatch):
    status, body = _mint(_state(), monkeypatch, tmp_path)

    assert status == 200, body
    # The secret is delivered, and its lifetime bounds travel with it.
    assert body.get("capability")
    assert body.get("expires_in_secs") == 15 * 60
    assert body.get("hard_expires_in_secs") == 60 * 60


def test_a_remote_of_the_same_version_without_the_relay_protocol_is_refused(tmp_path, monkeypatch):
    status, body = _mint(_state(relay_protocol=False), monkeypatch, tmp_path)
    assert status == 409 and body.get("code") == "pane_relay_remote_unsupported", body


def test_an_oversized_pane_slot_is_refused_before_it_is_kept(tmp_path, monkeypatch):
    from kiro_crew.dashboard.instance_pane_relay import PANE_SLOT_MAX_CHARS

    status, body = _mint(
        _state(), monkeypatch, tmp_path, query={"pane_slot": "x" * (PANE_SLOT_MAX_CHARS + 1)}
    )
    assert status == 400 and body.get("code") == "pane_slot_too_long", body
    status, _body_ok = _mint(_state(), monkeypatch, tmp_path, query={"pane_slot": "slot-1"})
    assert status == 200


def test_the_minted_capability_response_is_not_cacheable(tmp_path, monkeypatch):
    # The response body carries a bearer secret, so it must not be retained by the
    # browser or an intermediary cache. Fails on main by assertion (no such route).
    from kiro_crew.dashboard.instance_pane_relay import (
        api_instances_pane_relay,
        init_store,
    )

    _enable(tmp_path, monkeypatch, pane_relay=True)
    req = _FakeReq(_state(), match={"id": "cdd2"}, user="owner")
    init_store(req.app)
    resp = asyncio.run(api_instances_pane_relay(req))
    assert resp.status == 200
    assert resp.headers.get("Cache-Control") == "no-store"


def _renew_request(tmp_path, monkeypatch, renew_state, *, generation=1234.5):
    """A capability minted against the stub forward (port 53900, generation
    *generation*) for the request's own peer, and a renew request for it whose
    manager is *renew_state*'s."""
    from kiro_crew.dashboard.instance_pane_relay import (
        PANE_CAPABILITY_STORE_KEY,
        _mint_peer_key,
        init_store,
    )

    _enable(tmp_path, monkeypatch, pane_relay=True)
    req0 = _FakeReq(_state(), match={"id": "cdd2"}, user="owner")
    store = init_store(req0.app)
    cap = store.mint(
        instance_id="cdd2",
        forward_generation=generation,
        forward_port=53900,
        pane_slot="",
        peer=asyncio.run(_mint_peer_key(req0)),
    )
    req = _FakeReq(renew_state, match={"id": "cdd2"}, user="owner", body={"capability": cap})
    req.app[PANE_CAPABILITY_STORE_KEY] = store  # reuse the store the cap lives in
    return store, cap, req


def test_renew_after_a_same_port_reconnect_is_a_plain_404(tmp_path, monkeypatch):
    # A same-port self-heal keeps local_port and changes connected_at. Every relayed
    # request already refuses the old capability then, so renewal must refuse it too
    # (the hook falls back to a fresh mint) instead of extending a dead binding.
    from kiro_crew.dashboard.instance_pane_relay import api_instances_pane_relay_renew

    store, cap, req = _renew_request(tmp_path, monkeypatch, _state(), generation=1000.0)
    before = store.lookup(cap)
    resp = asyncio.run(api_instances_pane_relay_renew(req))
    assert resp.status == 404
    assert store.lookup(cap).expires_at == before.expires_at, "a refused renew must not extend"


def test_renew_returns_the_same_capability_with_real_lifetimes(tmp_path, monkeypatch):
    # Renewal extends the capability IN PLACE: the loaded pane's every request path
    # carries the secret, so the route must hand the SAME one back (a new secret would
    # 404 the pane using it and make the dashboard navigate the live iframe). The
    # reported soft lifetime never exceeds the remaining hard lifetime.
    from kiro_crew.dashboard.instance_pane_relay import api_instances_pane_relay_renew

    store, cap, req = _renew_request(tmp_path, monkeypatch, _state())
    resp = asyncio.run(api_instances_pane_relay_renew(req))
    assert resp.status == 200
    b = _body(resp)
    assert b["capability"] == cap, "renewal must not change the secret the pane is using"
    assert 0 < b["expires_in_secs"] <= b["hard_expires_in_secs"]
    assert resp.headers.get("Cache-Control") == "no-store"
    assert store.lookup(cap) is not None
    assert len(store) == 1


@pytest.mark.parametrize("unknown", ["nope", "\ud800"], ids=["ascii", "lone-surrogate"])
def test_renew_of_an_unknown_capability_is_a_plain_404(tmp_path, monkeypatch, unknown):
    from kiro_crew.dashboard.instance_pane_relay import (
        PANE_CAPABILITY_STORE_KEY,
        api_instances_pane_relay_renew,
        init_store,
    )

    _enable(tmp_path, monkeypatch, pane_relay=True)
    req0 = _FakeReq(_state(), match={"id": "cdd2"}, user="owner")
    store = init_store(req0.app)
    req = _FakeReq(_state(), match={"id": "cdd2"}, user="owner", body={"capability": unknown})
    req.app[PANE_CAPABILITY_STORE_KEY] = store
    resp = asyncio.run(api_instances_pane_relay_renew(req))
    assert resp.status == 404


def test_non_owner_mint_is_refused(tmp_path, monkeypatch):
    status, body = _mint(_state(), monkeypatch, tmp_path, user="not-the-owner")

    # Owner-only: an authenticated non-owner never mints.
    assert status == 403, body
    assert not body.get("capability")


def test_unauthenticated_mint_is_refused(tmp_path, monkeypatch):
    status, body = _mint(_state(), monkeypatch, tmp_path, user=None)

    assert status == 401, body
    assert not body.get("capability")


def test_mint_refused_while_the_setting_is_off(tmp_path, monkeypatch):
    status, body = _mint(_state(), monkeypatch, tmp_path, pane_relay=False)

    # Default-off: while the relay is off nothing is minted.
    assert status == 403, body
    assert body.get("code") == "pane_relay_disabled"
    assert not body.get("capability")


def test_mint_refused_when_the_forward_is_down(tmp_path, monkeypatch):
    status, body = _mint(_state(connected=False), monkeypatch, tmp_path)

    assert status == 409, body
    assert body.get("code") == "forward_down"
    assert not body.get("capability")


@pytest.mark.parametrize("remote_version", ["0.0.1", ""])
def test_mint_refused_for_a_remote_on_another_version(tmp_path, monkeypatch, remote_version):
    # The relayed pane runs the REMOTE's bundle; one without the opaque-origin
    # guards cannot mount in the relay sandbox, so an older or unknown remote is
    # refused rather than relayed into a blank pane.
    status, body = _mint(_state(remote_version=remote_version), monkeypatch, tmp_path)

    assert status == 409, body
    assert body.get("code") == "pane_relay_remote_unsupported"
    assert not body.get("capability")


# One Insider release reports two spellings: the desktop app's bundled gateway the
# tag's ("0.16.0-rc.1"), the CLI wheel the PEP 440 one the release workflow gives
# it ("0.16.0rc1"). The mint reads both as that one release, in either direction.
@pytest.mark.parametrize(
    ("hub_version", "remote_version"),
    [("0.16.0-rc.1", "0.16.0rc1"), ("0.16.0rc1", "0.16.0-rc.1")],
)
def test_the_desktop_and_wheel_spellings_of_one_release_mint(
    tmp_path, monkeypatch, hub_version, remote_version
):
    import kiro_crew

    monkeypatch.setattr(kiro_crew, "__version__", hub_version)
    status, body = _mint(_state(remote_version=remote_version), monkeypatch, tmp_path)

    assert status == 200, body
    assert body.get("capability")


@pytest.mark.parametrize(
    ("hub_version", "remote_version"),
    [
        ("0.16.0-rc.1", "0.16.0rc2"),  # another RC of the same base
        ("0.16.0rc2", "0.16.0-rc.1"),
        ("0.16.0-rc.1", "0.16.1rc1"),  # another patch
        ("0.16.0-rc.1", "0.17.0rc1"),  # another base
        ("0.16.0-rc.1", "0.16.0"),  # an RC against its stable
        ("0.16.0", "0.16.0rc1"),
        ("0.16.0-rc.1", "0.16.0-insider.1"),  # two desktop spellings must be equal
        ("0.16.0-rc.1", ""),  # the remote's version could not be read
    ],
)
def test_a_remote_on_another_release_is_still_refused(
    tmp_path, monkeypatch, hub_version, remote_version
):
    import kiro_crew

    monkeypatch.setattr(kiro_crew, "__version__", hub_version)
    status, body, events = _mint_capturing_audit(
        _state(remote_version=remote_version), monkeypatch, tmp_path
    )

    assert status == 409, body
    assert body.get("code") == "pane_relay_remote_unsupported"
    assert body.get("error") == "the remote crew runs another version; update it to use the relay"
    assert not body.get("capability")
    assert ("denied", "remote version") in [(o, k.get("error")) for o, k in events], events


@pytest.mark.parametrize("relay_protocol", [False, "other"])
def test_the_spelling_pair_without_this_hubs_relay_protocol_is_refused(
    tmp_path, monkeypatch, relay_protocol
):
    import kiro_crew
    from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_PROTOCOL

    if relay_protocol == "other":
        relay_protocol = PANE_RELAY_PROTOCOL + 1
    monkeypatch.setattr(kiro_crew, "__version__", "0.16.0-rc.1")
    status, body = _mint(
        _state(remote_version="0.16.0rc1", relay_protocol=relay_protocol), monkeypatch, tmp_path
    )

    assert status == 409 and body.get("code") == "pane_relay_remote_unsupported", body
    assert not body.get("capability")


def test_the_setting_defaults_to_off():
    # The dataclass default, not just a test-written config, is off: the relay
    # ships dark. A later slice flips it only under an explicit opt-in.
    try:
        from kiro_crew.config.integration_sections import InstancesConfig
    except (ImportError, AttributeError):
        InstancesConfig = None
    assert InstancesConfig is not None
    assert getattr(InstancesConfig(), "pane_relay", None) is False


def test_the_mint_route_is_registered():
    # Prove the POST route exists, not just the handler: a handler with no route
    # mints nothing. Register the connection routes onto a bare app and read the
    # route table the dashboard builds.
    from aiohttp import web

    from kiro_crew.dashboard.routes import connections

    app = web.Application()
    connections.register(app)
    registered = {
        (r.method, r.resource.canonical) for r in app.router.routes() if r.resource is not None
    }
    assert ("POST", "/api/instances/{id}/pane-relay") in registered


def _mint_capturing_audit(state, monkeypatch, tmp_path, **kw):
    """Run the mint with its SEL audit captured; returns (status, body, events)
    where events is a list of (outcome, kwargs) carrying every audit argument.
    An absent handler answers (0, {}, []) so a test asserts by difference, not by
    raising."""
    _enable(tmp_path, monkeypatch, pane_relay=kw.pop("pane_relay", True))
    try:
        from kiro_crew.dashboard import instance_pane_relay as mod
    except (ImportError, AttributeError):
        return 0, {}, []
    events: list = []
    monkeypatch.setattr(mod, "_audit", lambda op, outcome, **k: events.append((outcome, dict(k))))
    req = _FakeReq(state, match={"id": "cdd2"}, user=kw.pop("user", "owner"))
    mod.init_store(req.app)
    resp = asyncio.run(mod.api_instances_pane_relay(req))
    return resp.status, _body(resp), events


def _no_capability_in(events, body):
    """No audit event carries the minted capability -- the bearer secret must
    never land in the SEL record."""
    capability = body.get("capability")
    if not capability:
        return True
    return all(capability not in repr(ev) for ev in events)


def test_a_successful_mint_is_audited(tmp_path, monkeypatch):
    status, body, events = _mint_capturing_audit(_state(), monkeypatch, tmp_path)

    assert status == 200
    # An audit reviewer sees that a pane capability was minted, named by instance.
    successes = [kw for outcome, kw in events if outcome == "success"]
    assert successes, events
    assert successes[0].get("request_id") == "cdd2"
    assert _no_capability_in(events, body)


def test_the_default_off_refusal_is_audited(tmp_path, monkeypatch):
    status, body, events = _mint_capturing_audit(_state(), monkeypatch, tmp_path, pane_relay=False)

    assert status == 403
    assert any(outcome == "denied" for outcome, _ in events), events
    assert _no_capability_in(events, body)


def test_the_forward_down_refusal_is_audited(tmp_path, monkeypatch):
    status, body, events = _mint_capturing_audit(_state(connected=False), monkeypatch, tmp_path)

    assert status == 409
    assert any(outcome == "denied" for outcome, _ in events), events
    assert _no_capability_in(events, body)


def test_the_capability_is_not_in_the_answer_twice_or_logged(tmp_path, monkeypatch, caplog):
    import logging

    with caplog.at_level(logging.DEBUG):
        status, body = _mint(_state(), monkeypatch, tmp_path)

    assert status == 200, body
    capability = body.get("capability")
    assert capability
    # The capability is a bearer secret in a URL: it never reaches a log line.
    for record in caplog.records:
        assert capability not in record.getMessage()
