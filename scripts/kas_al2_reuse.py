#!/usr/bin/env python3
"""Take the Amazon Linux 2 pieces of a published AL2 release for a new engine release.

A new engine release on the same Node and the same ``onnxruntime-node`` keeps both
AL2 builds (``packaging/kas-al2/README.md``, "When to rebuild"), so they need not
be rebuilt: they are already inside the AL2 release the pin names. This reads them
back out of it, each byte checked against that release's manifest, whose own
sha256 is the pin's::

    <out>/node-v<N>-linux-<arch>.tar.xz                   (as published)
    <out>/onnxruntime-node-<ver>-al2-<arch>.tar.xz        (the overlay, flat)
    <out>/publish-args.txt                                (one argument per line)

``publish-args.txt`` holds the ``--node-linux-<arch>`` and
``--onnx-overlay-linux-<arch>`` flags, with their sha256 flags, that
``scripts/kas_bundle_publish.py`` takes to publish the new AL2 release.

It refuses, with exit status 3, when the new release needs a rebuild instead: its
Node is not the AL2 release's Node, or a new engine tarball (``--kas-dir``) carries
another ``onnxruntime-node`` version than the AL2 release. Every other failure
exits 1.

Example::

    python3 scripts/kas_al2_reuse.py --cdn-base https://kas.crew.kiro.dev \\
        --from-version 0.66.127-node22.23.4-al2.2 --from-sha256 <hex> \\
        --node-version 22.23.4 --kas-dir ./tarballs --out ./al2-pieces
"""

from __future__ import annotations

import argparse
import io
import json
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kas_bundle_publish as pub  # noqa: E402

#: Exit status when the pieces cannot be reused and must be rebuilt.
NEEDS_REBUILD = 3
ARCHES = ("x64", "arm64")
ORT_PACKAGE_JSON = "node_modules/onnxruntime-node/package.json"


def _rebuild(reason: str) -> None:
    print(f"AL2 pieces must be rebuilt: {reason}", file=sys.stderr)
    sys.exit(NEEDS_REBUILD)


def _get(url: str, dest: Path, cdn_base: str) -> None:
    # Only the caller's https CDN base is ever opened; every byte read from it is
    # checked against a sha256 before use.
    if not url.startswith(cdn_base.rstrip("/") + "/"):
        sys.exit(f"refusing to fetch outside {cdn_base}: {url}")
    tmp = dest.with_suffix(dest.suffix + ".part")
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- https --cdn-base only (checked in main), every file sha256-checked
    resp = urllib.request.urlopen(url, timeout=600)
    with resp, open(tmp, "wb") as out:
        shutil.copyfileobj(resp, out)
    tmp.replace(dest)


def _member(names: list[str], suffix: str) -> str | None:
    """The one member whose path is *suffix* or ends in ``/`` + *suffix*."""
    hits = [n for n in names if n.removeprefix("./") == suffix or n.endswith("/" + suffix)]
    if len(hits) > 1:
        sys.exit(f"more than one {suffix} in the tarball: {hits}")
    return hits[0] if hits else None


def _ort_version_xz(tar: tarfile.TarFile) -> str:
    name = _member(tar.getnames(), ORT_PACKAGE_JSON)
    fh = tar.extractfile(name) if name else None
    if fh is None:
        sys.exit(f"no {ORT_PACKAGE_JSON} in the AL2 engine tarball")
    return json.load(fh)["version"]


