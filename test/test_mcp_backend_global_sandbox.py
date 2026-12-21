"""A shared MCP backend runs inside the one global sandbox, or per chat.

``backend._sandboxed_backend_argv`` wraps every backend but the ones the daemon
attests as Kiro Crew's own managed servers in the ``standard`` profile each chat's agent runs in, with the
backend's private temp dir writable, then in its cgroup scope. A host that needs
a sandbox and cannot build one, or a plain declared key the launcher would drop,
or a dynamic-loader variable refuses the share, and the daemon answers that as a missing target so the stub
runs the server per chat, vault-resolved keys included. Windows and a host
with no confinement keep the direct exec.
The wrap itself is faked here: a test worker is already inside the sandbox, so a
nested one cannot be built (the real run is proven on a host outside it).
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from kiro_crew import sandbox as sandbox_facade
from kiro_crew.mcp_gateway import backend

#: Opts this module out of the conftest guard that spawns backends unwrapped.
BACKEND_SANDBOX = True


@pytest.fixture(autouse=True)
def _a_host_with_a_sandbox(_floor_monkeypatch):
    """These cases are about Linux and macOS; the Windows one sets its own platform."""
    from kiro_crew import platform_compat

    _floor_monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)


@pytest.fixture
def launcher(tmp_path) -> str:
    path = tmp_path / "launcher.py"
    path.write_text("")
    return str(path)


@pytest.fixture
def wraps(monkeypatch, launcher):
    """Every ``wrap_argv_async`` call, answered by a fake launcher file this test owns."""
    import kiro_crew.sandbox_spawn as spawn

    calls: list[dict] = []

    async def _wrap(argv, _prepare=None, **kwargs):
        calls.append({"argv": list(argv), **kwargs})
        return ["/launcher", *argv], launcher

    monkeypatch.setattr(spawn, "wrap_argv_async", _wrap)
    monkeypatch.setattr("kiro_crew.sandbox.cgroup_scope_argv", lambda argv: ["scope", *argv])
    return calls


def _run(
    server: str,
    env: dict | None = None,
    tmp: Path | None = Path("/run/t/abc"),
    secrets: tuple[str, ...] = (),
    managed: bool = False,
):
    return asyncio.run(
        backend._sandboxed_backend_argv(
            ["npx", "-y", "srv"],
            env or {},
            tmp,
            secrets,
            server=server,
            managed_control_plane=managed,
        )
    )


def test_a_shared_backend_gets_the_standard_profile_its_temp_and_a_cgroup(wraps, launcher):
    argv, cleanup, sandboxed = _run("weather")

    assert argv == ["scope", "/launcher", "npx", "-y", "srv"]
    assert (cleanup, sandboxed) == (launcher, True)
    assert wraps == [
        {
            "argv": ["npx", "-y", "srv"],
            "mode": "standard",
            "forward_ssh_auth_sock": False,
            "extra_writable_dirs": (str(Path("/run/t/abc")),),
        }
    ]


def test_an_attested_managed_server_keeps_the_direct_exec(wraps):
    assert _run("kirocrew-core", managed=True) == (["npx", "-y", "srv"], None, False)
    assert wraps == []


def test_a_reserved_name_without_the_attestation_is_wrapped(wraps):
    """A declaration can carry any name; only the daemon's attestation exempts it."""
    _argv, _cleanup, sandboxed = _run("kirocrew-computer")

    assert sandboxed is True


@pytest.mark.parametrize("key", ["LD_PRELOAD", "LD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES"])
def test_a_loader_variable_keeps_the_server_per_chat(wraps, key, monkeypatch):
    monkeypatch.delenv(key, raising=False)

    with pytest.raises(backend.BackendSandboxRefused, match=key):
        _run("weather", {key: "/opt/lib/x.so"})
    assert wraps == []


def test_the_daemons_own_loader_path_does_not_refuse(wraps, monkeypatch):
    """The host's own value already loads into gatewayd; refusing it would refuse every share."""
    monkeypatch.setenv("LD_LIBRARY_PATH", "/usr/local/cuda/lib64")

    _argv, _cleanup, sandboxed = _run("weather", {"LD_LIBRARY_PATH": "/usr/local/cuda/lib64"})

    assert sandboxed is True


