"""A catalog walk tells who wrote each skill it lists, so an index build asks the disk nothing.

``skills_selection._is_user_authored`` is asked for every row of every message's index, so the
calls to the disk are counted here. The walk's answers are compared with the disk's for every
kind of row, and after each kind of change ``skill_runtime.walked_origins`` names.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from disk_calls_helpers import DiskCalls
from skills_helpers import _settled

from conftest import make_dir_link
from kiro_crew import skills as sk
from kiro_crew.skill_runtime import catalog as catalog_module
from kiro_crew.skill_runtime import walked_origins as origins_module
from kiro_crew.skill_runtime.walked_origins import (
    NOTHING_WALKED,
    WalkedOrigins,
    ask_together,
    told_shipped,
    walked_origins,
)
from kiro_crew.skills import SkillsLoader
from kiro_crew.skills_builtin_provenance import _PROVENANCE_MARKER
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import wait_until


def _skill(root: Path, key: str) -> Path:
    path = root / key / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    name = key.rsplit("/", 1)[-1]
    path.write_text(f"---\nname: {name}\ndescription: about {name}\n---\nbody\n", encoding="utf-8")
    return path


def _mark(skill_file: Path) -> None:
    (skill_file.parent / _PROVENANCE_MARKER).write_text("2:x", encoding="utf-8")


@pytest.fixture
def clock(monkeypatch) -> ManualClock:
    """The catalog's clock stands still, so a list is walked again only when a test says so."""
    clock = ManualClock()
    clock.install(monkeypatch, catalog_module)
    return clock


@pytest.fixture
def provider(tmp_path, monkeypatch) -> Path:
    """The one tree whose skills count as shipped by an app."""
    root = tmp_path / "provider"
    root.mkdir()
    monkeypatch.setattr(sk, "_trusted_skill_roots", lambda: (str(root.resolve()),))
    return root


def _loader(root: Path, opened) -> SkillsLoader:
    return _settled(opened(SkillsLoader(skills_path=root, install_builtins=False)))


@pytest.fixture
def every_kind(
    tmp_path, monkeypatch, opened, provider, clock
) -> tuple[SkillsLoader, dict[str, dict]]:
    """A loader over one skill of each kind, and its rows."""
    root = tmp_path / "skills"
    _skill(root, "mine")
    _skill(root, "team/nested")
    _skill(root, "packaged")
    _mark(_skill(root, "synced"))
    make_dir_link(root / "linked", _skill(provider, "linked").parent)
    monkeypatch.setattr(sk, "_packaged_skill_names", lambda: frozenset({"packaged"}))
    loader = _loader(root, opened)
    return loader, {str(row["key"]): row for row in loader.list_skills()}


@pytest.mark.parametrize("discovery_only", [False, True], ids=["ranked-index", "short-entry"])
def test_an_index_of_unchanged_skills_makes_no_file_call(
    tmp_path, monkeypatch, opened, every_kind, discovery_only
):
    loader, _rows = every_kind

    def index() -> str:
        return loader.get_context(budget=100_000, discovery_only=discovery_only)

    first = index()  # parses and stores what the walk listed
    assert "mine" in first or "5 skills" in first, "the index lists nothing"
    calls = DiskCalls(monkeypatch, tmp_path)
    with calls.counted() as counts:
        assert index() == first
    assert counts == {}


def _from_disk(loader: SkillsLoader, rows: dict[str, dict]) -> dict[str, bool]:
    """Every row's answer with nothing remembered."""
    kept, loader._walked_origins = loader._walked_origins, NOTHING_WALKED
    loader._shipped_root_memo.clear()
    try:
        return {key: loader._is_user_authored(row) for key, row in rows.items()}
    finally:
        loader._walked_origins = kept


def test_the_walk_and_the_index_build_answer_like_the_disk(every_kind):
    loader, rows = every_kind

    def told() -> dict[str, bool]:
        answered = [told_shipped(loader, r["path"], r["fingerprint"]) for r in rows.values()]
        assert None not in answered, "a row was not told of, so the disk answers for it"
        return {key: loader._is_user_authored(row) for key, row in rows.items()}

    one_by_one = _from_disk(loader, rows)
    assert told() == one_by_one
    loader._walked_origins = NOTHING_WALKED
    ask_together(loader, rows.values())
    assert told() == one_by_one
    own = {"mine": True, "team/nested": True}
    assert one_by_one == {**own, "packaged": False, "synced": False, "linked": False}


def test_a_marker_written_by_hand_is_seen_at_the_next_walk(every_kind, clock):
    loader, rows = every_kind
    _mark(Path(rows["mine"]["path"]))
    (Path(rows["synced"]["path"]).parent / _PROVENANCE_MARKER).unlink()
    walked = loader._walked_origins

    clock.advance(sk._ITER_CACHE_TTL_SECS + 1)
    loader.list_skills()  # served as it is, and walked again behind it
    wait_until(
        lambda: loader._walked_origins is not walked, describe=lambda: "no walk was published"
    )

    now = {str(row["key"]): row for row in loader.list_skills()}
    assert loader._is_user_authored(now["mine"]) is False
    assert loader._is_user_authored(now["synced"]) is True


