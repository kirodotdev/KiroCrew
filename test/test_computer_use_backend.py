"""Computer use — the backend seam contract (ABC + registry + one platform branch).

Everything here runs on every CI shard, including the Linux and Windows ones,
because the whole point of the seam is that no native framework is loaded until
:func:`select_default_backend` is actually called — and the Windows / Linux
degradation paths are exercised by flipping a ``platform_compat`` flag rather than
by needing that OS.

The headline tripwire is ``test_ci_never_selects_a_native_backend``: the suite-wide
autouse fixture in ``conftest.py`` must keep ``get_shared_backend()`` on the fake,
so no test anywhere can capture a real window or touch a real application.
"""

from __future__ import annotations

import json
import threading

import pytest

from kiro_crew import platform_compat
from kiro_crew.computer_use import backend as backend_mod
from kiro_crew.computer_use import index as index_mod
from kiro_crew.computer_use.backend import (
    UNKNOWN_PLATFORM_REASON,
    ComputerUseBackend,
    UnsupportedBackend,
    get_shared_backend,
    platform_id_for_current_os,
    register_computer_use_backend,
    reset_shared_backend,
    select_default_backend,
    unsupported_snapshot,
)
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.computer_use.types import (
    PERMISSION_UNSUPPORTED,
    PLATFORM_FAKE,
    PLATFORM_LINUX,
    PLATFORM_MACOS,
    PLATFORM_UNSUPPORTED,
    PLATFORM_WINDOWS,
    AppRef,
    ClickRequest,
    DragRequest,
    ElementRec,
    SnapshotRequest,
)
from kiro_crew.config import loader as config_loader
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP, FakeComputerUseBackend

# Every abstract method a driver must implement, as (name, args) pairs the
# ``UnsupportedBackend`` uniformity test drives.
_APP = AppRef(name="Probe", pid=1, bundle_id="dev.kirocrew.probe")
_REC = ElementRec(index=0, role="AXButton")
_DRIVER_CALLS = (
    ("list_apps", ()),
    ("resolve_app", ("Probe",)),
    ("list_windows", (_APP,)),
    ("snapshot", (_APP, SnapshotRequest())),
    ("click", (_APP, _REC, ClickRequest())),
    ("drag", (_APP, DragRequest(start=(10.0, 20.0), end=(30.0, 40.0)))),
    ("type_text", (_APP, _REC, "hello")),
    ("press_key", (_APP, _REC, "cmd+s")),
    ("set_value", (_APP, _REC, "value")),
    ("scroll", (_APP, _REC, "down", 1.0)),
    ("perform_action", (_APP, _REC, "AXPress")),
)


@pytest.fixture
def restore_registry():
    """Restore the suite-wide fake registration after a test overrides it.

    The module-scoped autouse fixture in ``conftest.py`` installs the fake once per
    module; a test that swaps it must put it back, or every later test in the same
    module silently runs against a different backend.
    """
    yield
    register_computer_use_backend(FakeComputerUseBackend)
    reset_shared_backend()


# The CI tripwire
def test_ci_never_selects_a_native_backend():
    """No test anywhere may reach a real accessibility API.

    Two independent mechanisms keep CI off the native path; this asserts the first
    (the suite-wide fake registration). The second is structural — no module-scope
    ``CDLL`` in the package — and is asserted in ``test_computer_use_unsupported.py``.
    """
    assert get_shared_backend().platform_id == PLATFORM_FAKE


def test_package_import_is_side_effect_free():
    """Importing the package must not build a backend or a snapshot index.

    A module-scope construction would load a native framework on every machine that
    merely imports ``kiro_crew``, breaking collection on the Linux fleet.
    """
    assert backend_mod._shared_backend is None or isinstance(
        backend_mod._shared_backend, ComputerUseBackend
    )
    # The registry's own state is a plain module global, never eagerly populated by
    # an import: only get_shared_backend() may construct.
    reset_shared_backend()
    assert backend_mod._shared_backend is None
    assert index_mod._shared_index is None


