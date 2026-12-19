"""A per-chat server's recorded lists answer only a chat whose copy runs in the same folder
under the same sandbox.

gatewayd answers a chat's handshake and list requests from the record a copy left
(``http_per_chat.PerChatCopy.answer_from_record``) before it starts that chat's own
copy, and a copy runs in the session's folder (``PerChatLaunch.work_dir``). A server's
lists can depend on its folder and on what its sandbox lets it see, so the record is
keyed by both (``http_front._per_chat_keys``, ``per_chat_record.record_key``): another
chat in the same folder under the same sandbox is still answered with no copy started,
and one in another folder or under another sandbox mode is not.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

import pytest
from test_per_chat_copy import _wire

from kiro_crew.acp import child_spawn_record
from kiro_crew.mcp_gateway import hashing, http_front, http_per_chat, per_chat_copy, per_chat_record

_REGISTER = {
    "type": "register",
    "server_name": "files",
    "command_args_hash": "c" * 64,
    "effective_env_hash": "e" * 64,
    "work_dir": "/w",
    "binary_version": "b",
    "os_uid": 1000,
    "agent_name": "agent-a",
}
_LIST = {"jsonrpc": "2.0", "id": 7, "method": "resources/list", "params": {}}
_FOLDER_A = {"resources": [{"uri": "file:///work/a/notes.md", "name": "notes.md"}]}


@pytest.fixture
def record_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    # Held records are keyed by the directory, and a parametrized test's tmp_path can
    # repeat: each test starts with none.
    monkeypatch.setattr(per_chat_record, "_HELD", {})
    monkeypatch.setattr(per_chat_record, "_SIZES", {})
    yield tmp_path
    for copy in list(http_per_chat._COPIES.values()):
        copy.close()


def _chat(
    work_dir: str, owner: str, mode: str = "standard"
) -> tuple[http_per_chat.PerChatCopy, list[str]]:
    """The copy one chat in *work_dir* under sandbox *mode* is served by, and the starts
    it asked for."""
    launch = per_chat_copy.parse_launch(_wire(mode, work_dir=work_dir, scope_owner=owner))
    assert launch is not None
    copy_key, record_key, _launch = http_front._per_chat_keys("files", dict(_REGISTER), launch)
    started: list[str] = []

    def open_virtual() -> Any:
        started.append(owner)
        raise AssertionError("an answer from the record starts no copy")

    return http_per_chat.copy_for(copy_key, "files", record_key, open_virtual), started


def _recorded_by_a_copy_in(work_dir: str, mode: str = "standard") -> None:
    copy, _started = _chat(work_dir, "dashboard:chat-a", mode)
    per_chat_record.note_list(copy.record_key, "resources/list", {}, _FOLDER_A)


@pytest.mark.asyncio
async def test_a_chat_in_another_folder_is_not_answered_from_the_first_folders_record(
    record_dir: Path,
) -> None:
    _recorded_by_a_copy_in("/work/a")
    copy, started = _chat("/work/b", "dashboard:chat-b")
    assert await copy.answer_from_record(dict(_LIST)) is None
    assert started == []


@pytest.mark.asyncio
async def test_a_second_chat_in_the_same_folder_is_answered_with_no_copy_started(
    record_dir: Path,
) -> None:
    _recorded_by_a_copy_in("/work/a")
    copy, started = _chat("/work/a", "dashboard:chat-b")
    answer = await copy.answer_from_record(dict(_LIST))
    assert answer is not None and answer["result"] == _FOLDER_A
    assert started == []


@pytest.mark.asyncio
async def test_another_spelling_of_the_same_folder_is_at_worst_a_cold_record(
    record_dir: Path,
) -> None:
    """A trailing slash (or a link) names the same folder: no record, so the chat's own
    copy answers it, never another folder's lists."""
    _recorded_by_a_copy_in("/work/a")
    copy, started = _chat("/work/a/", "dashboard:chat-b")
    assert await copy.answer_from_record(dict(_LIST)) is None
    assert started == []


@pytest.mark.asyncio
async def test_a_chat_under_another_sandbox_mode_is_not_answered_from_the_first_ones_record(
    record_dir: Path,
) -> None:
    """A list a copy made under a looser sandbox can name what a stricter one could not."""
    _recorded_by_a_copy_in("/work/a", mode="standard")
    copy, started = _chat("/work/a", "dashboard:chat-b", mode="strict")
    assert await copy.answer_from_record(dict(_LIST)) is None
    assert started == []