def test_no_sandbox_on_a_host_that_needs_one_refuses_the_share(monkeypatch):
    import kiro_crew.sandbox_spawn as spawn
    from kiro_crew.sandbox import SandboxUnavailableError

    async def _unavailable(argv, **kwargs):
        raise SandboxUnavailableError("no backend")

    monkeypatch.setattr(spawn, "wrap_argv_async", _unavailable)

    with pytest.raises(backend.BackendSandboxRefused, match="no sandbox"):
        _run("weather")


@pytest.fixture
def unbooted_enterprise(monkeypatch):
    """gatewayd's state on an edition host: the enterprise profile, one companion, no boot."""
    import dataclasses

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.platform import bootstrap
    from kiro_crew.platform.context import PROFILE_ENTERPRISE

    default = bootstrap.build_default_context(KiroCrewConfig(), profile=PROFILE_ENTERPRISE)
    composed = dataclasses.replace(default)
    monkeypatch.setenv("KIROCREW_PROFILE", "enterprise")
    monkeypatch.setattr(bootstrap, "plugin_entry_points", lambda: [object()])
    monkeypatch.setattr(
        bootstrap, "discover_companion_context", lambda profile, cfg, **_kwargs: composed
    )
    return composed


def _governed_wrap(monkeypatch, launcher, seen: list) -> None:
    """A ``wrap_argv`` that reads the governance floor as the real one does, then records.

    The real ``wrap_argv_async`` runs it, on the worker thread it builds the wrap on.
    """
    from kiro_crew import sandbox_tiers
    from kiro_crew.platform.context import current_context

    def _wrap(argv, **kwargs):
        sandbox_tiers._governance_sandbox_floor()
        seen.append(current_context())
        return ["/launcher", *argv], launcher

    monkeypatch.setattr(sandbox_facade, "wrap_argv", _wrap)
    monkeypatch.setattr("kiro_crew.sandbox.cgroup_scope_argv", lambda argv: ["scope", *argv])


def test_an_unbooted_edition_daemon_shares_under_the_editions_policy(
    unbooted_enterprise, monkeypatch, launcher
):
    """gatewayd runs no boot; the wrap still reads the edition's governance, so it shares."""
    from kiro_crew.platform import bootstrap

    seen: list = []
    _governed_wrap(monkeypatch, launcher, seen)

    argv, _cleanup, sandboxed = _run("weather")

    assert sandboxed is True and argv[:2] == ["scope", "/launcher"]
    assert seen[0].governance is unbooted_enterprise.governance
    assert seen[0].sandbox is unbooted_enterprise.sandbox
    # Only the policy slots: none of boot's registrations ran in the daemon.
    assert bootstrap._BOOTED is False


def test_an_edition_that_will_not_compose_still_refuses_the_share(
    unbooted_enterprise, monkeypatch, launcher
):
    """Fail-closed: no permissive default stands in; the server runs per chat."""
    from kiro_crew.platform import bootstrap
    from kiro_crew.platform.context import PlatformCompositionError

    def _refuse(profile, cfg, **_kwargs):
        raise PlatformCompositionError("companion refused")

    monkeypatch.setattr(bootstrap, "discover_companion_context", _refuse)
    seen: list = []
    _governed_wrap(monkeypatch, launcher, seen)

    with pytest.raises(backend.BackendSandboxRefused, match="companion refused"):
        _run("weather")
    assert seen == []


def test_each_unbooted_wrap_reads_the_ceiling_composed_now(
    unbooted_enterprise, monkeypatch, launcher
):
    """A ceiling tightened after the first wrap binds the next one, not the first one's."""
    import dataclasses

    from kiro_crew.platform import bootstrap
    from kiro_crew.platform import governance as gov

    seen: list = []
    _governed_wrap(monkeypatch, launcher, seen)
    _run("weather")

    ceiling = gov.GovernanceCeiling(
        version=gov.POLICY_VERSION, boot=gov.BootControls(), controls={}
    )
    tightened = dataclasses.replace(unbooted_enterprise, governance=ceiling)
    monkeypatch.setattr(
        bootstrap, "discover_companion_context", lambda profile, cfg, **_kwargs: tightened
    )
    _run("weather")

    assert seen[0].governance is unbooted_enterprise.governance
    assert seen[1].governance is tightened.governance


