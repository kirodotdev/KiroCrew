"""The gateway imports only from directories a sandboxed child cannot write.

Two gateway-import directories are sealed read-only for every sandboxed child, on both
launchers and at every tier: the interpreter's own ``site-packages`` and the gateway's
provisioning prefix ``<data home>/gateway-site``. The ``memory-index`` (usearch) and
FAISS accelerators are provisioned in a download, verify and promote split: a sandboxed
child downloads the pinned wheel into ``<data home>/provisioning-staging`` (a child-writable
directory that is NEVER on the gateway's ``sys.path``), then the gateway verifies the
wheel's sha256 against the committed table (:mod:`kiro_crew.provisioning_wheels`) and
unpacks the verified bytes into ``gateway-site``, which it imports from. Only the
committed hash is trusted, so a wheel whose hash differs -- even one with a
self-consistent ``RECORD`` -- is refused.
"""

from __future__ import annotations

import hashlib
import io
import os
import sys
import zipfile
from pathlib import Path

import pytest

from kiro_crew import sandbox_seatbelt, sandbox_startup_seals
from kiro_crew.sandbox_plan import (
    BACKEND_NAMESPACE,
    BACKEND_SEATBELT,
    CarveoutProbe,
    PlanHost,
    SandboxRequest,
    plan_confinement,
)
from kiro_crew.testing.links import make_dir_link

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")

HOME = "/srv/u"
GATEWAY_SITE = "/srv/u/.kiro/crew/gateway-site"
SITE_DIRS = (GATEWAY_SITE,)


def _host(**overrides: object) -> PlanHost:
    fields: dict[str, object] = {
        "home": HOME,
        "cwd": "/work",
        "tier_dirs": (".aws",),
        "crew_readonly_targets": (".kiro/crew/config.json",),
        "sealed_site_dir_targets": SITE_DIRS,
        "uid": 1000,
        "gid": 1000,
    }
    fields.update(overrides)
    return PlanHost(**fields)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# What the resolvers name.
# --------------------------------------------------------------------------- #


def test_the_gateway_site_resolver_names_the_prefix_both_spellings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.config import paths

    home = tmp_path / "home"
    (home / "gateway-site").mkdir(parents=True)
    # A symlinked data home: the resolver keeps both the spelling and the canonical target.
    linked = tmp_path / "link"
    make_dir_link(linked, home)
    monkeypatch.setattr(paths, "data_home", lambda: linked)
    sandbox_startup_seals._resolved_gateway_site_targets.cache_clear()
    try:
        out = list(sandbox_startup_seals._resolved_gateway_site_targets())
    finally:
        sandbox_startup_seals._resolved_gateway_site_targets.cache_clear()
    assert str(linked / "gateway-site") in out
    assert str((home / "gateway-site").resolve()) in out


def test_the_gateway_site_resolver_creates_an_absent_root_and_names_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.config import paths

    home = tmp_path / "fresh-home"
    monkeypatch.setattr(paths, "data_home", lambda: home)
    sandbox_startup_seals._resolved_gateway_site_targets.cache_clear()
    try:
        out = sandbox_startup_seals._resolved_gateway_site_targets()
    finally:
        sandbox_startup_seals._resolved_gateway_site_targets.cache_clear()
    assert (home / "gateway-site").is_dir()
    assert str(home / "gateway-site") in out


# --------------------------------------------------------------------------- #
# Both gateway-import directories are read-only on both launchers, at every tier.
# --------------------------------------------------------------------------- #


@_POSIX_ONLY
@pytest.mark.parametrize("tier", ["standard", "cc", "strict"])
@pytest.mark.parametrize("backend", [BACKEND_NAMESPACE, BACKEND_SEATBELT])
def test_each_gateway_import_dir_is_read_only_at_every_tier(tier: str, backend: str) -> None:
    plan = plan_confinement(SandboxRequest(tier=tier, backend=backend), _host())
    for site_dir in SITE_DIRS:
        assert site_dir in plan.readonly, (tier, backend, site_dir)


