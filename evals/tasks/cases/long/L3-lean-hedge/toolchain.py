"""The pinned Lean 4 toolchain for L3, cached once per user and checked on every use.

    python3 toolchain.py copy DEST   install the cache if needed, then copy it to DEST
    python3 toolchain.py path        print the cached toolchain, installing it if needed

The cache holds only what checking proofs needs: ``lean``, ``lake`` and
``leanchecker``, their shared libraries and the ``Init`` library (about 620 MB, from
a 950 MB release zip that is deleted once unpacked). It lives under the running
user's own home, ``~/.cache/kirocrew-eval/lean/<version>-<arch>``: the suite's
build and check run with no ``HOME`` in their environment, and a cache inside the
suite would change its fingerprint.

Every use hashes the whole cached tree and accepts it only when it equals a digest
pinned below, so a run that edited the cache (the agent runs as the same user) cannot
change the toolchain the hidden check uses; a cache that fails is installed again.
The release zip is pinned by its SHA-256 too.

Release builds need glibc 2.27 on aarch64, for five ``libm`` float functions
(``expf exp2f logf log2f powf``) only. On an older glibc (Amazon Linux 2 has 2.26)
:func:`patch_libm` binds those five to their ``GLIBC_2.17`` versions, which compute the
same functions; proof checking never calls them. On a newer glibc, or on x86_64
(whose build needs only 2.17), the release binaries are used unchanged.
"""

from __future__ import annotations

import hashlib
import os
import platform
import pwd
import shutil
import struct
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

VERSION = "4.36.0"
URL = "https://github.com/leanprover/lean4/releases/download/v{v}/lean-{v}-{asset}.zip"
#: Per machine: the release asset, its zip's SHA-256, and the cached tree's digest
#: (see :func:`tree_digest`) as released and, where it applies, after :func:`patch_libm`.
RELEASES = {
    "aarch64": {
        "asset": "linux_aarch64",
        "zip_sha256": "3f738f79418929e215b69661c7cc34dba193ee1db648cb9b5020efbd9118bab6",
        "stock": "d8746a8fec1fbe16c957290141a403bf05eb21cd84305e8036349eb29c63b87b",
        "patched": "e4484546110921bdff5ae32e7b6f8f3ab5921cc17225b14a986999133b060182",
    },
    "x86_64": {
        "asset": "linux",
        "zip_sha256": "92a996be487b48e1c2f2985be6b150490475c94d02f5a5e26665a9dab780902a",
        "stock": "5305b829f437c725be4ff41ef14e6ad0a1cc54d8c2934438fb2c17cebd923b4a",
    },
}
#: The libm symbols the aarch64 build binds at GLIBC_2.27.
LIBM_2_27 = ("expf", "exp2f", "logf", "log2f", "powf")
_EXEC = ("bin/lean", "bin/lake", "bin/leanchecker")
_OLEAN = (".olean", ".olean.server", ".olean.private")


class ToolchainError(RuntimeError):
    """The toolchain cannot be installed or does not match its pin."""


def machine() -> str:
    arch = platform.machine().lower()
    arch = {"arm64": "aarch64", "amd64": "x86_64"}.get(arch, arch)
    if sys.platform != "linux" or arch not in RELEASES:
        raise ToolchainError(f"L3 runs on Linux aarch64 or x86_64 only, not {sys.platform} {arch}")
    return arch


def cache_dir() -> Path:
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    return home / ".cache" / "kirocrew-eval" / "lean" / f"v{VERSION}-{machine()}"


def glibc_version() -> tuple[int, ...]:
    """The C library's version, ``(2, 26)``; ``()`` when it is not glibc."""
    try:
        found = os.confstr("CS_GNU_LIBC_VERSION")
    except (AttributeError, ValueError, OSError):
        # A host without the name, such as macOS, raises ValueError instead of returning None.
        return ()
    name, _, number = (found or "").partition(" ")
    if name != "glibc":
        return ()
    return tuple(int(p) for p in number.split(".") if p.isdigit())


