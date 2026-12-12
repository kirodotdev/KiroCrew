"""Verify sandboxed wheel downloads against checked-in hashes, then unpack them.

The memory-index (usearch) and FAISS accelerators are optional wheels the gateway
imports in its own process. They are fetched by a sandboxed child -- the network
download stays confined -- into a child-writable staging directory that is NOT on
the gateway's ``sys.path`` and is never imported. The gateway, running unsandboxed
as the legitimate writer, then verifies each staged wheel's sha256 against the
table below and unpacks the verified bytes into its own prefix
(:func:`kiro_crew.provisioned_prefix.gateway_site_dir`). That prefix is under the
``gateway-site`` leaf, which is read-only to every sandboxed child, so the gateway is its
only writer. The promote step also keeps the verified wheel files beside the prefix,
and at start-up the gateway re-checks them against the table and the prefix against
their contents (:func:`kiro_crew.provisioned_prefix.tampered_files`).

Only the sha256 values **committed here** are trusted; pip's ``RECORD`` and every
other file in the staging directory are not. Verification reads each wheel's bytes
once and unpacks those same in-memory bytes.
Unpacking is a plain ``zipfile`` extract and runs no package code.

Refreshing the table: fetch the digests from the PyPI JSON API
(``https://pypi.org/pypi/<name>/<version>/json``) for the pinned version and copy
the ``sha256`` of each wheel. The values below are for the versions in
:data:`USEARCH_VERSION` and :data:`FAISS_VERSION`. A platform whose
wheel is not in the table is refused by :func:`promote_staged_wheels` with a
message that names the file, so a new Python or platform is a visible table update
rather than a silent trust gap.
"""

from __future__ import annotations

import errno
import hashlib
import io
import os
import shutil
import stat
import threading
import uuid
import zipfile
from pathlib import Path
from typing import Callable

from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.owner_only_files import mkdirs_owner_only
from kiro_crew.platform_compat_links import (
    PinnedDirectory,
    is_link_or_junction,
    pinned_directory,
    unlink_link_or_junction,
)

#: The exact pinned versions downloaded and verified. usearch matches the lower
#: bound of the ``memory-index`` extra (``usearch>=2.26.6,<3`` in ``extras.py``);
#: faiss-cpu is pinned here. numkong is usearch's native runtime dependency
#: (``numkong>=7.8.6``), downloaded and verified beside it; usearch's and faiss-cpu's
#: pure-Python dependencies (tqdm, packaging) are core install requirements instead.
USEARCH_VERSION = "2.26.6"
NUMKONG_VERSION = "7.8.6"
FAISS_VERSION = "1.16.0"

