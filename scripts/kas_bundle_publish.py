#!/usr/bin/env python3
"""Publish a KAS engine release the way ``kirocrew kas install`` consumes it.

Takes the engine tarballs a KAS build produced (``kas-<platform>.tar.zst`` for
each of ``linux-x64``, ``linux-arm64``, ``darwin-universal``, ``win32-x64``),
adds one official Node build per host architecture from nodejs.org -- verified
against that release's ``SHASUMS256.txt`` -- and writes the manifest
:mod:`kiro_crew.acp.kas_bundle` reads::

    <out>/kas/<version>/kas-*.tar.xz         (recompressed from the build's .tar.zst)
    <out>/kas/<version>/node-v<N>-*.{tar.xz,zip}
    <out>/kas/<version>/manifest.json

    <out>/kas/<version>/provenance.json      (where each artifact came from)

For an Amazon Linux 2 release (``packaging/kas-al2/``) optional inputs replace
Linux pieces per architecture (``x64``, ``arm64``), each pinned by a sha256 the
caller supplies: ``--node-linux-<arch>`` uses a local Node tarball for that Node
key instead of nodejs.org's (every other key still comes from nodejs.org), and
``--onnx-overlay-linux-<arch>`` swaps the files in that engine's
``onnxruntime-node/bin/napi-v3/linux/<arch>/`` for the overlay's. All are
recorded in ``provenance.json``; the manifest's own shape does not change.

With ``--s3 s3://<bucket>`` the same tree is uploaded with the ``aws`` CLI, one
conditional put per file, so a published object is never replaced: a key that
already exists passes only when ``--cdn-base`` serves the same bytes there. The
script never reads a credential itself; the CLI resolves its own. Nothing points
at a "current" release: each Kiro Crew release pins the one version it runs.

Why a Node per architecture when the engine's Mac build is universal: Node
ships no universal binary, so ``node.builds`` is keyed by ``<os>-<arch>`` and
the installer picks the one for its host. The engine's own ``platforms`` map
keeps the engine's build matrix untouched.

Example::

    python3 scripts/kas_bundle_publish.py \\
        --kas-dir ~/kas-build/0.66.33 --version 0.66.33 \\
        --node-version 22.23.3 --out ./publish \\
        --s3 s3://<bucket behind kas.crew.kiro.dev> --cdn-base https://kas.crew.kiro.dev
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import lzma
import mimetypes
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

NODE_DIST = "https://nodejs.org/dist"
#: ``kirocrew`` host key -> nodejs.org archive name suffix.
NODE_BUILDS = {
    "linux-x64": "linux-x64.tar.xz",
    "linux-arm64": "linux-arm64.tar.xz",
    "darwin-x64": "darwin-x64.tar.xz",
    "darwin-arm64": "darwin-arm64.tar.xz",
    "win32-x64": "win-x64.zip",
}
ENGINE_PLATFORMS = ("linux-x64", "linux-arm64", "darwin-universal", "win32-x64")
#: The engine's declared floor (``@kiro/agent`` ``engines.node``); refuse older.
NODE_MIN = (22, 13, 0)
#: Written beside manifest.json; the installer never reads it.
PROVENANCE_NAME = "provenance.json"


def _script_commit() -> str:
    """This checkout's commit, or ``unknown`` outside git (with ``-dirty`` when modified)."""
    here = Path(__file__).resolve().parent
    try:
        sha = subprocess.run(
            ["git", "-C", str(here), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            timeout=30,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "-C", str(here), "status", "--porcelain"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            timeout=30,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return sha + ("-dirty" if dirty else "")


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ref(path: Path) -> dict:
    return {"file": path.name, "sha256": sha256_of(path), "size": path.stat().st_size}


def fetch(url: str, dest: Path) -> None:
    # Every url this script opens is NODE_DIST + a path it assembled from a
    # validated version and a fixed archive name; refuse anything else so a
    # future caller cannot hand it a file:// or foreign host.
    if not url.startswith(NODE_DIST + "/"):
        sys.exit(f"refusing to fetch outside {NODE_DIST}: {url}")
    if dest.exists():
        return
    print(f"  GET {url}")
    tmp = dest.with_suffix(dest.suffix + ".part")
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- host pinned to NODE_DIST above, https only, and every byte is checked against SHASUMS256.txt
    resp = urllib.request.urlopen(url, timeout=600)
    with resp, open(tmp, "wb") as out:
        shutil.copyfileobj(resp, out)
    tmp.replace(dest)


def _expect_sha256(path: Path, want: str, what: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{64}", want):
        sys.exit(f"{what}: expected sha256 must be 64 lowercase hex digits")
    actual = sha256_of(path)
    if actual != want:
        sys.exit(f"{what}: {path.name} has sha256 {actual}, expected {want}")
    return actual


#: Linux Node keys a local build may replace -> the ELF ``e_machine`` its
#: ``bin/node`` must carry (EM_X86_64, EM_AARCH64). Checked before the binary is
#: run, because under binfmt emulation a binary of the other architecture runs too.
LOCAL_NODE_ELF_MACHINES = {"linux-x64": 62, "linux-arm64": 183}
LOCAL_NODE_KEYS = tuple(LOCAL_NODE_ELF_MACHINES)


def _elf_machine(head: bytes) -> int | None:
    """``e_machine`` of a 64-bit little-endian ELF header, else None."""
    if len(head) < 20 or head[:4] != b"\x7fELF" or head[4] != 2 or head[5] != 1:
        return None
    return int.from_bytes(head[18:20], "little")


def _check_node_tarball(path: Path, version: str, key: str = "linux-x64") -> None:
    """Refuse a local Linux Node tarball the installer would not accept.

    The installer finds ``bin/node`` under the archive's one top directory and
    requires ``node --version`` to print exactly ``v<version>``, the layout and
    answer of nodejs.org's ``node-v<version>-<key>.tar.xz``. The binary is run
    here, so this needs a Linux host that can execute *key*'s binaries: one of
    that architecture, or one with binfmt emulation for it (publishing x64 and
    arm64 builds in one release needs one of the two). Anything else is refused
    rather than publish an unverified Node.
    """
    top = f"node-v{version}-{key}"
    cannot_run = f"{path.name}: checking 'node --version' needs a host that runs {key} binaries"
    try:
        with tarfile.open(path, "r:xz") as tar:
            names = tar.getnames()
            member = tar.getmember(f"{top}/bin/node")
            if not member.isfile():
                sys.exit(f"{path.name}: {top}/bin/node is not a regular file")
            if any(n != top and not n.startswith(top + "/") for n in names):
                sys.exit(f"{path.name}: every member must sit under {top}/")
            if platform.system() != "Linux":
                sys.exit(cannot_run)
            fh = tar.extractfile(member)
            assert fh is not None
            with tempfile.TemporaryDirectory() as tmp:
                node = Path(tmp) / "node"
                with fh, open(node, "wb") as out:
                    shutil.copyfileobj(fh, out)
                node.chmod(0o755)
                with open(node, "rb") as nf:
                    machine = _elf_machine(nf.read(20))
                if machine != LOCAL_NODE_ELF_MACHINES[key]:
                    sys.exit(
                        f"{path.name}: {top}/bin/node is not a 64-bit {key} ELF binary "
                        f"(e_machine {machine})"
                    )
                try:
                    got = subprocess.run(
                        [str(node), "--version"],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        timeout=60,
                    ).stdout.strip()
                except OSError as exc:
                    # ENOEXEC: a foreign architecture with no emulation registered.
                    sys.exit(f"{cannot_run} ({exc})")
    except (tarfile.TarError, KeyError, OSError, lzma.LZMAError) as exc:
        sys.exit(f"{path.name}: not a {top}.tar.xz layout ({exc})")
    if got != f"v{version}":
        sys.exit(f"{path.name}: node --version printed {got!r}, expected 'v{version}'")


def node_builds(
    version: str, out_dir: Path, local: dict[str, tuple[Path, str]] | None = None
) -> dict[str, dict]:
    """Every Node build the manifest names, from nodejs.org unless *local* has its key.

    *local* maps a key of :data:`LOCAL_NODE_KEYS` to ``(tarball, expected sha256)``.
    """
    local = local or {}
    for key in local:
        if key not in LOCAL_NODE_KEYS:
            sys.exit(f"a local Node build can replace only {', '.join(LOCAL_NODE_KEYS)}, not {key}")
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        sys.exit(f"Node version must look like 22.23.3, got {version!r}")
    parts = tuple(int(x) for x in version.split("."))
    if parts < NODE_MIN:
        sys.exit(f"Node {version} is below the engine's floor {'.'.join(map(str, NODE_MIN))}")
    base = f"{NODE_DIST}/v{version}"
    sums_path = out_dir / f"SHASUMS256-v{version}.txt"
    fetch(f"{base}/SHASUMS256.txt", sums_path)
    sums = {}
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        digest, _, name = line.partition("  ")
        sums[name.strip()] = digest.strip()
    builds: dict[str, dict] = {}
    for key, suffix in NODE_BUILDS.items():
        name = f"node-v{version}-{suffix}"
        dest = out_dir / name
        if key in local:
            src, want = local[key]
            _expect_sha256(src, want, f"--node-{key}")
            _check_node_tarball(src, version, key)
            # Published under nodejs.org's name, so the installer's lookup is unchanged.
            tmp = dest.with_suffix(dest.suffix + ".part")
            shutil.copyfile(src, tmp)
            tmp.replace(dest)
            builds[key] = ref(dest)
            if builds[key]["sha256"] != want:
                sys.exit(f"{name}: copy does not hash to {want}")
            print(f"  ✓ {name} (local build, sha256 {want})")
            continue
        fetch(f"{base}/{name}", dest)
        actual = sha256_of(dest)
        if sums.get(name) != actual:
            sys.exit(f"{name}: sha256 {actual} does not match nodejs.org SHASUMS256.txt")
        builds[key] = {"file": name, "sha256": actual, "size": dest.stat().st_size}
        print(f"  ✓ {name}")
    sums_path.unlink()
    return builds


def _recompress_zst_to_xz(src: Path, dest: Path) -> None:
    """Rewrite a ``.tar.zst`` engine tarball as ``.tar.xz``, byte-identical inside.

    The KAS build emits zstd, but CPython 3.12 cannot read zstd without a third
    party package or a ``zstd`` executable, and stock macOS and Windows have
    neither. xz is read by ``tarfile`` on every supported interpreter with nothing
    but the standard library, so that is what the published manifest names. The
    tar stream is not re-packed: zstd is decoded and lzma encoded over the same
    bytes, so member names, modes and contents are exactly the KAS build's.
    """
    zstd = shutil.which("zstd")
    if not zstd:
        sys.exit(f"recompressing {src.name} needs a 'zstd' executable on PATH")
    tmp = dest.with_suffix(dest.suffix + ".part")
    with (
        subprocess.Popen(
            [zstd, "-d", "-c", "--", str(src)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        ) as proc,
        lzma.open(tmp, "wb", preset=6) as out,
    ):
        assert proc.stdout is not None
        shutil.copyfileobj(proc.stdout, out, 1 << 20)
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        sys.exit(f"zstd exited {proc.returncode} while reading {src.name}")
    tmp.replace(dest)


#: Where onnxruntime-node keeps each Linux engine's native files inside it.
ONNX_DIRS = {
    "linux-x64": "node_modules/onnxruntime-node/bin/napi-v3/linux/x64/",
    "linux-arm64": "node_modules/onnxruntime-node/bin/napi-v3/linux/arm64/",
}
ONNX_X64_DIR = ONNX_DIRS["linux-x64"]


def read_onnx_overlay(
    path: Path, want_sha256: str, flag: str = "--onnx-overlay-linux-x64"
) -> dict[str, tuple[tarfile.TarInfo, bytes]]:
    """The overlay tarball's members by name: flat regular files and symlinks only.

    ``packaging/kas-al2/build-onnxruntime.sh`` writes it: ``libonnxruntime.so.1``,
    the ``libonnxruntime.so.<ver>`` symlink and ``onnxruntime_binding.node``.
    """
    _expect_sha256(path, want_sha256, flag)
    entries: dict[str, tuple[tarfile.TarInfo, bytes]] = {}
    with tarfile.open(path, "r:*") as tar:
        for m in tar.getmembers():
            name = m.name.removeprefix("./")
            if not name or "/" in name or name in ("..", "."):
                sys.exit(f"overlay member {m.name!r} must be a bare file name")
            if m.issym():
                if "/" in m.linkname:
                    sys.exit(f"overlay symlink {name} -> {m.linkname} must stay in its directory")
                entries[name] = (m, b"")
            elif m.isfile():
                fh = tar.extractfile(m)
                assert fh is not None
                entries[name] = (m, fh.read())
            else:
                sys.exit(f"overlay member {name} is neither a file nor a symlink")
    if not entries:
        sys.exit(f"{path.name}: overlay is empty")
    return entries


def _repack_with_overlay(
    src: Path,
    dest: Path,
    overlay: dict[str, tuple[tarfile.TarInfo, bytes]],
    onnx_dir: str = ONNX_X64_DIR,
) -> None:
    """Rewrite *src* (``.tar.zst``) as ``.tar.xz`` with the files in *onnx_dir* swapped.

    Unlike :func:`_recompress_zst_to_xz` the tar stream IS re-packed, so the
    result is not byte-identical inside: every member keeps its name, mode,
    owner and mtime, and only the overlaid ones get new contents (a regular file
    stays a regular file, a symlink a symlink, or this refuses). Every overlay
    name must replace at least one member.
    """
    zstd = shutil.which("zstd")
    if not zstd:
        sys.exit(f"repacking {src.name} needs a 'zstd' executable on PATH")
    hits = dict.fromkeys(overlay, 0)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with (
        subprocess.Popen(
            [zstd, "-d", "-c", "--", str(src)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        ) as proc,
        lzma.open(tmp, "wb", preset=6) as raw,
    ):
        assert proc.stdout is not None
        with (
            tarfile.open(fileobj=proc.stdout, mode="r|") as tin,
            tarfile.open(fileobj=raw, mode="w|", format=tin.format) as tout,
        ):
            for m in tin:
                head, _, base = m.name.removeprefix("./").rpartition("/")
                in_dir = head + "/" == onnx_dir or (head + "/").endswith("/" + onnx_dir)
                if in_dir:
                    if base in overlay:
                        new, data = overlay[base]
                        if new.issym() != m.issym() or new.isfile() != m.isfile():
                            sys.exit(f"{m.name}: overlay changes the member's type")
                        hits[base] += 1
                        out = tarfile.TarInfo(m.name)
                        for attr in ("mode", "uid", "gid", "uname", "gname", "mtime", "type"):
                            setattr(out, attr, getattr(m, attr))
                        if m.issym():
                            out.linkname = new.linkname
                            tout.addfile(out)
                        else:
                            out.size = len(data)
                            tout.addfile(out, io.BytesIO(data))
                        continue
                tout.addfile(m, tin.extractfile(m) if m.isfile() else None)
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        sys.exit(f"zstd exited {proc.returncode} while reading {src.name}")
    missing = sorted(n for n, c in hits.items() if c == 0)
    if missing:
        tmp.unlink(missing_ok=True)
        sys.exit(f"{src.name}: no {onnx_dir}{', '.join(missing)} to replace")
    tmp.replace(dest)


def _xz_is_complete(path: Path) -> bool:
    """True when *path* decompresses to its end without error."""
    try:
        with lzma.open(path, "rb") as fh:
            while fh.read(1 << 20):
                pass
    except (OSError, lzma.LZMAError, EOFError):
        return False
    return True


def engine_platforms(
    kas_dir: Path,
    out_dir: Path,
    onnx_overlays: dict[str, tuple[dict[str, tuple[tarfile.TarInfo, bytes]], str]] | None = None,
    sources: dict[str, dict] | None = None,
) -> dict[str, dict]:
    """Write one ``.tar.xz`` per engine platform; fill *sources* for provenance.

    *onnx_overlays* maps a key of :data:`ONNX_DIRS` to ``(read_onnx_overlay(...),
    its sha256)``: each is applied to that platform only, after its tarball passed
    the upstream manifest's sha256.
    """
    sources = {} if sources is None else sources
    onnx_overlays = onnx_overlays or {}
    platforms: dict[str, dict] = {}
    upstream = kas_dir / "manifest.json"
    declared = {}
    if upstream.is_file():
        declared = json.loads(upstream.read_text(encoding="utf-8")).get("platforms") or {}
    for key in ENGINE_PLATFORMS:
        name = (declared.get(key) or {}).get("file") or f"kas-{key}.tar.zst"
        src = kas_dir / name
        if not src.is_file():
            print(f"  ! no engine tarball for {key} ({src.name}); skipping that platform")
            continue
        if declared.get(key) and declared[key].get("sha256") != sha256_of(src):
            sys.exit(f"{name}: sha256 differs from the upstream manifest.json beside it")
        overlay = onnx_overlays.get(key)
        if overlay is not None and not name.endswith(".tar.zst"):
            sys.exit(f"--onnx-overlay-{key} needs the KAS build's .tar.zst, got {name}")
        src_sha = sha256_of(src)
        sources[key] = {"engine_upstream": name, "engine_upstream_sha256": src_sha}
        if name.endswith(".tar.zst"):
            dest = out_dir / (name[: -len(".tar.zst")] + ".tar.xz")
            # An xz already at the destination is kept only if it is a complete
            # archive AND was made from this exact source (and overlay): the
            # sidecar records them at recompression time, so a run against a
            # refreshed upstream drop (same filename, new bytes) regenerates
            # instead of pinning the previous drop's archive under the new manifest.
            made_from = src_sha if overlay is None else f"{src_sha} onnx-overlay {overlay[1]}"
            sidecar = dest.with_suffix(dest.suffix + ".src-sha256")
            if dest.exists():
                stale = not _xz_is_complete(dest)
                if stale:
                    print(f"  ! {dest.name} is truncated; regenerating")
                elif not (sidecar.is_file() and sidecar.read_text().strip() == made_from):
                    stale = True
                    print(f"  ! {dest.name} was made from a different input; regenerating")
                if stale:
                    dest.unlink()
                    sidecar.unlink(missing_ok=True)
            if not dest.exists():
                if overlay is None:
                    print(f"  ~ {name} -> {dest.name} (recompressing; no stdlib zstd on 3.12)")
                    _recompress_zst_to_xz(src, dest)
                else:
                    print(f"  ~ {name} -> {dest.name} (repacking with the onnxruntime overlay)")
                    _repack_with_overlay(src, dest, overlay[0], ONNX_DIRS[key])
                sidecar.write_text(made_from + "\n")
            if overlay is not None:
                sources[key]["onnx_overlay_sha256"] = overlay[1]
                sources[key]["onnx_overlay_replaced"] = [
                    ONNX_DIRS[key] + n for n in sorted(overlay[0])
                ]
        else:
            dest = out_dir / name
            # Through a sibling and one rename, so an interrupted copy never leaves a
            # partial file at the final name for a rerun to pin; and a destination that
            # is already there is checked against its source, never trusted.
            if dest.exists() and sha256_of(dest) != sha256_of(src):
                dest.unlink()
            if not dest.exists():
                tmp = dest.with_suffix(dest.suffix + ".part")
                shutil.copyfile(src, tmp)
                tmp.replace(dest)
        platforms[key] = ref(dest)
        print(f"  ✓ {dest.name}")
    if not platforms:
        sys.exit(f"no kas-*.tar.zst found in {kas_dir}")
    for key in onnx_overlays:
        if key not in platforms:
            sys.exit(f"--onnx-overlay-{key} given but there is no {key} engine tarball")
    return platforms


def _published_sha256(url: str) -> str:
    # The url is the caller's https --cdn-base plus a key this script built.
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- https only (checked in main), read-only GET, bytes only hashed
    resp = urllib.request.urlopen(url, timeout=600)
    digest = hashlib.sha256()
    with resp:
        for chunk in iter(lambda: resp.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def upload(out_root: Path, version: str, s3_base: str, *, cdn_base: str, dry_run: bool) -> None:
    """Write each release file once. The same rule as publish-linux.yml and
    publish-cli.yml: a conditional put (``If-None-Match: *``) never replaces an
    object, and a 412 (the key exists) is success only when the bytes the CDN
    serves at that key are this run's bytes, so a rerun of the same release
    goes through and a different build under a used ``--version`` stops. The
    compare reads the public CDN, so the upload credential needs no S3 read."""
    bucket, _, prefix = s3_base.removeprefix("s3://").strip("/").partition("/")
    release = out_root / "kas" / version
    # The .src-sha256 sidecars are local recompression bookkeeping, not release files.
    # manifest.json goes last: a served manifest then means every file it lists is
    # served, which is what a rerun reads to tell a finished release from a half one.
    # provenance.json goes just before it, after every byte the manifest pins.
    files = sorted(
        (p for p in release.iterdir() if p.is_file() and not p.name.endswith(".src-sha256")),
        key=lambda p: (p.name == "manifest.json", p.name == PROVENANCE_NAME, p.name),
    )
    for path in files:
        key = "/".join(part for part in (prefix, "kas", version, path.name) if part)
        cmd = ["aws", "s3api", "put-object", "--bucket", bucket, "--key", key]
        cmd += ["--body", str(path), "--if-none-match", "*"]
        cmd += ["--content-type", mimetypes.guess_type(path.name)[0] or "binary/octet-stream"]
        print("  $", " ".join(cmd))
        if dry_run:
            continue
        done = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace"
        )
        if done.returncode == 0:
            continue
        if "PreconditionFailed" not in done.stderr:
            sys.stderr.write(done.stderr)
            sys.exit(f"upload of {key} failed (aws exit {done.returncode})")
        url = f"{cdn_base.rstrip('/')}/{key}"
        published, local = _published_sha256(url), sha256_of(path)
        if published != local and path.name == PROVENANCE_NAME:
            # It names the publishing commit, so a rerun from a later checkout differs.
            # Every file it describes was already checked byte for byte above, and
            # the installer never reads it: the first copy stays.
            print(f"  = {key} already published; keeping the first run's provenance")
            continue
        if published != local:
            sys.exit(
                f"{key} is already published with DIFFERENT bytes "
                f"(published {published}, this run {local}). A published version is "
                "never overwritten: publish this build under a new --version."
            )
        print(f"  = {key} already published with identical bytes; keeping it")


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--kas-dir", required=True, type=Path, help="directory holding kas-*.tar.zst")
    ap.add_argument("--version", required=True, help="engine version, e.g. 0.66.33")
    ap.add_argument("--node-version", required=True, help="Node version to bundle, e.g. 22.23.3")
    ap.add_argument("--out", required=True, type=Path, help="output root (gets kas/<version>/)")
    ap.add_argument("--package", default="@kiro/agent")
    ap.add_argument("--s3", default=None, help="s3://bucket[/prefix] to upload to with the aws CLI")
    ap.add_argument(
        "--cdn-base",
        default=None,
        help="https:// url that serves --s3 (needed with --s3): an existing key is checked there",
    )
    ap.add_argument("--dry-run", action="store_true", help="print the upload commands only")
    ap.add_argument(
        "--node-linux-x64",
        type=Path,
        help="local node-v<N>-linux-x64.tar.xz to publish instead of nodejs.org's (e.g. an AL2 build)",
    )
    ap.add_argument("--node-linux-x64-sha256", help="expected sha256 of --node-linux-x64")
    ap.add_argument(
        "--onnx-overlay-linux-x64",
        type=Path,
        help="tarball of onnxruntime-node linux/x64 files to swap into the linux-x64 engine",
    )
    ap.add_argument("--onnx-overlay-sha256", help="expected sha256 of --onnx-overlay-linux-x64")
    ap.add_argument(
        "--node-linux-arm64",
        type=Path,
        help="local node-v<N>-linux-arm64.tar.xz to publish instead of nodejs.org's (e.g. an AL2 build)",
    )
    ap.add_argument("--node-linux-arm64-sha256", help="expected sha256 of --node-linux-arm64")
    ap.add_argument(
        "--onnx-overlay-linux-arm64",
        type=Path,
        help="tarball of onnxruntime-node linux/arm64 files to swap into the linux-arm64 engine",
    )
    ap.add_argument(
        "--onnx-overlay-linux-arm64-sha256", help="expected sha256 of --onnx-overlay-linux-arm64"
    )
    args = ap.parse_args()
    if args.s3 and not (args.cdn_base or "").lower().startswith("https://"):
        ap.error("--s3 needs --cdn-base https://<host serving that bucket>")
    node_inputs = {
        "linux-x64": (args.node_linux_x64, args.node_linux_x64_sha256),
        "linux-arm64": (args.node_linux_arm64, args.node_linux_arm64_sha256),
    }
    overlay_inputs = {
        "linux-x64": (args.onnx_overlay_linux_x64, args.onnx_overlay_sha256),
        "linux-arm64": (args.onnx_overlay_linux_arm64, args.onnx_overlay_linux_arm64_sha256),
    }
    for kind, inputs in (("node", node_inputs), ("onnx-overlay", overlay_inputs)):
        for key, (path, sha) in inputs.items():
            flag = f"--{kind}-{key}"
            if (path is None) != (sha is None):
                ap.error(f"{flag} and its sha256 flag go together")
            if path is not None and not path.is_file():
                ap.error(f"{flag}: no file at {path}")

    release = args.out / "kas" / args.version
    release.mkdir(parents=True, exist_ok=True)

    overlays = {
        key: (read_onnx_overlay(path, sha, f"--onnx-overlay-{key}"), sha)
        for key, (path, sha) in overlay_inputs.items()
        if path is not None
    }
    sources: dict[str, dict] = {}
    print(f"Engine tarballs ({args.version}):")
    platforms = engine_platforms(args.kas_dir, release, overlays, sources)
    print(f"Node runtime ({args.node_version}):")
    local_node = {key: (p, s) for key, (p, s) in node_inputs.items() if p is not None}
    builds = node_builds(args.node_version, release, local_node)

    manifest = {
        "version": args.version,
        "package": args.package,
        "platforms": platforms,
        "node": {"version": args.node_version, "builds": builds},
    }
    (release / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {release / 'manifest.json'}")
    provenance = {
        "version": args.version,
        "publisher": f"scripts/kas_bundle_publish.py at {_script_commit()}",
        "engine": sources,
        "node": {
            key: (
                f"local --node-{key}"
                if key in local_node
                else f"{NODE_DIST}/v{args.node_version}/ (SHASUMS256.txt)"
            )
            for key in builds
        },
    }
    (release / PROVENANCE_NAME).write_text(
        json.dumps(provenance, indent=2) + "\n", encoding="utf-8"
    )
    print(f"Wrote {release / PROVENANCE_NAME}")
    print("Pin it in src/kiro_crew/acp/kas_pin.py (after testing):")
    print(f'  KAS_PIN_VERSION = "{args.version}"')
    print(f'  KAS_PIN_MANIFEST_SHA256 = "{sha256_of(release / "manifest.json")}"')
    if local_node and overlays:
        print(
            "  (an AL2 build: set KAS_PIN_AL2_MANIFEST_SHA256 instead, and KAS_PIN_AL2_VERSION's -al2 suffix to match --version)"
        )
    if args.s3:
        print("Upload:")
        upload(args.out, args.version, args.s3, cdn_base=args.cdn_base, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
