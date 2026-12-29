"""A picture named on a nested bullet or a list item's continuation is a picture.

Indented code cannot interrupt a paragraph, so a line indented four columns right
after a list item's line is that item's content -- a nested bullet, a continuation
-- and every markdown reader (the dashboard's renderer included) shows it as a
bullet, not as code. The literal-text mask read every four-column line as code, so
a third-level bullet in the usual two-space nesting, or a second-level one in
four-space nesting, attached nothing: the model was sent the bare path with no
note, and a Bot's ``![chart](path)`` there stayed text in a channel reply. An
indented block that is not part of a list is still code, in the prompt builder,
the replay scrubber and the channel reader alike (``messaging.literal_markers``).
"""

from __future__ import annotations

import base64
import io
from pathlib import Path

import pytest
from image_destination_helpers import md_image_dest

from kiro_crew.acp.prompt_blocks import IMAGE_UNSUPPORTED_NOTE, build_prompt_blocks
from kiro_crew.image_refs import STRIPPED_IMAGE_MARKER, mask_literal_spans, strip_image_refs
from kiro_crew.messaging.outbound_files import (
    REASON_SENSITIVE,
    extract_local_refs,
    iter_local_refs,
    seam_carries_markup_debt,
)

# Smallest valid 1x1 PNG.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _png(tmp_path: Path, name: str = "login.png", width: int | None = None) -> Path:
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    if width is None:
        p.write_bytes(_PNG)
    else:
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (width, 1), (10, 20, 30)).save(buf, format="PNG")
        p.write_bytes(buf.getvalue())
    return p


def _image_blocks(text: str) -> int:
    return sum(1 for block in build_prompt_blocks(text) if block["type"] == "image")


_LIST_SHAPES = {
    "third-level-two-space": "Bugs:\n- Login\n  - mobile\n    - screenshot {p}\n",
    "nested-item-continuation": "- a\n  - b\n    screenshot {p}\n",
    "nested-item-continuation-crlf": "- a\r\n  - b\r\n    screenshot {p}\r\n",
    "second-level-four-space": "Bugs:\n- Login\n    - screenshot {p}\n",
    "ordered-continuation": "1. Open the page\n    The result: {p}\n",
    "ordered-nested": "1. Open the page\n    1. see {p}\n",
    "tab-nested": "- Login\n\t- screenshot {p}\n",
    "plus-marker": "+ added\n    {p}\n",
    "markdown-image-nested": "- Login\n    - ![screenshot]({d})\n",
    "after-a-nested-item-fence": "- a\n    - ~~~\n      x\n      ~~~\n- screenshot {p}\n",
    "tab-after-a-nested-marker": "- Login\n    -\tscreenshot {p}\n",
    "inner-item-on-a-nested-line": "- Login\n    - - screenshot {p}\n",
    "after-a-closed-three-space-fence": "   ```\nx\n   ```\n- a\n    - screenshot {p}\n",
    "after-a-code-fence-a-paragraph-ended-the-list": (
        "- a\n\npara\n\n    ```\n  - b\n      - screenshot {p}\n"
    ),
}

