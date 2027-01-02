"""Inline code stays verbatim, and a one-line ```x``` is not a fence."""

from kiro_crew.slack.format import _render_blocks, ends_inside_code_fence, to_slack_mrkdwn


def test_markdown_link_inside_inline_code_is_not_converted():
    assert to_slack_mrkdwn("see `[a](http://x.y)` ok") == "see `[a](http://x.y)` ok"


def test_link_outside_inline_code_still_converts():
    """Guard: passes on base too; it pins behaviour the fix must keep."""
    assert to_slack_mrkdwn("`c` [a](http://x.y)") == "`c` <http://x.y|a>"


def test_one_line_triple_backtick_span_is_not_a_fence():
    text = "```inline``` then **bold**\nnext **b**"
    assert to_slack_mrkdwn(text) == "```inline``` then *bold*\nnext *b*"
    assert ends_inside_code_fence(text) is False


def test_real_fence_with_info_string_still_toggles():
    """Guard: passes on base too; it pins behaviour the fix must keep."""
    assert ends_inside_code_fence("```py\nx = 1") is True
    assert to_slack_mrkdwn("```py\n**x**\n```") == "```py\n**x**\n```"


def test_tilde_and_longer_fences_hold_their_code():
    assert to_slack_mrkdwn("~~~\n**x**\n~~~\n**y**") == "~~~\n**x**\n~~~\n*y*"
    wrapped = "````md\n```py\n**x**\n```\n**z**\n````\n**y**"
    assert to_slack_mrkdwn(wrapped) == "````md\n```py\n**x**\n```\n**z**\n````\n*y*"
    assert ends_inside_code_fence("~~~\nx") is True
    assert ends_inside_code_fence("````md\n```\nx\n```") is True


def test_carried_fence_state_and_empty_block():
    """Guard: passes on base too; it pins behaviour the fix must keep."""
    assert ends_inside_code_fence("", start=True) is True
    assert ends_inside_code_fence("x\n```", start=True) is False
    assert to_slack_mrkdwn("**x**\n```\n**y**", in_code=True) == "**x**\n```\n*y*"


def _converted(*blocks: str) -> list[str]:
    """Convert pre-cut *blocks* the way ``_render_blocks`` carries fence state."""
    out, _ = _render_blocks(
        "".join(blocks),
        presplit=lambda _text, _limit: list(blocks),
        keep_tables=True,
        redactor=lambda value: value,
    )
    return out


def test_tilde_fence_carried_across_a_cut_closes_on_its_own_closer():
    first, second = _converted("~~~\n**a**\n", "**b**\n~~~\nafter **bold**")
    assert first == "~~~\n**a**\n"
    assert second == "**b**\n~~~\nafter *bold*"


def test_tilde_fence_carried_across_a_cut_ignores_a_backtick_line():
    _, second = _converted("~~~\n**a**\n", "```\n**b**\n~~~\nafter **bold**")
    assert second == "```\n**b**\n~~~\nafter *bold*"


def test_four_backtick_fence_carried_across_a_cut_ignores_an_inner_three():
    _, second = _converted("````md\n**a**\n", "```\n**b**\n```\n**c**\n````\nafter **bold**")
    assert second == "```\n**b**\n```\n**c**\n````\nafter *bold*"


def test_open_fence_after_returns_the_opener_line():
    from kiro_crew.slack.format import open_fence_after

    assert open_fence_after("x\n~~~py\ny") == "~~~py"
    assert open_fence_after("y", "~~~py") == "~~~py"
    assert open_fence_after("~~~\n", "````") == "````"  # a ~~~ line is body here
    assert open_fence_after("````\n", "````") == ""


def test_a_fence_indented_under_a_list_item_still_holds_its_code():
    text = "- Run:\n    ```bash\n    echo **x** [a](http://y)\n    ```\n- **next**"
    expected = "- Run:\n    ```bash\n    echo **x** [a](http://y)\n    ```\n- *next*"
    assert to_slack_mrkdwn(text) == expected
    assert ends_inside_code_fence("- Run:\n\t```bash\n\techo **x**") is True


def test_an_indented_fence_carries_across_a_block_cut():
    first = "- Run:\n    ```bash\n    echo **a**\n"
    _, second = _converted(first, "    echo **b**\n    ```\n**c**")
    assert second == "    echo **b**\n    ```\n*c*"


def test_a_link_destination_holding_a_code_span_with_a_pipe_stays_as_typed():
    text = "[reference](https://example.com/`one|two`)"
    assert to_slack_mrkdwn(text) == text
    assert to_slack_mrkdwn("[ok](https://example.com/`one`)") == "<https://example.com/`one`|ok>"


def test_an_indented_tilde_line_inside_a_top_level_tilde_fence_does_not_close_it():
    text = "~~~markdown\n    ~~~\n**literal**\n~~~\n**outside**"
    assert to_slack_mrkdwn(text) == "~~~markdown\n    ~~~\n**literal**\n~~~\n*outside*"


