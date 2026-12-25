"""The allowed-apps identity check at every place a tool call asks the policy.

``tools.dispatch_tool`` builds one verifier per call (``service.anchor_verifier``) and
hands it to every ``policy.check_app`` it makes: the resolved target, the launch probe,
the resolved launch identity, the launched window and the ``computer_list_apps`` filter.
These tests drive the real dispatcher over the shipped fake with the built-in Windows
driver's check, and over the downloaded driver on Windows and Linux and the macOS
driver, whose answers differ on purpose.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping

import pytest
from computer_use_identity_helpers import (
    DOWNLOADED_EDGE,
    INSTALLED_EDGE,
    SYSTEM32,
    stage_program_files,
)

from kiro_crew.computer_use import app_identity, apps_windows
from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import cli as cu_cli
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import policy
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import tools
from kiro_crew.computer_use import windows_ffi as ffi
from kiro_crew.computer_use.app_identity import (
    ANCHOR_IMAGE_PATH,
    REASON_DOWNLOADED_DRIVER,
)
from kiro_crew.computer_use.driver_runtime.backend import CuaBackend
from kiro_crew.computer_use.driver_runtime.pin import OS_LINUX, OS_WINDOWS
from kiro_crew.computer_use.macos_driver import MacOSBackend
from kiro_crew.computer_use.types import (
    ANCHOR_LAUNCH_TARGET,
    PLATFORM_WINDOWS,
    TOOL_GET_STATE,
    TOOL_LAUNCH_APP,
    TOOL_LIST_APPS,
    TOOL_LIST_WINDOWS,
    AppRef,
    PolicyConfig,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend
from kiro_crew.testing.fake_computer_use import FAKE_DRAW_APP, FakeComputerUseBackend

# The backend registry is process-wide, so these tests must not run beside another test
# that swaps it.
pytestmark = pytest.mark.xdist_group("computer_use_launch")

_SESSION = "cli_chat"
_SRC = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"
_NOT_INSTALLED = "is not installed for all users"


class _BuiltInWindowsFake(FakeComputerUseBackend):
    """The shipped fake, answering the identity check as the built-in Windows driver does."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[AppRef] = []

    def verify_anchor(self, app: AppRef) -> "str | None":
        self.asked.append(app)
        return WindowsBackend().verify_anchor(app)


@pytest.fixture
def keystone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Write the keystone with the given app lists, the primary enable on."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))

    def write(allowed: "tuple[str, ...]" = (), denied: "tuple[str, ...]" = ()) -> None:
        body = {"enabled": True, "allowed_apps": list(allowed), "extra_denied_apps": list(denied)}
        (tmp_path / "computer_use.json").write_text(json.dumps(body), encoding="utf-8")

    write()
    return write


@pytest.fixture
def register(keystone):
    """Register a backend process-wide for the dispatcher, and restore the default after."""

    def put(backend: cu_backend.ComputerUseBackend) -> cu_backend.ComputerUseBackend:
        cu_backend.register_computer_use_backend(lambda: backend)
        cu_backend.reset_shared_backend()
        cu_service.reset_shared_service()
        cu_index.reset_shared_index()
        return backend

    try:
        yield put
    finally:
        cu_backend.register_computer_use_backend(None)
        cu_backend.reset_shared_backend()
        cu_service.reset_shared_service()
        cu_index.reset_shared_index()


def _windows_refs(monkeypatch, *windows: "tuple[str, int, str]") -> tuple[AppRef, ...]:
    """Refs the built-in driver lists for ``(program file, pid, title)`` windows."""
    monkeypatch.setattr(apps_windows.enable_state, "dashboard_bot_name", lambda: "")
    monkeypatch.setattr(
        ffi,
        "window_list",
        lambda: [
            ffi.WindowInfo(
                hwnd=0x100 + i,
                root_hwnd=0x100 + i,
                pid=pid,
                title=title,
                class_name="Cls",
                exe_name=image.rsplit("\\", 1)[-1],
                bounds=(0.0, 0.0, 100.0, 100.0),
                image_path=image,
            )
            for i, (image, pid, title) in enumerate(windows)
        ],
    )
    return apps_windows.list_apps()


def _call(tool: str, args: "Mapping[str, Any]") -> str:
    return tools.dispatch_tool(tool, dict(args), session_key=_SESSION)


