"""Create or upgrade the Strands project's Python environment from the dashboard.

The Strands CLI runs Kiro Crew's gate module with ``<crew home>/pi-gate/strands/.venv``
(:func:`~kiro_crew.acp.harness.strands.strands_project_dir`). Without this module the
operator creates that environment by hand from the command the install probe prints;
this is the same two steps, run by the gateway:

1. ``python -m venv``, with the gateway's own interpreter. An existing environment
   whose ``pyvenv.cfg`` names a Python below :data:`STRANDS_PYTHON_FLOOR` is
   recreated (``--clear``), since pip refuses strands-harness there.
2. ``pip install`` of every pinned requirement, optionally from one ``https`` package
   index (``pip -i``; a mirror, for a host that cannot reach PyPI).

The same job upgrades the environment after a pin bump: pip moves each package to the
pinned release. The Strands CLI itself stays a printed ``npm i -g`` command.

Packaged builds strip ``ensurepip``, so the environment is created without pip and
the gateway's own pip installs pip into its ``site-packages`` (``pip --target``)
whenever the gateway has one; otherwise the environment gets its own pip from
``ensurepip``. Every install then runs the environment's own pip, one process per
step, so a timed-out step leaves no second installer writing the environment.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from kiro_crew.acp.harness.strands import (
    _STRANDS_PYTHON_REQUIREMENTS,
    STRANDS_PYTHON_FLOOR,
    _site_packages,
    strands_dist_releases,
    strands_project_dir,
    strands_python,
    strands_python_env_issue,
    strands_venv_base_missing,
    strands_venv_too_old,
)
from kiro_crew.browser_harness import install as harness_install
from kiro_crew.browser_harness import venv_links

#: The longest one step may run. pip on a slow mirror fetches ~100 MB of wheels.
_STEP_TIMEOUT_S = 900
#: How much of a failed step's output the error carries: the last lines, each capped.
_TAIL_LINES = 12
_TAIL_LINE_CHARS = 300
_MAX_INDEX_URL_CHARS = 2048


class StrandsPythonEnvError(Exception):
    """The environment could not be created or installed. The text is the remedy.

    *code* names a known cause the dashboard words as one step to take:
    ``no_release`` (the package index has no pinned release), ``unreachable`` (the
    index could not be reached), ``timeout``, or ``""`` for any other failure.
    """

    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code


#: pip's words for each known cause, matched in its output.
_PIP_CAUSES = (
    ("no_release", ("No matching distribution found", "Could not find a version that satisfies")),
    (
        "unreachable",
        (
            "Failed to establish a new connection",
            "Name or service not known",
            "Temporary failure in name resolution",
            "Max retries exceeded",
            "SSLError",
            "ProxyError",
        ),
    ),
)


def _pip_cause(output: str) -> str:
    for code, needles in _PIP_CAUSES:
        if any(needle in output for needle in needles):
            return code
    return ""


def index_url_issue(url: str) -> str:
    """Why *url* cannot be passed to pip as ``-i``, or ``""``.

    ``https`` with a host, and no user name or password: the URL is written to the
    gateway log and the audit record, so it must not carry a credential.
    """
    if len(url) > _MAX_INDEX_URL_CHARS or any(ch.isspace() or ord(ch) < 32 for ch in url):
        return "the package index URL must be one https URL"
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return "the package index URL must be one https URL"
    if parts.scheme != "https" or not host:
        return "the package index URL must start with https:// and name a host"
    if parts.username is not None or parts.password is not None:
        return "the package index URL must not carry a user name or password"
    return ""


def _pin(requirement: str) -> tuple[str, str]:
    """``(distribution name, pinned release)`` of *requirement*; ``""`` when unpinned."""
    spec, _, release = requirement.partition("==")
    return spec.split("[", 1)[0].strip(), release.strip()


def strands_python_env_packages(project_dir: str) -> list[dict[str, Any]]:
    """Each pinned requirement with the releases the environment's metadata names.

    File reads only. ``installed`` is empty when the package is absent or its
    metadata is unreadable.
    """
    sites = _site_packages(project_dir)
    rows = []
    for requirement in _STRANDS_PYTHON_REQUIREMENTS:
        name, pinned = _pin(requirement)
        if pinned:
            rows.append(
                {
                    "name": name,
                    "pinned": pinned,
                    "installed": sorted(strands_dist_releases(sites, name)),
                }
            )
    return rows


def strands_python_env_behind(packages: list[dict[str, Any]]) -> bool:
    """Whether a pinned package is installed at another release than the pin.

    The harness-release rule of ``strands_python_env_issue``: a release read and found
    different, never an unreadable one. Re-running the install moves it to the pin.
    """
    return any(row["installed"] and row["pinned"] not in row["installed"] for row in packages)


def strands_python_env_status() -> dict[str, Any]:
    """The environment's path, readiness, pinned packages and whether one is behind.

    File reads only (the project directory is created on the way, as the install
    probe does). Never raises.
    """
    try:
        project_dir = strands_project_dir()
    except Exception as exc:  # noqa: BLE001 -- reported, never raised
        return {"venv": "", "issue": str(exc), "packages": [], "behind": False}
    packages = strands_python_env_packages(project_dir)
    return {
        "venv": os.path.join(project_dir, ".venv"),
        # Why a session cannot run on the environment, "" when it can: the install
        # probe's own reading.
        "issue": strands_python_env_issue(project_dir),
        "packages": packages,
        # Kiro Crew moved a pin and this environment has not followed; the install
        # job moves it.
        "behind": strands_python_env_behind(packages),
    }


def _tail(output: str) -> str:
    lines = [line.rstrip()[:_TAIL_LINE_CHARS] for line in output.splitlines() if line.strip()]
    return "\n".join(lines[-_TAIL_LINES:])


def _run(argv: list[str], what: str, cwd: str) -> None:
    """One step through the browser-harness installer's own runner.

    That runner is the hardened one this job shares: ``-I`` argv, a Crew-owned cwd,
    :func:`~kiro_crew.browser_harness.install._child_env` (no ``PYTHON*`` or
    ``PIP_*`` variable, no pip config file, so a ``pip.conf`` an agent wrote cannot
    pick pip's interpreter), and the whole process tree stopped and reaped on
    timeout, also through a Windows venv launcher.
    """
    try:
        done = harness_install._run(argv, _STEP_TIMEOUT_S, cwd=Path(cwd))
    except subprocess.TimeoutExpired as exc:
        raise StrandsPythonEnvError(
            f"{what} did not finish in {_STEP_TIMEOUT_S // 60} minutes. Check the network "
            "or try a package index closer to this host.",
            "timeout",
        ) from exc
    except OSError as exc:
        raise StrandsPythonEnvError(f"{what} could not start: {exc}") from exc
    if done.returncode != 0:
        output = (done.stdout or "") + (done.stderr or "")
        raise StrandsPythonEnvError(
            f"{what} failed (exit {done.returncode}):\n{_tail(output)}", _pip_cause(output)
        )


def _interpreter_version() -> tuple[int, int]:
    return sys.version_info[0], sys.version_info[1]


def _gateway_has_pip(cwd: str) -> bool:
    """Whether an isolated child of the gateway's interpreter can import pip."""
    try:
        return harness_install._has_module(
            "pip", lambda argv, timeout: harness_install._run(argv, timeout, cwd=Path(cwd))
        )
    except harness_install.InstallError:
        return False


def _starts(python: str, cwd: str) -> bool:
    """Whether *python* runs ``import sys`` and exits 0, through the shared runner."""
    try:
        done = harness_install._run(
            [*_isolated(python), "-c", "import sys"],
            harness_install._VENV_TIMEOUT_SECS,
            cwd=Path(cwd),
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return done.returncode == 0


def _isolated(python: str) -> list[str]:
    """*python* in isolated mode (``-I``): no working directory, script directory,
    ``PYTHON*`` variable or user site on ``sys.path``, so ``-m venv`` and ``-m pip``
    resolve the interpreter's own modules and never a ``venv.py`` or ``pip.py`` an
    agent wrote where the gateway was started."""
    return [python, "-I"]


def install_strands_python_env(index_url: str = "") -> str:
    """Create the project environment if needed and install the pins into it.

    Returns the environment's path. Raises :class:`StrandsPythonEnvError` with the
    remedy. Blocking: minutes on a cold cache.
    """
    issue = index_url_issue(index_url) if index_url else ""
    if issue:
        raise StrandsPythonEnvError(issue)
    found = _interpreter_version()
    if found < STRANDS_PYTHON_FLOOR:
        need = ".".join(str(part) for part in STRANDS_PYTHON_FLOOR)
        raise StrandsPythonEnvError(
            f"Kiro Crew runs on Python {found[0]}.{found[1]}; strands-harness needs {need} "
            "or newer. Create the environment by hand with a newer Python."
        )
    try:
        project_dir = strands_project_dir()
    except Exception as exc:  # noqa: BLE001 -- the refusal text is the remedy
        raise StrandsPythonEnvError(str(exc)) from exc
    venv = os.path.join(project_dir, ".venv")
    python = strands_python(project_dir)
    own_pip = _gateway_has_pip(project_dir)
    too_old = strands_venv_too_old(project_dir) is not None
    # On a data home without symlinks, a copied interpreter cut short by a full disk is
    # still a file beside a valid ``pyvenv.cfg``: it counts only once it starts.
    broken = strands_venv_base_missing(project_dir) or (
        venv_links.copied_interpreter(Path(venv))
        and venv_links.refuses_symlinks(Path(venv))
        and not _starts(python, project_dir)
    )
    if too_old or broken or not os.path.isfile(python):
        # Made anew always (``--clear``, or its linkless form on a data home without
        # symlinks): an old environment (too old, an interpreter link that dangles, or a
        # copied interpreter whose base Python was removed) is replaced, never patched.
        argv = [*_isolated(sys.executable), *venv_links.fresh_venv_args(Path(venv))]
        if own_pip:
            argv.append("--without-pip")
        _run([*argv, venv], "Creating the Python environment", project_dir)
    # Every step runs in the Crew-owned project directory, in isolated mode.
    install = ["install", "--disable-pip-version-check", "--no-input"]
    if index_url:
        install += ["--index-url", index_url]
    sites = _site_packages(project_dir)
    if not any((site / "pip").is_dir() for site in sites):
        if not own_pip or not sites:
            raise StrandsPythonEnvError(
                f"The Python environment at {venv} has no pip, and Kiro Crew's Python "
                "has none to give it. Delete it and press Set up again."
            )
        # The environment's own pip, so the ``-m pip install`` command a refused
        # session prints works in it too.
        _run(
            [*_isolated(sys.executable), "-m", "pip", *install, "--target", str(sites[0]), "pip"],
            "Installing pip into the Python environment",
            project_dir,
        )
    _run(
        [*_isolated(python), "-m", "pip", *install, *_STRANDS_PYTHON_REQUIREMENTS],
        "Installing the Strands Python packages",
        project_dir,
    )
    return venv
