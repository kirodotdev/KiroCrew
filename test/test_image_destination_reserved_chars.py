"""A picture whose path holds ``#``, ``?`` or ``%`` is read back as that exact file.

Crew wraps such a path in ``<...>`` when it writes the markdown (the dashboard's
``mdImageDest`` and ``chat_attachments._encode_destination``), and writes ``%`` as
``%25`` inside the wrap. A wrapped destination with no URL scheme is therefore a path:
the backend readers decode it once and keep its ``#`` and ``?``, as the dashboard's
``ImgWithFallback`` does. A bare destination and a real URL keep their old reading.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from image_destination_helpers import md_image_dest

from kiro_crew import image_artifacts
from kiro_crew.chat_attachments import attachments_dir, persist_inline_images
from kiro_crew.dashboard.chat_history_search import row_files, row_images, row_videos
from kiro_crew.messaging.outbound_files import (
    REASON_SENSITIVE,
    extract_local_refs,
    iter_local_refs,
    local_destination,
    md_destination,
    strip_url_syntax,
)

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

#: Folder names a real path can hold. ``?`` is not a legal file-name character on
#: Windows, so those names run on POSIX only.
_FOLDERS = [
    pytest.param("C#", id="hash"),
    pytest.param(
        "q?x",
        id="question",
        marks=pytest.mark.skipif(os.name == "nt", reason="? is not a Windows file-name character"),
    ),
    pytest.param("a%b", id="percent"),
    pytest.param(
        "m#?%n",
        id="all-three",
        marks=pytest.mark.skipif(os.name == "nt", reason="? is not a Windows file-name character"),
    ),
    pytest.param("x%23y", id="already-encoded-name"),
    pytest.param("a %b#c", id="space-percent-hash"),
]


def _png(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_PNG)
    return path


def _resolved(markup: str) -> Path | None:
    refs = iter_local_refs(markup)
    assert len(refs) == 1, refs
    return local_destination(refs[0].dest)


@pytest.mark.parametrize("folder", _FOLDERS)
def test_the_backend_writer_round_trips_through_every_backend_reader(
    tmp_path: Path, folder: str
) -> None:
    source = _png(tmp_path / folder / "shot.png")
    markup = f"![i]({md_image_dest(source)})"

    assert markup.startswith("![i](<"), markup
    assert _resolved(markup) == source
    result = extract_local_refs(markup)
    assert [f.path for f in result.files] == [str(source)], result.rejections
    assert result.files[0].data == _PNG


@pytest.mark.parametrize("folder", _FOLDERS)
def test_the_dashboard_writer_form_resolves_to_the_file(tmp_path: Path, folder: str) -> None:
    """``mdImageDest`` escapes ``%`` to ``%25`` and leaves ``#`` and ``?`` as written."""
    source = _png(tmp_path / folder / "shot.png")
    dest = str(source).replace("\\", "/").replace("%", "%25")

    assert _resolved(f"![i](<{dest}>)") == source


@pytest.mark.parametrize("folder", _FOLDERS)
def test_a_stored_copy_keeps_naming_the_file(tmp_path: Path, folder: str) -> None:
    """The attachment rewrite writes a destination the readers resolve to the copy."""
    source = _png(tmp_path / "scratch" / "shot.png")
    sessions = tmp_path / folder / "sessions"
    sessions.mkdir(parents=True)

    out = persist_inline_images(f"![i]({md_image_dest(source)})", sessions_dir=sessions, stem="s1")

    stored = list(attachments_dir(sessions, "s1").iterdir())
    assert len(stored) == 1
    assert _resolved(out) == stored[0]


def test_a_bare_and_a_wrapped_spelling_of_one_text_keep_their_own_files(tmp_path: Path) -> None:
    """Bare `x.png#y.png` names `x.png` and wrapped names the whole name: two copies, not one."""
    bare_target = _png(tmp_path / "chart.png")
    hashed = tmp_path / "chart.png#other.png"
    hashed.write_bytes(_PNG + b"other")
    text = hashed.as_posix()
    sessions = tmp_path / "sessions"
    sessions.mkdir()

    out = persist_inline_images(f"![a]({text}) ![b](<{text}>)", sessions_dir=sessions, stem="s1")

    copies = [local_destination(ref.dest) for ref in iter_local_refs(out)]
    assert all(
        copy is not None and copy.parent == attachments_dir(sessions, "s1") for copy in copies
    )
    assert [copy.read_bytes() for copy in copies if copy] == [
        bare_target.read_bytes(),
        hashed.read_bytes(),
    ]


def test_history_search_counts_a_bare_and_a_wrapped_video_spelling_as_two(tmp_path: Path) -> None:
    hashed = tmp_path / "clip.mp4#take2.mp4"
    text = hashed.as_posix()
    msg = {"role": "assistant", "content": f"![a]({text}) ![b](<{text}>) ![c]({text})"}

    videos = row_videos(msg, [])

    assert [local_destination(video) for video in videos] == [tmp_path / "clip.mp4", hashed]


