"""The gateway start's cheaper Windows reads give the answers the full reads give.

Each change here reads less (one ``lstat`` for two link probes, the anchor roots once
per read loop, a record path without resolving its folder again, one sync for one
change's events, the audit log's last byte only when another writer may have moved it).
One half of the tests holds the cheaper read to the full one over generated trees and
paths: the same verdict, the same path, the same bytes. The other half counts what each
caller reads, so a caller that goes back to the full read fails.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import ntpath
import os
import stat
import sys
import threading
import types
from pathlib import Path

import pytest
from app_manager_helpers import app_home_fixture  # noqa: F401 - fixture
from hypothesis import assume, given
from hypothesis import strategies as st
from sel_helpers import _make_event, reset_singleton  # noqa: F401 -- the autouse reset

from kiro_crew import gate_walk, platform_compat_links
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.testing.links import make_dir_link

_NAMES = st.sampled_from(["a", "b", ".aws", ".ssh", "crew", ".kiro", "x.json", "credentials"])

#: A tree, as ``(relative path, kind)``: a folder, a file, a link to a folder of the tree,
#: that link as the junction any Windows account can make, a link to a file of the tree, a
#: link to nowhere. A symlink the account cannot make is left out of the tree.
_KINDS = st.sampled_from(["dir", "file", "dirlink", "junction", "filelink", "dangling"])
_TREES = st.lists(st.tuples(st.lists(_NAMES, min_size=1, max_size=3), _KINDS), max_size=12)


def _build(root: Path, entries: list[tuple[list[str], str]]) -> list[Path]:
    """Make *entries* under *root*; returns every path named, made or not."""
    made: list[Path] = []
    for parts, kind in entries:
        path = root.joinpath(*parts)
        made.append(path)
        with contextlib.suppress(OSError):
            path.parent.mkdir(parents=True, exist_ok=True)
            if os.path.lexists(path):
                continue
            if kind == "dir":
                path.mkdir()
            elif kind == "file":
                path.write_text("{}", encoding="utf-8")
            elif kind == "dirlink":
                os.symlink(root, path, target_is_directory=True)
            elif kind == "junction":
                make_dir_link(path, root)
            elif kind == "filelink":
                target = root / "target.json"
                target.write_text("{}", encoding="utf-8")
                os.symlink(target, path)
            else:
                os.symlink(root / "missing", path)
    return made


def _symlinks_work(tmp_path: Path) -> bool:
    try:
        os.symlink(tmp_path, tmp_path / "probe-link", target_is_directory=True)
    except OSError:
        return False
    os.unlink(tmp_path / "probe-link")
    return True


def _dangling_dir_link(link: Path, target: Path) -> None:
    """A link to a folder that is gone. Windows makes a junction only to one that is there."""
    target.mkdir()
    make_dir_link(link, target)
    target.rmdir()


def _two_probe_answer(path: Path) -> bool:
    """``is_link_or_junction`` as two probes: ``islink`` then ``isjunction``."""
    if os.path.islink(path):
        return True
    try:
        return bool(os.path.isjunction(path))
    except (OSError, ValueError):
        return False


@given(entries=_TREES)
def test_one_lstat_answers_as_the_two_probes_did(tmp_path_factory, entries) -> None:
    """The one-``lstat`` answer, read with this host's ``lstat``; on Windows the junctions a
    tree holds are the real ones."""
    root = tmp_path_factory.mktemp("links")
    paths = _build(root, entries) + [root / "never-made", root]
    one = [platform_compat_links._one_lstat_link_or_junction(p) for p in paths]
    assert one == [_two_probe_answer(p) for p in paths]
    assert [platform_compat_links.is_link_or_junction(p) for p in paths] == one


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows folders")
def test_a_junction_is_a_link_to_the_one_lstat(tmp_path) -> None:
    import _winapi

    target = tmp_path / "target"
    target.mkdir()
    junction = tmp_path / "junction"
    _winapi.CreateJunction(str(target), str(junction))  # type: ignore[attr-defined]
    assert platform_compat_links.is_link_or_junction(junction) is True
    assert platform_compat_links.is_link_or_junction(target) is False
    assert platform_compat_links.first_linked_ancestor(junction / "a" / "b") == str(junction)


# ── one walk: the anchor roots, once per read loop ────────────────────────────────


def _make_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / ".aws").mkdir(parents=True)
    (home / ".aws" / "credentials").write_text("x", encoding="utf-8")
    (home / ".kiro" / "agents").mkdir(parents=True)
    (home / ".kiro" / "crew").mkdir(parents=True)
    (home / "work").mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    for name in ("KIROCREW_HOME", "KIRO_HOME", "KIROCREW_OS_HOME"):
        monkeypatch.delenv(name, raising=False)
    return home


@pytest.fixture
def fake_home(tmp_path, monkeypatch) -> Path:
    return _make_home(tmp_path, monkeypatch)


@contextlib.contextmanager
def _home_in(factory) -> "contextlib.AbstractContextManager[tuple[Path, pytest.MonkeyPatch]]":
    """A fresh home and its own environment, for one generated example."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        yield _make_home(factory.mktemp("home"), monkeypatch), monkeypatch


