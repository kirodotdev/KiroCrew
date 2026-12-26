"""Node build-toolchain resolution.

Kiro Crew's supported installer (``install.sh --mise`` / ``ensure-node.sh``)
installs node under ``$HOME``. Callers that build the SPA pin ``PATH`` to system
bin dirs for credential safety, so before this resolution existed they could not
see the very node Kiro Crew installed for them: ``kirocrew pod provision`` died
with an unhandled ``FileNotFoundError: 'npm'`` and Dev Fleet's Pull+Build
reported "no trusted executable for 'npm'".
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

from conftest import host_abs
from kiro_crew import env as env_mod
from kiro_crew import platform_compat


def _fake_node_bin(d: Path) -> Path:
    """Create *d* containing an executable ``node`` (and ``npm``).

    Platform-faithful naming matters: on Windows a bare extensionless ``node``
    is not an executable file, and real Windows toolchains ship ``node.exe`` /
    ``npm.cmd`` — which is exactly what ``_has_node`` and ``shutil.which``
    (via PATHEXT) look for. A POSIX-only fixture made every layout test here
    report an empty result on Windows CI.
    """
    d.mkdir(parents=True, exist_ok=True)
    names = ("node.exe", "npm.cmd") if platform_compat.IS_WINDOWS else ("node", "npm")
    for name in names:
        f = d / name
        f.write_text("@echo off\n" if name.endswith(".cmd") else "#!/bin/sh\nexit 0\n")
        f.chmod(0o755)
    return d


@pytest.fixture(autouse=True)
def _clear_caches():
    """``node_bin_dirs`` / ``_node_all_bin_dirs`` are lru_cached for the process
    lifetime — reset per test."""
    env_mod.node_bin_dirs.cache_clear()
    env_mod._node_all_bin_dirs.cache_clear()
    yield
    env_mod.node_bin_dirs.cache_clear()
    env_mod._node_all_bin_dirs.cache_clear()


@pytest.fixture
def isolated_home(tmp_path, monkeypatch):
    """A HOME with no version manager and no ensure-node.sh marker.

    Sets USERPROFILE as well as HOME, and clears HOMEDRIVE/HOMEPATH: the
    resolver calls ``os.path.expanduser("~")``, and on Windows that reads
    USERPROFILE (then HOMEDRIVE+HOMEPATH) and **never HOME**. Patching only HOME
    left the resolver scanning the runner's real profile — which has no version
    managers — so every layout assertion below saw an empty result on Windows CI
    while passing on POSIX. ``ProgramFiles`` is cleared too, because a Windows
    runner can hold a real nodejs.org install in ``C:\\Program Files\\nodejs``.
    ``LOCALAPPDATA`` and ``APPDATA`` point inside the home: on Windows the first
    holds mise's data dir, the second fnm's and nvm-windows' versions.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "AppData" / "Local"))
    monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))
    monkeypatch.delenv("HOMEDRIVE", raising=False)
    monkeypatch.delenv("HOMEPATH", raising=False)
    monkeypatch.delenv("ProgramFiles", raising=False)
    monkeypatch.delenv("KIROCREW_NODE_BIN_DIR", raising=False)
    monkeypatch.delenv("MISE_DATA_DIR", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    # No marker file: point data_home at an empty dir.
    monkeypatch.setattr(
        env_mod, "_marker_node_bin_dir", lambda: None, raising=True
    )
    # The standalone-tree tier reads data_home(); keep it inside the fake HOME so
    # a real ensure-node.sh install on the developer's box cannot leak in.
    monkeypatch.setattr(
        env_mod, "data_home", lambda: home / ".kiro" / "crew", raising=True
    )
    return home


def test_isolated_home_actually_redirects_expanduser(isolated_home):
    """Non-vacuity guard for the fixture itself: if expanduser stops following
    it, every layout test silently degrades to scanning the real home."""
    assert os.path.expanduser("~") == str(isolated_home)


# --- the marker file ensure-node.sh writes ---
def test_marker_dir_is_preferred_over_a_filesystem_scan(isolated_home, tmp_path, monkeypatch):
    """ensure-node.sh records the version it decided on; that answer wins."""
    mise_node = isolated_home / ".local/share/mise/installs/node"
    _fake_node_bin(mise_node / "24.0.0" / "bin")
    marker_dir = _fake_node_bin(tmp_path / "chosen" / "bin")
    monkeypatch.setattr(
        env_mod, "_marker_node_bin_dir", lambda: str(marker_dir), raising=True
    )

    dirs = env_mod.node_bin_dirs()
    assert dirs[0] == str(marker_dir)
    # The scan still contributes, so a stale marker is not the only chance.
    assert str(mise_node / "24.0.0" / "bin") in dirs


def test_marker_carrying_a_path_separator_is_rejected(tmp_path, monkeypatch):
    """A multi-entry value would smuggle extra dirs into every PATH built from it."""
    home = tmp_path / "dh"
    home.mkdir()
    (home / "node-bin-dir").write_text(f"/opt/a/bin{os.pathsep}/tmp/evil/bin\n")
    monkeypatch.setattr(env_mod, "data_home", lambda: home, raising=True)
    assert env_mod._marker_node_bin_dir() is None


def test_relative_marker_is_rejected(tmp_path, monkeypatch):
    home = tmp_path / "dh"
    home.mkdir()
    (home / "node-bin-dir").write_text("relative/bin\n")
    monkeypatch.setattr(env_mod, "data_home", lambda: home, raising=True)
    assert env_mod._marker_node_bin_dir() is None


def test_absolute_marker_first_line_is_taken(tmp_path, monkeypatch):
    home = tmp_path / "dh"
    home.mkdir()
    # Spelled for the host (conftest.host_abs): the marker is validated with
    # ``os.path.isabs``, which from Python 3.13 rejects a bare ``/opt/node/bin``
    # on Windows (no drive).
    node_bin = host_abs("opt", "node", "bin")
    (home / "node-bin-dir").write_text(f"{node_bin}\ntrailing junk\n")
    monkeypatch.setattr(env_mod, "data_home", lambda: home, raising=True)
    assert env_mod._marker_node_bin_dir() == node_bin


def test_missing_marker_is_not_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(env_mod, "data_home", lambda: tmp_path / "nope", raising=True)
    assert env_mod._marker_node_bin_dir() is None


# --- operator override ---
def test_env_override_wins(isolated_home, tmp_path, monkeypatch):
    override = _fake_node_bin(tmp_path / "operator" / "bin")
    monkeypatch.setenv("KIROCREW_NODE_BIN_DIR", str(override))
    assert env_mod.node_bin_dirs()[0] == str(override)


def test_relative_env_override_is_ignored(isolated_home, monkeypatch):
    monkeypatch.setenv("KIROCREW_NODE_BIN_DIR", "some/relative/bin")
    assert "some/relative/bin" not in env_mod.node_bin_dirs()


def test_env_override_carrying_a_path_separator_is_rejected(isolated_home, monkeypatch):
    """The override and the marker must validate IDENTICALLY.

    `os.path.isabs("/a:/b")` is True on POSIX, so an absolute-only check would
    let the override contribute two PATH entries where the marker refuses one.
    """
    monkeypatch.setenv("KIROCREW_NODE_BIN_DIR", f"/opt/a/bin{os.pathsep}/tmp/evil/bin")
    assert env_mod.node_bin_dirs() == ()


@pytest.mark.parametrize("bad", [
    "",
    "   ",
    "relative/bin",
    "/opt/a/bin:/tmp/evil/bin" if os.pathsep == ":" else "/opt/a/bin;/tmp/evil",
    "/opt/\0/bin",
])
def test_validated_bin_dir_rejects(bad):
    assert env_mod._validated_bin_dir(bad) is None


def test_validated_bin_dir_accepts_and_strips():
    node_bin = host_abs("opt", "node", "bin")
    assert env_mod._validated_bin_dir(f"  {node_bin}  ") == node_bin


def test_data_home_is_imported_at_module_scope():
    """The marker read uses a top-level import (AUTOSDE `top-level-imports`).

    Proven by attribute presence rather than by reading the source: a reverted
    lazy import would leave `env.data_home` undefined.
    """
    assert callable(env_mod.data_home)


# --- version selection ---
def test_only_the_best_version_per_root_is_returned(isolated_home):
    """~18 mise install+alias dirs on a real box would bury the right toolchain."""
    root = isolated_home / ".local/share/mise/installs/node"
    for name in ("16.20.2", "18", "22.22.2", "24.16.0", "lts", "lts-krypton", "latest"):
        _fake_node_bin(root / name / "bin")

    dirs = env_mod.node_bin_dirs()
    mise_entries = [d for d in dirs if str(root) in d]
    assert mise_entries == [str(root / "24.16.0" / "bin")]


def test_numeric_versions_outrank_alias_names(isolated_home):
    """Reverse-lexicographic order would pick 'lts-krypton' over '24.16.0'."""
    root = isolated_home / ".local/share/mise/installs/node"
    _fake_node_bin(root / "lts-krypton" / "bin")
    _fake_node_bin(root / "24.16.0" / "bin")
    assert env_mod.node_bin_dirs()[0] == str(root / "24.16.0" / "bin")


def test_build_and_discovery_tiers_keep_their_own_policies(isolated_home):
    """The two callers of the manager-root scan need DIFFERENT answers.

    ``node_bin_dirs`` (build PATH) must return only the best real toolchain per
    root; ``node_all_bin_dirs`` (MCP binary discovery) must return every
    version's bin dir — including ones without ``node`` — because a global npm
    binary can live under any installed version. Collapsing these into one
    policy is exactly the regression this rule warns against.
    """
    root = isolated_home / ".local/share/mise/installs/node"
    best = _fake_node_bin(root / "24.16.0" / "bin")
    older = _fake_node_bin(root / "18.0.0" / "bin")
    bare = root / "16.0.0" / "bin"  # no node inside — still a search location
    bare.mkdir(parents=True)

    build = env_mod.node_bin_dirs()
    assert str(best) in build
    assert str(older) not in build
    assert str(bare) not in build

    discovery = env_mod.node_all_bin_dirs()
    assert str(best) in discovery
    assert str(older) in discovery
    assert str(bare) in discovery
    # Best version still leads the discovery ordering.
    assert discovery.index(str(best)) < discovery.index(str(older))


def test_version_key_orders_numerically_not_lexicographically():
    assert env_mod._node_version_key("22.0.0") > env_mod._node_version_key("9.9.9")
    assert env_mod._node_version_key("20.1.0") > env_mod._node_version_key("lts")
    assert env_mod._node_version_key("v18.1.0") > env_mod._node_version_key("v9.1.0")


# --- validation: a dir is a node bin dir only if it provides node ---
def test_dir_without_node_is_dropped(isolated_home):
    root = isolated_home / ".local/share/mise/installs/node"
    (root / "22.0.0" / "bin").mkdir(parents=True)  # empty: no node
    assert env_mod.node_bin_dirs() == ()


@pytest.mark.skipif(
    platform_compat.IS_WINDOWS,
    reason="asserts POSIX execute-bit semantics; Windows has no x bit, so an "
           "existing .exe is executable regardless of mode",
)
def test_non_executable_node_is_dropped(isolated_home):
    d = isolated_home / ".local/share/mise/installs/node/22.0.0/bin"
    d.mkdir(parents=True)
    (d / "node").write_text("not executable")
    (d / "node").chmod(0o644)
    assert env_mod.node_bin_dirs() == ()


def test_no_toolchain_anywhere_returns_empty(isolated_home):
    assert env_mod.node_bin_dirs() == ()


# --- other managers ---
@pytest.mark.parametrize("layout", [
    ".asdf/installs/nodejs/{v}/bin",
    ".nvm/versions/node/{v}/bin",
    ".local/share/fnm/node-versions/{v}/installation/bin",
    ".fnm/node-versions/{v}/installation/bin",
    # macOS default: fnm uses ~/Library/Application Support/fnm, not XDG.
    "Library/Application Support/fnm/node-versions/{v}/installation/bin",
])
def test_each_version_manager_layout_is_found(isolated_home, layout):
    d = _fake_node_bin(isolated_home / layout.format(v="v20.1.0"))
    assert str(d) in env_mod.node_bin_dirs()


@pytest.mark.parametrize("layout", [
    ".local/share/mise/shims",
    ".volta/bin",
    "n/bin",
    ".n/bin",
])
def test_shim_dirs_are_found(isolated_home, layout):
    d = _fake_node_bin(isolated_home / layout)
    assert str(d) in env_mod.node_bin_dirs()


def test_returned_paths_are_os_normalized(isolated_home):
    """Every entry must use the platform's own separator.

    The static-dir templates are written with forward slashes, so without
    normalization Windows emitted "C:\\home/.volta/bin" while the glob branch
    emitted "C:\\home\\.volta\\bin" — two spellings of one directory from one
    function. They land on PATH and are compared, so this is not cosmetic.
    """
    _fake_node_bin(isolated_home / ".volta" / "bin")
    _fake_node_bin(isolated_home / ".local/share/mise/installs/node/22.0.0/bin")
    dirs = env_mod.node_bin_dirs()
    assert dirs
    for d in dirs:
        assert d == os.path.normpath(d), f"not normalized: {d!r}"
    if os.sep == "\\":
        assert not any("/" in d for d in dirs)


def test_duplicate_spellings_collapse(isolated_home, monkeypatch):
    """Normalizing before the dedup check is what makes `seen` effective."""
    d = _fake_node_bin(isolated_home / ".volta" / "bin")
    monkeypatch.setenv("KIROCREW_NODE_BIN_DIR", str(d) + os.sep + ".")
    dirs = env_mod.node_bin_dirs()
    assert dirs.count(os.path.normpath(str(d))) == 1


def test_mise_data_dir_env_is_honoured(isolated_home, tmp_path, monkeypatch):
    monkeypatch.setenv("MISE_DATA_DIR", str(tmp_path / "custom-mise"))
    d = _fake_node_bin(tmp_path / "custom-mise" / "installs/node/22.0.0/bin")
    assert str(d) in env_mod.node_bin_dirs()


def test_xdg_data_home_is_honoured(isolated_home, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    d = _fake_node_bin(tmp_path / "xdg" / "mise" / "installs/node/22.0.0/bin")
    assert str(d) in env_mod.node_bin_dirs()


@pytest.mark.parametrize("kind", ["relative", "splitting"])
def test_an_unusable_xdg_data_home_leaves_mise_at_its_default(
    isolated_home, tmp_path, monkeypatch, kind
):
    """A relative value must not put a cwd-relative mise dir on the Node PATH
    (``find_node_tool`` returned a path that moved with the cwd); a PATH-splitting
    one must not either. Both read as unset, as in :func:`_xdg_data_dir`."""
    monkeypatch.chdir(tmp_path)
    default = env_mod.mise_data_dirs(str(isolated_home))
    value = "relative/share" if kind == "relative" else f"{tmp_path / 'a'}{os.pathsep}b"
    monkeypatch.setenv("XDG_DATA_HOME", value)
    if kind == "relative":
        _fake_node_bin(Path(value) / "mise" / "installs" / "node" / "9.9.9" / "bin")

    assert env_mod.mise_data_dirs(str(isolated_home)) == default
    assert all(os.path.isabs(d) for d in env_mod.node_bin_dirs())
    found = env_mod.find_node_tool("node", base_path="")
    assert found is None or os.path.isabs(found)


# --- PATH composition ---
def test_node_augmented_path_prepends(isolated_home):
    """Prepended, not appended: a distro's node 18 must not shadow a managed 22."""
    d = _fake_node_bin(isolated_home / ".volta" / "bin")
    out = env_mod.node_augmented_path("/usr/bin:/bin")
    assert out.split(os.pathsep)[0] == str(d)
    assert out.endswith("/usr/bin:/bin")


def test_node_augmented_path_with_empty_base_has_no_empty_entry(isolated_home):
    _fake_node_bin(isolated_home / ".volta" / "bin")
    assert "" not in env_mod.node_augmented_path("").split(os.pathsep)


def test_find_node_tool_returns_absolute_path(isolated_home):
    d = _fake_node_bin(isolated_home / ".volta" / "bin")
    found = env_mod.find_node_tool("npm", "")
    assert found is not None
    assert os.path.isabs(found)
    assert Path(found).parent == d


def test_find_node_tool_returns_none_when_absent(isolated_home):
    assert env_mod.find_node_tool("npm", "") is None


# --- standalone Node trees (no version manager, no marker) ---
def test_hand_unpacked_tarball_under_local_node_is_found(isolated_home):
    """A nodejs.org tarball unpacked by hand is a real toolchain, not "no Node".

    Nothing about this host is a version manager and nothing wrote the marker, so
    before the tree tier existed the resolver returned empty and every caller
    that pins PATH reported Node as missing on a machine that plainly had it.
    """
    d = _fake_node_bin(isolated_home / ".local" / "node" / "bin")
    assert str(d) in env_mod.node_bin_dirs()


def test_ensure_node_glibc217_tree_is_found_without_the_marker(isolated_home):
    """The tree Kiro Crew's own installer unpacks must not depend on the marker.

    ``ensure-node.sh`` writes ``<data-home>/node-bin-dir`` after installing, but a
    tree installed under a different KIROCREW_HOME (or a marker since deleted)
    left the product unable to see the Node it installed itself.
    """
    d = _fake_node_bin(env_mod.data_home() / "node-glibc217" / "bin")
    assert str(d) in env_mod.node_bin_dirs()


def test_a_manager_install_outranks_a_standalone_tree(isolated_home):
    """Build callers get the manager's version -- the one engines were resolved
    against -- and the standalone tree only as a fallback behind it."""
    tree = _fake_node_bin(isolated_home / ".local" / "node" / "bin")
    managed = _fake_node_bin(
        isolated_home / ".local/share/mise/installs/node/24.0.0/bin"
    )

    dirs = env_mod.node_bin_dirs()
    assert dirs.index(str(managed)) < dirs.index(str(tree))


def test_a_general_purpose_bin_dir_is_not_a_node_tree(isolated_home):
    """``~/.local/bin`` holds node BESIDE unrelated user binaries, and every entry
    here is prepended to a deliberately pinned build PATH -- adding it would let
    a user copy of any tool shadow the system one that pinning guarantees."""
    _fake_node_bin(isolated_home / ".local" / "bin")
    assert env_mod.node_bin_dirs() == ()


def test_npm_and_npx_resolve_through_a_standalone_tree(isolated_home):
    """The failure that surfaced this was an unresolvable ``npm``/``npx``, not
    ``node`` -- resolution has to cover the tools the installers actually spawn."""
    d = isolated_home / ".local" / "node" / "bin"
    _fake_node_bin(d)
    npx = d / ("npx.cmd" if platform_compat.IS_WINDOWS else "npx")
    npx.write_text("@echo off\n" if platform_compat.IS_WINDOWS else "#!/bin/sh\nexit 0\n")
    npx.chmod(0o755)

    # An empty base path stands in for a service PATH that omits the tree.
    for tool in ("node", "npm", "npx"):
        found = env_mod.find_node_tool(tool, "")
        assert found is not None, tool
        assert Path(found).parent == d


# --- nvm under the XDG layout ---
#
# nvm's installer puts its root at ``$XDG_CONFIG_HOME/nvm`` when that variable is
# set, so a host can hold every Node and every ``npm i -g`` adapter under
# ``~/.config/nvm`` with no ``~/.nvm`` at all. A gateway launched from the desktop
# app inherits neither ``XDG_CONFIG_HOME`` nor ``NVM_DIR``, so it has to find that
# root from the candidate list alone. Both consumers read the same list:
# ``node_bin_dirs`` (``find_node_tool``, the browser panel's Node check) and
# ``node_all_bin_dirs`` (folded into ``augmented_path``, the ACP adapter lookup).


def _xdg_nvm_bin(config_root: Path, version: str) -> Path:
    return _fake_node_bin(config_root / "nvm" / "versions" / "node" / version / "bin")


@pytest.fixture
def nvm_home(isolated_home, tmp_path, monkeypatch):
    """``isolated_home`` with no Homebrew node kegs, which a macOS runner can carry
    and which ``node_all_bin_dirs`` would append to the exact tuples below."""
    monkeypatch.setattr(env_mod, "_HOMEBREW_NODE_KEG_ROOT", str(tmp_path / "no-homebrew"))
    return isolated_home


def test_a_node_the_gateway_start_installs_is_found_by_both_consumers(nvm_home, monkeypatch):
    """A lookup made before the install ends is cached for the process, so the install
    drops both answers: the specs and the app backends would never see the new Node."""
    from kiro_crew import cli, cli_server

    assert env_mod.find_node_tool("node", "") is None
    assert env_mod.node_all_bin_dirs() == ()
    installed = nvm_home / ".nvm" / "versions" / "node" / "v24.19.0" / "bin"
    monkeypatch.setattr(cli, "_node_ok", lambda **_: False)
    monkeypatch.setattr(cli, "_ensure_node", lambda **_: bool(_fake_node_bin(installed)))

    asyncio.run(cli_server._ensure_supported_node())

    found = env_mod.find_node_tool("node", "")
    assert found is not None
    assert Path(found).parent == installed
    assert str(installed) in env_mod.node_all_bin_dirs()


def test_xdg_default_nvm_root_is_found_by_both_consumers(nvm_home, monkeypatch):
    """No ``XDG_CONFIG_HOME`` (the desktop-app gateway's env): ``~/.config/nvm``."""
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    d = _xdg_nvm_bin(nvm_home / ".config", "v26.3.1")

    assert str(d) in env_mod.node_bin_dirs()
    found = env_mod.find_node_tool("node", "")
    assert found is not None
    assert Path(found).parent == d
    assert str(d) in env_mod.node_all_bin_dirs()
    assert str(d) in env_mod.augmented_path("").split(os.pathsep)


def test_xdg_config_home_overrides_the_default_nvm_root(nvm_home, tmp_path, monkeypatch):
    """A set ``XDG_CONFIG_HOME`` is where nvm lives; ``~/.config/nvm`` is not."""
    xdg = tmp_path / "xdg-config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    chosen = _xdg_nvm_bin(xdg, "v22.9.0")
    ignored = _xdg_nvm_bin(nvm_home / ".config", "v24.0.0")

    assert str(chosen) in env_mod.node_bin_dirs()
    assert str(ignored) not in env_mod.node_bin_dirs()
    all_dirs = env_mod.node_all_bin_dirs()
    assert str(chosen) in all_dirs
    assert str(ignored) not in all_dirs


def test_a_relative_xdg_config_home_is_ignored(nvm_home, tmp_path, monkeypatch):
    """The XDG spec says a relative value is invalid and must be ignored. Taking
    it would glob against the gateway's cwd and put a cwd-relative entry on a
    spawned subprocess's PATH."""
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative-config")
    monkeypatch.chdir(tmp_path)
    _xdg_nvm_bin(tmp_path / "relative-config", "v22.0.0")
    default = _xdg_nvm_bin(nvm_home / ".config", "v20.0.0")

    assert env_mod.node_bin_dirs() == (str(default),)
    assert env_mod.node_all_bin_dirs() == (str(default),)


def test_xdg_nvm_versions_are_ordered_newest_first(nvm_home, monkeypatch):
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    old = _xdg_nvm_bin(nvm_home / ".config", "v18.20.0")
    new = _xdg_nvm_bin(nvm_home / ".config", "v26.3.1")

    assert env_mod.node_bin_dirs() == (str(new),)
    assert env_mod.node_all_bin_dirs() == (str(new), str(old))


def test_legacy_nvm_root_keeps_its_precedence_over_the_xdg_root(nvm_home, monkeypatch):
    """``~/.nvm`` is found exactly as before and still comes first when both
    roots exist, even when the XDG root holds the newer Node."""
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    legacy = _fake_node_bin(nvm_home / ".nvm" / "versions" / "node" / "v20.1.0" / "bin")
    xdg = _xdg_nvm_bin(nvm_home / ".config", "v26.3.1")

    assert env_mod.node_bin_dirs() == (str(legacy), str(xdg))
    assert env_mod.node_all_bin_dirs() == (str(legacy), str(xdg))


def test_the_all_versions_cache_is_keyed_on_the_xdg_root(nvm_home, tmp_path, monkeypatch):
    """A changed ``XDG_CONFIG_HOME`` is a different scan, the same way a changed
    HOME is, so a caller never reads the previous root's dirs from the cache."""
    first = tmp_path / "xdg-a"
    second = tmp_path / "xdg-b"
    d = _xdg_nvm_bin(first, "v22.0.0")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(first))
    assert env_mod.node_all_bin_dirs() == (str(d),)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(second))
    assert env_mod.node_all_bin_dirs() == ()


