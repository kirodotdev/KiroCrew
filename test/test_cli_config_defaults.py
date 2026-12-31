"""``kirocrew config defaults`` -- review, adopt, or affirm superseded defaults.

The load path can only REPORT drift: a stored old default and a deliberate opt-out
are the same bytes, so it must not rewrite either. This command is the surface
where the operator resolves that ambiguity themselves, which is what lets the
report be one answerable line instead of a permanent per-key notice.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.config import superseded_defaults as SD

DRIFTED = {
    "session": {"autocompact_pct": 90.0},
    "mcp_gateway": {"forward_declared_env": False},
}


def _args(*, keys: list[str] | None = None, adopt: bool = False, keep: bool = False):
    return argparse.Namespace(config_action="defaults", keys=keys or [], adopt=adopt, keep=keep)


def _run(args: argparse.Namespace, config_dir: Path) -> None:
    from kiro_crew.cli_config import _config_cmd

    with (
        patch("kiro_crew.cli_config.config_path", return_value=config_dir / "config.json"),
        patch(
            "kiro_crew.cli_config.config_local_path",
            return_value=config_dir / "config.local.json",
        ),
        patch("kiro_crew.config.loader.config_path", return_value=config_dir / "config.json"),
        patch("kiro_crew.config.loader.config_dir", return_value=config_dir),
        patch("kiro_crew.cli_config.sel"),
    ):
        _config_cmd(args)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    d = tmp_path / "crew"
    d.mkdir()
    (d / "config.json").write_text(json.dumps(DRIFTED), encoding="utf-8")
    return d


def _stored(home: Path) -> dict:
    return json.loads((home / "config.json").read_text(encoding="utf-8"))


def test_listing_names_every_drifted_key_and_both_commands(home, capsys):
    _run(_args(), home)
    out = capsys.readouterr().out
    assert "session.autocompact_pct" in out
    assert "mcp_gateway.forward_declared_env" in out
    assert "--adopt" in out and "--keep" in out
    # Listing changes nothing.
    assert _stored(home) == DRIFTED


def test_adopt_removes_the_keys_so_the_current_default_applies(home, capsys):
    _run(_args(adopt=True), home)
    saved = _stored(home)
    assert "autocompact_pct" not in saved["session"]
    assert "forward_declared_env" not in saved["mcp_gateway"]
    out = capsys.readouterr().out
    assert "current default now applies" in out


def test_adopt_touches_only_the_named_key(home):
    _run(_args(keys=["session.autocompact_pct"], adopt=True), home)
    saved = _stored(home)
    assert "autocompact_pct" not in saved["session"]
    # The escape-hatch key is left exactly as the operator stored it.
    assert saved["mcp_gateway"]["forward_declared_env"] is False


def test_adopt_leaves_a_value_that_changed_since_it_was_listed(home):
    """Re-detection happens inside the lock, so a concurrent edit is not discarded."""
    from kiro_crew import cli_config
    from kiro_crew.cli_config import _config_cmd

    def _steal(existing: dict) -> dict:
        existing["session"]["autocompact_pct"] = 55.0
        return existing

    real = SD.superseded_default_drift
    calls: list[int] = []

    def _drift(base_data, acked=None):
        # First call is the snapshot read; mutate the file before the locked pass.
        calls.append(1)
        if len(calls) == 1:
            from kiro_crew.config.loader import update_config_locked

            update_config_locked(home / "config.json", mutate=_steal)
        return real(base_data, acked)

    with (
        patch("kiro_crew.cli_config.config_path", return_value=home / "config.json"),
        patch(
            "kiro_crew.cli_config.config_local_path",
            return_value=home / "config.local.json",
        ),
        patch("kiro_crew.config.loader.config_dir", return_value=home),
        patch("kiro_crew.cli_config.sel"),
        patch.object(cli_config, "superseded_default_drift", _drift),
    ):
        _config_cmd(_args(keys=["session.autocompact_pct"], adopt=True))

    assert _stored(home)["session"]["autocompact_pct"] == 55.0


def test_adopt_leaves_a_value_that_moved_to_another_old_default_of_its_key(home):
    """A key can have a row per old default. The locked pass drops the row that was
    listed, so a value moved to another of them meanwhile is kept as a new choice."""
    from kiro_crew import cli_config
    from kiro_crew.cli_config import _config_cmd

    (home / "config.json").write_text(
        json.dumps({"agent": {"subagent_timeout_secs": 10800}}), encoding="utf-8"
    )

    def _steal(existing: dict) -> dict:
        existing["agent"]["subagent_timeout_secs"] = 1800
        return existing

    real = SD.superseded_default_drift
    calls: list[int] = []

    def _drift(base_data, acked=None):
        # First call is the snapshot read; mutate the file before the locked pass.
        calls.append(1)
        if len(calls) == 1:
            from kiro_crew.config.loader import update_config_locked

            update_config_locked(home / "config.json", mutate=_steal)
        return real(base_data, acked)

    with (
        patch("kiro_crew.cli_config.config_path", return_value=home / "config.json"),
        patch(
            "kiro_crew.cli_config.config_local_path",
            return_value=home / "config.local.json",
        ),
        patch("kiro_crew.config.loader.config_dir", return_value=home),
        patch("kiro_crew.cli_config.sel"),
        patch.object(cli_config, "superseded_default_drift", _drift),
    ):
        _config_cmd(_args(keys=["agent.subagent_timeout_secs"], adopt=True))

    assert _stored(home)["agent"]["subagent_timeout_secs"] == 1800


def test_keep_records_the_stored_values_and_silences_the_report(home, capsys):
    _run(_args(keep=True), home)
    with patch("kiro_crew.config.loader.config_dir", return_value=home):
        assert SD.acked_superseded() == {
            "session.autocompact_pct": 90.0,
            "mcp_gateway.forward_declared_env": False,
        }
        assert SD.superseded_default_drift(DRIFTED) == []
    # Nothing in the config document changed -- an ack is bookkeeping, not a setting.
    assert _stored(home) == DRIFTED
    assert "recorded as intentional" in capsys.readouterr().out


_RESTART_BOUND = "dashboard.loop_stall_exit_after_secs"


def _store_a_restart_bound_drift(home: Path) -> None:
    stored = {**DRIFTED, "dashboard": {"loop_stall_exit_after_secs": 25}}
    (home / "config.json").write_text(json.dumps(stored), encoding="utf-8")


def test_the_restart_hint_names_only_restart_bound_keys(home, capsys):
    """The schema's ``restart=True`` mark decides the hint, so a key the mark leaves
    hot is not sent through a restart. ``loop_stall_exit_after_secs`` is marked;
    ``autocompact_pct`` is not, and ``forward_declared_env`` restarts the shared MCP
    servers alone from the live watcher."""
    from kiro_crew.config.schema import requires_restart

    _store_a_restart_bound_drift(home)
    assert requires_restart(_RESTART_BOUND)
    assert not requires_restart("session.autocompact_pct")
    assert not requires_restart("mcp_gateway.forward_declared_env")
    _run(_args(adopt=True), home)
    out = capsys.readouterr().out
    assert "session.autocompact_pct removed" in out
    assert "mcp_gateway.forward_declared_env removed" in out
    restart = [line for line in out.splitlines() if "Restart the gateway" in line]
    assert restart == [f"Restart the gateway for a running instance to pick up: {_RESTART_BOUND}"]
    # Its part restarts with no gateway restart, and the notice says what that interrupts.
    from kiro_crew.config.component_parts import PARTS

    assert (
        f"A running gateway restarts {PARTS['mcp_broker'].label} alone to pick up: "
        "mcp_gateway.forward_declared_env"
    ) in out
    assert f"  Interrupts: {PARTS['mcp_broker'].interrupts}" in out


def test_adopting_only_live_keys_asks_for_no_restart(home, capsys):
    _run(_args(keys=["session.autocompact_pct"], adopt=True), home)
    out = capsys.readouterr().out
    assert "session.autocompact_pct removed" in out
    assert "Restart the gateway" not in out


def test_adopting_a_boot_only_key_asks_for_a_restart(tmp_path, capsys):
    """The gateway sizes its loop-stall watchdog from this key once, at start, so a
    running one keeps the stored budget until it restarts; the hint has to say so."""
    d = tmp_path / "crew"
    d.mkdir()
    stored = {"dashboard": {"loop_stall_exit_after_secs": 25}}
    (d / "config.json").write_text(json.dumps(stored), encoding="utf-8")
    _run(_args(keys=["dashboard.loop_stall_exit_after_secs"], adopt=True), d)
    out = capsys.readouterr().out
    assert "dashboard.loop_stall_exit_after_secs removed" in out
    assert (
        "Restart the gateway for a running instance to pick up: "
        "dashboard.loop_stall_exit_after_secs"
    ) in out
    assert "loop_stall_exit_after_secs" not in _stored(d).get("dashboard", {})


def test_keeping_a_row_whose_meaning_moved_repeats_the_note(tmp_path, capsys):
    d = tmp_path / "crew"
    d.mkdir()
    (d / "config.json").write_text(json.dumps({"skills": {"lazy_load": False}}), encoding="utf-8")
    lazy = next(e for e in SD.SUPERSEDED_DEFAULTS if e.dotted_key == "skills.lazy_load")
    _run(_args(keep=True), d)
    out = capsys.readouterr().out
    assert "skills.lazy_load recorded as intentional" in out
    assert f"Note: {lazy.note}." in out


def test_keeping_one_of_the_tool_stall_pair_says_the_other_still_bounds_it(tmp_path, capsys):
    """Keeping the hard cap at 3600 while adopting the suspect window leaves the
    window at an hour, and the confirmation is the moment to say so."""
    d = tmp_path / "crew"
    d.mkdir()
    stored = {"watchdog": {"tool_stall_suspect_secs": 3600.0, "tool_stall_hard_cap_secs": 3600.0}}
    (d / "config.json").write_text(json.dumps(stored), encoding="utf-8")
    cap = next(
        e for e in SD.SUPERSEDED_DEFAULTS if e.dotted_key == "watchdog.tool_stall_hard_cap_secs"
    )
    _run(_args(keys=["watchdog.tool_stall_hard_cap_secs"], keep=True), d)
    assert f"Note: {cap.note}." in capsys.readouterr().out
    _run(_args(), d)
    assert cap.note in capsys.readouterr().out


def test_keeping_a_row_without_a_note_prints_no_note(home, capsys):
    _run(_args(keep=True), home)
    assert "Note:" not in capsys.readouterr().out


def test_adopting_an_acked_key_drops_its_ack(home):
    """The ack recorded a value that is not the stored one, so keeping it would
    silence a genuinely deliberate choice made later."""
    _run(_args(keys=["session.autocompact_pct"], keep=True), home)
    _run(_args(keys=["session.autocompact_pct"], adopt=True), home)
    with patch("kiro_crew.config.loader.config_dir", return_value=home):
        assert "session.autocompact_pct" not in SD.acked_superseded()


def test_a_bare_adopt_leaves_an_acknowledged_value_alone(home, capsys):
    """The operator already answered for that key; sweeping it up would undo it."""
    _run(_args(keys=["session.autocompact_pct"], keep=True), home)
    _run(_args(adopt=True), home)
    saved = _stored(home)
    assert saved["session"]["autocompact_pct"] == 90.0
    assert "forward_declared_env" not in saved["mcp_gateway"]


def test_naming_an_acknowledged_key_still_adopts_it(home):
    """An explicit key is the operator saying so again."""
    _run(_args(keys=["session.autocompact_pct"], keep=True), home)
    _run(_args(keys=["session.autocompact_pct"], adopt=True), home)
    assert "autocompact_pct" not in _stored(home)["session"]


def test_a_bare_adopt_with_everything_acknowledged_changes_nothing(home, capsys):
    _run(_args(keep=True), home)
    _run(_args(adopt=True), home)
    assert _stored(home) == DRIFTED
    assert "Nothing left to act on" in capsys.readouterr().out


def test_adopt_says_the_overlay_still_wins_when_it_carries_the_key(home, capsys):
    """Removing a base key an overlay also carries changes no effective value, so the
    report must not claim the current default now applies."""
    (home / "config.local.json").write_text(
        json.dumps({"session": {"autocompact_pct": 80.0}}), encoding="utf-8"
    )
    _run(_args(keys=["session.autocompact_pct"], adopt=True), home)
    out = capsys.readouterr().out
    assert "config.local.json still overrides it" in out
    assert "the current default now applies" not in out


def test_an_overlay_shadowed_restart_bound_key_asks_for_no_restart(home, capsys):
    """The overlay still decides that key, so the running value does not move and a
    restart would change nothing."""
    from kiro_crew.config.schema import requires_restart

    _store_a_restart_bound_drift(home)
    assert requires_restart(_RESTART_BOUND)
    (home / "config.local.json").write_text(
        json.dumps({"dashboard": {"loop_stall_exit_after_secs": 25}}), encoding="utf-8"
    )
    _run(_args(keys=[_RESTART_BOUND], adopt=True), home)
    out = capsys.readouterr().out
    assert f"{_RESTART_BOUND} removed from config.json" in out
    assert "Restart the gateway" not in out


def test_an_unknown_key_is_refused_rather_than_silently_ignored(home, capsys):
    with pytest.raises(SystemExit) as e:
        _run(_args(keys=["session.timeout_secs"], adopt=True), home)
    assert e.value.code == 1
    assert "Not holding a superseded default" in capsys.readouterr().err
    assert _stored(home) == DRIFTED


def test_a_clean_install_says_so(tmp_path, capsys):
    d = tmp_path / "crew"
    d.mkdir()
    (d / "config.json").write_text(json.dumps({"session": {"autocompact_pct": 70.0}}), "utf-8")
    _run(_args(), d)
    assert "No stored value holds a superseded default" in capsys.readouterr().out


def test_listing_shows_what_auto_adoption_already_removed(tmp_path, capsys):
    """An adopted key holds no stored value, so it is listed from the ledger instead.

    The load path announced the removal once, at WARNING, in a gateway log; this
    command is where an operator asks the question again later. Listed even when
    nothing is currently drifted -- that is the common state right after an upgrade.
    """
    d = tmp_path / "crew"
    d.mkdir()
    (d / "config.json").write_text(json.dumps({"agent": {}}), "utf-8")
    with patch("kiro_crew.config.loader.config_dir", return_value=d):
        SD.record_adoptions({"agent.subagent_timeout_secs": 1800})

    _run(_args(), d)
    out = capsys.readouterr().out
    assert "agent.subagent_timeout_secs" in out
    assert "1800" in out
    assert "kirocrew config set agent.subagent_timeout_secs 1800" in out
    assert "No stored value holds a superseded default" in out
    # Listing changes nothing, in either file.
    assert _stored(d) == {"agent": {}}
    with patch("kiro_crew.config.loader.config_dir", return_value=d):
        assert SD.adopted_superseded() == {"agent.subagent_timeout_secs": 1800}


def test_listing_renders_the_ledger_even_without_a_config_file(tmp_path, capsys):
    d = tmp_path / "crew"
    d.mkdir()
    with patch("kiro_crew.config.loader.config_dir", return_value=d):
        SD.record_adoptions({"agent.subagent_timeout_secs": 1800})

    _run(_args(), d)
    out = capsys.readouterr().out
    assert "agent.subagent_timeout_secs" in out and "1800" in out
    assert "No config.json yet" in out


def test_listing_renders_the_ledger_before_a_corrupt_config_is_refused(tmp_path, capsys):
    """The ledger is printed before config.json is opened, so a corrupt file cannot
    hide what an earlier load removed from it."""
    d = tmp_path / "crew"
    d.mkdir()
    (d / "config.json").write_text("{ not json", encoding="utf-8")
    with patch("kiro_crew.config.loader.config_dir", return_value=d):
        SD.record_adoptions({"agent.subagent_timeout_secs": 1800})

    with pytest.raises(SystemExit):
        _run(_args(), d)
    captured = capsys.readouterr()
    assert "kirocrew config set agent.subagent_timeout_secs 1800" in captured.out
    assert "Could not read" in captured.err


def test_an_adopted_key_is_not_an_adopt_or_keep_target(tmp_path, capsys):
    """Nothing is stored for it, so naming it is refused like any other non-drift."""
    d = tmp_path / "crew"
    d.mkdir()
    (d / "config.json").write_text(json.dumps({"agent": {}}), "utf-8")
    with patch("kiro_crew.config.loader.config_dir", return_value=d):
        SD.record_adoptions({"agent.subagent_timeout_secs": 1800})

    with pytest.raises(SystemExit):
        _run(_args(keys=["agent.subagent_timeout_secs"], keep=True), d)
    assert "Not holding a superseded default" in capsys.readouterr().err


def test_a_missing_config_needs_no_action(tmp_path, capsys):
    d = tmp_path / "crew"
    d.mkdir()
    _run(_args(adopt=True), d)
    assert "current defaults already apply" in capsys.readouterr().out


def test_a_corrupt_config_is_refused_not_overwritten(tmp_path, capsys):
    d = tmp_path / "crew"
    d.mkdir()
    (d / "config.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        _run(_args(adopt=True), d)
    assert e.value.code == 1
    assert "Could not read" in capsys.readouterr().err
    assert (d / "config.json").read_text(encoding="utf-8") == "{not json"


def test_invalid_utf8_in_config_gives_an_error_not_a_traceback(tmp_path, capsys):
    """UnicodeDecodeError is a ValueError but not a JSONDecodeError, so a tuple naming
    only the latter lets it escape as a traceback."""
    d = tmp_path / "crew"
    d.mkdir()
    (d / "config.json").write_bytes(b'{"session": {"autocompact_pct": 90.0}, "x": "\xff\xfe"}')
    with pytest.raises(SystemExit) as e:
        _run(_args(), d)
    assert e.value.code == 1
    assert "Could not read" in capsys.readouterr().err


def test_invalid_utf8_in_the_overlay_does_not_break_adopt(home, capsys):
    """An unreadable overlay is treated as carrying nothing, never as a crash."""
    (home / "config.local.json").write_bytes(b'{"session": "\xff\xfe"}')
    _run(_args(keys=["session.autocompact_pct"], adopt=True), home)
    assert "autocompact_pct" not in _stored(home)["session"]


# A coerced value: inert bytes that cost a warning on every load.


@pytest.fixture
def retired(tmp_path: Path) -> Path:
    d = tmp_path / "crew"
    d.mkdir()
    (d / "config.json").write_text(json.dumps({"stt": {"provider": "whisper"}}), "utf-8")
    return d


def test_a_retired_provider_is_listed_as_coerced(retired, capsys):
    _run(_args(), retired)
    out = capsys.readouterr().out
    assert "stt.provider" in out
    assert "'whisper'" in out
    assert "cannot take effect" in out


def test_adopt_drops_a_retired_provider(retired, capsys):
    _run(_args(adopt=True), retired)
    saved = json.loads((retired / "config.json").read_text(encoding="utf-8"))
    assert "provider" not in saved["stt"]
    assert "stt.provider removed" in capsys.readouterr().out


def test_a_coerced_value_cannot_be_kept(retired, capsys):
    """Affirming it would promise a setting the loader replaces regardless."""
    _run(_args(keep=True), retired)
    out = capsys.readouterr().out
    assert "cannot be kept" in out
    saved = json.loads((retired / "config.json").read_text(encoding="utf-8"))
    assert saved["stt"]["provider"] == "whisper"
    with patch("kiro_crew.config.loader.config_dir", return_value=retired):
        assert SD.acked_superseded() == {}


def test_a_named_coerced_key_that_cannot_be_kept_is_refused_on_stderr(retired, capsys):
    """Naming the key asks for it by name, so its refusal is an error line, not output."""
    _run(_args(keys=["stt.provider"], keep=True), retired)
    out, err = capsys.readouterr()
    assert "stt.provider ('whisper') cannot be kept" in err
    assert "cannot be kept" not in out
    saved = json.loads((retired / "config.json").read_text(encoding="utf-8"))
    assert saved["stt"]["provider"] == "whisper"
    with patch("kiro_crew.config.loader.config_dir", return_value=retired):
        assert SD.acked_superseded() == {}


def test_a_selectable_provider_is_not_coerced(tmp_path):
    assert SD.coerced_value_drift({"stt": {"provider": "local"}}) == []
    assert SD.coerced_value_drift({"stt": {}}) == []


def test_an_appended_coerced_entry_is_detected_without_editing_the_detector(monkeypatch):
    """The predicate rides on the entry, so appending a retirement is sufficient.

    A detector switching on dotted_key would leave this entry silently unreported --
    no test red, and an operator stuck with a warning nothing can clear.
    """
    appended = SD.CoercedValue(
        dotted_key="agent.provider",
        resolves_to=lambda _v: "acp",
        default="acp",
        reason="names a withdrawn provider",
        is_coerced=lambda v: v == "gone",
    )
    monkeypatch.setattr(SD, "COERCED_VALUES", SD.COERCED_VALUES + (appended,))
    found = SD.coerced_value_drift({"agent": {"provider": "gone"}})
    assert [e.dotted_key for e, _ in found] == ["agent.provider"]


def test_an_unwritable_data_home_gives_an_error_not_a_traceback(home, capsys):
    """A read-only or full data home must not surface as an uncaught OSError."""
    from kiro_crew.config import superseded_defaults as sd

    with patch.object(sd, "_update_acked", side_effect=OSError("read-only file system")):
        with pytest.raises(SystemExit) as e:
            _run(_args(keep=True), home)
    assert e.value.code == 1
    assert "Could not record acknowledgments" in capsys.readouterr().err


def test_an_unwritable_config_on_adopt_gives_an_error_not_a_traceback(home, capsys):
    from kiro_crew import cli_config

    with patch.object(cli_config, "update_config_locked", side_effect=OSError("disk full")):
        with pytest.raises(SystemExit) as e:
            _run(_args(adopt=True), home)
    assert e.value.code == 1
    assert "Could not write" in capsys.readouterr().err
