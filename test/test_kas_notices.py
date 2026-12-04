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
    """A staged engine with a package that ships only a NOTICE, its kept license text, the
    kept texts of code compiled into two packages' binaries, and the generator's argv."""
    home = tmp_path / "kas" / "1.0.0-node22.0.0"
    modules = _engine(home)
    _package(modules, "@scope/kept", "5.0.0", {"NOTICE": "kept notice\n"})
    kept = tmp_path / "kas-licenses"
    _write(kept / "@scope" / "kept-5.0.0" / "LICENSE", "MIT License\n")
    _write(kept / "@scope" / "kept-5.0.0" / "grammar-1.0.0" / "LICENSE", "grammar license")
    linked = kept / "alpha-1.0.0" / "@org" / "lib-2.0.0" / "COPYING"
    linked.parent.mkdir(parents=True)
    linked.write_bytes(b"\xef\xbb\xbflib license\r\n")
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
        "\n  Its binaries compile in code from other projects; their texts follow.\n"
        "\n  grammar-1.0.0/LICENSE\n\n"
        "grammar license\n"
        "\nalpha 1.0.0\n"
        "  bundle/node_modules/alpha/LICENSE\n"
        "\n  Its binaries compile in code from other projects; their texts follow.\n"
        "\n  @org/lib-2.0.0/COPYING\n\n"
        "lib license\n"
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


