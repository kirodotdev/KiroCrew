"""``note_offer_is_current``: the note chip pick the gateway takes, held to one shared table.

The dashboard's chip, ``deriveFollowUpOptions(...).followUpNotes``, reads the same table.
Each case's label is derived from the gateway's own functions, so this test fails when the
committed fixture is stale. Read-only; ``update_note_offer_parity`` rewrites the fixture.
"""

from __future__ import annotations

import note_offer_parity as parity
import pytest

from kiro_crew.dashboard.chat_utils_injected_rows import TRANSIENT_RETRY_KIND
from kiro_crew.dashboard.slot_row_memo import note_offer_is_current

_DATA = parity.read_fixture()
_CASES = _DATA["cases"]


@pytest.mark.parametrize("case", _CASES, ids=[c["name"] for c in _CASES])
def test_the_committed_answer_is_the_gateways(case: dict) -> None:
    assert parity.derive(case) == case


def test_the_fixture_is_written_as_the_writer_writes_it() -> None:
    assert parity.FIXTURE.read_text(encoding="utf-8") == parity.render_fixture(_DATA)


def test_every_case_has_its_own_name() -> None:
    names = [c["name"] for c in _CASES]
    assert len(names) == len(set(names))


def test_a_hidden_chip_names_a_label_the_gateway_takes() -> None:
    hidden = [c for c in _CASES if c.get("chipHidden")]
    assert hidden
    assert all(c["label"] for c in hidden)


_REPLY = {"role": "assistant", "content": "Body.\n<!-- option-action:note=Wait -->"}


def test_an_auto_retry_notice_of_the_kind_the_gateway_writes_keeps_the_offer() -> None:
    notice = {"role": "error", "content": "Retrying.", "meta": {"kind": TRANSIENT_RETRY_KIND}}
    assert note_offer_is_current([_REPLY, notice], "Wait")


def test_an_entry_that_is_not_a_row_is_skipped() -> None:
    assert note_offer_is_current([_REPLY, None, "x"], "Wait")
