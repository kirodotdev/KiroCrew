# SPDX-License-Identifier: Apache-2.0
"""The ``user_times`` rule says what the stamps a conductor reads really carry.

Every conducting agent carries one shared rule (``_LEDGER_CONDUCTOR_RULES
["user_times"]``) naming the sources whose stamps it converts and how each is
written. A conductor follows it: a source the rule calls UTC is converted as UTC.
So each source the rule calls UTC has to stamp UTC through the route the conductor
reads it with, on a host whose own zone is not UTC.

The ledger's stamping code (``work_ledger_records._now_iso`` and the wake-time check
in ``work_ledger_rules``) runs as shipped; only the ``datetime`` the ledger's modules
read is replaced, through the ``work_ledger`` facade, by one frozen at a fixed moment
on a UTC-8 host. That
reads the same on any machine and on Windows, where ``time.tzset`` does not exist.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import pytest
from test_conductor_user_time_zone import _conductor_prompt
from test_work_ledger_tools import (  # noqa: F401 - the autouse fixtures apply here too
    CONDUCTOR_A,
    WORKER_A,
    _brief,
    _clean_slots,
    _isolated_home,
    _open_route,
    _read,
    _read_with,
    _record,
    _report,
    two_by_two,
)

from kiro_crew import agent, work_ledger

#: A host clock set to US Pacific standard time.
_HOST_ZONE = timezone(timedelta(hours=-8))
#: The one moment every stamp in these tests is written at.
_MOMENT = datetime(2026, 12, 12, 2, 35, 20, tzinfo=timezone.utc)

_CARRIERS = (
    "kirocrew-conductor",
    "kirocrew-team-lead",
    "kirocrew-mate-conductor",
    "kirocrew-pipeline-conductor",
    "kirocrew-security-conductor",
    "conducting-worker",
)


class _HostLocal(datetime):
    """A naive host-local moment whose ``astimezone()`` resolves to :data:`_HOST_ZONE`."""

    def astimezone(self, tz=None):  # noqa: D102 - datetime's own contract
        return datetime.astimezone(self.replace(tzinfo=_HOST_ZONE), tz or _HOST_ZONE)


class _HostClock(datetime):
    """``datetime`` as the store reads it: :data:`_MOMENT` on a UTC-8 host."""

    @classmethod
    def now(cls, tz=None):  # noqa: D102 - datetime's own contract
        if tz is not None:
            return _MOMENT.astimezone(tz)
        local = _MOMENT.astimezone(_HOST_ZONE).replace(tzinfo=None)
        return _HostLocal(*local.timetuple()[:6])


def _rule() -> str:
    return " ".join(agent._LEDGER_CONDUCTOR_RULES["user_times"].split())


def _utc_sentence() -> str:
    """The sentence of ``user_times`` that names the sources stamped in UTC."""
    return next((s for s in re.split(r"(?<=\.)\s+", _rule()) if "in UTC" in s), "")


_ISO = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})")
_STAMPS = ("created_at", "last_report_at", "decided_at")


#: A wake time two hours after :data:`_MOMENT`, written in the host's own zone.
_WAKE = _MOMENT + timedelta(hours=2)


async def _board_on_a_utc_minus_8_host(monkeypatch) -> str:
    # Through the facade, so every ledger owner that binds ``datetime`` reads this clock.
    monkeypatch.setattr(work_ledger, "datetime", _HostClock)
    ids = await two_by_two()
    status, body = await _report(WORKER_A, {"status": "question", "summary": "which way?"})
    assert status == 200, body
    status, body = await _record(
        CONDUCTOR_A, {"action": "decide", "item_id": ids["item_a"], "decision": "left"}
    )
    assert status == 200, body
    wake_at = _WAKE.astimezone(_HOST_ZONE).isoformat()
    status, body = await _report(
        WORKER_A, {"status": "progress", "summary": "waiting on CI", "wake_at": wake_at}
    )
    assert status == 200, body
    return ids["item_a"]


@pytest.mark.asyncio
@pytest.mark.parametrize("compact", [False, True], ids=["full", "compact"])
async def test_the_rule_does_not_call_the_ledgers_host_offset_stamps_utc(monkeypatch, compact):
    """``work_ledger_read`` returns the host's own clock and offset, full or compact."""
    item_id = await _board_on_a_utc_minus_8_host(monkeypatch)
    if compact:
        status, board = await _read_with(CONDUCTOR_A, "compact=true")
    else:
        status, board = await _read(CONDUCTOR_A)
    assert status == 200, board
    (item,) = [row for row in board["items"] if row["item_id"] == item_id]
    stamps = {name: item[name] for name in _STAMPS if name in item}
    assert stamps, item
    for value in stamps.values():
        stamp = datetime.fromisoformat(value)
        assert stamp.utcoffset() == timedelta(hours=-8), stamps
        assert stamp == _MOMENT, stamps
    if not compact:
        wake = datetime.fromisoformat(item["wake_at"])
        assert (wake.utcoffset(), wake) == (timedelta(0), _WAKE), item["wake_at"]

    said = _utc_sentence()
    assert said, _rule()
    assert "work ledger" not in said, (
        f"user_times calls the work ledger's stamps UTC ({said!r}), but work_ledger_read "
        f"returns {stamps} on a UTC-8 host"
    )
    assert "work ledger" in _rule() and "offset" in _rule(), _rule()
    assert "wake times carry `+00:00`" in _rule(), _rule()


@pytest.mark.asyncio
async def test_the_rule_names_no_stamp_work_brief_does_not_carry(monkeypatch):
    """``work_brief`` returns no time, so the rule sends no conductor to convert one."""
    await _board_on_a_utc_minus_8_host(monkeypatch)
    status, brief = await _brief(WORKER_A)
    assert status == 200, brief
    assert _ISO.findall(json.dumps(brief)) == [], brief
    assert "work_brief" not in _rule(), _rule()


def test_a_z_stamp_is_still_read_as_utc_and_tied_to_the_current_date_zone():
    """GitHub's ``Z`` stamps stay UTC; every time is converted to the ``[CURRENT DATE]`` zone."""
    said = _utc_sentence()
    assert "GitHub" in said and "`01:16Z`" in said, said
    text = _rule()
    assert "`Z` is UTC" in text, text
    assert "[CURRENT DATE]" in text, text


@pytest.mark.parametrize("name", _CARRIERS)
def test_every_carrier_gets_the_one_shared_copy(name: str) -> None:
    assert _rule() in " ".join(_conductor_prompt(name).split()), name
