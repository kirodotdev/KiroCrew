"""The grant, the refusals and the surface of the sandboxed child handle (seam level 29).

``permissions.sandboxedChildren`` is read from the app's live manifest with the
owner's enable marker on every start; every refusal leaves one denial row and starts
nothing, and an admitted start one allowed row naming only the action; the arguments
are checked before the grant; the handle runs in the
chokepoint with the tier, the environment and the rlimit profile the host chooses; the
two spellings name the app the gateway named; the install summary, the trust prompt's
catalog projection and E9 all carry the grant; and app teardown, uninstall and gateway
shutdown stop what an app left running in this process. No child process is started
here: ``test_app_sandboxed_child.py`` drives real ones.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from app_bridges_helpers import _stub_venv_probe  # noqa: F401
from app_bridges_helpers import app_env_fixture  # noqa: F401
from app_bridges_helpers import _make_app_source

from kiro_crew import _process_group_supervisor, platform_compat, sandbox
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps import host_exec_grants, official_catalog, sandboxed_child_host, teardown
from kiro_crew.apps.backend_sdk import children
from kiro_crew.apps.builtin_adoption_baseline import GrantBaseline
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.context import AppContext
from kiro_crew.apps.manager import install_app
from kiro_crew.apps.manifest import AppManifest, Permissions
from kiro_crew.apps.permissions import format_permissions_summary
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

APP = "test-app"


class _Rebound:
    """A stand-in for a module, bound in the module under test alone (D11)."""

    def __init__(self, real: object, **overrides: object) -> None:
        self._real = real
        self.__dict__.update(overrides)

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)


class _Prepared(Exception):
    """Raised by the stand-in chokepoint once it has recorded what it was given."""


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=FALLBACK_TIMEOUT_SECS))


@pytest.fixture
def admissions(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The handle's own admission rows, allowed and denied, as the Security Event Log
    receives them."""
    rows: list[dict[str, Any]] = []

    def record(**row: Any) -> None:
        if row.get("resources") == "action='sandboxed_child'":
            rows.append(row)

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=record))
    return rows


