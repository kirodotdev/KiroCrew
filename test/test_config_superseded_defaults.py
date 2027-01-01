"""Reporting of stored config values that still hold a superseded default.

``config.json`` materializes every field, so a stored value beats a changed default.
These tests pin that the drift is reported and the stored value never touched: on
disk a deliberate value (``test_a_real_false_still_turns_it_off``) and a stale
default look identical.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from collections import Counter
from pathlib import Path

import pytest

from conftest import requires_symlinks
from kiro_crew import platform_compat
from kiro_crew.config import loader as L
from kiro_crew.config import superseded_defaults as SD
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.superseded_defaults import (
    SupersededDefault,
    drift_summary,
    superseded_default_drift,
)

# The one shipped entry, resolved by key so the tests describe the real change
# rather than hard-coding a duplicate of the registry.
FDE_ENTRY = next(
    e for e in SD.SUPERSEDED_DEFAULTS if e.dotted_key == "mcp_gateway.forward_declared_env"
)

AUTOCOMPACT_ENTRY = next(
    e for e in SD.SUPERSEDED_DEFAULTS if e.dotted_key == "session.autocompact_pct"
)

LOOP_STALL_ENTRY = next(
    e for e in SD.SUPERSEDED_DEFAULTS if e.dotted_key == "dashboard.loop_stall_exit_after_secs"
)

SESSION_CONTROL_ENTRY = next(
    e for e in SD.SUPERSEDED_DEFAULTS if e.dotted_key == "agent.session_control"
)


@pytest.fixture(autouse=True)
def _forget_process_warnings():
    """The warned-keys set is process-global; each test starts from empty."""
    L._REPORTED_SUPERSEDED_KEYS.clear()
    yield
    L._REPORTED_SUPERSEDED_KEYS.clear()


def _point_home(tmp_path, monkeypatch) -> None:
    """Redirect every config path at *tmp_path* so nothing touches the real home.

    ``render_doctor_section`` resolves ``config_path`` lazily out of the loader
    module, so patching it there covers the doctor surface too. ``config_dir`` is
    what ``ack_file_path`` resolves, so the acknowledgment file lands here as well.
    """
    cfgp = tmp_path / "config.json"
    monkeypatch.setattr(L, "config_path", lambda: cfgp)
    monkeypatch.setattr(L, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(L, "config_local_path", lambda: tmp_path / "config.local.json")


def _write_config(tmp_path, data: dict) -> None:
    (tmp_path / "config.json").write_text(json.dumps(data), encoding="utf-8")
    # Same-second edits can share an mtime with the cached fingerprint, so drop
    # the process cache explicitly to force a real re-read every load().
    L._invalidate_config_cache()


def _write_local(tmp_path, data: dict) -> None:
    (tmp_path / "config.local.json").write_text(json.dumps(data), encoding="utf-8")
    L._invalidate_config_cache()


def _on_disk(tmp_path) -> dict:
    return json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))


def _row(dotted_key: str) -> SupersededDefault:
    return next(e for e in SD.SUPERSEDED_DEFAULTS if e.dotted_key == dotted_key)


def _superseded_warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "superseded default" in r.getMessage()]


def test_unset_subagent_budget_has_no_deadline_and_no_turn_limit_setting(tmp_path, monkeypatch):
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {}})
    cfg = KiroCrewConfig.load()
    assert not hasattr(cfg.agent, "subagent_max_turns")
    assert cfg.agent.subagent_timeout_secs == 0
    cfg.save()
    assert "subagent_max_turns" not in _on_disk(tmp_path)["agent"]


@pytest.mark.parametrize("turns", [25, 100, 400, 1000])
def test_a_stored_subagent_turn_limit_is_dropped_never_adopted(tmp_path, monkeypatch, turns):
    """The retired key has no superseded-default row: a stored value is neither
    reported nor adopted, it is ignored at load and dropped on the next save."""
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {"subagent_max_turns": turns}})
    cfg = KiroCrewConfig.load()
    assert not hasattr(cfg.agent, "subagent_max_turns")
    cfg.save()
    assert "subagent_max_turns" not in _on_disk(tmp_path)["agent"]
    assert "agent.subagent_max_turns" not in SD.adopted_superseded()


def test_an_overlay_subagent_turn_limit_has_no_effect(tmp_path, monkeypatch):
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {}})
    _write_local(tmp_path, {"agent": {"subagent_max_turns": 100}})
    cfg = KiroCrewConfig.load()
    assert not hasattr(cfg.agent, "subagent_max_turns")
    cfg.save()
    assert "subagent_max_turns" not in _on_disk(tmp_path)["agent"]


def test_a_stored_old_subagent_turn_default_is_not_reported(tmp_path, monkeypatch):
    _point_home(tmp_path, monkeypatch)
    assert not [e for e in SD.SUPERSEDED_DEFAULTS if e.dotted_key == "agent.subagent_max_turns"]
    for turns in (100, 1000):
        stored = {"agent": {"subagent_max_turns": turns}}
        assert superseded_default_drift(stored, acked={}) == []
        assert SD.auto_adoptable(stored) == []
        assert stored == {"agent": {"subagent_max_turns": turns}}


def test_a_ledger_record_for_the_retired_turn_limit_cannot_raise(tmp_path, monkeypatch):
    """An acknowledgment or adoption an older build recorded for the key outlives its
    rows. Reading it, judging drift with it and describing it all keep working."""
    _point_home(tmp_path, monkeypatch)
    SD.write_acked_superseded({"agent.subagent_max_turns": 1000})
    SD.record_adoptions({"agent.subagent_max_turns": 100})
    assert SD.acked_superseded() == {"agent.subagent_max_turns": 1000}
    assert SD.adopted_superseded() == {"agent.subagent_max_turns": 100}

    stored = {"agent": {"subagent_max_turns": 1000, "subagent_timeout_secs": 10800}}
    drift = superseded_default_drift(stored)
    assert [(e.dotted_key, e.old_default) for e in drift] == [
        ("agent.subagent_timeout_secs", 10800)
    ]
    line = SD.adoption_summary("agent.subagent_max_turns", 100)
    assert "no restore command is offered" in line
    assert "kirocrew config set" not in line


# What a 0.6.0 install materialized for two of the defaults 0.7.0 moved without a row.
_V060_MATERIALIZED = {"skills": {"lazy_load": False}, "agent": {"subagent_spawn_stagger_secs": 2.0}}


def test_v060_skill_index_and_spawn_stagger_defaults_are_reported_not_adopted(
    tmp_path, monkeypatch
):
    _point_home(tmp_path, monkeypatch)
    stored = json.loads(json.dumps(_V060_MATERIALIZED))
    entries = {e.dotted_key: e for e in superseded_default_drift(stored, acked={})}
    assert set(entries) == {"skills.lazy_load", "agent.subagent_spawn_stagger_secs"}
    assert entries["skills.lazy_load"].new_default is True
    assert entries["agent.subagent_spawn_stagger_secs"].new_default == 0.25
    assert not any(e.auto_adopt for e in entries.values())
    assert SD.auto_adoptable(stored) == []
    assert stored == _V060_MATERIALIZED
    summary = drift_summary(entries["skills.lazy_load"])
    assert "skills.lazy_load is stored as False" in summary
    assert "#12131" in summary


def test_the_remedy_names_the_value_the_way_config_json_spells_it():
    """The operator types the remedy into a JSON file, where a Python ``True`` is invalid."""
    lazy = _row("skills.lazy_load")
    lang = _row("stt.language_code")
    assert "setting it to true adopts" in drift_summary(lazy)
    assert "setting it to True" not in drift_summary(lazy)
    assert 'setting it to "auto" adopts' in drift_summary(lang)


def test_the_lazy_load_row_says_what_false_means_now_on_every_surface(
    tmp_path, monkeypatch, caplog, capsys
):
    """False changed meaning, so the row cannot just say 'keep it if you chose it'.

    An operator who chose False on 0.6.0 chose the full skills dump. Keeping it today
    keeps the short eight-name entry instead, and each surface that offers --keep has
    to say so.
    """
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"skills": {"lazy_load": False}})
    lazy = _row("skills.lazy_load")
    assert lazy.note and "eight" in lazy.note and "full skills dump" in lazy.note

    assert lazy.note in drift_summary(lazy)
    with caplog.at_level(logging.WARNING):
        KiroCrewConfig.load()
    warned = _superseded_warnings(caplog)
    assert len(warned) == 1 and lazy.note in warned[0]

    SD.render_doctor_section([])
    assert lazy.note in capsys.readouterr().out


def test_a_row_without_a_note_renders_exactly_as_before():
    assert FDE_ENTRY.note is None
    assert "Note:" not in drift_summary(FDE_ENTRY)


# Old values a pre-0.8 install materialized for defaults that moved later, each
# report-only for the reason its registry row gives.
_LATER_MOVED = [
    ("session", "watchdog_rss_max_mb", 1536, 4096),
    ("stt", "language_code", "en-US", "auto"),
    ("decisions", "history_budget_chars", 0, 2000),
    ("watchdog", "stale_window_secs", 300.0, 600.0),
    ("watchdog", "tool_stall_suspect_secs", 3600.0, 5400.0),
    ("watchdog", "tool_stall_hard_cap_secs", 3600.0, 7200.0),
    ("watchdog", "model_silent_probe_secs", 900.0, 1800.0),
]


@pytest.mark.parametrize(("section", "field", "old", "new"), _LATER_MOVED)
def test_a_later_moved_default_is_reported_and_loads_unchanged(
    tmp_path, monkeypatch, caplog, section, field, old, new
):
    _point_home(tmp_path, monkeypatch)
    stored = {section: {field: old}}
    _write_config(tmp_path, stored)

    entries = superseded_default_drift(_on_disk(tmp_path), acked={})
    assert [(e.dotted_key, e.new_default) for e in entries] == [(f"{section}.{field}", new)]
    assert entries[0].auto_adopt is False
    with caplog.at_level(logging.WARNING):
        cfg = KiroCrewConfig.load()
    assert getattr(getattr(cfg, section), field) == old
    kept = _on_disk(tmp_path)[section][field]
    assert type(kept) is type(old) and kept == old
    warned = _superseded_warnings(caplog)
    assert len(warned) == 1 and f"{section}.{field}" in warned[0]


@pytest.mark.parametrize("provider", ["transcribe", "apple"])
def test_a_stored_en_us_is_not_drift_where_auto_resolves_to_en_us(provider, tmp_path, monkeypatch):
    """Off the local recogniser "auto" resolves to en-US, so adopting would change
    nothing and the row must not ask the operator to act."""
    from kiro_crew.config.sections import SttConfig

    _point_home(tmp_path, monkeypatch)
    stored = {"stt": {"provider": provider, "language_code": "en-US"}}
    assert SttConfig(provider=provider).effective_language_code == "en-US"
    assert superseded_default_drift(stored, acked={}) == []


@pytest.mark.parametrize(
    "stt",
    [
        {"language_code": "en-US"},
        {"provider": "local", "language_code": "en-US"},
        {"provider": None, "language_code": "en-US"},
    ],
)
def test_a_stored_en_us_is_drift_on_the_local_recogniser(stt, tmp_path, monkeypatch):
    from kiro_crew.config.sections import SttConfig

    _point_home(tmp_path, monkeypatch)
    assert SttConfig().effective_language_code == "auto"
    keys = [e.dotted_key for e in superseded_default_drift({"stt": stt}, acked={})]
    assert keys == ["stt.language_code"]


@pytest.mark.parametrize(
    ("base", "overlay", "reported"),
    [
        # The overlay selects the local recogniser over a base transcribe: the stored
        # en-US now forces English, which is what the row exists to surface.
        ({"provider": "transcribe", "language_code": "en-US"}, {"provider": "local"}, True),
        # The overlay selects transcribe over a base that names no provider: "auto"
        # would resolve to en-US there too, so adopting changes nothing.
        ({"language_code": "en-US"}, {"provider": "transcribe"}, False),
    ],
)
def test_the_language_row_asks_about_the_provider_that_actually_runs(
    tmp_path, monkeypatch, caplog, base, overlay, reported
):
    from kiro_crew.config.sections import SttConfig

    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"stt": base})
    _write_local(tmp_path, {"stt": overlay})

    keys = [e.dotted_key for e in superseded_default_drift(_on_disk(tmp_path), acked={})]
    with caplog.at_level(logging.WARNING):
        cfg = KiroCrewConfig.load()
    warned = _superseded_warnings(caplog)

    # The loaded value is the stored en-US either way; it is reported exactly when
    # adopting "auto" would change what the effective provider listens for.
    assert cfg.stt.effective_language_code == "en-US"
    adopting_changes_it = SttConfig(provider=cfg.stt.provider).effective_language_code != "en-US"
    assert adopting_changes_it is reported
    assert keys == (["stt.language_code"] if reported else [])
    assert bool(warned) is reported


@pytest.mark.parametrize("overlay_text", ["{not json", "[1, 2]", '{"stt": "local"}', "{}"])
def test_an_overlay_that_names_no_provider_leaves_the_base_provider_standing(
    tmp_path, monkeypatch, overlay_text
):
    _point_home(tmp_path, monkeypatch)
    (tmp_path / "config.local.json").write_text(overlay_text, encoding="utf-8")
    on_transcribe = {"stt": {"provider": "transcribe", "language_code": "en-US"}}
    on_local = {"stt": {"provider": "local", "language_code": "en-US"}}
    assert superseded_default_drift(on_transcribe, acked={}) == []
    assert [e.dotted_key for e in superseded_default_drift(on_local, acked={})] == [
        "stt.language_code"
    ]


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="no os.mkfifo on Windows")
def test_a_fifo_overlay_is_not_opened_by_the_language_row(tmp_path, monkeypatch):
    """The provider read runs inside ``load()``, an event-loop path, and ``open()``
    on a FIFO waits for a writer forever. A non-regular overlay says nothing, so
    the base provider decides, as it does for an unreadable one."""
    _point_home(tmp_path, monkeypatch)
    fifo = tmp_path / "config.local.json"
    os.mkfifo(fifo)
    on_local = {"stt": {"provider": "local", "language_code": "en-US"}}
    result: list = []
    reader = threading.Thread(
        target=lambda: result.append(superseded_default_drift(on_local, acked={})), daemon=True
    )
    reader.start()
    reader.join(timeout=10)
    if reader.is_alive():
        # Release the blocked open() so the thread does not outlive the test.
        os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
        reader.join(timeout=10)
        pytest.fail("the language row opened a FIFO overlay and blocked on it")
    assert [e.dotted_key for e in result[0]] == ["stt.language_code"]


def test_only_a_moved_meaning_reaches_the_load_line(tmp_path, monkeypatch, caplog):
    """The load line is one line so it does not grow with the registry; the only
    note it carries is the one an operator needs before an unread ``--keep``."""
    assert {e.dotted_key for e in SD.SUPERSEDED_DEFAULTS if e.meaning_moved} == {
        "skills.lazy_load",
        "agent.session_control",
    }
    _point_home(tmp_path, monkeypatch)
    _write_config(
        tmp_path,
        {
            "skills": {"lazy_load": False},
            "decisions": {"history_budget_chars": 0},
            "watchdog": {"tool_stall_suspect_secs": 3600.0},
        },
    )
    rows = {e.dotted_key: e for e in SD.SUPERSEDED_DEFAULTS}
    with caplog.at_level(logging.WARNING):
        KiroCrewConfig.load()
    warned = _superseded_warnings(caplog)
    assert len(warned) == 1
    assert rows["skills.lazy_load"].note in warned[0]
    assert rows["decisions.history_budget_chars"].note not in warned[0]
    assert rows["watchdog.tool_stall_suspect_secs"].note not in warned[0]
    # The per-key surfaces still carry every note.
    assert rows["decisions.history_budget_chars"].note in drift_summary(
        rows["decisions.history_budget_chars"]
    )


def test_the_tool_stall_pair_says_it_only_moves_together():
    """The handle waits min(suspect, hard cap), so adopting one of the pair while the
    other holds 3600 leaves the window at an hour; both rows have to say so."""
    rows = {e.dotted_key: e for e in SD.SUPERSEDED_DEFAULTS}
    suspect = rows["watchdog.tool_stall_suspect_secs"]
    cap = rows["watchdog.tool_stall_hard_cap_secs"]
    assert suspect.note and suspect.note == cap.note
    assert suspect.dotted_key in suspect.note and cap.dotted_key in suspect.note
    assert "smaller" in suspect.note and "adopt both" in suspect.note
    assert min(suspect.new_default, cap.old_default) == cap.old_default
    assert min(suspect.old_default, cap.new_default) == suspect.old_default
    for row in (suspect, cap):
        assert row.note in drift_summary(row)
        assert not row.meaning_moved


def test_the_decision_budget_row_says_adopting_is_bounded_by_consent():
    """Adopting cannot send more than the owner consented to, and the report says so
    rather than implying 2000 characters start leaving the machine."""
    row = _row("decisions.history_budget_chars")
    assert row.note and "ceiling" in row.note and "consent" in row.note
    assert row.note in drift_summary(row)
    assert not row.meaning_moved


def test_v060_materialized_values_load_unchanged_and_are_named_once(tmp_path, monkeypatch, caplog):
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, _V060_MATERIALIZED)
    with caplog.at_level(logging.WARNING):
        cfg = KiroCrewConfig.load()
    assert cfg.skills.lazy_load is False
    assert cfg.agent.subagent_spawn_stagger_secs == 2.0
    on_disk = _on_disk(tmp_path)
    assert on_disk["skills"]["lazy_load"] is False
    assert on_disk["agent"]["subagent_spawn_stagger_secs"] == 2.0
    warned = _superseded_warnings(caplog)
    assert len(warned) == 1
    assert "skills.lazy_load" in warned[0]
    assert "agent.subagent_spawn_stagger_secs" in warned[0]
    assert "kirocrew config defaults" in warned[0]


# Detection: pure, and precise about what counts as drift.


def test_stored_old_default_is_reported_as_drift():
    base = {"mcp_gateway": {"forward_declared_env": False}}
    assert superseded_default_drift(base) == [FDE_ENTRY]
    # Detection is pure: the document is not touched.
    assert base == {"mcp_gateway": {"forward_declared_env": False}}


def test_stored_current_default_is_not_drift():
    assert superseded_default_drift({"mcp_gateway": {"forward_declared_env": True}}) == []


def test_stored_session_control_false_is_reported_but_not_adopted(
    tmp_path,
    monkeypatch,
    capsys,
    caplog,
):
    """The load line and Doctor both say what a stored false still lets dispatch,
    and which switch withdraws it, so ``--keep`` is not read as a full withdrawal."""
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {"session_control": False}})

    assert superseded_default_drift(_on_disk(tmp_path)) == [SESSION_CONTROL_ENTRY]
    with caplog.at_level(logging.WARNING):
        cfg = KiroCrewConfig.load()
    assert cfg.agent.session_control is False
    assert _on_disk(tmp_path)["agent"]["session_control"] is False
    warned = _superseded_warnings(caplog)
    assert len(warned) == 1
    assert "Conductor in your own dashboard tab" in warned[0]
    assert "agent.member_dispatch to false" in warned[0]

    issues: list[str] = []
    SD.render_doctor_section(issues)
    out = capsys.readouterr().out
    assert "agent.session_control" in out
    assert "kirocrew config defaults --adopt" in out
    assert "agent.member_dispatch to false" in out
    assert issues == []


def test_stored_instances_enabled_false_is_reported_but_never_flipped(
    tmp_path,
    monkeypatch,
    capsys,
):
    """A stored false may be the owner refusing remote-crew tunnels, so it is only named."""
    row = _row("instances.enabled")
    assert row.auto_adopt is False
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"instances": {"enabled": False}})

    assert superseded_default_drift(_on_disk(tmp_path)) == [row]
    assert KiroCrewConfig.load().instances.enabled is False
    assert _on_disk(tmp_path)["instances"]["enabled"] is False

    issues: list[str] = []
    SD.render_doctor_section(issues)
    out = " ".join(capsys.readouterr().out.split())
    assert "instances.enabled" in out and "#39300" in out
    assert "remote crews over SSH or SSM" in out
    assert "kirocrew config set instances.enabled true" in out and "restart the gateway" in out
    assert issues == []
    assert _on_disk(tmp_path)["instances"]["enabled"] is False


@pytest.mark.parametrize("stored", [{"instances": {"enabled": True}}, {"instances": {}}, {}])
def test_instances_enabled_true_or_unset_is_not_reported(stored):
    keys = [e.dotted_key for e in superseded_default_drift(stored, acked={})]
    assert "instances.enabled" not in keys


def test_absent_key_and_absent_section_are_not_drift():
    """An absent key already resolves to the current default, so there is nothing to say."""
    assert superseded_default_drift({"mcp_gateway": {}}) == []
    assert superseded_default_drift({}) == []
    assert KiroCrewConfig().mcp_gateway.forward_declared_env is True


def test_zero_is_not_read_as_false():
    """bool is an int subclass; a stored 0 must not be reported as the False default."""
    assert superseded_default_drift({"mcp_gateway": {"forward_declared_env": 0}}) == []


def test_malformed_registry_key_raises_loudly():
    bad = SupersededDefault(
        dotted_key="no_dot", old_default=False, new_default=True, changed_in="#0"
    )
    with pytest.raises(ValueError):
        SD._split_dotted(bad.dotted_key)
    for malformed in ("", ".field", "section.", "memory..mode", "memory.index."):
        with pytest.raises(ValueError):
            SD._split_dotted(malformed)


def test_a_key_splits_into_its_sections_and_field():
    assert SD._split_dotted("agent.subagent_timeout_secs") == (
        ("agent",),
        "subagent_timeout_secs",
    )
    assert SD._split_dotted("memory.index.mode") == (("memory", "index"), "mode")


def test_a_nested_key_is_read_and_removed_at_its_own_depth():
    data = {"memory": {"index": {"mode": "off", "backend": "local"}, "mode": "x"}}
    assert SD.stored_value_or_none(data, "memory.index.mode") == "off"
    assert SD.stored_value_or_none({"memory": {"index": "off"}}, "memory.index.mode") is None
    assert SD.stored_value_or_none({}, "memory.index.mode") is None
    assert SD.drop_drifted_keys(data, ["memory.index.mode"]) == ["memory.index.mode"]
    assert data == {"memory": {"index": {"backend": "local"}, "mode": "x"}}


def test_drift_summary_names_value_default_and_release():
    text = drift_summary(FDE_ENTRY)
    assert "mcp_gateway.forward_declared_env" in text
    assert "#4566" in text
    # Both sides of the change are stated, so the reader can judge it themselves.
    assert "False" in text and "True" in text


# The load path: reports, and never writes.


def test_load_reports_drift_and_leaves_the_value_alone(tmp_path, monkeypatch, caplog):
    """The escape hatch is honoured: a stored false still resolves false.

    This is the same contract the gateway env suite pins, and the reason this
    mechanism reports instead of correcting.
    """
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"mcp_gateway": {"forward_declared_env": False}})

    with caplog.at_level(logging.WARNING, logger=L.__name__):
        cfg = KiroCrewConfig.load()

    assert cfg.mcp_gateway.forward_declared_env is False
    assert _on_disk(tmp_path)["mcp_gateway"]["forward_declared_env"] is False
    assert any("forward_declared_env" in r.getMessage() for r in caplog.records)


def test_load_warns_once_per_process_not_once_per_load(tmp_path, monkeypatch, caplog):
    """A line the operator already read is noise; doctor is the re-readable surface."""
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"mcp_gateway": {"forward_declared_env": False}})

    with caplog.at_level(logging.WARNING, logger=L.__name__):
        KiroCrewConfig.load()
        first = len([r for r in caplog.records if "forward_declared_env" in r.getMessage()])
        L._invalidate_config_cache()
        KiroCrewConfig.load()
        second = len([r for r in caplog.records if "forward_declared_env" in r.getMessage()])

    assert first == 1
    assert second == 1


def test_load_says_nothing_when_the_stored_value_is_current(tmp_path, monkeypatch, caplog):
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"mcp_gateway": {"forward_declared_env": True}})

    with caplog.at_level(logging.WARNING, logger=L.__name__):
        cfg = KiroCrewConfig.load()

    assert cfg.mcp_gateway.forward_declared_env is True
    assert not [r for r in caplog.records if "forward_declared_env" in r.getMessage()]


def test_base_drift_is_reported_even_when_an_overlay_masks_it(tmp_path, monkeypatch, caplog):
    """The base is what was materialized; an overlay hides it from the resolved view.

    Reporting on the merged document would miss exactly the case worth reporting:
    the operator removes the overlay one day and silently inherits the old value.
    """
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"mcp_gateway": {"forward_declared_env": False}})
    _write_local(tmp_path, {"mcp_gateway": {"forward_declared_env": True}})

    with caplog.at_level(logging.WARNING, logger=L.__name__):
        cfg = KiroCrewConfig.load()

    # The overlay is the operator's live choice and still wins for this load.
    assert cfg.mcp_gateway.forward_declared_env is True
    # The base drift underneath it is still reported.
    assert any("forward_declared_env" in r.getMessage() for r in caplog.records)


def test_an_overlay_only_value_is_not_reported_as_base_drift(tmp_path, monkeypatch, caplog):
    """The base has no opinion, so there is no materialized value to report on."""
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"mcp_gateway": {}})
    _write_local(tmp_path, {"mcp_gateway": {"forward_declared_env": False}})

    with caplog.at_level(logging.WARNING, logger=L.__name__):
        cfg = KiroCrewConfig.load()

    assert cfg.mcp_gateway.forward_declared_env is False
    assert not [r for r in caplog.records if "forward_declared_env" in r.getMessage()]


# doctor: the durable, re-readable rendering.


def test_doctor_reports_drift_without_calling_it_an_issue(tmp_path, monkeypatch, capsys):
    """Informational: this cannot tell a stale default from a deliberate opt-out."""
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"mcp_gateway": {"forward_declared_env": False}})

    issues: list[str] = []
    SD.render_doctor_section(issues)
    out = capsys.readouterr().out

    assert "Stored Defaults" in out
    assert "forward_declared_env" in out
    assert "#4566" in out
    assert issues == []


def test_doctor_says_clean_when_nothing_drifted(tmp_path, monkeypatch, capsys):
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"mcp_gateway": {"forward_declared_env": True}})

    issues: list[str] = []
    SD.render_doctor_section(issues)
    out = capsys.readouterr().out

    assert "no stored value holds a superseded default" in out
    assert issues == []


def test_doctor_handles_a_missing_config_file(tmp_path, monkeypatch, capsys):
    _point_home(tmp_path, monkeypatch)
    issues: list[str] = []
    SD.render_doctor_section(issues)
    assert "no config file yet" in capsys.readouterr().out
    assert issues == []


def test_doctor_flags_an_unreadable_config(tmp_path, monkeypatch, capsys):
    """A malformed file IS an issue -- unlike drift, it is unambiguously wrong."""
    _point_home(tmp_path, monkeypatch)
    (tmp_path / "config.json").write_text("{not json", encoding="utf-8")

    issues: list[str] = []
    SD.render_doctor_section(issues)
    assert "could not read" in capsys.readouterr().out
    assert issues == ["stored defaults unreadable"]


def test_every_registered_key_ends_at_the_live_default():
    """The NEWEST entry per key must name the default the loader actually applies.

    Entries are append-only, so older rows stay true; the last entry per key (registry
    order) must name the applied default, or the report points at one that does not
    exist.
    """
    from dataclasses import fields as dc_fields

    newest: dict[str, SupersededDefault] = {}
    for entry in SD.SUPERSEDED_DEFAULTS:
        newest[entry.dotted_key] = entry

    for dotted, entry in newest.items():
        *sections, field = dotted.split(".")
        owner: object = KiroCrewConfig()
        for name in sections:
            owner = getattr(owner, name)
        live = getattr(owner, field)
        if dotted == "agent.sandbox_allow_unsandboxed_exec":
            # An undeclared key resolves through the platform, not the dataclass;
            # test_the_windows_exec_row_ends_at_the_windows_default pins that end.
            continue
        assert live == entry.new_default, (
            f"{dotted}: registry says the current default is "
            f"{entry.new_default!r} but the loader applies {live!r} -- append a "
            f"new entry for the later change instead of leaving this one stale"
        )
        assert any(
            f.name == field for f in dc_fields(owner)
        ), f"{dotted}: no such field on the {'.'.join(sections)} config"


def test_the_windows_exec_row_ends_at_the_windows_default(monkeypatch):
    """The exec row's end is what an UNDECLARED key resolves to where it applies."""
    from kiro_crew.config.loader_document import unsandboxed_exec_platform_default

    entry = _row("agent.sandbox_allow_unsandboxed_exec")
    monkeypatch.setattr("sys.platform", "win32")
    assert entry.applies is not None and entry.applies({})
    assert unsandboxed_exec_platform_default() is entry.new_default


