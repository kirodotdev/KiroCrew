"""A gateway restart resumes the WeChat sync instead of replaying it.

The ``getupdates`` cursor lived only in process memory, so the first poll of
every run sent an empty cursor, which restarts the sync and redelivers messages
the previous run already answered. The transport now saves a checkpoint per
account, owner-only, in the data home's sandbox-masked ``routing`` folder: the
cursor up to which every message finished, plus the ids of later messages that
were already answered. The next run's first poll sends that cursor.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import stat
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from kiro_crew.testing.wait import async_wait_until, await_until
from kiro_crew.weixin import client as client_mod
from kiro_crew.weixin import gateway as gw
from kiro_crew.weixin.client import ITEM_TEXT
from kiro_crew.weixin.transport import WeixinTransport
from kiro_crew.weixin.transport_dispatch import WeixinDispatcher


def _msg(message_id: int, text: str, sender: str = "userA") -> dict:
    return {
        "from_user_id": sender,
        "message_id": message_id,
        "item_list": [{"type": ITEM_TEXT, "text_item": {"text": text}}],
    }


#: The stand-in iLink: a cursor maps to the messages after it and the next cursor.
#: The default answers an empty cursor with message 9001; a known cursor has nothing new.
_ONE_MESSAGE: dict[str, tuple[list[dict], str]] = {"": ([_msg(9001, "rename report.txt")], "c1")}


class _Sessions:
    """Just enough of the session manager: the session key's seed and ``is_busy``.

    ``busy`` names the sessions running a turn, on any channel; ``asked`` records
    every ``is_busy`` question.
    """

    def __init__(self) -> None:
        self.busy: set[str] = set()
        self.asked: list[str] = []

    def max_generation(self, bucket: str) -> int:
        return -1

    def is_busy(self, key: str) -> bool:
        self.asked.append(key)
        return key in self.busy


def _cfg(dm_scope: str = "per-channel-peer") -> SimpleNamespace:
    return SimpleNamespace(
        agent=SimpleNamespace(approval_mode="auto", default_agent="kirocrew"),
        messaging=SimpleNamespace(dm_scope=dm_scope),
    )


class _ILink:
    """A stand-in iLink client that serves ``_ILink.script``."""

    script: dict[str, tuple[list[dict], str]] = _ONE_MESSAGE
    #: How many first polls end in a client-side timeout (no server answer).
    timeouts = 0
    #: Cursors this iLink refuses with an error code.
    rejects: frozenset[str] = frozenset()
    #: How many polls make ``polled`` fire.
    polls_needed = 3

    def __init__(self, **_: Any) -> None:
        self.sent: list[str] = []
        self.polled = asyncio.Event()
        self._handler_tasks: set[asyncio.Task[None]] = set()
        self._poll_task: asyncio.Task[None] | None = None

    async def connect(self) -> None:
        return None

    async def get_updates(self, buf: str) -> dict:
        self.sent.append(buf)
        if len(self.sent) >= self.polls_needed:
            self.polled.set()
        await asyncio.sleep(0.01)
        if len(self.sent) <= self.timeouts:
            return {"ret": 0, "msgs": [], "get_updates_buf": buf, "_timed_out": True}
        if buf in self.rejects:
            return {"ret": -1, "errmsg": "invalid sync buf"}
        msgs, cursor = self.script.get(buf, ([], buf))
        return {"ret": 0, "msgs": msgs, "get_updates_buf": cursor}

    async def close(self) -> None:
        task, self._poll_task = self._poll_task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def _life(
    home: str,
    monkeypatch: pytest.MonkeyPatch,
    *,
    slow: str = "",
    until: Callable[[list[str]], bool] = lambda turns: True,
    saved: tuple[str, list[str]] | None = None,
) -> tuple[list[str], list[str]]:
    """One gateway life through ``maybe_start_weixin``: (cursors sent, turns run).

    A message whose text is *slow* starts a turn that never ends, so the life
    ends (as a crash or shutdown would) with that turn still running. The life
    ends once three polls went out, *until* holds for the turns run, and, when
    *saved* is given, the checkpoint on disk reads exactly that.
    """
    turns: list[str] = []

    async def handle_message(self: Any, msg: Any) -> None:
        turns.append(msg.text)
        if msg.text == slow:
            await asyncio.Event().wait()

    monkeypatch.setattr(WeixinDispatcher, "handle_message", handle_message)
    monkeypatch.setattr(gw, "WeixinClient", _ILink)
    monkeypatch.setattr(gw, "_resolve_proxy", lambda: None)
    orch = SimpleNamespace(
        _weixin_enabled=True,
        _weixin_token="tok",
        _weixin_account_id="acct1",
        _weixin_home=home,
        _weixin_allowed_user_ids=["userA", "userB"],
        _approval_mode="auto",
        _cfg=_cfg(),
        sessions=_Sessions(),
        ctx_builder=object(),
        dashboard_state=None,
    )

    async def run() -> list[str]:
        client = await gw.maybe_start_weixin(orch)
        assert client is not None, "the channel must have started"
        await await_until(client.polled, what="the polls")
        # Absent only on a tree without the checkpoint store (prove.py's mutated
        # run), where there is no write to wait for and the assertions decide.
        store_cls = getattr(client_mod, "SyncCursorStore", None)
        store = store_cls(home) if store_cls is not None and saved is not None else None

        async def settled() -> bool:
            return until(turns) and (
                store is None or await asyncio.to_thread(store.load, "acct1") == saved
            )

        await async_wait_until(settled, describe=lambda: (turns, saved))
        await client.close()
        return client.sent

    sent = asyncio.run(run())
    return sent, turns


def _h(msg_id: str) -> str:
    """The saved form of an answered id: its sha256, first 16 hex characters."""
    return hashlib.sha256(msg_id.encode("utf-8")).hexdigest()[:16]


class _Spool:
    """Stands in for the inbound spool the transport writes unhandled messages to.

    ``fail`` is how many writes fail before they start to succeed (-1: all fail);
    ``texts`` names every message written, ``attempts`` counts every write tried.
    """

    def __init__(self, fail: int = 0) -> None:
        self.fail = fail
        self.texts: list[str] = []
        self.attempts = 0

    async def __call__(self, *, channel_type: str, route: Any) -> bool:
        assert channel_type == "weixin"
        self.attempts += 1
        if self.fail < 0 or self.attempts <= self.fail:
            return False
        self.texts.append(route.text)
        return True


def _spool(monkeypatch: pytest.MonkeyPatch, fail: int = 0) -> _Spool:
    from kiro_crew.weixin import transport as transport_mod

    spool = _Spool(fail)
    monkeypatch.setattr(transport_mod, "spool_refused_turn", spool, raising=False)
    return spool


def _cursor(home: Path) -> str:
    return client_mod.SyncCursorStore(str(home)).load("acct1")[0]


#: A slow turn from one sender, then a quick message from ANOTHER sender.
_SLOW_THEN_OTHER: dict[str, tuple[list[dict], str]] = {
    "": ([_msg(1, "slow job")], "c1"),
    "c1": ([_msg(2, "what time is it", sender="userB")], "c2"),
}


def test_a_restart_resumes_from_the_saved_cursor_and_does_not_replay(tmp_path, monkeypatch) -> None:
    sent1, turns1 = _life(str(tmp_path), monkeypatch, saved=("c1", []))
    assert sent1[:2] == ["", "c1"]
    assert turns1 == ["rename report.txt"]

    sent2, turns2 = _life(str(tmp_path), monkeypatch)
    assert sent2[0] == "c1"
    assert turns2 == []


def test_a_message_whose_turn_had_not_finished_comes_back_after_a_restart(
    tmp_path, monkeypatch
) -> None:
    """A crash while a turn is still running (an attachment download, say) does not lose it."""
    sent1, turns1 = _life(str(tmp_path), monkeypatch, slow="rename report.txt")
    assert turns1 == ["rename report.txt"]
    # The live cursor moved on to c1, but the checkpoint did not pass the running turn.
    assert "c1" in sent1
    assert _cursor(tmp_path) == ""

    sent2, turns2 = _life(str(tmp_path), monkeypatch, saved=("c1", []))
    assert sent2[0] == ""
    assert turns2 == ["rename report.txt"]


def test_an_answered_message_behind_a_running_turn_does_not_run_twice(
    tmp_path, monkeypatch
) -> None:
    """The checkpoint waits on the running turn; the later, answered message is kept by id."""
    monkeypatch.setattr(_ILink, "script", _SLOW_THEN_OTHER)
    _, turns1 = _life(str(tmp_path), monkeypatch, slow="slow job", saved=("", [_h("2")]))
    assert turns1 == ["slow job", "what time is it"]

    # iLink redelivers both from the checkpoint: only the unfinished one runs.
    sent2, turns2 = _life(str(tmp_path), monkeypatch, saved=("c2", []))
    assert sent2[:3] == ["", "c1", "c2"]
    assert turns2 == ["slow job"]


def test_a_saved_answered_id_has_a_fixed_length_however_long_the_envelope_id(
    tmp_path, monkeypatch
) -> None:
    """The envelope's id has no length limit; the checkpoint keeps 16 hex characters of it."""
    long_id = "m" * 10_000
    other = _msg(0, "what time is it", sender="userB")
    other.pop("message_id")
    other["msg_id"] = long_id
    monkeypatch.setattr(
        _ILink, "script", {"": ([_msg(1, "slow job")], "c1"), "c1": ([other], "c2")}
    )
    _life(str(tmp_path), monkeypatch, slow="slow job", saved=("", [_h(long_id)]))
    (path,) = (tmp_path / "routing").glob("*.sync.json")
    assert long_id not in path.read_text(encoding="utf-8")
    assert all(len(i) == 16 for i in client_mod.SyncCursorStore(str(tmp_path)).load("acct1")[1])

    # The redelivered message still matches its saved hash and does not run again.
    _, turns = _life(str(tmp_path), monkeypatch, slow="slow job", until=lambda t: "slow job" in t)
    assert turns == ["slow job"]


