"""An ``args`` or ``env`` removed from a ``~/.kiro/crew/mcp.json`` server leaves the agent spec.

A server only the store declares (a custom add) is edited in the MCP tab's editor
(``PUT /api/mcp/custom/{name}``). Removing its last argument or its last env
variable stores the entry without that key (``_clean_spec`` drops an empty
optional). The non-clean rebuild then starts from the spec it wrote last time and
merges the store entry onto it with ``update()``, which only adds keys, so the old
``args``/``env`` stayed and every new chat started the server with them. The MCP
tab, which reads the store, showed the edited server.

The store entries are built by the editor's own ``_build_update_spec``; the REAL
rebuild runs twice on one on-disk config, as in ``test_mcp_rebuild_source_reconcile``.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from mcp_merge_helpers import bundled_defaults as _bundled_defaults
from mcp_merge_helpers import mcp_merge_env as _mcp_merge_env
from mcp_merge_helpers import run_install_mcp_merge as _run_install_mcp_merge

from kiro_crew.agent import install_agent
from kiro_crew.dashboard.handlers import mcp_custom

SERVER = "custom-srv"


def _exe(tmp_path: Path, name: str) -> str:
    """A real resolvable absolute command, so resolution is not the thing failing."""
    path = tmp_path / "bin" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def _store_rebuild(tmp_path: Path, cfg_dir: Path, entry: dict, *, kiro: dict | None = None) -> dict:
    """One rebuild with *entry* as the store's only server; the emitted entry."""
    servers = _run_install_mcp_merge(
        tmp_path,
        cfg_dir,
        cc_servers={},
        kiro_servers=kiro or {},
        kirocrew_servers={SERVER: entry},
    )["mcpServers"]
    return servers[SERVER]


def _edited(existing: dict, submitted: dict) -> dict:
    """What the editor's PUT stores for *submitted* over *existing*."""
    spec, refusal = mcp_custom._build_update_spec(submitted, existing)
    assert refusal is None, refusal
    assert spec is not None
    return spec