_STILL_CODE = {
    "code-after-blank": "Run:\n\n    open {p}\n",
    "tab-after-paragraph": "how to:\n\topen {p}",
    "list-inside-code": "Run:\n\n    - a\n    - {p}\n",
    "code-after-list-and-blank": "- Login\n\n    open {p}\n",
    "code-after-thematic-break": "* * *\n    open {p}\n",
    "code-after-fence-below-a-list": "- a\n```\nx\n```\n    open {p}\n",
    "code-after-heading-below-a-list": "- a\n# Steps\n    open {p}\n",
    "code-after-quote-below-a-list": "- a\n> note\n    open {p}\n",
    "backtick-fence-nested-in-a-list": "- a\n  - b\n    ```sh\n    open {p}\n    ```\n",
    "tilde-fence-nested-in-a-list": "- Step:\n    ~~~\n    open {p}\n    ~~~\n",
    "crlf-thematic-break-below-a-list": "- a\r\n* * *\r\n    open {p}\r\n",
    "heading-underline-is-not-a-list": "Title\n-\n    open {p}\n",
    "list-line-inside-a-nested-fence": "- a\n    ```\n  - c\n      open {p}\n    ```\n",
    "unclosed-nested-fence": "- a\n    ```\n  - c\n      open {p}\n",
    "tab-nested-fence": "- a\n\t```\n  - c\n      open {p}\n\t```\n",
    "fence-on-the-item-line": "- ```\n    open {p}\n  ```\n",
    "ordered-fence-on-the-item-line": "1. ```sh\n    open {p}\n   ```\n\nDone.\n",
    "item-that-starts-with-indented-code": "-     code\n      open {p}\n",
    "tilde-fence-on-a-nested-item": "- a\n    - ~~~\n      {p}\n      ~~~\n",
    "backtick-fence-on-a-nested-item": "- a\n    - ```\n      {p}\n      ```\n",
    "fence-on-a-nested-star-item": "* a\n    * ~~~\n      {p}\n      ~~~\n",
    "fence-on-a-nested-plus-item": "+ a\n    + ~~~\n      {p}\n      ~~~\n",
    "fence-on-a-nested-ordered-item": "1. a\n    1. ~~~\n       {p}\n       ~~~\n",
    "fence-on-an-eight-space-item": "- a\n    - b\n        - ~~~\n          {p}\n          ~~~\n",
    "unclosed-fence-on-a-nested-item": "- a\n    - ~~~\n      {p}\n",
    "fence-on-an-item-inside-a-nested-item": "- a\n    - - ~~~\n        {p}\n        ~~~\n",
    "fence-on-an-item-inside-an-item": "- - ~~~\n    {p}\n  ~~~\n",
    "nested-item-that-starts-with-indented-code": "- a\n    -     code\n          open {p}\n",
    "item-that-starts-with-indented-code-below-an-item": "- a\n-     code\n      open {p}\n",
    "tab-after-a-marker-opens-code": "- a\n-\t    code\n      open {p}\n",
    "two-tabs-after-a-marker-open-code": "- a\n-\t\tcode\n      open {p}\n",
    "nested-tab-after-a-marker-opens-code": "- a\n    -\t    code\n          open {p}\n",
    "inner-item-that-starts-with-indented-code": "- - x\n- -     code\n        open {p}\n",
    "nested-inner-item-that-starts-with-indented-code": "- a\n    - -     code\n          open {p}\n",
    "ordered-marker-and-five-spaces": "- a\n1)     code\n       open {p}\n",
    "nested-quote": "- a\n    > note\n    > open {p}\n",
    "fence-in-a-nested-quote": "- a\n    > ~~~\n    > {p}\n    > ~~~\n",
    "code-in-a-nested-quote": "- a\n    >     {p}\n",
    "code-after-a-nested-heading": "- a\n    # Steps\n    open {p}\n",
    "heading-on-the-item-line": "- # h\n      {p}\n",
    "thematic-break-on-the-item-line": "- * * *\n      {p}\n",
    "heading-on-an-ordered-item-line": "1) # h\n       {p}\n",
    "heading-on-a-nested-item-line": "- a\n    - # h\n          {p}\n",
    "empty-nested-item": "- a\n    -\n      {p}\n",
    "equals-underline-in-a-list": "- a\n  ===\n      {p}\n",
    "dash-underline-in-a-list": "- a\n  --\n      {p}\n",
    "nested-setext-underline": "- a\n    b\n    ===\n        {p}\n",
    "empty-star-item": "- a\n*\n      {p}\n",
    "empty-plus-item": "- a\n+\n      {p}\n",
    "empty-ordered-item": "- a\n1)\n       {p}\n",
    "empty-star-item-then-a-nested-bullet": "- a\n* \n      - {p}\n",
    "empty-star-item-crlf": "- a\r\n*\r\n      {p}\r\n",
    "empty-item-on-an-item-line": "- -\n        {p}\n",
    "empty-item-with-a-blank-on-an-item-line": "- - \n        {p}\n",
    "closer-at-four-columns": "```\n    ```\n- a\n    - {p}\n",
    "closer-at-five-columns": "```\n     ```\n- a\n    - {p}\n",
    "closer-at-six-columns": "```\n      ```\n- a\n    - {p}\n",
    "closer-at-eight-columns": "```\n        ```\n- a\n    - {p}\n",
    "tab-indented-closer": "```\n\t```\n- a\n    - {p}\n",
    "code-line-then-a-fence": "    ```\n  ~~~\n- a\n    - {p}\n",
    "code-line-at-five-then-a-fence": "     ```\n  ~~~\n- a\n    - {p}\n",
    "code-line-at-eight-then-a-fence": "        ```\n  ~~~\n- a\n    - {p}\n",
    "tab-code-line-then-a-fence": "\t```\n  ~~~\n- a\n    - {p}\n",
    "three-space-fence-stays-open": "   ```\n  ~~~\n- a\n    - {p}\n",
    "closer-four-past-the-item-content": "- ~~~\n  x\n      ~~~\n  - a\n      - {p}\n",
    "item-fence-ended-by-a-dedented-line": "- ~~~\ncode\n~~~\n- a\n    - {p}\n",
    "inner-item-fence-ended-by-a-dedented-line": "- - ~~~\ncode\n~~~\n- a\n    - {p}\n",
    "ordered-item-fence-ended-by-a-dedented-line": "1. ~~~\ncode\n~~~\n- a\n    - {p}\n",
    "dedented-fence-right-after-an-item-fence": "- ~~~\n~~~\n- a\n    - {p}\n",
    "item-fence-kept-open-at-the-content-column": "- ~~~\n  - a\n      - {p}\n",
    # A list run holding a fence, a blank line or indented code stays literal
    # whole, even where its picture renders: which lines are code there depends
    # on each item's content column.
    "after-a-closer-at-the-item-content": "- ~~~\n  x\n  ~~~\n- a\n    - screenshot {p}\n",
    "after-an-item-ends-a-fence-a-closer-four-past-left-open": (
        "- ~~~\n  x\n      ~~~\n- a\n    - screenshot {p}\n"
    ),
    "after-a-closer-three-past-the-item-content": (
        "- ~~~\n  x\n     ~~~\n- a\n    - screenshot {p}\n"
    ),
    "empty-item-then-a-tab-fence": "  - --\n-     \n\t~~~\n \t\n  1. - > q\n\t\t* {p}\n",
    "loose-list": "- a\n\n- b\n    - {p}\n",
    "after-a-top-level-html-comment": "* b\n<!-- c -->\n    - {p}\n",
    "after-a-top-level-processing-instruction": "- a\n<?p ?>\n    {p}\n",
    "after-a-top-level-cdata": "- a\n<![CDATA[x]]>\n    {p}\n",
    "after-a-top-level-declaration": "- a\n<!X>\n    {p}\n",
    "after-a-top-level-script": "- a\n<script>x</script>\n    {p}\n",
    "in-a-list-an-html-block-holds": '<a href="x">\n - a\n      * {p}\n',
    "in-a-pre-block-across-a-blank": "<pre>\n\n- a\n    - {p}\n</pre>\n",
    "after-html-at-a-nested-item-content-column": "- a\n  - b\n    <div>\n    {p}\n",
    "after-html-at-an-ordered-item-content-column": "10. item\n    <div>\n    {p}\n",
    "after-html-at-a-wide-item-content-column": "-   item\n    <div>\n    {p}\n",
    "after-html-on-an-item-line": "- <div>\n    {p}\n",
    "after-a-comment-on-an-ordered-item-line": "1. <!--\n    {p}\n",
    "after-a-link-tag-on-an-item-line": '- <a href="x">\n    {p}\n',
    "after-html-on-a-nested-item-line": "- a\n  - b\n    - <div>\n      {p}\n",
    "after-html-in-a-quote-on-an-item-line": "- > <div>\n      {p}\n",
    "after-a-lone-carriage-return": "- a\r  <div>\n    {p}\n",
    "after-a-lone-carriage-return-blank": "- a\r\r      x\n      {p}\n",
    "after-a-heading-in-a-quote-on-an-item-line": "- > # h\n      {p}\n",
    "after-a-break-in-a-quote-on-an-ordered-item-line": "1. > * * *\n        - {p}\n",
    "after-an-empty-quote-on-an-item-line": " - > \n\t\t{p}\n",
    "item-fence-after-a-blank": "- a\n\n    ```\n  - b\n      - {p}\n    ```\n",
    "item-fence-after-two-blanks": "- a\n\n\n    ```\n  - b\n      - {p}\n    ```\n",
    "ordered-item-fence-after-a-blank": "1. a\n\n    ```\n   - b\n       - {p}\n",
    "tab-item-fence-after-a-blank": "- a\n\n\t```\n  - b\n      - {p}\n",
    "code-fence-after-a-paragraph-ends-the-list": "- a\n\npara\n\n    ```\n  ~~~\n- b\n    - {p}\n",
}

