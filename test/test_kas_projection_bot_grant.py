"""A Bot's own KAS chat is projected through main's ``bot_chat_spec``.

``kas_projection.project`` holds the block main keeps in ``KasHarness`` (with the
runtime fabric off and on): for a chat that carries app tools it must call
``channel_host.bot_grant.bot_chat_spec``, which adds the channel servers granted to
the Bot on top of its app servers. Calling ``conductor_session_spec`` alone would
start the Bot's chat without its granted channel server.
"""

from __future__ import annotations

import ast
import inspect

from kiro_crew.acp.harness import kas_projection


def _spec_branch() -> ast.If:
    """The ``carries_app_tools`` branch that builds the Bot chat's spec."""
    tree = ast.parse(inspect.getsource(kas_projection))
    found = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.If)
            and isinstance(node.test, ast.Call)
            and isinstance(node.test.func, ast.Name)
            and node.test.func.id == "carries_app_tools"
            and any(
                isinstance(n, ast.ImportFrom)
                and n.module in ("kiro_crew.channel_host.bot_grant", "kiro_crew.bot_chat_app_tools")
                for n in ast.walk(node)
            )
        ):
            found.append(node)
    assert len(found) == 1, f"{len(found)} spec branches"
    return found[0]


def test_a_bot_chat_is_projected_with_its_granted_servers():
    branch = _spec_branch()
    imports = [
        (n.module, a.name)
        for n in ast.walk(branch)
        if isinstance(n, ast.ImportFrom)
        for a in n.names
    ]
    calls = [
        [
            n.func.id
            for stmt in body
            for n in ast.walk(stmt)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        ]
        for body in (branch.body, branch.orelse)
    ]
    home = "kiro_crew.channel_host.bot_grant"
    assert sorted(imports) == [(home, "bot_chat_spec"), (home, "granted_chat_spec")]
    # A Bot's chat on another agent still answers the channels given to it.
    assert calls == [["bot_chat_spec"], ["granted_chat_spec"]]
