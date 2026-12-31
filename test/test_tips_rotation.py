"""Card-tip rotation (``dashboard.tips_rotation``): a 20% holdout, a two-showing cap, an arm point.

The route tests drive the REAL ``api_tips_next`` over a hand-built cache; the arm
comes from the real hash of an install id. Only the config, the install id and the
metric sink are stubbed.
"""

from __future__ import annotations

import asyncio
import json
import random
import types
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew import beacon, tips_rotation
from kiro_crew.metrics import feature_usage as fu
from kiro_crew.tips import TipsCache, TipsState, api_tips_next


def _tip(tip_id: str) -> dict[str, str]:
    return {
        "id": tip_id,
        "feature": tip_id,
        "title": tip_id,
        "body": "b",
        "why": "",
        "doc": "",
        "doc_link": "",
        "cta_prompt": "",
    }


def _install_id(arm: str) -> str:
    """An install id the real hash puts in *arm*."""
    for n in range(10_000):
        candidate = f"{n:032x}"
        if tips_rotation.arm_for_install(candidate) == arm:
            return candidate
    raise AssertionError(arm)


def _cfg(*, rotation: bool = True) -> Any:
    d = types.SimpleNamespace(
        tips_enabled=True,
        tips_contextual=False,
        tips_generated=True,
        tips_rotation=rotation,
        tips_cadence_hours=0.0,
        tips_snooze_hours=48.0,
        tips_recency_decay=0.6,
        tips_explore_ratio=1.0,
        milestones_enabled=True,
    )
    return types.SimpleNamespace(dashboard=d)


@pytest.fixture(autouse=True)
def _env(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))

    async def _noop(*a: object, **k: object) -> None:
        return None

    _floor_monkeypatch.setattr("kiro_crew.tips.maybe_refresh", _noop)


async def _serve(cache: TipsCache, cfg: Any, times: int, seed: int | None = None) -> list[str]:
    out: list[str] = []
    rng = random.Random(seed)
    for _ in range(times):
        req = make_mocked_request("GET", "/api/tips/next")
        req.app["state"] = types.SimpleNamespace(_tips_cache=cache)
        with patch("kiro_crew.tips.KiroCrewConfig") as mock_cfg:
            mock_cfg.load.return_value = cfg
            if seed is not None:
                with patch("kiro_crew.tips.random.Random", lambda: rng):
                    resp = await api_tips_next(req)
            else:
                resp = await api_tips_next(req)
        tip = json.loads(resp.text or "{}").get("tip")
        out.append(tip["id"] if tip else "")
        cache.state.offered = None
    return out


def _cache(ids: list[str], shown: dict[str, int] | None = None) -> TipsCache:
    cache = TipsCache()
    cache.curated = [_tip(i) for i in ids]
    cache.state = TipsState(shown=dict(shown or {}))
    return cache


# -- the arm -------------------------------------------------------------------


def test_the_arm_is_a_stable_twenty_percent_of_install_ids() -> None:
    ids = [f"{n:032x}" for n in range(20_000)]
    arms = [tips_rotation.arm_for_install(i) for i in ids]
    assert arms == [tips_rotation.arm_for_install(i) for i in ids]
    share = arms.count("holdout") / len(arms)
    assert 0.19 < share < 0.21
    assert set(arms) == {"holdout", "treatment"}


def test_no_arm_without_the_setting_or_an_install_id() -> None:
    assert tips_rotation.tips_arm(False, _install_id("treatment")) == "other"
    assert tips_rotation.tips_arm(True, "") == "other"
    assert tips_rotation.tips_arm(True, _install_id("holdout")) == "holdout"


# -- selection -------------------------------------------------------------------


def test_a_tip_shown_twice_waits_while_another_is_eligible() -> None:
    tips = [_tip("a"), _tip("b")]
    assert [t["id"] for t in tips_rotation.under_cap(tips, {"a": 2})] == ["b"]
    assert [t["id"] for t in tips_rotation.under_cap(tips, {"a": 1})] == ["a", "b"]
    # Every tip at the cap: nothing is held back.
    assert tips_rotation.under_cap(tips, {"a": 2, "b": 5}) == tips