#: ``wheel filename`` -> ``sha256`` (``python_requires >= 3.12``): macOS arm64 and
#: x86_64, Linux x86_64 and aarch64 (glibc manylinux and musl), and Windows amd64 and
#: arm64, at each wheel's own platform floor. faiss-cpu 1.16.0's floors are macOS 15
#: and glibc 2.27; a host below them has no wheel (:func:`require_pinned_wheel_for_host`)
#: and recall uses the exact scan. faiss-cpu ships one
#: ``abi3`` wheel per non-Windows platform (covers every Python); usearch and the
#: faiss Windows wheels and numkong are per-Python, so cp312, cp313 and cp314 are
#: listed. Source: the PyPI JSON API (see the module docstring).
PINNED_WHEEL_SHA256: dict[str, str] = {
    # usearch 2.26.6
    "usearch-2.26.6-cp312-cp312-macosx_11_0_arm64.whl": "641eb30cd60a22cd09930087061768cb3a8a55828596791b67c96fcb5416ac17",
    "usearch-2.26.6-cp312-cp312-macosx_10_13_x86_64.whl": "351be9dc47636325460aa936a7833723fd56de6b102f672d26ed137391703773",
    "usearch-2.26.6-cp312-cp312-manylinux_2_26_x86_64.manylinux_2_28_x86_64.whl": "87eb3dca11c131497a146d8098ed548610f38787a7b37675781572564cb391d1",
    "usearch-2.26.6-cp312-cp312-manylinux_2_26_aarch64.manylinux_2_28_aarch64.whl": "4c2d4dc7c855fca328ea7f6b0e9a06ab8da09de832727bc496460240b4500c95",
    "usearch-2.26.6-cp312-cp312-musllinux_1_2_x86_64.whl": "8e6aaedd8849afcb15002a3ea77a11ae758f2cd0b2d69ed17aa716e110936b2a",
    "usearch-2.26.6-cp312-cp312-musllinux_1_2_aarch64.whl": "44dd0edc8b43ec5f64acef353e1b2953dcfcccf7dcb0151272b1bf58404c4463",
    "usearch-2.26.6-cp312-cp312-win_amd64.whl": "054693b65c8f5b8d506cc6a442b28a86a7d3e408c69b013b2cbd7a5094b903c4",
    "usearch-2.26.6-cp312-cp312-win_arm64.whl": "4658bfa5bf8a4ef34aed5e5cbab441b96b67d18043c6fde2a306a639342b9cea",
    "usearch-2.26.6-cp313-cp313-macosx_11_0_arm64.whl": "9803ae36ab7ba67d2273e81761092ab4fb98556318c9f12755f4427e5332f2a7",
    "usearch-2.26.6-cp313-cp313-macosx_10_13_x86_64.whl": "b110e143a991b32bfdacacdb4cf396a0eca27e7536114180c08115bab7df39a5",
    "usearch-2.26.6-cp313-cp313-manylinux_2_26_x86_64.manylinux_2_28_x86_64.whl": "6b8ab886ca02ffdfd11ee8ed97fc4d9bdccba283f25860b5e75d597f7a01fde2",
    "usearch-2.26.6-cp313-cp313-manylinux_2_26_aarch64.manylinux_2_28_aarch64.whl": "5ebc125f0974547b1090b929e78313d022308bae8b40554c8166beacc2f2b2cb",
    "usearch-2.26.6-cp313-cp313-musllinux_1_2_x86_64.whl": "feada96278046f6691e7c27f009ea6b871f32eceebf24b8c3617530dab595f76",
    "usearch-2.26.6-cp313-cp313-musllinux_1_2_aarch64.whl": "2a8e014907da36137f0915a14dd9388afb77ede196a043b99ddfcbbedec837db",
    "usearch-2.26.6-cp313-cp313-win_amd64.whl": "6c1558c8f45a69ad5d41a6caa1dae0ead1894a16d830e1e96780b95654a03adc",
    "usearch-2.26.6-cp313-cp313-win_arm64.whl": "e99ba08ca8c6ac283693f0c0879dfb58ec47aeb5e57f2efcfe1dd6a09669e4f4",
    "usearch-2.26.6-cp314-cp314-macosx_11_0_arm64.whl": "87354fa349efa59e6037681259d6537ca9d90a7b80f81140e58d94abc0cb521c",
    "usearch-2.26.6-cp314-cp314-macosx_10_15_x86_64.whl": "4d291b23b9a7005d3b33a29cb65c117e9658bb3d8a67f459dfeda17e203dcc33",
    "usearch-2.26.6-cp314-cp314-manylinux_2_26_x86_64.manylinux_2_28_x86_64.whl": "c1a3421fe87928ee589e06a20073d1245855b1ab05222a80643f77cb1298eb95",
    "usearch-2.26.6-cp314-cp314-manylinux_2_26_aarch64.manylinux_2_28_aarch64.whl": "d823151817b7f9e8979f8b34a23dec53c99ae3059beb6db546352efbb1e2dce7",
    "usearch-2.26.6-cp314-cp314-musllinux_1_2_x86_64.whl": "9cfa91060880129ea3e84946e4d1fdeb32d448cd434b87b28d2aa1d128e19191",
    "usearch-2.26.6-cp314-cp314-musllinux_1_2_aarch64.whl": "347676e0dead4257ffe3a7ce239b0b4c2922ce4cc8586afd2799d4369f972863",
    "usearch-2.26.6-cp314-cp314-win_amd64.whl": "d527376c7c8fc80a7089c6701d050785d67070a3ff515cfa9157cb6cb0008ba6",
    "usearch-2.26.6-cp314-cp314-win_arm64.whl": "7a33a84306bc196cb5789d2386a2bfbaf38e4ef519b1870e17819c30cf5b82f4",
    # numkong 7.8.6 (usearch's native dependency)
    "numkong-7.8.6-cp312-cp312-macosx_10_13_x86_64.whl": "083b4522f36a5333cae0087cbd41700f13b70e86dfe72d460813be538b4e6f40",
    "numkong-7.8.6-cp312-cp312-macosx_11_0_arm64.whl": "0d1cd5332a6fe84e5878e6ed8852b0fbfdc9011abf75a632ae00e41c49bdca09",
    "numkong-7.8.6-cp312-cp312-manylinux_2_28_aarch64.whl": "b767cd85d4fc571655f83df6d3d3f2a0f7912d59c9b3ecf9c424684ef05cccf2",
    "numkong-7.8.6-cp312-cp312-manylinux_2_28_x86_64.whl": "d56e78e07a9cc80c469617899cca53b2e106d2d4fd0ba73246849cb29caacd8e",
    "numkong-7.8.6-cp312-cp312-musllinux_1_2_aarch64.whl": "986d6d855ba069fc73c48993f950f025794f72ac5d27f16370427f3d363ce0cd",
    "numkong-7.8.6-cp312-cp312-musllinux_1_2_x86_64.whl": "7c69e853589ae74162a67bf5b3a00a4be92332127b968f6c38617fa82f1801f1",
    "numkong-7.8.6-cp312-cp312-win_amd64.whl": "93e2ee76e8b251e523b2039e9fb00fe17c59ebefc232330d097e567dd0523448",
    "numkong-7.8.6-cp312-cp312-win_arm64.whl": "e076972399d3f7f4b5618caee0c2ef38c12ad6aece45c78c0a6adcc0d18a9c86",
    "numkong-7.8.6-cp313-cp313-macosx_10_13_x86_64.whl": "aaa26e079b69754dba1732990d32d6b1f504c439e08f8f3113d1a63eef0bfa88",
    "numkong-7.8.6-cp313-cp313-macosx_11_0_arm64.whl": "fb746b12970d8891f43f777d6e47c2f7b35c55769340b6e8d6b2631d2633d9e7",
    "numkong-7.8.6-cp313-cp313-manylinux_2_28_aarch64.whl": "7b24e43e2346d7db020a75c5661f30f695d25531e73c3af1b64873742ff85139",
    "numkong-7.8.6-cp313-cp313-manylinux_2_28_x86_64.whl": "9e4dbbf8b2d23ba7947956e5526f4114f9beee4d374787c0685fe3733154cb8f",
    "numkong-7.8.6-cp313-cp313-musllinux_1_2_aarch64.whl": "175f7f56722cfbba270c56759e9c867f7aa9bccb7eb8dce1a1f718615383acdf",
    "numkong-7.8.6-cp313-cp313-musllinux_1_2_x86_64.whl": "5d59d83a63b844d6c5b6d88f2f533b93f57718714264f51b9a23672bb8baefab",
    "numkong-7.8.6-cp313-cp313-win_amd64.whl": "e5c1b877f05145b809f65513bcde1f1c03b586a3fe29eac645774064bdfb33ed",
    "numkong-7.8.6-cp313-cp313-win_arm64.whl": "11ca6a75a8bc9ee9c5ca39df852a82973faf59e8132d949b00e84206221c4f07",
    "numkong-7.8.6-cp314-cp314-macosx_10_15_x86_64.whl": "920c4b170ed84f1884f73f347aa2d92f6cb6e902913d212f6c2cdc90fc86fad4",
    "numkong-7.8.6-cp314-cp314-macosx_11_0_arm64.whl": "58bb93d621207dc9004bd253a53a98c33bc61e2c0463e1755d730f6319c724d4",
    "numkong-7.8.6-cp314-cp314-manylinux_2_28_aarch64.whl": "79595ffbaffb47cf3801da7fd1d382250696d937b4ca19180ec5dd4c4b86aad1",
    "numkong-7.8.6-cp314-cp314-manylinux_2_28_x86_64.whl": "de0ed751903810639645043dcc90b5e13bbdbbcbed59412df4662d09b674ec3c",
    "numkong-7.8.6-cp314-cp314-musllinux_1_2_aarch64.whl": "5a498252306eb646a1609bce9e1ec7e8f66d3bbe61860be899acff4705dc39d2",
    "numkong-7.8.6-cp314-cp314-musllinux_1_2_x86_64.whl": "fb78521186491da0d677146f727aadc33283ca2c50e09a5b3fea3d8b36472c3f",
    "numkong-7.8.6-cp314-cp314-win_amd64.whl": "45a827fd8a25f6d92f461187b59cc99e611d97a3d9b52419b9e9c6d6ec265466",
    "numkong-7.8.6-cp314-cp314-win_arm64.whl": "461fc4836cc0507763053b08a4bfeb65da725f5fefc738f19c89744f00ff872a",
    # faiss-cpu 1.16.0 (abi3 on macOS and Linux; per-Python on Windows)
    "faiss_cpu-1.16.0-cp310-abi3-macosx_15_0_arm64.whl": "fe430200c5b91eff67ebb9fe3958963d3ae7dfb341e3af7c1102ecf6ade4378e",
    "faiss_cpu-1.16.0-cp310-abi3-macosx_15_0_x86_64.whl": "67f5072c8cdaaa9950affd12b43e21bde5715bc788ec36831d135c4ecae2d035",
    "faiss_cpu-1.16.0-cp310-abi3-manylinux_2_27_aarch64.manylinux_2_28_aarch64.whl": "f9c355a466dd9fe0b1e7cc39c57d5d57380754e4facb74c62533b2e9b9b8ee82",
    "faiss_cpu-1.16.0-cp310-abi3-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl": "876abdd551465c9a81c27eda6f42cbe76d17592acb582834e9ec53b763ff5724",
    "faiss_cpu-1.16.0-cp310-abi3-musllinux_1_2_aarch64.whl": "13a17fa40f26aad4e6e6d38b406210721b541398ce70091165af5b5c32e5c9ab",
    "faiss_cpu-1.16.0-cp310-abi3-musllinux_1_2_x86_64.whl": "f4ba44201cbaa6612df1af35979aee6a972e9e75942f607f3cc90343646fb51a",
    "faiss_cpu-1.16.0-cp312-cp312-win_amd64.whl": "6b9076b0015f95c9de632bbe291995a45541573b2aca7ae7a038c7a3732948e4",
    "faiss_cpu-1.16.0-cp312-cp312-win_arm64.whl": "b399cb0cb4fe443063b36522bcc4c86f3f91cbe159986c9d11a7b6a020106f13",
    "faiss_cpu-1.16.0-cp313-cp313-win_amd64.whl": "c4a9073cff30759afc41c95300bb12a1cbfcd9ac955640331938468dc900a74d",
    "faiss_cpu-1.16.0-cp313-cp313-win_arm64.whl": "82bc1d6c3808f3ecfe1cf2c17aa8dbb861ec55aa725110b115ba180e70078ed1",
    "faiss_cpu-1.16.0-cp314-cp314-win_amd64.whl": "0adb10b125ceb17dc1e631f2a692ff0534b7db910aabab1b46ce77ec096b9e40",
    "faiss_cpu-1.16.0-cp314-cp314-win_arm64.whl": "ced04bdc26ced1e7deb3957fd01442952efbf4414ec380c9ce1424a72e52b7f8",
}

