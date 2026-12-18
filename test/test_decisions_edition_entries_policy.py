"""The ``decision_models`` seam, second file: recovery, the provider call and the policy.

``test_decisions_edition_entries.py`` pins registration, the list, the pick and the
gate, and is near the file-size limit, so these live here and reuse its helpers and
fixtures.

Pinned here:

* a not-available answer stops a picked entry for ten minutes at most, and then the
  entry's provider is the gate again, so one slow or failed check cannot keep a
  working pick off until the owner opens Settings;
* the entry's provider is told the decision point and the time left, and a refusal's
  reason word is on the decision row, apart from a real failure;
* the fleet policy comes first: an entry the policy refuses is listed as not allowed
  and its check is never run, on the read, the pick and the consent write, and the
  ``models`` list is asked wherever the ``endpoints`` list is;
* the model that is asked about and handed to the provider is the registered entry's;
* a consent write that turns consent on for an entry asks the entry's check first;
* boot validation of a registry with an entry loads no decision gate;
* the host an entry names is the entry's alone, so a policy can allow one entry
  without allowing an address written by hand on the same host;
* when two checks of one entry overlap, the one that started last gives the answer,
  and each caller still acts on its own check's answer;
* the host rule reads the full context, so a process with no installed context
  still applies it, and a read that fails stops the address;
* the stated exception: a policy-only context registers no entry, so the rule
  stops nothing there, and inside a scope the rule reads the scope's context;
* what the row and the log say when the provider call ends in a time-out, a
  refusal or a failure, and what a warm-up calls.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_decisions_edition_entries as t

from kiro_crew import decision_models
from kiro_crew.dashboard.handlers import decisions_entries
from kiro_crew.decisions import capability
from kiro_crew.decisions import gate as gate_mod
from kiro_crew.decisions import provider as provider_mod
from kiro_crew.platform.interfaces import (
    DECISION_MODEL_HIDDEN,
    DECISION_MODEL_UNAVAILABLE,
    DecisionModelOffer,
    DecisionRefused,
)
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# The first file's fixtures, bound here by assignment so pytest registers them for
# this module too (the autouse ones included).
no_policy = t.no_policy
sel_rows = t.sel_rows
audit = t.audit
keystone = t.keystone
runtime = t.runtime
decision_rows = t.decision_rows
hosted_oracle = t.hosted_oracle

ACME = t.ACME
ACME_HOST = t.ACME_HOST
ACME_MODEL = "acme-decider-1"
MINUTE = 60.0

#: What an edition ships to allow exactly one entry: its id in the ``providers``
#: allow list, its host in the ``endpoints`` allow list and its model in the
#: ``models`` allow list. Nothing else is allowed, and the host stays the entry's.
EXACTLY_ONE_ENTRY = {
    "scopes": {
        "providers": {"mode": "allow", "allow": ["acme"]},
        "endpoints": {"mode": "allow", "allow": [ACME_HOST]},
        "models": {"mode": "allow", "allow": [ACME_MODEL]},
    }
}

#: Policies that refuse the entry, one per part that governs it.
REFUSALS = [
    {"enabled": False},
    {"scopes": {"providers": {"mode": "deny", "deny": ["acme"]}}},
    {"scopes": {"providers": {"mode": "allow", "allow": ["jev"]}}},
    {"scopes": {"endpoints": {"mode": "deny", "deny": [ACME_HOST]}}},
    {"scopes": {"models": {"mode": "deny", "deny": [ACME_MODEL]}}},
]
REFUSAL_IDS = ["capability-off", "entry-denied", "entry-not-listed", "host-denied", "model-denied"]


class _Clock:
    """The seam's clock, set by the test."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch):
    fake = _Clock()
    monkeypatch.setattr(decision_models, "_clock", fake)
    return fake


@pytest.fixture
def gate_clock(monkeypatch):
    """The gate's own clock, set by the test: no real time passes between its reads.

    The time left that a provider is told is the budget less what the gate's clock
    says was spent. With this clock a test asserts that number exactly, however
    long the run itself takes.
    """
    fake = _Clock()
    monkeypatch.setattr(gate_mod, "time", SimpleNamespace(monotonic=fake))
    return fake


def _config(model: str = ACME_MODEL, endpoint: str = ACME):
    return t._config(endpoint, model)


#: A budget written into the config by another writer: twelve times the most a
#: pick writes for an entry.
LONG_BUDGET_MS = decision_models.MAX_TIMEOUT_MS * 12


def _long_budget_config():
    """The entry's config with :data:`LONG_BUDGET_MS` as its ``timeout_ms``."""
    from kiro_crew.config.sections import DecisionProviderConfig, DecisionsConfig

    fields = {"endpoint": ACME, "model": ACME_MODEL, "timeout_ms": LONG_BUDGET_MS}
    provider = DecisionProviderConfig(**fields)
    return SimpleNamespace(decisions=DecisionsConfig(bucket=100, provider=provider))


async def _picked(monkeypatch, keystone, **entry_fields):
    """A picked, consented entry: its check, its provider and the config that names it."""
    check, oracle = t._Check(), t._Oracle()
    t._install(monkeypatch, t._entry(check=check, provider=oracle.factory, **entry_fields))
    keystone(True, endpoint=ACME)
    return check, oracle


def _stop(check, monkeypatch, how: str) -> None:
    """Make the next check answer in one of the ways that stop an entry."""
    if how == "slow":
        check.hangs = True
        monkeypatch.setattr(decision_models, "CHECK_TIMEOUT_SECS", 0)
    elif how == "raises":
        check.raises = RuntimeError("boom")
    elif how == "unavailable":
        check.offer = t.SIGN_IN
    else:
        check.offer = t.HIDDEN


STOPS = ["slow", "raises", "unavailable", "hidden"]


# ---------------------------------------------------------------------------
# A stop lapses, and then the provider is the gate again
# ---------------------------------------------------------------------------


