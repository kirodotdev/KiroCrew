"""The log filter's Bearer pass masks a value split by an invisible character.

A default-ignorable character drawn as nothing (a variation selector, a zero-width
space, a tag character, a bidi control) inside a Bearer value must not end the mask
and leave the value's tail in the log line. Checked on the floor (before the
credential plan loads), after the plan loads, and through the installed record
factory. All values are synthetic.
"""

from __future__ import annotations

import logging

import pytest

from kiro_crew.log_redaction import (
    _redact_floor,
    install_log_redaction,
    redact_log_shapes,
    uninstall_log_redaction,
)

#: A synthetic 32-character mixed-case value, split after 12 characters.
_TOKEN = "aB3dE5fG7hJ9kL1mN2pQ4rS6tU8vW0xY"
_HEAD, _TAIL = _TOKEN[:12], _TOKEN[12:]

_SPLITS = {
    "VS1": "\ufe00",
    "VS17": "\U000e0100",
    "CGJ": "\u034f",
    "ZWSP": "\u200b",
    "WJ": "\u2060",
    "TAG": "\U000e0041",
    "RLO": "\u202e",
    "LRI": "\u2066",
    "SHY": "\u00ad",
    "BOM": "\ufeff",
}
_IDS = list(_SPLITS)


def _bare(z: str) -> str:
    return f"retrying with Bearer {_HEAD}{z}{_TAIL}"


def _header(z: str) -> str:
    return f"headers={{'Authorization': 'Bearer {_HEAD}{z}{_TAIL}'}}"


@pytest.mark.parametrize("z", list(_SPLITS.values()), ids=_IDS)
def test_the_floor_masks_a_split_bare_value(z: str) -> None:
    out = _redact_floor(_bare(z))
    assert _TAIL not in out and _HEAD not in out
    assert "Bearer [REDACTED]" in out


@pytest.mark.parametrize("z", list(_SPLITS.values()), ids=_IDS)
def test_the_floor_masks_a_split_header_value(z: str) -> None:
    out = _redact_floor(_header(z))
    assert _TAIL not in out and _HEAD not in out


@pytest.mark.parametrize("z", list(_SPLITS.values()), ids=_IDS)
def test_after_the_plan_loads_a_split_bare_value_is_masked(z: str) -> None:
    import kiro_crew.security.redaction  # noqa: F401
    import kiro_crew.security.redaction_structured.compat  # noqa: F401

    out = redact_log_shapes(_bare(z))
    assert _TAIL not in out and _HEAD not in out
    out = redact_log_shapes(_header(z))
    assert _TAIL not in out and _HEAD not in out


def test_the_installed_factory_masks_a_split_value() -> None:
    install_log_redaction([])
    try:
        record = logging.getLogRecordFactory()(
            "third_party.lib.client", logging.INFO, "", 0, "%s", (_bare("\ufe00"),), None
        )
        assert _TAIL not in record.getMessage()
    finally:
        uninstall_log_redaction()


@pytest.mark.parametrize(
    "text",
    [
        "bearer authen\u200btication is required",
        "Bearer Cre\u200bdentials",
        # Seven value characters and an invisible one: still under the eight-character floor.
        "Bearer aB3dE5f\u200b end",
    ],
    ids=["prose", "title-case-prose", "short"],
)
def test_prose_and_short_values_stay_as_written(text: str) -> None:
    assert _redact_floor(text) == text


@pytest.mark.parametrize("z", ["\u200b", "\ufe00"], ids=["ZWSP", "VS1"])
def test_two_values_an_invisible_character_separates_are_both_masked(z: str) -> None:
    second = "Zq9Xw8Vu7Ts6Rp5On4Ml"
    out = _redact_floor(f"tokens Bearer {_TOKEN}{z}Bearer {second} end")
    assert _TOKEN not in out and second not in out
    assert "Bearer [REDACTED]" in out


def test_a_split_value_ending_in_the_word_bearer_is_masked() -> None:
    """Seven characters, an invisible one, then ``Bearer``: a 13-character value."""
    out = _redact_floor("a Bearer aB3dE5f\u200bBearer next")
    assert "aB3dE5f" not in out and "Bearer [REDACTED]" in out


def test_a_second_split_value_after_a_swallowed_scheme_is_masked() -> None:
    second_head, second_tail = "Zq9Xw8", "Vu7Ts6Rp5On4Ml"
    out = _redact_floor(f"Bearer {_TOKEN}\u200bBearer {second_head}\u200b{second_tail} end")
    assert _TOKEN not in out and second_head not in out and second_tail not in out


@pytest.mark.parametrize("z", ["\u200b", "\ufe00", "\u00ad"], ids=["ZWSP", "VS1", "SHY"])
def test_an_invisible_character_inside_the_scheme_does_not_hide_the_value(z: str) -> None:
    out = _redact_floor(f"headers={{'Authorization': 'Be{z}arer {_TOKEN}'}}")
    assert _TOKEN not in out and "[REDACTED]" in out
