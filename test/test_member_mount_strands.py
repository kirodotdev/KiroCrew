"""Strands and Crew Mode's member-facing sets: in none of them, and what it mounts.

A Bot's own chat on Strands mounts the session-control server (``kirocrew-dashboard``)
where the gateway serves an agent socket. Strands is not in
``ACP_BACKENDS_MEMBER_DISPATCH``: ``member_dispatch_backends()`` adds it when it is
asked, and asks for the socket then. The server is a stdio child the Strands CLI starts
inside the session's sandbox, where the enforced credential mask hides the gateway
credential; it authenticates on the agent socket with the one-time pickup its element
carries, as this harness's ``kirocrew-core`` does. The mask is not changed.

With no agent socket (native Windows always; elsewhere when the bind failed, or in a
process that is not the gateway) Strands is outside: nothing is composed and nothing is
recorded, at any moment of a launch, and every answer is the one a harness outside the
set gets.

It gets no crew panel: that set also decides the goal server's mount
(``kirocrew-mate``), which has no credential under the mask. A Bot with a saved agent
and a Bot's worker are still refused before spawn.

The live round trip ``test/fixtures/acp_frames/strands/saved-spec-projection-live.jsonl``
(recorded with no mask) shows a saved spec confirmed and its own server reached through
the ``--mcp-config`` file.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from pathlib import Path

import pytest
import test_member_mount_deepseek as deepseek_mount

import kiro_crew.validation  # noqa: F401 - break the legacy import cycle first
from kiro_crew import acp_tool_gate, mate_worker, platform_compat
from kiro_crew.acp import client_mcp_array
from kiro_crew.acp.harness import strands as strands_mod
from kiro_crew.acp.harness.base import SpawnContext
from kiro_crew.acp.harness.strands import (
    launch_mcp_servers,
    strands_mcp_config,
)
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_STRANDS,
    ACP_BACKENDS_MATE_WORKER_KIT,
    ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT,
    ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS,
    ACP_BACKENDS_MEMBER_CAPABILITIES,
    ACP_BACKENDS_MEMBER_DISPATCH,
    ACP_BACKENDS_MEMBER_PANEL,
    ACP_BACKENDS_MEMBER_TOOL_LIMITS,
)
from kiro_crew.agent_capabilities import member_backend_gap
from kiro_crew.agent_ipc_wire import GATEWAY_PID_ENV, PICKUP_ENV
from kiro_crew.agent_sdk import backend_cards
from kiro_crew.agent_sdk.backends import (
    ACP_BACKENDS_ACP_CLIENT_SPAWNABLE,
    crewmate_inherited_backend,
    member_dispatch_backends,
)
from kiro_crew.config.paths import config_dir
from kiro_crew.dashboard import agent_ipc
from kiro_crew.members import MEMBER_DISPATCH_SERVER, MEMBER_MATE_SERVER, MEMBER_PANEL_SERVER
from kiro_crew.testing.wait import async_wait_until, default_timeout

agents_dir = deepseek_mount.agents_dir
MEMBER_KEY = deepseek_mount.MEMBER_KEY
CONTROL_PLANE_SERVER = deepseek_mount.CONTROL_PLANE_SERVER
FIXTURES = Path(__file__).parent / "fixtures" / "acp_frames" / "strands"
#: A Side Chat's key (``dashboard.handlers.side._side_session_key``) on a Bot's thread.
SIDE_KEY = "side:member-ar-tpm-bot:g1"
#: A user's own agent that declares neither Crew's servers nor ``kirocrew-mate``.
USER_SPEC = {"tools": ["@asana"], "mcpServers": {"asana": {"command": "asana-mcp"}}}

#: Every member-facing set. Strands is in none.
MEMBER_FACING_SETS = {
    "ACP_BACKENDS_MEMBER_CAPABILITIES": ACP_BACKENDS_MEMBER_CAPABILITIES,
    "ACP_BACKENDS_MEMBER_TOOL_LIMITS": ACP_BACKENDS_MEMBER_TOOL_LIMITS,
    "ACP_BACKENDS_MEMBER_DISPATCH": ACP_BACKENDS_MEMBER_DISPATCH,
    "ACP_BACKENDS_MEMBER_PANEL": ACP_BACKENDS_MEMBER_PANEL,
    "ACP_BACKENDS_MATE_WORKER_KIT": ACP_BACKENDS_MATE_WORKER_KIT,
    "ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT": ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT,
    "ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS": ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS,
}


#: The gateway's own answer, kept before any test stands in for it.
_REAL_SOCKET_BOUND = agent_ipc.agent_socket_bound


#: The gateway's pid on a host that names none: above 1, whatever pid pytest runs as.
GATEWAY_PID = 4242


def _host(monkeypatch, platform: str, *, socket: bool, gateway_pid: int = GATEWAY_PID) -> None:
    """Name the host a test runs on: its platform flags, whether its gateway serves
    an agent socket (with a capability store of the test's own), and the pid its
    gateway runs as, which is never pytest's own."""
    for flag in ("windows", "macos", "linux"):
        monkeypatch.setattr(platform_compat, f"IS_{flag.upper()}", flag == platform)
    monkeypatch.setattr(agent_ipc, "STORE", agent_ipc.CapabilityStore())
    monkeypatch.setattr(agent_ipc, "agent_socket_bound", lambda: socket)
    monkeypatch.setattr(os, "getpid", lambda: gateway_pid)


@pytest.fixture(autouse=True)
def _linux_with_an_agent_socket(_floor_monkeypatch):
    """Every test here names its host: Linux with an agent socket unless a class
    says otherwise, whatever host runs it."""
    _host(_floor_monkeypatch, "linux", socket=True)


def _frames(name: str) -> list[dict]:
    lines = (FIXTURES / name).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines[1:] if line.strip()]


