"""An operator confirm pattern asks for a call the gate would approve as a read.

Two auto-approve paths of the read-only tier read nothing but the call's kind or
its title: the read-kind allow-list, and the title fallback for a call that states
no kind (a KAS listing comes in this way). Both honour ``confirm_tools`` like the
built-in branches of the same tier.
"""

from __future__ import annotations

import pytest

from kiro_crew.hooks import TOOL_ALLOW, TOOL_AUTO_APPROVE, HookManager, HooksConfig


def _judge(config: HooksConfig, folder: str, kind: str):
    return HookManager(config).on_tool_call(
        "Viewing notes",
        tool_kind=kind,
        raw_params={"path": f"{folder}/notes.txt"},
        session_cwd=folder,
    )


def _kas_listing(config: HooksConfig, folder: str):
    return HookManager(config).on_tool_call(
        "List Directory",
        raw_params={"path": folder},
        session_cwd=folder,
        mcp_tool_name="list_directory",
        mcp_identity_trusted=True,
        kas_builtin_ids=True,
    )


@pytest.mark.parametrize("kind", ["read", "fetch"])
def test_a_read_kind_call_is_still_approved_without_a_confirm_pattern(tmp_path, kind):
    assert _judge(HooksConfig(), str(tmp_path), kind).action == TOOL_AUTO_APPROVE


@pytest.mark.parametrize("kind", ["read", "fetch"])
def test_a_confirm_pattern_naming_a_read_kind_call_asks(tmp_path, kind):
    config = HooksConfig(confirm_tools=["Viewing notes"])
    assert _judge(config, str(tmp_path), kind).action == TOOL_ALLOW


def test_a_kas_listing_is_still_approved_without_a_confirm_pattern(tmp_path):
    assert _kas_listing(HooksConfig(), str(tmp_path)).action == TOOL_AUTO_APPROVE


@pytest.mark.parametrize("pattern", ["List Directory", "list_directory"])
def test_a_confirm_pattern_naming_a_kas_listing_asks(tmp_path, pattern):
    config = HooksConfig(confirm_tools=[pattern])
    assert _kas_listing(config, str(tmp_path)).action != TOOL_AUTO_APPROVE


@pytest.mark.parametrize("kind", ["read", "fetch"])
def test_a_confirm_list_the_load_could_not_read_leaves_a_read_kind_call_approved(tmp_path, kind):
    config = HooksConfig(confirm_tools_unknown=True)
    assert _judge(config, str(tmp_path), kind).action == TOOL_AUTO_APPROVE