_SPELLINGS = st.lists(
    st.sampled_from(
        [
            ".aws/credentials",
            ".aws",
            ".kiro/agents/a.json",
            ".kiro/crew/.env",
            ".kiro/crew/config.json",
            "work/notes.md",
            "work/../.aws/config",
            "linked/credentials",
            "elsewhere/x",
        ]
    ),
    min_size=1,
    max_size=8,
)


def _verdicts(home: Path, spellings: list[str]) -> list[bool]:
    from kiro_crew.security import is_sensitive_resolved_path

    return [is_sensitive_resolved_path(os.path.realpath(home / s)) for s in spellings]


@given(spellings=_SPELLINGS, linked=st.booleans())
def test_a_walk_judges_every_path_as_its_own_decision_does(tmp_path_factory, spellings, linked):
    with _home_in(tmp_path_factory) as (home, _env):
        if linked:
            make_dir_link(home / "linked", home / ".aws")
        alone = _verdicts(home, spellings)
        with gate_walk.one_walk():
            walked = _verdicts(home, spellings)
    assert walked == alone
    for spelling, verdict in zip(spellings, alone):
        if spelling in (".aws/credentials", ".kiro/crew/.env", "work/notes.md"):
            assert verdict is (spelling != "work/notes.md"), spelling


def test_a_walk_resolves_the_roots_once(fake_home, monkeypatch) -> None:
    from kiro_crew.security import paths, paths_targets

    calls: list[str] = []
    real = paths_targets._resolve_root_anchors

    def counted(home: str, **options: bool):
        calls.append(home)
        return real(home, **options)

    # Through the facade, which reaches every owner that binds the name.
    monkeypatch.setattr(paths, "_resolve_root_anchors", counted)
    paths_targets._home_targets_cache.clear()
    _verdicts(fake_home, [".aws/credentials", "work/notes.md"])
    outside = len(calls)
    calls.clear()
    paths_targets._home_targets_cache.clear()
    with gate_walk.one_walk():
        _verdicts(fake_home, [".aws/credentials", "work/notes.md", ".kiro/crew/.env"])
    # A cold target set resolves once more, under its build lock.
    assert outside >= 2 and len(calls) <= 2


def test_a_changed_override_is_resolved_again_inside_the_walk(fake_home, monkeypatch) -> None:
    other = fake_home / "work" / "crew2"
    (other / "trust").mkdir(parents=True)
    secret = os.path.realpath(other / ".env")
    from kiro_crew.security import is_sensitive_resolved_path

    with gate_walk.one_walk():
        before = is_sensitive_resolved_path(secret)
        monkeypatch.setenv("KIROCREW_HOME", str(other))
        after = is_sensitive_resolved_path(secret)
    assert before is False and after is True
    assert after == is_sensitive_resolved_path(secret)