# --- fnm under a relocated XDG data dir ---
def _fnm_bin(data_root: Path, version: str) -> Path:
    return _fake_node_bin(data_root / "fnm" / "node-versions" / version / "installation" / "bin")


def test_fnm_follows_xdg_data_home_in_every_consumer(nvm_home, tmp_path, monkeypatch):
    """The relocated root is found, and leads the default root an fnm set up
    without the variable keeps, even when that one holds the newer Node."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    moved = _fnm_bin(tmp_path / "xdg-data", "v22.9.0")
    default = _fnm_bin(nvm_home / ".local" / "share", "v24.0.0")

    assert env_mod.node_bin_dirs() == (str(moved), str(default))
    assert env_mod.node_all_bin_dirs() == (str(moved), str(default))
    assert str(moved) in env_mod.augmented_path("").split(os.pathsep)


@pytest.mark.parametrize("splitting", [False, True])
def test_an_unusable_xdg_data_home_leaves_fnm_at_its_default(
    nvm_home, tmp_path, monkeypatch, splitting
):
    """Neither a cwd-relative nor a PATH-splitting value may add a PATH entry."""
    monkeypatch.chdir(tmp_path)
    value = f"{tmp_path}{os.pathsep}x" if splitting else "relative-data"
    monkeypatch.setenv("XDG_DATA_HOME", value)
    if not splitting:
        _fnm_bin(tmp_path / value, "v22.0.0")
    default = _fnm_bin(nvm_home / ".local" / "share", "v20.0.0")

    assert env_mod._xdg_data_dir(str(nvm_home)) == str(nvm_home / ".local" / "share")
    assert env_mod.node_bin_dirs() == (str(default),)
    assert env_mod.node_all_bin_dirs() == (str(default),)


def test_the_all_versions_cache_is_keyed_on_the_xdg_data_root(nvm_home, tmp_path, monkeypatch):
    # MISE_DATA_DIR is fixed, so only the data dir's own key can tell the scans apart.
    monkeypatch.setenv("MISE_DATA_DIR", str(tmp_path / "mise"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-a"))
    d = _fnm_bin(tmp_path / "xdg-a", "v22.0.0")
    assert env_mod.node_all_bin_dirs() == (str(d),)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-b"))
    assert env_mod.node_all_bin_dirs() == ()


# --- Windows default manager roots ---
@pytest.fixture
def windows_roots(nvm_home, tmp_path, monkeypatch):
    """A Windows-shaped host: ``IS_WINDOWS`` on, ``APPDATA`` / ``LOCALAPPDATA`` /
    ``ProgramFiles`` pointed at empty dirs under ``tmp_path``.

    ``_fake_windows_node_bin`` writes ``node`` on a POSIX host and ``node.exe``
    on Windows, and ``_has_node`` accepts both under ``IS_WINDOWS``, so the same
    layout runs on Linux CI and on a real Windows runner.
    """
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    roots = {
        "APPDATA": tmp_path / "AppData" / "Roaming",
        "LOCALAPPDATA": tmp_path / "AppData" / "Local",
        "ProgramFiles": tmp_path / "Program Files",
    }
    for var, path in roots.items():
        path.mkdir(parents=True)
        monkeypatch.setenv(var, str(path))
    return roots


def _fake_windows_node_bin(d: Path) -> Path:
    """A Windows ``node.exe`` stub that the REAL host's ``shutil.which`` also finds.

    Under the patched ``IS_WINDOWS`` the executable check wants ``node.exe``,
    while ``shutil.which("node")`` follows the real host and wants ``node`` on
    POSIX, so a POSIX host gets both names.
    """
    d.mkdir(parents=True, exist_ok=True)
    names = ("node.exe",) if sys.platform == "win32" else ("node.exe", "node")
    for name in names:
        f = d / name
        f.write_text("#!/bin/sh\nexit 0\n")
        f.chmod(0o755)
    return d


def test_windows_fnm_default_root_is_found(windows_roots):
    """fnm on Windows keeps ``node.exe`` in ``%APPDATA%\\fnm\\node-versions\\<v>\\installation``."""
    d = _fake_windows_node_bin(
        windows_roots["APPDATA"] / "fnm" / "node-versions" / "v22.1.0" / "installation"
    )
    assert str(d) in env_mod.node_bin_dirs()
    found = env_mod.find_node_tool("node", "")
    assert found is not None
    assert Path(found).parent == d
    assert str(d) in env_mod.node_all_bin_dirs()


def test_windows_nvm_default_root_is_found(windows_roots):
    """nvm-windows keeps ``node.exe`` in ``%APPDATA%\\nvm\\<v>``; newest version wins."""
    old = _fake_windows_node_bin(windows_roots["APPDATA"] / "nvm" / "v20.0.0")
    new = _fake_windows_node_bin(windows_roots["APPDATA"] / "nvm" / "v22.11.0")
    assert str(new) in env_mod.node_bin_dirs()
    assert str(old) not in env_mod.node_bin_dirs()
    all_dirs = env_mod.node_all_bin_dirs()
    assert all_dirs.index(str(new)) < all_dirs.index(str(old))


@pytest.mark.parametrize(
    ("var", "parts"),
    [("LOCALAPPDATA", ("Volta", "bin")), ("ProgramFiles", ("Volta",))],
)
def test_windows_volta_dirs_are_found(windows_roots, var, parts):
    d = _fake_windows_node_bin(windows_roots[var].joinpath(*parts))
    assert str(d) in env_mod.node_bin_dirs()
    assert str(d) in env_mod.augmented_path("").split(os.pathsep)


def test_windows_nodejs_installer_dir_is_found(windows_roots, monkeypatch):
    """The nodejs.org installer keeps ``node.exe`` in ``%ProgramFiles%\\nodejs``.

    An app backend whose gateway PATH predates the install falls back to
    ``augmented_path("")``, so the dir must be on it, behind fnm's version so a
    stale machine-wide Node never shadows it. With ``ProgramFiles`` unset the
    entry is skipped, not formatted into a rootless path.
    """
    d = _fake_windows_node_bin(windows_roots["ProgramFiles"] / "nodejs")
    fnm = _fake_windows_node_bin(
        windows_roots["APPDATA"] / "fnm" / "node-versions" / "v22.1.0" / "installation"
    )
    assert str(d) in env_mod.node_bin_dirs()
    entries = env_mod.augmented_path("").split(os.pathsep)
    assert str(d) in entries
    assert entries.index(str(fnm)) < entries.index(str(d))

    monkeypatch.delenv("ProgramFiles")
    entries = env_mod.augmented_path("").split(os.pathsep)
    assert not any(os.path.basename(e) == "nodejs" for e in entries)


def test_windows_roots_fall_back_to_the_profile_folder(windows_roots, nvm_home, monkeypatch):
    """With ``APPDATA`` unset, ``<profile>\\AppData\\Roaming`` is the fnm root."""
    monkeypatch.delenv("APPDATA")
    d = _fake_windows_node_bin(
        nvm_home / "AppData" / "Roaming" / "fnm" / "node-versions" / "v22.1.0" / "installation"
    )
    assert str(d) in env_mod.node_bin_dirs()


def test_windows_roots_are_not_scanned_off_windows(windows_roots, monkeypatch):
    """POSIX and macOS results are unchanged: the Windows roots are never read there."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    _fake_windows_node_bin(windows_roots["APPDATA"] / "fnm" / "node-versions" / "v22.1.0" / "installation")
    _fake_windows_node_bin(windows_roots["LOCALAPPDATA"] / "Volta" / "bin")
    _windows_mise_version(windows_roots["LOCALAPPDATA"] / "mise", "22.1.0")
    _fake_windows_node_bin(windows_roots["LOCALAPPDATA"] / "mise" / "shims")
    home = os.path.expanduser("~")
    assert env_mod.mise_data_dir(home) == os.path.join(home, ".local", "share", "mise")
    assert env_mod.node_bin_dirs() == ()
    assert env_mod.node_all_bin_dirs() == ()
    assert env_mod.find_node_tool("node", "") is None