#: The exact requirement each sandboxed download asks pip for.
USEARCH_REQUIREMENT = f"usearch=={USEARCH_VERSION}"
NUMKONG_REQUIREMENT = f"numkong=={NUMKONG_VERSION}"
FAISS_REQUIREMENT = f"faiss-cpu=={FAISS_VERSION}"

#: What the memory-index download fetches, and the distributions its promote requires.
USEARCH_DOWNLOAD: tuple[str, ...] = (USEARCH_REQUIREMENT, NUMKONG_REQUIREMENT)
USEARCH_DISTS: tuple[str, ...] = ("usearch", "numkong")


#: The largest staged wheel read for verification. The pinned wheels are tens of MiB at
#: most; anything larger is refused before it is read in full.
MAX_WHEEL_BYTES = 256 * 1024 * 1024

#: The most entries the gateway reads from a child-writable staging directory. A real
#: download stages a few wheels; the caps keep a child that fills the directory from
#: making the unsandboxed gateway hold an unbounded listing in memory.
MAX_STAGED_WHEELS = 16
MAX_STAGING_ENTRIES = 10_000
MAX_STAGING_DEPTH = 8


#: Serializes every promote into a prefix (see :func:`promote_staged_wheels`).
_PROMOTE_LOCK = threading.Lock()


