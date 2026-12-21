"""A calendar's event ids survive every credential pass an app's backend runs.

Outlook and Exchange name an event by a long base64 id (``AAkALgAAAAAA...AAA=``,
``AAMkAG...AAA=``), and an iCalendar feed exported from them carries it as the
event's ``UID``. The credential pass once read such an id as a key and wrote
``[REDACTED: credential]=`` in its place, so a calendar app that keyed its events
on the id stored the same placeholder for every one of them: distinct meetings
merged into one row, and a meeting folder was made under the placeholder's name.
Nothing showed an error.

These ids are identifiers, not secrets. Each pass an app can run over them keeps
them byte for byte, in the shapes such an app writes (the bare id, the feed's
``UID`` line, a JSON cache row and a folder path), and ids that differ stay
different. A key put where an id goes is still masked, so this pins no gap.
"""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest

from kiro_crew import security
from kiro_crew.apps.backend_sdk.redaction import redact_log_line, scrub_outbound
from kiro_crew.testing.synthetic_credentials import (
    B64,
    SAMPLE_SLACK_BOT_TOKEN,
    github_classic,
    synth,
)

# Real-shaped ids: an Exchange item id as Outlook writes it in an .ics feed
# (base64, and its base64url spelling), a Microsoft Graph event id, and the
# hex global object id Exchange also uses as a UID.
EXCHANGE_ID = (
    "AAkALgAAAAAAHYQDEapmEc2byACqAC/EWg0AbFOtRBcI5kGeMBm5v6PqJQBGAAAAAAA7r9xkY2xLR5x0"
    "h4mKj5XcBwBjLv8Wq1yXRp7c2bF3k9yLAAAAAAENAABjLv8Wq1yXRp7c2bF3k9yLAAAx4GZtAAA="
)
EXCHANGE_ID_URLSAFE = EXCHANGE_ID.replace("/", "_").replace("+", "-")
GRAPH_EVENT_ID = (
    "AAMkAGI2NGVhZTVlLTI1OGMtNDI4My1iZmE5LTA5OGJkZGVkNjI5OQBGAAAAAAD8VQTGpI2DTpPWrrdC"
    "zLWXBwDwCEOqDvJdQ6w3KdOVsDqCAAAAAAENAADwCEOqDvJdQ6w3KdOVsDqCAAB0NlRUAAA="
)
SHORT_EXCHANGE_ID = "AAkALgAAAAAAHYQDEapmEc2byACqAC/EWg0AbFOtRBcI5kGeMBm5v6PqJQAAAgENAAAA+AAA="
GLOBAL_OBJECT_ID = (
    "040000008200E00074C5B7101A82E00800000000D0A8C0A1B2C3D4010000000000000000100000"
    "00F7E2B6A1D3C4B5A6978899AABBCCDDEE"
)
EVENT_IDS = [EXCHANGE_ID, EXCHANGE_ID_URLSAFE, GRAPH_EVENT_ID, SHORT_EXCHANGE_ID, GLOBAL_OBJECT_ID]
EVENT_ID_NAMES = ["exchange", "exchange-urlsafe", "graph", "exchange-short", "global-object"]

# One prefix and a different body each, as for four interviews booked on one day.
SAME_DAY_IDS = [
    "AAkALgAAAAAAHYQDEapmEc2byACqAC/EWg0AbFOtRBcI5kGeMBm5v6PqJQBGAAAAAAA7r9xkY2xLR5x0"
    + synth(60, B64, seed)
    + "AAA="
    for seed in range(4)
]


def _scrubbed(text: str) -> str:
    return scrub_outbound(text).text


def _credentials_only(text: str) -> str:
    return security.redact_credentials(text)[0]


PASSES: list[Callable[[str], str]] = [
    _scrubbed,
    security.redact,
    _credentials_only,
    redact_log_line,
]
PASS_NAMES = ["scrub-outbound", "redact", "redact-credentials", "log-line"]

SHAPES = [
    "{}",
    "UID:{}",
    '{{"event_id": "{}"}}',
    "meetings/{}/",
]
SHAPE_NAMES = ["bare", "ics-uid", "json-cache-row", "folder"]


@pytest.fixture(autouse=True)
def _no_inherited_policy_file(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the operator's policy file out of the platform context these passes compose.

    ``scrub_outbound`` composes the platform context, and a policy file named by
    ``KIROCREW_SECURITY_POLICY`` that declares a distribution source makes that
    compose fetch it. The rootdir floor clears the ``KIROCREW_POLICY_*`` variables
    only, so on a machine that sets the file the test would reach the operator's
    policy server and fail closed when it cannot. The deletion goes through the
    floor's own patch stack, so a test's ``monkeypatch.undo()`` cannot lift it. The
    SDK and redaction calls stay real.
    """
    _floor_monkeypatch.delenv("KIROCREW_SECURITY_POLICY", raising=False)


@pytest.mark.parametrize("event_id", EVENT_IDS, ids=EVENT_ID_NAMES)
@pytest.mark.parametrize("shape", SHAPES, ids=SHAPE_NAMES)
@pytest.mark.parametrize("redact", PASSES, ids=PASS_NAMES)
def test_an_event_id_survives_the_pass(
    event_id: str, shape: str, redact: Callable[[str], str]
) -> None:
    text = shape.format(event_id)
    assert redact(text) == text


def test_the_scrub_seam_reports_nothing_removed_from_an_event_id() -> None:
    out = scrub_outbound(json.dumps({"event_id": EXCHANGE_ID, "uid": GRAPH_EVENT_ID}))
    assert out.redacted is False
    assert out.credentials_removed == 0 and out.urls_removed == 0


@pytest.mark.parametrize("redact", PASSES, ids=PASS_NAMES)
def test_same_day_meetings_keep_distinct_ids(redact: Callable[[str], str]) -> None:
    """The reported loss: ids that differ must not become one cache key."""
    rows = [json.loads(redact(json.dumps({"event_id": uid}))) for uid in SAME_DAY_IDS]
    assert [row["event_id"] for row in rows] == SAME_DAY_IDS
    assert len({row["event_id"] for row in rows}) == len(SAME_DAY_IDS)


@pytest.mark.parametrize(
    "secret", [SAMPLE_SLACK_BOT_TOKEN, github_classic()], ids=["slack-bot", "github"]
)
@pytest.mark.parametrize("shape", SHAPES[:3], ids=SHAPE_NAMES[:3])
def test_a_key_where_an_event_id_goes_is_still_masked(secret: str, shape: str) -> None:
    text = shape.format(secret)
    assert secret not in _scrubbed(text)
    assert secret not in security.redact(text)
