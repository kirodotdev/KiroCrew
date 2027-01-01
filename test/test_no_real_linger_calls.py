"""No test reaches the host's ``loginctl enable-linger`` or its user manager.

The suite guard ``_no_real_linger_or_user_manager_calls`` in ``test/conftest.py`` stubs
``linger_keep.catch_up_once`` and ``user_manager_exit.manager_state`` for every module
outside the helpers' own tests. Each test here sets up the host exactly as the real
helper would act on it (an old unit inside ``kirocrew.service``, linger off; a start
that died at scope admission) and records every subprocess the helper would run.
"""

from __future__ import annotations

import subprocess
from typing import Any

import pytest

from kiro_crew.acp import user_manager_exit
from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeDead
from kiro_crew.service import linger_keep
from kiro_crew.service import linux as svc_linux


def _recorder(monkeypatch: pytest.MonkeyPatch, module: Any) -> list[list[str]]:
    runs: list[list[str]] = []

    def _run(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        runs.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "running\n", "")

    monkeypatch.setattr(module.subprocess, "run", _run)
    return runs


def test_a_gateway_boot_in_a_test_never_turns_linger_on(monkeypatch: pytest.MonkeyPatch) -> None:
    runs = _recorder(monkeypatch, linger_keep)
    monkeypatch.setattr(linger_keep.sys, "platform", "linux")
    monkeypatch.setattr(linger_keep, "effective_uid", lambda: 1001)
    monkeypatch.setattr(linger_keep, "_self_cgroup", lambda: "0::/system.slice/kirocrew.service\n")
    monkeypatch.setattr(linger_keep, "_unit_mtime", lambda: 0.0)
    monkeypatch.setattr(linger_keep, "_user_manager_unit", lambda _uid: "user@1001.service")
    monkeypatch.setattr(linger_keep, "trusted_system_bin", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(svc_linux, "_linger_enabled", lambda _user: False)

    assert linger_keep.catch_up_once() == linger_keep.NOT_APPLICABLE
    assert runs == [], "no loginctl call from a test"


@pytest.mark.asyncio
async def test_a_refused_start_in_a_test_never_asks_the_host_user_manager(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs = _recorder(monkeypatch, user_manager_exit)

    assert await user_manager_exit.settle(expire=lambda: None) == user_manager_exit.NOT_EXITING
    death = AcpRuntimeDead("x")
    await user_manager_exit.mark_refusal(death)
    assert death.scope_start_refused is False
    assert runs == [], "no systemctl --user call from a test"