@_POSIX_ONLY
def test_the_seatbelt_profile_denies_writing_the_gateway_site_subtree() -> None:
    plan = plan_confinement(SandboxRequest(tier="standard", backend=BACKEND_SEATBELT), _host())
    profile = sandbox_seatbelt.render_seatbelt_profile(plan)
    assert f'(deny file-write* (subpath "{GATEWAY_SITE}"))' in profile
    assert f'(deny file-link (subpath "{GATEWAY_SITE}"))' in profile


@_POSIX_ONLY
def test_an_operator_write_exception_cannot_reopen_a_gateway_import_dir() -> None:
    plan = plan_confinement(SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE), _host())
    for site_dir in SITE_DIRS:
        assert site_dir not in plan.writable, site_dir


def _dir_probe(path: str) -> CarveoutProbe:
    return CarveoutProbe(raw=path, lexical=path, canonical=path, is_dir=True)


@_POSIX_ONLY
@pytest.mark.parametrize("backend", [BACKEND_NAMESPACE, BACKEND_SEATBELT])
@pytest.mark.parametrize("exception", [GATEWAY_SITE, "/srv/u/.kiro/crew"])
def test_an_operator_write_exception_holding_the_gateway_site_is_refused(
    backend: str, exception: str
) -> None:
    """An operator's read-only ``/srv`` with a write exception over the gateway prefix.

    The exception holds (or is) the sealed prefix, so the plan refuses it with a
    logged refusal and grants no write access there; the seal stays.
    """
    host = _host(
        operator_readonly_probes=(_dir_probe("/srv"),),
        operator_exception_probes=(_dir_probe(exception),),
    )
    plan = plan_confinement(SandboxRequest(tier="standard", backend=backend), host)
    assert plan.operator_writable == ()
    refused = [r for r in plan.refusals if r.args and r.args[0] == exception]
    assert len(refused) == 1, plan.refusals
    assert "sandbox_readonly_exceptions" in refused[0].message
    assert GATEWAY_SITE in plan.readonly


@_POSIX_ONLY
def test_an_operator_write_exception_beside_the_gateway_site_is_kept() -> None:
    """The control: an exception that does not hold a gateway import dir is applied."""
    host = _host(
        operator_readonly_probes=(_dir_probe("/srv"),),
        operator_exception_probes=(_dir_probe("/srv/data"),),
    )
    plan = plan_confinement(SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE), host)
    assert plan.operator_writable == ("/srv/data",)
    assert not [r for r in plan.refusals if r.args and r.args[0] == "/srv/data"]


# --------------------------------------------------------------------------- #
# The gateway prefix is on the gateway's path; staging and app-build are not.
# --------------------------------------------------------------------------- #


def test_prefixes_live_under_the_data_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import sandbox_site_prefix
    from kiro_crew.config import paths

    home = tmp_path / "home"
    monkeypatch.setattr(paths, "data_home", lambda: home)
    assert sandbox_site_prefix.gateway_site_prefix() == home / "gateway-site"
    assert sandbox_site_prefix.provisioning_staging_dir() == home / "provisioning-staging"
    # Each accelerator downloads into its own subdirectory.
    assert (
        sandbox_site_prefix.provisioning_staging_dir("usearch")
        == home / "provisioning-staging" / "usearch"
    )
    assert sandbox_site_prefix.provisioning_staging_dir(
        "usearch"
    ) != sandbox_site_prefix.provisioning_staging_dir("faiss-cpu")