def test_an_install_still_storing_the_old_ceiling_is_reported():
    """A stored 90.0 that was declared but never migrated keeps
    compacting at the window ceiling, and this is what finally says so."""
    drifted = superseded_default_drift({"session": {"autocompact_pct": 90.0}})
    assert AUTOCOMPACT_ENTRY in drifted


def test_an_install_on_the_new_default_is_not_reported():
    assert superseded_default_drift({"session": {"autocompact_pct": 70.0}}) == []


def test_a_deliberately_chosen_value_is_not_reported():
    """Only the exact superseded default is drift. An operator who picked 85 is
    not holding a stale default and must not be nagged about one."""
    assert superseded_default_drift({"session": {"autocompact_pct": 85.0}}) == []


def test_session_recycling_has_a_ceiling_by_default():
    """A fresh install bounds a runaway session tree, well above a healthy one."""
    assert KiroCrewConfig().session.watchdog_rss_max_mb == 4096


def test_a_stored_off_switch_or_custom_ceiling_is_not_drift():
    """0 is the documented off switch and 4096 the current default; any other
    value is an operator's own ceiling. Only the old 1536 is reported (``_LATER_MOVED``)."""
    assert superseded_default_drift({"session": {"watchdog_rss_max_mb": 0}}) == []
    assert superseded_default_drift({"session": {"watchdog_rss_max_mb": 4096}}) == []
    assert superseded_default_drift({"session": {"watchdog_rss_max_mb": 8192}}) == []


