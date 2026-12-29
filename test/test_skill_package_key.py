"""Direct tests for ``split_package_key``, the ``package/<qualifier>:<rel>`` splitter."""

from __future__ import annotations

import pytest

from kiro_crew.skill_package_key import split_package_key

QUALIFIER = "0123456789abcdef"


def test_a_minted_qualifier_is_split_from_the_relative_path() -> None:
    assert split_package_key(f"{QUALIFIER}:skills/foo") == (QUALIFIER, "skills/foo")


def test_only_the_first_colon_splits() -> None:
    assert split_package_key(f"{QUALIFIER}:a:b") == (QUALIFIER, "a:b")


@pytest.mark.parametrize(
    "pkg_rel",
    [
        "skills/foo",
        "my:skill",
        f"{QUALIFIER}",
        f"{QUALIFIER}:",
        f"{QUALIFIER[:-1]}:skills/foo",
        f"{QUALIFIER}0:skills/foo",
        f"{QUALIFIER.upper()}:skills/foo",
        f"{QUALIFIER[:-1]}g:skills/foo",
        "",
    ],
)
def test_anything_but_the_exact_minted_shape_stays_unqualified(pkg_rel: str) -> None:
    assert split_package_key(pkg_rel) == (None, pkg_rel)