def test_ensure_gateway_site_inserts_into_path_without_running_pth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox_site_prefix
    from kiro_crew.config import paths

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(paths, "data_home", lambda: home)

    saved = list(sys.path)
    try:
        prefix = sandbox_site_prefix.ensure_gateway_site_on_path()
        # One prefix per interpreter version, under the sealed gateway-site root.
        assert prefix == home / "gateway-site" / sys.implementation.cache_tag
        assert prefix == sandbox_site_prefix.gateway_site_dir()
        assert prefix.is_dir()
        assert str(home / "gateway-site") not in sys.path
        entry = str(prefix)
        assert entry in sys.path
        # Idempotent: a second call adds no duplicate.
        sandbox_site_prefix.ensure_gateway_site_on_path()
        assert sys.path.count(entry) == 1
        # A path configuration file in the prefix is not processed by a plain insert
        # (site.addsitedir would process it; sys.path.insert does not).
        (prefix / "extra.pth").write_text(
            "import kiro_crew.sandbox_site_prefix as m; m._PTH_RAN = True\n",
            encoding="utf-8",
        )
        sandbox_site_prefix.ensure_gateway_site_on_path()
        assert not getattr(sandbox_site_prefix, "_PTH_RAN", False)
        # The staging directory is never put on sys.path.
        assert str(sandbox_site_prefix.provisioning_staging_dir()) not in sys.path
        assert not any(p.startswith(str(home / "provisioning-staging")) for p in sys.path)
    finally:
        sys.path[:] = saved


def test_the_staging_dir_is_not_sealed() -> None:
    # The staging directory is child-writable (the sandboxed download writes it) and off
    # the gateway path, so it is not in the sealed set.
    plan = plan_confinement(SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE), _host())
    assert f"{HOME}/.kiro/crew/provisioning-staging" not in plan.readonly


# --------------------------------------------------------------------------- #
# Promote: verify staged wheels against the committed hash table, then unpack.
# --------------------------------------------------------------------------- #


def _make_wheel(path: Path, *, dist: str = "fakepkg", version: str = "1.0") -> bytes:
    """Write a minimal importable wheel at *path* and return its bytes."""
    buf = io.BytesIO()
    record = f"{dist}/__init__.py,,\n{dist}-{version}.dist-info/RECORD,,\n"
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"{dist}/__init__.py", "VALUE = 7\n")
        zf.writestr(f"{dist}-{version}.dist-info/METADATA", f"Name: {dist}\nVersion: {version}\n")
        zf.writestr(f"{dist}-{version}.dist-info/RECORD", record)
    data = buf.getvalue()
    path.write_bytes(data)
    return data


def _pin(monkeypatch: pytest.MonkeyPatch, filename: str, sha256: str) -> None:
    from kiro_crew import provisioning_wheels as pw

    monkeypatch.setitem(pw.PINNED_WHEEL_SHA256, filename, sha256)


def test_happy_path_promote_unpacks_and_import_resolves_from_the_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import provisioning_wheels as pw

    staging = tmp_path / "staging"
    staging.mkdir()
    dest = tmp_path / "gateway-site"
    fn = "fakepkg-1.0-py3-none-any.whl"
    data = _make_wheel(staging / fn)
    _pin(monkeypatch, fn, hashlib.sha256(data).hexdigest())

    pw.promote_staged_wheels(staging, dest, expected_dist="fakepkg")

    assert (dest / "fakepkg" / "__init__.py").is_file()
    # The import system resolves the promoted package from the sealed prefix: with the
    # prefix on sys.path, find_spec locates it and its origin is the unpacked file.
    # (find_spec stands in for `import usearch`/`faiss`, with no sys.modules eviction.)
    import importlib.util

    saved = list(sys.path)
    sys.path.insert(0, str(dest))
    try:
        spec = importlib.util.find_spec("fakepkg")
    finally:
        sys.path[:] = saved
    assert spec is not None and spec.origin is not None
    assert Path(spec.origin) == dest / "fakepkg" / "__init__.py"


def test_a_wheel_with_a_different_hash_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import provisioning_wheels as pw

    staging = tmp_path / "staging"
    staging.mkdir()
    dest = tmp_path / "gateway-site"
    fn = "fakepkg-1.0-py3-none-any.whl"
    data = _make_wheel(staging / fn)
    _pin(monkeypatch, fn, hashlib.sha256(data).hexdigest())
    # The staged bytes differ from the pinned ones.
    (staging / fn).write_bytes(data + b"extra")

    with pytest.raises(pw.PromoteError, match="sha256 mismatch"):
        pw.promote_staged_wheels(staging, dest, expected_dist="fakepkg")
    assert not dest.exists() or not any(dest.iterdir())