def test_windows_root_carrying_a_path_separator_is_dropped(windows_roots, monkeypatch):
    """A ``LOCALAPPDATA`` holding ``os.pathsep`` would put two PATH entries in one."""
    _fake_windows_node_bin(windows_roots["LOCALAPPDATA"] / "Volta" / "bin")
    monkeypatch.setenv("LOCALAPPDATA", f"{windows_roots['LOCALAPPDATA']}{os.pathsep}/evil")
    entries = env_mod.augmented_path("").split(os.pathsep)
    assert "/evil" not in entries and not any(e.endswith("evil/Volta/bin") for e in entries)
    assert env_mod.node_bin_dirs() == ()


def _windows_mise_version(data: Path, version: str) -> Path:
    """mise on Windows: ``node.exe`` in ``<data>\\installs\\node\\<v>`` itself, no ``bin``."""
    return _fake_windows_node_bin(data / "installs" / "node" / version)


def test_windows_mise_default_root_is_found(windows_roots, nvm_home):
    """mise's Windows data dir is ``%LOCALAPPDATA%\\mise``: its version folder and
    its shims are found, by every consumer."""
    data = windows_roots["LOCALAPPDATA"] / "mise"
    version = _windows_mise_version(data, "20.0.0")
    shims = _fake_windows_node_bin(data / "shims")
    assert env_mod.mise_data_dir(str(nvm_home)) == str(data)
    dirs = env_mod.node_bin_dirs()
    assert dirs.index(str(version)) < dirs.index(str(shims))
    found = env_mod.find_node_tool("node", "")
    assert found is not None
    assert Path(found).parent == version
    assert str(version) in env_mod.node_all_bin_dirs()
    entries = env_mod.augmented_path("").split(os.pathsep)
    assert entries.index(str(shims)) < entries.index(str(version))


