"""The backend SDK's ``INSTALL_SANDBOX_MODE``: a spawn at the install's own tier (seam level 69).

What is pinned: the name is exported at level 69 and names no tier; a spawn that asks for
it runs at the tier the gateway resolves from what it reads itself, the operator's
``agent.sandbox`` clamped up to the governed ``sandbox.min_level`` floor and raised to
``standard``, read again on every spawn and never taken from an argument of the app;
``off`` and a value the order does not know run at ``standard``; a floor that cannot be
read refuses before anything is prepared; the resolved tier takes the named tier's own
path (the same chokepoint call, the hidden-path checks against that tier, the ceiling
overlap refusal); the four spawn names, the long-lived child and the git hook scan all
resolve it; any other string an app passes is refused before the install is read, and a
``str`` subclass goes on as the accepted literal it spells; and in
a process already inside a Kiro Crew sandbox looser than the install's tier, or of a tier
that is not known when the install's is above ``standard``, the spawn is refused before
anything is prepared, while a named tier still reaches the chokepoint there. The
chokepoint is a recorder here, so no child is started.
"""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import _process_group_supervisor, edition_locks, sandbox
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps import sandboxed_child_host
from kiro_crew.apps.backend_sdk import children
from kiro_crew.apps.backend_sdk import spawn as sdk_spawn
from kiro_crew.platform import governance, governance_profiles
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

INSTALL = sdk.INSTALL_SANDBOX_MODE
APP = "test-app"


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, timeout=FALLBACK_TIMEOUT_SECS))


class _Prepared(Exception):
    """Raised by a stand-in once the chokepoint has recorded what it was given."""


class _Rebound:
    """A stand-in for a module, bound in the module under test alone."""

    def __init__(self, real: object, **overrides: object) -> None:
        self._real = real
        self.__dict__.update(overrides)

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)


@pytest.fixture(autouse=True)
def oss_build(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """A build that can run ``off``, so the SDK's own raise to ``standard`` is what is seen."""
    _floor_monkeypatch.setattr(edition_locks, "locked_off", lambda: False)


@pytest.fixture
def enclosing(monkeypatch: pytest.MonkeyPatch) -> Callable[[str | None], None]:
    """``enclosing(tier)``: the tier of the sandbox this process already runs in."""

    def set_enclosing(tier: str | None) -> None:
        monkeypatch.setattr(sandbox, "enclosing_sandbox_tier", lambda: tier)

    return set_enclosing


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[tuple[Any, ...]]]:
    """``install(configured, floor=None)`` sets what the gateway reads; returns its reads."""
    reads: list[tuple[Any, ...]] = []

    def set_install(configured: str, floor: str | None = None) -> list[tuple[Any, ...]]:
        def configured_sandbox_mode(*args: Any, **kwargs: Any) -> str:
            reads.append(("agent.sandbox", args, kwargs))
            return configured

        def floor_ordinal(scope: str, **_kw: Any) -> str | None:
            if scope != "sandbox.min_level":
                return None
            reads.append(("sandbox.min_level",))
            return floor

        monkeypatch.setattr(sandbox, "configured_sandbox_mode", configured_sandbox_mode)
        monkeypatch.setattr(governance_profiles, "governance_floor_ordinal", floor_ordinal)
        return reads

    return set_install


@pytest.fixture
def chokepoint(monkeypatch: pytest.MonkeyPatch) -> list[tuple[tuple[Any, ...], dict[str, Any]]]:
    """Every call into the spawn chokepoint; a run ends at a recorder, so nothing starts."""
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def prepare(*args: Any, **kwargs: Any) -> tuple[list[str], dict[str, str], None]:
        calls.append((args, kwargs))
        return ["wrapped", *args[0]], {"PATH": "/usr/bin"}, None

    async def prepare_async(*args: Any, **kwargs: Any) -> tuple[list[str], dict[str, str], None]:
        return prepare(*args, **kwargs)

    async def no_child(*_args: Any, **_kwargs: Any) -> None:
        raise _Prepared

    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", prepare)
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv_async", prepare_async)
    monkeypatch.setattr(
        sandbox, "run_limited", lambda argv, **_kw: subprocess.CompletedProcess(argv, 0)
    )
    monkeypatch.setattr(sandbox, "create_subprocess_limited", no_child)
    return calls