def test_a_staged_link_is_refused_without_being_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import provisioning_wheels as pw

    staging = tmp_path / "staging"
    staging.mkdir()
    # A directory link named like a pinned wheel (a junction on Windows).
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    fn = "fakepkg-1.0-py3-none-any.whl"
    _pin(monkeypatch, fn, "0" * 64)
    make_dir_link(staging / fn, elsewhere)

    with pytest.raises(pw.PromoteError, match="link"):
        pw.promote_staged_wheels(staging, tmp_path / "gateway-site", expected_dist="fakepkg")


@pytest.mark.parametrize("linked", ["root", "leaf"])
def test_a_linked_staging_directory_is_refused_and_its_target_untouched(
    tmp_path: Path, linked: str
) -> None:
    from kiro_crew import provisioning_wheels as pw

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep.txt").write_text("x", encoding="utf-8")
    root = tmp_path / "provisioning-staging"
    if linked == "root":
        make_dir_link(root, elsewhere)
    else:
        root.mkdir()
        make_dir_link(root / "usearch", elsewhere)
    staging = root / "usearch"

    with pytest.raises(OSError):
        pw.reset_staging_dir(staging)
    with pytest.raises(pw.PromoteError):
        pw.promote_staged_wheels(staging, tmp_path / "gateway-site", expected_dist="usearch")
    assert sorted(p.name for p in elsewhere.iterdir()) == ["keep.txt"]