class TestTheStopLapses:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("how", STOPS)
    async def test_one_bad_check_stops_a_working_pick_for_ten_minutes_at_most(
        self, monkeypatch, keystone, clock, how
    ):
        """The owner opens Settings once, the check is slow (or fails, or says no),
        and the owner never opens Settings again."""
        check, oracle = await _picked(monkeypatch, keystone)
        assert await t._decide(_config()) is not None
        _stop(check, monkeypatch, how)
        await t._get()
        assert decision_models.blocks(ACME) is True
        assert await t._decide(_config()) is None
        # Nine minutes on, the stop still holds.
        clock.now += 9 * MINUTE
        assert decision_models.blocks(ACME) is True
        assert gate_mod.is_enabled(t.POINT, config=_config()) is False
        assert await t._decide(_config()) is None
        assert len(oracle.asked) == 1, "a stopped entry's provider is not asked"
        # Eleven minutes on, it has lapsed: no check ran, and the provider answers.
        clock.now += 2 * MINUTE
        calls = check.calls
        assert decision_models.blocks(ACME) is False
        assert gate_mod.is_enabled(t.POINT, config=_config()) is True
        assert await t._decide(_config()) is not None
        assert len(oracle.calls) == 2
        assert check.calls == calls, "the lapse runs no check"

    @pytest.mark.asyncio
    async def test_the_stop_ends_at_ten_minutes_exactly(self, monkeypatch, keystone, clock):
        check, _ = await _picked(monkeypatch, keystone)
        check.offer = t.HIDDEN
        await t._get()
        clock.now += decision_models.STOP_LAPSE_SECS - 1
        assert decision_models.blocks(ACME) is True
        clock.now += 1
        assert decision_models.blocks(ACME) is False
        assert decision_models.STOP_LAPSE_SECS == 10 * MINUTE

    @pytest.mark.asyncio
    async def test_after_the_lapse_a_provider_that_refuses_still_sends_nothing(
        self, monkeypatch, keystone, clock, decision_rows
    ):
        """The lapse hands the decision back to the provider. It does not allow it."""
        check, oracle = await _picked(monkeypatch, keystone)
        check.offer = t.SIGN_IN
        await t._get()
        clock.now += 11 * MINUTE
        oracle.refuses = True
        assert await t._decide(_config()) is None
        assert oracle.calls == []
        assert [row["error"] for row in decision_rows] == ["refused:signed-out"]

    @pytest.mark.asyncio
    async def test_an_offered_answer_of_any_age_stops_nothing(self, monkeypatch, keystone, clock):
        _, oracle = await _picked(monkeypatch, keystone)
        await t._get()
        clock.now += 60 * MINUTE
        assert decision_models.blocks(ACME) is False
        assert decision_models.standing_offer("acme") == t.OFFERED
        assert await t._decide(_config()) is not None

    @pytest.mark.asyncio
    async def test_the_settings_read_the_gate_once_the_stop_lapsed(
        self, monkeypatch, keystone, clock
    ):
        """No route may say "nothing is sent" for an entry the gate sends to again."""
        from kiro_crew.dashboard.handlers.decisions import _provider_payload

        check, _ = await _picked(monkeypatch, keystone)
        assert (await t._put({"preset": "acme"}))[0] == 200
        t._apply_live(monkeypatch)
        check.offer = t.SIGN_IN
        payload = await t._get()
        assert (payload["active"], payload["saved_entry"]) == ("none", "acme")
        assert (await t._consent_get())["permits"] is False
        clock.now += 11 * MINUTE
        payload = await asyncio.to_thread(_provider_payload)
        assert (payload["active"], payload["saved_entry"]) == ("acme", "acme")
        row = t._rows_by_id(payload)["acme"]
        assert (row["available"], row["reason"], row["action"]) == (True, "", None)
        view = await t._consent_get()
        assert (view["permits"], view["withdrawn"]) == (True, False)

    @pytest.mark.asyncio
    async def test_a_later_check_within_the_ten_minutes_sets_the_stop_again(
        self, monkeypatch, keystone, clock
    ):
        check, _ = await _picked(monkeypatch, keystone)
        check.offer = t.HIDDEN
        await t._get()
        clock.now += 9 * MINUTE
        await t._get()
        clock.now += 9 * MINUTE
        assert decision_models.blocks(ACME) is True, "ten minutes run from the last answer"

    @pytest.mark.asyncio
    async def test_a_process_that_ran_no_check_is_not_stopped_by_another_ones_answer(
        self, monkeypatch, keystone
    ):
        """The answers are per process. A second process is one with no answer."""
        check, oracle = await _picked(monkeypatch, keystone)
        check.offer = t.HIDDEN
        await t._get()
        assert decision_models.blocks(ACME) is True
        first = dict(decision_models._offers)
        decision_models._offers.clear()  # the other process: its own, empty store
        assert decision_models.blocks(ACME) is False
        assert await t._decide(_config()) is not None
        decision_models._offers.update(first)
        assert decision_models.blocks(ACME) is True


# ---------------------------------------------------------------------------
# The provider knows what it answers, and a refusal says why
# ---------------------------------------------------------------------------


class TestTheProviderCall:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("point", ["skills.select", "model.route"])
    async def test_the_provider_is_told_the_decision_point_and_the_time_left(
        self, monkeypatch, keystone, gate_clock, point
    ):
        _, oracle = await _picked(monkeypatch, keystone)
        answers = await gate_mod.decide(point, "hi", t.QUESTIONS, config=_config())
        assert answers is not None
        (call,) = oracle.asked
        assert call.point == point
        # The gate's clock stands still, so none of the config's budget is spent.
        assert call.time_left_s == _config().decisions.provider.timeout_ms / 1000

    @pytest.mark.asyncio
    async def test_a_callers_shorter_wait_is_the_time_left(self, monkeypatch, keystone, gate_clock):
        """The caller's wait is half of the config's budget, so it is the shorter one."""
        _, oracle = await _picked(monkeypatch, keystone)
        wait = LONG_BUDGET_MS / 1000 / 2
        answers = await gate_mod.decide(
            t.POINT, "hi", t.QUESTIONS, config=_long_budget_config(), max_wait_s=wait
        )
        assert answers is not None
        assert oracle.asked[0].time_left_s == wait

    @pytest.mark.asyncio
    async def test_a_built_in_provider_gets_no_such_keyword(self, monkeypatch, hosted_oracle):
        """Only an entry's spec declares it. The stand-in's ``ask`` takes two arguments,
        so a ``call=`` keyword would fail the decision."""
        t._install(monkeypatch, t._entry())
        hosted = t._config()
        assert gate_mod._takes_call(gate_mod.LANE_ENDPOINT, hosted.decisions.provider) is False
        assert gate_mod._takes_call(gate_mod.LANE_ENDPOINT, _config().decisions.provider) is True
        for spec in provider_mod.providers():
            assert provider_mod.CAPABILITY_CALL not in spec.supports

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("reason", "error"),
        [
            ("signed-out", "refused:signed-out"),
            ("not-eligible", "refused:not-eligible"),
            ("a" * 32, "refused:" + "a" * 32),
            ("a" * 33, "refused:unspecified"),
            ("", "refused:unspecified"),
            ("Signed-Out", "refused:unspecified"),
            ("two words", "refused:unspecified"),
            (t.SECRET_STATE, "refused:unspecified"),
            ("word\n" + t.SECRET_STATE, "refused:unspecified"),
            (None, "refused:unspecified"),
            (7, "refused:unspecified"),
        ],
        ids=[
            "a-word",
            "another-word",
            "32-characters",
            "33-characters",
            "empty",
            "upper-case",
            "two-words",
            "decision-text",
            "text-after-a-newline",
            "none",
            "a-number",
        ],
    )
    async def test_a_refusals_reason_word_is_on_the_row_and_nothing_else_is(
        self, monkeypatch, keystone, decision_rows, caplog, reason, error
    ):
        _, oracle = await _picked(monkeypatch, keystone)
        oracle.refuses, oracle.reason = True, reason
        with caplog.at_level(logging.DEBUG):
            assert await t._decide(_config()) is None
        assert [row["error"] for row in decision_rows] == [error]
        assert decision_rows[0]["answers"] is None
        assert t.SECRET_STATE not in json.dumps(decision_rows, default=str)
        assert t.SECRET_STATE not in caplog.text

    @pytest.mark.asyncio
    async def test_a_real_failure_is_not_a_refusal(
        self, monkeypatch, keystone, decision_rows, caplog
    ):
        _, oracle = await _picked(monkeypatch, keystone)
        oracle.fails = True
        with caplog.at_level(logging.DEBUG):
            assert await t._decide(_config()) is None
        assert [row["error"] for row in decision_rows] == ["provider"]
        assert "provider call failed (Broken)" in caplog.text
        assert t.SECRET_STATE not in caplog.text

    @pytest.mark.asyncio
    async def test_a_subclass_of_the_refusal_is_a_refusal(
        self, monkeypatch, keystone, decision_rows
    ):
        class Paused(DecisionRefused):
            pass

        oracle = t._Oracle()

        async def ask(state, questions, *, call):
            raise Paused("paused")

        oracle.ask = ask  # type: ignore[method-assign]
        t._install(monkeypatch, t._entry(provider=oracle.factory))
        keystone(True, endpoint=ACME)
        assert await t._decide(_config()) is None
        assert [row["error"] for row in decision_rows] == ["refused:paused"]

    @pytest.mark.asyncio
    async def test_refusals_and_failures_can_be_counted_apart(
        self, monkeypatch, keystone, decision_rows
    ):
        """A refusing provider still reads as enabled and each refusal is one row: a
        known limit. The rows say why, so a reader can count each kind."""
        _, oracle = await _picked(monkeypatch, keystone)
        oracle.refuses = True
        assert gate_mod.is_enabled(t.POINT, config=_config()) is True
        for reason in ("signed-out", "signed-out", "not-eligible"):
            oracle.reason = reason
            assert await t._decide(_config()) is None
        oracle.refuses, oracle.fails = False, True
        assert await t._decide(_config()) is None
        assert [row["error"] for row in decision_rows] == [
            "refused:signed-out",
            "refused:signed-out",
            "refused:not-eligible",
            "provider",
        ]


