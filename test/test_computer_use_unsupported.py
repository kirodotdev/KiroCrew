"""Computer use on an unsupported platform — import safety and clean refusals.

Two claims are asserted here, and they are what let this whole package ship in a
wheel that installs on Linux and Windows:

* **Import safety (structural).** Importing ANY module in the package — including
  ``macos_ffi`` — must succeed off macOS, because no ``CDLL`` / ``find_library``
  runs at module scope. This is the second of the two mechanisms that keep CI off
  the native path (the first is the suite-wide fake registration, pinned in
  ``test_computer_use_backend.py``).
* **Clean refusals.** With ``IS_MACOS`` monkeypatched False, every tool returns a
  coherent ``"Error: ..."`` string naming the platform instead of raising — the same
  posture ``dashboard/handlers/terminal.py`` takes for the Windows PTY.

The whole file runs on every shard: the platform is simulated by flipping
``platform_compat`` flags, never by needing that OS.
"""

from __future__ import annotations

import ast
import importlib
import inspect
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.computer_use import backend as backend_mod
from kiro_crew.computer_use import enable_state
from kiro_crew.computer_use import service as service_mod
from kiro_crew.computer_use import tools as tools_mod
from kiro_crew.computer_use.backend import (
    UNKNOWN_PLATFORM_REASON,
    UnsupportedBackend,
    register_computer_use_backend,
    reset_shared_backend,
    select_default_backend,
)
from kiro_crew.computer_use.types import (
    ALL_TOOLS,
    ERROR_PREFIX,
    PERMISSION_UNSUPPORTED,
    PLATFORM_LINUX,
    PLATFORM_UNSUPPORTED,
    STATE_KEY_ENABLED,
    ComputerUseUnsupported,
)
from kiro_crew.config import loader as config_loader
from kiro_crew.testing.fake_computer_use import FakeComputerUseBackend

_PACKAGE_ROOT = Path(inspect.getfile(backend_mod)).parent
# Every module in the package, by dotted name — enumerated from disk so a module
# added later is covered automatically rather than needing this list edited.
_MODULE_NAMES = tuple(
    f"kiro_crew.computer_use.{path.stem}"
    for path in sorted(_PACKAGE_ROOT.glob("*.py"))
    if path.stem != "__init__"
)