def _ort_version_zst(path: Path) -> str:
    """``onnxruntime-node``'s version inside a KAS build's ``.tar.zst``, streamed."""
    zstd = shutil.which("zstd")
    if not zstd:
        sys.exit(f"reading {path.name} needs a 'zstd' executable on PATH")
    found = None
    with subprocess.Popen(
        [zstd, "-d", "-c", "--", str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as proc:
        assert proc.stdout is not None
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
            for m in tar:
                n = m.name.removeprefix("./")
                if m.isfile() and (n == ORT_PACKAGE_JSON or n.endswith("/" + ORT_PACKAGE_JSON)):
                    fh = tar.extractfile(m)
                    assert fh is not None
                    found = json.load(fh)["version"]
                    break
        proc.stdout.close()
    if found is None:
        sys.exit(f"no {ORT_PACKAGE_JSON} in {path.name}")
    return found


def _write_overlay(tar: tarfile.TarFile, onnx_dir: str, replaced: list[str], dest: Path) -> None:
    """Copy the *replaced* members of *onnx_dir* out of *tar* as a flat overlay tarball."""
    names = tar.getnames()
    with tarfile.open(dest, "w:xz") as out:
        for full in replaced:
            if not full.startswith(onnx_dir) or "/" in full[len(onnx_dir) :]:
                sys.exit(f"provenance names {full!r}, which is not a file in {onnx_dir}")
            base = full[len(onnx_dir) :]
            name = _member(names, full)
            if name is None:
                sys.exit(f"the AL2 engine tarball has no {full}")
            m = tar.getmember(name)
            info = tarfile.TarInfo(base)
            info.mode, info.mtime = m.mode, m.mtime
            if m.issym():
                info.type, info.linkname = tarfile.SYMTYPE, m.linkname
                out.addfile(info)
            elif m.isfile():
                fh = tar.extractfile(m)
                assert fh is not None
                data = fh.read()
                info.size = len(data)
                out.addfile(info, io.BytesIO(data))
            else:
                sys.exit(f"{full} is neither a file nor a symlink")


def reuse(
    cdn_base: str,
    from_version: str,
    from_sha256: str,
    node_version: str,
    out: Path,
    kas_dir: Path,
) -> list[str]:
    """Write the pieces into *out*; return the publish arguments."""
    out.mkdir(parents=True, exist_ok=True)
    base = f"{cdn_base.rstrip('/')}/kas/{from_version}"
    manifest_path = out / "from-manifest.json"
    _get(f"{base}/manifest.json", manifest_path, cdn_base)
    pub._expect_sha256(manifest_path, from_sha256, "--from-sha256")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("version") != from_version:
        sys.exit(f"{base}/manifest.json names version {manifest.get('version')!r}")
    if manifest["node"]["version"] != node_version:
        _rebuild(f"Node {node_version} is not the AL2 release's Node {manifest['node']['version']}")
    # Which files the AL2 release swapped in. The list only chooses names: every
    # byte still comes from the engine tarball the pinned manifest checks.
    prov_path = out / "from-provenance.json"
    _get(f"{base}/{pub.PROVENANCE_NAME}", prov_path, cdn_base)
    provenance = json.loads(prov_path.read_text(encoding="utf-8"))

    args: list[str] = []
    for arch in ARCHES:
        key = f"linux-{arch}"
        node = manifest["node"]["builds"][key]
        engine = manifest["platforms"][key]
        replaced = (provenance.get("engine", {}).get(key) or {}).get("onnx_overlay_replaced")
        if not replaced:
            sys.exit(f"{from_version} carries no AL2 onnxruntime overlay for {key}")
        for ref in (node, engine):
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", ref["file"]):
                sys.exit(f"bad file name in manifest: {ref['file']!r}")
        node_path = out / node["file"]
        _get(f"{base}/{node['file']}", node_path, cdn_base)
        pub._expect_sha256(node_path, node["sha256"], f"{key} Node")
        engine_path = out / f"from-{engine['file']}"
        _get(f"{base}/{engine['file']}", engine_path, cdn_base)
        pub._expect_sha256(engine_path, engine["sha256"], f"{key} engine")
        with tarfile.open(engine_path, "r:xz") as tar:
            ort = _ort_version_xz(tar)
            new = _ort_version_zst(kas_dir / f"kas-{key}.tar.zst")
            if new != ort:
                _rebuild(f"{key} moves onnxruntime-node {ort} -> {new}")
            overlay = out / f"onnxruntime-node-{ort}-al2-{arch}.tar.xz"
            _write_overlay(tar, pub.ONNX_DIRS[key], replaced, overlay)
        engine_path.unlink()
        overlay_flag = "--onnx-overlay-sha256" if arch == "x64" else f"--onnx-overlay-{key}-sha256"
        args += [f"--node-{key}", str(node_path), f"--node-{key}-sha256", node["sha256"]]
        args += [f"--onnx-overlay-{key}", str(overlay), overlay_flag, pub.sha256_of(overlay)]
        print(f"  ✓ {key}: {node['file']}, onnxruntime-node {ort} overlay")
    (out / "publish-args.txt").write_text("\n".join(args) + "\n", encoding="utf-8")
    return args


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--cdn-base", required=True, help="https:// url serving kas/<version>/")
    ap.add_argument("--from-version", required=True, help="the AL2 release to take pieces from")
    ap.add_argument("--from-sha256", required=True, help="sha256 of its manifest.json")
    ap.add_argument("--node-version", required=True, help="the new release's Node, e.g. 22.23.4")
    ap.add_argument(
        "--kas-dir", required=True, type=Path, help="the new KAS build drop (kas-*.tar.zst)"
    )
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args()
    if not args.cdn_base.lower().startswith("https://"):
        ap.error("--cdn-base must be an https:// url")
    reuse(
        args.cdn_base,
        args.from_version,
        args.from_sha256,
        args.node_version,
        args.out,
        args.kas_dir,
    )
    print(f"Wrote {args.out / 'publish-args.txt'}")


if __name__ == "__main__":
    main()
