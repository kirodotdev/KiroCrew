"""A child's PATH never outgrows one Windows environment variable.

A child given a longer PATH dies at start with ``0xC0000017`` and no output, so the
added folders are left out and the child starts with the inherited ``PATH``.
"""

from __future__ import annotations

import logging

import pytest

from kiro_crew import env, platform_compat
from kiro_crew.cron_script import _clean_cron_env
from kiro_crew.hook_runtime.script_hooks import _hook_path

LIMIT = env._WINDOWS_ENV_VALUE_MAX


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)


def test_an_overlong_child_path_falls_back_to_the_inherited_one(windows, caplog) -> None:
    inherited = "x" * (LIMIT - 5)
    with caplog.at_level(logging.WARNING, logger=env.logger.name):
        assert env.fit_child_path(inherited + ";C:\\extra", inherited) == inherited
    assert "over Windows's" in caplog.text


def test_a_child_path_at_the_limit_is_kept(windows) -> None:
    built = "x" * LIMIT
    assert env.fit_child_path(built, "x") == built


def test_the_limit_counts_utf16_units(windows) -> None:
    # A character outside the BMP is two UTF-16 units in the child's environment.
    built = "\U0001f600" * (LIMIT // 2 + 1)
    assert env.fit_child_path(built, "x") == "x"


def test_a_lone_surrogate_in_the_path_is_counted_not_raised(windows) -> None:
    built = "C:\\a\ud800b"
    assert env.fit_child_path(built, "x") == built


def test_an_inherited_path_already_over_the_limit_is_not_cut(windows) -> None:
    inherited = "x" * (LIMIT + 10)
    assert env.fit_child_path(inherited, inherited) == inherited


def test_off_windows_a_long_child_path_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    built = "x" * (LIMIT + 10)
    assert env.fit_child_path(built, "x") == built


def test_a_cron_child_gets_the_inherited_path_when_the_added_one_is_too_long(
    windows, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Short enough that "PATH=" plus it fits the one variable os.putenv sets on Windows.
    inherited = "x" * (LIMIT - 8)
    monkeypatch.setenv("PATH", inherited)
    monkeypatch.setattr(env, "augmented_path", lambda base: base + ";C:\\added")
    monkeypatch.setattr(env, "append_mcp_path_dirs", lambda path: path)
    assert _clean_cron_env()["PATH"] == inherited


def test_an_inherited_path_over_the_limit_is_logged_as_such(windows, caplog) -> None:
    inherited = "x" * (LIMIT + 1)
    with caplog.at_level(logging.WARNING, logger=env.logger.name):
        assert env.fit_child_path(inherited + ";C:\\extra", inherited) == inherited
    assert "The inherited PATH is" in caplog.text


def test_a_script_hook_gets_the_inherited_path_when_the_added_one_is_too_long(
    windows, monkeypatch: pytest.MonkeyPatch
) -> None:
    inherited = "x" * (LIMIT - 3)
    monkeypatch.setattr(env, "augmented_path", lambda base: "C:\\added")
    assert _hook_path(inherited) == inherited
