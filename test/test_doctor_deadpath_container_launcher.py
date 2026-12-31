"""Doctor's dead-path walk must not stat the args ``docker run`` hands its container.

``docker run -i --rm --mount ... mcp/filesystem /projects`` is the published way to
run the reference filesystem server: ``/projects`` is the container's folder, never
the host's, yet doctor called it dead, asked for a rebuild and exited 1 on every
run. A host-side option value (``--env-file``) is still checked.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew import doctor_deadpath as dp
from kiro_crew.agent_files import AGENT_FILENAME


@pytest.fixture
def agents_dir(monkeypatch, tmp_path: Path) -> Path:
    d = tmp_path / "agents"
    d.mkdir()
    monkeypatch.setattr(dp, "KIRO_AGENTS_DIR", d)
    return d


@pytest.fixture
def rebuilds(monkeypatch) -> list[None]:
    """One entry per rebuild doctor asks for; the specs stay as written, as the real one copies them."""
    calls: list[None] = []
    monkeypatch.setattr("kiro_crew.agent.rebuild_agent_config", lambda *a, **k: calls.append(None))
    return calls


@pytest.fixture
def user_mcp_file(tmp_path: Path, monkeypatch) -> Path:
    """The person's own ``~/.kiro/settings/mcp.json``, which the rebuild copies servers from."""
    from kiro_crew import agent as agent_mod

    path = tmp_path / "settings" / "mcp.json"
    path.parent.mkdir()
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", path)
    return path


def _write_spec(path: Path, servers: dict) -> Path:
    path.write_text(json.dumps({"name": path.stem, "mcpServers": servers}), encoding="utf-8")
    return path


def _filesystem_server(command: str, tmp_path: Path) -> tuple[dict, str]:
    """The reference filesystem server in its published Docker form, and its in-container folder."""
    # Absolute on this host and absent, as a container-side folder is.
    in_container = str(tmp_path / "projects")
    host_folder = tmp_path / "Desktop"
    host_folder.mkdir(exist_ok=True)
    mount = f"type=bind,src={host_folder},dst={in_container}/Desktop"
    args = ["run", "-i", "--rm", "--mount", mount, "mcp/filesystem", in_container]
    return {"command": command, "args": args}, in_container


@pytest.mark.usefixtures("user_mcp_file")
@pytest.mark.parametrize("command", ["docker", "podman", "docker.exe", "DOCKER"])
def test_a_container_folder_is_not_a_dead_path_and_doctor_stays_green(
    agents_dir: Path, tmp_path: Path, rebuilds: list[None], command: str, capsys
) -> None:
    server, in_container = _filesystem_server(command, tmp_path)
    _write_spec(agents_dir / AGENT_FILENAME, {"filesystem": server})

    issues: list[str] = []
    dp.doctor_dead_paths(issues)

    out = capsys.readouterr().out
    assert in_container not in out
    assert "✅ all agent spec paths resolve" in out
    assert issues == [], out
    assert rebuilds == [], "a healthy spec must not ask for a rebuild on every doctor run"


def test_the_user_file_keeps_only_its_real_dead_path(
    agents_dir: Path, tmp_path: Path, rebuilds: list[None], user_mcp_file: Path, capsys
) -> None:
    server, in_container = _filesystem_server("docker", tmp_path)
    dead_script = str(tmp_path / "removed" / "notes.js")
    servers = {"filesystem": server, "notes": {"command": "node", "args": [dead_script]}}
    user_mcp_file.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    _write_spec(agents_dir / AGENT_FILENAME, servers)

    issues: list[str] = []
    dp.doctor_dead_paths(issues)

    out = capsys.readouterr().out
    shown = dp._home_relative(user_mcp_file)
    assert f"{shown}: ❌ sets a path that no longer exists" in out
    assert f"notes.args[0]: {dead_script}" in out
    assert in_container not in out
    assert issues == [f"missing MCP server path in {shown}"]


