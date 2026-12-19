"""Main's own tests for ``test_mcp_stub_migration.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

import json
import unittest.mock
from pathlib import Path

import pytest

from kiro_crew.config.loader import KiroCrewConfig, _resolve_stub_servers


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


def _load_from_dict(data: object, tmp_path: Path) -> KiroCrewConfig:
    """Write *data* into the test's own tmp_path and load via KiroCrewConfig.load().

    The file stays under ``tmp_path`` rather than the shared system temp dir, so
    concurrent workers cannot see each other's config.
    """
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps(data), encoding="utf-8")
    with unittest.mock.patch(
        "kiro_crew.config.loader.config_path",
        return_value=cfg,
    ):
        return KiroCrewConfig.load()


class TestResolver:
    """The pure decision, isolated from config loading."""

    def test_the_deprecated_key_is_read_only_when_the_new_one_is_absent(self) -> None:
        """An existing install keeps its behaviour: a pooled server already ran
        behind a stub, since pooling was only reachable through one."""
        assert _resolve_stub_servers({"enabled": True, "poolable_servers": ["beta-mcp"]}) == [
            "beta-mcp"
        ]

    def test_an_explicit_new_key_ignores_enabled_entirely(self) -> None:
        """Once the operator writes ``stub_servers`` there is nothing to migrate,
        so the sharing switch has no say in what is stubbed -- the two layers are
        independent by design."""
        assert _resolve_stub_servers({"enabled": False, "stub_servers": ["alpha-mcp"]}) == [
            "alpha-mcp"
        ]
        assert _resolve_stub_servers({"enabled": True, "stub_servers": ["alpha-mcp"]}) == [
            "alpha-mcp"
        ]


class TestThroughTheLoader:
    """The resolver wired into ``KiroCrewConfig.load``, which is what ships."""

    def test_a_legacy_config_arrives_as_stub_servers(self, tmp_path) -> None:
        cfg = _load_from_dict(
            {"mcp_gateway": {"enabled": True, "poolable_servers": ["legacy-mcp"]}},
            tmp_path,
        )
        assert cfg.mcp_gateway.stub_servers == ["legacy-mcp"]

    def test_a_cleared_list_survives_the_load(self, tmp_path) -> None:
        cfg = _load_from_dict(
            {
                "mcp_gateway": {
                    "enabled": True,
                    "stub_servers": [],
                    "poolable_servers": ["legacy-mcp"],
                }
            },
            tmp_path,
        )
        assert cfg.mcp_gateway.stub_servers == []

    def test_the_shipped_default_is_empty(self, tmp_path) -> None:
        """No mcp_gateway section at all — the state of a fresh install."""
        cfg = _load_from_dict({}, tmp_path)
        assert cfg.mcp_gateway.stub_servers == []