# ---------------------------------------------------------------------------
# The fleet policy comes first, and the models list is asked with the rest
# ---------------------------------------------------------------------------


class TestThePolicyComesFirst:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("policy", REFUSALS, ids=REFUSAL_IDS)
    @pytest.mark.parametrize(
        "answer", [t.OFFERED, t.SIGN_IN, t.HIDDEN], ids=["offered", "shown", "hidden"]
    )
    async def test_the_read_runs_no_check_for_an_entry_the_policy_refuses(
        self, monkeypatch, policy, answer
    ):
        """The entry is listed as not allowed, with nothing a check said (no reason
        line, no action), whatever its check would have answered: also an entry its
        edition would hide."""
        check = t._Check(answer)
        t._install(monkeypatch, t._entry(check=check))
        t._install_policy(monkeypatch, policy)
        payload = await t._get()
        assert check.calls == 0
        assert decision_models.last_offer("acme") is None
        assert payload["provider_permitted"]["acme"] is False
        row = t._rows_by_id(payload)["acme"]
        assert (row["available"], row["reason"], row["action"]) == (True, "", None)
        assert "saved_entry" not in payload, "listing an entry picks nothing"

    @pytest.mark.asyncio
    async def test_the_read_asks_only_the_entries_the_policy_allows(self, monkeypatch):
        refused, allowed = t._Check(), t._Check(t.SIGN_IN)
        t._install(monkeypatch, t._entry("acme", check=refused), t._entry("zeta", check=allowed))
        t._install_policy(
            monkeypatch, {"scopes": {"providers": {"mode": "deny", "deny": ["acme"]}}}
        )
        payload = await t._get()
        assert (refused.calls, allowed.calls) == (0, 1)
        permitted = payload["provider_permitted"]
        assert (permitted["acme"], permitted["zeta"]) == (False, True)
        assert t._rows_by_id(payload)["zeta"]["available"] is False

    @pytest.mark.asyncio
    async def test_an_answer_from_before_the_refusal_is_not_shown(self, monkeypatch):
        check = t._Check(t.SIGN_IN)
        t._install(monkeypatch, t._entry(check=check))
        assert t._rows_by_id(await t._get())["acme"]["reason"] != ""
        t._install_policy(monkeypatch, REFUSALS[1])
        row = t._rows_by_id(await t._get())["acme"]
        assert (row["available"], row["reason"], row["action"]) == (True, "", None)
        assert check.calls == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("policy", REFUSALS, ids=REFUSAL_IDS)
    async def test_the_pick_is_refused_before_the_check(self, monkeypatch, audit, policy):
        """Every part of the policy, the ``models`` list included, refuses the pick
        where the owner makes it, not only on each decision."""
        check = t._Check()
        t._install(monkeypatch, t._entry(check=check))
        t._install_policy(monkeypatch, policy)
        status, payload = await t._put({"preset": "acme"})
        assert (status, payload["code"]) == (403, "decisions_capability_denied")
        assert t._provider_config() == {}
        assert check.calls == 0
        row = [r for r in audit if r["operation"] == "decisions_provider_put"][-1]
        assert (row["outcome"], row["error"]) == ("denied", "decisions_capability_denied")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("policy", REFUSALS, ids=REFUSAL_IDS)
    async def test_consent_is_refused_before_the_check(self, monkeypatch, keystone, policy):
        """The ``host-denied`` case had no test: the consent write must ask the
        ``endpoints`` list about an entry's host."""
        check = t._Check()
        t._install(monkeypatch, t._entry(check=check))
        t._write_config_endpoint(ACME)
        t._apply_live(monkeypatch)
        t._install_policy(monkeypatch, policy)
        status, body = await t._consent_put({"enabled": True, "endpoint": ACME})
        assert (status, body["code"]) == (403, "decisions_capability_denied")
        assert not keystone.path.exists()
        assert check.calls == 0

    @pytest.mark.asyncio
    async def test_a_saved_entry_whose_model_the_policy_refuses_reads_as_not_in_use(
        self, monkeypatch, keystone
    ):
        check, oracle = await _picked(monkeypatch, keystone)
        assert (await t._put({"preset": "acme"}))[0] == 200
        t._install_policy(monkeypatch, REFUSALS[4])
        payload = await t._get()
        assert (payload["active"], payload["saved_entry"]) == ("none", "acme")
        assert payload["provider_permitted"]["acme"] is False
        assert await t._decide(_config()) is None
        assert oracle.asked == []

    @pytest.mark.asyncio
    async def test_the_pick_asks_the_ceiling_about_the_entrys_model(self, monkeypatch, sel_rows):
        t._install(monkeypatch, t._entry())
        t._install_policy(monkeypatch, EXACTLY_ONE_ENTRY)
        assert (await t._put({"preset": "acme"}))[0] == 200
        items = [r.get("item") for r in sel_rows()]
        assert {"providers:acme", f"endpoints:{ACME_HOST}", f"models:{ACME_MODEL}"} <= set(items)

    def test_a_denied_row_refuses_an_entry_the_list_allows(self, monkeypatch):
        """Each part is its own answer: the row, the list entry, the host and model."""
        entry = t._entry()
        t._install(monkeypatch, entry)
        allowed = {"acme": True}
        assert decisions_entries.entry_permitted(entry, hosted_denied=False, listed=allowed)
        assert not decisions_entries.entry_permitted(entry, hosted_denied=True, listed=allowed)
        assert not decisions_entries.entry_permitted(entry, hosted_denied=False, listed={})
        assert not decisions_entries.entry_permitted(
            entry, hosted_denied=False, listed={"acme": "yes"}
        )

    @pytest.mark.asyncio
    async def test_the_list_row_holds_the_row_answer_apart_from_the_list_answer(self, monkeypatch):
        """A row denial with a list that still says yes: the entry is not allowed, and
        its check is not run."""
        check = t._Check()
        t._install(monkeypatch, t._entry(check=check))
        monkeypatch.setattr(capability, "denied_sides", lambda *a, **k: (True, True))
        monkeypatch.setattr(capability, "row_offered", lambda *a, **k: False)
        payload = await t._get()
        assert payload["provider_permitted"]["acme"] is False
        assert check.calls == 0


