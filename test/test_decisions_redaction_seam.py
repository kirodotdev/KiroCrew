"""What a decision request sends is screened in full, whatever the redaction setting says.

The setting turns the credential pass off inside an output seam the owner alone
reads, and a chat turn's compaction and its watching loop's evidence are built
inside that turn's CHAT seam. The decision model is not the owner, so the gate's
scrub and each point's own redactor run under ``redaction_switch.always_scan``.
"""

from __future__ import annotations

import json
from contextlib import contextmanager

import pytest
from redaction_structured_cases import jwt

from kiro_crew import redaction_seams
from kiro_crew.credential_cut import cut_tail
from kiro_crew.decisions import gate
from kiro_crew.decisions.points import (
    compaction_keep,
    memory_recall,
    message_steer,
    nudge_wake,
)
from kiro_crew.security import redact
from kiro_crew.testing.synthetic_credentials import ALNUM, github_classic, synth

TOKEN = jwt(seed=41)
PASSWORD = synth(20, ALNUM, 7)
BEARER = f"Authorization: Bearer {TOKEN}"
ASSIGNMENT = f"password={PASSWORD}"
SECRETS = pytest.mark.parametrize("text", [BEARER, ASSIGNMENT], ids=["bearer-jwt", "password"])


@contextmanager
def chat_turn_with_redaction_off():
    """The context a chat turn's compaction and its watching loop run in, setting off."""
    was_off = redaction_seams.published_off()
    redaction_seams.publish(True)
    try:
        with redaction_seams.output_seam(redaction_seams.CHAT):
            yield
    finally:
        redaction_seams.publish(was_off)


def leaked(wire: str) -> list[str]:
    """The secret values *wire* still carries."""
    return [value for value in (TOKEN, PASSWORD) if value in wire]


def test_the_seam_is_one_the_setting_leaves_unredacted():
    """The premise: without it every test below would pass for the wrong reason."""
    text = f"{BEARER} {ASSIGNMENT}"
    assert leaked(redact(text)) == []
    with chat_turn_with_redaction_off():
        assert redact(text) == text


def test_a_cut_is_placed_by_the_keys_the_gate_finds():
    """A tail that starts after a key's name would send a value the gate cannot know."""
    kept = f"{PASSWORD} and the end"
    text = f"sign in with Authorization: Basic {kept}"
    with chat_turn_with_redaction_off():
        assert leaked(cut_tail(text, len(kept))) == []
        assert cut_tail(text, len(kept)).endswith("and the end")
        assert cut_tail(text, len(text)) == text, "what fits is kept, and the gate reads it"
        assert gate.scrub_reason({"text": text}, []) == gate.ERROR_SCRUBBED_CREDENTIAL


def test_a_compaction_request_has_both_values_replaced():
    rows = [
        {"role": "user", "content": f"sign in with {ASSIGNMENT}"},
        {
            "role": "tool",
            "content": "\U0001f527 execute_bash",
            "meta": {
                "tool_call_id": "tc0",
                "input": f"curl -H '{BEARER}' https://api.example.test",
                "output": "ok",
            },
        },
        {"role": "assistant", "content": "signed in"},
    ]
    with chat_turn_with_redaction_off():
        fitted = compaction_keep.fit_state(compaction_keep.build_transcript(rows))
    assert fitted is not None
    wire = json.dumps(fitted[0])
    assert leaked(wire) == []
    assert wire.count("REDACTED") >= 2, "replaced, as the consent copy says, not dropped"


@SECRETS
def test_the_gate_refuses_a_request_holding_either_value(text):
    """The scrub every decision request passes before it is sent, whichever point built it."""
    with chat_turn_with_redaction_off():
        assert gate.scrub_reason({"message": text}, []) == gate.ERROR_SCRUBBED_CREDENTIAL


@SECRETS
def test_a_watching_loop_drops_evidence_holding_either_value(text):
    """An item that still holds a key at the screen is dropped, not cleaned.

    A pull request remark, or a key the reader's pass does not replace: a watched
    session's reply has its keys replaced before it gets here
    (``test_session_control_read.py``).
    """
    refusals: dict[str, int] = {}
    with chat_turn_with_redaction_off():
        item = nudge_wake.evidence_item(
            "session:chat-1", nudge_wake.KIND_TRANSCRIPT_TAIL, 5.0, f"the reply: {text}", refusals
        )
    assert item is None
    assert refusals == {"scrubbed": 1, "scrubbed_fresh": 1}


@SECRETS
def test_a_recalled_snippet_has_its_key_replaced_inside_a_seam(text):
    with chat_turn_with_redaction_off():
        snippet = memory_recall.scrubbed(f"note: {text}", memory_recall.MAX_SNIPPET_CHARS)
    assert leaked(snippet) == []
    assert snippet.startswith("note: ") and "REDACTED" in snippet


@SECRETS
def test_a_running_turns_lines_have_their_key_replaced_inside_a_seam(text):
    rows = [{"role": "user", "content": f"ask {text}"}, {"role": "assistant", "content": text}]
    with chat_turn_with_redaction_off():
        request, activity = message_steer.running_turn_excerpts(rows, 4000)
    assert leaked(request + activity) == []
    assert "REDACTED" in request and "REDACTED" in activity


#: A key inside an address, which the URL scanner is for.
IN_ADDRESS = github_classic(seed=81)
ADDRESS = f"https://example.com/api?key={IN_ADDRESS}"


@pytest.mark.parametrize("escaped", [False, True], ids=["as-written", "inside-json-text"])
@pytest.mark.parametrize(
    "redactor",
    [
        lambda text: compaction_keep.redacted(text, 4000),
        lambda text: memory_recall.scrubbed(text, 4000),
        lambda text: message_steer.redacted(text, 4000),
    ],
    ids=["compaction", "recalled", "running-turn"],
)
def test_each_points_redactor_runs_both_scanners_at_every_level(redactor, escaped):
    """A credential and a key in an address both go, exactly as ``security.redact`` does it.

    The redaction panel's row for each of the three says that both scanners run
    (``security_posture_sinks_gateway``).
    """
    text = f"signed in\n{BEARER}\n{ASSIGNMENT}\nthen {ADDRESS} end"
    sent = redactor(json.dumps(text) if escaped else text)
    assert leaked(sent) == [] and IN_ADDRESS not in sent
    assert "https://example.com/api?key=" in sent, "the address itself stays"
    if not escaped:
        assert sent == redact(text)
