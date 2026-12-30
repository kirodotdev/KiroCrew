"""Structural pins for H6 at the MCP seams: each harness's servers reach only its sessions.

A topic part of ``test_harness_parity.py``, whose module docstring describes the
invariants; the ids are those of ``docs/system-specs/modules/harness-parity.md``.
"""

from __future__ import annotations

import ast
import inspect
import re
import textwrap
from unittest.mock import MagicMock

from kiro_crew.acp import client as acp_client
from kiro_crew.agent_sdk import backends as acp_backends
from kiro_crew.providers import mirrors

#: The MCP seams spliced into ``AcpClient``'s session-setup paths. Declared rather
#: than discovered so a DELETED splice fails the test below. ``adapter`` is the one
#: splice that asks the process adapter for ``self.backend``
#: (``_adapter_session_mcp_servers``); ``harness`` asks the client class of
#: ``self.backend`` (``_harness_session_mcp_servers``: empty on ``AcpClient``, claude's
#: own array on ``ClaudeAcpClient``). codex is absent because its seam is on the
#: harness, and kiro-cli has none (``--agent`` carries its servers).
_MCP_SEAM_HOOKS = ["adapter", "harness"]

#: The client hook each process adapter's ``session_mcp_servers`` asks, by adapter.
#: An adapter absent here keeps the base default, which adds no server.
_ADAPTER_MCP_SEAMS = {
    "MimoCodeLaunch": "mimocode",
    "CopilotLaunch": "copilot",
    "AntigravityLaunch": "antigravity",
    "PiLaunch": "pi",
}


def test_each_mcp_seam_is_spliced_only_for_its_own_harness() -> None:
    """H6: a per-harness hook must not reach a session of a different harness.

    Both defaults return ``[]``, so an ungated splice is inert in this tree — but an
    edition that overrides both hooks would hand one harness's session another's
    server entries, and the cost differs by harness: opencode fails the whole
    ``session/new`` with ``-32602``, while a host that validates nothing accepts the
    entry and leaves a server silently unwired. Pinned at the source, in the file's
    existing idiom, because the splice sits inside an async session-setup path with
    no unit-level seam.
    """
    splice = re.compile(r"self\._(?P<h>[a-z]+)_session_mcp_servers\(\)")
    for fn in (
        acp_client.AcpClient._new_session_following_substitution,
        acp_client.AcpClient._initialize_session,
    ):
        source = inspect.getsource(fn)
        hooks = sorted({m.group("h") for m in splice.finditer(source)})
        # Held to the DECLARED set, not merely to whatever is found. Discovery alone
        # is one-sided: deleting a required splice removes that name from `hooks`, so
        # every remaining hook still passes its guard check and the harness that lost
        # its servers is the one nobody asserted. Equality catches both directions --
        # a missing name is a deleted seam, an extra one is a new harness that must be
        # declared here and then gated below.
        assert hooks == _MCP_SEAM_HOOKS, (
            f"{fn.__name__}: spliced MCP seams {hooks} != declared {_MCP_SEAM_HOOKS}. "
            "A missing name means a harness lost its mirrored servers; an extra one "
            "means a new seam -- add it here and gate it on its own _is_<harness>."
        )
        # The shared accessor is never spliced bare: a bare call is invisible to the
        # per-hook regex above, so its guard would go unchecked. Every harness reaches
        # it through its own named seam.
        assert "self._session_mcp_servers()" not in source, (
            f"{fn.__name__}: a bare _session_mcp_servers() splice; route it through "
            "the harness's own _<harness>_session_mcp_servers seam"
        )
        # Each OCCURRENCE carries its own guard, naming its own harness. A search of
        # the whole function body would be satisfied by an unrelated ``if self._is_x``
        # elsewhere in it, so an ungated splice would read as gated -- which is the
        # weaker check this one replaces. opencode is the member whose array a stray
        # element costs entirely: a malformed entry fails the WHOLE session/new with
        # -32602 there, so an ungated splice of ANOTHER harness's hook into an opencode
        # session is the worst-consequence version of this defect, not the mildest.
        for m in splice.finditer(source):
            h = m.group("h")
            if h in ("adapter", "harness"):
                # Gated by construction: the adapter is the one for ``self.backend``,
                # and each adapter asks only its own hook (the test below); the
                # harness hook is the client class's own, and only ClaudeAcpClient,
                # GooseAcpClient, OpencodeAcpClient and DeepseekAcpClient fill it
                # (pinned below).
                continue
            tail = source[m.end() : m.end() + 80]
            assert re.match(rf"\s+if\s+self\._is_{h}\b", tail), (
                f"{fn.__name__}: the {h} seam is spliced without its own "
                f"`if self._is_{h}` guard on that same element"
            )