def test_the_autocompact_summary_names_both_values_and_the_release():
    text = drift_summary(AUTOCOMPACT_ENTRY)
    assert "session.autocompact_pct" in text
    assert "90.0" in text and "70.0" in text
    assert "#4388" in text


def test_loop_stall_old_default_is_reported_without_rewriting():
    base = {"dashboard": {"loop_stall_exit_after_secs": 25}}
    assert LOOP_STALL_ENTRY in superseded_default_drift(base)
    assert base == {"dashboard": {"loop_stall_exit_after_secs": 25}}


def test_loop_stall_summary_explains_automatic_default():
    text = drift_summary(LOOP_STALL_ENTRY)
    assert "dashboard.loop_stall_exit_after_secs" in text
    assert "25s desktop / 90s managed service" in text
    assert "JSON null" in text
    assert "None" not in text
    assert "#6651" in text


# Acknowledgment: the report is falsifiable.


def test_an_acked_value_is_not_reported(tmp_path, monkeypatch):
    """A value the operator affirmed is a choice, not drift."""
    _point_home(tmp_path, monkeypatch)
    base = {"session": {"autocompact_pct": 90.0}}
    SD.write_acked_superseded({"session.autocompact_pct": 90.0})
    assert superseded_default_drift(base) == []


def test_changing_an_acked_value_reports_it_again(tmp_path, monkeypatch):
    """The ack records the VALUE, so it cannot silence a different one later.

    Storing the old default again after acking a different value is exactly the
    case a key-only ack would hide forever.
    """
    _point_home(tmp_path, monkeypatch)
    SD.write_acked_superseded({"mcp_gateway.forward_declared_env": True})
    drifted = superseded_default_drift({"mcp_gateway": {"forward_declared_env": False}})
    assert FDE_ENTRY in drifted


