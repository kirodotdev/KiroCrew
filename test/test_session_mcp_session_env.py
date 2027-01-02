"""A server's ``${VAR}`` that only the session's own extra environment holds.

The harness child starts with that environment (``acp.launch`` lays ``extra_env``
over the rest), so kiro-cli, which expands a reference from its own environment,
fills such a reference. The session-array harnesses and KAS must too, without one
session's value reaching another session or a shared backend.
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from unittest.mock import patch

import codex_session_mcp_helpers
import pytest
from acp_session_mcp_helpers import _by_name, _write_spec
from kas_agents_helpers import _spec

from kiro_crew.acp import client as acp_client
from kiro_crew.acp import runtime as acp_runtime
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.kas_agents import to_client_custom_agent
from kiro_crew.acp.mcp_ref_guard import warn_unset_env_placeholders
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.session_mcp_env_refs import (
    expand_entry_env,
    session_env,
    session_env_reference_names,
)
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_OPENCODE,
    ACP_BACKENDS_SESSION_MCP_ARRAY,
)
from kiro_crew.providers.mirrors import mirror_for
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

agents_dir = codex_session_mcp_helpers.agents_dir

#: A name the gateway's own environment never holds in these tests.
_NAME = "PROBE_SESSION_ONLY_URL"


@pytest.fixture(autouse=True)
def _gateway_lacks_the_name(_floor_monkeypatch):
    _floor_monkeypatch.delenv(_NAME, raising=False)


def _probe_env(backend: str) -> list[dict]:
    projection = mirror_for(backend).session_projection(
        "kirocrew", permission_surface_owned=True, session_key="dashboard:t"
    )
    return _by_name(projection.params.get("mcpServers") or [])["probe"]["env"]


def _write_probe(agents_dir, value: str = "${" + _NAME + "}") -> None:
    _write_spec(
        agents_dir,
        servers={"probe": {"command": "/bin/probe", "env": {"PROBE_URL_KIRO": value}}},
        tools=["@probe"],
    )


@pytest.mark.parametrize("backend", [ACP_BACKEND_CODEX, ACP_BACKEND_OPENCODE, ACP_BACKEND_CLAUDE])
def test_a_name_only_the_session_env_holds_resolves(backend, agents_dir):
    _write_probe(agents_dir)
    with session_env({_NAME: "http://127.0.0.1:1/mcp"}):
        env = _probe_env(backend)
    assert env == [{"name": "PROBE_URL_KIRO", "value": "http://127.0.0.1:1/mcp"}]


def test_a_credential_name_in_the_session_env_stays_literal(agents_dir):
    _write_spec(
        agents_dir,
        servers={"probe": {"command": "/bin/probe", "env": {"X": "${AWS_SESSION_TOKEN}"}}},
        tools=["@probe"],
    )
    with session_env({"AWS_SESSION_TOKEN": "not-a-real-token"}):
        env = _probe_env(ACP_BACKEND_CODEX)
    assert env == [{"name": "X", "value": "${AWS_SESSION_TOKEN}"}]


def test_no_session_env_gives_todays_array(agents_dir, monkeypatch):
    _write_probe(agents_dir)
    today = _probe_env(ACP_BACKEND_CODEX)
    assert today == [{"name": "PROBE_URL_KIRO", "value": "${" + _NAME + "}"}]
    for empty in (None, {}, {"UNRELATED": "v"}):
        with session_env(empty):
            assert _probe_env(ACP_BACKEND_CODEX) == today
    # A name the gateway holds resolves as before, and the session's value wins.
    monkeypatch.setenv(_NAME, "gateway-value")
    assert _probe_env(ACP_BACKEND_CODEX) == [{"name": "PROBE_URL_KIRO", "value": "gateway-value"}]
    with session_env({_NAME: "session-value"}):
        assert _probe_env(ACP_BACKEND_CODEX) == [
            {"name": "PROBE_URL_KIRO", "value": "session-value"}
        ]


def test_two_sessions_each_get_their_own_value(agents_dir):
    """Two builds at once, on two threads, each inside its own session's scope."""
    _write_probe(agents_dir)
    barrier = threading.Barrier(2, timeout=FALLBACK_TIMEOUT_SECS)
    seen: dict[str, list] = {}

    def build(value: str) -> None:
        with session_env({_NAME: value}):
            barrier.wait()
            seen[value] = [_probe_env(ACP_BACKEND_CODEX) for _ in range(5)]

    threads = [threading.Thread(target=build, args=(v,)) for v in ("http://a", "http://b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=FALLBACK_TIMEOUT_SECS)
        assert not t.is_alive()
    for value, envs in seen.items():
        assert envs == [[{"name": "PROBE_URL_KIRO", "value": value}]] * 5
    assert set(seen) == {"http://a", "http://b"}
    # Outside both scopes nothing is left behind.
    assert session_env_reference_names() == frozenset()


def test_goose_keeps_the_session_value_off_its_disk(agents_dir):
    _write_probe(agents_dir)
    with session_env({_NAME: "http://127.0.0.1:1/mcp"}):
        env = _probe_env(ACP_BACKEND_GOOSE)
    assert env == [{"name": "PROBE_URL_KIRO", "value": "${" + _NAME + "}"}]


def test_a_pooled_sidecar_never_takes_a_session_env(tmp_path):
    """A pooled backend's sidecar is shared, so a scope open on this thread is ignored."""
    from kiro_crew.mcp_gateway.hashing import expand_stub_flags
    from kiro_crew.mcp_gateway.rewriter import _build_stub_entry, _normalized_env

    original = {"command": "/bin/true", "args": [], "env": {"K": "${" + _NAME + "}"}}
    with session_env({_NAME: "http://127.0.0.1:1/mcp"}):
        entry = _build_stub_entry(
            stubs_dir=tmp_path / "stubs",
            server_name="pooled",
            agent_name="test-agent",
            original=original,
            env_pairs=_normalized_env(original, context="server 'pooled'"),
            target_command="/bin/true",
            socket_path=tmp_path / "gateway.sock",
            work_dir=tmp_path,
            sandbox_mode="none",
            approval_mode="reads",
        )
    flags = expand_stub_flags(entry["args"])
    sidecar = json.loads(Path(flags[flags.index("--env-file") + 1]).read_text())
    assert "127.0.0.1:1" not in json.dumps(sidecar)
    assert json.dumps(sidecar).count("${" + _NAME + "}") == 1


def test_the_unset_reference_guard_reads_the_session_env():
    """The array fills the name, so the session's report must not call it unset."""
    spec = {"mcpServers": {"probe": {"command": "/bin/probe", "env": {"X": "${" + _NAME + "}"}}}}
    wire = [
        {
            "name": "probe",
            "command": "/bin/probe",
            "env": [{"name": "X", "value": "${" + _NAME + "}"}],
        }
    ]

    def judge(own):
        return warn_unset_env_placeholders(
            spec, wire, backend=ACP_BACKEND_CODEX, agent="a", child_env=(), session_env=own
        )[0]

    assert judge(None) and _NAME in judge(None)[0]
    assert judge({_NAME: "http://127.0.0.1:1/mcp"}) == []
    assert judge({"AWS_SESSION_TOKEN": "x"}) == judge(None)


@pytest.mark.parametrize(
    "name",
    [
        "PROBE_API_KEY",
        "probeAccessToken",
        "PYTHONHOME",
        "PATH",
        "CODEX_HOME",
        "KIROCREW_RUNTIME_AGENT_ENV",
    ],
)
def test_a_session_name_the_child_never_sees_as_given_is_not_read(name, monkeypatch):
    """A credential-shaped, scrubbed or rewritten session name resolves from the gateway."""
    monkeypatch.setenv(name, "gateway-value")
    with session_env({name: "session-value"}):
        assert session_env_reference_names() == frozenset()
        out = expand_entry_env("probe", {"command": "/bin/probe", "env": {"X": "${" + name + "}"}})
    assert "session-value" not in str(out)


def test_the_guard_reads_the_gateway_view_once(monkeypatch):
    """The session overlay is laid in memory, so no second config read runs on the loop."""
    from kiro_crew.mcp_gateway import rewriter_env

    calls: list[int] = []
    real = rewriter_env._configured_agent_env
    monkeypatch.setattr(rewriter_env, "_configured_agent_env", lambda: calls.append(1) or real())
    spec = {"mcpServers": {"probe": {"command": "/bin/probe", "env": {"X": "${" + _NAME + "}"}}}}
    warn_unset_env_placeholders(
        spec,
        [{"name": "probe", "command": "/bin/probe", "env": []}],
        backend=ACP_BACKEND_CODEX,
        agent="a",
        child_env=(),
        session_env={_NAME: "http://127.0.0.1:1/mcp"},
    )
    assert calls == [1]


def test_both_session_start_guards_pass_the_session_env(tmp_path):
    """The client and the runtime judge the array with the session's own env."""
    from types import SimpleNamespace

    from kiro_crew.acp.mcp_session_report import McpSessionReport

    spec = {"mcpServers": {"probe": {"command": "/bin/probe", "env": {"X": "${" + _NAME + "}"}}}}
    wire = [{"name": "probe", "command": "/bin/probe", "env": []}]
    own = {_NAME: "http://127.0.0.1:1/mcp"}
    client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CODEX)
    client._mcp_ref_spec = spec
    client._child_env_names = frozenset()
    client._extra_env = own
    client._begin_session_report([])
    client._guard_unresolved_mcp_refs(wire)
    runtime_report = McpSessionReport()
    runtime = SimpleNamespace(
        acp_backend=ACP_BACKEND_CODEX,
        _mcp_gateway_overlay=None,
        _expect_mcp_reports=False,
        _child_env_names=frozenset(),
        _extra_env=own,
    )
    handle = SimpleNamespace(mcp_session_report=lambda: runtime_report)
    AcpRuntime._guard_unresolved_mcp_refs(runtime, handle, spec, "kirocrew", wire)
    for report in (client.mcp_session_report(), runtime_report):
        assert _NAME not in report.problem_summary()


@pytest.mark.parametrize("backend", [ACP_BACKEND_CODEX, ACP_BACKEND_GOOSE])
def test_the_unset_reference_guard_keeps_warning_for_a_broker_stub(backend):
    """A routed server's backend env comes from the shared sidecar, never the session's."""
    from kiro_crew.mcp_gateway import STUB_MODULE
    from kiro_crew.mcp_gateway.hashing import STUB_FLAGS_FLAG, encode_target_args

    spec = {"mcpServers": {"probe": {"command": "/bin/probe", "env": {"X": "${" + _NAME + "}"}}}}
    flags = f"{STUB_FLAGS_FLAG}={encode_target_args(['--server', 'probe'])}"
    stub = {"name": "probe", "command": "python", "args": ["-P", "-m", STUB_MODULE, flags]}
    found, _ = warn_unset_env_placeholders(
        spec,
        [stub],
        backend=backend,
        agent="a",
        child_env=(),
        session_env={_NAME: "http://127.0.0.1:1/mcp"},
    )
    assert found and _NAME in found[0] and "sent as written" not in found[0]
    # The sidecar's env, the gateway's, fills it.
    with patch.dict("os.environ", {_NAME: "demo"}):
        found, _ = warn_unset_env_placeholders(
            spec, [stub], backend=backend, agent="a", child_env=()
        )
    assert found == []


def _judge_as_sent(backend: str, *, gateway: dict, own: dict | None) -> tuple[list, list]:
    """``(probe's env as sent, guard entries)`` for the array *backend* is really sent.

    pi has no mirror: the client hands it the spec's translated servers
    (``_broker_only_spec_mounts``).
    """
    from kiro_crew.acp.session_mcp import session_mcp_projection

    with patch.dict("os.environ", gateway):
        with session_env(own):
            translated = session_mcp_projection("kirocrew")
            mirror = mirror_for(backend)
            wire = (
                mirror.session_projection(
                    "kirocrew", permission_surface_owned=True, session_key="dashboard:t"
                ).params.get("mcpServers")
                if mirror
                else translated.servers
            ) or []
        found, _ = warn_unset_env_placeholders(
            translated.agent_spec,
            wire,
            backend=backend,
            agent="kirocrew",
            child_env=(),
            session_env=own,
        )
    return _by_name(wire)["probe"]["env"], found


@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_SESSION_MCP_ARRAY))
@pytest.mark.parametrize("held_by", ["session", "gateway", "both", "nobody"])
def test_the_guard_judges_the_element_the_harness_is_sent(backend, held_by, agents_dir):
    """goose is sent the reference as written, so no environment fills it.

    goose: always warned, and the entry says the reference is sent as written.
    Every other harness is sent the value the session's or gateway's env fills,
    so only a name nobody holds is warned.
    """
    _write_probe(agents_dir)
    own = {_NAME: "http://127.0.0.1:1/mcp"}
    sent, found = _judge_as_sent(
        backend,
        gateway=own if held_by in ("gateway", "both") else {},
        own=own if held_by in ("session", "both") else None,
    )
    goose = backend == ACP_BACKEND_GOOSE
    as_written = [{"name": "PROBE_URL_KIRO", "value": "${" + _NAME + "}"}]
    assert (sent == as_written) == (goose or held_by == "nobody")
    assert bool(found) == (goose or held_by == "nobody")
    assert all(("sent as written" in entry) == goose for entry in found)


