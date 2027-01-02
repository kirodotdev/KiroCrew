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


def _function_code(name: str) -> str:
    text = _MAKE_PS1.read_text(encoding="utf-8")
    match = re.search(rf"^function {name}\b.*?^}}", text, re.MULTILINE | re.DOTALL)
    assert match, f"make.ps1 lost its {name} helper"
    return "\n".join(
        line for line in match.group(0).splitlines() if not line.lstrip().startswith("#")
    )


def _remove_path_force_code() -> str:
    """The body of make.ps1's Remove-PathForce, comment lines stripped."""
    return _function_code("Remove-PathForce")


def test_remove_path_force_calls_no_dotnet_method() -> None:
    """A ``$x.Method()`` call is refused under ConstrainedLanguage mode."""
    code = _remove_path_force_code() + _function_code("Remove-FolderEntries")
    assert not re.search(r"\$\w+\.\w+\(", code), (
        "Remove-PathForce or Remove-FolderEntries calls a .NET method, which "
        "ConstrainedLanguage mode refuses; unlink a junction with `cmd /c rmdir` instead"
    )


def _assert_in_order(code: str, steps: list[str]) -> None:
    found: list[int] = []
    for step in steps:
        found.append(code.find(step, found[-1] + 1 if found else 0))
    assert -1 not in found, f"a step is missing or out of order: {dict(zip(steps, found))}"


def test_a_non_link_reparse_folder_with_entries_is_emptied_then_removed() -> None:
    _assert_in_order(
        _remove_path_force_code(),
        [
            "$rmdirOut = & cmd.exe @rmdirArgs 2>&1",
            "$unlinkExit = $LASTEXITCODE",
            "if ($unlinkExit -eq 0) { return }",
            "if ($unlinkExit -ne 145) {",
            "$($rmdirOut -join ' ')",
            "Remove-FolderEntries $path",
        ],
    )


def test_a_folder_that_returned_145_is_renamed_aside_and_classified_again() -> None:
    code = _remove_path_force_code()
    branch = code[code.index("if ($unlinkExit -ne 145) {") : code.index("if ($Walk) {")]
    _assert_in_order(
        branch,
        [
            "if ($Aside) {",
            "Remove-FolderEntries $path",
            "return",
            "Rename-Item -LiteralPath $path -NewName $asideName",
            "Remove-PathForce (Join-Path (Split-Path -Parent $path) $asideName) -Walk -Aside",
        ],
    )
    assert branch.count("Remove-FolderEntries $path") == 1


def test_clean_removes_an_entry_an_earlier_clean_left_renamed_aside() -> None:
    _assert_in_order(
        _function_code("Invoke-Clean"),
        [
            "foreach ($p in $targets) {",
            "Remove-PathForce (Join-Path $RepoRoot $p)",
            "Split-Path -Parent (Join-Path $RepoRoot $_)",
            'Get-ChildItem -LiteralPath $parent -Filter ".kirocrew-clean-*" -Directory -Force',
            "Where-Object { $_.Name -match '^\\.kirocrew-clean-",
            "Remove-PathForce $aside.FullName -Walk -Aside",
        ],
    )


def test_clean_recovers_only_a_folder_named_like_its_own_aside() -> None:
    code = _function_code("Invoke-Clean")
    match = re.search(r"\$_\.Name -match '(\^\\\.kirocrew-clean-[^']*)'", code)
    assert match, "Invoke-Clean lost the name check on the entries it recovers"
    generated = re.compile(match.group(1), re.IGNORECASE)
    assert generated.match(".kirocrew-clean-3f2504e0-4f89-41d3-9a0c-0305e82c3301")
    for name in (
        ".kirocrew-clean-notes.txt",
        ".kirocrew-clean-",
        ".kirocrew-clean-3f2504e0-4f89-41d3-9a0c-0305e82c3301.bak",
        ".kirocrew-clean-3f2504e0-4f89-41d3-9a0c",
        "x.kirocrew-clean-3f2504e0-4f89-41d3-9a0c-0305e82c3301",
    ):
        assert not generated.match(name), name


def test_an_emptied_folder_walks_every_entry_and_never_recurses() -> None:
    entries = _function_code("Remove-FolderEntries")
    _assert_in_order(
        entries,
        [
            "Get-ChildItem -LiteralPath $path -Force",
            "Remove-PathForce $child.FullName -Walk",
            "$PSNativeCommandArgumentPassing = 'Legacy'",
            "$env:KIROCREW_MAKE_UNLINK = $path",
            'Invoke-Step "cmd.exe" @("/d", "/v:off", "/c", "rmdir", \'"%KIROCREW_MAKE_UNLINK%"\')',
        ],
    )
    assert "-Recurse" not in entries
    assert _remove_path_force_code().count("-Recurse") == 1
    _assert_in_order(
        _remove_path_force_code(),
        [
            "if ($Walk) {",
            "if ($item.PSIsContainer) {",
            "Remove-FolderEntries $path",
            "Remove-Item -LiteralPath $path -Force\n",
            "return",
            "Remove-Item -LiteralPath $path -Recurse -Force",
        ],
    )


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


@pytest.mark.skipif(sys.platform != "win32", reason="directory junctions exist only on Windows")
@pytest.mark.parametrize(
    "shell", _shells() or [None], ids=lambda p: os.path.basename(p or "none").lower()
)
def test_emptying_a_folder_unlinks_a_nested_junction_and_keeps_its_target(
    shell: str | None, tmp_path: pathlib.Path
) -> None:
    if shell is None:
        pytest.skip("no PowerShell on this host")
    _winapi = pytest.importorskip("_winapi")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    folder = tmp_path / "placeholder"
    deeper = folder / "plain" / "deeper"
    deeper.mkdir(parents=True)
    (folder / "a.txt").write_text("a", encoding="utf-8")
    (deeper / "b.txt").write_text("b", encoding="utf-8")
    _winapi.CreateJunction(str(outside), str(deeper / "jn"))
    helpers = tmp_path / "helpers.ps1"
    helpers.write_text(
        "\n\n".join(
            _function_code(name)
            for name in (
                "Assert-LastExitCode",
                "Invoke-Step",
                "Remove-PathForce",
                "Remove-FolderEntries",
            )
        ),
        encoding="utf-8",
    )

    script = str(helpers).replace("'", "''")
    emptied = str(folder).replace("'", "''")
    command = (
        "$ExecutionContext.SessionState.LanguageMode = 'ConstrainedLanguage'; "
        f"$ErrorActionPreference = 'Stop'; . '{script}'; "
        f"Remove-FolderEntries '{emptied}'; exit 0"
    )
    result = run_bounded(
        [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command],
        env=dict(os.environ),
        cwd=str(tmp_path),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert not os.path.lexists(folder), "the emptied folder was left in place"
    assert (outside / "keep.txt").read_text(
        encoding="utf-8"
    ) == "keep", "emptying the folder deleted the nested junction's target"