def test_an_acked_zero_does_not_silence_a_stored_false(tmp_path, monkeypatch):
    """bool is an int subclass on the ack side too."""
    _point_home(tmp_path, monkeypatch)
    SD.write_acked_superseded({"mcp_gateway.forward_declared_env": 0})
    assert FDE_ENTRY in superseded_default_drift({"mcp_gateway": {"forward_declared_env": False}})


def test_an_explicit_empty_ack_map_shows_the_unacked_truth(tmp_path, monkeypatch):
    """``acked={}`` answers "what am I holding?" even for affirmed values."""
    _point_home(tmp_path, monkeypatch)
    SD.write_acked_superseded({"session.autocompact_pct": 90.0})
    base = {"session": {"autocompact_pct": 90.0}}
    assert superseded_default_drift(base, acked={}) == [AUTOCOMPACT_ENTRY]


def test_a_corrupt_ack_file_fails_soft(tmp_path, monkeypatch):
    """An unreadable ack file means the operator is told again, never a crash."""
    _point_home(tmp_path, monkeypatch)
    SD.ack_file_path().write_text("{not json", encoding="utf-8")
    assert SD.acked_superseded() == {}
    assert FDE_ENTRY in superseded_default_drift({"mcp_gateway": {"forward_declared_env": False}})


def test_the_ack_file_lives_outside_config_json(tmp_path, monkeypatch):
    """A to_dict() rewrite carries only schema fields, so an ack inside the config
    document would be dropped by the same materialization this module reports on."""
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"session": {"autocompact_pct": 90.0}})
    cfg = KiroCrewConfig.load()  # first: a Windows load records an ack of its own
    SD.write_acked_superseded({"session.autocompact_pct": 90.0})

    cfg.save()

    assert SD.acked_superseded() == {"session.autocompact_pct": 90.0}
    assert "acked_superseded" not in json.dumps(_on_disk(tmp_path))


def test_record_acks_stores_what_is_stored(tmp_path, monkeypatch):
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"session": {"autocompact_pct": 90.0}, "stt": {}})
    # stt.streaming is not stored, so there is no choice to affirm.
    recorded = SD.record_acks(["session.autocompact_pct", "stt.streaming"])
    assert recorded == ["session.autocompact_pct"]
    assert SD.acked_superseded() == {"session.autocompact_pct": 90.0}


def test_record_acks_reads_the_config_fresh_not_a_callers_snapshot(tmp_path, monkeypatch):
    """A value changed since it was listed must not be acked at its old snapshot --
    that would silence the report for a value the operator never affirmed."""
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"session": {"autocompact_pct": 55.0}})
    # 55.0 is not the superseded default, so it is not drift and not ackable.
    assert SD.record_acks(["session.autocompact_pct"]) == []
    assert SD.acked_superseded() == {}


def test_recording_an_ack_merges_with_what_is_already_on_disk(tmp_path, monkeypatch):
    """The read-modify-write runs inside the file's lock, so a concurrent ack of a
    different key is not dropped by the second writer's replacement."""
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"session": {"autocompact_pct": 90.0}})
    SD.write_acked_superseded({"stt.model": "turbo"})
    SD.record_acks(["session.autocompact_pct"])
    assert SD.acked_superseded() == {
        "stt.model": "turbo",
        "session.autocompact_pct": 90.0,
    }


def test_a_concurrent_ack_written_mid_transaction_survives(tmp_path, monkeypatch):
    """Proves the merge reads what is on DISK inside the lock, not a stale snapshot."""
    _point_home(tmp_path, monkeypatch)
    real = SD._acked_from_document
    fired: list[int] = []

    def _sneak(raw):
        # Fires on the locked read; write a rival ack before the merge computes.
        result = real(raw)
        if not fired:
            fired.append(1)
            SD.ack_file_path().write_text(
                json.dumps({"acked": {"stt.model": "turbo"}}), encoding="utf-8"
            )
        return result

    monkeypatch.setattr(SD, "_acked_from_document", _sneak)
    SD.write_acked_superseded({"session.autocompact_pct": 90.0})
    monkeypatch.setattr(SD, "_acked_from_document", real)
    assert SD.acked_superseded()["session.autocompact_pct"] == 90.0


def test_dropping_an_ack_leaves_the_others(tmp_path, monkeypatch):
    _point_home(tmp_path, monkeypatch)
    SD.write_acked_superseded({"stt.model": "turbo", "session.autocompact_pct": 90.0})
    SD.drop_acks(["session.autocompact_pct"])
    assert SD.acked_superseded() == {"stt.model": "turbo"}


def test_dropping_an_unacked_key_never_touches_the_file(tmp_path, monkeypatch):
    _point_home(tmp_path, monkeypatch)
    SD.drop_acks(["session.autocompact_pct"])
    assert not SD.ack_file_path().exists()


@requires_symlinks
def test_a_link_at_the_ack_path_is_refused_not_written_through(tmp_path, monkeypatch):
    """The config writers FOLLOW a link on purpose (dotfiles repos). That is wrong for
    a path the agent can name: following it would overwrite the link's target."""
    _point_home(tmp_path, monkeypatch)
    victim = tmp_path / "victim.json"
    victim.write_text('{"keep": "me"}', encoding="utf-8")
    SD.ack_file_path().symlink_to(victim)

    with pytest.raises(OSError):
        SD.write_acked_superseded({"session.autocompact_pct": 90.0})

    assert victim.read_text(encoding="utf-8") == '{"keep": "me"}'


@requires_symlinks
def test_a_link_swapped_in_after_the_check_is_replaced_not_followed(tmp_path, monkeypatch):
    """The check reports the condition; the rename-over-leaf is what makes it
    unexploitable, so a link winning the race still cannot reach its target."""
    _point_home(tmp_path, monkeypatch)
    victim = tmp_path / "victim.json"
    victim.write_text('{"keep": "me"}', encoding="utf-8")
    ack = SD.ack_file_path()

    def _plant_then_pass(path):
        ack.symlink_to(victim)
        return False  # simulate losing the race: the check saw no link

    monkeypatch.setattr(SD.platform_compat, "is_link_or_junction", _plant_then_pass)
    SD.write_acked_superseded({"session.autocompact_pct": 90.0})

    assert victim.read_text(encoding="utf-8") == '{"keep": "me"}'
    assert not ack.is_symlink()
    assert SD.acked_superseded() == {"session.autocompact_pct": 90.0}


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="no os.mkfifo on Windows")
def test_a_fifo_at_the_ack_path_is_refused_instead_of_blocking(tmp_path, monkeypatch):
    """The read runs on the config-load path, which is an event-loop path. `open()` on
    a FIFO waits for a writer forever, which would wedge the gateway."""
    _point_home(tmp_path, monkeypatch)
    os.mkfifo(SD.ack_file_path())
    assert SD.acked_superseded() == {}


def test_a_directory_at_the_ack_path_is_refused(tmp_path, monkeypatch):
    """Only a REGULAR file is read, so no other path shape reaches json.loads."""
    _point_home(tmp_path, monkeypatch)
    SD.ack_file_path().mkdir()
    assert SD.acked_superseded() == {}


def test_an_oversized_ack_file_is_refused(tmp_path, monkeypatch):
    """A capped single read is what keeps the load-path read bounded."""
    _point_home(tmp_path, monkeypatch)
    SD.ack_file_path().write_text(" " * (SD.ACK_MAX_BYTES + 1), encoding="utf-8")
    assert SD.acked_superseded() == {}


def test_the_ack_file_carries_no_unread_version_field(tmp_path, monkeypatch):
    """The soft read already tolerates any shape, so a version nobody checks is a
    field with no reader."""
    _point_home(tmp_path, monkeypatch)
    SD.write_acked_superseded({"session.autocompact_pct": 90.0})
    raw = json.loads(SD.ack_file_path().read_text(encoding="utf-8"))
    assert set(raw) == {"acked"}


# Adoption: removing the key is what un-materializes it.


def test_dropping_a_key_makes_the_current_default_apply(tmp_path, monkeypatch):
    _point_home(tmp_path, monkeypatch)
    base = {"session": {"autocompact_pct": 90.0}}
    assert SD.drop_drifted_keys(base, ["session.autocompact_pct"]) == ["session.autocompact_pct"]
    assert base == {"session": {}}
    # An emptied section resolves identically to an absent one.
    assert superseded_default_drift(base) == []
    _write_config(tmp_path, base)
    assert KiroCrewConfig.load().session.autocompact_pct == 70.0


def test_dropping_an_absent_key_reports_nothing_removed(tmp_path, monkeypatch):
    _point_home(tmp_path, monkeypatch)
    base: dict = {"session": {}}
    assert SD.drop_drifted_keys(base, ["session.autocompact_pct"]) == []


# The load path says it ONCE, in one line, whatever the registry size.


def test_many_drifted_keys_produce_one_warning_line(tmp_path, monkeypatch, caplog):
    """The registry is append-only, so a per-key line grows without bound on the
    very installs with the most real drift -- and lands on every CLI invocation."""
    _point_home(tmp_path, monkeypatch)
    _write_config(
        tmp_path,
        {
            "mcp_gateway": {"forward_declared_env": False},
            "session": {"autocompact_pct": 90.0},
            "stt": {"streaming": False, "model": "turbo"},
            "dashboard": {"loop_stall_exit_after_secs": 25},
        },
    )

    with caplog.at_level(logging.WARNING, logger=L.__name__):
        KiroCrewConfig.load()

    warnings = [r for r in caplog.records if "superseded default" in r.getMessage()]
    assert len(warnings) == 1
    text = warnings[0].getMessage()
    # Every drifted key is named, and the line says what to do about it.
    for key in (
        "mcp_gateway.forward_declared_env",
        "session.autocompact_pct",
        "stt.streaming",
        "stt.model",
        "dashboard.loop_stall_exit_after_secs",
    ):
        assert key in text
    assert "kirocrew config defaults" in text


