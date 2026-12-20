"""The OpenCode install row reads the release an npm install runs.

Every OpenCode launch refuses a binary outside the tested major line, so a row that
only looked for the binary would call a 2.x install ready that the first chat
refuses. Each case lays down a real npm layout and lets the spawn's resolver find it.
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace

import pytest
from test_agent_sdk_backend_install import _stub_resolvers

from kiro_crew.agent_sdk import backend_install as probe


@pytest.fixture(autouse=True)
def _clean_cache():
    """Verdicts are cached in a module global, so one test must not seed another."""
    probe.clear_probe_cache()
    yield
    probe.clear_probe_cache()


def _npm_opencode(root, version: str, *, name: str = "opencode-ai") -> str:
    """Lay down an npm global install of OpenCode under *root*; return its bin link."""
    package = root / "lib" / "node_modules" / "opencode-ai"
    (package / "bin").mkdir(parents=True)
    (package / "package.json").write_text(json.dumps({"name": name, "version": version}))
    (package / "bin" / "opencode").write_text("#!/usr/bin/env node\n")
    bin_dir = root / "bin"
    bin_dir.mkdir()
    link = bin_dir / "opencode"
    link.symlink_to(package / "bin" / "opencode")
    return str(link)


class TestOpencodeWrongMajor:
    """UX: the row says a release the launch refuses is the wrong one, before any chat."""

    def _probe(self, monkeypatch, binary: str):
        from kiro_crew.acp import client
        from kiro_crew.acp_backends import ACP_BACKEND_OPENCODE

        _stub_resolvers(monkeypatch, self_served={ACP_BACKEND_OPENCODE: (binary, "/usr/bin")})
        monkeypatch.setattr(client, "_self_served_bin_caches", {})
        return probe.probe_backend(ACP_BACKEND_OPENCODE)

    @pytest.mark.skipif(sys.platform == "win32", reason="npm bin links are symlinks on POSIX")
    def test_a_2x_release_is_missing_the_tested_line(self, monkeypatch, tmp_path):
        state = self._probe(monkeypatch, _npm_opencode(tmp_path, "2.0.27"))
        assert state.installed == probe.MISSING
        assert state.found_version == "2.0.27"
        assert state.missing_components == ("opencode 1.x or 2.6.5 to before 2.7.0",)
        # npm 12 runs OpenCode's install script, which puts the program in place, only by name.
        assert state.install_command == "npm i -g --allow-scripts=opencode-ai opencode-ai@1"
        assert state.required_version == ""

    @pytest.mark.skipif(sys.platform == "win32", reason="npm bin links are symlinks on POSIX")
    @pytest.mark.parametrize("version", ["2.7.0", "2.6.5-beta.1"])
    def test_an_unmeasured_2x_release_is_missing_the_tested_line(
        self, monkeypatch, tmp_path, version
    ):
        state = self._probe(monkeypatch, _npm_opencode(tmp_path, version))
        assert state.installed == probe.MISSING
        assert state.found_version == version

    @pytest.mark.skipif(sys.platform == "win32", reason="npm bin links are symlinks on POSIX")
    def test_a_2x_release_at_the_floor_is_installed(self, monkeypatch, tmp_path):
        state = self._probe(monkeypatch, _npm_opencode(tmp_path, "2.6.5"))
        assert state.installed == probe.INSTALLED

    @pytest.mark.skipif(sys.platform == "win32", reason="npm bin links are symlinks on POSIX")
    def test_a_1x_release_is_installed(self, monkeypatch, tmp_path):
        state = self._probe(monkeypatch, _npm_opencode(tmp_path, "1.19.6"))
        assert state.installed == probe.INSTALLED
        assert state.found_version == ""
        assert state.required_version == ""

    @pytest.mark.skipif(sys.platform == "win32", reason="npm bin links are symlinks on POSIX")
    def test_another_packages_manifest_is_not_read(self, monkeypatch, tmp_path):
        state = self._probe(monkeypatch, _npm_opencode(tmp_path, "2.0.27", name="not-opencode"))
        assert (state.installed, state.required_version) == (
            probe.INSTALLED,
            "1.x or 2.6.5 to before 2.7.0",
        )

    def test_an_unreadable_release_names_the_one_it_must_be(self, monkeypatch, tmp_path):
        """The opencode.ai/install binary carries no manifest: the launch gate decides."""
        from kiro_crew.dashboard.handlers.acp_backend_status import _row

        standalone = tmp_path / "opencode"
        standalone.write_text("#!/bin/sh\n")
        state = self._probe(monkeypatch, str(standalone))
        assert (state.installed, state.required_version) == (
            probe.INSTALLED,
            "1.x or 2.6.5 to before 2.7.0",
        )
        assert state.found_version == ""
        assert _row(state, frozenset())["required_version"] == "1.x or 2.6.5 to before 2.7.0"
        unknown = replace(state, installed=probe.UNKNOWN)
        assert _row(unknown, frozenset())["required_version"] == ""

    def test_a_windows_shim_reads_the_prefix_package(self, tmp_path):
        from kiro_crew.acp.harness.opencode import opencode_wrong_major_version

        package = tmp_path / "node_modules" / "opencode-ai"
        package.mkdir(parents=True)
        (package / "package.json").write_text(
            json.dumps({"name": "opencode-ai", "version": "2.1.0"})
        )
        (tmp_path / "opencode.cmd").write_text("@echo off\n")
        assert opencode_wrong_major_version(str(tmp_path / "opencode.cmd")) == "2.1.0"