class PromoteError(Exception):
    """A staged wheel could not be verified or unpacked, so nothing was promoted."""


def pip_download_args(staging_dir: Path, *requirements: str) -> list[str]:
    """The pip arguments that download the pinned wheels into the staging directory.

    ``--only-binary=:all:`` installs no source distribution (so the download runs no
    build), ``--no-deps`` fetches only the requested distributions (every other runtime
    dependency -- numpy, tqdm, packaging -- is a core install requirement), and ``--dest``
    writes the wheel into the child-writable staging directory. No install happens:
    the gateway unpacks the verified wheel itself in :func:`promote_staged_wheels`.
    """
    return [
        "download",
        "--only-binary=:all:",
        "--no-deps",
        "--dest",
        str(staging_dir),
        *requirements,
    ]


def _dist_key(name: str) -> str:
    """Normalize a distribution name so ``faiss-cpu`` and ``faiss_cpu`` compare equal."""
    return name.replace("-", "_").lower()


def _wheel_dist_name(filename: str) -> str:
    """The distribution part of a wheel filename (``name-version-...whl``)."""
    return _dist_key(filename.split("-", 1)[0])


class NoPinnedWheel(Exception):
    """No pinned wheel of a distribution installs on this interpreter's platform."""


def require_pinned_wheel_for_host(dist: str) -> None:
    """Raise :class:`NoPinnedWheel` when no pinned wheel of *dist* fits this host.

    Asked before the download, so a host outside the pinned set (macOS 14 or earlier,
    glibc older than 2.27 for faiss-cpu 1.16.0) gets that reason instead of pip's
    "no matching distribution". Reads the platform, so call it off the event loop.
    """
    from packaging.tags import sys_tags
    from packaging.utils import parse_wheel_filename

    host = {str(tag) for tag in sys_tags()}
    key = _dist_key(dist)
    versions: set[str] = set()
    for filename in PINNED_WHEEL_SHA256:
        if _wheel_dist_name(filename) != key:
            continue
        _, version, _, tags = parse_wheel_filename(filename)
        versions.add(str(version))
        if any(str(tag) in host for tag in tags):
            return
    pinned = ", ".join(sorted(versions)) or "no version"
    first = next(iter(sys_tags()), None)
    raise NoPinnedWheel(
        f"{key.replace('_', '-')} {pinned} has no wheel for this platform ({first}), so recall uses the "
        "exact scan without it"
    )


