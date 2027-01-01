"""``fetch_bases`` is bounded by what git receives, not by the estimate it starts from.

What is pinned, against a real ``git`` in ``tmp_path``: a commit that replaces a large
file with a small one makes the estimate small, while the version the fill fetches is
the large one; that fetch stops at the cap and the version stays absent. A fill under
the cap still fetches it.
"""

from __future__ import annotations

import random
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import test_host_pod_bundle_git as base_tests
from host_pod_git_helpers import git as _git

from kiro_crew import supervised_tree
from kiro_crew.cloud import host_pod_bundle as hb

unsandboxed = base_tests.unsandboxed

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the bound is a POSIX file size limit"
)

#: The cap the test runs under, well below the large earlier version.
_CAP = 64 * 1024


@pytest.fixture()
def shrunk(tmp_path: Path, unsandboxed: None, monkeypatch: pytest.MonkeyPatch) -> dict:
    """A partial clone whose commit replaces a 400 KB file of seeded random bytes with a short one."""
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / "big.bin").write_bytes(random.Random(58494).randbytes(400_000))
    _git(seed, "add", ".")
    _git(seed, "commit", "-q", "-m", "A")
    (seed / "big.bin").write_bytes(b"small\n")
    _git(seed, "commit", "-q", "-am", "P1")
    public = tmp_path / "public.git"
    _git(tmp_path, "clone", "-q", "--bare", str(seed), str(public))
    _git(public, "config", "uploadpack.allowfilter", "true")
    _git(public, "config", "uploadpack.allowanysha1inwant", "true")
    work = tmp_path / "work"
    _git(
        tmp_path,
        "clone",
        "-q",
        "--filter=blob:none",
        "--no-checkout",
        f"file://{public}",
        str(work),
    )
    base = _git(work, "rev-parse", "origin/main~1", lazy=False)
    head = _git(work, "rev-parse", "origin/main", lazy=False)
    _git(work, "cat-file", "-p", f"{head}:big.bin")  # the current version, so its size is read
    monkeypatch.setattr(hb.hpu, "allowed", lambda url: url.startswith("file://"))
    missing = hb.missing_bases(str(work), [base], head, hb.time.monotonic() + hb.BUILD_SECS)
    return {"work": work, "url": f"file://{public}", "missing": missing}


def test_a_fill_whose_earlier_version_is_over_the_cap_fetches_nothing_past_it(
    shrunk, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = shrunk["missing"]
    assert [m.path for m in missing] == ["big.bin"] and sum(m.current_size for m in missing) < _CAP
    monkeypatch.setattr(hb, "MAX_FILL_BYTES", _CAP)
    reason = hb.fill_missing(str(shrunk["work"]), missing, shrunk["url"])
    assert reason.startswith("not fetched:") and "a fetch stops past" in reason
    assert hb._git(str(shrunk["work"]), "cat-file", "-e", missing[0].oid)[0] != 0
    packs = list((shrunk["work"] / ".git" / "objects" / "pack").glob("tmp_pack_*"))
    assert all(p.stat().st_size <= _CAP for p in packs)


def test_the_cap_is_bytes_where_sh_counts_1024_byte_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """macOS's ``sh`` is bash 3.2, whose ``ulimit -f`` block is 1024 bytes, not 512.

    bash run by its own name stands in for it: out of POSIX mode it counts 1024-byte
    blocks too, as every bash before 4.0 does in it.
    """
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("no bash to stand in for macOS's sh")
    monkeypatch.setattr(hb.platform_compat, "trusted_system_bin", lambda name: bash)
    out = tmp_path / "out.bin"
    # 1 KiB writes, unbuffered: whether a kernel cuts one write short at the limit or
    # refuses it whole, the file stops at the limit either way.
    write = (
        "import sys\nwith open(sys.argv[1], 'wb', buffering=0) as f:\n"
        "    for _ in range(12):\n        f.write(bytes(1024))"
    )
    python = supervised_tree.running_interpreter_prefix()
    argv = [*hb._size_limit(4096), *python, "-c", write, str(out)]
    done = subprocess.run(argv, check=False, cwd=tmp_path)  # noqa: S603 - fixed argv
    assert done.returncode != 0
    assert out.stat().st_size <= 4096


def test_a_fill_under_the_cap_still_fetches(shrunk) -> None:
    missing = shrunk["missing"]
    assert hb.fill_missing(str(shrunk["work"]), missing, shrunk["url"]) == ""
    assert hb._git(str(shrunk["work"]), "cat-file", "-e", missing[0].oid)[0] == 0