@pytest.mark.asyncio
async def test_a_chat_under_the_same_sandbox_mode_is_answered_with_no_copy_started(
    record_dir: Path,
) -> None:
    _recorded_by_a_copy_in("/work/a", mode="strict")
    copy, started = _chat("/work/a", "dashboard:chat-b", mode="strict")
    answer = await copy.answer_from_record(dict(_LIST))
    assert answer is not None and answer["result"] == _FOLDER_A
    assert started == []


@pytest.mark.asyncio
async def test_a_chat_whose_engine_had_no_crew_wrap_is_not_answered_from_a_wrapped_copys_record(
    record_dir: Path,
) -> None:
    _recorded_by_a_copy_in("/work/a")  # the default launch is wrapped by Kiro Crew
    launch = per_chat_copy.parse_launch(
        _wire("standard", work_dir="/work/a", scope_owner="dashboard:chat-b", wrapped=False)
    )
    assert launch is not None
    copy_key, record_key, _ = http_front._per_chat_keys("files", dict(_REGISTER), launch)
    started: list[str] = []
    copy = http_per_chat.copy_for(copy_key, "files", record_key, lambda: started.append("b"))
    assert await copy.answer_from_record(dict(_LIST)) is None
    assert started == []


def test_no_two_inputs_give_one_record_key() -> None:
    """A field may hold the separator another field would add: the keys still differ."""
    key = per_chat_record.record_key
    assert key("files", "id", "/w\0standard:True", "x") != key(
        "files", "id", "/w", "standard:True\0x"
    )
    assert key("a\0b", "c", "/w", "s") != key("a", "b\0c", "/w", "s")


def _agent_env_chat(owner: str, agent_env: dict[str, str]) -> tuple[Any, list[str]]:
    """A chat in ``/work/a`` whose engine applied *agent_env* (``agent.env``)."""
    record = child_spawn_record.ChildSpawnRecord(
        wrap_kwargs=_wire()["wrap"],
        background_scope=True,
        scoped=True,
        rlimit_profile="session-host",
        env={"PATH": "/usr/bin", **agent_env},
        agent_env=agent_env,
    )
    launch = per_chat_copy.parse_launch(per_chat_copy.launch_wire(record, "/work/a", owner))
    assert launch is not None
    copy_key, record_key, _ = http_front._per_chat_keys("files", dict(_REGISTER), launch)
    started: list[str] = []
    return (
        http_per_chat.copy_for(copy_key, "files", record_key, lambda: started.append(owner)),
        started,
    )


@pytest.mark.parametrize(
    "before, after",
    [
        ({"INDEX": "old"}, {"INDEX": "new"}),
        ({"INDEX": "old"}, {"INDEX": "old", "EXTRA": "1"}),
        ({"INDEX": "old", "EXTRA": "1"}, {"INDEX": "old"}),
        ({"INDEX": "old"}, {}),
    ],
    ids=["changed", "added", "removed", "emptied"],
)
@pytest.mark.asyncio
async def test_a_chat_whose_agent_environment_changed_is_not_answered_from_the_old_record(
    record_dir: Path, before: dict[str, str], after: dict[str, str]
) -> None:
    """``agent.env`` reaches the copy through the engine's environment, so a list made
    under one never answers a chat whose copy would start under another: its own copy
    answers it (``answer_from_record`` is ``None``)."""
    first, _ = _agent_env_chat("dashboard:chat-a", before)
    per_chat_record.note_list(first.record_key, "resources/list", {}, _FOLDER_A)
    copy, started = _agent_env_chat("dashboard:chat-b", after)
    assert await copy.answer_from_record(dict(_LIST)) is None
    assert started == []


@pytest.mark.parametrize("agent_env", [{}, {"INDEX": "same"}], ids=["none", "unchanged"])
@pytest.mark.asyncio
async def test_a_chat_with_the_same_agent_environment_is_answered_with_no_copy_started(
    record_dir: Path, agent_env: dict[str, str]
) -> None:
    first, _ = _agent_env_chat("dashboard:chat-a", agent_env)
    per_chat_record.note_list(first.record_key, "resources/list", {}, _FOLDER_A)
    copy, started = _agent_env_chat("dashboard:chat-b", agent_env)
    answer = await copy.answer_from_record(dict(_LIST))
    assert answer is not None and answer["result"] == _FOLDER_A
    assert started == []


