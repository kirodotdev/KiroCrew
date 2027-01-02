"""Behavioral metrics: their own scope, closed Feature / Activity / Entity.

The unit tests pin the reshape for each listed metric. The export-path test drives
the REAL provider, recorder and local JSONL sink, and reads the shards back: a
behavioral metric lands under ``kiro.crew`` with the new shape, and an ordinary
product metric still lands under ``kiro_crew`` with its attributes untouched.
"""

from __future__ import annotations

import json

import pytest
from metric_shard_helpers import shard_lines, shard_paths

from kiro_crew.config.loader import KiroCrewConfig, TelemetryConfig
from kiro_crew.metrics import feature_usage as fu
from kiro_crew.metrics import provider as provider_mod
from kiro_crew.metrics.behavioral_metrics import (
    BEHAVIORAL_METRICS,
    BEHAVIORAL_SCOPE,
    behavioral_attributes,
)
from kiro_crew.metrics.recorder import MetricsRecorder


@pytest.mark.parametrize(
    ("name", "attrs", "expected"),
    [
        (
            "kirocrew.tips.feedback",
            {"action": "helpful", "source": "curated", "feature": "artifacts.md", "pick": "other"},
            {
                "Feature": "tips",
                "Activity": "helpful",
                "Entity": "artifacts.md",
                "source": "curated",
                "pick": "other",
            },
        ),
        (
            "kirocrew.feature_video.status",
            {"status": "seen", "feature": "monitor-loops"},
            {"Feature": "feature_video", "Activity": "seen", "Entity": "monitor-loops"},
        ),
        (
            "kirocrew.milestone.panel_opened",
            {},
            {"Feature": "milestone", "Activity": "panel_opened"},
        ),
        (
            "kirocrew.milestone.starter_clicked",
            {"surface": "panel", "milestone": "widgets", "send": "prefill"},
            {
                "Feature": "milestone",
                "Activity": "starter_clicked",
                "Entity": "widgets",
                "surface": "panel",
                "send": "prefill",
            },
        ),
        (
            "kirocrew.milestone.reached",
            {
                "group": "features",
                "milestone": "slack",
                "via": "arrived",
                "recommended_by": "explore",
            },
            {
                "Feature": "milestone",
                "Activity": "reached",
                "Entity": "slack",
                "group": "features",
                "via": "arrived",
                "recommended_by": "explore",
            },
        ),
        (
            "kirocrew.milestone.skipped",
            {"surface": "empty_state", "milestone": "all"},
            {
                "Feature": "milestone",
                "Activity": "skipped",
                "Entity": "all",
                "surface": "empty_state",
            },
        ),
        (
            "kirocrew.milestone.mark_all_done",
            {},
            {"Feature": "milestone", "Activity": "mark_all_done"},
        ),
        (
            "kirocrew.milestone.notice_shown",
            {"group": "features"},
            {"Feature": "milestone", "Activity": "notice_shown", "group": "features"},
        ),
        (
            "kirocrew.milestone.features_completed",
            {"via": "organic"},
            {"Feature": "milestone", "Activity": "features_completed", "via": "organic"},
        ),
        (
            "kirocrew.app.installed",
            {"app": "weather-app", "via": "store"},
            {"Feature": "app", "Activity": "installed", "Entity": "weather-app", "via": "store"},
        ),
        (
            "kirocrew.app.updated",
            {"app": "weather-app", "via": "store", "entity_version": "1.1.0"},
            {
                "Feature": "app",
                "Activity": "updated",
                "Entity": "weather-app",
                "via": "store",
                "entity_version": "1.1.0",
            },
        ),
        (
            "kirocrew.app.uninstalled",
            {"app": "private", "entity_version": "private", "keep_data": "true"},
            {
                "Feature": "app",
                "Activity": "uninstalled",
                "Entity": "private",
                "entity_version": "private",
                "keep_data": "true",
            },
        ),
        (
            "kirocrew.app.session_started",
            {"app": "weather-app", "entity_version": "1.2.0", "kind": "subagent"},
            {
                "Feature": "app",
                "Activity": "session_started",
                "Entity": "weather-app",
                "entity_version": "1.2.0",
                "kind": "subagent",
            },
        ),
        (
            "kirocrew.app.run_time",
            {"app": "weather-app", "entity_version": "2.1.0", "duration": "le_1m"},
            {
                "Feature": "app",
                "Activity": "run_time",
                "Entity": "weather-app",
                "entity_version": "2.1.0",
                "duration": "le_1m",
            },
        ),
        (
            "kirocrew.app.credits",
            {"app": "weather-app", "entity_version": "2.1.0"},
            {
                "Feature": "app",
                "Activity": "credits",
                "Entity": "weather-app",
                "entity_version": "2.1.0",
            },
        ),
        (
            "kirocrew.app.present",
            {
                "app": "weather-app",
                "entity_version": "1.1.0",
                "status": "disabled",
                "backend": "stopped",
            },
            {
                "Feature": "app",
                "Activity": "present",
                "Entity": "weather-app",
                "entity_version": "1.1.0",
                "status": "disabled",
                "backend": "stopped",
            },
        ),
        (
            "kirocrew.app.opened",
            {"app": "weather-app", "entity_version": "1.2.3", "surface": "page"},
            {
                "Feature": "app",
                "Activity": "opened",
                "Entity": "weather-app",
                "entity_version": "1.2.3",
                "surface": "page",
            },
        ),
        (
            "kirocrew.app.active",
            {"app": "private", "entity_version": "private", "use": "first"},
            {
                "Feature": "app",
                "Activity": "active",
                "Entity": "private",
                "entity_version": "private",
                "use": "first",
            },
        ),
        (
            "kirocrew.app.viewer_active",
            {"app": "private", "entity_version": "private"},
            {
                "Feature": "app",
                "Activity": "viewer_active",
                "Entity": "private",
                "entity_version": "private",
            },
        ),
        (
            "kirocrew.app.active_week",
            {"app": "private", "entity_version": "private"},
            {
                "Feature": "app",
                "Activity": "active_week",
                "Entity": "private",
                "entity_version": "private",
            },
        ),
        (
            "kirocrew.app.turns",
            {"app": "private", "entity_version": "private", "outcome": "ok"},
            {
                "Feature": "app",
                "Activity": "turns",
                "Entity": "private",
                "entity_version": "private",
                "outcome": "ok",
            },
        ),
        (
            "kirocrew.app.foreground_time",
            {
                "app": "private",
                "entity_version": "private",
                "surface": "popout",
                "duration": "le_1m",
            },
            {
                "Feature": "app",
                "Activity": "foreground_time",
                "Entity": "private",
                "entity_version": "private",
                "surface": "popout",
                "duration": "le_1m",
            },
        ),
        (
            "kirocrew.app.event",
            {"app": "weather-app", "entity_version": "1.0.0", "event": "run_started", "kind": "a"},
            {
                "Feature": "app",
                "Activity": "run_started",
                "Entity": "weather-app",
                "entity_version": "1.0.0",
                "kind": "a",
            },
        ),
        (
            "kirocrew.app.amount",
            {"app": "weather-app", "entity_version": "1.0.0", "event": "credits", "unit": "credit"},
            {
                "Feature": "app",
                "Activity": "credits",
                "Entity": "weather-app",
                "entity_version": "1.0.0",
                "unit": "credit",
            },
        ),
        (
            "kirocrew.onboarding.step",
            {"step": "start", "action": "skip"},
            {"Feature": "onboarding", "Activity": "skip", "Entity": "start"},
        ),
    ],
)
def test_each_metric_gets_its_shape(name, attrs, expected):
    before = dict(attrs)
    assert behavioral_attributes(name, attrs) == expected
    assert attrs == before, "the caller's dict must not be changed"


