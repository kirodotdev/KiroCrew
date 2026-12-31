"""Contextual tips (``dashboard.tips_contextual``): the tip is picked from closed local signals.

The route tests drive the REAL ``api_tips_next``, ``api_tips_exploratory`` and
``api_tips_feedback`` over a hand-built cache. The signal tests read a real
``milestones.json`` from a temp data home. Only the setting, the signal reader at
the route, and the metric sink are stubbed.
"""

from __future__ import annotations

import json
import random
import time
import types
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew import feature_days
from kiro_crew import milestones as m
from kiro_crew import tips_context
from kiro_crew.tips import (
    TipsCache,
    TipsState,
    api_tips_exploratory,
    api_tips_feedback,
    api_tips_next,
)
from kiro_crew.tips_context import Signals

_REAL_RANDOM = random.Random


def _seeded_picks(seed: int = 1234):  # type: ignore[no-untyped-def]
    """One seeded generator shared by every pick in the block, so a run is the same each time."""
    rng = _REAL_RANDOM(seed)
    return patch("kiro_crew.tips.random.Random", lambda: rng)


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


_RULES: dict[str, tuple[str, ...]] = {
    "zero-token-cron": ("first_use:schedule_create",),
    "role-models": ("rate_limited",),
    "reusable-skill": ("not_used:skill_custom",),
    "schedule-repeated-work": ("not_used:schedule_create",),
    "e03-steer-or-queue": ("turn_draft",),
}
_PLAIN = ["split-view", "command-palette", "focus-mode"]
_IDS = [*_RULES, *_PLAIN]


def _cache(**kw: Any) -> TipsCache:
    cache = TipsCache()
    cache.curated = [_tip(i) for i in _IDS if i != "e03-steer-or-queue"]
    cache.exploratory = [
        {"id": "e03-steer-or-queue", "body": "b", "requires": [], "source": "https://x"},
        {"id": "e07-side-chat", "body": "b", "requires": [], "source": "https://x"},
    ]
    cache.context_rules = dict(_RULES)
    cache.state = TipsState()
    for key, value in kw.items():
        setattr(cache, key, value)
    return cache


def _cfg(*, contextual: bool, enabled: bool = True, explore: float = 1.0) -> Any:
    d = types.SimpleNamespace(
        tips_enabled=enabled,
        tips_contextual=contextual,
        tips_generated=True,
        tips_rotation=False,
        tips_cadence_hours=0.0,
        tips_snooze_hours=48.0,
        tips_recency_decay=0.6,
        tips_explore_ratio=explore,
        milestones_enabled=True,
    )
    return types.SimpleNamespace(dashboard=d)


@pytest.fixture(autouse=True)
def _env(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch = _floor_monkeypatch
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))

    async def _noop(*a: object, **k: object) -> None:
        return None

    monkeypatch.setattr("kiro_crew.tips.maybe_refresh", _noop)


@pytest.fixture
def points(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    seen: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        "kiro_crew.metrics.feature_usage._emit",
        lambda name, attrs: seen.append((name, dict(attrs))),
    )
    return seen


async def _next(
    cache: TipsCache, cfg: Any, signals: Signals | None = None, query: str = ""
) -> dict[str, Any] | None:
    """One ``GET /api/tips/next`` and the tip it served (None for a 204 or an empty answer)."""
    state = types.SimpleNamespace(_tips_cache=cache)
    req = make_mocked_request("GET", "/api/tips/next" + query)
    req.app["state"] = state
    with (
        patch("kiro_crew.tips.KiroCrewConfig") as mock_cfg,
        patch("kiro_crew.tips_context.read_signals", return_value=signals) as read,
    ):
        mock_cfg.load.return_value = cfg
        resp = await api_tips_next(req)
    _next.read = read  # type: ignore[attr-defined]
    if resp.status == 204:
        return None
    return json.loads(resp.text or "{}").get("tip")


def _forget_offer(cache: TipsCache) -> None:
    cache.state.offered = None


async def _served(cache: TipsCache, cfg: Any, signals: Signals | None, draws: int) -> list[str]:
    out: list[str] = []
    for _ in range(draws):
        tip = await _next(cache, cfg, signals)
        out.append(tip["id"] if tip else "")
        _forget_offer(cache)
    return out


# -- the three cases the issue names ------------------------------------------