def test_a_junction_staging_parent_is_refused_before_any_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Windows junction is not a symlink to ``Path.is_symlink``; the shared
    link-or-junction check refuses it before anything is removed."""
    from kiro_crew import provisioning_wheels as pw

    root = tmp_path / "provisioning-staging"
    staging = root / "usearch"
    staging.mkdir(parents=True)
    (staging / "keep.whl").write_bytes(b"x")
    monkeypatch.setattr(pw, "is_link_or_junction", lambda p: Path(p) == root)

    with pytest.raises(OSError):
        pw.reset_staging_dir(staging)
    assert (staging / "keep.whl").exists()


def test_reset_gives_an_empty_staging_directory(tmp_path: Path) -> None:
    from kiro_crew import provisioning_wheels as pw

    staging = tmp_path / "provisioning-staging" / "usearch"
    staging.mkdir(parents=True)
    (staging / "old.whl").write_bytes(b"x")
    pw.reset_staging_dir(staging)
    assert staging.is_dir() and not any(staging.iterdir())


@pytest.fixture(params=["fd", "path"])
def _staging_walk(request, monkeypatch: pytest.MonkeyPatch) -> str:
    """Run a reset test through the descriptor walk and through the path walk."""
    from kiro_crew import provisioning_wheels as pw

    if request.param == "fd" and not pw._fd_walk_supported():
        pytest.skip("this platform has no descriptor-relative walk")
    if request.param == "path":
        monkeypatch.setattr(pw, "_fd_walk_supported", lambda: False)
    return request.param


def test_reset_clears_a_nested_tree_within_the_caps(tmp_path: Path, _staging_walk: str) -> None:
    from kiro_crew import provisioning_wheels as pw

    staging = tmp_path / "provisioning-staging" / "usearch"
    leaf = staging
    for level in range(pw.MAX_STAGING_DEPTH):
        leaf = leaf / f"d{level}"
    leaf.mkdir(parents=True)
    for i in range(5):
        (leaf / f"f{i}").write_bytes(b"x")
    pw.reset_staging_dir(staging)
    assert staging.is_dir() and not any(staging.iterdir())


def test_reset_removes_a_link_inside_staging_without_entering_it(
    tmp_path: Path, _staging_walk: str
) -> None:
    from kiro_crew import provisioning_wheels as pw

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep.txt").write_text("x", encoding="utf-8")
    staging = tmp_path / "provisioning-staging" / "usearch"
    staging.mkdir(parents=True)
    make_dir_link(staging / "inner", elsewhere)
    pw.reset_staging_dir(staging)
    assert not any(staging.iterdir())
    assert sorted(p.name for p in elsewhere.iterdir()) == ["keep.txt"]


def test_reset_refuses_a_staging_area_past_the_entry_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _staging_walk: str
) -> None:
    """A child that fills staging makes the reset stop at the cap, not walk it all."""
    from kiro_crew import provisioning_wheels as pw

    monkeypatch.setattr(pw, "MAX_STAGING_ENTRIES", 20)
    staging = tmp_path / "provisioning-staging" / "usearch"
    staging.mkdir(parents=True)
    for i in range(50):
        (staging / f"f{i}").write_bytes(b"")
    with pytest.raises(OSError, match="more than 20 entries"):
        pw.reset_staging_dir(staging)
    # The walk stopped at the cap: most of the planted names are still there.
    assert len(list(staging.iterdir())) >= 50 - 20


def test_reset_refuses_a_staging_area_past_the_depth_cap(
    tmp_path: Path, _staging_walk: str
) -> None:
    from kiro_crew import provisioning_wheels as pw

    staging = tmp_path / "provisioning-staging" / "usearch"
    leaf = staging
    for level in range(pw.MAX_STAGING_DEPTH + 3):
        leaf = leaf / f"d{level}"
    leaf.mkdir(parents=True)
    with pytest.raises(OSError, match="deeper than"):
        pw.reset_staging_dir(staging)


def test_promote_refuses_a_staging_area_past_the_wheel_cap(tmp_path: Path) -> None:
    from kiro_crew import provisioning_wheels as pw

    staging = tmp_path / "staging"
    staging.mkdir()
    for i in range(pw.MAX_STAGED_WHEELS + 1):
        (staging / f"x{i}.whl").write_bytes(b"")
    with pytest.raises(pw.PromoteError, match="more than"):
        pw.promote_staged_wheels(staging, tmp_path / "gateway-site", expected_dist="x")
    assert not (tmp_path / "gateway-site").exists()


def test_a_failed_unpack_leaves_nothing_in_the_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import provisioning_wheels as pw

    staging = tmp_path / "staging"
    staging.mkdir()
    dest = tmp_path / "gateway-site"
    good = "fakepkg-1.0-py3-none-any.whl"
    bad = "otherpkg-1.0-py3-none-any.whl"
    _pin(monkeypatch, good, hashlib.sha256(_make_wheel(staging / good)).hexdigest())
    _pin(monkeypatch, bad, hashlib.sha256(_make_wheel(staging / bad, dist="otherpkg")).hexdigest())
    real_unpack = pw._unpack_wheel_bytes

    def _fail_second(data: bytes, filename: str, dest_prefix: Path) -> None:
        if filename == bad:
            raise OSError("disk full")
        real_unpack(data, filename, dest_prefix)

    monkeypatch.setattr(pw, "_unpack_wheel_bytes", _fail_second)
    with pytest.raises(OSError, match="disk full"):
        pw.promote_staged_wheels(staging, dest, expected_dist="fakepkg")
    assert not any(dest.iterdir())


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a POSIX FIFO")
def test_a_staged_pipe_is_refused_without_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import provisioning_wheels as pw

    staging = tmp_path / "staging"
    staging.mkdir()
    fn = "fakepkg-1.0-py3-none-any.whl"
    _pin(monkeypatch, fn, "0" * 64)
    os.mkfifo(staging / fn)

    with pytest.raises(pw.PromoteError, match="not a regular file"):
        pw.promote_staged_wheels(staging, tmp_path / "gateway-site", expected_dist="fakepkg")


def test_an_oversized_staged_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import provisioning_wheels as pw

    staging = tmp_path / "staging"
    staging.mkdir()
    fn = "fakepkg-1.0-py3-none-any.whl"
    data = _make_wheel(staging / fn)
    _pin(monkeypatch, fn, hashlib.sha256(data).hexdigest())
    monkeypatch.setattr(pw, "MAX_WHEEL_BYTES", len(data) - 1)

    with pytest.raises(pw.PromoteError, match="larger than a pinned wheel"):
        pw.promote_staged_wheels(staging, tmp_path / "gateway-site", expected_dist="fakepkg")


def test_a_wheel_with_a_self_consistent_record_but_wrong_pinned_hash_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The wheel's INTERNAL RECORD matches its contents, but the committed hash does not:
    # we trust the committed hash, not RECORD, so it is refused.
    from kiro_crew import provisioning_wheels as pw

    staging = tmp_path / "staging"
    staging.mkdir()
    dest = tmp_path / "gateway-site"
    fn = "fakepkg-1.0-py3-none-any.whl"
    _make_wheel(staging / fn)  # a valid, self-consistent wheel
    _pin(monkeypatch, fn, "0" * 64)  # but the committed hash disagrees

    with pytest.raises(pw.PromoteError, match="sha256 mismatch"):
        pw.promote_staged_wheels(staging, dest, expected_dist="fakepkg")
    assert not dest.exists() or not any(dest.iterdir())


def test_an_extra_file_in_staging_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import provisioning_wheels as pw

    staging = tmp_path / "staging"
    staging.mkdir()
    dest = tmp_path / "gateway-site"
    fn = "fakepkg-1.0-py3-none-any.whl"
    data = _make_wheel(staging / fn)
    _pin(monkeypatch, fn, hashlib.sha256(data).hexdigest())
    (staging / "sneaky.py").write_text("print('hi')\n", encoding="utf-8")

    with pytest.raises(pw.PromoteError, match="non-wheel"):
        pw.promote_staged_wheels(staging, dest, expected_dist="fakepkg")
    assert not dest.exists() or not any(dest.iterdir())


def test_a_wheel_with_no_pinned_hash_is_refused(tmp_path: Path) -> None:
    from kiro_crew import provisioning_wheels as pw

    staging = tmp_path / "staging"
    staging.mkdir()
    dest = tmp_path / "gateway-site"
    # A filename that is NOT in the committed table.
    _make_wheel(staging / "unknownpkg-9.9-py3-none-any.whl", dist="unknownpkg", version="9.9")

    with pytest.raises(pw.PromoteError, match="no pinned hash"):
        pw.promote_staged_wheels(staging, dest, expected_dist="unknownpkg")
    assert not dest.exists() or not any(dest.iterdir())


def test_the_expected_distribution_must_be_among_the_downloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import provisioning_wheels as pw

    staging = tmp_path / "staging"
    staging.mkdir()
    dest = tmp_path / "gateway-site"
    fn = "fakepkg-1.0-py3-none-any.whl"
    data = _make_wheel(staging / fn)
    _pin(monkeypatch, fn, hashlib.sha256(data).hexdigest())

    with pytest.raises(pw.PromoteError, match="did not include"):
        pw.promote_staged_wheels(staging, dest, expected_dist="somethingelse")


def test_every_expected_distribution_must_be_among_the_downloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import provisioning_wheels as pw

    staging = tmp_path / "staging"
    staging.mkdir()
    dest = tmp_path / "gateway-site"
    fn = "fakepkg-1.0-py3-none-any.whl"
    data = _make_wheel(staging / fn)
    _pin(monkeypatch, fn, hashlib.sha256(data).hexdigest())

    with pytest.raises(pw.PromoteError, match="did not include fakedep"):
        pw.promote_staged_wheels(staging, dest, expected_dist=("fakepkg", "fakedep"))
    assert not dest.exists()


def test_the_pinned_table_covers_usearch_and_faiss() -> None:
    from kiro_crew import provisioning_wheels as pw

    assert any(name.startswith("usearch-") for name in pw.PINNED_WHEEL_SHA256)
    assert any(name.startswith("faiss_cpu-") for name in pw.PINNED_WHEEL_SHA256)
    assert pw.USEARCH_DISTS == ("usearch", "numkong")
    # numkong is pinned for every Python, OS family and architecture usearch is.

    def targets(dist: str) -> set[tuple[str, str, str]]:
        out = set()
        for name in pw.PINNED_WHEEL_SHA256:
            if not name.startswith(dist + "-"):
                continue
            _, _, python, _, platform = name[: -len(".whl")].split("-", 4)
            family = next(f for f in ("macosx", "musllinux", "manylinux", "win") if f in platform)
            arch = next(a for a in ("arm64", "aarch64", "x86_64", "amd64") if a in platform)
            out.add((python, family, arch))
        return out

    assert targets("usearch") and targets("usearch") == targets("numkong")
    # Every value is a 64-hex-char sha256.
    for name, digest in pw.PINNED_WHEEL_SHA256.items():
        assert len(digest) == 64 and all(c in "0123456789abcdef" for c in digest), name


# --------------------------------------------------------------------------- #
# The download step asks pip to download (not install) into the staging dir.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_memory_index_install_downloads_into_staging_not_the_gateway_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.config import paths
    from kiro_crew.dashboard import memory_index_install as mod

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(paths, "data_home", lambda: home)

    captured: dict[str, list[str]] = {}

    async def _fake_pip_ok() -> tuple[bool, str]:
        return True, ""

    async def _fake_wrap(argv, mode, _prepare):  # type: ignore[no-untyped-def]
        captured["argv"] = list(argv)
        from kiro_crew.sandbox import SandboxUnavailableError

        raise SandboxUnavailableError("unavailable", "none", "short-circuit after capturing argv")

    monkeypatch.setattr(mod, "is_bundled_interpreter", lambda: False)
    monkeypatch.setattr(mod, "_ensure_pip_available", _fake_pip_ok)
    monkeypatch.setattr(mod, "wrap_argv_async", _fake_wrap)

    await mod._pip_install()

    argv = captured["argv"]
    staging = str(home / "provisioning-staging" / "usearch")
    assert "download" in argv, argv
    assert "install" not in argv, argv
    assert "--dest" in argv and argv[argv.index("--dest") + 1] == staging, argv
    # The staging directory is not the gateway import prefix and is not on sys.path.
    assert str(home / "gateway-site") not in argv, argv
    assert staging not in sys.path


# --------------------------------------------------------------------------- #
# Tampering with the promoted files is detected at start-up and the prefix is refused.
# --------------------------------------------------------------------------- #


def _promoted_prefix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Promote one pinned fake wheel into ``<tmp>/home/gateway-site/<tag>`` and return it."""
    from kiro_crew import provisioning_wheels as pw
    from kiro_crew import sandbox_site_prefix
    from kiro_crew.config import paths

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(paths, "data_home", lambda: home)
    staging = tmp_path / "staging"
    staging.mkdir()
    fn = "fakepkg-1.0-py3-none-any.whl"
    data = _make_wheel(staging / fn)
    _pin(monkeypatch, fn, hashlib.sha256(data).hexdigest())
    dest = sandbox_site_prefix.gateway_site_dir()
    pw.promote_staged_wheels(staging, dest, expected_dist="fakepkg")
    return dest


