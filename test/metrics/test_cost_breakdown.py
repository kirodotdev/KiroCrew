"""Cost attribution over the token row store.

The guarded failures are attribution ones: a truncated model list hides the
model switch that actually moves the bill, and reading ``surface`` instead of
deriving the channel from the session key silently books every Telegram turn as
dashboard spend.
"""
from __future__ import annotations

import json
import logging
import math
from datetime import datetime, timedelta, timezone

import pytest

from kiro_crew.dashboard.handlers import usage as usage_mod
from kiro_crew.messaging.link import TELEMETRY_CHANNELS, telemetry_channel_of


def _row(*, slot, model="m", credits=1.0, used=0, window=1_000_000, age_days=0.0,
         surface="dashboard", app=None):
    ts = datetime.now(timezone.utc) - timedelta(days=age_days)
    row = {
        "_type": "tokens", "ts": ts.isoformat(), "slot": slot, "model": model,
        "credits": credits, "context_used": used, "context_window": window,
        "surface": surface, "agent": "kirocrew", "provider": "acp",
    }
    if app is not None:
        row["app"] = app
    return row


@pytest.fixture()
def store(tmp_path, monkeypatch):
    """Point the aggregator at a throwaway row store."""
    def _write(rows):
        d = tmp_path / "usage" / ("to" + "kens")
        d.mkdir(parents=True, exist_ok=True)
        shard = d / "shard.jsonl"
        shard.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        monkeypatch.setattr(usage_mod, "_shards_in_window", lambda days, until=None: [shard])
        # The 30s memo would otherwise serve a previous test's answer.
        monkeypatch.setattr(usage_mod, "_COST_CACHE", None)
        monkeypatch.setattr(usage_mod, "_COST_CACHE_KEY", None)
        return shard
    return _write


class TestChannelAttribution:
    def test_a_bare_dashboard_slot_key_is_dashboard_not_other(self):
        """The row store persists ``_ChatSlot.key``, which has no namespace prefix.

        Without a rule for that shape every dashboard turn read back from the
        store lands in the catch-all bucket, which is where 84% of real spend sat.
        """
        assert telemetry_channel_of("chat-41-1785445181") == "dashboard"

    @pytest.mark.parametrize("key", ["chatty-thing", "chat-", "chat-x-1", "chat-1"])
    def test_the_dashboard_rule_stays_anchored(self, key):
        assert telemetry_channel_of(key) != "dashboard"

    def test_every_label_stays_inside_the_closed_set(self):
        for key in ("chat-1-2", "telegram_9", "subagent:a", "_hb", "junk"):
            assert telemetry_channel_of(key) in TELEMETRY_CHANNELS

    def test_historical_wrong_surface_telegram_is_not_booked_as_dashboard(self, store):
        """Both historical rows say dashboard; only the key can separate them.

        The row schema has no writer marker, so a non-empty surface does not prove
        that the row came from a corrected write site.
        """
        store([
            _row(slot="chat-1-1700000000", credits=10.0, surface="dashboard"),
            _row(slot="telegram_555", credits=4.0, surface="dashboard"),
        ])
        by = {r["name"]: r for r in usage_mod.cost_breakdown(7)["by_channel"]}
        assert by["dashboard"]["credits"] == 10.0
        assert by["telegram"]["credits"] == 4.0

    def test_channels_carry_a_period_delta(self, store):
        """The table renders a "vs last" column for channels too, so the data has
        to exist -- a header over an always-empty column promises a number that
        never arrives."""
        store([
            _row(slot="telegram_1", credits=2.0, age_days=0.5),
            _row(slot="telegram_1", credits=8.0, age_days=9.0),
            _row(slot="chat-1-1", credits=5.0, age_days=0.5),
        ])
        by = {r["name"]: r for r in usage_mod.cost_breakdown(7)["by_channel"]}
        assert by["telegram"]["delta_pct"] == -75.0
        assert by["dashboard"]["delta_pct"] is None

    def test_a_bots_work_sums_under_bot_and_its_worker_still_opens(self, store):
        """A Bot's chat and its worker sum under ``bot``, in both periods; the
        worker row keeps its ``dashboard`` transport, which is what links it."""
        worker = _row(slot="chat-41-1700000000", credits=3.0)
        worker["agent"] = "kirocrew-mate-worker"
        store([
            _row(slot="member-ops.memory-member-ops-1a2b", credits=4.0),
            _row(slot="member-ops.memory-member-ops-1a2b", credits=2.0, age_days=9.0),
            worker,
            _row(slot="chat-7-1700000000", credits=1.0),
        ])
        d = usage_mod.cost_breakdown(7)
        by = {r["name"]: r for r in d["by_channel"]}
        assert by["bot"]["credits"] == 7.0
        assert by["bot"]["delta_pct"] == 250.0
        assert by["dashboard"]["credits"] == 1.0
        assert "other" not in by
        rows = {c["slot"]: c for c in d["conversations"]}
        assert rows["chat-41-1700000000"]["channel"] == "dashboard"