@pytest.mark.asyncio
async def test_a_context_that_matches_a_tip_serves_that_tip(points) -> None:
    cache = _cache()
    served = await _served(
        cache, _cfg(contextual=True), Signals(first_use=frozenset({"schedule_create"})), 25
    )
    # The explore ratio is 1.0, so a random pick would vary; the match wins every time.
    assert served == ["zero-token-cron"] * 25
    assert cache.pick_by_tip["zero-token-cron"] == "context"
    assert (
        "kirocrew.tips.context_pick",
        {"placement": "card", "signal": "first_use", "result": "matched"},
    ) in points


@pytest.mark.asyncio
async def test_a_context_that_matches_none_falls_back_to_todays_pick(points) -> None:
    cfg_on, cfg_off = _cfg(contextual=True, explore=0.5), _cfg(contextual=False, explore=0.5)
    empty = Signals()
    on, off = [], []
    for seed in range(30):
        for cfg, out in ((cfg_on, on), (cfg_off, off)):
            cache = _cache()
            with patch("kiro_crew.tips.random.Random", lambda seed=seed: _REAL_RANDOM(seed)):
                tip = await _next(cache, cfg, empty)
            out.append(tip["id"])
    assert on == off
    assert len(set(on)) > 1  # the seeds really did spread the pick
    cache = _cache()
    await _next(cache, cfg_on, empty)
    assert list(cache.pick_by_tip.values()) == ["rotation"]
    assert points[-1] == (
        "kirocrew.tips.context_pick",
        {"placement": "card", "signal": "none", "result": "no_match"},
    )


@pytest.mark.asyncio
async def test_tips_off_or_opted_out_reads_no_signals(points) -> None:
    cache = _cache()
    assert await _next(cache, _cfg(contextual=True, enabled=False), Signals()) is None
    _next.read.assert_not_called()  # type: ignore[attr-defined]
    cache.state.opted_out = True
    assert await _next(cache, _cfg(contextual=True), Signals()) is None
    _next.read.assert_not_called()  # type: ignore[attr-defined]
    assert points == []


@pytest.mark.asyncio
async def test_setting_off_reads_no_signals_and_records_nothing(points) -> None:
    cache = _cache()
    with _seeded_picks():
        served = await _served(
            cache, _cfg(contextual=False), Signals(first_use=frozenset({"schedule_create"})), 30
        )
    _next.read.assert_not_called()  # type: ignore[attr-defined]
    assert len(set(served)) > 1  # a random pick, not the trigger every time
    assert cache.pick_by_tip == {}
    assert points == []


# -- how the match is made ----------------------------------------------------


@pytest.mark.asyncio
async def test_a_dismissed_or_snoozed_matched_tip_is_never_served() -> None:
    cache = _cache()
    cache.state.dismissed = ["zero-token-cron"]
    cache.state.snoozed = {"role-models": time.time()}
    served = await _served(
        cache,
        _cfg(contextual=True),
        Signals(first_use=frozenset({"schedule_create"}), rate_limited=True),
        20,
    )
    assert "zero-token-cron" not in served and "role-models" not in served


@pytest.mark.asyncio
async def test_a_rate_limit_outranks_a_never_used_feature() -> None:
    cache = _cache()
    sig = Signals(not_used=frozenset({"skill_custom"}), rate_limited=True)
    assert await _served(cache, _cfg(contextual=True), sig, 10) == ["role-models"] * 10


@pytest.mark.asyncio
async def test_a_tip_for_a_feature_with_an_open_explore_row_is_held_back() -> None:
    cache = _cache()
    sig = Signals(
        not_used=frozenset({"schedule_create", "skill_custom"}),
        open_rows=frozenset({"schedule_create"}),
    )
    served = await _served(cache, _cfg(contextual=True), sig, 40)
    assert "schedule-repeated-work" not in served  # held, even by the random blend
    assert served.count("reusable-skill") == 40  # the next match wins


@pytest.mark.asyncio
async def test_the_hold_applies_on_the_no_match_path_too() -> None:
    # Only the held tip could match; with its row open it is out, so nothing
    # matches and the random blend runs on the pool without it.
    cache = _cache()
    cache.context_rules = {"schedule-repeated-work": ("not_used:schedule_create",)}
    cache.curated = [_tip("schedule-repeated-work"), *(_tip(i) for i in _PLAIN)]
    sig = Signals(not_used=frozenset({"schedule_create"}), open_rows=frozenset({"schedule_create"}))
    for ratio in (1.0, 0.0):  # uniform explore pick, then the weighted pick
        with _seeded_picks():
            served = await _served(cache, _cfg(contextual=True, explore=ratio), sig, 40)
        assert "schedule-repeated-work" not in served
        assert set(served) <= set(_PLAIN)
    assert cache.pick_by_tip and set(cache.pick_by_tip.values()) == {"rotation"}


