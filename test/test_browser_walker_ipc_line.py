"""The walker call fits the Browser Harness daemon's IPC line.

Every page call sends ``WALKER_SOURCE`` plus one method call as a CDP
``Runtime.evaluate``, and Harness writes that request as ONE JSON line to its
daemon (``browser_harness._ipc.request``), which reads it with asyncio's default
64 KiB line limit (``_ipc.serve`` -> ``start_unix_server``). A longer line fails
every walker call -- ``navigate`` times out and ``snapshot`` answers ``Separator
is found, but chunk is longer than limit`` -- so the walker's size is pinned here,
with room left for a call's own arguments.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew.browser_harness import html_read, media, ops, ops_walker

#: asyncio's default ``StreamReader`` limit, which the Harness daemon reads with.
HARNESS_LINE_LIMIT = 2**16
#: Kept free under the limit for a call's arguments: a ref or a short string. A
#: long ``paste`` can still pass the line inside its own cap.
ARGUMENT_ROOM = 8 * 1024


def _harness_line(expression: str, token: bool = False) -> bytes:
    """The bytes Harness writes for ``cdp("Runtime.evaluate", expression=...)``; with
    *token*, as on Windows, where ``_ipc.request`` adds the daemon's 64-hex token."""
    request: dict[str, object] = {
        "method": "Runtime.evaluate",
        "params": {
            "expression": expression,
            "contextId": 2**31 - 1,
            "returnByValue": True,
            "awaitPromise": True,
        },
        "session_id": "F" * 32,
    }
    if token:
        request["token"] = "f" * 64
    return (json.dumps(request) + "\n").encode()


def test_the_walker_call_leaves_room_under_the_harness_line_limit() -> None:
    line = _harness_line(f"{ops.WALKER_SOURCE}.snapshot()")
    assert len(line) <= HARNESS_LINE_LIMIT - ARGUMENT_ROOM, (
        f"the walker call is {len(line)} bytes on the daemon's IPC line; keep it at most "
        f"{HARNESS_LINE_LIMIT - ARGUMENT_ROOM} so every walker op still reaches the page"
    )


@pytest.mark.parametrize(
    ("path", "source"),
    [
        (ops.WALKER_PATH, ops.WALKER_SOURCE),
        (html_read.HTML_PATH, html_read.INSTALL),
        (media.MEDIA_PATH, media.INSTALL),
    ],
    ids=["walker", "html reader", "media"],
)
def test_dropping_comment_lines_and_indents_cannot_change_the_walker(
    path: Path, source: str
) -> None:
    # Only text that spans lines (a template, a `\` continuation, a block comment)
    # could hold a `//` line or an indent that matters; ASCII keeps `splitlines()`
    # and `strip()` to plain newlines and spaces.
    walker = path.read_text(encoding="utf-8")
    assert walker.isascii(), f"{path.name}: keep it ASCII (use \\u escapes)"
    for number, line in enumerate(walker.splitlines(), 1):
        assert line.count("`") % 2 == 0, f"{path.name}:{number}: multi-line template"
        assert not line.endswith("\\"), f"{path.name}:{number}: string continued by \\"
        assert "/*" not in line or "*/" in line, f"{path.name}:{number}: block comment"
    # Joining keeps every character but the line ends, and only where one means nothing,
    # so never after a line with a comment or after one that could end a statement. In a
    # line, only a space beside a sign goes, and never one in a string or a pattern.
    kept = [line.strip() for line in walker.splitlines()]
    kept = [line for line in kept if line and not line.startswith("//")]
    plain = kept
    kept = [ops_walker._tight(line) for line in kept]
    strings = lambda line: line.split('"')[1::2]  # noqa: E731
    for line, tight in zip(plain, kept, strict=True):
        assert tight.replace(" ", "") == line.replace(" ", ""), line
        assert strings(tight) == strings(line), line
        assert tight == line or not set("/'`\\") & set(line), line
    assert "".join(kept) == source.replace("\n", "")
    at = 0
    for line, following in zip(kept, kept[1:]):
        at += len(line)
        if source[at] == "\n":
            at += 1
        else:
            assert "//" not in line and (line[-1] in "{;,(&|?:=" or following[0] in "})?:&|."), line
    assert not any(line.startswith(("//", " ", "\t")) or not line for line in source.split("\n"))


def test_the_html_reader_and_the_media_half_go_apart_and_each_line_leaves_the_room() -> None:
    assert "function readHtml(" not in ops.WALKER_SOURCE
    assert html_read.INSTALL.count("function readHtml(") == 1
    assert "function mediaEnds(" not in ops.WALKER_SOURCE
    assert media.INSTALL.count("function mediaEnds(") == 1
    parts = (html_read.INSTALL, media.INSTALL)
    for expression in (f'{ops.WALKER_SOURCE}.read("e12345", "html")', *parts):
        line = _harness_line(expression, token=True)
        assert len(line) <= HARNESS_LINE_LIMIT - ARGUMENT_ROOM, (len(line), expression[-40:])
