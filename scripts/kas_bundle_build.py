#!/usr/bin/env python3
"""Package a KAS engine release from the published ``@kiro/agent`` npm package.

For each platform it installs ``@kiro/agent@<version>`` with npm for that
platform (install scripts off), keeps only what the engine's server needs at run
time, checks it, and writes the engine tarball ``scripts/kas_bundle_publish.py``
takes::

    <out>/kas-<platform>.tar.zst    linux-x64, linux-arm64, darwin-universal, win32-x64
    <out>/manifest.json             {"platforms": {<platform>: {"file", "sha256"}}}

What is kept comes from the package itself. ``dist/server/acp-server.externals.json``
lists the packages ``acp-server.js`` does not inline; the tarball holds
``@kiro/agent`` (its ``dist/server/``, ``package.json``, notices, and the target's
own helper executables directly in ``dist/``) and the
dependency closure of those packages, each found the way Node resolves it. Of
the native files a package ships for several platforms
(``napi-v<N>/<os>/<arch>/``, ``prebuilds/<os>-<arch>/``) only the target's stay.
Sourcemaps, ``@types`` and npm's own metadata are dropped, and a
``libX.so.<N>.<M>...`` that is byte for byte its ``libX.so.<N>`` becomes a
symlink to it, the shape the Amazon Linux 2 overlay replaces.

It refuses to pack, rather than ship something it cannot vouch for, when a
Kiro-owned package (``@kiro/*``, ``@amzn/*``) carries a sourcemap or a raw
TypeScript source, when the server entry is missing or not minified, when the
notices are missing, or when a multi-platform native directory has nothing left
for the target. ``darwin-universal`` is one tree holding both darwin
architectures: two installs, merged.

The engine is not this repository's code: ``--work`` and ``--out`` must lie
outside this checkout, so nothing it stages can be committed.

Example::

    python3 scripts/kas_bundle_build.py --version 0.66.157 --npmrc ~/.npmrc-kas \\
        --work /tmp/kas-work --out /tmp/kas-drop
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import NoReturn

REPO = Path(__file__).resolve().parents[1]
PACKAGE = "@kiro/agent"
EXTERNALS = "dist/server/acp-server.externals.json"
#: Engine platform -> the (os, cpu) installs its tree is made of.
TARGETS: dict[str, tuple[tuple[str, str], ...]] = {
    "linux-x64": (("linux", "x64"),),
    "linux-arm64": (("linux", "arm64"),),
    "darwin-universal": (("darwin", "x64"), ("darwin", "arm64")),
    "win32-x64": (("win32", "x64"),),
}
#: Scopes whose packages are Kiro's own code: no sourcemap or raw source may ship.
KIRO_SCOPES = ("@kiro/", "@amzn/")
#: Of ``@kiro/agent`` itself, only these top-level entries are kept.
AGENT_KEEP = ("package.json", "README.md", "THIRD-PARTY-NOTICES", "LICENSE", "dist/server")
NOTICES = "THIRD-PARTY-NOTICES"
#: A bundle averaging fewer bytes per line than this is not minified (esbuild's
#: unminified output runs about 40; the minified server about 1000).
MIN_AVG_LINE = 200
#: A file directly in ``@kiro/agent/dist/`` that is not script, types or a map is
#: a helper the server runs by path (a platform sandbox executable): kept.
SCRIPT_OR_TYPES = re.compile(r"\.(js|cjs|mjs|map)$|\.d\.[cm]?ts$")
#: ``-<os>-<arch>`` in a file name; such a file is kept only for that platform.
NAMED_PLATFORM = re.compile(r"-(windows|win32|linux|darwin|macos)-(x64|arm64)\b")
OS_ALIASES = {"windows": "win32", "macos": "darwin"}
RAW_SOURCE = re.compile(r"\.(ts|tsx|mts|cts)$")
NAPI_DIR = re.compile(r"^napi-v\d+$")
SO_VERSIONED = re.compile(r"^(lib.+\.so\.\d+)(\.\d+)+$")


def _fail(msg: str) -> NoReturn:
    sys.exit(f"kas_bundle_build: {msg}")


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _inside_repo(path: Path) -> bool:
    try:
        path.resolve().relative_to(REPO)
    except ValueError:
        return False
    return True


# --- install ------------------------------------------------------------------


def npm_install(version: str, os_: str, cpu: str, dest: Path, npmrc: Path | None) -> Path:
    """Install the package for one (os, cpu) into *dest*; return its node_modules."""
    dest.mkdir(parents=True)
    (dest / "package.json").write_text('{"name": "kas-stage", "private": true}\n', encoding="utf-8")
    cmd = ["npm", "install", f"{PACKAGE}@{version}", "--save-exact", "--omit=dev"]
    cmd += ["--ignore-scripts", "--no-audit", "--no-fund", "--loglevel=error"]
    cmd += [f"--os={os_}", f"--cpu={cpu}"]
    if os_ == "linux":
        cmd.append("--libc=glibc")
    if npmrc is not None:
        cmd.append(f"--userconfig={npmrc}")
    print(f"  npm install {PACKAGE}@{version} --os={os_} --cpu={cpu}", flush=True)
    done = subprocess.run(
        cmd,
        cwd=dest,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=1800,
    )
    if done.returncode != 0:
        sys.stderr.write(done.stderr[-4000:])
        _fail(f"npm install for {os_}-{cpu} exited {done.returncode}")
    modules = dest / "node_modules"
    got = _read_json(modules / PACKAGE / "package.json").get("version")
    if got != version:
        _fail(f"npm installed {PACKAGE} {got}, not {version}")
    # npm's own bookkeeping, not part of any package.
    (modules / ".package-lock.json").unlink(missing_ok=True)
    return modules


def merge_trees(base: Path, extra: Path) -> None:
    """Copy every file of *extra* that *base* lacks; a file both hold must match."""
    for src in sorted(extra.rglob("*")):
        rel = src.relative_to(extra)
        dest = base / rel
        if src.is_symlink() or src.is_file():
            if dest.is_symlink() or dest.exists():
                if src.is_symlink() != dest.is_symlink() or (
                    not src.is_symlink() and _sha(src) != _sha(dest)
                ):
                    _fail(f"the installs disagree on {rel}")
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest, follow_symlinks=False)


# --- what to keep -----------------------------------------------------------------


def _resolve(name: str, start: Path, root: Path) -> Path | None:
    """The directory Node loads *name* from, required from package dir *start*."""
    d = start
    while True:
        cand = d / "node_modules" / name
        if (cand / "package.json").is_file():
            return cand
        if d == root or d.parent == d:
            return None
        d = d.parent


def _allowed(values: list[str] | None, want: str) -> bool:
    """npm's ``os``/``cpu`` rule: listed names allow, ``!name`` blocks, none allows all."""
    if not values:
        return True
    if f"!{want}" in values:
        return False
    allow = [v for v in values if not v.startswith("!")]
    return not allow or want in allow