def wheel_dist_key(filename: str) -> str:
    """The normalized distribution name of a wheel file name."""
    return _dist_key(_wheel_dist_name(filename))


def pinned_wheel_bytes(wheel: Path) -> bytes | None:
    """The bytes of *wheel* when it is a regular file whose sha256 is pinned, else ``None``."""
    try:
        return _verified_wheel_bytes(wheel)
    except PromoteError:
        return None


def _verified_wheel_bytes(wheel: Path) -> bytes:
    """Read a staged wheel once and return its bytes only if the sha256 is pinned.

    Reading once and returning the bytes is deliberate: the caller unpacks these same
    bytes, so a child swapping the file after the check cannot change what is unpacked.
    """
    pinned = PINNED_WHEEL_SHA256.get(wheel.name)
    if pinned is None:
        raise PromoteError(
            f"no pinned hash for {wheel.name}; this platform or Python version is not "
            "covered by the checked-in wheel table, so it is not promoted"
        )
    data = _read_regular_file_bounded(wheel)
    actual = hashlib.sha256(data).hexdigest()
    if actual != pinned:
        raise PromoteError(f"sha256 mismatch for {wheel.name}; it is not promoted")
    return data


def _read_regular_file_bounded(path: Path) -> bytes:
    """Read *path* only if it is a regular file of at most :data:`MAX_WHEEL_BYTES`.

    The staging directory is child-writable, so the name is opened without following
    a link where the platform allows it (``O_NOFOLLOW``), without blocking on a pipe
    (``O_NONBLOCK``), and the type and size are checked on that same descriptor before
    a bounded read.
    """
    if is_link_or_junction(path):
        raise PromoteError(f"{path.name} is a link, not a wheel file; it is not promoted")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise PromoteError(f"{path.name} could not be opened: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise PromoteError(f"{path.name} is not a regular file; it is not promoted")
        if st.st_size > MAX_WHEEL_BYTES:
            raise PromoteError(f"{path.name} is larger than a pinned wheel; it is not promoted")
        chunks: list[bytes] = []
        remaining = MAX_WHEEL_BYTES + 1
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 1024 * 1024))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
    finally:
        os.close(fd)
    data = b"".join(chunks)
    if len(data) > MAX_WHEEL_BYTES:
        raise PromoteError(f"{path.name} is larger than a pinned wheel; it is not promoted")
    return data


