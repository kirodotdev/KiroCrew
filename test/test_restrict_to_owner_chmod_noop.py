"""restrict_to_owner on a mount where chmod silently does nothing.

FAT/exFAT, some WSL drvfs and network mounts take the file mode from the mount
options, so ``chmod`` returns success and the file stays group/world readable.
The helper must warn once, naming the path, and must never newly raise.
"""

from __future__ import annotations

import logging
import os
import stat
import sys
import types

import pytest

from kiro_crew import owner_only_files, platform_compat, platform_owner_compat

_LOGGER = "kiro_crew.platform_compat"

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX chmod path")


def _security_warnings(caplog) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.name == _LOGGER and r.levelno == logging.WARNING and "chmod" in r.getMessage()
    ]


def _own_os(monkeypatch, **overrides) -> None:
    """Give ``platform_owner_compat`` its own ``os`` with *overrides*; the stdlib is untouched."""

    class _Os(types.ModuleType):
        def __getattr__(self, name):
            return getattr(os, name)

    stand_in = _Os("os")
    for name, value in overrides.items():
        setattr(stand_in, name, value)
    monkeypatch.setattr(platform_owner_compat, "os", stand_in)


def _noop_chmod(monkeypatch) -> list[tuple]:
    calls: list[tuple] = []

    def fake_chmod(path, mode, *args, **kwargs):
        calls.append((os.fspath(path), mode))

    _own_os(monkeypatch, chmod=fake_chmod)
    return calls


@posix_only
def test_chmod_noop_warns_once_without_the_path_and_does_not_raise(tmp_path, monkeypatch, caplog):
    secret = tmp_path / "vault.key"
    secret.write_text("k", encoding="utf-8")
    os.chmod(secret, 0o644)
    calls = _noop_chmod(monkeypatch)

    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        platform_compat.restrict_to_owner(secret)

    assert calls == [(str(secret), 0o600)]
    warnings = _security_warnings(caplog)
    assert len(warnings) == 1
    # The path is not logged: a path can itself be a secret.
    assert str(secret) not in warnings[0].getMessage()
    assert secret.name not in warnings[0].getMessage()
    # The file is still readable by the caller (vault key reads keep working).
    assert secret.read_text(encoding="utf-8") == "k"


@posix_only
def test_normal_home_sets_0600_without_warning(tmp_path, caplog):
    secret = tmp_path / "token"
    secret.write_text("t", encoding="utf-8")
    os.chmod(secret, 0o644)

    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        platform_compat.restrict_to_owner(secret)

    assert stat.S_IMODE(os.stat(secret).st_mode) == 0o600
    assert _security_warnings(caplog) == []


@posix_only
def test_chmod_noop_on_already_owner_only_file_is_silent(tmp_path, monkeypatch, caplog):
    secret = tmp_path / "token"
    secret.write_text("t", encoding="utf-8")
    os.chmod(secret, 0o600)
    _noop_chmod(monkeypatch)

    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        platform_compat.restrict_to_owner(secret)

    assert _security_warnings(caplog) == []


@posix_only
def test_stat_failing_after_chmod_does_not_raise(tmp_path, monkeypatch, caplog):
    secret = tmp_path / "token"
    secret.write_text("t", encoding="utf-8")

    def failing_stat(*args, **kwargs):
        raise OSError("stat failed")

    _own_os(monkeypatch, stat=failing_stat)
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        platform_compat.restrict_to_owner(secret)

    assert _security_warnings(caplog) == []


@posix_only
def test_chmod_error_still_propagates(tmp_path, caplog):
    missing = tmp_path / "missing"
    with pytest.raises(OSError):
        platform_compat.restrict_to_owner(missing)


# On a Windows host the suite replaces restrict_to_owner with a no-op
# (conftest_host_pins._windows_restrict_to_owner_stub), so the Windows branch is
# simulated on POSIX, where the real function runs.
@posix_only
def test_windows_branch_unchanged(tmp_path, monkeypatch, caplog):
    secret = tmp_path / "token"
    secret.write_text("t", encoding="utf-8")
    applied: list[tuple] = []
    chmods = _noop_chmod(monkeypatch)
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(
        platform_owner_compat,
        "_apply_owner_only_dacl",
        lambda path, inherit: applied.append((os.fspath(path), inherit)),
    )

    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        platform_owner_compat.restrict_to_owner(secret)

    assert applied == [(str(secret), False)]
    assert chmods == []
    assert _security_warnings(caplog) == []


@posix_only
def test_require_owner_only_still_refuses_when_chmod_does_not_take(tmp_path, monkeypatch):
    secret = tmp_path / "staged"
    secret.write_text("s", encoding="utf-8")
    os.chmod(secret, 0o644)
    _noop_chmod(monkeypatch)

    with pytest.raises(PermissionError):
        owner_only_files._require_owner_only(secret)
