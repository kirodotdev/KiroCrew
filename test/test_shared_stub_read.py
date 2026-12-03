"""Which elements of a session's ``mcpServers`` array are shared broker stubs.

A caller that composes an array of its own has to tell the elements that attach
the session to a shared backend from the ones that run per chat, privately or
not at all. ``session_shared_stubs`` answers from what the client placed when it
built the array, and takes a stub's flags from the stub's own parser, so it
cannot disagree with what a started stub does. Every stub here is built by the
writers the product uses.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterator

import codex_session_mcp_helpers
import pytest

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.session_shared_stubs import record_placed_stubs, session_shared_stubs
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE
from kiro_crew.mcp_gateway import STUB_MODULE, rewriter_spec
from kiro_crew.mcp_gateway import stub as stub_mod
from kiro_crew.mcp_gateway.hashing import encode_target_args, expand_stub_flags
from kiro_crew.mcp_gateway.session_confinement import PER_CHAT_ENV
from kiro_crew.mcp_gateway.session_servers import _acp_server_entry, attach_stub_session_token

agents_dir = codex_session_mcp_helpers.agents_dir
AGENT = "kirocrew"
TARGET = {"command": sys.executable, "args": ["-c", "pass"]}


def _overlay_entry(
    tmp_path: Path, *, server: str = "jira", agent: str = AGENT, poolable: bool
) -> dict[str, Any]:
    return rewriter_spec._build_stub_entry(
        stubs_dir=tmp_path,
        server_name=server,
        agent_name=agent,
        original=dict(TARGET),
        env_pairs={},
        target_command=sys.executable,
        socket_path=tmp_path / "gateway.sock",
        work_dir=tmp_path,
        sandbox_mode="standard",
        approval_mode="interactive",
        poolable=poolable,
    )


def _refusing_entry(tmp_path: Path, server: str = "jira") -> dict[str, Any]:
    return rewriter_spec._refusing_stub_entry(
        server_name=server, agent_name=AGENT, work_dir=tmp_path
    )


def _session_element(entry: dict[str, Any], name: str = "jira") -> dict[str, Any]:
    """*entry* as a session's array carries it: shaped, then bound to a session."""
    shaped = _acp_server_entry(name, entry, "channel-1")
    assert shaped is not None
    [element] = attach_stub_session_token([shaped], "a-session-token")
    return element


def _stub_tokens(element: dict[str, Any]) -> list[str]:
    """The tokens the launched stub reads as its own argv."""
    args = element["args"]
    return list(args[args.index(STUB_MODULE) + 1 :])


# --- the stub's flags, read without starting it ------------------------------------


@pytest.mark.parametrize(
    ("build", "poolable", "refuse"),
    [
        pytest.param(lambda tmp: _overlay_entry(tmp, poolable=True), True, False, id="shared"),
        pytest.param(lambda tmp: _overlay_entry(tmp, poolable=False), False, False, id="private"),
        pytest.param(_refusing_entry, False, True, id="refusing"),
    ],
)
def test_the_read_and_the_started_stub_parse_the_same_flags(
    tmp_path: Path, build: Any, poolable: bool, refuse: bool
) -> None:
    element = _session_element(build(tmp_path))

    read = stub_mod.read_stub_flags(element["args"])
    started = stub_mod._parse_args(_stub_tokens(element))

    assert read is not None
    assert (read.poolable, read.refuse) == (poolable, refuse)
    assert read.socket is None or read.socket == started.socket
    assert {**vars(read), "socket": started.socket} == vars(started)


@pytest.mark.parametrize("flag", ["--poolable", "--refuse"])
@pytest.mark.parametrize("field", ["server", "agent"])
def test_a_flag_spelled_as_a_value_is_never_read_as_the_flag(
    tmp_path: Path, field: str, flag: str
) -> None:
    """A name that spells a flag leaves a stub that cannot start, shared or not."""
    for poolable in (False, True):
        entry = _overlay_entry(tmp_path, poolable=poolable, **{field: flag})
        element = _session_element(entry, name=flag if field == "server" else "jira")

        with pytest.raises(SystemExit):
            stub_mod._parse_args(_stub_tokens(element))
        assert stub_mod.read_stub_flags(element["args"]) is None


def test_a_flag_inside_an_equals_value_is_not_the_flag(tmp_path: Path) -> None:
    private = _session_element(_overlay_entry(tmp_path, poolable=False))
    flags = expand_stub_flags(_stub_tokens(private))
    assert flags[0] == "--server"
    renamed = ["--server=--poolable", *flags[2:]]
    args = ["-m", STUB_MODULE, f"--stub-flags-b64={encode_target_args(renamed)}"]

    read = stub_mod.read_stub_flags(args)

    assert read is not None and read.server == "--poolable"
    assert read.poolable is False


