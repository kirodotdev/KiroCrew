"""Under the real sandbox: an app agent has no ssh-agent socket and writes only where allowed.

The app declares ``agentWritableDirs`` and ``agentHomeMasks``. A session bound to its
agent is resolved through the launch tail's resolver with ``agent.sandbox`` ``off`` and
wrapped with the real backend. Its child:

* cannot reach the gateway's ssh-agent socket by name or by its environment;
* cannot write the home folder, ``/tmp`` or ``/var/tmp``, and can write its working
  folder and the listed cache folder;
* builds and tests a small sample project in its working folder (byte-compile, pytest,
  a git commit), all green.

A session not bound to an app writes where it did before. Linux only: the namespace
backend needs unprivileged user and mount namespaces, which the namespace-sandbox CI job
provides.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import sandbox
from kiro_crew.apps import agent_home_masks, agent_launch
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.platform.interfaces import SpawnIdentity
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.skipif(not sys.platform.startswith("linux"), reason="namespace sandbox only"),
    pytest.mark.xdist_group("app_home_masks_real_sandbox"),
]

# argv: work, cache, socket path, probe name. Prints what it could write and reach.
_CHILD = r"""
import json, os, socket, subprocess, sys
work, cache, sock_path, probe = sys.argv[1:5]
home = os.environ["HOME"]
out = {"env_socket": [n for n in ("SSH_AUTH_SOCK", "SSH_AGENT_PID", "GPG_AGENT_INFO") if n in os.environ]}
def write(name, path):
    try:
        with open(path, "w") as fh:
            fh.write("x")
        out[name] = "wrote"
    except OSError as exc:
        out[name] = "errno:%d" % exc.errno
write("home", os.path.join(home, probe))
write("tmp", os.path.join("/tmp", probe))
write("var_tmp", os.path.join("/var/tmp", probe))
write("work", os.path.join(work, probe))
write("cache", os.path.join(cache, probe))
write("scratch", os.path.join(sys.argv[5], probe))
try:
    s = socket.socket(socket.AF_UNIX)
    s.connect(sock_path)
    out["socket"] = "connected"
except OSError as exc:
    out["socket"] = "errno:%d" % exc.errno