class TestModelRanking:
    def test_no_model_is_truncated_away(self, store):
        """A top-N slice would drop the cheap models, and one of them being new
        is exactly the signal a spend page exists to show."""
        store([_row(slot="chat-1-1", model=f"m{i}", credits=float(20 - i))
               for i in range(9)])
        rows = usage_mod.cost_breakdown(7)["by_model"]
        assert len(rows) == 9
        assert [r["name"] for r in rows] == [f"m{i}" for i in range(9)]

    def test_a_model_with_no_prior_spend_reports_no_delta(self, store):
        """None, not a percentage: there is no change from zero to express."""
        store([
            _row(slot="chat-1-1", model="fresh", credits=5.0, age_days=0.5),
            _row(slot="chat-1-1", model="old", credits=5.0, age_days=0.5),
            _row(slot="chat-1-1", model="old", credits=2.0, age_days=9.0),
        ])
        by = {r["name"]: r for r in usage_mod.cost_breakdown(7)["by_model"]}
        assert by["fresh"]["delta_pct"] is None
        assert by["old"]["delta_pct"] == 150.0

    def test_shares_are_of_the_current_period_only(self, store):
        store([
            _row(slot="chat-1-1", model="a", credits=3.0, age_days=0.5),
            _row(slot="chat-1-1", model="b", credits=1.0, age_days=0.5),
            _row(slot="chat-1-1", model="a", credits=99.0, age_days=9.0),
        ])
        d = usage_mod.cost_breakdown(7)
        assert d["credits"] == 4.0
        assert d["prior_credits"] == 99.0
        by = {r["name"]: r for r in d["by_model"]}
        assert by["a"]["share_pct"] == 75.0

    def test_a_share_is_measured_before_the_amounts_are_rounded(self, store):
        """10.06 and 0.06 credits arrive as 10.1 of 10.1; only the shares tell the part."""
        store([
            _row(slot="chat-1-1", model="big", credits=10.06, age_days=0.5),
            _row(slot="chat-1-1", model="small", credits=0.06, age_days=0.5),
        ])
        d = usage_mod.cost_breakdown(7)
        by = {r["name"]: r for r in d["by_model"]}
        assert (d["credits"], by["big"]["credits"], by["small"]["credits"]) == (10.1, 10.1, 0.1)
        assert (by["big"]["share_pct"], by["small"]["share_pct"]) == (99.4, 0.6)
        assert by["big"].get("share_ratio") == pytest.approx(10.06 / 10.12)
        assert by["small"].get("share_ratio") == pytest.approx(0.06 / 10.12)

    def test_a_part_is_never_sent_as_the_whole_window(self, store):
        """``share_pct`` rounds 99.996% up to 100.0; the unrounded ratio stays a part."""
        store([
            _row(slot="chat-1-1", model="big", credits=999.96, age_days=0.5),
            _row(slot="chat-1-1", model="small", credits=0.04, age_days=0.5),
        ])
        by = {r["name"]: r for r in usage_mod.cost_breakdown(7)["by_model"]}
        assert by["big"].get("share_ratio") == pytest.approx(0.99996)
        assert by["small"].get("share_ratio") == pytest.approx(0.00004)
        store([_row(slot="chat-1-1", model="only", credits=999.96, age_days=0.5)])
        assert usage_mod.cost_breakdown(7)["by_model"][0].get("share_ratio") == 1.0


class TestContextBands:
    def test_bands_group_by_absolute_tokens_and_average_within(self, store):
        """Absolute tokens, not occupancy: spend tracks how many tokens are
        re-sent, and window sizes differ per model."""
        store([
            _row(slot="chat-1-1", credits=6.0, used=100_000),
            _row(slot="chat-1-1", credits=8.0, used=150_000),
            _row(slot="chat-1-1", credits=30.0, used=850_000),
        ])
        bands = {b["label"]: b for b in usage_mod.cost_breakdown(7)["context_bands"]}
        assert bands["0k–200k"]["turns"] == 2
        assert bands["0k–200k"]["mean_credits"] == 7.0
        assert bands["800k–1000k"]["mean_credits"] == 30.0

    def test_a_row_without_occupancy_is_left_out_rather_than_bucketed_at_zero(self, store):
        store([_row(slot="chat-1-1", credits=5.0, used=0)])
        d = usage_mod.cost_breakdown(7)
        assert d["turns"] == 1
        assert d["context_bands"] == []


