"""The gateway's own transfer staging root (``deploy/transfer_staging.py``, seam level 33).

Pinned: the root is the data-home leaf every agent sandbox masks, a name that carries no
app id, kept beside the leaf's other name with the same disposition; a per-call directory is
cut under it, owner-only and pinned, and removed on exit, even when its pin was closed
elsewhere first; a link at the root, or a prefix
that names a path, is refused; the spellings the CLI child is shown are refused when
another masked directory sits above the root; and the MicroVM control calls cut their
directory here with no app installed.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from kiro_crew import sandbox, security
from kiro_crew.deploy import transfer_staging as staging
from kiro_crew.testing.links import make_dir_link

#: The staging leaf's other name, which stays masked beside the gateway's own.
_LEGACY_LEAF = "aws-control-staging"


@pytest.fixture()
def data_home(tmp_path, monkeypatch) -> Path:
    home = tmp_path / "crew"
    home.mkdir()
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: home)
    return home


def test_the_root_is_a_leaf_every_sandbox_masks() -> None:
    assert staging.STAGING_DIR_LEAF in sandbox._CREW_HIDDEN_LEAVES


@pytest.mark.parametrize("leaf", [staging.STAGING_DIR_LEAF, _LEGACY_LEAF])
def test_both_staging_leaves_carry_one_disposition(leaf) -> None:
    """Masked, fenced from the file tools and made before a spawn, like each other."""
    assert leaf in sandbox._CREW_HIDDEN_LEAVES
    assert leaf in security._CREW_SECRET_LEAVES
    assert leaf in sandbox._CREW_PRECREATE_HIDDEN_DIR_LEAVES


def test_the_root_names_no_app() -> None:
    from kiro_crew.apps.builtins import BUILTIN_NAMES

    names = {spelling for n in BUILTIN_NAMES for spelling in (n, n.replace("_", "-"))}
    assert not any(name in staging.STAGING_DIR_LEAF for name in names)


def test_new_staging_never_writes_the_legacy_leaf(data_home) -> None:
    legacy = data_home / _LEGACY_LEAF
    legacy.mkdir()
    (legacy / "left-over").write_bytes(b"x")
    with staging.pinned_staging("call-") as (path, _dir_fd):
        assert path.parent == data_home / staging.STAGING_DIR_LEAF
    assert sorted(p.name for p in legacy.iterdir()) == ["left-over"]


def test_a_directory_is_cut_pinned_and_removed(data_home) -> None:
    with staging.pinned_staging("call-") as (path, dir_fd):
        assert path.parent == data_home / staging.STAGING_DIR_LEAF
        assert path.name.startswith("call-") and path.is_dir()
        assert dir_fd >= 0
        if os.name == "posix":
            assert path.stat().st_mode & 0o777 == 0o700
            assert path.parent.stat().st_mode & 0o777 == 0o700
    assert not path.exists()
    assert (data_home / staging.STAGING_DIR_LEAF).is_dir()


def _fail_child_close(monkeypatch, err: int) -> None:
    """The call directory's pin closes for real, then reports *err*.

    Injected rather than closing the yielded descriptor inside the scope, which would
    free its number for another thread to reuse before the scope's own close.
    """
    real_close = staging.platform_compat.PinnedDirectory.close

    def _close(self):
        real_close(self)
        if Path(self.path).name.startswith("call-"):
            raise OSError(err, "injected")

    monkeypatch.setattr(staging.platform_compat.PinnedDirectory, "close", _close)


def test_a_pin_closed_elsewhere_still_exits_and_removes_the_directory(
    data_home, monkeypatch, caplog
) -> None:
    """A descriptor already closed under the scope is not a failed call (Windows CI)."""
    _fail_child_close(monkeypatch, errno.EBADF)
    with staging.pinned_staging("call-") as (path, _dir_fd):
        pass
    assert not path.exists()
    assert "already closed" in caplog.text


def test_a_close_error_other_than_ebadf_propagates_after_the_removal(
    data_home, monkeypatch
) -> None:
    _fail_child_close(monkeypatch, errno.EIO)
    with pytest.raises(OSError) as raised:
        with staging.pinned_staging("call-") as (path, _dir_fd):
            pass
    assert raised.value.errno == errno.EIO
    assert not path.exists()


@pytest.mark.parametrize("prefix", ["../x", "a/b", f"a{os.sep}b"])
def test_a_prefix_that_names_a_path_is_refused(data_home, prefix) -> None:
    with pytest.raises(ValueError, match="plain name"):
        with staging.pinned_staging(prefix):
            pass


def test_a_link_at_the_root_is_refused(data_home, tmp_path) -> None:
    """A symlink on POSIX and a junction on Windows, which needs no privilege."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    make_dir_link(data_home / staging.STAGING_DIR_LEAF, elsewhere)
    with pytest.raises(OSError):
        with staging.pinned_staging("call-"):
            pass
    assert list(elsewhere.iterdir()) == [], "a directory was cut through the link"


