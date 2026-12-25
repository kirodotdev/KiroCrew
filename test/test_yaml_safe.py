"""The shared alias-refusing YAML loader, ``kiro_crew.yaml_safe.NoAliasSafeLoader``."""

from __future__ import annotations

import datetime

import pytest
import yaml
from yaml_helpers import load_with

from kiro_crew.acp.kas_skill_scope import _kas_yaml_loader
from kiro_crew.agent_spec_format import _FrontmatterLoader
from kiro_crew.user_json import MAX_DOCUMENT_NESTING
from kiro_crew.yaml_safe import NestingCappedSafeLoader, NoAliasSafeLoader


def test_an_alias_is_refused_where_it_appears() -> None:
    with pytest.raises(yaml.composer.ComposerError) as caught:
        load_with(NoAliasSafeLoader, "a: &a 1\nb: *a\n")

    assert caught.value.problem == "found alias, which is not allowed"
    assert (caught.value.problem_mark.line, caught.value.problem_mark.column) == (1, 3)


def test_the_nesting_base_keeps_an_alias() -> None:
    assert load_with(NestingCappedSafeLoader, "a: &a 1\nb: *a\n") == {"a": 1, "b": 1}


def test_a_lone_anchor_loads_as_its_plain_value() -> None:
    assert load_with(NoAliasSafeLoader, "&a 1") == 1


def test_a_subclass_constructor_does_not_reach_the_base() -> None:
    """The frontmatter loader reads a timestamp as text; the other readers keep the date.

    PyYAML copies the constructor table into the class that registers one, so
    the frontmatter loader's timestamp rule must stay on that subclass rather
    than change what every other reader of the shared base parses.
    """
    assert load_with(_FrontmatterLoader, "d: 2026-10-16\n") == {"d": "2026-10-16"}
    assert load_with(NoAliasSafeLoader, "d: 2026-10-16\n") == {"d": datetime.date(2026, 10, 16)}


@pytest.mark.parametrize(
    "loader",
    [NestingCappedSafeLoader, NoAliasSafeLoader, _FrontmatterLoader, _kas_yaml_loader()],
    ids=["nesting-base", "shared-base", "agent-spec-frontmatter", "kas-skill-scope"],
)
def test_a_collection_nested_past_the_cap_is_refused_as_it_starts(loader: type) -> None:
    """Over-nesting is a YAMLError at the cap, not a RecursionError at the stack limit.

    A finalizer the garbage collector runs while the composer sits at the
    recursion limit fails for lack of stack, so no reader may get that close.
    """
    at_cap = "[" * MAX_DOCUMENT_NESTING + "]" * MAX_DOCUMENT_NESTING
    expected: list[object] = []
    for _ in range(MAX_DOCUMENT_NESTING - 1):
        expected = [expected]
    assert load_with(loader, at_cap) == expected

    past = "a:\n  b: " + "[" * (MAX_DOCUMENT_NESTING - 1) + "]" * (MAX_DOCUMENT_NESTING - 1)
    with pytest.raises(yaml.composer.ComposerError) as caught:
        load_with(loader, past)

    assert caught.value.problem == (
        f"found a collection nested too deeply (over {MAX_DOCUMENT_NESTING} levels)"
    )
    assert (caught.value.problem_mark.line, caught.value.problem_mark.column) == (
        1,
        5 + MAX_DOCUMENT_NESTING - 2,
    )