def test_a_context_installed_elsewhere_is_kept_across_wraps(
    unbooted_enterprise, monkeypatch, launcher
):
    """An installed context is the one every wrap reads; nothing is composed over it."""
    from kiro_crew.platform import bootstrap
    from kiro_crew.platform.context import set_context

    def _no_discovery(profile, cfg, **_kwargs):
        raise AssertionError("discovery ran for an installed context")

    monkeypatch.setattr(bootstrap, "discover_companion_context", _no_discovery)
    set_context(unbooted_enterprise)
    seen: list = []
    _governed_wrap(monkeypatch, launcher, seen)

    _run("weather")
    _run("weather")

    assert seen[0] is unbooted_enterprise and seen[1] is unbooted_enterprise


def test_a_recompose_that_is_refused_refuses_the_share(unbooted_enterprise, monkeypatch, launcher):
    """Fail-closed after a success: the earlier context never stands in for a refused one."""
    from kiro_crew.platform import bootstrap
    from kiro_crew.platform.context import PlatformCompositionError

    seen: list = []
    _governed_wrap(monkeypatch, launcher, seen)
    _run("weather")

    def _refuse(profile, cfg, **_kwargs):
        raise PlatformCompositionError("companion refused")

    monkeypatch.setattr(bootstrap, "discover_companion_context", _refuse)
    with pytest.raises(backend.BackendSandboxRefused, match="companion refused"):
        _run("weather")
    assert len(seen) == 1


def test_the_wraps_policy_reaches_no_reader_outside_the_wrap(
    unbooted_enterprise, monkeypatch, launcher
):
    """Nothing is installed process-wide: every other reader keeps the fail-closed refusal."""
    import threading

    import kiro_crew.sandbox_spawn as spawn
    from kiro_crew.platform.context import (
        PlatformCompositionError,
        current_context,
        installed_context,
    )

    outside: list = []

    def _read_elsewhere():
        try:
            outside.append(current_context())
        except PlatformCompositionError as exc:
            outside.append(exc)

    seen: list = []
    _governed_wrap(monkeypatch, launcher, seen)
    inner = spawn.wrap_argv

    def _wrap_and_read_elsewhere(argv, **kwargs):
        reader = threading.Thread(target=_read_elsewhere)
        reader.start()
        reader.join(timeout=30)
        return inner(argv, **kwargs)

    monkeypatch.setattr(sandbox_facade, "wrap_argv", _wrap_and_read_elsewhere)

    _argv, _cleanup, sandboxed = _run("weather")

    assert sandboxed is True and seen[0].governance is unbooted_enterprise.governance
    assert len(outside) == 1 and isinstance(outside[0], PlatformCompositionError)
    assert installed_context() is None
    with pytest.raises(PlatformCompositionError):
        current_context()


def test_a_ceiling_cache_is_not_carried_across_the_wraps_scope(
    unbooted_enterprise, monkeypatch, launcher
):
    """Inside the wrap a ceiling-keyed cache reads its own key; outside, the key never moves."""
    import kiro_crew.sandbox_spawn as spawn
    from kiro_crew.platform.context import governance_generation

    seen: list = []
    _governed_wrap(monkeypatch, launcher, seen)
    inner = spawn.wrap_argv
    generations = [governance_generation()]

    def _wrap_and_record(argv, **kwargs):
        generations.append(governance_generation())
        return inner(argv, **kwargs)

    monkeypatch.setattr(sandbox_facade, "wrap_argv", _wrap_and_record)

    _run("weather")
    generations.append(governance_generation())

    before, inside, after = generations
    assert inside != before and before == after


def test_the_wraps_profile_reads_never_reach_the_process_wide_store(
    unbooted_enterprise, monkeypatch, launcher
):
    """A profile read under the wrap's ceiling loads the scope's own store, not the shared one.

    Were the shared store reloaded under that ceiling, an app call outside the wrap
    that met the reload lock would be served the scoped snapshot.
    """
    import kiro_crew.sandbox_spawn as spawn
    from kiro_crew.platform import governance_profiles as gp

    seen: list = []
    _governed_wrap(monkeypatch, launcher, seen)
    inner = spawn.wrap_argv
    shared_before = gp._STORE.snapshot()
    generation_before = gp._profile_generation()
    read_inside: list = []

    def _wrap_and_read_profiles(argv, **kwargs):
        read_inside.append(gp.resolve_active_scope("dashboard:chat-1"))
        return inner(argv, **kwargs)

    monkeypatch.setattr(sandbox_facade, "wrap_argv", _wrap_and_read_profiles)

    _argv, _cleanup, sandboxed = _run("weather")

    assert sandboxed is True and len(read_inside) == 1
    assert gp._STORE.snapshot() is shared_before
    assert gp._profile_generation() == generation_before