# ---------------------------------------------------------------------------
# The model is the registered entry's
# ---------------------------------------------------------------------------


class TestTheModelIsTheEntrys:
    @pytest.mark.asyncio
    async def test_a_model_written_into_the_config_does_not_reach_the_provider(
        self, monkeypatch, keystone, sel_rows
    ):
        """config.json has other writers than the route, which writes the entry's model."""
        _, oracle = await _picked(monkeypatch, keystone)
        t._install_policy(monkeypatch, {"enabled": True})
        config = _config("some-other-model")
        assert await t._decide(config) is not None
        assert oracle.built[0][1] == ACME_MODEL
        assert gate_mod.lane_model(config, lane=gate_mod.LANE_ENDPOINT) == ACME_MODEL
        # On the send path an all-permitted check writes one row naming its items.
        items = [i for r in sel_rows() for i in str(r.get("item") or "").split("; ")]
        assert f"models:{ACME_MODEL}" in items
        assert "models:some-other-model" not in items

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("denied", "sent"),
        [(ACME_MODEL, False), ("some-other-model", True)],
        ids=["the-entrys-model-denied", "the-written-model-denied"],
    )
    async def test_the_models_list_is_asked_about_the_entrys_model(
        self, monkeypatch, keystone, denied, sent
    ):
        _, oracle = await _picked(monkeypatch, keystone)
        t._install_policy(monkeypatch, {"scopes": {"models": {"mode": "deny", "deny": [denied]}}})
        answers = await t._decide(_config("some-other-model"))
        assert (answers is not None) is sent
        assert bool(oracle.calls) is sent

    @pytest.mark.asyncio
    @pytest.mark.parametrize("written", ["", "sk-" + "a" * 48, "x" * 300])
    async def test_whatever_is_written_the_entry_answers_with_its_own(
        self, monkeypatch, keystone, written
    ):
        _, oracle = await _picked(monkeypatch, keystone)
        assert await t._decide(_config(written)) is not None
        assert oracle.built[0][1] == ACME_MODEL

    def test_a_built_in_model_keeps_the_configured_id(self, monkeypatch):
        t._install(monkeypatch, t._entry())
        config = t._config(model="hand-picked")
        assert gate_mod.lane_model(config, lane=gate_mod.LANE_ENDPOINT) == "hand-picked"
        ghost = t._config("edition://ghost", "hand-picked")
        assert gate_mod.lane_model(ghost, lane=gate_mod.LANE_ENDPOINT) == "hand-picked"


# ---------------------------------------------------------------------------
# A consent write that turns consent on asks the check first
# ---------------------------------------------------------------------------


class TestConsentAsksTheCheck:
    @pytest.fixture
    def saved(self, monkeypatch):
        """An entry the config names, in a process where no check ran."""
        check = t._Check()
        t._install(monkeypatch, t._entry(check=check))
        t._write_config_endpoint(ACME)
        t._apply_live(monkeypatch)
        return check

    @pytest.mark.asyncio
    async def test_a_fresh_process_asks_and_refuses_a_signed_out_entry(
        self, saved, keystone, audit
    ):
        """No check ran in this process, so memory has no answer: the write asks."""
        saved.offer = t.SIGN_IN
        status, body = await t._consent_put({"enabled": True, "endpoint": ACME})
        assert (status, body["code"]) == (409, "decisions_consent_no_model")
        assert body["error"] == "Sign in to Acme to use this model."
        assert saved.calls == 1
        assert not keystone.path.exists()
        row = [r for r in audit if r["operation"] == "decisions_consent_put"][-1]
        assert (row["outcome"], row["error"]) == ("denied", "entry")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("how", STOPS)
    async def test_an_old_offered_answer_is_not_enough(self, saved, monkeypatch, keystone, how):
        await t._get()
        assert decision_models.last_offer("acme") == t.OFFERED
        _stop(saved, monkeypatch, how)
        status, body = await t._consent_put({"enabled": True, "endpoint": ACME})
        assert (status, body["code"]) == (409, "decisions_consent_no_model")
        assert not keystone.path.exists()
        assert decision_models.blocks(ACME) is True

    @pytest.mark.asyncio
    async def test_an_entry_that_is_offered_now_gets_its_consent(self, saved, keystone):
        """Also when the last answer in memory said no: the owner signed in since."""
        saved.offer = t.SIGN_IN
        await t._get()
        assert decision_models.blocks(ACME) is True
        saved.offer = t.OFFERED
        status, view = await t._consent_put({"enabled": True, "endpoint": ACME})
        assert status == 200
        assert (view["endpoint"], view["permits"]) == (ACME, True)
        assert saved.calls == 2
        assert decision_models.blocks(ACME) is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            {"enabled": False},
            {"enabled": True},
            {"enabled": True, "endpoint": "https://other.example/v1/systemone"},
            {"tool_args": False},
        ],
        ids=["turning-off", "no-address-echoed", "another-address-echoed", "a-scope-alone"],
    )
    async def test_a_write_that_cannot_turn_consent_on_runs_no_check(self, saved, body):
        await t._consent_put(body)
        assert saved.calls == 0

    @pytest.mark.asyncio
    async def test_a_built_in_model_is_never_asked(self, monkeypatch, keystone):
        check = t._Check(t.HIDDEN)
        t._install(monkeypatch, t._entry(check=check))
        status, view = await t._consent_put({"enabled": True, "endpoint": t.HOSTED})
        assert (status, view["permits"]) == (200, True)
        assert check.calls == 0


# ---------------------------------------------------------------------------
# Boot validation loads no decision gate
# ---------------------------------------------------------------------------


_BOOT_PROBE = """
import sys
from kiro_crew import decision_models
from kiro_crew.platform.interfaces import DecisionModelEntry, DecisionModelOffer

async def check():
    return DecisionModelOffer("offered")

class Registry:
    def entries(self):
        return (
            DecisionModelEntry(
                id="acme", label="Acme", description="An example.", consent_text="Sent to Acme.",
                policy_endpoint="https://decide.acme.example", model="acme-1",
                provider=lambda provider_config, model: None, check=check,
            ),
        )

decision_models.validate_registry(Registry())
print(sorted(m for m in sys.modules if m.startswith("kiro_crew.decisions")))
"""


class TestBootCost:
    def test_validating_a_registry_with_an_entry_loads_no_decision_gate(self):
        """Every process validates the registry at boot, so the validator reads the
        built-in ids without importing the decisions package."""
        import kiro_crew

        env = dict(os.environ)
        src = str(Path(kiro_crew.__file__).resolve().parents[1])
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (src, env.get("PYTHONPATH"))))
        out = subprocess.run(
            [sys.executable, "-c", _BOOT_PROBE],
            capture_output=True,
            timeout=FALLBACK_TIMEOUT_SECS,
            check=True,
            env=env,
            **UTF8_TEXT,
        )
        assert out.stdout.strip() == "[]", out.stdout