def test_an_untouched_promoted_prefix_is_put_on_the_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox_site_prefix

    saved = list(sys.path)
    try:
        dest = _promoted_prefix(tmp_path, monkeypatch)
        assert sandbox_site_prefix.tampered_files(dest) == []
        sys.path[:] = [p for p in sys.path if p != str(dest)]
        sandbox_site_prefix.ensure_gateway_site_on_path()
        assert str(dest) in sys.path
    finally:
        sys.path[:] = saved


@pytest.mark.parametrize("change", ["edit", "add", "delete"])
def test_a_changed_promoted_file_is_refused_and_logged_at_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from kiro_crew import sandbox_site_prefix

    logged: list[dict] = []

    class _Sel:
        def log_api_access(self, **kw: object) -> None:
            logged.append(kw)

    import kiro_crew.sel as sel_module

    monkeypatch.setattr(sel_module, "sel", lambda: _Sel())
    saved = list(sys.path)
    try:
        dest = _promoted_prefix(tmp_path, monkeypatch)
        if change == "edit":
            (dest / "fakepkg" / "__init__.py").write_text("VALUE = 8\n", encoding="utf-8")
        elif change == "add":
            (dest / "fakepkg" / "evil.py").write_text("x = 1\n", encoding="utf-8")
        else:
            (dest / "fakepkg" / "__init__.py").unlink()
        sys.path[:] = [p for p in sys.path if p != str(dest)]
        sandbox_site_prefix.ensure_gateway_site_on_path()
        assert str(dest) not in sys.path
    finally:
        sys.path[:] = saved
    assert [row["operation"] for row in logged] == ["gateway_site_tamper"]
    assert logged[0]["outcome"] == "denied"


