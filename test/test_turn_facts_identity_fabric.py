"""The files that name a session to its tools are written when they stopped saying it.

A tool finds its session through the mapping of its process (``session_pid_<pid>``) or of its
session token. Off, as on main, every turn writes both again. On, a turn writes none that its
trip found standing. Each case here does the same to both sides and holds that a tool reads
the same answer after the turn.
"""

from __future__ import annotations

import asyncio
import contextvars
import os
from collections.abc import Callable, Coroutine
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from conftest import requires_symlinks
from kiro_crew import atomic_write, platform_compat, session_pid_sig, session_token_sig
from kiro_crew import turn_facts_fabric as facts
from kiro_crew.config.paths import config_dir
from kiro_crew.edition_locks import runtime_fabric_on as fabric_is_on
from kiro_crew.messaging import identity
from kiro_crew.session_allocation_parts import companions
from kiro_crew.session_pid_sig import verify_session_pid, verify_session_pid_mapping
from kiro_crew.session_token_sig import verify_session_token
from kiro_crew.testing.wait import async_wait_until, default_timeout

PID = os.getpid()
OWNER, OTHER, CHILD = "dashboard:chat-1", "dashboard:chat-2", "subagent:child"
BOTH = ["pid", "token"]
A_DAY = 86_400


class _Host:
    """The sessions of a gateway, as the publisher asks for them, and their turns."""

    runtime_pids = companions.runtime_pids

    def __init__(self, key_file: Path) -> None:
        self.key_file = key_file
        self._owner = self
        #: Session key -> the process that serves it, and the provider that holds its token.
        self.pids: dict[str, int] = {}
        self.providers: dict[str, SimpleNamespace] = {}
        self.serve(OWNER)
        #: The mappings written, one word each.
        self.written: list[str] = []

    def serve(self, key: str, *, pid: int = PID, token: str = "token-one") -> None:
        self.pids[key] = pid
        self.providers[key] = SimpleNamespace(session_identity_token=token, session_id="s")

    def serve_only(self, key: str, **held) -> None:
        self.pids, self.providers = {}, {}
        self.serve(key, **held)

    def get_pid(self, key: str) -> int | None:
        return self.pids.get(key)

    def get_provider(self, key: str) -> SimpleNamespace | None:
        return self.providers.get(key)

    @property
    def _sessions(self) -> dict[str, SimpleNamespace]:
        """The session table: each session, and the process of its own."""
        row = {"agent": "", "created_at": 0.0, "prompt_count": 0}
        return {
            key: SimpleNamespace(provider=SimpleNamespace(_pid=pid), **row)
            for key, pid in self.pids.items()
        }

    def _append_companion_runtime_rows(self, _rows: list[dict]) -> None:
        """No process here serves more than sessions."""

    def shared_session_keys_on_pid(self, _pid: int) -> tuple[str, ...]:
        return ()

    async def turn(self, key: str = OWNER) -> list[str]:
        """One turn of *key*'s chat, up to its claim; the mappings it wrote."""
        before = len(self.written)

        async def run() -> None:
            if fabric_is_on():
                state = SimpleNamespace(sessions=self)
                await facts.prepare(state, SimpleNamespace(), key, (None,) * 7, None)
            await identity.publish_turn_identity(self, key)

        await asyncio.wait_for(asyncio.create_task(run()), default_timeout())
        return self.written[before:]


@pytest.fixture
def host(monkeypatch):
    """One chat on a live process, whose mappings are real files signed by a real key."""
    key_file = config_dir() / "trust" / "sel_hmac.key"
    key_file.parent.mkdir(parents=True, exist_ok=True)
    key_file.write_bytes(b"\x01" * 32)
    monkeypatch.setattr(session_pid_sig, "sel_hmac_key_path", lambda: key_file)
    monkeypatch.setattr(session_pid_sig, "_sel_hmac_key_bytes", lambda: None)
    made = _Host(key_file)
    publish_pid, publish_token = identity.publish_session_pid, identity.publish_session_token

    def publish_session_pid(*args, **kwargs):
        made.written.append("pid")
        publish_pid(*args, **kwargs)

    def publish_session_token(*args, **kwargs):
        made.written.append("token")
        publish_token(*args, **kwargs)

    monkeypatch.setattr(identity, "publish_session_pid", publish_session_pid)
    monkeypatch.setattr(identity, "publish_session_token", publish_session_token)
    return made


def _names_the_owner() -> bool:
    return verify_session_pid(PID) == OWNER and verify_session_token("token-one") == OWNER