def test_a_standalone_wrap_reads_the_process_wide_profile_store(monkeypatch, launcher):
    """With the process's own context answering, the wrap runs unscoped and warms the shared store.

    A scope there would load profiles only into its own store and leave the shared one
    cold for the next app call.
    """
    import kiro_crew.sandbox_spawn as spawn
    from kiro_crew.platform import governance_profiles as gp
    from kiro_crew.platform.context import active_scope

    gp.reset_store()
    seen: list = []
    _governed_wrap(monkeypatch, launcher, seen)
    inner = spawn.wrap_argv
    inside: list = []

    def _wrap_and_read_profiles(argv, **kwargs):
        gp.resolve_active_scope("dashboard:chat-1")
        inside.append(active_scope())
        return inner(argv, **kwargs)

    monkeypatch.setattr(sandbox_facade, "wrap_argv", _wrap_and_read_profiles)

    _argv, _cleanup, sandboxed = _run("weather")

    assert sandboxed is True and inside == [None]
    assert gp._STORE.snapshot().loaded is True
    gp.reset_store()


def test_a_profile_dir_that_cannot_be_read_keeps_the_bound_profile_in_the_wrap(
    unbooted_enterprise, monkeypatch, launcher, tmp_path
):
    """The scope's store starts from the shared snapshot, so a read failure is not a cold load."""
    import json

    import kiro_crew.sandbox_spawn as spawn
    from kiro_crew.platform import governance_profiles as gp

    profiles = tmp_path / "profiles"
    profiles.mkdir()
    (profiles / "dash-tight.json").write_text(
        json.dumps(
            {
                "name": "dash-tight",
                "bind": {"type": "surface", "id": "dashboard"},
                "tools": {"mode": "allow", "allow": ["fs_read"]},
            }
        )
    )
    monkeypatch.setattr(gp, "_PROFILES_DIR", profiles)
    gp.reset_store()
    outside = gp.resolve_active_scope("dashboard:chat-1")
    assert outside is not None and outside.name == "dash-tight"
    # The profiles path stops being a readable directory before the wrap reads it.
    unreadable = tmp_path / "not-a-dir"
    unreadable.write_text("")
    seen: list = []
    _governed_wrap(monkeypatch, launcher, seen)
    inner = spawn.wrap_argv
    read_inside: list = []

    def _wrap_and_read_profiles(argv, **kwargs):
        monkeypatch.setattr(gp, "_PROFILES_DIR", unreadable)
        read_inside.append(gp.resolve_active_scope("dashboard:chat-1"))
        return inner(argv, **kwargs)

    monkeypatch.setattr(sandbox_facade, "wrap_argv", _wrap_and_read_profiles)

    _run("weather")

    assert read_inside[0] is not None and read_inside[0].name == "dash-tight"
    gp.reset_store()


def test_a_plain_declared_key_the_launcher_drops_keeps_the_server_per_chat(wraps, launcher):
    with pytest.raises(backend.BackendSandboxRefused, match="AWS_SECRET_ACCESS_KEY"):
        _run("aws-tool", {"AWS_SECRET_ACCESS_KEY": "x"})
    # The launcher built for the refused share is removed.
    assert not Path(launcher).exists()


def test_a_vault_resolved_key_the_launcher_drops_still_refuses_and_names_it(wraps, caplog):
    """No third-party backend starts unwrapped where a sandbox applies, vault or not."""
    env = {"AWS_SECRET_ACCESS_KEY": "resolved-value", "AWS_SESSION_TOKEN": "resolved-value"}
    secrets = ("AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")

    with caplog.at_level("WARNING", logger=backend.logger.name):
        with pytest.raises(backend.BackendSandboxRefused):
            _run("aws-tool", env, secrets=secrets)

    assert "AWS_SECRET_ACCESS_KEY, AWS_SESSION_TOKEN" in caplog.text
    assert "resolved-value" not in caplog.text