def fits(pkg: dict, targets: tuple[tuple[str, str], ...]) -> bool:
    """True when the package's ``os``/``cpu`` fields admit one of *targets*."""
    return any(_allowed(pkg.get("os"), o) and _allowed(pkg.get("cpu"), c) for o, c in targets)


def closure(modules: Path, targets: tuple[tuple[str, str], ...]) -> tuple[Path, list[Path]]:
    """``@kiro/agent``'s directory and every package dir its externals pull in.

    A package whose ``os``/``cpu`` fields exclude every target is left out, the way
    npm itself skips it when installing for that platform."""
    root = modules.parent
    agent = modules / PACKAGE
    meta = _read_json(agent / "package.json")
    ext_path = agent / EXTERNALS
    if not ext_path.is_file():
        _fail(f"{PACKAGE} has no {EXTERNALS}; cannot tell what the server needs")
    externals = _read_json(ext_path).get("externals") or []
    required = set(meta.get("dependencies") or {})
    keep: dict[Path, None] = {}
    queue: list[tuple[str, Path, bool]] = [(n, agent, n in required) for n in externals]
    while queue:
        name, frm, must = queue.pop(0)
        found = _resolve(name, frm, root)
        if found is None:
            if must:
                _fail(f"{name} (needed by {frm.relative_to(root)}) is not installed")
            continue
        if found in keep:
            continue
        pkg = _read_json(found / "package.json")
        if not fits(pkg, targets):
            continue
        keep[found] = None
        queue += [(n, found, True) for n in pkg.get("dependencies") or {}]
        for group in ("optionalDependencies", "peerDependencies"):
            queue += [(n, found, False) for n in pkg.get(group) or {}]
    return agent, sorted(keep)


