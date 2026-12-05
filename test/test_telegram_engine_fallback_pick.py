"""A Telegram route's model pick outlasts the engine's refusal fallback (bug row 593).

The pick is what `/model` shows and what a cold start re-applies. kiro-cli's
fallback answers the refused turn only, so a turn whose session the engine moved
onto its fallback leaves the pick where the person put it.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from telegram_helpers import _drop_live_config_snapshot  # noqa: F401
from telegram_helpers import _dispatcher, _dm

from kiro_crew.acp.engine_fallback import (
    TRACKER_ATTR,
    EngineFallbackTracker,
    ModelFallbackNotice,
)


def test_an_engine_promotion_leaves_the_route_pick_alone() -> None:
    d, _cli, sess = _dispatcher({7})
    tracker = EngineFallbackTracker()
    tracker.apply(
        SimpleNamespace(_model="model-a", _resolved_model_id="model-a"),
        [ModelFallbackNotice("model-a", "model-b", "refused", promoted=True)],
    )
    real_get = sess.get_or_create

    async def _get(key: str, **kwargs: Any) -> Any:
        provider, is_new, resumed = await real_get(key, **kwargs)
        setattr(provider, TRACKER_ATTR, tracker)  # the turn's session, as the engine left it
        return provider, is_new, resumed

    sess.get_or_create = _get
    d._model_pref[("direct", "7")] = "model-a"
    asyncio.run(d.handle_message(_dm("hello")))
    assert d._model_pref[("direct", "7")] == "model-a"
