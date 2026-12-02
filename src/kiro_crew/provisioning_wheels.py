"""Verify sandboxed wheel downloads against checked-in hashes, then unpack them.

The memory-index (usearch) and FAISS accelerators are optional wheels the gateway
imports in its own process. They are fetched by a sandboxed child -- the network
download stays confined -- into a child-writable staging directory that is NOT on
the gateway's ``sys.path`` and is never imported. The gateway, running unsandboxed
as the legitimate writer, then verifies each staged wheel's sha256 against the
table below and unpacks the verified bytes into its own sealed prefix
(:func:`kiro_crew.sandbox_site_prefix.gateway_site_prefix`), which is read-only to
every sandboxed child.

The trust anchor is the sha256 values **committed here**, not pip's ``RECORD`` or
any other file written into the staging directory: a child that tampers with a
staged wheel can also rewrite any manifest beside it, so only a hash the sandbox
cannot write can be trusted. Verification reads each wheel's bytes once and unpacks
those same in-memory bytes, so a swap between the check and the unpack cannot land.
Unpacking is a plain ``zipfile`` extract and runs no package code.

Refreshing the table: fetch the digests from the PyPI JSON API
(``https://pypi.org/pypi/<name>/<version>/json``) for the pinned version and copy
the ``sha256`` of each wheel. The values below were fetched on 2026-12-02 for the
versions in :data:`USEARCH_VERSION` and :data:`FAISS_VERSION`. A platform whose
wheel is not in the table is refused by :func:`promote_staged_wheels` with a
message that names the file, so a new Python or platform is a visible table update
rather than a silent trust gap.
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path

#: The exact pinned versions downloaded and verified. usearch matches the lower
#: bound of the ``memory-index`` extra (``usearch>=2.26.6,<3`` in ``extras.py``);
#: faiss-cpu is pinned here because the Enable path installed it unpinned before.
USEARCH_VERSION = "2.26.6"
FAISS_VERSION = "1.16.0"

#: ``wheel filename`` -> ``sha256``, for every platform Kiro Crew supports
#: (``python_requires >= 3.12``): macOS arm64 and x86_64, Linux x86_64 and aarch64
#: (glibc manylinux and musl), and Windows amd64 and arm64. faiss-cpu ships one
#: ``abi3`` wheel per non-Windows platform (covers every Python); usearch and the
#: faiss Windows wheels are per-Python, so cp312 and cp313 are listed. Source: the
#: PyPI JSON API (see the module docstring), fetched 2026-12-02.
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
}

#: The exact requirement each sandboxed download asks pip for.
USEARCH_REQUIREMENT = f"usearch=={USEARCH_VERSION}"
FAISS_REQUIREMENT = f"faiss-cpu=={FAISS_VERSION}"


class PromoteError(Exception):
    """A staged wheel could not be verified or unpacked, so nothing was promoted."""


def pip_download_args(staging_dir: Path, requirement: str) -> list[str]:
    """The pip arguments that download one pinned wheel into the staging directory.

    ``--only-binary=:all:`` installs no source distribution (so the download runs no
    build), ``--no-deps`` fetches only the requested distribution (its runtime
    dependencies -- numpy for both -- are already in the gateway), and ``--dest``
    writes the wheel into the child-writable staging directory. No install happens:
    the gateway unpacks the verified wheel itself in :func:`promote_staged_wheels`.
    """
    return [
        "download",
        "--only-binary=:all:",
        "--no-deps",
        "--dest",
        str(staging_dir),
        requirement,
    ]


def _dist_key(name: str) -> str:
    """Normalize a distribution name so ``faiss-cpu`` and ``faiss_cpu`` compare equal."""
    return name.replace("-", "_").lower()


def _wheel_dist_name(filename: str) -> str:
    """The distribution part of a wheel filename (``name-version-...whl``)."""
    return _dist_key(filename.split("-", 1)[0])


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
    data = wheel.read_bytes()
    actual = hashlib.sha256(data).hexdigest()
    if actual != pinned:
        raise PromoteError(f"sha256 mismatch for {wheel.name}; it is not promoted")
    return data


def _unpack_wheel_bytes(data: bytes, filename: str, dest_prefix: Path) -> None:
    """Unpack verified wheel bytes into the prefix with a plain zip extract.

    Every entry is checked to stay within the prefix before anything is written, so a
    crafted entry name cannot escape it. ``zipfile`` writes a link's target as a file
    rather than creating a symlink, so there is no symlink escape either.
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


def promote_staged_wheels(staging_dir: Path, dest_prefix: Path, *, expected_dist: str) -> None:
    """Verify every staged wheel against the pinned table and unpack it into the prefix.

    Runs in the gateway process (the legitimate writer of *dest_prefix*). Refuses, and
    promotes nothing, if the staging directory holds anything other than wheel files,
    if any wheel is not in the pinned table, if any sha256 does not match, or if the
    expected distribution is not among the downloads. The staging directory is
    child-writable, so these checks -- not its contents -- decide what is promoted.
    """
    if not staging_dir.is_dir():
        raise PromoteError(f"the staging directory {staging_dir} does not exist")
    wheels: list[Path] = []
    for entry in sorted(staging_dir.iterdir()):
        if entry.is_dir():
            raise PromoteError(f"unexpected directory in the staging area: {entry.name}")
        if not entry.name.endswith(".whl"):
            raise PromoteError(f"unexpected non-wheel file in the staging area: {entry.name}")
        wheels.append(entry)
    if not wheels:
        raise PromoteError("no wheel was downloaded")

    want = _dist_key(expected_dist)
    verified: list[tuple[bytes, str]] = []
    saw_expected = False
    for wheel in wheels:
        verified.append((_verified_wheel_bytes(wheel), wheel.name))
        if _wheel_dist_name(wheel.name) == want:
            saw_expected = True
    if not saw_expected:
        raise PromoteError(f"the download did not include {expected_dist}")

    dest_prefix.mkdir(parents=True, exist_ok=True)
    for data, filename in verified:
        _unpack_wheel_bytes(data, filename, dest_prefix)


def reset_staging_dir(staging_dir: Path) -> None:
    """Empty and recreate the staging directory before a download.

    Clears a wheel left by an earlier run so the next promote verifies only what this
    download produced. Best-effort on the removal: a fresh ``mkdir`` still gives pip an
    empty destination even if a leftover could not be deleted.
    """
    import shutil

    try:
        shutil.rmtree(staging_dir)
    except FileNotFoundError:
        pass
    except OSError:
        pass
    staging_dir.mkdir(parents=True, exist_ok=True)


def this_platform_has_pinned_wheels(dist: str) -> bool:
    """Whether the pinned table lists at least one wheel for *dist* (any platform).

    A coarse presence check for diagnostics and tests; the authoritative refusal is in
    :func:`promote_staged_wheels`, which matches the actual downloaded filename.
    """
    want = _dist_key(dist)
    return any(_wheel_dist_name(name) == want for name in PINNED_WHEEL_SHA256)


# shortcut: the table is refreshed by hand from the PyPI JSON API when the pinned
# version or the supported platform/Python set changes; upgrade to a generated
# table if that cadence grows.