class TestConversations:
    def test_growth_is_withheld_until_a_slope_means_something(self, store):
        store([_row(slot="chat-1-1", credits=1.0, used=100_000 * (i + 1))
               for i in range(3)])
        c = usage_mod.cost_breakdown(7)["conversations"][0]
        assert c["growth_pct_per_turn"] is None
        assert c["turns_to_compaction"] is None

    def test_growth_projects_turns_to_compaction(self, store):
        # 10% -> 60% over 6 turns = +10%/turn, leaving 30 points to the 90% line.
        store([_row(slot="chat-1-1", credits=1.0, used=100_000 * (i + 1), age_days=1 - i * 0.1)
               for i in range(6)])
        c = usage_mod.cost_breakdown(7)["conversations"][0]
        assert c["growth_pct_per_turn"] == 10.0
        assert c["turns_to_compaction"] == 3

    def test_growth_counts_a_partial_final_turn_to_reach_compaction(self, store):
        # 35% -> 85% over 6 turns = +10%/turn. The 5 remaining points still
        # require one more completed turn; truncating 5 / 10 would report zero.
        store([_row(slot="chat-1-1", credits=1.0, used=350_000 + 100_000 * i,
                    age_days=1 - i * 0.1) for i in range(6)])
        c = usage_mod.cost_breakdown(7)["conversations"][0]
        assert c["growth_pct_per_turn"] == 10.0
        assert c["turns_to_compaction"] == 1

    def test_the_slope_is_fitted_after_the_last_compaction_not_across_it(self, store):
        # Occupancy is a sawtooth, not a ramp. Six turns climbing 10%->60%, a
        # compaction back to 10%, then six more climbing 10%->60% at the same
        # real rate. A secant over the whole window sees 10% -> 60% across 11
        # steps and reports ~4.5%/turn; the live rate is 10%/turn.
        rows = [_row(slot="chat-1-1", credits=1.0, used=100_000 * (i + 1),
                     age_days=2 - i * 0.1) for i in range(6)]
        rows += [_row(slot="chat-1-1", credits=1.0, used=100_000 * (i + 1),
                      age_days=1 - i * 0.1) for i in range(6)]
        store(rows)
        c = usage_mod.cost_breakdown(7)["conversations"][0]
        assert c["growth_pct_per_turn"] == 10.0
        # 60% now, 30 points to the line, 10 per turn.
        assert c["turns_to_compaction"] == 3

    def test_a_conversation_freshly_past_a_compaction_withholds_the_projection(self, store):
        # Eight turns of history, but only two since the reset — the new
        # trajectory is not knowable yet, and projecting from two points is the
        # error this withholding exists to prevent.
        rows = [_row(slot="chat-1-1", credits=1.0, used=100_000 * (i + 1),
                     age_days=2 - i * 0.1) for i in range(6)]
        rows += [_row(slot="chat-1-1", credits=1.0, used=100_000 * (i + 1),
                      age_days=1 - i * 0.1) for i in range(2)]
        store(rows)
        c = usage_mod.cost_breakdown(7)["conversations"][0]
        assert c["turns"] == 8
        assert c["growth_pct_per_turn"] is None
        assert c["turns_to_compaction"] is None

    def test_sub_threshold_jitter_does_not_end_the_segment(self, store):
        # Occupancy drifts down by a fraction of a point between turns because
        # what counts toward context_used varies. Treating that as a compaction
        # would restart the segment constantly and withhold every projection.
        used = [100_000, 199_000, 300_000, 299_500, 400_000, 500_000, 600_000]
        rows = [_row(slot="chat-1-1", credits=1.0, used=u, age_days=1 - i * 0.1)
                for i, u in enumerate(used)]
        store(rows)
        c = usage_mod.cost_breakdown(7)["conversations"][0]
        assert c["growth_pct_per_turn"] is not None

    def test_every_session_is_reported_not_a_ranked_slice(self, store):
        # Every session is reported, not a ranked slice that hides sessions behind
        # a count the user cannot reach. The cap is a payload backstop far above
        # any real account.
        store([_row(slot=f"chat-{i}-1", credits=float(i)) for i in range(1, 15)])
        d = usage_mod.cost_breakdown(7)
        assert d["conversation_count"] == 14
        assert len(d["conversations"]) == 14

    def test_a_subagent_is_not_a_session_and_reaches_no_figure(self, store):
        # A subagent is a fragment of another session's turn, and its row carries
        # no field pointing back at the session that spawned it. It is dropped
        # where the row is READ, so it must be absent from the rows AND from
        # every aggregate — a filter applied at the grouping step instead would
        # leave its credits in the window total with no row to explain them.
        store(
            [_row(slot="chat-1-1", credits=10.0)]
            + [_row(slot=f"subagent:{i:08x}", credits=5.0) for i in range(4)]
        )
        d = usage_mod.cost_breakdown(7)
        assert [r["slot"] for r in d["conversations"]] == ["chat-1-1"]
        assert d["conversation_count"] == 1
        assert d["credits"] == 10.0, "subagent credits leaked into the window total"
        assert d["turns"] == 1
        assert "subagent" not in {r["name"] for r in d["by_channel"]}
        assert "subagent" not in {r["name"] for r in d["by_category"]}
        # The one place the word may appear is the `credits_subagents` key itself,
        # once beside the window total and once on each session row.
        keys = 1 + len(d["conversations"])
        dumped = json.dumps(d).lower()
        assert dumped.count('"credits_subagents"') == keys
        assert dumped.count("subagent") == keys

    def test_an_unrecognised_surface_stays_visible_instead_of_becoming_bg(self, store):
        # A known, non-empty row surface is deliberately not authoritative: old
        # rows have no trust marker and can carry the same kind of wrong value.
        # The whole point of deciding `bg` by DENYLIST is that a surface nobody
        # taught the classifier about shows up under its own category, where it
        # can be noticed and fixed. `telemetry_channel_of` answers `other` for a
        # key shape it does not recognise, so if `other` were in the background
        # set the new surface would be filed as background and buried — the exact
        # outcome the denylist is chosen to avoid. This pins the set's membership
        # rule: background BY NATURE, not merely unclassified.
        store([
            _row(slot="chat-1-1", credits=1.0),
            _row(slot="cron:default:nightly", credits=2.0),
            _row(
                slot="some-surface-nobody-taught-us-about",
                credits=3.0,
                surface="telegram",
            ),
        ])
        rows = {r["slot"]: r for r in usage_mod.cost_breakdown(7)["conversations"]}
        assert rows["cron:default:nightly"]["category"] == "bg"
        unclassified = rows["some-surface-nobody-taught-us-about"]["category"]
        assert unclassified != "bg", "an unrecognised surface was buried as background"
        assert unclassified == "other"
        # And it earns its own line in the breakdown rather than swelling bg.
        by_cat = {r["name"] for r in usage_mod.cost_breakdown(7)["by_category"]}
        assert "other" in by_cat

    def test_a_session_carries_its_category_and_channel(self, store):
        # `category` is what the panel groups by; `channel` is the unollapsed
        # label beneath it, so a `bg` row still says which kind of bg it was.
        store([
            _row(slot="chat-1-1", credits=1.0),
            _row(slot="cron:default:nightly", credits=2.0),
        ])
        rows = {r["slot"]: r for r in usage_mod.cost_breakdown(7)["conversations"]}
        assert rows["chat-1-1"]["category"] == "dashboard"
        assert rows["cron:default:nightly"]["category"] == "bg"
        assert rows["cron:default:nightly"]["channel"] == "cron"


