"""A channel turn is a person's own only when a person sent it and this is its first build.

``ChannelTurns`` hands ``build_message`` ``person_turn``: a FOREGROUND asker (a transport's
``person_origin``), minus a turn the gateway generated (``text_injected``) and minus the
build of a transient compaction replay (``replaying``). Only that flag leaves the agent
budget's waiting line out of the turn. That is the runtime fabric's: off, the build is
called as main calls it, with no ``person_turn``.
"""

from __future__ import annotations

import pytest
from channel_turn_fakes import (
    FakeSessions,
    RecordingCtxBuilder,
    ScriptedProvider,
    answer,
    complete,
)
from channel_turns_helpers import governance_fixture  # noqa: F401
from channel_turns_helpers import published_fixture  # noqa: F401
from channel_turns_helpers import spooled_fixture  # noqa: F401
from channel_turns_helpers import _answer, _asker, _turns

from kiro_crew.acp.types import STOP_REASON_COMPACTION_FAILED
from kiro_crew.messaging import turn_ceiling
from kiro_crew.start_priority import StartPriority


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_persons_message_is_a_person_turn_and_a_generated_one_is_not() -> None:
    person = RecordingCtxBuilder()
    _answer(_turns(FakeSessions(), ctx=person), asker=_asker())
    assert person.builds[-1]["person_turn"] is True

    generated = RecordingCtxBuilder()
    with turn_ceiling.generated_turn():  # the gateway wrote the text: text_injected
        _answer(_turns(FakeSessions(), ctx=generated), asker=_asker())
    assert generated.builds[-1]["person_turn"] is False

    background = RecordingCtxBuilder()
    _answer(
        _turns(FakeSessions(), ctx=background),
        asker=_asker(start_priority=StartPriority.BACKGROUND),
    )
    assert background.builds[-1]["person_turn"] is False


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_compaction_replay_keeps_the_waiting_line() -> None:
    first = ScriptedProvider([complete(STOP_REASON_COMPACTION_FAILED)], transient=True)
    second = ScriptedProvider(answer("the reply"))
    sessions = FakeSessions(first, second, is_new=[False, True])
    ctx = RecordingCtxBuilder(ledger=sessions.ledger)
    _answer(_turns(sessions, ctx=ctx), asker=_asker())
    assert [build["person_turn"] for build in ctx.builds] == [True, False]


def test_off_a_build_is_not_told_it_is_a_persons_turn(monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    person = RecordingCtxBuilder()
    _answer(_turns(FakeSessions(), ctx=person), asker=_asker())
    assert "person_turn" not in person.builds[-1]