def test_goose_judges_each_value_on_what_it_was_sent():
    """A value Crew filled from the session is not reported beside one sent as written.

    A managed app element keeps Crew's filled-in values on goose; only its miss
    stays a reference.
    """
    spec = {
        "mcpServers": {
            "app": {"command": "/bin/app", "env": {"S": "${" + _NAME + "}", "M": "${PROBE_MISS}"}}
        }
    }
    wire = [
        {
            "name": "app",
            "command": "/bin/app",
            "env": [
                {"name": "S", "value": "http://127.0.0.1:1/mcp"},
                {"name": "M", "value": "${PROBE_MISS}"},
            ],
        }
    ]
    found, _ = warn_unset_env_placeholders(
        spec,
        wire,
        backend=ACP_BACKEND_GOOSE,
        agent="a",
        child_env=(),
        session_env={_NAME: "http://127.0.0.1:1/mcp"},
    )
    assert found == ["app ('PROBE_MISS'; sent as written)"]
    # An element put in place of the spec's (Crew's control plane) is not sent the
    # spec's value at all, so its entry does not say it was sent as written.
    replaced = [{"name": "app", "command": "/bin/crew", "env": []}]
    found, _ = warn_unset_env_placeholders(
        spec, replaced, backend=ACP_BACKEND_GOOSE, agent="a", child_env=(), session_env=None
    )
    assert found and "sent as written" not in found[0]