def test_a_declared_python_path_reaches_the_server(wraps):
    """The Python environment is kept, as it is unwrapped, so a ``-m`` server still imports."""
    _argv, _cleanup, sandboxed = _run("py-tool", {"PYTHONPATH": "/opt/srv"})

    assert sandboxed is True
    assert "strip_python_env" not in wraps[0]


def test_windows_keeps_the_direct_exec(wraps, monkeypatch):
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    env = {"AWS_SECRET_ACCESS_KEY": "x"}

    assert _run("weather", env) == (["npx", "-y", "srv"], None, False)
    assert wraps == []


def test_a_named_ssh_agent_socket_is_forwarded_not_refused(wraps):
    _argv, _cleanup, sandboxed = _run("git-tool", {"SSH_AUTH_SOCK": "/tmp/agent.sock"})

    assert sandboxed is True
    assert wraps[0]["forward_ssh_auth_sock"] is True


def test_a_host_with_no_confinement_keeps_the_server_per_chat(monkeypatch):
    """A no-op wrap would run the shared backend wider than a per-chat copy."""
    import kiro_crew.sandbox_spawn as spawn

    async def _no_op(argv, **kwargs):
        return list(argv), None

    monkeypatch.setattr(spawn, "wrap_argv_async", _no_op)

    with pytest.raises(backend.BackendSandboxRefused, match="runs per chat"):
        _run("weather", {"AWS_SECRET_ACCESS_KEY": "x"})


@pytest.mark.parametrize("macos", [True, False], ids=["macos", "linux"])
@pytest.mark.parametrize(
    "argv",
    [["npx", "-y", "@playwright/mcp@latest"], ["npx", "-y", "chrome-devtools-mcp"]],
)
def test_a_browser_server_is_wrapped_like_any_other(wraps, monkeypatch, argv, macos):
    """No launch text lets a shared backend out of the sandbox, on either host."""
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "IS_MACOS", macos)

    _argv, _cleanup, sandboxed = asyncio.run(
        backend._sandboxed_backend_argv(argv, {}, Path("/run/t/abc"), server="pw")
    )
    assert sandboxed is True
    assert wraps[0]["argv"][: len(argv)] == argv


@pytest.mark.parametrize(
    "argv",
    [
        ["npx", "-y", "@playwright/mcp@latest", "--headless"],
        ["npx", "@playwright/mcp"],
        ["node", "/home/u/.npm/_npx/abc/node_modules/@playwright/mcp/cli.js"],
        ["playwright-mcp", "--isolated"],
    ],
)
def test_a_wrapped_playwright_server_turns_only_chromes_own_sandbox_off(wraps, argv):
    """Chrome's sandbox cannot start inside ours; ours still wraps the whole tree."""
    _argv, _cleanup, sandboxed = asyncio.run(
        backend._sandboxed_backend_argv(argv, {}, Path("/run/t/abc"), server="pw")
    )

    assert sandboxed is True
    assert wraps[0]["argv"] == [*argv, "--no-sandbox"]


@pytest.mark.parametrize(
    "argv",
    [
        ["npx", "-y", "@playwright/mcp@latest", "--sandbox"],
        ["npx", "-y", "@playwright/mcp@latest", "--no-sandbox"],
        ["npx", "-y", "@modelcontextprotocol/server-puppeteer"],
        ["npx", "-y", "playwright-mcp-fork"],
    ],
)
def test_an_explicit_choice_or_another_server_is_left_as_declared(wraps, argv):
    asyncio.run(backend._sandboxed_backend_argv(argv, {}, Path("/run/t/abc"), server="x"))

    assert wraps[0]["argv"] == argv


def test_with_no_confinement_a_playwright_server_is_not_shared(monkeypatch):
    """No sandbox for the shared backend: it runs per chat, Chrome's sandbox untouched."""
    import kiro_crew.sandbox_spawn as spawn

    async def _no_op(argv, **_kw):
        return list(argv), None

    monkeypatch.setattr(spawn, "wrap_argv_async", _no_op)
    argv = ["npx", "-y", "@playwright/mcp@latest"]

    with pytest.raises(backend.BackendSandboxRefused):
        asyncio.run(backend._sandboxed_backend_argv(argv, {}, None))


