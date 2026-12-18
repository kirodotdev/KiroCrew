"""The note-offer parity fixture's derived half, from the gateway's own functions.

Each case holds the slot's rows. ``label`` is the one note label ``note_offer_is_current``
accepts (empty when it accepts none), and ``wire`` is the rows as ``_prepare_messages``
serves them to a client. The dashboard's suite runs ``deriveFollowUpOptions`` on ``wire``
and must offer ``label``. The read-only test and the writer script both use this module.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from kiro_crew.dashboard.chat_utils import _prepare_messages
from kiro_crew.dashboard.slot_row_memo import (
    _offered_note_labels,
    _strip_inline_thinking,
    note_offer_is_current,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "note_offer_parity.json"


def read_fixture() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def render_fixture(data: dict[str, Any]) -> str:
    """One case per line, so a changed answer is a one-line diff."""
    comment = json.dumps(data["$comment"], ensure_ascii=True, indent=1).replace("\n", "\n ")
    cases = ",\n".join("  " + json.dumps(case, ensure_ascii=True) for case in data["cases"])
    return '{\n "$comment": ' + comment + ',\n "cases": [\n' + cases + "\n ]\n}\n"


def _candidates(rows: list[Any]) -> list[str]:
    """Every note label any row's text offers, the only labels the gateway can accept."""
    seen: list[str] = []
    for row in rows:
        text = row.get("content") if isinstance(row, dict) else None
        if not isinstance(text, str):
            continue
        for found in (
            _offered_note_labels(text),
            _offered_note_labels(_strip_inline_thinking(text)),
        ):
            seen.extend(label for label in found if label not in seen)
    return seen


def accepted_label(rows: list[Any]) -> str:
    accepted = [label for label in _candidates(rows) if note_offer_is_current(rows, label)]
    if len(accepted) > 1:
        raise AssertionError(f"the gateway accepts more than one label: {accepted}")
    return accepted[0] if accepted else ""


def derive(case: dict[str, Any]) -> dict[str, Any]:
    """*case* with its ``label`` and ``wire`` recomputed from its ``rows``.

    ``wire`` is written only when it differs from ``rows``.
    """
    rows = case["rows"]
    out = {key: value for key, value in case.items() if key not in ("label", "wire")}
    out["label"] = accepted_label(rows)
    wire = _prepare_messages(json.loads(json.dumps(rows)), False, live_child="")
    if wire != rows:
        out["wire"] = wire
    return out


def derive_fixture(data: dict[str, Any]) -> dict[str, Any]:
    return {**data, "cases": [derive(case) for case in data["cases"]]}