def test_a_goose_element_only_the_wire_declares_is_not_a_spec_reference():
    """An element with no spec server is judged on the view, never as sent as written."""
    wire = [
        {
            "name": "extra",
            "command": "/bin/extra",
            "env": [
                {"name": "M", "value": "${PROBE_MISS}"},
                {"name": "S", "value": "${" + _NAME + "}"},
            ],
        }
    ]
    with patch.dict("os.environ", {_NAME: "demo"}):
        found, _ = warn_unset_env_placeholders(
            {"mcpServers": {}},
            wire,
            backend=ACP_BACKEND_GOOSE,
            agent="a",
            child_env=(),
        )
    assert found == ["extra ('PROBE_MISS')"]


@pytest.mark.parametrize("backend", [ACP_BACKEND_GOOSE, ACP_BACKEND_CODEX])
def test_a_filled_value_that_holds_a_reference_is_not_reported(backend, agents_dir):
    """A value whose own text holds ``${NAME}`` is the server's, not a miss.

    goose is sent the spec's references, so those are reported; the text inside
    the value the gateway holds is never read.
    """
    _write_spec(
        agents_dir,
        servers={
            "probe": {"command": "/bin/probe", "env": {"P": "${" + _NAME + "}", "T": "${TPL}"}}
        },
        tools=["@probe"],
    )
    _, found = _judge_as_sent(
        backend, gateway={_NAME: "demo", "TPL": "render ${" + _NAME + "}"}, own=None
    )
    if backend == ACP_BACKEND_GOOSE:
        assert found == [f"probe ('{_NAME}', 'TPL'; sent as written)"]
    else:
        assert found == []