def needs_libm_patch(arch: str, glibc: tuple[int, ...]) -> bool:
    """Only the aarch64 build on a glibc older than 2.27 needs :func:`patch_libm`."""
    return arch == "aarch64" and bool(glibc) and glibc < (2, 27)


def _wanted(rel: str) -> bool:
    """Whether a path inside the release belongs in the cache."""
    if rel in _EXEC:
        return True
    if rel.startswith("lib/lean/") and rel.count("/") == 2 and rel.endswith(".so"):
        return True
    if not rel.endswith(_OLEAN):
        return False
    return rel.startswith("lib/lean/Init/") or rel.startswith("lib/lean/Init.olean")


def tree_digest(root: Path) -> str:
    """SHA-256 over sorted file paths and content; refuse any symlink in the tree."""
    digest = hashlib.sha256()
    for dirpath, dirs, files in os.walk(root):
        for name in dirs + files:
            if Path(dirpath, name).is_symlink():
                raise ToolchainError(f"symlink in toolchain: {Path(dirpath, name)}")
        dirs.sort()
        for name in sorted(files):
            path = Path(dirpath, name)
            digest.update(path.relative_to(root).as_posix().encode() + b"\0")
            file_hash = hashlib.sha256()
            with open(path, "rb") as handle:
                for block in iter(lambda: handle.read(1 << 20), b""):
                    file_hash.update(block)
            digest.update(file_hash.digest())
    return digest.hexdigest()


def expected_kind(arch: str) -> str:
    """``patched`` where this host needs :func:`patch_libm`, else ``stock``."""
    return "patched" if needs_libm_patch(arch, glibc_version()) else "stock"


def accepted(root: Path, arch: str) -> bool:
    """Whether *root* is the tree this host should run, byte for byte."""
    if not (root / "bin" / "lake").is_file():
        return False
    try:
        return tree_digest(root) == RELEASES[arch][expected_kind(arch)]
    except ToolchainError:
        return False


def verified() -> Path:
    """The cached toolchain if it matches its pin; raises when it is absent or changed."""
    root = cache_dir()
    if not accepted(root, machine()):
        raise ToolchainError(f"no pinned Lean {VERSION} toolchain at {root}")
    return root


def ensure() -> Path:
    """The cached toolchain, installed (or installed again) first when needed."""
    arch = machine()
    root = cache_dir()
    if accepted(root, arch):
        return root
    root.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".install-", dir=root.parent))
    try:
        _install(arch, stage)
        if root.exists():
            shutil.rmtree(root)  # a changed or partial cache: never trusted again
        os.replace(stage / "tree", root)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return root


def _install(arch: str, stage: Path) -> None:
    release = RELEASES[arch]
    archive = stage / "lean.zip"
    url = URL.format(v=VERSION, asset=release["asset"])
    file_hash = hashlib.sha256()
    if not url.startswith("https://"):
        raise ToolchainError(f"{url}: not an HTTPS URL")
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- URL uses fixed release constants, HTTPS only, and bytes are SHA-256 checked
    with urllib.request.urlopen(url, timeout=60) as response, open(archive, "wb") as out:
        for block in iter(lambda: response.read(1 << 20), b""):
            file_hash.update(block)
            out.write(block)
    if file_hash.hexdigest() != release["zip_sha256"]:
        raise ToolchainError(f"{url}: SHA-256 {file_hash.hexdigest()} is not the pinned one")
    tree = stage / "tree"
    prefix = f"lean-{VERSION}-{release['asset']}/"
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            rel = info.filename[len(prefix) :] if info.filename.startswith(prefix) else ""
            if info.is_dir() or not _wanted(rel):
                continue
            target = tree / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
            target.chmod(0o755 if rel.startswith("bin/") or rel.endswith(".so") else 0o644)
    archive.unlink()
    kind = expected_kind(arch)
    if kind == "patched":
        patch_libm(tree / "lib" / "lean" / "libleanshared.so")
    found = tree_digest(tree)
    if found != release.get(kind):
        raise ToolchainError(f"unpacked toolchain digest {found} is not the pinned {kind} one")
    probe = subprocess.run(
        [str(tree / "bin" / "lean"), "--version"], capture_output=True, text=True, timeout=60
    )
    if probe.returncode != 0 or probe.stderr.strip():
        raise ToolchainError(f"lean does not start: {(probe.stderr or probe.stdout).strip()[:300]}")