@pytest.mark.parametrize("var", ["MISE_DATA_DIR", "XDG_DATA_HOME"])
def test_windows_mise_data_dir_variables_still_win(
    windows_roots, nvm_home, tmp_path, monkeypatch, var
):
    """``MISE_DATA_DIR``, then ``XDG_DATA_HOME``, outrank both Windows defaults,
    ``%LOCALAPPDATA%\\mise`` and the older ``~\\.local\\share\\mise``."""
    monkeypatch.setenv(var, str(tmp_path / "moved"))
    data = tmp_path / "moved" if var == "MISE_DATA_DIR" else tmp_path / "moved" / "mise"
    moved = _windows_mise_version(data, "22.1.0")
    default = _windows_mise_version(windows_roots["LOCALAPPDATA"] / "mise", "20.0.0")
    older = _windows_mise_version(nvm_home / ".local" / "share" / "mise", "21.0.0")
    dirs = env_mod.node_bin_dirs()
    assert str(moved) in dirs
    assert str(default) not in dirs
    assert str(older) not in dirs


def test_windows_mise_alias_and_empty_version_folders(windows_roots):
    """An alias folder ranks below the real version, and a folder with no
    ``node.exe`` is skipped by the build tier but kept for discovery."""
    data = windows_roots["LOCALAPPDATA"] / "mise"
    real = _windows_mise_version(data, "22.1.0")
    alias = _windows_mise_version(data, "lts")
    empty = data / "installs" / "node" / "24.0.0"
    empty.mkdir()
    assert [d for d in env_mod.node_bin_dirs() if str(data) in d] == [str(real)]
    discovery = env_mod.node_all_bin_dirs()
    assert discovery.index(str(empty)) < discovery.index(str(real)) < discovery.index(str(alias))