class TestEveryPolicyCallAsksTheVerifier:
    def test_every_check_app_call_passes_the_anchor_verifier(self) -> None:
        """Every ``check_app`` call in the package hands over the dispatch's verifier."""
        calls: list[str] = []
        for path in sorted(_SRC.rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            if "check_app" not in source:
                # No call can name it, so the parse is skipped.
                continue
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if name != "check_app":
                    continue
                where = f"{path.relative_to(_SRC)}:{node.lineno}"
                calls.append(where)
                keywords = {kw.arg for kw in node.keywords}
                assert "verify_anchor" in keywords, f"{where} calls check_app without a verifier"
        assert len(calls) >= 5, calls


class TestTheBuiltInWindowsDriver:
    def test_get_state_refuses_an_allowed_name_outside_a_protected_root(
        self, monkeypatch, keystone, register
    ) -> None:
        stage_program_files(monkeypatch)
        fake = register(_BuiltInWindowsFake())
        fake.apps = _windows_refs(monkeypatch, (DOWNLOADED_EDGE, 1001, "New tab"))
        keystone(allowed=("msedge",))
        reply = _call(TOOL_GET_STATE, {"app": "msedge"})
        assert _NOT_INSTALLED in reply
        assert not any(name == "snapshot" for name, _ in fake.calls)

    def test_list_apps_omits_a_same_named_program_outside_a_protected_root(
        self, monkeypatch, keystone, register
    ) -> None:
        stage_program_files(monkeypatch)
        fake = register(_BuiltInWindowsFake())
        fake.apps = _windows_refs(
            monkeypatch, (DOWNLOADED_EDGE, 1001, "Copy"), (INSTALLED_EDGE, 2002, "Installed")
        )
        keystone(allowed=("msedge",))
        reply = _call(TOOL_LIST_APPS, {})
        assert "pid 2002" in reply
        assert "pid 1001" not in reply
        # With an empty list both are listed, unchanged.
        keystone()
        reply = _call(TOOL_LIST_APPS, {})
        assert "pid 2002" in reply and "pid 1001" in reply

    def test_list_windows_keeps_the_windows_an_allowed_entry_covers(
        self, monkeypatch, keystone, register
    ) -> None:
        """Each window is checked with the verifier, as ``computer_list_apps`` checks
        it: without it every window of an anchored app is refused as unchecked."""
        stage_program_files(monkeypatch)
        fake = register(_BuiltInWindowsFake())
        installed, second = _windows_refs(
            monkeypatch, (INSTALLED_EDGE, 2002, "Installed"), (INSTALLED_EDGE, 2002, "Second")
        )
        fake.apps = (installed,)
        fake.extra_windows = {installed.key: (second,)}
        keystone(allowed=("msedge",))
        reply = _call(TOOL_LIST_WINDOWS, {"app": "msedge"})
        assert f'window_id {installed.window_id} "Installed"' in reply, reply
        assert f'window_id {second.window_id} "Second"' in reply, reply

    def test_launch_probes_ask_the_anchor_verifier(self, monkeypatch, keystone, register) -> None:
        stage_program_files(monkeypatch)
        fake = register(_BuiltInWindowsFake())
        (paint,) = _windows_refs(monkeypatch, (SYSTEM32 + "\\mspaint.exe", 3003, "Untitled"))
        fake.apps = ()
        fake.launchable = (paint,)
        fake.trees[paint.key] = fake.trees[FAKE_DRAW_APP.key]
        keystone(allowed=("mspaint",))
        _call(TOOL_LAUNCH_APP, {"app": "mspaint"})
        assert [(a.anchor, a.name) for a in fake.asked] == [
            (ANCHOR_LAUNCH_TARGET, "mspaint"),
            (ANCHOR_LAUNCH_TARGET, "mspaint"),
            (ANCHOR_IMAGE_PATH, "mspaint"),
        ]
        assert paint in fake.apps

    def test_a_launch_probe_the_verifier_refuses_starts_nothing(
        self, monkeypatch, keystone, register
    ) -> None:
        stage_program_files(monkeypatch, elevated=True)
        fake = register(_BuiltInWindowsFake())
        (paint,) = _windows_refs(monkeypatch, (SYSTEM32 + "\\mspaint.exe", 3003, "Untitled"))
        fake.apps = ()
        fake.launchable = (paint,)
        keystone(allowed=("mspaint",))
        reply = _call(TOOL_LAUNCH_APP, {"app": "mspaint"})
        assert "administrator rights" in reply
        assert not any(name == "launch_app" for name, _ in fake.calls)

    def test_launched_window_is_checked_on_its_program_file(
        self, monkeypatch, keystone, register
    ) -> None:
        stage_program_files(monkeypatch)
        fake = register(_BuiltInWindowsFake())
        (copy,) = _windows_refs(monkeypatch, (DOWNLOADED_EDGE, 1001, "New tab"))
        fake.apps = ()
        fake.launchable = (copy,)
        keystone(allowed=("msedge",))
        reply = _call(TOOL_LAUNCH_APP, {"app": "msedge"})
        assert _NOT_INSTALLED in reply
        assert copy not in fake.apps

    def test_launch_with_a_same_named_program_outside_the_roots_never_drives_it(
        self, monkeypatch, keystone, register
    ) -> None:
        """Resolution still takes the first window by name; that window is then refused."""
        stage_program_files(monkeypatch)
        fake = register(_BuiltInWindowsFake())
        copy, installed = _windows_refs(
            monkeypatch, (DOWNLOADED_EDGE, 1001, "Copy"), (INSTALLED_EDGE, 2002, "Installed")
        )
        fake.apps = (copy,)
        fake.launchable = (installed,)
        keystone(allowed=("msedge",))
        launch = _call(TOOL_LAUNCH_APP, {"app": "msedge"})
        # That window is refused, so the launch gets the refusal any verb gives for it.
        assert launch == _call(TOOL_GET_STATE, {"app": "msedge"})
        assert _NOT_INSTALLED in launch
        fake.apps = (copy, installed)
        assert _NOT_INSTALLED in _call(TOOL_GET_STATE, {"app": "msedge"})
        assert not any(name == "snapshot" for name, _ in fake.calls)

    def test_cli_call_refuses_an_allowed_name_outside_a_protected_root(
        self, monkeypatch, keystone, register
    ) -> None:
        stage_program_files(monkeypatch)
        fake = register(_BuiltInWindowsFake())
        fake.apps = _windows_refs(monkeypatch, (DOWNLOADED_EDGE, 1001, "New tab"))
        keystone(allowed=("msedge",))
        (reply,) = cu_cli.run_calls([(TOOL_GET_STATE, {"app": "msedge"})])
        assert _NOT_INSTALLED in reply

    def test_the_anchor_check_runs_once_per_program_file_per_call(
        self, monkeypatch, keystone, register
    ) -> None:
        stage_program_files(monkeypatch)
        fake = register(_BuiltInWindowsFake())
        fake.apps = _windows_refs(
            monkeypatch,
            (DOWNLOADED_EDGE, 1001, "One"),
            (DOWNLOADED_EDGE, 1002, "Two"),
            (DOWNLOADED_EDGE, 1003, "Three"),
            (INSTALLED_EDGE, 2002, "Installed"),
        )
        keystone(allowed=("msedge",))
        _call(TOOL_LIST_APPS, {})
        assert [a.image_path for a in fake.asked] == [DOWNLOADED_EDGE, INSTALLED_EDGE]
        # A later call judges the files again rather than reusing this call's answers.
        _call(TOOL_LIST_APPS, {})
        assert len(fake.asked) == 4


class _Supervisor:
    """The downloaded driver's process, answering ``list_windows`` from a script."""

    generation = 1

    def __init__(self, windows: "list[dict[str, Any]]") -> None:
        self.windows = windows
        self.calls: list[str] = []

    def ensure(self) -> None:
        return None

    def available_tools(self) -> frozenset[str]:
        return frozenset()

    def call(self, tool: str, args: Mapping[str, Any], *, timeout: float, idempotent: bool = False):
        self.calls.append(tool)
        if tool == "list_windows":
            return {"structuredContent": {"windows": self.windows}}
        return {"content": [{"type": "text", "text": "ok"}]}


def _downloaded_driver(
    os_id: str, app_name: str, launched: "list[str] | None" = None
) -> CuaBackend:
    record = launched if launched is not None else []
    supervisor = _Supervisor(
        [{"pid": 77, "window_id": 5, "app_name": app_name, "title": "Window", "bounds": None}]
    )
    return CuaBackend(
        supervisor=supervisor,  # type: ignore[arg-type]
        home="/nonexistent-home",
        os_id=os_id,
        session=lambda: SimpleNamespace(supported=True, limitations=(), detail=""),  # type: ignore[arg-type,return-value]
        launcher={
            "resolve": lambda query: record.append(f"resolve:{query}") or query,
            "identity": lambda target: record.append(f"identity:{target}") or None,
            "spawn": lambda target: record.append(f"spawn:{target}"),
        },
    )


def test_a_program_in_a_macos_bundle_is_audited_and_listed_by_its_name(
    monkeypatch, keystone, register
) -> None:
    """The id of its ``.bundle`` reaches a deny entry, and no audit row or list line."""
    fake = register(FakeComputerUseBackend())
    fake.apps = (AppRef("helperd", 11, window_id=111, program_bundle_id="org.example.other"),)
    audited: list[tuple[str, str]] = []
    real = tools.gate.require_computer_use

    def spy(action: str, **kwargs: Any) -> "str | None":
        audited.append((kwargs["app_bundle_id"], kwargs["app_display_name"]))
        return real(action, **kwargs)

    monkeypatch.setattr(tools.gate, "require_computer_use", spy)
    _call(TOOL_GET_STATE, {"app": "helperd"})
    assert audited == [("", "helperd")]
    assert "- helperd [pid 11]" in _call(TOOL_LIST_APPS, {})
    keystone(denied=("org.example.other",))
    assert "added to the blocked list by the operator" in _call(TOOL_GET_STATE, {"app": "helperd"})
    assert "pid 11" not in _call(TOOL_LIST_APPS, {})


def _listed_and_checked(backend: cu_backend.ComputerUseBackend, cfg: PolicyConfig) -> list:
    svc = cu_service.ComputerUseService(backend=backend)
    verify = svc.anchor_verifier()
    return [policy.check_app(ref, cfg, verify_anchor=verify) for ref in svc.list_apps()]


class TestOtherDrivers:
    def test_downloaded_driver_on_windows_cannot_satisfy_allowed_apps(self) -> None:
        backend = _downloaded_driver(OS_WINDOWS, "msedge")
        (refusal,) = _listed_and_checked(backend, PolicyConfig(allowed_apps=("msedge",)))
        assert refusal is not None
        assert REASON_DOWNLOADED_DRIVER in refusal
        # With an empty list nothing changes.
        assert _listed_and_checked(backend, PolicyConfig()) == [None]

    def test_downloaded_driver_on_windows_starts_nothing_under_allowed_apps(
        self, keystone, register
    ) -> None:
        launched: list[str] = []
        register(_downloaded_driver(OS_WINDOWS, "explorer", launched))
        keystone(allowed=("msedge",))
        reply = _call(TOOL_LAUNCH_APP, {"app": "msedge"})
        assert REASON_DOWNLOADED_DRIVER in reply
        assert launched == []

    def test_a_windows_driver_that_did_not_load_names_its_own_reason_under_allowed_apps(
        self, keystone, register
    ) -> None:
        """The launch probe's refusal names the load failure, not another driver's remedy.

        When the built-in Windows driver fails to import, the backend is an
        ``UnsupportedBackend`` for Windows. Its launch answer under a non-empty list must
        name the same cause as every other verb, never the downloaded driver.
        """
        register(cu_backend.UnsupportedBackend(PLATFORM_WINDOWS, cu_backend.WINDOWS_REASON))
        keystone(allowed=("notepad",))
        reply = _call(TOOL_LAUNCH_APP, {"app": "notepad"})
        assert cu_backend.WINDOWS_REASON in reply
        assert "downloaded driver" not in reply
        keystone()
        assert cu_backend.WINDOWS_REASON in _call(TOOL_LAUNCH_APP, {"app": "notepad"})

    def test_downloaded_driver_on_linux_still_matches_names(self) -> None:
        """Pinned until the native Linux driver reads a program's identity."""
        backend = _downloaded_driver(OS_LINUX, "gnome-calculator")
        allow = PolicyConfig(allowed_apps=("gnome-calculator",))
        assert _listed_and_checked(backend, allow) == [None]

    def test_macos_allowed_apps_still_match_bundle_id_and_name(self) -> None:
        """Pinned until the macOS driver anchors a ref on its code signature."""
        verify = app_identity.dispatch_verifier(MacOSBackend().verify_anchor)
        ref = AppRef(name="Preview", pid=9, bundle_id="com.apple.Preview")
        for entry in ("com.apple.Preview", "Preview"):
            cfg = PolicyConfig(allowed_apps=(entry,))
            assert policy.check_app(ref, cfg, verify_anchor=verify) is None