def _note(name: str) -> str:
    first = (FIXTURES / name).read_text(encoding="utf-8").splitlines()[0]
    return json.loads(first)["_meta"]["note"]


def _names(out: list[dict]) -> list[str]:
    return [e["name"] for e in out]


def _env(element: dict) -> dict[str, str]:
    return {pair["name"]: pair["value"] for pair in element.get("env") or []}


def _client(tmp_path, key: str):
    client = deepseek_mount._client(tmp_path, key, backend=ACP_BACKEND_STRANDS)
    # The session's root pid, which a pickup is bound to.
    client._pid = os.getpid()
    return client


def _recording_client(tmp_path, key: str):
    """A client that keeps every value its mount record is given, in order."""
    plain = _client(tmp_path, key)
    values: list[object] = []

    class _Recording(type(plain)):
        @property
        def _member_dispatch_mounted(self):
            try:
                return self.__dict__["_mount_record"]
            except KeyError:
                raise AttributeError("_member_dispatch_mounted") from None

        @_member_dispatch_mounted.setter
        def _member_dispatch_mounted(self, value):
            values.append(value)
            self.__dict__["_mount_record"] = value

    plain.__class__ = _Recording
    return plain, values


class _PastTheCut(Exception):
    """Raised where the launch builds its file, right after the Windows cut."""