@pytest.mark.parametrize(
    "ahead",
    [
        pytest.param(["-c", "pass"], id="code-run-instead"),
        pytest.param(["script.py"], id="a-script-run-instead"),
        pytest.param(["-X", "dev"], id="a-switch-with-a-value"),
        pytest.param(["-m", "another.module"], id="another-module"),
    ],
)
def test_anything_but_bare_interpreter_switches_ahead_of_the_module_is_not_a_stub_launch(
    tmp_path: Path, ahead: list[str]
) -> None:
    shared = _session_element(_overlay_entry(tmp_path, poolable=True))
    assert stub_mod.read_stub_flags(shared["args"]) is not None

    assert stub_mod.read_stub_flags([*ahead, "-m", STUB_MODULE, *_stub_tokens(shared)]) is None


def test_a_stub_named_only_inside_an_envelope_is_not_launched(tmp_path: Path) -> None:
    shared = _session_element(_overlay_entry(tmp_path, poolable=True))
    inside = ["-m", STUB_MODULE, *expand_stub_flags(_stub_tokens(shared))]

    assert stub_mod.read_stub_flags([f"--stub-flags-b64={encode_target_args(inside)}"]) is None


@pytest.mark.parametrize("args", [None, "-m", [1, 2], ["-m"], []])
def test_an_argv_that_is_not_a_list_of_strings_naming_the_stub_reads_as_none(args: Any) -> None:
    assert stub_mod.read_stub_flags(args) is None


def test_reading_flags_resolves_no_socket_and_the_stub_still_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flags = ["--server", "jira", "--agent", AGENT, "--target-command", "true"]
    flags += ["--work-dir", str(tmp_path)]
    monkeypatch.setenv("KIROCREW_MCP_SOCKET", str(tmp_path / "from-env.sock"))

    read = stub_mod.read_stub_flags(["-P", "-m", STUB_MODULE, *flags])

    assert read is not None and read.socket is None
    assert stub_mod._parse_args(flags).socket == str(tmp_path / "from-env.sock")
    named = stub_mod._parse_args([*flags, "--socket", str(tmp_path / "named.sock")])
    assert named.socket == str(tmp_path / "named.sock")


# --- the client's answer for the array it built ------------------------------------


def _shared_and_refusing(tmp_path: Path, server: str) -> dict[str, Any]:
    """A shared stub's launch that is also told to refuse; the stub refuses first."""
    entry = _overlay_entry(tmp_path, server=server, poolable=True)
    return {**entry, "args": [*entry["args"], "--refuse"]}


#: What the session's overlay holds: one stub of each kind the agent's ``tools``
#: names, and a shared one it does not name.
STUBS: dict[str, Callable[[Path], dict[str, Any]]] = {
    "jira": lambda tmp: _overlay_entry(tmp, server="jira", poolable=True),
    "wiki": lambda tmp: _overlay_entry(tmp, server="wiki", poolable=False),
    "hold": lambda tmp: _refusing_entry(tmp, "hold"),
    "both": lambda tmp: _shared_and_refusing(tmp, "both"),
    "notes": lambda tmp: _overlay_entry(tmp, server="notes", poolable=True),
}
NAMED_IN_TOOLS = ("jira", "wiki", "hold", "both")


@pytest.fixture
def claude_client(agents_dir: Path, tmp_path: Path) -> Iterator[Callable[..., AcpClient]]:
    """Build a Claude client whose agent's overlay holds :data:`STUBS`."""
    spec = {
        "name": AGENT,
        "mcpServers": {name: dict(TARGET) for name in STUBS},
        "tools": [f"@{name}" for name in NAMED_IN_TOOLS],
    }
    (agents_dir / f"{AGENT}.json").write_text(json.dumps(spec), encoding="utf-8")
    overlay = tmp_path / "overlay"
    overlay.mkdir()
    stubs = {name: build(tmp_path) for name, build in STUBS.items()}
    (overlay / f"{AGENT}.json").write_text(
        json.dumps({"name": AGENT, "mcpServers": stubs}), encoding="utf-8"
    )
    built: list[AcpClient] = []

    def build(*, per_chat: bool = False) -> AcpClient:
        client = AcpClient(work_dir=tmp_path, agent=AGENT, acp_backend=ACP_BACKEND_CLAUDE)
        built.append(client)
        client._mcp_gateway_overlay = str(overlay)
        if per_chat:
            client._extra_env = {**(client._extra_env or {}), PER_CHAT_ENV: "1"}
        client._write_claude_local_settings()
        assert client._permission_surface_governed
        return client

    yield build
    for client in built:
        try:
            asyncio.run(client._discard_claude_settings_seed())
        finally:
            client._reset_state()


