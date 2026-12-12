"""Where the gateway keeps provisioned accelerators, why a sandboxed child cannot write
it, and how a later change to its files is caught at start-up.

``gateway-site`` is a crew-home READONLY leaf beside ``extras``. The promote step records
the verified wheels beside the prefix; start-up re-checks them against the pinned table
and refuses a prefix that does not match their contents.
"""

from __future__ import annotations

import hashlib
import io
import os
import sys
import zipfile
from pathlib import Path

import pytest

from kiro_crew import provisioned_prefix, sandbox_leaves, sandbox_precreate


def test_the_prefix_is_its_own_sealed_leaf(tmp_path: Path) -> None:
    leaf = provisioned_prefix.GATEWAY_SITE_LEAF
    assert leaf == "gateway-site"
    assert leaf in sandbox_leaves._CREW_READONLY_LEAVES
    assert leaf in sandbox_precreate._CREW_PRECREATE_READONLY_DIR_LEAVES
    assert leaf in sandbox_precreate._CREW_NOFOLLOW_READONLY_DIR_LEAVES
    assert leaf in sandbox_precreate._DELEGATED_OVERLAP_LEAF_REASONS
    # A sandboxed Crew process may import the accelerators, so it may read them.
    assert leaf in sandbox_leaves._CREW_CHILD_READABLE_LEAVES
    tag = sys.implementation.cache_tag
    assert provisioned_prefix.gateway_site_dir(tmp_path) == tmp_path / "gateway-site" / tag


def test_the_staging_dir_is_outside_the_sealed_leaf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.config import paths

    monkeypatch.setattr(paths, "data_home", lambda: tmp_path)
    staging = provisioned_prefix.provisioning_staging_dir("usearch")
    assert staging == tmp_path / "provisioning-staging" / "usearch"
    assert staging != provisioned_prefix.provisioning_staging_dir("faiss-cpu")
    assert provisioned_prefix.PROVISIONING_STAGING_LEAF not in sandbox_leaves._CREW_READONLY_LEAVES


def test_the_prefix_goes_before_site_packages_once_and_runs_no_pth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = tmp_path / "venv" / "lib" / "python3.12" / "site-packages"
    monkeypatch.setattr(sys, "path", ["stdlib", str(site), "other"])
    prefix = provisioned_prefix.gateway_site_dir(tmp_path)
    # Absent: nothing is added.
    provisioned_prefix.add_gateway_site_to_path(tmp_path)
    assert sys.path == ["stdlib", str(site), "other"]
    # A plain insert does not process a path configuration file (site.addsitedir would).
    # The file comes from a pinned wheel, as a promote lays it down.
    from kiro_crew import provisioning_wheels as pw

    staging = tmp_path / "staging"
    staging.mkdir()
    fn = "pthpkg-1.0-py3-none-any.whl"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("extra.pth", "import kiro_crew.provisioned_prefix as m; m._PTH_RAN = True\n")
        zf.writestr("pthpkg-1.0.dist-info/METADATA", "Name: pthpkg\nVersion: 1.0\n")
    (staging / fn).write_bytes(buf.getvalue())
    monkeypatch.setitem(pw.PINNED_WHEEL_SHA256, fn, hashlib.sha256(buf.getvalue()).hexdigest())
    pw.promote_staged_wheels(staging, prefix, expected_dist="pthpkg")
    assert (prefix / "extra.pth").is_file()
    provisioned_prefix.add_gateway_site_to_path(tmp_path)
    provisioned_prefix.add_gateway_site_to_path(tmp_path)
    assert sys.path == ["stdlib", str(prefix), str(site), "other"]
    assert not getattr(provisioned_prefix, "_PTH_RAN", False)


def test_start_up_adds_a_provisioned_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.config import paths

    prefix = provisioned_prefix.gateway_site_dir(tmp_path)
    prefix.mkdir(parents=True)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    assert paths.ensure_data_home() == tmp_path
    assert str(prefix) in sys.path


# --------------------------------------------------------------------------- #
# Tampering with the promoted files is detected at start-up and the prefix is refused.
# --------------------------------------------------------------------------- #


def _wheel(path: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("fakepkg/__init__.py", "VALUE = 7\n")
        zf.writestr("fakepkg/sub.py", "VALUE = 7\n")
        zf.writestr("fakepkg-1.0.dist-info/METADATA", "Name: fakepkg\nVersion: 1.0\n")
        zf.writestr("fakepkg-1.0.dist-info/RECORD", "")
    data = buf.getvalue()
    path.write_bytes(data)
    return data


def _promote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, staging_name: str) -> Path:
    from kiro_crew import provisioning_wheels as pw

    staging = tmp_path / staging_name
    staging.mkdir()
    fn = "fakepkg-1.0-py3-none-any.whl"
    monkeypatch.setitem(
        pw.PINNED_WHEEL_SHA256, fn, hashlib.sha256(_wheel(staging / fn)).hexdigest()
    )
    dest = provisioned_prefix.gateway_site_dir(tmp_path)
    pw.promote_staged_wheels(staging, dest, expected_dist="fakepkg")
    return dest


