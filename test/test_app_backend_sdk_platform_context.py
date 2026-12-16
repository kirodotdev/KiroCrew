"""The backend SDK resolves a spawned backend's platform context itself (seam level 21).

A spawned app backend runs no boot. On a profile other than standalone, the SDK's
spawn, git hook, scrub and audit names would otherwise reach the sandbox and the
redaction with no context and raise ``PlatformCompositionError``. What is pinned:
each of those names resolves the context before its control runs; the context is
composed and checked as boot does it, but only its policy slots are installed, over
the public default for every other slot, so the app's process holds no edition
credential provider and every credential lookup refuses; none of boot's
registrations run; a composition boot refuses is refused before anything is
prepared; an installed context is kept; a policy file changed after the SDK installed
its context binds the next call, and a recompose that fails keeps the policy in force;
the standalone default of a cache-only process reloads its governance alone the same way,
and one that is not cache-only is kept; and a later boot still boots in full.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import threading

import pytest

from kiro_crew import git_config_hooks, publish_governance, sandbox
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps import scrub_sdk
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers import worktree
from kiro_crew.platform import bootstrap, update_governance
from kiro_crew.platform.context import (
    PROFILE_ENTERPRISE,
    PlatformCompositionError,
    PlatformContext,
    current_context,
    installed_context,
    set_context,
)
from kiro_crew.platform.interfaces import SessionPrincipal
from kiro_crew.platform.interfaces_runtime import BrowserCredentialTarget
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


class _EditionCredentialProvider:
    """A stand-in for an edition's credential-bearing provider: any lookup on it answers."""

    def __getattr__(self, name: str):
        if name.startswith("__"):
            raise AttributeError(name)
        raise AssertionError(f"the app process reached the edition's credential provider: {name}")


#: The slots an edition fills with a provider that can mint or hand out a credential.
_CREDENTIAL_SLOTS = ("identity", "agent_identity", "browser_credentials")


class _Composed:
    """The enterprise profile, with one companion that composes and no context installed."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        default = bootstrap.build_default_context(KiroCrewConfig(), profile=PROFILE_ENTERPRISE)
        self.context = dataclasses.replace(
            default, **{slot: _EditionCredentialProvider() for slot in _CREDENTIAL_SLOTS}
        )
        self.registered: list[str] = []
        self.discovered = 0
        monkeypatch.setattr(
            self.context.providers,
            "register_acp_backends",
            lambda: self.registered.append("acp"),
        )
        monkeypatch.setattr(
            self.context.publish,
            "register_publish_providers",
            lambda: self.registered.append("publish"),
        )
        monkeypatch.setenv("KIROCREW_PROFILE", "enterprise")
        monkeypatch.setattr(bootstrap, "plugin_entry_points", lambda: [object()])
        monkeypatch.setattr(bootstrap, "discover_companion_context", self._discover)

    def _discover(self, profile, cfg, **_kwargs):
        assert profile == PROFILE_ENTERPRISE
        self.discovered += 1
        return self.context


@pytest.fixture
def composed(monkeypatch) -> _Composed:
    return _Composed(monkeypatch)


def _carries_only_the_policy_of(ctx, composed) -> bool:
    """Whether *ctx* holds *composed*'s policy slots and the public default everywhere else."""
    default = bootstrap.build_default_context(KiroCrewConfig(), profile=composed.profile)
    carriers = {"contract_version", "profile", "cfg"}
    for field in dataclasses.fields(ctx):
        value = getattr(ctx, field.name)
        if field.name in bootstrap.UNBOOTED_POLICY_SLOTS:
            if value is not getattr(composed, field.name):
                return False
        elif field.name not in carriers and type(value) is not type(getattr(default, field.name)):
            return False
    return ctx.profile == composed.profile


def _recording_spawner(seen: list[object]):
    def spawn(argv, mode, **_kwargs):
        seen.append(current_context())
        return list(argv), {}, None

    return spawn


def test_a_spawn_name_runs_under_the_context_boot_would_compose(composed, monkeypatch) -> None:
    seen: list[object] = []
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", _recording_spawner(seen))

    sdk.sandboxed_argv(["true"])
    sdk.sandboxed_argv(["true"])

    assert len(seen) == 2 and seen[0] is seen[1]
    assert _carries_only_the_policy_of(seen[0], composed.context)
    assert composed.discovered == 1
    assert composed.registered == []
    assert bootstrap._BOOTED is False