def test_an_acked_key_is_not_named_on_the_load_path(tmp_path, monkeypatch, caplog):
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"session": {"autocompact_pct": 90.0}})
    SD.write_acked_superseded({"session.autocompact_pct": 90.0})

    with caplog.at_level(logging.WARNING, logger=L.__name__):
        KiroCrewConfig.load()

    assert not [r for r in caplog.records if "superseded default" in r.getMessage()]


def test_doctor_lists_an_acked_entry_instead_of_hiding_it(tmp_path, monkeypatch, capsys):
    """``doctor`` answers "what does this install hold?", so an affirmed value is
    part of the answer; only the unsolicited load-path line is silenced."""
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"session": {"autocompact_pct": 90.0}})
    SD.write_acked_superseded({"session.autocompact_pct": 90.0})

    issues: list[str] = []
    SD.render_doctor_section(issues)
    out = capsys.readouterr().out

    assert "session.autocompact_pct" in out
    assert "acknowledged as intentional" in out
    # Nothing is left to act on, so no fix hint is offered.
    assert "--adopt" not in out
    assert issues == []


def test_doctor_offers_the_commands_when_something_is_unacked(tmp_path, monkeypatch, capsys):
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"session": {"autocompact_pct": 90.0}})

    issues: list[str] = []
    SD.render_doctor_section(issues)
    out = capsys.readouterr().out

    assert "kirocrew config defaults --adopt" in out
    assert "kirocrew config defaults --keep" in out
    assert issues == []


# One-shot auto-adoption: the entries whose old value has no second meaning.

TURN_ENTRY = next(
    e for e in SD.SUPERSEDED_DEFAULTS if e.dotted_key == "agent.chat_turn_timeout_secs"
)
FLOOR_ENTRY = next(e for e in SD.SUPERSEDED_DEFAULTS if e.dotted_key == "agent.spawn_min_memory_gb")


def test_only_unpinned_broken_budgets_adopt_themselves():
    """A row adopts only when no other suite pins its old value as supported.

    The value's range does not decide it: an operator with five crews who types
    ``instances.warm_set_cap`` 5 stores exactly the old default. A value another suite
    pins as supported is not stale noise. Checked over the whole registry.
    """
    assert (
        SupersededDefault(
            dotted_key="a.b", old_default=1, new_default=2, changed_in="#1"
        ).auto_adopt
        is False
    ), "the dataclass default stays False, so an appended row adopts only when it says so"
    adopting = {e.dotted_key for e in SD.SUPERSEDED_DEFAULTS if e.auto_adopt}
    assert adopting == {
        "agent.chat_turn_timeout_secs",
        # A stored 4.0 floor holds every subagent in the queue on a 16 GB host;
        # the admission tests' 4.0 inputs set a floor, they do not pin a stored
        # 4.0 as supported, and the opt-out is 0, not the old default.
        "agent.spawn_min_memory_gb",
        # A stored false asks for every remote MCP sign-in again in each new KAS
        # session; false was the default until the flip, so nobody had a reason
        # to write it, and a false set back after the adoption is kept.
        "agent.kas_persist_mcp_sign_in",
        # A stored false keeps a KIRO_API_KEY from signing the Crew in; v0.14.0 to
        # v0.17 wrote it on every whole-config save, the first start included, so
        # no owner chose it. A false set after the adoption (Stop using key) is kept.
        "agent.kas_api_key_sign_in",
        # Windows only: a pre-0.6.0 save wrote false on every host, and under KAS
        # it refuses every Windows spawn; no build asked a Windows owner for it.
        "agent.sandbox_allow_unsandboxed_exec",
        # Only in a file a pre-0.16 build wrote: "off" was the default those builds
        # materialized, and holding it makes every recall read the whole store; an
        # off a 0.16+ build wrote or an acknowledged one is kept.
        "memory.index.mode",
        # Every whole-config save wrote the 15, and holding it closes a chat's browser
        # window with what a person typed in it; any other number is the owner's.
        "browser.windows.idle_minutes",
        # The same saves wrote the 4, and holding it tells a fifth chat that the browser is
        # busy now that no window closes by itself; any other number is the owner's.
        "browser.windows.max_open",
    }
    # The other side as an exact set too, so an appended row has to be placed on
    # one side by name. Each of these keeps its old value because that value is a
    # supported configuration -- pinned by a test elsewhere, or for the plain reason
    # its registry row states.
    report_only = {e.dotted_key for e in SD.SUPERSEDED_DEFAULTS if not e.auto_adopt}
    assert report_only == {
        "session.autocompact_pct",
        "dashboard.loop_stall_exit_after_secs",
        "stt.streaming",
        "stt.model",
        "mcp_gateway.forward_declared_env",
        "instances.warm_set_cap",
        "agent.session_control",
        "agent.subagent_timeout_secs",
        "skills.lazy_load",
        "agent.subagent_spawn_stagger_secs",
        "session.watchdog_rss_max_mb",
        "stt.language_code",
        "decisions.history_budget_chars",
        "watchdog.stale_window_secs",
        "watchdog.tool_stall_suspect_secs",
        "watchdog.tool_stall_hard_cap_secs",
        "watchdog.model_silent_probe_secs",
        "agent.session_start_concurrency",
        "telemetry.retention_days",
        "telemetry.max_total_mb",
        "memory.embedding_idle_evict_secs",
        # A stored false in a pre-0.15 file may be the owner's own off from the
        # Settings switch, which is never turned back on.
        "mcp_gateway.enabled",
        # A stored false may be the owner keeping this gateway from opening SSH or
        # SSM tunnels to remote crews; adopting would open them without consent.
        "instances.enabled",
        # "off" is the lesson origin gate's documented rollback, so a stored off
        # may be the owner's choice.
        "memory.lesson_origin_gate",
        # The same rollback reason for the two gates that followed it to enforce.
        "memory.fact_origin_gate",
        "memory.member_lesson_dedup",
        # The four memory stages that went to enforce in the 0.14 line keep the same reason.
        "memory.kind_routing",
        "memory.lesson_fold",
        "memory.rule_authority_order",
        "memory.relevance_rule",
        # A stored false may be the owner's choice to read app UI scripts from the
        # app's folder; adopting would override it.
        "agent.apps_ui_protected_copy",
    }


def test_the_spec_table_lists_every_registered_row():
    """config.md's table is the one human-readable list of rows; it must not drift.

    It names each row once with whether it adopts, so a row added to the registry
    without the table (or a flipped ``auto_adopt``) goes red here instead of leaving
    the spec describing a registry that does not exist.
    """
    spec = Path(__file__).resolve().parents[1] / "docs" / "system-specs" / "modules" / "config.md"
    text = spec.read_text(encoding="utf-8")
    start = text.index("### Auto-adoption, and the line it does not cross")
    section = text[start : text.index("\n## ", start)]
    rows = re.findall(
        r"^\| `([a-z_]+(?:\.[a-z_]+)+)` \| [^|]+ \| (adopts|reports) \|", section, re.M
    )
    # A key may have more than one row (one per old default), so both sides are counted.
    table = Counter((key, mode == "adopts") for key, mode in rows)
    assert table == Counter((e.dotted_key, e.auto_adopt) for e in SD.SUPERSEDED_DEFAULTS)


def test_a_pinned_stored_value_is_never_adopted(tmp_path, monkeypatch):
    """The rows other suites guarantee survive a load untouched, on disk and in memory.

    Four at once, because the regression that set this boundary surfaced them one CI
    round at a time: a dashboard voice opt-out, a maxed compaction slider, a managed
    service's explicit watchdog budget, and a warm-set cap.
    """
    _point_home(tmp_path, monkeypatch)
    stored = {
        "stt": {"streaming": False, "model": "turbo"},
        "session": {"autocompact_pct": 90.0},
        "dashboard": {"loop_stall_exit_after_secs": 25},
        "instances": {"warm_set_cap": 5},
    }
    _write_config(tmp_path, stored)

    cfg = KiroCrewConfig.load()

    assert cfg.stt.streaming is False
    assert cfg.session.autocompact_pct == 90.0
    assert cfg.dashboard.loop_stall_exit_after_secs == 25
    assert cfg.instances.warm_set_cap == 5
    on_disk = _on_disk(tmp_path)
    for section, fields in stored.items():
        for field, value in fields.items():
            assert on_disk[section][field] == value, f"{section}.{field} was rewritten"
    assert SD.adopted_superseded() == {}


def test_the_ledger_write_never_blocks_the_event_loop(tmp_path, monkeypatch):
    """``record_adoptions`` must take the sidecar lock SINGLE-SHOT.

    Config load runs on the event loop in places, so a blocking acquire stalls the
    gateway. Checked on the flag passed to ``file_lock``; timing it would be flaky.
    """
    _point_home(tmp_path, monkeypatch)
    seen: list[bool] = []
    real = platform_compat.file_lock

    def _spy(fd, **kwargs):
        seen.append(bool(kwargs.get("wait", True)))
        return real(fd, **kwargs)

    monkeypatch.setattr(platform_compat, "file_lock", _spy)

    SD.record_adoptions({"agent.subagent_timeout_secs": 1800})
    assert seen == [False], "the load path must not wait on the sidecar lock"

    seen.clear()
    SD.write_acked_superseded({"session.autocompact_pct": 90.0})
    assert seen == [True], "a CLI caller has no loop to stall and keeps the wait"


def test_a_contended_sidecar_defers_the_adoption(tmp_path, monkeypatch):
    """A held sidecar lock defers the adoption instead of stalling or half-applying.

    Deferral is the correct outcome, not a compromise: the config keeps its value,
    the next load retries, and nothing is written in between.
    """
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {"chat_turn_timeout_secs": 7200}})

    def _contended(_values):
        raise BlockingIOError("another writer holds the sidecar")

    monkeypatch.setattr(L, "record_adoptions", _contended)

    KiroCrewConfig.load()

    assert _on_disk(tmp_path)["agent"]["chat_turn_timeout_secs"] == 7200
    assert SD.adopted_superseded() == {}