def test_only_the_claude_goose_opencode_and_deepseek_clients_fill_the_harness_mcp_seam() -> None:
    """The ``harness`` splice adds nothing on the shared class, and claude's, goose's,
    opencode's or deepseek's array on its own class: the gate is which class the
    backend builds."""
    shared = acp_client.AcpClient(acp_backend="")
    assert shared._harness_session_mcp_servers() == []
    filled = [
        cls.__name__
        for cls in (
            acp_client.AcpClient,
            acp_client.ClaudeAcpClient,
            acp_client.GooseAcpClient,
            acp_client.OpencodeAcpClient,
            acp_client.DeepseekAcpClient,
        )
        if "_harness_session_mcp_servers" in vars(cls)
        and vars(cls)["_harness_session_mcp_servers"]
        is not vars(acp_client.AcpClient)["_harness_session_mcp_servers"]
    ]
    assert filled == [
        "ClaudeAcpClient",
        "GooseAcpClient",
        "OpencodeAcpClient",
        "DeepseekAcpClient",
    ]
    assert "self._claude_session_mcp_servers()" in inspect.getsource(
        acp_client.ClaudeAcpClient._harness_session_mcp_servers
    )
    assert "self._goose_session_mcp_servers()" in inspect.getsource(
        acp_client.GooseAcpClient._harness_session_mcp_servers
    )
    assert "self._opencode_session_mcp_servers()" in inspect.getsource(
        acp_client.OpencodeAcpClient._harness_session_mcp_servers
    )
    assert "self._deepseek_session_mcp_servers()" in inspect.getsource(
        acp_client.DeepseekAcpClient._harness_session_mcp_servers
    )


def test_each_process_adapter_asks_only_its_own_mcp_seam() -> None:
    """H6 at the adapter: the hook a session's array is spliced from is that harness's.

    Every adapter registered for the client is listed, so a new one fails here until
    it says which client hook it asks, or that it keeps the default of none.
    """
    from kiro_crew.acp.harness import _PROCESS_ADAPTERS, ProcessAdapter

    seen = {}
    for backend, adapter_cls in _PROCESS_ADAPTERS.items():
        name = adapter_cls.__name__
        hook = _ADAPTER_MCP_SEAMS.get(name)
        override = adapter_cls.session_mcp_servers
        if hook is None:
            assert (
                override is ProcessAdapter.session_mcp_servers
            ), f"{name} overrides session_mcp_servers; declare its hook above"
            assert adapter_cls().session_mcp_servers(MagicMock()) == []
            continue
        seen[name] = hook
        assert override is not ProcessAdapter.session_mcp_servers, name
        source = inspect.getsource(override)
        assert source.count("_session_mcp_servers()") == 1, (name, source)
        assert f"session._{hook}_session_mcp_servers()" in source, (name, source)
        assert adapter_cls.backend == backend
    assert seen == _ADAPTER_MCP_SEAMS


def test_codex_mcp_seam_projects_through_its_mirror() -> None:
    """The seam is FILLED, and it fills from the mirror rather than from itself.

    An empty array is byte-identical for kiro-cli (``--agent`` carries its
    servers) and a real gap for codex: the adapter reads no spec of Crew's, so a
    selectable public backend would serve sessions with no ``spawn_run``, no
    ``cron_add``, no ``send_message`` and no error anywhere.

    What this pins is WHERE the array comes from. A translator written on the
    harness rather than in ``providers/mirrors/codex.py`` is the shape the mirror
    folder exists to stop: one per-harness override per author, each rediscovering
    the same projection.
    """
    from kiro_crew.acp.harness import codex as codex_harness

    source = inspect.getsource(codex_harness.CodexHarness.session_mcp_servers)
    assert "drop_unadvertised_transports" in source
    assert acp_backends.ACP_BACKEND_CODEX in acp_backends.ACP_BACKENDS_SESSION_MCP_ARRAY
    assert mirrors.mirror_for(acp_backends.ACP_BACKEND_CODEX) is not None


def test_opencode_mcp_seam_projects_through_its_mirror() -> None:
    """The same three facts for opencode, and the one that had to be MEASURED.

    This seam was empty on the reading that opencode's ``initialize`` advertises
    ``mcpCapabilities`` of http and sse and no stdio, so the array could not carry
    Crew's stdio servers. ACP's ``McpCapabilities`` has exactly two boolean fields
    and no stdio field, so no conforming agent can advertise stdio and the absence
    was never evidence -- driven against a real ``opencode acp``, the element Crew
    already emits is accepted. Until then a selectable harness served sessions with
    no ``spawn_run``, no ``cron_add`` and no ``send_message``, and nothing was red.

    What it must NOT contain is codex's transport filter: this harness accepts
    ``http`` and ``sse`` elements too, so dropping them would remove capability the
    session would have had.
    """
    source = inspect.getsource(acp_client.OpencodeAcpClient._opencode_session_mcp_servers)
    assert "self._session_mcp_servers()" in source
    assert acp_backends.ACP_BACKEND_OPENCODE in acp_backends.ACP_BACKENDS_SESSION_MCP_ARRAY
    assert mirrors.mirror_for(acp_backends.ACP_BACKEND_OPENCODE) is not None
    # The absent filter is read off the AST rather than the text, because the
    # docstring EXPLAINS why codex's filter is not applied here -- a substring check
    # would be satisfied by deleting that explanation and broken by writing it.
    fn = ast.parse(textwrap.dedent(source)).body[0]
    assert isinstance(fn, ast.FunctionDef)
    called = {
        node.func.id
        for node in ast.walk(fn)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "drop_unadvertised_transports" not in called, (
        "the opencode hook applies codex's transport filter, which would drop the "
        "http and sse elements this harness accepts"
    )
