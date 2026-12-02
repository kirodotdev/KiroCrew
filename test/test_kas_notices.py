"""The notices file for each shipped copy of the KAS engine.

``packaging/kas_notices.py`` runs right after the engine is staged for the desktop app
(``stage_kas_bundle`` in ``packaging/build-desktop.sh``) and for a platform wheel
(``stage_engine`` in ``scripts/kas_platform_wheel.py``), and writes
``THIRD-PARTY-NOTICES.txt`` in the engine's version directory. These tests pin what
it lists, that a package with no license text fails the build, and that both
stagings run it.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / "packaging" / "build-desktop.sh"
NOTICES = ROOT / "packaging" / "kas_notices.py"
WHEEL_BUILDER = ROOT / "scripts" / "kas_platform_wheel.py"


def _load(path: Path, name: str):
    assert path.is_file(), f"{path} is missing"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _package(node_modules: Path, name: str, version: str, files: dict[str, str]) -> None:
    """A package as npm lays it down: its package.json and the files beside it."""
    _write(node_modules / name / "package.json", json.dumps({"name": name, "version": version}))
    for relative, text in files.items():
        _write(node_modules / name / relative, text)


def _engine(home: Path) -> Path:
    """An engine version directory with one package per license layout; returns its node_modules."""
    node_bin = "node/node-v22.0.0-linux-x64/bin/node"
    record = {"package": "@kiro/agent", "node_bin": node_bin, "node_version": "22.0.0"}
    _write(home / "install.json", json.dumps(record))
    _write(home / "node" / "node-v22.0.0-linux-x64" / "LICENSE", "Node.js license\n")
    modules = home / "bundle" / "node_modules"
    _write(modules / ".bin" / "semver", "")
    _package(modules, "@kiro/agent", "1.0.0", {"THIRD-PARTY-NOTICES": "engine notices\n"})
    _package(modules, "alpha", "1.0.0", {"LICENSE": "alpha\n", "licenseCheck.json": "{}\n"})
    _package(modules, "beta", "2.0.0", {"LICENSE-MIT.txt": "beta\n", "NOTICE.md": "beta\n"})
    _package(modules, "gamma", "3.0.0", {"license": "gamma\n"})
    _package(modules / "gamma" / "node_modules", "delta", "4.0.0", {"COPYING": "delta\n"})
    return modules


def _staged(tmp_path: Path) -> tuple[Path, list[str]]:
    """A staged engine with a package that ships only a NOTICE, its kept license text, and
    the generator's argv."""
    home = tmp_path / "kas" / "1.0.0-node22.0.0"
    modules = _engine(home)
    _package(modules, "@scope/kept", "5.0.0", {"NOTICE": "kept notice\n"})
    kept = tmp_path / "kas-licenses"
    _write(kept / "@scope" / "kept-5.0.0" / "LICENSE", "MIT License\n")
    argv = ["--output", str(home / "THIRD-PARTY-NOTICES.txt"), "--extra-licenses", str(kept)]
    return modules, argv


def test_lists_node_and_every_package_with_its_license_files(tmp_path: Path) -> None:
    notices = _load(NOTICES, "kas_notices")
    _, argv = _staged(tmp_path)

    assert notices.main(argv) == 0

    text = Path(argv[1]).read_text(encoding="utf-8")
    assert text == notices._HEADER + (
        "\nNode.js 22.0.0\n"
        "  node/node-v22.0.0-linux-x64/LICENSE\n"
        "\n@kiro/agent 1.0.0\n"
        "  bundle/node_modules/@kiro/agent/THIRD-PARTY-NOTICES\n"
        "\n@scope/kept 5.0.0\n"
        "  bundle/node_modules/@scope/kept/NOTICE\n"
        "  Its package ships no license file; the license text kept for it follows.\n\n"
        "MIT License\n"
        "\nalpha 1.0.0\n"
        "  bundle/node_modules/alpha/LICENSE\n"
        "\nbeta 2.0.0\n"
        "  bundle/node_modules/beta/LICENSE-MIT.txt\n"
        "  bundle/node_modules/beta/NOTICE.md\n"
        "\ngamma 3.0.0\n"
        "  bundle/node_modules/gamma/license\n"
        "\ndelta 4.0.0\n"
        "  bundle/node_modules/gamma/node_modules/delta/COPYING\n"
    )


def test_a_component_with_no_license_text_fails_and_writes_nothing(tmp_path: Path, capsys) -> None:
    notices = _load(NOTICES, "kas_notices")
    modules, argv = _staged(tmp_path)
    _package(modules, "omega", "9.0.0", {"NOTICE.md": "a notice is not a license\n"})
    (modules.parent.parent / "node" / "node-v22.0.0-linux-x64" / "LICENSE").unlink()

    assert notices.main(argv) == 1

    err = capsys.readouterr().err
    assert "Node.js 22.0.0: no LICENSE in its distribution directory" in err
    assert "omega 9.0.0: add its license text under kas-licenses/omega-9.0.0/" in err
    assert not Path(argv[1]).exists()


def test_the_desktop_staging_writes_the_notices_after_the_tree_is_staged() -> None:
    script = SCRIPT.read_text(encoding="utf-8")
    start = script.index("\nstage_kas_bundle() {")
    body = script[start : script.index("\n}\n", start)]
    # BUNDLED-VERSION ends in CRLF on Windows; the version must lose the CR.
    strip = "kas_version=\"${kas_version%$'\\r'}\""
    call = (
        '"$py" -B -I "$ROOT/packaging/kas_notices.py"'
        ' --extra-licenses "$ROOT/packaging/kas-licenses" \\\n'
        '    --output "$dest/$kas_version/THIRD-PARTY-NOTICES.txt"'
    )
    assert call in body, "stage_kas_bundle must write the KAS notices"
    written = body.index('(dest / "BUNDLED-VERSION").write_text')
    assert written < body.index(strip) < body.index(call)


def test_the_platform_wheel_staging_writes_the_notices_into_the_engine(
    tmp_path: Path, monkeypatch
) -> None:
    builder = _load(WHEEL_BUILDER, "kas_platform_wheel")
    home = tmp_path / "engine" / "1.0.0-node22.0.0"
    order: list[str] = []

    def install(manifest, *, source, root, system, machine):
        _engine(home)
        return SimpleNamespace(root=home, version=home.name)

    def trim(installed):
        order.append("trim")
        assert not (installed.root / "THIRD-PARTY-NOTICES.txt").exists()
        return 0

    monkeypatch.setattr(builder.kas_bundle, "fetch_manifest", lambda *a, **k: (None, "u"))
    monkeypatch.setattr(builder.kas_bundle, "install_bundle", install)
    monkeypatch.setattr(builder.kas_bundle, "trim_for_shipping", trim)

    builder.stage_engine(tmp_path / "engine", "manylinux_2_28_x86_64", "https://k")

    output = home / "THIRD-PARTY-NOTICES.txt"
    assert output.is_file(), "stage_engine must write the KAS notices"
    assert order == ["trim"]
    assert "\nNode.js 22.0.0\n  node/node-v22.0.0-linux-x64/LICENSE\n" in output.read_text(
        encoding="utf-8"
    )