def _stand_in_for_the_cli(tmp_path, monkeypatch) -> dict:
    """Stand-ins for everything a Strands launch asks before the array (the CLI, its
    Python, the model, the keys). The composition and the Windows cut stay real; the
    launch stops where it builds its file, and *seen* holds what it kept."""
    project = tmp_path / "strands"
    project.mkdir(exist_ok=True)
    seen: dict = {}
    real_config = strands_mod.strands_mcp_config

    async def preflight(*_args):
        return ()

    async def cli(_backend):
        return "/opt/strands", ["/opt/strands", "--acp-server"], "strands", "strands"

    def past_the_cut(kept):
        seen["kept"] = _names(kept)
        seen["launch_file"] = real_config(kept)
        raise _PastTheCut

    monkeypatch.setattr(strands_mod.launch_mod, "_run_preflight_bounded", preflight)
    monkeypatch.setattr(strands_mod.launch_mod, "resolve_self_served_launch", cli)
    monkeypatch.setattr(strands_mod, "_strands_version_issue", lambda _bin: "")
    monkeypatch.setattr(strands_mod, "strands_project_dir", lambda: str(project))
    monkeypatch.setattr(strands_mod, "_seal_strands_gate", lambda: str(project / "agent.py"))
    monkeypatch.setattr(strands_mod, "strands_python_env_issue", lambda _dir: "")
    monkeypatch.setattr(strands_mod, "_strands_user_project", lambda: ("", ""))
    monkeypatch.setattr(strands_mod, "strands_launch_model_args", lambda *_args: [])
    monkeypatch.setattr(strands_mod, "_strands_provider_entry_for", lambda _model: None)
    monkeypatch.setattr(strands_mod, "_strands_vault_env_names", lambda: ())
    monkeypatch.setattr(strands_mod, "_strands_provider_sdk_issue", lambda *_args: "")
    monkeypatch.setattr(strands_mod, "strands_effort_args", lambda *_args, **_kw: [])
    # Whether a command exists on this host is not the question here.
    monkeypatch.setattr(strands_mod, "prune_unstartable", lambda elements: (list(elements), ()))
    monkeypatch.setattr(strands_mod, "strands_mcp_config", past_the_cut)
    return seen


def _launch(client, tmp_path):
    """The real ``StrandsLaunch.resolve_spawn`` for *client*, as a coroutine."""
    client._model = ""
    client._mcp_launch_left_out = ()
    ctx = SpawnContext(
        agent=client._agent,
        work_dir=tmp_path,
        model="",
        environ={},
        home=tmp_path,
        sandbox_mode="off",
        session=client,
    )
    return strands_mod.StrandsLaunch().resolve_spawn(ctx)


def _launch_to_the_cut(client, tmp_path) -> None:
    with pytest.raises(_PastTheCut):
        asyncio.run(_launch(client, tmp_path))


#: The hosts whose gateway serves no agent socket a Strands launch could use: their
#: platform, whether a socket is bound, and the gateway's pid.
#: "windows-with-a-socket" cannot exist (Windows binds none); it holds the Windows
#: launch file's own reason. A gateway that is pid 1 binds a socket, and the server's
#: pickup client drops every pickup that names it.
NO_SOCKET_HOSTS = {
    "windows": ("windows", False, GATEWAY_PID),
    "linux-bind-failed": ("linux", False, GATEWAY_PID),
    "macos-bind-failed": ("macos", False, GATEWAY_PID),
    "windows-with-a-socket": ("windows", True, GATEWAY_PID),
    "linux-gateway-is-pid-1": ("linux", True, 1),
    "macos-gateway-is-pid-1": ("macos", True, 1),
}


