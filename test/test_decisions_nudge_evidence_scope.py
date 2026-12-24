"""The watching-loop scope is stored under a new key, so grants under the old copy lapse.

``nudge.wake`` sends a watched pull request's newest comment and review bodies. The
switch's earlier description did not name them, and a keystone record authorizes
exactly the text its owner reviewed, so ``consent.STATE_KEY_NUDGE_EVIDENCE`` moved to a
new key. A record holding the old ``"nudge_evidence"`` key reads as not consented
everywhere: the reader, the gate's own scope check and the consent GET. The scope's
NAME on the consent GET, the card and ``needs_scope`` stays ``nudge_evidence``; the field
that grants it has the stored key's name (``test_decisions_disclosure_field.py``). Every write
removes the old key, so an older build that still reads it finds the scope off
(``test_decisions_retired_consent_keys.py`` holds the rules for both moved scopes).

The legacy-record tests fail with main's reader (the old key, a literal ``true``), and
the write tests fail with the stored key set back to ``"nudge_evidence"``.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.decisions import consent, gate

DEFAULT_ENDPOINT = "https://api.typesafe.ai/v1/systemone"
OLD_KEY = "nudge_evidence"


@pytest.fixture
def keystone(tmp_path, monkeypatch):
    path = tmp_path / "decisions_consent.json"
    monkeypatch.setattr("kiro_crew.config.loader.decisions_consent_path", lambda: path)
    return path


def _write(keystone, **fields) -> None:
    record = {"enabled": True, "endpoint": DEFAULT_ENDPOINT, **fields}
    keystone.write_text(json.dumps(record), encoding="utf-8")


def _stored(keystone) -> dict:
    return json.loads(keystone.read_text(encoding="utf-8"))


def _request(body=None):
    """A request shaped like a real dashboard OWNER call to the consent route."""
    request = MagicMock()
    request.path = "/api/decisions/consent"
    store = {"app": "", "user": "owner-1"}
    request.get = lambda key, default=None: store.get(key, default)
    request.__contains__ = lambda _self, key: key in store
    request.__getitem__ = lambda _self, key: store[key]
    state = MagicMock()
    state.owner_id = "owner-1"
    request.app = {"state": state}
    request.query = {}
    request.json = AsyncMock(return_value=body if body is not None else {})
    return request


@pytest.fixture
def audited(monkeypatch):
    """Pin the configured endpoint and keep the rows the handler hands SEL."""
    import kiro_crew.dashboard.handlers as handlers_pkg

    rows: list[dict] = []
    fake = MagicMock()
    fake.log_api_access = lambda **kw: rows.append(kw)
    monkeypatch.setattr(handlers_pkg, "sel", lambda: fake)
    monkeypatch.setattr(gate, "configured_endpoint", lambda *_a, **_kw: DEFAULT_ENDPOINT)
    monkeypatch.setattr(
        "kiro_crew.decisions.capability.is_decisions_denied", lambda *_a, **_kw: False
    )
    return rows


async def _get() -> dict:
    from kiro_crew.dashboard.handlers.decisions import api_decisions_consent_get

    return json.loads((await api_decisions_consent_get(_request())).text)


async def _put(body: dict):
    from kiro_crew.dashboard.handlers.decisions import api_decisions_consent_put

    # The page names the address its switch was shown for.
    return await api_decisions_consent_put(_request({"endpoint": DEFAULT_ENDPOINT, **body}))


class TestAGrantUnderTheOldKeyLapses:
    def test_the_reader_and_the_gate_read_it_as_not_consented(self, keystone):
        _write(keystone, **{OLD_KEY: True})
        assert consent.permits(DEFAULT_ENDPOINT) is True
        assert consent.consented_nudge_evidence() is False
        assert gate._point_scope_granted(gate.JUDGE_POINT, consent.load_state()) is False

    @pytest.mark.asyncio
    async def test_the_get_reports_it_off_under_the_unchanged_name(self, keystone, audited):
        _write(keystone, **{OLD_KEY: True})
        body = await _get()
        assert body["permits"] is True
        assert body["nudge_evidence"] is False
        rows = {row["id"]: row for row in body["points"]}
        assert rows[gate.JUDGE_POINT]["needs_scope"] == consent.SCOPE_NUDGE_EVIDENCE == OLD_KEY

    @pytest.mark.asyncio
    async def test_regranting_writes_the_new_key_and_removes_the_old_one(self, keystone, audited):
        _write(keystone, **{OLD_KEY: True})
        resp = await _put({consent.STATE_KEY_NUDGE_EVIDENCE: True})
        assert resp.status == 200, resp.text
        assert json.loads(resp.text)["nudge_evidence"] is True
        stored = _stored(keystone)
        assert stored[consent.STATE_KEY_NUDGE_EVIDENCE] is True
        assert OLD_KEY not in stored
        # Revoking the new key revokes the scope.
        resp = await _put({"nudge_evidence": False})
        assert resp.status == 200, resp.text
        assert (await _get())["nudge_evidence"] is False
        assert OLD_KEY not in _stored(keystone)


class TestTheNewKeyOnTheNormalWritePath:
    @pytest.mark.asyncio
    async def test_a_grant_reads_true_and_is_stored_under_the_new_key_only(self, keystone, audited):
        _write(keystone)
        resp = await _put({consent.STATE_KEY_NUDGE_EVIDENCE: True})
        assert resp.status == 200, resp.text
        assert "nudge_evidence=True" in audited[-1]["resources"]
        assert (await _get())["nudge_evidence"] is True
        assert consent.consented_nudge_evidence() is True
        stored = _stored(keystone)
        assert stored[consent.STATE_KEY_NUDGE_EVIDENCE] is True
        assert OLD_KEY not in stored

    def test_the_writer_stores_it_under_the_new_key_only(self, keystone):
        state = consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT, nudge_evidence=True)
        assert state[consent.STATE_KEY_NUDGE_EVIDENCE] is True
        assert OLD_KEY not in state and OLD_KEY not in _stored(keystone)
        assert consent.consented_nudge_evidence() is True

    def test_keep_keeps_it_and_disable_clears_it(self, keystone):
        consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT, nudge_evidence=True)
        consent.save_enabled(
            True, endpoint=DEFAULT_ENDPOINT, nudge_evidence=consent.KEEP_NUDGE_EVIDENCE
        )
        assert consent.consented_nudge_evidence() is True

        state = consent.save_enabled(False, endpoint=DEFAULT_ENDPOINT, nudge_evidence=True)
        assert state[consent.STATE_KEY_NUDGE_EVIDENCE] is False
        assert consent.consented_nudge_evidence() is False
        # A re-enable that does not mention it inherits nothing.
        consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT)
        assert consent.consented_nudge_evidence() is False


@pytest.mark.parametrize("granted", [False, True])
@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize(
    ("provider", "switches_decide"),
    [("auto", True), ("", True), ("unknown", True), ("llm", False), ("jev", False)],
)
def test_only_automatic_follows_the_switches(keystone, provider, switches_decide, enabled, granted):
    """What the card's note about the small model says (``decisionsPreview.judgeLaneNote``).

    On Automatic the decision model answers once Decisions and this scope are both on. A
    lane the owner chose is the same whatever the switches read.
    """
    judge = SimpleNamespace(provider=provider)
    config = SimpleNamespace(decisions=SimpleNamespace(nudge_wake=judge))
    if enabled:
        consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT, nudge_evidence=granted)
    state = consent.load_state()
    armed = consent.permits(DEFAULT_ENDPOINT, state) and gate._point_scope_granted(
        gate.JUDGE_POINT, state
    )
    lane = gate.judge_lane(config, endpoint_consented=armed)
    if switches_decide:
        assert lane == (gate.LANE_ENDPOINT if enabled and granted else gate.LANE_LLM)
    else:
        assert lane == provider