@pytest.mark.asyncio
async def test_holding_back_never_removes_the_last_tip() -> None:
    cache = _cache()
    cache.curated = [_tip("schedule-repeated-work")]
    sig = Signals(not_used=frozenset({"schedule_create"}), open_rows=frozenset({"schedule_create"}))
    assert await _served(cache, _cfg(contextual=True), sig, 3) == ["schedule-repeated-work"] * 3


@pytest.mark.asyncio
async def test_unreadable_signals_mean_todays_pick() -> None:
    cache = _cache()
    with _seeded_picks():
        served = await _served(cache, _cfg(contextual=True), None, 30)
    assert len(set(served)) > 1
    assert cache.pick_by_tip == {}


@pytest.mark.asyncio
async def test_a_reserved_tip_is_not_a_new_pick(points) -> None:
    cache = _cache()
    cfg = _cfg(contextual=True)
    sig = Signals(first_use=frozenset({"schedule_create"}))
    first = await _next(cache, cfg, sig)
    again = await _next(cache, cfg, sig)
    assert first["id"] == again["id"]
    assert len([p for p in points if p[0] == "kirocrew.tips.context_pick"]) == 1


@pytest.mark.asyncio
async def test_a_model_written_tip_is_never_matched() -> None:
    cache = _cache()
    cache.curated = []
    cache.state.tips = [_tip("zero-token-cron")]
    sig = Signals(first_use=frozenset({"schedule_create"}))
    cfg = _cfg(contextual=True)
    # Served by the usual pick; not recorded as a contextual match.
    assert await _next(cache, cfg, sig) is not None
    assert cache.pick_by_tip["zero-token-cron"] == "rotation"


# -- feedback and attribution -------------------------------------------------


async def _feedback(cache: TipsCache, body: dict[str, Any], *, contextual: bool = True) -> Any:
    class _Req:
        app = {"state": types.SimpleNamespace(_tips_cache=cache)}

        async def json(self) -> dict[str, Any]:
            return body

    with patch("kiro_crew.tips.KiroCrewConfig") as mock_cfg:
        mock_cfg.load.return_value = _cfg(contextual=contextual)
        return await api_tips_feedback(_Req())  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_feedback_names_how_a_card_tip_was_chosen(points) -> None:
    cache = _cache()
    cache.pick_by_tip["zero-token-cron"] = "context"
    await _feedback(cache, {"id": "zero-token-cron", "action": "shown"})
    await _feedback(cache, {"id": "split-view", "action": "shown"})
    picks = {a["feature"]: a["pick"] for n, a in points if n == "kirocrew.tips.feedback"}
    assert picks == {"zero-token-cron": "context", "split-view": "other"}


@pytest.mark.asyncio
@pytest.mark.parametrize("picked_with_the_setting_on", [True, False])
async def test_a_tip_is_credited_to_its_explore_row_the_same_way_on_or_off(
    picked_with_the_setting_on: bool,
) -> None:
    cache = _cache()
    for tip in cache.curated:
        if tip["id"] == "zero-token-cron":
            tip["doc"] = "cron-and-scheduling.md"
    if picked_with_the_setting_on:
        cache.pick_by_tip["zero-token-cron"] = "context"
    with patch("kiro_crew.milestones.record_recommended") as recommended:
        await _feedback(cache, {"id": "zero-token-cron", "action": "ack"})
    # One path, keyed by the tip's doc, whatever the setting.
    recommended.assert_called_once_with("tip", "cron-and-scheduling.md")


@pytest.mark.asyncio
async def test_the_thinking_row_names_its_own_pick_and_counts_it(points) -> None:
    cache = _cache()
    await _feedback(cache, {"id": "e03-steer-or-queue", "action": "shown", "pick": "context"})
    await _feedback(cache, {"id": "e07-side-chat", "action": "shown", "pick": "rotation"})
    await _feedback(cache, {"id": "e07-side-chat", "action": "shown", "pick": "<script>"})
    await _feedback(cache, {"id": "e07-side-chat", "action": "dismiss", "pick": "context"})
    fb = [a["pick"] for n, a in points if n == "kirocrew.tips.feedback"]
    assert fb == ["context", "rotation", "other", "context"]
    ctx = [a for n, a in points if n == "kirocrew.tips.context_pick"]
    assert ctx == [
        {"placement": "thinking", "signal": "turn_draft", "result": "matched"},
        {"placement": "thinking", "signal": "none", "result": "no_match"},
    ]