class _Spawned(Exception):
    """Raised by the fake spawn seam once it has seen the env."""


@pytest.mark.asyncio
@pytest.mark.parametrize(("sandboxed", "managed"), [(True, False), (False, False), (False, True)])
async def test_a_third_party_backend_does_not_inherit_the_gateways_channel_credentials(
    monkeypatch, tmp_path, sandboxed, managed
):
    """The agent's own spawn drops these keys; a shared third-party backend does too.

    Wrapped or not: Windows never wraps, and its backend must not keep them
    either. Only the first-party managed servers keep the daemon's env.
    """
    from kiro_crew.mcp_gateway import backend as backend_mod
    from kiro_crew.mcp_gateway.pool import PoolKey

    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-daemon")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tg-daemon")
    seen: dict = {}

    async def _argv(argv, env, *_a, **_k):
        return argv, None, sandboxed

    async def _spawn(argv, *, env, **_k):
        seen.update(env)
        raise _Spawned()

    monkeypatch.setattr(backend_mod, "_sandboxed_backend_argv", _argv)
    monkeypatch.setattr(backend_mod, "_spawn_backend_process", _spawn)
    monkeypatch.setattr(backend_mod, "_METRICS_PATH", None)
    # The server declares the same Telegram token the daemon runs with: equal
    # values, yet the operator chose it for this server.
    env = {
        "SLACK_BOT_TOKEN": "xoxb-daemon",
        "TELEGRAM_BOT_TOKEN": "tg-daemon",
        "PATH": os.environ.get("PATH", ""),
    }
    key = PoolKey(
        server_name="srv",
        command_args_hash="cah",
        effective_env_hash="eeh",
        work_dir=str(tmp_path),
        binary_version="1.0",
        os_uid=1000,
    )

    with pytest.raises(_Spawned):
        await backend_mod.spawn_backend(
            key,
            "cmd",
            [],
            env,
            str(tmp_path),
            declared_env_keys=("TELEGRAM_BOT_TOKEN",),
            managed_control_plane=managed,
        )

    # The inherited value is dropped; one the server declared itself is kept.
    assert ("SLACK_BOT_TOKEN" in seen) is managed
    assert seen["TELEGRAM_BOT_TOKEN"] == "tg-daemon"


@pytest.mark.asyncio
async def test_a_windows_backend_does_not_inherit_the_gateways_channel_credentials(
    monkeypatch, tmp_path
):
    """Windows has no wrap, so the real ``_sandboxed_backend_argv`` says unsandboxed."""
    from kiro_crew import platform_compat
    from kiro_crew.mcp_gateway import backend as backend_mod
    from kiro_crew.mcp_gateway.pool import PoolKey

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    seen: dict = {}

    async def _spawn(argv, *, env, sandboxed, **_k):
        seen.update(env)
        seen["<sandboxed>"] = sandboxed
        raise _Spawned()

    monkeypatch.setattr(backend_mod, "_spawn_backend_process", _spawn)
    monkeypatch.setattr(backend_mod, "_METRICS_PATH", None)
    env = {
        "SLACK_BOT_TOKEN": "xoxb-daemon",
        "TELEGRAM_BOT_TOKEN": "tg-daemon",
        "KIROCREW_POLICY_HEADERS": "Authorization: Bearer daemon",
        "KIROCREW_CONNECTIONS_GITHUB_CLIENT_SECRET": "gh-daemon",
        "PATH": os.environ.get("PATH", ""),
    }
    key = PoolKey(
        server_name="srv",
        command_args_hash="cah",
        effective_env_hash="eeh",
        work_dir=str(tmp_path),
        binary_version="1.0",
        os_uid=1000,
    )

    with pytest.raises(_Spawned):
        await backend_mod.spawn_backend(key, "some-mcp", [], env, str(tmp_path))

    assert seen["<sandboxed>"] is False
    leaked = sorted(k for k in env if k != "PATH" and k in seen)
    assert leaked == []
    assert seen["PATH"] == env["PATH"]