def test_answered_ids_stay_saved_until_the_checkpoint_passes_them(tmp_path, monkeypatch) -> None:
    """A second crash, before the replayed turn finishes, still skips the answered message."""
    monkeypatch.setattr(_ILink, "script", _SLOW_THEN_OTHER)
    _life(str(tmp_path), monkeypatch, slow="slow job", saved=("", [_h("2")]))
    _, turns = _life(str(tmp_path), monkeypatch, slow="slow job", until=lambda t: "slow job" in t)
    assert turns == ["slow job"]
    assert client_mod.SyncCursorStore(str(tmp_path)).load("acct1") == ("", [_h("2")])


def test_restored_answered_ids_outlive_an_earlier_replayed_batch(tmp_path, monkeypatch) -> None:
    """The replay redelivers A, B, then C, and C was answered before the restart.

    A finishes while B still runs: the checkpoint moves past A but must keep C's
    id, so a second restart from there still skips C.
    """
    client_mod.SyncCursorStore(str(tmp_path)).save("acct1", "", [_h("3")])
    monkeypatch.setattr(
        _ILink,
        "script",
        {
            "": ([_msg(1, "quick")], "c1"),
            "c1": ([_msg(2, "slow job")], "c2"),
            "c2": ([_msg(3, "already answered")], "c3"),
        },
    )
    _, turns1 = _life(str(tmp_path), monkeypatch, slow="slow job", saved=("c1", [_h("3")]))
    assert turns1 == ["quick", "slow job"]

    # Second restart: B and C come back; only the unfinished B runs.
    _, turns2 = _life(str(tmp_path), monkeypatch, saved=("c3", []))
    assert turns2 == ["slow job"]