def _unpack_wheel_bytes(data: bytes, filename: str, dest_prefix: Path) -> None:
    """Unpack verified wheel bytes into the prefix with a plain zip extract.

    Every entry is checked to stay within the prefix before anything is written.
    ``zipfile`` writes a link's target as a regular file rather than a symlink, so every
    unpacked file stays inside the prefix.
    """
    dest_root = dest_prefix.resolve()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for member in zf.namelist():
            resolved = (dest_prefix / member).resolve()
            if resolved != dest_root and dest_root not in resolved.parents:
                raise PromoteError(
                    f"{filename} has an entry that would write outside the prefix; "
                    "it is not promoted"
                )
        zf.extractall(dest_prefix)


def promote_staged_wheels(
    staging_dir: Path, dest_prefix: Path, *, expected_dist: str | tuple[str, ...]
) -> None:
    """Verify every staged wheel against the pinned table and unpack it into the prefix.

    Runs in the gateway process (the legitimate writer of *dest_prefix*). Refuses, and
    promotes nothing, if the staging directory holds anything other than wheel files,
    if any wheel is not in the pinned table, if any sha256 does not match, or if an
    expected distribution (one name or several) is not among the downloads. The staging directory is
    child-writable, so these checks -- not its contents -- decide what is promoted.
    """
    try:
        _refuse_linked_staging(staging_dir)
    except OSError as exc:
        raise PromoteError(str(exc)) from exc
    if not staging_dir.is_dir():
        raise PromoteError(f"the staging directory {staging_dir} does not exist")
    entries: list[Path] = []
    with os.scandir(staging_dir) as it:
        for dirent in it:
            if len(entries) >= MAX_STAGED_WHEELS:
                raise PromoteError(
                    f"the staging area holds more than {MAX_STAGED_WHEELS} entries; "
                    "nothing is promoted"
                )
            entries.append(staging_dir / dirent.name)
    wheels: list[Path] = []
    for entry in sorted(entries):
        if is_link_or_junction(entry):
            raise PromoteError(f"unexpected link in the staging area: {entry.name}")
        if entry.is_dir():
            raise PromoteError(f"unexpected directory in the staging area: {entry.name}")
        if not entry.name.endswith(".whl"):
            raise PromoteError(f"unexpected non-wheel file in the staging area: {entry.name}")
        wheels.append(entry)
    if not wheels:
        raise PromoteError("no wheel was downloaded")

    expected = (expected_dist,) if isinstance(expected_dist, str) else expected_dist
    verified: list[tuple[bytes, str]] = []
    for wheel in wheels:
        verified.append((_verified_wheel_bytes(wheel), wheel.name))
    staged = {_wheel_dist_name(name) for _, name in verified}
    for dist in expected:
        if _dist_key(dist) not in staged:
            raise PromoteError(f"the download did not include {dist}")

    # One promote at a time: the memory-index and FAISS installers share the prefix
    # and its kept wheels, so a second promote must not scan or clear the prefix while
    # the first is moving files in.
    with _PROMOTE_LOCK:
        if is_link_or_junction(dest_prefix.parent):
            raise PromoteError(f"{dest_prefix.parent.name} is a link; nothing is promoted")
        if is_link_or_junction(dest_prefix):
            # Never empty a link's target: drop the link and build a real directory.
            unlink_link_or_junction(dest_prefix)
        mkdirs_owner_only(dest_prefix)
        _reset_if_tampered(dest_prefix)
        # Unpack into a temporary sibling first and move the finished entries in, so a
        # failure part-way leaves no partly unpacked package in the import prefix.
        # The work directory is a sibling of the prefix, under the same sealed leaf, so the
        # prefix's own scan never sees a half-unpacked tree.
        work = dest_prefix.parent / f".promote-{dest_prefix.name}-{uuid.uuid4().hex[:8]}"
        work.mkdir(mode=0o700)
        try:
            for data, filename in verified:
                _unpack_wheel_bytes(data, filename, work)
            from kiro_crew.provisioned_prefix import (
                add_gateway_site_to_path,
                gateway_site_dir,
                keep_wheels,
            )

            for entry in sorted(work.iterdir()):
                target = dest_prefix / entry.name
                if is_link_or_junction(target):
                    unlink_link_or_junction(target)
                elif target.is_dir():
                    shutil.rmtree(target)
                elif target.exists():
                    target.unlink()
                replace_with_retry(entry, target)
            keep_wheels(dest_prefix, verified)
            if dest_prefix == gateway_site_dir():
                add_gateway_site_to_path()
        finally:
            shutil.rmtree(work, ignore_errors=True)


