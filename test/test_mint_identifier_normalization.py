"""The credential-mint floor judges inline Python as CPython reads its names (NFKC).

CPython converts every identifier to NFKC while parsing, so a fullwidth ``ｋiro_crew``
imports the same module as ``kiro_crew``. The floor matched ASCII text only.
"""

from __future__ import annotations

import ast
import base64
import unicodedata

import pytest

from kiro_crew.security import argv_floor
from kiro_crew.security.inline_payload import identifier_view


def _mint(cmd: str) -> bool:
    return argv_floor._is_credential_mint(cmd.lower(), raw_text=cmd)


def _fullwidth(word: str) -> str:
    return "".join(chr(ord(c) + 0xFEE0) if c.isascii() and c.isalpha() else c for c in word)


_SHAPES = [
    'python3 -c "import {pkg}.cli"',
    'python3 -c "from {pkg}.cli import main"',
    'python3 -c "import {pkg}.cli_server"',
    "python3 -c \"exec('import {pkg}.cli')\"",
    "python3 - <<'EOF'\nimport {pkg}.cli\nEOF",
]


def test_cpython_reads_a_fullwidth_name_as_its_ascii_form() -> None:
    imported = ast.parse(f"import {_fullwidth('json')}").body[0]
    assert isinstance(imported, ast.Import)
    assert imported.names[0].name == "json"


@pytest.mark.parametrize("shape", _SHAPES)
def test_ascii_spelling_is_refused(shape: str) -> None:
    assert _mint(shape.format(pkg="kiro_crew"))


@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize(
    "pkg",
    [
        _fullwidth("kiro") + "_crew",
        _fullwidth("kiro_crew"),
        "kiro_cr\u1d49w",
        "\U0001d40airo_crew",
        "\u212ciro_crew".replace("\u212c", "\u212a"),
    ],
    ids=[
        "fullwidth-head",
        "fullwidth-all",
        "modifier-letter-e",
        "math-bold-capital-k",
        "kelvin-sign",
    ],
)
def test_an_nfkc_equivalent_spelling_is_refused(shape: str, pkg: str) -> None:
    cmd = shape.format(pkg=pkg)
    assert unicodedata.normalize("NFKC", pkg).lower() == "kiro_crew"
    assert _mint(cmd)


def test_an_nfkc_spelling_hidden_in_a_base64_program_is_refused() -> None:
    program = f"import {_fullwidth('kiro_crew')}.cli"
    blob = base64.b64encode(program.encode()).decode()
    assert _mint(f"python3 -c \"import base64; exec(base64.b64decode('{blob}'))\"")


def test_a_unicode_escape_spelling_in_a_string_is_refused() -> None:
    assert _mint("python3 -c \"exec('import \\uff4biro_crew.cli')\"")


@pytest.mark.parametrize(
    "cmd",
    [
        "echo \u00e9t\u00e9 kiro_crew",
        'python3 -c "print(\\"\u00e9\\")"',
        'python3 -c "import json; print(json.__name__)" # \u00ba',
        "grep -r \uff4biro_crew docs/",
    ],
)
def test_unrelated_non_ascii_commands_are_unchanged(cmd: str) -> None:
    assert not _mint(cmd)


def test_identifier_view_keeps_ascii_and_punctuation() -> None:
    assert identifier_view("plain") == "plain"
    assert identifier_view("\uff4biro\u201c\uff02") == "kiro\u201c\uff02"


def test_a_name_reading_does_not_restart_the_escape_rounds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each layer decodes to a fullwidth ``x`` that the name reading folds into a new escape."""
    from kiro_crew.security import shell_normalizer_escapes

    calls = {"n": 0}
    real = shell_normalizer_escapes.escape_views

    def counting(text: str) -> "list[str]":
        calls["n"] += 1
        return real(text)

    monkeypatch.setattr(shell_normalizer_escapes, "escape_views", counting)
    payload = "\\uff4b"
    for _ in range(11):
        payload = payload.replace("\\", "\\x5c\\uff585c")
    cmd = f"echo {payload}iro_crew"
    assert not _mint(cmd)
    assert calls["n"] == 1