class TestTheSets:
    @pytest.mark.parametrize("name", sorted(MEMBER_FACING_SETS))
    def test_strands_is_in_no_member_facing_set(self, name):
        assert ACP_BACKEND_STRANDS not in MEMBER_FACING_SETS[name]

    @pytest.mark.parametrize("platform", ["linux", "macos"])
    def test_it_mounts_session_control_where_an_agent_socket_is_served(self, monkeypatch, platform):
        """Asked when it is needed: the socket is asked for on every call."""
        _host(monkeypatch, platform, socket=True)
        assert ACP_BACKEND_STRANDS in member_dispatch_backends()
        monkeypatch.setattr(agent_ipc, "agent_socket_bound", lambda: False)
        assert member_dispatch_backends() is ACP_BACKENDS_MEMBER_DISPATCH
        monkeypatch.setattr(agent_ipc, "agent_socket_bound", lambda: True)
        assert ACP_BACKEND_STRANDS in member_dispatch_backends()

    @pytest.mark.parametrize("host", sorted(NO_SOCKET_HOSTS))
    def test_with_no_usable_socket_it_is_the_set_itself(self, monkeypatch, host):
        platform, socket, gateway_pid = NO_SOCKET_HOSTS[host]
        _host(monkeypatch, platform, socket=socket, gateway_pid=gateway_pid)
        assert member_dispatch_backends() is ACP_BACKENDS_MEMBER_DISPATCH

    @pytest.mark.parametrize("gateway_pid", [0, 1, 2, 4242])
    def test_the_gateway_pid_it_accepts_is_the_one_the_pickup_client_keeps(
        self, monkeypatch, gateway_pid
    ):
        """The server's own rule, asked beside the helper: a pickup is kept only when
        the gateway pid written beside it is above 1 (``agent_ipc_client.take_pickup``)."""
        from kiro_crew import agent_ipc_client

        monkeypatch.setattr(agent_ipc_client, "_set_non_dumpable", lambda: None)
        monkeypatch.setattr(agent_ipc_client, "_pickup", "")
        monkeypatch.setattr(agent_ipc_client, "_gateway_pid", 0)
        kept = agent_ipc_client.take_pickup(
            {PICKUP_ENV: "p" * 64, GATEWAY_PID_ENV: str(gateway_pid)}
        )
        _host(monkeypatch, "linux", socket=True, gateway_pid=gateway_pid)
        assert (ACP_BACKEND_STRANDS in member_dispatch_backends()) is kept
        assert kept is (gateway_pid > 1)

    def test_it_follows_the_paths_the_gateway_really_bound(self, monkeypatch):
        """The fact itself, not a stand-in: what ``start_agent_site`` adds on a bind
        and its cleanup takes away. Before the bind and after a failed one it is empty."""
        monkeypatch.setattr(agent_ipc, "agent_socket_bound", _REAL_SOCKET_BOUND)
        monkeypatch.setattr(agent_ipc, "_BOUND_PATHS", set())
        assert member_dispatch_backends() is ACP_BACKENDS_MEMBER_DISPATCH
        agent_ipc._BOUND_PATHS.add("/run/agent.sock")
        assert ACP_BACKEND_STRANDS in member_dispatch_backends()
        agent_ipc._BOUND_PATHS.discard("/run/agent.sock")
        assert member_dispatch_backends() is ACP_BACKENDS_MEMBER_DISPATCH

    def test_a_process_that_never_loaded_the_socket_module_gets_the_set(self, monkeypatch):
        """A CLI or an MCP server child: it bound no socket, and the answer costs it
        no import of the module that binds one."""
        monkeypatch.delitem(sys.modules, "kiro_crew.dashboard.agent_ipc")
        assert member_dispatch_backends() is ACP_BACKENDS_MEMBER_DISPATCH
        assert "kiro_crew.dashboard.agent_ipc" not in sys.modules

    @pytest.mark.parametrize("platform", ["linux", "macos", "windows"])
    @pytest.mark.parametrize("socket", [True, False], ids=["socket", "no-socket"])
    def test_every_other_harness_answers_as_its_set_says(self, monkeypatch, platform, socket):
        _host(monkeypatch, platform, socket=socket)
        assert member_dispatch_backends() - {ACP_BACKEND_STRANDS} == ACP_BACKENDS_MEMBER_DISPATCH
        assert ACP_BACKENDS_MEMBER_DISPATCH <= member_dispatch_backends()

    def test_it_holds_both_things_membership_needs(self):
        """The mount it rides, and the gate that makes the mount safe, for THIS harness."""
        assert ACP_BACKEND_STRANDS in ACP_BACKENDS_ACP_CLIENT_SPAWNABLE
        assert acp_tool_gate.is_enforced(ACP_BACKEND_STRANDS) is True
        body = (FIXTURES / "mcp-stdio-mount-live.jsonl").read_text(encoding="utf-8")
        assert "--mcp-config" in body and "mcp__probe__codeword" in body
        assert "tangerine-42" in body

    def test_the_mask_still_hides_the_gateway_credential_from_its_children(self):
        """The mount does not read it: the mask is what it was."""
        assert acp_tool_gate.is_enforced(ACP_BACKEND_STRANDS) is True
        hidden = {
            os.path.normcase(p)
            for p in acp_tool_gate.adapter_hidden_credential_dirs(ACP_BACKEND_STRANDS)
        }
        home = config_dir()
        assert os.path.normcase(str(home / ".local_secret")) in hidden
        assert os.path.normcase(str(home / "run")) in hidden

    def test_a_saved_agent_member_session_is_refused_before_spawn(self):
        assert member_backend_gap(ACP_BACKEND_STRANDS, ()) == "harness_unsupported"

    def test_a_crewmate_worker_is_refused_with_its_remedy(self):
        refusal = mate_worker.worker_kit_backend_refusal(ACP_BACKEND_STRANDS)
        assert refusal is not None and "(strands)" in refusal

    def test_a_bot_that_inherits_strands_still_runs_on_kas(self):
        """The set does not put a Bot on Strands: that needs the saved-spec and
        worker-kit sets too. Only a stored ``agent.member_acp_backend`` routes here."""
        assert crewmate_inherited_backend(ACP_BACKEND_STRANDS) == (ACP_BACKEND_KAS, True)


