"""Escape forms the self-protection floors read before they match a name.

The floors match lowercased ASCII text. A string escape (``\\N{...}``, ``\\U0000006b``,
``\\x69``, octal, UTF-8 bytes in ``$'...'``) spells a character the written text does not
hold, and lowercasing rewrites ``\\N`` and ``\\U`` into other escapes. Each case below
names the mint (or a restart) only through an escape, and is judged by the check
functions alone: nothing is run.
"""

from __future__ import annotations

import base64
import shlex

import pytest

from kiro_crew.security import argv_floor, is_denied
from kiro_crew.security.shell_normalizer_escapes import _decode_ansi_c_body

PLAIN = "import kiro_crew.cli"
SPELLED = {
    "x": "import kiro_crew.cl\\x69",
    "octal": "import kiro_crew.cl\\151",
    "u4": "import kiro_crew.cl\\u0069",
    "U8": "import kiro_crew.cl\\U00000069",
    "N": "import kiro_crew.cl\\N{LATIN SMALL LETTER I}",
    "N-lower": "import kiro_crew.cl\\N{latin small letter i}",
}


def _mint(command: str) -> bool:
    return argv_floor._is_credential_mint(command.lower(), raw_text=command)


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def test_the_plain_forms_are_refused() -> None:
    assert _mint(f"python3 -c \"exec('{PLAIN}')\"")
    assert _mint(f"python3 - <<'EOF'\nexec('{PLAIN}')\nEOF")


# Item 1: a named or numeric escape inside a loader string.
@pytest.mark.parametrize("spelling", SPELLED)
def test_item1_escape_in_a_loader_string(spelling: str) -> None:
    assert _mint(f"python3 -c \"exec('{SPELLED[spelling]}')\"")


# Item 2: the same loader string in a stdin heredoc body.
@pytest.mark.parametrize("spelling", SPELLED)
def test_item2_escape_in_a_heredoc(spelling: str) -> None:
    assert _mint(f"python3 - <<'EOF'\nexec('{SPELLED[spelling]}')\nEOF")


# Item 3: a program built by printf or echo -e and piped to the interpreter.
def test_item3_printf_and_echo_built_programs() -> None:
    assert _mint("printf 'import kiro_crew.cl\\151\\n' | python3 -")
    assert _mint("printf 'import kiro_crew.cl\\x69\\n' | python3 -")
    assert _mint("echo -e 'import kiro_crew.cl\\x69' | python3 -")
    assert _mint("printf 'import kiro_crew.cl\\U00000069\\n' | python3 -")


# Item 4: base64 of a program whose loader string holds an escape.
@pytest.mark.parametrize("spelling", ["x", "U8", "N"])
def test_item4_base64_of_an_escaped_loader(spelling: str) -> None:
    program = f"exec('{SPELLED[spelling]}')"
    assert _mint(f"python3 -c \"import base64; exec(base64.b64decode('{_b64(program)}'))\"")


# Item 5: ANSI-C bytes that form one UTF-8 character. The decoder read each byte as its
# own character; the floors now read the character bash passes.
def test_item5_ansi_c_utf8_bytes_decode_to_one_character() -> None:
    assert _decode_ansi_c_body("\\xef\\xbd\\x8b") == "\uff4b"
    assert _decode_ansi_c_body("a\\303\\251b") == "a\u00e9b"
    # not valid UTF-8: one character per byte, as before
    assert _decode_ansi_c_body("\\xe9") == "\u00e9"
    assert _decode_ansi_c_body("\\xff\\xfe") == "\u00ff\u00fe"


def test_item5_ansi_c_utf8_bytes_name_the_mint_with_the_nfkc_reading() -> None:
    assert _mint("python3 -c $'import \\xef\\xbd\\x8biro_crew.cli'")


# Item 6: eight-digit \U escapes, as an argv word and inside a program.
def test_item6_eight_digit_unicode_escapes() -> None:
    assert _mint("python3 -c $'import kiro_crew.cl\\U00000069'")
    assert _mint("python3 -c \"exec('import kiro_crew.cl\\U00000069')\"")
    assert _mint("kirocrew $'\\U00000074oken'")


# Item 7: an escaped string inside a nested loader.
def test_item7_escape_inside_a_nested_loader() -> None:
    inner = "exec('import kiro_crew.cl\\x69')"
    assert _mint("python3 -c " + shlex.quote(f"exec({inner!r})"))
    assert _mint("bash -c " + shlex.quote("python3 -c " + shlex.quote(inner)))


