"""Tests for _write_secret_file helper."""

from __future__ import annotations

import ctypes
import os
import stat
from unittest.mock import patch

import pytest

from kiro_crew.dashboard.server import _write_secret_file
from kiro_crew.testing.links import make_dir_link


class TestWriteSecretFile:
    def test_happy_path(self, tmp_path):
        secret_path = tmp_path / ".local_secret"

        _write_secret_file(secret_path, "my-secret")

        assert secret_path.read_text(encoding="utf-8") == "my-secret"
        assert stat.S_IMODE(secret_path.stat().st_mode) == 0o600

    def test_os_open_fails_removes_file(self, tmp_path):
        secret_path = tmp_path / ".local_secret"

        with patch("kiro_crew.dashboard.server.os.open", side_effect=OSError("disk full")):
            with pytest.raises(OSError, match="disk full"):
                _write_secret_file(secret_path, "s")

        assert not secret_path.exists()

    def test_unlink_failure_still_raises_original(self, tmp_path):
        secret_path = tmp_path / ".local_secret"

        with patch("kiro_crew.dashboard.server.os.open", side_effect=OSError("fail")), \
             patch.object(type(secret_path), "unlink", side_effect=OSError("unlink fail")):
            with pytest.raises(OSError, match="fail"):
                _write_secret_file(secret_path, "s")

    @pytest.mark.parametrize("attribute", ["read-only", "hidden", "system"])
    def test_an_existing_file_is_replaced_whatever_its_attribute(self, tmp_path, attribute):
        secret_path = tmp_path / ".local_secret"
        secret_path.write_text("old", encoding="utf-8")
        if attribute == "read-only":
            # The read-only attribute on Windows, mode 0o400 on POSIX.
            os.chmod(secret_path, stat.S_IREAD)
        elif os.name != "nt":
            pytest.skip("hidden and system are Windows file attributes")
        else:
            flag = {"hidden": 0x2, "system": 0x4}[attribute]
            assert ctypes.windll.kernel32.SetFileAttributesW(str(secret_path), flag)

        try:
            _write_secret_file(secret_path, "new")
            _write_secret_file(secret_path, "newer")
        except OSError as exc:
            pytest.fail(f"an existing {attribute} secret file was not replaced: {exc!r}")

        assert secret_path.read_text(encoding="utf-8") == "newer"

    def test_a_link_at_the_name_does_not_pass_the_mode_change_on(self, tmp_path):
        target = tmp_path / "elsewhere"
        target.mkdir(mode=0o755)
        before = stat.S_IMODE(target.stat().st_mode)
        secret_path = tmp_path / ".local_secret"
        make_dir_link(secret_path, target)

        with pytest.raises(OSError):
            _write_secret_file(secret_path, "s")

        assert stat.S_IMODE(target.stat().st_mode) == before