def _sandboxed_argv(mode: Any, **options: Any) -> None:
    sdk.sandboxed_argv(["tool", "-v"], mode=mode, **options)


def _sandboxed_argv_async(mode: Any, **options: Any) -> None:
    _run(sdk.sandboxed_argv_async(["tool", "-v"], mode=mode, **options))


def _run_sandboxed(mode: Any, **options: Any) -> None:
    sdk.run_sandboxed(["tool", "-v"], mode=mode, **options)


def _run_sandboxed_async(mode: Any, **options: Any) -> None:
    with contextlib.suppress(_Prepared):
        _run(sdk.run_sandboxed_async(["tool", "-v"], mode=mode, **options))


_SPAWNS = pytest.mark.parametrize(
    "spawn",
    [_sandboxed_argv, _sandboxed_argv_async, _run_sandboxed, _run_sandboxed_async],
    ids=["sandboxed_argv", "sandboxed_argv_async", "run_sandboxed", "run_sandboxed_async"],
)


def _tiers(calls: list[tuple[tuple[Any, ...], dict[str, Any]]]) -> list[str]:
    return [args[1] for args, _kwargs in calls]


# ── the name ────────────────────────────────────────────────────────────────


def test_the_name_is_exported_at_seam_level_sixty_nine_and_names_no_tier() -> None:
    assert "INSTALL_SANDBOX_MODE" in sdk.__all__ and "INSTALL_SANDBOX_MODE" in dir(sdk)
    assert sdk._LAZY_EXPORTS["INSTALL_SANDBOX_MODE"] == "spawn"
    assert sdk._EXPORT_LEVELS["INSTALL_SANDBOX_MODE"] == 69 <= sdk.SDK_LEVEL
    assert INSTALL == "install"
    assert INSTALL not in sdk_spawn.SANDBOX_MODES
    assert INSTALL not in governance._ORDINAL_SCALES["sandbox"]
    assert INSTALL not in sandbox._SANDBOX_MODE_ALIASES


# ── the tier the child runs at ──────────────────────────────────────────────


@_SPAWNS
@pytest.mark.parametrize(
    ("configured", "tier"),
    [("standard", "standard"), ("auto", "standard"), ("cc", "cc"), ("strict", "strict")],
)
def test_the_child_runs_at_the_installs_own_tier(
    install, chokepoint, spawn, configured: str, tier: str
) -> None:
    install(configured)
    spawn(INSTALL)
    assert _tiers(chokepoint) == [tier]


@_SPAWNS
@pytest.mark.parametrize("configured", ["off", "sealed"])
def test_an_install_tier_below_standard_runs_the_child_at_standard(
    install, chokepoint, spawn, configured: str
) -> None:
    # ``off`` is the install's choice for its own agent; an app's child is never
    # unsandboxed, and a value the order does not know is never read as looser.
    install(configured)
    spawn(INSTALL)
    assert _tiers(chokepoint) == ["standard"]


@_SPAWNS
@pytest.mark.parametrize(
    ("configured", "floor", "tier"),
    [
        ("standard", "cc", "cc"),
        ("standard", "strict", "strict"),
        ("off", "cc", "cc"),
        ("cc", "strict", "strict"),
        ("strict", "cc", "strict"),
        ("cc", "off", "cc"),
    ],
)
def test_the_governed_floor_raises_the_install_tier(
    install, chokepoint, spawn, configured: str, floor: str, tier: str
) -> None:
    reads = install(configured, floor)
    spawn(INSTALL)
    assert _tiers(chokepoint) == [tier]
    assert ("sandbox.min_level",) in reads


@_SPAWNS
def test_a_floor_that_cannot_be_read_prepares_nothing(
    monkeypatch, install, chokepoint, spawn
) -> None:
    install("standard")

    def unreadable(scope: str, **_kw: Any) -> str | None:
        if scope != "sandbox.min_level":
            return None
        raise PlatformCompositionError("the governed policy cannot be composed")

    monkeypatch.setattr(governance_profiles, "governance_floor_ordinal", unreadable)
    with pytest.raises(PlatformCompositionError):
        spawn(INSTALL)
    assert chokepoint == []