def test_windows_mise_falls_back_to_the_profile_folder(windows_roots, nvm_home, monkeypatch):
    """With ``LOCALAPPDATA`` unset, mise's data dir is ``<profile>\\AppData\\Local\\mise``."""
    monkeypatch.delenv("LOCALAPPDATA")
    d = _windows_mise_version(nvm_home / "AppData" / "Local" / "mise", "22.1.0")
    assert str(d) in env_mod.node_bin_dirs()


def test_windows_mise_ranks_as_on_posix_beside_the_other_managers(windows_roots):
    """mise's version folder leads fnm's and nvm's, and its shims lead Volta's
    dirs, as mise leads them on POSIX; their own order is unchanged."""
    local, roaming = windows_roots["LOCALAPPDATA"], windows_roots["APPDATA"]
    mise = _windows_mise_version(local / "mise", "22.1.0")
    shims = _fake_windows_node_bin(local / "mise" / "shims")
    fnm = _fake_windows_node_bin(roaming / "fnm" / "node-versions" / "v22.1.0" / "installation")
    nvm = _fake_windows_node_bin(roaming / "nvm" / "v22.1.0")
    volta = _fake_windows_node_bin(local / "Volta" / "bin")
    order = [str(d) for d in (mise, fnm, nvm, shims, volta)]
    assert [d for d in env_mod.node_bin_dirs() if d in order] == order