#: One input of each kind the item-line and underline rules close, as a sealed
#: head and the tail a stream cut leaves after it.
_BLOCK_ENDS_THE_RUN = {
    "heading-on-the-item-line": ("- # h\n", "      {m}\n"),
    "empty-nested-item": ("- a\n    -\n", "      {m}\n"),
    "empty-star-item": ("- a\n*\n", "      {m}\n"),
}


@pytest.mark.parametrize("shape", sorted(_LIST_SHAPES))
def test_a_picture_in_list_content_is_attached(tmp_path: Path, shape: str) -> None:
    p = _png(tmp_path)
    text = _LIST_SHAPES[shape].format(p=p, d=md_image_dest(p))

    blocks = build_prompt_blocks(text)

    assert [b["type"] for b in blocks] == ["text", "image"]
    assert "[image: login.png]" in blocks[0]["text"]


def test_a_nested_picture_that_cannot_attach_is_noted(tmp_path: Path) -> None:
    p = _png(tmp_path)

    blocks = build_prompt_blocks(f"- Login\n    - screenshot {p}\n", agent_accepts_image=False)

    assert [b["type"] for b in blocks] == ["text"]
    assert IMAGE_UNSUPPORTED_NOTE in blocks[0]["text"]


@pytest.mark.parametrize("shape", sorted(_LIST_SHAPES))
def test_the_replay_scrubber_strips_what_the_builder_attaches(tmp_path: Path, shape: str) -> None:
    p = _png(tmp_path)
    text = _LIST_SHAPES[shape].format(p=p, d=md_image_dest(p))

    stripped = strip_image_refs(text)

    assert str(p) not in stripped
    assert STRIPPED_IMAGE_MARKER in stripped