@_SPAWNS
def test_the_install_is_read_again_on_every_spawn_and_from_no_argument(
    install, chokepoint, spawn
) -> None:
    reads = install("standard")
    spawn(INSTALL, env={"KIROCREW_HOME": "/elsewhere", "PATH": "/usr/bin"})
    install("strict")
    spawn(INSTALL, env={"KIROCREW_HOME": "/elsewhere", "PATH": "/usr/bin"})
    assert _tiers(chokepoint) == ["standard", "strict"]
    asked = [read for read in reads if read[0] == "agent.sandbox"]
    assert asked == [("agent.sandbox", (), {}), ("agent.sandbox", (), {})]


@_SPAWNS
@pytest.mark.parametrize(
    "mode",
    ["off", "auto", "cc", "workflow", "", "Install", "INSTALL", " install", "install ", None],
)
def test_any_other_mode_an_app_passes_is_refused_before_the_install_is_read(
    install, chokepoint, spawn, mode: Any
) -> None:
    reads = install("strict")
    with pytest.raises(ValueError):
        spawn(mode)
    assert chokepoint == [] and reads == []


class _Shifty(str):
    """A ``str`` whose own ``==`` and ``!=`` both answer yes, whatever it is compared to."""

    def __eq__(self, other: object) -> bool:
        return True

    def __ne__(self, other: object) -> bool:
        return True

    __hash__ = str.__hash__


@_SPAWNS
@pytest.mark.parametrize(("spelled", "tier"), [("strict", "strict"), ("install", "cc")])
def test_a_str_subclass_reaches_the_chokepoint_as_the_literal_it_spells(
    install, chokepoint, spawn, spelled: str, tier: str
) -> None:
    install("cc")
    spawn(_Shifty(spelled))
    (seen,) = _tiers(chokepoint)
    assert seen == tier and type(seen) is str


@_SPAWNS
def test_a_str_subclass_spelling_no_accepted_mode_is_refused(install, chokepoint, spawn) -> None:
    reads = install("cc")
    with pytest.raises(ValueError):
        spawn(_Shifty("off"))
    assert chokepoint == [] and reads == []


@_SPAWNS
@pytest.mark.parametrize("tier", ["standard", "strict"])
def test_the_install_tier_takes_the_named_tiers_own_path(
    install, chokepoint, spawn, tier: str
) -> None:
    install(tier)
    options = {"env": {"PATH": "/usr/bin", "SOME_TOKEN": "x"}, "strip_python_env": True}
    spawn(tier, **options)
    spawn(INSTALL, **options)
    named, resolved = chokepoint
    assert named == resolved
    assert resolved[1] == options


# ── the hidden paths are checked against the tier that runs ─────────────────


def test_the_hidden_paths_are_checked_against_the_tier_that_runs(
    monkeypatch, install, chokepoint, tmp_path: Path
) -> None:
    asked: list[str] = []

    def applies(mode: str) -> bool:
        asked.append(mode)
        return True

    monkeypatch.setattr(sandbox, "credential_mask_applies", applies)
    install("cc")
    private = tmp_path / "private"
    sdk.sandboxed_argv(["tool"], mode=INSTALL, extra_hidden_dirs=[private])
    assert asked == ["cc"]
    ((args, kwargs),) = chokepoint
    assert args[1] == "cc" and kwargs["extra_hidden_dirs"] == (str(private),)


@_SPAWNS
def test_a_host_that_cannot_carry_the_hidden_paths_at_that_tier_prepares_nothing(
    monkeypatch, install, chokepoint, spawn, tmp_path: Path
) -> None:
    monkeypatch.setattr(sandbox, "credential_mask_applies", lambda mode: False)
    install("strict")
    with pytest.raises(sdk.SandboxUnavailableError):
        spawn(INSTALL, extra_hidden_dirs=[tmp_path / "private"])
    assert chokepoint == []