def _by_name(servers: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {element["name"]: element for element in servers}


def test_the_shared_stub_of_the_array_is_the_one_listed(
    claude_client: Callable[..., AcpClient],
) -> None:
    client = claude_client()

    array = client._session_mcp_servers()
    shared = session_shared_stubs(client)

    mounted = _by_name(array)
    assert set(NAMED_IN_TOOLS) <= set(mounted) and "notes" not in mounted
    assert [element["name"] for element in shared] == ["jira"]
    assert shared[0] is mounted["jira"]
    for name in NAMED_IN_TOOLS:
        assert stub_mod.read_stub_flags(mounted[name]["args"]) is not None


def test_a_stub_whose_flags_its_parser_refuses_is_not_listed(tmp_path: Path) -> None:
    """A private stub whose agent is named like the flag: the name is a value, not the flag."""
    named_like_the_flag = _session_element(
        _overlay_entry(tmp_path, agent="--poolable", poolable=False)
    )
    shared = _session_element(_overlay_entry(tmp_path, server="wiki", poolable=True), "wiki")
    assert "--poolable" in expand_stub_flags(_stub_tokens(named_like_the_flag))
    client = SimpleNamespace(_extra_env={}, _session_mcp_cache=[named_like_the_flag, shared])

    record_placed_stubs(client, [named_like_the_flag, shared])  # type: ignore[arg-type]

    assert session_shared_stubs(client) == [shared]  # type: ignore[arg-type]


def test_building_the_array_sorts_no_stub_and_loads_no_parser(
    claude_client: Callable[..., AcpClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    read: list[Any] = []
    monkeypatch.setattr(stub_mod, "read_stub_flags", lambda args: read.append(args))
    client = claude_client()

    array = client._session_mcp_servers()

    assert "jira" in _by_name(array)
    assert read == []


def test_no_stub_is_shared_in_a_session_marked_per_chat(
    claude_client: Callable[..., AcpClient],
) -> None:
    client = claude_client(per_chat=True)

    array = client._session_mcp_servers()

    assert "jira" in _by_name(array)
    assert session_shared_stubs(client) == []


def test_nothing_is_listed_before_the_array_is_built_and_the_read_builds_none(
    claude_client: Callable[..., AcpClient],
) -> None:
    client = claude_client()

    assert session_shared_stubs(client) == []
    assert client._session_mcp_cache is None


def test_an_element_the_client_did_not_place_is_not_listed_however_it_looks(
    claude_client: Callable[..., AcpClient], tmp_path: Path
) -> None:
    client = claude_client()
    client._session_mcp_servers()
    assert client._session_mcp_cache is not None
    [placed] = session_shared_stubs(client)
    other_name = {**placed, "name": "tickets"}
    other_launch = {**placed, "args": [*placed["args"], "--trust-all"]}
    other_command = {**placed, "command": "node"}
    foreign = attach_stub_session_token(
        [_acp_server_entry("tickets", _overlay_entry(tmp_path, server="tickets", poolable=True))],
        client._stub_session_token,
    )
    for element in (other_name, other_launch, other_command, *foreign):
        flags = stub_mod.read_stub_flags(element["args"])
        assert flags is not None and flags.poolable and not flags.refuse

    client._session_mcp_cache = [other_name, other_launch, other_command, *foreign, "jira"]

    assert session_shared_stubs(client) == []


def test_a_placed_stub_stays_listed_when_only_its_env_is_added_to(
    claude_client: Callable[..., AcpClient],
) -> None:
    client = claude_client()
    client._session_mcp_servers()
    assert client._session_mcp_cache is not None
    [placed] = session_shared_stubs(client)
    added_to = {**placed, "env": [*placed["env"], {"name": "EXTRA", "value": "1"}]}

    client._session_mcp_cache = [
        added_to if element is placed else element for element in client._session_mcp_cache
    ]

    assert session_shared_stubs(client) == [added_to]


def test_a_new_array_replaces_the_record(claude_client: Callable[..., AcpClient]) -> None:
    client = claude_client()
    client._session_mcp_servers()
    assert [element["name"] for element in session_shared_stubs(client)] == ["jira"]

    client._extra_env = {**(client._extra_env or {}), PER_CHAT_ENV: "1"}
    client._session_mcp_cache = client._resolve_session_mcp_servers()

    assert session_shared_stubs(client) == []