def patch_libm(path: Path) -> None:
    """Bind :data:`LIBM_2_27` in an ELF64 little-endian library to ``GLIBC_2.17``.

    Two in-place edits, no size or layout change: each of those undefined symbols'
    ``.gnu.version`` entry becomes 1 (unversioned, so it binds to the library's
    default version, ``GLIBC_2.17`` on glibc 2.26), and the ``GLIBC_2.27`` entry
    in ``.gnu.version_r``, now unused, is renamed to ``GLIBC_2.17`` so the loader
    neither refuses nor warns about a version this glibc lacks.
    """
    data = bytearray(path.read_bytes())
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        raise ToolchainError(f"{path}: not an ELF64 little-endian file")
    shoff = struct.unpack_from("<Q", data, 0x28)[0]
    shentsize, shnum = struct.unpack_from("<HH", data, 0x3A)
    sections = []
    for i in range(shnum):
        _name, kind, _flags, _addr, offset, size, link = struct.unpack_from(
            "<IIQQQQI", data, shoff + i * shentsize
        )
        sections.append((kind, offset, size, link))

    def text(table: int, at: int) -> str:
        start = sections[table][1] + at
        return bytes(data[start : data.index(b"\0", start)]).decode()

    sht_dynsym, sht_versym, sht_verneed = 11, 0x6FFFFFFF, 0x6FFFFFFE
    dynsym = next(i for i, s in enumerate(sections) if s[0] == sht_dynsym)
    versym = next(s for s in sections if s[0] == sht_versym)
    verneed = next(s for s in sections if s[0] == sht_verneed)
    _kind, sym_off, sym_size, sym_strtab = sections[dynsym]
    cleared = set()
    for index in range(sym_size // 24):
        st_name, _info, _other, shndx = struct.unpack_from("<IBBH", data, sym_off + index * 24)
        if shndx == 0 and text(sym_strtab, st_name) in LIBM_2_27:
            struct.pack_into("<H", data, versym[1] + 2 * index, 1)
            cleared.add(text(sym_strtab, st_name))
    if cleared != set(LIBM_2_27):
        raise ToolchainError(f"{path}: expected {sorted(LIBM_2_27)}, found {sorted(cleared)}")
    aliased = False
    need = verneed[1]
    while True:
        _ver, count, _file, aux, nxt = struct.unpack_from("<HHIII", data, need)
        entries, at = [], need + aux
        for _ in range(count):
            vhash, _flags, _other, vname, vnext = struct.unpack_from("<IHHII", data, at)
            entries.append((at, vhash, vname, text(verneed[3], vname)))
            at += vnext
        base = next((e for e in entries if e[3] == "GLIBC_2.17"), None)
        for at, _h, _n, name in entries:
            if name == "GLIBC_2.27" and base:
                struct.pack_into(
                    "<IHHI",
                    data,
                    at,
                    base[1],
                    0,
                    struct.unpack_from("<H", data, at + 6)[0],
                    base[2],
                )
                aliased = True
        if not nxt:
            break
        need += nxt
    if not aliased:
        raise ToolchainError(f"{path}: no GLIBC_2.27 version need beside GLIBC_2.17")
    path.write_bytes(bytes(data))


def main(argv: list[str]) -> int:
    try:
        if argv[1:2] == ["path"] and len(argv) == 2:
            print(ensure())
            return 0
        if argv[1:2] == ["copy"] and len(argv) == 3:
            shutil.copytree(ensure(), argv[2])
            return 0
    except (ToolchainError, OSError) as exc:
        print(f"toolchain: {exc}", file=sys.stderr)
        return 1
    print("usage: toolchain.py path | copy DEST", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