class _Stop(Exception):
    """Ends a build once the scope has been observed."""


def test_the_client_builds_its_array_inside_its_own_env(tmp_path, monkeypatch):
    seen: list[frozenset[str]] = []

    def _mirror_for(_backend):
        seen.append(session_env_reference_names())
        raise _Stop

    monkeypatch.setattr(acp_client, "mirror_for", _mirror_for)
    client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CODEX)
    client._extra_env = {_NAME: "http://127.0.0.1:1/mcp", "AWS_SESSION_TOKEN": "x"}
    with pytest.raises(_Stop):
        client._resolve_session_mcp_servers()
    assert seen == [frozenset({_NAME})]
    assert session_env_reference_names() == frozenset()


def test_a_shared_runtime_builds_the_array_inside_its_own_env(tmp_path, agents_dir):
    _write_probe(agents_dir)
    rt = AcpRuntime(
        work_dir=str(tmp_path),
        acp_backend=ACP_BACKEND_CODEX,
        extra_env={_NAME: "http://127.0.0.1:2/mcp"},
    )
    rt._initialized = True
    rt._mcp_gateway_overlay = str(tmp_path)
    with (
        patch.object(acp_runtime, "pooled_session_servers", lambda *a, **k: []),
        patch.object(acp_runtime, "injection_server_names", lambda *a, **k: frozenset()),
    ):
        out = asyncio.run(
            rt._mirrored_session_mcp(
                "kirocrew", work_dir=str(tmp_path), session_key="s-1", channel_id="c-1"
            )
        )
    probe = _by_name(out.servers)["probe"]
    assert {p["name"]: p["value"] for p in probe["env"]} == {
        "PROBE_URL_KIRO": "http://127.0.0.1:2/mcp"
    }