@_SPAWNS
def test_hiding_a_ceiling_is_refused_at_the_install_tier(install, chokepoint, spawn) -> None:
    from kiro_crew.config.loader import config_dir

    install("cc")
    with pytest.raises(ValueError, match="overlaps"):
        spawn(INSTALL, extra_hidden_dirs=[config_dir() / "security_policy.json"])
    assert chokepoint == []


# ── a process already inside a sandbox ─────────────────────────────────────


@_SPAWNS
@pytest.mark.parametrize(
    ("outer", "configured", "floor"),
    [
        ("standard", "strict", None),
        ("standard", "cc", None),
        ("cc", "strict", None),
        ("standard", "standard", "strict"),
        ("unknown", "strict", None),
        ("unknown", "cc", None),
    ],
)
def test_a_child_that_would_run_in_a_looser_sandbox_is_refused(
    install, enclosing, chokepoint, spawn, outer: str, configured: str, floor: Any
) -> None:
    install(configured, floor)
    enclosing(outer)
    with pytest.raises(sdk.SandboxUnavailableError) as refused:
        spawn(INSTALL)
    assert refused.value.kind == "no_backend" and outer in refused.value.detail
    assert chokepoint == []


@_SPAWNS
@pytest.mark.parametrize(
    ("outer", "configured", "tier"),
    [
        (None, "strict", "strict"),
        ("standard", "standard", "standard"),
        ("standard", "off", "standard"),
        ("cc", "cc", "cc"),
        ("strict", "cc", "cc"),
        ("strict", "strict", "strict"),
        ("unknown", "standard", "standard"),
        ("unknown", "auto", "standard"),
    ],
)
def test_a_sandbox_that_holds_the_install_tier_runs_the_child(
    install, enclosing, chokepoint, spawn, outer: Any, configured: str, tier: str
) -> None:
    install(configured)
    enclosing(outer)
    spawn(INSTALL)
    assert _tiers(chokepoint) == [tier]


@_SPAWNS
def test_a_named_tier_keeps_the_passthrough(install, enclosing, chokepoint, spawn) -> None:
    reads = install("strict")
    enclosing("standard")
    spawn("strict")
    assert _tiers(chokepoint) == ["strict"] and reads == []


@pytest.mark.parametrize(
    ("marker", "level", "kernel", "answer"),
    [
        ("", "strict", None, None),
        ("1", "strict", None, "strict"),
        ("1", "cc", True, "cc"),
        ("1", "standard", None, "standard"),
        ("1", "", None, "unknown"),
        ("1", "off", None, "unknown"),
        ("1", "strict", False, None),
    ],
)
def test_the_enclosing_tier_is_the_passthroughs_own_reading(
    monkeypatch, marker: str, level: str, kernel: bool | None, answer: str | None
) -> None:
    monkeypatch.setenv(sandbox._IN_SANDBOX_MARKER, marker)
    monkeypatch.setenv(sandbox._IN_SANDBOX_LEVEL_VAR, level)
    monkeypatch.setattr(sandbox, "_macos_sandbox_state", lambda: kernel)
    assert sandbox.enclosing_sandbox_tier() == answer


# ── the long-lived child and the git hook scan ──────────────────────────────


@pytest.fixture
def granted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        children, "host", _Rebound(sandboxed_child_host, denial_cause=lambda _name: None)
    )
    monkeypatch.setattr(
        children,
        "_process_group_supervisor",
        _Rebound(
            _process_group_supervisor,
            can_reap=lambda: True,
            _proc_numbers_own_namespace=lambda: True,
        ),
    )


