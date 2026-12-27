"""No prompt teaches an agent the retired close-session chip's control tag.

The dashboard offers no chip for `<!-- option-action:close=<label> -->`: the tab ✕
and Cmd+W close a chat. These tests pin that no rule variant teaches the tag, and that
a close tag an older reply carries is stripped before it reaches a channel.
"""

from kiro_crew import constants
from kiro_crew.context_assembly import output_contract as oc


def test_no_rule_variant_teaches_the_close_tag():
    for variant in oc._CRITICAL_RULES_VARIANTS:
        assert "option-action" not in variant
        assert "close-session" not in variant


def test_the_options_last_line_rule_allows_nothing_after_it_on_every_surface():
    for variant in (
        oc._CRITICAL_RULES,
        oc._CRITICAL_RULES_CHANNEL,
        oc._CRITICAL_RULES_ASK_HELD,
        oc._CRITICAL_RULES_CHANNEL_ASK_HELD,
    ):
        assert "NOTHING follows it (no closing remark" in variant


def test_a_close_tag_in_an_older_reply_is_still_stripped():
    reply = "Merged and deployed.\n\n[OPTIONS: Show the diff | Do nothing]\n<!-- option-action:close=PR merged -->"
    stripped = constants.strip_control_comments(reply)
    assert "option-action" not in stripped
    assert stripped.rstrip().endswith("[OPTIONS: Show the diff | Do nothing]")