def test_an_async_spawn_name_resolves_it_off_the_event_loop(composed, monkeypatch) -> None:
    seen: list[object] = []
    resolved_on: list[threading.Thread] = []
    real_resolve = bootstrap.resolve_context_unbooted

    def recording_resolve():
        resolved_on.append(threading.current_thread())
        return real_resolve()

    async def spawn_async(argv, mode, **_kwargs):
        seen.append(current_context())
        return list(argv), {}, None

    monkeypatch.setattr(bootstrap, "resolve_context_unbooted", recording_resolve)
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv_async", spawn_async)

    async def main() -> threading.Thread:
        await asyncio.wait_for(sdk.sandboxed_argv_async(["true"]), FALLBACK_TIMEOUT_SECS)
        return threading.current_thread()

    loop_thread = asyncio.run(main())

    assert len(seen) == 1 and _carries_only_the_policy_of(seen[0], composed.context)
    assert len(resolved_on) == 1 and resolved_on[0] is not loop_thread
    assert composed.registered == []


def test_the_scrub_and_audit_names_resolve_it_too(composed, monkeypatch) -> None:
    assert sdk.scrub_outbound("plain words").text == "plain words"
    assert _carries_only_the_policy_of(installed_context(), composed.context)

    monkeypatch.setenv("KIROCREW_APP_NAME", "probe-app")
    sdk.audit_log()
    assert composed.discovered == 1
    assert composed.registered == []


def test_the_app_process_holds_no_credential_provider_and_every_lookup_refuses(
    composed, monkeypatch
) -> None:
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", _recording_spawner([]))
    sdk.sandboxed_argv(["true"])
    ctx = installed_context()
    assert ctx is not None and ctx is not composed.context

    # The edition's policy is what the SDK's controls run under...
    for slot in bootstrap.UNBOOTED_POLICY_SLOTS:
        assert getattr(ctx, slot) is getattr(composed.context, slot), slot
    # ...and none of its credential-bearing providers reached the app's process.
    for slot in _CREDENTIAL_SLOTS:
        assert not isinstance(getattr(ctx, slot), _EditionCredentialProvider), slot
    assert _carries_only_the_policy_of(ctx, composed.context)

    principal = SessionPrincipal(surface="app", subject="probe-app", session_key="app:probe")
    assert ctx.agent_identity.enabled() is False
    assert ctx.agent_identity.workload_identity() is None
    assert asyncio.run(ctx.agent_identity.vend_workload_access_token(principal)) is None
    assert asyncio.run(ctx.agent_identity.vend_gateway_inbound_token(principal)) is None
    assert ctx.identity.credential_watch_paths() == []
    assert ctx.identity.credential_freshness() is None
    assert ctx.identity.preflight_checks() == []
    target = BrowserCredentialTarget(kind="kiro_chromium", headless=True, reason="start")
    assert list(ctx.browser_credentials.cookies(target)) == []
    assert ctx.browser_credentials.fingerprint() is None


def test_every_slot_outside_the_policy_is_the_public_default() -> None:
    # A slot added to the context later is a public default in the app's process
    # unless it is named a policy slot, so a new credential provider cannot ride in.
    names = {field.name for field in dataclasses.fields(PlatformContext)}
    assert set(bootstrap.UNBOOTED_POLICY_SLOTS) <= names
    assert not set(bootstrap.UNBOOTED_POLICY_SLOTS) & set(_CREDENTIAL_SLOTS)


class _Refused(Exception):
    pass


def _refuse() -> None:
    raise _Refused


def _never(*_args, **_kwargs):
    raise AssertionError("ran before the platform context was resolved")


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda: sdk.sandboxed_argv(["true"]), id="sandboxed_argv"),
        pytest.param(lambda: sdk.run_sandboxed(["true"]), id="run_sandboxed"),
        pytest.param(lambda: sdk.git_hook_disable_args("."), id="git_hook_disable_args"),
        pytest.param(lambda: sdk.scrub_outbound("text"), id="scrub_outbound"),
        pytest.param(lambda: sdk.audit_log("probe-app"), id="audit_log"),
        pytest.param(
            lambda: asyncio.run(sdk.sandboxed_argv_async(["true"])), id="sandboxed_argv_async"
        ),
        pytest.param(
            lambda: asyncio.run(sdk.run_sandboxed_async(["true"])), id="run_sandboxed_async"
        ),
        pytest.param(
            lambda: asyncio.run(sdk.git_hook_disable_args_async(".")),
            id="git_hook_disable_args_async",
        ),
        pytest.param(lambda: sdk.effective_sandbox_mode("standard"), id="effective_sandbox_mode"),
        pytest.param(lambda: sdk.checkout_filter_reason("."), id="checkout_filter_reason"),
        pytest.param(
            lambda: sdk.publish_denied_reason(object(), "probe-destination"),
            id="publish_denied_reason",
        ),
        pytest.param(lambda: sdk.run_git_isolated(["status"], "."), id="run_git_isolated"),
        pytest.param(lambda: sdk.nested_repo_driver_reason("."), id="nested_repo_driver_reason"),
    ],
)
def test_every_name_that_reaches_the_context_resolves_it_before_its_control(
    call, monkeypatch
) -> None:
    monkeypatch.setattr(bootstrap, "resolve_context_unbooted", _refuse)
    for owner, name in (
        (sandbox, "sandboxed_spawn_argv"),
        (sandbox, "sandboxed_spawn_argv_async"),
        (git_config_hooks, "config_hook_disable_args_sandboxed"),
        (git_config_hooks, "config_hook_disable_args_sandboxed_async"),
        (git_config_hooks, "run_sandboxed_git"),
        (update_governance, "nested_repo_exec_driver_reason"),
        (scrub_sdk.ScrubSDK, "outbound"),
        (sandbox, "effective_sandbox_mode"),
        (worktree, "_checkout_filter"),
        (worktree, "_run_git"),
        (sandbox, "enclosing_sandbox_tier"),
        (sandbox, "credential_mask_applies"),
        (publish_governance, "publish_denied_reason"),
    ):
        monkeypatch.setattr(owner, name, _never)

    with pytest.raises(_Refused):
        call()


