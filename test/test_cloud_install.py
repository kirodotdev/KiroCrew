"""Contract tests for the macOS/Linux cloud launcher bootstrap."""

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

CLOUD_INSTALL_SH = Path(__file__).resolve().parents[1] / "cloud-install.sh"
# The system's own, never a version manager's shim from the developer's PATH.
REAL_TOOLS = {
    name: shutil.which(name, path=os.defpath) or ""
    for name in "awk basename bash chmod cp dirname find head ln mkdir rm".split()
}


def test_voice_flag_selects_extra() -> None:
    """``--voice`` must flow through to the editable pip target."""
    script = CLOUD_INSTALL_SH.read_text(encoding="utf-8")

    assert "--voice) WITH_VOICE=1;;" in script
    assert '_pip_target="${REPO_ROOT}[voice]"' in script
    assert 'pip" install -e "$_pip_target"' in script


@pytest.mark.skipif(
    os.name == "nt" or "" in REAL_TOOLS.values(), reason="needs the system's own bash and tools"
)
@pytest.mark.parametrize("has_unzip", [True, False], ids=["installs", "no-aws-command"])
def test_root_without_sudo(tmp_path: Path, has_unzip: bool) -> None:
    """Both installs run directly, and with no ``aws`` at the end the last words say so."""
    if os.statvfs(tmp_path).f_flag & getattr(os, "ST_NOEXEC", 0):  # macOS has no such flag
        pytest.skip("cannot run the stand-ins: the temporary folder is on a noexec mount")
    repo, tools, system = (tmp_path / name for name in ("repo", "tools", "system"))
    pins = Path("packaging/pins/aws-tools.env")
    (repo / pins).parent.mkdir(parents=True)
    tools.mkdir()
    system.mkdir()
    folders = "/usr/sbin:/usr/bin:/sbin:/bin"
    script = CLOUD_INSTALL_SH.read_text(encoding="utf-8")
    assert folders in script
    # Relative, as a space in tmp_path would split the installer's unquoted prefix.
    # Both installs run in a folder beside these two: repo, and mktemp's scratch.
    script = script.replace(folders, "../system:../tools")
    (repo / "cloud-install.sh").write_text(script, encoding="utf-8")
    held = (CLOUD_INSTALL_SH.parent / pins).read_text(encoding="utf-8")
    empty = hashlib.sha256(b"").hexdigest()  # every download below is an empty file
    held = re.sub(r"(?m)^(\w*SHA256\w*)=.*", rf"\g<1>={empty}", held)
    (repo / pins).write_text(held, encoding="utf-8")

    (repo / "scripts").symlink_to(CLOUD_INSTALL_SH.parent / "scripts")

    # The whole PATH: no sudo, and a dpkg of somebody else's in front of the system's own.
    for name, where in REAL_TOOLS.items():
        (tools / name).symlink_to(where)
    stubs = {
        "id": "echo 0",
        "uname": '[ "$1" = -s ] && echo Linux || echo x86_64',
        "curl": ': > "$4"',
        "python3.12": '[ "$2" != venv ] || { mkdir -p "$3/bin"; cp ../pip "$3/bin/pip"; }',
        "sha256sum": f"echo {empty}",
        "mktemp": f'd="{tmp_path}/scratch.$$"; mkdir "$d"; echo "$d"',
        "dpkg": "exit 1",
        "../system/dpkg": "cp ../aws ../tools/session-manager-plugin",
        "../pip": "exit 0",
        "../aws": "exit 1",
        "../aws-install": f'cp "{tmp_path}/aws" "{tools}/aws"',
    }
    if has_unzip:
        stubs["unzip"] = f'mkdir aws; cp "{tmp_path}/aws-install" aws/install'
    for name, body in stubs.items():
        (tools / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (tools / name).chmod(0o755)

    ran = subprocess.run(
        [tools / "bash", "cloud-install.sh"],
        cwd=repo,
        env={"PATH": str(tools), "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )

    assert ran.returncode == 0, ran.stderr
    assert "session-manager-plugin installed" in ran.stdout
    assert ("aws CLI installed" in ran.stdout) is has_unzip
    assert ("AWS credentials aren't configured yet" in ran.stdout) is has_unzip
    assert ("No aws command on this shell's PATH" in ran.stdout) is not has_unzip
