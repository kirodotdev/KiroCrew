"""gatewayd's own PATH must carry the MCP launcher dirs, not just ``~/.local/bin``.

A wrapper script that exec's a BARE tool name exits 127 ("command not found") when the
tool's dir is missing from PATH, and the session sees only "backend gone: exit rc=127".

Pinned: the daemon's PATH comes from :func:`kiro_crew.env.augmented_path`, the same
helper the kiro-cli spawn uses; it is built OFF the event loop (a cold cache globs every
version-manager root); and a real bare-name wrapper exits 127 without the dir and starts
with it.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew.env as env_mod
from kiro_crew.env import augmented_path, emit_env, mcp_runtime_path, mcp_search_path
from kiro_crew.mcp_gateway import gatewayd as gatewayd_mod
from kiro_crew.mcp_gateway import manager as manager_mod
from kiro_crew.mcp_gateway import rewriter_env
from kiro_crew.mcp_gateway.backend import Backend
from kiro_crew.mcp_gateway.manager import GatewayManager, GatewaySpec
from kiro_crew.mcp_gateway.pool import BackendPool, PoolKey


def _same_dir(a: str, b: str) -> bool:
    """Compare two PATH entries as DIRECTORIES, not as strings.

    A built entry and a ``Path``-built expectation can differ in separators and
    case; ``normpath`` and ``normcase`` settle both.
    """
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


class _SpawnCaptured(RuntimeError):
    """Raised from the fake spawn so the test stops at the env we came for."""


def _captured_daemon_env(
    monkeypatch, tmp_path: Path, sock_dir: Path, inherited_path: str
) -> dict[str, str]:
    """Run ``_spawn_once`` far enough to capture the env it would spawn with."""
    captured: dict[str, str] = {}

    async def _fake_spawn(*_argv, env=None, **_kwargs):
        captured.update(env or {})
        raise _SpawnCaptured

    monkeypatch.setenv("PATH", inherited_path)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_spawn)
    # No agent.env: reading it from disk would load the real config, which
    # publishes its own PATH dirs over the ones these tests published.
    monkeypatch.setattr(rewriter_env, "_configured_agent_env", lambda: {})

    manager = GatewayManager(GatewaySpec(socket_path=sock_dir / "gateway.sock"))
    monkeypatch.setattr(manager, "_gatewayd_log_path", lambda: tmp_path / "gatewayd.stdout")
    monkeypatch.setattr(manager, "_credential_watch_paths", lambda: [])

    with pytest.raises(_SpawnCaptured):
        asyncio.run(manager._spawn_once())
    return captured


def _pool_key(tmp_path: Path) -> PoolKey:
    return PoolKey(
        server_name="declared-path-mcp",
        command_args_hash="a" * 8,
        effective_env_hash="e" * 8,
        work_dir=str(tmp_path),
        binary_version="1.0",
        os_uid=1000,
    )


async def _noop_pump() -> None:
    return None


async def _captured_backend_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    inherited: dict[str, str],
    declared: dict[str, str],
) -> dict[str, str]:
    """Run gatewayd's backend spawn far enough to capture its final environment."""
    key = _pool_key(tmp_path)
    process = MagicMock()
    process.returncode = None
    # Above every supported platform's pid_max, so a cleanup path that signals
    # it cannot reach a live process -- under pytest-xdist that would be a
    # sibling worker, which dies with no assertion and no traceback. A literal
    # rather than test_update_provider's shared spelling: Python's stdlib owns
    # the name ``test``, so on Windows ``test.test_update_provider`` resolves
    # into the stdlib package and the module fails to import.
    process.pid = 99_999_999_999
    now = time.monotonic()
    backend = Backend(
        pool_key=key,
        process=process,
        stdin=MagicMock(),
        stdout=MagicMock(),
        created_at=now,
        last_used_at=now,
    )
    backend.run_stdout_pump = _noop_pump  # type: ignore[method-assign]
    spawn = AsyncMock(return_value=backend)
    monkeypatch.setattr(gatewayd_mod, "spawn_backend", spawn)
    monkeypatch.setattr(
        gatewayd_mod,
        "_declared_env_to_forward",
        lambda _key: dict(declared),
    )
    monkeypatch.setattr(
        gatewayd_mod,
        "resolve_secret_uris",
        lambda env, _home: (dict(env), set()),
    )
    monkeypatch.setattr(gatewayd_mod, "_spawns_own_control_plane", lambda *_a, **_kw: False)

    await gatewayd_mod._acquire_backend(
        BackendPool(max_backends=2),
        key,
        lambda _key: ("demo-bin", [], dict(inherited), str(tmp_path)),
    )

    assert spawn.await_args is not None
    assert backend._stdout_task is not None
    await backend._stdout_task
    return dict(spawn.await_args.kwargs["env"])