def test_a_relative_override_is_never_kept(fake_home, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_HOME", "relative-crew")
    resolved: list[str] = []
    with gate_walk.one_walk():
        for _ in range(3):
            gate_walk.shared_roots("h", ("KIROCREW_HOME",), lambda h: resolved.append(h) or h)
    assert len(resolved) == 3


def _resolutions(home: str, value: str | None) -> int:
    """How often three asks in one walk resolve the roots, for one override *value*."""
    resolved: list[str] = []
    with pytest.MonkeyPatch.context() as patch:
        if value is None:
            patch.delenv("KIROCREW_HOME", raising=False)
        else:
            patch.setenv("KIROCREW_HOME", value)
        with gate_walk.one_walk():
            for _ in range(3):
                gate_walk.shared_roots(home, ("KIROCREW_HOME",), lambda h: resolved.append(h) or h)
    return len(resolved)


def test_only_a_spelling_that_names_one_folder_is_kept(tmp_path) -> None:
    home = str(tmp_path)
    assert _resolutions(home, None) == _resolutions(home, home) == 1
    assert _resolutions(home, str(tmp_path / "absent" / "crew")) == 1
    assert _resolutions(home, "relative-crew") == _resolutions("relative-home", None) == 3


def test_an_answer_from_a_dangling_link_is_never_kept(tmp_path) -> None:
    _dangling_dir_link(tmp_path / "link", tmp_path / "nowhere")
    assert _resolutions(str(tmp_path), str(tmp_path / "link")) == 3


@pytest.mark.parametrize("above", [False, True], ids=["the-root", "a-folder-above-it"])
def test_a_root_repointed_during_a_walk_is_resolved_again(fake_home, monkeypatch, above) -> None:
    """The verdict follows the link at once, as it does outside a walk."""
    from kiro_crew.security import is_sensitive_resolved_path

    old, new = fake_home / "work" / "old", fake_home / "work" / "new"
    for place in (old, new):
        (place / "crew").mkdir(parents=True)
    link = fake_home / "link"
    targets = [place if above else place / "crew" for place in (old, new)]
    make_dir_link(link, targets[0])
    monkeypatch.setenv("KIROCREW_HOME", str(link / "crew" if above else link))
    secrets = [os.path.realpath(place / "crew" / ".env") for place in (old, new)]
    with gate_walk.one_walk():
        before = [is_sensitive_resolved_path(secret) for secret in secrets]
        os.unlink(link)
        make_dir_link(link, targets[1])
        after = [is_sensitive_resolved_path(secret) for secret in secrets]
    assert (before, after) == ([True, False], [False, True])
    assert after == [is_sensitive_resolved_path(secret) for secret in secrets]


@pytest.fixture
def looked_at(monkeypatch) -> "list[str]":
    """Every folder ``stat`` or ``lstat`` looks at from here on."""
    seen: list[str] = []
    for name in ("stat", "lstat"):
        real = getattr(os, name)

        def _look(path, *args, _real=real, **kwargs):
            if isinstance(path, (str, os.PathLike)):
                seen.append(os.fspath(path))
            return _real(path, *args, **kwargs)

        monkeypatch.setattr(os, name, _look)
    return seen


@pytest.fixture
def held_folder(fake_home, tmp_path, monkeypatch) -> str:
    """``%LOCALAPPDATA%`` on a share, in the tables a Windows process has."""
    from kiro_crew.security import paths, paths_targets

    away = tmp_path / "share" / "AppData" / "Local"
    for name in ("_PROFILE_FOLDER_ENVS", "_ADAPTER_ROOT_ENVS", "_ANCHOR_ENVS"):
        named = dict.fromkeys((*getattr(paths_targets, name), "LOCALAPPDATA"))
        monkeypatch.setattr(paths, name, tuple(named))
    monkeypatch.setattr(paths, "_PROFILE_FOLDER_ONLY_ENVS", frozenset({"LOCALAPPDATA"}))
    share = str(tmp_path / "share")
    monkeypatch.setattr(paths, "_held_off_drive", lambda r, _h: bool(r) and r.startswith(share))
    monkeypatch.setenv("LOCALAPPDATA", str(away))
    return str(away)


def test_a_walk_never_looks_at_a_profile_folder_off_the_home_drive(
    fake_home, held_folder, looked_at, monkeypatch
) -> None:
    """Such a folder is held as it is written, because it can be on a share that does not
    answer. A walk that looked at it would wait there once per file, at the start."""
    from kiro_crew.security import paths, paths_targets

    asked: list[str] = []
    real = paths_targets._realpaths_or_none
    monkeypatch.setattr(
        paths, "_realpaths_or_none", lambda ps: asked.extend(filter(None, ps)) or real(ps)
    )
    alone = paths_targets._decision_roots(inline=True)
    outside = len(asked)
    asked.clear()
    with gate_walk.one_walk():
        walked = [paths_targets._decision_roots(inline=True) for _ in range(10)]
        assert len(asked) == outside  # the ten decisions share one resolution
        moved = os.path.join(os.path.dirname(held_folder), "Moved")
        monkeypatch.setenv("LOCALAPPDATA", moved)
        after = paths_targets._decision_roots(inline=True)
    share = os.path.dirname(os.path.dirname(held_folder))
    assert not [path for path in (*looked_at, *asked) if path.startswith(share)]
    assert walked == [alone] * 10
    assert dict(alone.adapter_roots)["LOCALAPPDATA"] == held_folder
    assert dict(after.adapter_roots)["LOCALAPPDATA"] == moved


def test_a_folder_that_does_not_answer_is_asked_once_per_walk(tmp_path, monkeypatch) -> None:
    """On a dead share each look is a network time limit. The resolver waits there for every
    file as it does outside a walk; the walk adds one round of looks, not one per file."""
    dead, looks = str(tmp_path / "dead" / "crew"), []
    real = gate_walk._identity

    def _identity(folder: str):
        looks.append(folder)
        return None if folder == dead else real(folder)

    monkeypatch.setattr(gate_walk, "_identity", _identity)
    assert _resolutions(str(tmp_path), dead) == 3
    assert looks.count(dead) == 1


def test_a_windows_spelling_without_its_drive_is_never_kept(monkeypatch) -> None:
    """Python 3.12 calls ``\\crew`` absolute; the current drive still decides what it is."""
    folder = types.SimpleNamespace(st_dev=1, st_ino=1)
    windows = types.SimpleNamespace(
        name="nt", path=ntpath, environ=os.environ, stat=lambda _folder: folder
    )
    monkeypatch.setattr(gate_walk, "os", windows)
    assert _resolutions("C:\\Users\\p", "D:\\crew") == 1
    assert _resolutions("C:\\Users\\p", "\\\\host\\share\\crew") == 1
    for spelling in ("\\crew", "/crew", "C:crew", "crew"):
        assert _resolutions("C:\\Users\\p", spelling) == 3, spelling
    assert _resolutions("\\Users\\p", None) == 3


def _kept_twice() -> bool:
    """Whether two asks here give one answer, as inside a walk that runs."""
    made: list[int] = []
    key = object()
    for _ in range(2):
        gate_walk.walk_answer(key, [], lambda: made.append(1))
    return len(made) == 1


def test_a_walk_on_the_event_loop_keeps_nothing() -> None:
    async def on_loop() -> bool:
        with gate_walk.one_walk():
            return _kept_twice()

    assert asyncio.run(on_loop()) is False


def test_nothing_outlives_the_walk() -> None:
    with gate_walk.one_walk():
        with gate_walk.one_walk():  # a walk inside a walk is part of it
            assert _kept_twice()
        assert _kept_twice()
        inside = contextvars.copy_context()
        assert inside.run(_kept_twice)
    assert not _kept_twice()
    assert inside.run(_kept_twice) is False  # nor does a context copied inside it


def test_a_link_that_appears_above_a_path_is_seen_inside_the_walk(tmp_path) -> None:
    """The link screen keeps a path that leads to another machine from being opened, so
    it looks at every folder above every path, walk or not."""
    from kiro_crew.platform_compat_links import first_linked_ancestor

    folder = tmp_path / "folder"
    folder.mkdir()
    with gate_walk.one_walk():
        before = first_linked_ancestor(folder / "a.json")
        folder.rmdir()
        _dangling_dir_link(folder, tmp_path / "elsewhere")
        after = first_linked_ancestor(folder / "a.json")
    assert after == str(folder) and before != str(folder)


@pytest.fixture
def root_resolutions(fake_home, monkeypatch) -> "list[str]":
    """Each resolution of the anchor roots from here on, in a home of ten agent specs."""
    from kiro_crew.security import paths, paths_targets

    for index in range(10):
        spec = {"name": f"agent-{index}", "description": "d", "prompt": "p", "tools": []}
        path = fake_home / ".kiro" / "agents" / f"agent-{index}.json"
        path.write_text(json.dumps(spec), encoding="utf-8")
    calls: list[str] = []
    real = paths_targets._resolve_root_anchors

    def counted(home: str, **options: bool):
        calls.append(home)
        return real(home, **options)

    monkeypatch.setattr(paths, "_resolve_root_anchors", counted)
    return calls


def _list_agents(home: Path) -> int:
    from kiro_crew import agent_discovery

    agent_discovery.clear_list_agents_cache()
    return len(agent_discovery.list_agents(home / ".kiro" / "agents"))


def _list_project_agents(home: Path) -> int:
    from kiro_crew import agent_discovery

    project = home / "work"
    rename_with_retry(home / ".kiro" / "agents", project / "agents")
    (project / ".kiro").mkdir()
    rename_with_retry(project / "agents", project / ".kiro" / "agents")
    (home / ".kiro" / "agents").mkdir()
    agent_discovery.clear_list_agents_cache()
    return len(agent_discovery.list_agents(home / ".kiro" / "agents", project))


def _parsed_specs(home: Path) -> int:
    from kiro_crew import agent_discovery

    agent_discovery.clear_list_agents_cache()
    folder = home / ".kiro" / "agents"
    return len(agent_discovery.parsed_agent_specs(folder, operation="x", source="unknown"))


def _materialized_index(home: Path) -> int:
    from kiro_crew.config import loader_snapshots

    return len(loader_snapshots._scan_materialized_index(home / ".kiro" / "agents")[0])


def _folder_facts(home: Path) -> int:
    from kiro_crew.mcp_gateway import folder_use

    assert folder_use.read_declarations(home / ".kiro" / "agents").complete
    return 10


def _bookkeeping_pass(home: Path) -> int:
    from kiro_crew import agent, spec_rebuild_memo

    with pytest.MonkeyPatch.context() as patch:
        # A spec read plainly is never judged; every one here is judged in full.
        patch.setattr(spec_rebuild_memo, "holds_none_of", lambda *_a: False)
        patch.setattr(agent, "kiro_agents_dir_path", lambda: home / ".kiro" / "agents")
        assert agent.migrate_agent_specs() == 0
    return 10


def _skill_tree(home: Path) -> int:
    from kiro_crew import skills_discovery

    base = home / ".kiro" / "crew" / "skills"
    for index in range(10):
        (base / f"skill-{index}").mkdir(parents=True)
        (base / f"skill-{index}" / "SKILL.md").write_text("x", encoding="utf-8")
    return len(skills_discovery._iter_skill_files(base))


@pytest.mark.parametrize(
    "loop",
    [
        _list_agents,
        _list_project_agents,
        _parsed_specs,
        _materialized_index,
        _folder_facts,
        _bookkeeping_pass,
        _skill_tree,
    ],
)
def test_a_read_loop_resolves_the_roots_once_for_its_ten_files(
    loop, fake_home, root_resolutions, monkeypatch
):
    from kiro_crew.security import paths, paths_targets

    # The target list is there before the loop and outlives it: a list that expires in the
    # loop, or that several readers find missing at once, resolves the roots again each time.
    paths_targets._home_targets_cache.clear()
    monkeypatch.setattr(paths_targets, "_home_targets_ttl", lambda *_a, **_k: 3600.0)
    paths.is_sensitive_resolved_path(str(fake_home / ".kiro" / "agents" / "agent-0.json"))
    root_resolutions.clear()
    assert loop(fake_home) == 10
    # Each target list built on the way resolves once more under its build lock, and a
    # caller may judge its own folder before the loop; ten files would make ten or more.
    assert 1 <= len(root_resolutions) <= 5


def test_a_spec_to_clean_is_screened_again_outside_the_walk(fake_home, monkeypatch) -> None:
    """The bookkeeping pass writes, and no write happens inside a walk."""
    from kiro_crew import agent, agent_state

    path = fake_home / ".kiro" / "agents" / "old.json"
    path.write_text(json.dumps({"name": "old", "model_managed": True}), encoding="utf-8")
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: path.parent)
    walks: list[bool] = []
    written: list[tuple[Path, dict]] = []
    real_screen = agent._spec_path_is_safe

    def screen(*args) -> bool:
        walks.append(_kept_twice())
        return real_screen(*args)

    def write(target: Path, data: dict) -> None:
        walks.append(_kept_twice())
        written.append((target, data))

    monkeypatch.setattr(agent, "_spec_path_is_safe", screen)
    monkeypatch.setattr(agent, "_atomic_json_write", write)
    monkeypatch.setattr(agent_state, "lift_and_strip_bookkeeping", _strip_only)
    assert agent.migrate_agent_specs() == 1
    assert walks == [True, False, False]  # looked for in the walk, then read and written
    assert written == [(path, {"name": "old"})]