def test_bytecode_written_beside_promoted_sources_is_not_tampering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox_site_prefix

    dest = _promoted_prefix(tmp_path, monkeypatch)
    cache = dest / "fakepkg" / "__pycache__"
    cache.mkdir()
    (cache / "__init__.cpython-312.pyc").write_bytes(b"\0")
    assert sandbox_site_prefix.tampered_files(dest) == []


def test_a_new_verified_promote_repairs_a_tampered_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import provisioning_wheels as pw
    from kiro_crew import sandbox_site_prefix

    saved = list(sys.path)
    try:
        dest = _promoted_prefix(tmp_path, monkeypatch)
        (dest / "fakepkg" / "__init__.py").write_text("VALUE = 8\n", encoding="utf-8")
        assert sandbox_site_prefix.tampered_files(dest)
        staging = tmp_path / "staging2"
        staging.mkdir()
        fn = "fakepkg-1.0-py3-none-any.whl"
        _pin(monkeypatch, fn, hashlib.sha256(_make_wheel(staging / fn)).hexdigest())
        pw.promote_staged_wheels(staging, dest, expected_dist="fakepkg")
        assert (dest / "fakepkg" / "__init__.py").read_text(encoding="utf-8") == "VALUE = 7\n"
        assert sandbox_site_prefix.tampered_files(dest) == []
    finally:
        sys.path[:] = saved