@pytest.mark.parametrize("shape", sorted(_STILL_CODE))
def test_indented_code_outside_a_list_attaches_nothing(tmp_path: Path, shape: str) -> None:
    p = _png(tmp_path)
    text = _STILL_CODE[shape].format(p=p)

    assert build_prompt_blocks(text) == [{"type": "text", "text": text}]
    assert str(p) in strip_image_refs(text)


@pytest.mark.parametrize("steps", [3, 10, 20])
def test_every_nested_screenshot_of_a_task_reaches_the_model(tmp_path: Path, steps: int) -> None:
    # A Bot's task to a worker, written the way models write nested lists: each
    # step's screenshot sits on a third-level bullet (two-space nesting).
    lines = ["Repro steps:"]
    for i in range(steps):
        shot = _png(tmp_path, f"step{i}.png", width=i + 1)
        lines += [f"- Step {i}", "  - expected: no error", f"    - actual: {shot}"]

    assert _image_blocks("\n".join(lines)) == steps


def test_a_bot_reply_image_on_a_nested_bullet_is_a_reference(tmp_path: Path) -> None:
    # The same verdict decides which of a reply's images a channel uploads.
    d = md_image_dest(_png(tmp_path, "chart.png"))

    assert len(iter_local_refs(f"Results:\n- ![chart]({d})\n")) == 1
    assert len(iter_local_refs(f"Results:\n- Q3\n    - ![chart]({d})\n")) == 1
    assert len(iter_local_refs(f"+ added\n    ![chart]({d})\n")) == 1


@pytest.mark.parametrize("shape", sorted(_STILL_CODE))
def test_a_bot_reply_image_in_indented_code_is_literal(tmp_path: Path, shape: str) -> None:
    d = md_image_dest(_png(tmp_path, "chart.png"))
    text = _STILL_CODE[shape].replace("{p}", "![chart]({d})").format(d=d)

    assert iter_local_refs(text) == []