def _strip_only(data: dict, _name: str) -> None:
    data.pop("model_managed", None)


def test_the_rebuild_as_a_whole_is_no_walk() -> None:
    """A walk is one loop that only reads. The rebuild also settles grants and writes."""
    from kiro_crew.slack.gateway_runtime import spec_boot

    assert "one_walk" not in Path(spec_boot.__file__).read_text(encoding="utf-8")


def test_the_folder_facts_read_each_spec_once(fake_home, root_resolutions, monkeypatch) -> None:
    from kiro_crew import agent_discovery

    reads: list[str] = []
    real = agent_discovery.read_agent_spec_strict

    def counted(path, **kwargs):
        reads.append(Path(path).name)
        return real(path, **kwargs)

    monkeypatch.setattr(agent_discovery, "read_agent_spec_strict", counted)
    _folder_facts(fake_home)
    assert sorted(reads) == sorted({f"agent-{i}.json" for i in range(10)})


# ── an app's protected record path, without resolving its folder again ──────────


def _old_record_path(kind: str, name: str, suffix: str) -> Path:
    from kiro_crew import member_records

    root = member_records.records_dir(kind).resolve()
    target = (root / f"{name}{suffix}").resolve()
    if target.parent != root:
        raise ValueError("escapes")
    return target


@given(
    shape=st.sampled_from(["missing", "file", "dir", "inner-link", "outer-link", "dangling"]),
    name=st.sampled_from(["app-a", "b1", "c-2"]),
)
def test_a_record_path_is_the_one_full_resolution_gives(tmp_path_factory, shape, name):
    with _home_in(tmp_path_factory) as (home, env):
        _record_case(home, env, shape, name)