def _platform_dir_kept(parts: tuple[str, ...], targets: tuple[tuple[str, str], ...]) -> bool:
    """False when *parts* sits in another platform's native directory."""
    for i, part in enumerate(parts[:-1]):
        if NAPI_DIR.match(part) and i + 2 < len(parts):
            if (parts[i + 1], parts[i + 2]) not in targets:
                return False
        if part == "prebuilds" and i + 1 < len(parts) - 1:
            os_, _, archs = parts[i + 1].partition("-")
            if not any(os_ == o and c in archs.split("+") for o, c in targets):
                return False
    return True


def _agent_keeps(rel: Path, targets: tuple[tuple[str, str], ...]) -> bool:
    """What of ``@kiro/agent`` itself ships: :data:`AGENT_KEEP`, and the target's helpers."""
    posix = rel.as_posix()
    if any(posix == k or posix.startswith(k + "/") for k in AGENT_KEEP):
        return True
    if len(rel.parts) != 2 or rel.parts[0] != "dist" or SCRIPT_OR_TYPES.search(rel.name):
        return False
    m = NAMED_PLATFORM.search(rel.name)
    return m is None or (OS_ALIASES.get(m.group(1), m.group(1)), m.group(2)) in targets


def _dropped(rel: Path, kiro_agent: bool) -> bool:
    name = rel.name
    if name.endswith(".map") or ".bin" in rel.parts:
        return True
    return name.endswith(".d.ts") and not kiro_agent


def _copy_package(src: Path, dest: Path, targets, *, agent: bool) -> None:
    for path in sorted(src.rglob("*")):
        rel = path.relative_to(src)
        if rel.parts[0] == "node_modules":
            continue  # nested packages are kept, or not, on their own
        if agent and not _agent_keeps(rel, targets):
            continue
        if path.is_dir() and not path.is_symlink():
            continue
        if _dropped(rel, agent) or not _platform_dir_kept(rel.parts, targets):
            continue
        out = dest / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, out, follow_symlinks=False)


def _dedupe_sonames(stage: Path) -> None:
    """``libX.so.N.M`` identical to its ``libX.so.N`` becomes a symlink to it."""
    for path in sorted(stage.rglob("*.so.*")):
        m = SO_VERSIONED.match(path.name)
        if not m or path.is_symlink() or not path.is_file():
            continue
        short = path.with_name(m.group(1))
        if short.is_file() and not short.is_symlink() and _sha(short) == _sha(path):
            path.unlink()
            path.symlink_to(short.name)


# --- checks -----------------------------------------------------------------


def check_kiro_package(pkg: Path) -> None:
    """Refuse a Kiro-owned package that ships a sourcemap or raw TypeScript."""
    for path in pkg.rglob("*"):
        rel = path.relative_to(pkg)
        if "node_modules" in rel.parts or not path.is_file():
            continue
        if path.name.endswith(".map"):
            _fail(f"{pkg.name}: ships a sourcemap ({rel})")
        if RAW_SOURCE.search(path.name) and not path.name.endswith(".d.ts"):
            _fail(f"{pkg.name}: ships raw source ({rel})")


def check_minified(entry: Path) -> None:
    if not entry.is_file():
        _fail(f"the server entry {entry.name} is missing")
    data = entry.read_bytes()
    avg = len(data) / (data.count(b"\n") + 1)
    if avg < MIN_AVG_LINE:
        _fail(f"{entry.name} is not minified ({avg:.0f} bytes per line)")


def _check_natives_left(stage: Path) -> None:
    for napi in stage.rglob("napi-v*"):
        if napi.is_dir() and NAPI_DIR.match(napi.name) and not any(napi.rglob("*.node")):
            _fail(f"{napi.relative_to(stage)} has no native files for this platform")