def test_a_timed_out_first_poll_keeps_the_restored_answered_ids(tmp_path, monkeypatch) -> None:
    """A poll with no server answer returns the same cursor; it must not drop the saved ids."""
    client_mod.SyncCursorStore(str(tmp_path)).save("acct1", "", ["2"])
    monkeypatch.setattr(_ILink, "script", {})
    monkeypatch.setattr(_ILink, "timeouts", 3)
    sent, turns = _life(str(tmp_path), monkeypatch)
    assert sent[:3] == ["", "", ""]
    assert turns == []
    assert client_mod.SyncCursorStore(str(tmp_path)).load("acct1") == ("", ["2"])


def _recorded_life(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    script: dict[str, tuple[list[dict], str]],
    handler: Callable[[Any, Any, dict[str, asyncio.Event]], Any],
    final: tuple[str, list[str]],
) -> list[tuple[str, list[str]]]:
    """Run one life with *handler* as the dispatch; return every checkpoint written.

    The life ends once the checkpoint on disk reads *final*, under a deadline, so
    a hang (two dispatches waiting on each other) fails instead of blocking.
    """
    monkeypatch.setattr(_ILink, "script", script)
    writes: list[tuple[str, list[str]]] = []
    real_save = client_mod.SyncCursorStore.save

    def save(self: Any, account_id: str, cursor: str, answered: Any = ()) -> bool:
        writes.append((cursor, list(answered)))
        return real_save(self, account_id, cursor, answered)

    monkeypatch.setattr(client_mod.SyncCursorStore, "save", save)
    gates: dict[str, asyncio.Event] = {}

    async def handle_message(self: Any, msg: Any) -> None:
        await handler(self, msg, gates)

    monkeypatch.setattr(WeixinDispatcher, "handle_message", handle_message)
    monkeypatch.setattr(gw, "WeixinClient", _ILink)
    monkeypatch.setattr(gw, "_resolve_proxy", lambda: None)
    orch = SimpleNamespace(
        _weixin_enabled=True,
        _weixin_token="tok",
        _weixin_account_id="acct1",
        _weixin_home=str(tmp_path),
        _weixin_allowed_user_ids=["userA"],
        _approval_mode="auto",
        _cfg=_cfg(),
        sessions=_Sessions(),
        ctx_builder=object(),
        dashboard_state=None,
    )
    store = client_mod.SyncCursorStore(str(tmp_path))

    async def run() -> None:
        for name in ("first", "second"):
            gates[name] = asyncio.Event()
        client = await gw.maybe_start_weixin(orch)
        assert client is not None
        await await_until(client.polled, what="the polls")

        try:
            await async_wait_until(
                lambda: store.load("acct1") == final, off_loop=True, describe=lambda: final
            )
        finally:
            await client.close()

    asyncio.run(run())
    return writes


def test_two_dispatches_of_one_session_that_return_in_turn_do_not_wait_on_each_other(
    tmp_path, monkeypatch
) -> None:
    """Each waits only on dispatches still inside the dispatcher, so both finish."""

    async def handler(self: Any, msg: Any, gates: dict[str, asyncio.Event]) -> None:
        if msg.text == "one":
            await gates["first"].wait()  # returns while "two" is still running
            gates["second"].set()
        else:
            gates["first"].set()
            await gates["second"].wait()  # returns after "one" did, and while it waits

    writes = _recorded_life(
        tmp_path,
        monkeypatch,
        {"": ([_msg(1, "one")], "c1"), "c1": ([_msg(2, "two")], "c2")},
        handler,
        final=("c2", []),
    )
    assert writes[-1] == ("c2", [])


