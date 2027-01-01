"""The embedding runtime's bundled llama.cpp libraries: which directory loads, and when.

The platform's libs directory name, the in-process seam that hands the vendored
loader its directory without touching the environment, and the two gates that
refuse the bundled libraries before the native import: the Linux and Windows x86-64
CPU-feature gates, which keep a missing instruction from killing the process, and
the Windows MSVC runtime gate, which names the missing redistributable instead of a
bare ``WinError 126``. No real library is loaded.
"""

from __future__ import annotations

import errno
import importlib
import importlib.util
import logging
import os
import sys
import threading
from pathlib import Path
from types import ModuleType, SimpleNamespace

import embeddings_helpers
import pytest

import kiro_crew.embeddings as embeddings_mod
from kiro_crew.embeddings import _platform_libs_dirname
from kiro_crew.testing.links import make_dir_link

# The shared autouse fixture, bound here by name so pytest registers it for this module.
_reset_embedding_singletons = embeddings_helpers._reset_embedding_singletons


# ═══════════════════════════════════════════════════════════════════════════
# _platform_libs_dirname
# ═══════════════════════════════════════════════════════════════════════════


class TestPlatformLibsDirname:
    @pytest.mark.parametrize(
        ("platform_str", "machine", "expected"),
        [
            ("linux", "x86_64", "linux_x86_64"),
            ("linux", "amd64", "linux_x86_64"),
            ("linux", "aarch64", "linux_aarch64"),
            ("linux", "arm64", "linux_aarch64"),
            ("linux", "AARCH64", "linux_aarch64"),  # machine is lowercased
            ("darwin", "arm64", "macos_arm64"),
            ("darwin", "x86_64", "macos_x86_64"),  # Intel Mac (universal DMG x64 slice)
            ("win32", "amd64", "win_amd64"),
            ("win32", "x86_64", "win_amd64"),
        ],
    )
    def test_supported_platforms(
        self, monkeypatch, platform_str: str, machine: str, expected: str
    ) -> None:
        monkeypatch.setattr("kiro_crew.embeddings.sys.platform", platform_str)
        monkeypatch.setattr("kiro_crew.embeddings.platform.machine", lambda: machine)
        assert _platform_libs_dirname() == expected

    @pytest.mark.parametrize(
        ("platform_str", "machine"),
        [
            ("linux", "ppc64le"),
            ("darwin", "ppc"),
            ("win32", "arm64"),
            ("sunos5", "x86_64"),
            ("aix", "aarch64"),
        ],
    )
    def test_unsupported_combos_return_none(
        self, monkeypatch, platform_str: str, machine: str
    ) -> None:
        monkeypatch.setattr("kiro_crew.embeddings.sys.platform", platform_str)
        monkeypatch.setattr("kiro_crew.embeddings.platform.machine", lambda: machine)
        assert _platform_libs_dirname() is None