@pytest.mark.parametrize("folder", [*_FOLDERS, pytest.param("plain", id="plain")])
def test_history_search_shows_an_attached_picture_by_its_raw_path(
    tmp_path: Path, folder: str
) -> None:
    """A message's attached files are raw paths, not markdown destinations."""
    source = _png(tmp_path / folder / "shot.png")
    listed = {"role": "user", "content": "look", "meta": {"files": [str(source)]}}
    marked = {"role": "user", "content": f"look\n[attached_file 1] {source}"}

    assert row_images(listed, row_files(listed)) == [str(source)]
    if " " not in str(source):
        # A marker's path ends at the first space, as the chat reads it.
        assert row_images(marked, row_files(marked)) == [str(source)]


@pytest.mark.parametrize(
    "attached",
    [
        pytest.param("https://example.com/shot.png", id="https"),
        pytest.param("http://example.com/a#b/shot.png", id="http-with-hash"),
        pytest.param("data:image/png;base64,AAAA.png", id="data"),
        pytest.param("relative/shot.png", id="relative"),
    ],
)
def test_history_search_never_shows_an_attached_link_as_a_picture(attached: str) -> None:
    msg = {"role": "user", "content": "look", "meta": {"files": [attached]}}

    assert row_images(msg, row_files(msg)) == []


@pytest.mark.parametrize("folder", _FOLDERS)
def test_the_image_artifact_reader_finds_the_file(tmp_path: Path, folder: str) -> None:
    source = _png(tmp_path / folder / "shot.png")
    dest = md_destination(f"{md_image_dest(source)})")

    assert dest is not None
    assert image_artifacts._mime_for_path(dest) == "image/png"
    assert image_artifacts._local_file(dest) == source


def test_the_writer_escapes_percent_inside_an_existing_wrap() -> None:
    assert md_image_dest("/d/a%b c/x.png", angle_wrapped=True) == "/d/a%25b c/x.png"


@pytest.mark.parametrize(
    ("path", "written"),
    [
        ("/d/C#/x.png", "</d/C#/x.png>"),
        ("/d/q?x/x.png", "</d/q?x/x.png>"),
        ("/d/a%b/x.png", "</d/a%25b/x.png>"),
        ("/d/x%23y/x.png", "</d/x%2523y/x.png>"),
        ("/d/plain/x.png", "/d/plain/x.png"),
    ],
)
def test_the_writer_wraps_a_path_holding_a_reserved_character(path: str, written: str) -> None:
    assert md_image_dest(path) == written


def test_a_decoded_sensitive_path_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _png(tmp_path / ".aws" / "shot.png")

    result = extract_local_refs("![i](<~/%2Eaws/shot.png>)")

    assert result.files == []
    assert [r.reason for r in result.rejections] == [REASON_SENSITIVE]


def test_a_wrapped_percent_that_is_not_an_escape_names_the_file(tmp_path: Path) -> None:
    """A wrap the backend writer wrote before it encoded ``%`` still resolves."""
    source = _png(tmp_path / "my dir" / "50% off.png")

    assert _resolved(f"![i](<{source.as_posix()}>)") == source


def test_a_wrapped_windows_drive_path_keeps_its_hash() -> None:
    dest = md_destination("<C:/Users/me/C%23/a%25b/shot.png>)")
    assert strip_url_syntax(dest or "") == "C:/Users/me/C#/a%b/shot.png"


@pytest.mark.parametrize(
    ("markup_dest", "local"),
    [
        # A bare destination still drops URL syntax and is never decoded.
        ("/tmp/a.png#frag", "/tmp/a.png"),
        ("/tmp/a.png?v=2", "/tmp/a.png"),
        ("/tmp/a%25b.png", "/tmp/a%25b.png"),
        ("/tmp/photo%20copy.png", "/tmp/photo%20copy.png"),
        # A file URI keeps its own reading, wrapped or not.
        ("<file:///tmp/a%20b.png?v=2#top>", "/tmp/a%20b.png"),
        # A wrap that is not valid percent-encoding is kept as written.
        ("</tmp/a%zz.png>", "/tmp/a%zz.png"),
        ("</tmp/a%00b.png>", "/tmp/a%00b.png"),
    ],
)
def test_bare_destinations_and_urls_keep_their_reading(markup_dest: str, local: str) -> None:
    dest = md_destination(f"{markup_dest})")
    assert strip_url_syntax(dest or "") == local


def test_a_wrapped_remote_url_is_left_as_written() -> None:
    url = "https://example.com/a%20b.png?x=1#y"
    assert md_destination(f"<{url}>)") == url
