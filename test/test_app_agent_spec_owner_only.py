"""An app agent's spec, its template record and a copy of the spec are written for their
owner only, and a file a pass leaves in place is not touched."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from app_bridges_helpers import _stub_venv_probe  # noqa: F401
from app_bridges_helpers import _make_app_source, app_env_fixture  # noqa: F401

from kiro_crew import atomic_write as atomic_write_mod
from kiro_crew.apps import agent_copies, bridges
from kiro_crew.apps.manager import APP_MANIFEST_FILENAME
from kiro_crew.apps.manifest import AppManifest

pytestmark = pytest.mark.skipif(os.name == "nt", reason="a mode is no access control on Windows")


def _state(path: Path) -> tuple[int, int, int, int, bytes]:
    st = path.stat()
    return (st.st_mode & 0o777, st.st_ino, st.st_ctime_ns, st.st_mtime_ns, path.read_bytes())


def _widen(*files: Path) -> list[tuple[int, int, int, int, bytes]]:
    """Each file at 0644, as a write at the umask mode left it; the state it then has."""
    for path in files:
        path.chmod(0o644)
    return [_state(path) for path in files]


def test_spec_and_record_are_written_owner_only(app_env, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(atomic_write_mod, "_default_mode", 0o644)  # as under umask 022
    src = _make_app_source(tmp_path)
    manifest = AppManifest.from_dict(json.loads((src / APP_MANIFEST_FILENAME).read_text()))
    spec = app_env["kiro_agents"] / "test-app--my-agent.json"
    files = [spec, spec.with_suffix(".template")]

    def register(text: str) -> list[int]:
        template = {"name": "my-agent", "description": text}
        (src / "agents" / "my-agent.json").write_text(json.dumps(template))
        assert bridges._register_agents("test-app", manifest, src) == ["test-app/my-agent"]
        return [_state(path)[0] for path in files]

    assert register("one") == [0o600, 0o600]  # a first write
    wide = _widen(*files)
    register("one")  # the same bytes: both files are left in place, untouched
    assert [_state(path) for path in files] == wide
    assert register("two") == [0o600, 0o600]  # a changed payload replaces both
    assert spec.read_bytes() != wide[0][4]


def test_the_written_mode_is_never_wider_than_the_umasks(app_env, tmp_path, monkeypatch) -> None:
    """So the next pass reads the file it wrote as unchanged, whatever the umask."""
    monkeypatch.setattr(atomic_write_mod, "_default_mode", 0o400)  # as under umask 277
    src = _make_app_source(tmp_path)
    manifest = AppManifest.from_dict(json.loads((src / APP_MANIFEST_FILENAME).read_text()))
    spec = app_env["kiro_agents"] / "test-app--my-agent.json"
    assert bridges._register_agents("test-app", manifest, src) == ["test-app/my-agent"]
    first = _state(spec)
    assert first[0] == 0o400
    assert bridges._register_agents("test-app", manifest, src) == ["test-app/my-agent"]
    assert _state(spec) == first


def test_inside_the_data_home_the_mode_stays_the_data_homes(app_env, tmp_path, monkeypatch) -> None:
    """There a write with no mode is 0600 whatever the umask, and so is this one."""
    monkeypatch.setattr(atomic_write_mod, "_default_mode", 0o400)  # as under umask 277
    inside = app_env["home"] / "own-agents"
    inside.mkdir()
    monkeypatch.setattr(bridges, "KIRO_AGENTS_DIR", inside)
    src = _make_app_source(tmp_path)
    manifest = AppManifest.from_dict(json.loads((src / APP_MANIFEST_FILENAME).read_text()))
    assert bridges._register_agents("test-app", manifest, src) == ["test-app/my-agent"]
    assert _state(inside / "test-app--my-agent.json")[0] == 0o600


def test_a_copy_of_a_spec_is_written_owner_only(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(atomic_write_mod, "_default_mode", 0o644)  # as under umask 022
    spec = tmp_path / "app--agent.json"
    spec.write_text('{"name": "agent"}')
    copy = agent_copies.copy_path(spec)
    agent_copies.save(spec, None, install="one")
    assert _state(copy)[0] == 0o600
    (wide,) = _widen(copy)
    agent_copies.save(spec, None, install="one")  # the same text: the copy is left in place
    assert agent_copies.read_copy(copy).text == '{"name": "agent"}'
    assert _state(copy) == wide
    agent_copies.move_to_install(agent_copies.read_copy(copy), install="two")
    assert _state(copy)[0] == 0o600 and agent_copies.read_copy(copy).install == "two"
