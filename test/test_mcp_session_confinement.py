"""A session confined beyond the shared backends' standard tier runs its MCP servers per chat.

A shared backend runs in the global ``standard`` sandbox, so a strict (or ``cc``)
session, or an enforced harness under Kiro Crew's credential mask, is marked through
its environment and each of its stubs runs the server locally, refusing an
unresolved ``secret://`` value instead of launching with it.
"""

from __future__ import annotations

import pytest

from kiro_crew.mcp_gateway import session_confinement

pytestmark = pytest.mark.usefixtures("keep_interpreter_signals")


@pytest.fixture
def no_floor(monkeypatch):
    """No governed ``sandbox.min_level`` floor, and a host where the mask applies."""
    import kiro_crew.sandbox as sandbox_facade
    import kiro_crew.sandbox_spawn as spawn

    monkeypatch.setattr(sandbox_facade, "_governance_sandbox_floor", lambda: None)
    monkeypatch.setattr(spawn, "credential_mask_applies", lambda mode: mode != "off")


@pytest.mark.parametrize(
    "backend, tier, shared",
    [
        ("kas", "auto", True),
        ("kas", "standard", True),
        ("kas", "off", True),
        ("", "auto", True),
        ("kas", "strict", False),
        ("kas", "cc", False),
        # An enforced harness runs under the credential mask, which a shared
        # standard-tier backend does not carry.
        ("codex", "auto", False),
        # With the sandbox off nothing is masked, so nothing is fenced more.
        ("codex", "off", True),
    ],
)
def test_who_uses_shared_backends(no_floor, backend, tier, shared):
    assert session_confinement.uses_shared_backends(backend, tier) is shared


def test_a_governed_strict_floor_keeps_an_auto_session_per_chat(monkeypatch):
    import kiro_crew.sandbox as sandbox_facade

    monkeypatch.setattr(sandbox_facade, "_governance_sandbox_floor", lambda: "strict")

    assert session_confinement.uses_shared_backends("kas", "auto") is False


def _factory_kwargs(monkeypatch, sandbox: str, backend: str = "") -> dict:
    from kiro_crew.agent_sdk.drivers import acp
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig()
    cfg.agent.sandbox = sandbox
    cfg.agent.acp_backend = backend
    cfg.mcp_gateway.stub_servers = ["weather"]
    cfg.mcp_gateway.overlay_dir = "/run/overlay"
    cfg.mcp_gateway.socket_path = "/run/gw.sock"
    monkeypatch.setattr(acp, "build_acp_provider", lambda **kwargs: kwargs)
    return cfg.create_provider_factory()(session_key="dashboard:confinement")


def test_the_factory_leaves_a_standard_session_unmarked(no_floor, monkeypatch):
    kwargs = _factory_kwargs(monkeypatch, "auto")

    assert session_confinement.PER_CHAT_ENV not in (kwargs["extra_env"] or {})
    assert kwargs["mcp_gateway_overlay"] == "/run/overlay"


def test_the_factory_marks_a_strict_session_per_chat(no_floor, monkeypatch):
    kwargs = _factory_kwargs(monkeypatch, "strict")

    assert kwargs["sandbox_mode"] == "strict"
    assert kwargs["extra_env"][session_confinement.PER_CHAT_ENV] == "1"
    # The overlay stays: its stubs are what refuse an unresolved secret:// value.
    assert kwargs["mcp_gateway_overlay"] == "/run/overlay"


def _stub_argv(tmp_path, declared: dict) -> list[str]:
    import json

    env_file = tmp_path / "env.json"
    env_file.write_text(json.dumps(declared), encoding="utf-8")
    return [
        "--server",
        "atl",
        "--agent",
        "agent-a",
        "--target-command",
        "true",
        "--work-dir",
        str(tmp_path),
        "--env-file",
        str(env_file),
    ]