def test_the_stored_value_lookup_agrees_with_itself_on_every_edge_case():
    """The exported lookup answers the edge cases one way, and the ledger uses it.

    Two spellings of "read `<section>.<field>` out of the stored document" can come
    to disagree about an edge case (a non-dict section, an absent key) while both
    look correct in isolation. Pinned on BEHAVIOUR: the ledger entry the loader
    records is exactly what the exported lookup returns for the same document.
    """
    assert SD.stored_value_or_none({"agent": {"x": 1}}, "agent.x") == 1
    assert SD.stored_value_or_none({"agent": {}}, "agent.x") is None
    assert SD.stored_value_or_none({"agent": "not-a-dict"}, "agent.x") is None

    seen: dict[str, object] = {}
    doc = {"agent": {"chat_turn_timeout_secs": 7200}}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(L, "record_adoptions", lambda values: seen.update(values) or values)
        L._apply_document_migrations(
            doc,
            frozenset({L.MIGRATE_SUPERSEDED_DEFAULTS}),
            overlay_kiro_agent=None,
            default_kiro_agent="kirocrew",
            adopt_keys=frozenset({"agent.chat_turn_timeout_secs"}),
            recorded_adoptions=[],
        )
    assert seen == {"agent.chat_turn_timeout_secs": 7200}
    assert doc == {"agent": {}}


def test_a_deferred_adoption_is_not_frozen_behind_the_cache(tmp_path, monkeypatch):
    """A deferred adoption drops the validated-data cache so the next load retries.

    Only a load that READS the base document can decide an adoption, so a
    read-and-defer that left its document cached would have every later load serve
    the stale value from that cache and never retry -- the ceiling the operator
    upgraded to fix would come back and stay.
    """
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {"chat_turn_timeout_secs": 7200}})

    calls: list[int] = []

    def _contended(_values):
        calls.append(1)
        raise BlockingIOError("another writer holds the sidecar")

    monkeypatch.setattr(L, "record_adoptions", _contended)

    first = KiroCrewConfig.load()
    # Deferred means deferred on BOTH halves: the write did not land, so the running
    # config keeps the stored value rather than diverging from it.
    assert first.agent.chat_turn_timeout_secs == 7200
    assert _on_disk(tmp_path)["agent"]["chat_turn_timeout_secs"] == 7200

    # A second load with no file change: it must RE-READ (and try again) rather than
    # serve the cached document, which is what the retry depends on.
    KiroCrewConfig.load()
    assert len(calls) == 2, "the deferred adoption was never retried"


def test_an_unreadable_ledger_adopts_nothing(tmp_path, monkeypatch, caplog):
    """A sidecar that exists but cannot be parsed fails CLOSED on adoption.

    Reading it as empty would re-arm the one-shot over a value the operator restored,
    which is the single outcome the ledger exists to prevent. Declining costs at most
    a deferral; the ACK half stays fail-soft, because a missed ack costs one report
    line.
    """
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {"chat_turn_timeout_secs": 7200}})
    SD.ack_file_path().write_text("{ this is not json", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger=SD.__name__):
        cfg = KiroCrewConfig.load()

    assert cfg.agent.chat_turn_timeout_secs == 7200
    assert _on_disk(tmp_path)["agent"]["chat_turn_timeout_secs"] == 7200
    assert any("could not be read" in r.getMessage() for r in caplog.records)


def test_a_missing_ledger_is_not_an_unreadable_one(tmp_path, monkeypatch):
    """No file means nothing was ever adopted, which is a trustworthy answer.

    The negative control for the test above: if the fail-closed branch also caught
    the absent-file case, adoption could never happen at all on a fresh install --
    green on the safety test, silently dead as a feature.
    """
    _point_home(tmp_path, monkeypatch)
    assert not SD.ack_file_path().exists()
    _write_config(tmp_path, {"agent": {"chat_turn_timeout_secs": 7200}})

    cfg = KiroCrewConfig.load()

    assert cfg.agent.chat_turn_timeout_secs == 14400


def test_a_malformed_sidecar_refuses_the_write_instead_of_erasing_it(tmp_path, monkeypatch):
    """A write must not rebuild the sidecar from a document it could not parse.

    Rebuilding from two empty maps would drop the adopted map and re-arm the one-shot
    over a value the operator restored. `--keep` takes this write path too.
    """
    _point_home(tmp_path, monkeypatch)
    SD.ack_file_path().write_text("{ not json at all", encoding="utf-8")

    with pytest.raises(OSError):
        SD.write_acked_superseded({"session.autocompact_pct": 90.0})

    # The bytes are still there for a human to look at, not replaced by our own.
    assert SD.ack_file_path().read_text(encoding="utf-8") == "{ not json at all"


def test_a_malformed_sidecar_does_not_let_the_load_adopt(tmp_path, monkeypatch):
    """The read and write halves agree: nothing adopts while the ledger is unreadable.

    The load path's ``record_adoptions`` would now raise on the same document, so
    this pins the whole-path outcome rather than one guard: the stored value stays.
    """
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {"chat_turn_timeout_secs": 7200}})
    SD.ack_file_path().write_text("}}not json", encoding="utf-8")

    KiroCrewConfig.load()

    assert _on_disk(tmp_path)["agent"]["chat_turn_timeout_secs"] == 7200
    assert SD.ack_file_path().read_text(encoding="utf-8") == "}}not json"


def test_an_exception_during_write_back_still_drops_the_cache(tmp_path, monkeypatch):
    """Every path that skips the write leaves the same stale cache entry.

    A skipped adoption must not leave the document cached: a cache hit never decides
    an adoption, so the stale ceiling would stay. The exception path stands in for all
    skip paths, which share one ``finally``.
    """
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {"chat_turn_timeout_secs": 7200}})

    def _boom(*_a, **_kw):
        raise RuntimeError("write-back exploded")

    monkeypatch.setattr(L, "_persist_config_migration", _boom)

    KiroCrewConfig.load()

    # Asserted on the CACHE itself, not on a second load's behaviour: a cache-hit
    # load still runs the other pending migrations, so counting write-back calls
    # cannot tell a hit from a re-read. An empty cache IS the retry.
    assert L._CONFIG_CACHE._entry is None, "the stale document stayed cached"
    assert _on_disk(tmp_path)["agent"]["chat_turn_timeout_secs"] == 7200


def test_a_degraded_load_keeps_its_document_cached_instead_of_re_reading_forever(
    tmp_path, monkeypatch, caplog
):
    """The degraded-sections branch does NOT drop the cache.

    Degradation is sticky until a restart, so invalidating would only force a re-parse
    on every load. ``publish.allowed_destinations`` is the one section the schema keeps
    and the loader degrades, so it reaches the branch.
    """
    _point_home(tmp_path, monkeypatch)
    _write_config(
        tmp_path,
        {
            "agent": {"chat_turn_timeout_secs": 7200},
            "publish": {"allowed_destinations": "not-a-list"},
        },
    )

    base_reads = 0
    real_read_text = Path.read_text

    def _counting_read_text(self, *a, **kw):
        nonlocal base_reads
        if self.name == "config.json":
            base_reads += 1
        return real_read_text(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", _counting_read_text)

    with caplog.at_level(logging.WARNING, logger=L.__name__):
        first = KiroCrewConfig.load()
    assert "publish" in first.degraded_sections
    assert any("skipping write-back migration" in r.getMessage() for r in caplog.records)
    assert base_reads == 1
    assert _on_disk(tmp_path)["agent"]["chat_turn_timeout_secs"] == 7200
    base_reads = 0  # _on_disk read it too
    assert L._CONFIG_CACHE._entry is not None, "a degraded load must stay cached"

    # The next load is a cache HIT: no re-read, no re-parse, and the stored value
    # is still there for the operator to see.
    KiroCrewConfig.load()
    assert base_reads == 0, "the degraded document was re-read on a plain second load"
    assert _on_disk(tmp_path)["agent"]["chat_turn_timeout_secs"] == 7200

    # Fixing the file and restarting (degradation observations are sticky for the
    # life of a process; the reset below is the test's stand-in for the restart) is
    # what retries the adoption: through the fingerprint miss, not an invalidation.
    (tmp_path / "config.json").write_text(
        json.dumps({"agent": {"chat_turn_timeout_secs": 7200}, "publish": {}}),
        encoding="utf-8",
    )
    from kiro_crew.config.resolution import reset_degraded_observations

    reset_degraded_observations()
    fixed = KiroCrewConfig.load()
    assert base_reads >= 1, "the fixed document must be re-read on its own fingerprint"
    assert fixed.degraded_sections == frozenset()
    assert fixed.agent.chat_turn_timeout_secs == 14400
    assert "chat_turn_timeout_secs" not in _on_disk(tmp_path).get("agent", {})


def test_doctor_lists_what_auto_adoption_removed_and_how_to_restore_it(
    tmp_path, monkeypatch, capsys
):
    """``record_adoptions`` promises a ``doctor`` line; this is that line.

    An adopted key is not drift (its stored value is gone), so without a
    rendering of the ledger the only announcement is one WARNING in one gateway log.
    """
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {"chat_turn_timeout_secs": 7200}})
    KiroCrewConfig.load()
    assert SD.adopted_superseded() == {"agent.chat_turn_timeout_secs": 7200}

    issues: list[str] = []
    SD.render_doctor_section(issues)
    out = capsys.readouterr().out
    assert "adopted:" in out
    assert "agent.chat_turn_timeout_secs" in out
    assert "7200" in out
    assert "kirocrew config set agent.chat_turn_timeout_secs 7200" in out
    assert "removed from config.json" in out
    # The overlay may still carry the key, so the line must not claim the default
    # is what now applies.
    assert "default applies" not in out
    assert issues == [], "an adoption is a record, not a problem"


def test_doctor_renders_the_ledger_even_when_config_json_is_gone(tmp_path, monkeypatch, capsys):
    """A missing or unreadable config must not hide what an earlier load removed."""
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {"chat_turn_timeout_secs": 7200}})
    KiroCrewConfig.load()
    assert SD.adopted_superseded() == {"agent.chat_turn_timeout_secs": 7200}

    (tmp_path / "config.json").unlink()
    issues: list[str] = []
    SD.render_doctor_section(issues)
    out = capsys.readouterr().out
    assert "adopted:" in out and "agent.chat_turn_timeout_secs" in out
    assert "no config file yet" in out

    (tmp_path / "config.json").write_text("{ not json", encoding="utf-8")
    issues = []
    SD.render_doctor_section(issues)
    out = capsys.readouterr().out
    assert "adopted:" in out and "agent.chat_turn_timeout_secs" in out
    assert issues == ["stored defaults unreadable"]


