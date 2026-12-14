"""Run a command line a prepare-pr script printed, as a person would paste it.

``_review_quoting.shell_lines`` prints one indented line per command: under no label
off Windows, and under ``In PowerShell:`` and ``In cmd.exe:`` labels on it. These
helpers split a printed block by shell and run each line in that shell itself, so a
test proves the line runs as printed rather than that its words look right.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_LABELS = {"In PowerShell:": "powershell", "In cmd.exe:": "cmd"}

#: The shells a printed line is pasted into on this platform.
HOST_SHELLS = ("powershell", "cmd") if platform_compat.IS_WINDOWS else ("sh",)


def shell_blocks(lines: list[str]) -> dict[str, list[str]]:
    """The indented command lines under each shell label, ``sh`` when unlabelled.

    Reading stops at the first line that is neither a label nor indented.
    """
    blocks: dict[str, list[str]] = {}
    shell = "sh"
    for line in lines:
        if line in _LABELS:
            shell = _LABELS[line]
            blocks[shell] = []
        elif line.startswith("    "):
            blocks.setdefault(shell, []).append(line[4:])
        else:
            break
    return blocks


def run_printed(
    shell: str, line: str, cwd: Path | str, scratch: Path
) -> subprocess.CompletedProcess:
    """Run ``line`` in ``shell`` from ``cwd``, the way a person pastes it there."""
    common = {"cwd": str(cwd), "capture_output": True, "timeout": FALLBACK_TIMEOUT_SECS}
    if shell == "sh":
        return subprocess.run(["sh", "-c", line], **common)
    if shell == "powershell":
        script = scratch / "pasted.ps1"
        # A BOM, so Windows PowerShell reads a non-ASCII word as UTF-8.
        script.write_text(line + "\nexit $LASTEXITCODE\n", encoding="utf-8-sig")
        argv = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"]
        return subprocess.run(argv + ["-File", str(script)], **common)
    assert shell == "cmd", shell
    # A string, so CreateProcess hands cmd.exe the line verbatim; /s strips only the
    # outer quotes and runs what is between them as typed.
    return subprocess.run('cmd.exe /d /s /c "' + line + '"', **common)
