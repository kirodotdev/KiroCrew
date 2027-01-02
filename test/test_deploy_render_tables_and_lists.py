"""A published markdown page keeps pipe tables and numbered lists (deploy/render.py).

The dashboard shows a markdown artifact's GFM pipe tables as tables and its ``1.``
lines as a numbered list, and the page's own stylesheet styles ``table``, ``th``
and ``td``. ``render_standalone`` must publish the same blocks, not one run-on
paragraph, and leave every other input as it renders it today.
"""

from __future__ import annotations

from kiro_crew.deploy import render
from kiro_crew.deploy.render import render_standalone
from kiro_crew.deploy.scan import is_credential_finding, scan_content
from kiro_crew.testing.synthetic_credentials import aws_secret, github_classic

TABLE = (
    "| Step | Owner | Due |\n|------|-------|-----|\n| Tag | Ana | Mon |\n| Build | Raj | Tue |\n"
)
STEPS = "Steps to ship:\n\n1. Tag the release\n2. Build the wheel\n3. Publish the notes\n"


def _body(page: str) -> str:
    return page.split("<body>\n", 1)[1].split("\n</body>", 1)[0]


def _md(text: str) -> str:
    return _body(render_standalone("markdown", text))


def _table(head: list[str], *rows: list[str]) -> str:
    cells = "".join(f"<th>{c}</th>" for c in head)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    return f"<table><thead><tr>{cells}</tr></thead><tbody>{body}</tbody></table>"


class TestPipeTables:
    def test_a_pipe_table_is_published_as_a_table(self):
        body = _body(render_standalone("markdown", "Plan:\n\n" + TABLE, title="Plan"))
        expected = _table(["Step", "Owner", "Due"], ["Tag", "Ana", "Mon"], ["Build", "Raj", "Tue"])
        assert body == "<p>Plan:</p>\n" + expected

    def test_a_table_without_outer_pipes_and_with_alignment_is_a_table(self):
        assert _md("a | b\n--- | :---:\n1 | 2\n") == _table(["a", "b"], ["1", "2"])

    def test_an_escaped_pipe_stays_in_its_cell_and_no_cell_is_dropped(self):
        body = _md("| a | b |\n|---|---|\n| x \\| y |\n| 1 | 2 | 3 |\n")
        assert body == _table(["a", "b"], ["x | y", ""], ["1", "2", "3"])

    def test_a_pipe_after_an_escaped_backslash_ends_its_cell(self):
        assert _md("| a | b |\n|---|---|\n|C:\\\\|ready|\n") == _table(
            ["a", "b"], ["C:\\\\", "ready"]
        )

    def test_a_cell_keeps_the_inline_escaping_and_links(self):
        body = _md("| a |\n|---|\n| <script>x</script> **b** [l](https://e.com) |\n")
        cell = '&lt;script&gt;x&lt;/script&gt; <strong>b</strong> <a href="https://e.com">l</a>'
        assert body == _table(["a"], [cell])
        assert "<script>" not in body

    def test_a_table_interrupts_a_paragraph_and_takes_the_lines_after_it_as_rows(self):
        body = _md("Intro\n| a |\n|---|\n| 1 |\nafter\n\nnext\n")
        assert body == "<p>Intro</p>" + _table(["a"], ["1"], ["after"]) + "\n<p>next</p>"

    def test_a_table_ends_where_another_block_starts(self):
        rows = "| a |\n|---|\n| 1 |\n"
        assert _md(rows + "# H | x\n") == _table(["a"], ["1"]) + "\n<h1>H | x</h1>"
        assert _md(rows + "- x | y\n") == _table(["a"], ["1"]) + "\n<ul>\n<li>x | y</li>\n</ul>"
        assert _md(rows + "```py|\nx\n```\nafter\n") == (
            _table(["a"], ["1"]) + "\n<pre><code>\nx\n</code></pre>\n<p>after</p>"
        )
        assert _md(rows + "---\nResult: pass | retest required\n") == (
            _table(["a"], ["1"]) + "<p>--- Result: pass | retest required</p>"
        )

    def test_a_table_stops_padding_short_rows_at_the_cell_budget(self):
        width = 300
        kept = render._MAX_PADDED_CELLS // (width - 1)
        rows = kept + 5
        md = "|" + "|".join("h" * width) + "|\n|" + "|".join("-" * width) + "|\n" + "| x |\n" * rows
        body = _md(md + "\n| a | b |\n|---|---|\n| 1 | 2 |\n")
        assert body.count("<tr>") == kept + 3
        assert body.count("<td>") == kept * width + 2
        tail = "</tbody></table><p>" + " ".join(["| x |"] * 5) + "</p>\n"
        assert body.endswith(tail + _table(["a", "b"], ["1", "2"]))

    def test_a_table_right_after_a_bullet_list_closes_the_list(self):
        assert _md("- item\n| a |\n|---|\n| 1 |\n") == (
            "<ul>\n<li>item</li>\n</ul>\n" + _table(["a"], ["1"])
        )

    def test_a_table_right_after_a_numbered_list_closes_it_as_an_ordered_list(self):
        body = _md("1. a\n2. b\n| x | y |\n|---|---|\n| 1 | 2 |\n")
        assert body == "<ol><li>a</li><li>b</li></ol>" + _table(["x", "y"], ["1", "2"])