def _record_case(fake_home: Path, monkeypatch: pytest.MonkeyPatch, shape: str, name: str) -> None:
    from kiro_crew.apps import protected_app_state

    crew = fake_home / ".kiro" / "crew"
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    kind = protected_app_state.APP_DISABLED_KIND
    folder = crew / "member-records" / kind
    folder.mkdir(parents=True, exist_ok=True)
    record = folder / name
    if shape == "file":
        record.write_text("1\n", encoding="utf-8")
    elif shape == "dir":
        record.mkdir()
    elif shape == "outer-link":
        make_dir_link(record, fake_home / "work")
    elif shape == "dangling":
        _dangling_dir_link(record, fake_home / "missing")
    elif shape == "inner-link":
        assume(_symlinks_work(fake_home))  # a link to a file; the other shapes still answer
        (folder / "other").write_text("1\n", encoding="utf-8")
        os.symlink(folder / "other", record)

    def outcome(read):
        try:
            return read(kind, name, "")
        except ValueError:
            return ValueError

    assert outcome(protected_app_state._record_path) == outcome(_old_record_path)


def test_the_named_records_folder_is_the_resolved_one(fake_home, monkeypatch) -> None:
    from kiro_crew import member_records

    monkeypatch.setenv("KIROCREW_HOME", str(fake_home / ".kiro" / "crew"))
    for kind in member_records.RECORD_KINDS:
        named = member_records.named_records_dir(kind)
        assert named.resolve() == member_records.records_dir(kind).resolve()
    with pytest.raises(ValueError):
        member_records.named_records_dir("no-such-kind")


