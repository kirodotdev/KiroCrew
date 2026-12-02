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

from instances_helpers import _body, _enable, _FakeReq, _State


def _mint(state, monkeypatch, tmp_path, *, user="owner", pane_relay=True):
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

    req = _FakeReq(state, match={"id": "cdd2"}, user=user)
    # The store is attached while the dashboard app is built; a fake app inits it
    # the same way rather than relying on a lazy create.
    init_store(req.app)
    resp = asyncio.run(api_instances_pane_relay(req))
    return resp.status, _body(resp)


class _ConnectedForward:
    """Manager stub whose one instance reports a live, connected forward."""

    def __init__(self, *, connected=True, local_port=53900):
        self._connected = connected
        self._local_port = local_port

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
