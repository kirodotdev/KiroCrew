"""The skills listing screens each shared ancestor once per pass.

On Windows the agent annotation runs the link screen once per distinct ``skill://``
glob, and each screen walks every ancestor of its glob. Inside ``ancestor_link_memo``
``first_linked_ancestor`` tests each distinct ancestor once per block, the walk stays
root-first with its first-hit stop, and nothing outlives the block.

The memo module is imported inside the tests that call it, so a revert of the change
fails those tests one by one rather than this file's collection.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import platform_compat, skills
from kiro_crew.dashboard.handlers import _shared_skill_listing
from kiro_crew.testing.links import make_dir_link


def _counting(monkeypatch: pytest.MonkeyPatch, links: set[str]) -> list[str]:
    """Record each ancestor test; answer from *links*, which a test may change later."""
    calls: list[str] = []

    def fake(path: str | os.PathLike) -> bool:
        calls.append(str(path))
        return str(path) in links

    monkeypatch.setattr(platform_compat, "is_link_or_junction", fake)
    return calls


def _leaves(base: Path) -> list[Path]:
    return [base / "a" / "b" / f"skill{i}" / "SKILL.md" for i in range(5)]


def test_each_distinct_ancestor_is_tested_once_per_block(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from kiro_crew.link_screen_memo import active_memo, ancestor_link_memo

    calls = _counting(monkeypatch, set())
    leaves = _leaves(tmp_path)
    with ancestor_link_memo():
        for leaf in leaves:
            assert platform_compat.first_linked_ancestor(leaf) is None
    assert sorted(calls) == sorted({str(p) for leaf in leaves for p in leaf.parents})
    assert active_memo() is None
    calls.clear()
    for leaf in leaves:  # outside a block every call tests every ancestor
        platform_compat.first_linked_ancestor(leaf)
    assert len(calls) == sum(len(leaf.parents) for leaf in leaves)


def test_a_link_at_a_shared_ancestor_is_reported_for_every_path_beneath_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from kiro_crew.link_screen_memo import ancestor_link_memo

    shared = str(tmp_path / "a")
    calls = _counting(monkeypatch, {shared})
    with ancestor_link_memo():
        for leaf in _leaves(tmp_path):
            assert platform_compat.first_linked_ancestor(leaf) == shared
    assert calls.count(shared) == 1
    # Root-first, stopping at the link: nothing below it is ever tested.
    assert not any(c.startswith(str(tmp_path / "a" / "b")) for c in calls)


def test_an_ancestor_that_becomes_a_link_is_caught_by_the_next_block(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from kiro_crew.link_screen_memo import ancestor_link_memo

    links: set[str] = set()
    _counting(monkeypatch, links)
    leaf = _leaves(tmp_path)[0]
    with ancestor_link_memo():
        assert platform_compat.first_linked_ancestor(leaf) is None
    links.add(str(tmp_path / "a"))
    with ancestor_link_memo():
        assert platform_compat.first_linked_ancestor(leaf) == str(tmp_path / "a")


def _agents_under(
    folder: Path, agents: int, per_agent: int
) -> list[tuple[str, dict[str, Any], Path]]:
    """Agent specs whose distinct skill globs all sit under *folder*."""
    return [
        (
            f"agent{a}",
            {
                "resources": [
                    f"skill://{folder / f's{a}-{i}' / 'SKILL.md'}" for i in range(per_agent)
                ]
            },
            folder.parent / "agent.json",
        )
        for a in range(agents)
    ]


def _linked_folder(tmp_path: Path) -> Path:
    """A folder link: it changes each glob's realpath, so no OS skips the gate for the glob."""
    (tmp_path / "real").mkdir()
    make_dir_link(tmp_path / "linked", tmp_path / "real")
    return tmp_path / "linked"


@pytest.mark.parametrize("agent_filter", [False, True], ids=["annotation", "agent-filter"])
def test_one_listing_pass_tests_each_shared_folder_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, agent_filter: bool
) -> None:
    linked = _linked_folder(tmp_path)
    calls = _counting(monkeypatch, {str(linked)})
    real_validate = skills.validate_file_path

    def screening(raw: str, **kwargs: bool) -> str | None:
        platform_compat.first_linked_ancestor(raw)  # the Windows screen's walk, on every OS
        return real_validate(raw, **kwargs)

    parsed = _agents_under(linked, agents=3, per_agent=2)
    monkeypatch.setattr(skills, "validate_file_path", screening)
    if agent_filter:
        globs = [g.removeprefix("skill://") for _n, data, _p in parsed for g in data["resources"]]
        _shared_skill_listing.skill_rows_for_globs([], globs)
    else:
        monkeypatch.setattr(_shared_skill_listing, "_load_parsed_agents", lambda: parsed)
        _shared_skill_listing.annotate_skills_with_agents([])
    assert str(linked) in calls  # the globs reached the screen
    # One test per folder across the six globs and the skills root.
    assert len(calls) == len(set(calls))


@pytest.mark.skipif(not platform_compat.IS_WINDOWS, reason="the link screen runs on Windows only")
def test_windows_listing_tests_each_shared_folder_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    parsed = _agents_under(_linked_folder(tmp_path), agents=10, per_agent=5)
    tested: list[str] = []
    found: list[str | None] = []
    real_test = platform_compat.is_link_or_junction
    real_find = platform_compat.first_linked_ancestor

    def probe(path: str | os.PathLike) -> bool:
        tested.append(str(path))
        return real_test(path)

    def find(path: str | os.PathLike) -> str | None:
        found.append(real_find(path))
        return found[-1]

    monkeypatch.setattr(platform_compat, "is_link_or_junction", probe)
    monkeypatch.setattr(platform_compat, "first_linked_ancestor", find)
    monkeypatch.setattr(_shared_skill_listing, "_load_parsed_agents", lambda: parsed)
    _shared_skill_listing.annotate_skills_with_agents([])
    linked = str(tmp_path / "linked")
    assert found.count(linked) == 50  # the junction is still reported for every glob
    assert len(tested) == len(set(tested))
