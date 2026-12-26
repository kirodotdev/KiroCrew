"""Governance judges an MCP tool whose name contains ``__`` under the right server.

The ``mcp__<server>__<tool>`` title is read back by splitting at its LAST ``__``,
so a tool named ``github__create_issue`` on server ``srv`` reads as tool
``create_issue`` on server ``srv__github``. A caller that also holds the trusted
identity passes it as ``mcp_ref``; when the title is only that identity spelled
the ``mcp__`` way, its mis-split reading may still deny the call but must not
refuse it under an allow list.
"""

from __future__ import annotations

import pytest

from kiro_crew.platform.governance import gate_decision, parse_policy

TOOL = "github__create_issue"
TITLE = f"mcp__srv__{TOOL}"
REF = f"@srv/{TOOL}"


def _ceiling(**mcp):
    return parse_policy({"version": 1, "boot": {}, "mcp": mcp})


def _trusted(ceiling, title=TITLE, ref=REF):
    return gate_decision(ceiling, None, title, mcp_ref=ref, mcp_identity_trusted=True)


def test_an_allow_list_naming_the_server_admits_its_dunder_tool() -> None:
    assert _trusted(_ceiling(mode="allow", allow=["@srv"])).permitted is True


@pytest.mark.parametrize("rule", ["@srv", REF], ids=["server", "tool"])
def test_a_deny_on_the_server_or_the_tool_still_binds(rule) -> None:
    assert _trusted(_ceiling(mode="deny", deny=[rule])).permitted is False


@pytest.mark.parametrize(
    "rule", ["@srv__github", "@srv__github/create_issue"], ids=["server", "tool"]
)
def test_a_deny_written_on_the_split_spelling_still_binds(rule) -> None:
    """The spelling the refusal message printed before this fix: a rule an
    operator copied from it keeps refusing the call."""
    assert _trusted(_ceiling(mode="deny", deny=[rule])).permitted is False


def test_an_allow_list_naming_another_server_still_refuses() -> None:
    assert _trusted(_ceiling(mode="allow", allow=["@other"])).permitted is False


@pytest.mark.parametrize(
    ("mcp", "title", "ref"),
    [
        ({"mode": "allow", "allow": ["@srv"]}, "mcp__other__x", "@srv/x"),
        ({"mode": "deny", "deny": ["@srv/drop"]}, "mcp__srv__drop", "@srv/list"),
    ],
    ids=["other-server", "same-server-other-tool"],
)
def test_a_title_naming_a_different_call_is_still_asked(mcp, title, ref) -> None:
    """Only a title that restates ``mcp_ref`` exactly is judged deny-only; any other
    title is a second name for the call and must be permitted too."""
    assert _trusted(_ceiling(**mcp), title=title, ref=ref).permitted is False


def test_without_a_trusted_identity_the_title_is_still_judged() -> None:
    """A harness that sends no identity has only the title, so it is read as before."""
    ceiling = _ceiling(mode="allow", allow=["@srv"])

    assert gate_decision(ceiling, None, TITLE).permitted is False
    assert gate_decision(ceiling, None, "mcp__srv__list_repos").permitted is True


@pytest.fixture
def allow_srv_ceiling(tmp_path, monkeypatch):
    """The live platform context carries an ``mcp`` allow list naming only ``@srv``."""
    import dataclasses

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.platform import context as ctx_mod
    from kiro_crew.platform import governance_profiles as gp
    from kiro_crew.platform.bootstrap import build_default_context

    monkeypatch.setattr(gp, "_PROFILES_DIR", tmp_path / "profiles")
    gp.reset_store()
    base = build_default_context(KiroCrewConfig.load())
    ctx_mod.set_context(
        dataclasses.replace(base, governance=_ceiling(mode="allow", allow=["@srv"]))
    )
    yield
    ctx_mod.reset_context()
    gp.reset_store()


def _gate(trusted: bool):
    from kiro_crew.hooks import HookManager, HooksConfig

    return HookManager(HooksConfig()).on_tool_call(
        TITLE,
        session_key="dashboard:chat-1",
        mcp_server_name="srv",
        mcp_tool_name=TOOL,
        mcp_identity_trusted=trusted,
    )


def test_the_tool_gate_admits_a_dunder_tool_named_by_its_identity(allow_srv_ceiling) -> None:
    """The gate a chat call meets: an ``mcp__`` title beside the identity the
    harness stamped. Before the fix the title's split refused the call."""
    from kiro_crew.hooks import TOOL_DENY

    result = _gate(trusted=True)

    assert result.action != TOOL_DENY, result.reason


def test_the_tool_gate_still_reads_the_title_of_an_unverified_identity(allow_srv_ceiling) -> None:
    """A pair that did not come from a provenance-verified source cannot lift the
    title's reading, so the same call is refused as before."""
    from kiro_crew.hooks import TOOL_DENY

    result = _gate(trusted=False)

    assert result.action == TOOL_DENY
    assert "@srv__github/create_issue" in result.reason


@pytest.mark.parametrize(
    ("server", "refused"), [("other", True), ("srv", False)], ids=["unlisted", "listed"]
)
def test_the_tool_gate_reads_the_name_a_harness_stated_beside_its_title(
    allow_srv_ceiling, server, refused
) -> None:
    """claude-agent-acp titles an MCP call ``<server>: <tool>`` and sends no
    identity, so the ``mcp__`` name its ``tool_call`` frame stated is the only
    form in which the ceiling can meet a server Crew did not place."""
    from kiro_crew.hooks import TOOL_DENY, HookManager, HooksConfig

    result = HookManager(HooksConfig()).on_tool_call(
        f"{server}: list_repos",
        session_key="dashboard:chat-1",
        stated_mcp_name=f"mcp__{server}__list_repos",
    )

    assert (result.action == TOOL_DENY) is refused, result.reason
