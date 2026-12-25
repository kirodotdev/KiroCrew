"""The gate reads every string of a request as the provider decodes it.

JSON writes a newline or a tab as a backslash and a letter. Read only in that form, a
key that starts a line stands right behind a letter, and every pattern that starts at a
word boundary misses it. Page text, a pull request comment and an earlier turn hold
keys at the start of a line, so ``scan_texts`` hands the scrub each decoded string beside
the JSON form.
"""

from __future__ import annotations

import asyncio

import pytest
from test_decisions_gate import consent  # noqa: F401 - fixture
from test_decisions_gate import install_impl  # noqa: F401 - fixture
from test_decisions_gate import log_home  # noqa: F401 - fixture
from test_decisions_gate import POINT, QUESTIONS, _config, _ExplodingOracle

from kiro_crew.decisions import gate
from kiro_crew.decisions.points import nudge_wake
from kiro_crew.decisions.types import Choice, Noul
from kiro_crew.testing.synthetic_credentials import ALNUM, synth

#: Three formats whose pattern starts at a word boundary, assembled at run time.
KEYS = {
    "slack": "xoxb-" + "1234567890-" + synth(24, ALNUM, 3),
    "password": "password=" + synth(20, ALNUM, 7),
    "google": "AIza" + synth(35, ALNUM, 5),
}
BY_KEY = pytest.mark.parametrize("key", list(KEYS.values()), ids=list(KEYS))
#: What can stand right before a key in a text, and what JSON makes of it.
BREAKS = pytest.mark.parametrize("before", ["\n", "\t", "\r\n"], ids=["newline", "tab", "crlf"])


@BY_KEY
@BREAKS
@pytest.mark.parametrize(
    "place",
    [
        lambda text: {"text": text},
        lambda text: {"message": "hi", "history": [{"role": "user", "text": text}]},
        lambda text: {"read": {text: "1"}},
        lambda text: {"steps": ("ok", text)},
        lambda text: text,
    ],
    ids=["value", "history-row", "key-name", "tuple", "text-state"],
)
def test_a_key_at_the_start_of_a_line_refuses_the_state(key, before, place):
    assert (
        gate.scrub_reason(place(f"first line{before}{key} last"), [])
        == gate.ERROR_SCRUBBED_CREDENTIAL
    )


@BY_KEY
@pytest.mark.parametrize(
    "question",
    [
        lambda text: Noul(id="until", prompt=text),
        lambda text: Noul(id="until", prompt="ok?", true_means=text),
        lambda text: Choice(id="value", prompt="which?", options=["v0"], criteria={"v0": text}),
        lambda text: Choice(id="value", prompt="which?", options=[text, "other"]),
    ],
    ids=["prompt", "rubric", "criteria", "option"],
)
def test_a_key_at_the_start_of_a_line_refuses_the_question(key, question):
    assert (
        gate.scrub_reason({"goal": "g"}, [question(f"first line\n{key} last")])
        == gate.ERROR_SCRUBBED_CREDENTIAL
    )


@BY_KEY
def test_a_decision_with_one_never_reaches_the_provider(install_impl, log_home, key):  # noqa: F811
    oracle = install_impl(_ExplodingOracle())
    state = {"page": "Welcome", "text": f"Settings\n{key}\nSave"}
    assert asyncio.run(gate.decide(POINT, state, QUESTIONS, config=_config())) is None
    assert oracle.entered is False
    assert log_home()[0]["error"] == gate.ERROR_SCRUBBED_CREDENTIAL


@BY_KEY
def test_a_pull_request_comment_with_one_is_left_out(key):
    """The watching loop's per-item screen is the same scrub."""
    refusals: dict[str, int] = {}
    item = nudge_wake.evidence_item(
        "pr:o/r#1 by dev", nudge_wake.KIND_PR_COMMENT, 5.0, f"Please rotate:\n{key}", refusals
    )
    assert item is None
    assert refusals["scrubbed"] == 1


@pytest.mark.parametrize(
    ("state", "questions"),
    [
        ({"options": ["Authorization: Bearer", "SignInToContinue2026"]}, []),
        # A plain-text state, then the first question's prompt.
        ("Authorization: Bearer", [Noul(id="ready", prompt="SignInToContinue2026")]),
        # The same two read again with their escapes undone.
        ({"options": ["a\\nAuthorization: Bearer", "SignInToContinue2026\\nb"]}, []),
    ],
    ids=["values", "state-and-question", "undone"],
)
def test_two_strings_side_by_side_do_not_read_as_a_key(state, questions):
    """A header name that ends one string and a word that starts the next are not a token."""
    assert gate.scrub_reason(state, questions) is None
    assert gate.scrub_reason("Authorization: Bearer\nSignInToContinue2026", []) is not None


def test_a_clean_multi_line_state_passes():
    state = {"text": 'line one\nline two\ttab "quoted" back\\slash', "n": 3, "on": True, "x": None}
    assert gate.scrub_reason(state, QUESTIONS) is None


def test_a_value_json_cannot_render_is_read_as_the_text_it_is_sent_as():
    class Words:
        def __str__(self) -> str:
            return f"first line\n{KEYS['slack']}"

    assert gate.scrub_reason({"text": Words()}, []) == gate.ERROR_SCRUBBED_CREDENTIAL
