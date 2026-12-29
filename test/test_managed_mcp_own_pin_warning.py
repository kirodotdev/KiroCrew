"""A managed entry's own data-home pin reads back without a reserved-key WARNING.

Under a ``KIROCREW_HOME`` override every managed server entry carries the pin
``_managed_mcp_env`` writes. The next rebuild, the gateway rewriter, the ACP element
and the probe all read that entry back. Dropping that value is not a config declaring
the reserved namespace, so it is not reported. Every other reserved key, and a home
value that is not Crew's, is dropped AND reported.
"""

from __future__ import annotations

import json
import logging

import pytest
from agent_home_isolation_helpers import _isolate_default_home_fixture  # noqa: F401
from agent_home_isolation_helpers import _pin_default_home_and_breadcrumb  # noqa: F401
from agent_home_isolation_helpers import _durable_checkout, _pretend_target_is_shared

from kiro_crew import agent as agent_mod
from kiro_crew.agent_materialization.managed_mcp import _enforce_managed_mcp_ownership
from kiro_crew.env import sanitize_spec_env
from kiro_crew.platform import policy_distribution as pd

_RESERVED_DROP = "the KIROCREW_ namespace is reserved"
PIN = {"KIROCREW_HOME": "/crew/home"}


def _reserved_drops(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if _RESERVED_DROP in r.getMessage()]


@pytest.fixture
def pins(monkeypatch, tmp_path, request) -> dict[str, str]:
    """The managed env of an override gateway, on a governed host when asked."""
    governed = getattr(request, "param", False)
    monkeypatch.setattr(agent_mod, "_valid_override_home", lambda: tmp_path)
    monkeypatch.setattr(pd, "central_ceiling_installed", lambda: governed)
    monkeypatch.setattr(pd, "effective_max_cache_age", lambda: 600)
    return agent_mod._managed_mcp_env()


def test_rebuild_reads_its_own_home_pin_back_without_a_warning(monkeypatch, tmp_path, caplog):
    own_home = tmp_path / "relocated-home"
    own_home.mkdir()
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.delenv("KIROCREW_POD", raising=False)
    monkeypatch.setenv("KIROCREW_HOME", str(own_home))
    _durable_checkout(monkeypatch, agent_mod)
    shared = tmp_path / "agents"
    _pretend_target_is_shared(monkeypatch, agent_mod, shared)
    written = agent_mod.rebuild_agent_config()
    pin = agent_mod._managed_mcp_env()["KIROCREW_HOME"]
    first = json.loads(written.read_text(encoding="utf-8"))["mcpServers"]
    pinned = [n for n, e in first.items() if e.get("env", {}).get("KIROCREW_HOME") == pin]
    # PRECONDITION: the first write pinned the home, so the rebuild below reads it back.
    assert pinned, "the first rebuild wrote no KIROCREW_HOME pin to read back"

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        agent_mod.rebuild_agent_config()

    assert _reserved_drops(caplog) == []
    second = json.loads(written.read_text(encoding="utf-8"))["mcpServers"]
    assert all(second[n]["env"]["KIROCREW_HOME"] == pin for n in pinned)


def test_only_the_exact_pinned_pair_is_quiet_and_the_result_is_unchanged(caplog):
    declared = {
        "KIROCREW_HOME": "/crew/home",
        "KIROCREW_APPROVAL_MODE": "auto",
        "kirocrew_home": "/crew/home",
        "MY_FLAG": "1",
    }
    with caplog.at_level(logging.WARNING, logger="kiro_crew.env"):
        quiet = sanitize_spec_env(declared.items(), pinned=PIN)
    drops = _reserved_drops(caplog)

    assert quiet == sanitize_spec_env(declared.items()) == {"MY_FLAG": "1"}
    assert len(drops) == 2
    assert any("'KIROCREW_APPROVAL_MODE'" in m for m in drops)
    assert any("'kirocrew_home'" in m for m in drops), "another spelling is not the pin"


def test_a_home_value_that_is_not_the_pin_is_still_reported(caplog):
    with caplog.at_level(logging.WARNING, logger="kiro_crew.env"):
        out = sanitize_spec_env({"KIROCREW_HOME": "/elsewhere"}.items(), pinned=PIN)

    assert out == {}
    assert len(_reserved_drops(caplog)) == 1


def test_a_pinned_ordinary_key_passes_through_as_before():
    assert sanitize_spec_env({"MY_FLAG": "1"}.items(), pinned={"MY_FLAG": "1"}) == {"MY_FLAG": "1"}


@pytest.mark.parametrize(
    "pins", [False, True], ids=["override", "override-governed"], indirect=True
)
def test_the_ownership_pass_keeps_its_own_pins_quietly(pins, caplog):
    entry = {"command": "x", "args": [], "env": {**pins, "MY_FLAG": "1"}}
    with caplog.at_level(logging.WARNING):
        _enforce_managed_mcp_ownership(entry, {}, False, auto_approve="own")

    assert entry["env"] == {"MY_FLAG": "1", **pins}
    assert _reserved_drops(caplog) == []


def test_the_ownership_pass_replaces_and_reports_a_foreign_home_and_other_reserved_keys(
    pins, caplog
):
    entry = {
        "command": "x",
        "args": [],
        "env": {"KIROCREW_HOME": "/elsewhere", "KIROCREW_CLI": "1"},
    }
    with caplog.at_level(logging.WARNING):
        _enforce_managed_mcp_ownership(entry, {}, False, auto_approve="own")
    drops = _reserved_drops(caplog)

    assert entry["env"] == pins
    assert len(drops) == 2
    assert any("'KIROCREW_HOME'" in m for m in drops)
    assert any("'KIROCREW_CLI'" in m for m in drops)


def test_with_no_override_a_left_over_home_pin_is_dropped_and_reported(monkeypatch, caplog):
    monkeypatch.setattr(agent_mod, "_valid_override_home", lambda: None)
    monkeypatch.setattr(pd, "central_ceiling_installed", lambda: False)
    entry = {"command": "x", "args": [], "env": {"KIROCREW_HOME": "/old-override"}}
    with caplog.at_level(logging.WARNING):
        _enforce_managed_mcp_ownership(entry, {}, False, auto_approve="own")

    assert "env" not in entry
    assert len(_reserved_drops(caplog)) == 1


def test_the_acp_element_keeps_its_own_pin_quietly(pins, caplog):
    from kiro_crew.acp import session_mcp

    with caplog.at_level(logging.WARNING):
        env = session_mcp._managed_element_env({**pins, "KIROCREW_SESSION_KEY": "forged"})
    drops = _reserved_drops(caplog)

    assert env == pins
    assert len(drops) == 1 and "'KIROCREW_SESSION_KEY'" in drops[0]


def test_the_rewriter_does_not_report_the_managed_declarations_own_env(monkeypatch, caplog):
    from kiro_crew.mcp_gateway import rewriter

    managed = {"command": "/opt/crew/bin/kirocrew", "args": ["mcp-core"], "env": dict(PIN)}
    monkeypatch.setattr(agent_mod, "managed_mcp_spec_entry", lambda name, **_kw: dict(managed))
    declared = {**managed, "env": {**PIN, "KIROCREW_APPROVAL_MODE": "auto", "MY_FLAG": "1"}}
    with caplog.at_level(logging.WARNING):
        out = rewriter._repair_control_plane_entry("kirocrew-core", declared, "agent-a")
    drops = _reserved_drops(caplog)

    assert out["env"] == {"MY_FLAG": "1"}
    assert len(drops) == 1 and "'KIROCREW_APPROVAL_MODE'" in drops[0]
