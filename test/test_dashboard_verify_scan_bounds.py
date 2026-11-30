"""How much of a page-chosen message or refused URL the dashboard page check scans.

The page chooses both lengths, so the scrub and the redactor only ever read a bounded
text, and one past the bound is not shown at all: a cut anywhere can split a secret or drop
the context a redaction rule needs, so no part of it is safe to show unredacted.
"""

from __future__ import annotations

import string

import pytest

from kiro_crew import dashboard_verify
from kiro_crew.dashboard_verify import _Collector
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET, github_classic, synth


def _exception(description: str) -> dict:
    return {"exceptionDetails": {"text": "Uncaught", "exception": {"description": description}}}


#: The scan bounds the page check uses, written out so a run on code with no bound fails
#: an assertion rather than a lookup.
SCAN_MESSAGE_CHARS = 64 * 1024
SCAN_URL_CHARS = 4 * 1024


def test_the_scan_bounds_are_the_page_checks_own():
    assert dashboard_verify._SCAN_MESSAGE_CHARS == SCAN_MESSAGE_CHARS
    assert dashboard_verify._SCAN_URL_CHARS == SCAN_URL_CHARS


def _redactor_inputs(monkeypatch) -> list[int]:
    """Lengths of every text the page check hands the redactor."""
    seen: list[int] = []
    real = dashboard_verify.redact_via_context

    def _spy(text: str) -> str:
        seen.append(len(text))
        return real(text)

    monkeypatch.setattr(dashboard_verify, "redact_via_context", _spy)
    return seen


def test_a_message_too_long_to_scan_is_not_read_or_shown(monkeypatch):
    """A console message can be as large as the largest DevTools message: none of it reaches
    the redactor, and none of it, a secret near its start included, reaches the agent."""
    seen = _redactor_inputs(monkeypatch)
    secret = github_classic()
    c = _Collector()
    message = "boom " + secret + " " + "x " * dashboard_verify._MAX_MESSAGE_BYTES

    c.on_event("Runtime.consoleAPICalled", {"type": "error", "args": [{"value": message}]})

    assert all(n <= SCAN_MESSAGE_CHARS for n in seen)
    (error,) = c.errors
    assert error.message.startswith("(message of ")
    assert error.message.endswith(" characters, too long to show)")
    assert secret[:8] not in error.message


def test_two_long_single_token_errors_stay_two_errors():
    """A data URL or a hex dump is one long word: the agent is still told an error happened,
    and two of them of different lengths are not merged."""
    c = _Collector()
    for blob in ("data:image/png;base64," + "A" * 70_000, "bad hash " + "ab12" * 20_000):
        c.on_event("Runtime.exceptionThrown", _exception(blob))

    notes = [e.message for e in c.errors]
    assert len(notes) == 2 and notes[0] != notes[1]
    assert all(n.startswith("(message of ") and n.endswith(" too long to show)") for n in notes)


def test_a_message_at_the_bound_is_still_shown():
    message = "Error: " + "word " * ((SCAN_MESSAGE_CHARS - 7) // 5)
    assert len(message) <= SCAN_MESSAGE_CHARS

    assert dashboard_verify._message(message).startswith("Error: word word")


def test_a_url_too_long_to_scan_is_not_read_or_stored(monkeypatch):
    """A URL can run to the browser's own limit of about 2 MB: none of it reaches the
    redactor or the stored list, and a refused library script is still noted."""
    seen = _redactor_inputs(monkeypatch)
    secret = github_classic()
    c = _Collector()

    c.refuse("https://cdn.jsdelivr.net/" + secret + "/" + "a" * (2 * 1024 * 1024), "Script")

    assert all(n <= SCAN_URL_CHARS for n in seen)
    assert c.blocked == ["https://cdn.jsdelivr.net/\u2026"]
    assert c.library_refused
    assert all(secret[:8] not in u for u in c.blocked + c.library_urls)


def test_two_long_library_urls_keep_their_cdn_origins_apart():
    c = _Collector()
    c.refuse("https://cdn.jsdelivr.net/" + "p/" * SCAN_URL_CHARS, "Script")
    c.refuse("https://cdnjs.cloudflare.com/" + "seg/" * SCAN_URL_CHARS, "Script")

    assert c.blocked == [
        "https://cdn.jsdelivr.net/\u2026",
        "https://cdnjs.cloudflare.com/\u2026",
    ]


@pytest.mark.parametrize(
    "authority",
    [
        "SecretAccessKey=" + SAMPLE_AWS_SECRET,  # cut at the "/" inside the secret
        SAMPLE_AWS_SECRET,
        "u:" + SAMPLE_AWS_SECRET[:13] + "@cdn.example.com",
        synth(40, string.ascii_lowercase + string.digits, seed=5) + ".example.com",
        "cdn.jsdelivr.net.example.com",
    ],
)
def test_a_long_url_on_another_host_keeps_none_of_it(authority):
    """A host the page names can itself hold a secret whose context the dropped path held, so
    only the frame's own CDN origins are kept."""
    c = _Collector()

    c.refuse("https://" + authority + "/" + "z" * (2 * SCAN_URL_CHARS), "Fetch")

    assert c.blocked == ["\u2026"]
    assert SAMPLE_AWS_SECRET[:8] not in c.blocked[0]


def test_a_url_at_the_bound_is_still_stored():
    c = _Collector()
    url = "https://x.test/lib/chart.js?d=" + "q" * (SCAN_URL_CHARS - 30)
    assert len(url) == SCAN_URL_CHARS

    c.refuse(url, "Fetch")

    assert c.blocked == ["https://x.test/lib/chart.js"]