@pytest.mark.asyncio
async def test_a_pick_sent_with_the_setting_off_reads_other(points) -> None:
    cache = _cache()
    await _feedback(
        cache, {"id": "e03-steer-or-queue", "action": "shown", "pick": "context"}, contextual=False
    )
    await _feedback(
        cache, {"id": "e07-side-chat", "action": "shown", "pick": "rotation"}, contextual=False
    )
    assert [a["pick"] for n, a in points if n == "kirocrew.tips.feedback"] == ["other", "other"]
    assert not [p for p in points if p[0] == "kirocrew.tips.context_pick"]


@pytest.mark.asyncio
async def test_a_pick_sent_for_a_card_tip_is_ignored(points) -> None:
    cache = _cache()
    await _feedback(cache, {"id": "split-view", "action": "shown", "pick": "context"})
    assert [a["pick"] for n, a in points if n == "kirocrew.tips.feedback"] == ["other"]
    assert not [p for p in points if p[0] == "kirocrew.tips.context_pick"]


# -- the Thinking row's list ---------------------------------------------------


async def _exploratory_answer(cache: TipsCache, cfg: Any) -> dict[str, Any]:
    req = make_mocked_request("GET", "/api/tips/exploratory")
    req.app["state"] = types.SimpleNamespace(_tips_cache=cache)
    with patch("kiro_crew.tips.KiroCrewConfig") as mock_cfg:
        mock_cfg.load.return_value = cfg
        resp = await api_tips_exploratory(req)
    return json.loads(resp.text)


@pytest.mark.asyncio
async def test_the_exploratory_list_marks_the_typing_tip_only_with_the_setting_on() -> None:
    answer = await _exploratory_answer(_cache(), _cfg(contextual=True))
    assert answer["contextual"] is True
    on = answer["tips"]
    assert {t["id"]: t.get("when") for t in on} == {
        "e03-steer-or-queue": ["turn_draft"],
        "e07-side-chat": None,
    }
    off = await _exploratory_answer(_cache(), _cfg(contextual=False))
    assert "contextual" not in off and all("when" not in t for t in off["tips"])


@pytest.mark.asyncio
async def test_the_contextual_flag_outlives_the_dismissed_typing_tip() -> None:
    cache = _cache()
    cache.state.dismissed = ["e03-steer-or-queue"]
    answer = await _exploratory_answer(cache, _cfg(contextual=True))
    assert answer["contextual"] is True
    assert all("when" not in t for t in answer["tips"])


# -- the map and the signals ---------------------------------------------------


def test_the_shipped_map_names_real_tips_and_closed_tokens() -> None:
    from kiro_crew.tips import _load_curated_tips
    from kiro_crew.tips_exploratory import exploratory_tip_ids

    ids = {t["id"] for t in _load_curated_tips()} | exploratory_tip_ids()
    shipped = tips_context._load_map()
    assert shipped
    assert tips_context.load_rules(ids) == shipped  # nothing dropped: every id is a shipped tip


def test_the_loader_drops_an_unknown_tip_and_an_unknown_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    f = tmp_path / "map.json"
    f.write_text(
        json.dumps(
            {
                "tips": {
                    "ok": {"when": ["rate_limited", "not_used:skill_custom"]},
                    "ghost": {"when": ["rate_limited"]},
                    "bad-token": {"when": ["first_use:not_a_feature"]},
                    "free-text": {"when": ["keyword:schedule"]},
                    "empty": {"when": []},
                }
            }
        )
    )
    monkeypatch.setattr(tips_context, "_FILE", f)
    tips_context._load_map.cache_clear()
    try:
        rules = tips_context.load_rules(["ok", "bad-token", "free-text", "empty"])
    finally:
        tips_context._load_map.cache_clear()
    assert rules == {"ok": ("rate_limited", "not_used:skill_custom")}
    assert "ghost" in caplog.text and "bad-token" in caplog.text


def _write_state(home: Path, **fields: Any) -> None:
    (home / "milestones.json").write_text(json.dumps(fields), encoding="utf-8")


def test_signals_read_a_first_use_inside_the_window_and_the_row_states(tmp_path: Path) -> None:
    _write_state(
        tmp_path,
        reached={
            "scheduled-task": {"at": time.time() - 3600, "source": "event"},
            "widgets": {"at": time.time() - 3 * 24 * 3600, "source": "event"},
            "parallel-chats": {"at": time.time() - 60, "source": "manual"},
        },
        skipped=["pr-watch"],
    )
    sig = tips_context.read_signals(True)
    assert sig is not None
    assert sig.first_use == {"schedule_create"}  # widgets is older than 24 h, manual is not a use
    # The four rows the map uses are done or skipped; the Mate and Crew Mode rows are still open.
    assert sig.open_rows == {"bot_chat", "crew_mode"}
    hidden = tips_context.read_signals(False)
    assert hidden is not None and hidden.open_rows == frozenset()


