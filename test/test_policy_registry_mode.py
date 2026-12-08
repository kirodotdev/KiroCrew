"""The security policy's ``mcp_registry_mode``: a fleet ceiling over ``agent.mcp_registry_mode``.

``true`` at the policy's top level puts the host in MCP registry mode whatever the
machine's own ``agent.mcp_registry_mode`` says; a policy without the field changes
nothing. The machine's own value is never rewritten, so taking the field out of the
policy gives it back.
"""

from __future__ import annotations

import argparse
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew.platform.governance import (
    PlatformCompositionError,
)
from kiro_crew.platform.governance import _intersect_ceilings as intersect_ceilings
from kiro_crew.platform.governance import (
    parse_policy,
    parse_profile,
)

_FIELD = "mcp_registry_mode"


def _doc(**extra: object) -> dict:
    return {"version": 1, "boot": {}, **extra}


@pytest.fixture
def policy(monkeypatch):
    """Install the ceiling a policy document parses to."""
    from kiro_crew.platform import context

    def install(doc: dict) -> None:
        governance = parse_policy(doc)
        monkeypatch.setattr(
            context, "current_context", lambda: SimpleNamespace(governance=governance)
        )

    return install


@pytest.fixture
def local(tmp_path):
    """Write this machine's own ``agent.mcp_registry_mode`` to an isolated config.json."""
    cfg_path = tmp_path / "config.json"

    def write(value: bool) -> None:
        cfg_path.write_text(json.dumps({"agent": {"mcp_registry_mode": value}}), encoding="utf-8")

    with patch("kiro_crew.config.loader.config_path", return_value=cfg_path):
        write(False)
        yield write


# ── the policy field ────────────────────────────────────────────────────


class TestPolicyField:
    def test_absent_is_off(self):
        assert parse_policy(_doc()).mcp_registry_mode is False

    @pytest.mark.parametrize("value", [True, False])
    def test_a_json_boolean_is_taken_as_written(self, value):
        assert parse_policy(_doc(**{_FIELD: value})).mcp_registry_mode is value

    @pytest.mark.parametrize("bad", ["true", 1, 0, [], {}])
    def test_any_other_value_fails_the_load(self, bad):
        with pytest.raises(PlatformCompositionError, match=_FIELD):
            parse_policy(_doc(**{_FIELD: bad}))

    def test_a_profile_cannot_carry_it(self):
        with pytest.raises(PlatformCompositionError, match=_FIELD):
            parse_profile({"name": "p", _FIELD: True})

    def test_a_lower_tier_cannot_supply_it(self):
        off = parse_policy(_doc())
        on = parse_policy(_doc(**{_FIELD: True}))
        assert intersect_ceilings(off, on).mcp_registry_mode is False
        assert intersect_ceilings(on, off).mcp_registry_mode is True


# ── the effective mode ──────────────────────────────────────────────────


def _readers() -> dict[str, bool]:
    from kiro_crew.acp.runtime_session_load import _declared_governed
    from kiro_crew.agent_materialization.managed_mcp import _read_mcp_registry_mode

    return {"spec": _read_mcp_registry_mode(), "readiness": _declared_governed()}


class TestEffectiveMode:
    def test_the_policy_turns_it_on_over_a_local_false(self, policy, local):
        policy(_doc(**{_FIELD: True}))
        assert _readers() == {"spec": True, "readiness": True}

    @pytest.mark.parametrize("value", [True, False])
    def test_without_the_field_the_local_value_decides(self, policy, local, value):
        policy(_doc())
        local(value)
        assert _readers() == {"spec": value, "readiness": value}

    def test_an_unreadable_ceiling_is_not_a_declaration(self, monkeypatch):
        from kiro_crew.platform import context
        from kiro_crew.platform.governance import registry_mode_set_by_policy

        def broken():
            raise RuntimeError("boom")

        monkeypatch.setattr(context, "current_context", broken)
        assert registry_mode_set_by_policy() is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("field", "started"), [(True, True), (False, False)])
    async def test_the_loopback_site_starts_where_the_policy_sets_it(
        self, monkeypatch, policy, field, started
    ):
        from kiro_crew.dashboard import registry_loopback_boot, registry_loopback_site

        calls: list[str] = []

        async def fake_start() -> None:
            calls.append("start")

        monkeypatch.setattr(registry_loopback_site, "start", fake_start)
        policy(_doc(**{_FIELD: field}))
        cfg = SimpleNamespace(agent=SimpleNamespace(mcp_registry_mode=False))
        await registry_loopback_boot.start_if_declared(cfg)
        assert (calls == ["start"]) is started


# ── what it shows ───────────────────────────────────────────────────────


def _config_get(key: str | None) -> None:
    from kiro_crew import cli_config

    cli_config._run_config_cmd(argparse.Namespace(config_action="get", key=key))


class TestWhatItShows:
    def test_config_get_prints_the_policy_value_and_says_where_it_comes_from(
        self, policy, local, capsys, tmp_path
    ):
        policy(_doc(**{_FIELD: True}))
        _config_get("agent.mcp_registry_mode")
        out = capsys.readouterr()
        assert out.out.strip() == "True"
        assert "security policy" in out.err
        _config_get(None)
        whole = capsys.readouterr()
        assert json.loads(whole.out)["agent"]["mcp_registry_mode"] is True
        assert "security policy" in whole.err
        # Only what is printed changes: the machine's own value stays as written.
        stored = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
        assert stored["agent"]["mcp_registry_mode"] is False

    def test_config_get_is_unchanged_without_the_field(self, policy, local, capsys):
        policy(_doc())
        _config_get("agent.mcp_registry_mode")
        out = capsys.readouterr()
        assert out.out.strip() == "False"
        assert "security policy" not in out.err

    @pytest.mark.parametrize("field", [True, False])
    def test_the_dashboard_config_read_shows_the_effective_value(self, policy, local, field):
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.dashboard.handlers.core_config_view import _config_body

        policy(_doc(**{_FIELD: field}))
        assert _config_body(KiroCrewConfig.load())["agent"]["mcp_registry_mode"] is field

    @pytest.mark.parametrize("field", [True, False])
    def test_the_kas_notice_names_the_policy_where_it_sets_the_mode(self, policy, field):
        from kiro_crew.acp.kas_withheld_notice import _registry_mode_notice

        policy(_doc(**{_FIELD: field}))
        last = _registry_mode_notice(["test-server"], []).splitlines()[-1]
        assert ("security policy" in last) is field
        assert ("kirocrew config set agent.mcp_registry_mode false" in last) is not field
