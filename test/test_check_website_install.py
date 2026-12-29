"""Tests for ``scripts/check_website_install.py``: is ``website/node_modules`` the locked install?"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew.testing.wait import default_timeout

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_website_install.py"


def _load():
    spec = importlib.util.spec_from_file_location("check_website_install", _SCRIPT)
    assert spec and spec.loader, "could not build an import spec for the check"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = _load()


def _website(tmp_path: Path, locked: dict[str, dict], installed: dict[str, dict] | None) -> Path:
    website = tmp_path / "website"
    website.mkdir()
    (website / "package-lock.json").write_text(
        json.dumps({"lockfileVersion": 3, "packages": {"": {"name": "website"}, **locked}}),
        encoding="utf-8",
    )
    if installed is not None:
        (website / "node_modules").mkdir()
        (website / "node_modules" / ".package-lock.json").write_text(
            json.dumps({"lockfileVersion": 3, "packages": installed}), encoding="utf-8"
        )
    return website


_VITEST = {"node_modules/vitest": {"version": "4.0.0"}}


def test_the_install_npm_ci_wrote_matches(tmp_path) -> None:
    optional_for_another_os = {
        "node_modules/@rollup/rollup-darwin-arm64": {
            "version": "4.1.0",
            "optional": True,
            "dev": True,
        },
        "node_modules/fsevents": {"version": "2.3.3", "devOptional": True},
    }
    website = _website(tmp_path, {**_VITEST, **optional_for_another_os}, dict(_VITEST))
    assert check.install_mismatch(website) is None


@pytest.mark.parametrize(
    ("locked", "installed", "named"),
    [
        pytest.param(
            {**_VITEST, "node_modules/@cosmos.gl/graph": {"version": "2.6.4"}},
            _VITEST,
            "not installed: @cosmos.gl/graph",
            id="package-added-on-main",
        ),
        pytest.param(
            {"node_modules/vitest": {"version": "4.0.1"}},
            _VITEST,
            "other version: vitest 4.0.0 installed, 4.0.1 locked",
            id="version-only-change",
        ),
        pytest.param(
            _VITEST,
            {**_VITEST, "node_modules/left-pad": {"version": "1.3.0"}},
            "not locked: left-pad",
            id="package-removed-on-main",
        ),
        pytest.param(
            {**_VITEST, "node_modules/a/node_modules/b": {"version": "2.0.0"}},
            {**_VITEST, "node_modules/a/node_modules/b": {"version": "1.0.0"}},
            "a/node_modules/b 1.0.0 installed, 2.0.0 locked",
            id="nested-copy",
        ),
    ],
)
def test_a_stale_install_names_the_package_and_the_fix(tmp_path, locked, installed, named) -> None:
    problem = check.install_mismatch(_website(tmp_path, locked, installed))
    assert problem is not None
    assert "does not match website/package-lock.json" in problem
    assert named in problem
    assert problem.endswith("run `npm ci` in website/")


def test_a_long_list_is_cut_to_a_count(tmp_path) -> None:
    locked = {f"node_modules/p{n}": {"version": "1.0.0"} for n in range(5)}
    problem = check.install_mismatch(_website(tmp_path, locked, {}))
    assert problem is not None
    assert "not installed: p0, p1, p2 and 2 more" in problem


def test_an_optional_package_on_disk_must_still_match_its_version(tmp_path) -> None:
    locked = {"node_modules/fsevents": {"version": "2.3.3", "optional": True}}
    installed = {"node_modules/fsevents": {"version": "2.3.2", "optional": True}}
    problem = check.install_mismatch(_website(tmp_path, locked, installed))
    assert problem is not None
    assert "fsevents 2.3.2 installed, 2.3.3 locked" in problem


def test_no_node_modules_or_no_installed_lockfile_is_not_a_match(tmp_path) -> None:
    website = _website(tmp_path, _VITEST, None)
    problem = check.install_mismatch(website)
    assert (
        problem
        == "website/node_modules has no .package-lock.json to check; run `npm ci` in website/"
    )

    (website / "node_modules" / "vitest").mkdir(parents=True)
    assert check.install_mismatch(website) == problem


@pytest.mark.parametrize("broken", ["{", '{"packages": []}', '{"lockfileVersion": 3}'])
def test_an_unreadable_lockfile_is_not_a_match(tmp_path, broken) -> None:
    website = _website(tmp_path, _VITEST, _VITEST)
    (website / "node_modules" / ".package-lock.json").write_text(broken, encoding="utf-8")
    problem = check.install_mismatch(website)
    assert problem is not None
    assert problem.startswith("cannot compare website/node_modules with website/package-lock.json")
    assert problem.endswith("run `npm ci` in website/")


def test_cli_exits_2_with_the_reason_on_a_stale_install(tmp_path) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / _SCRIPT.name).write_bytes(_SCRIPT.read_bytes())
    _website(tmp_path, {**_VITEST, "node_modules/@cosmos.gl/graph": {"version": "2.6.4"}}, _VITEST)

    stale = subprocess.run(
        [sys.executable, str(scripts / _SCRIPT.name)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert stale.returncode == 2
    assert "@cosmos.gl/graph" in stale.stderr
    assert "run `npm ci` in website/" in stale.stderr

    (tmp_path / "website" / "node_modules" / ".package-lock.json").write_text(
        json.dumps(
            {"packages": {**_VITEST, "node_modules/@cosmos.gl/graph": {"version": "2.6.4"}}}
        ),
        encoding="utf-8",
    )
    fresh = subprocess.run(
        [sys.executable, str(scripts / _SCRIPT.name)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert fresh.returncode == 0, fresh.stderr
