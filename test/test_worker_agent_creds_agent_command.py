"""The ``kirocrew-worker`` load bracket and the two spellings of the ``creds-agent`` command.

Two writers put a ``creds-agent`` entry in the default spec. One names the launcher
by its bare name, the other by the full path of the same program, so the entry's
``command`` flips between two spellings of one binary. Across a worker load that is
not a change, and the session goes on. Every other difference still ends it: a
name that finds another binary, a name that finds nothing, any other server, any
other field. The mirror itself still follows the default's spelling exactly.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from worker_agent_helpers import _accepting_kiro_cli  # noqa: F401
from worker_agent_helpers import _DEFAULT_SPEC_ON_DISK

from kiro_crew import agent
from kiro_crew.agent_files import AGENT_FILENAME, WORKER_AGENT_FILENAME
from kiro_crew.testing.links import make_dir_link

#: The launcher's bare name. Every test sets PATH itself, so the host's PATH never answers.
_BARE = "fake-creds-launcher"
#: The file ``shutil.which`` finds for that name: Windows needs a PATHEXT suffix.
_FILE = _BARE + (".cmd" if os.name == "nt" else "")


def _launcher(directory: Path, body: str = "one") -> str:
    """A fake executable named :data:`_FILE` in *directory*; returns its full path."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / _FILE
    path.write_text(f"rem {body}\n" if os.name == "nt" else f"#!/bin/sh\n# {body}\n")
    path.chmod(0o755)
    return str(path)


def _spec(
    command: Any,
    *,
    server: str = "creds-agent",
    args: list[str] | None = None,
    description: str = "",
    env: dict[str, str] | None = None,
) -> str:
    """A default spec with one launcher entry. *description* is a key the worker does not
    mirror: it changes the file, and so its identity, without changing the surface."""
    spec: dict[str, Any] = json.loads(json.dumps(_DEFAULT_SPEC_ON_DISK))
    spec["mcpServers"][server] = {
        "command": command,
        "args": ["mcp", "start-server"] if args is None else args,
    }
    if env is not None:
        spec["mcpServers"][server]["env"] = env
    if description:
        spec["description"] = description
    return json.dumps(spec)


def _path_is(monkeypatch, *directories: Path) -> None:
    """Make PATH exactly *directories*, in order, so the test chooses what a name finds."""
    monkeypatch.setenv("PATH", os.pathsep.join(str(d) for d in directories))


def _load_spanning(tmp_path: Path, monkeypatch, before: str, after: str):
    """The gate passes on *before*, then the default becomes *after* before the load ends."""
    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: agents)
    default = agents / AGENT_FILENAME
    default.write_text(before, encoding="utf-8")
    agent._install_worker_agent()
    snap = agent.require_fresh_derived_spec("kirocrew-worker", None)
    assert snap is not None
    default.write_text(after, encoding="utf-8")
    # The two documents differ in length, so the identity moves even inside one mtime
    # tick and the verdict falls to the fingerprint.
    assert agent.default_spec_identity() != snap.identity
    return snap


@pytest.mark.parametrize("first", ["bare", "full"])
def test_the_bare_name_and_the_full_path_of_one_binary_are_one_command(
    tmp_path, monkeypatch, first
):
    """The production failure: the gate passes, the other writer respells the launcher,
    and the post-load check ends a worker whose spec still starts the same program."""
    full = _launcher(tmp_path / "bin")
    _path_is(monkeypatch, tmp_path / "bin")
    before, after = (_BARE, full) if first == "bare" else (full, _BARE)

    snap = _load_spanning(tmp_path, monkeypatch, _spec(before), _spec(after))

    agent.require_unchanged_derived_spec(snap)


@pytest.mark.parametrize("first", ["bare", "full"])
def test_a_launcher_only_the_child_path_finds_is_one_command(tmp_path, monkeypatch, first):
    """The gateway's own PATH lacks the launcher's dir (a Dock-launched app), but the
    kiro-cli child gets the well-known user dirs and starts the bare name from there.
    The bare name is read on that same search path, so the flip is no change."""
    home = tmp_path / "home"
    full = _launcher(home / ".local" / "bin")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    _path_is(monkeypatch, tmp_path / "empty")
    before, after = (_BARE, full) if first == "bare" else (full, _BARE)

    snap = _load_spanning(tmp_path, monkeypatch, _spec(before), _spec(after))

    try:
        agent.require_unchanged_derived_spec(snap)
    except agent.DerivedSpecStale as exc:
        pytest.fail(f"the respelling ended the load: {exc}")