# ---------------------------------------------------------------------------
# One entry alone: the host an entry names is the entry's
# ---------------------------------------------------------------------------


#: Addresses a person could write by hand to reach the entry's host with core's own
#: client, in spellings a host list must not be dodged by.
HAND_WRITTEN_ON_THE_HOST = [
    f"https://{ACME_HOST}/v1/systemone",
    f"https://{ACME_HOST}",
    f"https://{ACME_HOST.upper()}/v1/systemone",
    f"https://{ACME_HOST}./v1/systemone",
    f"https://{ACME_HOST}:8443/v1/systemone",
    f"https://user@{ACME_HOST}/v1/systemone",
    f"http://{ACME_HOST}/v1/systemone",
]


class TestOneEntryAlone:
    @pytest.mark.asyncio
    async def test_the_policy_that_allows_exactly_one_entry_lets_it_answer(
        self, monkeypatch, keystone
    ):
        check, oracle = t._Check(), t._Oracle()
        t._install(monkeypatch, t._entry(check=check, provider=oracle.factory))
        t._install_policy(monkeypatch, EXACTLY_ONE_ENTRY)
        payload = await t._get()
        assert [m for m, ok in payload["provider_permitted"].items() if ok] == ["acme"]
        assert (await t._put({"preset": "acme"}))[0] == 200
        t._apply_live(monkeypatch)
        status, view = await t._consent_put({"enabled": True, "endpoint": ACME})
        assert (status, view["permits"]) == (200, True)
        assert await t._decide(_config()) is not None
        assert len(oracle.calls) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("address", HAND_WRITTEN_ON_THE_HOST)
    async def test_that_policy_does_not_allow_a_hand_written_address_on_the_host(
        self, monkeypatch, keystone, hosted_oracle, address
    ):
        """The ``endpoints`` list names the host, and the ``providers`` list does not
        govern an address written by hand. The seam itself keeps the host for the entry."""
        t._install(monkeypatch, t._entry())
        t._install_policy(monkeypatch, EXACTLY_ONE_ENTRY)
        config = t._config(address, ACME_MODEL)
        assert decision_models.blocks(address) is True
        # Consent cannot be turned on for it.
        t._write_config_endpoint(address)
        t._apply_live(monkeypatch)
        status, body = await t._consent_put({"enabled": True, "endpoint": address})
        assert (status, body["code"]) == (409, "decisions_consent_no_model")
        # A consent already recorded for it sends nothing.
        keystone(True, endpoint=address)
        assert gate_mod.is_enabled(t.POINT, config=config) is False
        assert await t._decide(config) is None
        assert hosted_oracle.built == [] and hosted_oracle.calls == []
        view = await t._consent_get()
        assert (view["permits"], view["withdrawn"]) == (False, True)

    @pytest.mark.asyncio
    async def test_with_no_entry_registered_that_address_is_the_owners_as_before(
        self, monkeypatch, keystone, hosted_oracle
    ):
        monkeypatch.setattr(decision_models, "installed_context", lambda: None)
        address = HAND_WRITTEN_ON_THE_HOST[0]
        keystone(True, endpoint=address)
        assert decision_models.blocks(address) is False
        assert await t._decide(t._config(address, "jev-latest")) is not None
        assert len(hosted_oracle.calls) == 1

    @pytest.mark.asyncio
    async def test_a_hand_written_address_on_another_host_is_not_touched(
        self, monkeypatch, keystone, hosted_oracle
    ):
        t._install(monkeypatch, t._entry())
        address = "https://proxy.example/v1/systemone"
        keystone(True, endpoint=address)
        assert decision_models.blocks(address) is False
        assert await t._decide(t._config(address, "jev-latest")) is not None

    @pytest.mark.asyncio
    async def test_an_entry_cannot_take_a_built_in_models_address(
        self, monkeypatch, keystone, hosted_oracle
    ):
        """An edition adds models and never replaces one: an entry that names the
        hosted model's host, a SageMaker runtime host or this machine stops none of
        the built-in models."""
        from kiro_crew.decisions import local_models

        hosted_host = t.HOSTED.split("/")[2]
        t._install(
            monkeypatch,
            t._entry("acme", policy_endpoint=f"https://{hosted_host}"),
            t._entry("zeta", policy_endpoint="https://runtime.sagemaker.us-west-2.amazonaws.com"),
            t._entry("local", policy_endpoint="https://127.0.0.1"),
        )
        for address in (
            t.HOSTED,
            "none",
            "sagemaker://decision-model-a?region=us-west-2",
            local_models.endpoint_for(local_models.LOCAL_MODELS[0].default_port),
        ):
            assert decision_models.blocks(address) is False, address
        keystone(True)
        assert await t._decide(t._config()) is not None
        assert len(hosted_oracle.calls) == 1


# ---------------------------------------------------------------------------
# Overlapping checks, a cancelled read, the Secrets page
# ---------------------------------------------------------------------------


class TestSmallerPoints:
    @pytest.mark.asyncio
    async def test_the_check_that_started_last_gives_the_answer(self, monkeypatch):
        """Two checks of one entry overlap, and the older one ends last."""
        release, started = asyncio.Event(), asyncio.Event()
        calls = {"n": 0}

        async def check():
            calls["n"] += 1
            if calls["n"] == 1:
                started.set()
                await release.wait()
                return t.OFFERED
            return t.SIGN_IN

        t._install(monkeypatch, t._entry(check=check))
        first = asyncio.ensure_future(t._get())
        await asyncio.wait_for(started.wait(), timeout=FALLBACK_TIMEOUT_SECS)
        await t._get()
        assert decision_models.last_offer("acme").state == DECISION_MODEL_UNAVAILABLE
        release.set()
        await first
        assert decision_models.last_offer("acme").state == DECISION_MODEL_UNAVAILABLE
        assert decision_models.blocks(ACME) is True

    @pytest.mark.asyncio
    async def test_a_cancelled_read_leaves_the_last_answer(self, monkeypatch):
        """The request that asked is cancelled while the check runs."""
        check = t._Check()
        started = asyncio.Event()

        async def slow_check():
            if check.hangs:
                started.set()
                await asyncio.Event().wait()
            return check.offer

        t._install(monkeypatch, t._entry(check=slow_check))
        await t._get()
        check.hangs = True
        task = asyncio.ensure_future(t._get())
        await asyncio.wait_for(started.wait(), timeout=FALLBACK_TIMEOUT_SECS)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert decision_models.last_offer("acme") == t.OFFERED
        assert decision_models.blocks(ACME) is False

    @pytest.mark.asyncio
    async def test_a_check_that_cancels_itself_is_hidden(self, monkeypatch, caplog):
        async def check():
            raise asyncio.CancelledError

        t._install(monkeypatch, t._entry(check=check))
        with caplog.at_level(logging.DEBUG):
            payload = await t._get()
        assert payload["entries"] == []
        assert decision_models.last_offer("acme").state == DECISION_MODEL_HIDDEN
        assert "speech" not in caplog.text

    @pytest.mark.parametrize(
        "address", [ACME, "edition://ghost"], ids=["registered", "not-registered"]
    )
    def test_the_hosted_key_is_not_in_use_for_an_entry_address(
        self, monkeypatch, keystone, address
    ):
        """The Secrets page reads the hosted model's key as in use only for an address
        core's own client is built for."""
        from kiro_crew.dashboard.handlers import secrets_usage_readers as readers
        from kiro_crew.decisions.impl_systemone import VAULT_SECRET_NAME

        t._install(monkeypatch, t._entry())
        added: list = []

        def scan(endpoint: str) -> list:
            added.clear()
            keystone(True, endpoint=endpoint)
            provider = SimpleNamespace(endpoint=endpoint, api_key=f"secret://{VAULT_SECRET_NAME}")
            config = SimpleNamespace(decisions=SimpleNamespace(provider=provider))
            readers.scan_decisions(
                config, frozenset({VAULT_SECRET_NAME}), lambda name, place: added.append(name)
            )
            return list(added)

        assert scan(address) == []
        assert scan(t.HOSTED) == [VAULT_SECRET_NAME], "the hosted model still reads it"

    def test_an_entry_may_wait_as_long_as_the_slowest_built_in_model(self):
        from kiro_crew.decisions import local_models

        slowest = max(m.timeout_ms for m in local_models.LOCAL_MODELS)
        assert decision_models.MAX_TIMEOUT_MS == slowest
        limit = t._entry(
            timeout_ms=slowest
        )  # flake-ok: entry data held to a bound, no wait rides on it
        decision_models.validate_registry(t._Registry(limit))

    @pytest.mark.asyncio
    async def test_an_unavailable_answer_needs_no_reason(self, monkeypatch):
        t._install(monkeypatch, t._entry(check=t._Check(DecisionModelOffer("unavailable"))))
        row = t._rows_by_id(await t._get())["acme"]
        assert (row["available"], row["reason"], row["action"]) == (False, "", None)