def _swap_after_create(monkeypatch, tmp_path, swaps):
    """Make each created directory whose name *swaps* accepts a link to a decoy at once.

    The swap lands between the create and the open that pins the name, the window a
    screen-then-resolve would leave open.
    """
    decoy = tmp_path / "decoy"
    decoy.mkdir()
    (decoy / "keep").write_text("decoy", encoding="utf-8")
    create = staging._make_dir_in

    def _create_then_swap(parent, name):
        create(parent, name)
        if swaps(name):
            planted = Path(parent.path) / name
            planted.rmdir()
            make_dir_link(planted, decoy)

    monkeypatch.setattr(staging, "_make_dir_in", _create_then_swap)
    return decoy


@pytest.mark.parametrize("component", ["root", "call directory"])
def test_a_component_swapped_for_a_link_after_its_create_is_refused(
    data_home, tmp_path, monkeypatch, component
) -> None:
    """Each component is opened through its parent's pin, so the swap is refused, not used."""
    if component == "root":
        decoy = _swap_after_create(monkeypatch, tmp_path, lambda n: n == staging.STAGING_DIR_LEAF)
    else:
        decoy = _swap_after_create(monkeypatch, tmp_path, lambda n: n.startswith("call-"))
    with pytest.raises(OSError):
        with staging.pinned_staging("call-"):
            pytest.fail("a staging directory was handed out through a link")
    assert [p.name for p in decoy.iterdir()] == ["keep"], "the decoy was written or emptied"
    assert (decoy / "keep").read_text(encoding="utf-8") == "decoy"


def test_the_lift_is_every_spelling_of_the_directory(data_home, monkeypatch) -> None:
    monkeypatch.setattr(sandbox, "crew_home_visible_spellings", lambda p: (p, f"/alias{p}"))
    monkeypatch.setattr(sandbox, "effective_sandbox_mode", lambda mode: "standard")
    asked = []
    monkeypatch.setattr(
        sandbox,
        "carveout_shadowed_by_foreign_mask",
        lambda path, mode="standard": asked.append(path) or False,
    )
    assert staging.cli_window_dirs("/x/stage/call") == ("/x/stage/call", "/alias/x/stage/call")
    if os.name == "posix":
        assert asked == ["/x/stage", "/alias/x/stage"]


@pytest.mark.skipif(os.name != "posix", reason="the masks exist on POSIX only")
def test_a_root_beneath_another_mask_is_refused(monkeypatch) -> None:
    monkeypatch.setattr(sandbox, "crew_home_visible_spellings", lambda p: (p,))
    monkeypatch.setattr(sandbox, "effective_sandbox_mode", lambda mode: "standard")
    monkeypatch.setattr(sandbox, "carveout_shadowed_by_foreign_mask", lambda p, mode="": True)
    with pytest.raises(staging.StagingShadowed):
        staging.cli_window_dirs("/x/stage/call")


def test_an_off_tier_asks_no_mask(monkeypatch) -> None:
    monkeypatch.setattr(sandbox, "crew_home_visible_spellings", lambda p: (p,))
    monkeypatch.setattr(sandbox, "effective_sandbox_mode", lambda mode: "off")

    def _never(*_a, **_k):
        raise AssertionError("asked")

    monkeypatch.setattr(sandbox, "carveout_shadowed_by_foreign_mask", _never)
    assert staging.cli_window_dirs("/x/stage/call") == ("/x/stage/call",)


def test_the_microvm_staging_needs_no_app(data_home, monkeypatch) -> None:
    from kiro_crew.apps import seams
    from kiro_crew.cloud.microvm import api

    monkeypatch.setattr(seams, "_providers", {})
    with api.staging_dir("kirocrew-x-") as path:
        assert path.parent == data_home / staging.STAGING_DIR_LEAF
        (path / "secret").write_text("x", encoding="utf-8")
    assert not path.exists()