def test_a_link_to_the_same_binary_is_the_same_command(tmp_path, monkeypatch):
    """A path through a link names the file the link leads to, so it is no change either."""
    _launcher(tmp_path / "real")
    make_dir_link(tmp_path / "link", tmp_path / "real")
    _path_is(monkeypatch, tmp_path / "real")
    through_link = str(tmp_path / "link" / _FILE)

    snap = _load_spanning(tmp_path, monkeypatch, _spec(_BARE), _spec(through_link))

    agent.require_unchanged_derived_spec(snap)


def test_a_bare_name_that_finds_another_binary_ends_the_load(tmp_path, monkeypatch):
    """Same name, different file: PATH puts another program ahead of the one the full
    path names. That is a different command, however alike the two spellings look."""
    full = _launcher(tmp_path / "bin", "one")
    _launcher(tmp_path / "shadow", "two")
    _path_is(monkeypatch, tmp_path / "shadow", tmp_path / "bin")

    snap = _load_spanning(tmp_path, monkeypatch, _spec(full), _spec(_BARE))

    with pytest.raises(agent.DerivedSpecStale):
        agent.require_unchanged_derived_spec(snap)


def test_a_bare_name_that_finds_nothing_ends_the_load(tmp_path, monkeypatch):
    """Nothing on PATH answers to the name, so nothing says the two are one binary."""
    full = _launcher(tmp_path / "off-path")
    _path_is(monkeypatch, tmp_path / "empty")

    snap = _load_spanning(tmp_path, monkeypatch, _spec(full), _spec(_BARE))

    with pytest.raises(agent.DerivedSpecStale):
        agent.require_unchanged_derived_spec(snap)


def test_a_full_path_that_names_no_file_ends_the_load(tmp_path, monkeypatch):
    """The name resolves, the path does not: an unresolved spelling equals only itself."""
    _launcher(tmp_path / "bin")
    _path_is(monkeypatch, tmp_path / "bin")
    missing = str(tmp_path / "gone" / _FILE)

    snap = _load_spanning(tmp_path, monkeypatch, _spec(_BARE), _spec(missing))

    with pytest.raises(agent.DerivedSpecStale):
        agent.require_unchanged_derived_spec(snap)


def test_a_path_that_named_no_file_at_the_gate_is_not_the_file_it_names_later(
    tmp_path, monkeypatch
):
    """Both spellings must name the file when each is read. A path that named nothing at
    the gate was never checked, so a name that later resolves to that very path is a
    change."""
    home = Path(os.path.realpath(tmp_path)) / "bin"
    _path_is(monkeypatch, home)
    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: agents)
    default = agents / AGENT_FILENAME
    default.write_text(_spec(str(home / _FILE)), encoding="utf-8")
    agent._install_worker_agent()
    snap = agent.require_fresh_derived_spec("kirocrew-worker", None)
    assert snap is not None

    assert _launcher(home) == os.path.realpath(home / _FILE)
    default.write_text(_spec(_BARE), encoding="utf-8")

    with pytest.raises(agent.DerivedSpecStale):
        agent.require_unchanged_derived_spec(snap)


def test_a_name_found_through_a_relative_path_entry_is_not_a_file(tmp_path, monkeypatch):
    """A relative PATH entry answers from the working directory, and the agent has its
    own. A name found that way is not resolved, so the flip is a change."""
    full = _launcher(tmp_path / "bin")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", "bin")

    snap = _load_spanning(tmp_path, monkeypatch, _spec(_BARE), _spec(full))

    with pytest.raises(agent.DerivedSpecStale):
        agent.require_unchanged_derived_spec(snap)