# the daemon's PATH is augmented


def test_the_daemon_inherits_the_augmented_launcher_path(
    monkeypatch, tmp_path, short_sock_dir
) -> None:
    """The daemon PATH is ``mcp_runtime_path``, with ``augmented_path`` intact.

    ``augmented_path`` is kept as one contiguous block in its exact kiro-cli
    order, so the two spawn sites share one launcher precedence. Contributed
    directories may lead it; nothing may reorder it. With nothing contributed
    the value is byte-identical to ``augmented_path``.
    """
    minimal = os.pathsep.join(["/usr/bin", "/bin"])
    monkeypatch.setattr(env_mod, "_config_path_dirs", ())
    monkeypatch.setattr(env_mod, "_registered_path_dirs", ())
    env = _captured_daemon_env(monkeypatch, tmp_path, short_sock_dir, minimal)

    assert env["PATH"] == mcp_runtime_path(minimal)
    assert env["PATH"] == augmented_path(minimal)
    augmented = augmented_path(minimal).split(os.pathsep)
    assert env["PATH"].split(os.pathsep)[-len(augmented) :] == augmented


def test_operator_configured_extra_dir_reaches_the_daemon(
    monkeypatch, tmp_path, short_sock_dir
) -> None:
    """An ``mcp.extra_path_dirs`` entry reaches the daemon, AHEAD of the guesses.

    A wrapper resolved out of an operator dir can exec a bare tool that lives
    there, and the operator dir outranks every built-in guess -- the rule
    ``mcp_search_path`` documents. ``augmented_path`` follows as one block.
    """
    extra = str(tmp_path / "operator-bin")
    monkeypatch.setattr(env_mod, "_config_path_dirs", ())
    monkeypatch.setattr(env_mod, "_registered_path_dirs", ())
    env_mod.publish_config_path_dirs([extra])

    minimal = os.pathsep.join(["/usr/bin", "/bin"])
    env = _captured_daemon_env(monkeypatch, tmp_path, short_sock_dir, minimal)
    parts = env["PATH"].split(os.pathsep)

    assert parts[0] == extra
    augmented = env_mod.dedup_path(augmented_path(minimal)).split(os.pathsep)
    assert parts[-len(augmented) :] == augmented
    assert parts == [extra, *augmented]


def test_a_contributed_dir_that_duplicates_a_guess_leads_and_appears_once(
    monkeypatch, tmp_path, short_sock_dir
) -> None:
    """Membership alone would not catch a contributed dir landing dead last.

    A built-in guess an operator ALSO names appears once, at the front; the rest of
    ``augmented_path`` keeps its order. The fixture is read from ``augmented_path``'s own
    output so it is byte-identical, whatever separator style the module uses.
    """
    monkeypatch.setattr(env_mod, "_config_path_dirs", ())
    monkeypatch.setattr(env_mod, "_registered_path_dirs", ())
    minimal = os.pathsep.join(["/usr/bin", "/bin"])
    augmented = env_mod.dedup_path(augmented_path(minimal)).split(os.pathsep)
    # Everything ahead of the inherited entries is this module's own guess block.
    builtin_block = augmented[: augmented.index(minimal.split(os.pathsep)[0])]
    assert len(builtin_block) >= 2, "need a guess that is not already first"
    fixture = builtin_block[1]

    env_mod.publish_config_path_dirs([fixture])
    env = _captured_daemon_env(monkeypatch, tmp_path, short_sock_dir, minimal)
    parts = env["PATH"].split(os.pathsep)

    assert parts.count(fixture) == 1
    assert parts[0] == fixture
    assert parts[1:] == [d for d in augmented if d != fixture]


