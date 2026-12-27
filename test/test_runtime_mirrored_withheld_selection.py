"""The shared runtime's mirrored array leaves the selection's servers out of its withheld record.

A codex or claude session on the shared runtime builds its array through
``AcpRuntime._mirrored_session_mcp``, which carries the projection's withheld record
(``_MirroredSessionMcp.withheld``) to the session's report. A server the session's own
MCP selection did not keep is reported once, by the session's "not given" block, so
this record leaves it out (``worker_mcp_selection.without_selection_withheld``) and
keeps its own codes for the servers the selection kept. With no selection the record
is the projection's, less what the array delivers.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from kiro_crew.acp import runtime as setup
from kiro_crew.acp import runtime_session_setup as setup_owner
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX

#: The selection filter these tests pin is the runtime fabric's: on only.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_SPEC = {"name": "kirocrew-worker", "tools": ["*"], "mcpServers": {"foo": {"command": "/bin/foo"}}}
#: What the mirror decided not to hand the session, the array's own control plane included.
_PROJECTED = (
    ("dropme", "switched_off"),
    ("dropbare", "no_transport"),
    ("bare", "no_transport"),
    ("narrowed", "tool_limit"),
    ("kirocrew-core", "switched_off"),
)


def _withheld(tmp_path, monkeypatch, backend: str, scope) -> dict[str, str]:
    """The record ``_mirrored_session_mcp`` carries for a session narrowed by *scope*."""
    handed = [{"name": "kirocrew-core"}, {"name": "foo"}]
    projection = SimpleNamespace(
        params={"mcpServers": handed},
        denied_tools=frozenset(),
        hidden_tools=frozenset(),
        derived_spec_snapshot=None,
        agent_spec=dict(_SPEC),
        zero_tools=False,
        builtin_tools=None,
        withheld_servers=_PROJECTED,
    )
    monkeypatch.setattr(
        setup,
        "mirror_for",
        lambda _backend: SimpleNamespace(session_projection=lambda *a, **k: projection),
    )
    monkeypatch.setattr(setup, "injection_server_names", lambda *a, **k: frozenset())
    monkeypatch.setattr(setup, "pooled_session_servers", lambda *a, **k: [])
    monkeypatch.setattr(setup, "_ref_spec_snapshot", lambda *a, **k: None)
    monkeypatch.setattr("kiro_crew.worker_mcp_selection.guard_scope", lambda _key: scope)
    monkeypatch.setattr(setup_owner, "with_ipc_pickups", lambda servers, **k: servers)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    runtime = AcpRuntime(work_dir=str(tmp_path), acp_backend=backend)

    async def _own(stubs, key, work_dir=""):
        return stubs, "tok"

    monkeypatch.setattr(runtime, "_own_stub_session", _own)
    out = asyncio.run(
        runtime._mirrored_session_mcp(
            "kirocrew-worker", work_dir=str(tmp_path), session_key="dashboard:w1", channel_id="c"
        )
    )
    assert out is not None
    return dict(out.withheld)


_BACKENDS = pytest.mark.parametrize("backend", [ACP_BACKEND_CODEX, ACP_BACKEND_CLAUDE])


@_BACKENDS
def test_the_servers_a_selection_kept_keep_their_codes_and_the_others_are_left_out(
    tmp_path, monkeypatch, backend
):
    scope = (("foo", "bare", "narrowed"), False)
    assert _withheld(tmp_path, monkeypatch, backend, scope) == {
        "bare": "no_transport",
        "narrowed": "tool_limit",
    }


@_BACKENDS
def test_with_no_selection_the_record_is_the_projections_less_what_is_delivered(
    tmp_path, monkeypatch, backend
):
    assert _withheld(tmp_path, monkeypatch, backend, (None, False)) == {
        "dropme": "switched_off",
        "dropbare": "no_transport",
        "bare": "no_transport",
        "narrowed": "tool_limit",
    }


@_BACKENDS
def test_a_bare_step_s_selection_of_one_server_leaves_nothing_in_the_record(
    tmp_path, monkeypatch, backend
):
    assert _withheld(tmp_path, monkeypatch, backend, (("foo",), True)) == {}