# Registry semantics
class TestRegistry:
    def test_register_overrides_and_none_restores(self, restore_registry):
        sentinel = UnsupportedBackend("sentinel", "probe")
        register_computer_use_backend(lambda: sentinel)
        reset_shared_backend()
        assert get_shared_backend() is sentinel
        # ``None`` restores the PLATFORM default (not the fake) — which is why the
        # fixture re-registers the fake afterwards.
        register_computer_use_backend(None)
        reset_shared_backend()
        assert get_shared_backend() is not sentinel

    def test_get_shared_backend_is_a_singleton(self):
        assert get_shared_backend() is get_shared_backend()

    def test_singleton_is_stable_under_concurrent_access(self, restore_registry):
        """One instance per process, even when threads race for it.

        Load-bearing rather than cosmetic: a driver holds cached framework handles
        and an event source, and the MCP loop dispatches on a worker thread while
        the main thread reads stdin.
        """
        built: list[int] = []

        def _factory():
            built.append(1)
            return FakeComputerUseBackend()

        register_computer_use_backend(_factory)
        reset_shared_backend()
        seen: list[ComputerUseBackend] = []
        barrier = threading.Barrier(8)

        def _worker():
            barrier.wait()
            seen.append(get_shared_backend())

        threads = [threading.Thread(target=_worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert len(built) == 1
        assert len({id(instance) for instance in seen}) == 1

    def test_reset_closes_the_previous_backend(self, restore_registry):
        instance = FakeComputerUseBackend()
        register_computer_use_backend(lambda: instance)
        reset_shared_backend()
        assert get_shared_backend() is instance
        reset_shared_backend()
        assert instance.closed is True

    def test_reset_drops_the_snapshot_index(self, restore_registry):
        """Dropping the cache is CORRECTNESS, not housekeeping.

        Element indices are only meaningful against the walk that produced them, so
        a new backend inheriting the previous one's snapshots could resolve an index
        to a completely different element.
        """
        fake = get_shared_backend()
        result = fake.snapshot(FAKE_FILES_APP, SnapshotRequest(want_image=False))
        assert result.snapshot is not None
        index_mod.get_shared_index().put(result.snapshot, session_key="dashboard:main")
        assert len(index_mod.get_shared_index()) == 1
        reset_shared_backend()
        # EVERY session's entries, not just one: a backend swap invalidates indices
        # for all surfaces, because the walk that produced them is gone.
        assert len(index_mod.get_shared_index()) == 0

    def test_close_failure_does_not_block_the_swap(self, restore_registry):
        """A driver that cannot release its handles must not pin itself in place.

        Leaving the old instance installed would be worse than leaking whatever it
        held.
        """

        class _Stubborn(FakeComputerUseBackend):
            def close(self) -> None:
                raise OSError("handle stuck")

        stubborn = _Stubborn()
        register_computer_use_backend(lambda: stubborn)
        reset_shared_backend()
        assert get_shared_backend() is stubborn
        reset_shared_backend()  # must not raise
        register_computer_use_backend(FakeComputerUseBackend)
        reset_shared_backend()
        assert get_shared_backend() is not stubborn


# The ABC payoff
class TestAbcContract:
    def test_incomplete_subclass_cannot_be_instantiated(self):
        """The reason the seam is an ``abc.ABC`` and not a duck-typed protocol.

        A half-written driver fails LOUDLY at construction rather than at the first
        tool call — which, for a security-relevant method like the secure-subrole
        read, would mean discovering the gap in production.
        """

        class _Half(ComputerUseBackend):
            @property
            def platform_id(self) -> str:
                return "half"

        with pytest.raises(TypeError):
            _Half()  # type: ignore[abstract]

    def test_every_abstract_method_is_declared(self):
        # A method missing from ``__abstractmethods__`` is a method a driver can
        # silently forget.
        expected = {
            "platform_id",
            "status",
            "probe_permissions",
            "list_apps",
            "resolve_app",
            "list_windows",
            "resolve_window",
            "launch_app",
            "snapshot",
            "click",
            "drag",
            "type_text",
            "press_key",
            "set_value",
            "scroll",
            "perform_action",
            "close",
        }
        assert set(ComputerUseBackend.__abstractmethods__) == expected

    def test_fake_backend_satisfies_the_contract(self):
        # The shipped fake must stay a complete implementation: it is the reference
        # the whole suite runs against.
        assert isinstance(FakeComputerUseBackend(), ComputerUseBackend)


# UnsupportedBackend — uniform refusal, nothing raises
class TestUnsupportedBackend:
    @pytest.mark.parametrize("method,args", _DRIVER_CALLS, ids=[c[0] for c in _DRIVER_CALLS])
    def test_every_method_refuses_identically(self, method, args):
        driver = UnsupportedBackend("probeos", "no driver here")
        result = getattr(driver, method)(*args)
        assert result.ok is False
        # A coherent refusal naming the platform, NOT a traceback — the same posture
        # ``dashboard/handlers/terminal.py`` takes for the Windows PTY.
        assert "probeos" in result.text
        assert "no driver here" in result.text
        # The reason carries NO ``Error: `` prefix; the dispatch layer adds it once.
        assert not result.text.startswith("Error: ")

    def test_status_reports_unsupported_with_the_reason(self):
        driver = UnsupportedBackend("probeos", "no driver here")
        status = driver.status()
        assert status.supported is False
        assert status.platform_id == "probeos"
        assert status.reason == "no driver here"

    def test_permission_probe_reports_unsupported(self):
        probe = UnsupportedBackend("probeos", "x").probe_permissions()
        assert probe.accessibility == PERMISSION_UNSUPPORTED
        assert probe.screen_recording == PERMISSION_UNSUPPORTED

    def test_close_is_idempotent(self):
        driver = UnsupportedBackend("probeos", "x")
        driver.close()
        driver.close()

    def test_unsupported_snapshot_is_safe_by_construction(self):
        # A caller needing a ``Snapshot`` object must never hand-build one and leave
        # ``has_secure`` unset.
        snap = unsupported_snapshot(_APP)
        assert snap.elements == ()
        assert snap.has_secure is False
        assert snap.image_jpeg == b""
        assert snap.captured_at == 0.0


# select_default_backend — the ONLY platform branch
class TestPlatformSelection:
    @staticmethod
    def _pin(monkeypatch, *, macos=False, windows=False, linux=False):
        monkeypatch.setattr(platform_compat, "IS_MACOS", macos)
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
        monkeypatch.setattr(platform_compat, "IS_LINUX", linux)

    def test_windows_selection_on_any_runner(self, monkeypatch):
        """How the Windows path is tested on a Linux runner: flip one flag.

        The branch reads ``platform_compat.IS_*`` rather than ``sys.platform``
        precisely so this is possible.

        ``status().supported`` is deliberately NOT asserted here. Windows now has a
        read-path driver, so the answer depends on whether UI Automation actually
        loads on the host — which is exactly what ``status`` exists to report and
        cannot be true on a Linux runner. The selection is what this test owns; the
        driver's own behaviour is pinned in
        ``test_computer_use_windows_driver.py``.
        """
        self._pin(monkeypatch, windows=True)
        driver = select_default_backend()
        assert driver.platform_id == PLATFORM_WINDOWS

    @pytest.mark.parametrize("choice", ["auto", "native"])
    def test_linux_auto_and_native_select_the_built_in_driver(self, monkeypatch, choice):
        self._pin(monkeypatch, linux=True)
        monkeypatch.setattr(backend_mod, "_driver_choice", lambda: choice)
        driver = select_default_backend()
        assert isinstance(driver, LinuxBackend)
        assert driver.platform_id == PLATFORM_LINUX

    def test_an_unreadable_keystone_selects_the_built_in_linux_driver(self, monkeypatch):
        # An unusable keystone reads as auto, which is the built-in driver here too.
        self._pin(monkeypatch, linux=True)
        monkeypatch.setattr(backend_mod, "_driver_choice", lambda: None)
        assert isinstance(select_default_backend(), LinuxBackend)

    @pytest.mark.parametrize("flag", ["windows", "linux"])
    def test_auto_never_selects_the_upstream_driver(self, monkeypatch, flag):
        # Only ``driver: upstream`` reaches it; an install does not.
        from kiro_crew.computer_use.driver_runtime import install as install_mod
        from kiro_crew.computer_use.driver_runtime.backend import CuaBackend

        self._pin(monkeypatch, **{flag: True})
        monkeypatch.setattr(backend_mod, "_driver_choice", lambda: "auto")
        monkeypatch.setattr(
            install_mod,
            "install_state",
            lambda _h, **_k: install_mod.InstallState(installed=True, version="0.47.8"),
        )
        assert not isinstance(select_default_backend(), CuaBackend)

    def test_linux_upstream_still_selects_the_upstream_driver(self, monkeypatch):
        # The hatch: only an explicit ``driver: upstream`` keeps the open-source driver.
        from kiro_crew.computer_use.driver_runtime.backend import CuaBackend

        self._pin(monkeypatch, linux=True)
        monkeypatch.setattr(backend_mod, "_driver_choice", lambda: "upstream")
        driver = select_default_backend()
        assert isinstance(driver, CuaBackend)
        assert driver.platform_id == PLATFORM_LINUX

    def test_a_changed_driver_choice_reaches_the_shared_backend(
        self, monkeypatch, tmp_path, restore_registry
    ):
        """A hand edit of the keystone's ``driver`` applies on the next call, no restart."""
        from kiro_crew.computer_use.driver_runtime.backend import CuaBackend

        keystone = tmp_path / "computer_use.json"
        monkeypatch.setattr(config_loader, "computer_use_state_path", lambda: keystone)
        self._pin(monkeypatch, linux=True)
        register_computer_use_backend(None)
        reset_shared_backend()
        keystone.write_text(json.dumps({"driver": "native"}), encoding="utf-8")
        native = get_shared_backend()
        assert isinstance(native, LinuxBackend)
        assert native.platform_id == PLATFORM_LINUX
        keystone.write_text(json.dumps({"driver": "upstream"}), encoding="utf-8")
        upstream = get_shared_backend()
        assert isinstance(upstream, CuaBackend)
        # A keystone that cannot be read keeps the backend already built.
        keystone.write_text("{", encoding="utf-8")
        assert get_shared_backend() is upstream

    @pytest.mark.parametrize(
        "flag, choice, upstream",
        [
            ("windows", "auto", False),
            ("windows", "native", False),
            ("windows", "upstream", True),
            ("macos", "auto", False),
            ("macos", "native", False),
            # The upstream driver is not offered on macOS: refused, never built.
            ("macos", "upstream", False),
        ],
    )
    def test_driver_choice_per_platform(self, monkeypatch, flag, choice, upstream):
        from kiro_crew.computer_use.driver_runtime.backend import CuaBackend

        self._pin(monkeypatch, **{flag: True})
        monkeypatch.setattr(backend_mod, "_driver_choice", lambda: choice)
        assert isinstance(select_default_backend(), CuaBackend) is upstream

    def test_macos_upstream_is_refused_with_a_plain_reason(self, monkeypatch):
        self._pin(monkeypatch, macos=True)
        monkeypatch.setattr(backend_mod, "_driver_choice", lambda: "upstream")
        driver = select_default_backend()
        assert isinstance(driver, UnsupportedBackend)
        assert driver.platform_id == PLATFORM_MACOS
        assert driver.status().reason == backend_mod.MACOS_UPSTREAM_REASON
        assert "not offered on macOS" in driver.status().reason

    def test_unknown_platform_degrades(self, monkeypatch):
        self._pin(monkeypatch)
        driver = select_default_backend()
        assert driver.platform_id == PLATFORM_UNSUPPORTED
        assert driver.status().reason == UNKNOWN_PLATFORM_REASON

    def test_macos_driver_import_failure_degrades_instead_of_raising(self, monkeypatch):
        """A partial install must disable ONE capability, not crash the process.

        The import is deferred into this function, so a broken framework surfaces
        here — where it can be converted into a typed refusal — rather than at
        package import time on every machine.
        """
        import builtins

        real_import = builtins.__import__

        def _fail(name, *args, **kwargs):
            if name == "kiro_crew.computer_use.macos_driver":
                raise ImportError("ApplicationServices unavailable")
            return real_import(name, *args, **kwargs)

        self._pin(monkeypatch, macos=True)
        monkeypatch.setattr(builtins, "__import__", _fail)
        driver = select_default_backend()
        assert driver.platform_id == PLATFORM_MACOS
        assert driver.status().supported is False
        assert "ApplicationServices unavailable" in driver.status().reason

    @pytest.mark.parametrize(
        "flags,expected",
        [
            ({"macos": True}, PLATFORM_MACOS),
            ({"windows": True}, PLATFORM_WINDOWS),
            ({"linux": True}, PLATFORM_LINUX),
            ({}, PLATFORM_UNSUPPORTED),
        ],
    )
    def test_platform_id_for_current_os_needs_no_driver(self, monkeypatch, flags, expected):
        # The Settings row must render on any OS without importing a driver.
        self._pin(monkeypatch, **flags)
        assert platform_id_for_current_os() == expected

    def test_platform_flags_are_read_only_where_documented(self):
        """The platform BRANCH is centralized: exactly one module may select.

        ``backend.py`` owns backend SELECTION and is the only module allowed to read
        all three flags — it is the exhaustive branch. Every other reader is a local
        macOS-only bail-out that may read ``IS_MACOS`` and nothing else, because
        branching on ``IS_WINDOWS``/``IS_LINUX`` outside the selector would be a
        second, competing selector that a future refactor could make disagree with
        the first.

        The permitted bail-outs, each reached WITHOUT going through the selector:

        * ``macos_ffi_bind.py`` guards its framework load (raising
          ``ComputerUseUnsupported`` off macOS) — the one place a native load must be
          refused regardless of what the selector chose;
        * ``windows_ffi_com.py`` guards its library load the same way, and reads
          ``IS_WINDOWS`` for it. A native guard asks about its OWN platform, so the
          flag it may read is the one its libraries belong to — that is still a
          local bail-out rather than a competing selector, because it answers "can I
          load" and never "which backend should exist";
        * ``launch_windows.py`` guards its file-OWNER lookup, which calls ``advapi32``
          through ``ctypes.WinDLL``. Same shape as the two native guards above: it asks
          "can I make this call here", and answers ``None`` — "ownership unknown", which
          the caller treats as untrusted — rather than raising on a Linux CI runner where
          the module is imported but never used. It guards its launch ``STARTUPINFO`` the
          same way, a class only Windows' ``subprocess`` has;
        * ``windows_program_identity.py`` guards its program-path and gateway reads
          (``GetLongPathNameW``, ``IsWow64Process``, ``TokenElevation``) the same way,
          answering ``None`` off Windows, which every caller treats as unchecked;
        * ``windows_desktop.py`` guards its two reads, the session id through
          ``kernel32`` and the input desktop through ``user32``, each loaded with
          ``ctypes.WinDLL``. Same shape again: each answers ``None`` off Windows, "it
          cannot be read". An unread session id refuses rather than permits, and an
          unread input desktop refuses nothing, because it only names a cause;
        * ``desktop_peer.py`` guards its reads of a listener's user namespace, which
          only Linux has, and reads ``IS_LINUX`` for it: off Linux it answers ``""``,
          "nothing to refuse", since no other platform can nest a namespace below
          this one, and it never asks which backend should exist;
        * ``unix_listener.py`` guards the reads behind that answer, a socket's
          listener through the kernel's socket diagnostics and ``/proc``, and reads
          ``IS_LINUX`` for them: off Linux each answers ``None``, "it cannot be read";
        * ``windows_foreground.py`` guards its one ``user32`` read, the foreground
          window's root, the same way: it answers ``None`` off Windows, which turns
          the take report off;
        * ``permissions.py`` is a public probe a caller can reach WITHOUT loading a
          driver, so it must answer ``unsupported`` on its own;
        * ``overlay_proc.py`` / ``overlay_win_proc.py`` are Cursor Motion's two
          drawing children, each run as its own process that never builds a backend,
          so each guards its own native window the same way: the macOS child reads
          ``IS_MACOS`` and the Windows child reads ``IS_WINDOWS``, and either one
          writes a line and exits off its platform. The supervisor, ``overlay.py``,
          reads no flag: it asks :func:`platform_id_for_current_os`, so which child
          it spawns comes from the selector's own answer.

        An extra reader anywhere else fails here. Matched by AST attribute access,
        not substring: the driver docstrings NAME these flags to explain how the
        degradation path is tested, and prose must not trip a structural assertion.
        """
        import ast
        import inspect
        from pathlib import Path

        flags = {"IS_MACOS", "IS_WINDOWS", "IS_LINUX"}
        package_root = Path(inspect.getfile(backend_mod)).parent
        readers: dict[str, set[str]] = {}
        for path in sorted(package_root.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            found = {
                node.attr
                for node in ast.walk(tree)
                if isinstance(node, ast.Attribute) and node.attr in flags
            }
            found |= {
                alias.name
                for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom)
                for alias in node.names
                if alias.name in flags
            }
            if found:
                readers[path.name] = found
        # Modules allowed to read a platform flag directly. Each one guards a
        # NATIVE surface that must refuse rather than crash off its platform, which
        # is a different job from ``backend.py``'s selection branch.
        # ``macos_skylight.py`` is here for the sharpest version of that reason: it
        # dlopens a PRIVATE framework, so it has to answer "am I even on macOS"
        # before reporting a capability.
        # Maps each permitted bail-out to the ONE flag it may read: its own
        # platform's. A guard that read a second flag would be deciding which
        # platform this is, which is the selector's job.
        guards = {
            "macos_ffi_bind.py": {"IS_MACOS"},
            "macos_skylight.py": {"IS_MACOS"},
            "permissions.py": {"IS_MACOS"},
            "overlay_proc.py": {"IS_MACOS"},
            "overlay_win_proc.py": {"IS_WINDOWS"},
            "windows_ffi_com.py": {"IS_WINDOWS"},
            "launch_windows.py": {"IS_WINDOWS"},
            "windows_desktop.py": {"IS_WINDOWS"},
            "windows_foreground.py": {"IS_WINDOWS"},
            "windows_program_identity.py": {"IS_WINDOWS"},
            "windows_rights_by_open.py": {"IS_WINDOWS"},
            # A listener's user namespace exists only on Linux.
            "desktop_peer.py": {"IS_LINUX"},
            # So do the socket diagnostics and /proc reads that find that listener.
            "unix_listener.py": {"IS_LINUX"},
        }
        assert set(readers) <= {"backend.py"} | set(guards), readers
        # The selector must read all three (it is the exhaustive branch).
        assert readers.get("backend.py") == flags
        # Every other reader is a local "not my platform" bail-out, so its own
        # platform's flag is all it may read. Iterating the FOUND readers (not the
        # allowlist) keeps the rule applying to any new bail-out added above.
        for guard in sorted(set(readers) & set(guards)):
            assert readers[guard] <= guards[guard], (guard, readers[guard])