def test_the_toolbox_bin_dir_reaches_the_daemon(monkeypatch, tmp_path, short_sock_dir) -> None:
    """The specific directory the field failure was missing.

    ``~/.toolbox/bin`` (``%LOCALAPPDATA%\\Toolbox\\bin`` on Windows) holds the
    tool that every launcher wrapper exec's by bare name. This is the assertion
    that goes red if someone narrows the augmentation back to a hand-picked subset.
    """
    minimal = os.pathsep.join(["/usr/bin", "/bin"])
    env = _captured_daemon_env(monkeypatch, tmp_path, short_sock_dir, minimal)

    home = os.path.expanduser("~")
    if env_mod.platform_compat.IS_WINDOWS:
        toolbox_bin = env_mod._windows_toolbox_bin_dir(home, None)
    else:
        toolbox_bin = str(Path(home) / ".toolbox" / "bin")
    assert any(_same_dir(entry, toolbox_bin) for entry in env["PATH"].split(os.pathsep))


def test_an_operator_path_entry_is_not_dropped(monkeypatch, tmp_path, short_sock_dir) -> None:
    """Augmenting must ADD dirs, never replace the inherited ones -- an operator
    who put a launcher on the gateway's own PATH must still be able to reach it.
    """
    inherited = os.pathsep.join(["/opt/site/bin", "/usr/bin", "/bin"])
    env = _captured_daemon_env(monkeypatch, tmp_path, short_sock_dir, inherited)

    parts = env["PATH"].split(os.pathsep)
    assert "/opt/site/bin" in parts


def test_the_path_is_built_off_the_event_loop(monkeypatch, tmp_path, short_sock_dir) -> None:
    """The PATH build must not run on the loop.

    On a cold cache ``mcp_runtime_path`` calls ``augmented_path``, which globs
    every version-manager root for Node bin dirs. This method already offloads
    its other blocking calls, so dropping ``to_thread`` would be silent because
    the value would be identical and every other test here would still pass.
    """
    loop_thread: dict[str, int] = {}
    build_thread: dict[str, int] = {}

    def _spy(base: str) -> str:
        build_thread["ident"] = threading.get_ident()
        return mcp_runtime_path(base)

    monkeypatch.setattr(manager_mod, "mcp_runtime_path", _spy)

    async def _record_loop_thread() -> None:
        loop_thread["ident"] = threading.get_ident()

    captured: dict[str, str] = {}

    async def _fake_spawn(*_argv, env=None, **_kwargs):
        captured.update(env or {})
        raise _SpawnCaptured

    monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", "/bin"]))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_spawn)

    mgr = GatewayManager(GatewaySpec(socket_path=short_sock_dir / "gateway.sock"))
    monkeypatch.setattr(mgr, "_gatewayd_log_path", lambda: tmp_path / "gatewayd.stdout")
    monkeypatch.setattr(mgr, "_credential_watch_paths", lambda: [])

    async def _drive() -> None:
        await _record_loop_thread()
        with pytest.raises(_SpawnCaptured):
            await mgr._spawn_once()

    asyncio.run(_drive())

    assert build_thread.get("ident") is not None, "mcp_runtime_path was never called"
    assert build_thread["ident"] != loop_thread["ident"]
    # The worker-produced value is still exactly what the child receives.
    assert captured["PATH"] == mcp_runtime_path(os.pathsep.join(["/usr/bin", "/bin"]))


def test_the_krb5_ccache_is_resolved_off_the_event_loop(
    monkeypatch, tmp_path, short_sock_dir
) -> None:
    """``resolve_krb5_ccname`` stats ccache files and may read the krb5 config,
    so ``_spawn_once`` must run it in a worker thread, and its in-place edit of
    the env must still reach the child."""
    loop_thread: dict[str, int] = {}
    resolve_thread: dict[str, int] = {}

    def _spy(env: dict[str, str]) -> None:
        resolve_thread["ident"] = threading.get_ident()
        env["KRB5CCNAME"] = "FILE:/tmp/krb5cc_spy"

    monkeypatch.setattr(manager_mod, "resolve_krb5_ccname", _spy)

    captured: dict[str, str] = {}

    async def _fake_spawn(*_argv, env=None, **_kwargs):
        captured.update(env or {})
        raise _SpawnCaptured

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_spawn)

    mgr = GatewayManager(GatewaySpec(socket_path=short_sock_dir / "gateway.sock"))
    monkeypatch.setattr(mgr, "_gatewayd_log_path", lambda: tmp_path / "gatewayd.stdout")
    monkeypatch.setattr(mgr, "_credential_watch_paths", lambda: [])

    async def _drive() -> None:
        loop_thread["ident"] = threading.get_ident()
        with pytest.raises(_SpawnCaptured):
            await mgr._spawn_once()

    asyncio.run(_drive())

    assert resolve_thread.get("ident") is not None, "resolve_krb5_ccname was never called"
    assert resolve_thread["ident"] != loop_thread["ident"]
    assert captured["KRB5CCNAME"] == "FILE:/tmp/krb5cc_spy"