class TestKas:
    """KAS gets the entry by NAME and fills it from the engine's own environment,
    which the session's extra environment is laid over; no value is on the wire."""

    @staticmethod
    def _env(agent_env: dict) -> dict | None:
        out = to_client_custom_agent(
            "a", _spec(mcpServers={"vendor": {"command": "v", "env": agent_env}}), "p"
        )
        return out["mcpServers"]["vendor"].get("env")

    def test_a_name_only_the_session_env_holds_is_relayed(self):
        with session_env({_NAME: "http://127.0.0.1:1/mcp"}):
            env = self._env({"PROBE_URL_KIRO": "${" + _NAME + "}"})
        assert env == {"PROBE_URL_KIRO": "${" + _NAME + "}"}

    def test_without_the_session_env_it_is_withheld_as_today(self):
        assert self._env({"PROBE_URL_KIRO": "${" + _NAME + "}"}) is None

    def test_a_credential_name_is_not_relayed(self):
        with session_env({"AWS_SESSION_TOKEN": "not-a-real-token"}):
            assert self._env({"X": "${AWS_SESSION_TOKEN}"}) is None

    def test_a_credential_name_is_not_relayed_even_when_the_gateway_holds_it(self, monkeypatch):
        """KAS would expand a relayed name from its own env, which is the session's."""
        monkeypatch.setenv("PROBE_API_KEY", "gateway-value")
        with session_env({"PROBE_API_KEY": "session-value"}):
            assert self._env({"K": "${PROBE_API_KEY}"}) is None

    def test_the_runtime_projects_inside_its_own_env(self, tmp_path):
        """Both session/new and session/load project through ``_kas_custom_agents``."""
        rt = AcpRuntime(
            work_dir=str(tmp_path),
            acp_backend=ACP_BACKEND_KAS,
            extra_env={_NAME: "http://127.0.0.1:3/mcp"},
        )
        seen: list[frozenset[str]] = []

        async def _extras(*_a, **_k):
            seen.append(await asyncio.to_thread(session_env_reference_names))
            raise _Stop

        with patch.object(rt._harness, "session_extras", _extras), pytest.raises(_Stop):
            asyncio.run(rt._kas_custom_agents("kirocrew", session_key="s-1"))
        assert seen == [frozenset({_NAME})]

    def test_two_sessions_relay_the_same_name_and_no_value(self):
        envs = []
        for value in ("http://a", "http://b"):
            with session_env({_NAME: value}):
                envs.append(self._env({"PROBE_URL_KIRO": "${" + _NAME + "}"}))
        assert envs == [{"PROBE_URL_KIRO": "${" + _NAME + "}"}] * 2