class TestNumberedLists:
    def test_a_numbered_list_is_published_as_an_ordered_list(self):
        body = _body(render_standalone("markdown", STEPS, title="Release"))
        assert body == (
            "<p>Steps to ship:</p>\n"
            "<ol><li>Tag the release</li><li>Build the wheel</li><li>Publish the notes</li></ol>"
        )

    def test_a_list_that_starts_past_one_keeps_its_number(self):
        assert _md("3. three\n4. four\n") == '<ol start="3"><li>three</li><li>four</li></ol>'

    def test_a_paren_numbered_item_is_an_ordered_item(self):
        assert _md("1) one\n2) two\n") == "<ol><li>one</li><li>two</li></ol>"

    def test_an_item_keeps_the_inline_escaping_and_links(self):
        body = _md("1. a <b>x</b> and **bold** [l](https://e.com)\n")
        item = 'a &lt;b&gt;x&lt;/b&gt; and <strong>bold</strong> <a href="https://e.com">l</a>'
        assert body == f"<ol><li>{item}</li></ol>"

    def test_a_list_at_one_interrupts_a_paragraph(self):
        assert _md("Intro\n1. one\n2. two\n") == "<p>Intro</p><ol><li>one</li><li>two</li></ol>"

    def test_a_plain_line_inside_a_numbered_list_continues_its_item(self):
        assert _md("1. first\ncontinued\n2. second\n") == (
            "<ol><li>first continued</li><li>second</li></ol>"
        )

    def test_bullet_and_numbered_lists_that_alternate_each_close_with_their_own_tag(self):
        assert _md("- a\n1. b\n- c\n") == (
            "<ul>\n<li>a</li>\n</ul>\n<ol><li>b</li></ol>\n<ul>\n<li>c</li>\n</ul>"
        )

    def test_a_numbered_list_is_closed_by_a_heading_a_fence_and_the_end(self):
        assert _md("1. a\n# h\n2. b\n```\nx\n```\n1. c\n") == (
            '<ol><li>a</li></ol>\n<h1>h</h1>\n<ol start="2"><li>b</li></ol>\n'
            "<pre><code>\nx\n</code></pre>\n<ol><li>c</li></ol>"
        )

    def test_bullets_under_a_numbered_item_hand_the_next_number_back_to_the_list(self):
        assert _md("1. a\n   - sub\n2. b\n3. c\n") == (
            '<ol><li>a</li></ol>\n<ul>\n<li>sub</li>\n</ul>\n<ol start="2"><li>b</li><li>c</li></ol>'
        )

    def test_only_ascii_digits_number_an_item(self):
        assert _md("\u0663. x\n") == "<p>\u0663. x</p>"


def _credentials(md: str) -> list[str]:
    page = render_standalone("markdown", md)
    assert "<table>" in page or "<ol" in page
    return [f.severity for f in scan_content(page) if is_credential_finding(f)]