# ---------------------------------------------------------------------------
# The host rule reads the full context, so no installed context does not turn it off
# ---------------------------------------------------------------------------

HAND = f"https://{ACME_HOST}/v1/systemone"
#: Addresses of the built-in models. The host rule never stops one.
BUILT_IN = ["", "none", t.HOSTED, "sagemaker://x?region=us-east-1", "http://127.0.0.1:8080/v1"]


def _no_installed_context(monkeypatch, read) -> list:
    """No context is installed, and the full read is *read*. Returns the reads made."""
    from kiro_crew.platform import context as pc

    reads: list = []

    def current_context():
        reads.append(True)
        return read()

    monkeypatch.setattr(decision_models, "installed_context", lambda: None)
    monkeypatch.setattr(pc, "current_context", current_context)
    return reads


def _real_context_read(monkeypatch) -> list:
    """The real ``current_context()`` with nothing installed. Returns the config loads."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.platform import context as pc

    loads: list = []
    real = KiroCrewConfig.load.__func__

    def load(cls, *args, **kwargs):
        loads.append(True)
        return real(cls, *args, **kwargs)

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(load))
    monkeypatch.setattr(pc, "current_context", pc.current_context.real)
    assert pc.installed_context() is None
    return loads


def _raises(exc: BaseException):
    def read():
        raise exc

    return read


class TestTheHostRuleWithNoInstalledContext:
    @pytest.mark.asyncio
    async def test_the_rule_finds_the_entries_through_the_full_context(
        self, monkeypatch, keystone, hosted_oracle
    ):
        """No context is installed and the full context registers the entry: an
        address written by hand on the entry's host is not sent by core's own client."""
        ctx = SimpleNamespace(governance=None, decision_models=t._Registry(t._entry()))
        _no_installed_context(monkeypatch, lambda: ctx)
        keystone(True, endpoint=HAND)
        assert decision_models.registered() == (), "the list still peeks"
        assert decision_models.blocks(HAND) is True
        assert gate_mod.is_enabled(t.POINT, config=t._config(HAND, "any-model")) is False
        assert await t._decide(t._config(HAND, "any-model")) is None
        assert hosted_oracle.built == [] and hosted_oracle.calls == []
        t._write_config_endpoint(HAND)
        t._apply_live(monkeypatch)
        status, body = await t._consent_put({"enabled": True, "endpoint": HAND})
        assert (status, body["code"]) == (409, "decisions_consent_no_model")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "read",
        [
            _raises(decision_models.PlatformCompositionError("no companion was composed")),
            _raises(RuntimeError("the config could not be loaded")),
            lambda: SimpleNamespace(decision_models=SimpleNamespace(entries=_raises(OSError()))),
        ],
        ids=["refuses-to-compose", "raises", "registry-raises"],
    )
    async def test_a_read_that_fails_stops_the_address(
        self, monkeypatch, keystone, hosted_oracle, read
    ):
        """The hosts the entries claim are not known, so nothing written by hand is
        sent off this machine. A built-in model's address is never stopped."""
        _no_installed_context(monkeypatch, read)
        keystone(True, endpoint=HAND)
        assert decision_models.blocks(HAND) is True
        assert decision_models.blocks("https://proxy.example/v1/systemone") is True
        assert await t._decide(t._config(HAND, "any-model")) is None
        assert hosted_oracle.built == [] and hosted_oracle.calls == []
        assert [a for a in BUILT_IN if decision_models.blocks(a)] == []

    def test_a_registry_that_raises_in_an_installed_context_stops_it_too(self, monkeypatch):
        t._install(monkeypatch)
        t._stand_in(monkeypatch).decision_models = SimpleNamespace(entries=_raises(OSError()))
        assert decision_models.registered() == ()
        assert decision_models.blocks(HAND) is True
        assert decision_models.blocks(ACME) is True

    def test_no_model_and_the_hosted_default_cost_no_read(self, monkeypatch):
        """The gate asks on every decision. For the addresses most installs have,
        the context is not read at all, installed or not."""
        reads = _no_installed_context(monkeypatch, _raises(AssertionError("read")))
        for address in ("", "none", t.HOSTED, None, 7):
            assert decision_models.blocks(address) is False
        assert reads == []

    def test_with_nothing_registered_no_address_is_stopped_and_none_is_parsed(self, monkeypatch):
        import kiro_crew.decisions.impl_sagemaker as sagemaker
        import kiro_crew.decisions.local_models as local_models
        import kiro_crew.platform.governance_parts.matching as matching

        parsed: list = []
        for module, name in (
            (matching, "url_policy_hosts"),
            (local_models, "is_loopback_endpoint"),
            (sagemaker, "is_sagemaker_endpoint"),
        ):
            monkeypatch.setattr(module, name, lambda address, name=name: parsed.append(name))
        t._install(monkeypatch)
        for address in [HAND, *HAND_WRITTEN_ON_THE_HOST, *BUILT_IN, f"//{ACME_HOST}/x"]:
            assert decision_models.blocks(address) is False
        assert parsed == []

    def test_a_standalone_host_with_no_context_composes_its_default_once(self, monkeypatch):
        """What each decision costs with nothing installed: the first one that names
        an address written by hand loads the config and installs the default
        context. The later ones read it."""
        from kiro_crew.platform import context as pc

        loads = _real_context_read(monkeypatch)
        for _ in range(3):
            assert decision_models.blocks(HAND) is False
        assert len(loads) == 1
        assert pc.installed_context() is not None

    def test_a_host_that_is_not_standalone_reads_and_stops_on_each_decision(self, monkeypatch):
        """Boot did not run on a host whose profile is an edition's: the read raises
        each time, the address is stopped each time, and nothing is installed."""
        from kiro_crew.platform import context as pc

        loads = _real_context_read(monkeypatch)
        monkeypatch.setenv("KIROCREW_PROFILE", "enterprise")
        for _ in range(2):
            assert decision_models.blocks(HAND) is True
        assert len(loads) == 2
        assert decision_models.blocks(t.HOSTED) is False
        assert len(loads) == 2
        assert pc.installed_context() is None

    def test_a_stand_in_context_with_no_slot_registers_nothing(self, monkeypatch):
        """A composed context always has the slot. A stand-in without it reads as
        the default registry does, for the list and for the host rule."""
        reads = _no_installed_context(monkeypatch, lambda: SimpleNamespace(governance=None))
        assert decision_models.blocks(HAND) is False
        assert reads == [True]

    def test_loading_the_config_does_not_ask_the_host_rule(self, monkeypatch):
        """The full read loads the config when nothing is installed. That load must
        not come back here, or the read would run inside itself."""
        from kiro_crew.config.loader import KiroCrewConfig

        monkeypatch.setattr(decision_models, "_claimed", _raises(AssertionError("re-entered")))
        monkeypatch.setattr(decision_models, "registered", _raises(AssertionError("re-entered")))
        t._write_config_endpoint(HAND)
        assert KiroCrewConfig.load().decisions.provider.endpoint == HAND

    def test_an_entry_on_this_machine_does_not_own_its_host(self, monkeypatch):
        """A loopback address is a built-in model's and the rule never stops one, so
        an entry that names this machine shares it with an address written by hand."""
        entry = t._entry(policy_endpoint="https://127.0.0.1:9443/v1")
        decision_models.validate_registry(t._Registry(entry))
        t._install(monkeypatch, entry)
        assert decision_models.blocks("https://127.0.0.1:9443/v1/other") is False
        assert decision_models.blocks("https://[::1]:9443/v1") is False