def _named_on_the_process() -> set[str]:
    mapping = verify_session_pid_mapping(PID)
    assert mapping.membership_complete
    return set(mapping.tenants) or {mapping.session_key}


def _pid_file(suffix: str) -> Path:
    return config_dir() / f"session_pid_{PID}.{suffix}"


def _token_file() -> Path:
    return session_token_sig._sig_path("token-one", config_dir())


# ── what stands is not written again ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_chat_that_goes_on_writes_its_mappings_once(host, fabric_off_and_on):
    wrote = [await host.turn() for _ in range(4)]
    assert _names_the_owner()
    again = [] if fabric_off_and_on else BOTH
    assert wrote == [BOTH, again, again, again]


@pytest.mark.asyncio
async def test_a_key_that_was_only_touched_makes_no_turn_write(host, fabric_off_and_on):
    """Every process that loads the key sets its mode again: a tool server of another chat."""
    await host.turn()
    os.utime(host.key_file, (1, 1))  # its time stamps move, and what it holds does not
    assert await host.turn() == ([] if fabric_off_and_on else BOTH)
    assert _names_the_owner()


@pytest.mark.asyncio
async def test_a_turn_with_no_trip_of_its_own_writes_as_before(host, fabric_off_and_on):
    await host.turn()
    await identity.publish_turn_identity(host, OWNER)  # a channel's turn, a cron run
    await identity.publish_turn_identity(host, OWNER)
    assert host.written == BOTH * 3
    assert _names_the_owner()


@pytest.mark.asyncio
async def test_a_turn_that_waited_since_its_trip_writes(host, monkeypatch, fabric_off_and_on):
    await host.turn()
    prepare = facts.prepare

    async def waited(*args):
        await prepare(*args)
        await asyncio.sleep(0)

    monkeypatch.setattr(facts, "prepare", waited)
    assert await host.turn() == BOTH


# ── what does not stand is written at the next turn ─────────────────────────────


#: What another hand did, and what the next turn writes then: the token's mapping too where
#: the turn waited for the write of the process's.
_CHANGES = {
    "the mapping is gone": (lambda host: _pid_file("txt").unlink(), BOTH),
    "its signature is gone": (lambda host: _pid_file("sig").unlink(), BOTH),
    "the mapping names another": (lambda host: _pid_file("txt").write_text(OTHER), BOTH),
    "its signature is no such": (lambda host: _pid_file("sig").write_text("0" * 64), BOTH),
    "the token's mapping is gone": (lambda host: _token_file().unlink(), ["token"]),
    "the token names another": (
        lambda host: _token_file().write_text("0" * 64 + "\n" + OTHER),
        ["token"],
    ),
    "the key is another": (lambda host: host.key_file.write_bytes(b"\x02" * 32), BOTH),
}


@pytest.mark.parametrize("change", list(_CHANGES))
@pytest.mark.asyncio
async def test_a_mapping_that_no_longer_stands_is_written(change, host, fabric_off_and_on):
    for _ in range(2):
        await host.turn()
    act, writes = _CHANGES[change]
    act(host)
    assert not _names_the_owner()
    wrote = await host.turn()
    assert _names_the_owner()
    assert wrote == (writes if fabric_off_and_on else BOTH)
    await host.turn()
    assert _names_the_owner()


@pytest.mark.asyncio
async def test_a_mapping_that_names_one_session_more_is_written(host, fabric_off_and_on):
    """Another hand wrote a list in which this chat is named, beside one that is not served."""
    await host.turn()
    identity.publish_session_pid(PID, OWNER, co_tenants=[OWNER, OTHER])
    assert _named_on_the_process() == {OWNER, OTHER}
    assert await host.turn() == BOTH
    assert _named_on_the_process() == {OWNER}


@requires_symlinks
@pytest.mark.asyncio
async def test_a_mapping_that_became_a_link_is_written(host, fabric_off_and_on):
    await host.turn()
    for path in (_pid_file("txt"), _token_file()):
        elsewhere = path.with_name(f"elsewhere-{path.suffix}")
        atomic_write.rename_with_retry(path, elsewhere)
        path.symlink_to(elsewhere)
    await host.turn()
    assert _names_the_owner()
    assert not _pid_file("txt").is_symlink() and not _token_file().is_symlink()