class TestTheBotChatMount:
    def test_a_bot_chat_carries_session_control_and_no_panel(self, agents_dir, tmp_path):
        client = _client(tmp_path, MEMBER_KEY)
        out = client._resolve_session_mcp_servers()
        assert _names(out) == [CONTROL_PLANE_SERVER, MEMBER_DISPATCH_SERVER]
        assert client.member_dispatch_mounted is True
        mount = _env(out[-1])
        assert mount["KIROCREW_SESSION_KEY"] == MEMBER_KEY

    def test_a_bot_chat_on_a_users_agent_gets_no_goal_server(self, agents_dir, tmp_path):
        """``kirocrew-mate`` has no credential under the mask, and the panel set
        decides its mount, so it is never listed here."""
        (agents_dir / "ar-tpm.json").write_text(json.dumps(USER_SPEC), encoding="utf-8")
        client = _client(tmp_path, MEMBER_KEY)
        client._agent = "ar-tpm"
        names = _names(client._resolve_session_mcp_servers())
        assert MEMBER_DISPATCH_SERVER in names
        assert MEMBER_MATE_SERVER not in names and MEMBER_PANEL_SERVER not in names

    @pytest.mark.parametrize("key", ["dashboard_abc123", SIDE_KEY])
    def test_any_other_session_carries_spec_servers_only(self, agents_dir, tmp_path, key):
        client = _client(tmp_path, key)
        assert _names(client._resolve_session_mcp_servers()) == [CONTROL_PLANE_SERVER]
        assert client.member_dispatch_mounted is False

    def test_a_side_chat_mounts_nothing(self, agents_dir, tmp_path):
        client = _client(tmp_path, SIDE_KEY)
        client._side_read_only = True
        assert asyncio.run(launch_mcp_servers(client)) == []

    def test_a_zero_tool_spec_takes_no_mount(self, agents_dir, tmp_path):
        (agents_dir / "chat-only.json").write_text(
            json.dumps({"name": "chat-only", "tools": [], "mcpServers": {}}), encoding="utf-8"
        )
        client = _client(tmp_path, MEMBER_KEY)
        client._agent = "chat-only"
        assert client._resolve_session_mcp_servers() == []
        assert client.member_dispatch_mounted is False

    def test_a_disabled_dashboard_server_withholds_the_mount(self, agents_dir, tmp_path):
        (tmp_path / "settings-mcp.json").write_text(
            json.dumps({"mcpServers": {MEMBER_DISPATCH_SERVER: {"disabled": True}}}),
            encoding="utf-8",
        )
        client = _client(tmp_path, MEMBER_KEY)
        assert _names(client._resolve_session_mcp_servers()) == [CONTROL_PLANE_SERVER]
        assert client.member_dispatch_mounted is False


