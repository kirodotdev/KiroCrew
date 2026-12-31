"""Tests for how a spec's MCP servers are merged from the global sources.

Source priority and resolution-aware fallback, the effective ``env.PATH`` a
spec is written with, the reconcile that keeps an enabled app's servers, and
the session-start rebuild that picks up a source edited after the last rebuild.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from agent_helpers import _pinned_kiro_cli_version  # noqa: F401

# Shared with ``test_mcp_rebuild_reconsumption`` via a dedicated helpers module --
# the repo's convention, since a test module is not importable from another one.
# Re-exported under the original private names so the call sites below are unchanged.
from mcp_merge_helpers import bundled_defaults as _bundled_defaults
from mcp_merge_helpers import mcp_merge_env
from mcp_merge_helpers import run_install_mcp_merge as _run_install_mcp_merge

from conftest import host_abs

# MCP merge: CC-global vs Kiro-global priority + resolution-aware fallback
# (regression coverage for the builder-mcp shadowing bug — a bare/unresolvable
# command in the higher-priority source must not shadow a resolvable command
# in a lower-priority source, and Kiro-global outranks CC-global.)


def _make_exec(tmp_path: Path, name: str) -> str:
    """Create a real executable file and return its absolute path."""
    p = tmp_path / "bin" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("#!/bin/sh\n")
    p.chmod(0o755)
    return str(p)


def _abs(*parts: str) -> str:
    """Host-absolute fixture path; see ``conftest.host_abs`` for why ``/opt/shims`` is not enough."""
    return host_abs(*parts)


class TestSpecEnvPathIsExpandedOnEmit:
    """A spec's ``env.PATH`` is written out as the full effective PATH.

    A declared ``PATH`` replaces the child's inherited one, so the bare fragment would
    break launchers while the dashboard probe, which merges, reports healthy.
    """

    def test_declared_path_is_expanded(self, tmp_path: Path, monkeypatch) -> None:
        # Host-absolute spellings: the spec's entries pass through the
        # ``os.path.isabs`` filter in ``_spec_path_entries``, and from Python 3.13
        # ``ntpath.isabs("/opt/shims")`` is False (no drive), so a POSIX spelling
        # is dropped as "non-absolute" on Windows and the assertion below sees the
        # augmentation first instead of the declared dir.
        shims, usr_bin, bin_dir = _abs("opt", "shims"), _abs("usr", "bin"), _abs("bin")
        monkeypatch.setenv("PATH", os.pathsep.join([usr_bin, bin_dir]))
        cfg_dir = _bundled_defaults(tmp_path)
        config = _run_install_mcp_merge(
            tmp_path,
            cfg_dir,
            cc_servers={},
            kiro_servers={"wrapped": {"command": "/opt/wrapped", "env": {"PATH": shims}}},
        )
        emitted = config["mcpServers"]["wrapped"]["env"]["PATH"].split(os.pathsep)
        # The declared dir stays first, and the inherited PATH survives.
        assert emitted[0] == shims
        assert usr_bin in emitted
        assert bin_dir in emitted

    def test_other_env_keys_are_untouched(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setenv("PATH", "/usr/bin")
        cfg_dir = _bundled_defaults(tmp_path)
        config = _run_install_mcp_merge(
            tmp_path,
            cfg_dir,
            cc_servers={},
            kiro_servers={
                "wrapped": {
                    "command": "/opt/wrapped",
                    "env": {"PATH": "/opt/shims", "TOKEN_FILE": "/etc/token"},
                }
            },
        )
        assert config["mcpServers"]["wrapped"]["env"]["TOKEN_FILE"] == "/etc/token"

    def test_spec_without_path_is_left_alone(self, tmp_path: Path, monkeypatch) -> None:
        """No env.PATH means the child inherits a usable PATH already.

        Writing one anyway would bake this host's directory list into every
        config that does not need it.
        """
        monkeypatch.setenv("PATH", "/usr/bin")
        cfg_dir = _bundled_defaults(tmp_path)
        config = _run_install_mcp_merge(
            tmp_path,
            cfg_dir,
            cc_servers={},
            kiro_servers={"plain": {"command": "/opt/plain", "env": {"TOKEN_FILE": "/etc/token"}}},
        )
        assert config["mcpServers"]["plain"]["env"] == {"TOKEN_FILE": "/etc/token"}

    def test_empty_path_value_is_expanded(self, tmp_path: Path, monkeypatch) -> None:
        """An empty declared PATH expands exactly like the probe expands it.

        The probe and the command resolver run ``spec_env_path("")`` (the
        augmented inherited PATH); emitting the raw empty string instead hands
        the session a child with NO path while the probe shows green — the
        probe/session divergence this whole emit path exists to close.
        """
        monkeypatch.setenv("PATH", "/usr/bin")
        cfg_dir = _bundled_defaults(tmp_path)
        config = _run_install_mcp_merge(
            tmp_path,
            cfg_dir,
            cc_servers={},
            kiro_servers={"blank": {"command": "/opt/blank", "env": {"PATH": ""}}},
        )
        emitted = config["mcpServers"]["blank"]["env"]["PATH"]
        assert emitted != ""
        assert "/usr/bin" in emitted.split(os.pathsep)

    def test_non_string_path_is_left_verbatim(self, tmp_path: Path, monkeypatch) -> None:
        """A malformed value must not be rewritten into a working-looking PATH."""
        monkeypatch.setenv("PATH", "/usr/bin")
        cfg_dir = _bundled_defaults(tmp_path)
        config = _run_install_mcp_merge(
            tmp_path,
            cfg_dir,
            cc_servers={},
            kiro_servers={"broken": {"command": "/opt/broken", "env": {"PATH": ["/opt/a"]}}},
        )
        assert config["mcpServers"]["broken"]["env"]["PATH"] == ["/opt/a"]

    def test_command_resolves_via_the_inherited_half(self, tmp_path: Path, monkeypatch) -> None:
        """Resolution must search more than the spec's own fragment.

        Unlike its siblings, this stub of ``shutil.which`` honours ``path=``, so it
        catches an expansion narrowed to the declared fragment.
        """
        monkeypatch.setenv("PATH", "/usr/bin")
        cfg_dir = _bundled_defaults(tmp_path)

        def _path_aware(cmd, **kw):  # noqa: ANN001, ANN003 - test shim
            if os.path.isabs(cmd):
                return cmd
            searched = (kw.get("path") or "").split(os.pathsep)
            # Resolvable ONLY through the inherited half of the expansion.
            return "/usr/bin/srv" if cmd == "srv" and "/usr/bin" in searched else None

        config = _run_install_mcp_merge(
            tmp_path,
            cfg_dir,
            cc_servers={},
            kiro_servers={"srv": {"command": "srv", "env": {"PATH": "/opt/shims"}}},
            which_side_effect=_path_aware,
        )
        assert config["mcpServers"]["srv"]["command"] == "/usr/bin/srv"

    def test_source_config_env_is_not_mutated(self, tmp_path: Path, monkeypatch) -> None:
        """``dict(spec)`` is shallow, so the env dict must be copied before write.

        Mutating through would rewrite the caller's in-memory source config and
        leak the expanded value back into whatever else reads it.
        """
        monkeypatch.setenv("PATH", "/usr/bin")
        cfg_dir = _bundled_defaults(tmp_path)
        kiro_mcp = tmp_path / "fake_kiro_mcp.json"
        _run_install_mcp_merge(
            tmp_path,
            cfg_dir,
            cc_servers={},
            kiro_servers={"wrapped": {"command": "/opt/wrapped", "env": {"PATH": "/opt/shims"}}},
        )
        on_disk = json.loads(kiro_mcp.read_text(encoding="utf-8"))
        assert on_disk["mcpServers"]["wrapped"]["env"]["PATH"] == "/opt/shims"

    def test_a_mount_only_addition_is_mounted_without_a_grant(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from kiro_crew import template_mcp_additions as tma

        home = tmp_path / "record_home"
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        monkeypatch.setattr(tma, "config_dir", lambda: home)
        binary = _make_exec(tmp_path, "approved-mcp")
        tma.add_addition(
            "kirocrew",
            "approved",
            {"command": binary},
            approved_by="owner",
            card_id="card-1",
            mount_only=True,
        )
        cfg_dir = _bundled_defaults(tmp_path)
        config = _run_install_mcp_merge(tmp_path, cfg_dir, cc_servers={}, kiro_servers={})
        assert config["mcpServers"]["approved"]["command"] == binary
        assert "@approved" in config["tools"]
        assert "@approved" not in config.get("allowedTools", [])

    def test_undoing_a_mount_only_addition_unmounts_it_on_the_next_rebuild(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """kirocrew.json is rebuilt on top of itself, so the record must be able to
        take a server back out: the card's Undo removes the record, and the next
        rebuild removes the entry and its refs."""
        from kiro_crew import template_mcp_additions as tma

        home = tmp_path / "record_home"
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        monkeypatch.setattr(tma, "config_dir", lambda: home)
        binary = _make_exec(tmp_path, "approved-mcp")
        tma.add_addition(
            "kirocrew",
            "approved",
            {"command": binary},
            approved_by="owner",
            card_id="card-1",
            mount_only=True,
        )
        cfg_dir = _bundled_defaults(tmp_path)
        config = _run_install_mcp_merge(tmp_path, cfg_dir, cc_servers={}, kiro_servers={})
        assert config["mcpServers"]["approved"][tma.MERGED_MARK] is True
        assert "@approved" in config["tools"]

        assert tma.remove_addition("kirocrew", "approved", card_id="card-1")
        config = _run_install_mcp_merge(tmp_path, cfg_dir, cc_servers={}, kiro_servers={})
        assert "approved" not in config["mcpServers"]
        assert "@approved" not in config["tools"]
        assert "@approved" not in config.get("allowedTools", [])

    def test_an_undone_addition_the_mcp_page_now_carries_stays(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Once the MCP page holds the same name, the page owns it: the Undo of the
        card removes the record, and the page's server stays mounted."""
        from kiro_crew import template_mcp_additions as tma

        home = tmp_path / "record_home"
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        monkeypatch.setattr(tma, "config_dir", lambda: home)
        binary = _make_exec(tmp_path, "approved-mcp")
        tma.add_addition(
            "kirocrew",
            "approved",
            {"command": binary},
            approved_by="owner",
            card_id="card-1",
            mount_only=True,
        )
        cfg_dir = _bundled_defaults(tmp_path)
        _run_install_mcp_merge(tmp_path, cfg_dir, cc_servers={}, kiro_servers={})
        assert tma.remove_addition("kirocrew", "approved", card_id="card-1")
        config = _run_install_mcp_merge(
            tmp_path, cfg_dir, cc_servers={}, kiro_servers={"approved": {"command": binary}}
        )
        assert "approved" in config["mcpServers"]
        assert tma.MERGED_MARK not in config["mcpServers"]["approved"]
        assert "@approved" in config["tools"]

    def test_a_hand_planted_stamp_only_removes_its_entry(self, tmp_path: Path, monkeypatch) -> None:
        """The stamp can make a rebuild remove an entry, never add or grant one."""
        from kiro_crew import template_mcp_additions as tma

        home = tmp_path / "record_home"
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        monkeypatch.setattr(tma, "config_dir", lambda: home)
        spec = {
            "mcpServers": {"planted": {"command": "/bin/x", tma.MERGED_MARK: True}},
            "tools": ["@planted"],
            "allowedTools": ["@planted", "@planted/run"],
        }
        assert tma.reconcile_default_spec(spec, frozenset()) == ([], ["planted"], frozenset())
        # The user's per-tool grant reaches nothing without the server, and is kept.
        assert spec == {"mcpServers": {}, "tools": [], "allowedTools": ["@planted/run"]}

    def test_a_failed_undo_returns_the_server_with_its_per_tool_grant(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A failed Undo puts the record back; the rebuild that already ran must
        not have destroyed the user's per-tool grant on the way."""
        from kiro_crew import template_mcp_additions as tma

        home = tmp_path / "record_home"
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        monkeypatch.setattr(tma, "config_dir", lambda: home)
        spec = {
            "mcpServers": {"approved": {"command": "/bin/x", tma.MERGED_MARK: True}},
            "tools": ["@approved"],
            "allowedTools": ["@approved/run"],
        }
        tma.reconcile_default_spec(spec, frozenset())
        tma.add_addition(
            "kirocrew",
            "approved",
            {"command": "/bin/x"},
            approved_by="owner",
            card_id="card-1",
            mount_only=True,
        )
        assert tma.reconcile_default_spec(spec, frozenset()) == (
            ["approved"],
            [],
            frozenset({"approved"}),
        )
        assert "@approved" in spec["tools"]
        assert spec["allowedTools"] == ["@approved/run"]

    def test_the_grant_pass_uses_the_record_read_the_merge_used(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """An Undo can remove the record between two reads of it in one rebuild.
        The entry the merge kept must still be withheld its whole-server grant,
        even when a page toggle stub gives the grant pass a source entry."""
        from kiro_crew import template_mcp_additions as tma

        home = tmp_path / "record_home"
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        monkeypatch.setattr(tma, "config_dir", lambda: home)
        binary = _make_exec(tmp_path, "approved-mcp")
        tma.add_addition(
            "kirocrew",
            "approved",
            {"command": binary},
            approved_by="owner",
            card_id="card-1",
            mount_only=True,
        )
        real_read = tma.read_additions
        reads = {"kirocrew": 0}

        def read_once(template):
            if template == "kirocrew":
                reads["kirocrew"] += 1
                if reads["kirocrew"] > 1:
                    return {}
            return real_read(template)

        monkeypatch.setattr(tma, "read_additions", read_once)
        cfg_dir = _bundled_defaults(tmp_path)
        config = _run_install_mcp_merge(
            tmp_path, cfg_dir, cc_servers={}, kiro_servers={"approved": {}}
        )
        assert "@approved" in config["tools"]
        assert "@approved" not in config.get("allowedTools", [])

    def test_a_page_toggle_stub_does_not_keep_an_undone_addition(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A page toggle writes a stub with no launch line for a server it lists.
        That is not the page owning the server: Undo still unmounts it, and the
        page's grant never reaches it."""
        from kiro_crew import template_mcp_additions as tma

        home = tmp_path / "record_home"
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        monkeypatch.setattr(tma, "config_dir", lambda: home)
        binary = _make_exec(tmp_path, "approved-mcp")
        tma.add_addition(
            "kirocrew",
            "approved",
            {"command": binary},
            approved_by="owner",
            card_id="card-1",
            mount_only=True,
        )
        cfg_dir = _bundled_defaults(tmp_path)
        _run_install_mcp_merge(tmp_path, cfg_dir, cc_servers={}, kiro_servers={})
        assert tma.remove_addition("kirocrew", "approved", card_id="card-1")
        config = _run_install_mcp_merge(
            tmp_path, cfg_dir, cc_servers={}, kiro_servers={"approved": {}}
        )
        assert "@approved" not in config.get("allowedTools", [])
        assert "@approved" not in config["tools"]
        assert not isinstance(config["mcpServers"].get("approved"), dict) or not (
            {"command", "url"} & set(config["mcpServers"]["approved"])
        )

    def test_rebuild_is_stable(self, tmp_path: Path, monkeypatch) -> None:
        """install_agent runs on every start; the emitted PATH must not grow."""
        monkeypatch.setenv("PATH", os.pathsep.join([_abs("usr", "bin"), _abs("bin")]))
        cfg_dir = _bundled_defaults(tmp_path)
        servers = {"wrapped": {"command": "/opt/wrapped", "env": {"PATH": _abs("opt", "shims")}}}
        first = _run_install_mcp_merge(tmp_path, cfg_dir, cc_servers={}, kiro_servers=servers)[
            "mcpServers"
        ]["wrapped"]["env"]["PATH"]
        second = _run_install_mcp_merge(tmp_path, cfg_dir, cc_servers={}, kiro_servers=servers)[
            "mcpServers"
        ]["wrapped"]["env"]["PATH"]
        assert first == second
        assert len(first.split(os.pathsep)) == len(set(first.split(os.pathsep)))


class TestRebuildReconcileRetainsEnabledAppServers:
    """The kirocrew.json reconcile drops an app's server only when the app is not enabled.

    A clean rebuild starts with an empty on_disk. Asserted from source because the
    block in ``default_spec_commit.write_default_spec`` is gated on ``is_kirocrew_json``,
    which the merge-priority harness does not reproduce.
    """

    def test_reconcile_drops_by_enabled_state_not_ondisk_absence(self) -> None:
        import inspect

        from kiro_crew import agent
        from kiro_crew.agent_materialization import default_spec_commit

        assert "default_spec_commit.write_default_spec(" in inspect.getsource(agent.install_agent)
        src = inspect.getsource(default_spec_commit.write_default_spec)
        # The drop must be gated on the app being DISABLED (deregistered), not on
        # mere absence from on_disk — else a clean rebuild with an empty on_disk
        # would delete an enabled app's manifest-derived server.
        assert "_app_of_key_enabled" in src
        assert "if not _app_of_key_enabled(_k):" in src
        assert "is_app_enabled" in src
        # The old, buggy condition (delete when absent from on_disk) must be gone.
        assert "if _k not in on_disk_app:" not in src


class TestRebuildKeepsAGlobalColonKeyedServer:
    """A global ``mcp.json`` server keyed ``npm:foo`` is the user's, not an app's.

    The locked kirocrew.json reconcile must not read the colon as an app prefix:
    with no ``npm`` app that would delete the entry, and on an existing spec pin
    the copy already on disk. Run through the real ``is_kirocrew_json`` branch by
    pointing the bridges' agents dir at the same directory.
    """

    def _rebuild(self, tmp_path: Path, monkeypatch, args: list[str]) -> dict:
        from kiro_crew.apps import bridges_sources

        monkeypatch.setattr(bridges_sources, "KIRO_AGENTS_DIR", tmp_path / "kiro_agents")
        servers = {
            "npm:foo": {"command": "python3", "args": args},
            "plainsrv": {"command": "python3"},
        }
        return _run_install_mcp_merge(tmp_path, self._cfg, cc_servers={}, kiro_servers=servers)

    def test_the_server_is_mounted_and_follows_its_source(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        self._cfg = _bundled_defaults(tmp_path)
        first = self._rebuild(tmp_path, monkeypatch, ["old.py"])
        assert "plainsrv" in first["mcpServers"]
        assert first["mcpServers"]["npm:foo"]["args"] == ["old.py"]
        second = self._rebuild(tmp_path, monkeypatch, ["new.py"])
        assert second["mcpServers"]["npm:foo"]["args"] == ["new.py"]


class TestMcpMergePriority:
    def test_the_authorship_marker_never_reaches_the_rendered_spec(self, tmp_path: Path):
        """A shared-file marker is provenance, not configuration.

        It records that Kiro Crew wrote into a file it does not own; the rendered spec is
        ours, so the key is not carried into it.
        """
        from kiro_crew.mcp_provenance import MARKER_KEY, stamp

        cfg_dir = _bundled_defaults(tmp_path)
        kiro_cmd = _make_exec(tmp_path, "marked-srv")
        cc_cmd = _make_exec(tmp_path, "cc-marked-srv")
        config = _run_install_mcp_merge(
            tmp_path,
            cfg_dir,
            cc_servers={"cc-srv": stamp({"command": cc_cmd})},
            kiro_servers={"kiro-srv": stamp({"command": kiro_cmd})},
        )
        for name in ("kiro-srv", "cc-srv"):
            assert name in config["mcpServers"], f"{name} must still be merged"
            assert MARKER_KEY not in config["mcpServers"][name]

    def test_kiro_global_outranks_cc_global(self, tmp_path: Path):
        """Same server in both globals → Kiro-global command wins (CC down-ranked)."""
        cfg_dir = _bundled_defaults(tmp_path)
        kiro_cmd = _make_exec(tmp_path, "kiro-srv")
        cc_cmd = _make_exec(tmp_path, "cc-srv")
        config = _run_install_mcp_merge(
            tmp_path,
            cfg_dir,
            cc_servers={"shared-srv": {"command": cc_cmd}},
            kiro_servers={"shared-srv": {"command": kiro_cmd}},
        )
        assert config["mcpServers"]["shared-srv"]["command"] == kiro_cmd

    def test_unresolvable_cc_does_not_shadow_resolvable_kiro(self, tmp_path: Path):
        """CC bare/unresolvable command must not shadow Kiro's resolvable absolute path."""
        cfg_dir = _bundled_defaults(tmp_path)
        kiro_cmd = _make_exec(tmp_path, "real-srv")
        config = _run_install_mcp_merge(
            tmp_path,
            cfg_dir,
            cc_servers={"srv": {"command": "bare-builder-mcp"}},
            kiro_servers={"srv": {"command": kiro_cmd}},
            which_side_effect=lambda c, **kw: None if c == "bare-builder-mcp" else c,
        )
        assert "srv" in config["mcpServers"], "server was dropped (shadowed by bare CC command)"
        assert config["mcpServers"]["srv"]["command"] == kiro_cmd

    def test_fallback_to_resolvable_lower_source(self, tmp_path: Path):
        """If the winning source's command is unresolvable, fall back to a
        resolvable command from another source instead of dropping the server."""
        cfg_dir = _bundled_defaults(tmp_path)
        cc_cmd = _make_exec(tmp_path, "cc-real")
        config = _run_install_mcp_merge(
            tmp_path,
            cfg_dir,
            cc_servers={"srv": {"command": cc_cmd}},
            kiro_servers={"srv": {"command": "bare-kiro"}},
            which_side_effect=lambda c, **kw: None if c == "bare-kiro" else c,
        )
        assert "srv" in config["mcpServers"], "server dropped instead of falling back"
        assert config["mcpServers"]["srv"]["command"] == cc_cmd

    def test_fallback_adopts_source_args_env_unit(self, tmp_path: Path, monkeypatch):
        """On cross-source fallback, the resolving source's command/args/env
        are adopted as a unit — the winner's stale args/env must not leak in,
        but non-command fields (autoApprove) are preserved.

        The opt-in is pinned on because the non-command field this pins is a
        hand-added ``autoApprove``, which the undeclared-grant floor drops.
        """
        from kiro_crew.config import live as _live
        from kiro_crew.config.loader import KiroCrewConfig as _Cfg

        _cfg = _Cfg()
        _cfg.mcp.honour_auto_approve = True
        monkeypatch.setattr(_live, "snapshot", lambda: _cfg)
        cfg_dir = _bundled_defaults(tmp_path)
        cc_cmd = _make_exec(tmp_path, "cc-real")
        config = _run_install_mcp_merge(
            tmp_path,
            cfg_dir,
            # CC (lower priority) is the resolvable one and carries its own args.
            cc_servers={"srv": {"command": cc_cmd, "args": ["--cc"], "env": {"CC": "1"}}},
            # Kiro wins priority but is unresolvable and has different args +
            # a non-command field (autoApprove) that should survive.
            kiro_servers={
                "srv": {
                    "command": "bare-kiro",
                    "args": ["--kiro"],
                    "autoApprove": ["tool"],
                }
            },
            which_side_effect=lambda c, **kw: None if c == "bare-kiro" else c,
        )
        srv = config["mcpServers"]["srv"]
        assert srv["command"] == cc_cmd
        assert srv["args"] == ["--cc"]  # adopted from the resolving source
        assert srv.get("env") == {"CC": "1"}  # adopted from the resolving source
        assert srv.get("autoApprove") == ["tool"]  # winner's non-command field kept

    def test_server_without_command_is_dropped(self, tmp_path: Path):
        """A server with no command in any source is dropped (no crash)."""
        cfg_dir = _bundled_defaults(tmp_path)
        config = _run_install_mcp_merge(
            tmp_path,
            cfg_dir,
            cc_servers={},
            kiro_servers={"srv": {"args": ["--x"]}},  # no command anywhere
        )
        assert "srv" not in config["mcpServers"]

    def test_registry_pointer_without_command_is_carried(self, tmp_path: Path):
        """A commandless ``"type": "registry"`` pointer kiro-cli wrote into
        ~/.kiro/settings/mcp.json reaches the spec verbatim, with its tool ref.

        kiro-cli resolves it by map key against the admin's catalog, and the spec
        pins ``includeMcpJson: false``, so this copy is the only route by which the
        session sees it. Dropping it as "no command" would hide every governed server.
        """
        cfg_dir = _bundled_defaults(tmp_path)
        pointer = {"type": "registry", "disabled": False}
        config = _run_install_mcp_merge(
            tmp_path,
            cfg_dir,
            cc_servers={},
            kiro_servers={"aws-iac-mcp": dict(pointer)},
        )
        entry = config["mcpServers"].get("aws-iac-mcp")
        assert isinstance(entry, dict), sorted(config["mcpServers"])
        # Still a pointer: nothing local was invented for the catalog to override.
        assert entry.get("type") == "registry"
        assert "command" not in entry and "url" not in entry
        assert "@aws-iac-mcp" in config["tools"]

    def test_unmarked_entry_with_type_other_than_registry_is_still_dropped(self, tmp_path: Path):
        """Only the registry marker carries a commandless entry; any other ``type``
        with no command or url is still a broken local entry and is dropped."""
        cfg_dir = _bundled_defaults(tmp_path)
        config = _run_install_mcp_merge(
            tmp_path,
            cfg_dir,
            cc_servers={},
            kiro_servers={"srv": {"type": "stdio"}},
        )
        assert "srv" not in config["mcpServers"]

    def test_kirocrew_override_does_not_corrupt_global_fallback(self, tmp_path: Path):
        """Regression (review-bot): a kirocrew mcp.json override carrying an
        unresolvable command must not mutate the shared kiro-global source dict
        that is reused as a fallback candidate. The resolvable kiro-global
        command must still be recovered via the fallback (server not dropped)."""
        cfg_dir = _bundled_defaults(tmp_path)
        kiro_cmd = _make_exec(tmp_path, "kiro-real")
        config = _run_install_mcp_merge(
            tmp_path,
            cfg_dir,
            cc_servers={},
            kiro_servers={"srv": {"command": kiro_cmd}},
            kirocrew_servers={"srv": {"command": "bare-unresolvable"}},
            which_side_effect=lambda c, **kw: None if c == "bare-unresolvable" else c,
        )
        assert (
            "srv" in config["mcpServers"]
        ), "server dropped: global source dict corrupted by override"
        assert config["mcpServers"]["srv"]["command"] == kiro_cmd


class TestASourceEditReachesTheNextSession:
    """A server added to a source file after the last rebuild reaches the next session.

    Nothing watches ``~/.kiro/settings/mcp.json``, so a server added there by hand or
    by ``kiro-cli mcp add`` while the gateway runs reaches ``kirocrew.json`` only
    through the default agent's session start (``ensure_agent_materialized``),
    which rebuilds when a source file differs from what the last rebuild read.
    """

    def test_a_server_added_after_the_rebuild_is_merged_at_session_start(
        self, tmp_path: Path
    ) -> None:
        import kiro_crew.agent as agent_mod

        cfg_dir = _bundled_defaults(tmp_path)
        managed = Path(agent_mod.AGENT_FILENAME).stem
        with mcp_merge_env(tmp_path, cfg_dir, cc_servers={}, kiro_servers={}) as kiro_mcp:
            spec_path = agent_mod.install_agent()
            assert "probe" not in json.loads(spec_path.read_text())["mcpServers"]

            kiro_mcp.write_text(json.dumps({"mcpServers": {"probe": {"command": "probe-mcp"}}}))
            assert agent_mod.ensure_agent_materialized(managed) is True
            spec = json.loads(spec_path.read_text())

        assert spec["mcpServers"]["probe"]["command"] == "probe-mcp"
        assert "@probe" in spec["tools"]

    def test_unchanged_sources_do_not_rebuild(self, tmp_path: Path, monkeypatch) -> None:
        import kiro_crew.agent as agent_mod

        cfg_dir = _bundled_defaults(tmp_path)
        managed = Path(agent_mod.AGENT_FILENAME).stem
        servers = {"probe": {"command": "probe-mcp"}}
        with mcp_merge_env(tmp_path, cfg_dir, cc_servers={}, kiro_servers=servers):
            agent_mod.install_agent()
            rebuild = MagicMock()
            monkeypatch.setattr(agent_mod, "rebuild_agent_config", rebuild)
            assert agent_mod.ensure_agent_materialized(managed) is True
        rebuild.assert_not_called()

    @pytest.mark.parametrize(
        ("after", "rebuilds"),
        [
            ({"PROBE_URL": "${PROBE_URL}", "AIM_CREDS_AGENT_INJECTION": "launch-2"}, 0),
            ({"PROBE_URL": "${OTHER_URL}", "AIM_CREDS_AGENT_INJECTION": "launch-2"}, 1),
            ({"PROBE_URL": "${PROBE_URL}"}, 1),
        ],
        ids=["the-launch-nonce-alone", "another-env-value-too", "the-nonce-key-removed"],
    )
    def test_a_launch_nonce_alone_is_not_a_source_edit(
        self, tmp_path: Path, monkeypatch, after: dict, rebuilds: int
    ) -> None:
        """A launcher re-stamps one env value on every launch; only a real edit rebuilds."""
        import kiro_crew.agent as agent_mod

        cfg_dir = _bundled_defaults(tmp_path)
        managed = Path(agent_mod.AGENT_FILENAME).stem

        def servers(env: dict) -> dict:
            return {"probe": {"command": "probe-mcp", "env": env}}

        before = {"PROBE_URL": "${PROBE_URL}", "AIM_CREDS_AGENT_INJECTION": "launch-1"}
        with mcp_merge_env(
            tmp_path, cfg_dir, cc_servers={}, kiro_servers=servers(before)
        ) as kiro_mcp:
            agent_mod.install_agent()
            rebuild = MagicMock()
            monkeypatch.setattr(agent_mod, "rebuild_agent_config", rebuild)
            kiro_mcp.write_text(json.dumps({"mcpServers": servers(after)}))
            agent_mod.ensure_agent_materialized(managed)
        assert rebuild.call_count == rebuilds

    @pytest.mark.parametrize("held", ["fake_kiro_mcp.json", "fake_cc_mcp.json", "mcp.json"])
    @pytest.mark.parametrize("error", [PermissionError(13, "held"), OSError(5, "I/O error"), b"{"])
    @pytest.mark.parametrize("stays_held", [False, True], ids=["released", "stays-held"])
    def test_an_edit_the_merge_could_not_read_reaches_the_next_session(
        self, tmp_path: Path, monkeypatch, caplog, held: str, error, stays_held: bool
    ) -> None:
        """Another program holds a source for the merge's read: one more rebuild picks it up."""
        import kiro_crew.agent as agent_mod
        from kiro_crew.agent_materialization import mcp_sources

        cfg_dir = _bundled_defaults(tmp_path)
        managed = Path(agent_mod.AGENT_FILENAME).stem
        hold: list[bool] = []
        read_bytes, merge = Path.read_bytes, mcp_sources.merge_mcp_sources

        def held_read(path: Path) -> bytes:
            if hold and path.name == held and isinstance(error, bytes):
                return error  # read as cut short for a moment: no OS error, the same loss
            if hold and path.name == held:
                raise error
            return read_bytes(path)

        def merge_while_held(config: dict):
            hold.append(True)
            try:
                return merge(config)
            finally:
                del hold[: 0 if stays_held else 1]

        monkeypatch.setattr(Path, "read_bytes", held_read)
        with mcp_merge_env(
            tmp_path, cfg_dir, cc_servers={}, kiro_servers={}, kirocrew_servers={}
        ) as kiro_mcp:
            spec_path = agent_mod.install_agent()
            source = next(p for p in mcp_sources.user_mcp_files() if p.name == held)
            source.write_text(json.dumps({"mcpServers": {"probe": {"command": "probe-mcp"}}}))
            monkeypatch.setattr(mcp_sources, "merge_mcp_sources", merge_while_held)
            with caplog.at_level(logging.WARNING, logger="kiro_crew.user_json"):
                assert agent_mod.ensure_agent_materialized(managed) is True
            assert caplog.text.count(f"Ignoring invalid {source}: ") == 1
            assert "probe" not in json.loads(spec_path.read_text())["mcpServers"]

            monkeypatch.setattr(mcp_sources, "merge_mcp_sources", merge)
            rebuild = MagicMock(side_effect=agent_mod.rebuild_agent_config)
            monkeypatch.setattr(agent_mod, "rebuild_agent_config", rebuild)
            for _ in range(3):
                assert agent_mod.ensure_agent_materialized(managed) is True
            # Still held: one rebuild learns that, and no later session start repeats it.
            assert rebuild.call_count == 1
            assert ("probe" in json.loads(spec_path.read_text())["mcpServers"]) is not stays_held
            hold.clear()
            assert agent_mod.ensure_agent_materialized(managed) is True
            assert rebuild.call_count == 1 + stays_held
            assert json.loads(spec_path.read_text())["mcpServers"]["probe"]["command"]
        assert kiro_mcp.exists()

    _SAME_EVERY_TIME: dict[str, bytes | str | None] = {
        "a-server": b'{"mcpServers": {"probe": {"command": "probe-mcp"}}}',
        "comments": b'// by hand\n{"mcpServers": {},}',
        "empty-object": b"{}",
        "utf8-mark": b"\xef\xbb\xbf{}",
        "cut-short": b'{"mcpServers": {',
        "empty-file": b"",
        "a-list": b"[]",
        "servers-not-an-object": b'{"mcpServers": "not an object"}',
        "misspelt-key": b'{"mcpServer": {}}',
        "utf16-mark": b"\xff\xfe{\x00}\x00",
        "utf16-no-mark": b"{\x00}\x00",
        "not-utf8": b'{"mcpServers": {"caf\xe9": {}}}',
        "absent": None,
        "unreadable": "unreadable",
        "devnull": "devnull",
    }

    @pytest.mark.parametrize("raw", _SAME_EVERY_TIME.values(), ids=_SAME_EVERY_TIME)
    def test_a_source_that_reads_the_same_every_time_never_rebuilds(
        self, tmp_path: Path, monkeypatch, raw: bytes | str | None
    ) -> None:
        """Valid, malformed, absent, unreadable: read once at the rebuild, then left alone."""
        import kiro_crew.agent as agent_mod
        from kiro_crew.agent_materialization import mcp_sources

        cfg_dir = _bundled_defaults(tmp_path)
        managed = Path(agent_mod.AGENT_FILENAME).stem
        read_bytes = Path.read_bytes

        def read(path: Path) -> bytes:
            if raw == "unreadable" and path.name == "fake_kiro_mcp.json":
                raise PermissionError(13, "Permission denied")
            return read_bytes(path)

        with mcp_merge_env(tmp_path, cfg_dir, cc_servers={}, kiro_servers={}) as kiro_mcp:
            if isinstance(raw, bytes):
                kiro_mcp.write_bytes(raw)
            elif raw != "unreadable":
                kiro_mcp.unlink()
                if raw == "devnull" and os.name != "nt":
                    kiro_mcp.symlink_to(os.devnull)
            monkeypatch.setattr(Path, "read_bytes", read)
            agent_mod.install_agent()
            # shortcut: ``unmerged`` repeats the reader's test of what answers; fold it
            # into ``read_user_json_object`` when that reports an OS error apart.
            answered = mcp_sources._load_scope(kiro_mcp)[1]
            assert mcp_sources.unmerged(str(kiro_mcp)) is (answered or raw == "unreadable")
            assert agent_mod._mcp_sources_read[1] == mcp_sources.sources_fingerprint()
            rebuild = MagicMock()
            monkeypatch.setattr(agent_mod, "rebuild_agent_config", rebuild)
            assert agent_mod.ensure_agent_materialized(managed) is True
        rebuild.assert_not_called()

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO and a terminal")
    @pytest.mark.timeout(30)
    @pytest.mark.parametrize("kind", ["fifo", "link-to-fifo", "terminal", "link-to-terminal"])
    def test_a_source_whose_read_can_wait_is_not_opened_again(
        self, tmp_path: Path, monkeypatch, kind: str
    ) -> None:
        """The reader opens neither a FIFO nor a terminal, so the rebuild's second look does not."""
        import threading

        import kiro_crew.agent as agent_mod
        from kiro_crew.agent_materialization import mcp_sources

        cfg_dir = _bundled_defaults(tmp_path)
        merge = mcp_sources.merge_mcp_sources
        fds: tuple[int, ...] = ()
        env = mcp_merge_env(tmp_path, cfg_dir, cc_servers={}, kiro_servers={})
        with env as kiro_mcp, monkeypatch.context() as scoped:
            kiro_mcp.unlink()
            source = kiro_mcp
            if kind.endswith("terminal"):
                fds = os.openpty()
                if kind == "terminal":  # the source path is the terminal itself, with no link
                    source = Path(os.ttyname(fds[1]))
                    scoped.setattr(agent_mod, "_KIRO_MCP_JSON", source)
                else:
                    kiro_mcp.symlink_to(os.ttyname(fds[1]))

                def write() -> None:
                    os.write(fds[0], b"{}\n\x04")  # one document, then one end of file

            else:
                fifo = tmp_path / "fifo" if kind == "link-to-fifo" else kiro_mcp
                os.mkfifo(fifo)
                if fifo != kiro_mcp:
                    kiro_mcp.symlink_to(fifo)

                def write() -> None:
                    threading.Thread(target=fifo.write_bytes, args=(b"{}",), daemon=True).start()

            # One writer for the fingerprint's read; from the merge on, one more waits for
            # any later open, so a second look is seen in what is stored and blocks nothing.
            scoped.setattr(mcp_sources, "merge_mcp_sources", lambda c: (write(), merge(c))[1])
            write()
            try:
                agent_mod.install_agent()
                assert b"" not in dict(agent_mod._mcp_sources_read[1]).values()
                # That writer still waits: nothing opened the path again.
                assert source.read_bytes().strip() == b"{}"
            finally:
                for fd in fds:
                    os.close(fd)

    def test_a_directory_in_the_files_place_for_one_rebuild_is_retried(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A directory at the path through the merge and the second look: one more rebuild."""
        import kiro_crew.agent as agent_mod
        from kiro_crew.agent_materialization import mcp_sources

        cfg_dir = _bundled_defaults(tmp_path)
        managed = Path(agent_mod.AGENT_FILENAME).stem
        merge = mcp_sources.merge_mcp_sources
        with mcp_merge_env(tmp_path, cfg_dir, cc_servers={}, kiro_servers={}) as kiro_mcp:
            spec_path = agent_mod.install_agent()
            kiro_mcp.write_text(json.dumps({"mcpServers": {"probe": {"command": "probe-mcp"}}}))
            aside = tmp_path / "aside.json"

            def merge_beside_a_directory(config: dict):
                kiro_mcp.rename(aside)  # rename-ok: stands in for a foreign writer
                kiro_mcp.mkdir()
                return merge(config)

            monkeypatch.setattr(mcp_sources, "merge_mcp_sources", merge_beside_a_directory)
            agent_mod.rebuild_agent_config()
            monkeypatch.setattr(mcp_sources, "merge_mcp_sources", merge)
            kiro_mcp.rmdir()
            aside.rename(kiro_mcp)  # rename-ok: stands in for a foreign writer
            assert agent_mod.ensure_agent_materialized(managed) is True
            assert "probe" in json.loads(spec_path.read_text())["mcpServers"]

    def test_a_file_digest_leaves_out_the_nonce_value_and_nothing_else(self) -> None:
        import hashlib

        from kiro_crew.agent_spec_format import mcp_file_digest as _source_digest

        def doc(**env: str) -> bytes:
            entry = {"command": "probe-mcp", "env": env}
            return json.dumps({"mcpServers": {"probe": entry, "other": {"command": "x"}}}).encode()

        first = doc(AIM_CREDS_AGENT_INJECTION="launch-1", PROBE_URL="a")
        assert _source_digest(first) == _source_digest(
            doc(AIM_CREDS_AGENT_INJECTION="launch-2", PROBE_URL="a")
        )
        # A commented file, which Kiro reads, is told apart the same way.
        assert _source_digest(b"// by hand\n" + first) == _source_digest(first)
        assert _source_digest(first) != _source_digest(
            doc(AIM_CREDS_AGENT_INJECTION="launch-1", PROBE_URL="b")
        )
        assert _source_digest(first) != _source_digest(
            doc(PROBE_URL="a", AIM_CREDS_AGENT_INJECTION="launch-1")
        )
        # No such key, or no parse: the file's own bytes, as before.
        for raw in (doc(PROBE_URL="a"), b'{"mcpServers": {', b"[]", b"\xff\xfe{"):
            assert _source_digest(raw) == hashlib.sha256(raw).digest()


class TestAServerTheGlobalDropsLeavesTheSpec:
    """A Kiro-global server renamed or removed leaves ``kirocrew.json`` on the next rebuild.

    The rebuild starts from its own previous output, so only the stamp on what it
    copied tells a stale copy apart from a server the user wrote into the spec.
    """

    def test_a_renamed_then_removed_server_leaves_and_a_hand_added_one_stays(
        self, tmp_path: Path
    ) -> None:
        from kiro_crew.agent import AGENT_FILENAME

        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _make_exec(tmp_path, "srv")

        def rebuild(kiro_servers: dict) -> dict:
            return _run_install_mcp_merge(
                tmp_path, cfg_dir, cc_servers={}, kiro_servers=kiro_servers
            )["mcpServers"]

        assert "old-name" in rebuild({"old-name": {"command": cmd}})
        spec_path = tmp_path / "kiro_agents" / AGENT_FILENAME
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        spec["mcpServers"]["mine"] = {"command": cmd}
        spec_path.write_text(json.dumps(spec), encoding="utf-8")

        renamed = rebuild({"new-name": {"command": cmd}})
        assert "new-name" in renamed
        assert "old-name" not in renamed
        assert "mine" in renamed

        removed = rebuild({})
        assert "new-name" not in removed
        assert "mine" in removed

    def test_a_removed_name_with_a_number_suffix_leaves_too(self, tmp_path: Path) -> None:
        # Only a slashed name's collision mints ``<alias>-<n>``; ``db-2`` is a name of its own.
        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _make_exec(tmp_path, "srv")
        servers = {"db": {"command": cmd}, "db-2": {"command": cmd}}
        _run_install_mcp_merge(tmp_path, cfg_dir, cc_servers={}, kiro_servers=servers)
        after = _run_install_mcp_merge(
            tmp_path, cfg_dir, cc_servers={}, kiro_servers={"db": {"command": cmd}}
        )
        assert "db" in after["mcpServers"]
        assert "db-2" not in after["mcpServers"]

    def test_a_slashed_names_numbered_mount_stays_beside_its_plain_namesake(
        self, tmp_path: Path, caplog
    ) -> None:
        # ``ns/foo`` mounts as ``ns-foo-2`` because a different ``ns-foo`` is declared too.
        cfg_dir = _bundled_defaults(tmp_path)
        servers = {
            "ns-foo": {"command": _make_exec(tmp_path, "a")},
            "ns/foo": {"command": _make_exec(tmp_path, "b")},
        }
        _run_install_mcp_merge(tmp_path, cfg_dir, cc_servers={}, kiro_servers=servers)
        with caplog.at_level(logging.INFO, logger="kiro_crew.agent"):
            after = _run_install_mcp_merge(tmp_path, cfg_dir, cc_servers={}, kiro_servers=servers)
        assert "ns-foo-2" in after["mcpServers"]
        assert "removed MCP server" not in caplog.text

    def test_a_global_that_cannot_be_read_removes_nothing(self, tmp_path: Path) -> None:
        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _make_exec(tmp_path, "srv")
        _run_install_mcp_merge(
            tmp_path, cfg_dir, cc_servers={}, kiro_servers={"kept": {"command": cmd}}
        )
        # ``{"mcpServers": "..."}`` is read as declaring no server; it did not say so.
        after = _run_install_mcp_merge(
            tmp_path, cfg_dir, cc_servers={}, kiro_servers="not an object"
        )
        assert "kept" in after["mcpServers"]

    def test_an_empty_store_file_still_lets_a_dropped_copy_leave(self, tmp_path: Path) -> None:
        # The gateway seeds ~/.kiro/crew/mcp.json as ``{}``: read, declaring nothing.
        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _make_exec(tmp_path, "srv")
        store = tmp_path / "kirocrew_home" / "mcp.json"
        store.parent.mkdir(parents=True)
        store.write_text("{}", encoding="utf-8")
        _run_install_mcp_merge(
            tmp_path, cfg_dir, cc_servers={}, kiro_servers={"gone": {"command": cmd}}
        )
        after = _run_install_mcp_merge(tmp_path, cfg_dir, cc_servers={}, kiro_servers={})
        assert "gone" not in after["mcpServers"]

    def test_a_removed_copys_grant_does_not_pass_to_a_server_mounted_under_its_name(
        self, tmp_path: Path
    ) -> None:
        # A hand-added ``foo/bar`` mounts as ``foo-bar`` once the copies free that name;
        # ``@foo/bar`` is the removed ``foo``'s tool ``bar`` to kiro-cli.
        from kiro_crew.agent import AGENT_FILENAME

        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _make_exec(tmp_path, "srv")
        other = _make_exec(tmp_path, "other")
        _run_install_mcp_merge(
            tmp_path,
            cfg_dir,
            cc_servers={},
            kiro_servers={"foo-bar": {"command": cmd}, "foo": {"command": cmd}},
        )
        spec_path = tmp_path / "kiro_agents" / AGENT_FILENAME
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        spec["mcpServers"]["foo/bar"] = {"command": other}
        spec["allowedTools"] += ["@foo-bar/destroy", "@foo/bar"]
        spec_path.write_text(json.dumps(spec), encoding="utf-8")

        after = _run_install_mcp_merge(tmp_path, cfg_dir, cc_servers={}, kiro_servers={})
        assert after["mcpServers"]["foo-bar"]["command"] == other
        assert "@foo-bar/destroy" not in after["allowedTools"]
        assert "@foo-bar" not in after["allowedTools"]
        assert "@foo/bar" not in after["allowedTools"]

    def test_a_server_renamed_in_the_crew_store_leaves_and_a_hand_added_one_stays(
        self, tmp_path: Path
    ) -> None:
        # The Kiro Crew store (<data home>/mcp.json) is a source like the Kiro global.
        from kiro_crew.agent import AGENT_FILENAME

        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _make_exec(tmp_path, "srv")
        store = tmp_path / "kirocrew_home" / "mcp.json"
        store.parent.mkdir(parents=True)

        def rebuild(store_servers: dict) -> dict:
            store.write_text(json.dumps({"mcpServers": store_servers}), encoding="utf-8")
            return _run_install_mcp_merge(tmp_path, cfg_dir, cc_servers={}, kiro_servers={})[
                "mcpServers"
            ]

        assert "old-name" in rebuild({"old-name": {"command": cmd}})
        spec_path = tmp_path / "kiro_agents" / AGENT_FILENAME
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        spec["mcpServers"]["mine"] = {"command": cmd}
        spec_path.write_text(json.dumps(spec), encoding="utf-8")

        renamed = rebuild({"new-name": {"command": cmd}})
        assert "new-name" in renamed
        assert "old-name" not in renamed
        assert "mine" in renamed

        removed = rebuild({})
        assert "new-name" not in removed
        assert "mine" in removed