@pytest.mark.parametrize("days, stands", [(0.5, True), (1.5, False), (-1.5, False)])
@pytest.mark.asyncio
async def test_mappings_are_refreshed_once_a_day(days, stands, host, fabric_off_and_on):
    """The sweep takes a token's mapping nothing refreshed for a week for a dead session's.
    One from a later day than today was written before the clock was set back."""
    await host.turn()
    for path in (_pid_file("txt"), _token_file()):
        written_at = path.stat().st_mtime - days * A_DAY
        os.utime(path, (written_at, written_at))
    assert await host.turn() == ([] if stands and fabric_off_and_on else BOTH)
    assert await host.turn() == ([] if fabric_off_and_on else BOTH)


# ── a process, its owner, its sessions ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_another_process_with_the_same_number_is_written_for(
    host, monkeypatch, fabric_off_and_on
):
    for _ in range(2):
        await host.turn()
    monkeypatch.setattr(platform_compat, "get_process_start_id", lambda _pid: "another start")
    assert verify_session_pid(PID) == ""  # the file names the process before this one
    assert "pid" in await host.turn()
    assert _names_the_owner()


@pytest.mark.asyncio
async def test_a_warm_process_that_changes_hands_is_written_for_at_once(host, fabric_off_and_on):
    for _ in range(2):
        await host.turn()
    for key in (OTHER, OWNER, OTHER):
        host.serve_only(key)
        assert await host.turn(key) == BOTH
        assert verify_session_pid(PID) == verify_session_token("token-one") == key


@pytest.mark.asyncio
async def test_a_chat_on_a_new_process_names_it_at_once(host, fabric_off_and_on):
    await host.turn()
    host.serve(OWNER, pid=os.getppid(), token="token-two")
    assert await host.turn() == BOTH
    assert verify_session_pid(os.getppid()) == verify_session_token("token-two") == OWNER
    assert await host.turn() == ([] if fabric_off_and_on else BOTH)


@pytest.mark.asyncio
async def test_chats_that_take_turns_each_find_their_own_mappings(host, fabric_off_and_on):
    host.serve(OTHER, pid=os.getppid(), token="token-two")
    for key in (OWNER, OTHER):
        assert await host.turn(key) == BOTH
    for key in (OWNER, OTHER, OWNER):
        assert await host.turn(key) == ([] if fabric_off_and_on else BOTH)
    assert _names_the_owner()
    assert verify_session_pid(os.getppid()) == verify_session_token("token-two") == OTHER


@pytest.mark.asyncio
async def test_the_sessions_of_a_shared_process_are_all_named(host, fabric_off_and_on):
    host.serve(OTHER, token="token-two")
    await host.turn()
    assert _named_on_the_process() == {OWNER, OTHER}
    # The same sessions on it: the other one's turn has only its own token to write.
    assert await host.turn(OTHER) == (["token"] if fabric_off_and_on else BOTH)
    assert _named_on_the_process() == {OWNER, OTHER}

    host.pids[CHILD] = PID
    assert "pid" in await host.turn()
    assert _named_on_the_process() == {OWNER, OTHER, CHILD}
    del host.pids[CHILD]
    assert "pid" in await host.turn()
    assert _named_on_the_process() == {OWNER, OTHER}
    del host.pids[OTHER]
    assert "pid" in await host.turn()
    assert _named_on_the_process() == {OWNER}


@pytest.mark.asyncio
async def test_more_sessions_than_a_mapping_holds_are_written_each_time(host, fabric_off_and_on):
    """A list cut short does not say whom it left out, so nobody can tell that it stands."""
    for n in range(120):
        host.pids[f"dashboard:chat-{n:03}-{'x' * 40}"] = PID
    for _ in range(3):
        assert "pid" in await host.turn()
    assert not verify_session_pid_mapping(PID).membership_complete


# ── a write that failed, or is not done yet ────────────────────────────────────


def _no_space(*_args, **_kwargs):
    raise OSError("no space left on device")


@pytest.mark.asyncio
async def test_a_write_that_failed_is_made_at_the_next_turn(host, monkeypatch, fabric_off_and_on):
    await host.turn()
    host.serve_only(OTHER)
    with monkeypatch.context() as patch:
        patch.setattr(atomic_write, "atomic_write", _no_space)
        # Nor can the mapping of the session before be taken away.
        patch.setattr(session_token_sig, "_invalidate", lambda _path: None)
        for _ in range(2):
            await host.turn(OTHER)
            assert verify_session_token("token-one") == OWNER
    assert await host.turn(OTHER) == BOTH
    assert verify_session_pid(PID) == verify_session_token("token-one") == OTHER