class TestTheCredential:
    def test_each_crew_server_of_a_bot_chat_gets_its_own_pickup(self, agents_dir, tmp_path):
        client = _client(tmp_path, MEMBER_KEY)
        out = client._resolve_session_mcp_servers()
        assert _names(out) == [CONTROL_PLANE_SERVER, MEMBER_DISPATCH_SERVER]
        pickups = [_env(element)[PICKUP_ENV] for element in out]
        assert len(set(pickups)) == 2 and all(pickups)
        assert {_env(element)[GATEWAY_PID_ENV] for element in out} == {str(os.getpid())}

    def test_the_launch_file_keeps_the_pickup(self, agents_dir, tmp_path):
        out = _client(tmp_path, MEMBER_KEY)._resolve_session_mcp_servers()
        document = strands_mcp_config(out)
        launched = document["mcpServers"][MEMBER_DISPATCH_SERVER]
        assert launched["env"][PICKUP_ENV] == _env(out[-1])[PICKUP_ENV]
        assert launched["env"][GATEWAY_PID_ENV] == str(os.getpid())

    def test_the_gateway_redeems_it_for_a_process_of_the_session(
        self, agents_dir, tmp_path, monkeypatch
    ):
        """Bound to this session's token and root pid; a process outside is refused."""
        # A parent table of the test's own, so the answer does not rest on which
        # process started pytest: every process is a child of init, outside the session.
        outsider = GATEWAY_PID + 1
        monkeypatch.setattr(agent_ipc, "STORE", agent_ipc.CapabilityStore(ppid_fn=lambda pid: 1))
        client = _client(tmp_path, MEMBER_KEY)
        pickup = _env(client._resolve_session_mcp_servers()[-1])[PICKUP_ENV]
        assert agent_ipc.STORE.redeem(pickup, 1)[1] == agent_ipc.REFUSE_PICKUP_UNKNOWN
        assert agent_ipc.STORE.redeem(pickup, outsider)[1] == agent_ipc.REFUSE_NOT_IN_SESSION

    def test_a_relaunch_composes_fresh_pickups(self, agents_dir, tmp_path):
        """Every Strands launch composes the array again (``_prepare_session_mcp``)."""
        client = _client(tmp_path, MEMBER_KEY)
        asyncio.run(client._prepare_session_mcp())
        first = [_env(element)[PICKUP_ENV] for element in client._session_mcp_servers()]
        asyncio.run(client._prepare_session_mcp())
        second = [_env(element)[PICKUP_ENV] for element in client._session_mcp_servers()]
        assert _names(client._session_mcp_servers())[-1] == MEMBER_DISPATCH_SERVER
        assert client.member_dispatch_mounted is True
        assert len(first) == len(second) == 2 and not set(first) & set(second)

    def test_a_launch_before_the_bind_is_plain_and_the_next_one_mounts(
        self, agents_dir, tmp_path, monkeypatch
    ):
        """No answer is kept: a launch that composes before the gateway bound its
        socket records no mount, and the one after the bind records it."""
        monkeypatch.setattr(agent_ipc, "agent_socket_bound", lambda: False)
        client = _client(tmp_path, MEMBER_KEY)
        asyncio.run(client._prepare_session_mcp())
        assert _names(client._session_mcp_servers()) == [CONTROL_PLANE_SERVER]
        assert client.member_dispatch_mounted is False
        monkeypatch.setattr(agent_ipc, "agent_socket_bound", lambda: True)
        asyncio.run(client._prepare_session_mcp())
        assert _names(client._session_mcp_servers())[-1] == MEMBER_DISPATCH_SERVER
        assert client.member_dispatch_mounted is True


