"""A picture named after an earlier path-like word on the same line is attached.

The path grammar admits a space inside a path (``Screen Shot 2024.png``), so in
``Repo at /work/proj. The design is at /tmp/a.png`` it matches ONE span from
``/work`` to ``.png``. When that span is not read whole, the builder reads the
span's last token if that token is a path on its own -- the reference the replay
scrubber replaces in history -- through the same gates: the picture is attached,
or gets its note. A span that is a file is still read whole, and a path that
names no file gets no note.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kiro_crew import image_refs
from kiro_crew.acp import prompt_blocks
from kiro_crew.acp.prompt_blocks import IMAGE_UNSUPPORTED_NOTE, build_prompt_blocks

#: The spans below are the POSIX grammar's. On Windows a path starts at a drive
#: letter or a share, so prose before it does not join it into one span.
_POSIX_SPANS = pytest.mark.skipif(os.name == "nt", reason="POSIX path grammar")


def _png(path: Path, rgb: tuple[int, int, int] = (200, 30, 30)) -> Path:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (24, 24), rgb).save(path, format="PNG")
    return path


def _image_count(blocks: list[dict]) -> int:
    return sum(1 for b in blocks if b.get("type") == "image")


def _probes(monkeypatch) -> list[str]:
    """Every path ``Path.is_file`` is asked about, in order."""
    probed: list[str] = []
    real_is_file = Path.is_file

    def spy(self):  # type: ignore[no-untyped-def]
        probed.append(str(self))
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", spy)
    return probed


@pytest.mark.parametrize(
    "template",
    [
        # A conductor's task: the repo first, then the mock-up.
        "Repo at {d}/proj. The design is at {p}",
        "Run {d}/bin/tool and compare the output with {p}",
        "Work in {d}/my dir and look at {p}",
        "In {d}/proj\tsee {p}",
        # A lone slash in prose earlier on the line.
        "a / b then {p}",
        # The path written inside an opening bracket.
        "Repo at {d}/proj (see {p})",
        # A word too long to be a file name earlier on the line.
        pytest.param("see /" + "x" * 256 + " and {p}", id="a word over 255 characters"),
    ],
)
def test_the_picture_after_an_earlier_path_word_is_attached(tmp_path, template):
    picture = _png(tmp_path / "shots" / "mock.png")
    message = template.format(d=tmp_path, p=picture)

    blocks = build_prompt_blocks(message)

    assert _image_count(blocks) == 1
    assert blocks[0]["text"] == message.replace(str(picture), f"[image: mock.png] {picture}")


def test_both_pictures_after_an_earlier_path_word_are_attached(tmp_path):
    first = _png(tmp_path / "a.png")
    second = _png(tmp_path / "b.png", (1, 2, 3))

    blocks = build_prompt_blocks(f"In {tmp_path}/proj compare {first} and {second}")

    assert _image_count(blocks) == 2
    assert blocks[0]["text"] == (
        f"In {tmp_path}/proj compare [image: a.png] {first} and [image: b.png] {second}"
    )


def test_an_agent_that_takes_no_images_is_told_the_picture_is_not_attached(tmp_path):
    picture = _png(tmp_path / "mock.png")
    message = f"Repo at {tmp_path}/proj. The design is at {picture}"

    blocks = build_prompt_blocks(message, agent_accepts_image=False)

    assert _image_count(blocks) == 0
    assert blocks[0]["text"] == f"{message} {IMAGE_UNSUPPORTED_NOTE}"


@_POSIX_SPANS
@pytest.mark.parametrize(
    ("text", "expected"),
    [(None, "look at [image: c.png] {whole} please"), (b"text", "look at {whole} please")],
    ids=["a picture", "text"],
)
def test_a_spaced_name_that_is_a_file_is_still_read_whole(tmp_path, text, expected):
    # The whole span wins when it is a file, picture or not, though its last
    # token names a picture: "<tmp>/x <tmp>/c.png" is not cut to "<tmp>/c.png".
    last = _png(tmp_path / "c.png", (1, 2, 3))
    whole = _png(tmp_path / "x " / str(tmp_path).lstrip("/") / "c.png")
    if text is not None:
        whole.write_bytes(text)
    assert str(whole) == f"{tmp_path}/x {last}"

    blocks = build_prompt_blocks(f"look at {whole} please")

    assert _image_count(blocks) == expected.count("[image:")
    assert blocks[0]["text"] == expected.format(whole=whole)


def test_a_repeated_sentence_attaches_its_picture_once(tmp_path):
    picture = _png(tmp_path / "mock.png")
    line = f"Repo at {tmp_path}/proj. The design is at {picture}"
    message = f"{line}\n{line}"

    blocks = build_prompt_blocks(message)

    assert _image_count(blocks) == 1
    marked = line.replace(str(picture), f"[image: mock.png] {picture}")
    assert blocks[0]["text"] == f"{marked}\n{marked}"


@pytest.mark.parametrize(
    "template",
    [
        "check {d}/logs and tell me why logo.png is broken",
        "check {d}/logs and tell me why {d}/logo.png is broken",
    ],
)
def test_prose_with_no_readable_picture_is_left_as_written(tmp_path, template):
    message = template.format(d=tmp_path)

    blocks = build_prompt_blocks(message)

    assert _image_count(blocks) == 0
    assert blocks[0]["text"] == message


@_POSIX_SPANS
def test_a_picture_path_inside_a_longer_word_is_not_read_as_the_reference(tmp_path):
    # "old (copy)<tmp>/shot.png" is one name that does not exist; the picture
    # whose path ends it is a different file, and the person did not name it.
    _png(tmp_path / "shot.png")
    message = f"look at {tmp_path}/old (copy){tmp_path}/shot.png"

    blocks = build_prompt_blocks(message)

    assert _image_count(blocks) == 0
    assert blocks[0]["text"] == message


@_POSIX_SPANS
def test_a_line_of_path_words_probes_the_span_and_its_last_token(tmp_path, monkeypatch):
    picture = _png(tmp_path / "mock.png")
    words = " ".join(f"/w{i}" for i in range(40))
    probed = _probes(monkeypatch)
    build_prompt_blocks(f"go {picture}")
    alone = probed.count(str(picture))
    probed.clear()

    blocks = build_prompt_blocks(f"go {words} {picture}")

    assert _image_count(blocks) == 1
    # The words cost the span's one probe, not one each, and the picture costs
    # what it costs when it is named alone.
    assert [path for path in probed if path.startswith("/w")] == [f"{words} {picture}"]
    assert probed.count(str(picture)) == alone


class _NtOs:
    """``os`` as ``prompt_blocks`` reads it on Windows, so its probe gates run here."""

    name = "nt"

    def __getattr__(self, attr):
        return getattr(os, attr)


def _windows_grammar_and_gates(monkeypatch) -> list[str]:
    """Run the Windows grammar and probe gates; return, in order, every path the
    linked-ancestor screen, the link check or ``Path.is_file`` is handed."""
    # The builder and last_token_path_start each read their own module's name.
    for module in (prompt_blocks, image_refs):
        monkeypatch.setattr(module, "_PATH_RE", image_refs._WINDOWS_PATH_RE)
    monkeypatch.setattr(prompt_blocks, "os", _NtOs())
    touched = _probes(monkeypatch)
    real_is_link = prompt_blocks.is_link_or_junction

    def screen(path):  # type: ignore[no-untyped-def]
        # Its callers run it on Windows only; nothing here is a link.
        touched.append(str(path))
        return path

    def is_link(path):  # type: ignore[no-untyped-def]
        touched.append(str(path))
        return real_is_link(path)

    monkeypatch.setattr(prompt_blocks, "screen_windows_linked_ancestors", screen)
    monkeypatch.setattr(prompt_blocks, "is_link_or_junction", is_link)
    return touched


_SIMULATED_WINDOWS = pytest.mark.skipif(
    os.name == "nt",
    reason="simulates the Windows path grammar and probe gates on POSIX, where the "
    "shares spelled here are local names; on Windows they name network hosts",
)


@_SIMULATED_WINDOWS
@pytest.mark.parametrize("share", ["//blocked/share/project", r"\\blocked\share\project"])
def test_a_refused_share_does_not_hide_the_picture_after_it(tmp_path, monkeypatch, share):
    # A roaming profile: the data home is itself a share. Linux opens
    # "//tmp/..." as "/tmp/...", so the picture is read for real.
    home = "/" + str(tmp_path / "home")
    _png(tmp_path / "home" / "uploads" / "mock.png")
    picture = f"{home}/uploads/mock.png"
    monkeypatch.setattr("kiro_crew.config.paths.peek_data_home", lambda: Path(home))
    touched = _windows_grammar_and_gates(monkeypatch)
    message = f"Repo at {share} then see {picture}"

    blocks = build_prompt_blocks(message)

    assert _image_count(blocks) == 1
    assert blocks[0]["text"] == message.replace(picture, f"[image: mock.png] {picture}")
    # Every probe goes to the picture, so the share reaches none, however spelled.
    assert touched and all(path == picture for path in touched), touched


@_SIMULATED_WINDOWS
@pytest.mark.parametrize(
    ("message", "drive"),
    [
        ("Repo at C:/work/proj then see //blocked/share/mock.png", "C:/work/"),
        (r"Repo at C:\work\proj then see \\blocked\share\mock.png", "C:\\work\\"),
    ],
)
def test_a_share_the_gate_refuses_is_not_probed_as_a_last_token(monkeypatch, message, drive):
    # A drive path, then a picture on a share: in the Windows grammar one span
    # (the POSIX grammar has no such span, only the share alone), probed whole
    # and naming no file. Its last token is a share like any other, so the UNC
    # gate refuses it before any probe: every probe goes to the drive span.
    touched = _windows_grammar_and_gates(monkeypatch)

    blocks = build_prompt_blocks(message)

    assert _image_count(blocks) == 0
    assert blocks[0]["text"] == message
    assert touched and all(path.startswith(drive) for path in touched), touched


@pytest.mark.parametrize(
    "span",
    [
        r"\\host\share\proj then see \\host\share\shot.png",
        "//host/share/proj then see //host/share/shot.png",
    ],
)
def test_the_windows_grammar_finds_the_last_token_of_a_share_span(monkeypatch, span):
    monkeypatch.setattr(image_refs, "_PATH_RE", image_refs._WINDOWS_PATH_RE)
    text = f"Repo at {span} please"
    start = text.index(span)
    matches = [match.span(1) for match in image_refs._WINDOWS_PATH_RE.finditer(text)]
    assert matches == [(start, start + len(span))]

    last = image_refs.last_token_path_start(text, start, start + len(span))

    assert last == start + span.rindex(" ") + 1
