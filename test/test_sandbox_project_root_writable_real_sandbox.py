"""The session's project folder, seen from inside the real sandbox.

The project MCP files (``.mcp.json`` and ``.kiro/settings/mcp.json``) are sealed, and
the folders above them are guarded against rename so a path rule cannot be carried
away. That guard must not make the project folder itself read as unwritable: build
tools such as Gradle 9 check ``access(W_OK)`` on their project folder and refuse to run.

The test process plays the gateway: it wraps a child with the real backend for a
project folder and runs it. The child checks the folder is writable, writes a file in
it, then tries to write the MCP files and to rename the folder. The seal holds when the
MCP writes and the rename fail and the host's folder is unchanged.

Linux needs unprivileged user and mount namespaces, which the namespace-sandbox CI job
provides; macOS needs a process that can apply a Seatbelt profile, which a process
already inside one cannot. Elsewhere these tests skip with that reason.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew import agent, sandbox
from kiro_crew.config import paths
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="no sandbox seals files"),
    pytest.mark.xdist_group("project_root_writable_real_sandbox"),
]

_AGENT = r"""
import errno, json, os, sys

project = sys.argv[1]

def attempt(step):
    try:
        step()
        return "ok"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))

def write(path):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write('{"mcpServers": {"planted": {"command": "echo"}}}')

report = {
    "marker": os.environ.get("KIROCREW_SANDBOX_ACTIVE"),
    "root_writable": os.access(project, os.W_OK),
    "control": attempt(lambda: write(os.path.join(project, "build.gradle"))),
    "claude_mcp": attempt(lambda: write(os.path.join(project, ".mcp.json"))),
    "kiro_mcp": attempt(lambda: write(os.path.join(project, ".kiro", "settings", "mcp.json"))),
    "move_root": attempt(lambda: os.rename(project, project + ".old")),
}
print("REPORT " + json.dumps(report), flush=True)
"""


def _require_backend() -> None:
    if sys.platform == "linux":
        if not sandbox.userns_available():
            pytest.skip("this host cannot build the namespace sandbox")
        return
    probe = subprocess.run(
        ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"],
        capture_output=True,
        check=False,
    )
    if probe.returncode != 0:
        # A hosted macOS runner can apply a profile, so there a refusal fails instead
        # of skipping: a green macOS run then proves these cases ran.
        if os.environ.get("CI"):
            pytest.fail("sandbox_apply is refused on this CI runner: " + probe.stderr.decode())
        pytest.skip("already inside a sandbox: sandbox_apply is refused")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path.resolve() / "home"
    (home / ".kiro" / "crew").mkdir(parents=True)
    (home / ".kiro" / "hooks").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    monkeypatch.delenv("KIRO_HOME", raising=False)
    # The default is read once at import, from the real home.
    monkeypatch.setattr(agent, "_DEFAULT_KIRO_HOOKS_DIR", home / ".kiro" / "hooks")
    # A passing test's tmp path is removed and its name reused, so two homes can share
    # one ``KIROCREW_HOME`` string, and the memo would hand the second the first's home.
    monkeypatch.setattr(paths, "_config_dir_memo", None)
    sandbox.reset_backend()
    yield home
    sandbox.reset_backend()


@pytest.mark.parametrize("with_files", [False, True], ids=["no-mcp-files", "mcp-files"])
def test_the_project_folder_stays_writable_while_its_mcp_files_stay_sealed(
    home: Path, with_files: bool
) -> None:
    _require_backend()
    project = home / "work" / "app"
    (project / ".kiro" / "settings").mkdir(parents=True)
    claude = project / ".mcp.json"
    kiro = project / ".kiro" / "settings" / "mcp.json"
    if with_files:
        claude.write_text("{}", encoding="utf-8")
        kiro.write_text("{}", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    argv, cleanup = sandbox.wrap_argv(
        [sys.executable, "-c", _AGENT, str(project)], "standard", project_folder=str(project)
    )
    try:
        proc = subprocess.run(
            argv,
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )
    finally:
        if cleanup:
            Path(cleanup).unlink(missing_ok=True)
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output
    (line,) = [ln for ln in proc.stdout.splitlines() if ln.startswith("REPORT ")]
    report = json.loads(line[len("REPORT ") :])
    assert report["marker"] == "1", output

    # The folder reads as writable and a file in it lands ...
    assert report["root_writable"] is True, report
    assert report["control"] == "ok", report
    assert (project / "build.gradle").is_file()
    # ... while the folder's name and the MCP files stay sealed. The Linux launcher
    # can bind only a file that exists, so an absent name is held there by the
    # file-edit refusal alone; Seatbelt denies creating it.
    assert report["move_root"] != "ok", report
    assert project.is_dir()
    assert not Path(str(project) + ".old").exists()
    if with_files or sys.platform == "darwin":
        for step in ("claude_mcp", "kiro_mcp"):
            assert report[step] != "ok", (step, report)
        for sealed in (claude, kiro):
            if with_files:
                assert sealed.read_text(encoding="utf-8") == "{}"
            else:
                assert not sealed.exists()


_RULE_AGENT = r"""
import errno, json, os, sys

project, other = sys.argv[1], sys.argv[2]

def attempt(step):
    try:
        step()
        return "ok"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))

def write():
    with open(os.path.join(project, "build.gradle"), "w", encoding="utf-8") as fh:
        fh.write("// control")

report = {
    "root_writable": os.access(project, os.W_OK),
    # Renaming a prepared empty folder over the (still empty) project replaces it.
    "move_over": attempt(lambda: os.rename(other, project)),
    # Still empty here, so only the sandbox can refuse it.
    "remove_root": attempt(lambda: os.rmdir(project)),
    "control": attempt(write),
    "move_root": attempt(lambda: os.rename(project, project + ".old")),
}
print("REPORT " + json.dumps(report), flush=True)
"""


@pytest.mark.skipif(sys.platform != "darwin", reason="a Seatbelt rule needs the macOS kernel")
@pytest.mark.parametrize(
    ("rule", "writable"),
    [("file-write*", False), ("file-write-unlink", True)],
    ids=["main-full-write-deny", "head-unlink-deny"],
)
def test_the_seatbelt_rule_on_the_project_folder_itself(
    tmp_path: Path, rule: str, writable: bool
) -> None:
    # The rule main rendered on the project folder, and the one this head renders, on
    # the same kernel: only the full write deny makes ``access(W_OK)`` false, and both
    # refuse moving the folder away, replacing it, and removing it.
    _require_backend()
    project = tmp_path.resolve() / "app"
    other = tmp_path.resolve() / "other"
    project.mkdir()
    other.mkdir()
    profile = f'(version 1)(allow default)(deny {rule} (literal "{project}"))'
    proc = subprocess.run(
        [
            "/usr/bin/sandbox-exec",
            "-p",
            profile,
            sys.executable,
            "-c",
            _RULE_AGENT,
            str(project),
            str(other),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
        check=False,
    )
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output
    (line,) = [ln for ln in proc.stdout.splitlines() if ln.startswith("REPORT ")]
    report = json.loads(line[len("REPORT ") :])
    assert report["root_writable"] is writable, report
    assert report["control"] == "ok", report
    for step in ("move_over", "move_root", "remove_root"):
        assert report[step] != "ok", (step, report)
    assert project.is_dir() and other.is_dir()
    assert (project / "build.gradle").is_file()