def _reset_if_tampered(dest_prefix: Path) -> None:
    """Empty a prefix that does not match its kept wheels, so verified wheels rebuild it.

    Imports already refuse it (:class:`provisioned_prefix._VerifiedPrefixFinder`);
    a fresh promote of pinned, hash-checked wheels is the repair, and another
    accelerator in the prefix is provisioned again by its own Enable.
    """
    from kiro_crew.provisioned_prefix import tampered_files, wheels_dir

    if not tampered_files(dest_prefix):
        return
    for entry in dest_prefix.iterdir():
        if is_link_or_junction(entry):
            unlink_link_or_junction(entry)
        elif entry.is_dir():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            entry.unlink(missing_ok=True)
    kept = wheels_dir(dest_prefix)
    if is_link_or_junction(kept):
        unlink_link_or_junction(kept)
    else:
        shutil.rmtree(kept, ignore_errors=True)


def _refuse_linked_staging(staging_dir: Path) -> None:
    """Raise ``OSError`` if the staging directory or its parent is a link or a junction.

    The staging area is child-writable, so the gateway (unsandboxed) never follows a
    link there: a link would aim its reset or its reads at another directory.
    """
    for path in (staging_dir.parent, staging_dir):
        if is_link_or_junction(path):
            raise OSError(errno.ELOOP, f"{path} is a link; the staging area must be a directory")


def reset_staging_dir(staging_dir: Path) -> None:
    """Empty and recreate the staging directory before a download.

    Clears a wheel left by an earlier run so the next promote verifies only what this
    download produced. Refuses (``OSError``) a staging directory or parent that is a
    link. Where the platform allows, the removal and the ``mkdir`` run relative to a
    descriptor of the parent opened without following a link, so a link swapped in
    afterwards is not followed either.

    The directory is child-writable, so the removal walks it one entry at a time and
    stops with ``OSError`` past :data:`MAX_STAGING_ENTRIES` entries or
    :data:`MAX_STAGING_DEPTH` levels: the gateway never holds a listing the child sized.
    Any other failure to remove a leftover is best-effort, and the promote's own checks
    then refuse what is left.
    """
    root = staging_dir.parent
    mkdirs_owner_only(root)
    _refuse_linked_staging(staging_dir)
    budget = [MAX_STAGING_ENTRIES]
    if not _fd_walk_supported():
        # Windows: every step goes through pins of the parent and each directory
        # below it, so a junction swapped in after a check is refused at the open.
        with pinned_directory(root) as parent:
            if parent.is_dir(staging_dir.name):
                with parent.child(staging_dir.name) as pin:
                    _empty_tree_pinned(pin, budget, 0)
            else:
                # Absent, a planted file or a link: remove the name itself.
                _best_effort(parent.unlink, staging_dir.name)
        mkdirs_owner_only(staging_dir)
        _refuse_linked_staging(staging_dir)
        return
    fd = os.open(root, _DIR_NOFOLLOW)
    try:
        try:
            sub = os.open(staging_dir.name, _DIR_NOFOLLOW, dir_fd=fd)
        except FileNotFoundError:
            sub = None
        except OSError:
            # Not a directory (a planted file or link): remove the name itself.
            _best_effort(os.unlink, staging_dir.name, dir_fd=fd)
            sub = None
        if sub is not None:
            try:
                _empty_tree_fd(sub, budget, 0)
            finally:
                os.close(sub)
        try:
            os.mkdir(staging_dir.name, 0o700, dir_fd=fd)
        except FileExistsError:
            pass
        st = os.stat(staging_dir.name, dir_fd=fd, follow_symlinks=False)
        if not stat.S_ISDIR(st.st_mode):
            raise OSError(errno.ELOOP, f"{staging_dir} is not a directory")
    finally:
        os.close(fd)


