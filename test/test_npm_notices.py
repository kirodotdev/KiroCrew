"""The npm section of THIRD-PARTY-NOTICES and the script that regenerates it.

``scripts/npm_notices.py`` rebuilds the section from the production packages
installed in ``website/``, and ``build.yml`` runs it with ``--check`` right after
``npm ci``. These tests pin what an entry carries, that the hand-written rest of
the file is kept, that license files join in the same order on every platform,
that a stale section fails the check and a non-UTF-8 license file fails the run
by name, that the committed section names exactly the lockfile's production
packages, and the CI step.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "npm_notices.py"
TAIL = "\n---\n\n## Bundled Fonts\nhand-written\n"


class _CaseInsensitivePath(type(Path())):  # type: ignore[misc]
    """Sorts the way a Windows path does, so any host shows the platform's order."""

    def __lt__(self, other: object) -> bool:
        return str(self).lower() < str(other).lower()


def _load():
    assert SCRIPT.is_file(), f"{SCRIPT} is missing"
    spec = importlib.util.spec_from_file_location("npm_notices", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _install(website: Path, path: str, meta: dict, files: dict[str, str] | None = None) -> None:
    package = website / path
    package.mkdir(parents=True)
    (package / "package.json").write_text(json.dumps(meta), encoding="utf-8")
    for name, text in (files or {}).items():
        (package / name).write_text(text, encoding="utf-8")


def _website(tmp_path: Path) -> Path:
    """One package per manifest shape, a nested second version, and one per left-out kind."""
    website = tmp_path / "website"
    alpha = {"name": "alpha", "version": "1.0.0", "license": "MIT", "author": {"name": "Ann"}}
    alpha["repository"] = {"url": "git+https://example.com/alpha.git"}
    _install(
        website, "node_modules/alpha", alpha, {"LICENSE": "a license\n", "NOTICE": "a notice\n"}
    )
    beta = {"name": "beta", "version": "2.0.0", "licenses": [{"type": "MIT"}]}
    beta["author"] = "Bea <bea@example.com>"
    _install(
        website, "node_modules/beta", beta, {"license.md": "\nbeta\n", "license-update.mjs": ""}
    )
    old = {"name": "alpha", "version": "0.9.0", "homepage": "https://alpha.example"}
    _install(website, "node_modules/beta/node_modules/alpha", old)
    for left_out in ("tool", "typer", "native-x64", "native-mac"):
        _install(website, f"node_modules/{left_out}", {"name": left_out, "version": "3.0.0"})
    lock = {
        "": {"name": "site"},
        "node_modules/alpha": {"version": "1.0.0"},
        "node_modules/beta": {"version": "2.0.0"},
        "node_modules/beta/node_modules/alpha": {"version": "0.9.0"},
        "node_modules/tool": {"version": "3.0.0", "dev": True},
        "node_modules/typer": {"version": "3.0.0", "devOptional": True},
        "node_modules/native-x64": {"version": "3.0.0", "cpu": ["x64"]},
        "node_modules/native-mac": {"version": "3.0.0", "os": ["darwin"]},
    }
    (website / "package-lock.json").write_text(json.dumps({"packages": lock}), encoding="utf-8")
    return website


def _committed(tmp_path: Path, monkeypatch, notices, website: Path) -> Path:
    """A stale committed notices file the script's main() reads and writes."""
    committed = tmp_path / "THIRD-PARTY-NOTICES"
    committed.write_text("stale" + TAIL, encoding="utf-8")
    monkeypatch.setattr(notices, "WEBSITE", website)
    monkeypatch.setattr(notices, "NOTICES", committed)
    monkeypatch.setattr(notices, "KEPT_LINES", {})
    return committed


def test_lists_each_production_package_with_its_manifest_and_license_text(tmp_path: Path) -> None:
    notices = _load()
    website = _website(tmp_path)

    text = notices.regenerate(website, "stale" + TAIL, {("beta", "2.0.0"): ("- Kept: by hand",)})

    assert text.split("received such components are set forth below.\n", 1)[1] == (
        "\nTotal production packages: 3\n"
        "\n---\n\n## alpha v0.9.0\n\n- Homepage: https://alpha.example\n"
        "\n---\n\n## alpha v1.0.0\n\n- License: MIT\n- Author: Ann\n"
        "- Homepage: https://example.com/alpha\n\n```\na license\n\na notice\n```\n"
        "\n---\n\n## beta v2.0.0\n\n- License: MIT\n- Author: Bea <bea@example.com>\n"
        "- Kept: by hand\n\n```\nbeta\n```\n" + TAIL
    )
    with pytest.raises(ValueError, match="no longer installed"):
        notices.regenerate(website, TAIL, {("beta", "1.0.0"): ()})


def test_check_fails_once_a_package_version_moves(tmp_path: Path, monkeypatch, capsys) -> None:
    notices = _load()
    website = _website(tmp_path)
    committed = _committed(tmp_path, monkeypatch, notices, website)
    assert notices.main(["--check"]) == 1
    assert notices.main([]) == 0
    assert notices.main(["--check"]) == 0
    written = committed.read_text(encoding="utf-8")

    lock = json.loads((website / "package-lock.json").read_text(encoding="utf-8"))
    lock["packages"]["node_modules/alpha"]["version"] = "1.0.1"
    (website / "package-lock.json").write_text(json.dumps(lock), encoding="utf-8")

    assert notices.main(["--check"]) == 1
    assert committed.read_text(encoding="utf-8") == written
    assert "python3 scripts/npm_notices.py" in capsys.readouterr().err


def test_license_files_join_in_name_order_on_every_platform(tmp_path: Path) -> None:
    notices = _load()
    website = tmp_path / "website"
    files = {"license.md": "lower", "NOTICE": "notice", "LICENSE": "upper"}
    _install(website, "node_modules/gamma", {"name": "gamma", "version": "1.0.0"}, files)
    lock = {"": {}, "node_modules/gamma": {"version": "1.0.0"}}
    (website / "package-lock.json").write_text(json.dumps({"packages": lock}), encoding="utf-8")

    for root in (website, _CaseInsensitivePath(website)):
        text = notices.regenerate(root, TAIL, {})
        assert "\n```\nupper\n\nnotice\n\nlower\n```\n" in text


def test_a_license_file_that_is_not_utf8_fails_the_run_by_name(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    notices = _load()
    website = _website(tmp_path)
    license_ = website / "node_modules" / "alpha" / "LICENSE"
    license_.write_bytes(b"caf\xe9\n")
    committed = _committed(tmp_path, monkeypatch, notices, website)

    assert notices.main([]) == 2
    assert committed.read_text(encoding="utf-8") == "stale" + TAIL
    err = capsys.readouterr().err
    assert f"{license_} is not UTF-8 text" in err


def test_committed_section_names_exactly_the_lockfile_production_packages() -> None:
    notices = _load()
    lock = json.loads((ROOT / "website" / "package-lock.json").read_text(encoding="utf-8"))
    expected = [f"{name} v{version}" for name, version, _ in notices.packages(lock)]
    committed = (ROOT / "THIRD-PARTY-NOTICES").read_text(encoding="utf-8")
    section = committed.split("\n---\n\n## Bundled Fonts\n", 1)[0]

    assert [e.split("\n", 1)[0] for e in section.split("\n---\n\n## ")[1:]] == expected
    assert f"\nTotal production packages: {len(expected)}\n" in section


def test_the_wheel_build_checks_the_section_after_npm_ci() -> None:
    workflow = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
    job = workflow.split("\n  build-wheel:\n", 1)[1].split("\n  build-windows-installer:\n", 1)[0]

    step = "run: python scripts/npm_notices.py --check"
    assert step in job
    assert job.index(step) > job.index("npm ci --no-audit --no-fund")