_SLOW_THEN_THREE = {
    "": ([_msg(1, "slow job")], "c1"),
    "c1": ([_msg(2, "two", sender="userB")], "c2"),
    "c2": ([_msg(3, "three", sender="userB")], "c3"),
    "c3": ([_msg(4, "four", sender="userB")], "c4"),
}


def test_restored_ids_near_the_cap_never_push_a_running_turn_past(tmp_path, monkeypatch) -> None:
    """The cap evicts the last run's settled ids first, never this run's slow turn."""
    from kiro_crew.weixin import transport as transport_mod

    monkeypatch.setattr(transport_mod, "SYNC_ANSWERED_IDS_CAP", 3, raising=False)
    restored = [_h("91"), _h("92"), _h("93")]
    client_mod.SyncCursorStore(str(tmp_path)).save("acct1", "", restored)
    monkeypatch.setattr(
        _ILink,
        "script",
        {
            "": ([_msg(1, "slow job")], "c1"),
            "c1": ([_msg(2, "two", sender="userB")], "c2"),
        },
    )
    _, turns = _life(
        str(tmp_path), monkeypatch, slow="slow job", saved=("", [_h("92"), _h("93"), _h("2")])
    )
    assert turns == ["slow job", "two"]

    # A crash now brings the slow turn back; the answered one is skipped.
    _, turns2 = _life(str(tmp_path), monkeypatch, saved=("c2", []))
    assert turns2 == ["slow job"]


def test_a_transport_without_a_store_keeps_no_batches(tmp_path) -> None:
    from test_weixin import _make

    t, client, _ = _make(tmp_path)
    client._handler_tasks = set()  # type: ignore[attr-defined]
    polls = [0]

    async def poll(buf: str) -> dict:
        polls[0] += 1
        if polls[0] > 20:
            t._running = False
        return {"ret": 0, "msgs": [], "get_updates_buf": f"c{polls[0]}"}

    client.get_updates = poll  # type: ignore[attr-defined]
    t._running = True
    asyncio.run(t._poll_forever())
    assert t._batches == []


def test_the_checkpoint_lives_in_the_sandbox_masked_routing_folder() -> None:
    """The agent cannot see, delete or rewrite it, so it cannot make the gateway replay."""
    from kiro_crew.config.paths import data_home
    from kiro_crew.sandbox_leaves import _CREW_HIDDEN_LEAVES
    from kiro_crew.security import is_sensitive_path

    home = data_home()
    store = client_mod.SyncCursorStore(str(home))
    assert store.save("acct1", "c9") is True
    (path,) = (home / "routing").glob("weixin-acct1.sync.json")
    assert path.parent.relative_to(home).parts == ("routing",)
    assert "routing" in _CREW_HIDDEN_LEAVES
    # Through the real predicates, and for a temp sibling too: the folder is fenced,
    # not just the file name.
    assert is_sensitive_path(str(path))
    assert is_sensitive_path(str(path.parent / "tmpAB12cdEF.tmp"))


def test_the_cursor_file_is_owner_only(tmp_path) -> None:
    store = client_mod.SyncCursorStore(str(tmp_path))
    # Building the store touches no disk; the first save creates the folder.
    assert not (tmp_path / "routing").exists()
    assert store.load("acct1") == ("", [])
    assert store.save("acct1", "c9", ["7"]) is True
    (path,) = (tmp_path / "routing").glob("*.sync.json")
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "get_updates_buf": "c9",
        "answered_ids": ["7"],
    }
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


@pytest.mark.parametrize(
    "content", ["not json", "[1]", '{"get_updates_buf": 5}', '{"answered_ids": "x"}']
)
def test_an_unreadable_cursor_file_starts_from_an_empty_cursor(tmp_path, content) -> None:
    store = client_mod.SyncCursorStore(str(tmp_path))
    store.save("acct1", "c1")
    (path,) = (tmp_path / "routing").glob("*.sync.json")
    path.write_text(content, encoding="utf-8")
    assert store.load("acct1") == ("", [])


def test_a_failed_save_is_retried_on_the_next_poll_with_the_same_cursor(
    tmp_path, monkeypatch
) -> None:
    real_write = client_mod.atomic_write
    calls: list[str] = []

    def full_once(*a: Any, **k: Any) -> None:
        calls.append("write")
        if len(calls) == 1:
            raise OSError("disk full")
        real_write(*a, **k)

    monkeypatch.setattr(client_mod, "atomic_write", full_once)
    sent, turns = _life(str(tmp_path), monkeypatch, saved=("c1", []))
    assert sent[:3] == ["", "c1", "c1"]
    assert turns == ["rename report.txt"]
    # A later commit with the same cursor retries the failed write.
    assert len(calls) >= 2
    assert _cursor(tmp_path) == "c1"


