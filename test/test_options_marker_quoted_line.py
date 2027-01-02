"""An ``[OPTIONS:]`` line in a block quote or list item, with reply text after it, is a quote.

Slack and the dashboard read such a line as the reply's choices and cut it from the
quote, while the trailer parser the other channels use left it as text. The cases in
``fixtures/options_marker_quote_cases.json`` also hold the web parser
(``website/src/test/optionMarkerQuotedLine.test.ts``).
"""

from __future__ import annotations

import json
import pathlib
from typing import Any

import pytest

from kiro_crew.cli_chat_headless import _parse_options as headless_options
from kiro_crew.constants import OPTIONS_RE_LINE
from kiro_crew.dashboard.state_parts.slot_transcript import _parse_options as dashboard_options
from kiro_crew.messaging.renderer import split_options_trailer
from kiro_crew.slack.format import extract_options

_CASES_FILE = pathlib.Path(__file__).parent / "fixtures" / "options_marker_quote_cases.json"
CASES: list[dict[str, Any]] = json.loads(_CASES_FILE.read_text(encoding="utf-8"))["cases"]
QUOTES = [c for c in CASES if c["kept"] is not None]


def _name(case: dict[str, Any]) -> str:
    return str(case["name"])


@pytest.mark.parametrize("case", CASES, ids=_name)
def test_the_line_readers_offer_the_choices_the_case_names(case: dict[str, Any]) -> None:
    assert dashboard_options(case["reply"]) == case["options"]
    assert headless_options(case["reply"]) == case["options"]
    assert extract_options(case["reply"])[1] == case["options"]


@pytest.mark.parametrize("case", QUOTES, ids=_name)
def test_a_quoted_marker_stays_in_the_text_on_every_reader(case: dict[str, Any]) -> None:
    assert OPTIONS_RE_LINE.sub("", case["reply"]) == case["reply"]
    assert case["kept"] in extract_options(case["reply"])[0]
    assert split_options_trailer(case["reply"])[1] == []