class TestNoAgentSocket:
    """Where the gateway serves no agent socket (native Windows always; Linux and
    macOS when the bind failed) Strands is outside: every answer is the one a harness
    outside the set gets, and nothing ever says "mounted"."""

    @pytest.fixture(autouse=True, params=sorted(NO_SOCKET_HOSTS))
    def host(self, request, _floor_monkeypatch, _linux_with_an_agent_socket):
        platform, socket, gateway_pid = NO_SOCKET_HOSTS[request.param]
        _host(_floor_monkeypatch, platform, socket=socket, gateway_pid=gateway_pid)
        return platform

    @pytest.mark.parametrize("agent", ["kirocrew", "ar-tpm"])
    def test_a_bot_chat_composes_no_session_control(self, agents_dir, tmp_path, agent):
        (agents_dir / "ar-tpm.json").write_text(json.dumps(USER_SPEC), encoding="utf-8")
        client = _client(tmp_path, MEMBER_KEY)
        client._agent = agent
        names = _names(client._resolve_session_mcp_servers())
        assert MEMBER_DISPATCH_SERVER not in names
        assert MEMBER_PANEL_SERVER not in names and MEMBER_MATE_SERVER not in names
        assert client.member_dispatch_mounted is False

    def test_a_launch_never_records_a_mount(self, agents_dir, tmp_path, monkeypatch, host):
        """Every value the record takes during a whole launch, and what the launch
        file and the left-out list name: no session-control server anywhere."""
        client, values = _recording_client(tmp_path, MEMBER_KEY)
        seen = _stand_in_for_the_cli(tmp_path, monkeypatch)
        _launch_to_the_cut(client, tmp_path)
        assert values and set(values) == {False}
        left_out = [pruned.name for pruned in client._mcp_launch_left_out]
        if host == "windows":
            # The Windows launch file leaves out every element whose env has a value.
            assert seen["kept"] == [] and seen["launch_file"] is None
            assert left_out == [CONTROL_PLANE_SERVER]
        else:
            assert seen["kept"] == [CONTROL_PLANE_SERVER] and left_out == []
            assert list(seen["launch_file"]["mcpServers"]) == [CONTROL_PLANE_SERVER]
        assert client.member_dispatch_mounted is False

    def test_a_reader_during_a_launch_never_sees_a_mount(self, agents_dir, tmp_path, monkeypatch):
        """A second task on the loop reads the record while the launch waits on its
        worker threads, as the heartbeat and the worker-report wake can."""
        client = _client(tmp_path, MEMBER_KEY)
        _stand_in_for_the_cli(tmp_path, monkeypatch)
        in_filter, release = threading.Event(), threading.Event()

        def held_filter(elements):
            # The composition has ended and written its record; the launch now waits
            # on this second worker thread.
            in_filter.set()
            release.wait(default_timeout())
            return list(elements), ()

        monkeypatch.setattr(strands_mod, "prune_unstartable", held_filter)
        read: list[object] = []

        async def run() -> None:
            read.append(client.member_dispatch_mounted)
            launch = asyncio.ensure_future(_launch(client, tmp_path))
            await async_wait_until(in_filter.is_set)
            read.append(client.member_dispatch_mounted)
            release.set()
            with pytest.raises(_PastTheCut):
                await launch
            read.append(client.member_dispatch_mounted)

        asyncio.run(run())
        assert read == [None, False, False]

    @pytest.mark.parametrize("prior", ["fresh", "after-a-good-launch"])
    def test_a_relaunch_cancelled_during_the_composition_records_no_mount(
        self, agents_dir, tmp_path, monkeypatch, prior
    ):
        """The composition runs in a worker thread that ends after the cancelled task
        is gone, so whatever it writes stays: it must not be a mount."""
        client = _client(tmp_path, MEMBER_KEY)
        _stand_in_for_the_cli(tmp_path, monkeypatch)
        if prior == "after-a-good-launch":
            _launch_to_the_cut(client, tmp_path)
            assert client.member_dispatch_mounted is False
        in_thread, release = threading.Event(), threading.Event()
        done = threading.Event()
        real_relay = client_mcp_array.relay_elements

        def held_relay(*args, **kwargs):
            # The last step of the composition, after its record is written.
            in_thread.set()
            release.wait(default_timeout())
            try:
                return real_relay(*args, **kwargs)
            finally:
                done.set()

        monkeypatch.setattr(client_mcp_array, "relay_elements", held_relay)

        async def run() -> None:
            launch = asyncio.ensure_future(_launch(client, tmp_path))
            await async_wait_until(in_thread.is_set)
            launch.cancel()
            with pytest.raises(asyncio.CancelledError):
                await launch
            release.set()
            await async_wait_until(done.is_set)

        asyncio.run(run())
        assert client.member_dispatch_mounted is False

    def test_the_array_read_again_on_a_cold_cache_records_no_mount(
        self, agents_dir, tmp_path, monkeypatch
    ):
        client = _client(tmp_path, MEMBER_KEY)
        _stand_in_for_the_cli(tmp_path, monkeypatch)
        _launch_to_the_cut(client, tmp_path)
        client._session_mcp_cache = None
        assert MEMBER_DISPATCH_SERVER not in _names(client._session_mcp_servers())
        assert client.member_dispatch_mounted is False

    def test_the_card_says_no_session_tools(self):
        card = backend_cards.card_for(ACP_BACKEND_STRANDS)
        line = next(
            item for item in card.capabilities if item.id == backend_cards.LINE_MEMBER_THREAD_TOOLS
        )
        assert line.available is False

    def test_a_bot_with_no_live_session_is_not_taught_session_tools(self):
        """The context builder's answer when no session has reported: the configured
        backend. The goal heartbeat and the worker-report wake fall back to it too."""
        from kiro_crew import context as ctx
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = KiroCrewConfig()
        cfg.agent.member_acp_backend = ACP_BACKEND_STRANDS
        assert ctx._member_backend_can_dispatch(cfg, "") is False