def test_an_image_in_a_nested_item_fence_is_not_uploaded(tmp_path: Path) -> None:
    d = md_image_dest(_png(tmp_path, "chart.png"))
    text = f"- a\n    - ~~~\n      ![x]({d})\n      ~~~\n"

    result = extract_local_refs(text, within_root=str(tmp_path))

    assert result.files == []
    assert result.rewritten_text == text
    after = f"{text}- ![chart]({d})\n"
    assert len(extract_local_refs(after, within_root=str(tmp_path)).files) == 1


def test_a_reply_image_in_a_list_run_holding_a_fence_is_literal(
    tmp_path: Path,
) -> None:
    d = md_image_dest(_png(tmp_path, "chart.png"))
    plain = f"- a\n    - ![chart]({d})\n"

    assert iter_local_refs(f"- ~~~\n  x\n     ~~~\n{plain}") == []
    assert len(iter_local_refs(f"~~~\nx\n~~~\n{plain}")) == 1


def test_a_nested_marker_naming_a_sensitive_path_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    secret = _png(tmp_path, ".aws/credentials.png")

    result = extract_local_refs(f"- Keys\n    - ![x]({md_image_dest(secret)})\n")

    assert result.files == []
    assert [r.reason for r in result.rejections] == [REASON_SENSITIVE]


class TestStreamSeam:
    """A sealed prefix must not change which tail markers the channel reads as real."""

    def test_a_mid_line_cut_that_makes_a_list_item_alone_degrades(self, tmp_path: Path) -> None:
        d = md_image_dest(_png(tmp_path, "chart.png"))
        head, tail = "x", f"1. a\n    ![chart]({d})\n"
        # The source reads the marker as indented code; the tail alone, as list content.
        assert iter_local_refs(head + tail) == []
        assert len(iter_local_refs(tail)) == 1

        assert seam_carries_markup_debt(head, tail) is True

    @pytest.mark.parametrize(
        "head, tail",
        [
            ("- a\n", "    - b\n"),
            ("- a\n", "plain line\n"),
            ("- a\n  - b\n", "- c\n    - d\n"),
        ],
        ids=["nested-bullet-tail", "plain-tail", "list-item-tail"],
    )
    def test_a_line_cut_inside_a_list_does_not_degrade(self, head: str, tail: str) -> None:
        assert seam_carries_markup_debt(head, tail) is False

    @pytest.mark.parametrize(
        "head, tail",
        [
            ("- a\n\n- b\n", "- c\n{m}\n"),
            ("- a\n\n", "- b\n- c\n{m}\n"),
            ("- a\n", "\n- b\n- c\n{m}\n"),
            ("<@123> look\n", "- c\n{m}\n"),
            ("- a\n  <@1> hi\n- b\n", "- c\n{m}\n"),
            ("- <@1> hi\n", "- c\n{m}\n"),
            ("a\rb\n", "- c\n{m}\n"),
        ],
        ids=[
            "loose-list",
            "cut-after-the-blank",
            "cut-before-the-blank",
            "mention-line",
            "mention-in-the-list",
            "mention-item",
            "lone-carriage-return",
        ],
    )
    def test_a_line_cut_after_a_source_that_keeps_no_list_content_does_not_degrade(
        self, tmp_path: Path, head: str, tail: str
    ) -> None:
        # The picture after the list uploads from the tail as it does from the source.
        tail = tail.format(m=f"![chart]({md_image_dest(_png(tmp_path, 'chart.png'))})")
        assert len(iter_local_refs(tail)) == 1
        assert len(iter_local_refs(head + tail)) == 1

        assert seam_carries_markup_debt(head, tail) is False

    @pytest.mark.parametrize(
        "head",
        ["- a\n\n- b\n", "<@123> look\n"],
        ids=["loose-list", "mention-line"],
    )
    def test_list_content_after_a_line_cut_uploads_from_the_tail(
        self, tmp_path: Path, head: str
    ) -> None:
        # CommonMark reads the indented picture as the item's content; only the
        # source's conservative reading keeps it literal, so the cut does not degrade.
        tail = f"- c\n    ![chart]({md_image_dest(_png(tmp_path, 'chart.png'))})\n"
        assert iter_local_refs(head + tail) == []
        assert len(iter_local_refs(tail)) == 1

        assert seam_carries_markup_debt(head, tail) is False

    @pytest.mark.parametrize(
        "head, tail",
        [("<@1> x", "- c\n    {m}\n"), ("<@1> hi\nx", "1. a\n    {m}\n")],
        ids=["cut-inside-a-mention-line", "mention-line-before-the-cut"],
    )
    def test_a_mid_line_cut_that_makes_a_list_item_degrades_beside_a_mention(
        self, tmp_path: Path, head: str, tail: str
    ) -> None:
        # The cut makes the tail's first line a list item the source line is not,
        # so the source reads the picture as code by list structure, mention or not.
        tail = tail.format(m=f"![chart]({md_image_dest(_png(tmp_path, 'chart.png'))})")
        assert iter_local_refs(head + tail) == []
        assert len(iter_local_refs(tail)) == 1

        assert seam_carries_markup_debt(head, tail) is True

    @pytest.mark.parametrize(
        "head",
        ["- a\n\n- b ", "<@123> look\n- b ", "a\rb\n- b "],
        ids=["loose-list", "mention-line", "lone-carriage-return"],
    )
    def test_a_mid_line_cut_into_a_source_that_keeps_no_list_content_does_not_degrade(
        self, tmp_path: Path, head: str
    ) -> None:
        # The picture after the list uploads from the tail as it does from the source.
        tail = f"- c\n![chart]({md_image_dest(_png(tmp_path, 'chart.png'))})\n"
        assert len(iter_local_refs(tail)) == 1
        assert len(iter_local_refs(head + tail)) == 1

        assert seam_carries_markup_debt(head, tail) is False

    @pytest.mark.parametrize("shape", sorted(_BLOCK_ENDS_THE_RUN))
    def test_a_cut_after_a_block_that_ends_the_run_does_not_degrade(
        self, tmp_path: Path, shape: str
    ) -> None:
        marker = f"![chart]({md_image_dest(_png(tmp_path, 'chart.png'))})"
        head, tail = (part.format(m=marker) for part in _BLOCK_ENDS_THE_RUN[shape])

        assert iter_local_refs(head + tail) == []
        assert seam_carries_markup_debt(head, tail) is False