def test_windows_mise_follows_a_pinned_home(windows_roots, tmp_path):
    """A pinned *home* reads that home's ``AppData\\Local``, as the other Windows
    roots do, never this process's ``LOCALAPPDATA``."""
    other = tmp_path / "other"
    pinned = _fake_windows_node_bin(other / "AppData" / "Local" / "mise" / "shims")
    own = _fake_windows_node_bin(windows_roots["LOCALAPPDATA"] / "mise" / "shims")
    entries = env_mod.augmented_path("", home=str(other)).split(os.pathsep)
    assert str(pinned) in entries
    assert str(own) not in entries


def test_windows_mise_older_root_is_still_found(windows_roots, nvm_home):
    """mise kept its data in ``~\\.local\\share\\mise`` on Windows too, until it
    moved to ``%LOCALAPPDATA%\\mise`` in 2024: what main finds there, a ``bin``
    version folder (the layout its glob reads) and the shims, is still found."""
    older = nvm_home / ".local" / "share" / "mise"
    version = _fake_windows_node_bin(older / "installs" / "node" / "20.0.0" / "bin")
    shims = _fake_windows_node_bin(older / "shims")
    dirs = env_mod.node_bin_dirs()
    assert dirs.index(str(version)) < dirs.index(str(shims))
    found = env_mod.find_node_tool("node", "")
    assert found is not None
    assert Path(found).parent == version
    assert str(version) in env_mod.node_all_bin_dirs()
    assert str(shims) in env_mod.augmented_path("").split(os.pathsep)