# ---------------------------------------------------------------------------
# The rule reads the context the caller runs under: a policy-only one, a scoped one
# ---------------------------------------------------------------------------


def _default_and_composed(monkeypatch, decisions: dict | None = None):
    """Two real contexts with nothing installed: the public default, and the one an
    edition composes from it, with a fleet policy and one registered entry."""
    import dataclasses

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.platform import bootstrap
    from kiro_crew.platform.governance import parse_policy

    _real_context_read(monkeypatch)
    default = bootstrap.build_default_context(KiroCrewConfig.load(), profile="standalone")
    ceiling = None
    if decisions is not None:
        policy = {"version": 1, "boot": {"fail_closed": True}}
        ceiling = parse_policy({**policy, "capabilities": {"decisions": decisions}})
    composed = dataclasses.replace(
        default, governance=ceiling, decision_models=t._Registry(t._entry())
    )
    return default, composed


class TestTheHostRuleUnderOtherContexts:
    @pytest.mark.asyncio
    async def test_a_policy_only_context_registers_no_entry_and_the_rule_stops_nothing_there(
        self, monkeypatch, keystone, hosted_oracle
    ):
        """The stated exception to "the host is the entry's alone".

        A process that runs no boot installs the edition's policy parts over the
        public default (``bootstrap._policy_only``): the fleet policy that allows
        the entry's host, and no entry. The rule finds nothing registered there
        and stops nothing. So with a consent for a hand-written address on that
        host, and a config that names it with a model the policy allows, the gate
        asks core's own client. Under the edition's whole context the same
        decision is stopped. A change to either half shows here.
        """
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.platform import bootstrap
        from kiro_crew.platform import context as pc

        _, composed = _default_and_composed(monkeypatch, EXACTLY_ONE_ENTRY)
        assert "decision_models" not in bootstrap.UNBOOTED_POLICY_SLOTS
        policy_only = bootstrap._policy_only(composed, KiroCrewConfig.load())
        assert policy_only.governance is composed.governance
        assert tuple(policy_only.decision_models.entries()) == ()
        keystone(True, endpoint=HAND)
        config = t._config(HAND, ACME_MODEL)

        pc.set_context(policy_only)
        assert decision_models.blocks(ACME) is True, "the entry itself is not usable there"
        assert decision_models.blocks(HAND) is False
        assert await t._decide(config) is not None
        assert len(hosted_oracle.built) == 1 and len(hosted_oracle.calls) == 1

        pc.set_context(composed)
        assert decision_models.blocks(HAND) is True
        assert await t._decide(config) is None
        assert len(hosted_oracle.built) == 1 and len(hosted_oracle.calls) == 1

    def test_inside_a_scope_the_rule_reads_the_scopes_context(self, monkeypatch):
        """``scoped_context`` applies a context to one call and installs nothing.
        The rule reads that one, whatever is installed. The list's peek does not:
        it reads the installed context alone."""
        from kiro_crew.platform import context as pc

        default, composed = _default_and_composed(monkeypatch)
        other = "https://proxy.example/v1/systemone"

        pc.set_context(default)
        assert decision_models.blocks(HAND) is False
        with pc.scoped_context(composed):
            assert decision_models.blocks(HAND) is True
            assert decision_models.blocks(other) is False
            assert decision_models.registered() == ()
        assert decision_models.blocks(HAND) is False

        pc.set_context(composed)
        assert decision_models.blocks(HAND) is True
        with pc.scoped_context(default):
            assert decision_models.blocks(HAND) is False
            assert [entry.id for entry in decision_models.registered()] == ["acme"]
        assert decision_models.blocks(HAND) is True


# ---------------------------------------------------------------------------
# What the row and the log say when the provider call ends without an answer
# ---------------------------------------------------------------------------


class _Sly(str):
    """A reason whose text is a slug and whose ``str()`` is the decision text."""

    def __str__(self) -> str:
        return t.SECRET_STATE

    def __format__(self, spec: str) -> str:
        return t.SECRET_STATE

    def __radd__(self, other: str) -> str:
        return other + t.SECRET_STATE