@pytest.fixture
def child_chokepoint(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def prepare(argv: list[str], mode: Any = None, **options: Any) -> None:
        calls.append({"argv": list(argv), "mode": mode, **options})
        raise _Prepared

    monkeypatch.setattr(children, "sandbox", _Rebound(sandbox, sandboxed_spawn_argv_async=prepare))
    return calls


@pytest.mark.parametrize(
    ("configured", "floor", "tier"),
    [("standard", None, "standard"), ("cc", None, "cc"), ("standard", "strict", "strict")],
)
def test_a_long_lived_child_runs_at_the_install_tier(
    install, granted, child_chokepoint, configured: str, floor: str | None, tier: str
) -> None:
    install(configured, floor)
    with pytest.raises(_Prepared):
        _run(children.start_child(APP, ["tool"], source="app_context", mode=INSTALL))
    (call,) = child_chokepoint
    assert call["mode"] == tier and call["env"] == sdk.minimal_env()


def test_a_long_lived_child_refuses_a_tier_the_app_names_before_its_grant(
    monkeypatch, install, child_chokepoint
) -> None:
    reads = install("cc")
    asked: list[str] = []
    monkeypatch.setattr(children, "host", _Rebound(sandboxed_child_host, denial_cause=asked.append))
    with pytest.raises(ValueError):
        _run(children.start_child(APP, ["tool"], source="app_context", mode="cc"))
    assert child_chokepoint == [] and asked == [] and reads == []


class _ScanChokepoint:
    """Stands in for ``sandbox.sandboxed_spawn_argv`` under the hook scan: records, then stops."""

    def __init__(self) -> None:
        self.tiers: list[str] = []

    def __call__(self, argv: list[str], mode: str = "standard", **_kw: Any) -> None:
        self.tiers.append(mode)
        raise _Prepared


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    ("configured", "floor", "tier"),
    [
        ("strict", None, "strict"),
        ("cc", None, "cc"),
        ("off", None, "standard"),
        ("cc", "strict", "strict"),
    ],
)
def test_the_hook_scan_runs_at_the_install_tier(
    monkeypatch, install, tmp_path: Path, asynchronous: bool, configured: str, floor: Any, tier: str
) -> None:
    scan = _ScanChokepoint()
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", scan)
    install(configured, floor)
    with pytest.raises(_Prepared):
        if asynchronous:
            _run(sdk.git_hook_disable_args_async(tmp_path, mode=INSTALL))
        else:
            sdk.git_hook_disable_args(tmp_path, mode=INSTALL)
    assert scan.tiers == [tier]


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
def test_the_hook_scan_refuses_a_tier_the_app_names(
    monkeypatch, install, tmp_path: Path, asynchronous: bool
) -> None:
    scan = _ScanChokepoint()
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", scan)
    reads = install("cc")
    with pytest.raises(ValueError):
        if asynchronous:
            _run(sdk.git_hook_disable_args_async(tmp_path, mode="cc"))
        else:
            sdk.git_hook_disable_args(tmp_path, mode="cc")
    assert scan.tiers == [] and reads == []


def test_a_long_lived_child_in_a_looser_sandbox_is_refused_before_its_grant(
    monkeypatch, install, enclosing, child_chokepoint
) -> None:
    install("strict")
    enclosing("standard")
    asked: list[str] = []
    monkeypatch.setattr(children, "host", _Rebound(sandboxed_child_host, denial_cause=asked.append))
    with pytest.raises(sdk.SandboxUnavailableError):
        _run(children.start_child(APP, ["tool"], source="app_context", mode=INSTALL))
    assert child_chokepoint == [] and asked == []


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
def test_the_hook_scan_in_a_looser_sandbox_is_refused(
    monkeypatch, install, enclosing, tmp_path: Path, asynchronous: bool
) -> None:
    scan = _ScanChokepoint()
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", scan)
    install("cc")
    enclosing("standard")
    with pytest.raises(sdk.SandboxUnavailableError):
        if asynchronous:
            _run(sdk.git_hook_disable_args_async(tmp_path, mode=INSTALL))
        else:
            sdk.git_hook_disable_args(tmp_path, mode=INSTALL)
    assert scan.tiers == []


def test_the_backend_spelling_of_the_child_passes_the_mode_on(monkeypatch) -> None:
    seen: list[dict[str, Any]] = []

    async def start(app_name: str, argv: list[str], **options: Any) -> SimpleNamespace:
        seen.append({"app": app_name, **options})
        return SimpleNamespace()

    monkeypatch.setattr(children, "start_child", start)
    monkeypatch.setenv("KIROCREW_APP_NAME", APP)
    _run(sdk.start_sandboxed_child(["tool"], mode=INSTALL))
    assert seen[0]["mode"] == INSTALL and seen[0]["app"] == APP
