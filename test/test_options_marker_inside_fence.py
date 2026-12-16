"""An ``[OPTIONS:]`` line inside a closed code fence is a sample, not the reply's options.

A Bot that shows the footer syntax in a code block had that line read as choices by
every line reader: pills the Bot never offered, the chat in the Waiting lane, a
headless run waiting for a person, and the line cut out of the code block. Doubt
keeps today's reading. The cases in ``fixtures/options_marker_fence_cases.json`` also
hold the web parser (``website/src/test/optionMarkerInsideFence.test.ts``).
"""

from __future__ import annotations

import json
import pathlib
from typing import Any

import pytest

from kiro_crew.cli_chat_headless import _parse_options as headless_options
from kiro_crew.cli_chat_headless import asks_now
from kiro_crew.constants import OPTIONS_RE_LINE
from kiro_crew.dashboard.member_waiting import _option_items
from kiro_crew.dashboard.slot_row_memo import summarize_rows
from kiro_crew.dashboard.state import _parse_options as dashboard_options
from kiro_crew.dashboard.state_parts.slot_transcript import _strip_options
from kiro_crew.messaging.renderer import split_options_trailer

_CASES_FILE = pathlib.Path(__file__).parent / "fixtures" / "options_marker_fence_cases.json"
CASES: list[dict[str, Any]] = json.loads(_CASES_FILE.read_text(encoding="utf-8"))["cases"]
SAMPLES = [c for c in CASES if c["kept"] is not None]


def _name(case: dict[str, Any]) -> str:
    return str(case["name"])


@pytest.mark.parametrize("case", CASES, ids=_name)
def test_the_line_readers_offer_the_choices_the_case_names(case: dict[str, Any]) -> None:
    assert dashboard_options(case["reply"]) == case["options"]
    assert headless_options(case["reply"]) == case["options"]


@pytest.mark.parametrize("case", SAMPLES, ids=_name)
def test_a_fenced_sample_stays_in_the_code_block(case: dict[str, Any]) -> None:
    shown = OPTIONS_RE_LINE.sub("", case["reply"])
    assert case["kept"] in shown
    if not case["options"]:
        assert shown == case["reply"]


@pytest.mark.parametrize("case", CASES, ids=_name)
def test_only_a_real_footer_makes_the_chat_wait(case: dict[str, Any]) -> None:
    waits = bool(case["options"])
    rows = [
        {"role": "user", "content": "How does the footer look?", "ts": "2026-12-13T10:00:00Z"},
        {"role": "assistant", "content": case["reply"], "ts": "2026-12-13T10:00:05Z"},
    ]
    # The sidebar's ``has_options`` feeds the Waiting lane and the Needs-you list.
    summary = summarize_rows(
        rows,
        transient_roles=frozenset(),
        redact=lambda text: text,
        parse_options=dashboard_options,
        strip_options=_strip_options,
        is_system_notice=lambda role, meta: False,
        last_message_preview=lambda text: text,
        retry_kind="retry",
    )
    assert summary.has_options is waits
    # The member page's "Waiting on you" list.
    assert bool(_option_items(rows)) is waits
    # A headless run's waiting event for its idle root chat.
    assert bool(asks_now({}, set(), [], case["reply"], True)) is waits


def test_the_real_footer_after_a_fenced_sample_still_reaches_a_channel() -> None:
    (case,) = [c for c in CASES if c["name"] == "real footer after a fenced sample"]
    assert split_options_trailer(case["reply"])[1] == ["Merge it", "Wait for CI"]
