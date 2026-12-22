"""``session_approvals.card_value``: a card names every scope a yes under Trust covers."""

from __future__ import annotations

import pytest

from kiro_crew.dashboard.session_approvals import card_value, held_kinds
from kiro_crew.testing.synthetic_credentials import github_classic

_LIMIT = "its rule to ask before a build"


@pytest.mark.parametrize(
    ("kinds", "value"),
    [
        (("deny:permissions",), "1"),
        (("deny-rule:u2",), "rule"),
        ((*held_kinds(["aws ec2"]), "deny-rule:u2"), "rule\naws ec2"),
        (held_kinds((), [_LIMIT]), f"1\n{_LIMIT}"),
        (held_kinds(["aws ec2", "aws s3"]), "aws ec2, aws s3"),
        (held_kinds(["aws ec2"], [_LIMIT]), f"aws ec2\n{_LIMIT}"),
        (
            (*held_kinds(["aws ec2", "aws s3"], [_LIMIT]), "deny:cloud"),
            f"1\naws ec2, aws s3\n{_LIMIT}",
        ),
    ],
)
def test_the_first_line_is_the_buttons_and_each_other_scope_has_its_own(kinds, value):
    assert card_value(kinds) == value


def test_a_limits_text_is_redacted_on_one_line_and_cut_short():
    secret = github_classic()
    value = card_value(held_kinds(["aws ec2"], [f"token {secret}\nthen {'x' * 200}"]))
    first, *others = value.split("\n")
    assert first == "aws ec2" and len(others) == 1
    assert secret not in value and len(others[0]) == 80