def test_the_cursor_is_saved_only_after_the_batch_reached_dispatch(tmp_path, monkeypatch) -> None:
    events: list[str] = []
    real_receive = WeixinTransport.receive
    real_save = client_mod.SyncCursorStore.save

    async def receive(self: Any, raw: Any, **kw: Any) -> None:
        events.append("receive")
        await real_receive(self, raw, **kw)

    def save(self: Any, account_id: str, cursor: str, *a: Any) -> bool:
        events.append(f"save {cursor}")
        return real_save(self, account_id, cursor, *a)

    monkeypatch.setattr(WeixinTransport, "receive", receive)
    monkeypatch.setattr(client_mod.SyncCursorStore, "save", save)
    _life(str(tmp_path), monkeypatch, saved=("c1", []))
    assert events[:2] == ["receive", "save c1"]


def test_the_saved_cursor_is_read_off_the_event_loop(tmp_path, monkeypatch) -> None:
    client_mod.SyncCursorStore(str(tmp_path)).save("acct1", "c1")
    threads: list[threading.Thread] = []
    real_load = client_mod.SyncCursorStore.load

    def load(self: Any, account_id: str) -> tuple[str, list[str]]:
        threads.append(threading.current_thread())
        return real_load(self, account_id)

    monkeypatch.setattr(client_mod.SyncCursorStore, "load", load)
    sent, _ = _life(str(tmp_path), monkeypatch)
    assert sent[0] == "c1"
    assert threads and threading.main_thread() not in threads


@pytest.mark.parametrize(
    "account_id",
    [
        "../outside",
        "../../outside",
        "/abs/outside",
        "sub/outside",
        "sub\\outside",
        "C:outside",
        "..",
    ],
)
def test_an_account_id_cannot_place_the_cursor_file_outside_its_folder(
    tmp_path, account_id
) -> None:
    home = tmp_path / "home"
    store = client_mod.SyncCursorStore(str(home))
    store.save(account_id, "c1")
    folder = (home / "routing").resolve()
    written = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert all(p.resolve().parent == folder for p in written), written
    assert len(written) <= 1


def test_an_ordinary_ilink_account_id_round_trips(tmp_path) -> None:
    store = client_mod.SyncCursorStore(str(tmp_path))
    assert store.save("0a1b2c@im.bot", "c7") is True
    assert client_mod.SyncCursorStore(str(tmp_path)).load("0a1b2c@im.bot") == ("c7", [])


def test_an_empty_account_id_saves_nothing(tmp_path) -> None:
    store = client_mod.SyncCursorStore(str(tmp_path))
    assert store.save("", "c1") is False
    assert store.load("") == ("", [])
    assert not any(p.is_file() for p in tmp_path.rglob("*"))


def test_the_cursor_write_is_locked_to_the_owner_before_it_lands(tmp_path, monkeypatch) -> None:
    from kiro_crew import platform_compat

    locked: list[Path] = []
    real = platform_compat.restrict_to_owner

    def record(path: Any, *a: Any, **k: Any) -> Any:
        locked.append(Path(path))
        return real(path, *a, **k)

    monkeypatch.setattr(platform_compat, "restrict_to_owner", record)
    assert client_mod.SyncCursorStore(str(tmp_path)).save("acct1", "c1") is True
    folder = tmp_path / "routing"
    # The staged temp file, in the same folder, is locked down; it is not the final name.
    assert locked and all(p.parent == folder for p in locked)
    assert list(folder.glob("*.sync.json"))


#: The session a unified-scope DM bucket shares with every channel (here, a
#: Telegram turn is running on it).
_SHARED = "unified:shared-agent"


def _steer_life(
    home: str,
    monkeypatch: pytest.MonkeyPatch,
    sessions: _Sessions,
    *,
    until: Callable[[list[tuple[str, list[str], bool]]], bool],
) -> list[tuple[str, list[str], bool]]:
    """One life where message 1 is steered into *_SHARED*; returns the writes.

    Each write records ``(cursor, answered ids, whether _SHARED was busy)``. The
    life ends, under a deadline, once *until* holds.
    """
    monkeypatch.setattr(_ILink, "script", {"": ([_msg(1, "also do this")], "c1")})
    writes: list[tuple[str, list[str], bool]] = []
    real_save = client_mod.SyncCursorStore.save

    def save(self: Any, account_id: str, cursor: str, answered: Any = ()) -> bool:
        writes.append((cursor, list(answered), _SHARED in sessions.busy))
        return real_save(self, account_id, cursor, answered)

    async def handle_message(self: Any, msg: Any) -> str:
        return _SHARED  # the dispatcher folded it into the running turn

    monkeypatch.setattr(client_mod.SyncCursorStore, "save", save)
    monkeypatch.setattr(WeixinDispatcher, "handle_message", handle_message)
    monkeypatch.setattr(gw, "WeixinClient", _ILink)
    monkeypatch.setattr(gw, "_resolve_proxy", lambda: None)
    orch = SimpleNamespace(
        _weixin_enabled=True,
        _weixin_token="tok",
        _weixin_account_id="acct1",
        _weixin_home=home,
        _weixin_allowed_user_ids=["userA"],
        _approval_mode="auto",
        _cfg=_cfg("unified"),
        sessions=sessions,
        ctx_builder=object(),
        dashboard_state=None,
    )

    async def run() -> None:
        client = await gw.maybe_start_weixin(orch)
        assert client is not None
        await await_until(client.polled, what="the polls")

        try:
            await async_wait_until(lambda: until(writes), describe=lambda: writes)
        finally:
            await client.close()

    asyncio.run(run())
    return writes