def test_unseen_tips_come_first_best_first_showing_rate_first() -> None:
    rng = random.Random(1)
    scores = tips_rotation._load_rank()
    best, worst = max(scores, key=lambda t: scores[t]), min(scores, key=lambda t: scores[t])
    assert scores[best] > tips_rotation.UNLISTED_SCORE > scores[worst]
    tips = [_tip(worst), _tip("not-ranked"), _tip(best)]
    assert tips_rotation.pick_unseen_first(tips, {}, rng)["id"] == best  # type: ignore[index]
    # A tip shown once ranks behind every unseen tip, however high it ranks.
    assert tips_rotation.pick_unseen_first(tips, {best: 1}, rng)["id"] == "not-ranked"  # type: ignore[index]
    assert tips_rotation.pick_unseen_first([], {}, rng) is None


def test_every_ranked_tip_ships_in_the_curated_list() -> None:
    from kiro_crew.tips import _load_curated_tips

    shipped = {t["id"] for t in _load_curated_tips()}
    assert set(tips_rotation._load_rank()) <= shipped


@pytest.mark.asyncio
async def test_treatment_shows_each_tip_twice_before_repeating(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.beacon.install_id", lambda create=True: _install_id("treatment"))
    cache = _cache(["t1", "t2", "t3"])
    served = await _serve(cache, _cfg(), 6)
    assert sorted(served) == ["t1", "t1", "t2", "t2", "t3", "t3"]
    # The first three picks are three different tips: unseen tips come first.
    assert len(set(served[:3])) == 3


@pytest.mark.asyncio
async def test_treatment_skips_a_tip_already_shown_twice(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.beacon.install_id", lambda create=True: _install_id("treatment"))
    cache = _cache(["t1", "t2", "t3"], shown={"t1": 7, "t2": 2})
    assert await _serve(cache, _cfg(), 1) == ["t3"]


@pytest.mark.asyncio
async def test_a_machine_that_has_seen_every_tip_twice_still_gets_a_tip(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.beacon.install_id", lambda create=True: _install_id("treatment"))
    cache = _cache(["t1", "t2"], shown={"t1": 2, "t2": 3})
    assert (await _serve(cache, _cfg(), 1))[0] in {"t1", "t2"}


@pytest.mark.asyncio
async def test_holdout_keeps_the_random_pick(monkeypatch) -> None:
    # t1 is at the cap and t2 is unseen: the rotation serves t2, so the seeded random
    # pick of t1 twice shows the cap is not applied.
    cache = _cache(["t1", "t2"], shown={"t1": 9})
    monkeypatch.setattr("kiro_crew.beacon.install_id", lambda create=True: _install_id("treatment"))
    assert await _serve(cache, _cfg(), 2, seed=7) == ["t2", "t2"]
    monkeypatch.setattr("kiro_crew.beacon.install_id", lambda create=True: _install_id("holdout"))
    assert await _serve(_cache(["t1", "t2"], shown={"t1": 9}), _cfg(), 2, seed=7) == ["t1", "t1"]


@pytest.mark.asyncio
async def test_the_setting_off_is_todays_pick_and_unlabelled(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.beacon.install_id", lambda create=True: _install_id("treatment"))
    cache = _cache(["t1", "t2"], shown={"t1": 9})
    assert await _serve(cache, _cfg(rotation=False), 2, seed=7) == ["t1", "t1"]


@pytest.mark.asyncio
async def test_no_install_id_is_todays_pick(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.beacon.install_id", lambda create=True: "")
    cache = _cache(["t1", "t2"], shown={"t1": 9})
    assert await _serve(cache, _cfg(), 2, seed=7) == ["t1", "t1"]


def test_a_tip_never_picked_comes_before_a_hand_written_one_picked_once() -> None:
    """A model-written tip with a new id has count 0, so it sorts ahead of a hand-written
    tip picked once; hand-written tips only win among tips picked equally often."""
    rng = random.Random(5)
    tips = [_tip("hand-written"), _tip("new-model-id")]
    counts = {"hand-written": 1}
    curated = {"hand-written"}
    assert tips_rotation.pick_unseen_first(tips, counts, rng, curated)["id"] == "new-model-id"  # type: ignore[index]
    # Picked equally often, the hand-written tip comes first.
    counts = {"hand-written": 1, "new-model-id": 1}
    assert tips_rotation.pick_unseen_first(tips, counts, rng, curated)["id"] == "hand-written"  # type: ignore[index]


def test_the_feedback_counter_keeps_the_holdout_pick() -> None:
    with patch("kiro_crew.metrics.feature_usage._emit") as emit:
        fu.record_tip_feedback("ack", "curated", "split-view", frozenset(), "holdout")
    assert emit.call_args.args[1]["pick"] == "holdout"


@pytest.mark.asyncio
async def test_a_capped_tip_is_not_brought_back_by_a_contextual_match(monkeypatch) -> None:
    from kiro_crew.tips_context import Signals

    monkeypatch.setattr("kiro_crew.beacon.install_id", lambda create=True: _install_id("treatment"))
    cache = _cache(["role-models"], shown={"role-models": 2})
    cache.context_rules = {"role-models": ("rate_limited",)}
    cache.state.tips = [_tip("gen-1")]
    cfg = _cfg()
    cfg.dashboard.tips_contextual = True
    req = make_mocked_request("GET", "/api/tips/next")
    req.app["state"] = types.SimpleNamespace(_tips_cache=cache)
    with (
        patch("kiro_crew.tips.KiroCrewConfig") as mock_cfg,
        patch("kiro_crew.tips_context.read_signals", return_value=Signals(rate_limited=True)),
    ):
        mock_cfg.load.return_value = cfg
        resp = await api_tips_next(req)
    assert json.loads(resp.text)["tip"]["id"] == "gen-1"


@pytest.mark.asyncio
async def test_the_cap_does_not_undo_the_explore_holdback(monkeypatch) -> None:
    from kiro_crew.tips_context import Signals

    monkeypatch.setattr("kiro_crew.beacon.install_id", lambda create=True: _install_id("treatment"))
    # auto-skills is the only tip under the cap, and its Explore row is open.
    cache = _cache(["auto-skills", "other-1"], shown={"other-1": 2})
    cache.context_rules = {"auto-skills": ("not_used:skill_custom",)}
    cfg = _cfg()
    cfg.dashboard.tips_contextual = True
    req = make_mocked_request("GET", "/api/tips/next")
    req.app["state"] = types.SimpleNamespace(_tips_cache=cache)
    with (
        patch("kiro_crew.tips.KiroCrewConfig") as mock_cfg,
        patch(
            "kiro_crew.tips_context.read_signals",
            return_value=Signals(open_rows=frozenset({"skill_custom"})),
        ),
    ):
        mock_cfg.load.return_value = cfg
        resp = await api_tips_next(req)
    assert json.loads(resp.text)["tip"]["id"] == "other-1"


@pytest.mark.asyncio
async def test_an_opt_out_saved_while_the_arm_is_read_wins(monkeypatch) -> None:
    cache = _cache(["t1", "t2"])

    def opt_out_lands_first(rotation_on: bool) -> str:
        cache.state.opted_out = True
        return tips_rotation.ARM_TREATMENT

    monkeypatch.setattr(tips_rotation, "current_arm", opt_out_lands_first)
    req = make_mocked_request("GET", "/api/tips/next")
    req.app["state"] = types.SimpleNamespace(_tips_cache=cache)
    with patch("kiro_crew.tips.KiroCrewConfig") as mock_cfg:
        mock_cfg.load.return_value = _cfg()
        resp = await api_tips_next(req)
    assert resp.status == 204
    assert cache.state.offered is None
    assert cache.state.shown == {}


@pytest.mark.asyncio
async def test_a_replaced_offer_is_picked_again_with_the_arm(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.beacon.install_id", lambda create=True: _install_id("treatment"))
    cache = _cache(["t1", "t2", "t3"], shown={"t1": 2, "t3": 0})
    cache.state.snoozed = {"t2": 10**12}
    for _ in range(8):
        # A saved offer that is ineligible (snoozed, say) is replaced by a rotated
        # pick: the unseen t3, never the twice-picked t1.
        cache.state.offered = _tip("t2")
        assert await _serve(cache, _cfg(), 1) == ["t3"]
        cache.state.shown["t3"] = 0


@pytest.mark.asyncio
async def test_a_holdout_reaction_to_any_card_source_is_labelled(monkeypatch, points) -> None:
    from aiohttp import streams

    from kiro_crew.tips import api_tips_feedback

    monkeypatch.setattr("kiro_crew.beacon.install_id", lambda create=True: _install_id("holdout"))
    cache = _cache(["split-view"])
    # A model-written tip whose offer `shown` already cleared reads as source `other`.
    payload = streams.StreamReader(
        Mock(_reading_paused=False), 2**16, loop=asyncio.get_event_loop()
    )
    payload.feed_data(json.dumps({"id": "gen-gone", "action": "ack"}).encode())
    payload.feed_eof()
    req = make_mocked_request("POST", "/api/tips/feedback", payload=payload)
    req.app["state"] = types.SimpleNamespace(_tips_cache=cache)
    assert (await api_tips_feedback(req)).status == 200
    [(name, attrs)] = [p for p in points if p[0] == fu.TIPS_FEEDBACK]
    assert (attrs["source"], attrs["pick"]) == ("other", "holdout")


def test_pick_counts_are_kept_per_pool() -> None:
    from kiro_crew.tips import _pick_counts, _reconcile_pool

    st = TipsState(shown={"cron-tip": 2})
    tips = [_tip("cron-tip")]
    assert _pick_counts(st, tips) == {"cron-tip": 2}
    assert _reconcile_pool(st, "some-edition") is True
    # The edition pool's tip of the same name starts at zero; the public count is kept.
    assert _pick_counts(st, tips) == {"cron-tip": 0}
    assert st.shown == {"cron-tip": 2}
    assert _reconcile_pool(st, "public") is True
    assert _pick_counts(st, tips) == {"cron-tip": 2}


def test_hand_written_tips_come_before_unranked_ones_picked_as_often() -> None:
    rng = random.Random(3)
    scores = tips_rotation._load_rank()
    worst = min(scores, key=lambda t: scores[t])
    tips = [_tip("gen-1"), _tip(worst)]
    assert tips_rotation.pick_unseen_first(tips, {}, rng, {worst})["id"] == worst  # type: ignore[index]


@pytest.mark.asyncio
async def test_a_holdout_reaction_is_labelled_from_the_install_not_from_memory(
    monkeypatch, points
) -> None:
    from aiohttp import streams

    from kiro_crew.tips import api_tips_feedback

    monkeypatch.setattr("kiro_crew.beacon.install_id", lambda create=True: _install_id("holdout"))
    # A fresh cache: nothing remembers how the tip was picked (a gateway restart).
    cache = _cache(["split-view"])
    payload = streams.StreamReader(
        Mock(_reading_paused=False), 2**16, loop=asyncio.get_event_loop()
    )
    payload.feed_data(json.dumps({"id": "split-view", "action": "ack"}).encode())
    payload.feed_eof()
    req = make_mocked_request("POST", "/api/tips/feedback", payload=payload)
    req.app["state"] = types.SimpleNamespace(_tips_cache=cache)
    resp = await api_tips_feedback(req)
    assert resp.status == 200
    [(name, attrs)] = [p for p in points if p[0] == fu.TIPS_FEEDBACK]
    assert attrs["pick"] == "holdout"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("arm", "rotation", "pick", "counted_arm"),
    [
        ("treatment", True, "other", "treatment"),
        ("holdout", True, "holdout", "holdout"),
        # The setting off, or no install id, is its own cohort, not the treatment's.
        ("treatment", False, "other", "other"),
    ],
)
async def test_a_reaction_carries_the_arm_it_is_counted_under(
    monkeypatch, points, arm, rotation, pick, counted_arm
) -> None:
    from aiohttp import streams

    from kiro_crew.tips import api_tips_feedback

    monkeypatch.setattr("kiro_crew.beacon.install_id", lambda create=True: _install_id(arm))
    payload = streams.StreamReader(
        Mock(_reading_paused=False), 2**16, loop=asyncio.get_event_loop()
    )
    payload.feed_data(json.dumps({"id": "split-view", "action": "ack"}).encode())
    payload.feed_eof()
    req = make_mocked_request("POST", "/api/tips/feedback", payload=payload)
    req.app["state"] = types.SimpleNamespace(_tips_cache=_cache(["split-view"]))
    with patch("kiro_crew.config.loader.KiroCrewConfig.load", return_value=_cfg(rotation=rotation)):
        assert (await api_tips_feedback(req)).status == 200
    [(name, attrs)] = [p for p in points if p[0] == fu.TIPS_FEEDBACK]
    assert (attrs["pick"], attrs["arm"]) == (pick, counted_arm)


@pytest.mark.asyncio
async def test_a_holdout_reaction_keeps_a_contextual_pick(monkeypatch, points) -> None:
    from aiohttp import streams

    from kiro_crew.tips import api_tips_feedback

    monkeypatch.setattr("kiro_crew.beacon.install_id", lambda create=True: _install_id("holdout"))
    cache = _cache(["split-view"])
    cache.pick_by_tip["split-view"] = "context"
    payload = streams.StreamReader(
        Mock(_reading_paused=False), 2**16, loop=asyncio.get_event_loop()
    )
    payload.feed_data(json.dumps({"id": "split-view", "action": "ack"}).encode())
    payload.feed_eof()
    req = make_mocked_request("POST", "/api/tips/feedback", payload=payload)
    req.app["state"] = types.SimpleNamespace(_tips_cache=cache)
    assert (await api_tips_feedback(req)).status == 200
    [(name, attrs)] = [p for p in points if p[0] == fu.TIPS_FEEDBACK]
    assert (attrs["pick"], attrs["arm"]) == ("context", "holdout")


# -- the daily arm point ----------------------------------------------------------


@pytest.fixture
def points(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    seen: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(fu, "_emit", lambda name, attrs: seen.append((name, dict(attrs))))
    return seen


class _Rec:
    enabled = True


@pytest.fixture
def day(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    today = ["2026-12-19"]
    monkeypatch.setattr(beacon, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(beacon, "_today", lambda: today[0])
    monkeypatch.setattr(fu, "refresh_public_app_ids", lambda: {})
    monkeypatch.setattr("kiro_crew.apps.manager.list_apps", lambda: [])
    monkeypatch.setattr("kiro_crew.apps.backend.list_app_processes", lambda: [])
    return today


def test_the_arm_point_rides_the_app_presence_pass(day, monkeypatch) -> None:
    from kiro_crew.metrics import app_present

    monkeypatch.setattr(beacon, "install_id", lambda create=True: _install_id("holdout"))
    points: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(fu, "_emit", lambda name, attrs: points.append((name, dict(attrs))))
    with (
        patch("kiro_crew.metrics.provider.get_recorder", return_value=_Rec()),
        patch("kiro_crew.config.loader.KiroCrewConfig.load", return_value=_cfg()),
    ):
        app_present.record_today()
        app_present.record_today()  # the stamp holds for the rest of the day
        day[0] = "2026-12-20"
        app_present.record_today()
    assert points == [("kirocrew.tips.arm", {"arm": "holdout"})] * 2


def test_an_export_carrying_only_the_arm_point_confirms_the_pass() -> None:
    from kiro_crew.metrics import app_present

    point = types.SimpleNamespace(time_unix_nano=10)
    metric = types.SimpleNamespace(
        name=fu.TIPS_ARM, data=types.SimpleNamespace(data_points=[point])
    )
    data = types.SimpleNamespace(
        resource_metrics=[
            types.SimpleNamespace(scope_metrics=[types.SimpleNamespace(metrics=[metric])])
        ]
    )
    arm = frozenset({fu.TIPS_ARM})
    assert app_present._carried_families(data, 5, arm) == arm
    assert app_present._carried_families(data, 11, arm) == frozenset()
    # Only the families asked for are reported.
    assert app_present._carried_families(data, 5, frozenset({fu.APP_PRESENT})) == frozenset()


def test_the_arm_point_reports_whether_it_was_emitted(monkeypatch) -> None:
    from kiro_crew.metrics import tips_arm

    monkeypatch.setattr(beacon, "install_id", lambda create=True: _install_id("holdout"))
    with (
        patch("kiro_crew.config.loader.KiroCrewConfig.load", return_value=_cfg()),
        patch("kiro_crew.metrics.feature_usage.record_tips_arm") as emit,
    ):
        assert tips_arm.record() is True
    emit.assert_called_once_with("holdout")
    # An unreadable config never breaks the pass, and the pass is told no point went out.
    with patch("kiro_crew.config.loader.KiroCrewConfig.load", side_effect=OSError("unreadable")):
        assert tips_arm.record() is False


def test_the_arm_values_are_closed() -> None:
    assert fu.TIP_ARM_VALUES == (
        "treatment",
        "holdout",
        "other",
    )  # flake-ok: the exported arm values
    assert fu.TIP_PICK_VALUES == (  # flake-ok: the exported pick values
        "context",
        "rotation",
        "holdout",
        "other",
    )
    with patch("kiro_crew.metrics.feature_usage._emit") as emit:
        fu.record_tips_arm("somebody-else")
    assert emit.call_args.args[1] == {"arm": "other"}