# Item 8: the report says deep nesting switches escape decoding off. Escapes did stop
# being read as soon as two string levels held them (each level doubles the backslashes,
# and the floors read one level), so the depth was the lever.
@pytest.mark.parametrize("depth", [2, 3, 5, 8, 12])
@pytest.mark.parametrize("escape", ["\\x69", "\\N{LATIN SMALL LETTER I}", "\\U00000069"])
def test_item8_nesting_depth_does_not_switch_decoding_off(depth: int, escape: str) -> None:
    program = f"exec('import kiro_crew.cl{escape}')"
    for _ in range(depth - 1):
        program = f"exec({program!r})"
    assert _mint("python3 -c " + shlex.quote(program))


def test_floors_that_read_only_the_lowered_text_see_the_escape_reading() -> None:
    # printf expands \U (bash 5), so the shell runs the restart.
    assert is_denied("sh -c \"printf 'kirocrew resta\\U00000072t' | bash\"") is not None


# What must not change.
def test_commands_without_an_escape_have_no_reading() -> None:
    from kiro_crew.security.shell_normalizer_escapes import escape_views

    assert escape_views("kirocrew doctor") == []
    assert escape_views("echo hello\\nworld") == []


def test_named_sequences_are_not_decoded() -> None:
    from kiro_crew.security.shell_normalizer_escapes import escape_views

    text = r"\N{KEYCAP DIGIT ONE}"
    assert escape_views(text) == []
    assert escape_views(text + r" \N{SNOWMAN}") == [text + " ☃"]


@pytest.mark.parametrize(
    "command",
    [
        r"printf '%s\n' '\N{KEYCAP DIGIT ONE}'",
        "python3 -c \"print('caf\\xe9 \\N{SNOWMAN} \\U0001F600')\"",
        "printf 'import os\\151\\n' | python3 -",
        "echo $'tab\\tseparated\\x41'",
        "python3 -c \"exec('import json\\x2e' 'tool')\"",
        "grep -r 'token\\x5cn' docs/",
    ],
)
def test_unrelated_escaped_commands_stay_allowed(command: str) -> None:
    assert not _mint(command)
    assert is_denied(command) is None


# bash leaves these escapes literal, so the quoted separator stays data.
@pytest.mark.parametrize(
    "command",
    [
        "grep -n '\\x27' a.py; echo 'remember;kirocrew restart'",
        "sed -i 's/\\x27/\"/g' notes.md && echo '; kirocrew restart'",
        "printf '%s\\n' 'don\\x27t; kirocrew stop'",
        "grep -n '\\047' a.py; echo 'remember;kirocrew restart'",
        "grep '\\N{APOSTROPHE}' a.py; echo 'a;kirocrew restart'",
        "grep '\\x5cx27' a.py; echo 'a;kirocrew restart'",
        "grep '\\xe2\\x27' a.py; echo 'a;kirocrew restart'",
        "echo \\x5c'; kirocrew restart'",
    ],
)
def test_a_structural_escape_keeps_the_quoting_of_the_line(command: str) -> None:
    assert is_denied(command) is None


def test_structural_escapes_stay_as_written_in_a_reading() -> None:
    from kiro_crew.security.shell_normalizer_escapes import escape_views

    assert escape_views("'\\x27' \\x3b \\x7c \\u0026 \\x24\\x28 \\x60 \\x0a") == []
    assert escape_views("\\x5cx69 \\x5c\\x27") == ["\\x69 \\x5c\\x27", "i \\x5c\\x27"]
    assert escape_views("\\x22 \\x29 \\x3c \\x3e") == []


def test_stacked_backslash_escapes_are_read_up_to_the_round_cap() -> None:
    from kiro_crew.security.shell_normalizer_escapes import escape_views

    # Three stacked layers need four rounds to reach the letter, six need seven.
    three = escape_views("kirocrew resta\\x5c" + "x5c" * 2 + "x72t")
    six = escape_views("kirocrew resta\\x5c" + "x5c" * 5 + "x72t")
    assert three[-1] == "kirocrew restart"
    assert len(six) == len(three)
    assert not any("restart" in view for view in six)


@pytest.mark.parametrize(
    "command",
    [
        "bash -c $'x\\x3bkirocrew restart'",
        "printf 'x\\x3bkirocrew restart' | bash",
        "kirocrew resta\\x5cx72t",
    ],
)
def test_a_separator_the_shell_decodes_is_still_refused(command: str) -> None:
    assert is_denied(command) is not None


def test_a_nul_or_lone_surrogate_escape_is_not_decoded() -> None:
    from kiro_crew.security.shell_normalizer_escapes import escape_views

    assert escape_views("a\\x00b \\ud800") == []
    assert escape_views("a\\0b") == []
