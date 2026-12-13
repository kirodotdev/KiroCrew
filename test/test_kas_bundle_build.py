"""scripts/kas_bundle_build.py: what goes into a self-built KAS engine tarball.

What these pin: only ``@kiro/agent``'s server and the dependency closure of its
declared externals are kept, each package found the way Node resolves it; a
package npm would skip for the platform is left out; other platforms' native
directories and helper executables are dropped and the target's kept; a
versioned ``.so`` copy becomes a symlink; a Kiro-owned sourcemap or raw source,
an unminified server or missing notices refuse the pack; and the output must
lie outside the checkout.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tarfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks and shell stand-ins")

_REPO = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location(
        "kas_bundle_build", _REPO / "scripts" / "kas_bundle_build.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("kas_bundle_build", module)
    spec.loader.exec_module(module)
    return module


build = _load()
MINIFIED = ("x" * 500 + "\n") * 4


def _pkg(d: Path, name: str, **meta) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    (d / "package.json").write_text(json.dumps({"name": name, **meta}), encoding="utf-8")
    return d


def _write(path: Path, data: str | bytes = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())


@pytest.fixture
def modules(tmp_path) -> Path:
    """An npm install of a fake ``@kiro/agent`` with natives for several platforms."""
    nm = tmp_path / "install" / "node_modules"
    agent = _pkg(
        nm / "@kiro/agent",
        "@kiro/agent",
        bin={"kiro-agent": "dist/server/acp-server.js"},
        dependencies={"onnx": "1", "inlined": "1"},
    )
    _write(agent / "dist/server/acp-server.js", MINIFIED)
    _write(
        agent / "dist/server/acp-server.externals.json",
        json.dumps({"externals": ["onnx", "rg", "canvas"]}),
    )
    _write(agent / "dist/server/types.d.ts")
    _write(agent / "dist/chunk-abc.js")
    _write(agent / "dist/kiro-sandbox-windows-x64.exe")
    _write(agent / "THIRD-PARTY-NOTICES")
    _pkg(nm / "inlined", "inlined")
    onnx = _pkg(nm / "onnx", "onnx", dependencies={"common": "1"})
    for os_, cpu in (("linux", "x64"), ("linux", "arm64"), ("win32", "x64")):
        _write(onnx / f"bin/napi-v3/{os_}/{cpu}/binding.node", f"{os_}{cpu}")
    _write(onnx / "bin/napi-v3/linux/x64/libort.so.1", b"lib")
    _write(onnx / "bin/napi-v3/linux/x64/libort.so.1.21.0", b"lib")
    _write(onnx / "lib/index.js.map")
    # Nested: onnx's own copy of common wins over the hoisted one.
    _pkg(onnx / "node_modules/common", "common", version="2")
    _pkg(nm / "common", "common", version="1")
    rg = _pkg(nm / "rg", "rg", optionalDependencies={"rg-linux-x64": "1", "rg-win32-x64": "1"})
    _write(rg / "prebuilds/linux-x64/rg.node")
    _write(rg / "prebuilds/darwin-x64+arm64/rg.node")
    _pkg(nm / "rg-linux-x64", "rg-linux-x64", os=["linux"], cpu=["x64"])
    _pkg(nm / "rg-win32-x64", "rg-win32-x64", os=["win32"], cpu=["x64"])
    return nm


def _files(stage: Path) -> set[str]:
    return {p.relative_to(stage).as_posix() for p in stage.rglob("*") if not p.is_dir()}


def test_keeps_the_server_and_the_externals_closure_for_the_target(modules, tmp_path):
    stage = tmp_path / "stage"
    build.assemble(modules, build.TARGETS["linux-x64"], stage)
    files = _files(stage)
    a = "node_modules/@kiro/agent/"
    assert {
        a + "dist/server/acp-server.js",
        a + "dist/server/types.d.ts",
        a + "THIRD-PARTY-NOTICES",
    } <= files
    assert a + "dist/chunk-abc.js" not in files
    assert a + "dist/kiro-sandbox-windows-x64.exe" not in files
    assert not any(f.startswith("node_modules/inlined/") for f in files)
    assert "node_modules/onnx/node_modules/common/package.json" in files
    assert "node_modules/common/package.json" not in files
    assert "node_modules/onnx/bin/napi-v3/linux/x64/binding.node" in files
    assert not any("/arm64/" in f or "/win32/" in f for f in files)
    assert "node_modules/onnx/lib/index.js.map" not in files
    assert "node_modules/rg-linux-x64/package.json" in files
    assert not any(f.startswith("node_modules/rg-win32-x64/") for f in files)
    assert "node_modules/rg/prebuilds/linux-x64/rg.node" in files
    assert "node_modules/rg/prebuilds/darwin-x64+arm64/rg.node" not in files
    versioned = stage / "node_modules/onnx/bin/napi-v3/linux/x64/libort.so.1.21.0"
    assert versioned.is_symlink() and os.readlink(versioned) == "libort.so.1"


def test_windows_keeps_its_own_helper_and_darwin_reads_both_architectures(modules, tmp_path):
    win = tmp_path / "win"
    build.assemble(modules, build.TARGETS["win32-x64"], win)
    files = _files(win)
    assert "node_modules/@kiro/agent/dist/kiro-sandbox-windows-x64.exe" in files
    assert "node_modules/rg-win32-x64/package.json" in files
    assert build._platform_dir_kept(
        ("prebuilds", "darwin-x64+arm64", "rg.node"), build.TARGETS["darwin-universal"]
    )


@pytest.mark.parametrize(
    "spoil, message",
    [
        (
            lambda nm: _write(nm / "@kiro/agent/dist/server/acp-server.js", "a\n" * 50),
            "not minified",
        ),
        (lambda nm: (nm / "@kiro/agent/THIRD-PARTY-NOTICES").unlink(), "THIRD-PARTY-NOTICES"),
        (lambda nm: _write(nm / "@kiro/agent/dist/x.js.map"), "sourcemap"),
        (lambda nm: _write(nm / "@kiro/agent/dist/src/x.ts"), "raw source"),
        (lambda nm: (nm / "onnx/bin/napi-v3/linux/x64/binding.node").unlink(), "no native files"),
    ],
)
def test_refuses_what_it_cannot_vouch_for(modules, tmp_path, spoil, message):
    spoil(modules)
    with pytest.raises(SystemExit, match=message):
        build.assemble(modules, build.TARGETS["linux-x64"], tmp_path / "stage")


def test_pack_writes_an_owner_free_sorted_tar(modules, tmp_path, monkeypatch):
    tool = tmp_path / "bin" / "zstd"
    _write(
        tool,
        '#!/bin/sh\nwhile [ "$1" != "-o" ]; do shift; done\nout="$2"; shift 3\ncp "$1" "$out"\n',
    )
    tool.chmod(0o755)
    monkeypatch.setattr(build.shutil, "which", lambda name: str(tool) if name == "zstd" else None)
    stage = tmp_path / "stage"
    build.assemble(modules, build.TARGETS["linux-x64"], stage)
    dest = tmp_path / "kas-linux-x64.tar.zst"
    build.pack(stage, dest)
    with tarfile.open(dest) as tar:
        members = tar.getmembers()
    assert all(m.name.startswith("node_modules") for m in members)
    assert {(m.uid, m.gid, m.uname, m.gname) for m in members} == {(0, 0, "", "")}
    names = [m.name for m in members]
    assert names == sorted(names, key=lambda n: n.split("/"))
    assert {m.mtime for m in members} == {build.MTIME}
    # A rebuild of the same tree, with fresh directory and symlink times, packs
    # to the same bytes: what lets a rerun finish a half-done upload.
    again = tmp_path / "again"
    build.assemble(modules, build.TARGETS["linux-x64"], again)
    os.utime(again / "node_modules", (1, 1))
    second = tmp_path / "second.tar.zst"
    build.pack(again, second)
    assert second.read_bytes() == dest.read_bytes()


def test_out_and_work_must_lie_outside_the_checkout(monkeypatch, tmp_path):
    for flag in ("--out", "--work"):
        args = [
            "--version",
            "0.66.157",
            "--out",
            str(tmp_path / "o"),
            "--work",
            str(tmp_path / "w"),
        ]
        args[args.index(flag) + 1] = str(_REPO / "build" / "kas")
        monkeypatch.setattr(sys, "argv", ["kas_bundle_build.py", *args])
        with pytest.raises(SystemExit):
            build.main()