def test_windows_mise_reads_localappdata_before_the_older_root(windows_roots, nvm_home):
    """With both roots present ``%LOCALAPPDATA%\\mise`` comes first at each tier,
    ahead of a newer Node in ``~\\.local\\share\\mise``, whichever layout that holds."""
    local = windows_roots["LOCALAPPDATA"] / "mise"
    older = nvm_home / ".local" / "share" / "mise"
    new = _windows_mise_version(local, "20.0.0")
    old_bin = _fake_windows_node_bin(older / "installs" / "node" / "22.0.0" / "bin")
    old = _windows_mise_version(older, "24.0.0")
    new_shims = _fake_windows_node_bin(local / "shims")
    old_shims = _fake_windows_node_bin(older / "shims")
    order = [str(d) for d in (new, old_bin, old, new_shims, old_shims)]
    assert [d for d in env_mod.node_bin_dirs() if d in order] == order
    found = env_mod.find_node_tool("node", "")
    assert found is not None
    assert Path(found).parent == new
    discovery = env_mod.node_all_bin_dirs()
    assert discovery.index(str(new)) < discovery.index(str(old_bin)) < discovery.index(str(old))
    entries = env_mod.augmented_path("").split(os.pathsep)
    assert entries.index(str(new_shims)) < entries.index(str(old_shims))


