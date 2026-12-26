"""A path entry whose ``[...]`` misses a real folder named with brackets is warned about.

The path matcher reads ``[1]`` as a character class, so ``<w>/app[1]/**`` never
meets the folder ``<w>/app[1]``. Loading such an entry logs one warning naming the
``[[]`` escape; how entries match is unchanged.
"""

from __future__ import annotations

import logging

import pytest

from kiro_crew.platform.governance import ScopedRuleset

_LOGGER = "kiro_crew.platform.governance"


def _load(entry: str, mode: str = "allow") -> ScopedRuleset:
    return ScopedRuleset.from_dict({"mode": mode, mode: [entry]}, matcher="path", scope="t")


def _bracket_warnings(caplog) -> list:
    return [r for r in caplog.records if r.name == _LOGGER and "character class" in r.getMessage()]


@pytest.fixture
def w(tmp_path):
    (tmp_path / "app[1]").mkdir()
    (tmp_path / "app[1]" / "f.txt").write_text("x", encoding="utf-8")
    (tmp_path / "app1").mkdir()
    return tmp_path


# -- bad case ----------------------------------------------------------------


def test_bracket_entry_naming_a_real_bracket_folder_warns_once(w, caplog):
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    _load(f"{w}/app[1]/**")
    warnings = _bracket_warnings(caplog)
    assert len(warnings) == 1
    assert "[[]" in warnings[0].getMessage()


def test_bracket_deny_entry_naming_a_real_bracket_folder_warns(w, caplog):
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    _load(f"{w}/app[1]/**", mode="deny")
    assert len(_bracket_warnings(caplog)) == 1


def test_the_check_reads_no_file_system(monkeypatch, caplog):
    """Profile loading runs on the event loop, so the check must not stat a share."""
    import os

    touched = []

    def _guard(real):
        def _call(path, *args, **kwargs):
            if "/no/such/share" in os.fspath(path):
                touched.append(os.fspath(path))
            return real(path, *args, **kwargs)

        return _call

    monkeypatch.setattr(os, "lstat", _guard(os.lstat))
    monkeypatch.setattr(os, "stat", _guard(os.stat))
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    _load("/no/such/share/app[1]/**")
    assert touched == []
    assert len(_bracket_warnings(caplog)) == 1


# -- legit uses --------------------------------------------------------------


def test_a_multi_character_class_does_not_warn(w, caplog):
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    _load(f"{w}/app[ab]/**")
    _load(f"{w}/app[!x]/**")
    assert _bracket_warnings(caplog) == []


def test_class_entry_with_no_literal_folder_does_not_warn(w, caplog):
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    _load(f"{w}/app[0-9]/**")
    assert _bracket_warnings(caplog) == []


def test_escaped_bracket_entry_does_not_warn(w, caplog):
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    _load(f"{w}/app[[]1]/**")
    assert _bracket_warnings(caplog) == []


def test_entry_without_brackets_does_not_warn(w, caplog):
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    _load(f"{w}/app1/**")
    assert _bracket_warnings(caplog) == []


def test_matcher_verdicts_are_unchanged(w):
    bracket = str(w / "app[1]" / "f.txt")
    plain = str(w / "app1" / "f.txt")
    assert not _load(f"{w}/app[1]/**").permits(bracket).permitted
    assert _load(f"{w}/app[1]/**").permits(plain).permitted
    assert _load(f"{w}/app[[]1]/**").permits(bracket).permitted
    assert not _load(f"{w}/app[[]1]/**").permits(plain).permitted
    assert _load(f"{w}/app[0-9]/**").permits(plain).permitted
    assert not _load(f"{w}/app[1]/**", mode="deny").permits(plain).permitted
    assert _load(f"{w}/app[1]/**", mode="deny").permits(bracket).permitted


def test_drive_less_entry_warning_is_unchanged(monkeypatch, caplog):
    from kiro_crew.platform.governance_parts import archetypes

    monkeypatch.setattr(archetypes, "_WINDOWS_PATHS", True)
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    _load("/data/**")
    drive = [
        r
        for r in caplog.records
        if r.name == _LOGGER and "rooted without a drive" in r.getMessage()
    ]
    assert len(drive) == 1
    assert _bracket_warnings(caplog) == []