@pytest.mark.asyncio
async def test_declared_path_keeps_launcher_dirs_after_declared_entries(
    monkeypatch, tmp_path
) -> None:
    """A backend keeps spec PATH entries first and every managed launcher behind them."""
    declared_dirs = [tmp_path / "spec-bin-a", tmp_path / "spec-bin-b"]
    launcher_dir = tmp_path / "operator-launcher-bin"
    host_path = os.pathsep.join(["/usr/bin", "/bin"])
    declared_path = os.pathsep.join(map(str, declared_dirs))
    monkeypatch.setattr(env_mod, "_config_path_dirs", ())
    monkeypatch.setattr(env_mod, "_registered_path_dirs", ())
    env_mod.publish_config_path_dirs([str(launcher_dir)])
    monkeypatch.setenv("PATH", host_path)

    expected = mcp_search_path(declared_path).split(os.pathsep)
    loop_thread = threading.get_ident()
    build_threads: list[int] = []
    real = gatewayd_mod.mcp_search_path

    def _spy(value: str) -> str:
        build_threads.append(threading.get_ident())
        return real(value)

    monkeypatch.setattr(gatewayd_mod, "mcp_search_path", _spy)
    captured = await _captured_backend_env(
        monkeypatch,
        tmp_path,
        {"PATH": host_path},
        {"PATH": declared_path},
    )
    actual = captured["PATH"].split(os.pathsep)

    assert len(actual) == len(expected)
    assert all(_same_dir(got, want) for got, want in zip(actual, expected))
    assert all(_same_dir(actual[index], path) for index, path in enumerate(declared_dirs))
    assert _same_dir(actual[len(declared_dirs)], launcher_dir)
    assert build_threads and all(thread != loop_thread for thread in build_threads)


@pytest.mark.asyncio
async def test_emitted_declared_path_is_forwarded_verbatim_and_only_gains_dirs(
    monkeypatch, tmp_path
) -> None:
    """An ``emit_env``-expanded declaration is the backend PATH's verbatim prefix.

    The stored value has no readable authored boundary, so gatewayd keeps it first, byte
    for byte, and only APPENDS ``mcp.extra_path_dirs`` then daemon-only inherited entries.
    The emit runs under a larger PATH than the spawn, as a CLI config and a daemon do.
    """
    cli_path = os.pathsep.join(["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"])
    daemon_path = os.pathsep.join(["/usr/bin", "/bin", "/usr/sbin", "/sbin"])
    override = str(tmp_path / "operator-override-bin")
    monkeypatch.setattr(env_mod, "_config_path_dirs", ())
    monkeypatch.setattr(env_mod, "_registered_path_dirs", ())
    env_mod.publish_config_path_dirs([override])

    # A deliberate pin that ALSO occurs in the augmented block: it must stay
    # first and appear once, the same as any other stored entry.
    monkeypatch.setenv("PATH", cli_path)
    augmented = augmented_path(cli_path).split(os.pathsep)
    pin = next(entry for entry in augmented if entry not in cli_path.split(os.pathsep))
    stored = emit_env({"PATH": pin})["PATH"].split(os.pathsep)
    assert stored[0] == pin
    assert override not in stored

    monkeypatch.setenv("PATH", daemon_path)
    captured = await _captured_backend_env(
        monkeypatch,
        tmp_path,
        {"PATH": daemon_path},
        {"PATH": os.pathsep.join(stored)},
    )
    actual = captured["PATH"].split(os.pathsep)

    assert actual[: len(stored)] == stored
    tail = actual[len(stored) :]
    assert tail[0] == override
    assert not set(tail) & set(stored)
    assert set(tail) - {override} <= set(daemon_path.split(os.pathsep))
    assert actual.count(pin) == 1


def test_the_manager_hands_gatewayd_only_a_nonempty_registry(
    monkeypatch, tmp_path, short_sock_dir
) -> None:
    """No registered dir hands nothing, and a stale inherited value is not passed on."""
    monkeypatch.setattr(env_mod, "_config_path_dirs", ())
    monkeypatch.setattr(env_mod, "_registered_path_dirs", ())
    monkeypatch.setenv(env_mod.REGISTERED_PATH_DIRS_ENV, str(tmp_path / "stale-bin"))
    minimal = os.pathsep.join(["/usr/bin", "/bin"])

    assert env_mod.REGISTERED_PATH_DIRS_ENV not in _captured_daemon_env(
        monkeypatch, tmp_path, short_sock_dir, minimal
    )