def test_a_composition_boot_refuses_is_refused_before_anything_is_prepared(monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_PROFILE", "enterprise")
    monkeypatch.setattr(bootstrap, "plugin_entry_points", lambda: [])
    monkeypatch.setattr("kiro_crew.platform.discovery.plugin_entry_points", lambda: [])
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", _never)

    with pytest.raises(PlatformCompositionError):
        sdk.sandboxed_argv(["true"])
    with pytest.raises(PlatformCompositionError):
        sdk.scrub_outbound("text")
    assert installed_context() is None


@pytest.mark.parametrize("cache_only", ["", "1"], ids=["default", "cache-only"])
def test_an_installed_context_is_kept(monkeypatch, tmp_path, cache_only) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew"))
    installed = bootstrap.build_default_context(KiroCrewConfig())
    set_context(installed)
    monkeypatch.setenv("KIROCREW_POLICY_CACHE_ONLY", cache_only)
    # Counted, not raising: a recompose swallows an exception and keeps the context.
    served = _ServedPolicy(monkeypatch)
    monkeypatch.setattr(bootstrap, "discover_companion_context", _never)
    seen: list[object] = []
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", _recording_spawner(seen))

    sdk.sandboxed_argv(["true"])
    # A context the SDK did not install is never recomposed, whatever file moves.
    _write_home_policy(tmp_path, "standard")
    sdk.sandboxed_argv(["true"])

    assert seen == [installed, installed]
    assert served.loads == 0


def _write_home_policy(tmp_path, floor: str) -> None:
    """A valid home ``security_policy.json`` setting the governed sandbox floor."""
    from kiro_crew.platform import governance

    path = governance._policy_home_path()
    assert path.is_relative_to(tmp_path)
    doc = {"version": 1, "boot": {"fail_closed": True}, "sandbox": {"min_level": floor}}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")


def _governed_by_the_home_policy(composed: _Composed) -> object:
    """Make the companion compose its governance from the policy files, as one does."""
    from kiro_crew.platform.governance import load_security_policy

    ceiling = load_security_policy()
    composed.context = dataclasses.replace(composed.context, governance=ceiling)
    return ceiling


def test_a_policy_file_changed_after_the_sdk_composed_binds_the_next_call(
    composed, monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew"))
    seen: list[object] = []
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", _recording_spawner(seen))
    sdk.sandboxed_argv(["true"])
    first = seen[0].governance

    _write_home_policy(tmp_path, "standard")
    tighter = _governed_by_the_home_policy(composed)
    assert tighter is not None and tighter != first
    sdk.sandboxed_argv(["true"])
    sdk.sandboxed_argv(["true"])

    assert seen[1].governance is tighter
    assert seen[2] is seen[1]
    assert _carries_only_the_policy_of(seen[1], composed.context)
    assert composed.discovered == 2
    assert composed.registered == []


def test_a_recompose_that_fails_keeps_the_policy_in_force_and_warns_once(
    composed, monkeypatch, tmp_path, caplog
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew"))
    seen: list[object] = []
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", _recording_spawner(seen))
    sdk.sandboxed_argv(["true"])

    def _refused(*_args, **_kwargs):
        raise PlatformCompositionError("source https://policy.invalid/doc?sig=hidden refused")

    monkeypatch.setattr(bootstrap, "discover_companion_context", _refused)
    _write_home_policy(tmp_path, "standard")
    with caplog.at_level(logging.WARNING, logger=bootstrap.__name__):
        sdk.sandboxed_argv(["true"])
        sdk.sandboxed_argv(["true"])

    assert seen[1] is seen[0] and seen[2] is seen[0]
    warned = [r for r in caplog.records if r.name == bootstrap.__name__]
    assert len(warned) == 1 and warned[0].levelno == logging.WARNING
    assert "PlatformCompositionError" in warned[0].getMessage()
    assert "policy.invalid" not in caplog.text and warned[0].exc_info is None


def test_a_cache_metadata_rewrite_after_a_success_composes_nothing(
    composed, monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew"))
    from kiro_crew.platform import policy_distribution

    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", _recording_spawner([]))
    sdk.sandboxed_argv(["true"])
    meta = policy_distribution.cache_dir() / "policy.meta.json"
    meta.parent.mkdir(parents=True, exist_ok=True)
    meta.write_text("{}", encoding="utf-8")
    sdk.sandboxed_argv(["true"])

    assert composed.discovered == 1


class _ServedPolicy:
    """``bootstrap.load_security_policy`` answering whatever ``ceiling`` holds, counted."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.ceiling: object = None
        self.loads = 0
        monkeypatch.setattr(bootstrap, "load_security_policy", self)
        # The standalone default never takes boot's composition and gates.
        monkeypatch.setattr(bootstrap, "_compose_unbooted", _never)

    def __call__(self) -> object:
        self.loads += 1
        return self.ceiling


def _a_ceiling(tmp_path) -> object:
    from kiro_crew.platform.governance import load_security_policy

    _write_home_policy(tmp_path, "standard")
    ceiling = load_security_policy()
    assert ceiling is not None
    return ceiling


def test_a_cache_only_standalone_default_reloads_its_governance_when_a_file_changes(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew"))
    tighter = _a_ceiling(tmp_path)
    served = _ServedPolicy(monkeypatch)
    monkeypatch.setenv("KIROCREW_POLICY_CACHE_ONLY", "1")
    default = current_context()
    seen: list[object] = []
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", _recording_spawner(seen))

    sdk.sandboxed_argv(["true"])
    served.ceiling = tighter
    # A different floor changes the file's size, so its stamp moves.
    _write_home_policy(tmp_path, "strict")
    sdk.sandboxed_argv(["true"])
    sdk.sandboxed_argv(["true"])

    assert seen[0] is default
    assert seen[1] is not default and seen[1].governance is tighter
    assert seen[2] is seen[1]
    for field in dataclasses.fields(PlatformContext):
        if field.name not in ("governance", "capability_manager"):
            assert getattr(seen[1], field.name) is getattr(default, field.name), field.name
    assert bootstrap._BOOTED is False


def test_the_first_sdk_call_of_a_cache_only_process_reads_the_cache_now(
    monkeypatch, tmp_path
) -> None:
    # The default can be built before any SDK call; a push in between still binds.
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew"))
    tighter = _a_ceiling(tmp_path)
    served = _ServedPolicy(monkeypatch)
    monkeypatch.setenv("KIROCREW_POLICY_CACHE_ONLY", "1")
    current_context()
    served.ceiling = tighter
    seen: list[object] = []
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", _recording_spawner(seen))

    sdk.sandboxed_argv(["true"])
    sdk.sandboxed_argv(["true"])

    assert seen[0].governance is tighter and seen[1] is seen[0]
    assert served.loads == 2


def test_a_failed_reload_keeps_the_cache_only_default_in_force(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew"))
    served = _ServedPolicy(monkeypatch)
    monkeypatch.setenv("KIROCREW_POLICY_CACHE_ONLY", "1")
    default = current_context()
    seen: list[object] = []
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", _recording_spawner(seen))

    def _unusable() -> object:
        served.loads += 1
        raise PlatformCompositionError("the cached ceiling is unusable")

    monkeypatch.setattr(bootstrap, "load_security_policy", _unusable)
    sdk.sandboxed_argv(["true"])

    # The default's build, then the reload that failed.
    assert seen == [default] and served.loads == 2


def test_a_standalone_default_that_is_not_cache_only_stays_as_it_is(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew"))
    tighter = _a_ceiling(tmp_path)
    served = _ServedPolicy(monkeypatch)
    monkeypatch.delenv("KIROCREW_POLICY_CACHE_ONLY", raising=False)
    default = current_context()
    seen: list[object] = []
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", _recording_spawner(seen))

    sdk.sandboxed_argv(["true"])
    served.ceiling = tighter
    _write_home_policy(tmp_path, "strict")
    sdk.sandboxed_argv(["true"])

    assert seen == [default, default]
    assert served.loads == 1


def test_a_later_boot_still_boots_in_full(composed, monkeypatch) -> None:
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", _recording_spawner([]))
    sdk.sandboxed_argv(["true"])
    assert composed.registered == []

    assert bootstrap.boot_platform(KiroCrewConfig()) is composed.context

    assert composed.registered == ["acp", "publish"]
    assert bootstrap._BOOTED is True