def test_a_record_that_is_no_link_is_looked_at_and_not_resolved(fake_home, monkeypatch) -> None:
    from kiro_crew.apps import protected_app_state

    monkeypatch.setenv("KIROCREW_HOME", str(fake_home / ".kiro" / "crew"))
    kind = protected_app_state.APP_DISABLED_KIND
    folder = fake_home / ".kiro" / "crew" / "member-records" / kind
    folder.mkdir(parents=True)
    (folder / "app-a").write_text("1", encoding="utf-8")  # the other two are not there
    resolved: list[str] = []
    real = Path.resolve

    def counted(self, *args, **kwargs):
        if fake_home in self.parents and self.name in (kind, "app-a", "app-b", "app-c"):
            resolved.append(self.name)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", counted)
    with gate_walk.one_walk():
        for name in ("app-a", "app-b", "app-c"):
            protected_app_state._record_path(kind, name, "")
    assert resolved == [kind]  # the folder, once for the walk


def test_a_listing_of_ten_apps_resolves_each_shared_folder_once(app_home, monkeypatch) -> None:
    from kiro_crew import member_records
    from kiro_crew.apps import execution, manager

    for index in range(10):
        name = f"listed-{index}"
        root = manager.app_dir(name)
        root.mkdir(parents=True)
        manifest = {"name": name, "version": "1.0.0", "displayName": name, "description": "d"}
        (root / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
        record = {"name": name, "enabled": True, "approvedGrantsStored": True}
        (root / manager.INSTALLED_META_FILENAME).write_text(json.dumps(record), encoding="utf-8")
    manager.detect_orphaned_builtins()  # a scan of its own, kept for the process
    kinds: list[str] = []
    real_resolve = Path.resolve

    def counted(self, *args, **kwargs):
        if app_home in self.parents and self.name in member_records.RECORD_KINDS:
            kinds.append(self.name)
        return real_resolve(self, *args, **kwargs)

    sources: list[tuple[Path, ...]] = []
    real_sources = execution._resolved_sources
    monkeypatch.setattr(Path, "resolve", counted)
    monkeypatch.setattr(
        execution, "_resolved_sources", lambda named: sources.append(named) or real_sources(named)
    )
    listed = [row["name"] for row in manager.list_apps() if row["name"].startswith("listed-")]
    assert len(listed) == 10
    assert kinds and max(kinds.count(kind) for kind in kinds) <= 2, kinds
    assert len(sources) <= 2


# ── the shipped apps' sources, resolved once per walk ───────────────────────────


def test_an_edition_composed_during_a_walk_counts_from_then_on(tmp_path, monkeypatch) -> None:
    from kiro_crew import platform
    from kiro_crew.apps import execution

    core, edition = tmp_path / "core", tmp_path / "edition"
    core.mkdir()
    edition.mkdir()
    monkeypatch.setattr(execution, "_BUILTINS_DIR", core)
    context = types.SimpleNamespace(
        apps_loader=types.SimpleNamespace(manifest_sources=lambda: [edition])
    )

    def composing():
        raise RuntimeError("still composing")

    resolved: list[tuple[Path, ...]] = []
    real = execution._resolved_sources
    monkeypatch.setattr(
        execution, "_resolved_sources", lambda named: resolved.append(named) or real(named)
    )
    with gate_walk.one_walk():
        monkeypatch.setattr(platform, "current_context", composing)
        assert execution._builtin_manifest_sources() == (core.resolve(),)
        monkeypatch.setattr(platform, "current_context", lambda: context)
        both = (core.resolve(), edition.resolve())
        assert execution._builtin_manifest_sources() == both
        assert execution._builtin_manifest_sources() == both
    assert resolved == [(core,), (core, edition)]


# ── the audit log's last byte, read only when another writer may have moved it ──


def test_own_appends_read_no_tail_and_a_foreign_fragment_still_gets_its_line(tmp_path):
    from kiro_crew.sel import SecurityEventLog

    log = SecurityEventLog(base_dir=tmp_path, sync=True)
    reads: list[bool] = []
    real = SecurityEventLog._ends_without_newline

    def counted(self):
        reads.append(True)
        return real(self)

    log._ends_without_newline = types.MethodType(counted, log)  # type: ignore[method-assign]
    log.log(_make_event(event_id="e0"))
    first = len(reads)
    log.log(_make_event(event_id="e1"))
    log.log(_make_event(event_id="e2"))
    assert len(reads) == first  # the log is as this instance's own appends left it
    path = tmp_path / "security_events.jsonl"
    with open(path, "ab") as stream:
        stream.write(b'{"torn": ')
    log.log(_make_event(event_id="e3"))
    assert len(reads) == first + 1
    lines = [line.rstrip(b"\r") for line in path.read_bytes().split(b"\n")]
    assert lines[-2].startswith(b"{") and b"e3" in lines[-2]
    assert any(line == b'{"torn": ' for line in lines)
    total, valid = log.verify_integrity()
    assert valid == 4 and total - valid == 1


def test_a_last_byte_changed_in_place_is_noticed(tmp_path) -> None:
    """The size stays, so the write time tells; the next record keeps its own line."""
    from kiro_crew.sel import SecurityEventLog

    log = SecurityEventLog(base_dir=tmp_path, sync=True)
    log.log(_make_event(event_id="e0"))
    path = tmp_path / "security_events.jsonl"
    before = path.stat()
    with open(path, "r+b") as stream:
        stream.seek(-1, os.SEEK_END)
        stream.write(b" ")
    # A write time of its own, years from the one the append left: a volume that stores
    # coarse stamps tells the two apart as well.
    os.utime(path, ns=(before.st_atime_ns, 1_700_000_000 * 10**9))
    log.log(_make_event(event_id="e1"))
    assert log.verify_integrity() == (2, 2)


# ── one change's events: one write, one sync, the same lines ─────────────────────


def _instance_log(directory: Path):
    from kiro_crew.dashboard.crew_api_instance_events import InstanceLog

    return InstanceLog(directory=directory, clock=lambda: 1_700_000_000.0)


def _stream_lines(directory: Path) -> list[dict]:
    from kiro_crew.dashboard.crew_api_instance_events import OWNER_STREAM

    text = (directory / f"{OWNER_STREAM}.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def _without_ids(lines: list[dict]) -> list[dict]:
    return [{k: v for k, v in line.items() if k != "event_id"} for line in lines]


def _written(directory: Path, prior: bool, events: list, together: bool) -> tuple[list, int]:
    """The stream after *events*, one by one or *together*, and the syncs that took."""
    from kiro_crew.dashboard.crew_api_instance_events import CHAT_CREATED

    log = _instance_log(directory)
    if prior:  # a line this process wrote before, so the next ones are added in place
        log.announce(CHAT_CREATED, None, chat="chat_x", status="idle")
    syncs: list[int] = []
    real, mine = os.fsync, threading.get_ident()

    def _sync(fd: int) -> None:
        if threading.get_ident() == mine:  # another thread may sync a file of its own
            syncs.append(fd)
        real(fd)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "fsync", _sync)
        if together:
            log.announce_all(events, None)
        else:
            for kind, data in events:
                log.announce(kind, None, **data)
    return _stream_lines(directory), len(syncs)


@given(chats=st.integers(min_value=1, max_value=7), prior=st.booleans())
def test_events_written_together_are_the_lines_written_one_by_one(tmp_path_factory, chats, prior):
    from kiro_crew.dashboard.crew_api_instance_events import CHAT_CREATED

    events = [(CHAT_CREATED, {"chat": f"chat_{i}", "status": "idle"}) for i in range(chats)]
    apart, _ = _written(tmp_path_factory.mktemp("one"), prior, events, together=False)
    joined, syncs = _written(tmp_path_factory.mktemp("all"), prior, events, together=True)
    _, one_sync = _written(tmp_path_factory.mktemp("single"), prior, events[:1], together=True)
    assert _without_ids(joined) == _without_ids(apart)
    assert [line["seq"] for line in joined] == list(range(1, len(joined) + 1))
    assert syncs == one_sync  # the sync count does not grow with the events


def test_a_chat_list_reports_its_opened_chats_in_groups(monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_chat_list_events as events

    written: list[list[str]] = []
    monkeypatch.setattr(
        events, "_write_all", lambda lines, keys: written.append([d["chat"] for _k, d in lines])
    )
    monkeypatch.setattr(events, "_readers", lambda: events._Readers(keys=("o",), untitled=set()))
    chats = [f"chat_{i}" for i in range(events._OPENED_TOGETHER * 2 + 3)]
    rows = {chat: {name: None for name in events.WATCHED} | {"status": "idle"} for chat in chats}
    monkeypatch.setattr(events, "_build", lambda *_a: dict(rows))
    monkeypatch.setattr(events, "_load_book", lambda: None)
    book = events._Book()
    events._compare(book, "", [], {})
    assert [chat for group in written for chat in group] == chats
    assert [len(group) for group in written] == [events._OPENED_TOGETHER] * 2 + [3]
    assert set(book.rows or {}) == set(chats) and not book.held


# ── the empty-folder pass looks at folders only ──────────────────────────────────


def test_the_empty_folder_pass_removes_exactly_what_it_did(tmp_path, monkeypatch) -> None:
    from kiro_crew import session_pid

    sessions = tmp_path / "sessions"
    (sessions / "empty").mkdir(parents=True)
    (sessions / "full").mkdir()
    (sessions / "full" / "a").write_text("x", encoding="utf-8")
    (sessions / "chat.jsonl").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(session_pid, "config_dir", lambda: tmp_path)
    for name in (
        "_cleanup_orphaned_mcp_servers",
        "_prune_stale_session_pid_files",
        "_prune_stale_session_token_files",
    ):
        monkeypatch.setattr(session_pid, name, lambda *a, **k: 0)
    monkeypatch.setattr(session_pid, "_sweep_pid_entries", lambda *a, **k: (0, [], None))
    looked_at: list[str] = []
    with monkeypatch.context() as during:
        for look in ("is_dir", "stat"):
            real = getattr(Path, look)

            def _look(self, *args, _real=real, **kwargs):
                if self.parent == sessions:
                    looked_at.append(self.name)
                return _real(self, *args, **kwargs)

            during.setattr(Path, look, _look)
        session_pid.cleanup_orphaned_sessions()
    assert "empty" in looked_at and "chat.jsonl" not in looked_at
    assert sorted(p.name for p in sessions.iterdir()) == ["chat.jsonl", "full"]
    assert stat.S_ISREG((sessions / "chat.jsonl").stat().st_mode)


def test_an_answer_is_computed_once_per_walk_and_folder(tmp_path) -> None:
    made: list[int] = []
    folder = tmp_path / "above" / "folder"
    folder.mkdir(parents=True)

    def ask() -> int:
        return gate_walk.walk_answer("k", [str(folder)], lambda: made.append(1) or len(made))

    assert (ask(), ask()) == (1, 2)
    with gate_walk.one_walk():
        assert ask() == ask() == 3
        rename_with_retry(folder, tmp_path / "moved")
        assert ask() == ask() == 4  # absent now, below the same folder
        rename_with_retry(folder.parent, tmp_path / "above-moved")
        folder.parent.mkdir()
        assert ask() == ask() == 5  # still absent, below another one
        folder.mkdir()
        assert ask() == ask() == 6
    assert ask() == 7