def test_windows_mise_root_carrying_a_path_separator_is_not_used(
    windows_roots, nvm_home, monkeypatch
):
    """A ``LOCALAPPDATA`` holding ``os.pathsep`` would split into two PATH entries,
    so mise's default falls back to the profile's ``AppData\\Local``, even with a
    Node in the folder that value names."""
    bad = Path(f"{windows_roots['LOCALAPPDATA']}{os.pathsep}{os.sep}evil")
    _windows_mise_version(bad / "mise", "22.0.0")
    _fake_windows_node_bin(bad / "mise" / "shims")
    monkeypatch.setenv("LOCALAPPDATA", str(bad))
    assert env_mod.mise_data_dir(str(nvm_home)) == str(nvm_home / "AppData" / "Local" / "mise")
    for entries in (
        env_mod.node_bin_dirs(),
        env_mod.node_all_bin_dirs(),
        env_mod.augmented_path("").split(os.pathsep),
        env_mod.node_augmented_path("").split(os.pathsep),
    ):
        assert not any("evil" in e for e in entries)


@pytest.mark.parametrize("var", ["MISE_DATA_DIR", "XDG_DATA_HOME"])
@pytest.mark.parametrize("kind", ["relative", "split"])
def test_windows_mise_version_folders_need_one_absolute_data_dir(
    windows_roots, tmp_path, monkeypatch, var, kind
):
    """mise's Windows version folders come only from one absolute data dir: a
    relative or PATH-splitting ``MISE_DATA_DIR`` / ``XDG_DATA_HOME`` adds none."""
    monkeypatch.chdir(tmp_path)
    value = "rel" if kind == "relative" else f"{tmp_path / 'a'}{os.pathsep}b"
    monkeypatch.setenv(var, value)
    data = Path(value) if var == "MISE_DATA_DIR" else Path(value) / "mise"
    version = _windows_mise_version(data, "22.0.0")
    assert str(version) not in (*env_mod.node_bin_dirs(), *env_mod.node_all_bin_dirs())
