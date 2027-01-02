"""Member identity and the managed-root table read the config from the config memo.

A member chat's context build asks ``member_context_identity`` twice and builds
one managed-root table. Each of those reads takes the shared ``context.config``
entry of ``load_memo``, so a repeat call with the config unchanged rebuilds nothing
from this module, and an edit to the config file reaches the next call. Every
answer and every refusal is the one a direct ``KiroCrewConfig.load()`` gives: the
controls below hold when every call loads the config itself. Loads are counted by
the file that called ``KiroCrewConfig.load``.
"""

from __future__ import annotations

import dataclasses
import json
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew import member_essential_context as mec
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import load_memo, paths
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache, workspace_dir_for

#: The files whose config rebuilds these tests count: the facade, and the screen owner that
#: builds the managed-root table.
_SITES = tuple(
    str(Path("kiro_crew", name))
    for name in ("member_essential_context.py", "member_essential_roots.py")
)
_MEMBERS = {
    "alice": {"member_id": "id-alice", "kiro_agent": "alice-template"},
    "bob": {"member_id": "id-bob"},
    "legacy": {},
}


@pytest.fixture
def data_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    host = tmp_path / "host-home"
    host.mkdir()
    home = tmp_path / "data-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(host))
    monkeypatch.setenv("USERPROFILE", str(host))
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: host))
    monkeypatch.setattr(paths, "_resolved_home", None, raising=False)
    _invalidate_config_cache()
    load_memo.forget()
    yield home
    _invalidate_config_cache()
    load_memo.forget()


def _write_config(home: Path, *, agents: dict | None = None, workspaces: dict | None = None):
    """Replace ``config.json`` the way an editor does: stage a file, then rename it over."""
    document = {"agents": _MEMBERS if agents is None else agents}
    if workspaces:
        document["workspaces"] = workspaces
    staged = home / "config.json.tmp"
    staged.write_text(json.dumps(document), encoding="utf-8")
    replace_with_retry(staged, home / "config.json")


def _warm(home: Path, **document) -> None:
    """Write the config, then read it once so a first load's own write-back is done."""
    _write_config(home, **document)
    KiroCrewConfig.load()
    load_memo.forget()


class _Rebuilds:
    """Every full config rebuild, and the calling file of each."""

    def __init__(self) -> None:
        self.callers: list[str] = []

    @property
    def from_module(self) -> list[str]:
        return [caller for caller in self.callers if caller.endswith(_SITES)]


@pytest.fixture
def rebuilds(monkeypatch: pytest.MonkeyPatch) -> _Rebuilds:
    seen = _Rebuilds()
    real = KiroCrewConfig._load_resolved.__func__

    def counting(cls):
        frame = sys._getframe(1)
        while frame is not None and frame.f_code.co_name != "load":
            frame = frame.f_back
        seen.callers.append(frame.f_back.f_code.co_filename if frame and frame.f_back else "")
        return real(cls)

    monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(counting))
    return seen


# ── the saved work ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("member", "member_is_id", "expected"),
    [
        ("id-alice", True, ("id-alice", "alice-template")),
        ("alice", False, ("id-alice", "alice-template")),
        ("id-bob", True, ("id-bob", "kirocrew")),
    ],
)
def test_a_repeat_identity_read_rebuilds_no_config(
    data_home, rebuilds, member, member_is_id, expected
):
    _warm(data_home)
    assert mec.member_context_identity(member, member_is_id=member_is_id) == expected
    rebuilds.callers.clear()
    for _ in range(3):
        assert mec.member_context_identity(member, member_is_id=member_is_id) == expected
    assert rebuilds.from_module == []
    assert rebuilds.callers == []


def test_a_repeat_root_table_read_rebuilds_no_config_from_the_module(data_home, rebuilds):
    _warm(data_home, workspaces={"extra": {"dir": str(data_home / "extra-ws")}})
    first = mec._managed_root_table()
    rebuilds.callers.clear()
    assert [mec._managed_root_table() for _ in range(3)] == [first] * 3
    assert rebuilds.from_module == []


# ── a config edit reaches the next call ───────────────────────────────────────


def test_an_edited_member_reaches_the_next_identity_read(data_home):
    _warm(data_home)
    assert mec.member_context_identity("id-alice") == ("id-alice", "alice-template")
    assert mec.member_context_identity("alice", member_is_id=False) == (
        "id-alice",
        "alice-template",
    )
    _write_config(
        data_home,
        agents={"alice": {"member_id": "id-alice-2", "kiro_agent": "renamed-template"}},
    )
    assert mec.member_context_identity("id-alice-2") == ("id-alice-2", "renamed-template")
    assert mec.member_context_identity("alice", member_is_id=False) == (
        "id-alice-2",
        "renamed-template",
    )
    with pytest.raises(Exception, match="missing or ambiguous"):
        mec.member_context_identity("id-alice")
    _write_config(data_home, agents={})
    with pytest.raises(Exception, match="missing or ambiguous"):
        mec.member_context_identity("id-alice-2")


def test_an_edited_workspace_table_reaches_the_next_root_table(data_home, tmp_path):
    extra = tmp_path / "extra-ws"
    _warm(data_home)
    assert extra not in mec._managed_root_table()[1]
    _write_config(data_home, workspaces={"extra": {"dir": str(extra)}})
    _, workspaces, resolved = mec._managed_root_table()
    assert workspace_dir_for("extra") == extra
    assert extra in workspaces
    assert extra in resolved
    _write_config(data_home)
    assert extra not in mec._managed_root_table()[1]