def test_every_metric_is_covered_by_the_shape_table_above():
    """A new entry must come with a row in the parametrized table."""
    (table,) = [m for m in test_each_metric_gets_its_shape.pytestmark if m.name == "parametrize"]
    covered = {name for name, _attrs, _expected in table.args[1]}
    assert BEHAVIORAL_METRICS, "BEHAVIORAL_METRICS is empty"
    assert sorted(BEHAVIORAL_METRICS - covered) == []


def test_a_missing_activity_attribute_reads_other():
    assert behavioral_attributes("kirocrew.tips.feedback", {})["Activity"] == "other"


class _Meter:
    def __init__(self) -> None:
        self.points: list = []

    def create_counter(self, name, **_kw):
        meter = self

        class _Counter:
            def add(self, value, attributes=None):
                meter.points.append((name, dict(attributes or {})))

        return _Counter()


def test_the_recorder_routes_only_listed_counters():
    main, behavioral = _Meter(), _Meter()
    rec = MetricsRecorder(main, behavioral)
    rec.counter("kirocrew.milestone.reached", attrs={"milestone": "slack", "via": "manual"})
    rec.counter("kirocrew.memory.recalled", attrs={"path": "tool", "hit": "true"})
    assert behavioral.points == [
        (
            "kirocrew.milestone.reached",
            {"Feature": "milestone", "Activity": "reached", "Entity": "slack", "via": "manual"},
        )
    ]
    assert main.points == [("kirocrew.memory.recalled", {"path": "tool", "hit": "true"})]


def test_a_recorder_without_a_behavioral_meter_changes_nothing():
    main = _Meter()
    MetricsRecorder(main).counter("kirocrew.milestone.panel_opened", attrs={})
    assert main.points == [("kirocrew.milestone.panel_opened", {})]


def _exported(local_dir) -> "dict[str, list[tuple[str, dict]]]":
    """metric name -> [(scope name, point attributes)] off the real local shards."""
    out: "dict[str, list[tuple[str, dict]]]" = {}
    for shard in shard_paths(local_dir):
        for line in shard_lines(shard):
            if not line.strip():
                continue
            for rm in json.loads(line).get("resource_metrics") or []:
                for sm in rm.get("scope_metrics") or []:
                    scope = (sm.get("scope") or {}).get("name")
                    for metric in sm.get("metrics") or []:
                        for point in (metric.get("data") or {}).get("data_points") or []:
                            out.setdefault(metric["name"], []).append(
                                (scope, point.get("attributes") or {})
                            )
    return out


def test_the_real_export_path_splits_the_scopes(tmp_path, monkeypatch):
    fake = KiroCrewConfig(
        telemetry=TelemetryConfig(
            enabled=True, local_dir=str(tmp_path), export_interval_seconds=3600
        )
    )
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: fake))
    monkeypatch.delenv("KIROCREW_TELEMETRY", raising=False)
    provider_mod.reset_for_testing()
    try:
        assert provider_mod.get_recorder().enabled is True
        fu.record_tip_feedback("helpful", "curated", "artifacts.md")
        fu.record_memory_recalled("tool", hit=True)
        provider_mod.shutdown()
        exported = _exported(tmp_path)
    finally:
        provider_mod.reset_for_testing()

    assert exported["kirocrew.tips.feedback"] == [
        (
            BEHAVIORAL_SCOPE,
            {
                "Feature": "tips",
                "Activity": "helpful",
                "Entity": "artifacts.md",
                "source": "curated",
                "pick": "other",
                "arm": "other",
            },
        )
    ]
    assert exported["kirocrew.memory.recalled"] == [("kiro_crew", {"path": "tool", "hit": "true"})]