def assemble(modules: Path, targets: tuple[tuple[str, str], ...], stage: Path) -> None:
    """Write the runtime tree of *modules* for *targets* into ``stage/node_modules``."""
    root = modules.parent
    agent, deps = closure(modules, targets)
    meta = _read_json(agent / "package.json")
    if not (agent / NOTICES).is_file():
        _fail(f"{PACKAGE} has no {NOTICES}")
    bins = meta.get("bin") or {}
    entry = bins if isinstance(bins, str) else next(iter(bins.values()), "")
    check_minified(agent / entry)
    for pkg in [agent, *deps]:
        rel = pkg.relative_to(root)
        if any(rel.as_posix().split("node_modules/")[-1].startswith(s) for s in KIRO_SCOPES):
            check_kiro_package(pkg)
        if "@types" in rel.parts:
            continue
        _copy_package(pkg, stage / rel, targets, agent=pkg == agent)
    _dedupe_sonames(stage)
    _check_natives_left(stage)


# --- pack -------------------------------------------------------------------


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


#: Every member's mtime: the fixed time npm itself stamps on each packed file.
#: With it the same tree packs to the same bytes on every run, so a rerun after a
#: half-finished upload passes the publish's "same bytes or stop" check.
MTIME = 499162500


def _owner_free(info: tarfile.TarInfo) -> tarfile.TarInfo:
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    info.mtime = MTIME
    return info


def pack(stage: Path, dest: Path) -> None:
    """``stage/node_modules`` as a sorted, owner-free, fixed-time tar, zstd-compressed.

    shortcut: the bytes repeat only while npm resolves the same dependency versions;
    a dependency released between two runs changes them, and the publish then
    refuses the rerun. Pin the install with a lockfile if that starts to happen."""
    zstd = shutil.which("zstd")
    if not zstd:
        _fail("packing needs a 'zstd' executable on PATH")
    raw = dest.with_suffix(".tmp")
    with tarfile.open(raw, "w", format=tarfile.PAX_FORMAT) as tar:
        tar.add(stage / "node_modules", arcname="node_modules", filter=_owner_free)
    part = dest.with_suffix(dest.suffix + ".part")
    subprocess.run(
        [zstd, "-q", "-19", "-T0", "-f", "-o", str(part), "--", str(raw)],
        check=True,
        timeout=1800,
    )
    raw.unlink()
    part.replace(dest)


def build(version: str, platform: str, work: Path, out: Path, npmrc: Path | None) -> Path:
    targets = TARGETS[platform]
    shutil.rmtree(work / platform, ignore_errors=True)
    base = work / platform
    trees = [
        npm_install(version, os_, cpu, base / f"install-{os_}-{cpu}", npmrc) for os_, cpu in targets
    ]
    for extra in trees[1:]:
        merge_trees(trees[0], extra)
    stage = base / "stage"
    assemble(trees[0], targets, stage)
    dest = out / f"kas-{platform}.tar.zst"
    pack(stage, dest)
    shutil.rmtree(base)
    print(f"  ✓ {dest.name} ({dest.stat().st_size / 1e6:.1f} MB)", flush=True)
    return dest


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--version", required=True, help=f"{PACKAGE} version, e.g. 0.66.157")
    ap.add_argument("--out", required=True, type=Path, help="where the tarballs go")
    ap.add_argument("--work", required=True, type=Path, help="scratch for the npm installs")
    ap.add_argument("--npmrc", type=Path, help="npm userconfig naming the package's registry")
    ap.add_argument(
        "--platform", action="append", choices=sorted(TARGETS), help="default: every platform"
    )
    args = ap.parse_args()
    if not re.fullmatch(r"\d+\.\d+\.\d+", args.version):
        ap.error("--version must look like 0.66.157")
    for flag, path in (("--out", args.out), ("--work", args.work)):
        if _inside_repo(path):
            ap.error(
                f"{flag} must lie outside this checkout ({REPO}): the engine is never committed"
            )
    args.out.mkdir(parents=True, exist_ok=True)
    platforms = {}
    print(f"Engine {PACKAGE}@{args.version}:")
    for platform in args.platform or list(TARGETS):
        dest = build(args.version, platform, args.work, args.out, args.npmrc)
        platforms[platform] = {"file": dest.name, "sha256": _sha(dest)}
    manifest = {"version": args.version, "package": PACKAGE, "platforms": platforms}
    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {args.out / 'manifest.json'}")


if __name__ == "__main__":
    main()