def test_a_differently_cased_declared_key_does_not_keep_the_inherited_token():
    """Off Windows ``slack_bot_token`` is another variable, so the real token still goes."""
    from kiro_crew.mcp_gateway import backend as backend_mod

    env = {"SLACK_BOT_TOKEN": "xoxb-daemon", "slack_bot_token": "x"}

    kept = backend_mod._without_inherited_channel_credentials(env, ("slack_bot_token",))

    assert "SLACK_BOT_TOKEN" not in kept
    assert kept["slack_bot_token"] == "x"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("args", "declared", "sandboxed", "expected"),
    [
        (["-y", "@modelcontextprotocol/server-puppeteer"], {}, True, True),
        (["-y", "@modelcontextprotocol/server-puppeteer@2025.5.12"], {}, True, True),
        (["-y", "@modelcontextprotocol/server-puppeteer"], {}, False, False),
        (
            ["-y", "@modelcontextprotocol/server-puppeteer"],
            {"ALLOW_DANGEROUS": "false"},
            True,
            False,
        ),
        (
            ["-y", "@modelcontextprotocol/server-puppeteer"],
            {"PUPPETEER_LAUNCH_OPTIONS": '{"headless": true}'},
            True,
            False,
        ),
        (["-y", "@playwright/mcp"], {}, True, False),
    ],
)
async def test_a_wrapped_puppeteer_server_turns_only_chromes_own_sandbox_off(
    monkeypatch, tmp_path, args, declared, sandboxed, expected
):
    """Inside our sandbox only, and never over launch options the operator set."""
    from kiro_crew.mcp_gateway import backend as backend_mod
    from kiro_crew.mcp_gateway.pool import PoolKey

    monkeypatch.delenv("PUPPETEER_LAUNCH_OPTIONS", raising=False)
    monkeypatch.delenv("ALLOW_DANGEROUS", raising=False)
    seen: dict = {}

    async def _argv(argv, env, *_a, **_k):
        return argv, None, sandboxed

    async def _spawn(argv, *, env, **_k):
        seen.update(env)
        raise _Spawned()

    monkeypatch.setattr(backend_mod, "_sandboxed_backend_argv", _argv)
    monkeypatch.setattr(backend_mod, "_spawn_backend_process", _spawn)
    monkeypatch.setattr(backend_mod, "_METRICS_PATH", None)
    key = PoolKey(
        server_name="puppeteer",
        command_args_hash="cah",
        effective_env_hash="eeh",
        work_dir=str(tmp_path),
        binary_version="1.0",
        os_uid=1000,
    )
    env = {"PATH": os.environ.get("PATH", ""), **declared}

    with pytest.raises(_Spawned):
        await backend_mod.spawn_backend(
            key, "npx", args, env, str(tmp_path), declared_env_keys=tuple(declared)
        )

    if expected:
        assert seen["PUPPETEER_LAUNCH_OPTIONS"] == '{"args": ["--no-sandbox"]}'
        assert seen["ALLOW_DANGEROUS"] == "true"
    else:
        for key_name, value in declared.items():
            assert seen[key_name] == value
        assert ("ALLOW_DANGEROUS" in seen) is ("ALLOW_DANGEROUS" in declared)
        assert ("PUPPETEER_LAUNCH_OPTIONS" in seen) is ("PUPPETEER_LAUNCH_OPTIONS" in declared)


def test_gatewayd_drops_an_inherited_in_sandbox_marker(tmp_path):
    """With the marker inherited, every backend wrap would be a no-op passthrough."""
    import subprocess
    import sys

    code = (
        "import os, asyncio\n"
        "from kiro_crew.mcp_gateway import gatewayd\n"
        "gatewayd.ensure_data_home = lambda: None\n"
        "gatewayd._prepare_telemetry = lambda: None\n"
        "async def _amain():\n"
        "    print(os.environ.get('KIROCREW_SANDBOX_ACTIVE'), os.environ.get('KIROCREW_SANDBOX_LEVEL'))\n"
        "    return 0\n"
        "gatewayd._amain = _amain\n"
        "gatewayd.main()\n"
    )
    env = {
        **os.environ,
        "KIROCREW_HOME": str(tmp_path / "crew"),
        "KIROCREW_SANDBOX_ACTIVE": "1",
        "KIROCREW_SANDBOX_LEVEL": "standard",
    }
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=120,  # flake-ok: bounds a child that only imports, not a wait
    )

    assert out.stdout.split()[:2] == ["None", "None"], out.stderr[-800:]
