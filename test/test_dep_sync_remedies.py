"""The step a dep-sync failure names has to be one that can work in its case.

A Python floor above the venv's interpreter is refused, and pip refuses a
reinstall into that venv for the same reason, so the remedy is a new venv. The
dependency-only sync runs while a process holds the venv's console script, and a
reinstall run then deletes the editable ``.pth`` before it fails on that script,
so a timed-out sync says to stop the gateway first.
"""

from __future__ import annotations

import shlex
import subprocess
import sys
from unittest.mock import patch

import pytest

from kiro_crew import dep_sync

_HERE = sys.version_info[:3]
_ABOVE = f"{_HERE[0]}.{_HERE[1] + 1}"
_BOUND = 300


@pytest.fixture
def checkout(tmp_path):
    repo = tmp_path / "check out"
    repo.mkdir()
    (repo / "setup.cfg").write_text(
        "[options]\npython_requires = >=3.10\ninstall_requires =\n    aiohttp>=3.9\n",
        encoding="utf-8",
    )
    return repo, tmp_path / "v env" / "bin" / "python"


def _run(fn, repo, py, *, floor, locked=(), pip=None, bound=_BOUND):
    messages: list[tuple[str, bool]] = []

    def no_pip(argv, **kwargs):
        raise AssertionError(f"pip must not start: {argv}")

    with (
        patch.object(dep_sync, "venv_not_mapped_to", return_value=None),
        patch.object(dep_sync, "installed_package_origin", return_value="<stub>"),
        patch.object(dep_sync, "requires_python", return_value=floor),
        patch.object(dep_sync, "interpreter_version", return_value=_HERE),
        patch.object(dep_sync, "locked_console_scripts", return_value=list(locked)),
        patch.object(dep_sync.subprocess, "run", side_effect=pip or no_pip),
    ):
        rc = fn(repo, py, lambda m, e: messages.append((m, e)), timeout=bound)
    return rc, [m for m, error in messages if error]


_EXCLUSIVE = f">{_HERE[0]}.{_HERE[1]}.{_HERE[2]}"


@pytest.mark.parametrize("locked", [(), ("kirocrew.exe",)], ids=["reinstall", "held-script"])
@pytest.mark.parametrize("spec", [f">={_ABOVE}", _EXCLUSIVE], ids=["next-minor", "exclusive"])
@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_a_floor_refusal_names_a_venv_rebuild_not_the_reinstall_pip_refuses(
    checkout, locked, spec, platform
):
    repo, py = checkout
    with patch.object(sys, "platform", platform):
        rc, errors = _run(dep_sync.sync_or_reinstall, repo, py, floor=spec, locked=locked)

    assert rc == dep_sync.REFUSED
    [refusal] = errors
    assert f"requires Python {spec} " in refusal
    # The declared spec itself goes to uv, quoted for the shell the person pastes into.
    quote = (lambda s: f'"{s}"') if platform == "win32" else shlex.quote
    assert refusal.endswith(
        "No dependency was installed. Stop the gateway and rebuild that venv on a "
        f"supported interpreter (e.g. `uv venv --python {quote(spec)} --seed "
        f"{quote(str(py.parent.parent))}` then `{quote(str(py))} -m pip "
        f"install -e {quote(str(repo))}`)."
    )
    assert "finish the sync" not in refusal


def test_a_met_floor_still_reaches_pip(checkout):
    repo, py = checkout
    with pytest.raises(AssertionError, match="pip must not start"):
        _run(dep_sync.sync, repo, py, floor=f">={_HERE[0]}.{_HERE[1]}")


def _pip_times_out(argv, *, timeout, **kwargs):
    raise subprocess.TimeoutExpired(cmd=argv, timeout=timeout)


def test_a_timed_out_sync_says_to_stop_the_gateway_before_the_reinstall(checkout):
    repo, py = checkout
    rc, errors = _run(
        dep_sync.sync_or_reinstall,
        repo,
        py,
        floor=">=3.10",
        locked=("kirocrew.exe",),
        pip=_pip_times_out,
    )

    assert rc == 1
    assert errors == [
        f"dep-sync: installing the declared requirements exceeded {_BOUND}s and was stopped, "
        "so the set may be partially installed. Stop the gateway and finish the sync "
        f'from a terminal: "{py}" -m pip install -e "{repo}"'
    ]


def test_the_reinstall_branch_timeout_line_is_unchanged(checkout):
    repo, py = checkout
    rc, errors = _run(dep_sync.sync_or_reinstall, repo, py, floor=">=3.10", pip=_pip_times_out)

    assert rc == 1
    assert errors == [f"dep-sync: pip install -e timed out after {_BOUND}s"]