def _while_the_next_trip_reads(
    monkeypatch, meanwhile: Callable[[], Coroutine[Any, Any, None]]
) -> None:
    """Let *meanwhile* happen on the loop once the next trip looked at the mappings."""
    loop, context = asyncio.get_running_loop(), contextvars.copy_context()
    look = facts._look_at_mappings

    def looked(*args) -> None:
        look(*args)
        monkeypatch.setattr(facts, "_look_at_mappings", look)
        ended = context.run(asyncio.run_coroutine_threadsafe, meanwhile(), loop)
        ended.result(default_timeout())

    monkeypatch.setattr(facts, "_look_at_mappings", looked)


@pytest.mark.asyncio
async def test_a_write_handed_out_while_the_trip_reads_is_not_known_to_stand(
    host, monkeypatch, fabric_off_and_on
):
    """Another chat of the process finds their mapping gone and cannot write it. The trip saw
    the one that was there before."""
    host.pids[OTHER] = PID
    await host.turn()

    async def another_chats_turn() -> None:
        _pid_file("txt").unlink()
        with monkeypatch.context() as patch:
            patch.setattr(atomic_write, "atomic_write", _no_space)
            await host.turn(OTHER)

    if fabric_off_and_on:
        _while_the_next_trip_reads(monkeypatch, another_chats_turn)
    else:
        await another_chats_turn()
    await host.turn()
    assert _named_on_the_process() == {OWNER, OTHER}


@pytest.mark.asyncio
async def test_a_mapping_nothing_could_sign_is_signed_when_the_key_is_back(host, fabric_off_and_on):
    away = host.key_file.with_name("away")
    atomic_write.rename_with_retry(host.key_file, away)
    for _ in range(3):
        assert await host.turn() == BOTH
    assert not _names_the_owner()
    atomic_write.rename_with_retry(away, host.key_file)
    assert await host.turn() == BOTH
    assert _names_the_owner()


@pytest.mark.parametrize("by", ["a sub-agent's start", "another chat's turn", "two of its turns"])
@pytest.mark.asyncio
async def test_a_turn_waits_for_an_older_write_that_is_on_its_way(
    by, host, monkeypatch, fabric_off_and_on
):
    """A list of sessions that arrives late must not be the last word on them, and what the
    file says before it arrives is no answer."""
    host.pids[OTHER] = PID
    await host.turn()
    asked, snapshot = [], identity._numbered_snapshot

    def numbered(*args):
        asked.append(args)
        return snapshot(*args)

    monkeypatch.setattr(identity, "_numbered_snapshot", numbered)

    async def begun(publication: Coroutine[Any, Any, Any]) -> asyncio.Task:
        """Its task, once it handed out its write or found that it needs none."""
        before, task = len(asked), asyncio.create_task(publication)
        await async_wait_until(lambda: len(asked) > before)
        return task

    with identity._WRITE_LOCKS[PID]:  # a slow disk: no write of this mapping ends
        host.pids[CHILD] = PID
        sub_agent = by == "a sub-agent's start"
        older = identity.publish_pid_tenants(host, OWNER) if sub_agent else host.turn(OTHER)
        late = [await begun(older)]
        del host.pids[CHILD]  # it ended, and the list that names it is still on its way
        if by == "two of its turns":
            late.append(await begun(host.turn(OTHER)))
        mine = await begun(host.turn())
        assert not mine.done()
    await asyncio.wait_for(asyncio.gather(mine, *late), default_timeout())
    assert _named_on_the_process() == {OWNER, OTHER}


# ── what is remembered is bounded ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_mappings_remembered_are_bounded(host, monkeypatch, runtime_fabric_on):
    monkeypatch.setattr(facts, "_MAX_WRITTEN", 2)
    for token in ("token-one", "token-two", "token-three"):
        host.serve(OWNER, token=token)
        await host.turn()
    assert len(facts._WRITTEN) == 2
    assert await host.turn() == []
    host.serve(OWNER, token="token-one")  # the one forgotten is written once more
    assert await host.turn() == ["token"]


@pytest.mark.asyncio
async def test_what_is_remembered_of_a_mapping_shows_no_token(host, runtime_fabric_on):
    """A log line that prints a turn's answers prints the mappings they are about."""
    await host.turn()
    token_of_the_chat = facts._WRITTEN["token-one"]
    assert token_of_the_chat.names == {OWNER}
    assert "token-one" not in repr(token_of_the_chat)
