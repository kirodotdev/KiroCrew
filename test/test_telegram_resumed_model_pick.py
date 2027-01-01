"""A /model pick on a resumed Telegram conversation says when it could not apply.

A resumed conversation stores no route preference (``store_route_preference`` False) and
its next start passes no model, so a pick that cannot switch the live session changes
nothing. The native-route outcomes of the same function are pinned in
``test_telegram_dispatcher.py`` (``test_each_switch_outcome_is_exact`` and
``test_a_resumed_switch_never_stores_the_route_preference``); this module holds the
resumed wording for the branches where no switch happens (nothing live, a reply
still running, a provider without ``set_model``, a retiring session).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from telegram_helpers import _drop_live_config_snapshot  # noqa: F401
from telegram_helpers import FakeProvider, _dispatcher, _dm, _press

from kiro_crew.messaging.link import ChannelLink

_NOT_CHANGED = (
    "⚠️ Couldn't switch this conversation to model-a — the resumed session was not changed."
)
_BUSY = (
    "⚠️ Couldn't switch this conversation to model-a while a reply is still running — "
    "the resumed session was not changed."
)


@pytest.mark.parametrize("case", ["not-live", "busy", "no-set-model", "retiring"])
def test_a_resumed_pick_that_cannot_apply_says_the_session_was_not_changed(case: str) -> None:
    expected = _BUSY if case == "busy" else _NOT_CHANGED
    d, _cli, sess = _dispatcher({7})
    route = ("direct", "7")
    if case == "not-live":
        sess._has = False
    elif case == "busy":
        sess._busy = True
    elif case == "no-set-model":
        sess._gp.client = SimpleNamespace()
    else:
        sess.retiring = True
    assert (
        asyncio.run(d._apply_model(route, "model-a", "dashboard:x", store_route_preference=False))
        == expected
    )
    assert route not in d._model_pref


@pytest.mark.parametrize("releasing", [False, True], ids=["linked", "releasing"])
def test_a_press_never_switches_a_chat_whose_link_is_being_released(releasing: bool) -> None:
    """The deleted chat still owns the conversation until its release is saved."""
    d, cli, sess = _dispatcher({7})
    sess._gp = FakeProvider(models=[{"modelId": "model-a", "name": "Model A"}])
    sess.set_mirror_link(
        "dashboard:old", ChannelLink("telegram", channel_id="7"), accepts_inbound=True
    )
    asyncio.run(d.handle_message(_dm("/model")))
    if releasing:
        sess.inbound_mirror_owners = lambda _link: {"dashboard:old": True}

    asyncio.run(d.on_callback(_press("m:1")))

    assert sess._gp.set_models == ([] if releasing else ["model-a"])
    assert ("no longer controls" in cli.edits[-1][1]) is releasing