@pytest.mark.parametrize("shape", sorted(_BLOCK_ENDS_THE_RUN))
def test_the_literal_mask_hides_a_path_after_a_block_that_ends_the_run(
    tmp_path: Path, shape: str
) -> None:
    p = _png(tmp_path)
    text = "".join(_BLOCK_ENDS_THE_RUN[shape]).format(m=p)

    assert str(p) not in mask_literal_spans(text)


@pytest.mark.parametrize(
    "line",
    [
        "- " * 8000 + "a",
        "- " * 8000 + "*",
        "- * " * 4000 + "a",
        "1. " * 5000 + "x",
        "- " + "\t" * 100_000 + "a",
    ],
    ids=["bullets", "bullets-then-a-break-character", "mixed-bullets", "ordered", "tab-run"],
)
def test_a_long_marker_chain_is_read_in_linear_time(
    line: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Counts the characters each pattern call may scan, not wall time.
    import re

    from kiro_crew.messaging import literal_markers

    scanned = [0]

    class _Counted:
        def __init__(self, pattern: re.Pattern[str]) -> None:
            self._pattern = pattern

        def _call(self, name: str, string: str, pos: int = 0, *rest: int) -> object:
            scanned[0] += len(string) - pos
            return getattr(self._pattern, name)(string, pos, *rest)

        def match(self, string: str, *rest: int) -> object:
            return self._call("match", string, *rest)

        def fullmatch(self, string: str, *rest: int) -> object:
            return self._call("fullmatch", string, *rest)

        def search(self, string: str, *rest: int) -> object:
            return self._call("search", string, *rest)

    for name, value in list(vars(literal_markers).items()):
        if isinstance(value, re.Pattern):
            monkeypatch.setattr(literal_markers, name, _Counted(value))
    text = line + "\n    /tmp/x.png\n"

    literal_markers.list_content_lines(text)

    # Each line is read whole a fixed number of times, about 20 on these lines.
    assert scanned[0] <= 40 * len(text)
