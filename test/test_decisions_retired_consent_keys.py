"""A grant under a moved scope counts only while both old keys are absent from the record.

``memory.recall`` sends the question the recall asked as well as each entry's id and
the start of its text, and ``browser_harness.judge`` sends the browser's site notes
under the same scope. The switch's earlier description named only the entries, so
``consent.STATE_KEY_MEMORY_TEXT`` moved to a new key, as
``consent.STATE_KEY_NUDGE_EVIDENCE`` did (``test_decisions_nudge_evidence_scope.py``).
The NAME on the route, the card, ``needs_scope`` and ``gate.REQUEST_SCOPES`` stays
``memory_text``.

Every write here removes both ``consent.RETIRED_STATE_KEYS``, and an older build reads
an absent key as off. An older build's ``save_enabled`` writes both on every call and
keeps the new keys it does not know, so an old key present, with any value, means that
build wrote last: both scopes read as not consented until the owner grants them again.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.browser_harness import decide as browser_decide
from kiro_crew.decisions import consent, gate

DEFAULT_ENDPOINT = "https://api.typesafe.ai/v1/systemone"
MOVED_ENDPOINT = "https://decision-model.invalid/v1/decide"
OLD_MEMORY_KEY = "memory_text"
OLD_NUDGE_KEY = "nudge_evidence"
MEMORY_POINT = "memory.recall"


@pytest.fixture
def keystone(tmp_path, monkeypatch):
    path = tmp_path / "decisions_consent.json"
    monkeypatch.setattr("kiro_crew.config.loader.decisions_consent_path", lambda: path)
    return path


def _write(keystone, **fields) -> None:
    record = {"enabled": True, "endpoint": DEFAULT_ENDPOINT, **fields}
    keystone.write_text(json.dumps(record), encoding="utf-8")


def _legacy(keystone) -> None:
    """A record an older build wrote: consent, and both scopes granted under the old keys."""
    _write(keystone, **{OLD_MEMORY_KEY: True, OLD_NUDGE_KEY: True})


def _stored(keystone) -> dict:
    return json.loads(keystone.read_text(encoding="utf-8"))


def _older_build_reads(stored: dict) -> dict[str, bool]:
    """What a build before the re-key reads for each scope: its old key, a literal true."""
    return {key: stored.get(key) is True for key in (OLD_MEMORY_KEY, OLD_NUDGE_KEY)}


def _older_build_saves(keystone, enabled, memory_text=False, nudge_evidence=False) -> None:
    """What ``save_enabled`` of a build before the re-key leaves on disk.

    It starts from the record it finds, so keys it does not know survive, and it
    writes both old keys on every call, ``False`` when it disables.
    """
    record = _stored(keystone)
    record["enabled"] = enabled
    record["endpoint"] = DEFAULT_ENDPOINT if enabled else ""
    record[OLD_MEMORY_KEY] = memory_text and enabled
    record[OLD_NUDGE_KEY] = nudge_evidence and enabled
    keystone.write_text(json.dumps(record), encoding="utf-8")


def _reads() -> dict[str, bool]:
    """What this build reads for the two moved scopes."""
    return {
        "memory_text": consent.consented_memory_text(),
        "nudge_evidence": consent.consented_nudge_evidence(),
    }


LAPSED_BOTH = (OLD_NUDGE_KEY, OLD_MEMORY_KEY)

BOTH_OFF = {"memory_text": False, "nudge_evidence": False}
BOTH_ON = {"memory_text": True, "nudge_evidence": True}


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


class TestAMemoryGrantUnderTheOldKeyLapses:
    def test_the_reader_and_both_gate_checks_read_it_as_not_consented(self, keystone):
        _write(keystone, **{OLD_MEMORY_KEY: True})
        assert consent.permits(DEFAULT_ENDPOINT) is True
        assert consent.consented_memory_text() is False
        assert gate._point_scope_granted(MEMORY_POINT, consent.load_state()) is False
        # The browser's site notes ride the same scope as a request scope.
        assert browser_decide.NOTES_SCOPE == consent.SCOPE_MEMORY_TEXT
        assert gate.request_scope_granted(consent.SCOPE_MEMORY_TEXT) is False
        assert browser_decide.notes_may_leave() is False

    @pytest.mark.asyncio
    async def test_the_get_reports_it_off_under_the_unchanged_name(self, keystone, audited):
        _write(keystone, **{OLD_MEMORY_KEY: True})
        body = await _get()
        assert body["permits"] is True
        assert body["memory_text"] is False
        rows = {row["id"]: row for row in body["points"]}
        assert rows[MEMORY_POINT]["needs_scope"] == consent.SCOPE_MEMORY_TEXT == OLD_MEMORY_KEY

    @pytest.mark.asyncio
    async def test_regranting_writes_the_new_key_and_removes_the_old_one(self, keystone, audited):
        _write(keystone, **{OLD_MEMORY_KEY: True})
        resp = await _put({consent.STATE_KEY_MEMORY_TEXT: True})
        assert resp.status == 200, resp.text
        assert json.loads(resp.text)["memory_text"] is True
        stored = _stored(keystone)
        assert stored[consent.STATE_KEY_MEMORY_TEXT] is True
        assert OLD_MEMORY_KEY not in stored
        assert browser_decide.notes_may_leave() is True
        assert gate._point_scope_granted(MEMORY_POINT, consent.load_state()) is True

    def test_the_writer_stores_it_under_the_new_key_only(self, keystone):
        state = consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT, memory_text=True)
        assert state[consent.STATE_KEY_MEMORY_TEXT] is True
        assert OLD_MEMORY_KEY not in state and OLD_MEMORY_KEY not in _stored(keystone)
        assert consent.consented_memory_text() is True


#: The four writes an owner makes on the card, each from a record an older build wrote,
#: with what the new recalled-memory key holds after it (``None``: the write is not about it).
OWNER_WRITES = [
    pytest.param({consent.STATE_KEY_MEMORY_TEXT: True}, True, id="scope-only-grant"),
    pytest.param({"nudge_evidence": False}, None, id="scope-only-revoke"),
    pytest.param({"enabled": False}, False, id="main-switch-disable"),
    pytest.param({"enabled": True, "endpoint": DEFAULT_ENDPOINT}, None, id="re-enable"),
]


def _holds_no_retired_key(keystone) -> bool:
    return not set(consent.RETIRED_STATE_KEYS) & set(_stored(keystone))


class TestEveryWriteRemovesTheRetiredKeys:
    def test_the_retired_keys_are_the_old_names_of_the_moved_scopes(self):
        assert consent.RETIRED_STATE_KEYS == (OLD_NUDGE_KEY, OLD_MEMORY_KEY)
        assert consent.STATE_KEY_NUDGE_EVIDENCE not in consent.RETIRED_STATE_KEYS
        assert consent.STATE_KEY_MEMORY_TEXT not in consent.RETIRED_STATE_KEYS

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("body", "memory_after"), OWNER_WRITES)
    async def test_an_owner_write_leaves_an_older_build_nothing_to_read(
        self, keystone, audited, body, memory_after
    ):
        _legacy(keystone)
        resp = await _put(body)
        assert resp.status == 200, resp.text
        assert _holds_no_retired_key(keystone)
        assert _older_build_reads(_stored(keystone)) == {
            OLD_MEMORY_KEY: False,
            OLD_NUDGE_KEY: False,
        }
        if memory_after is not None:
            assert _stored(keystone)[consent.STATE_KEY_MEMORY_TEXT] is memory_after

    @pytest.mark.asyncio
    async def test_a_grant_turned_off_here_is_off_after_a_rollback(self, keystone, audited):
        """The downgrade case: grant on this build, revoke it, then an older build reads."""
        _legacy(keystone)
        for scope in ("memory_text", "nudge_evidence"):
            assert (await _put({consent.GRANT_FIELDS[scope]: True})).status == 200
            assert (await _put({scope: False})).status == 200
        assert _reads() == BOTH_OFF
        assert _older_build_reads(_stored(keystone)) == {
            OLD_MEMORY_KEY: False,
            OLD_NUDGE_KEY: False,
        }

    def test_a_scope_only_write_on_a_revoked_record_removes_them(self, keystone):
        keystone.write_text(
            json.dumps({"enabled": False, OLD_MEMORY_KEY: True, OLD_NUDGE_KEY: True}),
            encoding="utf-8",
        )
        consent.save_enabled(consent.KEEP_ENABLED, endpoint=DEFAULT_ENDPOINT, memory_text=True)
        assert _holds_no_retired_key(keystone)
        assert _reads() == BOTH_OFF


def _granted_here_then_cycled_on_an_older_build(keystone) -> None:
    """Both scopes granted on this build; then Decisions turned off and on on an older one."""
    consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT, memory_text=True, nudge_evidence=True)
    assert _reads() == BOTH_ON
    _older_build_saves(keystone, False)
    _older_build_saves(keystone, True)
    # The older build kept both new keys, which it does not know.
    stored = _stored(keystone)
    assert stored[consent.STATE_KEY_MEMORY_TEXT] is True
    assert stored[consent.STATE_KEY_NUDGE_EVIDENCE] is True


class TestAnOlderBuildsWriteEndsAGrantGivenHere:
    @pytest.mark.asyncio
    async def test_off_and_on_there_reads_off_after_the_upgrade(self, keystone, audited):
        _granted_here_then_cycled_on_an_older_build(keystone)
        assert consent.permits(DEFAULT_ENDPOINT) is True
        assert _reads() == BOTH_OFF
        body = await _get()
        assert (body["memory_text"], body["nudge_evidence"]) == (False, False)
        state = consent.load_state()
        assert gate._point_scope_granted(MEMORY_POINT, state) is False
        assert gate._point_scope_granted("nudge.wake", state) is False
        assert browser_decide.notes_may_leave() is False

    @pytest.mark.parametrize("key", [OLD_MEMORY_KEY, OLD_NUDGE_KEY])
    @pytest.mark.parametrize("value", [False, True, None, "x"])
    def test_either_old_key_with_any_value_holds_both_scopes_off(self, keystone, key, value):
        granted = {consent.STATE_KEY_MEMORY_TEXT: True, consent.STATE_KEY_NUDGE_EVIDENCE: True}
        granted[consent.STATE_KEY_GRANTED_ENDPOINT] = DEFAULT_ENDPOINT
        _write(keystone, **granted)
        assert _reads() == BOTH_ON
        _write(keystone, **granted, **{key: value})
        assert _reads() == BOTH_OFF

    @pytest.mark.asyncio
    @pytest.mark.parametrize("scope", ["memory_text", "nudge_evidence"])
    async def test_granting_one_again_does_not_revive_the_other(self, keystone, audited, scope):
        _granted_here_then_cycled_on_an_older_build(keystone)
        assert (await _put({consent.GRANT_FIELDS[scope]: True})).status == 200
        assert _holds_no_retired_key(keystone)
        assert _reads() == {**BOTH_OFF, scope: True}

    @pytest.mark.asyncio
    async def test_a_write_about_another_scope_revives_neither(self, keystone, audited):
        _granted_here_then_cycled_on_an_older_build(keystone)
        assert (await _put({"tool_args": True})).status == 200
        assert _holds_no_retired_key(keystone)
        assert _reads() == BOTH_OFF

    def test_a_rebind_here_revives_neither(self, keystone):
        _granted_here_then_cycled_on_an_older_build(keystone)
        assert consent.rebind_if_enabled(MOVED_ENDPOINT) is True
        assert _stored(keystone)["endpoint"] == MOVED_ENDPOINT
        assert _holds_no_retired_key(keystone)
        assert _reads() == BOTH_OFF

    def test_a_rebind_here_keeps_a_grant_given_here(self, keystone):
        consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT, memory_text=True)
        assert consent.rebind_if_enabled(MOVED_ENDPOINT) is True
        assert _reads() == {**BOTH_OFF, "memory_text": True}


#: Writes that say nothing about either moved scope: the switch, another scope, an address.
UNRELATED_WRITES = [
    pytest.param(
        lambda: consent.save_enabled(
            True,
            endpoint=DEFAULT_ENDPOINT,
            memory_text=consent.KEEP_MEMORY_TEXT,
            nudge_evidence=consent.KEEP_NUDGE_EVIDENCE,
        ),
        id="re-enable",
    ),
    pytest.param(lambda: consent.save_enabled(False, endpoint=DEFAULT_ENDPOINT), id="disable"),
    pytest.param(
        lambda: consent.save_enabled(
            consent.KEEP_ENABLED,
            endpoint=DEFAULT_ENDPOINT,
            tool_args=True,
            memory_text=consent.KEEP_MEMORY_TEXT,
            nudge_evidence=consent.KEEP_NUDGE_EVIDENCE,
        ),
        id="another-scope",
    ),
    pytest.param(lambda: consent.rebind_if_enabled(MOVED_ENDPOINT), id="rebind"),
]


def _reaches_nothing() -> None:
    """Neither moved scope counts, for a reader or for the gate."""
    state = consent.load_state()
    assert _reads() == BOTH_OFF
    assert gate._point_scope_granted(MEMORY_POINT, state) is False
    assert gate._point_scope_granted("nudge.wake", state) is False
    assert gate.request_scope_granted(consent.SCOPE_MEMORY_TEXT) is False


class TestTheReasonStaysUntilTheOwnerAnswers:
    """``lapsed_scopes`` is what the card says about an old yes. It is never one itself."""

    @pytest.mark.parametrize("write", UNRELATED_WRITES)
    def test_a_write_about_something_else_keeps_both_reasons(self, keystone, write):
        _legacy(keystone)
        write()
        assert _holds_no_retired_key(keystone)
        assert consent.lapsed_scopes() == LAPSED_BOTH
        _reaches_nothing()
        write()
        assert consent.lapsed_scopes() == LAPSED_BOTH

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answer", [True, False])
    @pytest.mark.parametrize("scope", ["memory_text", "nudge_evidence"])
    async def test_an_answer_ends_that_scopes_reason_alone(self, keystone, audited, scope, answer):
        _legacy(keystone)
        other = next(name for name in LAPSED_BOTH if name != scope)
        assert (await _put({consent.GRANT_FIELDS[scope]: answer})).status == 200
        assert (await _get())["lapsed_scopes"] == [other]
        assert _reads() == {**BOTH_OFF, scope: answer}
        assert (await _put({other: False})).status == 200
        assert (await _get())["lapsed_scopes"] == []
        assert "lapsed_scopes" not in _stored(keystone)

    def test_off_and_on_again_keeps_the_reason(self, keystone):
        _legacy(keystone)
        consent.save_enabled(False, endpoint=DEFAULT_ENDPOINT)
        UNRELATED_WRITES[0].values[0]()
        assert consent.lapsed_scopes() == LAPSED_BOTH
        _reaches_nothing()

    def test_a_rollback_and_a_second_upgrade_read_no_grant_in_it(self, keystone):
        _legacy(keystone)
        consent.rebind_if_enabled(DEFAULT_ENDPOINT)
        # The older build reads its own keys, which are gone, and keeps the marker.
        assert not any(_older_build_reads(_stored(keystone)).values())
        _older_build_saves(keystone, False)
        _older_build_saves(keystone, True)
        assert not any(_older_build_reads(_stored(keystone)).values())
        # Upgraded again: still off, still said, and still off after the next write.
        _reaches_nothing()
        assert consent.lapsed_scopes() == LAPSED_BOTH
        consent.rebind_if_enabled(MOVED_ENDPOINT)
        _reaches_nothing()
        assert consent.lapsed_scopes() == LAPSED_BOTH

    def test_no_reader_of_a_scope_sees_the_marker(self, keystone):
        """Every reader answers as it does without it, whatever the marker holds."""
        readers = [name for name in dir(consent) if name.startswith("consented_")]
        _write(keystone)
        plain = {name: getattr(consent, name)() for name in readers}
        every = [
            "memory_text",
            "nudge_evidence",
            "tool_args",
            "compaction",
            "desktop_text",
            "desktop_app_text",
        ]
        for marker in (every, True, {"memory_text": True}, "memory_text"):
            _write(keystone, lapsed_scopes=marker)
            assert {name: getattr(consent, name)() for name in readers} == plain
            _reaches_nothing()
        assert consent.lapsed_scopes() == (), "a marker that is not a list names nothing"

    def test_an_owner_who_never_granted_one_gets_no_marker(self, keystone):
        _write(keystone, **{OLD_MEMORY_KEY: False, OLD_NUDGE_KEY: False})
        for write in UNRELATED_WRITES:
            write.values[0]()
        assert consent.lapsed_scopes() == ()
        assert "lapsed_scopes" not in _stored(keystone)


def _older_build_rebinds(keystone, endpoint) -> None:
    """What ``rebind_if_enabled`` of a build before the re-key leaves: the address alone."""
    record = _stored(keystone)
    record["endpoint"] = endpoint
    keystone.write_text(json.dumps(record), encoding="utf-8")


class TestAGrantIsForOneAddress:
    """A grant counts only for the address it was given for, or carried to by this build."""

    LOCAL = "http://127.0.0.1:8102/v1/systemone"
    OTHER = "http://127.0.0.1:8103/v1/systemone"

    def _grant(self) -> None:
        consent.save_enabled(True, endpoint=self.LOCAL, memory_text=True, nudge_evidence=True)
        assert _reads() == BOTH_ON

    def test_an_older_builds_change_of_model_lapses_both(self, keystone):
        """That build showed both switches off, so its provider change asked about neither."""
        self._grant()
        _older_build_rebinds(keystone, self.OTHER)
        assert consent.permits(self.OTHER)
        assert _reads() == BOTH_OFF
        assert gate._scope_consented(MEMORY_POINT, consent.load_state()) is False
        # Back on the address the owner granted them for, they count again.
        _older_build_rebinds(keystone, self.LOCAL)
        assert _reads() == BOTH_ON

    @pytest.mark.parametrize(
        "write",
        [
            lambda self: consent.save_enabled(
                consent.KEEP_ENABLED,
                endpoint=self.OTHER,
                memory_text=True,
                nudge_evidence=consent.KEEP_NUDGE_EVIDENCE,
            ),
            lambda self: consent.rebind_if_enabled("http://127.0.0.1:8104/v1/systemone"),
        ],
        ids=["grant-the-other-one", "re-bind"],
    )
    def test_no_write_here_revives_a_lapsed_one(self, keystone, write):
        self._grant()
        _older_build_rebinds(keystone, self.OTHER)
        write(self)
        assert consent.consented_nudge_evidence() is False
        assert consent.lapsed_scopes() == ()

    def test_this_builds_own_change_of_model_carries_both(self, keystone):
        self._grant()
        assert consent.rebind_if_enabled(self.OTHER)
        assert _reads() == BOTH_ON

    def test_a_record_that_names_no_address_grants_neither(self, keystone):
        _write(
            keystone,
            **{consent.STATE_KEY_MEMORY_TEXT: True, consent.STATE_KEY_NUDGE_EVIDENCE: True},
        )
        assert _reads() == BOTH_OFF