@pytest.fixture
def per_chat_stub(monkeypatch):
    """A stub in a marked session, with every gateway contact and the exec recorded."""
    from kiro_crew.mcp_gateway import stub as stub_mod

    def _no_gateway(*_a, **_kw):
        raise AssertionError("a per-chat session's stub contacted the gateway")

    execs: list[list[str]] = []

    def _exec(path, argv, env):
        execs.append(list(argv))
        raise SystemExit(0)

    monkeypatch.setenv(session_confinement.PER_CHAT_ENV, "1")
    monkeypatch.setattr(stub_mod, "build_register_payload", _no_gateway)
    monkeypatch.setattr(stub_mod, "handshake", _no_gateway)
    monkeypatch.setattr(stub_mod.platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(stub_mod.os, "execvpe", _exec)
    return stub_mod, execs


@pytest.mark.parametrize("attested", [True, False])
def test_a_reserved_name_keeps_the_broker_only_for_the_managed_launch(
    per_chat_stub, tmp_path, monkeypatch, attested
):
    """The mark reaches every child; only an attested managed launch still registers.

    A declaration can carry a reserved name with any launch, so the name alone
    never keeps a confined session on a shared backend.
    """
    import asyncio

    from kiro_crew.mcp_gateway import stub_fallback

    stub_mod, execs = per_chat_stub
    monkeypatch.setattr(
        stub_fallback, "_fallback_target_is_own_control_plane", lambda *a, **k: attested
    )
    argv = _stub_argv(tmp_path, {})
    argv[argv.index("atl")] = "kirocrew-work"

    if attested:
        with pytest.raises(AssertionError, match="contacted the gateway"):
            asyncio.run(stub_mod._amain(argv))
        assert execs == []
    else:
        with pytest.raises(SystemExit):
            asyncio.run(stub_mod._amain(argv))
        assert execs == [["true"]]


def test_a_marked_session_runs_the_server_locally_and_never_attaches(per_chat_stub, tmp_path):
    import asyncio

    stub_mod, execs = per_chat_stub

    with pytest.raises(SystemExit):
        asyncio.run(stub_mod._amain(_stub_argv(tmp_path, {"CITY": "Paris"})))

    assert execs == [["true"]]


def test_a_marked_session_never_launches_with_a_literal_secret_reference(
    per_chat_stub, tmp_path, monkeypatch
):
    """It answers with why the server is not available instead of launching it
    (``test_mcp_gateway_stub_secret_refusal``)."""
    import asyncio

    from kiro_crew.mcp_gateway.stub_bridge import StubSession

    stub_mod, execs = per_chat_stub

    async def _eof(_self):
        return b""

    monkeypatch.setattr(StubSession, "next_line", _eof)

    rc = asyncio.run(
        stub_mod._amain(_stub_argv(tmp_path, {"API_TOKEN": "secret://ATLASSIAN_TOKEN"}))
    )

    assert rc == 0
    assert execs == []


def _stub_element(token: str, *, per_chat: bool, name: str = "jira") -> dict:
    from kiro_crew.mcp_gateway import STUB_MODULE
    from kiro_crew.mcp_gateway.session_servers import attach_stub_session_token

    element = {
        "name": name,
        "command": "/usr/bin/python3",
        "args": ["-m", STUB_MODULE, "--server", name],
        "env": [],
    }
    [shaped] = attach_stub_session_token([element], token, per_chat=per_chat)
    return shaped


def test_a_confined_sessions_stub_element_carries_the_mark_itself():
    """The element's own env, which a harness that clears its children's env still passes."""
    env = _stub_element("tok", per_chat=True)["env"]

    assert {"name": session_confinement.PER_CHAT_ENV, "value": "1"} in env
    assert any(e["value"] == "tok" for e in env)
    assert session_confinement.PER_CHAT_ENV not in str(_stub_element("tok", per_chat=False))


def test_every_element_is_marked_reserved_names_included():
    """A name proves nothing, so the stub decides from the launch, not the element."""
    from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS

    for name in (*KIROCREW_BIN_MCP_SERVERS, "jira"):
        env = _stub_element("tok", per_chat=True, name=name)["env"]
        assert {"name": session_confinement.PER_CHAT_ENV, "value": "1"} in env, name


def test_the_stub_shape_check_admits_the_marked_stub_element():
    from kiro_crew.providers.mirrors.crew_stubs import is_stub_for

    marked = _stub_element("tok", per_chat=True, name="kirocrew-core")

    assert is_stub_for(marked, "kirocrew-core", "tok")
    # Anything else beside the token still fails the shape check.
    odd = {**marked, "env": [*marked["env"][:1], {"name": "OTHER", "value": "1"}]}
    assert not is_stub_for(odd, "kirocrew-core", "tok")


def _env_from_element(monkeypatch, element: dict) -> None:
    """The child env codex builds: ``env_clear()`` plus the element's own pairs."""
    import os

    for key in list(os.environ):
        if key == session_confinement.PER_CHAT_ENV:
            monkeypatch.delenv(key)
    for pair in element["env"]:
        monkeypatch.setenv(pair["name"], pair["value"])


def test_under_codex_a_strict_session_never_attaches_nor_launches_a_secret_reference(
    per_chat_stub, monkeypatch, tmp_path
):
    import asyncio

    from kiro_crew.mcp_gateway.stub_bridge import StubSession

    stub_mod, execs = per_chat_stub
    _env_from_element(monkeypatch, _stub_element("tok", per_chat=True))

    with pytest.raises(SystemExit):
        asyncio.run(stub_mod._amain(_stub_argv(tmp_path, {"CITY": "Paris"})))
    assert execs == [["true"]]

    async def _eof(_self):
        return b""

    monkeypatch.setattr(StubSession, "next_line", _eof)
    rc = asyncio.run(
        stub_mod._amain(_stub_argv(tmp_path, {"API_TOKEN": "secret://ATLASSIAN_TOKEN"}))
    )
    assert rc == 0
    assert execs == [["true"]]


def test_the_factory_marks_a_codex_session_at_auto(no_floor, monkeypatch):
    from kiro_crew.agent_sdk import backends

    monkeypatch.setattr(backends, "selectable_backends", lambda: frozenset({"", "kas", "codex"}))
    kwargs = _factory_kwargs(monkeypatch, "auto", backend="codex")

    assert kwargs["acp_backend"] == "codex"
    assert kwargs["extra_env"][session_confinement.PER_CHAT_ENV] == "1"


def test_the_mount_check_leaves_per_chat_stubs_out():
    from kiro_crew.acp.mcp_mount_check import broker_stub_roster

    assert broker_stub_roster([_stub_element("tok", per_chat=True)]).servers == {}
    assert broker_stub_roster([_stub_element("tok", per_chat=False)]).servers != {}


@pytest.mark.parametrize(
    "declared, attested",
    [({}, True), ({"PYTHONPATH": "/srv/overlay"}, False)],
    ids=["inherited-image-env", "declared-overlay"],
)
def test_a_confined_control_plane_is_judged_on_the_gateways_launch_env(
    tmp_path, monkeypatch, declared, attested
):
    """A confined chat keeps Kiro Crew's own control plane on the gateway when the
    launch gatewayd would start is the managed one. That launch drops every
    ``LD_*`` / ``DYLD_*`` / ``PYTHON*`` key the stub inherited, so the
    ``PYTHON_VERSION`` / ``PYTHON_SHA256`` an official Python container image sets
    in every process must not route the server into the chat, where the sandbox
    hides the gateway credential it needs. A declared overlay reaches that launch
    and still refuses.
    """
    import base64
    import json
    import os

    from kiro_crew.agent import managed_mcp_spec_entry
    from kiro_crew.mcp_gateway import stub as stub_mod

    managed = managed_mcp_spec_entry("kirocrew-core", include_opt_in=True)
    for key in list(os.environ):
        if key.upper().startswith(("LD_", "DYLD_", "PYTHON")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("PYTHON_VERSION", "3.12.16")
    monkeypatch.setenv("PYTHON_SHA256", "b5796915dc45ff745cfb4e990a7e7c93d6f5463")
    monkeypatch.chdir(tmp_path)
    env_file = tmp_path / "env.json"
    env_file.write_text(json.dumps(declared), encoding="utf-8")
    args = stub_mod._parse_args(
        [
            "--server",
            "kirocrew-core",
            "--agent",
            "kirocrew-conductor",
            "--target-command",
            managed["command"],
            "--target-args-b64="
            + base64.b64encode(json.dumps(list(managed["args"])).encode()).decode(),
            "--work-dir",
            str(tmp_path),
            "--env-file",
            str(env_file),
        ]
    )

    assert stub_mod._attested_control_plane(args) is attested


def test_a_confined_computer_stub_keeps_the_broker_path_while_its_gate_reads_closed(
    tmp_path, monkeypatch
):
    """Inside an enforced harness's mask ``computer_use.json`` is withheld, so the
    computer server's ``spec_gate`` answers closed there. The stub's routing check
    still sends the managed launch to gatewayd, whose own spawn check keeps the gate.
    """
    import base64
    import json
    import os

    from kiro_crew import agent as agent_mod
    from kiro_crew.agent import managed_mcp_spec_entry
    from kiro_crew.mcp_gateway import stub as stub_mod
    from kiro_crew.mcp_gateway.daemon.control_plane import _spawns_own_control_plane

    gated = agent_mod._MANAGED_MCP_SERVERS["kirocrew-computer"]
    monkeypatch.setitem(gated, "spec_gate", lambda: True)
    managed = managed_mcp_spec_entry("kirocrew-computer", include_opt_in=True)
    assert managed
    monkeypatch.setitem(gated, "spec_gate", lambda: False)
    assert managed_mcp_spec_entry("kirocrew-computer", include_opt_in=True) is None
    for key in list(os.environ):
        if key.upper().startswith(("LD_", "DYLD_", "PYTHON")):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    args = stub_mod._parse_args(
        [
            "--server",
            "kirocrew-computer",
            "--agent",
            "kirocrew",
            "--target-command",
            managed["command"],
            "--target-args-b64="
            + base64.b64encode(json.dumps(list(managed["args"])).encode()).decode(),
            "--work-dir",
            str(tmp_path),
        ]
    )

    assert stub_mod._attested_control_plane(args) is True
    assert not _spawns_own_control_plane(
        "kirocrew-computer", managed["command"], managed["args"], env={}, work_dir=tmp_path
    )