def test_a_poll_error_on_the_saved_cursor_keeps_it_and_backs_off(tmp_path, monkeypatch) -> None:
    """iLink has no documented "bad cursor" code, so an error never drops the saved cursor.

    Tencent's own client (``@tencent-weixin/openclaw-weixin``, ``src/monitor/monitor.ts``)
    resumes from its saved ``get_updates_buf`` the same way and only backs off on an
    error. Dropping the cursor would replay recent messages, the bug this fixes.
    """
    from kiro_crew.weixin import transport as transport_mod

    monkeypatch.setattr(transport_mod, "RETRY_DELAY_SECONDS", 0)
    monkeypatch.setattr(_ILink, "rejects", frozenset({"saved"}))
    client_mod.SyncCursorStore(str(tmp_path)).save("acct1", "saved")
    sent, turns = _life(str(tmp_path), monkeypatch)
    assert sent[:3] == ["saved", "saved", "saved"]
    assert "" not in sent
    assert turns == []
    assert _cursor(tmp_path) == "saved"


def test_a_follow_up_steered_into_another_channels_turn_survives_a_crash(
    tmp_path, monkeypatch
) -> None:
    """Under unified DMs a WeChat message can be folded into a Telegram turn.

    No WeChat dispatch runs then, so only the shared session says the turn is
    live. The crash comes while it is: the message must not be saved as
    answered, and the next start must fetch it again.
    """
    sessions = _Sessions()
    sessions.busy.add(_SHARED)
    # Ends once the transport asked about the session, or (the bug) once it wrote.
    writes = _steer_life(
        str(tmp_path), monkeypatch, sessions, until=lambda w: bool(w) or _SHARED in sessions.asked
    )
    assert not any(busy for _, _, busy in writes), writes
    assert client_mod.SyncCursorStore(str(tmp_path)).load("acct1") == ("", [])

    # Next start, the other channel's turn is over: the message comes back and finishes.
    sessions = _Sessions()
    writes = _steer_life(
        str(tmp_path), monkeypatch, sessions, until=lambda w: ("c1", [], False) in w
    )
    assert writes[-1] == ("c1", [], False)


def _dispatch_life(
    home: str,
    monkeypatch: pytest.MonkeyPatch,
    handle: Callable[[Any], Any],
    *,
    done: Callable[[], bool],
) -> None:
    """One life whose dispatch is *handle(msg)*; ends once *done()*, under a deadline.

    The close at the end cancels the poll and every dispatch still waiting, so a
    wait that outlived shutdown would hang here and fail the deadline.
    """

    async def handle_message(self: Any, msg: Any) -> Any:
        return await handle(msg)

    monkeypatch.setattr(WeixinDispatcher, "handle_message", handle_message)
    monkeypatch.setattr(gw, "WeixinClient", _ILink)
    monkeypatch.setattr(gw, "_resolve_proxy", lambda: None)
    orch = SimpleNamespace(
        _weixin_enabled=True,
        _weixin_token="tok",
        _weixin_account_id="acct1",
        _weixin_home=home,
        _weixin_allowed_user_ids=["userA", "userB"],
        _approval_mode="auto",
        _cfg=_cfg(),
        sessions=_Sessions(),
        ctx_builder=object(),
        dashboard_state=None,
    )

    async def run() -> None:
        client = await gw.maybe_start_weixin(orch)
        assert client is not None

        try:
            await async_wait_until(done, off_loop=True, describe=lambda: "done()")
        finally:
            # Bounded: a wait that outlived shutdown fails here by name.
            await await_until(asyncio.ensure_future(client.close()), what="the shutdown")

    asyncio.run(run())


class _BusyFor(_Sessions):
    """A session that stays busy for the first *asks* ``is_busy`` checks, then is idle."""

    def __init__(self, asks: int) -> None:
        super().__init__()
        self.asks = asks

    def is_busy(self, key: str) -> bool:
        busy = super().is_busy(key)
        if len(self.asked) > self.asks:
            self.busy.discard(key)
        return busy


def test_a_steered_message_waits_for_its_turn_with_no_timeout(tmp_path, monkeypatch) -> None:
    """The turn it was folded into is in flight: no timeout spools or passes it early."""
    from kiro_crew.weixin import transport as transport_mod

    # The old bounded wait would give up at once; the poll interval costs no time.
    monkeypatch.setattr(transport_mod, "STEER_WAIT_TIMEOUT_SECS", 0, raising=False)
    monkeypatch.setattr(transport_mod, "STEER_WAIT_POLL_SECS", 0)
    spool = _spool(monkeypatch)
    sessions = _BusyFor(asks=20)
    sessions.busy.add(_SHARED)
    writes = _steer_life(
        str(tmp_path), monkeypatch, sessions, until=lambda w: ("c1", [], False) in w
    )
    assert spool.texts == []
    # Nothing passed the message while its turn ran.
    assert not [w for w in writes if w[2]], writes
    assert len(sessions.asked) > 20