class TestImportSafety:
    @pytest.mark.parametrize("module_name", _MODULE_NAMES)
    def test_every_module_imports_on_any_platform(self, module_name):
        """Including ``macos_ffi``.

        ``import ctypes`` at module scope is fine (AUTOSDE's top-level-imports rule
        is about statements, not about LOADING a library); what must not happen is a
        module-scope ``CDLL``, which would fail — or worse, half-succeed — on a Linux
        runner and break collection of every test that transitively touches
        ``kiro_crew``.
        """
        assert importlib.import_module(module_name) is not None

    def test_no_module_scope_native_library_load(self):
        """The structural half of the CI guarantee, by AST.

        A behavioral test cannot prove this: on a macOS dev box a module-scope
        ``CDLL`` would succeed and nothing would fail until the Linux shard ran. So
        the assertion is that the CALL does not appear at module level at all.
        """
        loaders = {"CDLL", "find_library", "LoadLibrary", "PyDLL", "WinDLL"}
        offenders: list[str] = []
        for path in sorted(_PACKAGE_ROOT.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in tree.body:  # MODULE level only — inside a function is fine
                for inner in ast.walk(node):
                    if not isinstance(inner, ast.Call):
                        continue
                    func = inner.func
                    name = getattr(func, "attr", None) or getattr(func, "id", None)
                    if name in loaders and not isinstance(
                        node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                    ):
                        offenders.append(f"{path.name}:{inner.lineno} {name}")
        assert offenders == [], offenders

    def test_package_import_does_not_touch_the_filesystem_or_a_driver(self):
        # A side-effect-free import is what lets the dashboard render a Settings row
        # on a machine with no driver at all.
        source = (_PACKAGE_ROOT / "__init__.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        calls = [
            node
            for node in tree.body
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
        ]
        assert calls == []

    def test_macos_ffi_frameworks_refuse_off_macos(self, monkeypatch):
        """The load guard lives INSIDE the loader function, and it fails loudly.

        A typed ``ComputerUseUnsupported`` is what the backend converts into a
        refusal; a bare ``OSError`` from ``CDLL`` would escape as an internal error.
        """
        from kiro_crew.computer_use import macos_ffi

        monkeypatch.setattr(platform_compat, "IS_MACOS", False)
        monkeypatch.setattr(macos_ffi, "_libs", None)
        with pytest.raises(ComputerUseUnsupported):
            macos_ffi.frameworks()

    def test_package_contains_no_subprocess_spawn(self):
        """No spawn node in the package, with SIX audited exceptions.

        The in-process ImageIO capture replaced the only ``screencapture``
        shell-out, so nothing in the observation/input path shells out — and a
        reintroduced spawn (e.g. an ``osascript`` shortcut) would be an ungoverned
        shell plane inside the feature that exists to avoid one.

        ``overlay.py`` launches the Cursor Motion renderer, which MUST be a separate
        process: AppKit needs a main-thread run loop and the gateway's main thread is
        the asyncio loop. The spawn is pinned by
        ``test_overlay_spawn_is_a_fixed_module_launch`` below to a fixed
        ``platform_compat.isolated_python_argv("-m", <module>)`` with no shell,
        no agent-supplied argument, and no PATH lookup.

        ``launch_windows.py`` / ``launch_macos.py`` are ``computer_launch_app``'s
        whole purpose: opening an application IS creating a process, so the verb
        cannot exist without a spawn. What keeps the exemption narrow is that neither
        spawn takes an agent-supplied ARGV — the argument is a name resolved against
        an OS catalog and then verified — which the sibling tests here and in
        ``test_computer_use_launch.py`` pin structurally. Each also carries a
        ``BENIGN_SPAWNS`` entry in ``test_spawn_audit.py`` with the same reasoning.

        ``launch_linux.py`` is the same verb on Linux, under either driver. Its argv
        is the Exec line of a root-owned desktop entry, resolved to a root-owned
        program with every field code removed; the agent supplies only the name that
        selects the entry. ``test_computer_use_launch_linux.py`` pins that argv, and
        it carries the same ``BENIGN_SPAWNS`` entry.

        ``private_desktop.py`` starts the private desktop's X server, buses and apps,
        each under a process-group supervisor (``supervised_tree.spawn_supervised``).
        Its argv is built from fixed, root-owned programs, and an app's from the same
        vetted launch target; ``test_computer_use_private_desktop.py`` pins both, and
        its ``_spawn_tree`` carries a ``BENIGN_SPAWNS`` entry.

        ``ax_trust_probe.py`` reads the Accessibility grant in a new process when this
        one reads none, because this process keeps its first reading for its whole
        life. Its argv is fixed (pinned by
        ``test_the_accessibility_child_spawn_is_a_fixed_module_launch`` below), and its
        ``_spawn`` carries a ``BENIGN_SPAWNS`` entry.
        """
        # ``os.system`` / ``os.popen`` invoke a SHELL and are forbidden everywhere in
        # the package, exceptions included — there is no legitimate use for either.
        spawn_exempt = {
            "overlay.py",
            "launch_windows.py",
            "launch_macos.py",
            "launch_linux.py",
            "private_desktop.py",
            "ax_trust_probe.py",
        }
        offenders: list[str] = []
        for path in sorted(_PACKAGE_ROOT.glob("*.py")):
            source = path.read_text(encoding="utf-8")
            for token in ("os.system(", "os.popen(", "shell=True"):
                if token in source:
                    offenders.append(f"{path.name}: {token}")
            if path.name in spawn_exempt:
                continue
            for token in ("subprocess.", "create_subprocess_"):
                if token in source:
                    offenders.append(f"{path.name}: {token}")
        assert offenders == [], offenders

    def test_a_launch_spawn_interpolates_nothing_into_its_argv(self):
        """The launch spawns carry a resolved path/name and NOTHING else.

        The structural half of the launch verb's bound, and the reason the exemption
        above is narrow rather than a hole: a spawn that grew a second element — a
        document, a flag, a URL — would turn "open an application" into "run a
        program with attacker-chosen input", and because computer use is deliberately
        not governance-gated that input would also skip the
        ``BUILTIN_DENIED_RULES`` floor every ``bash`` call passes.

        Asserted on the SOURCE rather than by calling, because the danger is a future
        edit adding an argument, and a behavioural test would only catch it if someone
        also wrote a case for the new argument.
        """
        expected = {
            # Windows: the verified executable, alone.
            "launch_windows.py": "[executable],",
            # macOS: ``open -g -a <bundle>``. ``-a`` is what makes it an APPLICATION
            # launch; ``open <path>`` would open a document with its handler. ``behind`` is
            # ``-g`` or nothing, not caller input: it keeps the new app behind the user's
            # own, unless the person asked the live voice to open it.
            "launch_macos.py": '[_OPEN_BIN, *behind, "-a", bundle_path],',
        }
        macos = (_PACKAGE_ROOT / "launch_macos.py").read_text(encoding="utf-8")
        assert macos.count('behind = [] if structured.comes_forward() else ["-g"]\n') == 1
        for name, argv_literal in expected.items():
            source = (_PACKAGE_ROOT / name).read_text(encoding="utf-8")
            assert argv_literal in source, f"{name}: launch argv is no longer {argv_literal}"
            # One Popen per module, so the pinned literal cannot be the only one.
            assert source.count("subprocess.Popen(") == 1, name

    def test_overlay_spawn_is_a_fixed_module_launch(self):
        """The one permitted spawn carries nothing agent-supplied.

        Asserted structurally: the argv builder must be exactly
        ``platform_compat.isolated_python_argv("-P", "-m", self._module())``, and
        ``_module`` must answer one of the child module constants: the two cursors, one per
        platform, and the drawing child of ``annotation.py``. The only
        agent-influenced values in the whole overlay subsystem are numeric
        coordinates (and what is drawn), and they travel as JSON on the child's stdin; a spawn that
        started interpolating anything into its argv would be a new, unreviewed
        injection surface.
        """
        nodes = {
            name: list(ast.walk(ast.parse((_PACKAGE_ROOT / name).read_text(encoding="utf-8"))))
            for name in ("overlay.py", "annotation.py")
        }
        argvs = [
            ast.unparse(node.value)
            for node in nodes["overlay.py"]
            if isinstance(node, ast.Assign)
            and any(getattr(t, "id", None) == "argv" for t in node.targets)
        ]
        assert argvs == ["platform_compat.isolated_python_argv('-P', '-m', self._module())"]
        chosen = {
            name: {
                ast.unparse(answer.value)
                for node in found
                if isinstance(node, ast.FunctionDef) and node.name == "_module"
                for answer in ast.walk(node)
                if isinstance(answer, ast.Return) and answer.value is not None
            }
            for name, found in nodes.items()
        }
        assert chosen == {
            "overlay.py": {"OVERLAY_WIN_MODULE", "OVERLAY_MODULE"},
            "annotation.py": {"DRAWING_MODULE"},
        }

    def test_the_accessibility_child_spawn_is_a_fixed_module_launch(self):
        """The grant read's child carries nothing but this interpreter and its module.

        Asserted on the source, like the overlay's: one argv, built exactly as
        ``platform_compat.isolated_python_argv("-P", "-m", AX_TRUST_PROBE_MODULE)``,
        and that module name a string constant naming the file itself.
        """
        path = _PACKAGE_ROOT / "ax_trust_probe.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        assigned = {
            target.id: node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        argvs = [
            ast.unparse(node.value)
            for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            and any(getattr(t, "id", None) == "argv" for t in node.targets)
        ]
        assert argvs == [
            "platform_compat.isolated_python_argv('-P', '-m', AX_TRUST_PROBE_MODULE)"
        ], argvs
        module = assigned["AX_TRUST_PROBE_MODULE"]
        assert isinstance(module, ast.Constant), ast.unparse(module)
        assert module.value == "kiro_crew.computer_use." + path.stem


# Refusals with no driver
@pytest.fixture
def unsupported_backend(monkeypatch):
    """Pin the process to a driverless platform and install its backend.

    An operating system Kiro Crew does not know is the driverless platform: macOS,
    Windows and Linux each have a driver (Linux's is covered in
    ``test_computer_use_linux_driver.py``), so pointing this fixture at any of them
    would assert a refusal no driver gives.
    """
    monkeypatch.setattr(platform_compat, "IS_MACOS", False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    register_computer_use_backend(None)
    reset_shared_backend()
    service_mod.reset_shared_service()
    yield select_default_backend()
    # Restore the suite-wide fake for the rest of this module.
    register_computer_use_backend(FakeComputerUseBackend)
    reset_shared_backend()
    service_mod.reset_shared_service()


@pytest.fixture
def enabled_keystone(tmp_path, monkeypatch):
    """Turn the primary enable ON so a refusal must come from the PLATFORM.

    Without this the dispatcher's first check (the keystone) would short-circuit and
    the test would prove nothing about platform support.
    """
    import json

    path = tmp_path / "computer_use.json"
    path.write_text(json.dumps({STATE_KEY_ENABLED: True}), encoding="utf-8")
    monkeypatch.setattr(config_loader, "computer_use_state_path", lambda: path)
    assert enable_state.is_enabled() is True
    return path


class TestRefusalsOnUnsupportedPlatform:
    def test_a_driverless_platform_selects_the_shared_unsupported_base(self, unsupported_backend):
        assert isinstance(unsupported_backend, UnsupportedBackend)
        assert unsupported_backend.platform_id == PLATFORM_UNSUPPORTED

    def test_status_is_unsupported_with_an_actionable_reason(self, unsupported_backend):
        status = unsupported_backend.status()
        assert status.supported is False
        # Concrete rather than "not supported": a user should learn what is missing.
        assert status.reason == UNKNOWN_PLATFORM_REASON

    def test_linux_selects_the_built_in_driver(self, monkeypatch):
        monkeypatch.setattr(platform_compat, "IS_MACOS", False)
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        monkeypatch.setattr(platform_compat, "IS_LINUX", True)
        driver = select_default_backend()
        assert driver.platform_id == PLATFORM_LINUX
        assert not isinstance(driver, UnsupportedBackend)

    def test_permission_probe_reports_unsupported_not_missing(self, unsupported_backend):
        # "missing" would send the user to a System Settings pane that cannot help.
        probe = unsupported_backend.probe_permissions()
        assert probe.accessibility == PERMISSION_UNSUPPORTED
        assert probe.screen_recording == PERMISSION_UNSUPPORTED

    @pytest.mark.asyncio
    @pytest.mark.parametrize("tool_name", ALL_TOOLS)
    async def test_every_tool_refuses_without_raising(
        self, tool_name, unsupported_backend, enabled_keystone
    ):
        """All nine tools, one uniform refusal, no traceback.

        Args are deliberately minimal-but-valid so the refusal comes from the
        platform rather than from schema validation.
        """
        args = _minimal_args(tool_name)
        result = await tools_mod.dispatch(tool_name, args, session_key="dashboard:slot1")
        assert isinstance(result, str)
        if tool_name == "computer_end_turn":
            # The control-plane tool touches no other application, so it legitimately
            # succeeds with no driver: it only drops KiroCrew's OWN cached snapshots.
            assert not result.startswith(ERROR_PREFIX), result
            return
        assert result.startswith(ERROR_PREFIX), result
        # No internal traceback, no raw exception text.
        assert "Traceback" not in result

    @pytest.mark.asyncio
    async def test_refusal_names_the_platform(self, unsupported_backend, enabled_keystone):
        result = await tools_mod.dispatch("computer_list_apps", {}, session_key="dashboard:slot1")
        assert f"({PLATFORM_UNSUPPORTED})" in result

    @pytest.mark.asyncio
    async def test_disabled_keystone_beats_the_platform_refusal(
        self, unsupported_backend, tmp_path, monkeypatch
    ):
        """Order matters: the primary enable is checked FIRST.

        A user who has not opted in should be told to opt in, not told their OS is
        unsupported — and, more importantly, a disabled feature must not reach the
        driver at all.
        """
        monkeypatch.setattr(
            config_loader, "computer_use_state_path", lambda: tmp_path / "absent.json"
        )
        result = await tools_mod.dispatch("computer_list_apps", {}, session_key="dashboard:slot1")
        assert result.startswith(ERROR_PREFIX)
        assert "disabled" in result
        assert f"({PLATFORM_UNSUPPORTED})" not in result

    @pytest.mark.asyncio
    async def test_unknown_tool_is_refused_before_validation(
        self, unsupported_backend, enabled_keystone
    ):
        # An unregistered tool would pass RAW through validation, and a
        # ValidationError raised deeper inside a handler would escape the stdio loop
        # and kill the server.
        result = await tools_mod.dispatch("computer_teleport", {}, session_key="dashboard:slot1")
        assert result.startswith(ERROR_PREFIX)

    @pytest.mark.asyncio
    async def test_an_empty_session_key_is_refused_for_the_PLATFORM_reason(
        self, unsupported_backend, enabled_keystone
    ):
        """An unresolved identity is not a refusal of its own.

        The unattended-surface rule is gone, so a call with no session key reaches
        the driver and is refused for the reason that actually applies here — the
        platform has no driver. Pinned because the refusal must still name a cause
        the operator can act on, rather than degrading to a generic error.
        """
        result = await tools_mod.dispatch("computer_list_apps", {}, session_key="")
        assert result.startswith(ERROR_PREFIX)
        assert "not supported" in result


def _minimal_args(tool_name: str) -> dict:
    """The smallest schema-valid argument set for *tool_name*."""
    if tool_name in ("computer_list_apps", "computer_end_turn"):
        return {}
    args: dict = {"app": "Preview"}
    if tool_name == "computer_get_state":
        return args
    if tool_name == "computer_press_key":
        return {**args, "key": "cmd+s"}
    if tool_name == "computer_type_text":
        return {**args, "text": "hello"}
    if tool_name == "computer_drag":
        # Coordinate-only, and all four required: a drag has no element form.
        return {**args, "from_x": 10, "from_y": 20, "to_x": 30, "to_y": 40}
    args["element_index"] = 0
    if tool_name == "computer_set_value":
        args["value"] = "x"
    if tool_name == "computer_scroll":
        args["direction"] = "down"
    if tool_name == "computer_perform_action":
        args["action"] = "AXPress"
    return args
