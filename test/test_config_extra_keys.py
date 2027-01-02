"""Round-trip preservation of unknown keys INSIDE a modelled config section.

``_extra_sections`` protects a whole top-level section this core does not model.
A key one level down had no equivalent, so a build that stopped modelling
``<section>.<key>`` erased the operator's value on the next ``save()`` of any
kind. See ``KiroCrewConfig._extra_keys`` and
``config/resolution.capture_extra_section_keys``.
"""

from __future__ import annotations

import json
import logging
import pathlib
from unittest.mock import Mock

import pytest

from kiro_crew import model_registry
from kiro_crew.config import loader as L
from kiro_crew.config import resolution as _resolution
from kiro_crew.config.loader import KiroCrewConfig


@pytest.fixture
def cfg_home(tmp_path, monkeypatch):
    """Point every config path at a temp home and return the config.json path."""
    cfgp = tmp_path / "config.json"
    monkeypatch.setattr(L, "config_path", lambda: cfgp)
    monkeypatch.setattr(L, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(L, "config_local_path", lambda: tmp_path / "config.local.json")
    return cfgp


def _write(cfgp, doc):
    cfgp.write_text(json.dumps(doc), encoding="utf-8")


# ── The defect ─────────────────────────────────────────────────────────────


def test_unknown_section_key_survives_save(cfg_home):
    """An unmodelled nested key survives any save()."""
    _write(cfg_home, {"agent": {"provider": "acp", "retired_knob": "keep-me"}})

    cfg = KiroCrewConfig.load()
    assert cfg._extra_keys.get("agent") == {"retired_knob": "keep-me"}
    assert cfg.to_dict()["agent"]["retired_knob"] == "keep-me"

    cfg.save()
    after = json.loads(cfg_home.read_text(encoding="utf-8"))
    assert after["agent"]["retired_knob"] == "keep-me"
    # And the modelled sibling is still there, i.e. capture did not replace the
    # section with the raw copy.
    assert after["agent"]["provider"] == "acp"


def test_unknown_key_survives_a_save_that_changes_something_else(cfg_home):
    """The real-world trigger: an unrelated write (log level, workspace, agent)."""
    _write(cfg_home, {"dashboard": {"legacy_toggle": True}})

    cfg = KiroCrewConfig.load()
    cfg.timezone = "UTC"
    cfg.save()

    after = json.loads(cfg_home.read_text(encoding="utf-8"))
    assert after["timezone"] == "UTC"
    assert after["dashboard"]["legacy_toggle"] is True


def test_unknown_keys_survive_repeated_round_trips(cfg_home):
    """Preservation must not decay: load/save twice keeps the key."""
    _write(cfg_home, {"memory": {"orphan": [1, 2, 3]}})

    KiroCrewConfig.load().save()
    KiroCrewConfig.load().save()

    after = json.loads(cfg_home.read_text(encoding="utf-8"))
    assert after["memory"]["orphan"] == [1, 2, 3]


def test_several_sections_at_once(cfg_home):
    _write(
        cfg_home,
        {
            "agent": {"gone_a": 1},
            "session": {"gone_b": "two"},
            "telemetry": {"gone_c": {"nested": True}},
        },
    )
    cfg = KiroCrewConfig.load()
    assert set(cfg._extra_keys) == {"agent", "session", "telemetry"}
    d = cfg.to_dict()
    assert d["agent"]["gone_a"] == 1
    assert d["session"]["gone_b"] == "two"
    assert d["telemetry"]["gone_c"] == {"nested": True}


def test_repeated_loads_of_an_unchanged_file_log_each_line_once(cfg_home, caplog):
    """The gateway loads config several times a second. An unchanged file names its
    unmodelled keys, and an unregistered model id it sets, on the first load only;
    a key set the file did not carry before is named when it appears."""
    _write(
        cfg_home,
        {
            "agent": {"fallback_model": "unregistered-model-for-this-test"},
            "dashboard": {"legacy_toggle": True},
            "agents": {"my-agent": {"model": "auto", "retired_flag": True}},
        },
    )
    loggers = ("kiro_crew.config.loader", model_registry.__name__)

    def lines() -> list[str]:
        return [r.getMessage() for r in caplog.records if r.name in loggers]

    with caplog.at_level(logging.DEBUG, logger=loggers[0]):
        with caplog.at_level(logging.DEBUG, logger=loggers[1]):
            for _ in range(4):
                KiroCrewConfig.load()
            first = lines()
            doc = json.loads(cfg_home.read_text(encoding="utf-8"))
            doc["dashboard"]["another_toggle"] = 1
            _write(cfg_home, doc)
            KiroCrewConfig.load()
            KiroCrewConfig.load()

    assert (
        first.count("config: preserving unmodelled dashboard key(s) on round-trip: legacy_toggle")
        == 1
    )
    assert (
        first.count(
            "config: preserving unmodelled agents record key(s) on round-trip: my-agent.retired_flag"
        )
        == 1
    )
    assert (
        first.count(
            "Model 'unregistered-model-for-this-test' not in registry for provider acp; passing through"
        )
        == 1
    )
    assert (
        lines()[len(first) :].count(
            "config: preserving unmodelled dashboard key(s) on round-trip: another_toggle, legacy_toggle"
        )
        == 1
    )


def test_the_unmodelled_key_log_memory_is_bounded(monkeypatch, caplog):
    """A config write can carry any key names, so neither the number of remembered key
    sets nor the size of one can grow with the input."""
    monkeypatch.setattr(_resolution, "_LOGGED_EXTRA_KEY_SETS_MAX", 2, raising=False)
    cfg = KiroCrewConfig()
    with caplog.at_level(logging.DEBUG, logger="kiro_crew.config.loader"):
        for i in range(5):
            _resolution.capture_extra_section_keys({"dashboard": {f"gone_{i}": 1}}, cfg)
        _resolution.capture_extra_section_keys({"dashboard": {"k" * 100_000: 1}}, cfg)
    assert 0 < len(_resolution._logged_extra_key_sets) <= 2
    assert all(len(repr(entry)) < 200 for entry in _resolution._logged_extra_key_sets)


def test_a_load_while_debug_is_off_does_not_silence_a_later_one(cfg_home, caplog):
    """A gateway loads its config before it raises the log level, so a load the level
    filtered out must not count as having named the keys."""
    _write(cfg_home, {"dashboard": {"legacy_toggle": True}})
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        KiroCrewConfig.load()
    with caplog.at_level(logging.DEBUG, logger="kiro_crew.config.loader"):
        KiroCrewConfig.load()
        KiroCrewConfig.load()
    line = "config: preserving unmodelled dashboard key(s) on round-trip: legacy_toggle"
    assert [r.getMessage() for r in caplog.records].count(line) == 1


# ── What must NOT be captured ──────────────────────────────────────────────


def test_a_fully_modelled_config_captures_nothing(cfg_home):
    """No pollution: a config written by this build has no unknown keys."""
    _write(cfg_home, KiroCrewConfig().to_dict())
    assert KiroCrewConfig.load()._extra_keys == {}


def test_default_emitted_section_keys_are_all_recognized():
    """INVARIANT, drift guard: every key to_dict() emits inside a dataclass-backed
    section must be a field of that dataclass or listed in
    _SECTION_KEYS_EMITTED_ELSEWHERE. A key that is neither gets captured as
    "unknown" on every load -- noise at best, and a resurrected value at worst if
    to_dict() ever stops emitting it."""
    from dataclasses import fields, is_dataclass

    from kiro_crew.config.resolution import _SECTION_KEYS_EMITTED_ELSEWHERE

    cfg = KiroCrewConfig()
    emitted = cfg.to_dict()
    unaccounted: dict[str, set[str]] = {}
    for section, value in emitted.items():
        section_obj = getattr(cfg, section, None)
        if not isinstance(value, dict) or not is_dataclass(section_obj):
            continue
        if isinstance(section_obj, type):
            continue
        recognized = {f.name for f in fields(section_obj)} | _SECTION_KEYS_EMITTED_ELSEWHERE.get(
            section, frozenset()
        )
        extra = {k for k in value if k not in recognized and not k.startswith("_")}
        if extra:
            unaccounted[section] = extra
    assert unaccounted == {}, (
        "to_dict() emits section keys that capture would treat as unknown; add "
        f"them to _SECTION_KEYS_EMITTED_ELSEWHERE: {unaccounted}"
    )


def test_hooks_is_not_captured_because_it_round_trips_raw(cfg_home):
    """hooks is emitted as `self.hooks` verbatim, so nothing inside it can be lost
    and nothing about it needs capturing."""
    _write(cfg_home, {"hooks": {"my-hook": {"command": "true", "odd": 1}}})
    cfg = KiroCrewConfig.load()
    assert "hooks" not in cfg._extra_keys
    assert cfg.to_dict()["hooks"]["my-hook"]["odd"] == 1


def test_unknown_keys_inside_a_named_record_survive_save(cfg_home):
    """agents/workspaces/memory_stores are maps of dataclass records parsed
    field-by-field and re-emitted with asdict, so `agents.<name>.<key>` would
    vanish exactly like `agent.<key>`. Captured one level deeper."""
    _write(
        cfg_home,
        {
            "agents": {"my-agent": {"model": "auto", "retired_flag": True}},
            "workspaces": {"my-ws": {"dir": "/tmp/ws", "colour": "teal"}},
            "memory_stores": {"my-store": {"description": "d", "shard": 3}},
        },
    )
    cfg = KiroCrewConfig.load()
    assert cfg._extra_keys["agents"] == {"my-agent": {"retired_flag": True}}
    assert cfg._extra_keys["workspaces"] == {"my-ws": {"colour": "teal"}}
    assert cfg._extra_keys["memory_stores"] == {"my-store": {"shard": 3}}

    cfg.save()
    after = json.loads(cfg_home.read_text(encoding="utf-8"))
    assert after["agents"]["my-agent"]["retired_flag"] is True
    assert after["agents"]["my-agent"]["model"] == "auto"
    assert after["workspaces"]["my-ws"]["colour"] == "teal"
    assert after["memory_stores"]["my-store"]["shard"] == 3


def test_a_deleted_record_does_not_come_back(cfg_home):
    """Fill-only at record granularity too: deleting the record in memory must
    not resurrect it via its captured unknown keys."""
    _write(cfg_home, {"agents": {"gone": {"model": "auto", "retired_flag": True}}})
    cfg = KiroCrewConfig.load()
    cfg.agents.pop("gone")
    assert "gone" not in cfg.to_dict()["agents"]


def test_unknown_keys_inside_a_slack_channel_record_survive_save(cfg_home):
    """slack.channels.<id> is a map of dataclass records rebuilt with asdict, so
    a key a newer build wrote there (a per-channel override) was erased by the
    first save()."""
    _write(
        cfg_home,
        {"slack": {"channels": {"C0123": {"activation": "observe", "future_field": "x"}}}},
    )
    cfg = KiroCrewConfig.load()
    assert cfg._extra_keys.get("slack.channels") == {"C0123": {"future_field": "x"}}

    cfg.save()
    channel = json.loads(cfg_home.read_text(encoding="utf-8"))["slack"]["channels"]["C0123"]
    assert channel.get("future_field") == "x"
    assert channel["activation"] == "observe"


def test_a_slack_channel_unknown_key_never_overwrites_a_live_value(cfg_home):
    _write(
        cfg_home,
        {"slack": {"channels": {"C0123": {"activation": "observe", "future_field": "x"}}}},
    )
    cfg = KiroCrewConfig.load()
    cfg.slack_channels["C0123"].activation = "always"
    emitted = cfg.to_dict()["slack"]["channels"]["C0123"]
    assert emitted["activation"] == "always"
    assert emitted.get("future_field") == "x"


def test_a_deleted_slack_channel_does_not_come_back(cfg_home):
    _write(
        cfg_home,
        {"slack": {"channels": {"C0123": {"activation": "observe", "future_field": "x"}}}},
    )
    cfg = KiroCrewConfig.load()
    cfg.slack_channels.pop("C0123")
    assert "C0123" not in cfg.to_dict().get("slack", {}).get("channels", {})


def test_slack_channel_unknown_keys_are_not_shipped_to_the_browser(cfg_home):
    from kiro_crew.dashboard.handlers.core import _masked_config_dict

    _write(
        cfg_home,
        {"slack": {"channels": {"C0123": {"activation": "observe", "legacy_secret": "xoxb-S"}}}},
    )
    cfg = KiroCrewConfig.load()
    assert cfg.to_dict()["slack"]["channels"]["C0123"].get("legacy_secret") == "xoxb-S"
    assert "xoxb-S" not in json.dumps(_masked_config_dict(cfg))


def test_record_unknown_keys_are_not_shipped_to_the_browser(cfg_home):
    from kiro_crew.dashboard.handlers.core import _masked_config_dict

    _write(cfg_home, {"agents": {"a": {"model": "auto", "legacy_token": "xoxb-S"}}})
    cfg = KiroCrewConfig.load()
    assert cfg.to_dict()["agents"]["a"]["legacy_token"] == "xoxb-S"
    masked = _masked_config_dict(cfg)
    assert "xoxb-S" not in json.dumps(masked)


def test_private_keys_are_not_captured(cfg_home):
    """to_dict() drops private carriers on purpose; capture must not undo that."""
    _write(cfg_home, {"mcp_gateway": {"_stub_roster": ["ghost"]}})
    cfg = KiroCrewConfig.load()
    assert "mcp_gateway" not in cfg._extra_keys
    assert "_stub_roster" not in cfg.to_dict()["mcp_gateway"]


def test_a_cleared_conditional_key_is_not_resurrected(cfg_home):
    """slack.channels is emitted only when non-empty, so its absence is a
    deliberate deletion -- restoring it from capture would undo the deletion."""
    _write(
        cfg_home,
        {"slack": {"channels": {"C1": {"activation": "always"}}}},
    )
    cfg = KiroCrewConfig.load()
    assert "slack" not in cfg._extra_keys

    cfg.slack_channels = {}
    cfg.save()
    after = json.loads(cfg_home.read_text(encoding="utf-8"))
    assert not after["slack"].get("channels")


def test_a_rejected_modelled_value_stays_dropped(cfg_home):
    """A key the schema DOES model but validation refused must not be restored:
    re-emitting it would make the bad value permanent and re-warn every load."""
    _write(cfg_home, {"agent": {"approval_mode": "not-a-real-mode"}})
    cfg = KiroCrewConfig.load()
    assert "agent" not in cfg._extra_keys
    assert cfg.to_dict()["agent"]["approval_mode"] != "not-a-real-mode"


def test_a_legacy_alias_is_not_pinned_in_the_file(cfg_home):
    """knowledge.auto_ingest_doc_links is still READ but save() settles on the
    canonical auto_add_documents; capture must not pin the old spelling."""
    _write(cfg_home, {"knowledge": {"auto_ingest_doc_links": True}})
    cfg = KiroCrewConfig.load()
    assert "knowledge" not in cfg._extra_keys

    d = cfg.to_dict()
    assert d["knowledge"]["auto_add_documents"] is True
    assert "auto_ingest_doc_links" not in d["knowledge"]


def test_the_auto_approve_aliases_are_not_pinned(cfg_home):
    """agent.dangerously_skip_permissions is also read as `dangerouslySkipPermissions`
    and the legacy `yolo`, but save() writes only the canonical spelling. Keeping
    the old ones would leave a contradiction in the file: the canonical grant off
    and a stale `yolo: true` beside it."""
    _write(cfg_home, {"agent": {"yolo": True, "dangerouslySkipPermissions": True}})
    cfg = KiroCrewConfig.load()
    assert "agent" not in cfg._extra_keys
    assert cfg.agent.dangerously_skip_permissions is True

    d = cfg.to_dict()
    assert d["agent"]["dangerously_skip_permissions"] is True
    assert "yolo" not in d["agent"]
    assert "dangerouslySkipPermissions" not in d["agent"]


def test_retired_keys_are_purged_not_preserved(cfg_home):
    """The feature behind these keys is gone, so re-persisting them would keep
    offering a setting with nothing behind it (TestSttRemovedFieldsAreInert)."""
    _write(
        cfg_home,
        {
            "stt": {
                "language_code": "fr-FR",
                "whisper_path": "/usr/local/bin/whisper",
                "mlx_model": "mlx-community/whisper-large-v3-turbo",
                "parakeet_model": "mlx-community/parakeet-tdt-0.6b-v3",
                "device": "cpu",
            }
        },
    )
    cfg = KiroCrewConfig.load()
    assert "stt" not in cfg._extra_keys

    written = cfg.to_dict()["stt"]
    for dead in ("whisper_path", "mlx_model", "parakeet_model", "device"):
        assert dead not in written
    # The live setting sharing the section is untouched.
    assert written["language_code"] == "fr-FR"


_RETIRED_KNOWLEDGE_KEYS = (
    "auto_discover_folder",
    "auto_discover_dirname",
    "auto_ingest_chunk_budget",
    "auto_register_project_docs",
    "max_sources",
)


def test_the_retired_knowledge_chunk_budget_is_purged_not_mistaken_for_a_typo(cfg_home, caplog):
    """auto_discover_folder, auto_discover_dirname, auto_ingest_chunk_budget,
    auto_register_project_docs and max_sources all configured the automatic folder-registration paths, which are gone. None is a
    rename of a surviving field, so each must be dropped on save rather than
    preserved -- and auto_ingest_chunk_budget must not be offered the unrelated
    folder_ingest_chunk_budget as a close-match correction."""
    _write(
        cfg_home,
        {
            "knowledge": {
                "auto_discover_folder": False,
                "auto_discover_dirname": "knowledge-docs",
                "auto_ingest_chunk_budget": 150,
                "auto_register_project_docs": True,
                "max_sources": 50,
                "folder_ingest_chunk_budget": 250,
            }
        },
    )
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        cfg = KiroCrewConfig.load()

    assert "knowledge" not in cfg._extra_keys
    # No retired key resembles the live folder budget: no misspelling warning.
    assert not any(k in w for w in _misspelling_warnings(caplog) for k in _RETIRED_KNOWLEDGE_KEYS)

    written = cfg.to_dict()["knowledge"]
    for dead in _RETIRED_KNOWLEDGE_KEYS:
        assert dead not in written
    # The live setting that shares the section round-trips untouched.
    assert cfg.knowledge.folder_ingest_chunk_budget == 250
    assert written["folder_ingest_chunk_budget"] == 250
    # diagnose_settings reads the same to_dict(), so no retired key shows up there.
    from kiro_crew.dashboard.change_cards import non_default_settings

    diagnosed = {row["key"] for row in non_default_settings()}
    assert not diagnosed & {f"knowledge.{k}" for k in _RETIRED_KNOWLEDGE_KEYS}
    assert "knowledge.folder_ingest_chunk_budget" in diagnosed


def _seed_retired_knowledge_keys(cfgp) -> None:
    _write(
        cfgp,
        {
            "knowledge": {
                "auto_discover_folder": False,
                "auto_discover_dirname": "knowledge-docs",
                "auto_ingest_chunk_budget": 150,
                "auto_register_project_docs": True,
                "max_sources": 50,
                # A RENAMED spelling is still read, so a raw write keeps it.
                "auto_ingest_doc_links": True,
            }
        },
    )


def _assert_retired_knowledge_keys_dropped(cfgp) -> dict:
    written = json.loads(cfgp.read_text(encoding="utf-8"))["knowledge"]
    for dead in _RETIRED_KNOWLEDGE_KEYS:
        assert dead not in written, dead
    assert written["auto_ingest_doc_links"] is True
    return written


@pytest.mark.asyncio
async def test_a_settings_patch_drops_the_retired_knowledge_keys(cfg_home):
    """The Settings PATCH edits the raw document instead of going through
    save(), and the locked writer it goes through drops the retired knowledge keys."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from dashboard_owner_helpers import as_owner

    from kiro_crew.dashboard.handlers import api_kirocrew_config_patch

    _seed_retired_knowledge_keys(cfg_home)
    app = web.Application()
    app.router.add_patch("/api/config/kirocrew", api_kirocrew_config_patch)
    async with TestClient(TestServer(as_owner(app))) as c:
        resp = await c.patch(
            "/api/config/kirocrew",
            json={"path": "knowledge.auto_ingest_artifacts", "value": False},
        )
        assert resp.status == 200, await resp.text()
    assert _assert_retired_knowledge_keys_dropped(cfg_home)["auto_ingest_artifacts"] is False


def test_cli_config_set_drops_the_retired_knowledge_keys(cfg_home):
    """`kirocrew config set` edits the raw document too, and drops them the same way."""
    import argparse
    from unittest.mock import patch

    from kiro_crew.cli_config import _config_cmd

    _seed_retired_knowledge_keys(cfg_home)
    args = argparse.Namespace(
        config_action="set",
        key="knowledge.auto_ingest_artifacts",
        value="false",
        file=None,
        local=False,
    )
    with (
        patch("kiro_crew.cli_config.config_path", return_value=cfg_home),
        patch("kiro_crew.cli_config.config_local_path", return_value=L.config_local_path()),
        patch("kiro_crew.cli_config.sel"),
    ):
        _config_cmd(args)
    assert _assert_retired_knowledge_keys_dropped(cfg_home)["auto_ingest_artifacts"] is False


def test_config_defaults_adopt_drops_the_retired_keys_but_leaves_the_overlay(cfg_home):
    """`kirocrew config defaults --adopt` rewrites config.json through the locked
    writer without naming the retired keys, and the write still drops them, so the
    load-time "dropped on the next save" warning stops. A RENAMED spelling is still
    read and stays; config.local.json is the operator's own file and keeps them."""
    import argparse
    from unittest.mock import patch

    from kiro_crew.cli_config import _config_cmd

    _write(
        cfg_home,
        {
            "session": {"autocompact_pct": 90.0},
            "dashboard": {"use_builtin_browser": False, "browser_view_port": 7912},
            "knowledge": {"auto_ingest_doc_links": True},
        },
    )
    overlay = L.config_local_path()
    overlay_text = json.dumps({"dashboard": {"browser_view_port": 9222}})
    overlay.write_text(overlay_text, encoding="utf-8")
    args = argparse.Namespace(
        config_action="defaults", keys=["session.autocompact_pct"], adopt=True, keep=False
    )
    with (
        patch("kiro_crew.cli_config.config_path", return_value=cfg_home),
        patch("kiro_crew.cli_config.config_local_path", return_value=overlay),
        patch("kiro_crew.cli_config.sel"),
    ):
        _config_cmd(args)

    written = json.loads(cfg_home.read_text(encoding="utf-8"))
    assert "autocompact_pct" not in written["session"]
    assert "use_builtin_browser" not in written["dashboard"]
    assert "browser_view_port" not in written["dashboard"]
    assert written["knowledge"]["auto_ingest_doc_links"] is True

    L.update_config_locked(overlay, mutate=lambda doc: doc, stamp_meta=False)
    assert json.loads(overlay.read_text(encoding="utf-8")) == json.loads(overlay_text)


def test_a_locked_write_to_config_json_under_another_spelling_drops_the_retired_keys(cfg_home):
    """The settings import's Merge names config.json under the raw KIROCREW_HOME, which
    can spell the data home differently from config_path(); its write drops them too."""
    (cfg_home.parent / "sub").mkdir()
    _write(cfg_home, {"dashboard": {"use_builtin_browser": False, "browser_view_port": 7912}})

    L.update_config_locked(cfg_home.parent / "sub" / ".." / "config.json", mutate=lambda doc: doc)

    assert json.loads(cfg_home.read_text(encoding="utf-8")).get("dashboard", {}) == {}


def test_the_retired_conductor_skill_flag_is_purged(cfg_home):
    """agent.conductor_skill (the dashboard's old "Orchestrator Mode" toggle)
    generated an always-on delegation skill; crew routing now goes through the
    `select_crew` MCP tool, so the flag has nothing behind it. A config that still
    carries it must load undegraded, not grow an attribute for it, and drop it on
    save rather than keep advertising a dead setting."""
    _write(cfg_home, {"agent": {"conductor_skill": True, "subagent_stall_idle_secs": 300}})
    cfg = KiroCrewConfig.load()
    assert "agent" not in cfg._extra_keys
    assert cfg.degraded_sections == frozenset()
    assert not hasattr(cfg.agent, "conductor_skill")

    written = cfg.to_dict()["agent"]
    assert "conductor_skill" not in written
    assert written["subagent_stall_idle_secs"] == 300


def _seed_retired_cpu_cost_and_layout_switch(cfgp) -> None:
    _write(
        cfgp,
        {
            "agent": {
                "subagent_cpu_cost_cores": 0.8,
                "subagent_max_turns": 1000,
                "subagent_stall_idle_secs": 300,
            },
            "dashboard": {"feature_previews": {"layout_harness": True, "explore": True}},
        },
    )


def _assert_retired_cpu_cost_and_layout_switch_dropped(cfgp) -> dict:
    written = json.loads(cfgp.read_text(encoding="utf-8"))
    assert "subagent_cpu_cost_cores" not in written["agent"]
    assert "subagent_max_turns" not in written["agent"]
    assert written["agent"]["subagent_stall_idle_secs"] == 300
    # A full save also writes the default-on previews; a settings patch does not.
    from kiro_crew.config.sections import FEATURE_PREVIEW_DEFAULT_ON

    previews = dict(written["dashboard"]["feature_previews"])
    for name in FEATURE_PREVIEW_DEFAULT_ON:
        previews.pop(name, None)
    assert previews == {"explore": True}
    return written


def test_the_retired_cpu_cost_and_layout_switch_load_and_drop_on_save(cfg_home, caplog):
    """``agent.subagent_cpu_cost_cores`` sized nothing and the ``layout_harness``
    preview switch gated nothing. A config that still carries them loads with no
    warning and no degraded section, and the next save writes neither."""
    _seed_retired_cpu_cost_and_layout_switch(cfg_home)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        cfg = KiroCrewConfig.load()
    assert cfg.degraded_sections == frozenset()
    assert "agent" not in cfg._extra_keys
    assert not hasattr(cfg.agent, "subagent_cpu_cost_cores")
    assert not hasattr(cfg.agent, "subagent_max_turns")
    from kiro_crew.config.sections import FEATURE_PREVIEW_DEFAULT_ON

    assert cfg.dashboard.feature_previews == {
        "explore": True,
        **dict.fromkeys(FEATURE_PREVIEW_DEFAULT_ON, True),
    }
    assert not [r for r in caplog.records if "subagent_cpu_cost_cores" in r.getMessage()]

    cfg.save()
    _assert_retired_cpu_cost_and_layout_switch_dropped(cfg_home)


@pytest.mark.parametrize("stored", [True, False])
def test_the_graduated_background_jobs_switch_loads_and_is_ignored(cfg_home, caplog, stored):
    """KAS background jobs left Feature previews. A config that still stores the
    ``kas_background_jobs`` switch, on or off, loads with no warning and no degraded
    section, reads nothing from it, and the next save drops it."""
    _write(
        cfg_home,
        {"dashboard": {"feature_previews": {"kas_background_jobs": stored, "explore": True}}},
    )
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config"):
        cfg = KiroCrewConfig.load()
    assert cfg.degraded_sections == frozenset()
    assert "kas_background_jobs" not in cfg.dashboard.feature_previews
    assert not [r for r in caplog.records if "kas_background_jobs" in r.getMessage()]
    cfg.save()
    written = json.loads(cfg_home.read_text(encoding="utf-8"))
    assert "kas_background_jobs" not in written["dashboard"]["feature_previews"]


@pytest.mark.parametrize("stored", [True, False])
def test_the_old_background_compaction_preview_is_ignored(cfg_home, caplog, stored):
    """Background compaction left Feature previews for ``session.background_compaction``,
    which is on by default. A stored ``background_compaction`` preview switch, on or off,
    loads with no warning, is not carried over, and the next save drops it."""
    _write(
        cfg_home,
        {"dashboard": {"feature_previews": {"background_compaction": stored, "explore": True}}},
    )
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config"):
        cfg = KiroCrewConfig.load()
    assert cfg.degraded_sections == frozenset()
    assert cfg.session.background_compaction is True
    assert "background_compaction" not in cfg.dashboard.feature_previews
    assert not [r for r in caplog.records if "background_compaction" in r.getMessage()]
    cfg.save()
    written = json.loads(cfg_home.read_text(encoding="utf-8"))
    assert "background_compaction" not in written["dashboard"]["feature_previews"]
    assert written["session"]["background_compaction"] is True


@pytest.mark.parametrize(
    "dashboard,on",
    [({}, True), ({"crewmate_threads": False}, False), ({"crewmate_threads": True}, True)],
)
def test_reply_threads_are_on_unless_saved_off(cfg_home, dashboard, on):
    _write(cfg_home, {"dashboard": dashboard})
    cfg = KiroCrewConfig.load()
    assert cfg.dashboard.crewmate_threads is on
    cfg.save()
    assert KiroCrewConfig.load().dashboard.crewmate_threads is on


@pytest.mark.asyncio
async def test_a_settings_patch_drops_the_retired_cpu_cost_and_layout_switch(cfg_home):
    """The Settings PATCH edits the raw document, not through save()."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from dashboard_owner_helpers import as_owner

    from kiro_crew.dashboard.handlers import api_kirocrew_config_patch

    _seed_retired_cpu_cost_and_layout_switch(cfg_home)
    app = web.Application()
    app.router.add_patch("/api/config/kirocrew", api_kirocrew_config_patch)
    async with TestClient(TestServer(as_owner(app))) as c:
        resp = await c.patch(
            "/api/config/kirocrew",
            json={"path": "dashboard.feature_previews.explore", "value": True},
        )
        assert resp.status == 200, await resp.text()
    _assert_retired_cpu_cost_and_layout_switch_dropped(cfg_home)


def _retired_notices(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if "no longer exist and are ignored" in r.getMessage()
    ]


def test_the_retired_turn_limit_is_ignored_at_load_and_dropped_on_save(cfg_home, caplog):
    """``agent.subagent_max_turns`` is not a setting: a spawn's own ``max_turns`` is the
    only turn limit. A config that still stores one loads undegraded, grows no
    attribute for it, keeps no captured copy, and the next save writes it out."""
    _write(cfg_home, {"agent": {"subagent_max_turns": 200, "subagent_stall_idle_secs": 300}})
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        cfg = KiroCrewConfig.load()

    assert cfg.degraded_sections == frozenset()
    assert "agent" not in cfg._extra_keys
    assert not hasattr(cfg.agent, "subagent_max_turns")
    assert "subagent_max_turns" not in cfg.to_dict()["agent"]

    cfg.save()
    written = json.loads(cfg_home.read_text(encoding="utf-8"))["agent"]
    assert "subagent_max_turns" not in written
    assert written["subagent_stall_idle_secs"] == 300


@pytest.mark.parametrize(
    "stored, warned",
    [(0, False), (100, False), (1000, False), (200, True), (1, True)],
)
def test_the_retired_turn_limit_is_named_once_only_when_it_is_not_a_written_default(
    cfg_home, caplog, stored, warned
):
    """Without an acknowledgment, only a value outside the written defaults warns."""
    _write(cfg_home, {"agent": {"subagent_max_turns": stored}})
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        KiroCrewConfig.load()

    notices = _retired_notices(caplog)
    assert len(notices) == int(warned)
    if warned:
        assert "agent.subagent_max_turns" in notices[0]


@pytest.mark.parametrize(
    "stored, kept, warned",
    [(1000, 1000, True), (100, 100, True), (0, 0, True), (1000, 100, False), (0, False, False)],
)
def test_retired_turn_limit_warns_for_an_exactly_acknowledged_default(
    cfg_home, caplog, stored, kept, warned
):
    from kiro_crew.config.superseded_defaults import write_acked_superseded

    key = "agent.subagent_max_turns"
    _write(cfg_home, {"agent": {"subagent_max_turns": stored}})
    write_acked_superseded({key: kept})
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        KiroCrewConfig.load()

    notices = _retired_notices(caplog)
    assert len(notices) == int(warned)
    if warned:
        assert key in notices[0]


@pytest.mark.parametrize(
    "key, stored, warned",
    [
        ("use_builtin_browser", True, False),
        ("use_builtin_browser", False, True),
        ("browser_view_port", 0, False),
        ("browser_view_port", 7912, True),
    ],
)
def test_each_retired_browser_key_warns_only_for_a_nondefault_value(caplog, key, stored, warned):
    _resolution.warn_retired_section_keys({"dashboard": {key: stored}})

    notices = _retired_notices(caplog)
    assert len(notices) == int(warned)
    if warned:
        assert f"dashboard.{key}" in notices[0]


def test_retired_key_warning_reads_acknowledgments_only_for_written_defaults():
    read_acks = Mock(return_value={})
    _resolution.warn_retired_section_keys(
        {"agent": {"subagent_max_turns": 200}}, read_acks=read_acks
    )
    read_acks.assert_not_called()

    _resolution.warn_retired_section_keys(
        {"dashboard": {"use_builtin_browser": True, "browser_view_port": 0}}, read_acks=read_acks
    )
    read_acks.assert_called_once_with()


def test_the_retired_browser_keys_are_dropped_with_one_warning(cfg_home, caplog):
    """``dashboard.use_builtin_browser`` and ``dashboard.browser_view_port`` went with
    the agent browser they configured. An existing config that still carries them
    loads, is told ONCE that they are gone, and writes them out on the next save."""
    _write(
        cfg_home,
        {
            "dashboard": {
                "use_builtin_browser": False,
                "browser_view_port": 7912,
                "browser_local_origins": ["localhost:5173"],
            }
        },
    )
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        cfg = KiroCrewConfig.load()

    assert "dashboard" not in cfg._extra_keys
    assert not hasattr(cfg.dashboard, "use_builtin_browser")
    assert not hasattr(cfg.dashboard, "browser_view_port")
    notices = [
        r.getMessage()
        for r in caplog.records
        if "no longer exist and are ignored" in r.getMessage()
    ]
    assert len(notices) == 1
    assert "dashboard.use_builtin_browser" in notices[0]
    assert "dashboard.browser_view_port" in notices[0]

    cfg.save()
    written = json.loads(cfg_home.read_text(encoding="utf-8"))["dashboard"]
    assert "use_builtin_browser" not in written and "browser_view_port" not in written
    # The live setting sharing the section is untouched.
    assert written["browser_local_origins"] == ["localhost:5173"]


@pytest.mark.parametrize("view_port, changed", [(0, False), (9222, True)])
def test_the_retired_browser_keys_at_the_defaults_older_builds_wrote_get_no_notice(
    cfg_home, caplog, view_port, changed
):
    """0.11.2 wrote both keys into every config it saved, at their defaults, so
    an upgraded operator who never touched them is not told they set them. A value
    they changed is still named; either way the next save drops the keys."""
    _write(
        cfg_home,
        {"dashboard": {"use_builtin_browser": True, "browser_view_port": view_port}},
    )
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        cfg = KiroCrewConfig.load()

    notices = [
        r.getMessage()
        for r in caplog.records
        if "no longer exist and are ignored" in r.getMessage()
    ]
    assert len(notices) == int(changed)
    if changed:
        assert "dashboard.browser_view_port" in notices[0]
        assert "use_builtin_browser" not in notices[0]

    cfg.save()
    written = json.loads(cfg_home.read_text(encoding="utf-8"))["dashboard"]
    assert "use_builtin_browser" not in written and "browser_view_port" not in written


def test_a_config_without_the_retired_browser_keys_gets_no_notice(cfg_home, caplog):
    _write(cfg_home, {"dashboard": {"browser_local_origins": []}})
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        KiroCrewConfig.load()
    assert not [r for r in caplog.records if "no longer exist and are ignored" in r.getMessage()]


def test_an_unknown_nested_key_is_not_shipped_to_the_browser(cfg_home):
    """The browser-facing config response drops captured keys.

    ``_masked_config_dict`` masks by SCHEMA path, so an unknown key is invisible
    to the sensitivity walk. A credential a previous build stored under a
    since-renamed key would otherwise ship verbatim to any authenticated reader,
    which is the same reason the response already drops ``_extra_sections``."""
    from kiro_crew.dashboard.handlers.core import _masked_config_dict

    _write(cfg_home, {"slack": {"legacy_bot_token": "xoxb-SECRET"}})
    cfg = KiroCrewConfig.load()
    assert cfg._extra_keys.get("slack") == {"legacy_bot_token": "xoxb-SECRET"}

    # Preserved for save()...
    assert cfg.to_dict()["slack"]["legacy_bot_token"] == "xoxb-SECRET"
    # ...and absent from what the dashboard is handed.
    masked = _masked_config_dict(cfg)
    assert "legacy_bot_token" not in masked["slack"]
    assert "xoxb-SECRET" not in json.dumps(masked)


# ── Robustness ─────────────────────────────────────────────────────────────


def test_a_non_dict_section_does_not_crash_capture(cfg_home):
    _write(cfg_home, {"agent": "not-an-object", "session": [1, 2]})
    cfg = KiroCrewConfig.load()
    assert cfg._extra_keys == {}
    cfg.save()  # must not raise


def test_capture_never_overwrites_a_live_value(cfg_home):
    """Capture only FILLS a gap. A modelled value set in memory must win."""
    _write(cfg_home, {"agent": {"reasoning_effort": "low", "retired_knob": "x"}})
    cfg = KiroCrewConfig.load()
    cfg.agent.reasoning_effort = "high"
    d = cfg.to_dict()
    assert d["agent"]["reasoning_effort"] == "high"
    assert d["agent"]["retired_knob"] == "x"


def test_private_carriers_never_reach_the_file(cfg_home):
    _write(cfg_home, {"agent": {"retired_knob": "x"}})
    KiroCrewConfig.load().save()
    after = json.loads(cfg_home.read_text(encoding="utf-8"))
    assert "_extra_keys" not in after
    assert "_extra_sections" not in after


def test_an_overlay_only_unknown_key_does_not_leak_into_the_base_file(cfg_home, tmp_path):
    """config.local.json values are subtracted on save; a key that exists ONLY in
    the overlay is not captured at all (capture reads the base view), so nothing
    about it can reach config.json."""
    _write(cfg_home, {"agent": {"provider": "acp"}})
    (tmp_path / "config.local.json").write_text(
        json.dumps({"agent": {"overlay_only_knob": "local"}}), encoding="utf-8"
    )

    cfg = KiroCrewConfig.load()
    assert "agent" not in cfg._extra_keys
    cfg.save()

    after = json.loads(cfg_home.read_text(encoding="utf-8"))
    assert "overlay_only_knob" not in after["agent"]


def test_an_overlay_shadowed_unknown_key_keeps_its_base_value(cfg_home, tmp_path):
    """The base and the overlay both hold an unknown nested key with DIFFERENT
    values. Capturing the merged value made save() emit the overlay's leaf, which
    the overlay subtraction then removed -- permanently deleting the base file's
    own value, so removing the overlay later revealed nothing. Capturing the base
    view keeps the base value in config.json while the overlay still wins live."""
    _write(cfg_home, {"agent": {"provider": "acp", "retired": "BASE"}})
    (tmp_path / "config.local.json").write_text(
        json.dumps({"agent": {"retired": "OVERLAY"}}), encoding="utf-8"
    )

    cfg = KiroCrewConfig.load()
    assert cfg._extra_keys.get("agent") == {"retired": "BASE"}
    cfg.save()

    after = json.loads(cfg_home.read_text(encoding="utf-8"))
    assert after["agent"]["retired"] == "BASE"


def test_the_base_value_survives_a_cache_hit_too(cfg_home, tmp_path):
    """The overlay is out of scope on a validated-data cache hit; the base copy
    rides in the cache sidecar so the second load captures exactly as the first."""
    _write(cfg_home, {"agent": {"provider": "acp", "retired": "BASE"}})
    (tmp_path / "config.local.json").write_text(
        json.dumps({"agent": {"retired": "OVERLAY"}}), encoding="utf-8"
    )

    first = KiroCrewConfig.load()  # disk path, populates the cache
    second = KiroCrewConfig.load()  # cache path
    assert first._extra_keys == second._extra_keys == {"agent": {"retired": "BASE"}}

    second.save()
    after = json.loads(cfg_home.read_text(encoding="utf-8"))
    assert after["agent"]["retired"] == "BASE"


def test_cache_data_and_sidecar_are_served_together_or_not_at_all():
    """A clear() between two separate fetches would hand the loader a merged
    document with an EMPTY base shadow; get_with_sidecar makes the pair atomic."""
    from kiro_crew.config.validation import ConfigCache

    cache = ConfigCache()
    fp = ("fp",)
    cache.store({"agent": {"k": "MERGED"}}, fp, {"base_shadow": {"agent": {"k": "BASE"}}})
    got = cache.get_with_sidecar(fp)
    assert got is not None
    data, sidecar, digest = got
    assert data == {"agent": {"k": "MERGED"}}
    assert sidecar == {"base_shadow": {"agent": {"k": "BASE"}}}
    assert digest is None, "a store that named no bytes must not claim provenance"
    # Deep copies: mutating what was handed out cannot poison the cache.
    data["agent"]["k"] = "X"
    sidecar["base_shadow"]["agent"]["k"] = "Y"
    assert cache.get_with_sidecar(fp) == (
        {"agent": {"k": "MERGED"}},
        {"base_shadow": {"agent": {"k": "BASE"}}},
        None,
    )
    cache.clear()
    assert cache.get_with_sidecar(fp) is None
    assert cache.get(fp) is None


def test_a_real_load_records_the_digest_of_the_bytes_it_parsed(cfg_home):
    """The object must be able to say which content it came from, cold or cached.

    Staleness checks compare this digest with a fresh read. A missing digest lets a
    stale copy pass, and a cold/cached mismatch makes the answer depend on the cache.
    """
    _write(cfg_home, {"agent": {"provider": "acp"}})
    L._CONFIG_CACHE.clear()
    # A first load can rewrite config.json (the write-back migration completes a
    # partial document), so the bytes to compare against are the ones standing
    # BEFORE the load. The next load reads the migrated file and leaves it alone.
    L.KiroCrewConfig.load()

    before = L.config_content_stamp()
    L._CONFIG_CACHE.clear()
    cold = L.KiroCrewConfig.load()
    cold_digest = getattr(cold, "_content_digest", None)
    assert cold_digest == before, (
        "a load that read the files did not record the digest of what it read, so "
        "nothing downstream can tell a current copy from a stale one"
    )

    warm = L.KiroCrewConfig.load()
    assert getattr(warm, "_content_digest", None) == cold_digest, (
        "the cached path reported different provenance from the cold path, so the "
        "answer depends on whether the cache was warm"
    )

    # New bytes: the digest must move with them.
    _write(cfg_home, {"agent": {"provider": "acp", "added": "key"}})
    moved = L.config_content_stamp()
    after = L.KiroCrewConfig.load()
    after_digest = getattr(after, "_content_digest", None)
    assert after_digest not in (None, cold_digest), "the digest did not move when the content did"
    assert after_digest == moved


def test_a_load_that_rewrote_the_file_names_the_bytes_it_parsed(cfg_home):
    """A migrating load parsed the OLD document, so that is what it must name.

    Claiming the rewritten bytes would say this object came from content it never
    read. The consequence is deliberate and self-limiting: a caller comparing against
    the live file sees a mismatch and declines for that one request, and the next load
    reads the migrated file and agrees with it again.
    """
    _write(cfg_home, {"agent": {"provider": "acp"}})
    L._CONFIG_CACHE.clear()
    parsed = L.config_content_stamp()

    cfg = L.KiroCrewConfig.load()
    rewritten = L.config_content_stamp()
    assert rewritten != parsed, "this fixture no longer exercises the write-back migration"
    assert (
        getattr(cfg, "_content_digest", None) == parsed
    ), "the load named the bytes it WROTE rather than the ones it parsed"

    L._CONFIG_CACHE.clear()
    settled = L.KiroCrewConfig.load()
    assert getattr(settled, "_content_digest", None) == L.config_content_stamp(), (
        "the next load did not agree with the migrated file, so the mismatch is not "
        "limited to the migrating request"
    )


def test_a_load_with_no_config_files_at_all_still_names_that_state(cfg_home):
    """ "Neither file exists" is a valid state with bytes to name, so it is named.

    No digest would read as "provenance unknown", and a caller declining on that would
    decline forever on a home with no config yet. Deleting config.json is ordinary.
    """
    L._CONFIG_CACHE.clear()
    assert not cfg_home.exists()
    cfg = L.KiroCrewConfig.load()
    digest = getattr(cfg, "_content_digest", None)
    assert digest is not None, "an absent config named no bytes, so nothing may reconcile"
    assert (
        digest == L.config_content_stamp()
    ), "the digest does not agree with the live state of the two files"


def test_a_document_that_read_whole_but_would_not_parse_still_names_its_bytes(cfg_home):
    """A digest answers "is the file still what I read", which a parse failure allows.

    The bytes were read whole, so they can be named; what a typo costs is faithful
    CONTENT, and ``degraded_sections`` is what reports that. Conflating the two withheld
    a digest the bytes supported, and every later read then treated a recoverable typo
    as unknown provenance.
    """
    L._CONFIG_CACHE.clear()
    # cfg_home IS the config.json path. Bytes that read whole, content that will not.
    cfg_home.write_text('{"agent": {"provider": "acp"},,}', encoding="utf-8")

    cfg = L.KiroCrewConfig.load()
    digest = getattr(cfg, "_content_digest", None)
    assert digest is not None, "bytes that read whole were left unnamed"
    assert digest == L.config_content_stamp(), "the digest does not name the file on disk"
    assert cfg.degraded_sections, (
        "the load reported no degradation, so nothing downstream can tell this config "
        "carries defaults rather than what the operator wrote"
    )


def test_a_non_utf8_config_degrades_to_defaults_instead_of_raising(cfg_home):
    """A hand-edited file saved in the wrong encoding must not stop the gateway.

    ``UnicodeDecodeError`` is a ``ValueError``, not an ``OSError``, so it needs its
    own handling. The read never completed, so the load reports no provenance, which
    stops anything correcting a durable projection from these defaults.
    """
    L._CONFIG_CACHE.clear()
    # A UTF-8 decoder cannot read this byte, so read_text raises before json sees it.
    cfg_home.write_bytes(b'{"agent": {"provider": "\xff\xfe acp"}}')

    cfg = L.KiroCrewConfig.load()

    assert cfg.agent.provider != "\ufffd", "the loader substituted replacement characters"
    assert cfg.degraded_sections, (
        "a config that could not be decoded reported no degradation, so a caller "
        "cannot tell these values are defaults rather than the operator's"
    )
    assert getattr(cfg, "_content_digest", None) is None, (
        "bytes that never decoded were given a digest, so a later comparison would "
        "read them as known provenance"
    )
    assert L.config_content_stamp() is None, (
        "the live-file stamp named bytes it could not read, which a caller would "
        "compare as a match"
    )


def test_a_load_that_could_not_read_the_files_records_no_provenance(cfg_home, monkeypatch):
    """A read that never completed captured nothing, so there are no bytes to name.

    Reporting a digest here would certify whatever a LATER read would find as the
    content this object came from, and a caller comparing it would see a match and
    write field defaults into a durable projection.
    """
    L._CONFIG_CACHE.clear()
    _write(cfg_home, {"agent": {"provider": "acp"}})
    real_read_text = pathlib.Path.read_text

    def _unreadable(self, *a, **kw):
        # The file is there and the read does not complete, which is the case the
        # parse-failure one above must stay distinct from.
        if self == cfg_home:
            raise OSError("the read did not complete")
        return real_read_text(self, *a, **kw)

    monkeypatch.setattr(pathlib.Path, "read_text", _unreadable)
    cfg = L.KiroCrewConfig.load()
    assert (
        getattr(cfg, "_content_digest", None) is None
    ), "a load whose read failed claimed provenance it does not have"


def test_a_cache_entry_reports_the_bytes_it_was_parsed_from_not_its_fingerprint():
    """A fingerprint cannot identify content, so the entry must carry its own digest.

    The fingerprint is stat metadata, and a same-size replacement can match it exactly.
    The digest is taken in the same lock hold as the data, so a colliding replacement
    shows up as a different digest.
    """
    from kiro_crew.config.validation import ConfigCache

    cache = ConfigCache()
    collided_fp = ("same-stat-signature",)

    cache.store({"agent": {"model": "sonnet"}}, collided_fp, None, content_digest="digest-of-old")
    got = cache.get_with_sidecar(collided_fp)
    assert got is not None
    data, _sidecar, digest = got
    assert data == {"agent": {"model": "sonnet"}}
    assert digest == "digest-of-old", (
        "the entry cannot say which bytes it was parsed from, so a caller has nothing "
        "to compare the live content against"
    )

    # The replacement: different content, SAME fingerprint. Without a per-entry
    # digest the two are indistinguishable through this cache.
    cache.store({"agent": {"model": "opus"}}, collided_fp, None, content_digest="digest-of-new")
    got = cache.get_with_sidecar(collided_fp)
    assert got is not None
    data, _sidecar, digest = got
    assert (data, digest) == ({"agent": {"model": "opus"}}, "digest-of-new")
    assert digest != "digest-of-old", "a colliding fingerprint must not carry a stale digest"


def test_an_overlay_shadowed_unknown_section_keeps_its_base_values(cfg_home, tmp_path):
    """The same fix covers the older _extra_sections capture."""
    _write(cfg_home, {"agent": {}, "amazon": {"flags": "-o -s", "keep": 1}})
    (tmp_path / "config.local.json").write_text(
        json.dumps({"amazon": {"flags": "-x"}}), encoding="utf-8"
    )

    cfg = KiroCrewConfig.load()
    assert cfg._extra_sections.get("amazon") == {"flags": "-o -s", "keep": 1}
    cfg.save()

    after = json.loads(cfg_home.read_text(encoding="utf-8"))
    assert after["amazon"] == {"flags": "-o -s", "keep": 1}


# ── A key that looks like a misspelled field is reported ───────────────────

_MISSPELLING_WARNING = "unrecognized keys inside known sections"


def _misspelling_warnings(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelno >= logging.WARNING and _MISSPELLING_WARNING in r.getMessage()
    ]


def test_a_misspelled_section_key_is_reported_with_the_field_it_resembles(cfg_home, caplog):
    default_timeout = KiroCrewConfig().agent.subagent_timeout_secs
    _write(cfg_home, {"agent": {"subagent_timeout_sec": default_timeout + 777}})

    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        cfg = KiroCrewConfig.load()

    (warning,) = _misspelling_warnings(caplog)
    assert "agent.subagent_timeout_sec (did you mean agent.subagent_timeout_secs?)" in warning
    # The typo has no effect, and it is still kept for the round-trip.
    assert cfg.agent.subagent_timeout_secs == default_timeout
    assert cfg._extra_keys["agent"] == {"subagent_timeout_sec": default_timeout + 777}


def test_the_misspelling_warning_fires_once_per_disk_read(cfg_home, caplog):
    _write(cfg_home, {"agent": {"subagent_timeout_sec": 1}})
    KiroCrewConfig.load()  # may rewrite the file (write-back migration)
    KiroCrewConfig.load()  # reads the settled file and caches it
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        KiroCrewConfig.load()  # unchanged file: a cache hit, no warning
        assert _misspelling_warnings(caplog) == []
        _write(cfg_home, {"agent": {"subagent_timeout_sec": 22}})
        KiroCrewConfig.load()  # a changed file is read again, and reported again
    assert len(_misspelling_warnings(caplog)) == 1


def test_an_unknown_key_with_no_close_field_is_not_reported(cfg_home, caplog):
    _write(cfg_home, {"agent": {"provider": "acp", "retired_knob": "keep-me"}})
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        cfg = KiroCrewConfig.load()
    assert _misspelling_warnings(caplog) == []
    assert cfg._extra_keys["agent"] == {"retired_knob": "keep-me"}


def test_a_misspelling_in_the_overlay_is_reported(cfg_home, tmp_path, caplog):
    _write(cfg_home, {"agent": {"provider": "acp"}})
    (tmp_path / "config.local.json").write_text(
        json.dumps({"agent": {"subagent_timeout_sec": 5}}), encoding="utf-8"
    )
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        KiroCrewConfig.load()
    (warning,) = _misspelling_warnings(caplog)
    assert "agent.subagent_timeout_sec" in warning


def test_a_misspelled_key_inside_a_named_record_is_reported(cfg_home, caplog):
    _write(cfg_home, {"agents": {"my-agent": {"model": "auto", "modle": "opus"}}})
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        cfg = KiroCrewConfig.load()
    (warning,) = _misspelling_warnings(caplog)
    assert "agents.my-agent.modle (did you mean agents.my-agent.model?)" in warning
    assert cfg._extra_keys["agents"] == {"my-agent": {"modle": "opus"}}
