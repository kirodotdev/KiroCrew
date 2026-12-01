"""The image-path grammars' ASCII alphabet.

A path in a message becomes a picture for the model only when ``_PATH_RE`` reads
it whole, so a character a real folder name holds (a temp dir, a ``C++`` project)
must be a path character, or the picture is dropped without a word. These tests
pin each grammar's ASCII punctuation one character at a time: a character that
starts or stops being read fails here until the listed set changes.
"""

from __future__ import annotations

import base64
import re
import string

import pytest

from kiro_crew import image_refs
from kiro_crew.acp.prompt_blocks import build_prompt_blocks
from kiro_crew.image_refs import STRIPPED_IMAGE_MARKER, strip_image_refs

# Smallest valid 1x1 PNG.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)

_ASCII_PUNCTUATION = [*string.punctuation, " ", "\t"]

_GRAMMARS = {
    "posix": image_refs._POSIX_PATH_RE,
    "windows": image_refs._WINDOWS_PATH_RE,
}

_FOLDER_NAME_TEMPLATES = {
    "posix": "/r/d{c}x/tmpab12cd34.png",
    "windows": "C:\\r\\d{c}x\\tmpab12cd34.png",
}

#: The ASCII punctuation each grammar reads inside a folder name. Every other
#: character ends the path, as prose punctuation around a path does.
_READ_INSIDE_A_FOLDER_NAME = {
    "posix": frozenset("-._/@~+() \t"),
    "windows": frozenset("-._/\\@~+() \t"),
}

#: Every place a character can sit relative to a picture path, for the check that
#: ``+`` reads exactly as ``-`` does.
_POSITIONS = {
    "posix": {
        "folder-name": "/r/d{c}x/tmpab12cd34.png",
        "file-name": "/r/a{c}b.png",
        "after-the-suffix": "see /r/a.png{c}x now",
        "before-the-path": "see {c}/r/a.png now",
        "after-a-digit": "1{c}/r/a.png",
        "list-marker": "{c} /r/a.png",
        "between-two-paths": "/r/a.png{c}/r/b.png",
        "doubled-in-a-folder-name": "see /home/u/C{c}{c}/diagram.png",
        "in-a-url": "https://example.com/a{c}b.png",
    },
    "windows": {
        "folder-name": "C:\\r\\d{c}x\\tmpab12cd34.png",
        "file-name": "C:\\r\\a{c}b.png",
        "after-the-suffix": "see C:\\r\\a.png{c}x now",
        "before-the-path": "see {c}C:\\r\\a.png now",
        "list-marker": "{c} C:\\r\\a.png",
        "between-two-paths": "C:\\r\\a.png{c}C:\\r\\b.png",
    },
}


def _paths_read(grammar: str, text: str) -> list[str]:
    return [match.group(1) for match in _GRAMMARS[grammar].finditer(text)]


def _reads_whole(grammar: str, path: str) -> bool:
    return _paths_read(grammar, path) == [path]


@pytest.mark.parametrize("grammar", sorted(_GRAMMARS))
def test_each_grammar_reads_exactly_its_listed_punctuation_inside_a_folder_name(grammar):
    template = _FOLDER_NAME_TEMPLATES[grammar]
    read_whole = {
        character
        for character in _ASCII_PUNCTUATION
        if _reads_whole(grammar, template.replace("{c}", character))
    }

    assert read_whole == _READ_INSIDE_A_FOLDER_NAME[grammar]


@pytest.mark.parametrize(
    ("grammar", "template"),
    [
        pytest.param(grammar, template, id=f"{grammar}-{position}")
        for grammar, positions in _POSITIONS.items()
        for position, template in positions.items()
    ],
)
def test_a_plus_reads_exactly_like_a_hyphen(grammar, template):
    with_hyphen = _paths_read(grammar, template.replace("{c}", "-"))
    with_plus = _paths_read(grammar, template.replace("{c}", "+"))

    assert with_plus == [path.replace("-", "+") for path in with_hyphen]


def test_only_space_tab_and_parentheses_are_both_path_characters_and_token_breaks():
    # The ASCII half of test_no_token_break_is_a_path_character: a character that
    # both ends a token and sits inside a path lets a directory named like a
    # picture expose its prefix. Space, tab and parentheses overlap on purpose,
    # because a quoted path may hold them.
    breaks = re.compile(f"[{image_refs._TOKEN_BREAK}]")
    bodies = re.compile(f"{image_refs._PATH_CHARS}|{image_refs._WINDOWS_PATH_CHARS}")
    overlap = {
        chr(code)
        for code in range(0x80)
        if breaks.fullmatch(chr(code)) and bodies.fullmatch(chr(code))
    }

    assert overlap == {" ", "\t", "(", ")"}


def test_a_picture_in_a_plus_folder_reaches_the_model_and_leaves_replayed_history(tmp_path):
    folder = tmp_path / "g++"
    folder.mkdir()
    # The channel writer's mkstemp name: on a line of its own it is stripped even when
    # the temp folder holds a space, which a bare path in prose is not.
    picture = folder / "tmpab12cd34.png"
    picture.write_bytes(_PNG)

    blocks = build_prompt_blocks(f"look at {picture} please")

    assert [block["type"] for block in blocks] == ["text", "image"]
    assert base64.b64decode(blocks[1]["data"]) == _PNG
    assert strip_image_refs(f"look at this\n{picture}") == f"look at this\n{STRIPPED_IMAGE_MARKER}"