def test_an_untouched_home_has_every_explore_row_open(tmp_path: Path) -> None:
    sig = tips_context.read_signals(True)
    assert sig is not None
    assert sig.open_rows >= {"schedule_create", "parallel_chats", "artifact_create", "monitor_loop"}
    assert sig.first_use == frozenset()


def test_never_used_is_unknown_while_usage_data_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_state(
        tmp_path,
        tracking_since="2026-01-01",
        feature_days={"chat": {"first": "2026-01-01", "dates": ["2026-01-01"]}},
    )
    monkeypatch.setattr(feature_days, "_consent", lambda: False)
    off = tips_context.read_signals(True)
    assert off is not None and off.not_used == frozenset()
    monkeypatch.setattr(feature_days, "_consent", lambda: True)
    on = tips_context.read_signals(True)
    assert on is not None
    assert "skill_custom" in on.not_used and "chat" not in on.not_used


def test_never_used_is_unknown_until_counting_has_begun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(feature_days, "_consent", lambda: True)
    sig = tips_context.read_signals(True)
    assert sig is not None and sig.not_used == frozenset()


def test_a_done_explore_row_is_a_used_feature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_state(
        tmp_path,
        tracking_since="2026-01-01",
        reached={"scheduled-task": {"at": 1.0, "source": "manual"}},
    )
    monkeypatch.setattr(feature_days, "_consent", lambda: True)
    sig = tips_context.read_signals(True)
    assert sig is not None and "schedule_create" not in sig.not_used


def test_the_rate_limit_flag_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []
    monkeypatch.setattr(
        tips_context,
        "user_rate_limit_pauses_background",
        lambda sessions: seen.append(sessions) or True,
    )
    sig = tips_context.read_signals(True, "the-sessions")
    assert sig is not None and sig.rate_limited
    assert seen == ["the-sessions"]  # the limit is Kiro's: the harness is asked through sessions


def test_unreadable_state_gives_no_signals(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: object, **k: object) -> None:
        raise OSError("disk")

    monkeypatch.setattr(m, "load", boom)
    assert tips_context.read_signals(True) is None


# -- the real path: real config file, real cache, real milestones.json ------------


async def _real_next(home: Path, state: Any) -> str | None:
    req = make_mocked_request("GET", "/api/tips/next")
    req.app["state"] = state
    resp = await api_tips_next(req)
    tip = json.loads(resp.text).get("tip") if resp.status == 200 else None
    return tip["id"] if tip else None


@pytest.mark.asyncio
@pytest.mark.parametrize("contextual", [True, False])
async def test_real_config_cache_and_state_file_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, contextual: bool
) -> None:
    from kiro_crew.config.loader import KiroCrewConfig

    # The shipped pool as a user has it; only the cadence is opened so a tip is due now.
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "dashboard": {
                    "tips_contextual": contextual,
                    "tips_cadence_hours": 0,
                    "tips_explore_ratio": 1,
                }
            }
        ),
        encoding="utf-8",
    )
    assert KiroCrewConfig.load().dashboard.tips_contextual is contextual
    # The user scheduled their first task ten minutes ago.
    _write_state(tmp_path, reached={"scheduled-task": {"at": time.time() - 600, "source": "event"}})
    state = types.SimpleNamespace()
    served = []
    with _seeded_picks():
        for _ in range(15):
            served.append(await _real_next(tmp_path, state))
            state._tips_cache.state.offered = None
    if contextual:
        assert served == ["zero-token-cron"] * 15
    else:
        assert len(set(served)) > 1  # today's random pick


# -- the Explore hold needs a browser that shows Explore -----------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "milestones_enabled", "expected"),
    [
        ("?explore=1", True, True),
        ("", True, False),
        ("?explore=1", False, False),
        ("?explore=0", True, False),
    ],
)
async def test_the_explore_hold_applies_only_when_the_browser_shows_explore(
    query: str, milestones_enabled: bool, expected: bool
) -> None:
    cfg = _cfg(contextual=True)
    cfg.dashboard.milestones_enabled = milestones_enabled
    await _next(_cache(), cfg, Signals(), query)
    _next.read.assert_called_once()  # type: ignore[attr-defined]
    assert _next.read.call_args.args[0] is expected  # type: ignore[attr-defined]
