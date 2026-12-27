"""Who writes a grant, for which address, and what happens when the address differs.

A yes to one of the switches under Decisions is a yes for ONE address. Every way a record
can come to hold a grant beside another address has a row here:

====================================  =======================  ==============================
Who writes                            For which address        When the address differs
====================================  =======================  ==============================
A switch, on the page as it is now    the one it was shown     409, nothing written
A switch, in a tab that is behind     the one it was shown     409, nothing written
A switch, address changed mid-write   the one it was shown     409 from inside the lock
A switch, on a page before this one   none is sent             409, nothing written
A no, from any page                   none is needed           always taken
The main switch, for a new address    the new one              every other grant is cleared
The model picker, a local preset      the picked one           the grants go with the pick
An older build                        none is recorded         the re-keyed scopes read off
====================================  =======================  ==============================
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.decisions import consent, gate

HERE = "http://127.0.0.1:8102/v1/systemone"
AWAY = "https://decision-model.invalid/v1/decide"
OTHER_LOCAL = "http://127.0.0.1:8103/v1/systemone"

GRANTS = [
    "tool_args",
    "compaction",
    "memory_text_with_site_notes",
    "nudge_evidence_with_comments",
    "desktop_text",
    "desktop_app_text",
]
RE_KEYED = GRANTS[2:4]
#: Every body a page sends to grant one thing on its own.
YESES: list[dict] = [
    *({name: True} for name in GRANTS),
    {"browser": True},
    {"browser_images": True},
    {"history_budget_chars": 9},
]
READERS = {
    "tool_args": consent.consented_tool_args,
    "compaction": consent.consented_compaction,
    "memory_text_with_site_notes": consent.consented_memory_text,
    "nudge_evidence_with_comments": consent.consented_nudge_evidence,
    "desktop_text": consent.consented_desktop_text,
    "desktop_app_text": consent.consented_desktop_app_text,
}
SCOPE_OF = {
    "memory_text_with_site_notes": "memory_text",
    "nudge_evidence_with_comments": "nudge_evidence",
}
ALL = {SCOPE_OF.get(name, name): True for name in GRANTS}


def _granted() -> set[str]:
    return {name for name, read in READERS.items() if read()}


@pytest.fixture
def keystone(tmp_path, monkeypatch):
    path = tmp_path / "decisions_consent.json"
    monkeypatch.setattr("kiro_crew.config.loader.decisions_consent_path", lambda: path)
    return path


@pytest.fixture
def configured(monkeypatch):
    """Set the address config names; this one until a case moves it."""
    import kiro_crew.dashboard.handlers as handlers_pkg

    fake = MagicMock()
    monkeypatch.setattr(handlers_pkg, "sel", lambda: fake)
    monkeypatch.setattr(
        "kiro_crew.decisions.capability.is_decisions_denied", lambda *_a, **_kw: False
    )

    def _set(endpoint: str) -> None:
        monkeypatch.setattr(gate, "configured_endpoint", lambda *_a, **_kw: endpoint)

    _set(HERE)
    return _set


async def _put(body: dict):
    from kiro_crew.dashboard.handlers.decisions import api_decisions_consent_put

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
    request.json = AsyncMock(return_value=body)
    resp = await api_decisions_consent_put(request)
    return resp.status, json.loads(resp.text)


def _refused(answer, address: str) -> bool:
    status, body = answer
    return (
        status == 409
        and body["code"] == "decisions_consent_endpoint_changed"
        and body["configured_endpoint"] == address
    )


@pytest.mark.asyncio
class TestASwitch:
    @pytest.mark.parametrize("name", GRANTS)
    async def test_for_the_address_it_was_shown_for(self, keystone, configured, name):
        consent.save_enabled(True, endpoint=HERE)
        assert (await _put({name: True, "endpoint": HERE}))[0] == 200
        assert _granted() == {name}

    @pytest.mark.parametrize("body", YESES)
    async def test_in_a_tab_that_is_behind(self, keystone, configured, body):
        """Another tab moved to the remote model and agreed to it; this one still shows ours."""
        configured(AWAY)
        consent.save_enabled(True, endpoint=AWAY)
        before = keystone.read_bytes()
        assert _refused(await _put({**body, "endpoint": HERE}), AWAY)
        assert keystone.read_bytes() == before

    @pytest.mark.parametrize("name", GRANTS)
    async def test_when_the_record_moves_between_the_check_and_the_write(
        self, keystone, configured, monkeypatch, name
    ):
        """The first check passes; the writer compares the recorded address under its lock."""
        consent.save_enabled(True, endpoint=HERE)
        save = consent.save_enabled

        def _moved_first(*args, **kwargs):
            save(True, endpoint=AWAY)
            return save(*args, **kwargs)

        monkeypatch.setattr(consent, "save_enabled", _moved_first)
        assert _refused(await _put({name: True, "endpoint": HERE}), HERE)
        assert consent.consented_endpoint() == AWAY and _granted() == set()

    @pytest.mark.parametrize("body", YESES)
    @pytest.mark.parametrize("sent", [{}, {"endpoint": ""}, {"endpoint": None}, {"endpoint": 7}])
    async def test_from_a_page_that_sends_no_address(self, keystone, configured, body, sent):
        """A page from before this rule may show another model, and does not say which."""
        consent.save_enabled(True, endpoint=HERE, browser=False, browser_images=False)
        before = keystone.read_bytes()
        assert _refused(await _put({**body, **sent}), HERE)
        assert keystone.read_bytes() == before

    async def test_a_ceiling_of_0_is_always_taken(self, keystone, configured):
        consent.save_enabled(True, endpoint=HERE, history_budget_chars=900)
        assert (await _put({"history_budget_chars": 0}))[0] == 200
        assert consent.consented_history_budget() == 0

    @pytest.mark.parametrize("name", GRANTS)
    @pytest.mark.parametrize("sent", [{}, {"endpoint": AWAY}, {"endpoint": HERE}])
    async def test_a_no_is_always_taken(self, keystone, configured, name, sent):
        consent.save_enabled(True, endpoint=HERE, **ALL)
        assert (await _put({SCOPE_OF.get(name, name): False, **sent}))[0] == 200
        assert _granted() == set(GRANTS) - {name}


@pytest.mark.asyncio
class TestTheMainSwitch:
    async def test_for_a_new_address_clears_what_was_given_for_the_old_one(
        self, keystone, configured
    ):
        consent.save_enabled(
            True, endpoint=HERE, history_budget_chars=900, browser_images=True, **ALL
        )
        configured(AWAY)
        assert (await _put({"enabled": True, "endpoint": AWAY}))[0] == 200
        assert consent.permits(AWAY)
        assert _granted() == set() and consent.consented_history_budget() == 0
        assert "browser_images" not in json.loads(keystone.read_text(encoding="utf-8"))

    async def test_what_it_names_itself_counts_and_a_browser_no_stays(self, keystone, configured):
        consent.save_enabled(True, endpoint=HERE, browser=False, **ALL)
        configured(AWAY)
        assert (await _put({"enabled": True, "endpoint": AWAY, "compaction": True}))[0] == 200
        assert _granted() == {"compaction"} and consent.consented_browser() is False

    async def test_for_the_same_address_keeps_them(self, keystone, configured):
        consent.save_enabled(True, endpoint=HERE, history_budget_chars=900, **ALL)
        assert (await _put({"enabled": True, "endpoint": HERE}))[0] == 200
        assert _granted() == set(GRANTS) and consent.consented_history_budget() == 900


class TestTheOtherWriters:
    def test_the_picker_carries_them_to_the_picked_local_model(self, keystone):
        consent.save_enabled(True, endpoint=HERE, history_budget_chars=900, **ALL)
        assert consent.rebind_if_enabled(OTHER_LOCAL)
        assert consent.permits(OTHER_LOCAL)
        assert _granted() == set(GRANTS) and consent.consented_history_budget() == 900

    def test_an_older_builds_change_of_address_ends_the_re_keyed_ones(self, keystone):
        """That build shows the other switches as on, and these two as off. It does not know
        the app-window one at all."""
        consent.save_enabled(True, endpoint=HERE, **ALL)
        record = json.loads(keystone.read_text(encoding="utf-8"))
        keystone.write_text(json.dumps({**record, "endpoint": OTHER_LOCAL}), encoding="utf-8")
        assert _granted() == set(GRANTS) - {*RE_KEYED, "desktop_app_text"}


@pytest.mark.asyncio
@pytest.mark.parametrize("answers", [True, False])
async def test_the_answer_carries_the_gates_own_serving_verdict(
    keystone, configured, monkeypatch, answers
):
    """One reading for the card's badge, its rows and what the gate then sends."""
    monkeypatch.setattr(gate, "preset_answers", lambda *_a: answers)
    consent.save_enabled(True, endpoint=HERE)
    _status, body = await _put({"compaction": True, "endpoint": HERE})
    assert body["serving"] is answers
    row = next(point for point in body["points"] if point["id"] == "compaction.keep")
    assert (row["status"] == "active") is answers
