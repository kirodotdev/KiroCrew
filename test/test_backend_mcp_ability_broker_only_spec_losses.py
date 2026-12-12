"""pi's card must list every agent-file setting that reaches pi by no route.

A ``broker-only`` harness (pi) is handed no agent spec: no mirror projects it and
pi-acp is given no definition in any shape. So ``permissions.defaultMode`` and
``availableModels`` reach it no more than ``autoApprove`` does -- the strands,
deepseek and copilot mirrors, whose harnesses are likewise handed no definition,
rule both ``withheld`` too. The card and ``kirocrew doctor`` must not
tell a pi user those two settings take effect.
"""

from __future__ import annotations

from types import SimpleNamespace

from kiro_crew.agent_sdk import backend_mcp_ability as mcp_mod
from kiro_crew.agent_sdk.backends import ACP_BACKEND_PI
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.agent_sdk.spec_hooks import spec_hooks_run_nowhere
from kiro_crew.providers.mirrors import MIRRORS, PROJECTIONS, Concern, ProjectionKind

_PI_LOSSES = ("auto_approve", "permission_mode", "model_allowlist", "hooks")


def test_the_no_definition_mirrors_rule_both_withheld() -> None:
    """The sibling harnesses handed no definition rule both settings withheld."""
    for backend in ("strands", "deepseek", "copilot"):
        rulings = MIRRORS[backend]().rulings()
        assert rulings[Concern.PERMISSION_MODE].disposition.value == "withheld", backend
        assert rulings[Concern.MODEL_ALLOWLIST].disposition.value == "withheld", backend


def test_pi_card_lists_permission_mode_and_model_allowlist_as_not_taking_effect() -> None:
    assert PROJECTIONS[ACP_BACKEND_PI].kind is ProjectionKind.BROKER_ONLY
    assert mcp_mod.ability_for(ACP_BACKEND_PI).withheld == _PI_LOSSES
    assert mcp_mod.ability_payload(ACP_BACKEND_PI)["ineffective"] == list(_PI_LOSSES)


def test_doctor_tells_a_pi_user_the_two_settings_are_not_sent(capsys) -> None:
    from kiro_crew import cli_doctor

    cli_doctor._doctor_backend_ability_cards(
        SimpleNamespace(agent=SimpleNamespace(acp_backend=ACP_BACKEND_PI))
    )
    row = next(line for line in capsys.readouterr().out.splitlines() if "(in use):" in line)
    assert "not sent from your agent file:" in row, row
    assert "permissions.defaultMode" in row, row
    assert "availableModels" in row, row


def test_the_hooks_reading_and_the_other_kinds_are_unchanged() -> None:
    """Only the two settings join pi's list: the hooks answer and native/external stay."""
    pi = SimpleNamespace(capabilities=capabilities_for(ACP_BACKEND_PI))
    assert spec_hooks_run_nowhere(pi) is True
    for backend, declared in PROJECTIONS.items():
        if declared.kind in (ProjectionKind.NATIVE, ProjectionKind.EXTERNAL):
            assert mcp_mod._dispositions(backend) == {}, backend
            assert mcp_mod.ability_payload(backend)["ineffective"] == [], backend
