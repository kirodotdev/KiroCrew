"""Servers the gateway owns (``mcp_gateway.owned_targets``): the daemon's three branches.

``describe-session`` answers for ``kirocrew-watch`` from constants, only to the owning
gateway, only with no stub of that name for the session, and only while the gateway
offers the name; a Register for it is accepted only from the gateway's holder; its
launch is a constant whose environment alone carries the ``gh`` handoff.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from kiro_crew.mcp_caller import CallerContext
from kiro_crew.mcp_gateway import owned_targets
from kiro_crew.mcp_gateway.daemon import session_describe
from kiro_crew.mcp_gateway.pool import PoolKey

WATCH = "kirocrew-watch"


@pytest.fixture
def offered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(owned_targets.OFFER_ENV, WATCH)
    for key in list(__import__("os").environ):
        if key.startswith(("KIROCREW_MCP_TARGET_", "MC_MCP_TARGET_")):
            monkeypatch.delenv(key)


class _Conn:
    def __init__(self, session: str, server: str, *, holder: bool = False) -> None:
        self.register: Any = {"server_name": server}
        self.describe_refusal = ""
        self.oversized_server = ""
        self.resource_holder = holder
        self.captured_init: Any = {"method": "initialize", "params": {}}
        self.caller = CallerContext(session_key=session, channel_id="chan-1")
        self.private_backend = False


@pytest.fixture
def live() -> Iterator[list[_Conn]]:
    added: list[_Conn] = []
    yield added
    for conn in added:
        session_describe.forget_live_conn(conn)  # type: ignore[arg-type]


def _track(live: list[_Conn], conn: _Conn) -> None:
    session_describe._LIVE_CONNS[conn] = None  # type: ignore[index]
    live.append(conn)


def _ask(session: str = "dash:s1", server: str = WATCH, **kw: Any) -> dict[str, Any]:
    return session_describe.describe_session_reply(
        {"type": "describe-session", "session_key": session, "server": server}, **kw
    )


# -- the offer -------------------------------------------------------------------


def test_only_a_table_name_the_gateway_lists_is_offered() -> None:
    env = {owned_targets.OFFER_ENV: f"{WATCH},other, ,slack-mcp"}
    assert owned_targets.offered_names(env) == {WATCH}
    assert owned_targets.offered_names({}) == frozenset()
    assert owned_targets.offer_env([WATCH, "other"]) == {owned_targets.OFFER_ENV: WATCH}
    assert owned_targets.offer_env([]) == {}


def test_a_user_target_of_the_same_name_takes_it_back() -> None:
    env = {
        owned_targets.OFFER_ENV: WATCH,
        "KIROCREW_MCP_TARGET_KIROCREW_WATCH__abc": "my-own-watch --stdio",
    }
    assert owned_targets.offered_names(env) == frozenset()


def test_a_spec_or_mcp_json_of_the_user_takes_the_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.config.paths as paths

    agents, mates = tmp_path / "agents", tmp_path / "mates"
    agents.mkdir()
    monkeypatch.setattr(paths, "kiro_agents_dir", lambda: agents)
    monkeypatch.setattr(paths, "mate_agents_dir", lambda: mates)
    monkeypatch.setattr(paths, "data_home", lambda: tmp_path / "home")
    import kiro_crew.agent as agent

    monkeypatch.setattr(agent, "_kiro_mcp_json", lambda: tmp_path / "settings-mcp.json")
    (agents / "a.json").write_text(json.dumps({"name": "a", "mcpServers": {"x": {}}}))
    assert owned_targets.user_defined_names() == frozenset()
    (agents / "b.json").write_text(json.dumps({"name": "b", "mcpServers": {WATCH: {}}}))
    assert owned_targets.user_defined_names() == {WATCH}
    (agents / "b.json").unlink()
    (tmp_path / "settings-mcp.json").write_text(json.dumps({"mcpServers": {WATCH: {}}}))
    assert owned_targets.user_defined_names() == {WATCH}


def test_an_unreadable_user_file_counts_as_taking_the_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> Any:
        raise OSError("unreadable")
        yield  # pragma: no cover

    monkeypatch.setattr(owned_targets, "_user_server_maps", broken)
    assert owned_targets.user_defined_names() == {WATCH}


# -- describe-session ---------------------------------------------------------------


def test_the_owning_gateway_gets_the_constants(offered: None, live: list[_Conn]) -> None:
    _track(live, _Conn("dash:s1", "eventsfake"))
    reply = _ask(from_owner=True)
    assert reply["type"] == "session-described"
    assert reply["channel_id"] == "chan-1"
    assert reply["private_backend"] is False
    assert reply["register"] == owned_targets.owned_register(WATCH, "dash:s1", "chan-1")
    assert reply["initialize"] == owned_targets.owned_initialize()
    # Nothing of the asking frame but the key: no command, env or agent from it.
    key = PoolKey.from_register(reply["register"])
    assert owned_targets.is_owned_pool_key(key)


def test_a_chat_with_no_stub_at_all_is_described_with_no_channel(
    offered: None, live: list[_Conn]
) -> None:
    reply = _ask("dash:lonely", from_owner=True)
    assert reply["type"] == "session-described"
    assert reply["channel_id"] == ""


def test_anyone_but_the_owning_gateway_is_not_described(offered: None, live: list[_Conn]) -> None:
    _track(live, _Conn("dash:s1", "eventsfake"))
    reply = _ask()
    assert reply["type"] == "session-undescribed"
    assert reply.get("absent") is True


def test_a_session_with_its_own_stub_of_the_name_gets_that_stub(
    offered: None, live: list[_Conn]
) -> None:
    own = _Conn("dash:s1", WATCH)
    own.register = {"server_name": WATCH, "command_args_hash": "user"}
    _track(live, own)
    reply = _ask(from_owner=True)
    assert reply["register"] == {"server_name": WATCH, "command_args_hash": "user"}
    # Not yet initialized: still never answered for with the constants.
    own.captured_init = None
    assert _ask(from_owner=True)["type"] == "session-undescribed"


def test_with_the_switch_off_nothing_is_described(
    monkeypatch: pytest.MonkeyPatch, live: list[_Conn]
) -> None:
    monkeypatch.delenv(owned_targets.OFFER_ENV, raising=False)
    assert _ask(from_owner=True)["type"] == "session-undescribed"


def test_another_name_is_never_answered_for(offered: None, live: list[_Conn]) -> None:
    assert _ask(server="slack-mcp", from_owner=True)["type"] == "session-undescribed"


# -- the Register ----------------------------------------------------------------------


def _key(**change: Any) -> PoolKey:
    frame = {**owned_targets.owned_register(WATCH, "dash:s1", ""), **change}
    return PoolKey.from_register(frame)


@pytest.mark.parametrize(
    "holder, owner, change, refused",
    [
        (True, True, {}, ""),
        (True, False, {}, "only by the gateway"),
        (False, True, {}, "only by an events holder"),
        (True, True, {"command_args_hash": "x"}, "not the owned server's"),
        (True, True, {"work_dir": "/tmp"}, "not the owned server's"),
        (True, True, {"binary_version": "1"}, "not the owned server's"),
    ],
)
def test_only_the_gateways_holder_registers_the_constants(
    offered: None, holder: bool, owner: bool, change: dict[str, Any], refused: str
) -> None:
    frame = {**owned_targets.owned_register(WATCH, "dash:s1", ""), **change}
    answer = owned_targets.owned_register_refusal(
        frame, PoolKey.from_register(frame), holder=holder, from_owner=owner
    )
    assert (refused in answer) if refused else answer == ""


def test_a_register_that_is_not_poolable_is_refused(offered: None) -> None:
    frame = {**owned_targets.owned_register(WATCH, "dash:s1", ""), "poolable": False}
    assert owned_targets.owned_register_refusal(
        frame, PoolKey.from_register(frame), holder=True, from_owner=True
    )


# -- the launch ---------------------------------------------------------------------------


def test_the_launch_is_this_interpreter_on_the_module(offered: None) -> None:
    from kiro_crew.mcp_gateway.daemon import launch

    command, args, env, _cwd = launch.env_target_resolver(_key())  # type: ignore[misc]
    assert args[-2:] == ["-m", "kirocrew_watch"]
    assert owned_targets.OFFER_ENV not in env


def test_a_changed_key_gets_no_owned_launch(offered: None) -> None:
    from kiro_crew.mcp_gateway.daemon import launch

    assert launch.env_target_resolver(_key(command_args_hash="x")) is None


def test_only_this_backend_gets_the_gh_handoff(monkeypatch: pytest.MonkeyPatch) -> None:
    import kiro_crew.github_runner as runner

    monkeypatch.setattr(
        runner, "prevalidated_gh_env", lambda: {runner.GH_PREVALIDATED_ENV: "x|1:2"}
    )
    inherited = {runner.GH_PREVALIDATED_ENV: "stale", owned_targets.OFFER_ENV: WATCH, "A": "b"}
    env = owned_targets.owned_env(WATCH, inherited)
    assert env == {runner.GH_PREVALIDATED_ENV: "x|1:2", "A": "b"}
    assert inherited[runner.GH_PREVALIDATED_ENV] == "stale"  # the daemon's own is untouched


def test_no_handoff_when_no_gh_passes_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    import kiro_crew.github_runner as runner

    monkeypatch.setattr(runner, "prevalidated_gh_env", lambda: {})
    env = owned_targets.owned_env(WATCH, {runner.GH_PREVALIDATED_ENV: "stale"})
    assert runner.GH_PREVALIDATED_ENV not in env


def test_an_ordinary_backend_never_gets_the_handoff(
    offered: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.github_runner as runner
    from kiro_crew.mcp_gateway.daemon import launch

    calls: list[str] = []

    def handoff() -> dict[str, str]:
        calls.append("x")
        return {}

    monkeypatch.setattr(runner, "prevalidated_gh_env", handoff)
    monkeypatch.setattr(launch, "_target_spec", lambda key: "")
    other = SimpleNamespace(**{**vars(_key()), "server_name": "other"})
    assert launch.env_target_resolver(other) is None  # type: ignore[arg-type]
    assert calls == []