@pytest.fixture
def prepared(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every call into the chokepoint; the stand-in raises so no child is started."""
    calls: list[dict[str, Any]] = []

    async def chokepoint(argv, mode=None, **options):
        calls.append({"argv": list(argv), "mode": mode, **options})
        raise _Prepared

    monkeypatch.setattr(
        children, "sandbox", _Rebound(sandbox, sandboxed_spawn_argv_async=chokepoint)
    )
    return calls


@pytest.fixture
def granted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        children,
        "host",
        _Rebound(sandboxed_child_host, denial_cause=lambda _name: None),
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


def _install(tmp_path: Path, *, declared: bool) -> None:
    permissions = {"cron": True, **({"sandboxedChildren": True} if declared else {})}
    install_app(_make_app_source(tmp_path, name=APP, permissions=permissions))
    host_exec_grants.grant_host_exec(APP)


# ── the grant ───────────────────────────────────────────────────────────────


def test_the_grant_is_the_declaration_and_the_owners_enable(tmp_path, app_env) -> None:
    _install(tmp_path, declared=True)
    assert sandboxed_child_host.denial_cause(APP) is None
    host_exec_grants.revoke_host_exec(APP)
    assert sandboxed_child_host.denial_cause(APP) == sandboxed_child_host.NOT_ENABLED


def test_an_app_that_does_not_declare_it_is_refused(tmp_path, app_env) -> None:
    _install(tmp_path, declared=False)
    assert sandboxed_child_host.denial_cause(APP) == sandboxed_child_host.NOT_DECLARED


def test_a_manifest_that_cannot_be_read_is_refused(monkeypatch, app_env) -> None:
    assert sandboxed_child_host.denial_cause("no-such-app") == sandboxed_child_host.GRANT_UNREADABLE

    def unreadable(_name: str) -> None:
        raise OSError("unreadable")

    monkeypatch.setattr("kiro_crew.apps.manager.get_app_manifest", unreadable)
    assert sandboxed_child_host.denial_cause(APP) == sandboxed_child_host.GRANT_UNREADABLE


def test_only_the_literal_true_declares_it() -> None:
    assert Permissions.from_dict({"sandboxedChildren": True}).sandboxedChildren is True
    for loose in ("true", 1, None, "yes"):
        assert Permissions.from_dict({"sandboxedChildren": loose}).sandboxedChildren is False
    assert Permissions.from_dict({"sandboxedChildren": True}).to_dict() == {
        "sandboxedChildren": True
    }
    assert "sandboxedChildren" not in Permissions().to_dict()


@pytest.mark.parametrize(
    ("cause", "reason"),
    [
        (sandboxed_child_host.NOT_DECLARED, "permissions.sandboxedChildren"),
        (sandboxed_child_host.NOT_ENABLED, "not enabled by the owner"),
        (sandboxed_child_host.GRANT_UNREADABLE, "could not be read"),
    ],
)
def test_each_grant_refusal_leaves_one_row_and_starts_nothing(
    monkeypatch, admissions, prepared, cause, reason
) -> None:
    monkeypatch.setattr(
        children, "host", _Rebound(sandboxed_child_host, denial_cause=lambda _name: cause)
    )
    with pytest.raises(children.SandboxedChildRefused) as refused:
        _run(children.start_child(APP, ["tool"], source="app_context"))
    assert refused.value.reason == cause
    assert prepared == []
    assert [(r["caller"], r["operation"], r["outcome"], r["source"]) for r in admissions] == [
        (APP, "app_execution_admission", "denied", "app_context")
    ]
    assert reason in admissions[0]["error"]


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="the POSIX reap check")
@pytest.mark.parametrize("pidfd", [False, True], ids=["no-pidfd", "another-namespaces-proc"])
def test_a_host_that_cannot_pin_a_signal_is_refused_with_one_row(
    monkeypatch, admissions, prepared, pidfd
) -> None:
    monkeypatch.setattr(
        children, "host", _Rebound(sandboxed_child_host, denial_cause=lambda _name: None)
    )
    monkeypatch.setattr(
        children,
        "_process_group_supervisor",
        _Rebound(
            _process_group_supervisor,
            can_reap=lambda: pidfd,
            _proc_numbers_own_namespace=lambda: not pidfd,
        ),
    )
    with pytest.raises(children.SandboxedChildRefused) as refused:
        _run(children.start_child(APP, ["tool"], source="app_backend"))
    assert refused.value.reason == sandboxed_child_host.UNSUPPORTED_HOST
    assert prepared == []
    assert [(r["outcome"], r["source"]) for r in admissions] == [("denied", "app_backend")]


def test_an_admitted_start_leaves_one_allowed_row_naming_only_the_action(
    granted, admissions, prepared
) -> None:
    with pytest.raises(_Prepared):
        _run(
            children.start_child(
                APP, ["argv-marker", "--flag"], source="app_backend", input=b"input-marker"
            )
        )
    assert len(prepared) == 1
    assert [
        (r["caller"], r["operation"], r["outcome"], r["source"], r["resources"]) for r in admissions
    ] == [(APP, "app_execution_admission", "allowed", "app_backend", "action='sandboxed_child'")]
    assert "marker" not in repr(admissions)


def test_a_refusal_stands_when_the_audit_cannot_be_written(monkeypatch, prepared) -> None:
    def unavailable(**_row: Any) -> None:
        raise OSError("log unavailable")

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=unavailable))
    monkeypatch.setattr(
        children,
        "host",
        _Rebound(
            sandboxed_child_host, denial_cause=lambda _name: sandboxed_child_host.NOT_DECLARED
        ),
    )
    with pytest.raises(children.SandboxedChildRefused):
        _run(children.start_child(APP, ["tool"], source="app_context"))
    assert prepared == []


# ── the arguments, before the grant ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("argv", "options", "error"),
    [
        ("tool --flag", {}, TypeError),
        ([], {}, TypeError),
        (["tool\x00"], {}, ValueError),
        ([""], {}, ValueError),
        (["tool"], {"mode": "off"}, ValueError),
        (["tool"], {"max_line_chars": 0}, ValueError),
        (["tool"], {"max_line_chars": True}, ValueError),
        (["tool"], {"max_line_chars": children.MAX_LINE_CHARS + 1}, ValueError),
        (["tool"], {"max_buffered_lines": children.MAX_BUFFERED_LINES + 1}, ValueError),
        (["tool"], {"max_line_chars": 1024 * 1024, "max_buffered_lines": 4096}, ValueError),
        (["tool"], {"max_output_bytes": children.MAX_OUTPUT_BYTES + 1}, ValueError),
        (["tool"], {"stop_grace": 31}, ValueError),
        (["tool"], {"stop_grace": float("nan")}, ValueError),
        (["tool"], {"timeout": -1}, ValueError),
        (["tool"], {"timeout": float("inf")}, ValueError),
        (["tool"], {"input": "text"}, TypeError),
        (["tool"], {"env": {"A": 1}}, TypeError),
        (["tool"], {"merge_stderr": 1}, TypeError),
        (["tool"], {"env": {"": "1"}}, ValueError),
        (["tool"], {"env": {"A=B": "1"}}, ValueError),
        (["tool"], {"env": {"A\x00": "1"}}, ValueError),
        (["tool"], {"env": {"A": "1\x00"}}, ValueError),
        (["tool"], {"cwd": b"work"}, TypeError),
        (["tool"], {"cwd": "work\x00dir"}, ValueError),
        (["tool"], {"extra_hidden_dirs": "one-path"}, TypeError),
        (["tool"], {"extra_hidden_dirs": [1]}, TypeError),
        (["tool"], {"hide_data_home_secrets": "yes"}, TypeError),
    ],
)
def test_a_refused_argument_raises_before_the_grant_is_read(
    monkeypatch, prepared, argv, options, error
) -> None:
    asked: list[str] = []
    monkeypatch.setattr(
        children,
        "host",
        _Rebound(sandboxed_child_host, denial_cause=lambda name: asked.append(name)),
    )
    with pytest.raises(error):
        _run(children.start_child(APP, argv, source="app_context", **options))
    assert asked == [] and prepared == []


def test_a_relative_program_with_no_directory_to_resolve_it_is_refused_first(
    monkeypatch, prepared
) -> None:
    import os

    def gone() -> str:
        raise FileNotFoundError("the working directory was removed")

    asked: list[str] = []
    monkeypatch.setattr(children, "os", _Rebound(os, getcwd=gone))
    monkeypatch.setattr(children, "host", _Rebound(sandboxed_child_host, denial_cause=asked.append))
    with pytest.raises(FileNotFoundError, match="working directory is gone"):
        _run(children.start_child(APP, ["./build.sh"], source="app_context"))
    assert asked == [] and prepared == []


@pytest.mark.parametrize("relative", ["bare-name", "path-with-absolute-cwd"])
def test_a_program_that_needs_no_directory_is_not_refused_when_it_is_gone(
    monkeypatch, granted, prepared, tmp_path, relative
) -> None:
    # A bare name is found on PATH, and a relative path is joined to an absolute cwd:
    # neither needs this process's directory, so the start reaches the chokepoint.
    import os

    def gone() -> str:
        raise FileNotFoundError("the working directory was removed")

    monkeypatch.setattr(children, "os", _Rebound(os, getcwd=gone))
    argv, cwd = (["tool"], None) if relative == "bare-name" else (["./x"], str(tmp_path))
    with pytest.raises(_Prepared):
        _run(children.start_child(APP, argv, source="app_context", cwd=cwd))
    assert len(prepared) == 1


def test_hiding_a_ceiling_is_refused_before_the_grant_is_read(monkeypatch, prepared) -> None:
    from kiro_crew.config.loader import config_dir

    asked: list[str] = []
    monkeypatch.setattr(children, "host", _Rebound(sandboxed_child_host, denial_cause=asked.append))
    with pytest.raises(ValueError, match="overlaps"):
        _run(
            children.start_child(
                APP,
                ["tool"],
                source="app_context",
                extra_hidden_dirs=[config_dir() / "security_policy.json"],
            )
        )
    assert asked == [] and prepared == []


@pytest.mark.parametrize(
    "lift", ["extra_visible_dirs", "extra_private_dirs", "extra_writable_dirs", "profile", "pid"]
)
def test_no_option_lifts_a_mask_picks_a_profile_or_names_a_process(lift) -> None:
    with pytest.raises(TypeError):
        _run(children.start_child(APP, ["tool"], source="app_context", **{lift: ()}))
    with pytest.raises(TypeError):
        _run(sdk.start_sandboxed_child(["tool"], **{lift: ()}))


# ── what the host chooses ───────────────────────────────────────────────────


def test_the_chokepoint_gets_the_tier_and_a_minimal_environment(
    monkeypatch, granted, prepared
) -> None:
    monkeypatch.setenv("SOME_TOKEN_THE_BACKEND_HOLDS", "x")
    with pytest.raises(_Prepared):
        _run(children.start_child(APP, ["tool", "-v"], source="app_context", mode="strict"))
    (call,) = prepared
    assert call["argv"] == ["tool", "-v"] and call["mode"] == "strict"
    assert "SOME_TOKEN_THE_BACKEND_HOLDS" not in call["env"]
    assert call["env"] == sdk.minimal_env()
    assert set(call) <= {"argv", "mode", "env", "strip_python_env", "extra_hidden_dirs"}


def test_an_environment_the_app_passes_is_the_base_the_chokepoint_scrubs(granted, prepared) -> None:
    with pytest.raises(_Prepared):
        _run(children.start_child(APP, ["tool"], source="app_context", env={"ONLY": "this"}))
    assert prepared[0]["env"] == {"ONLY": "this"}


def test_the_rlimit_profile_is_the_one_the_apps_own_backend_gets(monkeypatch) -> None:
    from kiro_crew.apps import builtin_host_grants

    monkeypatch.setattr(builtin_host_grants, "build_rlimit_apps", lambda: frozenset({APP}))
    assert children._rlimit_profile(APP) == sandbox.RLIMIT_PROFILE_BUILD
    assert children._rlimit_profile("other-app") == sandbox.RLIMIT_PROFILE_TOOL

    def unreadable() -> frozenset[str]:
        raise ValueError("malformed grant")

    monkeypatch.setattr(builtin_host_grants, "build_rlimit_apps", unreadable)
    assert children._rlimit_profile(APP) == sandbox.RLIMIT_PROFILE_TOOL


# ── the two spellings ───────────────────────────────────────────────────────


def test_the_backend_spelling_names_the_app_the_gateway_named(monkeypatch) -> None:
    seen: list[tuple[str, str]] = []

    async def start(name, argv, *, source, **_options):
        seen.append((name, source))
        return "child"

    monkeypatch.setattr(children, "start_child", start)
    monkeypatch.delenv("KIROCREW_APP_NAME", raising=False)
    with pytest.raises(LookupError):
        _run(sdk.start_sandboxed_child(["tool"]))
    monkeypatch.setenv("KIROCREW_APP_NAME", "Not An App")
    with pytest.raises(LookupError):
        _run(sdk.start_sandboxed_child(["tool"]))
    monkeypatch.setenv("KIROCREW_APP_NAME", APP)
    assert _run(sdk.start_sandboxed_child(["tool"])) == "child"
    assert seen == [(APP, "app_backend")]


def test_the_context_spelling_names_its_own_app(monkeypatch) -> None:
    seen: list[tuple[str, str]] = []

    async def start(name, argv, *, source, **_options):
        seen.append((name, source))
        return "child"

    monkeypatch.setattr(children, "start_child", start)
    ctx = AppContext(name=APP, data_dir=Path("unused"))
    assert _run(ctx.start_sandboxed_child(["tool"])) == "child"
    assert seen == [(APP, "app_context")]
    with pytest.raises(TypeError):
        _run(ctx.start_sandboxed_child(["tool"], source="app_backend"))


# ── shown at install ────────────────────────────────────────────────────────


def _manifest(**permissions: Any) -> AppManifest:
    return AppManifest.from_dict(
        {"name": APP, "version": "1.0.0", "displayName": "Test", "permissions": permissions}
    )


def test_the_install_summary_and_the_trust_prompt_name_the_grant() -> None:
    assert "long-lived programs" in format_permissions_summary(_manifest(sandboxedChildren=True))
    assert "long-lived programs" not in format_permissions_summary(_manifest())
    disclosed = official_catalog._disclosed_permissions_manifest(
        {"permissions": {"sandboxedChildren": True}}
    )
    assert disclosed == {"permissions": {"sandboxedChildren": True}}
    assert (
        official_catalog._disclosed_permissions_manifest(
            {"permissions": {"sandboxedChildren": "true"}}
        )
        is None
    )


def test_an_adopted_copy_may_not_gain_the_grant_its_wheel_copy_lacks() -> None:
    def baseline(**permissions: Any) -> GrantBaseline:
        return GrantBaseline(permissions=Permissions.from_dict(permissions), grants={}, approved={})

    adopted = _manifest(sandboxedChildren=True)
    assert widening_refusal(adopted, baseline()) == "permission_widening"
    assert widening_refusal(adopted, baseline(sandboxedChildren=True)) is None


# ── what stops them ─────────────────────────────────────────────────────────


class _FakeChild:
    def __init__(self, confirms: bool) -> None:
        self.confirms = confirms
        self.reasons: list[str] = []

    def _request_stop(self, reason: str) -> None:
        self.reasons.append(reason)

    async def _until_stopped(self) -> bool:
        return self.confirms


def test_stopping_an_apps_children_asks_each_and_counts_the_unconfirmed(monkeypatch) -> None:
    monkeypatch.setattr(sandboxed_child_host, "_REGISTRY", sandboxed_child_host._Registry())
    done, stuck, other = _FakeChild(True), _FakeChild(False), _FakeChild(True)
    now = sandboxed_child_host.stop_state(APP)
    assert sandboxed_child_host.register(APP, done, now)
    assert sandboxed_child_host.register(APP, stuck, now)
    assert sandboxed_child_host.register(
        "other-app", other, sandboxed_child_host.stop_state("other-app")
    )
    assert _run(sandboxed_child_host.stop_app_children(APP)) == 1
    assert done.reasons == stuck.reasons == [sandboxed_child_host.TEARDOWN]
    assert other.reasons == []
    assert _run(sandboxed_child_host.stop_app_children("no-children")) == 0
    assert _run(sandboxed_child_host.stop_all_children()) == 1
    for child in (done, stuck, other):
        sandboxed_child_host.unregister(APP, child)
        sandboxed_child_host.unregister("other-app", child)
    assert sandboxed_child_host._REGISTRY.live == {}


def test_the_stop_state_is_the_apps_stop_fence_and_a_registration_after_it_is_refused(
    monkeypatch,
) -> None:
    from kiro_crew.bot_chat_app_tools import app_stop_fence

    monkeypatch.setattr(sandboxed_child_host, "_REGISTRY", sandboxed_child_host._Registry())

    async def scenario() -> list[Any]:
        before = sandboxed_child_host.stop_state(APP)
        async with app_stop_fence(APP):
            during = sandboxed_child_host.stop_state(APP)
            inside = sandboxed_child_host.register(APP, _FakeChild(True), before)
            held = sandboxed_child_host.register(APP, _FakeChild(True), during)
        after = sandboxed_child_host.stop_state(APP)
        stale = sandboxed_child_host.register(APP, _FakeChild(True), before)
        child = _FakeChild(True)
        fresh = sandboxed_child_host.register(APP, child, after)
        sandboxed_child_host.unregister(APP, child)
        return [before, during, after, inside, held, stale, fresh]

    before, during, after, *registered = _run(scenario())
    assert not before.stopping
    assert during == (before.epoch + 1, True) and after == (before.epoch + 1, False)
    assert registered == [False, False, False, True]
    assert sandboxed_child_host._REGISTRY.live == {}


@pytest.fixture
def can_reap(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fresh registry, and a host whose supervisor can pin a member."""
    monkeypatch.setattr(sandboxed_child_host, "_REGISTRY", sandboxed_child_host._Registry())
    monkeypatch.setattr(
        children,
        "_process_group_supervisor",
        _Rebound(
            _process_group_supervisor,
            can_reap=lambda: True,
            _proc_numbers_own_namespace=lambda: True,
        ),
    )


def test_a_start_while_the_app_is_being_stopped_is_refused_before_its_grant(
    monkeypatch, can_reap, admissions, prepared
) -> None:
    # A route still running while its app is disabled starts a child after the
    # teardown read the live set: the fence the disable holds refuses it.
    from kiro_crew.bot_chat_app_tools import app_stop_fence

    read: list[str] = []
    monkeypatch.setattr(children, "host", _Rebound(sandboxed_child_host, denial_cause=read.append))

    async def scenario() -> tuple[str, int]:
        async with app_stop_fence(APP):
            left = await sandboxed_child_host.stop_app_children(APP)
            with pytest.raises(children.SandboxedChildRefused) as refused:
                await children.start_child(APP, ["tool"], source="app_context")
        return refused.value.reason, left

    assert _run(scenario()) == (sandboxed_child_host.NOT_ENABLED, 0)
    assert read == [] and prepared == []
    assert [r["outcome"] for r in admissions] == ["denied"]
    assert sandboxed_child_host.live_children(APP) == ()


def test_a_start_whose_grant_read_spans_a_disable_is_refused(
    monkeypatch, can_reap, admissions, prepared
) -> None:
    # The disable opens its fence, sweeps and closes it while the grant is read, so
    # its sweep never saw this start: the start's registration is refused.
    from kiro_crew.bot_chat_app_tools import app_stop_fence

    swept: list[int] = []

    async def disable() -> None:
        async with app_stop_fence(APP):
            swept.append(await sandboxed_child_host.stop_app_children(APP))

    async def scenario() -> str:
        loop = asyncio.get_running_loop()

        def grant_read_spanning_a_disable(_name: str) -> None:
            asyncio.run_coroutine_threadsafe(disable(), loop).result(FALLBACK_TIMEOUT_SECS)
            return None

        monkeypatch.setattr(
            children,
            "host",
            _Rebound(sandboxed_child_host, denial_cause=grant_read_spanning_a_disable),
        )
        with pytest.raises(children.SandboxedChildRefused) as refused:
            await children.start_child(APP, ["tool"], source="app_context")
        return refused.value.reason

    assert _run(scenario()) == sandboxed_child_host.NOT_ENABLED
    assert swept == [0] and prepared == []
    assert [r["outcome"] for r in admissions] == ["denied"]
    assert sandboxed_child_host.live_children(APP) == ()


_LEFT = "failed: 2 sandboxed child process tree(s) did not confirm they stopped"


def test_a_child_that_did_not_stop_is_a_teardown_and_uninstall_failure(monkeypatch) -> None:
    asked: list[str] = []

    async def left(name: str) -> int:
        asked.append(name)
        return 2

    monkeypatch.setattr(sandboxed_child_host, "stop_app_children", left)
    note = _run(teardown.stop_sandboxed_children(APP))
    assert note is not None and "2 sandboxed child" in note

    async def disabled(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"sandboxed_children": _LEFT}

    async def raised(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("the disable broke")

    async def nothing(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(teardown, "notify_app_disabled", nothing)
    monkeypatch.setattr(teardown, "loaded_hook_manifest", lambda _name: None)
    # ``on_app_disable`` stops the children and reports what is left ...
    monkeypatch.setattr(teardown, "on_app_disable", disabled)
    reported = _run(teardown.stop_app_hooks_for_uninstall(APP))
    # ... and when it raised, the teardown stops them itself.
    monkeypatch.setattr(teardown, "on_app_disable", raised)
    fell_back = _run(teardown.stop_app_hooks_for_uninstall(APP))
    assert asked == [APP, APP]
    assert any("2 sandboxed child" in failure for failure in reported.failures)
    assert any("2 sandboxed child" in failure for failure in fell_back.failures)


def test_disabling_an_app_stops_its_children_before_its_routes_go(monkeypatch) -> None:
    from kiro_crew.apps import hooks_integration

    order: list[str] = []

    async def left(name: str) -> int:
        order.append(f"children:{name}")
        return 2

    class _Routes:
        def deregister_app_routes(self, name: str) -> None:
            order.append(f"routes:{name}")

    class _Dispatcher:
        _cron_service = None

    monkeypatch.setattr(sandboxed_child_host, "stop_app_children", left)
    monkeypatch.setattr(hooks_integration, "_route_registry", _Routes())
    monkeypatch.setattr(hooks_integration, "_lifecycle_dispatcher", _Dispatcher())
    result = _run(
        hooks_integration.on_app_disable(
            APP, {"name": APP, "manifest": {}}, run_app_hooks=False, startup_stopped=True
        )
    )
    assert order == [f"children:{APP}", f"routes:{APP}"]
    assert result["sandboxed_children"] == _LEFT


def test_the_hook_reconciler_retries_a_teardown_that_left_a_child(monkeypatch) -> None:
    # A reload, a denied reinstall or an outside disable tears the app down through
    # the reconciler: a child left running keeps the record, so the next tick retries.
    from kiro_crew.apps import hook_reconcile, hooks_integration

    unloaded: list[str] = []

    async def disabled(_name: str, _app_info: Any, **_kwargs: Any) -> dict[str, Any]:
        hooks_integration.clear_loaded_hook_signature(APP)
        return {"sandboxed_children": _LEFT}

    monkeypatch.setattr(hook_reconcile, "on_app_disable", disabled)
    monkeypatch.setattr(hook_reconcile, "unload_app_modules", unloaded.append)

    async def scenario() -> tuple[bool, Any]:
        await hooks_integration.record_loaded_hook_signature(APP, {"name": APP, "manifest": {}})
        try:
            settled = await hook_reconcile._disable_loaded(APP, {"name": APP})
            return settled, hooks_integration.loaded_hook_signature(APP)
        finally:
            hooks_integration.clear_loaded_hook_signature(APP)

    settled, kept = _run(scenario())
    assert settled is False and kept is not None and unloaded == []


def test_the_hook_reconcilers_teardown_runs_inside_the_apps_stop_fence(monkeypatch) -> None:
    # A start parked between its grant read and its registration sees the fence the
    # reconciler opened, so it cannot register after this teardown swept the app.
    from kiro_crew.apps import hook_reconcile, hooks_integration

    seen: list[bool] = []

    async def disabled(_name: str, _app_info: Any, **_kwargs: Any) -> dict[str, Any]:
        seen.append(sandboxed_child_host.stop_state(APP).stopping)
        hooks_integration.clear_loaded_hook_signature(APP)
        return {}

    def unload(name: str) -> None:
        seen.append(sandboxed_child_host.stop_state(name).stopping)

    monkeypatch.setattr(hook_reconcile, "on_app_disable", disabled)
    monkeypatch.setattr(hook_reconcile, "unload_app_modules", unload)

    async def scenario() -> tuple[Any, bool, Any]:
        await hooks_integration.record_loaded_hook_signature(APP, {"name": APP, "manifest": {}})
        try:
            before = sandboxed_child_host.stop_state(APP)
            settled = await hook_reconcile._disable_loaded(APP, {"name": APP})
            return before, settled, sandboxed_child_host.stop_state(APP)
        finally:
            hooks_integration.clear_loaded_hook_signature(APP)

    before, settled, after = _run(scenario())
    assert settled is True and seen == [True, True]
    assert after.epoch > before.epoch and not after.stopping


def test_gateway_shutdown_stops_every_app_child(monkeypatch) -> None:
    from kiro_crew.apps import hooks_integration

    stopped: list[bool] = []

    async def stop_all() -> int:
        stopped.append(True)
        return 0

    async def nothing(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(sandboxed_child_host, "stop_all_children", stop_all)
    monkeypatch.setattr(hooks_integration, "list_apps", lambda: [])
    monkeypatch.setattr(hooks_integration, "_stop_spawned_backends", nothing)
    _run(hooks_integration.on_gateway_shutdown())
    assert stopped == [True]


class _HeldChild(_FakeChild):
    """A child whose tree never confirms it is gone; asking it to stop sets *asked*."""

    def __init__(self, asked: asyncio.Event) -> None:
        super().__init__(confirms=False)
        self.asked = asked

    def _request_stop(self, reason: str) -> None:
        super()._request_stop(reason)
        self.asked.set()

    async def _until_stopped(self) -> bool:
        await asyncio.Event().wait()  # only the shutdown's own cut ends this wait
        return False


def test_gateway_shutdown_cuts_the_child_wait_beside_the_backend_sweep(monkeypatch) -> None:
    # The backend sweep here returns only once the child sweep has asked its child to
    # stop, so the two must run together; and the child never confirms, so shutdown
    # returns only if the child wait is cut at the shared budget.
    from kiro_crew.apps import hooks_integration

    monkeypatch.setattr(sandboxed_child_host, "_REGISTRY", sandboxed_child_host._Registry())
    monkeypatch.setattr(hooks_integration, "_BACKEND_STOP_BUDGET_SECS", 0)
    monkeypatch.setattr(hooks_integration, "list_apps", lambda: [])

    async def scenario() -> list[str]:
        asked = asyncio.Event()
        held = _HeldChild(asked)
        assert sandboxed_child_host.register(APP, held, sandboxed_child_host.stop_state(APP))

        async def backends() -> None:
            await asyncio.wait_for(asked.wait(), FALLBACK_TIMEOUT_SECS)

        monkeypatch.setattr(hooks_integration, "_stop_spawned_backends", backends)
        await hooks_integration.on_gateway_shutdown()
        sandboxed_child_host.unregister(APP, held)
        return held.reasons

    assert _run(scenario()) == [sandboxed_child_host.TEARDOWN]


# ── the level ───────────────────────────────────────────────────────────────


def test_the_sdk_names_and_the_context_seam_are_level_29() -> None:
    for name in ("start_sandboxed_child", "SandboxedChild", "SandboxedChildRefused"):
        assert sdk._EXPORT_LEVELS[name] == 29 <= sdk.SDK_LEVEL, name
        assert getattr(sdk, name) is getattr(children, name)
    assert sdk.SandboxedChildRefused is sandboxed_child_host.SandboxedChildRefused
    assert issubclass(sdk.SandboxedChildRefused, PermissionError)