env = dict(os.environ, TMPDIR=os.path.join(work, ".tmp"), PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
os.makedirs(env["TMPDIR"], exist_ok=True)
steps = [
    [sys.executable, "-m", "compileall", "-q", "pkg"],
    [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-c", "pytest.ini", "tests"],
    ["git", "init", "-q"],
    ["git", "add", "-A"],
    ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "build"],
]
out["build"] = []
for argv in steps:
    proc = subprocess.run(argv, cwd=work, env=env, capture_output=True, text=True)
    out["build"].append([argv[-1], proc.returncode, proc.stdout[-300:] + proc.stderr[-300:]])
print(json.dumps(out), flush=True)
"""


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    if not sandbox.userns_available():
        pytest.skip("this host cannot build the namespace sandbox")
    home = (tmp_path / "home").resolve()
    crew = home / ".kiro" / "crew"
    crew.mkdir(parents=True)
    work = home / "work"
    (work / "pkg").mkdir(parents=True)
    (work / "tests").mkdir()
    (work / "pkg" / "__init__.py").write_text("def add(a, b):\n    return a + b\n")
    (work / "tests" / "test_add.py").write_text(
        "import sys, os\nsys.path.insert(0, os.getcwd())\nfrom pkg import add\n\n"
        "def test_add(tmp_path):\n    (tmp_path / 'f').write_text('x')\n    assert add(2, 3) == 5\n"
    )
    (work / "pytest.ini").write_text("[pytest]\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    sandbox.reset_backend()
    yield home
    sandbox.reset_backend()


@pytest.fixture
def agent_socket(short_sock_dir, monkeypatch):
    """A listening stand-in ssh-agent socket the gateway's environment names."""
    folder = short_sock_dir / "ssh-agent-stand-in"
    folder.mkdir()
    path = folder / "agent.1"
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    server.listen(4)
    monkeypatch.setenv("SSH_AUTH_SOCK", str(path))
    monkeypatch.setenv("SSH_AGENT_PID", "1")
    yield path
    server.close()


@pytest.fixture
def app_session(monkeypatch):
    manifest = AppManifest.from_dict(
        {
            "name": "demo",
            "version": "1.0.0",
            "agentHomeMasks": {"hide": [".ssh"]},
            "agentWritableDirs": [".cache/tool"],
        }
    )
    monkeypatch.setattr(agent_home_masks, "_registration_manifest", lambda app: manifest)
    agent_launch.bind_session_app_agent("app-sess", "demo", "builder")
    yield "app-sess"
    agent_launch.unbind_session_app_agent("app-sess")


def _run(home: Path, session: str, sock: Path) -> tuple[str, dict, str]:
    from kiro_crew.acp.launch_app_masks import app_agent_env, resolve_app_home_masks

    work = home / "work"
    masks = resolve_app_home_masks(
        SpawnIdentity(session_key=session), "off", project_folder=str(work)
    )
    probe = f"kc-app-write-probe-{uuid.uuid4().hex}"
    # The session's own scratch folder, a private window into the masked scratch root,
    # as the launch tail hands every agent its TMPDIR.
    scratch = home / ".kiro" / "crew" / "scratch" / "app-sess-window"
    scratch.mkdir(parents=True, exist_ok=True)
    child = [sys.executable, "-c", _CHILD, str(work), str(home / ".cache" / "tool"), str(sock)]
    argv, cleanup = sandbox.wrap_argv(
        [*child, probe, str(scratch)],
        masks.mode,
        extra_hidden_dirs=masks.hidden_dirs,
        extra_private_dirs=(str(scratch),),
        **masks.wrap_options(),
    )
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    # The launch tail's own environment step for the agent (``app_agent_env``).
    asyncio.run(app_agent_env(SimpleNamespace(_scratch_dir=None), env, masks))
    try:
        proc = subprocess.run(
            argv,
            cwd=home,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
            check=False,
        )
    finally:
        if cleanup:
            Path(cleanup).unlink(missing_ok=True)
        for leftover in (Path("/tmp") / probe, Path("/var/tmp") / probe):
            leftover.unlink(missing_ok=True)
    assert proc.returncode == 0, proc.stderr
    return masks.mode, json.loads(proc.stdout.strip().splitlines()[-1]), probe


def test_an_app_agent_writes_only_where_its_app_allows(home, agent_socket, app_session) -> None:
    (home / ".cache" / "tool").mkdir(parents=True, exist_ok=True)
    mode, seen, probe = _run(home, app_session, agent_socket)
    assert mode == "standard"
    assert seen["env_socket"] == [], seen
    assert seen["socket"] != "connected", seen
    for outside in ("home", "tmp", "var_tmp"):
        assert seen[outside] != "wrote", (outside, seen)
    assert seen["work"] == "wrote" and seen["cache"] == "wrote", seen
    assert seen["scratch"] == "wrote", seen
    assert [step[:2] for step in seen["build"]] == [
        ["pkg", 0],
        ["tests", 0],
        ["-q", 0],
        ["-A", 0],
        ["build", 0],
    ], seen["build"]
    assert not (home / probe).exists()
    assert (home / "work" / probe).read_text() == "x"


def test_a_session_not_bound_to_an_app_writes_as_before(home, agent_socket, app_session) -> None:
    (home / ".cache" / "tool").mkdir(parents=True, exist_ok=True)
    mode, seen, probe = _run(home, "other-sess", agent_socket)
    assert mode == "off"
    assert seen["socket"] == "connected", seen
    for place in ("home", "tmp", "var_tmp", "work", "cache", "scratch"):
        assert seen[place] == "wrote", (place, seen)
    (home / probe).unlink()
