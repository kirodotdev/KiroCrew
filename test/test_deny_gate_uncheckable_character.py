"""A command the floors cannot encode to read is refused deliberately, not by a crash.

A floor that hands inline Python to the tokenizer or parser raises ``UnicodeEncodeError``
on a lone surrogate (a raw ``\\ud800`` from tool-call JSON, or a byte read with
``surrogateescape``). The verdict is the refusal it always was; it now names its cause,
says how to write the command instead, and writes the deny audit.
"""

from __future__ import annotations

import pytest

from kiro_crew.security import deny_gate, deny_waiver, is_denied

_REFUSAL = "a character the safety check cannot read"
_HINT = "chr(0xD800)"

_SURROGATES = {
    "high": chr(0xD800),
    "low": chr(0xDFFF),
    "escaped-byte": chr(0xDC80),
    "pair": chr(0xD83D) + chr(0xDE00),
}
_COMMANDS = {
    "self-import": "python -c \"import kiro_crew; print('{s}')\"",
    "decoder": "python -c \"import base64; print(base64.b64decode('aGk='), '{s}')\"",
    "stdin": "python - <<'PY'\nimport kiro_crew\nprint('{s}')\nPY",
    "in-a-name": 'python -c "import kiro_crew.c{s}li"',
}


def _verdict(command: str) -> str | None:
    """``is_denied``'s answer, or ``None`` when judging RAISES, so a crash reads as a
    failed assertion here rather than as an error the test cannot tell apart."""
    try:
        return is_denied(command)
    except UnicodeError:
        return None


def _cases() -> list[pytest.param]:
    return [
        pytest.param(template.format(s=surrogate), id=f"{name}-{kind}")
        for name, template in _COMMANDS.items()
        for kind, surrogate in _SURROGATES.items()
    ]


@pytest.mark.parametrize("command", _cases())
def test_a_command_the_check_cannot_read_is_refused_with_its_reason(command):
    verdict = _verdict(command)
    assert verdict is not None
    assert _REFUSAL in verdict and _HINT in verdict


def test_the_refusal_audits_the_command_as_submitted(monkeypatch):
    seen: "list[tuple[str, str]]" = []
    monkeypatch.setattr(
        deny_gate, "_emit_deny_event", lambda _, pattern, seg, **__: seen.append((pattern, seg))
    )
    command = _COMMANDS["self-import"].format(s=_SURROGATES["high"])
    assert _verdict(command) is not None
    assert seen == [(_REFUSAL, command)]


def test_no_session_override_waives_it():
    command = _COMMANDS["self-import"].format(s=_SURROGATES["high"])
    key = deny_waiver.deny_reason_key(_verdict(command) or "")
    assert key == _REFUSAL and deny_waiver.deny_key_is_self_guard(key)
    assert deny_waiver.deny_reason_key(is_denied(command, waived=frozenset({key})) or "") == key


def test_a_surrogate_no_floor_reads_keeps_its_answer():
    """Only a floor that encodes the text refuses it, so a command that never reaches
    one is judged as before."""
    assert is_denied("echo " + _SURROGATES["high"]) is None
