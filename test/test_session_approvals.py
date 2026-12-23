"""``session_approvals.card_value``: a card names every scope a yes under Trust covers."""

from __future__ import annotations

import pytest

from kiro_crew.dashboard.session_approvals import LIMIT_MARK, card_value, deny_kind, held_kinds
from kiro_crew.testing.synthetic_credentials import github_classic

_LIMIT = "its rule to ask before a build"


@pytest.mark.parametrize(
    ("kinds", "value"),
    [
        (("deny:permissions",), "1"),
        (("deny-rule:u2",), "rule"),
        ((*held_kinds(["aws ec2"]), "deny-rule:u2"), "rule\naws ec2"),
        (held_kinds((), [_LIMIT]), f"1\nlimit:{_LIMIT}"),
        (held_kinds(["aws ec2", "aws s3"]), "aws ec2\naws s3"),
        (held_kinds(["aws ec2"], [_LIMIT]), f"aws ec2\nlimit:{_LIMIT}"),
        (
            (*held_kinds(["aws ec2", "aws s3"], [_LIMIT]), "deny:cloud"),
            f"1\naws ec2\naws s3\nlimit:{_LIMIT}",
        ),
    ],
)
def test_each_scope_has_its_own_line(kinds, value):
    assert card_value(kinds) == value


@pytest.mark.parametrize("pattern", ["sql-migrate down", "aws-destructive-nuke", "chmod-all"])
def test_an_owners_own_pattern_is_a_kind_of_its_own_however_it_is_spelled(pattern):
    """A yes to a built-in rule's family never answers it (and the reverse)."""
    assert deny_kind(pattern) == f"deny-rule:{pattern}"
    assert deny_kind("sql-drop-table") == "deny:database"


def test_a_limits_text_is_redacted_on_one_line_and_cut_short():
    secret = github_classic()
    value = card_value(held_kinds(["aws ec2"], [f"token {secret}\nthen {'x' * 200}"]))
    first, *others = value.split("\n")
    assert first == "aws ec2" and len(others) == 1
    assert secret not in value and len(others[0]) == len(LIMIT_MARK) + 80