def test_many_list_nested_fences_are_read_in_one_pass(monkeypatch):
    from kiro_crew.slack import format_fences as slack_format

    read = []
    real = slack_format.iter_fence_lines

    def counting(text):
        read.append(len(text))
        return real(text)

    monkeypatch.setattr(slack_format, "iter_fence_lines", counting)
    if cached := getattr(slack_format, "_read_fences", None):
        cached.cache_clear()
    text = "".join(f"- step {i}\n    ```sh\n    echo **{i}**\n    ```\n" for i in range(200))
    out = to_slack_mrkdwn(text)
    assert "    echo **199**" in out
    assert sum(read) < 6 * len(text)


def test_a_link_label_holding_a_code_span_with_a_gt_stays_as_typed():
    text = "[see `[x] > y`](https://example.com)"
    assert to_slack_mrkdwn(text) == text


def test_a_pipe_in_a_plain_link_label_still_makes_a_native_link():
    assert to_slack_mrkdwn("[A | B](https://example.com)") == "<https://example.com|A | B>"
    assert to_slack_mrkdwn("[`a|b`](https://example.com)") == "<https://example.com|`a|b`>"


def test_a_label_whose_code_span_holds_a_bracket_is_not_linked():
    text = "ghp_AAAAAAAAAAAA[BBBBBBBBBBBB `]`](https://u)"
    assert "<https://u|" not in to_slack_mrkdwn(text)
    assert "\x00" not in to_slack_mrkdwn(text)


def test_a_space_then_tab_fence_indent_counts_as_nested():
    text = "- Run:\n \t```bash\n \techo **x**\n \t```\n- **next**"
    assert to_slack_mrkdwn(text) == "- Run:\n \t```bash\n \techo **x**\n \t```\n- *next*"


def test_a_deeper_tilde_line_does_not_close_a_list_nested_fence():
    text = "1. Show:\n    ~~~markdown\n        ~~~\n    **literal**\n    ~~~\n**outside**"
    expected = "1. Show:\n    ~~~markdown\n        ~~~\n    **literal**\n    ~~~\n*outside*"
    assert to_slack_mrkdwn(text) == expected


def test_indented_fence_lines_inside_one_open_fence_are_read_once(monkeypatch):
    from kiro_crew.slack import format_fences as slack_format

    read = []
    real = slack_format.iter_fence_lines

    def counting(text):
        read.append(len(text))
        return real(text)

    monkeypatch.setattr(slack_format, "iter_fence_lines", counting)
    if cached := getattr(slack_format, "_read_fences", None):
        cached.cache_clear()
    body = "    ```sh\n    echo **x**\n    ```\n" * 500
    text = f"````md\n{body}````\n**after**"
    assert to_slack_mrkdwn(text) == text.replace("**after**", "*after*")
    assert sum(read) < 12 * len(text)


def test_a_blank_row_at_the_read_ahead_edge_does_not_end_the_outer_fence():
    rows = ["```markdown", "    ```sh", "    echo **x**", "    ```"]
    rows += ["text"] * 59 + [""]
    rows += ["    ```sh", "    echo **y** [a](http://b.c)", "    ```", "```", "**after**"]
    text = "\n".join(rows)
    expected = text.replace("**after**", "*after*")
    assert to_slack_mrkdwn(text) == expected


def test_a_destination_that_is_not_a_link_once_its_code_span_returns_stays_as_typed():
    for text in (
        "[docs](https://example.com/`Widget_(v2`)",
        "[example](https://example.com/`draft(`)",
    ):
        assert to_slack_mrkdwn(text) == text
    assert to_slack_mrkdwn("[ok](https://example.com/`a(b)`)") == "<https://example.com/`a(b)`|ok>"


def test_a_list_nested_closer_within_three_columns_of_its_opener_closes_it():
    text = "10. Sample\n    ```python\n    x = 1\n      ```\n\n**Next**"
    assert to_slack_mrkdwn(text) == "10. Sample\n    ```python\n    x = 1\n      ```\n\n*Next*"


def test_a_plain_fence_holding_a_lang_fence_line_closes_at_the_next_fence_line():
    text = "```markdown\n```bash\necho hi\n```\nmore **b**\n```\n**after**"
    assert to_slack_mrkdwn(text) == text.replace("**after**", "*after*")


def test_a_longer_lang_backtick_run_closes_a_plain_fence_as_on_main():
    text = "```\necho hi\n````bash\n[a](https://example.com)"
    assert to_slack_mrkdwn(text) == "```\necho hi\n````bash\n<https://example.com|a>"


def test_a_label_with_a_gt_in_a_code_span_stays_as_typed():
    text = "[see `a > b`](https://example.com)"
    assert to_slack_mrkdwn(text) == text