@pytest.mark.parametrize(
    ("command", "args", "read"),
    [
        # A container run: of the args before the image, only host-side values are read.
        ("docker", ["run", "-i", "--rm", "-w", "{c}", "--env-file", "{h}", "img", "{c}"], ["{h}"]),
        # A literal: on Windows {c} has a drive colon, and a -v value with a colon is read.
        ("podman", ["run", "-it", "-e", "K", "-v", "/data", "--env-file", "{h}", "img"], ["{h}"]),
        ("docker", ["container", "run", "--env-file", "{h}", "img", "{c}"], ["{h}"]),
        ("docker", ["run", "--pull=always", "--entrypoint", "{c}", "img", "{c}"], []),
        (r"C:\Docker\docker.EXE", ["run", "--env-file", "{h}", "img", "{c}"], ["{h}"]),
        # An option the tables do not name (guessing its width could take the first
        # --env-file's value for the image and hide the second), a non-string, no image.
        ("docker", ["run", "--no-hc", "--env-file", "{h}", "--env-file", "{g}"], ["{h}", "{g}"]),
        ("docker", ["run", "--env-file", 7, "img", "{c}"], ["{c}"]),
        ("docker", ["run", "-i", "", "{c}"], ["{c}"]),
        # Launch lines the skip leaves as they were.
        ("nerdctl", ["run", "-i", "--rm", "img", "{c}"], ["{c}"]),
        ("sudo", ["docker", "run", "-i", "--rm", "img", "{c}"], ["{c}"]),
        ("docker", ["exec", "-i", "fs", "{c}"], ["{c}"]),
        ("docker", ["--context", "remote", "run", "-i", "img", "{c}"], ["{c}"]),
        ("kubectl", ["exec", "-i", "fs", "--", "{c}"], ["{c}"]),
        ("ssh", ["build-box", "{c}"], ["{c}"]),
        # Never read: one shell string, and a bind mount's joined values.
        ("sh", ["-c", "docker run -i --rm img {c}"], []),
        ("docker", ["run", "-v", "{t}:/p", "--mount", "type=bind,src={t},dst=/p", "img"], []),
    ],
)
def test_which_args_are_read(tmp_path: Path, command: str, args: list, read: list) -> None:
    # {h} and {g} are gone host files, {c} a container folder, {t} a real host folder.
    gone = tmp_path / "gone"
    names = {"h": gone / "a.env", "g": gone / "b.env", "c": tmp_path / "projects", "t": tmp_path}
    args = [a.format(**names) if isinstance(a, str) else a for a in args]

    rows = dp.server_path_rows({"mcpServers": {"srv": {"command": command, "args": args}}})

    found = sorted((int(where[5:-1]), path) for _, where, path in rows if where != "command")
    assert [path for _, path in found] == [r.format(**names) for r in read]


def test_no_spec_but_a_marked_side_chat_copy_becomes_removable(
    agents_dir: Path, tmp_path: Path, user_mcp_file: Path
) -> None:
    """The read-only spec repair removes only the side chat's marked copy, never these."""
    from kiro_crew.dashboard.side_readonly_spec import remove_stale_readonly_spec

    server, in_container = _filesystem_server("docker", tmp_path)
    dead_env_file = str(tmp_path / "gone" / ".env")
    server["args"][1:1] = ["--env-file", dead_env_file]
    servers = {"filesystem": server}
    user_mcp_file.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    managed = _write_spec(agents_dir / AGENT_FILENAME, servers)
    # Named like a derived copy but without the owner marker: another tool's, or the person's.
    look_alike = _write_spec(agents_dir / "kirocrew--readonly.json", servers)
    files = (user_mcp_file, managed, look_alike)
    before = [p.read_bytes() for p in files]

    report = dp.check_dead_paths(repair=lambda: None)

    assert [p.read_bytes() for p in files] == before
    assert remove_stale_readonly_spec(look_alike) == "refused"
    assert look_alike.read_bytes() == before[2]
    dead = {(r.spec, d.where, d.path) for r in report.results for d in r.dead}
    assert dead == {(spec.name, "args[2]", dead_env_file) for spec in (managed, look_alike)}
    assert in_container not in {path for _, _, path in dead}