class TestHowTheCallEnds:
    @pytest.mark.asyncio
    async def test_the_row_holds_the_matched_word_not_what_the_reason_prints(
        self, monkeypatch, keystone, decision_rows, caplog
    ):
        _, oracle = await _picked(monkeypatch, keystone)
        oracle.refuses, oracle.reason = True, _Sly("signed-out")
        with caplog.at_level(logging.DEBUG):
            assert await t._decide(_config()) is None
        assert [row["error"] for row in decision_rows] == ["refused:signed-out"]
        assert type(decision_rows[0]["error"]) is str
        assert t.SECRET_STATE not in caplog.text

    @pytest.mark.asyncio
    async def test_a_timeout_the_provider_raises_reads_timeout(
        self, monkeypatch, keystone, decision_rows
    ):
        """A provider that wants the row to read ``provider`` or ``refused:<word>``
        for its own time limit catches the time-out and raises that."""
        oracle = t._Oracle()

        async def ask(state, questions, *, call):
            raise asyncio.TimeoutError("the service took too long")

        oracle.ask = ask  # type: ignore[method-assign]
        t._install(monkeypatch, t._entry(provider=oracle.factory))
        keystone(True, endpoint=ACME)
        assert await t._decide(_config()) is None
        assert [row["error"] for row in decision_rows] == ["timeout"]

    @pytest.mark.asyncio
    async def test_at_its_limit_core_cancels_the_ask_and_the_row_reads_timeout(
        self, monkeypatch, keystone, decision_rows
    ):
        oracle, seen = t._Oracle(), []

        async def ask(state, questions, *, call):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                seen.append("cancelled")
                raise

        oracle.ask = ask  # type: ignore[method-assign]
        t._install(monkeypatch, t._entry(provider=oracle.factory))
        keystone(True, endpoint=ACME)
        answer = await gate_mod.decide(
            t.POINT, t.SECRET_STATE, t.QUESTIONS, config=_config(), max_wait_s=0
        )
        assert answer is None
        assert seen == ["cancelled"]
        assert [row["error"] for row in decision_rows] == ["timeout"]

    @pytest.mark.asyncio
    async def test_the_time_left_is_what_the_config_file_says_not_the_entrys_limit(
        self, monkeypatch, keystone, gate_clock
    ):
        """The pick writes ``entry.timeout_ms``. Another writer of the file can set
        more, as it can for a built-in model, and the provider is told that."""
        _, oracle = await _picked(monkeypatch, keystone)
        assert LONG_BUDGET_MS > decision_models.MAX_TIMEOUT_MS
        assert await t._decide(_long_budget_config()) is not None
        assert oracle.asked[0].time_left_s == LONG_BUDGET_MS / 1000

    @pytest.mark.asyncio
    async def test_the_time_a_slow_build_took_is_off_the_time_left(
        self, monkeypatch, keystone, gate_clock
    ):
        """The build moves the gate's clock by a quarter of a second, and no real
        time is waited for."""
        oracle = t._Oracle()
        build = 0.25

        def factory(provider_config, model):
            gate_clock.now += build
            return oracle

        t._install(monkeypatch, t._entry(provider=factory))
        keystone(True, endpoint=ACME)
        assert await t._decide(_config()) is not None
        limit = _config().decisions.provider.timeout_ms / 1000
        assert oracle.asked[0].time_left_s == limit - build

    @pytest.mark.asyncio
    async def test_a_refusal_raised_while_the_provider_is_built_is_a_refusal(
        self, monkeypatch, keystone, decision_rows, caplog
    ):
        def factory(provider_config, model):
            raise DecisionRefused("signed-out")

        t._install(monkeypatch, t._entry(provider=factory))
        keystone(True, endpoint=ACME)
        with caplog.at_level(logging.DEBUG):
            assert await t._decide(_config()) is None
        assert [row["error"] for row in decision_rows] == ["refused:signed-out"]
        assert "provider refused the decision (DecisionRefused)" in caplog.text

    @pytest.mark.asyncio
    async def test_a_refusal_is_logged_as_one_by_class_once_at_warning(
        self, monkeypatch, keystone, caplog
    ):
        _, oracle = await _picked(monkeypatch, keystone)
        oracle.refuses, oracle.reason = True, t.SECRET_STATE
        monkeypatch.setattr(gate_mod, "_provider_error_warned", set())
        with caplog.at_level(logging.DEBUG, logger="kiro_crew.decisions.gate"):
            for _ in range(2):
                assert await t._decide(_config()) is None
            oracle.refuses, oracle.fails = False, True
            assert await t._decide(_config()) is None
        said = [(r.levelno, r.getMessage()) for r in caplog.records if " provider " in r.message]
        refusal = f"decisions: {t.POINT} provider refused the decision (DecisionRefused)"
        assert said == [
            (logging.WARNING, refusal),
            (logging.INFO, refusal),
            (logging.WARNING, f"decisions: {t.POINT} provider call failed (Broken)"),
        ]
        assert t.SECRET_STATE not in caplog.text

    @pytest.mark.asyncio
    async def test_a_warm_up_builds_the_provider_and_awaits_its_warm_with_no_call(
        self, monkeypatch, keystone
    ):
        """A warm-up is not a decision: the provider gets no decision point and no
        time left, and ``ask`` is not called."""
        oracle, warmed = t._Oracle(), []

        async def warm(*args, **kwargs):
            warmed.append((args, kwargs))

        oracle.warm = warm  # type: ignore[attr-defined]
        t._install(monkeypatch, t._entry(provider=oracle.factory))
        keystone(True, endpoint=ACME)
        monkeypatch.setattr(gate_mod, "_snapshot", lambda: _config("other-model"))
        assert await gate_mod.warm(t.POINT) is True
        assert [model for _, model in oracle.built] == [ACME_MODEL]
        assert warmed == [((), {})]
        assert oracle.asked == []


# ---------------------------------------------------------------------------
# Checks that overlap, and what the settings read writes
# ---------------------------------------------------------------------------


class TestEachCallerGetsItsOwnAnswer:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("write", ["pick", "consent"])
    async def test_a_write_whose_check_was_replaced_acts_on_its_own_answer(
        self, monkeypatch, keystone, write
    ):
        """The write's check says "sign in". A check that started later says
        "offered" and is the one kept. The write is still refused."""
        release, started = asyncio.Event(), asyncio.Event()
        calls = {"n": 0}

        async def check():
            calls["n"] += 1
            if calls["n"] == 1:
                started.set()
                await release.wait()
                return t.SIGN_IN
            return t.OFFERED

        entry = t._entry(check=check)
        t._install(monkeypatch, entry)
        if write == "pick":
            pending = asyncio.ensure_future(t._put({"preset": "acme"}))
        else:
            t._write_config_endpoint(ACME)
            t._apply_live(monkeypatch)
            pending = asyncio.ensure_future(t._consent_put({"enabled": True, "endpoint": ACME}))
        await asyncio.wait_for(started.wait(), timeout=FALLBACK_TIMEOUT_SECS)
        assert (await decision_models.check(entry)).state == "offered"
        release.set()
        status, body = await pending
        code = (
            "decisions_provider_entry_unavailable"
            if write == "pick"
            else "decisions_consent_no_model"
        )
        assert (status, body["code"]) == (409, code)
        assert body["error"] == "Sign in to Acme to use this model."
        assert decision_models.last_offer("acme").state == "offered"

    @pytest.mark.asyncio
    async def test_when_the_later_check_is_cancelled_no_answer_is_kept(self, monkeypatch):
        """The entry reads as it did before both checks, and its provider is the gate."""
        release, started = asyncio.Event(), asyncio.Event()
        calls = {"n": 0}

        async def check():
            calls["n"] += 1
            if calls["n"] == 1:
                await release.wait()
                return t.SIGN_IN
            started.set()
            await asyncio.Event().wait()

        entry = t._entry(check=check)
        t._install(monkeypatch, entry)
        first = asyncio.ensure_future(decision_models.check(entry))
        second = asyncio.ensure_future(decision_models.check(entry))
        await asyncio.wait_for(started.wait(), timeout=FALLBACK_TIMEOUT_SECS)
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        release.set()
        assert (await first).state == DECISION_MODEL_UNAVAILABLE
        assert decision_models.last_offer("acme") is None
        assert decision_models.blocks(ACME) is False

    @pytest.mark.asyncio
    async def test_the_settings_read_writes_no_audit_row_for_an_entry(self, monkeypatch, sel_rows):
        """The read draws offers. With an entry registered it writes the rows it
        writes with none."""
        t._install_policy(monkeypatch, EXACTLY_ONE_ENTRY)
        t._install(monkeypatch)
        await t._get()
        with_none = len(sel_rows())
        t._install(monkeypatch, t._entry())
        await t._get()
        assert len(sel_rows()) == 2 * with_none
