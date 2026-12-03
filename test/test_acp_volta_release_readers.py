"""A CLI installed through Volta reads its release from Volta's package image.

Volta keeps its shims in ``<volta home>/bin`` and installs a global package into an
npm prefix beside them, ``<volta home>/tools/image/packages/<package>``:
``node_modules/<package>`` inside it on Windows, ``lib/node_modules/<package>`` on
POSIX, where the shim is a link to Volta's own ``volta-shim``. Copilot's, pi's and
the Node adapters' release readers look there, as the Strands reader does
(``test_acp_strands_backend.py``). No Volta install and no CLI: fixtures only.
"""

from __future__ import annotations

import json

import pytest

from conftest import requires_symlinks
from kiro_crew.acp import launch
from kiro_crew.acp.harness import copilot, pi
from kiro_crew.acp.harness.deepseek import DEEPSEEK_DSH_NPM_PKG

LAYOUTS = [
    pytest.param((), False, id="windows-layout"),
    pytest.param(("lib",), True, id="posix-layout", marks=requires_symlinks),
]


def _pi_release(shim: str) -> str:
    data = pi._pi_manifest(shim)
    return data["version"] if data else ""


READERS = [
    pytest.param("copilot", "@github/copilot", copilot.copilot_installed_version, id="copilot"),
    pytest.param("pi", pi.PI_NPM_PKG, _pi_release, id="pi"),
    pytest.param(
        "dsh",
        DEEPSEEK_DSH_NPM_PKG,
        lambda shim: launch._node_adapter_manifest_version([shim], DEEPSEEK_DSH_NPM_PKG),
        id="node-adapter",
    ),
]


def _volta_shim(tmp_path, name, *, posix_shim):
    """``<tmp>/volta/bin/<name>``: a ``.cmd`` file, or a link to an outside ``volta-shim``."""
    shim = tmp_path / "volta" / "bin" / (name if posix_shim else f"{name}.cmd")
    shim.parent.mkdir(parents=True)
    if posix_shim:
        volta_shim = tmp_path / "volta-install" / "volta-shim"
        volta_shim.parent.mkdir()
        volta_shim.write_text("", encoding="utf-8")
        shim.symlink_to(volta_shim)
    else:
        shim.write_text("", encoding="utf-8")
    return str(shim)


def _image_manifest(tmp_path, package, prefix_dirs, version):
    image = tmp_path / "volta" / "tools" / "image" / "packages" / package
    manifest_dir = image.joinpath(*prefix_dirs, "node_modules", package)
    manifest_dir.mkdir(parents=True)
    (manifest_dir / "package.json").write_text(
        json.dumps({"name": package, "version": version}), encoding="utf-8"
    )


@pytest.mark.parametrize(("name", "package", "read"), READERS)
@pytest.mark.parametrize(("prefix_dirs", "posix_shim"), LAYOUTS)
def test_a_volta_install_is_read_from_its_package_image(
    tmp_path, name, package, read, prefix_dirs, posix_shim
):
    shim = _volta_shim(tmp_path, name, posix_shim=posix_shim)
    _image_manifest(tmp_path, package, prefix_dirs, "9.9.9")
    assert read(shim) == "9.9.9"


@pytest.mark.parametrize(("name", "package", "read"), READERS)
@pytest.mark.parametrize(("prefix_dirs", "posix_shim"), LAYOUTS)
def test_a_volta_shim_with_no_manifest_still_reads_unknown(
    tmp_path, name, package, read, prefix_dirs, posix_shim
):
    assert read(_volta_shim(tmp_path, name, posix_shim=posix_shim)) == ""


def test_a_volta_node_before_the_entry_does_not_read_the_image(tmp_path):
    """``[<volta>/bin/node, <entry>]`` runs that entry, not Volta's global copy."""
    node = _volta_shim(tmp_path, "node", posix_shim=False)
    _image_manifest(tmp_path, DEEPSEEK_DSH_NPM_PKG, (), "9.9.9")
    package = tmp_path / "project" / "node_modules" / DEEPSEEK_DSH_NPM_PKG
    (package / "lib").mkdir(parents=True)
    (package / "package.json").write_text(
        json.dumps({"name": DEEPSEEK_DSH_NPM_PKG, "version": "1.0.0"}), encoding="utf-8"
    )
    (package / "lib" / "bin.js").write_text("", encoding="utf-8")
    argv = [node, str(package / "lib" / "bin.js")]
    assert launch._node_adapter_manifest_version(argv, DEEPSEEK_DSH_NPM_PKG) == "1.0.0"