class TestAppAttribution:
    """An app's own chat sessions: keyed ``<app>-<id>``, which matches no
    transport, so only the row's ``app`` stamp can group them by app."""

    def test_a_stamped_row_is_filed_under_its_app(self, store):
        store([_row(slot="radar-item-7", credits=2.0, app="radar")])
        d = usage_mod.cost_breakdown(7)
        assert d["conversations"][0]["category"] == "app:radar"
        assert {r["name"]: r["credits"] for r in d["by_category"]} == {"app:radar": 2.0}

    def test_an_unstamped_row_keeps_its_key_based_category(self, store):
        # An empty stamp is an unstamped row; a non-string one is not an app name.
        store([
            _row(slot="chat-1-1", credits=1.0),
            _row(slot="radar-item-7", credits=2.0, app=""),
            _row(slot="cron:default:nightly", credits=4.0, app=7),
        ])
        d = usage_mod.cost_breakdown(7)
        rows = {r["slot"]: r["category"] for r in d["conversations"]}
        assert rows == {
            "chat-1-1": "dashboard",
            "radar-item-7": "other",
            "cron:default:nightly": "bg",
        }
        assert {r["name"]: r["credits"] for r in d["by_category"]} == {
            "dashboard": 1.0, "other": 2.0, "bg": 4.0,
        }

    def test_an_apps_total_counts_sessions_past_the_table_cut(self, store, monkeypatch):
        # The table keeps only the priciest sessions; the app's total must still
        # be the sum of every one of its rows in the window, not of the listed ones.
        monkeypatch.setattr(usage_mod, "_COST_TOP_CONVOS", 1)
        store([
            _row(slot="chat-1-1", credits=50.0),
            _row(slot="radar-a", credits=1.0, app="radar"),
            _row(slot="radar-a", credits=0.5, app="radar"),
            _row(slot="radar-b", credits=2.0, app="radar"),
            _row(slot="radar-c", credits=3.0, app="radar", age_days=10.0),  # prior window
        ])
        d = usage_mod.cost_breakdown(7)
        assert [r["slot"] for r in d["conversations"]] == ["chat-1-1"]
        by = {r["name"]: r for r in d["by_category"]}
        assert by["app:radar"]["credits"] == 3.5
        assert by["app:radar"]["turns"] == 3
        # The prior window is grouped the same way, so the delta compares like with like.
        assert by["app:radar"]["delta_pct"] == round((3.5 - 3.0) / 3.0 * 100, 0)
        assert d["credits"] == 53.5

    def test_the_stamp_moves_the_origin_not_the_purpose(self, store):
        # Origin answers who owns the session, Purpose what a call was for: an
        # app's turn is a turn and its helper call a helper, and both splits
        # still sum to the card total.
        store([
            _row(slot="radar-a", credits=2.0, app="radar"),
            _row(slot="radar-a", credits=1.0, app="radar", surface="bg:chat_nav"),
            _row(slot="cron:default:nightly", credits=4.0),
        ])
        d = usage_mod.cost_breakdown(7)
        purpose = {r["name"]: r["credits"] for r in d["by_purpose"]}
        assert purpose == {"turn": 2.0, "helper": 1.0, "automation": 4.0}
        assert {r["name"]: r["credits"] for r in d["by_category"]} == {"app:radar": 3.0, "bg": 4.0}
        assert sum(purpose.values()) == d["credits"] == 7.0

    def test_the_context_tab_files_the_session_under_the_same_app(self, store, monkeypatch):
        store([_row(slot="radar-a", credits=1.0, used=100, app="radar")])
        monkeypatch.setattr(usage_mod, "_CONTEXT_CACHE", None)
        monkeypatch.setattr(usage_mod, "_CONTEXT_CACHE_KEY", None)
        sessions = usage_mod.context_occupancy(7)["sessions"]
        assert [s["category"] for s in sessions] == ["app:radar"]


