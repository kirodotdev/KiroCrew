"""The default model ``config.local.json`` sets reaches the installed agent spec.

``config.local.json`` deep-merges over ``config.json``. ``resolve_effective_model`` and
the live applier read the merged document, while the spec refresh copies ``agent.model``
into ``kirocrew.json`` so kiro-cli's ``--agent`` startup load matches it. The refresh
must read the same merged document, or an overlay choice never reaches the spec and a
base pin the overlay replaced is written into it.
"""

from __future__ import annotations

import json
import os

from kiro_crew import agent_state
from kiro_crew.agent import _claim_propagated_model, _refresh_dynamic_fields
from kiro_crew.config import config_dir
from kiro_crew.config.loader import KiroCrewConfig, resolve_effective_model

_AGENT = "kirocrew"
_BASE = "base-model-placeholder"
_OVERLAY = "overlay-model-placeholder"


def _write(name: str, data: dict) -> None:
    path = config_dir() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    os.chmod(path, 0o600)


def _refreshed(spec_model: str) -> dict:
    config: dict = {"name": _AGENT, "model": spec_model, "tools": []}
    _refresh_dynamic_fields(config)
    return config


def test_an_overlay_auto_over_a_pinned_default_reaches_new_sessions() -> None:
    from kiro_crew.agent import kiro_agents_dir_path, rebuild_agent_config

    _write("config.json", {"agent": {"model": _BASE}})
    # The first rebuild installs the shipped template; the second propagates the pin.
    rebuild_agent_config()
    rebuild_agent_config()
    assert resolve_effective_model(KiroCrewConfig.load()) == _BASE

    _write("config.local.json", {"agent": {"model": "auto"}})
    rebuild_agent_config()

    cfg = KiroCrewConfig.load()
    assert cfg.agent.model == "auto"
    assert resolve_effective_model(cfg) != _BASE
    spec = json.loads((kiro_agents_dir_path() / "kirocrew.json").read_text(encoding="utf-8"))
    assert spec["model"] != _BASE


def test_an_overlay_default_model_reaches_the_spec_when_the_base_sets_none() -> None:
    agent_state.set_model_managed(_AGENT, False)
    _write("config.json", {})
    _write("config.local.json", {"agent": {"model": _OVERLAY}})
    assert KiroCrewConfig.load().agent.model == _OVERLAY
    assert _refreshed("auto")["model"] == _OVERLAY


def test_an_overlay_default_model_replaces_the_base_pin_in_the_spec() -> None:
    agent_state.set_model_managed(_AGENT, False)
    _write("config.json", {"agent": {"model": _BASE}})
    _write("config.local.json", {"agent": {"model": _OVERLAY}})
    assert resolve_effective_model(KiroCrewConfig.load()) == _OVERLAY
    assert _refreshed(_BASE)["model"] == _OVERLAY


def test_a_rebuild_writes_the_overlay_default_model_into_the_installed_spec() -> None:
    from kiro_crew.agent import kiro_agents_dir_path, rebuild_agent_config

    _write("config.json", {"agent": {"model": _BASE}})
    _write("config.local.json", {"agent": {"model": _OVERLAY}})
    rebuild_agent_config()
    rebuild_agent_config()
    spec = json.loads((kiro_agents_dir_path() / "kirocrew.json").read_text(encoding="utf-8"))
    assert spec["model"] == _OVERLAY


def test_a_spec_carrying_the_overlay_model_is_claimed_as_propagated() -> None:
    _write("config.json", {})
    _write("config.local.json", {"agent": {"model": _OVERLAY}})
    _claim_propagated_model({"name": _AGENT, "model": _OVERLAY}, _AGENT)
    assert agent_state.get_model_managed(_AGENT) is True


def test_without_an_overlay_the_base_model_still_reaches_the_spec() -> None:
    agent_state.set_model_managed(_AGENT, False)
    _write("config.json", {"agent": {"model": _BASE}})
    assert _refreshed("auto")["model"] == _BASE