def test_an_entry_that_sets_its_own_path_is_compared_as_written(tmp_path, monkeypatch):
    """An entry whose ``env`` sets ``PATH`` is started against that path, and it may pick
    another program than this lookup finds. So the two spellings are not read as one
    file, though here they are one."""
    full = _launcher(tmp_path / "bin")
    _path_is(monkeypatch, tmp_path / "bin")
    own = {"Path": str(tmp_path / "elsewhere")}

    snap = _load_spanning(tmp_path, monkeypatch, _spec(_BARE, env=own), _spec(full, env=own))

    with pytest.raises(agent.DerivedSpecStale):
        agent.require_unchanged_derived_spec(snap)


def test_a_command_written_as_a_mapping_is_never_a_file(tmp_path, monkeypatch):
    """Only a string is looked up. A spec that writes the real path inside a mapping has
    not named a file, so a bare name that resolves to that path is still a change."""
    full = _launcher(tmp_path / "bin")
    _path_is(monkeypatch, tmp_path / "bin")
    mapping = {"binary": os.path.realpath(full)}

    snap = _load_spanning(tmp_path, monkeypatch, _spec(mapping), _spec(_BARE))

    with pytest.raises(agent.DerivedSpecStale):
        agent.require_unchanged_derived_spec(snap)


def test_an_unchanged_command_passes_whatever_its_file_does(tmp_path, monkeypatch):
    """The spec as written is still the first comparison. A command whose text did not
    change passes even when its file went away during the load, as it always has."""
    full = _launcher(tmp_path / "bin")
    _path_is(monkeypatch, tmp_path / "bin")

    snap = _load_spanning(tmp_path, monkeypatch, _spec(full), _spec(full, description="rewritten"))
    Path(full).unlink()

    agent.require_unchanged_derived_spec(snap)


def test_any_other_server_with_the_same_flip_ends_the_load(tmp_path, monkeypatch):
    """Only the ``creds-agent`` entry is read this way. Every other server's command is
    compared as written, even when both spellings are one binary."""
    full = _launcher(tmp_path / "bin")
    _path_is(monkeypatch, tmp_path / "bin")

    snap = _load_spanning(
        tmp_path, monkeypatch, _spec(_BARE, server="other"), _spec(full, server="other")
    )

    with pytest.raises(agent.DerivedSpecStale):
        agent.require_unchanged_derived_spec(snap)


def test_the_same_binary_with_other_arguments_ends_the_load(tmp_path, monkeypatch):
    """Only ``command`` is read as a file. The rest of the entry still counts as written."""
    full = _launcher(tmp_path / "bin")
    _path_is(monkeypatch, tmp_path / "bin")

    snap = _load_spanning(tmp_path, monkeypatch, _spec(_BARE), _spec(full, args=["mcp", "other"]))

    with pytest.raises(agent.DerivedSpecStale):
        agent.require_unchanged_derived_spec(snap)


def test_the_mirror_still_follows_the_spelling_of_the_default(tmp_path, monkeypatch):
    """The two spellings are equal ACROSS A LOAD only. The mirror check stays exact, so
    the next spawn re-derives and the worker starts on the spelling the default has now:
    a default pinned to a full path never leaves a worker on the bare name."""
    full = _launcher(tmp_path / "bin")
    _path_is(monkeypatch, tmp_path / "bin")
    snap = _load_spanning(tmp_path, monkeypatch, _spec(_BARE), _spec(full))
    agents = agent.kiro_agents_dir_path()
    mirror = agents / WORKER_AGENT_FILENAME
    assert (
        json.loads(mirror.read_text(encoding="utf-8"))["mcpServers"]["creds-agent"]["command"]
        == _BARE
    )

    (agents / AGENT_FILENAME).write_text(_spec(_BARE), encoding="utf-8")
    bare_fingerprint = agent.default_spec_fingerprint()
    (agents / AGENT_FILENAME).write_text(_spec(full), encoding="utf-8")
    assert agent.default_spec_fingerprint() != bare_fingerprint

    again = agent.require_fresh_derived_spec("kirocrew-worker", None)
    assert again is not None
    assert (
        json.loads(mirror.read_text(encoding="utf-8"))["mcpServers"]["creds-agent"]["command"]
        == full
    )
    assert again.spec is not None
    assert again.spec["mcpServers"]["creds-agent"]["command"] == full
    # The snapshot keeps both readings: the spec as written, which moved, and the file
    # the command names, which did not.
    assert again.fingerprint != snap.fingerprint
    assert again.same_binary is not None
    assert again.same_binary == snap.same_binary