_DIR_NOFOLLOW = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_DIRECTORY", 0)


def _fd_walk_supported() -> bool:
    """Whether this platform can walk a directory through no-follow descriptors."""
    return (
        bool(getattr(os, "O_NOFOLLOW", 0) and getattr(os, "O_DIRECTORY", 0))
        and os.mkdir in os.supports_dir_fd
        and os.unlink in os.supports_dir_fd
        and os.rmdir in os.supports_dir_fd
        and os.scandir in os.supports_fd
    )


def _best_effort(func: Callable[..., object], *args: object, **kwargs: object) -> bool:
    """Run one removal; ``True`` when it succeeded."""
    try:
        func(*args, **kwargs)
    except OSError:
        return False
    return True


def _spend(budget: list[int], depth: int) -> None:
    """Count one entry against the walk's caps; ``OSError`` past either one."""
    budget[0] -= 1
    if budget[0] < 0:
        raise OSError(
            errno.E2BIG,
            f"the staging area holds more than {MAX_STAGING_ENTRIES} entries; " "it is not cleared",
        )
    if depth > MAX_STAGING_DEPTH:
        raise OSError(
            errno.E2BIG,
            f"the staging area is nested deeper than {MAX_STAGING_DEPTH} levels; "
            "it is not cleared",
        )


def _empty_tree_fd(fd: int, budget: list[int], depth: int) -> None:
    """Remove everything inside the directory open at *fd*, never following a link.

    ``os.scandir`` streams entries, so memory stays flat whatever the directory holds.
    It makes another pass while the last one removed something, since entries removed
    mid-listing may hide others; the shared budget ends the walk even if a child keeps
    adding names. A pass that removes nothing ends it (best-effort).
    """
    while True:
        removed = False
        with os.scandir(fd) as it:
            for entry in it:
                _spend(budget, depth)
                if entry.is_dir(follow_symlinks=False):
                    try:
                        sub = os.open(entry.name, _DIR_NOFOLLOW, dir_fd=fd)
                    except OSError:
                        removed |= _best_effort(os.unlink, entry.name, dir_fd=fd)
                        continue
                    try:
                        _empty_tree_fd(sub, budget, depth + 1)
                    finally:
                        os.close(sub)
                    removed |= _best_effort(os.rmdir, entry.name, dir_fd=fd)
                else:
                    removed |= _best_effort(os.unlink, entry.name, dir_fd=fd)
        if not removed:
            return


def _empty_tree_pinned(pin: PinnedDirectory, budget: list[int], depth: int) -> None:
    """:func:`_empty_tree_fd` for a platform without descriptor-relative calls (Windows).

    Each directory is entered only through :meth:`PinnedDirectory.child`, which refuses
    a link or junction at the open and keeps every ancestor pinned, so nothing outside
    the staging area is reached. A link found inside is removed as a name, never entered.
    """
    while True:
        removed = False
        names = pin.names_bounded(max(budget[0], 0))
        if names is None:
            raise OSError(
                errno.E2BIG,
                f"the staging area holds more than {MAX_STAGING_ENTRIES} entries; "
                "it is not cleared",
            )
        for name in names:
            _spend(budget, depth)
            if pin.is_dir(name):
                try:
                    sub = pin.child(name)
                except NotADirectoryError:
                    removed |= _best_effort(pin.unlink, name)
                    continue
                with sub:
                    _empty_tree_pinned(sub, budget, depth + 1)
                removed |= _best_effort(pin.rmdir, name)
            else:
                removed |= _best_effort(pin.unlink, name)
        if not removed:
            return


# shortcut: the table is refreshed by hand from the PyPI JSON API when the pinned
# version or the supported platform/Python set changes; upgrade to a generated
# table if that cadence grows.