def test_a_refused_dispatch_is_retried_with_its_original_text_until_handled(
    tmp_path, monkeypatch, caplog
) -> None:
    """Refused at shutdown with no spool entry, the message is dispatched again, never spooled."""
    from kiro_crew.weixin import transport as transport_mod

    monkeypatch.setattr(transport_mod, "REFUSED_RETRY_FIRST_SECS", 0, raising=False)
    spool = _spool(monkeypatch)
    seen: list[str] = []

    async def handle(msg: Any) -> Any:
        seen.append(msg.text)
        msg.text = "ingested /tmp/kc-att/gone.jpg"  # what ingestion does to the message
        return False if len(seen) < 3 else None

    store = client_mod.SyncCursorStore(str(tmp_path))
    with caplog.at_level(logging.WARNING, logger="kiro_crew.weixin.transport"):
        _dispatch_life(
            str(tmp_path), monkeypatch, handle, done=lambda: store.load("acct1") == ("c1", [])
        )
    assert seen == ["rename report.txt"] * 3
    assert spool.texts == []
    assert caplog.text.count("still refused") == 1


def test_a_refused_dispatch_retry_ends_on_shutdown_and_is_never_passed(
    tmp_path, monkeypatch
) -> None:
    from kiro_crew.weixin import transport as transport_mod

    monkeypatch.setattr(transport_mod, "REFUSED_RETRY_FIRST_SECS", 0, raising=False)
    spool = _spool(monkeypatch)
    calls: list[int] = []

    async def handle(msg: Any) -> Any:
        calls.append(1)
        return False

    _dispatch_life(str(tmp_path), monkeypatch, handle, done=lambda: len(calls) >= 3)
    assert spool.texts == []
    assert client_mod.SyncCursorStore(str(tmp_path)).load("acct1") == ("", [])


def test_at_the_id_cap_polling_continues_so_a_stop_can_reach_the_turn(
    tmp_path, monkeypatch, caplog
) -> None:
    """Past the cap polling never pauses (a /stop must reach a long turn).

    The oldest answered ids are forgotten instead, a possible repeat after a
    restart; the slow turn is never passed, so no message is lost.
    """
    from kiro_crew.weixin import transport as transport_mod

    monkeypatch.setattr(transport_mod, "SYNC_ANSWERED_IDS_CAP", 2, raising=False)
    monkeypatch.setattr(_ILink, "script", _SLOW_THEN_THREE)
    monkeypatch.setattr(_ILink, "polls_needed", 1)
    turns: list[str] = []

    async def handle(msg: Any) -> Any:
        turns.append(msg.text)
        if msg.text == "slow job":
            await asyncio.Event().wait()

    store = client_mod.SyncCursorStore(str(tmp_path))
    with caplog.at_level(logging.WARNING, logger="kiro_crew.weixin.transport"):
        _dispatch_life(
            str(tmp_path),
            monkeypatch,
            handle,
            done=lambda: store.load("acct1") == ("", [_h("3"), _h("4")]),
        )
    assert turns == ["slow job", "two", "three", "four"]
    assert "forgetting the oldest 1" in caplog.text
    assert "pausing polling" not in caplog.text


def test_a_stop_behind_a_running_turn_comes_back_with_it_after_a_crash(
    tmp_path, monkeypatch
) -> None:
    """A /stop acts on the earlier prompt, so it is never saved as answered.

    Were it saved, a crash would bring the stopped prompt back and skip the /stop.
    """
    monkeypatch.setattr(
        _ILink,
        "script",
        {
            "": ([_msg(1, "slow job")], "c1"),
            "c1": ([_msg(2, "/stop")], "c2"),
            "c2": ([_msg(3, "what time is it", sender="userB")], "c3"),
        },
    )
    _, turns1 = _life(str(tmp_path), monkeypatch, slow="slow job", saved=("", [_h("3")]))
    assert turns1 == ["slow job", "/stop", "what time is it"]

    _, turns2 = _life(str(tmp_path), monkeypatch, until=lambda t: len(t) >= 2)
    assert turns2 == ["slow job", "/stop"]


def test_a_stop_from_a_sender_with_nothing_unfinished_is_saved_as_answered(
    tmp_path, monkeypatch
) -> None:
    """Another sender's running turn does not make a /stop replay after a crash."""
    monkeypatch.setattr(
        _ILink,
        "script",
        {
            "": ([_msg(1, "slow job", sender="userB")], "c1"),
            "c1": ([_msg(2, "/stop")], "c2"),
            "c2": ([_msg(3, "hello")], "c3"),
        },
    )
    _, turns1 = _life(str(tmp_path), monkeypatch, slow="slow job", saved=("", [_h("2"), _h("3")]))
    assert turns1 == ["slow job", "/stop", "hello"]

    _, turns2 = _life(str(tmp_path), monkeypatch, saved=("c3", []))
    assert turns2 == ["slow job"]


