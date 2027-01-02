"""A policy that denies every harness never reads as finished setup on any surface.

``apply_selectable_denials`` keeps the denied floor (KAS) selectable when nothing
else is left, so every reader still gets a backend id, while the KAS harness
refuses every spawn (``FLOOR_DENIED_REFUSAL``). Selectability alone therefore
looks like success. The registry names the placeholder apart from selectability
(``policy_denied_placeholder``), and each payload a setup surface reads carries it:
the ``/api/acp-backends`` row (Settings > Agent Harness, first-run setup), the
prerequisite snapshot (the setup gate, onboarding status), its non-owner copy and
the probe-failure fallback, and the workload-host ready shortcut. The setup marker
side is pinned in ``test_kiro_prerequisite_readiness_state.py``; the screens in
``FirstRunHarnessSetup.test.tsx``, ``AgentBackendTab.test.tsx`` and
``KiroPrerequisiteGate.kasBundle.test.tsx``.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from kiro_prerequisite_helpers import _agents_dir_never_the_real_home  # noqa: F401
from kiro_prerequisite_helpers import _isolate_agent_specs  # noqa: F401
from kiro_prerequisite_helpers import _no_audit

from kiro_crew.agent_sdk import backend_install as probe
from kiro_crew.agent_sdk import backends
from kiro_crew.dashboard.handlers import kiro_prerequisite as handler
from kiro_crew.dashboard.handlers.acp_backend_status import _row
from kiro_crew.kiro_prerequisite import KiroPrerequisiteService


@pytest.fixture(name="denied")
def denied_fixture(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(backends, "_floor_denied_by_policy", True)


def _service(tmp_path: Path) -> KiroPrerequisiteService:
    return KiroPrerequisiteService(
        platform_name="linux",
        environ={"HOME": str(tmp_path), "PATH": ""},
        home=tmp_path,
        audit_writer=_no_audit,
    )


def _kas_state() -> Any:
    return probe.BackendInstallState(backends.ACP_BACKEND_KAS, "kas", probe.INSTALLED)


def test_the_registry_names_the_placeholder_apart_from_selectability(denied) -> None:
    assert backends.policy_denied_placeholder(backends.ACP_BACKEND_KAS) is True
    assert backends.policy_denied_placeholder(backends.ACP_BACKEND_CLAUDE) is False


def test_no_policy_names_no_placeholder() -> None:
    assert backends.policy_denied_placeholder(backends.ACP_BACKEND_KAS) is False


def test_the_backends_row_carries_the_refusal_beside_selectable(denied) -> None:
    row = _row(_kas_state(), {backends.ACP_BACKEND_KAS})
    assert row["selectable"] is True
    assert row["policy_denied"] is True
    assert row["policy_refusal"] == backends.FLOOR_DENIED_REFUSAL


def test_an_ordinary_row_carries_no_refusal() -> None:
    row = _row(_kas_state(), {backends.ACP_BACKEND_KAS})
    assert (row["policy_denied"], row["policy_refusal"]) == (False, "")


@pytest.mark.asyncio
async def test_the_prerequisite_snapshot_names_the_policy(tmp_path, denied) -> None:
    snapshot = await _service(tmp_path).snapshot()
    assert snapshot["policy_denies_every_harness"] is True
    assert snapshot["policy_refusal"] == backends.FLOOR_DENIED_REFUSAL


@pytest.mark.asyncio
async def test_an_ordinary_snapshot_keeps_its_shape(tmp_path) -> None:
    snapshot = await _service(tmp_path).snapshot()
    assert "policy_denies_every_harness" not in snapshot
    assert "policy_refusal" not in snapshot


def _request(app: web.Application, user: str) -> web.Request:
    request = make_mocked_request("GET", "/api/kiro-prerequisite", app=app)
    request["user"] = user
    request["app"] = ""
    return request


@pytest.mark.asyncio
@pytest.mark.parametrize("probe_fails", [False, True], ids=["snapshot", "fallback"])
async def test_owner_and_non_owner_read_the_policy(
    tmp_path, monkeypatch, denied, probe_fails
) -> None:
    service = _service(tmp_path)
    if probe_fails:

        async def broken(*, force: bool = False, coalesce: bool = False) -> dict[str, Any]:
            raise OSError("probe failed")

        monkeypatch.setattr(service, "snapshot", broken)
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id="configured-owner")
    app["kiro_prerequisite_service"] = service
    for user in ("configured-owner", "allowed-user"):
        body = json.loads((await handler.api_kiro_prerequisite_status(_request(app, user))).body)
        assert body["policy_denies_every_harness"] is True, user
        assert body["policy_refusal"] == backends.FLOOR_DENIED_REFUSAL, user


@pytest.mark.asyncio
async def test_a_workload_host_is_not_made_ready_under_the_policy(
    tmp_path, monkeypatch, denied
) -> None:
    """The workload shortcut flips ``ready`` when only kiro-cli's sign-in is
    missing; under the policy the KAS turn refuses, so the snapshot stays not ready."""

    async def workload_ready() -> bool:
        return True

    monkeypatch.setattr(handler, "workload_turns_ready", workload_ready)
    snapshot = {
        "ready": False,
        "sandbox_backend_available": True,
        "policy_denies_every_harness": True,
    }
    assert handler._setup_left_only_kiro_cli(snapshot) is False
    assert handler._setup_left_only_kiro_cli({**snapshot, "policy_denies_every_harness": False})