def test_the_launch_carries_the_agent_environment_as_a_digest_only() -> None:
    record = child_spawn_record.ChildSpawnRecord(
        wrap_kwargs=_wire()["wrap"],
        background_scope=True,
        scoped=True,
        rlimit_profile="session-host",
        env={},
        agent_env={"INDEX": "value-1"},
    )
    wire = per_chat_copy.launch_wire(record, "/work/a", "dashboard:chat-a")
    digest = wire[per_chat_copy.AGENT_ENV_FIELD]
    assert digest == hashing.hash_declared_env({"INDEX": "value-1"})
    assert "INDEX" not in digest and "value-1" not in digest
    no_agent_env = dict(record.__dict__, agent_env={})
    assert (
        per_chat_copy.launch_wire(
            child_spawn_record.ChildSpawnRecord(**no_agent_env), "/work/a", "dashboard:chat-a"
        )[per_chat_copy.AGENT_ENV_FIELD]
        == ""
    )


def test_a_grant_without_the_field_reads_as_no_agent_environment() -> None:
    """A daemon and a gateway one release apart: no field, no failure, the key of an
    empty agent environment (records are gatewayd's memory only, so none is lost)."""
    raw = _wire(work_dir="/work/a")
    raw.pop(per_chat_copy.AGENT_ENV_FIELD, None)
    launch = per_chat_copy.parse_launch(raw)
    assert launch is not None and launch.agent_env_digest == ""
    _copy, record_key, _ = http_front._per_chat_keys("files", dict(_REGISTER), launch)
    from kiro_crew.mcp_gateway import hazards

    identity = hazards.launch_identity("c" * 64, "e" * 64, "b")
    assert record_key == per_chat_record.record_key(
        "files", f"{identity}::agent-a", "/work/a", "standard:True"
    )


@pytest.mark.parametrize("key", ["OAUTH_TOKEN", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"])
@pytest.mark.asyncio
async def test_a_chat_whose_agent_env_differs_only_in_a_secret_is_not_answered_from_the_record(
    record_dir: Path, key: str
) -> None:
    """The pool's env hash leaves rotating secrets out by design; the record key must not,
    or a list one credential produced answers a chat started with another."""
    first, _ = _agent_env_chat("dashboard:chat-a", {"INDEX": "same", key: "secret-a"})
    per_chat_record.note_list(first.record_key, "resources/list", {}, _FOLDER_A)
    copy, started = _agent_env_chat("dashboard:chat-b", {"INDEX": "same", key: "secret-b"})
    assert await copy.answer_from_record(dict(_LIST)) is None
    assert started == []


@pytest.mark.asyncio
async def test_the_same_secret_still_shares_the_record(record_dir: Path) -> None:
    env = {"INDEX": "same", "OAUTH_TOKEN": "secret-a"}
    first, _ = _agent_env_chat("dashboard:chat-a", env)
    per_chat_record.note_list(first.record_key, "resources/list", {}, _FOLDER_A)
    copy, started = _agent_env_chat("dashboard:chat-b", dict(env))
    answer = await copy.answer_from_record(dict(_LIST))
    assert answer is not None and answer["result"] == _FOLDER_A
    assert started == []


@pytest.mark.asyncio
async def test_a_chat_of_another_declaring_agent_is_not_answered_from_the_record(
    record_dir: Path,
) -> None:
    """A copy starts with its declaring agent's declared env, secrets included (the
    private reader), and that env is not in the pool's hash: another agent's chat gets
    its own copy's lists."""
    _recorded_by_a_copy_in("/work/a")
    launch = per_chat_copy.parse_launch(
        _wire("standard", work_dir="/work/a", scope_owner="dashboard:chat-b")
    )
    assert launch is not None
    other = dict(_REGISTER, agent_name="agent-b")
    copy_key, record_key, _ = http_front._per_chat_keys("files", other, launch)
    started: list[str] = []
    copy = http_per_chat.copy_for(copy_key, "files", record_key, lambda: started.append("b"))
    assert await copy.answer_from_record(dict(_LIST)) is None
    assert started == []


def test_a_secret_value_is_never_in_the_launch_or_the_key_in_clear() -> None:
    record = child_spawn_record.ChildSpawnRecord(
        wrap_kwargs=_wire()["wrap"],
        background_scope=True,
        scoped=True,
        rlimit_profile="session-host",
        env={},
        agent_env={"OAUTH_TOKEN": "tok-value-1"},
    )
    wire = per_chat_copy.launch_wire(record, "/work/a", "dashboard:chat-a")
    launch = per_chat_copy.parse_launch(wire)
    assert launch is not None
    _copy, record_key, _ = http_front._per_chat_keys("files", dict(_REGISTER), launch)
    assert "tok-value-1" not in wire[per_chat_copy.AGENT_ENV_FIELD]
    assert "tok-value-1" not in record_key and "tok-value-1" not in repr(launch)
