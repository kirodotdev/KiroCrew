"""``.\\make.ps1 clean`` unlinks the dist junction under ConstrainedLanguage mode.

On Windows the dev-mode ``src\\kiro_crew\\static\\dist`` link is a directory
junction. ``clean`` must remove the link itself and leave the staged files it
points at. A WDAC or AppLocker script policy runs PowerShell in
ConstrainedLanguage mode, which refuses method calls on non-core types such as
``DirectoryInfo.Delete()``, so the unlink must use a command, not a method.

The live test runs on Windows only (junctions and PowerShell 5.1 exist only
there) and covers every installed shell: the installer targets both
Windows PowerShell 5.1 and PowerShell 7.
"""

from __future__ import annotations

import os
import pathlib
import re
import shutil
import sys

import pytest
from installer_test_helpers import run_bounded

_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
_MAKE_PS1 = _REPO_ROOT / "make.ps1"


def _remove_path_force_code() -> str:
    """The body of make.ps1's Remove-PathForce, comment lines stripped."""
    text = _MAKE_PS1.read_text(encoding="utf-8")
    match = re.search(r"^function Remove-PathForce\b.*?^}", text, re.MULTILINE | re.DOTALL)
    assert match, "make.ps1 lost its Remove-PathForce helper"
    return "\n".join(
        line for line in match.group(0).splitlines() if not line.lstrip().startswith("#")
    )


def test_remove_path_force_calls_no_dotnet_method() -> None:
    """A ``$x.Method()`` call is refused under ConstrainedLanguage mode."""
    code = _remove_path_force_code()
    assert not re.search(r"\$\w+\.\w+\(", code), (
        "Remove-PathForce calls a .NET method, which ConstrainedLanguage mode "
        "refuses; unlink a junction with `cmd /c rmdir` instead"
    )


def test_a_non_link_reparse_folder_with_entries_is_emptied_then_removed() -> None:
    code = _remove_path_force_code()
    steps = [
        "& cmd.exe @rmdirArgs 2>$null",
        "$unlinkExit = $LASTEXITCODE",
        "if ($unlinkExit -eq 0) { return }",
        'if ($unlinkExit -ne 145) { throw "unlinking $path failed',
        "Remove-PathForce $child.FullName",
        "$env:KIROCREW_MAKE_UNLINK = $path",
        'Invoke-Step "cmd.exe" $rmdirArgs',
    ]
    found = []
    for step in steps:
        found.append(code.find(step, found[-1] + 1 if found else 0))
    assert -1 not in found, f"Remove-PathForce is missing a step: {dict(zip(steps, found))}"


def _shells() -> list[str]:
    found = []
    for name in ("powershell", "pwsh"):
        path = shutil.which(name)
        if path:
            found.append(path)
    return found


@pytest.mark.skipif(sys.platform != "win32", reason="directory junctions exist only on Windows")
@pytest.mark.parametrize(
    "shell", _shells() or [None], ids=lambda p: os.path.basename(p or "none").lower()
)
# cmd metacharacters in the checkout path: with no space PowerShell passes the
# path unquoted, and a cmd that parsed it would split at & and rmdir "R".
@pytest.mark.parametrize("repo_name", ["repo", "R&D^x", "R&D x %PATH% !y"])
# PowerShell 7's Standard native-argument mode escapes embedded quotes as \".
@pytest.mark.parametrize(
    "arg_passing",
    ["", "$PSNativeCommandArgumentPassing = 'Standard'; "],
    ids=["default-passing", "standard-passing"],
)
def test_clean_unlinks_the_dist_junction_in_constrained_language(
    shell: str | None, repo_name: str, arg_passing: str, tmp_path: pathlib.Path
) -> None:
    if shell is None:
        pytest.skip("no PowerShell on this host")
    _winapi = pytest.importorskip("_winapi")
    bystander = tmp_path / "R"
    bystander.mkdir()
    repo = tmp_path / repo_name
    static = repo / "src" / "kiro_crew" / "static"
    static.mkdir(parents=True)
    shutil.copyfile(_MAKE_PS1, repo / "make.ps1")
    staged = tmp_path / "staged"
    staged.mkdir()
    (staged / "index.html").write_text("staged build output", encoding="utf-8")
    link = static / "dist"
    _winapi.CreateJunction(str(staged), str(link))

    make = str(repo / "make.ps1").replace("'", "''")
    command = (
        f"{arg_passing}$ExecutionContext.SessionState.LanguageMode = 'ConstrainedLanguage'; "
        f"& '{make}' clean; exit $LASTEXITCODE"
    )
    result = run_bounded(
        [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command],
        env=dict(os.environ),
        cwd=str(tmp_path),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert not os.path.lexists(link), "clean left the dist junction in place"
    assert bystander.is_dir(), "clean removed a directory outside the checkout"
    assert (staged / "index.html").read_text(
        encoding="utf-8"
    ) == "staged build output", "clean deleted the junction's target"