def test_adoption_summary_cannot_drive_the_terminal_or_offer_a_hostile_command():
    """Both fields come from an agent-writable file, so both are untrusted output.

    ESC and BEL start and end sequences a terminal EXECUTES (an OSC 52 writes the
    clipboard, silently); they must reach the operator as visible escapes. And no
    quoting is portable across shells (POSIX quotes leave ``cmd.exe`` metacharacters
    live), so a value the registry does not vouch for gets NO pasteable command.
    """
    line = SD.adoption_summary("agent.x\x1b]52;c;aGVsbG8=\x07", "1800 & calc & rem\x1b[0m")
    assert "\x1b" not in line and "\x07" not in line
    assert "\\x1b]52;c;aGVsbG8=\\x07" in line
    assert "config set" not in line
    assert "no restore command" in line

    # A registered key with an unregistered value is likewise shown without a command.
    assert "config set" not in SD.adoption_summary("agent.subagent_timeout_secs", "1800 & calc")
    assert "config set" not in SD.adoption_summary("agent.subagent_timeout_secs", True)

    # A registry-vouched entry gets the command, spelled from the registry's literals.
    plain = SD.adoption_summary("agent.subagent_timeout_secs", 1800)
    assert plain.endswith("kirocrew config set agent.subagent_timeout_secs 1800")
    assert "stored value 1800 was removed from config.json" in plain


def test_doctor_says_nothing_about_adoption_when_none_happened(tmp_path, monkeypatch, capsys):
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {"subagent_timeout_secs": 3600}})
    KiroCrewConfig.load()

    issues: list[str] = []
    SD.render_doctor_section(issues)
    assert "adopted:" not in capsys.readouterr().out


def test_the_running_config_never_diverges_from_the_stored_one(tmp_path, monkeypatch):
    """In-memory adoption applies only to keys the write CONFIRMED it removed.

    Otherwise a failed write runs the new default while `config.json` says 7200. Paired over two
    loads so never touching memory cannot pass.
    """
    with monkeypatch.context() as mp:
        _point_home(tmp_path, mp)
        _write_config(tmp_path, {"agent": {"chat_turn_timeout_secs": 7200}})

        def _refuse(_values):
            raise OSError("read-only data home")

        mp.setattr(L, "record_adoptions", _refuse)
        failed = KiroCrewConfig.load()
        assert failed.agent.chat_turn_timeout_secs == 7200
        assert _on_disk(tmp_path)["agent"]["chat_turn_timeout_secs"] == 7200

    _point_home(tmp_path, monkeypatch)
    L._invalidate_config_cache()
    ok = KiroCrewConfig.load()
    assert ok.agent.chat_turn_timeout_secs == 14400
    assert "chat_turn_timeout_secs" not in _on_disk(tmp_path).get("agent", {})


def test_a_failed_write_keeps_the_value_and_does_not_re_adopt_later(tmp_path, monkeypatch, caplog):
    """The chosen side of an unavoidable two-file window, pinned end to end.

    The two files share no transaction. Marker-first means a failed removal keeps the
    operator's value and is not retried; removal-first could delete a restored value
    twice. A later load must not delete the value again.
    """
    with monkeypatch.context() as mp:
        _point_home(tmp_path, mp)
        _write_config(tmp_path, {"agent": {"chat_turn_timeout_secs": 7200}})

        def _fail_backup(_path):
            raise OSError("no space left on device")

        mp.setattr(L, "_write_migration_backup", _fail_backup)
        with caplog.at_level(logging.WARNING, logger=L.__name__):
            failed = KiroCrewConfig.load()

        # Nothing was destroyed, and memory did not run ahead of the file.
        assert _on_disk(tmp_path)["agent"]["chat_turn_timeout_secs"] == 7200
        assert failed.agent.chat_turn_timeout_secs == 7200
        assert not any("adopted current default" in r.getMessage() for r in caplog.records)

    _point_home(tmp_path, monkeypatch)
    L._invalidate_config_cache()
    later = KiroCrewConfig.load()

    # The marker is durable, so the value is left alone from here on -- the operator's
    # 7200 survives every later load rather than being taken on a retry.
    assert later.agent.chat_turn_timeout_secs == 7200
    assert _on_disk(tmp_path)["agent"]["chat_turn_timeout_secs"] == 7200


def test_the_unapplied_adoption_is_still_reported_so_it_is_recoverable(
    tmp_path, monkeypatch, caplog
):
    """A missed improvement must not be silent: the drift line is the recovery path.

    The marker suppresses the automatic retry, not the report -- ``--adopt`` remains
    available and the startup line still names the key, which is what makes "recoverable
    by one documented command" true rather than aspirational.
    """
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {"chat_turn_timeout_secs": 7200}})
    SD.record_adoptions({"agent.chat_turn_timeout_secs": 7200})

    with caplog.at_level(logging.WARNING, logger=L.__name__):
        KiroCrewConfig.load()

    warnings = " ".join(r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING)
    assert "agent.chat_turn_timeout_secs" in warnings
    assert "config defaults" in warnings


def test_the_escape_hatch_key_never_auto_adopts():
    """``forward_declared_env``'s stored False is an opt-out, so it stays report-only.

    The one entry the whole read-only design was reasoned from. If a future change
    ever flips this, the gateway env suite's ``test_a_real_false_still_turns_it_off``
    is what breaks, and this test is the earlier warning.
    """
    assert FDE_ENTRY.auto_adopt is False
    base = {"mcp_gateway": {"forward_declared_env": False}}
    assert SD.auto_adoptable(base, acked={}, adopted={}) == []


def test_load_adopts_the_stale_timeout_on_disk_and_in_memory(tmp_path, monkeypatch, caplog):
    """The complaint this fixes: upgrade, restart, still cut at two hours.

    In memory as well as on disk, because the subagent manager reads the budget once
    at gateway start -- a disk-only fix would leave the run that performed it still
    reaping at the old value.
    """
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {"chat_turn_timeout_secs": 7200}})

    with caplog.at_level(logging.WARNING, logger=L.__name__):
        cfg = KiroCrewConfig.load()

    assert cfg.agent.chat_turn_timeout_secs == 14400
    assert "chat_turn_timeout_secs" not in _on_disk(tmp_path).get("agent", {})
    assert SD.adopted_superseded() == {"agent.chat_turn_timeout_secs": 7200}
    notices = [
        r.getMessage() for r in caplog.records if "adopted current default" in r.getMessage()
    ]
    assert len(notices) == 1
    assert "agent.chat_turn_timeout_secs" in notices[0]
    assert "7200" in notices[0]
    assert "kirocrew config set agent.chat_turn_timeout_secs 7200" in notices[0]


def test_load_adopts_the_stale_spawn_floor_once_and_keeps_what_is_set_back(tmp_path, monkeypatch):
    """A materialized 4.0 floor follows the 2.0 default once; a 4.0 set back stays.

    The 4.0 floor is what kept subagents queued on 16 GB hosts, so the stale value
    must not survive an upgrade -- but an operator who restores it afterwards chose
    it, and the ledger is what tells the two apart.
    """
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {"spawn_min_memory_gb": 4.0}})

    cfg = KiroCrewConfig.load()

    assert cfg.agent.spawn_min_memory_gb == 2.0
    assert "spawn_min_memory_gb" not in _on_disk(tmp_path).get("agent", {})
    assert SD.adopted_superseded() == {"agent.spawn_min_memory_gb": 4.0}

    _write_config(tmp_path, {"agent": {"spawn_min_memory_gb": 4.0}})
    assert KiroCrewConfig.load().agent.spawn_min_memory_gb == 4.0
    assert _on_disk(tmp_path)["agent"]["spawn_min_memory_gb"] == 4.0


def test_load_adopts_the_stale_sign_in_opt_in_once_and_keeps_a_false_set_back(
    tmp_path, monkeypatch
):
    """A materialized ``kas_persist_mcp_sign_in: false`` follows the true default once.

    Every install that saved settings while false was the default holds it on disk,
    so without the adoption the default change would reach almost nobody. A false
    the owner sets after that is their opt-out and survives every later load.
    """
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {"kas_persist_mcp_sign_in": False}})

    cfg = KiroCrewConfig.load()

    assert cfg.agent.kas_persist_mcp_sign_in is True
    assert "kas_persist_mcp_sign_in" not in _on_disk(tmp_path).get("agent", {})
    assert SD.adopted_superseded() == {"agent.kas_persist_mcp_sign_in": False}

    _write_config(tmp_path, {"agent": {"kas_persist_mcp_sign_in": False}})
    assert KiroCrewConfig.load().agent.kas_persist_mcp_sign_in is False
    assert KiroCrewConfig.load().agent.kas_persist_mcp_sign_in is False
    assert _on_disk(tmp_path)["agent"]["kas_persist_mcp_sign_in"] is False


@pytest.fixture
def explicit_cli_write(tmp_path, monkeypatch):
    """Exercise the real CLI writer and loader in an isolated, never-adopted home."""
    import argparse
    from unittest.mock import Mock

    from kiro_crew import cli_config

    _point_home(tmp_path, monkeypatch)
    monkeypatch.setattr(cli_config, "config_path", L.config_path)
    monkeypatch.setattr(cli_config, "config_local_path", L.config_local_path)
    monkeypatch.setattr(cli_config, "sel", Mock())
    _write_config(tmp_path, {"agent": {"kas_persist_mcp_sign_in": True}})
    _write_local(tmp_path, {})
    KiroCrewConfig.load()
    assert SD.adopted_superseded() == {}

    def run(mode):
        agent = {"kas_persist_mcp_sign_in": False, "chat_turn_timeout_secs": 7200}
        args = argparse.Namespace(
            config_action="set",
            key="agent.kas_persist_mcp_sign_in",
            value="false",
            local=mode.startswith("local"),
            file=None,
        )
        if mode.endswith("section"):
            args.key = "agent"
            args.value = json.dumps(agent)
        elif mode == "file":
            fp = tmp_path / "input.json"
            fp.write_text(
                json.dumps({"agent": agent, "mcp_gateway": {"forward_declared_env": False}}),
                encoding="utf-8",
            )
            args.file = str(fp)
        cli_config._config_cmd(args)

    return run