@pytest.mark.parametrize("configured", [False, True], ids=["no-configured-dir", "configured-dir"])
def test_handed_dirs_are_validated_and_append_after_every_entry(
    monkeypatch, tmp_path, configured
) -> None:
    """Only a missing dir is appended; every composed entry keeps its place.

    Both branches of ``mcp_search_path``: with nothing contributed, and with an
    ``mcp.extra_path_dirs`` dir that sends it through the composed branch.
    """
    present, handed = str(tmp_path / "present-bin"), str(tmp_path / "handed-bin")
    config_dir = str(tmp_path / "configured-bin")
    monkeypatch.setattr(env_mod, "_config_path_dirs", (config_dir,) if configured else ())
    monkeypatch.setattr(env_mod, "_registered_path_dirs", ())
    monkeypatch.setattr(env_mod, "_handed_path_dirs", ())
    monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", "/bin"]))
    composed = mcp_search_path(present)
    assert (config_dir in composed.split(os.pathsep)) is configured

    env_mod.adopt_registered_path_dirs(None)
    env_mod.adopt_registered_path_dirs("")
    assert env_mod._handed_path_dirs == ()
    env_mod.adopt_registered_path_dirs(os.pathsep.join([handed, present, handed, "relative-bin"]))

    assert env_mod._handed_path_dirs == (handed, present)
    assert mcp_search_path(present) == os.pathsep.join([composed, handed])
    assert mcp_search_path(present).split(os.pathsep)[-1] == handed


def test_gatewayd_main_adopts_the_handed_dirs_and_drops_the_key(tmp_path) -> None:
    """``gatewayd.main`` keeps the handed dirs and removes the key before any backend.

    The key is spelled out and the adopted dirs read with a default, so a daemon
    that never adopts them fails on the assertion rather than on a missing name.
    """
    handed = str(tmp_path / "handed-bin")
    key = "KIROCREW_MCP_REGISTERED_PATH_DIRS"
    code = (
        "import os, asyncio\n"
        "import kiro_crew.env\n"
        "from kiro_crew.mcp_gateway import gatewayd\n"
        "gatewayd.ensure_data_home = lambda: None\n"
        "gatewayd._prepare_telemetry = lambda: None\n"
        "async def _amain():\n"
        f"    print({key!r} in os.environ)\n"
        "    print(os.pathsep.join(getattr(kiro_crew.env, '_handed_path_dirs', ())))\n"
        "    return 0\n"
        "gatewayd._amain = _amain\n"
        "gatewayd.main()\n"
    )
    env = {
        **os.environ,
        "KIROCREW_HOME": str(tmp_path / "crew"),
        key: handed,
    }
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=120,  # flake-ok: bounds a child that only imports, not a wait
    )

    assert out.stdout.splitlines()[:2] == ["False", handed], out.stderr[-800:]
    assert key == env_mod.REGISTERED_PATH_DIRS_ENV


def test_a_registered_dir_reaches_a_declared_path_backend_in_the_daemon(
    monkeypatch, tmp_path, short_sock_dir
) -> None:
    """gatewayd's own registry is empty: the dirs arrive only through the handoff.

    The gateway registers a dir and spawns the daemon; the daemon starts with an
    empty registry, pins the handed gateway part, adopts the handed dirs, and
    composes a declared PATH: declared entries, the gateway part, then the dir.
    """
    from kiro_crew.mcp_gateway.hashing import GATEWAY_PATH_ENV

    declared_dir = tmp_path / "spec-bin"
    registered = str(tmp_path / "registered-bin")
    host_path = os.pathsep.join(["/usr/bin", "/bin"])
    monkeypatch.setattr(env_mod, "_config_path_dirs", ())
    monkeypatch.setattr(env_mod, "_registered_path_dirs", ())
    monkeypatch.setattr(env_mod, "_handed_path_dirs", ())
    monkeypatch.setattr(env_mod, "_PINNED_GATEWAY_SPEC_PATH", None)
    env_mod.register_mcp_path_dirs(registered)
    daemon_env = _captured_daemon_env(monkeypatch, tmp_path, short_sock_dir, host_path)
    assert daemon_env[env_mod.REGISTERED_PATH_DIRS_ENV] == registered

    # gatewayd: a fresh process with no registration and another PATH of its own.
    monkeypatch.setattr(env_mod, "_registered_path_dirs", ())
    monkeypatch.setenv("PATH", str(tmp_path / "daemon-only-bin"))
    env_mod.pin_gateway_spec_path(daemon_env[GATEWAY_PATH_ENV])
    env_mod.adopt_registered_path_dirs(daemon_env[env_mod.REGISTERED_PATH_DIRS_ENV])
    expected = [
        *env_mod.dedup_path(
            os.pathsep.join([str(declared_dir), daemon_env[GATEWAY_PATH_ENV]])
        ).split(os.pathsep),
        registered,
    ]
    captured = asyncio.run(
        _captured_backend_env(
            monkeypatch,
            tmp_path,
            {"PATH": host_path},
            {"PATH": str(declared_dir)},
        )
    )
    assert captured["PATH"].split(os.pathsep) == expected


