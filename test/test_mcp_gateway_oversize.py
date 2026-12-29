"""Tests for oversized MCP response handling.

Covers:
(a) Response under limit passes untouched
(d) Over spill threshold -> spill file has full content, in-band truncated
(e) Spill failure (unwritable dir) -> original forwarded unmodified
(f) Non-tool-result frames over threshold pass through untouched
(g) Config/env overrides for both limits
(h) Startup and hourly cleanup remove >24h spill files, keep fresh
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from unittest.mock import patch

import pytest
from local_asyncio_helpers import asyncio_with_sleep

from conftest import make_dir_link
from kiro_crew import platform_compat as pc
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway.daemon import sweepers
from kiro_crew.mcp_gateway.spill import (
    cleanup_old_spill_files,
    maybe_spill_response,
)

# --- (a) Response under limit passes untouched ---


class TestUnderThresholdPassthrough:
    def test_small_response_unchanged(self):
        """A response under the spill threshold is returned unchanged."""
        msg = {
            "jsonrpc": "2.0",
            "id": "req-1",
            "result": {"content": [{"type": "text", "text": "hello"}]},
        }
        line = json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"
        result = maybe_spill_response(line, "test-server", 1024 * 1024)
        assert result == line

    def test_empty_line_passthrough(self):
        """An empty or whitespace line passes through."""
        assert maybe_spill_response(b"\n", "test-server", 100) == b"\n"

    def test_a_line_nested_past_the_decoder_passes_through(self):
        """Over the threshold but unparseable: forwarded as it came, not raised."""
        from stray_line_helpers import too_deep_result_line

        line = too_deep_result_line()
        assert maybe_spill_response(line, "test-server", 100) is line


# --- (d) Over spill threshold -> spill file with full content ---


class TestSpillToFile:
    def test_tool_result_spilled(self, tmp_path):
        """A tool/call result over threshold is spilled to file."""
        big_text = "A" * 500_000  # 500 KB
        msg = {
            "jsonrpc": "2.0",
            "id": "req-42",
            "result": {"content": [{"type": "text", "text": big_text}]},
        }
        line = json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"
        threshold = 256 * 1024

        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            result = maybe_spill_response(line, "test-mcp", threshold)

        # Result should be valid JSON
        result_msg = json.loads(result.decode("utf-8"))
        assert result_msg["id"] == "req-42"
        assert result_msg["jsonrpc"] == "2.0"

        # Text should be truncated with marker
        text = result_msg["result"]["content"][0]["text"]
        assert "[Kiro Crew: response truncated" in text
        assert "mcp_spill" in text
        assert len(text.encode("utf-8")) < len(line)

        # Spill file should exist with full content
        spill_dir = tmp_path / "mcp_spill"
        assert spill_dir.exists()
        spill_files = list(spill_dir.iterdir())
        assert len(spill_files) == 1
        assert spill_files[0].suffix == ".txt"
        assert spill_files[0].read_text(encoding="utf-8") == big_text

    def test_spill_file_is_paged_with_the_read_tool_not_a_shell(self, tmp_path):
        """The sidecar is the text itself, line for line, and the marker sends
        the agent to its file read tool. The JSON-RPC line it held was one
        line that only a shell could slice, and every such shell read asked
        for approval on Windows until the chat timed out."""
        big_text = "\n".join(f"row {i}" for i in range(60_000))
        msg = {
            "jsonrpc": "2.0",
            "id": 7,
            "result": {"content": [{"type": "text", "text": big_text}]},
        }
        line = json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"

        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            result = maybe_spill_response(line, "big", 100_000)

        text = json.loads(result)["result"]["content"][0]["text"]
        assert "bash" not in text
        assert "file read tool" in text
        (spilled,) = (tmp_path / "mcp_spill").iterdir()
        assert spilled.read_text(encoding="utf-8").splitlines()[59_999] == "row 59999"

    def test_spill_preserves_id(self, tmp_path):
        """Spilled response preserves the original JSON-RPC id."""
        big_text = "B" * 300_000
        msg = {
            "jsonrpc": "2.0",
            "id": "gw-999-15",
            "result": {"content": [{"type": "text", "text": big_text}]},
        }
        line = json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"

        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            result = maybe_spill_response(line, "builder-mcp", 100_000)

        result_msg = json.loads(result.decode("utf-8"))
        assert result_msg["id"] == "gw-999-15"

    def test_spill_dir_mode_0700(self, tmp_path):
        """Spill directory is created with mode 0700."""
        big_text = "C" * 300_000
        msg = {
            "jsonrpc": "2.0",
            "id": "req-1",
            "result": {"content": [{"type": "text", "text": big_text}]},
        }
        line = json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"

        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            maybe_spill_response(line, "server", 100_000)

        spill_dir = tmp_path / "mcp_spill"
        assert spill_dir.is_dir()
        if not pc.IS_WINDOWS:
            assert spill_dir.stat().st_mode & 0o777 == 0o700

    def test_spill_dir_is_tightened_when_it_already_exists(self, tmp_path, monkeypatch):
        """A pre-existing loose directory must be tightened, not accepted.

        ``mkdir(mode=...)`` is ignored for a directory that already exists, so a
        spill directory created before the owner-only guarantee (or by a looser
        umask) would keep its permissions while holding spilled tool responses.
        """
        if pc.IS_WINDOWS:
            calls: list[str] = []
            wrong: list[str] = []
            monkeypatch.setattr(pc, "restrict_dir_to_owner", lambda p: calls.append(str(p)))
            # The file-shaped helper must NOT be what a directory goes through:
            # its grants carry no (OI)(CI), so spilled payloads written
            # into the directory afterwards would not inherit the lockdown.
            monkeypatch.setattr(pc, "restrict_to_owner", lambda p: wrong.append(str(p)))
        loose = tmp_path / "mcp_spill"
        loose.mkdir(mode=0o755)

        msg = {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"content": [{"type": "text", "text": "y" * 200_000}]},
        }
        line = json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"
        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            maybe_spill_response(line, "server", 100_000)

        if pc.IS_WINDOWS:
            assert str(loose) in calls
            assert str(loose) not in wrong
        else:
            assert loose.stat().st_mode & 0o777 == 0o700


# --- (e) Spill failure -> original forwarded unmodified ---


class TestSpillFailure:
    def test_unwritable_dir_returns_original(self, tmp_path):
        """When spill file cannot be written, original is returned."""
        big_text = "D" * 300_000
        msg = {
            "jsonrpc": "2.0",
            "id": "req-1",
            "result": {"content": [{"type": "text", "text": big_text}]},
        }
        line = json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"

        # A home that cannot be created ON ANY HOST: a path beneath a regular
        # file, so `mkdir(parents=True)` fails with NotADirectoryError /
        # FileExistsError everywhere. The previous `/nonexistent/path/...`
        # literal only looked uncreatable: on Windows a leading slash is
        # drive-relative, so it resolved to a writable `C:\nonexistent\...`,
        # the spill SUCCEEDED, and a 300 KiB sidecar was left at the drive
        # root -- which then made `install_app("/nonexistent/path")` in
        # test_app_manager see a real directory.
        blocker = tmp_path / "blocker"
        blocker.write_bytes(b"")
        fake_home = str(blocker / "home")
        with patch.dict(os.environ, {"KIROCREW_HOME": fake_home}):
            result = maybe_spill_response(line, "server", 100_000)

        # Original returned unmodified, and nothing was written anywhere.
        assert result == line
        assert blocker.is_file()
        assert not (blocker / "home").exists()


# --- (f) Non-tool-result frames over threshold pass through ---


class TestNonToolResultPassthrough:
    def test_error_response_passes_through(self, tmp_path):
        """JSON-RPC error responses pass through even if large."""
        big_error = "E" * 300_000
        msg = {
            "jsonrpc": "2.0",
            "id": "req-1",
            "error": {"code": -32000, "message": big_error},
        }
        line = json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"

        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            result = maybe_spill_response(line, "server", 100_000)

        assert result == line

    def test_non_text_content_passes_through(self, tmp_path):
        """Result with non-text content items passes through."""
        msg = {
            "jsonrpc": "2.0",
            "id": "req-1",
            "result": {"content": [{"type": "image", "data": "x" * 300_000}]},
        }
        line = json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"

        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            result = maybe_spill_response(line, "server", 100_000)

        assert result == line

    def test_an_image_beside_short_text_passes_through_and_leaves_no_copy(self, tmp_path):
        """Nothing would be cut, so no sidecar copy of the image is written."""
        content = [{"type": "text", "text": "saved"}, {"type": "image", "data": "x" * 300_000}]
        msg = {"jsonrpc": "2.0", "id": "req-1", "result": {"content": content}}
        line = json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"

        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            result = maybe_spill_response(line, "server", 100_000)

        assert result == line
        assert not (tmp_path / "mcp_spill").exists()

    def test_notification_passes_through(self, tmp_path):
        """Notifications (no id, has method) pass through."""
        msg = {
            "jsonrpc": "2.0",
            "method": "notifications/progress",
            "params": {"data": "x" * 300_000},
        }
        line = json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"

        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            result = maybe_spill_response(line, "server", 100_000)

        assert result == line

    def test_result_without_content_list(self, tmp_path):
        """Result without a content list passes through."""
        msg = {
            "jsonrpc": "2.0",
            "id": "req-1",
            "result": {"tools": [{"name": "x" * 300_000}]},
        }
        line = json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"

        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            result = maybe_spill_response(line, "server", 100_000)

        assert result == line


# --- (g) Config/env overrides for both limits ---


class TestConfigOverrides:
    def test_read_limit_env_override(self):
        """KIROCREW_MCP_READ_LIMIT env var overrides the default."""
        from kiro_crew.mcp_gateway import pool

        with patch.dict(os.environ, {"KIROCREW_MCP_READ_LIMIT": "8388608"}):
            val = pool._resolve_read_buffer_limit()
        assert val == 8388608

    @pytest.mark.parametrize("raw", ["not_a_number", "100"], ids=["invalid", "below-1024"])
    def test_read_limit_env_unusable_uses_default(self, raw):
        """An unparseable or below-1024 KIROCREW_MCP_READ_LIMIT falls back to default."""
        from kiro_crew.mcp_gateway import pool

        with patch.dict(os.environ, {"KIROCREW_MCP_READ_LIMIT": raw}):
            val = pool._resolve_read_buffer_limit()
        assert val == pool._DEFAULT_READ_BUFFER_LIMIT

    @pytest.mark.parametrize(
        "raw,expected", [("1048576", 1048576), ("0", 0)], ids=["override", "zero-disables"]
    )
    def test_spill_threshold_env_is_honoured(self, raw, expected):
        """KIROCREW_MCP_SPILL_THRESHOLD overrides the default; 0 disables spilling."""
        from kiro_crew.mcp_gateway import pool

        with patch.dict(os.environ, {"KIROCREW_MCP_SPILL_THRESHOLD": raw}):
            val = pool._resolve_spill_threshold()
        assert val == expected

    # The read-buffer/spill config keys are parsed into McpGatewayConfig and
    # documented as settable in config.json, but the runtime globals in
    # mcp_gateway/pool.py were resolved ONLY from env vars — so the config keys
    # were dead (a user raising the 64 MiB limit per the docs got a silent
    # no-op; oversize responses kept being fast-failed). The
    # resolvers now consult the config value when the env var is unset.
    def test_read_buffer_limit_reads_config_when_env_unset(self, monkeypatch):
        import kiro_crew.mcp_gateway.pool as pool

        monkeypatch.delenv("KIROCREW_MCP_READ_LIMIT", raising=False)
        with patch(
            "kiro_crew.config.loader._raw_config",
            return_value={"mcp_gateway": {"read_buffer_limit_bytes": 134217728}},
        ):
            assert pool._resolve_read_buffer_limit() == 134217728

    def test_spill_threshold_reads_config_when_env_unset(self, monkeypatch):
        import kiro_crew.mcp_gateway.pool as pool

        monkeypatch.delenv("KIROCREW_MCP_SPILL_THRESHOLD", raising=False)
        with patch(
            "kiro_crew.config.loader._raw_config",
            return_value={"mcp_gateway": {"response_spill_threshold_bytes": 1048576}},
        ):
            assert pool._resolve_spill_threshold() == 1048576

    def test_env_var_still_beats_config(self, monkeypatch):
        import kiro_crew.mcp_gateway.pool as pool

        monkeypatch.setenv("KIROCREW_MCP_READ_LIMIT", "2048")
        with patch(
            "kiro_crew.config.loader._raw_config",
            return_value={"mcp_gateway": {"read_buffer_limit_bytes": 999999}},
        ):
            assert pool._resolve_read_buffer_limit() == 2048

    def test_default_when_neither_env_nor_config(self, monkeypatch):
        import kiro_crew.mcp_gateway.pool as pool

        monkeypatch.delenv("KIROCREW_MCP_READ_LIMIT", raising=False)
        with patch("kiro_crew.config.loader._raw_config", return_value={}):
            assert pool._resolve_read_buffer_limit() == pool._DEFAULT_READ_BUFFER_LIMIT


# --- (h) Startup cleanup removes >24h spill files, keeps fresh ---


class TestCeilingsResolvedAtImport:
    """``pool`` resolves both ceilings once, while it is imported."""

    _PROBE = (
        "import json\n"
        "from kiro_crew.mcp_gateway import pool\n"
        "from kiro_crew.config import paths\n"
        "print(json.dumps([pool.READ_BUFFER_LIMIT_BYTES, pool.RESPONSE_SPILL_THRESHOLD_BYTES,\n"
        "                  pool._DEFAULT_READ_BUFFER_LIMIT, pool._DEFAULT_SPILL_THRESHOLD,\n"
        "                  paths.peek_data_home().exists()]))\n"
    )

    def _import_pool(self, tmp_path, **extra_env):
        import subprocess
        import sys

        import kiro_crew
        from kiro_crew.subprocess_utf8 import UTF8_TEXT
        from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

        dropped = {"KIROCREW_HOME", "KIROCREW_MCP_READ_LIMIT", "KIROCREW_MCP_SPILL_THRESHOLD"}
        env = {k: v for k, v in os.environ.items() if k not in dropped}
        env["PYTHONPATH"] = os.path.dirname(os.path.dirname(os.path.abspath(kiro_crew.__file__)))
        env.update(extra_env)
        done = subprocess.run(
            [sys.executable, "-B", "-c", self._PROBE],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            timeout=FALLBACK_TIMEOUT_SECS,
            check=False,
            **UTF8_TEXT,
        )
        assert done.returncode == 0, done.stderr[-2000:]
        return json.loads(done.stdout.strip().splitlines()[-1])

    def test_with_no_data_home_they_default_and_nothing_is_created(self, tmp_path):
        """No home means no config to read, and resolving the config path would create
        the home: importing the gateway must create nothing."""
        home = tmp_path / "home"
        home.mkdir()
        read, spill, default_read, default_spill, home_exists = self._import_pool(
            tmp_path, HOME=str(home), USERPROFILE=str(home)
        )
        assert (read, spill) == (default_read, default_spill)
        assert home_exists is False
        assert not (home / ".kiro").exists()

    def test_a_configured_ceiling_is_the_one_in_force(self, tmp_path):
        data_home = tmp_path / "crew-home"
        data_home.mkdir()
        (data_home / "config.json").write_text(
            json.dumps(
                {
                    "mcp_gateway": {
                        "read_buffer_limit_bytes": 2097152,
                        "response_spill_threshold_bytes": 1048576,
                    }
                }
            ),
            encoding="utf-8",
        )
        read, spill, _default_read, _default_spill, _exists = self._import_pool(
            tmp_path, KIROCREW_HOME=str(data_home)
        )
        assert (read, spill) == (2097152, 1048576)


class TestSpillCleanup:
    def test_cleanup_removes_old_files(self, tmp_path):
        """Files older than 24h are removed."""
        spill_dir = tmp_path / "mcp_spill"
        spill_dir.mkdir(mode=0o700)

        old_file = spill_dir / "old-response.json"
        old_file.write_text("old")
        # Set mtime to 25h ago
        old_time = time.time() - (25 * 3600)
        os.utime(old_file, (old_time, old_time))

        fresh_file = spill_dir / "fresh-response.json"
        fresh_file.write_text("fresh")

        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            deleted = cleanup_old_spill_files()

        assert deleted == 1
        assert not old_file.exists()
        assert fresh_file.exists()

    def test_cleanup_no_dir_returns_zero(self, tmp_path):
        """When spill dir doesn't exist, returns 0."""
        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            assert cleanup_old_spill_files() == 0

    def test_cleanup_keeps_fresh_files(self, tmp_path):
        """Files younger than 24h are kept."""
        spill_dir = tmp_path / "mcp_spill"
        spill_dir.mkdir(mode=0o700)

        fresh_file = spill_dir / "recent.json"
        fresh_file.write_text("recent")

        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            deleted = cleanup_old_spill_files()

        assert deleted == 0
        assert fresh_file.exists()

    def test_the_hourly_sweep_removes_old_results_while_the_daemon_runs(
        self, tmp_path, monkeypatch
    ):
        """Old files and copied folders go within the hour. A cleanup that fails
        does not stop the other one, and the next hour tries it again."""
        spill_dir = tmp_path / "mcp_spill"
        spill_dir.mkdir(mode=0o700)
        old_time = time.time() - (25 * 3600)
        for age in ("old", "fresh"):
            (spill_dir / f"{age}.txt").write_text(age)
            (spill_dir / f"srv-copy-{age}-doc").mkdir()
        for name in ("old.txt", "srv-copy-old-doc"):
            os.utime(spill_dir / name, (old_time, old_time))

        file_cleanups = []

        def fails_once():
            file_cleanups.append(None)
            if len(file_cleanups) == 1:
                raise OSError("disk error")
            return cleanup_old_spill_files()

        seen = []

        async def next_hour(secs):
            assert secs == 3600
            seen.append({p.name for p in spill_dir.iterdir()})
            if len(seen) == 3:
                raise asyncio.CancelledError

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        monkeypatch.setattr(gw, "sweep_all_backend_tmp", lambda: 0)
        monkeypatch.setattr(gw, "cleanup_old_spill_files", fails_once)
        monkeypatch.setattr(sweepers, "asyncio", asyncio_with_sleep(next_hour))
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(sweepers._backend_tmp_sweeper())

        fresh = {"fresh.txt", "srv-copy-fresh-doc"}
        assert seen == [fresh | {"old.txt", "srv-copy-old-doc"}, fresh | {"old.txt"}, fresh]

    def test_cleanup_refuses_a_junction_at_the_spill_dir(self, tmp_path):
        """A directory JUNCTION at the spill dir name must not be swept THROUGH.

        A junction answers ``is_dir()`` True and ``is_symlink()`` False, so an
        ``is_symlink()`` guard let it past and the sweep deleted 24h-old files
        under the junction's target -- a confused-deputy delete outside the data
        home. ``is_link_or_junction`` refuses it. ``make_dir_link`` plants a real
        junction on Windows and a directory symlink on POSIX, so the refusal is
        pinned on every shard.
        """
        outside = tmp_path / "outside"
        outside.mkdir()
        old_file = outside / "old-response.json"
        old_file.write_text("not ours to delete")
        old_time = time.time() - (25 * 3600)
        os.utime(old_file, (old_time, old_time))

        # KIROCREW_HOME/mcp_spill IS the junction, aimed at ``outside``.
        make_dir_link(tmp_path / "mcp_spill", outside)

        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            deleted = cleanup_old_spill_files()

        assert deleted == 0
        # The sweep never followed the junction: the target's old file survives.
        assert old_file.exists()