class TestNonFiniteCredits:
    """A NaN or infinite provider value must never reach a JSON response.

    `json.dumps` writes those as the bare tokens `NaN` / `Infinity`, which are
    not valid JSON — but `json.loads` accepts them, so one bad row travels
    silently from the store into a response body no browser will parse, taking
    the whole panel down instead of losing one turn's numbers.
    """

    def test_a_non_finite_value_is_not_written_to_the_shard(self, tmp_path, monkeypatch):
        monkeypatch.setattr(usage_mod, "_token_usage_dir", lambda: tmp_path)
        now = datetime.now(timezone.utc)
        usage_mod._write_token_record(
            {"_type": "tokens", "credits": float("nan"), "cost": float("inf")}, now
        )
        raw = usage_mod._shard_path_for(now).read_text(encoding="utf-8")
        # The strict parser is the assertion: it rejects exactly the tokens the
        # default dumps would have emitted.
        assert "NaN" not in raw and "Infinity" not in raw
        row = json.loads(raw, parse_constant=lambda c: pytest.fail(f"bare {c} written"))
        assert row["credits"] == 0.0
        assert row["cost"] == 0.0

    def test_a_finite_record_is_written_unchanged(self, tmp_path, monkeypatch):
        monkeypatch.setattr(usage_mod, "_token_usage_dir", lambda: tmp_path)
        now = datetime.now(timezone.utc)
        usage_mod._write_token_record({"_type": "tokens", "credits": 12.5}, now)
        row = json.loads(usage_mod._shard_path_for(now).read_text(encoding="utf-8"))
        assert row["credits"] == 12.5

    def test_a_legacy_non_finite_row_is_skipped_rather_than_summed(self, store):
        # Shards written before the persist-side guard can already hold `NaN`.
        # Counting it as free would understate spend; propagating it would break
        # the response, so the row is dropped and the turn is not counted.
        store([_row(slot="chat-1-1", credits=5.0), _row(slot="chat-2-1", credits=float("nan"))])
        d = usage_mod.cost_breakdown(7)
        assert d["turns"] == 1
        assert d["credits"] == 5.0
        assert math.isfinite(d["credits"])

    def test_the_substitution_is_reported(self, tmp_path, monkeypatch, caplog):
        """Zeroing a provider's measurement books the turn as free.

        Silently, before this: the row is valid JSON and reads as a real turn
        that cost nothing, so nobody has a reason to look at the provider.
        """
        monkeypatch.setattr(usage_mod, "_token_usage_dir", lambda: tmp_path)
        with caplog.at_level(logging.WARNING, logger=usage_mod.__name__):
            usage_mod._write_token_record(
                {"_type": "tokens", "credits": float("nan")}, datetime.now(timezone.utc)
            )
        assert "credits" in caplog.text
        assert "non-finite" in caplog.text

    def test_every_affected_field_is_named(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr(usage_mod, "_token_usage_dir", lambda: tmp_path)
        with caplog.at_level(logging.WARNING, logger=usage_mod.__name__):
            usage_mod._write_token_record(
                {"_type": "tokens", "credits": float("nan"), "cost": float("inf")},
                datetime.now(timezone.utc),
            )
        assert "credits" in caplog.text and "cost" in caplog.text

    def test_a_clean_record_is_written_quietly(self, tmp_path, monkeypatch, caplog):
        # The warning has to mean something when it appears, so the ordinary
        # path must not emit one. Ordinary means attributed: a billed row with
        # no model is its own failure and is reported by the write site.
        monkeypatch.setattr(usage_mod, "_token_usage_dir", lambda: tmp_path)
        with caplog.at_level(logging.WARNING, logger=usage_mod.__name__):
            usage_mod._write_token_record(
                {"_type": "tokens", "model": "claude-opus-5", "credits": 12.5},
                datetime.now(timezone.utc),
            )
        assert [r for r in caplog.records if r.name == usage_mod.__name__] == []

    def test_a_serialization_failure_that_is_not_a_non_finite_float_still_raises(
        self, tmp_path, monkeypatch, caplog
    ):
        # `allow_nan=False` is not the only way json.dumps raises ValueError.
        # Sanitizing cannot fix the others, so they must surface rather than be
        # absorbed into a warning that names no field.
        monkeypatch.setattr(usage_mod, "_token_usage_dir", lambda: tmp_path)
        cyclic: dict = {"_type": "tokens"}
        cyclic["self"] = cyclic
        with caplog.at_level(logging.WARNING, logger=usage_mod.__name__):
            with pytest.raises(ValueError):
                usage_mod._write_token_record(cyclic, datetime.now(timezone.utc))
        assert [r for r in caplog.records if r.name == usage_mod.__name__] == []


class TestDegenerateInputs:
    def test_an_empty_store_yields_no_turns_rather_than_raising(self, store):
        store([])
        assert usage_mod.cost_breakdown(7)["turns"] == 0

    def test_a_period_with_no_predecessor_reports_no_delta(self, store):
        store([_row(slot="chat-1-1", credits=5.0)])
        assert usage_mod.cost_breakdown(7)["delta_pct"] is None

    def test_unparseable_rows_are_skipped(self, store, tmp_path, monkeypatch):
        d = tmp_path / "usage" / ("to" + "kens")
        d.mkdir(parents=True, exist_ok=True)
        shard = d / "s.jsonl"
        shard.write_text(
            "not json\n"
            + json.dumps({"_type": "other", "ts": "x"}) + "\n"
            + json.dumps(_row(slot="chat-1-1", credits=2.0)) + "\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(usage_mod, "_shards_in_window", lambda days, until=None: [shard])
        monkeypatch.setattr(usage_mod, "_COST_CACHE", None)
        monkeypatch.setattr(usage_mod, "_COST_CACHE_KEY", None)
        assert usage_mod.cost_breakdown(7)["credits"] == 2.0


def _dollar_row(*, slot, cost, model="claude-x", age_days=0.0):
    """A turn as a dollar-billed harness records it: `cost` set, `credits` zero."""
    row = _row(slot=slot, model=model, credits=0.0, age_days=age_days)
    row["cost"] = cost
    return row


class TestSpendUnit:
    def test_dollar_amounts_keep_four_decimals_in_every_figure(self, store):
        """One-decimal rounding turns sub-dime dollar spend into $0.0 everywhere."""
        store([
            _dollar_row(slot="chat-1-1700000000", cost=0.01234),
            {**_dollar_row(slot="chat-1-1700000000", cost=0.00456), "context_used": 250_000},
        ])
        out = usage_mod.cost_breakdown(7)
        assert out.get("unit") == "usd"
        assert (out.get("priciest") or {}).get("credits") == pytest.approx(0.0123)
        assert [r.get("credits") for r in out.get("by_category", [])] == [pytest.approx(0.0169)]
        bands = {b.get("label"): b.get("mean_credits") for b in out.get("context_bands", [])}
        assert bands.get("200k–400k") == pytest.approx(0.0046)

    def test_a_dollar_billed_window_is_summed_from_cost(self, store):
        """A dollar-billed harness leaves `credits` at zero on every turn, so a
        credits-only sum reported "no spend" for a window that cost real money.
        """
        store([
            _dollar_row(slot="chat-1-1700000000", cost=0.0425),
            _dollar_row(slot="chat-1-1700000000", cost=0.0175),
            _dollar_row(slot="chat-2-1700000000", cost=0.30, age_days=10),
        ])
        out = usage_mod.cost_breakdown(7)
        assert out.get("unit") == "usd"
        assert out.get("credits") == pytest.approx(0.06)
        assert out.get("prior_credits") == pytest.approx(0.30)
        assert out.get("per_turn") == pytest.approx(0.03)
        assert [r.get("credits") for r in out.get("by_model", [])] == [pytest.approx(0.06)]
        assert out.get("conversations", [{}])[0].get("credits") == pytest.approx(0.06)

    def test_any_credit_row_keeps_the_window_in_credits(self, store):
        store([
            _row(slot="chat-1-1700000000", credits=12.5),
            _dollar_row(slot="chat-2-1700000000", cost=0.5),
        ])
        out = usage_mod.cost_breakdown(7)
        assert out.get("unit") == "credits"
        assert out.get("credits") == 12.5

    def test_a_mixed_window_carries_the_dollar_view_beside_the_credits(self, store):
        """A crew running both harnesses spends in both units in one window."""
        store([
            _row(slot="chat-1-1700000000", model="kiro-m", credits=12.5),
            _dollar_row(slot="chat-2-1700000000", cost=0.5),
            _dollar_row(slot="chat-2-1700000000", cost=0.25),
        ])
        out = usage_mod.cost_breakdown(7)
        usd = out.get("usd") or {}
        assert usd.get("unit") == "usd"
        assert usd.get("credits") == pytest.approx(0.75)
        assert usd.get("turns") == 2
        assert usd.get("per_turn") == pytest.approx(0.375)
        assert [r.get("name") for r in usd.get("by_model", [])] == ["claude-x"]
        assert [c.get("slot") for c in usd.get("conversations", [])] == ["chat-2-1700000000"]
        assert "usd" not in usd
        # Each turn is counted on one card only.
        assert out.get("turns") == 1
        assert [r.get("name") for r in out.get("by_model", [])] == ["kiro-m"]

    def test_a_single_unit_window_carries_no_second_view(self, store):
        store([_row(slot="chat-1-1700000000", credits=3.0)])
        assert "usd" not in usage_mod.cost_breakdown(7)
        store([_dollar_row(slot="chat-2-1700000000", cost=0.5)])
        assert "usd" not in usage_mod.cost_breakdown(7)

    def test_a_window_with_no_spend_at_all_stays_in_credits(self, store):
        store([_row(slot="chat-1-1700000000", credits=0.0)])
        out = usage_mod.cost_breakdown(7)
        assert out.get("unit") == "credits"
        assert out.get("credits") == 0.0
        assert out.get("turns") == 1

    def test_credits_before_a_harness_switch_do_not_hold_the_window_at_zero(self, store):
        """The window before may predate a switch to a dollar-billed harness."""
        store([
            _row(slot="chat-1-1700000000", credits=40.0, age_days=10),
            _dollar_row(slot="chat-2-1700000000", cost=0.25),
        ])
        out = usage_mod.cost_breakdown(7)
        assert out.get("unit") == "usd"
        assert out.get("credits") == pytest.approx(0.25)
        assert out.get("prior_credits") == 0.0
        assert out.get("prior_turns") == 0

    def test_dollar_turns_before_a_harness_switch_are_not_counted_as_free_credit_turns(
        self, store
    ):
        """The reverse switch: free-looking turns would dilute the prior per-turn figure."""
        store([
            _dollar_row(slot="chat-1-1700000000", cost=0.40, age_days=10),
            _dollar_row(slot="chat-1-1700000000", cost=0.05, age_days=9),
            _row(slot="chat-3-1700000000", credits=4.0, age_days=8),
            _row(slot="chat-2-1700000000", credits=5.0),
        ])
        out = usage_mod.cost_breakdown(7)
        assert out.get("unit") == "credits"
        assert out.get("prior_turns") == 1
        assert out.get("prior_credits") == 4.0
        assert out.get("prior_per_turn") == 4.0

    def test_a_subagent_credit_row_does_not_decide_the_unit(self, store):
        """A subagent row is left out of every figure, so it cannot pick the unit."""
        store([
            _row(slot="subagent:abc", credits=5.0),
            _dollar_row(slot="chat-2-1700000000", cost=0.25),
        ])
        out = usage_mod.cost_breakdown(7)
        assert out.get("unit") == "usd"
        assert out.get("credits") == pytest.approx(0.25)


def test_one_claude_code_model_is_one_row_across_its_id_migration(store):
    """Rows written before and after a model-id migration name one model.

    The Daily History and the stacked chart canonicalise the stored id per
    provider; the Spend tab split the same model into two rows of half the cost.
    """
    from kiro_crew import model_registry

    canon = model_registry.canonicalize_for_provider("opus", "claude_code")
    assert canon != "opus"
    rows = []
    for mdl in ("opus", canon):
        row = _dollar_row(slot="chat-1-1700000000", cost=1.0, model=mdl)
        row["provider"] = "claude_code"
        rows.append(row)
    store(rows)
    out = usage_mod.cost_breakdown(7)
    assert [(r.get("name"), r.get("credits")) for r in out.get("by_model", [])] == [(canon, 2.0)]


class TestSpendByPurpose:
    """The Spend tab's Purpose split: people's turns, helper calls, automation."""

    def test_credits_split_into_turn_helper_automation(self, store):
        store([
            _row(slot="chat-1-1700000000", credits=10.0),
            _row(slot="chat-1-1700000000", credits=2.0, surface="bg:chat_nav"),
            _row(slot="_hb", credits=3.0, surface="heartbeat"),
            _row(slot="", credits=1.0),
        ])
        out = usage_mod.cost_breakdown(7)
        by = {r["name"]: r["credits"] for r in out["by_purpose"]}
        assert by == {"turn": 10.0, "helper": 2.0, "automation": 3.0, "unknown": 1.0}
        assert sum(by.values()) == out["credits"]

    def test_a_wrongly_stamped_historical_surface_cannot_move_a_row(self, store):
        """Only the ``bg:`` prefix is read from ``surface``; the session key
        decides everything else, as it does for the channel."""
        store([
            _row(slot="telegram_555", credits=4.0, surface="dashboard"),
            _row(slot="cron:default:nightly", credits=5.0, surface="dashboard"),
            _row(slot="chat-1-1700000000", credits=6.0, surface="cron"),
        ])
        by = {r["name"]: r["credits"] for r in usage_mod.cost_breakdown(7)["by_purpose"]}
        assert by == {"turn": 10.0, "automation": 5.0}

    def test_a_subagent_row_reaches_no_purpose(self, store):
        store([
            _row(slot="chat-1-1700000000", credits=10.0),
            _row(slot="subagent:0000abcd", credits=5.0, surface="bg:auto_title"),
        ])
        out = usage_mod.cost_breakdown(7)
        assert [r["name"] for r in out["by_purpose"]] == ["turn"]
        assert sum(r["credits"] for r in out["by_purpose"]) == out["credits"]

    def test_a_purpose_row_carries_the_period_delta(self, store):
        store([
            _row(slot="chat-1-1700000000", credits=2.0, surface="bg:chat_nav"),
            _row(slot="chat-1-1700000000", credits=8.0, surface="bg:chat_nav", age_days=9.0),
            _row(slot="chat-1-1700000000", credits=5.0),
        ])
        by = {r["name"]: r for r in usage_mod.cost_breakdown(7)["by_purpose"]}
        assert by["helper"]["delta_pct"] == -75.0
        assert by["turn"]["delta_pct"] is None

    def test_a_helper_row_is_split_by_kind(self, store):
        store([
            _row(slot="chat-1-1700000000", credits=1.0, surface="bg:chat_title"),
            _row(slot="telegram_555", credits=2.0, surface="bg:telegram_auto_title"),
            _row(slot="chat-1-1700000000", credits=4.0, surface="bg:session_summary"),
            _row(slot="_bg", credits=8.0, surface="bg:consolidation"),
            _row(slot="_bg", credits=16.0, surface="bg:skill_dedupe"),
            _row(slot="_bg", credits=32.0, surface="bg:skill_merge"),
            _row(slot="chat-1-1700000000", credits=64.0, surface="bg:folder_suggest"),
            _row(slot="chat-1-1700000000", credits=128.0),
        ])
        out = usage_mod.cost_breakdown(7)
        by = {r["name"]: r["credits"] for r in out["by_purpose"]}
        assert by == {
            "turn": 128.0,
            "helper": 64.0,
            "helper_memory": 56.0,
            "helper_summary": 4.0,
            "helper_title": 3.0,
        }
        assert sum(by.values()) == out["credits"]

    def test_a_row_written_before_the_task_names_stays_in_the_helper_remainder(self, store):
        """Rows from before titles and summaries were stamped carry the default
        ``bg:bg_oneliner``; they are not guessed into a kind."""
        store([
            _row(slot="chat-1-1700000000", credits=3.0, surface="bg:bg_oneliner"),
            _row(slot="chat-1-1700000000", credits=1.0, surface="bg:chat_title"),
        ])
        by = {r["name"]: r["credits"] for r in usage_mod.cost_breakdown(7)["by_purpose"]}
        assert by == {"helper": 3.0, "helper_title": 1.0}

    def test_a_bg_surface_is_a_helper_on_a_background_slot_too(self, store):
        """The prefix is read before the slot: a ``bg:`` row on the background slot
        is a helper kind, never ``automation``, and an unknown task is ``helper``."""
        store([
            _row(slot="_bg", credits=4.0, surface="bg:memory"),
            _row(slot="_bg", credits=2.0, surface="bg:consolidation"),
            _row(slot="_bg", credits=1.0, surface="heartbeat"),
        ])
        by = {r["name"]: r["credits"] for r in usage_mod.cost_breakdown(7)["by_purpose"]}
        assert by == {"helper": 4.0, "helper_memory": 2.0, "automation": 1.0}

    def test_a_task_name_outside_a_bg_surface_cannot_move_a_row(self, store):
        store([
            _row(slot="chat-1-1700000000", credits=5.0, surface="chat_title"),
            _row(slot="chat-1-1700000000", credits=6.0, surface="x:bg:session_summary"),
        ])
        by = {r["name"]: r["credits"] for r in usage_mod.cost_breakdown(7)["by_purpose"]}
        assert by == {"turn": 11.0}

    def test_a_subagent_row_with_a_helper_kind_reaches_no_purpose(self, store):
        store([
            _row(slot="chat-1-1700000000", credits=10.0),
            _row(slot="subagent:0000abcd", credits=5.0, surface="bg:chat_title"),
        ])
        out = usage_mod.cost_breakdown(7)
        assert [r["name"] for r in out["by_purpose"]] == ["turn"]
        assert sum(r["credits"] for r in out["by_purpose"]) == out["credits"]

    def test_a_helper_kind_carries_the_period_delta(self, store):
        store([
            _row(slot="chat-1-1700000000", credits=2.0, surface="bg:chat_title"),
            _row(slot="chat-1-1700000000", credits=8.0, surface="bg:chat_title", age_days=9.0),
        ])
        by = {r["name"]: r for r in usage_mod.cost_breakdown(7)["by_purpose"]}
        assert by["helper_title"]["delta_pct"] == -75.0

    def test_the_dollar_view_carries_by_purpose(self, store):
        store([
            _row(slot="chat-1-1700000000", credits=12.5),
            _dollar_row(slot="chat-2-1700000000", cost=0.5),
            {**_dollar_row(slot="_hb", cost=0.25), "surface": "heartbeat"},
        ])
        out = usage_mod.cost_breakdown(7)
        assert [r["name"] for r in out["by_purpose"]] == ["turn"]
        usd = {r["name"]: r["credits"] for r in out["usd"]["by_purpose"]}
        assert usd == {"turn": 0.5, "automation": 0.25}
