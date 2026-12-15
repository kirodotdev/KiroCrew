"""kirocrew.inventory.skills.installed never publishes a still-building catalog as a count.

On a cold catalog (first boot, an index file deleted) the skills loader serves
``[]`` once its short wait runs out and marks the scope ``building``, so callers
can say "still discovering" rather than "no skills". The gauge must not publish
that partial answer as ``0`` and then cache it for the five-minute TTL.

No clocks: the walk is held on an event, the cold wait budget is zero, and the
test waits on the build's own completion event.
"""

import threading
from unittest.mock import patch

from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from kiro_crew.metrics import inventory_gauges as ig
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _skill_tree(root, names):
    for name in names:
        skill = root / name
        skill.mkdir()
        (skill / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: d\n---\n\nbody\n", encoding="utf-8"
        )
    return len(names)


def _skills_points(reader):
    data = reader.get_metrics_data()
    if data is None:
        return []
    return [
        dp.value
        for rm in data.resource_metrics
        for sm in rm.scope_metrics
        for metric in sm.metrics
        if metric.name == ig.GAUGE_SKILLS_INSTALLED
        for dp in metric.data.data_points
    ]


def _cached_skills():
    with ig._lock:
        return ig._cache.get(ig.PROBE_SKILLS)


def _held_loader(root):
    """A real loader over *root* whose background walk waits on the returned event."""
    from kiro_crew.skills import SkillsLoader

    loader = SkillsLoader(skills_path=root, install_builtins=False)
    release = threading.Event()
    real_walk = loader._iter_uncached

    def held_walk(project_key=None):
        assert release.wait(timeout=FALLBACK_TIMEOUT_SECS), "test never released the walk"
        return real_walk(project_key)

    loader._iter_uncached = held_walk
    return loader, release


def _finish_walk(loader, release):
    done = loader._request_catalog_refresh("")
    release.set()
    assert done is not None and done.wait(timeout=FALLBACK_TIMEOUT_SECS)
    assert loader.catalog_status() == "complete"


def test_building_catalog_is_a_gap_and_the_finished_count_is_published(tmp_path, monkeypatch):
    expected = _skill_tree(tmp_path, ("alpha", "beta", "gamma"))
    ig.reset_for_testing()
    loader, release = _held_loader(tmp_path)
    monkeypatch.setattr(ig, "_skills_loader", loader)
    ig.mark_install_reporter()
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])
    try:
        with patch("kiro_crew.skills._COLD_CATALOG_WAIT_SECS", 0.0):
            ig.register_inventory_gauges(provider.get_meter("test"))

            # Collection 1: the first discovery walk is still running.
            first = _skills_points(reader)
            assert loader.catalog_status() == "building"
            cached_while_building = _cached_skills()

            _finish_walk(loader, release)

            # Collection 2: the next export interval, well inside the 300 s TTL.
            second = _skills_points(reader)
            cached_after = _cached_skills()
    finally:
        release.set()
        provider.shutdown()
        ig.reset_for_testing()
        loader.close()

    assert first == [], f"a still-building catalog was published as {first}"
    assert cached_while_building is None, "a still-building answer was cached"
    assert second == [expected], f"after discovery finished the gauge read {second}"
    assert cached_after is not None and cached_after[1] == expected


def test_a_build_finishing_between_listing_and_status_still_reads_the_count(tmp_path, monkeypatch):
    """The cold path's ``[]`` must not pass as a real 0 when the walk ends mid-read."""
    expected = _skill_tree(tmp_path, ("alpha", "beta"))
    ig.reset_for_testing()
    loader, release = _held_loader(tmp_path)
    real_visible = loader._iter_visible
    calls = []

    def visible_then_finish(project_dir=None):
        rows = real_visible(project_dir)
        calls.append(len(rows))
        if len(calls) == 1:
            _finish_walk(loader, release)
        return rows

    loader._iter_visible = visible_then_finish
    monkeypatch.setattr(ig, "_skills_loader", loader)
    try:
        with patch("kiro_crew.skills._COLD_CATALOG_WAIT_SECS", 0.0):
            count = ig.read_installed_skills()
    finally:
        release.set()
        ig.reset_for_testing()
        loader.close()

    assert calls[0] == 0, "the first listing must be the cold path's partial answer"
    assert count == expected


def test_a_build_finishing_after_the_building_status_read_is_still_a_gap(tmp_path, monkeypatch):
    """A ``building`` read decides the cycle: a later publish must not turn ``[]`` into 0."""
    expected = _skill_tree(tmp_path, ("alpha", "beta"))
    ig.reset_for_testing()
    loader, release = _held_loader(tmp_path)
    real_status = loader.catalog_status
    statuses = []

    def status_then_finish(project_dir=None):
        # ``_finish_walk`` calls this wrapper once more; only the first call
        # finishes the walk, so the nested call just records ``complete``.
        status = real_status(project_dir)
        statuses.append(status)
        if len(statuses) == 1:
            _finish_walk(loader, release)
        return status

    loader.catalog_status = status_then_finish
    monkeypatch.setattr(ig, "_skills_loader", loader)
    try:
        with patch("kiro_crew.skills._COLD_CATALOG_WAIT_SECS", 0.0):
            during = ig.read_installed_skills()
            cached_during = _cached_skills()
            after = ig.read_installed_skills()
    finally:
        release.set()
        ig.reset_for_testing()
        loader.close()

    assert during is None, f"a still-building catalog was published as {during}"
    assert cached_during is None, "a still-building answer was cached"
    assert statuses[:1] == ["building"]
    assert after == expected


def test_finished_empty_tree_is_a_real_zero_cached_for_the_ttl(tmp_path, monkeypatch):
    from kiro_crew.skills import SkillsLoader

    ig.reset_for_testing()
    loader = SkillsLoader(skills_path=tmp_path, install_builtins=False)
    monkeypatch.setattr(ig, "_skills_loader", loader)
    try:
        # A long cold-wait ceiling: the empty walk ends first and the loader
        # answers complete, so the reading is a finished 0, not a timeout.
        with patch("kiro_crew.skills._COLD_CATALOG_WAIT_SECS", FALLBACK_TIMEOUT_SECS):
            with patch.object(
                ig, "_read_installed_skills_uncached", wraps=ig._read_installed_skills_uncached
            ) as uncached:
                assert ig.read_installed_skills() == 0
                assert loader.catalog_status() == "complete"
                assert ig.read_installed_skills() == 0
                uncached.assert_called_once()
    finally:
        ig.reset_for_testing()
        loader.close()


def test_a_raising_walk_is_still_one_cached_gap_and_one_probe_failure():
    ig.reset_for_testing()
    try:
        with patch.object(
            ig, "_read_installed_skills_uncached", side_effect=OSError("unreadable")
        ) as uncached:
            assert ig.read_installed_skills() is None
            assert ig.read_installed_skills() is None
            uncached.assert_called_once()
        with ig._lock:
            assert ig._probe_failures.get(ig.PROBE_SKILLS) == 1
    finally:
        ig.reset_for_testing()