def test_the_pinned_engine_ships_the_texts_of_code_compiled_into_its_packages(
    tmp_path: Path,
) -> None:
    # onnxruntime-node 1.21.0 links what upstream's ThirdPartyNotices.txt lists, ships
    # DirectML.dll on Windows and compiles node-addon-api into its addon; the 23
    # WebAssembly files of @unit-mesh/treesitter-artifacts 1.7.7 come from 22 grammars;
    # emscripten builds its runtime libraries into the WebAssembly files of
    # web-tree-sitter 0.26.8 (with tree-sitter's copy of ICU's UTF-8/16 macros) and
    # z3-solver 4.16.0 (with libc++ and libc++abi); each @vscode/ripgrep-* 1.18.0 binary is
    # ripgrep 15.0.0 with the crates (and PCRE2) its build for that platform compiles in;
    # @cedar-policy/cedar-wasm 4.14.0's WebAssembly file compiles in crates.io crates cedar pins;
    # @silvia-odwyer/photon-node 0.3.4's compiles in crates.io crates and the Roboto font; and
    # the toolchain that built each of those Rust binaries links in its standard library, with
    # the crates it uses and LLVM's compiler-rt, and in the Linux rg builds libunwind and musl.
    notices = _load(NOTICES, "kas_notices")
    kept = ROOT / "packaging" / "kas-licenses"
    onnx = kept / "onnxruntime-node-1.21.0"
    grammars = kept / "@unit-mesh" / "treesitter-artifacts-1.7.7"
    tree_sitter = kept / "web-tree-sitter-0.26.8"
    z3 = kept / "z3-solver-4.16.0"
    cedar = kept / "@cedar-policy" / "cedar-wasm-4.14.0"
    photon = kept / "@silvia-odwyer" / "photon-node-0.3.4"
    platforms = ("darwin-arm64", "darwin-x64", "linux-arm64", "linux-x64", "win32-x64")
    ripgreps = [kept / "@vscode" / f"ripgrep-{platform}-1.18.0" for platform in platforms]
    rust = ("COPYRIGHT", "LICENSE-APACHE", "LICENSE-MIT", "crates.txt")
    assert sorted(p.relative_to(onnx).as_posix() for p in onnx.rglob("*") if p.is_file()) == [
        "DirectML-1.15.4/LICENSE-CODE.txt",
        "DirectML-1.15.4/LICENSE.txt",
        "DirectML-1.15.4/ThirdPartyNotices.txt",
        "LICENSE",
        "node-addon-api-6.0.0/LICENSE.md",
        "onnxruntime-1.21.0/ThirdPartyNotices.txt",
    ]
    assert sorted(
        p.parent.relative_to(grammars).as_posix()
        for p in grammars.rglob("*")
        if p.is_file() and p.parent != grammars
    ) == [
        "@derekstride/tree-sitter-sql-0.3.8",
        "@tlaplus/tree-sitter-tlaplus-1.5.0",
        "tree-sitter-bash-0.20.5",
        "tree-sitter-c-0.20.6",
        "tree-sitter-c-sharp-0.20.0",
        "tree-sitter-cobol-0.0.1",
        "tree-sitter-cpp-0.20.5",
        "tree-sitter-go-0.19.1",
        "tree-sitter-java-0.21.0",
        "tree-sitter-javascript-0.20.1",
        "tree-sitter-kotlin-0.3.8",
        "tree-sitter-lua-2.1.3",
        "tree-sitter-php-0.22.8",
        "tree-sitter-python-0.20.4",
        "tree-sitter-ruby-0.20.1",
        "tree-sitter-rust-0.20.4",
        "tree-sitter-scala-0.19.0",
        "tree-sitter-swift-0.4.3",
        "tree-sitter-toml-0.5.1",
        "tree-sitter-typescript-0.20.4",
        "tree-sitter-vue-0.2.1",
        "tree-sitter-zig-0.2.0",
    ]
    assert sorted(
        p.relative_to(tree_sitter).as_posix() for p in tree_sitter.rglob("*") if p.is_file()
    ) == [
        "emscripten-4.0.15/LICENSE",
        "emscripten-4.0.15/system/lib/compiler-rt/LICENSE.TXT",
        "emscripten-4.0.15/system/lib/libc/musl/COPYRIGHT",
        "icu-64.2/LICENSE",
    ]
    assert sorted(p.relative_to(z3).as_posix() for p in z3.rglob("*") if p.is_file()) == [
        "emscripten-3.1.73/LICENSE",
        "emscripten-3.1.73/system/lib/compiler-rt/LICENSE.TXT",
        "emscripten-3.1.73/system/lib/libc/musl/COPYRIGHT",
        "emscripten-3.1.73/system/lib/libcxx/LICENSE.TXT",
        "emscripten-3.1.73/system/lib/libcxxabi/LICENSE.TXT",
    ]
    assert sorted(p.relative_to(cedar).as_posix() for p in cedar.rglob("*") if p.is_file()) == [
        "LICENSE",
        "NOTICE",
        "cedar-4.14.0/crates.txt",
        *(f"rust-1.99.1/{name}" for name in rust),
    ]
    for relative in (
        "Roboto-2.137/LICENSE",
        "photon-rs-0.3.3/crates.txt",
        *(f"rust-1.86.0-nightly-3f43b1a63/{name}" for name in rust),
    ):
        assert (photon / relative).is_file(), relative
    for ripgrep in ripgreps:
        assert sorted(
            p.relative_to(ripgrep).as_posix() for p in ripgrep.rglob("*") if p.is_file()
        ) == [
            "ripgrep-15.0.0/COPYING",
            "ripgrep-15.0.0/LICENSE-MIT",
            "ripgrep-15.0.0/UNLICENSE",
            "ripgrep-15.0.0/crates.txt",
            *(f"rust-1.88.0/{name}" for name in rust),
        ], ripgrep
    home = tmp_path / "kas" / "1.0.0-node22.0.0"
    modules = _engine(home)
    _package(modules, "onnxruntime-node", "1.21.0", {})
    _package(modules, "@unit-mesh/treesitter-artifacts", "1.7.7", {})
    _package(modules, "web-tree-sitter", "0.26.8", {"LICENSE": "tree-sitter license\n"})
    _package(modules, "z3-solver", "4.16.0", {"LICENSE.txt": "z3 license\n"})
    _package(modules, "@cedar-policy/cedar-wasm", "4.14.0", {})
    _package(modules, "@silvia-odwyer/photon-node", "0.3.4", {"LICENSE.md": "photon license\n"})
    for platform in platforms:
        _package(modules, f"@vscode/ripgrep-{platform}", "1.18.0", {"LICENSE": "MIT\n"})
    output = home / "THIRD-PARTY-NOTICES.txt"

    assert notices.main(["--output", str(output), "--extra-licenses", str(kept)]) == 0

    text = output.read_text(encoding="utf-8")
    for folder in (onnx, grammars, tree_sitter, z3, cedar, photon):
        for path in (p for p in folder.rglob("*") if p.is_file()):
            # A subfolder's text follows its path, so the emscripten texts both
            # WebAssembly packages carry are each found, not one copy for the two.
            relative = path.relative_to(folder).as_posix()
            heading = "" if path.parent == folder else f"\n  {relative}\n\n"
            assert heading + path.read_text(encoding="utf-8-sig").rstrip() in text, path
    for platform, ripgrep in zip(platforms, ripgreps):
        # The five packages keep their texts under the same paths, so each package's
        # whole entry is matched: its own texts must follow its own heading, in the
        # generator's order. That sorts the path strings; a Windows path sort ignores case.
        name = f"@vscode/ripgrep-{platform}"
        kept_texts = {
            p.relative_to(ripgrep).as_posix(): p for p in ripgrep.rglob("*") if p.is_file()
        }
        texts = "".join(
            f"\n  {relative}\n\n{kept_texts[relative].read_text(encoding='utf-8').rstrip()}\n"
            for relative in sorted(kept_texts)
        )
        assert (
            f"\n{name} 1.18.0\n  bundle/node_modules/{name}/LICENSE\n\n"
            "  Its binaries compile in code from other projects; their texts follow.\n" + texts
        ) in text, name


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
