"""Pin-only catalog reads stay pure; pinned ADA refusals retain AWS guidance."""

from __future__ import annotations

import threading
from unittest.mock import Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew import deny_guidance as guidance
from kiro_crew import security
from kiro_crew.dashboard.handlers import security as handlers

ADA_ID = "credential-exfil-ada-credentials-print"
ADA_COMMAND = "ada credentials print --account 123 --role Admin"


def test_catalog_serialization_never_resolves_pins(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected_lookup() -> set[str]:
        pytest.fail("catalog serialization must not read the profile filesystem")

    monkeypatch.setattr(security, "pinned_builtin_command_ids_for_snapshot", unexpected_lookup)
    assert ADA_ID not in {row["id"] for row in security.builtin_denied_rules()}
    assert ADA_ID in {row["id"] for row in security.builtin_denied_rules({ADA_ID})}


@pytest.mark.asyncio
@pytest.mark.parametrize("rule_id", ["credential-exfil-aws-configure-export-credentials", ADA_ID])
async def test_toggle_resolves_pins_once_off_loop(
    rule_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop_thread = threading.get_ident()
    call_threads: list[int] = []

    def resolve_pins() -> set[str]:
        caller = threading.get_ident()
        call_threads.append(caller)
        assert caller != loop_thread, "profile filesystem lookup ran on the event loop"
        return {rule_id}

    monkeypatch.setattr(security, "pinned_builtin_command_ids_for_snapshot", resolve_pins)
    monkeypatch.setattr(handlers, "_audit", Mock())
    app = web.Application()
    app.router.add_patch(
        "/api/security/denied-commands/builtins/{id}",
        handlers.api_denied_command_builtin_toggle,
    )
    async with TestClient(TestServer(as_owner(app))) as client:
        response = await client.patch(
            f"/api/security/denied-commands/builtins/{rule_id}", json={"enabled": False}
        )
        assert response.status == 409
        assert (await response.json())["error"] == (
            "rule is enforced by governance policy and cannot be disabled"
        )
    assert len(call_threads) == 1
    assert call_threads[0] != loop_thread


@pytest.mark.parametrize("identity", ["argv-refusal", "rule-id"])
def test_pinned_ada_refusal_has_aws_guidance(identity: str) -> None:
    effective = security.compute_effective_denied(
        security.BUILTIN_DENIED_RULES, (ADA_ID,), True, (), (ADA_ID,)
    )
    reason = security.is_denied(ADA_COMMAND, denied_regexes=effective)
    assert reason is not None
    if identity == "rule-id":
        reason = security._deny_reason(ADA_ID, None)
    guidance.reset_rule_class_index()
    try:
        assert guidance.classify_deny(reason, ADA_COMMAND) == guidance.DENY_CLASS_AWS_CREDENTIAL
    finally:
        guidance.reset_rule_class_index()
