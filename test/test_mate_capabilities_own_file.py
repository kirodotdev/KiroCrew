"""``mate_capabilities._load_spec``: the file it reads is the one at the Bot's own name.

The Capabilities page, its edits and the Crew API all read a Bot's file through it. Only a
caller that hands in ``unread`` is told a failed disk from a refused file; every other caller
gets ``invalid_spec`` for both.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from kiro_crew import agent, mate_capabilities, platform_compat
from kiro_crew.agent_capabilities import CapabilityError
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config.paths import mate_agents_dir

BOT = "pixel"


@pytest.fixture
def own() -> Path:
    folder = mate_agents_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{BOT}.json"
    path.write_text(json.dumps({"name": BOT}), encoding="utf-8")
    return path


def _after_the_checks(monkeypatch, change) -> None:
    checked = agent._spec_path_shape_refusal

    def then_change(*a, **kw):
        answer = checked(*a, **kw)
        change()
        return answer

    monkeypatch.setattr(agent, "_spec_path_shape_refusal", then_change)


def _refused(**kw) -> str:
    with pytest.raises(CapabilityError) as caught:
        mate_capabilities._load_spec(BOT, **kw)
    return caught.value.code


@pytest.mark.parametrize("asks", [False, True], ids=["plain caller", "caller with unread"])
def test_a_regular_file_is_read(own, asks) -> None:
    path, spec = mate_capabilities._load_spec(BOT, **({"unread": []} if asks else {}))
    assert (path, spec) == (own, {"name": BOT})


@pytest.mark.parametrize("asks", [False, True], ids=["plain caller", "caller with unread"])
@pytest.mark.skipif(os.name == "nt", reason="creates a symlink")
def test_a_link_put_in_after_the_checks_is_refused(own, monkeypatch, asks) -> None:
    other = own.parent / "other.json"
    other.write_text(json.dumps({"name": "other"}), encoding="utf-8")

    def swap() -> None:
        own.unlink()
        own.symlink_to(other)

    _after_the_checks(monkeypatch, swap)
    unread: list[Path] = []
    assert _refused(**({"unread": unread} if asks else {})) == "invalid_spec"
    assert unread == []  # a refusal, not a failed disk


def test_a_failed_disk_is_told_only_to_a_caller_that_asks(own, monkeypatch) -> None:
    _after_the_checks(monkeypatch, lambda: own.unlink(missing_ok=True))
    assert _refused() == "invalid_spec"
    own.write_text("{}", encoding="utf-8")
    unread: list[Path] = []
    assert _refused(unread=unread) == "invalid_spec"
    assert unread == [own]


def test_a_failed_look_at_the_name_is_told_only_to_a_caller_that_asks(own, monkeypatch) -> None:
    def fail(*_a, **_kw):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(agent, "_spec_path_shape_refusal", fail)
    assert _refused() == "invalid_spec"
    unread: list[Path] = []
    assert _refused(unread=unread) == "invalid_spec"
    assert unread == [own]


@pytest.mark.skipif(os.name == "nt", reason="creates a symlink")
def test_a_link_to_a_file_whose_name_differs_only_in_case_is_refused(own, monkeypatch) -> None:
    """A macOS or Windows folder can hold both names, so the name does not say which file it is."""
    monkeypatch.setattr(platform_compat, "IS_MACOS", True)
    other = own.parent / f"{BOT.upper()}.json"
    other.write_text(json.dumps({"name": "other"}), encoding="utf-8")
    if other.samefile(own):
        pytest.skip("this folder keeps one file for both names")

    def swap() -> None:
        own.unlink()
        own.symlink_to(other)

    _after_the_checks(monkeypatch, swap)
    assert _refused() == "invalid_spec"


def test_the_fence_asks_whether_it_is_the_same_file(own) -> None:
    other = mate_capabilities._names_another_file(own)
    sibling = own.parent / "other.json"
    sibling.write_text("{}", encoding="utf-8")
    assert not other(own.resolve())
    assert not other(own.parent / ".." / own.parent.name / own.name)
    assert other(sibling.resolve())

    replaced = own.parent.resolve() / f"{own.name} (deleted)"
    assert not other(replaced)  # Linux: the file was replaced after it was opened
    replaced.write_text("{}", encoding="utf-8")
    assert other(replaced)  # a real file by that name


def test_a_save_that_lands_while_the_fence_looks_is_not_another_file(own, monkeypatch) -> None:
    """The name is looked at again: the two looks can see the file before and after a save."""
    looked = os.lstat

    def then_save(path, *a, **kw):
        answer = looked(path, *a, **kw)
        if Path(path) == own:
            monkeypatch.setattr(os, "lstat", looked)
            saved = own.with_name("saved.tmp")
            saved.write_text(json.dumps({"name": BOT}), encoding="utf-8")
            replace_with_retry(saved, own)
        return answer

    other = mate_capabilities._names_another_file(own)
    path = own.resolve()
    monkeypatch.setattr(os, "lstat", then_save)
    assert not other(path)