@pytest.fixture
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from kiro_crew.config import paths

    monkeypatch.setattr(paths, "data_home", lambda: tmp_path)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "path_hooks", list(sys.path_hooks))
    monkeypatch.setattr(sys, "path_importer_cache", dict(sys.path_importer_cache))
    monkeypatch.setattr(provisioned_prefix, "_VERIFIED", {})
    return tmp_path


def _spec(dest: Path, module: str = "fakepkg") -> object:
    """What an import of *module* from the prefix finds, through the installed hook."""
    import importlib.machinery

    return importlib.machinery.PathFinder.find_spec(module, [str(dest)])


@pytest.fixture
def _logged(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    rows: list[dict] = []

    class _Sel:
        def log_api_access(self, **kw: object) -> None:
            rows.append(kw)

    import kiro_crew.sel as sel_module

    monkeypatch.setattr(sel_module, "sel", lambda: _Sel())
    return rows


def test_an_untouched_promoted_prefix_is_put_on_the_path(
    _home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = _promote(_home, monkeypatch, "staging")
    assert provisioned_prefix.tampered_files(dest) == []
    assert [p.name for p in provisioned_prefix.wheels_dir(dest).iterdir()] == [
        "fakepkg-1.0-py3-none-any.whl"
    ]
    sys.path[:] = [p for p in sys.path if p != str(dest)]
    provisioned_prefix.add_gateway_site_to_path(_home)
    assert str(dest) in sys.path
    assert _spec(dest) is not None


def test_start_up_reads_no_file_and_an_unrelated_import_checks_nothing(
    _home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = _promote(_home, monkeypatch, "staging")
    calls: list[Path] = []
    real = provisioned_prefix.tampered_files
    monkeypatch.setattr(
        provisioned_prefix, "tampered_files", lambda p: (calls.append(p), real(p))[1]
    )
    provisioned_prefix.add_gateway_site_to_path(_home)
    assert calls == []
    assert _spec(dest, "not_in_the_prefix") is None
    assert calls == []
    assert _spec(dest) is not None
    assert _spec(dest / "fakepkg", "fakepkg.sub") is not None
    assert calls == [dest]


@pytest.mark.parametrize(
    "change",
    [
        "edit",
        "add",
        "delete",
        "no-kept-wheel",
        "unpinned-kept-wheel",
        "planted-pair",
        "hardlink",
        "linked-prefix",
    ],
)
def test_a_changed_promoted_prefix_is_refused_and_logged_at_first_import(
    _home: Path, monkeypatch: pytest.MonkeyPatch, _logged: list[dict], change: str
) -> None:
    dest = _promote(_home, monkeypatch, "staging")
    if change == "edit":
        (dest / "fakepkg" / "__init__.py").write_text("VALUE = 8\n", encoding="utf-8")
    elif change == "add":
        (dest / "fakepkg" / "planted.py").write_text("x = 1\n", encoding="utf-8")
    elif change == "delete":
        (dest / "fakepkg" / "__init__.py").unlink()
    elif change == "no-kept-wheel":
        for kept in provisioned_prefix.wheels_dir(dest).iterdir():
            kept.unlink()
    elif change == "unpinned-kept-wheel":
        kept = next(provisioned_prefix.wheels_dir(dest).iterdir())
        kept.write_bytes(kept.read_bytes() + b"x")
    elif change == "planted-pair":
        # Code and a wheel that matches it, both planted, with no pinned hash behind them.
        (dest / "fakepkg" / "__init__.py").write_text("VALUE = 8\n", encoding="utf-8")
        _wheel(provisioned_prefix.wheels_dir(dest) / "fakepkg-1.0-py3-none-any.whl")
        planted = provisioned_prefix.wheels_dir(dest) / "evilpkg-1.0-py3-none-any.whl"
        planted.write_bytes(b"PK")
    elif change == "hardlink":
        os.link(dest / "fakepkg" / "sub.py", _home / "outside.py")
    else:
        # The prefix replaced by a link to a copy elsewhere, with genuine contents.
        import shutil

        from kiro_crew.testing.links import make_dir_link

        copy = _home / "elsewhere"
        shutil.copytree(dest, copy)
        shutil.rmtree(dest)
        make_dir_link(dest, copy)
    provisioned_prefix.add_gateway_site_to_path(_home)
    assert _spec(dest) is None
    assert _spec(dest) is None  # checked once, refused every time
    assert [row["operation"] for row in _logged] == ["gateway_site_tamper"]
    assert _logged[0]["outcome"] == "denied"


@pytest.mark.parametrize("where", ["prefix", "pycache_prefix"])
@pytest.mark.parametrize("module", ["fakepkg", "fakepkg.sub"])
def test_planted_bytecode_is_never_run_from_the_verified_prefix(
    _home: Path, monkeypatch: pytest.MonkeyPatch, where: str, module: str
) -> None:
    """A ``.pyc`` whose recorded source size and time match the verified source, but
    whose code differs, is ignored for a package and for its submodule: each module is
    compiled from the hashed source by the source-only loader."""
    import importlib.machinery
    import importlib.util
    from importlib import _bootstrap_external  # type: ignore[attr-defined]

    monkeypatch.setattr(
        sys, "pycache_prefix", str(_home / "outside-cache") if where == "pycache_prefix" else None
    )
    monkeypatch.setattr(sys, "path_hooks", list(sys.path_hooks))
    monkeypatch.setattr(sys, "path_importer_cache", dict(sys.path_importer_cache))
    dest = _promote(_home, monkeypatch, "staging")
    source = dest / Path(*module.split(".")).with_suffix(".py")
    if module == "fakepkg":
        source = dest / "fakepkg" / "__init__.py"
    st = source.stat()
    code = compile("VALUE = 99\n", str(source), "exec")
    pyc = Path(importlib.util.cache_from_source(str(source)))
    pyc.parent.mkdir(parents=True, exist_ok=True)
    pyc.write_bytes(_bootstrap_external._code_to_timestamp_pyc(code, st.st_mtime, st.st_size))
    sys.path[:] = [p for p in sys.path if p != str(dest)]
    provisioned_prefix.add_gateway_site_to_path(_home)
    search = [str(dest)] if module == "fakepkg" else [str(dest / "fakepkg")]
    spec = importlib.machinery.PathFinder.find_spec(module, search)
    assert spec is not None and spec.loader is not None
    assert isinstance(spec.loader, provisioned_prefix._SourceOnlyLoader)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    assert loaded.VALUE == 7


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
def test_a_fifo_in_the_prefix_is_reported_without_blocking(
    _home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = _promote(_home, monkeypatch, "staging")
    target = dest / "fakepkg" / "__init__.py"
    target.unlink()
    os.mkfifo(target)
    assert provisioned_prefix.hash_tree(dest)["fakepkg/__init__.py"] == provisioned_prefix.SPECIAL
    assert "fakepkg/__init__.py" in provisioned_prefix.tampered_files(dest)


def test_two_promotes_at_once_keep_both_packages(
    _home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from kiro_crew import provisioning_wheels as pw

    dest = provisioned_prefix.gateway_site_dir(_home)
    stagings = []
    for dist in ("pkga", "pkgb"):
        staging = _home / f"staging-{dist}"
        staging.mkdir()
        fn = f"{dist}-1.0-py3-none-any.whl"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(f"{dist}/__init__.py", "VALUE = 1\n")
            zf.writestr(f"{dist}-1.0.dist-info/METADATA", f"Name: {dist}\nVersion: 1.0\n")
        (staging / fn).write_bytes(buf.getvalue())
        monkeypatch.setitem(pw.PINNED_WHEEL_SHA256, fn, hashlib.sha256(buf.getvalue()).hexdigest())
        stagings.append((staging, dist))
    errors: list[BaseException] = []

    def run(staging: Path, dist: str) -> None:
        try:
            pw.promote_staged_wheels(staging, dest, expected_dist=dist)
        except BaseException as exc:  # noqa: BLE001 -- reported below
            errors.append(exc)

    threads = [threading.Thread(target=run, args=item) for item in stagings]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert (dest / "pkga" / "__init__.py").is_file() and (dest / "pkgb" / "__init__.py").is_file()
    assert provisioned_prefix.tampered_files(dest) == []
    # The unpack work directory is never inside the scanned prefix.
    assert not any(entry.name.startswith(".promote-") for entry in dest.iterdir())


def test_a_new_verified_promote_repairs_a_tampered_prefix(
    _home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = _promote(_home, monkeypatch, "staging")
    (dest / "fakepkg" / "__init__.py").write_text("VALUE = 8\n", encoding="utf-8")
    (dest / "planted").mkdir()
    assert provisioned_prefix.tampered_files(dest)
    _promote(_home, monkeypatch, "staging2")
    assert (dest / "fakepkg" / "__init__.py").read_text(encoding="utf-8") == "VALUE = 7\n"
    assert not (dest / "planted").exists()
    assert provisioned_prefix.tampered_files(dest) == []


def test_a_self_consistent_prefix_planted_before_upgrade_is_refused(_home: Path) -> None:
    """Files and a matching wheel planted together, as a child could before the leaf was
    sealed, are refused: the wheel's hash is not in the committed table."""
    dest = provisioned_prefix.gateway_site_dir(_home)
    (dest / "evilpkg").mkdir(parents=True)
    (dest / "evilpkg" / "__init__.py").write_text("VALUE = 8\n", encoding="utf-8")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("evilpkg/__init__.py", "VALUE = 8\n")
    kept = provisioned_prefix.wheels_dir(dest)
    kept.mkdir()
    (kept / "evilpkg-1.0-py3-none-any.whl").write_bytes(buf.getvalue())
    assert provisioned_prefix.tampered_files(dest)
    provisioned_prefix.add_gateway_site_to_path(_home)
    assert _spec(dest, "evilpkg") is None
