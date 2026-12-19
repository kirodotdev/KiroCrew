"""The Windows path budget: a payload file the previous version's uninstaller
cannot move out of the way abandons the update, so the budget fails the build."""

from __future__ import annotations

import importlib.util
import ntpath
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "packaging" / "check_windows_path_budget.py"
SPEC = importlib.util.spec_from_file_location("check_windows_path_budget", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
_PREVIOUS_DONT_WRITE_BYTECODE = sys.dont_write_bytecode
sys.dont_write_bytecode = True
try:
    SPEC.loader.exec_module(MODULE)
finally:
    sys.dont_write_bytecode = _PREVIOUS_DONT_WRITE_BYTECODE

BUILD_WORKFLOW = ROOT / ".github" / "workflows" / "build.yml"
INSTALLER_SCRIPT = ROOT / ".github" / "scripts" / "test-windows-installer.ps1"
BUILD_DESKTOP = ROOT / "packaging" / "build-desktop.sh"
PREFIX = "resources\\backend-dist\\kirocrew-backend"


def _file_at(root: Path, relative: str) -> Path:
    path = root.joinpath(*relative.split("\\"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x", encoding="utf-8")
    return path


def _relative_of_length(length: int) -> str:
    """A path below PREFIX whose full install-relative length is ``length``."""

    head = "Lib\\site-packages\\pkg\\"
    stem_length = length - len(PREFIX) - 1 - len(head) - len(".py")
    assert stem_length > 0
    return head + "m" * stem_length + ".py"


def test_budget_arithmetic() -> None:
    # 259 usable characters, minus C:\Users\<32-character profile>\AppData\Local\Temp
    # (60), minus \nsaXXXX.tmp\old-install\ (25: NSIS's three-letter temp prefix,
    # up to four hex digits and .tmp).
    assert MODULE.TEMP_ALLOWANCE == 60
    assert MODULE.MOVE_DIRECTORY == 25
    assert MODULE.RELATIVE_PATH_BUDGET == 174
    # A directory: 247 (CreateDirectoryW's 248 less the NUL, KIRO_MAX_MOVE_DIR),
    # less the same 60 and 25.
    assert MODULE.MAX_USABLE_DIRECTORY == 247
    assert MODULE.DIRECTORY_BUDGET == 162


def _directory_of_length(length: int) -> str:
    """A directory below PREFIX whose full install-relative length is ``length``."""

    head = "Lib\\site-packages\\"
    stem_length = length - len(PREFIX) - 1 - len(head)
    assert stem_length > 0
    return head + "d" * stem_length


def test_a_file_in_a_directory_over_the_directory_budget_fails_and_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = _directory_of_length(MODULE.DIRECTORY_BUDGET + 1)
    deep = directory + "\\m.py"
    assert len(f"{PREFIX}\\{deep}") <= MODULE.RELATIVE_PATH_BUDGET
    _file_at(tmp_path, deep)
    assert MODULE.main(["--root", str(tmp_path), "--prefix", PREFIX]) == 1
    err = capsys.readouterr().err
    assert "1 path(s) exceed" in err
    assert f"{len(PREFIX) + 1 + len(deep)}: {PREFIX}\\{deep}" in err


def test_a_file_in_a_directory_at_the_directory_budget_passes(tmp_path: Path) -> None:
    _file_at(tmp_path, _directory_of_length(MODULE.DIRECTORY_BUDGET) + "\\m.py")
    assert MODULE.main(["--root", str(tmp_path), "--prefix", PREFIX]) == 0


def test_prune_caches_drops_a_cache_in_a_directory_over_the_directory_budget(
    tmp_path: Path,
) -> None:
    # The cache's own path is within the file budget; its directory is not, so
    # the uninstaller cannot create it and the installer deletes the cache.
    cache_dir = _directory_of_length(MODULE.DIRECTORY_BUDGET + 1 - len("\\__pycache__"))
    cache = _file_at(tmp_path, cache_dir + "\\__pycache__\\m.pyc")
    source = _file_at(tmp_path, cache_dir + "\\m.py")
    assert len(f"{PREFIX}\\{cache_dir}\\__pycache__\\m.pyc") <= MODULE.RELATIVE_PATH_BUDGET
    assert MODULE.main(["--root", str(tmp_path), "--prefix", PREFIX, "--prune-caches"]) == 0
    assert not cache.exists()
    assert source.exists()


def test_a_path_at_the_budget_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    relative = _relative_of_length(MODULE.RELATIVE_PATH_BUDGET)
    _file_at(tmp_path, relative)
    assert MODULE.main(["--root", str(tmp_path), "--prefix", PREFIX]) == 0
    assert (
        f"longest path relative to the install root is {MODULE.RELATIVE_PATH_BUDGET}"
        in capsys.readouterr().out
    )


def test_a_path_over_the_budget_fails_and_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _file_at(tmp_path, _relative_of_length(120))
    deep = _relative_of_length(MODULE.RELATIVE_PATH_BUDGET + 1)
    _file_at(tmp_path, deep)
    assert MODULE.main(["--root", str(tmp_path), "--prefix", PREFIX]) == 1
    err = capsys.readouterr().err
    assert "1 path(s) exceed the 174-character budget" in err
    assert f"{MODULE.RELATIVE_PATH_BUDGET + 1}: {PREFIX}\\{deep}" in err


def test_the_prefix_counts_toward_the_budget(tmp_path: Path) -> None:
    # Measured from the install root the same file is under budget; measured as
    # the bundled backend it is over, because the prefix is part of the move.
    relative = _relative_of_length(MODULE.RELATIVE_PATH_BUDGET + 1)
    _file_at(tmp_path, relative)
    assert MODULE.main(["--root", str(tmp_path)]) == 0
    assert MODULE.main(["--root", str(tmp_path), "--prefix", PREFIX]) == 1


def test_the_unpruned_test_bytecode_file_is_over_budget(tmp_path: Path) -> None:
    # The deepest file an unpruned payload carries, which the previous version's
    # uninstaller cannot move on the Windows runner: 201 characters below the
    # install root.
    deep = (
        "Lib\\site-packages\\kiro_crew\\apps\\builtins\\aws_control\\crew\\packaging\\tests\\"
        "__pycache__\\test_sensitive_source_and_report_identity_credential_floor.cpython-312.pyc"
    )
    _file_at(tmp_path, deep)
    assert len(f"{PREFIX}\\{deep}") == 201
    assert MODULE.main(["--root", str(tmp_path), "--prefix", PREFIX]) == 1


def test_an_empty_root_fails(tmp_path: Path) -> None:
    assert MODULE.main(["--root", str(tmp_path)]) == 1


# A cache 0.13.0 installs: 181 characters below the install root, its source 156.
LARK_MODEL = ntpath.join("Lib", "site-packages", "lark_oapi", "api", "application", "v6", "model")
LARK_STEM = "contacts_range_suggest_application_app_version_response_body"
LARK_CACHE = ntpath.join(LARK_MODEL, "__pycache__", f"{LARK_STEM}.cpython-312.pyc")
LARK_SOURCE = ntpath.join(LARK_MODEL, f"{LARK_STEM}.py")


def test_prune_caches_drops_an_over_budget_cache_and_keeps_its_source(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert len(ntpath.join(PREFIX, LARK_CACHE)) == 181
    assert len(ntpath.join(PREFIX, LARK_SOURCE)) <= MODULE.RELATIVE_PATH_BUDGET
    deep_cache = _file_at(tmp_path, LARK_CACHE)
    source = _file_at(tmp_path, LARK_SOURCE)
    shallow_cache = _file_at(tmp_path, ntpath.join("Lib", "__pycache__", "os.cpython-312.pyc"))

    assert MODULE.main(["--root", str(tmp_path), "--prefix", PREFIX]) == 1
    assert deep_cache.exists(), "measuring alone must not delete anything"

    assert MODULE.main(["--root", str(tmp_path), "--prefix", PREFIX, "--prune-caches"]) == 0
    assert not deep_cache.exists()
    assert source.exists() and shallow_cache.exists()
    assert f"181: {PREFIX}\\{LARK_CACHE}" in capsys.readouterr().out


def test_prune_caches_still_fails_on_any_other_over_budget_file(tmp_path: Path) -> None:
    # Over budget and named .pyc, but not inside __pycache__: not a cache Python
    # can rebuild, so it stays and fails the build like any other file.
    deep = _file_at(
        tmp_path, _relative_of_length(MODULE.RELATIVE_PATH_BUDGET + 1)[: -len(".py")] + ".pyc"
    )
    assert MODULE.main(["--root", str(tmp_path), "--prefix", PREFIX, "--prune-caches"]) == 1
    assert deep.exists()


@pytest.mark.parametrize(
    ("relative", "expected"),
    [
        (LARK_CACHE, True),
        (ntpath.join("a", "__PYCACHE__", "m.cpython-312.PYC"), True),
        (LARK_SOURCE, False),
        (ntpath.join("a", "__pycache__", "notes.txt"), False),
        (ntpath.join("a", "pycache", "m.pyc"), False),
        ("m.pyc", False),
    ],
)
def test_is_bytecode_cache(relative: str, expected: bool) -> None:
    assert MODULE.is_bytecode_cache(relative) is expected


def test_the_release_build_prunes_and_checks_after_precompiling() -> None:
    release = BUILD_DESKTOP.read_text(encoding="utf-8")
    start = release.index("build_backend_windows() {")
    release = release[start : release.index("\n}\n", start)]
    check = release.index(
        'check_windows_path_budget.py" \\\n'
        "    --root \"$out\" --prefix 'resources\\backend-dist\\kirocrew-backend' --prune-caches"
    )
    assert release.index("precompile_windows.py") < check


def test_the_windows_kas_stage_is_trimmed_and_checked() -> None:
    # Every Windows release before this one shipped Node's whole distribution,
    # and npm's deepest file there refused an update under a 53-character %TEMP%.
    release = BUILD_DESKTOP.read_text(encoding="utf-8")
    start = release.index("stage_kas_bundle() {")
    stage = release[start : release.index("\n}\n", start)]
    assert (
        'if universal or system == "Windows":\n'
        "    freed = kas_bundle.trim_for_shipping(installed)"
    ) in stage
    windows = stage.index('if [ "$system" = "Windows" ]; then')
    check = stage.index(
        'check_windows_path_budget.py" --root "$dest" --prefix \'resources\\backend-dist\\kas\''
    )
    assert stage.index("kas_notices.py") < windows < check


def test_the_windows_jobs_run_the_gate() -> None:
    workflow = BUILD_WORKFLOW.read_text(encoding="utf-8")
    assert re.search(
        r"packaging/check_windows_path_budget\.py --root \$out --prefix \"resources\\backend-dist\\kirocrew-backend\"",
        workflow,
    ), "the CI payload is not measured against the path budget"
    script = INSTALLER_SCRIPT.read_text(encoding="utf-8")
    assert (
        "check_windows_path_budget.py" in script
    ), "the installed tree is not measured against the path budget"


def test_both_windows_builds_compile_kiro_crew_whole_and_prune_deep_caches() -> None:
    # The whole package has caches deeper than the budget, so a payload that
    # compiles it must prune them, in the release build and in its CI mirror.
    release = BUILD_DESKTOP.read_text(encoding="utf-8")
    start = release.index("build_backend_windows() {")
    release = release[start : release.index("\n}\n", start)]
    assert '--package "$sp/kiro_crew"' in release
    workflow = BUILD_WORKFLOW.read_text(encoding="utf-8")
    assert '--package (Join-Path $out "Lib\\site-packages\\kiro_crew")' in workflow
    assert re.search(
        r"check_windows_path_budget\.py --root \$out --prefix \"[^\"]+\" --prune-caches", workflow
    ), "the CI payload compiles the whole package but does not prune its deep caches"


def test_the_ci_payload_is_pruned_like_the_release_payload() -> None:
    """build.yml's assembly mirrors build_backend_windows's prune before precompiling.

    Without it pip's bytecode for every installed test tree ships in the CI
    payload, and those are its deepest files.
    """

    release = BUILD_DESKTOP.read_text(encoding="utf-8")
    start = release.index("build_backend_windows() {")
    release = release[start : release.index("\n}\n", start)]
    assert "-name __pycache__ -prune" in release
    assert "\\( -name tests -o -name test \\)" in release
    removed = re.search(r"rm -rf (Lib/test .*?)\s*\\\n\s*2>/dev/null", release, re.S)
    assert removed is not None
    release_dirs = {p.replace("/", "\\") for p in re.split(r"[\s\\]+", removed.group(1)) if p}

    workflow = BUILD_WORKFLOW.read_text(encoding="utf-8")
    assert '-Filter "__pycache__"' in workflow
    assert '$_.Name -eq "tests" -or $_.Name -eq "test"' in workflow
    ci_dirs = set(re.findall(r'"((?:Lib|include|libs|tcl)[^"]*)"', workflow))
    assert release_dirs <= ci_dirs, f"the CI prune misses {sorted(release_dirs - ci_dirs)}"
    # Pruned before the precompile pass, or it would delete the shipped closure.
    assert workflow.index('-Filter "__pycache__"') < workflow.index(
        "precompile_windows.py --root $out"
    )