# --------------------------------------------------------------------------- #
# The seal does not cover the gateway's own venv: the writes the installer-adjacent
# steps need stay in the plan's writable set.
# --------------------------------------------------------------------------- #


@_POSIX_ONLY
@pytest.mark.parametrize("backend", [BACKEND_NAMESPACE, BACKEND_SEATBELT])
@pytest.mark.parametrize("tier", ["standard", "cc", "strict"])
def test_the_gateway_venv_stays_writable_for_pip_pull_build_and_script_repair(
    tier: str, backend: str
) -> None:
    """Dev Fleet Pull + Build, console-script repair and ``pip install`` into the venv.

    All three write ``<venv>/lib/pythonX/site-packages``, ``<venv>/bin`` and
    ``<venv>/pyvenv.cfg``'s siblings. None of them is in the sealed set, so the plan
    keeps them as writable as on main.
    """
    venv = "/opt/kirocrew/venv"
    paths = (
        venv + "/lib/python3.12/site-packages",
        venv + "/lib/python3.12/site-packages/kirocrew.pth",
        venv + "/bin/kirocrew",
        venv + "/pyvenv.cfg",
        HOME + "/.local/bin/kirocrew",
    )
    plan = plan_confinement(SandboxRequest(tier=tier, backend=backend), _host())
    for path in paths:
        assert path not in plan.readonly, (tier, backend, path)


def test_the_prefix_comes_before_site_packages_so_a_planted_copy_cannot_shadow_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox_site_prefix
    from kiro_crew.config import paths

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(paths, "data_home", lambda: home)
    site = tmp_path / "venv" / "lib" / "python3.12" / "site-packages"
    saved = list(sys.path)
    try:
        sys.path[:] = ["/stdlib", str(site), "/other"]
        prefix = sandbox_site_prefix.ensure_gateway_site_on_path()
        assert sys.path == ["/stdlib", str(prefix), str(site), "/other"]
    finally:
        sys.path[:] = saved
