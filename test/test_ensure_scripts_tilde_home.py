"""``ensure-node.sh`` and ``ensure-python.sh`` expand a leading ``~`` in ``KIROCREW_HOME``.

The product expands it (``config.paths``), and ``install.sh`` and ``cli.sh`` expand
it before any read. A quoted ``KIROCREW_HOME='~/crew'`` reaches these scripts
unexpanded, so without the same expansion their markers land in a folder literally
named ``~`` under the working directory, where the product never reads them.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

REPO_ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX shell scripts")

_TOOLS = (
    "bash", "sh", "uname", "grep", "dirname", "mkdir", "ls", "sed", "sort", "cut",
    "mktemp", "rm", "ln",
)  # fmt: skip
# Linked when the host has them: ensure-node.sh bounds its probe with timeout, or
# with perl where there is no timeout (stock macOS); ensure-python.sh uses neither.
_OPTIONAL_TOOLS = ("timeout", "perl")


def _tool_dir(tmp_path: Path) -> Path:
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in _TOOLS:
        real = shutil.which(name)
        if real is None:
            pytest.skip(f"{name} not available")
        (tools / name).symlink_to(real)
    for name in _OPTIONAL_TOOLS:
        real = shutil.which(name)
        if real is not None:
            (tools / name).symlink_to(real)
    return tools


def _run(
    script: str, tmp_path: Path, path: str, data_home: str = "~/crew", *, home_set: bool = True
) -> tuple[Path, Path]:
    home = tmp_path / "home"
    home.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    scratch = tmp_path / "tmp"  # the venv probe's mktemp lands here, not in the system tmp
    scratch.mkdir()
    result = subprocess.run(
        ["bash", str(REPO_ROOT / script)],
        cwd=work,
        env={
            "HOME": str(home) if home_set else "",
            "KIROCREW_HOME": data_home,
            "PATH": path,
            "TMPDIR": str(scratch),
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return home, work


@pytest.mark.parametrize(
    ("data_home", "marker_dir"),
    [
        ("~/crew", "home/crew"),
        ("~", "home"),
        ("ABS", "abs/crew"),
        # With HOME empty the value is left as it is, never rooted at /.
        ("NOHOME", "work/~/crew"),
    ],
)
def test_ensure_node_writes_its_marker_under_the_expanded_home(
    tmp_path: Path, data_home: str, marker_dir: str
) -> None:
    """A leading ``~`` or a bare ``~`` is taken from ``$HOME``; an absolute value is unchanged."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    node = fake_bin / "node"
    node.write_text("#!/bin/sh\necho v24.1.0\n", encoding="utf-8")
    node.chmod(0o755)
    tools = _tool_dir(tmp_path)
    home_set = data_home != "NOHOME"
    if data_home == "ABS":
        data_home = str(tmp_path / "abs" / "crew")
    if not home_set:
        data_home = "~/crew"
    _home, work = _run(
        "ensure-node.sh", tmp_path, f"{fake_bin}:{tools}", data_home, home_set=home_set
    )
    marker = tmp_path / marker_dir / "node-bin-dir"
    assert marker.read_text(encoding="utf-8").strip() == str(fake_bin)
    assert (work / "~").exists() is not home_set


def test_ensure_python_writes_its_marker_under_the_expanded_home(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    # A stub that answers the script's version, path and venv probes, so no real
    # interpreter (or its loader settings) decides whether the script downloads one.
    stub = (
        "#!/bin/sh\n"
        'case "$*" in\n'
        "  *version_info*) echo 3.12.4 ;;\n"
        '  *realpath*) echo "$0" ;;\n'
        '  "-m venv --without-pip "*) mkdir -p "$4/bin" && ln -s "$0" "$4/bin/python" ;;\n'
        "esac\n"
        "exit 0\n"
    )
    for name in ("python3.13", "python3.12", "python3", "python"):
        (fake_bin / name).write_text(stub, encoding="utf-8")
        (fake_bin / name).chmod(0o755)
    # Only the stubs and the shell tools: no host interpreter, mise or download tool.
    tools = _tool_dir(tmp_path)
    home, work = _run("ensure-python.sh", tmp_path, os.pathsep.join([str(fake_bin), str(tools)]))
    assert (home / "crew" / "python-bin").read_text(encoding="utf-8").strip()
    assert not (work / "~").exists()


@pytest.mark.parametrize("reader", ["Makefile", "setup.sh", "cloud-install.sh"])
def test_every_marker_reader_expands_the_home_first(reader: str) -> None:
    """The scripts above write the markers under the expanded home, so each reader
    of a marker expands a leading ``~`` too, or it looks in ``<cwd>/~``."""
    text = (REPO_ROOT / reader).read_text(encoding="utf-8")
    reads = text.count("KIROCREW_HOME:-$$HOME/.kiro/crew}/") + text.count(
        "KIROCREW_HOME:-$HOME/.kiro/crew}/"
    )
    assert reads, f"{reader} no longer reads a marker; update this test"
    expansions = text.count("KIROCREW_HOME#?}")
    assert expansions >= (reads if reader == "Makefile" else 1)