@pytest.mark.parametrize("mode", ["base", "local", "base-section", "local-section", "file"])
def test_cli_explicit_old_default_survives_load(tmp_path, explicit_cli_write, mode):
    explicit_cli_write(mode)

    # Check the load before the ledger: without the ack, base writes really flip
    # back to True. An overlay already wins, but must record the explicit choice too.
    L._invalidate_config_cache()
    assert KiroCrewConfig.load().agent.kas_persist_mcp_sign_in is False
    expected = {"agent.kas_persist_mcp_sign_in": False}
    if mode.endswith("section") or mode == "file":
        assert KiroCrewConfig.load().agent.chat_turn_timeout_secs == 7200
        expected["agent.chat_turn_timeout_secs"] = 7200
    if L.unsandboxed_exec_platform_default():
        # On Windows the fixture's first load, with the key absent, closes the
        # exec row's one-shot by acking false (windows_exec_adoption).
        expected["agent.sandbox_allow_unsandboxed_exec"] = False
    assert SD.acked_superseded() == expected
    assert SD.adopted_superseded() == {}
    path = tmp_path / ("config.local.json" if mode.startswith("local") else "config.json")
    assert json.loads(path.read_text(encoding="utf-8"))["agent"]["kas_persist_mcp_sign_in"] is False


@pytest.mark.parametrize("mode", ["base", "local", "base-section", "local-section", "file"])
def test_cli_ack_refusal_aborts_config_write(tmp_path, monkeypatch, explicit_cli_write, mode):
    before = {name: (tmp_path / name).read_bytes() for name in ("config.json", "config.local.json")}

    def refuse_ack(_mutate):
        raise OSError("ack write refused")

    monkeypatch.setattr(SD, "_update_acked", refuse_ack)
    with pytest.raises(OSError, match="ack write refused"):
        explicit_cli_write(mode)
    assert {name: (tmp_path / name).read_bytes() for name in before} == before


@pytest.mark.parametrize("stored", [3.0, 4, 0.0])
def test_a_chosen_spawn_floor_is_not_the_stale_default(tmp_path, monkeypatch, stored):
    """3.0 and 0.0 are choices, and an int 4 was typed, never materialized as 4.0."""
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {"spawn_min_memory_gb": stored}})

    cfg = KiroCrewConfig.load()

    assert cfg.agent.spawn_min_memory_gb == stored
    assert _on_disk(tmp_path)["agent"]["spawn_min_memory_gb"] == stored
    assert SD.adopted_superseded() == {}


def test_a_deliberately_chosen_value_survives_the_adoption(tmp_path, monkeypatch):
    """Only the exact old default is adopted; any other number is a real choice."""
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {"chat_turn_timeout_secs": 2400}})

    cfg = KiroCrewConfig.load()

    assert cfg.agent.chat_turn_timeout_secs == 2400
    assert _on_disk(tmp_path)["agent"]["chat_turn_timeout_secs"] == 2400
    assert SD.adopted_superseded() == {}


def test_adoption_is_one_shot_so_a_restored_value_is_left_alone(tmp_path, monkeypatch):
    """The property that makes an automatic rewrite safe at all.

    Setting the key back to the old default AFTER an adoption is the operator's own
    choice, and the ledger is what tells the two apart -- without it every load
    would re-remove the value they just restored.
    """
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {"chat_turn_timeout_secs": 7200}})
    KiroCrewConfig.load()
    assert SD.adopted_superseded() == {"agent.chat_turn_timeout_secs": 7200}

    _write_config(tmp_path, {"agent": {"chat_turn_timeout_secs": 7200}})
    cfg = KiroCrewConfig.load()

    assert cfg.agent.chat_turn_timeout_secs == 7200
    assert _on_disk(tmp_path)["agent"]["chat_turn_timeout_secs"] == 7200


def test_keep_pre_empts_an_adoption_that_has_not_happened_yet(tmp_path, monkeypatch):
    """An acknowledged value is not drift, so ``--keep`` still wins over adoption.

    This is the answer for an operator who genuinely did choose 7200: affirm it, and
    the automatic path never touches it.
    """
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {"chat_turn_timeout_secs": 7200}})
    SD.write_acked_superseded({"agent.chat_turn_timeout_secs": 7200})

    cfg = KiroCrewConfig.load()

    assert cfg.agent.chat_turn_timeout_secs == 7200
    assert _on_disk(tmp_path)["agent"]["chat_turn_timeout_secs"] == 7200
    assert SD.adopted_superseded() == {}


def test_an_overlay_value_outranks_the_adoption_in_memory(tmp_path, monkeypatch):
    """The base's stale bytes are cleared; the overlay's live choice is not replaced."""
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {"chat_turn_timeout_secs": 7200}})
    _write_local(tmp_path, {"agent": {"chat_turn_timeout_secs": 3600}})

    cfg = KiroCrewConfig.load()

    assert cfg.agent.chat_turn_timeout_secs == 3600
    assert "chat_turn_timeout_secs" not in _on_disk(tmp_path).get("agent", {})


def test_an_old_sub_agent_deadline_is_reported_and_never_removed(tmp_path, monkeypatch):
    """No sub-agent deadline is a default with no limit at all, so a stored one stays.

    An unacknowledged 1800 may be a deadline the operator typed after the ledger was
    written, and adopting it would start every run with none. It is reported instead,
    beside a chat-turn ceiling the same load adopts.
    """
    _point_home(tmp_path, monkeypatch)
    _write_config(
        tmp_path, {"agent": {"subagent_timeout_secs": 1800, "chat_turn_timeout_secs": 7200}}
    )

    cfg = KiroCrewConfig.load()

    assert cfg.agent.subagent_timeout_secs == 1800
    assert cfg.agent.chat_turn_timeout_secs == 14400
    assert _on_disk(tmp_path).get("agent", {}) == {"subagent_timeout_secs": 1800}
    assert set(SD.adopted_superseded()) == {"agent.chat_turn_timeout_secs"}
    drifted = superseded_default_drift(_on_disk(tmp_path), acked={})
    assert [(e.dotted_key, e.old_default) for e in drifted] == [
        ("agent.subagent_timeout_secs", 1800)
    ]


def test_the_load_does_not_tell_the_operator_to_fix_what_it_just_fixed(
    tmp_path, monkeypatch, caplog
):
    """An adopted key is excluded from the warning; a report-only one still appears."""
    _point_home(tmp_path, monkeypatch)
    _write_config(
        tmp_path,
        {
            "agent": {"chat_turn_timeout_secs": 7200},
            "mcp_gateway": {"forward_declared_env": False},
        },
    )

    with caplog.at_level(logging.WARNING, logger=L.__name__):
        KiroCrewConfig.load()

    drift_warnings = " ".join(
        r.getMessage()
        for r in caplog.records
        if "still hold a superseded default" in r.getMessage()
    )
    assert "forward_declared_env" in drift_warnings
    assert "chat_turn_timeout_secs" not in drift_warnings
    assert any(
        "adopted current default for agent.chat_turn_timeout_secs" in r.getMessage()
        for r in caplog.records
    )


def test_a_failed_ledger_write_aborts_the_adoption(tmp_path, monkeypatch):
    """Record-then-remove: a removal whose record was lost would repeat forever.

    Repeating is the one failure mode that can override a value the operator
    restored, so a ledger that cannot be written leaves the config untouched and the
    key reported like any other drift.
    """
    _point_home(tmp_path, monkeypatch)
    _write_config(tmp_path, {"agent": {"chat_turn_timeout_secs": 7200}})

    def _refuse(_values):
        raise OSError("read-only data home")

    monkeypatch.setattr(L, "record_adoptions", _refuse)

    cfg = KiroCrewConfig.load()

    assert _on_disk(tmp_path)["agent"]["chat_turn_timeout_secs"] == 7200
    # Memory follows disk. An earlier revision applied the in-memory half eagerly and
    # left the running config on the new default while the file still said 7200 -- a divergence
    # the operator cannot see from either side. Nothing moves unless the write landed.
    assert cfg.agent.chat_turn_timeout_secs == 7200


def test_the_ledger_and_the_acks_share_one_file_without_erasing_each_other(tmp_path, monkeypatch):
    """Both maps live in one document, so writing one must carry the other through.

    A dropped adoption record is not cosmetic: it re-opens the repeat-adoption path
    the ledger exists to close.
    """
    _point_home(tmp_path, monkeypatch)
    SD.write_acked_superseded({"session.autocompact_pct": 90.0})
    SD.record_adoptions({"agent.subagent_timeout_secs": 1800})

    assert SD.acked_superseded() == {"session.autocompact_pct": 90.0}
    assert SD.adopted_superseded() == {"agent.subagent_timeout_secs": 1800}

    SD.write_acked_superseded({"stt.streaming": False})

    assert SD.adopted_superseded() == {"agent.subagent_timeout_secs": 1800}


def test_an_acknowledgment_answers_the_one_value_it_was_given_for():
    """A key can have a row per old default, so keeping an old 1800 affirms nothing about
    a 10800 stored later: the listing, ``doctor`` and a bare ``--keep`` read the value."""
    rows = {
        (e.dotted_key, e.old_default): e
        for e in SD.SUPERSEDED_DEFAULTS
        if e.dotted_key == "agent.subagent_timeout_secs"
    }
    assert set(rows) == {
        ("agent.subagent_timeout_secs", 1800),
        ("agent.subagent_timeout_secs", 10800),
    }
    acked: dict[str, object] = {"agent.subagent_timeout_secs": 1800}

    assert {key for key, row in rows.items() if SD.drift_is_acked(row, acked)} == {
        ("agent.subagent_timeout_secs", 1800),
    }
    stored = {"agent": {"subagent_timeout_secs": 10800}}
    assert [(e.dotted_key, e.old_default) for e in superseded_default_drift(stored, acked)] == [
        ("agent.subagent_timeout_secs", 10800),
    ]


def test_the_registered_new_defaults_match_the_live_dataclass_defaults():
    """Negative control for the in-memory half.

    ``_adopt_in_memory`` reads the field's OWN default rather than the row's
    ``new_default``, so this pins that the two agree for the auto-adopting keys --
    if they ever diverge, the disk and memory halves would resolve different
    numbers and the divergence would be invisible.
    """
    from kiro_crew.config.sections import AgentConfig

    assert AgentConfig.__dataclass_fields__["chat_turn_timeout_secs"].default == (
        TURN_ENTRY.new_default
    )
    assert AgentConfig.__dataclass_fields__["spawn_min_memory_gb"].default == (
        FLOOR_ENTRY.new_default
    )