def test_a_new_is_saved_when_only_its_senders_later_message_is_unfinished(
    tmp_path, monkeypatch
) -> None:
    """Messages after a /new do not hold it back: a restart must not reset the chat again."""
    monkeypatch.setattr(
        _ILink,
        "script",
        {
            "": ([_msg(1, "slow job", sender="userB")], "c1"),
            "c1": ([_msg(2, "/new"), _msg(3, "hello")], "c2"),
        },
    )

    _, turns1 = _life(str(tmp_path), monkeypatch, slow="slow job", saved=("", [_h("2"), _h("3")]))
    assert turns1 == ["slow job", "/new", "hello"]

    _, turns2 = _life(str(tmp_path), monkeypatch, saved=("c2", []))
    assert turns2 == ["slow job"]


def test_a_stop_in_the_same_poll_as_its_prompt_is_not_saved(tmp_path, monkeypatch) -> None:
    """The batch is checked before it is registered, so the stop comes back with its prompt."""
    monkeypatch.setattr(_ILink, "script", {"": ([_msg(1, "slow job"), _msg(2, "/stop")], "c1")})
    _, turns1 = _life(str(tmp_path), monkeypatch, slow="slow job", until=lambda t: len(t) >= 2)
    assert turns1 == ["slow job", "/stop"]
    assert client_mod.SyncCursorStore(str(tmp_path)).load("acct1") == ("", [])

    _, turns2 = _life(str(tmp_path), monkeypatch, until=lambda t: len(t) >= 2)
    assert turns2 == ["slow job", "/stop"]


def test_follow_ups_steered_into_one_session_share_one_waiter_and_end_their_tasks(
    tmp_path, monkeypatch
) -> None:
    """Tasks and timer work grow with running sessions, not with follow-ups steered into them."""
    from test_weixin import _make

    from kiro_crew.weixin import transport as transport_mod

    monkeypatch.setattr(transport_mod, "STEER_WAIT_POLL_SECS", 0)
    idle = threading.Event()
    t, client, _ = _make(tmp_path, session_busy=lambda key: not idle.is_set())
    client._handler_tasks = set()  # type: ignore[attr-defined]

    async def steer(msg: Any) -> str:
        return _SHARED

    t._dispatch = steer
    batch = transport_mod._Batch("c1")

    async def run() -> None:
        for n in range(5):
            await t.receive(_msg(n + 1, f"also {n}"), background=True, batch=batch)
        await async_wait_until(
            lambda: len(t._dispatch_tasks) == 1, describe=lambda: len(t._dispatch_tasks)
        )
        assert len(t._idle_waiters) == 1
        assert len(batch.pending) == 1
        assert batch.answered == []
        idle.set()
        await async_wait_until(lambda: not batch.pending, describe=lambda: batch)

    asyncio.run(run())
    assert sorted(batch.answered) == sorted(_h(str(n + 1)) for n in range(5))
    assert not batch.senders
    assert t._idle_waiters == {} and t._idle_entries == {}


def test_forgetting_restored_ids_at_the_cap_is_warned(tmp_path, monkeypatch, caplog) -> None:
    from kiro_crew.weixin import transport as transport_mod

    monkeypatch.setattr(transport_mod, "SYNC_ANSWERED_IDS_CAP", 3, raising=False)
    client_mod.SyncCursorStore(str(tmp_path)).save("acct1", "", [_h("91"), _h("92"), _h("93")])
    monkeypatch.setattr(
        _ILink,
        "script",
        {
            "": ([_msg(1, "slow job")], "c1"),
            "c1": ([_msg(2, "two", sender="userB")], "c2"),
        },
    )
    with caplog.at_level(logging.WARNING, logger="kiro_crew.weixin.transport"):
        _life(
            str(tmp_path), monkeypatch, slow="slow job", saved=("", [_h("92"), _h("93"), _h("2")])
        )
    assert "forgetting the oldest 1 restored ids" in caplog.text


def test_a_refused_dispatch_is_not_retried_after_access_is_revoked(tmp_path, monkeypatch) -> None:
    """The retry rechecks authorization: a sender revoked while it waited is not dispatched."""
    from kiro_crew.weixin import transport as transport_mod

    monkeypatch.setattr(transport_mod, "REFUSED_RETRY_FIRST_SECS", 0, raising=False)
    calls: list[int] = []
    real_authorize = WeixinTransport.authorize
    checks: list[int] = []

    def authorize(self: Any, msg: Any) -> bool:
        checks.append(1)
        return len(checks) == 1 and real_authorize(self, msg)  # revoked after intake

    monkeypatch.setattr(WeixinTransport, "authorize", authorize)

    async def handle(msg: Any) -> Any:
        calls.append(1)
        return False

    store = client_mod.SyncCursorStore(str(tmp_path))
    _dispatch_life(
        str(tmp_path), monkeypatch, handle, done=lambda: store.load("acct1") == ("c1", [])
    )
    assert calls == [1]