def test_a_change_through_kiro_crew_drops_the_answers_at_once(every_kind, monkeypatch):
    loader, rows = every_kind
    _mark(Path(rows["mine"]["path"]))
    assert loader._is_user_authored(rows["mine"]) is True  # the walk's answer still holds
    monkeypatch.setattr(loader, "_request_catalog_refresh", lambda project_key: None)

    loader._invalidate_iter_cache()

    assert loader._walked_origins is NOTHING_WALKED
    assert loader._is_user_authored(rows["mine"]) is False


def test_a_changed_file_is_asked_of_the_disk(every_kind):
    loader, rows = every_kind
    _mark(Path(rows["mine"]["path"]))

    assert loader._is_user_authored({**rows["mine"], "fingerprint": "1:2:3:4:5"}) is False
    assert loader._is_user_authored({**rows["mine"], "fingerprint": ""}) is False


def test_a_confined_row_is_never_probed(every_kind, tmp_path, monkeypatch):
    """A project's skill is the user's own by rule; its path may lead through a planted link."""
    loader, rows = every_kind
    loader._walked_origins = NOTHING_WALKED
    confined = {**rows["synced"], "confine_root": str(tmp_path)}
    calls = DiskCalls(monkeypatch, tmp_path)
    with calls.counted() as counts:
        ask_together(loader, [confined])
        assert loader._is_user_authored(confined) is True
    assert counts == {}


def test_loaders_that_share_a_walk_keep_their_own_edition_roots(
    tmp_path, monkeypatch, opened, provider, clock
):
    root = tmp_path / "skills"
    under_edition = str(_skill(root, "pack/one"))
    _skill(root, "mine")
    asked: list[int] = []
    real = catalog_module.walked_origins.shipped_files

    def counted(paths):
        asked.append(1)
        return real(paths)

    monkeypatch.setattr(catalog_module.walked_origins, "shipped_files", counted)
    first = _loader(root, opened)
    second = opened(SkillsLoader(skills_path=root, install_builtins=False))
    second._iter()  # serves the stored list
    assert asked == [1]
    clock.advance(sk._ITER_CACHE_TTL_SECS + 1)
    for loader in (first, second):
        held = loader._walked_origins
        loader._iter()
        wait_until(
            lambda: loader._walked_origins is not held,  # noqa: B023 - awaited before the next turn
            describe=lambda: "no walk was published",
        )
    assert asked == [1, 1], "the second loader asked for the shared walk's rows again"
    assert first._walked_origins == second._walked_origins

    second._edition_extra_paths = [root / "pack"]
    fingerprints = first._walked_origins.fingerprints
    assert under_edition not in walked_origins(first, fingerprints, frozenset()).shipped
    assert walked_origins(second, fingerprints, frozenset()).shipped == {under_edition}


def test_rows_no_walk_listed_are_asked_together(tmp_path, monkeypatch, opened, provider, clock):
    """A restart serves the stored list: no walk has told who wrote its rows yet."""
    resolved: list[int] = []
    roots = sk._trusted_skill_roots()

    def counted() -> tuple[str, ...]:
        resolved.append(1)
        return roots

    monkeypatch.setattr(sk, "_trusted_skill_roots", counted)
    stats = {}
    for own in (4, 24):
        root = tmp_path / f"own-{own}"
        for i in range(own):
            _skill(root, f"mine-{i:02}")
        loader = _loader(root, opened)
        first = loader.get_context(budget=100_000)
        loader._walked_origins = NOTHING_WALKED
        calls = DiskCalls(monkeypatch, tmp_path)
        resolved.clear()
        with calls.counted() as counts:
            assert loader.get_context(budget=100_000) == first
        assert resolved == [1]
        stats[own] = counts["stats"]
        with calls.counted() as again:
            assert loader.get_context(budget=100_000) == first
        assert not again, "the next build asked for the same rows again"
    # A row's marker, its folder and its file.
    assert 0 < stats[24] - stats[4] <= 3 * (24 - 4), stats


def test_what_was_asked_before_a_change_does_not_outlive_it(every_kind, monkeypatch):
    loader, rows = every_kind
    loader._walked_origins = NOTHING_WALKED
    monkeypatch.setattr(loader, "_request_catalog_refresh", lambda project_key: None)
    real = origins_module.shipped_files

    def changed_meanwhile(paths):
        answer = real(paths)
        _mark(Path(rows["mine"]["path"]))
        loader._invalidate_iter_cache()
        return answer

    monkeypatch.setattr(origins_module, "shipped_files", changed_meanwhile)
    ask_together(loader, rows.values())

    assert loader._walked_origins is NOTHING_WALKED
    assert loader._is_user_authored(rows["mine"]) is False


def test_the_newest_answers_win_and_the_number_kept_is_bounded(monkeypatch):
    monkeypatch.setattr(origins_module, "_ROWS_KEPT_MAX", 3)
    kept = WalkedOrigins({"a": "1", "b": "1"}, frozenset({"a", "b"}))

    both = kept.joined(WalkedOrigins({"b": "2", "c": "1"}, frozenset({"c"})))
    asked = [("a", "1"), ("b", "1"), ("b", "2"), ("c", "1"), ("d", "1")]
    assert [both.is_shipped(*row) for row in asked] == [True, None, False, True, None]

    newest = WalkedOrigins({"d": "1", "e": "1"}, frozenset())
    assert both.joined(newest) == newest
