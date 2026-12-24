"""How soon a connected server hands back a runner once this person's work stops.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, "Compute groups".
"""

from __future__ import annotations

from kiro_crew.config.sections_connected_servers import MAX_IDLE_MINUTES, idle_minutes_of
from kiro_crew.connected_servers import idle

SID = "ps-0123456789ab"


def test_the_minutes_keep_only_server_ids_and_whole_minutes_in_range() -> None:
    raw = {
        SID: 15,
        "ps-ba9876543210": 0,
        "nope": 5,
        "ps-aaaaaaaaaaaa": True,
        "ps-bbbbbbbbbbbb": 10**6,
    }
    assert idle_minutes_of(raw) == {SID: 15}
    assert idle_minutes_of(["x"]) == {}


def test_a_server_uses_its_own_limit_until_the_person_asks_for_less() -> None:
    assert idle.minutes(SID) == 0
    assert idle.lease_fields(SID) == {}
    idle.set_minutes(SID, 15)
    assert idle.minutes(SID) == 15
    assert idle.lease_fields(SID) == {"idle_minutes": 15}
    idle.forget(SID)
    assert idle.minutes(SID) == 0
    try:
        idle.set_minutes(SID, MAX_IDLE_MINUTES + 1)
    except ValueError:
        pass
    else:
        raise AssertionError("an out-of-range value was kept")