def test_a_workspace_edit_changes_what_a_managed_source_check_refuses(data_home, tmp_path):
    extra = tmp_path / "extra-ws"
    managed = extra / "memory-notes" / "guide.md"
    _warm(data_home, workspaces={"extra": {"dir": str(extra)}})
    with pytest.raises(mec._ManagedEssentialSourceError):
        mec._refuse_managed_source(managed)
    _write_config(data_home)
    mec._refuse_managed_source(managed)
    _write_config(data_home, workspaces={"extra": {"dir": str(extra)}})
    with pytest.raises(mec._ManagedEssentialSourceError):
        mec._refuse_managed_source(managed)


# ── every answer and refusal is the direct load's ─────────────────────────────


@pytest.mark.parametrize(
    ("member", "member_is_id", "expected"),
    [
        ("", True, ("", "")),
        ("", False, ("", "")),
        ("legacy", False, ("", "")),
    ],
)
def test_an_empty_or_unidentified_member_resolves_as_before(
    data_home, member, member_is_id, expected
):
    _warm(data_home)
    for _ in range(2):
        assert mec.member_context_identity(member, member_is_id=member_is_id) == expected


@pytest.mark.parametrize(
    ("member", "member_is_id"),
    [("id-unknown", True), ("unknown", False), ("alice", True), ("id-alice", False)],
)
def test_an_unknown_member_is_refused_cold_and_warm(data_home, member, member_is_id):
    _warm(data_home)
    messages = []
    for _ in range(2):
        with pytest.raises(Exception) as caught:
            mec.member_context_identity(member, member_is_id=member_is_id)
        messages.append((type(caught.value).__name__, str(caught.value)))
    assert messages[0] == messages[1]
    assert "member identity is missing or ambiguous" in messages[0][1]


def test_a_shared_member_id_is_refused_as_ambiguous(data_home):
    _warm(
        data_home,
        agents={"alice": {"member_id": "same"}, "bob": {"member_id": "same"}},
    )
    for _ in range(2):
        with pytest.raises(Exception, match="missing or ambiguous"):
            mec.member_context_identity("same")


def test_a_managed_source_is_refused_with_the_memo_warm(data_home, tmp_path):
    extra = tmp_path / "extra-ws"
    _warm(data_home, workspaces={"extra": {"dir": str(extra)}})
    mec._managed_root_table()
    mec.member_context_identity("id-alice")
    for managed in (
        mec.config_dir() / "members" / "alice" / "SOUL.md",
        mec.config_dir() / "workspace" / "memory-notes" / "guide.md",
        extra / "lessons-today" / "guide.md",
    ):
        for _ in range(2):
            with pytest.raises(mec._ManagedEssentialSourceError):
                mec._refuse_managed_source(managed)
    mec._refuse_managed_source(extra / "docs" / "guide.md")


def test_an_unverifiable_root_is_refused_in_the_strict_table_only(data_home, monkeypatch):
    _warm(data_home)
    mec._managed_root_table()
    monkeypatch.setattr(mec, "_admitted_root", lambda root: None)
    for _ in range(2):
        with pytest.raises(mec._ManagedEssentialSourceError, match="cannot be verified"):
            mec._managed_root_table(refuse_unverifiable=True)
        roots, workspaces, resolved = mec._managed_root_table()
        assert all(resolved[root] == Path(root).absolute() for root in resolved)


def test_a_replaced_loader_is_asked_every_time(data_home, monkeypatch):
    _warm(data_home)
    asked: list[int] = []
    real = KiroCrewConfig.load.__func__

    def replaced(cls):
        asked.append(1)
        return real(cls)

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(replaced))
    for read in (
        lambda: mec.member_context_identity("id-alice"),
        lambda: mec.member_context_identity("alice", member_is_id=False),
        mec._managed_root_table,
    ):
        asked.clear()
        read()
        one_read = len(asked)
        assert one_read >= 1
        for _ in range(3):
            read()
        assert len(asked) == 4 * one_read


def test_a_failed_load_reaches_the_caller_and_is_not_remembered(data_home, monkeypatch):
    _warm(data_home)
    real = KiroCrewConfig._load_resolved.__func__
    broken = {"on": True}

    def failing(cls):
        if broken["on"]:
            raise RuntimeError("config unreadable")
        return real(cls)

    monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(failing))
    _invalidate_config_cache()
    for _ in range(2):
        with pytest.raises(RuntimeError, match="config unreadable"):
            mec.member_context_identity("id-alice")
        with pytest.raises(RuntimeError, match="config unreadable"):
            mec._managed_root_table()
    broken["on"] = False
    assert mec.member_context_identity("id-alice") == ("id-alice", "alice-template")
    assert mec._managed_root_table()[1]


def test_the_shared_config_is_not_written_by_these_reads(data_home):
    _warm(data_home, workspaces={"extra": {"dir": str(data_home / "extra-ws")}})
    shared = load_memo.memoized("context.config", KiroCrewConfig.load, lambda c: c)
    before = json.dumps(dataclasses.asdict(shared), sort_keys=True, default=repr)
    mec.member_context_identity("id-alice")
    mec.member_context_identity("alice", member_is_id=False)
    mec._managed_root_table()
    mec._managed_root_table(refuse_unverifiable=True)
    again = load_memo.memoized("context.config", KiroCrewConfig.load, lambda c: c)
    assert again is shared
    assert json.dumps(dataclasses.asdict(shared), sort_keys=True, default=repr) == before
