"""The stamp that names the Kiro Crew process a spawn belongs to."""

from __future__ import annotations

import os
import re
import subprocess
import sys

import pytest
import source_corpus

from kiro_crew import platform_compat
from kiro_crew.constants import KIROCREW_SPAWN_OWNER_ENV
from kiro_crew.spawn_owner import spawn_owner_is_gone, stamp_spawn_owner
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _own_stamp() -> str:
    env = {KIROCREW_SPAWN_OWNER_ENV: "4242:1"}  # inherited from an outer agent
    stamp_spawn_owner(env)
    return env[KIROCREW_SPAWN_OWNER_ENV]


def test_a_process_stamps_itself_over_an_inherited_stamp() -> None:
    stamp = _own_stamp()
    assert stamp == f"{os.getpid()}:{platform_compat.get_process_start_id(os.getpid())}"
    assert spawn_owner_is_gone(stamp) is False


def test_an_owner_that_ended_is_gone() -> None:
    child = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    try:
        stamp = f"{child.pid}:{platform_compat.get_process_start_id(child.pid)}"
        assert spawn_owner_is_gone(stamp) is False
    finally:
        child.communicate(timeout=FALLBACK_TIMEOUT_SECS)
    assert spawn_owner_is_gone(stamp) is True


def test_another_process_with_the_number_is_not_the_owner() -> None:
    assert spawn_owner_is_gone(f"{os.getpid()}:1") is True
    assert spawn_owner_is_gone(f"{os.getpid()}:an-earlier-start") is False, "not a start id"


@pytest.mark.parametrize(
    "stamp",
    [
        None,
        "",
        ":",
        "99999901",
        "99999901:",
        ":1",
        "x:1",
        "-99999901:1",
        " 99999901:1",
        "0:1",
        "1:1",
        "99999901:abc",
        "99999901:1.",
        "99999901:1:2",
        "99999901:1\n",
    ]
    + ["\u0661\u0662:1"],
)
def test_a_stamp_that_names_no_process_proves_nothing(stamp: str | None) -> None:
    assert spawn_owner_is_gone(stamp) is False


def test_a_failed_read_proves_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    stamp = _own_stamp()
    monkeypatch.setattr(platform_compat, "get_process_start_id", lambda pid: None)
    assert spawn_owner_is_gone(stamp) is False
    assert _own_stamp() == "", "an identity that cannot be read is not passed on as one"
    monkeypatch.setattr(
        platform_compat, "pid_liveness", lambda pid: platform_compat.PID_UNSIGNALABLE
    )
    assert spawn_owner_is_gone("99999901:1") is False


def test_every_place_that_mints_an_instance_stamps_the_owner() -> None:
    """One that did not would pass on the stamp of the Kiro Crew above it."""
    root = source_corpus.repo_root() / "src" / "kiro_crew"
    sites = {}
    for path in source_corpus.repo_files_named(".py"):
        if root in path.parents:
            text = path.read_text(encoding="utf-8")
            minted = len(re.findall(r"\[KIROCREW_SPAWN_INSTANCE_ENV\] = ", text))
            if minted:
                sites[path.relative_to(root).as_posix()] = (
                    minted,
                    len(re.findall(r"^\s+stamp_spawn_owner\(\w+\)$", text, re.MULTILINE)),
                )
    assert len(sites) >= 4
    assert {name: pair for name, pair in sites.items() if pair[0] != pair[1]} == {}