class TestContentScan:
    """The scan finds a credential in a cell or an item with main's severity, also when
    its AWS context sits on a neighbouring line."""

    def test_the_content_scan_finds_a_credential_in_a_table_cell_and_a_numbered_item(self):
        secret = f"AWS_SECRET_ACCESS_KEY={aws_secret()}"
        token = github_classic()
        assert (
            len(_credentials(f"| key | value |\n|---|---|\n| aws | {secret} |\n| gh | {token} |\n"))
            >= 2
        )
        assert len(_credentials(f"1. {secret}\n2. {token}\n")) >= 2

    def test_an_aws_context_on_a_neighbouring_line_still_blocks_the_value(self):
        value = aws_secret()
        for md in (
            f"AWS secret key:\n| user | secret |\n|---|---|\n| ci | {value} |\n",
            f"| key: | x |\n|---|---|\n| {value} | y |\n",
            f"AWS secret key:\n1. {value}\n",
            f"1. AWS secret key:\n2. {value}\n",
            f"- a\nAWS secret key:\n1. {value}\n",
            f"- a\nAWS secret key:\n| k |\n|---|\n| {value} |\n",
            f"| k |\n|---|\n| {value} | AWS secret key: |\n",
        ):
            assert _credentials(md) == ["credential"], md


class TestLeftAlone:
    """What main already renders, byte for byte."""

    def test_a_document_with_no_table_and_no_numbered_list_renders_as_before(self):
        doc = (
            "# Notes\n\nSome *text* with `a | b` and a [link](https://e.com/x_(y)).\n"
            "use a | b here\nand more\n\n- one\n* two\n\n```\n| a |\n|---|\n1. not a list\n```\n\n"
            "We shipped in\n2024. It went well.\nv1.2. is out\n- a\ntext\n- We shipped in\n2024. ok\n"
        )
        assert _md(doc) == (
            '<h1>Notes</h1>\n<p>Some <em>text</em> with <code>a | b</code> and a <a href="https://'
            'e.com/x_(y)">link</a>. use a | b here and more</p>\n<ul>\n<li>one</li>\n<li>two</li>\n'
            "</ul>\n<pre><code>\n| a |\n|---|\n1. not a list\n</code></pre>\n"
            "<p>We shipped in 2024. It went well. v1.2. is out</p>\n<ul>\n<li>a</li>\n<p>text</p>\n"
            "<li>We shipped in</li>\n<p>2024. ok</p>\n</ul>"
        )

    def test_a_line_with_a_pipe_and_no_delimiter_row_stays_a_paragraph(self):
        assert _md("use a | b here\nand more\n") == "<p>use a | b here and more</p>"

    def test_an_indented_pipe_line_stays_text(self):
        assert _md("    a | b\n---|---\n") == "<p>    a | b ---|---</p>"

    def test_a_header_whose_width_differs_from_the_delimiter_stays_text(self):
        assert _md("use a|b\n---\n") == "<p>use a|b ---</p>"
        assert _md("| `a|b` | c |\n|---|---|\n") == "<p>| <code>a|b</code> | c | |---|---|</p>"

    def test_a_table_or_a_numbered_line_inside_a_code_fence_stays_code(self):
        assert (
            _md("```\n| a |\n|---|\n1. x\n```\n")
            == "<pre><code>\n| a |\n|---|\n1. x\n</code></pre>"
        )

    def test_a_wrapped_line_starting_with_a_year_stays_paragraph_text(self):
        assert (
            _md("We shipped in\n2024. It went well.\n")
            == "<p>We shipped in 2024. It went well.</p>"
        )

    def test_a_bullet_list_is_unchanged(self):
        assert _md("- a\n* b\n") == "<ul>\n<li>a</li>\n<li>b</li>\n</ul>"

    def test_html_and_widget_kinds_are_unchanged(self):
        doc = "<html><body>| a |\n|---|\n1. x</body></html>"
        assert render_standalone("html", doc) == doc
        widget = render_standalone("widget", "| a |\n|---|\n| 1 |\n1. x\n2. y")
        assert "<table>" not in widget and "<ol>" not in widget
        assert "| a |\n|---|\n| 1 |\n1. x\n2. y" in widget