class TestWhereAnAgentSocketIsServed:
    @pytest.fixture(autouse=True, params=["linux", "macos"])
    def _platform(self, request, _floor_monkeypatch, _linux_with_an_agent_socket):
        _host(_floor_monkeypatch, request.param, socket=True)

    def test_a_launch_records_the_mount_and_its_file_carries_it(
        self, agents_dir, tmp_path, monkeypatch
    ):
        client, values = _recording_client(tmp_path, MEMBER_KEY)
        seen = _stand_in_for_the_cli(tmp_path, monkeypatch)
        _launch_to_the_cut(client, tmp_path)
        assert values[-1] is True
        assert seen["kept"] == [CONTROL_PLANE_SERVER, MEMBER_DISPATCH_SERVER]
        assert MEMBER_DISPATCH_SERVER in seen["launch_file"]["mcpServers"]
        assert client._mcp_launch_left_out == ()
        assert client.member_dispatch_mounted is True

    def test_the_card_says_session_tools(self):
        card = backend_cards.card_for(ACP_BACKEND_STRANDS)
        line = next(
            item for item in card.capabilities if item.id == backend_cards.LINE_MEMBER_THREAD_TOOLS
        )
        assert line.available is True

    def test_a_bot_with_no_live_session_is_taught_session_tools(self):
        from kiro_crew import context as ctx
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = KiroCrewConfig()
        cfg.agent.member_acp_backend = ACP_BACKEND_STRANDS
        assert ctx._member_backend_can_dispatch(cfg, "") is True


class TestTheCapture:
    def _calls(self, frames: list[dict]) -> dict[str, str]:
        """Each requested tool's title -> the text its completed update carried."""
        asked = {
            f["params"]["toolCall"]["toolCallId"].split(":")[2]: f["params"]["toolCall"]["title"]
            for f in frames
            if f.get("method") == "session/request_permission"
        }
        done = {}
        for f in frames:
            update = f.get("params", {}).get("update", {})
            if update.get("sessionUpdate") == "tool_call_update" and update.get("status") == (
                "completed"
            ):
                done[update["toolCallId"]] = update["content"][0]["content"]["text"]
        return {title: done[use_id] for use_id, title in asked.items()}

    def test_the_member_session_reached_its_saved_specs_own_server(self):
        calls = self._calls(_frames("saved-spec-projection-live.jsonl"))
        assert calls == {"mcp__probe__echo": "kumquat-7"}

    def test_it_did_not_run_under_the_mask(self):
        """Stated in the header so a reader does not take it for a masked run."""
        note = _note("saved-spec-projection-live.jsonl")
        assert "--mcp-config" in note and "empty array" in note
        assert "NOT under the enforced credential mask" in note
