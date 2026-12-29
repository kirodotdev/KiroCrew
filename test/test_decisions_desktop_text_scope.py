"""The desktop-text egress scope: what it records, what it refuses, what it preserves.

``voice.addressed`` sends what the hands-free desktop agent heard, which can be people
talking to each other near the Mac. General send consent does not cover it and no
other scope stands for it, so the keystone records it separately and the reader takes
only a literal ``true``. Same shape as ``test_decisions_memory_text_scope.py`` so a
divergence is visible.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.decisions import consent, gate

DEFAULT_ENDPOINT = "https://api.typesafe.ai/v1/systemone"
POINT = "voice.addressed"
OTHER_SCOPES = (
    "tool_args",
    "compaction",
    consent.STATE_KEY_MEMORY_TEXT,
    consent.STATE_KEY_NUDGE_EVIDENCE,
)


@pytest.fixture
def keystone(tmp_path, monkeypatch):
    path = tmp_path / "decisions_consent.json"
    monkeypatch.setattr("kiro_crew.config.loader.decisions_consent_path", lambda: path)
    return path


def _write(keystone, **fields) -> None:
    record = {"enabled": True, "endpoint": DEFAULT_ENDPOINT, **fields}
    keystone.write_text(json.dumps(record), encoding="utf-8")


def _config():
    """A snapshot the gate can read: consent is on, the bucket admits everyone."""
    provider = SimpleNamespace(
        endpoint=DEFAULT_ENDPOINT,
        model="",
        timeout_ms=1000,  # flake-ok: the stand-in provider answers at once
        api_key="",
    )
    return SimpleNamespace(
        decisions=SimpleNamespace(bucket=100, provider=provider, history_budget_chars=0)
    )


# ── the reader's default is the whole protection ───────────────────────────────


class TestTheDefaultIsNarrowest:
    def test_an_absent_scope_reads_as_not_consented(self, keystone):
        """Every consent recorded before this key existed lands here."""
        _write(keystone)
        assert consent.permits(DEFAULT_ENDPOINT) is True
        assert consent.consented_desktop_text() is False

    @pytest.mark.parametrize("value", [None, 0, 1, "true", "yes", [], {}, "True"])
    def test_only_a_literal_true_consents(self, keystone, value):
        _write(keystone, desktop_text=value)
        assert consent.consented_desktop_text() is False

    def test_a_literal_true_consents(self, keystone):
        _write(keystone, desktop_text=True)
        assert consent.consented_desktop_text() is True

    def test_an_unreadable_keystone_reads_as_not_consented(self, keystone):
        keystone.write_text("{not json", encoding="utf-8")
        assert consent.consented_desktop_text() is False

    @pytest.mark.parametrize("other", OTHER_SCOPES)
    def test_no_other_scope_grants_this_one(self, keystone, other):
        _write(keystone, **{other: True})
        assert consent.consented_desktop_text() is False

    def test_this_scope_grants_no_other(self, keystone):
        _write(keystone, desktop_text=True)
        assert consent.consented_tool_args() is False
        assert consent.consented_compaction() is False
        assert consent.consented_memory_text() is False
        assert consent.consented_nudge_evidence() is False


# ── the writer's round trip ────────────────────────────────────────────────────


class TestTheRoundTrip:
    def test_enabling_without_mentioning_it_grants_nothing(self, keystone):
        state = consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT)
        assert state["desktop_text"] is False
        assert consent.consented_desktop_text() is False

    def test_it_records_the_scope_it_was_given(self, keystone):
        state = consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT, desktop_text=True)
        assert state["desktop_text"] is True
        assert json.loads(keystone.read_text())["desktop_text"] is True
        assert consent.consented_desktop_text() is True

    def test_the_keep_sentinel_preserves_a_recorded_scope(self, keystone):
        consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT, desktop_text=True)
        consent.save_enabled(
            True, endpoint=DEFAULT_ENDPOINT, desktop_text=consent.KEEP_DESKTOP_TEXT
        )
        assert consent.consented_desktop_text() is True

    def test_the_keep_sentinel_does_not_invent_one(self, keystone):
        consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT)
        consent.save_enabled(
            True, endpoint=DEFAULT_ENDPOINT, desktop_text=consent.KEEP_DESKTOP_TEXT
        )
        assert consent.consented_desktop_text() is False

    def test_an_explicit_false_revokes_it(self, keystone):
        consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT, desktop_text=True)
        consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT, desktop_text=False)
        assert consent.consented_desktop_text() is False

    def test_disabling_clears_it_so_a_re_enable_cannot_inherit_it(self, keystone):
        consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT, desktop_text=True)
        consent.save_enabled(False, endpoint=DEFAULT_ENDPOINT)
        assert consent.consented_desktop_text() is False
        consent.save_enabled(
            True, endpoint=DEFAULT_ENDPOINT, desktop_text=consent.KEEP_DESKTOP_TEXT
        )
        assert consent.consented_desktop_text() is False

    @pytest.mark.parametrize("bad", ["true", 1, 0, None, [], {}])
    def test_a_non_boolean_scope_is_refused_not_coerced(self, keystone, bad):
        with pytest.raises(ValueError):
            consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT, desktop_text=bad)

    def test_granting_another_scope_leaves_this_one_alone(self, keystone):
        consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT, desktop_text=True)
        consent.save_enabled(
            True,
            endpoint=DEFAULT_ENDPOINT,
            memory_text=True,
            desktop_text=consent.KEEP_DESKTOP_TEXT,
        )
        assert consent.consented_desktop_text() is True
        assert consent.consented_memory_text() is True


# ── the gate refuses the point, and only that point ───────────────────────────


class TestTheGateRefusesWithoutIt:
    @pytest.fixture(autouse=True)
    def _forget_warnings(self):
        gate._unscoped_warned.clear()
        yield
        gate._unscoped_warned.clear()

    def test_the_point_is_refused_and_the_unscoped_ones_are_not(self, keystone):
        _write(keystone)
        assert gate.is_enabled("skills.select", config=_config()) is True
        assert gate.is_enabled(POINT, config=_config()) is False

    def test_the_scope_admits_it(self, keystone):
        _write(keystone, desktop_text=True)
        assert gate.is_enabled(POINT, config=_config()) is True

    @pytest.mark.parametrize("other", OTHER_SCOPES)
    def test_no_other_scope_admits_it(self, keystone, other):
        _write(keystone, **{other: True})
        assert gate.is_enabled(POINT, config=_config()) is False

    def test_the_refusal_names_the_category_once(self, keystone, caplog):
        _write(keystone)
        with caplog.at_level("WARNING"):
            for _ in range(3):
                gate.is_enabled(POINT, config=_config())
        said = [
            r
            for r in caplog.records
            if r.name == gate.logger.name and "near the desktop agent" in r.getMessage()
        ]
        assert len(said) == 1
        assert POINT in said[0].getMessage()

    @pytest.mark.asyncio
    async def test_decide_sends_nothing_for_the_unscoped_point(self, keystone, monkeypatch):
        from kiro_crew.computer_use.desktop_agent import addressed

        _write(keystone)
        asked: list = []

        class _Oracle:
            def __init__(self, _provider):
                pass

            async def ask(self, state, questions):
                asked.append(state)
                raise AssertionError("nothing may be sent for an unscoped point")

        monkeypatch.setattr("kiro_crew.decisions.impl_systemone.SystemOneProvider", _Oracle)
        state = addressed.request_state(
            "open my mail", last_line="", spoke_recently=False, front_app="", text_limit=100
        )
        answers = await gate.decide(POINT, state, addressed.questions(), config=_config())
        assert answers is None
        assert asked == []


# ── the route reports and preserves it ─────────────────────────────────────────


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


class TestTheRoute:
    @pytest.mark.asyncio
    async def test_the_get_reports_the_scope(self, keystone, audited):
        from kiro_crew.dashboard.handlers.decisions import api_decisions_consent_get

        consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT, desktop_text=True)
        body = json.loads((await api_decisions_consent_get(_request())).text)
        assert body["desktop_text"] is True
        rows = {r["id"]: r for r in body["points"]}
        assert rows[POINT]["needs_scope"] == "desktop_text"

    @pytest.mark.asyncio
    async def test_the_put_records_it_and_audits_the_value(self, keystone, audited):
        from kiro_crew.dashboard.handlers.decisions import api_decisions_consent_put

        resp = await api_decisions_consent_put(
            _request({"enabled": True, "endpoint": DEFAULT_ENDPOINT, "desktop_text": True})
        )
        assert resp.status == 200
        assert json.loads(resp.text)["desktop_text"] is True
        assert consent.consented_desktop_text() is True
        assert "desktop_text=True" in audited[-1]["resources"]

    @pytest.mark.asyncio
    async def test_an_omitted_field_preserves_the_recorded_scope(self, keystone, audited):
        from kiro_crew.dashboard.handlers.decisions import api_decisions_consent_put

        consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT, desktop_text=True)
        resp = await api_decisions_consent_put(
            _request({"enabled": True, "endpoint": DEFAULT_ENDPOINT, "tool_args": True})
        )
        assert resp.status == 200
        assert json.loads(resp.text)["desktop_text"] is True

    @pytest.mark.asyncio
    async def test_a_scope_only_revoke_is_audited_as_a_revocation(self, keystone, audited):
        from kiro_crew.dashboard.handlers.decisions import api_decisions_consent_put

        consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT, desktop_text=True)
        resp = await api_decisions_consent_put(_request({"desktop_text": False}))
        assert resp.status == 200
        assert consent.consented_desktop_text() is False
        assert audited[-1]["outcome"] == "revoked"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad", ["true", 1, 0, [], {}, None])
    async def test_a_truthy_stand_in_is_a_400_not_a_silent_yes(self, keystone, audited, bad):
        from kiro_crew.dashboard.handlers.decisions import api_decisions_consent_put

        resp = await api_decisions_consent_put(
            _request({"enabled": True, "endpoint": DEFAULT_ENDPOINT, "desktop_text": bad})
        )
        assert resp.status == 400
        assert "desktop_text" in json.loads(resp.text)["error"]
        assert consent.consented_desktop_text() is False

    @pytest.mark.asyncio
    async def test_a_grant_is_refused_under_a_governance_pin(self, keystone, audited, monkeypatch):
        from kiro_crew.dashboard.handlers.decisions import api_decisions_consent_put

        consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT)
        monkeypatch.setattr(
            "kiro_crew.decisions.capability.is_decisions_denied", lambda *_a, **_kw: True
        )
        resp = await api_decisions_consent_put(_request({"desktop_text": True}))
        assert resp.status == 403
        assert consent.consented_desktop_text() is False

    @pytest.mark.asyncio
    async def test_a_revoke_still_works_under_a_pin(self, keystone, audited, monkeypatch):
        from kiro_crew.dashboard.handlers.decisions import api_decisions_consent_put

        consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT, desktop_text=True)
        monkeypatch.setattr(
            "kiro_crew.decisions.capability.is_decisions_denied", lambda *_a, **_kw: True
        )
        resp = await api_decisions_consent_put(_request({"desktop_text": False}))
        assert resp.status == 200
        assert consent.consented_desktop_text() is False


# ── the row reads the point's own speed rule ───────────────────────────────────


class TestTheRowNamesAModelTooSlowForThePoint:
    """``voice.addressed`` asks only a provider inside its realtime wait
    (``addressed.qualifies``), so the row reads the same rule: a slower model is
    ``too_slow``, never ``active``, and the row changes no consent."""

    @pytest.fixture
    def slow(self, keystone, audited, monkeypatch):
        """Consent and the scope stand, sampling admits everyone; returns the
        provider's declared latency setter."""
        from kiro_crew.computer_use.desktop_agent.addressed import REALTIME_LATENCY_MS

        consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT, desktop_text=True)
        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.decisions._sampling_admits_anybody", lambda *_a: True
        )
        latency = {"ms": REALTIME_LATENCY_MS}
        monkeypatch.setattr(
            gate, "capabilities", lambda *_a, **_kw: SimpleNamespace(latency_ms=latency["ms"])
        )
        return latency

    async def _rows(self) -> dict:
        from kiro_crew.dashboard.handlers.decisions import api_decisions_consent_get

        body = json.loads((await api_decisions_consent_get(_request())).text)
        return {r["id"]: r for r in body["points"]}

    @pytest.mark.asyncio
    async def test_a_model_slower_than_the_realtime_wait_is_too_slow(self, slow):
        slow["ms"] = 2400
        rows = await self._rows()
        assert rows[POINT]["status"] == "too_slow"
        # The row is a reading: consent and the scope stand as they were.
        assert consent.consented_desktop_text() is True

    @pytest.mark.asyncio
    async def test_a_model_at_the_realtime_wait_is_active(self, slow):
        rows = await self._rows()
        assert rows[POINT]["status"] == "active"

    @pytest.mark.asyncio
    async def test_a_provider_that_declares_nothing_is_too_slow(self, slow, monkeypatch):
        monkeypatch.setattr(gate, "capabilities", lambda *_a, **_kw: None)
        rows = await self._rows()
        assert rows[POINT]["status"] == "too_slow"

    @pytest.mark.asyncio
    async def test_only_this_point_reads_the_speed_rule(self, slow):
        slow["ms"] = 2400
        rows = await self._rows()
        assert [r["id"] for r in rows.values() if r["status"] == "too_slow"] == [POINT]

    @pytest.mark.asyncio
    async def test_a_missing_scope_is_named_before_the_speed(self, slow):
        slow["ms"] = 2400
        consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT, desktop_text=False)
        rows = await self._rows()
        assert rows[POINT]["status"] == "needs_scope"
