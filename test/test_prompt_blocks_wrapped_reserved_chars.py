"""A picture written as a wrapped markdown destination is read whole.

Inside ``](<...>)`` every writer puts a path holding ``#``, ``?`` or ``%``, with
``%`` written as ``%25``, and every destination reader takes the wrap as the
whole path, percent-decoded once. The prompt builder reads it the same way, so a
picture under ``C#/``, ``q?x/`` or ``a%b/`` becomes an image block. The path
grammar ends a token at each of those characters, so a bare path holding one is
still cut there and attaches nothing.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kiro_crew.acp.prompt_blocks import build_prompt_blocks

_NO_QUESTION_MARK_NAMES = pytest.mark.skipif(os.name == "nt", reason="Windows names refuse '?'")

_FOLDERS = [
    pytest.param("plain", id="plain"),
    pytest.param("C#", id="hash"),
    pytest.param("q?x", id="question", marks=_NO_QUESTION_MARK_NAMES),
    pytest.param("a%b", id="percent"),
]


def _png(path: Path) -> Path:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (24, 24), (200, 30, 30)).save(path, format="PNG")
    return path


def _image_count(blocks: list[dict]) -> int:
    return sum(1 for b in blocks if b.get("type") == "image")


def _wrapped(path: Path) -> str:
    """The destination as ``chat_attachments._encode_destination`` writes it."""
    return str(path).replace("%", "%25")


@pytest.mark.parametrize("folder", _FOLDERS)
def test_a_wrapped_destination_becomes_an_image_block(tmp_path: Path, folder: str) -> None:
    picture = _png(tmp_path / folder / "shot.png")
    written = _wrapped(picture)

    blocks = build_prompt_blocks(f"look at ![shot](<{written}>) please")

    assert _image_count(blocks) == 1
    assert f"](<[image: shot.png] {written}>)" in blocks[0]["text"]


@pytest.mark.parametrize("folder", _FOLDERS)
def test_a_wrapped_destination_with_a_title_becomes_an_image_block(
    tmp_path: Path, folder: str
) -> None:
    picture = _png(tmp_path / folder / "shot.png")

    blocks = build_prompt_blocks(f'![shot](<{_wrapped(picture)}> "the title")')

    assert _image_count(blocks) == 1


def test_a_bare_plain_path_becomes_an_image_block(tmp_path: Path) -> None:
    picture = _png(tmp_path / "plain" / "shot.png")

    assert _image_count(build_prompt_blocks(f"look at {picture} please")) == 1


@pytest.mark.parametrize("folder", [p for p in _FOLDERS if p.id != "plain"])
def test_a_bare_path_is_still_cut_at_the_reserved_character(tmp_path: Path, folder: str) -> None:
    picture = _png(tmp_path / folder / "shot.png")
    message = f"look at {picture} please"

    blocks = build_prompt_blocks(message)

    assert _image_count(blocks) == 0
    assert blocks[0]["text"] == message


@pytest.mark.skipif(os.name == "nt", reason="POSIX path grammar")
def test_a_path_inside_a_wrapped_destination_is_not_a_reference_of_its_own(
    tmp_path: Path,
) -> None:
    # The grammar alone reads the tail after the ``#`` as a path, and that tail
    # names a real picture. The wrap names a file that does not exist.
    other = _png(tmp_path / "other.png")
    message = f"![shot](<{tmp_path}/C#{other}>)"

    blocks = build_prompt_blocks(message)

    assert _image_count(blocks) == 0
    assert blocks[0]["text"] == message


@pytest.mark.parametrize(
    "template",
    [
        # The replay scrubber reads image links only, so a plain link that
        # attached a picture would leave it named in history.
        pytest.param("[see](<{p}>)", id="plain-link"),
        # No writer puts a blank inside the wrap.
        pytest.param("![see](< {p} >)", id="blanks-in-wrap"),
    ],
)
def test_only_an_image_link_wrapped_as_writers_emit_it_is_read_whole(
    tmp_path: Path, template: str
) -> None:
    picture = _png(tmp_path / "C#" / "shot.png")
    message = template.format(p=picture)

    blocks = build_prompt_blocks(message)

    assert _image_count(blocks) == 0
    assert blocks[0]["text"] == message


def test_the_replay_scrubber_removes_what_the_builder_attached(tmp_path: Path) -> None:
    from kiro_crew.image_refs import STRIPPED_IMAGE_MARKER, strip_image_refs

    picture = _png(tmp_path / "C#" / "shot.png")
    message = f"see ![shot](<{picture}>) ok"

    assert _image_count(build_prompt_blocks(message)) == 1
    assert strip_image_refs(message) == f"see {STRIPPED_IMAGE_MARKER} ok"


def test_a_kept_out_wrapped_picture_gets_its_note_after_the_link(tmp_path: Path) -> None:
    picture = _png(tmp_path / "C#" / "shot.png")
    message = f"![shot](<{picture}>)"

    blocks = build_prompt_blocks(message, agent_accepts_image=False)

    assert _image_count(blocks) == 0
    assert blocks[0]["text"].startswith(f"{message} [image not attached:")


def test_a_wrapped_remote_or_relative_destination_attaches_nothing(tmp_path: Path) -> None:
    _png(tmp_path / "shot.png")
    message = "![a](<https://example.com/C#/shot.png>) ![b](<shot.png>)"

    blocks = build_prompt_blocks(message)

    assert _image_count(blocks) == 0
    assert blocks[0]["text"] == message


def test_an_opener_inside_a_kept_wrap_is_part_of_its_name_not_a_second_span():
    from kiro_crew.acp.prompt_blocks import _wrapped_destinations

    found = _wrapped_destinations("![a](</p/![b](</q/c.png>).png>)")

    assert found == {(6, 23): "/p/![b](</q/c.png"}
