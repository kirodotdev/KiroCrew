"""The engine's spawn inputs are kept as one record, equal to what the spawn passed."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from kiro_crew.acp import child_spawn_record, launch
from kiro_crew.sandbox import (
    RLIMIT_PROFILE_SESSION_HOST,
    RLIMIT_PROFILE_UNBOUNDED_SESSION_HOST,
    RLIMIT_PROFILE_UNWEIGHTED_SESSION_HOST,
)


class _Stop(Exception):
    pass


class _Host:
    def __init__(self, work_dir: Path) -> None:
        self._work_dir = work_dir
        self._scratch_dir = None
        self._shared_scratch = None
        self._sandbox_cleanup = None
        self._sandbox_wrapped_by_crew = False
        self._sandbox_hidden_dirs: tuple[str, ...] = ()
        self._ssh_auth_sock_forwarded = False
        self._child_env_names: frozenset[str] = frozenset()
        self._spawn_work_dir = str(work_dir)
        self._bound_workspace_fd = None

    async def _discard_bound_workspace(self) -> None:
        return None

    def _discard_sandbox_cleanup(self) -> None:
        return None

    async def _to_thread_guarding_sandbox(self, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
        return await asyncio.to_thread(fn, *args, **kwargs)


def _tools(seen: dict[str, Any], *, scoped: bool, weighted: bool = True) -> launch.LaunchTools:
    async def wrap_async(argv: list[str], **kwargs: Any) -> tuple[list[str], str | None]:
        seen["wrap"] = dict(kwargs)
        return ["wrapped", *argv], None

    async def create_limited(*argv: str, **kwargs: Any) -> Any:
        seen["env"] = dict(kwargs["env"])
        seen["cwd"] = kwargs["cwd"]
        seen["profile"] = kwargs["profile"]
        raise _Stop()

    async def cleanup_owned(factory: Any) -> Any:
        return await factory()

    return launch.LaunchTools(
        logger=launch.logger,
        platform_compat=SimpleNamespace(
            IS_POSIX=True,
            CREATE_NEW_PROCESS_GROUP=0,
            _SUBPROCESS_NO_WINDOW=0,
            CREATE_SUSPENDED=0,
            create_windows_cleanup_owned_process=cleanup_owned,
        ),
        agent_scratch=SimpleNamespace(
            allocate_scratch=lambda label: None,
            shared_scratch_window=lambda path: None,
            drop_inherited_scratch_env=lambda env: (),
            ScratchBoundaryError=OSError,
            scratch_env=lambda path, shared=None: {},
        ),
        apply_pod_bundle_spawn=lambda argv, backend, internal_sandbox: (list(argv), False),
        forward_ssh_auth_sock=lambda mode, hidden: False,
        wrap_argv_async=wrap_async,
        wrap_argv=lambda *a, **k: None,
        wrapped_by_crew_sandbox=lambda argv: False,
        cgroup_scope_argv=(
            (
                lambda argv: [
                    "scope",
                    "--slice=agents-i.slice",
                    *(["-p", "CPUWeight=100"] if weighted else ["-p", "MemoryMax=1G"]),
                    "--",
                    *argv,
                ]
            )
            if scoped
            else (lambda argv: argv)
        ),
        augmented_path=lambda path: path,
        scrub_agent_subprocess_env=lambda env, forward_ssh_auth_sock: {
            k: v for k, v in env.items() if k != "SLACK_BOT_TOKEN"
        },
        apply_pod_home_remap=lambda env, pod_home_remap: env,
        inject_xdist_auto_cap=lambda env: None,
        bind_voice_safe_agent_workspace_async=None,  # type: ignore[arg-type]
        create_subprocess_limited=create_limited,
        agent_env_overlay=lambda: {"FROM_AGENT_ENV": "1"},
    )


async def _passthrough_env(env: dict[str, str], binary: str | None) -> dict[str, str]:
    return env


@pytest.mark.usefixtures("runtime_fabric_on")  # the record is the fabric's; off main has none
@pytest.mark.parametrize("scoped", [True, False])
def test_the_record_equals_what_the_spawn_passed(tmp_path: Path, scoped: bool) -> None:
    host = _Host(tmp_path)
    seen: dict[str, Any] = {}
    request = launch.LaunchRequest(
        argv=["/opt/bin/engine", "acp"],
        backend="kas",
        sandbox_mode="standard",
        extra_env={"EXTRA": "x"},
        scratch_label="probe",
        env_before_scrub=_passthrough_env,
        extra_hidden_dirs=("/h/one",),
        extra_expose_files=("/h/one/keep",),
    )
    with (
        patch.dict(os.environ, {"SLACK_BOT_TOKEN": "gw-only"}),
        patch("kiro_crew.aws_vend.wiring.apply", lambda h, env: None),
        pytest.raises(_Stop),
    ):
        asyncio.run(launch.launch(host, request, _tools(seen, scoped=scoped)))

    record = child_spawn_record.record_of(host)
    assert record is not None
    wrap = dict(seen["wrap"])
    assert wrap.pop("_prepare") is not None
    assert isinstance(wrap.pop("forward_ssh_auth_sock_out"), list)
    assert isinstance(wrap.pop("applied_tier_out"), list)
    assert dict(record.wrap_kwargs) == wrap
    assert dict(record.env) == seen["env"]
    assert "SLACK_BOT_TOKEN" not in record.env
    assert record.env["FROM_AGENT_ENV"] == "1"
    assert record.cwd == seen["cwd"]
    assert record.rlimit_profile == seen["profile"]
    assert record.scoped is scoped
    assert record.wrapped_by_crew is False
    assert record.scope_slice == ("agents-i.slice" if scoped else "")
    assert seen["profile"] == (
        RLIMIT_PROFILE_SESSION_HOST if scoped else RLIMIT_PROFILE_UNBOUNDED_SESSION_HOST
    )
    assert "gw-only" not in repr(record) and "SLACK" not in repr(record)


@pytest.mark.usefixtures("runtime_fabric_on")
def test_an_engine_in_a_scope_with_no_cpu_weight_is_recorded_as_scoped(tmp_path: Path) -> None:
    """A scope without ``CPUWeight`` (cpu not delegated) is still a scope: its record
    says so, so a copy of the engine's servers gets the engine's slice checks."""
    host = _Host(tmp_path)
    seen: dict[str, Any] = {}
    request = launch.LaunchRequest(
        argv=["/opt/bin/engine", "acp"],
        backend="kas",
        sandbox_mode="standard",
        extra_env={},
        scratch_label="probe",
        env_before_scrub=_passthrough_env,
    )
    with (
        patch("kiro_crew.aws_vend.wiring.apply", lambda h, env: None),
        pytest.raises(_Stop),
    ):
        asyncio.run(launch.launch(host, request, _tools(seen, scoped=True, weighted=False)))
    record = child_spawn_record.record_of(host)
    assert record is not None
    assert seen["profile"] == RLIMIT_PROFILE_UNWEIGHTED_SESSION_HOST
    assert record.rlimit_profile == RLIMIT_PROFILE_UNWEIGHTED_SESSION_HOST
    assert record.scoped is True
    assert record.scope_slice == "agents-i.slice"


def test_off_a_launch_leaves_no_record_on_the_host(tmp_path: Path, monkeypatch) -> None:
    """Main keeps no child spawn record. Red with the seam's switch read forced on:
    the launch set ``child_spawn_record.HOST_ATTR`` on the host."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    host = _Host(tmp_path)
    seen: dict[str, Any] = {}
    request = launch.LaunchRequest(
        argv=["/opt/bin/engine", "acp"],
        backend="kas",
        sandbox_mode="standard",
        extra_env={},
        scratch_label="probe",
        env_before_scrub=_passthrough_env,
    )
    with (
        patch("kiro_crew.aws_vend.wiring.apply", lambda h, env: None),
        pytest.raises(_Stop),
    ):
        asyncio.run(launch.launch(host, request, _tools(seen, scoped=True)))

    # MAIN_BASE value: main's host has no such attribute; agent.env still applied
    assert getattr(host, child_spawn_record.HOST_ATTR, None) is None
    assert seen["env"]["FROM_AGENT_ENV"] == "1"


