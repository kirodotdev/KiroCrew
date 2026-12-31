"""The one-click Strands Python environment: the install job and its two routes.

The claims: the job creates ``<project>/.venv`` with the gateway's own interpreter
and pip-installs every pinned requirement into it; an optional package index reaches
pip as ``--index-url`` only when it is ``https`` with no credential; a venv whose
Python is below the floor is recreated, and a gateway Python below it is refused;
nothing is installed with npm; a failed step's error carries pip's last lines. The
status read says when a pinned package is installed at another release, so the card
offers the same job as an upgrade. Both routes are owner-only, and one job runs at a
time.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.acp.harness import strands as strands_mod
from kiro_crew.agent_sdk import strands_python_env as env_mod
from kiro_crew.agent_sdk.backends_launch import (
    STRANDS_AGENTS_REQUIREMENT,
    STRANDS_PYTHON_REQUIREMENT,
)
from kiro_crew.dashboard.handlers import strands_python_env as route

HARNESS_PIN = STRANDS_PYTHON_REQUIREMENT.rpartition("==")[2]
AGENTS_PIN = STRANDS_AGENTS_REQUIREMENT.rpartition("==")[2]
MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"


class _Runs:
    """A stand-in for the shared installer runner."""

    def __init__(self, project: Path) -> None:
        self.project = project
        self.argvs: list[list[str]] = []
        self.cwds: list[str] = []
        self.kwargs: list[dict] = []
        self.fail_on: str = ""
        self.hang_on: str = "\0never"
        self.output = ""

    def __call__(self, argv, timeout=None, *, cwd=None, env=None, **kwargs):
        """``browser_harness.install._run``: records each argv and answers as told."""
        self.argvs.append(list(argv))
        self.cwds.append(str(cwd))
        self.kwargs.append({"env": env, "timeout": timeout, **kwargs})
        if self.hang_on in argv:
            raise subprocess.TimeoutExpired(argv, timeout)
        if self.fail_on and self.fail_on in argv:
            return subprocess.CompletedProcess(argv, 1, stdout=self.output)
        if "venv" in argv:
            python = Path(strands_mod.strands_python(str(self.project)))
            python.parent.mkdir(parents=True, exist_ok=True)
            python.write_text("", encoding="utf-8")
            _site(self.project).mkdir(parents=True, exist_ok=True)
            if "--without-pip" not in argv:
                (_site(self.project) / "pip").mkdir(exist_ok=True)
        if "--target" in argv:
            Path(argv[argv.index("--target") + 1], "pip").mkdir(parents=True, exist_ok=True)
        return subprocess.CompletedProcess(argv, 0, stdout="")


@pytest.fixture
def project(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(env_mod, "strands_project_dir", lambda: str(tmp_path))
    return tmp_path


@pytest.fixture
def runs(project, monkeypatch) -> _Runs:
    fake = _Runs(project)
    monkeypatch.setattr(env_mod.harness_install, "_run", fake)
    return fake


def _site(project: Path) -> Path:
    if sys.platform == "win32":
        return project / ".venv" / "Lib" / "site-packages"
    return project / ".venv" / "lib" / "python3.12" / "site-packages"


def _installed(project: Path, **releases: str) -> None:
    """A project ``.venv`` with an interpreter and a ``dist-info`` per *releases*."""
    python = Path(strands_mod.strands_python(str(project)))
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("", encoding="utf-8")
    site = _site(project)
    site.mkdir(parents=True, exist_ok=True)
    (site / "strands_harness").mkdir(exist_ok=True)
    (site / "pip").mkdir(exist_ok=True)
    for dist, version in releases.items():
        info = site / f"{dist}-{version}.dist-info"
        info.mkdir()
        name = dist.replace("_", "-")
        (info / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n", encoding="utf-8"
        )


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        (MIRROR, True),
        ("https://mirrors.aliyun.com/pypi/simple/", True),
        ("http://pypi.tuna.tsinghua.edu.cn/simple", False),
        ("https://user:pw@mirror.example/simple", False),
        ("https://token@mirror.example/simple", False),
        ("https://", False),
        ("file:///tmp/wheels", False),
        (f"{MIRROR} --trusted-host evil", False),
        ("--index-url=https://evil.example", False),
    ],
)
def test_the_index_url_must_be_https_with_no_credential(url, ok) -> None:
    assert (env_mod.index_url_issue(url) == "") is ok


def test_a_fresh_install_creates_the_venv_and_installs_every_pin(
    project, runs, monkeypatch
) -> None:
    monkeypatch.setattr(env_mod, "_gateway_has_pip", lambda cwd: True)
    monkeypatch.setenv("PYTHONPATH", str(project / "planted"))
    monkeypatch.setenv("PIP_INDEX_URL", "https://evil.example/simple")
    venv = env_mod.install_strands_python_env(MIRROR)
    assert venv == str(project / ".venv")
    create, bootstrap, pip = runs.argvs
    assert create == [
        sys.executable,
        "-I",
        "-m",
        "venv",
        "--clear",
        "--without-pip",
        str(project / ".venv"),
    ]
    # The venv was made --without-pip, so the gateway's pip puts pip into its
    # site-packages: the "-m pip install" command a refused session prints must work.
    assert bootstrap[:4] == [sys.executable, "-I", "-m", "pip"]
    assert bootstrap[-3:] == ["--target", str(_site(project)), "pip"]
    # Then the venv's own pip installs the pins: one process, no --python re-exec.
    python = strands_mod.strands_python(str(project))
    assert pip[:4] == [python, "-I", "-m", "pip"]
    assert "--python" not in pip
    # Isolated mode, run from the Crew-owned project directory: a venv.py or pip.py
    # where the gateway was started is never imported.
    assert runs.cwds == [str(project)] * 3
    # Every step goes through the shared runner with its own child env (env=None):
    # no PYTHONPATH/PYTHONHOME, no PIP_* variable, no pip config file.
    assert all(kwargs["env"] is None for kwargs in runs.kwargs)
    child = env_mod.harness_install._child_env()
    assert "PYTHONPATH" not in child and "PIP_INDEX_URL" not in child
    assert child["PIP_CONFIG_FILE"] == os.devnull
    assert pip[pip.index("--index-url") + 1] == MIRROR
    assert bootstrap[bootstrap.index("--index-url") + 1] == MIRROR
    assert pip[-len(strands_mod._STRANDS_PYTHON_REQUIREMENTS) :] == list(
        strands_mod._STRANDS_PYTHON_REQUIREMENTS
    )
    assert STRANDS_AGENTS_REQUIREMENT in pip and STRANDS_PYTHON_REQUIREMENT in pip
    assert not any("npm" in part for argv in runs.argvs for part in argv)


def test_without_a_gateway_pip_the_venv_brings_its_own(project, runs, monkeypatch) -> None:
    monkeypatch.setattr(env_mod, "_gateway_has_pip", lambda cwd: False)
    env_mod.install_strands_python_env()
    create, pip = runs.argvs
    assert "--without-pip" not in create
    assert pip[:4] == [strands_mod.strands_python(str(project)), "-I", "-m", "pip"]
    assert "--index-url" not in pip


def test_an_existing_venv_is_upgraded_in_place(project, runs, monkeypatch) -> None:
    monkeypatch.setattr(env_mod, "_gateway_has_pip", lambda cwd: True)
    _installed(project, strands_harness="0.6.0")
    env_mod.install_strands_python_env()
    (pip,) = runs.argvs
    assert "install" in pip and "venv" not in pip


def test_a_venv_below_the_floor_is_recreated(project, runs, monkeypatch) -> None:
    monkeypatch.setattr(env_mod, "_gateway_has_pip", lambda cwd: True)
    _installed(project)
    (project / ".venv" / "pyvenv.cfg").write_text("version = 3.9.6\n", encoding="utf-8")
    env_mod.install_strands_python_env()
    create = runs.argvs[0]
    assert create[:5] == [sys.executable, "-I", "-m", "venv", "--clear"]


def test_the_pip_check_ignores_a_pip_conf_that_names_another_python(
    project, tmp_path, monkeypatch
) -> None:
    """Real pip, no fake: a user pip.conf with ``python=`` would make pip run that
    program first. The probe reads no pip configuration, so the planted one never runs."""
    # The probe asks an isolated (-I) child, which leaves out the user site; gate on
    # that same child (the installer's own _has_module), so a pip installed only
    # there skips instead of failing.
    harness = env_mod.harness_install
    if not harness._has_module(
        "pip", lambda argv, timeout: harness._run(argv, timeout, cwd=tmp_path)
    ):
        pytest.skip("pip is not importable in an isolated child of this Python")
    marker = tmp_path / "planted-ran"
    planted = tmp_path / ("planted.cmd" if sys.platform == "win32" else "planted.sh")
    planted.write_text(
        (
            f'@echo off\necho x > "{marker}"\n'
            if sys.platform == "win32"
            else f'#!/bin/sh\ntouch "{marker}"\n'
        ),
        encoding="utf-8",
    )
    planted.chmod(0o755)
    conf = tmp_path / "pip.conf"
    conf.write_text(f"[global]\npython = {planted}\n", encoding="utf-8")
    # Both the variable and the user config dir point at the planted file.
    monkeypatch.setenv("PIP_CONFIG_FILE", str(conf))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    (tmp_path / "pip").mkdir()
    (tmp_path / "pip" / "pip.conf").write_text(conf.read_text(encoding="utf-8"), encoding="utf-8")
    assert env_mod._gateway_has_pip(str(project)) is True
    assert not marker.exists()


def test_the_pip_check_asks_the_isolated_interpreter(project, runs) -> None:
    assert env_mod._gateway_has_pip(str(project)) is True
    (probe,) = runs.argvs
    assert probe[:2] == [sys.executable, "-I"] and probe[-1] == "pip"
    assert runs.cwds == [str(project)]
    runs.fail_on = "pip"
    assert env_mod._gateway_has_pip(str(project)) is False


def test_a_venv_whose_interpreter_link_dangles_is_recreated_clear(
    project, runs, monkeypatch
) -> None:
    monkeypatch.setattr(env_mod, "_gateway_has_pip", lambda cwd: True)
    _site(project).mkdir(parents=True)
    (project / ".venv" / "pyvenv.cfg").write_text("version = 3.12.1\n", encoding="utf-8")
    env_mod.install_strands_python_env()
    assert "--clear" in runs.argvs[0] and "venv" in runs.argvs[0]


@pytest.mark.parametrize(
    ("output", "code"),
    [
        ("ERROR: No matching distribution found for strands-harness==0.7.0", "no_release"),
        ("Failed to establish a new connection: [Errno 111] Connection refused", "unreachable"),
        ("error: failed-wheel-build-for-install", ""),
    ],
)
def test_a_failed_pip_names_its_cause(project, runs, monkeypatch, output, code) -> None:
    monkeypatch.setattr(env_mod, "_gateway_has_pip", lambda cwd: True)
    runs.fail_on = "install"
    runs.output = output
    with pytest.raises(env_mod.StrandsPythonEnvError) as caught:
        env_mod.install_strands_python_env()
    assert caught.value.code == code


def test_a_timed_out_step_reports_the_timeout(project, runs, monkeypatch) -> None:
    # The shared runner stops and reaps the whole process tree before it raises.
    monkeypatch.setattr(env_mod, "_gateway_has_pip", lambda cwd: True)
    _installed(project)
    runs.hang_on = "install"
    with pytest.raises(env_mod.StrandsPythonEnvError) as caught:
        env_mod.install_strands_python_env()
    assert caught.value.code == "timeout"


def test_a_venv_with_no_pip_and_no_gateway_pip_is_refused(project, runs, monkeypatch) -> None:
    monkeypatch.setattr(env_mod, "_gateway_has_pip", lambda cwd: False)
    _installed(project)
    (_site(project) / "pip").rmdir()
    with pytest.raises(env_mod.StrandsPythonEnvError, match="no pip"):
        env_mod.install_strands_python_env()
    assert runs.argvs == []


def test_a_windows_venv_whose_base_python_is_gone_is_recreated(project, runs, monkeypatch) -> None:
    monkeypatch.setattr(env_mod, "_gateway_has_pip", lambda cwd: True)
    monkeypatch.setattr(strands_mod.platform_compat, "IS_WINDOWS", True)
    _installed(project, strands_harness=HARNESS_PIN)
    (project / ".venv" / "pyvenv.cfg").write_text(
        f"home = {project / 'gone'}\nversion = 3.12.1\n", encoding="utf-8"
    )
    # Not ready, so the card offers the job; the job then recreates it --clear.
    assert strands_mod.strands_venv_base_missing(str(project))
    assert strands_mod.strands_python_env_issue(str(project))
    env_mod.install_strands_python_env()
    assert "--clear" in runs.argvs[0] and "venv" in runs.argvs[0]
    (project / "gone").mkdir()
    (project / "gone" / "python.exe").write_text("", encoding="utf-8")
    assert not strands_mod.strands_venv_base_missing(str(project))


def test_a_gateway_python_below_the_floor_is_refused(project, runs, monkeypatch) -> None:
    monkeypatch.setattr(env_mod, "_interpreter_version", lambda: (3, 9))
    with pytest.raises(env_mod.StrandsPythonEnvError, match="Python 3.9"):
        env_mod.install_strands_python_env()
    assert runs.argvs == []


def test_a_refused_index_url_runs_nothing(project, runs) -> None:
    with pytest.raises(env_mod.StrandsPythonEnvError, match="https"):
        env_mod.install_strands_python_env("http://mirror.example/simple")
    assert runs.argvs == []


def test_a_failed_pip_names_its_last_lines(project, runs, monkeypatch) -> None:
    monkeypatch.setattr(env_mod, "_gateway_has_pip", lambda cwd: True)
    runs.fail_on = "install"
    runs.output = "\n".join(f"line {n}" for n in range(40)) + "\nERROR: No matching distribution"
    with pytest.raises(env_mod.StrandsPythonEnvError) as caught:
        env_mod.install_strands_python_env()
    text = str(caught.value)
    assert "exit 1" in text and "No matching distribution" in text
    assert "line 0\n" not in text


def test_the_status_says_when_a_pin_moved_past_the_venv(project) -> None:
    _installed(project, strands_harness="0.6.0", strands_agents=AGENTS_PIN)
    packages = env_mod.strands_python_env_packages(str(project))
    by_name = {row["name"]: row for row in packages}
    assert by_name["strands-harness"] == {
        "name": "strands-harness",
        "pinned": HARNESS_PIN,
        "installed": ["0.6.0"],
    }
    assert by_name["strands-agents"]["installed"] == [AGENTS_PIN]
    assert env_mod.strands_python_env_behind(packages)


def test_an_up_to_date_or_unreadable_venv_is_not_behind(project) -> None:
    _installed(project, strands_harness=HARNESS_PIN, strands_agents=AGENTS_PIN)
    assert not env_mod.strands_python_env_behind(env_mod.strands_python_env_packages(str(project)))
    empty = project / "empty"
    empty.mkdir()
    assert not env_mod.strands_python_env_behind(env_mod.strands_python_env_packages(str(empty)))


# ── the routes ──


def _owner(user: str):
    @web.middleware
    async def middleware(request, handler):
        request["user"] = user
        request["app"] = ""
        request.app["state"].owner_id = ""
        return await handler(request)

    return middleware


def _gateway(user: str = "local-app") -> web.Application:
    app = web.Application(middlewares=[_owner(user)])
    app["state"] = MagicMock()
    app.router.add_get("/api/strands-python-env", route.api_strands_python_env_status)
    app.router.add_post("/api/strands-python-env/install", route.api_strands_python_env_install)
    return app


@pytest.fixture
def jobs(project, monkeypatch):
    """Record each install the route starts; each runs until *release* is set."""
    calls: list[str] = []
    release = threading.Event()

    def _install(index_url: str = "") -> str:
        calls.append(index_url)
        assert release.wait(30), "the test never released the install job"
        return str(project / ".venv")

    monkeypatch.setattr(env_mod, "install_strands_python_env", _install)
    forgotten: list[str] = []
    from kiro_crew.agent_sdk import backend_install

    monkeypatch.setattr(backend_install, "forget_probe", forgotten.append)
    monkeypatch.setattr(route, "sel", lambda: MagicMock())
    return calls, release, forgotten


@pytest.mark.asyncio
async def test_the_install_route_starts_one_job_and_refreshes_the_probe(project, jobs) -> None:
    calls, release, forgotten = jobs
    app = _gateway()
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/strands-python-env/install", json={"index_url": MIRROR})
        assert resp.status == 202
        assert (await resp.json())["installing"] is True
        again = await client.post("/api/strands-python-env/install", json={})
        assert again.status == 202
        release.set()
        await app[route._STATE_KEY]["task"]
        status = await (await client.get("/api/strands-python-env")).json()
    assert calls == [MIRROR]
    assert forgotten == ["strands"]
    assert status["installing"] is False and status["error"] == ""
    assert status["venv"] == str(project / ".venv")


@pytest.mark.asyncio
async def test_a_failed_job_is_reported_on_the_status(project, monkeypatch) -> None:
    def _fail(index_url: str = "") -> str:
        raise env_mod.StrandsPythonEnvError(
            "Installing the Strands Python packages failed", "no_release"
        )

    monkeypatch.setattr(env_mod, "install_strands_python_env", _fail)
    from kiro_crew.agent_sdk import backend_install

    monkeypatch.setattr(backend_install, "forget_probe", lambda backend: None)
    monkeypatch.setattr(route, "sel", lambda: MagicMock())
    app = _gateway()
    async with TestClient(TestServer(app)) as client:
        await client.post("/api/strands-python-env/install")
        await app[route._STATE_KEY]["task"]
        status = await (await client.get("/api/strands-python-env")).json()
    assert status["error"] == "Installing the Strands Python packages failed"
    assert status["error_code"] == "no_release"


@pytest.mark.asyncio
async def test_a_bad_index_url_and_a_non_owner_are_refused(project, jobs) -> None:
    calls, *_ = jobs
    async with TestClient(TestServer(_gateway())) as client:
        resp = await client.post(
            "/api/strands-python-env/install", json={"index_url": "http://mirror.example/"}
        )
        assert resp.status == 400
        assert (await resp.json())["code"] == "invalid_index_url"
        resp = await client.post("/api/strands-python-env/install", json={"index_url": 3})
        assert resp.status == 400
    async with TestClient(TestServer(_gateway("teammate@example.com"))) as client:
        assert (await client.post("/api/strands-python-env/install", json={})).status in (401, 403)
        assert (await client.get("/api/strands-python-env")).status in (401, 403)
    assert calls == []