@pytest.mark.asyncio
async def test_windows_authored_path_lands_on_the_inherited_path_key(monkeypatch, tmp_path) -> None:
    """A ``Path`` declaration is applied to the key the child's loader reads.

    On POSIX ``Path`` and ``PATH`` are distinct variables, so writing the
    composed value under the spec's spelling would hand the backend an env with
    no PATH at all. The declared VALUE wins; the daemon's own key spelling stays.
    """
    declared_dir = tmp_path / "windows-spec-bin"
    host_path = os.pathsep.join(["/usr/bin", "/bin"])
    monkeypatch.setattr(env_mod, "_config_path_dirs", ())
    monkeypatch.setattr(env_mod, "_registered_path_dirs", ())
    monkeypatch.setenv("PATH", host_path)
    expected = mcp_search_path(str(declared_dir)).split(os.pathsep)

    captured = await _captured_backend_env(
        monkeypatch,
        tmp_path,
        {"PATH": "/inherited-only", "KEEP": "inherited"},
        {"Path": str(declared_dir)},
    )
    path_keys = [key for key in captured if key.upper() == "PATH"]
    actual = captured["PATH"].split(os.pathsep)

    assert path_keys == ["PATH"]
    assert len(actual) == len(expected)
    assert all(_same_dir(got, want) for got, want in zip(actual, expected))
    assert _same_dir(actual[0], str(declared_dir))


@pytest.mark.asyncio
async def test_no_declared_path_leaves_the_inherited_path_unchanged(monkeypatch, tmp_path) -> None:
    """A declaration with no PATH overlays other keys without rebuilding PATH."""
    inherited_path = os.pathsep.join(["/daemon/launcher-bin", "/usr/bin"])

    def _unexpected(_value: str) -> str:
        raise AssertionError("mcp_search_path must not run without a declared PATH")

    monkeypatch.setattr(gatewayd_mod, "mcp_search_path", _unexpected)
    captured = await _captured_backend_env(
        monkeypatch,
        tmp_path,
        {"PATH": inherited_path, "KEEP": "inherited"},
        {"KEEP": "declared"},
    )

    assert captured["PATH"] == inherited_path
    assert captured["KEEP"] == "declared"
    assert [key for key in captured if key.upper() == "PATH"] == ["PATH"]


# ------------------------------------------- the mechanism the rc=127 came from


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX #! wrapper + /bin/sh exec")
def test_a_bare_name_wrapper_exits_127_without_the_launcher_dir(tmp_path) -> None:
    """Reproduce the failure and its fix with a real wrapper and a real exec.

    ``wrapper`` exec's the tool in ``tool_dir`` by bare name; without that dir on PATH it
    exits 127, the code the daemon reports as "backend gone".
    """
    tool_dir = tmp_path / "toolbox-bin"
    tool_dir.mkdir()
    tool = tool_dir / "faux-tool"
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)

    wrapper = tmp_path / "faux-mcp-server"
    wrapper.write_text('#!/bin/sh\nexec faux-tool start-server x "$@"\n')
    wrapper.chmod(0o755)

    without = subprocess.run(
        [str(wrapper)],
        env={"PATH": os.pathsep.join(["/usr/bin", "/bin"])},
        stdin=subprocess.DEVNULL,
        capture_output=True,
    )
    assert without.returncode == 127

    with_dir = subprocess.run(
        [str(wrapper)],
        env={"PATH": os.pathsep.join([str(tool_dir), "/usr/bin", "/bin"])},
        stdin=subprocess.DEVNULL,
        capture_output=True,
    )
    assert with_dir.returncode == 0