@pytest.mark.parametrize("scoped", [True, False])
def test_off_and_on_wrap_the_engine_with_the_same_arguments(tmp_path: Path, scoped: bool) -> None:
    """The fabric's wrap dict (``launch_fabric.wrap_child``) and main's literal call
    in ``launch`` are two lists: a keyword added to or dropped from one alone is red."""

    def wrap(on: bool) -> dict[str, Any]:
        seen: dict[str, Any] = {}
        request = launch.LaunchRequest(
            argv=["/opt/bin/engine", "acp"],
            backend="kas",
            sandbox_mode="standard",
            extra_env={},
            scratch_label="probe",
            env_before_scrub=_passthrough_env,
            extra_hidden_dirs=("/h/one",),
            extra_expose_files=("/h/one/keep",),
        )
        with (
            patch("kiro_crew.edition_locks.runtime_fabric_on", return_value=on),
            patch("kiro_crew.aws_vend.wiring.apply", lambda h, env: None),
            pytest.raises(_Stop),
        ):
            asyncio.run(launch.launch(_Host(tmp_path), request, _tools(seen, scoped=scoped)))
        return {
            k: type(v) if callable(v) or isinstance(v, list) else v for k, v in seen["wrap"].items()
        }

    assert wrap(False) == wrap(True)
