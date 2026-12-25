"""KAS skill facts on Windows, where ``st_ctime_ns`` is creation time.

Split from ``test_kas_skill_scope.py`` (file line cap); it reuses that module's fixtures.
"""

from __future__ import annotations

import os

import pytest
from test_kas_skill_scope import (  # noqa: F401  (registers the fixtures)
    _agent,
    _copies,
    _entry,
    _raw_skill,
    home,
    screened,
)

from kiro_crew.acp import kas_skill_scope


@pytest.fixture
def windows_home(home, screened, monkeypatch):  # noqa: F811  (fixtures imported above)
    """``home`` with Windows' stat identity: ``st_ctime_ns`` is creation time, never moved."""
    monkeypatch.setattr(kas_skill_scope, "_CTIME_IS_CREATION", True)
    monkeypatch.setattr(
        kas_skill_scope,
        "_identity",
        lambda st: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns),
    )
    return home


_GOOD = "---\nname: good-name\ndescription: d\n---\nbody\n"


@pytest.mark.asyncio
async def test_windows_copies_a_skill_refused_by_a_same_size_edit_that_restores_the_mtime(
    windows_home,
):
    kiro, checkout, _package = windows_home
    path = _raw_skill(kiro / "skills", "win", "")
    # Bytes, so Windows' text mode adds no carriage return and the size is the same.
    path.write_bytes(_GOOD.encode("utf-8"))
    _agent(kiro, "plain", {"tools": ["fs_read"]})
    assert "bad-name" not in _copies(await _entry("plain", checkout))
    mtime = path.stat().st_mtime_ns
    with open(path, "r+b") as handle:  # noqa: ASYNC230  (one small write in a test)
        handle.write(_GOOD.replace("good-name", "Bad Name!").encode("utf-8"))
    os.utime(path, ns=(mtime, mtime))

    entry = await _entry("plain", checkout)

    assert kas_skill_scope._skill_facts(path)[:4] == (len(_GOOD), "", False, True)
    assert "bad-name" in _copies(entry)


def test_windows_keeps_no_facts(windows_home):
    kiro, _checkout, _package = windows_home
    path = _raw_skill(kiro / "skills", "win", _GOOD)

    assert kas_skill_scope._skill_facts(path) is not None
    assert str(path) not in kas_skill_scope._SKILL_FACTS