@pytest.fixture(autouse=True)
def _stable_path(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setenv("PATH", "/usr/bin")


class TestAKeyTheStoreDroppedLeavesTheSpec:
    def test_removing_the_last_env_variable_removes_it_from_the_agent(self, tmp_path: Path) -> None:
        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _exe(tmp_path, "srv")
        added = mcp_custom._clean_spec({"command": cmd, "env": {"READ_ONLY": "0"}})

        first = _store_rebuild(tmp_path, cfg_dir, added)
        assert first["env"] == {"READ_ONLY": "0"}

        saved = _edited(added, {"command": cmd})
        assert "env" not in saved, "the editor stores an emptied env as no env"
        second = _store_rebuild(tmp_path, cfg_dir, saved)
        assert "env" not in second, (
            f"the store entry has no env any more, but the agent spec still starts "
            f"{SERVER} with {second.get('env')}"
        )

    def test_removing_the_last_argument_removes_it_from_the_agent(self, tmp_path: Path) -> None:
        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _exe(tmp_path, "srv")
        added = mcp_custom._clean_spec({"command": cmd, "args": ["--read-only"]})

        assert _store_rebuild(tmp_path, cfg_dir, added)["args"] == ["--read-only"]

        saved = _edited(added, {"command": cmd})
        second = _store_rebuild(tmp_path, cfg_dir, saved)
        assert "args" not in second, (
            f"the store entry has no args any more, but the agent spec still starts "
            f"{SERVER} with {second.get('args')}"
        )

    def test_a_switched_program_does_not_keep_the_old_programs_args(self, tmp_path: Path) -> None:
        """The editor saves another command with no args: the old args must not ride along."""
        cfg_dir = _bundled_defaults(tmp_path)
        old, new = _exe(tmp_path, "old-srv"), _exe(tmp_path, "new-srv")
        added = mcp_custom._clean_spec({"command": old, "args": ["--old-only-flag"]})

        _store_rebuild(tmp_path, cfg_dir, added)
        second = _store_rebuild(tmp_path, cfg_dir, _edited(added, {"command": new}))
        assert second["command"] == new
        assert (
            "args" not in second
        ), f"the agent spec starts {new} with the args written for {old}: {second.get('args')}"

    def test_a_kiro_global_placeholder_does_not_keep_the_dropped_args(self, tmp_path: Path) -> None:
        """A placeholder (``{"disabledTools": [...]}``) declares nothing, so it claims nothing."""
        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _exe(tmp_path, "srv")
        placeholder = {SERVER: {"disabledTools": ["write_file"]}}
        added = mcp_custom._clean_spec({"command": cmd, "args": ["--read-only"]})

        _store_rebuild(tmp_path, cfg_dir, added, kiro=placeholder)
        saved = _edited(added, {"command": cmd})
        second = _store_rebuild(tmp_path, cfg_dir, saved, kiro=placeholder)
        assert "args" not in second, (
            f"the store entry has no args any more, but the agent spec still starts "
            f"{SERVER} with {second.get('args')}"
        )

    def test_an_unchanged_entry_keeps_its_unit(self, tmp_path: Path) -> None:
        """The control: a store entry that keeps its args and env keeps them."""
        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _exe(tmp_path, "srv")
        added = mcp_custom._clean_spec({"command": cmd, "args": ["-v"], "env": {"A": "1"}})

        _store_rebuild(tmp_path, cfg_dir, added)
        again = _store_rebuild(tmp_path, cfg_dir, added)
        assert again["args"] == ["-v"]
        assert again["env"] == {"A": "1"}

    def test_a_kiro_global_unit_still_fills_a_key_the_store_leaves_out(
        self, tmp_path: Path
    ) -> None:
        """A name a scope global claimed keeps that global's value (mcp.md, step 4)."""
        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _exe(tmp_path, "srv")
        kiro = {SERVER: {"command": cmd, "args": ["--from-global"]}}

        _store_rebuild(tmp_path, cfg_dir, {"command": cmd}, kiro=kiro)
        merged = _store_rebuild(tmp_path, cfg_dir, {"command": cmd}, kiro=kiro)
        assert merged["args"] == ["--from-global"]

    def test_an_unreadable_kiro_global_keeps_the_unit_it_supplied(self, tmp_path: Path) -> None:
        """A scope global that cannot be read says nothing about what it declares."""
        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _exe(tmp_path, "srv")
        kiro = {SERVER: {"command": cmd, "args": ["--from-global"], "env": {"K": "v"}}}
        with _mcp_merge_env(
            tmp_path,
            cfg_dir,
            cc_servers={},
            kiro_servers=kiro,
            kirocrew_servers={SERVER: {"command": cmd}},
        ) as kiro_mcp:
            install_agent()
            kiro_mcp.write_text("{ not json", encoding="utf-8")
            entry = json.loads(install_agent().read_text(encoding="utf-8"))["mcpServers"][SERVER]
        assert entry.get("args") == ["--from-global"], entry
        assert entry.get("env") == {"K": "v"}, entry

    def test_a_switch_of_transport_drops_the_old_launch(self, tmp_path: Path) -> None:
        """A local server saved as a remote one keeps no command, args or env."""
        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _exe(tmp_path, "srv")
        added = mcp_custom._clean_spec({"command": cmd, "args": ["-v"], "env": {"A": "1"}})

        _store_rebuild(tmp_path, cfg_dir, added)
        saved = _edited(added, {"url": "https://mcp.example.test/mcp"})
        second = _store_rebuild(tmp_path, cfg_dir, saved)
        assert second.get("url") == "https://mcp.example.test/mcp", second
        stale = {"command", "args", "env"} & set(second)
        assert not stale, f"the remote server still carries the old program's {stale}: {second}"

    @pytest.mark.parametrize(
        "remote",
        [
            pytest.param({"url": "https://mcp.example.test/mcp"}, id="url"),
            # Only a hand edit of the store gets here: the editor refuses this
            # URL change while header credentials are stored.
            pytest.param(
                {"url": "https://mcp.example.test/mcp", "headers": {"X-Api-Key": "k"}},
                id="url-and-headers",
            ),
        ],
    )
    def test_a_switch_back_to_a_command_drops_the_url(self, tmp_path: Path, remote: dict) -> None:
        """A remote server saved as a local one keeps no url or headers."""
        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _exe(tmp_path, "srv")

        assert _store_rebuild(tmp_path, cfg_dir, remote).get("url") == remote["url"]
        saved = mcp_custom._clean_spec({"command": cmd, "args": ["mcp-server-fetch"]})
        second = _store_rebuild(tmp_path, cfg_dir, saved)
        assert second.get("command") == cmd and second.get("args") == ["mcp-server-fetch"]
        stale = {"url", "headers"} & set(second)
        assert not stale, f"the local server still carries the remote server's {stale}: {second}"

    def test_an_edition_name_keeps_the_args_the_edition_ships(self, tmp_path: Path) -> None:
        """An edition server's invocation is the edition's, as against a scope global."""
        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _exe(tmp_path, "srv")
        shipped = {SERVER: {"command": cmd, "args": ["--tool-tags", "all"]}}

        with patch("kiro_crew.agent._extra_mcp_servers", return_value=shipped):
            _store_rebuild(tmp_path, cfg_dir, {"command": cmd})
            entry = _store_rebuild(tmp_path, cfg_dir, {"command": cmd})
        assert entry.get("args") == ["--tool-tags", "all"], entry
