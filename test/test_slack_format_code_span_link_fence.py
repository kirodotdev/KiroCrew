"""Inline code stays verbatim, and a one-line ```x``` is not a fence."""

from kiro_crew.slack.format import ends_inside_code_fence, to_slack_mrkdwn


def test_markdown_link_inside_inline_code_is_not_converted():
    assert to_slack_mrkdwn("see `[a](http://x.y)` ok") == "see `[a](http://x.y)` ok"


def test_link_outside_inline_code_still_converts():
    assert to_slack_mrkdwn("`c` [a](http://x.y)") == "`c` <http://x.y|a>"


def test_one_line_triple_backtick_span_is_not_a_fence():
    text = "```inline``` then **bold**\nnext **b**"
    assert to_slack_mrkdwn(text) == "```inline``` then *bold*\nnext *b*"
    assert ends_inside_code_fence(text) is False


def test_real_fence_with_info_string_still_toggles():
    assert ends_inside_code_fence("```py\nx = 1") is True
    assert to_slack_mrkdwn("```py\n**x**\n```") == "```py\n**x**\n```"


def test_tilde_and_longer_fences_hold_their_code():
    assert to_slack_mrkdwn("~~~\n**x**\n~~~\n**y**") == "~~~\n**x**\n~~~\n*y*"
    wrapped = "````md\n```py\n**x**\n```\n**z**\n````\n**y**"
    assert to_slack_mrkdwn(wrapped) == "````md\n```py\n**x**\n```\n**z**\n````\n*y*"
    assert ends_inside_code_fence("~~~\nx") is True
    assert ends_inside_code_fence("````md\n```\nx\n```") is True


def test_carried_fence_state_and_empty_block():
    assert ends_inside_code_fence("", start=True) is True
    assert ends_inside_code_fence("x\n```", start=True) is False
    assert to_slack_mrkdwn("**x**\n```\n**y**", in_code=True) == "**x**\n```\n*y*"