class TestLibPathSeam:
    """The bundled directory travels to the vendored loader in-process, never via the environment."""

    @pytest.fixture(autouse=True)
    def _no_seam_outlives_the_test(self, _floor_monkeypatch) -> None:
        _floor_monkeypatch.setitem(sys.modules, embeddings_mod._LIB_PATH_SEAM, object())
        _floor_monkeypatch.delitem(sys.modules, embeddings_mod._LIB_PATH_SEAM)

    def test_publishing_registers_the_directory_and_touches_no_environment(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.delenv(embeddings_mod._LIB_PATH_ENV, raising=False)
        libs = tmp_path / "linux_x86_64"

        embeddings_mod._publish_lib_path_for_import(libs)

        seam = sys.modules[embeddings_mod._LIB_PATH_SEAM]
        assert seam.LIBS_DIR == str(libs)
        assert embeddings_mod._LIB_PATH_ENV not in os.environ

    def test_publishing_none_removes_the_seam(self, tmp_path: Path) -> None:
        embeddings_mod._publish_lib_path_for_import(tmp_path)
        embeddings_mod._publish_lib_path_for_import(None)
        assert embeddings_mod._LIB_PATH_SEAM not in sys.modules
        # Idempotent: removing an absent seam is not an error.
        embeddings_mod._publish_lib_path_for_import(None)

    def test_republishing_replaces_the_directory(self, tmp_path: Path) -> None:
        embeddings_mod._publish_lib_path_for_import(tmp_path / "first")
        embeddings_mod._publish_lib_path_for_import(tmp_path / "second")
        assert sys.modules[embeddings_mod._LIB_PATH_SEAM].LIBS_DIR == str(tmp_path / "second")


def _stub_bundled_linux_libs(root: Path) -> None:
    libs = root / embeddings_mod._LIBS_DIR_NAME / "linux_x86_64"
    libs.mkdir(parents=True)
    for name in embeddings_mod._REQUIRED_VENDORED_LIBS["linux_x86_64"]:
        (libs / name).write_bytes(b"\x7fELF")


_RECORDING_LLAMA_CPP = '''\
"""Stand-in for the vendored package: records both lib-path channels at import.

The real ``_vendor/llama_cpp/llama_cpp.py`` reads the host's process-local seam
first and ``LLAMA_CPP_LIB_PATH`` second (its ``kiro_crew DIVERGENCE FROM
UPSTREAM``); this records what each held while the package was being imported.
"""
import os
import subprocess
import sys

SEAM_AT_IMPORT = getattr(sys.modules.get("_kiro_crew_llama_cpp_lib_path"), "LIBS_DIR", None)
ENV_AT_IMPORT = os.environ.get("LLAMA_CPP_LIB_PATH")
# What a child spawned WHILE the import runs inherits: the environment is
# snapshotted at spawn, so a variable set only for the import still reaches it.
CHILD_ENV_AT_IMPORT = subprocess.run(
    [sys.executable, "-c", "import os; print(os.environ.get('LLAMA_CPP_LIB_PATH', ''))"],
    capture_output=True,
    encoding="utf-8",
    check=True,
).stdout.strip() or None


class Llama:
    pass
'''


def _install_recording_llama_cpp(monkeypatch, vendor: Path) -> None:
    """Put a stand-in ``llama_cpp`` package on the vendor path the loader prepends.

    The vendored loader reads the seam and ``LLAMA_CPP_LIB_PATH`` while
    ``llama_cpp`` is being imported, so a stand-in that is to observe them must
    run at import time too -- a module pre-seeded into ``sys.modules`` never
    executes. Any ``llama_cpp`` module already imported is evicted for the test,
    and the stand-in and the seam are evicted after it, so none outlives the test.
    """
    package = vendor / "llama_cpp"
    package.mkdir()
    (package / "__init__.py").write_text(_RECORDING_LLAMA_CPP, encoding="utf-8")
    for name in [n for n in sys.modules if n == "llama_cpp" or n.startswith("llama_cpp.")]:
        monkeypatch.delitem(sys.modules, name)
    # The seam the loader registers is evicted too, whether or not one is
    # already present from an earlier load in this process.
    monkeypatch.setitem(sys.modules, embeddings_mod._LIB_PATH_SEAM, object())
    monkeypatch.delitem(sys.modules, embeddings_mod._LIB_PATH_SEAM)
    # setitem then delitem: monkeypatch records a teardown action for the key
    # even when it was absent, so the stand-in the import adds is removed again.
    monkeypatch.setitem(sys.modules, "llama_cpp", object())
    monkeypatch.delitem(sys.modules, "llama_cpp")
    monkeypatch.setattr(sys, "path", list(sys.path))
    importlib.invalidate_caches()


def _as_gate_platform(monkeypatch, gate: ModuleType, plat: str) -> None:
    """The gate module alone reads ``sys.platform`` as *plat*, checking ``libllama.so``."""
    monkeypatch.setattr(gate, "sys", SimpleNamespace(platform=plat))
    monkeypatch.setattr(gate, "_LOADER_LIB_NAMES", {plat: ("libllama.so",)})


def _no_link_reparse_point(monkeypatch, gate: ModuleType, place: Path) -> None:
    """``os.readlink`` as Windows answers for a tag neither SYMLINK nor MOUNT_POINT."""
    real = os.readlink

    def readlink(path, *args, **kwargs):
        if Path(path) == place:
            raise ValueError("not a symbolic link")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(gate.os, "readlink", readlink)


def _bundled_libs_dir_of_another_install(root: Path, *, present: bool) -> Path:
    """A different install's bundled libs directory, shaped as a loader leaves it in the environment."""
    libs = (
        root
        / "previous-install"
        / "lib"
        / "python3.12"
        / "site-packages"
        / "kiro_crew"
        / "_vendor"
        / "llama_cpp_libs"
        / "linux_x86_64"
    )
    if present:
        libs.mkdir(parents=True)
        for name in embeddings_mod._REQUIRED_VENDORED_LIBS["linux_x86_64"]:
            (libs / name).write_bytes(b"\x7fELF")
    return libs


def _load_bundled_linux_llama(monkeypatch, vendor: Path, cpu_probe):
    monkeypatch.setattr(embeddings_mod, "_VENDOR_DIR", vendor)
    monkeypatch.setattr(embeddings_mod, "_platform_libs_dirname", lambda: "linux_x86_64")
    monkeypatch.setattr(embeddings_mod, "_linux_x86_64_cpu_flags", cpu_probe)
    embeddings_mod._load_llama_class.cache_clear()
    try:
        result = embeddings_mod._load_llama_class()
        active_lib_path = os.environ.get(embeddings_mod._LIB_PATH_ENV)
        return result, active_lib_path
    finally:
        embeddings_mod._load_llama_class.cache_clear()


class TestBundledLinuxX86CpuGate:
    def test_cpuinfo_parser_normalizes_sse3_and_intersects_processors(self, tmp_path: Path) -> None:
        cpuinfo = tmp_path / "cpuinfo"
        cpuinfo.write_text(
            "processor: 0\nflags: pni ssse3 avx avx2 bmi2 f16c fma\n\n"
            "processor: 1\nflags: pni ssse3 avx bmi2 f16c fma\n",
            encoding="utf-8",
        )

        flags = embeddings_mod._linux_x86_64_cpu_flags(cpuinfo)

        assert flags is not None
        assert "sse3" in flags
        assert "avx" in flags
        assert "avx2" not in flags

    def test_unreadable_cpuinfo_is_unknown(self, tmp_path: Path) -> None:
        assert embeddings_mod._linux_x86_64_cpu_flags(tmp_path / "missing") is None

    def test_compatible_cpu_continues_to_native_import(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.delenv(embeddings_mod._LIB_PATH_ENV, raising=False)
        _stub_bundled_linux_libs(tmp_path)
        _install_recording_llama_cpp(monkeypatch, tmp_path)

        result, active_lib_path = _load_bundled_linux_llama(
            monkeypatch,
            tmp_path,
            lambda: embeddings_mod._LINUX_X86_64_REQUIRED_CPU_FLAGS,
        )

        stand_in = sys.modules["llama_cpp"]
        assert result is stand_in.Llama
        # The vendored loader was handed the bundled directory through the
        # process-local seam while it imported ...
        assert stand_in.SEAM_AT_IMPORT == str(
            tmp_path / embeddings_mod._LIBS_DIR_NAME / "linux_x86_64"
        )
        # ... and the environment never held it, not even during the import:
        # a child spawned in that window -- an MCP server, a session, the
        # gateway an in-app restart execs into -- snapshots os.environ, and one
        # with its own llama-cpp bindings would load this install's libs.
        assert stand_in.ENV_AT_IMPORT is None
        assert (
            stand_in.CHILD_ENV_AT_IMPORT is None
        ), "a child spawned during the import inherited it"
        assert active_lib_path is None
        assert embeddings_mod._LIB_PATH_ENV not in os.environ

    @pytest.mark.parametrize("previous_install_present", [False, True])
    def test_inherited_bundled_lib_path_is_ignored_for_this_installs_loader(
        self, tmp_path: Path, monkeypatch, caplog, previous_install_present: bool
    ) -> None:
        """A loader reached without an entry prelude uses its own bundled directory.

        The stale value remains observable to prove the loader performs no
        environment write, while the process-local seam and CPU probe prove it
        is not honoured as an operator override.
        """
        _stub_bundled_linux_libs(tmp_path)
        inherited = _bundled_libs_dir_of_another_install(tmp_path, present=previous_install_present)
        monkeypatch.setenv(embeddings_mod._LIB_PATH_ENV, str(inherited))
        _install_recording_llama_cpp(monkeypatch, tmp_path)
        cpu_probes: list[bool] = []

        def counting_cpu_probe():
            cpu_probes.append(True)
            return embeddings_mod._LINUX_X86_64_REQUIRED_CPU_FLAGS

        with caplog.at_level("INFO", logger=embeddings_mod.__name__):
            result, active_lib_path = _load_bundled_linux_llama(
                monkeypatch, tmp_path, counting_cpu_probe
            )

        stand_in = sys.modules["llama_cpp"]
        assert result is stand_in.Llama
        assert stand_in.SEAM_AT_IMPORT == str(
            tmp_path / embeddings_mod._LIBS_DIR_NAME / "linux_x86_64"
        )
        assert stand_in.ENV_AT_IMPORT == str(inherited)
        assert stand_in.CHILD_ENV_AT_IMPORT == str(inherited)
        assert cpu_probes, "the bundled CPU gate must apply to the bundled libs"
        assert active_lib_path == str(inherited), "the loader must not write the environment"
        assert str(inherited) in caplog.text
        assert "left in the environment" in caplog.text

    @pytest.mark.parametrize("why_unusable", ["unsupported-platform", "libs-dir-absent"])
    def test_inherited_bundled_lib_path_stays_untouched_when_runtime_is_unusable(
        self, tmp_path: Path, monkeypatch, caplog, why_unusable: str
    ) -> None:
        """Every early return leaves a bundled-shaped environment value unchanged."""
        inherited = _bundled_libs_dir_of_another_install(tmp_path, present=True)
        monkeypatch.setenv(embeddings_mod._LIB_PATH_ENV, str(inherited))
        monkeypatch.setattr(embeddings_mod, "_VENDOR_DIR", tmp_path / "no-libs-here")
        if why_unusable == "unsupported-platform":
            monkeypatch.setattr(embeddings_mod, "_platform_libs_dirname", lambda: None)
        else:
            monkeypatch.setattr(embeddings_mod, "_platform_libs_dirname", lambda: "linux_x86_64")
        embeddings_mod._load_llama_class.cache_clear()
        try:
            with caplog.at_level("INFO", logger=embeddings_mod.__name__):
                result = embeddings_mod._load_llama_class()
            assert result is None
            assert os.environ[embeddings_mod._LIB_PATH_ENV] == str(inherited)
            assert str(inherited) in caplog.text
            assert "left in the environment" in caplog.text
        finally:
            embeddings_mod._load_llama_class.cache_clear()

    def test_empty_lib_path_is_ignored_without_an_environment_write(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        """An empty value remains empty while the bundled runtime uses the seam."""
        _stub_bundled_linux_libs(tmp_path)
        monkeypatch.setenv(embeddings_mod._LIB_PATH_ENV, "")
        _install_recording_llama_cpp(monkeypatch, tmp_path)

        with caplog.at_level("INFO", logger=embeddings_mod.__name__):
            result, active_lib_path = _load_bundled_linux_llama(
                monkeypatch, tmp_path, lambda: embeddings_mod._LINUX_X86_64_REQUIRED_CPU_FLAGS
            )

        stand_in = sys.modules["llama_cpp"]
        assert result is stand_in.Llama
        assert stand_in.SEAM_AT_IMPORT == str(
            tmp_path / embeddings_mod._LIBS_DIR_NAME / "linux_x86_64"
        )
        assert stand_in.ENV_AT_IMPORT == ""
        assert stand_in.CHILD_ENV_AT_IMPORT is None
        assert active_lib_path == ""
        assert embeddings_mod._LIB_PATH_ENV in os.environ
        assert "Ignoring LLAMA_CPP_LIB_PATH= left in the environment" in caplog.text

    def test_operator_override_is_kept_out_of_the_bundled_shape_rule(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        """A directory that merely sits inside a Kiro Crew tree is still the operator's."""
        _stub_bundled_linux_libs(tmp_path)
        override = tmp_path / "kiro_crew" / "_vendor" / "llama_cpp_libs"  # no platform leaf
        override.mkdir(parents=True)
        monkeypatch.setenv(embeddings_mod._LIB_PATH_ENV, str(override))
        _install_recording_llama_cpp(monkeypatch, tmp_path)

        def unexpected_cpu_probe():
            raise AssertionError("operator runtime must not use the bundled CPU gate")

        with caplog.at_level("INFO", logger=embeddings_mod.__name__):
            result, active_lib_path = _load_bundled_linux_llama(
                monkeypatch, tmp_path, unexpected_cpu_probe
            )

        stand_in = sys.modules["llama_cpp"]
        assert result is stand_in.Llama
        # The seam carries their directory as resolved and checked, so the loader
        # opens that real path; the environment keeps the value they set.
        assert stand_in.SEAM_AT_IMPORT == str(override.resolve())
        assert stand_in.ENV_AT_IMPORT == str(override)
        assert active_lib_path == str(override)
        assert "inherited from another Kiro Crew process" not in caplog.text

    def test_operator_override_inside_the_agent_writable_tree_is_refused(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        """A directory the agent writes is refused before the import, as a provider CLI's is."""
        _stub_bundled_linux_libs(tmp_path)
        checkout = tmp_path / "checkout"
        override = checkout / "llama-gpu-build"
        override.mkdir(parents=True)
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(checkout))
        monkeypatch.setenv(embeddings_mod._LIB_PATH_ENV, str(override))
        _install_recording_llama_cpp(monkeypatch, tmp_path)

        def unexpected_cpu_probe():
            raise AssertionError("a refused override must not reach the bundled CPU gate")

        with caplog.at_level("WARNING", logger=embeddings_mod.__name__):
            result, active_lib_path = _load_bundled_linux_llama(
                monkeypatch, tmp_path, unexpected_cpu_probe
            )

        assert result is None
        assert "llama_cpp" not in sys.modules
        assert "directory is inside the agent-writable tree" in caplog.text
        assert embeddings_mod._LIB_PATH_ENV in caplog.text
        assert active_lib_path == str(override)

    @pytest.mark.skipif(sys.platform == "win32", reason="file symlinks need privileges on Windows")
    def test_operator_library_symlinked_into_the_agent_writable_tree_is_refused(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        """An outside directory whose library file links into the tree is refused too."""
        _stub_bundled_linux_libs(tmp_path)
        checkout = tmp_path / "checkout"
        (checkout / "build").mkdir(parents=True)
        (checkout / "build" / "libllama.so").write_bytes(b"\x7fELF")
        override = tmp_path / "outside"
        override.mkdir()
        (override / "libllama.so").symlink_to(checkout / "build" / "libllama.so")
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(checkout))
        monkeypatch.setenv(embeddings_mod._LIB_PATH_ENV, str(override))
        _install_recording_llama_cpp(monkeypatch, tmp_path)

        def unexpected_cpu_probe():
            raise AssertionError("a refused override must not reach the bundled CPU gate")

        with caplog.at_level("WARNING", logger=embeddings_mod.__name__):
            result, _active = _load_bundled_linux_llama(monkeypatch, tmp_path, unexpected_cpu_probe)

        assert result is None
        assert "llama_cpp" not in sys.modules
        target = (checkout / "build" / "libllama.so").resolve()
        assert f"library file {target} is inside the agent-writable tree" in caplog.text
        assert "directory is inside" not in caplog.text

    @pytest.mark.parametrize(
        "layout",
        [
            "dir_link",
            pytest.param(
                "file_hop",
                marks=pytest.mark.skipif(
                    sys.platform == "win32", reason="file symlinks need privileges on Windows"
                ),
            ),
            pytest.param(
                "real_dir",
                marks=pytest.mark.skipif(
                    sys.platform == "win32", reason="file symlinks need privileges on Windows"
                ),
            ),
        ],
    )
    def test_a_path_through_the_tree_to_an_outside_library_is_refused(
        self, tmp_path: Path, monkeypatch, caplog, layout: str
    ) -> None:
        """A place the agent can repoint or rename sits between the check and the load."""
        _stub_bundled_linux_libs(tmp_path)
        checkout = tmp_path / "checkout"
        checkout.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "libllama.so").write_bytes(b"\x7fELF")
        if layout == "dir_link":
            make_dir_link(checkout / "outlink", outside)
            value = checkout / "outlink"
        else:
            value = tmp_path / "operator"
            value.mkdir()
            if layout == "file_hop":
                (checkout / "hop").symlink_to(outside)
            else:
                (checkout / "hop").mkdir()
                (checkout / "hop" / "libllama.so").symlink_to(outside / "libllama.so")
            (value / "libllama.so").symlink_to(checkout / "hop" / "libllama.so")
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(checkout))
        monkeypatch.setenv(embeddings_mod._LIB_PATH_ENV, str(value))
        _install_recording_llama_cpp(monkeypatch, tmp_path)

        def unexpected_cpu_probe():
            raise AssertionError("a refused override must not reach the bundled CPU gate")

        with caplog.at_level("WARNING", logger=embeddings_mod.__name__):
            result, _active = _load_bundled_linux_llama(monkeypatch, tmp_path, unexpected_cpu_probe)

        assert result is None
        assert "llama_cpp" not in sys.modules
        assert "passes through" in caplog.text
        assert str(outside.resolve()) in caplog.text

    @pytest.mark.parametrize(
        "layout",
        [
            "dotdot_via_root",
            pytest.param(
                "link_target_via_root_dd",
                marks=pytest.mark.skipif(
                    sys.platform == "win32", reason="symlinks need privileges on Windows"
                ),
            ),
            "relative_dotdot_via_root",
        ],
    )
    def test_a_dotdot_through_the_root_itself_is_refused(
        self, tmp_path: Path, monkeypatch, caplog, layout: str
    ) -> None:
        """``checkout/..`` steps into the root and out with nothing read inside it.

        The agent can still swap the root for a link between the check and the
        load, so the root itself counts as a place resolution passes through.
        """
        _stub_bundled_linux_libs(tmp_path)
        checkout = tmp_path / "checkout"
        checkout.mkdir()
        outside = tmp_path / "outside"
        (outside / "gpu").mkdir(parents=True)
        (outside / "gpu" / "libllama.so").write_bytes(b"\x7fELF")
        if layout == "dotdot_via_root":
            value = f"{checkout}{os.sep}..{os.sep}outside{os.sep}gpu"
        elif layout == "link_target_via_root_dd":
            (outside / "via_root_dd").symlink_to(f"{checkout}/../outside/gpu")
            value = str(outside / "via_root_dd")
        else:
            monkeypatch.chdir(checkout)
            value = f"..{os.sep}outside{os.sep}gpu"
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(checkout))
        monkeypatch.setenv(embeddings_mod._LIB_PATH_ENV, value)
        _install_recording_llama_cpp(monkeypatch, tmp_path)

        def unexpected_cpu_probe():
            raise AssertionError("a refused override must not reach the bundled CPU gate")

        with caplog.at_level("WARNING", logger=embeddings_mod.__name__):
            result, _active = _load_bundled_linux_llama(monkeypatch, tmp_path, unexpected_cpu_probe)

        assert result is None
        assert "llama_cpp" not in sys.modules
        assert f"passes through {checkout.resolve()}," in caplog.text
        assert f"resolved path {(outside / 'gpu').resolve()};" in caplog.text

    @pytest.mark.parametrize("plat", ["win32", "linux"])
    def test_a_windows_reparse_point_that_is_no_link_is_walked_through(
        self, tmp_path: Path, monkeypatch, plat: str
    ) -> None:
        """Windows ``os.readlink`` raises ``ValueError`` for a reparse point that is
        neither a symlink nor a junction (OneDrive, dedup). There it is not a link,
        as ``ntpath`` reads it; anywhere else that error still refuses."""
        from kiro_crew import embeddings_lib_path_gate as gate
        from kiro_crew import github_runner

        checkout = tmp_path / "checkout"
        checkout.mkdir()
        gpu = tmp_path / "outside" / "cloud" / "gpu"
        gpu.mkdir(parents=True)
        _as_gate_platform(monkeypatch, gate, plat)
        _no_link_reparse_point(monkeypatch, gate, gpu.parent)
        monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: (checkout,))

        if plat == "win32":
            assert gate._resolution_places(gpu)[-2:] == [gpu.parent, gpu]
            assert gate.checked_override_dir(str(gpu)) == gpu.resolve()
        else:
            with pytest.raises(ValueError):
                gate._resolution_places(gpu)
            assert gate.checked_override_dir(str(gpu)) is None

    @pytest.mark.parametrize("plat", ["win32", "linux"])
    def test_a_nul_in_a_place_is_not_read_as_no_link(
        self, tmp_path: Path, monkeypatch, plat: str
    ) -> None:
        """A NUL makes ``os.readlink`` raise ``ValueError`` on every platform."""
        from kiro_crew import embeddings_lib_path_gate as gate

        _as_gate_platform(monkeypatch, gate, plat)
        with pytest.raises(ValueError):
            gate._resolution_places(Path(f"{tmp_path}{os.sep}g\0pu"))

    def test_a_root_spelled_another_way_is_matched_by_identity(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        """A root no place is spelled under (a case variant, a second mount) still holds it."""
        from kiro_crew import embeddings_lib_path_gate as gate
        from kiro_crew import github_runner

        checkout = tmp_path / "checkout"
        (checkout / "gpu").mkdir(parents=True)
        alias = tmp_path / "alias"
        make_dir_link(alias, checkout)
        monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: (alias,))

        with caplog.at_level("WARNING", logger=embeddings_mod.__name__):
            assert gate.checked_override_dir(str(checkout / "gpu")) is None
        assert f"is inside the agent-writable tree {alias}" in caplog.text

    def test_a_link_it_cannot_read_refuses(self, tmp_path: Path, monkeypatch, caplog) -> None:
        """A ``readlink`` error other than not-a-link (``EACCES``) is no answer: refuse."""
        from kiro_crew import embeddings_lib_path_gate as gate
        from kiro_crew import github_runner

        checkout = tmp_path / "checkout"
        checkout.mkdir()
        gpu = tmp_path / "outside" / "gpu"
        gpu.mkdir(parents=True)
        real = os.readlink

        def readlink(path, *args, **kwargs):
            if Path(path) == gpu.parent:
                raise PermissionError(errno.EACCES, "Permission denied", str(path))
            return real(path, *args, **kwargs)

        monkeypatch.setattr(gate.os, "readlink", readlink)
        monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: (checkout,))

        with caplog.at_level("WARNING", logger=embeddings_mod.__name__):
            assert gate.checked_override_dir(str(gpu)) is None
        assert "cannot check it against the agent-writable tree" in caplog.text

    def test_a_check_that_cannot_load_refuses(self, tmp_path: Path, monkeypatch, caplog) -> None:
        """The check lives in a module imported only for an override; if it cannot load, refuse."""
        _stub_bundled_linux_libs(tmp_path)
        outside = tmp_path / "outside"
        outside.mkdir()
        monkeypatch.setenv(embeddings_mod._LIB_PATH_ENV, str(outside))
        monkeypatch.setitem(sys.modules, "kiro_crew.embeddings_lib_path_gate", None)
        _install_recording_llama_cpp(monkeypatch, tmp_path)

        with caplog.at_level("WARNING", logger=embeddings_mod.__name__):
            result, _active = _load_bundled_linux_llama(monkeypatch, tmp_path, lambda: None)

        assert result is None
        assert "llama_cpp" not in sys.modules
        assert "cannot check it against the agent-writable tree" in caplog.text

    def test_the_refusal_is_logged_where_doctor_reads_it(self, tmp_path: Path, monkeypatch) -> None:
        """``kirocrew doctor`` buffers the ``kiro_crew.embeddings`` logger, not the root one."""
        _stub_bundled_linux_libs(tmp_path)
        checkout = tmp_path / "checkout"
        (checkout / "gpu").mkdir(parents=True)
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(checkout))
        monkeypatch.setenv(embeddings_mod._LIB_PATH_ENV, str(checkout / "gpu"))
        heard: list[logging.LogRecord] = []
        handler = logging.Handler(logging.WARNING)
        handler.emit = heard.append  # type: ignore[method-assign]
        loader_log = logging.getLogger("kiro_crew.embeddings")
        loader_log.addHandler(handler)
        try:
            result, _active = _load_bundled_linux_llama(monkeypatch, tmp_path, lambda: None)
        finally:
            loader_log.removeHandler(handler)

        assert result is None
        assert any(
            r.getMessage().startswith(f"Refusing {embeddings_mod._LIB_PATH_ENV}=") for r in heard
        )

    def test_the_roots_come_from_agent_writable_roots(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        """The check reads ``github_runner.agent_writable_roots`` itself, no copy of it."""
        from kiro_crew import github_runner

        _stub_bundled_linux_libs(tmp_path)
        elsewhere = (tmp_path / "elsewhere").resolve()
        (elsewhere / "gpu").mkdir(parents=True)
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: (elsewhere,))
        monkeypatch.setenv(embeddings_mod._LIB_PATH_ENV, str(elsewhere / "gpu"))

        with caplog.at_level("WARNING", logger=embeddings_mod.__name__):
            result, _active = _load_bundled_linux_llama(monkeypatch, tmp_path, lambda: None)

        assert result is None
        assert f"directory is inside the agent-writable tree {elsewhere}" in caplog.text

    def test_a_file_value_inside_the_tree_is_named_a_file(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        _stub_bundled_linux_libs(tmp_path)
        checkout = tmp_path / "checkout"
        (checkout / "build").mkdir(parents=True)
        value = checkout / "build" / "libllama.so"
        value.write_bytes(b"\x7fELF")
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(checkout))
        monkeypatch.setenv(embeddings_mod._LIB_PATH_ENV, str(value))

        with caplog.at_level("WARNING", logger=embeddings_mod.__name__):
            result, _active = _load_bundled_linux_llama(monkeypatch, tmp_path, lambda: None)

        assert result is None
        assert ": file is inside the agent-writable tree" in caplog.text
        assert "directory is inside" not in caplog.text

    @pytest.mark.skipif(sys.platform == "win32", reason="file symlinks need privileges on Windows")
    @pytest.mark.parametrize("stray", ["libllama.dylib", "llama.dll"])
    def test_a_name_this_platform_never_opens_does_not_refuse(
        self, tmp_path: Path, monkeypatch, caplog, stray: str
    ) -> None:
        """A stray other-platform name linked into the tree leaves a Linux load as main has it."""
        _stub_bundled_linux_libs(tmp_path)
        checkout = tmp_path / "checkout"
        (checkout / "build").mkdir(parents=True)
        (checkout / "build" / "libllama.so").write_bytes(b"\x7fELF")
        override = tmp_path / "outside"
        override.mkdir()
        (override / "libllama.so").write_bytes(b"\x7fELF")
        (override / stray).symlink_to(checkout / "build" / "libllama.so")
        monkeypatch.setattr("kiro_crew.embeddings.sys.platform", "linux")
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(checkout))
        monkeypatch.setenv(embeddings_mod._LIB_PATH_ENV, str(override))
        _install_recording_llama_cpp(monkeypatch, tmp_path)

        with caplog.at_level("WARNING", logger=embeddings_mod.__name__):
            result, _active = _load_bundled_linux_llama(monkeypatch, tmp_path, lambda: None)

        assert "Refusing" not in caplog.text
        stand_in = sys.modules["llama_cpp"]
        assert result is stand_in.Llama
        assert stand_in.SEAM_AT_IMPORT == str(override.resolve())

    @pytest.mark.skipif(sys.platform == "win32", reason="file symlinks need privileges on Windows")
    def test_a_name_this_platform_opens_is_still_refused(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        """On macOS the loader opens ``libllama.dylib``, so one linked into the tree refuses."""
        _stub_bundled_linux_libs(tmp_path)
        checkout = tmp_path / "checkout"
        (checkout / "build").mkdir(parents=True)
        (checkout / "build" / "libllama.dylib").write_bytes(b"\xcf\xfa\xed\xfe")
        override = tmp_path / "outside"
        override.mkdir()
        (override / "libllama.dylib").symlink_to(checkout / "build" / "libllama.dylib")
        monkeypatch.setattr("kiro_crew.embeddings.sys.platform", "darwin")
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(checkout))
        monkeypatch.setenv(embeddings_mod._LIB_PATH_ENV, str(override))
        _install_recording_llama_cpp(monkeypatch, tmp_path)

        with caplog.at_level("WARNING", logger=embeddings_mod.__name__):
            result, _active = _load_bundled_linux_llama(monkeypatch, tmp_path, lambda: None)

        assert result is None
        assert "llama_cpp" not in sys.modules
        target = (checkout / "build" / "libllama.dylib").resolve()
        assert f"library file {target} is inside the agent-writable tree" in caplog.text

    def test_missing_cpu_features_refuse_before_native_import(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        monkeypatch.delenv(embeddings_mod._LIB_PATH_ENV, raising=False)
        _stub_bundled_linux_libs(tmp_path)

        with caplog.at_level("WARNING", logger=embeddings_mod.__name__):
            result, active_lib_path = _load_bundled_linux_llama(
                monkeypatch, tmp_path, lambda: frozenset({"sse3", "ssse3"})
            )

        assert result is None
        assert active_lib_path is None
        assert "missing avx, avx2, bmi2, f16c, fma" in caplog.text
        assert "SIGILL" in caplog.text
        assert embeddings_mod._LIB_PATH_ENV not in os.environ

    def test_unknown_cpu_features_fail_closed(self, tmp_path: Path, monkeypatch, caplog) -> None:
        monkeypatch.delenv(embeddings_mod._LIB_PATH_ENV, raising=False)
        _stub_bundled_linux_libs(tmp_path)

        with caplog.at_level("WARNING", logger=embeddings_mod.__name__):
            result, active_lib_path = _load_bundled_linux_llama(monkeypatch, tmp_path, lambda: None)

        assert result is None
        assert active_lib_path is None
        assert "Cannot verify CPU compatibility" in caplog.text
        assert embeddings_mod._LIB_PATH_ENV not in os.environ

    def test_operator_override_bypasses_the_bundled_cpu_gate(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        _stub_bundled_linux_libs(tmp_path)
        override = tmp_path / "operator-libs"
        override.mkdir()
        monkeypatch.setenv(embeddings_mod._LIB_PATH_ENV, str(override))
        fake_llama_cpp = ModuleType("llama_cpp")
        expected = object()
        setattr(fake_llama_cpp, "Llama", expected)
        monkeypatch.setitem(sys.modules, "llama_cpp", fake_llama_cpp)

        def unexpected_cpu_probe():
            raise AssertionError("operator runtime must not use the bundled CPU gate")

        result, active_lib_path = _load_bundled_linux_llama(
            monkeypatch, tmp_path, unexpected_cpu_probe
        )

        assert result is expected
        assert active_lib_path == str(override)
        assert os.environ[embeddings_mod._LIB_PATH_ENV] == str(override)


_DOTPROD_DIR = "linux_aarch64_dotprod"
# One Features line per processor, the shape /proc/cpuinfo has on arm64 Linux.
_GRAVITON3_FEATURES = (
    "fp asimd evtstrm aes pmull sha1 sha2 crc32 atomics fphp asimdhp cpuid "
    "asimdrdm jscvt fcma lrcpc dcpop sha3 sm3 sm4 asimddp sha512 sve asimdfhm"
)
_CORTEX_A72_FEATURES = "fp asimd evtstrm aes pmull sha1 sha2 crc32 cpuid"


def _cpuinfo(tmp_path: Path, *features: str) -> Path:
    path = tmp_path / "cpuinfo"
    path.write_text(
        "".join(f"processor\t: {i}\nFeatures\t: {f}\n\n" for i, f in enumerate(features)),
        encoding="utf-8",
    )
    return path


def _stub_libs(root: Path, *dirs: str) -> None:
    for plat in dirs:
        libs = root / embeddings_mod._LIBS_DIR_NAME / plat
        libs.mkdir(parents=True)
        for name in embeddings_mod._REQUIRED_VENDORED_LIBS[plat]:
            (libs / name).write_bytes(b"\x7fELF")


def _published_libs_dir(monkeypatch, vendor: Path, plat: str, dotprod_probe) -> str | None:
    """Run the loader for *plat* and return the directory it hands the vendored loader."""
    published: list[Path | None] = []
    monkeypatch.setattr(embeddings_mod, "_VENDOR_DIR", vendor)
    monkeypatch.setattr(embeddings_mod, "_platform_libs_dirname", lambda: plat)
    monkeypatch.setattr(embeddings_mod, "_linux_aarch64_has_dotprod", dotprod_probe)
    monkeypatch.setattr(
        embeddings_mod,
        "_linux_x86_64_cpu_flags",
        lambda: embeddings_mod._LINUX_X86_64_REQUIRED_CPU_FLAGS,
    )
    monkeypatch.setattr(embeddings_mod, "_macos_x86_64_missing_cpu_flags", lambda: [])
    monkeypatch.setattr(embeddings_mod, "_missing_windows_msvc_runtime", lambda: [])
    monkeypatch.setattr(embeddings_mod, "_windows_x86_64_missing_cpu_flags", lambda: [])
    monkeypatch.setattr(embeddings_mod, "_publish_lib_path_for_import", published.append)
    fake_llama_cpp = ModuleType("llama_cpp")
    setattr(fake_llama_cpp, "Llama", object())
    monkeypatch.setitem(sys.modules, "llama_cpp", fake_llama_cpp)
    embeddings_mod._load_llama_class.cache_clear()
    try:
        assert embeddings_mod._load_llama_class() is fake_llama_cpp.Llama
    finally:
        embeddings_mod._load_llama_class.cache_clear()
    assert len(published) == 1
    return None if published[0] is None else Path(published[0]).name


class TestBundledLinuxAarch64DotprodVariant:
    """Linux arm64 loads the int8 dot-product build only where every core runs ``sdot``.

    ``linux_aarch64_dotprod`` is built with ``-march=armv8.2-a+dotprod``. On a core
    without the instruction (Cortex-A72, Graviton1, Raspberry Pi 4) it dies with
    SIGILL, which no Python handler catches, so every doubt picks today's
    ``linux_aarch64`` build.
    """

    def test_the_features_reader_intersects_every_core(self, tmp_path: Path) -> None:
        """One AArch64 `Features` reader serves both the dotprod gate and STT preflight."""
        path = _cpuinfo(tmp_path, _GRAVITON3_FEATURES, _CORTEX_A72_FEATURES)
        assert embeddings_mod._linux_aarch64_cpu_features(path) == frozenset(
            _CORTEX_A72_FEATURES.split()
        )
        assert embeddings_mod._linux_aarch64_cpu_features(tmp_path / "missing") is None

    def test_every_core_with_asimddp_has_dotprod(self, tmp_path: Path) -> None:
        path = _cpuinfo(tmp_path, _GRAVITON3_FEATURES, _GRAVITON3_FEATURES)
        assert embeddings_mod._linux_aarch64_has_dotprod(path) is True

    def test_one_core_without_asimddp_has_no_dotprod(self, tmp_path: Path) -> None:
        """A big.LITTLE host can schedule the thread on its weakest core."""
        path = _cpuinfo(tmp_path, _GRAVITON3_FEATURES, _CORTEX_A72_FEATURES)
        assert embeddings_mod._linux_aarch64_has_dotprod(path) is False

    def test_an_old_core_has_no_dotprod(self, tmp_path: Path) -> None:
        path = _cpuinfo(tmp_path, _CORTEX_A72_FEATURES)
        assert embeddings_mod._linux_aarch64_has_dotprod(path) is False

    def test_unreadable_cpuinfo_has_no_dotprod(self, tmp_path: Path) -> None:
        assert embeddings_mod._linux_aarch64_has_dotprod(tmp_path / "missing") is False

    def test_cpuinfo_without_a_features_line_has_no_dotprod(self, tmp_path: Path) -> None:
        path = tmp_path / "cpuinfo"
        path.write_text("processor\t: 0\nBogoMIPS\t: 2100.00\n", encoding="utf-8")
        assert embeddings_mod._linux_aarch64_has_dotprod(path) is False

    def test_a_substring_is_not_the_feature(self, tmp_path: Path) -> None:
        path = _cpuinfo(tmp_path, "fp asimd asimddpx")
        assert embeddings_mod._linux_aarch64_has_dotprod(path) is False

    def test_dotprod_cpu_loads_the_dotprod_dir(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.delenv(embeddings_mod._LIB_PATH_ENV, raising=False)
        _stub_libs(tmp_path, "linux_aarch64", _DOTPROD_DIR)
        assert _published_libs_dir(monkeypatch, tmp_path, "linux_aarch64", lambda: True) == (
            _DOTPROD_DIR
        )

    def test_cpu_without_dotprod_loads_todays_dir(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.delenv(embeddings_mod._LIB_PATH_ENV, raising=False)
        _stub_libs(tmp_path, "linux_aarch64", _DOTPROD_DIR)
        assert _published_libs_dir(monkeypatch, tmp_path, "linux_aarch64", lambda: False) == (
            "linux_aarch64"
        )

    def test_unreadable_cpuinfo_loads_todays_dir(self, tmp_path: Path, monkeypatch) -> None:
        """The real probe, pointed at a missing file, through the loader."""
        monkeypatch.delenv(embeddings_mod._LIB_PATH_ENV, raising=False)
        _stub_libs(tmp_path, "linux_aarch64", _DOTPROD_DIR)
        real_probe = embeddings_mod._linux_aarch64_has_dotprod
        missing = tmp_path / "no-cpuinfo"
        assert (
            _published_libs_dir(monkeypatch, tmp_path, "linux_aarch64", lambda: real_probe(missing))
            == "linux_aarch64"
        )

    def test_an_incomplete_dotprod_dir_loads_todays_dir(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.delenv(embeddings_mod._LIB_PATH_ENV, raising=False)
        _stub_libs(tmp_path, "linux_aarch64", _DOTPROD_DIR)
        ggml_cpu = next(
            name
            for name in embeddings_mod._REQUIRED_VENDORED_LIBS[_DOTPROD_DIR]
            if name.startswith("libggml-cpu")
        )
        (tmp_path / embeddings_mod._LIBS_DIR_NAME / _DOTPROD_DIR / ggml_cpu).unlink()
        assert _published_libs_dir(monkeypatch, tmp_path, "linux_aarch64", lambda: True) == (
            "linux_aarch64"
        )

    @pytest.mark.parametrize("plat", ["linux_x86_64", "macos_arm64", "macos_x86_64", "win_amd64"])
    def test_other_platforms_never_probe_for_dotprod(
        self, tmp_path: Path, monkeypatch, plat: str
    ) -> None:
        """Only Linux arm64 has a second build: every other platform loads its own dir."""
        monkeypatch.delenv(embeddings_mod._LIB_PATH_ENV, raising=False)
        _stub_libs(tmp_path, plat)

        def unexpected_probe():
            raise AssertionError(f"{plat} must not consult the arm64 dotprod probe")

        assert _published_libs_dir(monkeypatch, tmp_path, plat, unexpected_probe) == plat

    def test_operator_override_skips_the_dotprod_choice(self, tmp_path: Path, monkeypatch) -> None:
        _stub_libs(tmp_path, "linux_aarch64", _DOTPROD_DIR)
        override = tmp_path / "operator-libs"
        override.mkdir()
        monkeypatch.setenv(embeddings_mod._LIB_PATH_ENV, str(override))

        def unexpected_probe():
            raise AssertionError("an operator runtime must not use the bundled dotprod choice")

        published = _published_libs_dir(monkeypatch, tmp_path, "linux_aarch64", unexpected_probe)
        assert published == "operator-libs"

    def test_windows_arm64_has_no_bundled_runtime(self, monkeypatch) -> None:
        """Windows ARM64 ships no libs, so it never reaches either arm64 build."""
        monkeypatch.setattr("kiro_crew.embeddings.sys.platform", "win32")
        monkeypatch.setattr("kiro_crew.embeddings.platform.machine", lambda: "ARM64")
        assert _platform_libs_dirname() is None


class TestBundledWindowsMsvcRuntimeGate:
    """The vendored Windows libs import an MSVC runtime that is not shipped with them.

    All four DLLs in ``win_amd64`` import ``MSVCP140``, ``VCRUNTIME140`` and
    ``VCRUNTIME140_1``; ``ggml-base``/``ggml-cpu`` add ``VCOMP140`` (MSVC OpenMP).
    Both Linux payloads DO vendor their OpenMP equivalent, so the omission is on the
    Windows lane rather than a deliberate asymmetry — and on a host without the
    redistributable the load failed as a bare ``WinError 126`` naming the library
    being opened rather than the runtime it needs, which reads as an unsupported
    platform. CI cannot see any of this: the ``windows-latest`` runner ships the
    redistributable preinstalled.
    """

    def test_the_probe_is_a_no_op_off_windows(self, monkeypatch) -> None:
        monkeypatch.setattr("kiro_crew.embeddings.sys.platform", "linux")
        assert embeddings_mod._missing_windows_msvc_runtime() == []

    def test_every_named_runtime_dll_is_probed(self, monkeypatch) -> None:
        """Absence is reported per DLL, so the message can name what to install."""
        monkeypatch.setattr("kiro_crew.embeddings.sys.platform", "win32")
        asked: list[str] = []

        def _fail(name):
            asked.append(name)
            raise OSError("[WinError 126] The specified module could not be found")

        monkeypatch.setattr(embeddings_mod.ctypes, "WinDLL", _fail, raising=False)
        missing = embeddings_mod._missing_windows_msvc_runtime()
        assert asked == list(embeddings_mod._WINDOWS_MSVC_RUNTIME_DLLS)
        assert missing == list(embeddings_mod._WINDOWS_MSVC_RUNTIME_DLLS)

    def test_a_present_runtime_reports_nothing_missing(self, monkeypatch) -> None:
        monkeypatch.setattr("kiro_crew.embeddings.sys.platform", "win32")
        monkeypatch.setattr(embeddings_mod.ctypes, "WinDLL", lambda name: object(), raising=False)
        assert embeddings_mod._missing_windows_msvc_runtime() == []

    def test_the_loader_refuses_and_names_the_redistributable(
        self, monkeypatch, tmp_path: Path, caplog
    ) -> None:
        """Refused BEFORE the import, so the log carries the fix rather than a WinError."""
        libs = tmp_path / embeddings_mod._LIBS_DIR_NAME / "win_amd64"
        libs.mkdir(parents=True)
        for name in embeddings_mod._REQUIRED_VENDORED_LIBS["win_amd64"]:
            (libs / name).write_bytes(b"MZ")
        monkeypatch.setattr(embeddings_mod, "_VENDOR_DIR", tmp_path)
        monkeypatch.setattr(embeddings_mod, "_platform_libs_dirname", lambda: "win_amd64")
        monkeypatch.setattr(
            embeddings_mod, "_missing_windows_msvc_runtime", lambda: ["VCOMP140.DLL"]
        )
        monkeypatch.delenv(embeddings_mod._LIB_PATH_ENV, raising=False)
        embeddings_mod._load_llama_class.cache_clear()
        try:
            with caplog.at_level("WARNING"):
                assert embeddings_mod._load_llama_class() is None
        finally:
            embeddings_mod._load_llama_class.cache_clear()
        assert "VCOMP140.DLL" in caplog.text
        assert "Visual C++" in caplog.text
        assert "keyword search" in caplog.text

    def test_a_complete_runtime_does_not_refuse_on_the_windows_branch(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        """Mutation guard: the refusal must be conditional on something real."""
        libs = tmp_path / embeddings_mod._LIBS_DIR_NAME / "win_amd64"
        libs.mkdir(parents=True)
        for name in embeddings_mod._REQUIRED_VENDORED_LIBS["win_amd64"]:
            (libs / name).write_bytes(b"MZ")
        monkeypatch.setattr(embeddings_mod, "_VENDOR_DIR", tmp_path)
        monkeypatch.setattr(embeddings_mod, "_platform_libs_dirname", lambda: "win_amd64")
        monkeypatch.setattr(embeddings_mod, "_missing_windows_msvc_runtime", lambda: [])
        monkeypatch.setattr(embeddings_mod, "_windows_x86_64_missing_cpu_flags", lambda: [])
        monkeypatch.delenv(embeddings_mod._LIB_PATH_ENV, raising=False)
        _install_recording_llama_cpp(monkeypatch, tmp_path)
        embeddings_mod._load_llama_class.cache_clear()
        try:
            # Reaches the import; the point is only that the runtime gate did not
            # short-circuit it. The stand-in package records the directory the
            # seam carried into the import; the environment is never written.
            embeddings_mod._load_llama_class()
            assert sys.modules["llama_cpp"].SEAM_AT_IMPORT == str(libs)
            assert sys.modules["llama_cpp"].ENV_AT_IMPORT is None
            assert embeddings_mod._LIB_PATH_ENV not in os.environ
        finally:
            embeddings_mod._load_llama_class.cache_clear()


def _load_bundled_windows_llama(monkeypatch, vendor: Path, cpu_probe):
    monkeypatch.setattr(embeddings_mod, "_VENDOR_DIR", vendor)
    monkeypatch.setattr(embeddings_mod, "_platform_libs_dirname", lambda: "win_amd64")
    monkeypatch.setattr(embeddings_mod, "_missing_windows_msvc_runtime", lambda: [])
    # ``raising=False``: with the fix reverted (prove.py) there is no reader to replace,
    # and the loader's unguarded import is what the caller's assertion must catch.
    monkeypatch.setattr(
        embeddings_mod, "_windows_x86_64_missing_cpu_flags", cpu_probe, raising=False
    )
    monkeypatch.setattr(sys, "path", list(sys.path))
    embeddings_mod._load_llama_class.cache_clear()
    try:
        return embeddings_mod._load_llama_class()
    finally:
        embeddings_mod._load_llama_class.cache_clear()


class TestBundledWindowsX86CpuGate:
    """The ``win_amd64`` DLLs are built for the same AVX2 baseline as the Linux x86-64 libs.

    On a CPU without it the first such instruction ends the gateway with
    ``STATUS_ILLEGAL_INSTRUCTION``, which no ``except`` catches, so the loader asks
    ``IsProcessorFeaturePresent`` first. The real ``kernel32`` call runs only on Windows.
    """

    def test_the_reader_names_each_feature_kernel32_reports_absent(self, monkeypatch) -> None:
        asked: list[int] = []

        def is_present(feature: int) -> int:
            asked.append(feature)
            return int(feature != 40)  # PF_AVX2_INSTRUCTIONS_AVAILABLE

        kernel32 = SimpleNamespace(IsProcessorFeaturePresent=is_present)
        monkeypatch.setattr("kiro_crew.embeddings.sys.platform", "win32")
        monkeypatch.setattr(embeddings_mod.ctypes, "WinDLL", lambda name: kernel32, raising=False)
        assert embeddings_mod._windows_x86_64_missing_cpu_flags() == ["avx2"]
        assert sorted(asked) == [13, 36, 39, 40]

    def test_the_reader_is_unknown_when_kernel32_cannot_be_asked(self, monkeypatch) -> None:
        monkeypatch.setattr("kiro_crew.embeddings.sys.platform", "linux")
        assert embeddings_mod._windows_x86_64_missing_cpu_flags() is None

        def _fail(name):
            raise OSError("[WinError 126] The specified module could not be found")

        monkeypatch.setattr("kiro_crew.embeddings.sys.platform", "win32")
        monkeypatch.setattr(embeddings_mod.ctypes, "WinDLL", _fail, raising=False)
        assert embeddings_mod._windows_x86_64_missing_cpu_flags() is None

    @pytest.mark.skipif(
        _platform_libs_dirname() != "win_amd64",
        reason="the real kernel32 call runs only on Windows x64",
    )
    def test_the_real_reader_answers_on_windows(self) -> None:
        """The one unstubbed call: a wrong DLL, function or id would refuse every Windows host."""
        missing = embeddings_mod._windows_x86_64_missing_cpu_flags()
        assert isinstance(missing, list)
        assert "sse3" not in missing

    @pytest.mark.parametrize(
        ("missing", "logged"),
        [(["avx2"], "this host is missing avx2."), (None, "Cannot verify CPU compatibility")],
    )
    def test_a_cpu_it_cannot_vouch_for_is_refused_before_the_import(
        self, tmp_path: Path, monkeypatch, caplog, missing, logged
    ) -> None:
        monkeypatch.delenv(embeddings_mod._LIB_PATH_ENV, raising=False)
        _stub_libs(tmp_path, "win_amd64")
        _install_recording_llama_cpp(monkeypatch, tmp_path)

        with caplog.at_level("WARNING", logger=embeddings_mod.__name__):
            assert _load_bundled_windows_llama(monkeypatch, tmp_path, lambda: missing) is None

        # This thread's records on the loader's logger only: caplog takes every logger's
        # records from every thread, so a shared pool's queue-wait warning, or an earlier
        # test's embedding thread, can land here (testing-conventions.md, K25).
        me = threading.get_ident()
        warnings = [
            r.getMessage()
            for r in caplog.records
            if r.name == embeddings_mod.__name__ and r.thread == me and r.levelno >= logging.WARNING
        ]
        assert len(warnings) == 1
        assert logged in warnings[0]
        assert "keyword search" in warnings[0]
        assert "llama_cpp" not in sys.modules

    def test_operator_override_bypasses_the_bundled_cpu_gate(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        _stub_libs(tmp_path, "win_amd64")
        override = tmp_path / "operator-libs"
        override.mkdir()
        monkeypatch.setenv(embeddings_mod._LIB_PATH_ENV, str(override))
        fake_llama_cpp = ModuleType("llama_cpp")
        expected = object()
        setattr(fake_llama_cpp, "Llama", expected)
        monkeypatch.setitem(sys.modules, "llama_cpp", fake_llama_cpp)

        def unexpected_cpu_probe():
            raise AssertionError("operator runtime must not use the bundled CPU gate")

        assert _load_bundled_windows_llama(monkeypatch, tmp_path, unexpected_cpu_probe) is expected


_CTYPES_EXTENSIONS = (
    Path(embeddings_mod.__file__).parent / "_vendor" / "llama_cpp" / "_ctypes_extensions.py"
)


def _names_the_vendored_loader_tries(plat: str) -> list[str]:
    """Drive the real ``load_shared_library`` as on *plat*, with nothing loaded.

    A private copy of the module gets its own ``sys``, ``os`` and ``ctypes``
    stand-ins, so neither the real platform, ``PATH`` nor the DLL search path
    changes, and every candidate the base path yields reports missing.
    """
    spec = importlib.util.spec_from_file_location("_kc_ctypes_extensions_probe", _CTYPES_EXTENSIONS)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    tried: list[str] = []
    loads: list[tuple] = []
    os_calls: list[str] = []

    class _Os:
        environ = {"PATH": ""}
        path = os.path
        pathsep = os.pathsep

        def __getattr__(self, name: str):
            # The win32 DLL search-path calls: recorded, never made.
            return lambda *args: os_calls.append(name)

    class _Candidate:
        def __init__(self, name: str) -> None:
            self.name = name

        def exists(self) -> bool:
            tried.append(self.name)
            return False

    class _Base:
        def __truediv__(self, name: str) -> _Candidate:
            return _Candidate(name)

        def __str__(self) -> str:
            return "kc-probe-base"

    module.sys = SimpleNamespace(platform=plat, version_info=sys.version_info)
    module.os = _Os()
    module.ctypes = SimpleNamespace(CDLL=lambda *a, **k: loads.append(a), RTLD_GLOBAL=0)
    with pytest.raises(FileNotFoundError):
        module.load_shared_library("llama", _Base())
    assert loads == []
    assert bool(os_calls) == (plat == "win32")
    return tried


class TestLoaderLibNames:
    """The walker checks the names the vendored loader opens on this platform, no others."""

    @pytest.mark.parametrize("plat", ["linux", "darwin", "win32"])
    def test_each_row_is_what_the_vendored_loader_tries(self, plat: str) -> None:
        from kiro_crew import embeddings_lib_path_gate

        rows = embeddings_lib_path_gate._LOADER_LIB_NAMES

        assert list(rows[plat]) == _names_the_vendored_loader_tries(plat)

    def test_rows_are_the_platforms_with_a_bundled_runtime(self) -> None:
        from kiro_crew import embeddings_lib_path_gate

        assert set(embeddings_lib_path_gate._LOADER_LIB_NAMES) == {"linux", "darwin", "win32"}
