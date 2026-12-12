"""scripts/kas_al2_reuse.py: reusing a published AL2 release's pieces.

What these pin: the overlay holds exactly the files the AL2 release swapped in,
flat, with their modes and symlinks, in the shape ``kas_bundle_publish.py``
reads; the Node tarball is the published one, byte for byte; the publish
arguments name both with their sha256; nothing is written from a manifest whose
digest is not the one given; and a release on another Node or another
``onnxruntime-node`` exits 3 (rebuild) instead of reusing.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import sys
import tarfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX shell zstd stand-in")

_REPO = Path(__file__).resolve().parents[1]
_CDN = "https://cdn.example"
_FROM = "0.66.1-node22.30.0-al2.2"


def _load():
    spec = importlib.util.spec_from_file_location(
        "kas_al2_reuse", _REPO / "scripts" / "kas_al2_reuse.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("kas_al2_reuse", module)
    spec.loader.exec_module(module)
    return module


reuse = _load()
pub = reuse.pub


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _tar(members: list[tuple[str, bytes | str, int]], mode: str) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as tf:
        for name, data, perm in members:
            info = tarfile.TarInfo(name)
            info.mode, info.mtime = perm, 1_700_000_000
            if isinstance(data, str):
                info.type, info.linkname = tarfile.SYMTYPE, data
                tf.addfile(info)
            else:
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _engine(arch: str, ort: str, mode: str) -> bytes:
    d = f"node_modules/onnxruntime-node/bin/napi-v3/linux/{arch}/"
    return _tar(
        [
            (
                "node_modules/onnxruntime-node/package.json",
                json.dumps({"version": ort}).encode(),
                0o644,
            ),
            (d + "libonnxruntime.so.1", b"al2-lib-" + arch.encode(), 0o755),
            (d + "libonnxruntime.so.1.21.0", "libonnxruntime.so.1", 0o777),
            (d + "libonnxruntime_providers_shared.so", b"stock", 0o644),
            (d + "onnxruntime_binding.node", b"al2-binding", 0o755),
        ],
        mode,
    )


@pytest.fixture
def release(monkeypatch) -> dict[str, bytes]:
    """The AL2 release on a fake CDN; returns url -> bytes (mutable)."""
    base = f"{_CDN}/kas/{_FROM}"
    files: dict[str, bytes] = {}
    platforms, builds, prov = {}, {}, {}
    for arch in ("x64", "arm64"):
        key = f"linux-{arch}"
        engine, node = _engine(arch, "1.21.0", "w:xz"), f"node-{arch}".encode()
        files[f"{base}/kas-{key}.tar.xz"] = engine
        files[f"{base}/node-v22.30.0-{key}.tar.xz"] = node
        platforms[key] = {"file": f"kas-{key}.tar.xz", "sha256": _sha(engine)}
        builds[key] = {"file": f"node-v22.30.0-{key}.tar.xz", "sha256": _sha(node)}
        d = pub.ONNX_DIRS[key]
        prov[key] = {
            "onnx_overlay_replaced": [
                d + n
                for n in (
                    "libonnxruntime.so.1",
                    "libonnxruntime.so.1.21.0",
                    "onnxruntime_binding.node",
                )
            ]
        }
    manifest = {
        "version": _FROM,
        "platforms": platforms,
        "node": {"version": "22.30.0", "builds": builds},
    }
    files[f"{base}/manifest.json"] = json.dumps(manifest).encode()
    files[f"{base}/provenance.json"] = json.dumps({"engine": prov}).encode()
    monkeypatch.setattr(
        reuse.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(files[url])
    )
    return files


def _digest(files: dict[str, bytes]) -> str:
    return _sha(files[f"{_CDN}/kas/{_FROM}/manifest.json"])


@pytest.fixture
def kas(tmp_path, monkeypatch) -> Path:
    """The new KAS build drop on the AL2 release's onnxruntime-node: plain tars named
    .tar.zst, read through a ``zstd`` stand-in (CI hosts need not carry zstd)."""
    tool = tmp_path / "bin" / "zstd"
    tool.parent.mkdir()
    tool.write_text('#!/bin/sh\nshift 3\nexec cat "$1"\n', encoding="utf-8")
    tool.chmod(0o755)
    monkeypatch.setattr(reuse.shutil, "which", lambda name: str(tool) if name == "zstd" else None)
    d = tmp_path / "kas"
    d.mkdir()
    for arch in ("x64", "arm64"):
        (d / f"kas-linux-{arch}.tar.zst").write_bytes(_engine(arch, "1.21.0", "w"))
    return d


def test_writes_the_published_node_and_a_flat_overlay(release, kas, tmp_path):
    out = tmp_path / "out"
    args = reuse.reuse(_CDN, _FROM, _digest(release), "22.30.0", out, kas)
    node = out / "node-v22.30.0-linux-x64.tar.xz"
    assert node.read_bytes() == b"node-x64"
    overlay = out / "onnxruntime-node-1.21.0-al2-arm64.tar.xz"
    entries = pub.read_onnx_overlay(overlay, pub.sha256_of(overlay), "--onnx-overlay-linux-arm64")
    assert sorted(entries) == [
        "libonnxruntime.so.1",
        "libonnxruntime.so.1.21.0",
        "onnxruntime_binding.node",
    ]
    info, data = entries["libonnxruntime.so.1"]
    assert (data, info.mode) == (b"al2-lib-arm64", 0o755)
    assert entries["libonnxruntime.so.1.21.0"][0].linkname == "libonnxruntime.so.1"
    assert args[:4] == ["--node-linux-x64", str(node), "--node-linux-x64-sha256", _sha(b"node-x64")]
    assert args[6] == "--onnx-overlay-sha256"
    assert args[-2:] == ["--onnx-overlay-linux-arm64-sha256", pub.sha256_of(overlay)]
    assert (out / "publish-args.txt").read_text(encoding="utf-8").splitlines() == args
    assert not list(out.glob("from-kas-*"))


def test_a_manifest_with_another_digest_is_refused(release, kas, tmp_path):
    with pytest.raises(SystemExit) as exc:
        reuse.reuse(_CDN, _FROM, "0" * 64, "22.30.0", tmp_path / "out", kas)
    assert exc.value.code != reuse.NEEDS_REBUILD
    assert not (tmp_path / "out" / "publish-args.txt").exists()


def test_another_node_needs_a_rebuild(release, kas, tmp_path):
    with pytest.raises(SystemExit) as exc:
        reuse.reuse(_CDN, _FROM, _digest(release), "22.31.0", tmp_path / "out", kas)
    assert exc.value.code == reuse.NEEDS_REBUILD


def test_another_onnxruntime_in_the_new_engine_needs_a_rebuild(release, kas, tmp_path):
    (kas / "kas-linux-arm64.tar.zst").write_bytes(_engine("arm64", "1.22.0", "w"))
    with pytest.raises(SystemExit) as exc:
        reuse.reuse(_CDN, _FROM, _digest(release), "22.30.0", tmp_path / "out", kas)
    assert exc.value.code == reuse.NEEDS_REBUILD
    assert not (tmp_path / "out" / "publish-args.txt").exists()
