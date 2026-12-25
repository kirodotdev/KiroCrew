"""The config-derived inventory gauges publish nothing for a config file that could not be read.

The loader does not raise on an unparseable or unreadable base or overlay file: it
keeps going with defaults. A toggle or provider label read from those defaults states
what the product ships with, not what this install chose, so each reader returns
``None`` and counts a probe failure, as ``read_members`` does.
"""

import json

import pytest

from kiro_crew.metrics import inventory_gauges as ig


@pytest.fixture(autouse=True)
def _fresh_inventory_state():
    ig.reset_for_testing()
    yield
    ig.reset_for_testing()


def _write(path, text):
    from kiro_crew.config.loader import _invalidate_config_cache

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    _invalidate_config_cache()


def _break(which):
    from kiro_crew.config.loader import config_local_path, config_path

    path = config_path() if which == "base" else config_local_path()
    _write(path, '{"stt": {"enabled": tr')


@pytest.mark.parametrize("which", ["base", "overlay"])
def test_config_toggles_is_a_gap_and_a_counted_fault_on_an_unreadable_config(which):
    _break(which)
    assert ig.read_config_toggles() is None
    assert ig.read_probe_failures() == {ig.PROBE_CONFIG_TOGGLES: 1}


@pytest.mark.parametrize("which", ["base", "overlay"])
def test_voice_providers_is_a_gap_and_a_counted_fault_on_an_unreadable_config(which):
    _break(which)
    assert ig.read_voice_providers() is None
    assert ig.read_probe_failures() == {ig.PROBE_VOICE_PROVIDER: 1}


def test_a_readable_config_still_reports_its_own_choices():
    from kiro_crew.config.loader import config_path

    _write(
        config_path(),
        json.dumps({"stt": {"enabled": True, "provider": "transcribe"}}),
    )
    toggles = ig.read_config_toggles()
    assert toggles is not None and toggles["stt"] == 1
    voice = ig.read_voice_providers()
    assert voice is not None and voice["stt"] == "transcribe"
    assert ig.read_probe_failures() == {}
