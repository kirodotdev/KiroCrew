"""Each Bot made before ``bot_id`` gets one at the gateway start, not at its first subscribe.

``bot_id.give_each_bot_one`` is the start pass (``start_around_tabs``); it writes through the
same writer as the first subscribe (``bot_id._write_missing``).
"""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_bot_id import _FORM, ABSENT, _app, _owner_caller, _reload, _set_bot_id, _stored
from test_member_memory_adopt import _create

from kiro_crew.channel_host import bot_id as bot_id_mod
from kiro_crew.channel_host.bot_id import caller_owner, current_owner, give_each_bot_one
from kiro_crew.channel_host.bot_inbox import address_of

__all__ = ["_owner_caller"]  # the autouse fixture of test_bot_id, bound here too

_LOGGER = "kiro_crew.channel_host.bot_id"


async def _bots(*names: str) -> dict[str, str]:
    """Create each Bot and take its ``bot_id`` away, as a Bot made before ``bot_id`` has
    none: its ``member_id`` (its address slug), by name. The seeded default Bot, which
    carries none either, gets its own first, so only these are missing one."""
    made: dict[str, str] = {}
    async with TestClient(TestServer(_app())) as client:
        for name in names:
            made[name] = (await (await _create(client, name)).json())["member_id"]
    _reload()
    give_each_bot_one(lambda: set())
    for name in names:
        _set_bot_id(name, ABSENT)
    return made


def _count_writes(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Count the config writes the ``bot_id`` writer makes (a mutate that returns None
    writes nothing, so it is not counted)."""
    from kiro_crew.config import loader

    real = loader.update_config_locked
    writes: list[int] = []

    def counted(*args: Any, mutate: Any, **kwargs: Any) -> Any:
        def mutate_and_count(data: dict) -> Any:
            out = mutate(data)
            if out is not None:
                writes.append(1)
            return out

        return real(*args, mutate=mutate_and_count, **kwargs)

    monkeypatch.setattr(loader, "update_config_locked", counted)
    return writes


def _said(caplog: pytest.LogCaptureFixture, words: str) -> int:
    return sum(words in r.getMessage() for r in caplog.records if r.name == _LOGGER)


@pytest.mark.asyncio
async def test_every_bot_without_one_gets_one_in_one_write_and_a_second_start_writes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made = await _bots("reviewer", "scout")
    async with TestClient(TestServer(_app())) as client:
        await _create(client, "keeper")
    _reload()
    kept = _stored("keeper")
    writes = _count_writes(monkeypatch)

    given = give_each_bot_one(lambda: set())

    assert writes == [1]
    assert set(given) == set(made.values())
    assert len(set(given.values())) == 2 and all(_FORM.fullmatch(v) for v in given.values())
    assert {_stored("reviewer"), _stored("scout")} == set(given.values())
    assert _stored("keeper") == kept  # one it had is left as it is
    _reload()
    assert current_owner(made["reviewer"]) == _stored("reviewer")

    # The next start finds none missing: no write, and the rows are not read.
    def not_read() -> set[str]:
        raise AssertionError("no Bot is missing one, so the rows are not read")

    assert give_each_bot_one(not_read) == {}
    assert writes == [1]


@pytest.mark.asyncio
async def test_the_first_subscribe_then_answers_what_the_start_wrote() -> None:
    made = await _bots("reviewer")
    given = give_each_bot_one(lambda: set())
    _reload()
    address = address_of(made["reviewer"])
    assert await caller_owner(address) == given[made["reviewer"]]
    assert await caller_owner(address, subscribing=True) == given[made["reviewer"]]
    assert _stored("reviewer") == given[made["reviewer"]]


@pytest.mark.asyncio
async def test_a_bot_whose_lost_id_owns_rows_is_left_alone_at_every_start_and_logged_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    made = await _bots("reviewer", "scout")
    held = {address_of(made["reviewer"])}
    with caplog.at_level("WARNING", logger=_LOGGER):
        first = give_each_bot_one(lambda: held)
        _reload()
        for _ in range(3):
            assert give_each_bot_one(lambda: held) == {}
            _reload()
    assert set(first) == {made["scout"]}
    assert _stored("reviewer") is ABSENT
    assert _said(caplog, "no bot_id but owns subscriptions") == 1
    assert current_owner(made["reviewer"]) is None  # its rows wait, as before


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["not-an-id", "shared"])
async def test_a_bot_id_that_cannot_be_read_or_is_shared_is_never_written_over(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    made = await _bots("reviewer", "scout")
    if value == "shared":
        one = bot_id_mod.new_bot_id()
        _set_bot_id("reviewer", one)
        _set_bot_id("scout", one)
    else:
        _set_bot_id("reviewer", value)
        _set_bot_id("scout", value)
    before = (_stored("reviewer"), _stored("scout"))
    writes = _count_writes(monkeypatch)
    assert give_each_bot_one(lambda: set()) == {}
    assert writes == []
    assert (_stored("reviewer"), _stored("scout")) == before
    _reload()
    assert current_owner(made["reviewer"]) is None


@pytest.mark.asyncio
async def test_a_failed_write_keeps_the_bots_as_today_is_logged_once_and_tried_again(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from kiro_crew.config import loader

    made = await _bots("reviewer", "scout")
    real = loader.update_config_locked

    def refused(*args: Any, **kwargs: Any) -> Any:
        raise PermissionError("config.json is read-only")

    monkeypatch.setattr(loader, "update_config_locked", refused)
    with caplog.at_level("WARNING", logger=_LOGGER):
        for _ in range(3):
            assert give_each_bot_one(lambda: set()) == {}
    assert _said(caplog, "could not be saved") == 2  # once per Bot, not per start
    assert sum(bool(r.exc_info) for r in caplog.records if r.name == _LOGGER) == 1
    assert _stored("reviewer") is ABSENT and _stored("scout") is ABSENT
    assert current_owner(made["reviewer"]) is None  # as before the start pass

    monkeypatch.setattr(loader, "update_config_locked", real)
    given = give_each_bot_one(lambda: set())
    assert set(given) == set(made.values())


@pytest.mark.asyncio
async def test_rows_that_cannot_be_read_write_nothing(caplog: pytest.LogCaptureFixture) -> None:
    await _bots("reviewer")

    def unreadable() -> set[str]:
        raise OSError("locked")

    with caplog.at_level("WARNING", logger=_LOGGER):
        assert give_each_bot_one(unreadable) == {}
    assert _stored("reviewer") is ABSENT
    assert _said(caplog, "could not be read") == 1


@pytest.mark.asyncio
async def test_an_edit_saved_at_the_same_moment_is_kept_and_an_id_written_since_is_not_replaced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The write reads the file inside its lock: an edit that landed after the start read
    the config stays, and a Bot given a ``bot_id`` since (its first subscribe) keeps it."""
    from kiro_crew.config import loader

    made = await _bots("reviewer", "scout")
    real = loader.update_config_locked
    theirs = bot_id_mod.new_bot_id()

    def edit_lands_first(*args: Any, **kwargs: Any) -> Any:
        def edit(data: dict) -> dict:
            data["agents"]["scout"]["description"] = "saved at the same moment"
            data["agents"]["reviewer"]["bot_id"] = theirs
            return data

        real(mutate=edit)
        return real(*args, **kwargs)

    monkeypatch.setattr(loader, "update_config_locked", edit_lands_first)
    given = give_each_bot_one(lambda: set())
    assert set(given) == {made["scout"]}
    assert _stored("reviewer") == theirs
    from kiro_crew.config.loader import config_path

    scout = json.loads(config_path().read_text())["agents"]["scout"]
    assert scout["description"] == "saved at the same moment"
    assert _FORM.fullmatch(scout["bot_id"])


@pytest.mark.asyncio
async def test_the_write_changes_only_the_bot_ids_and_no_applier_acts_on_them() -> None:
    """What the settings watcher sees of the start's write: the ``bot_id`` leaves alone.
    No field there takes a restart, the session factory and a Bot chat's follow read none
    of them, and the appliers that watch ``agents`` are the ones named here (each checks
    its own fields: an approval mode, a harness, a model, a listing switch, a grant)."""
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.schema import requires_restart
    from kiro_crew.dashboard.bot_chat_follow import FIELDS
    from kiro_crew.session_parts.config_apply import _FACTORY_CONFIG_PATHS

    await _bots("reviewer", "scout")
    _reload()
    before = live.watch_document(KiroCrewConfig.load())
    give_each_bot_one(lambda: set())
    _reload()
    after = live.watch_document(KiroCrewConfig.load())

    changed = live.diff_config_docs(before, after)
    assert changed == {"agents.reviewer.bot_id", "agents.scout.bot_id"}
    assert not any(requires_restart(path) for path in changed)
    assert "bot_id" not in FIELDS
    assert not any(path.startswith(_FACTORY_CONFIG_PATHS) for path in changed)
    assert not {path.rsplit(".", 1)[-1] for path in changed} & {"acp_backend", "reasoning_effort"}

    change = live.ConfigChange(old=None, new=KiroCrewConfig.load(), changed=changed)
    assert sorted(s.name for s in _config_watch_subscriptions() if change.touched(*s.prefixes)) == [
        "agent_catalog.config",
        "agents.show_sessions_in_list",
        "bot_chat.follow",
        "crewmate.approval_mode",
        "crewmate.harness_fallback",
        "dashboard.installed_app_crew_api",
        "owner_bot_wakes",
    ]


def _config_watch_subscriptions() -> list[Any]:
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from aiohttp import web

    from kiro_crew.config import live
    from kiro_crew.dashboard.server import _register_config_watch

    app = web.Application()
    state = SimpleNamespace(set_dynamic_cards_enabled=MagicMock())
    try:
        _register_config_watch(app, state, None)
        return list(app["config_watch_subscriptions"])
    finally:
        for sub in app.get("config_watch_subscriptions", ()):
            sub.cancel()
        live.reset_for_tests()


def test_the_owned_addresses_are_the_live_rows_that_have_an_owner(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.resource_event_sink import store_path
    from kiro_crew.events.api import HEALTH_GONE
    from kiro_crew.events.local import LocalEvents

    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    assert bot_id_mod.owned_addresses() == set()  # no store yet

    class _Sent:
        async def send(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("nothing is sent")

    path = store_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    events = LocalEvents(path, _Sent(), clock=time.time)
    source = {"kind": "mcp", "server": "feeds", "event": "news", "arguments": {}}
    for row_id, to, owner in (
        ("row-owned", "bot:aaa", "bot_x"),
        ("row-ended", "bot:bbb", "bot_y"),
        ("row-plain", "bot:ccc", ""),
    ):
        events.put(
            subscription={
                "id": row_id,
                "made_by": f"bot_id:{owner}" if owner else "dashboard:chat-1",
                "to": to,
                "grant": "",
                "source": {**source, **({"owner": owner} if owner else {})},
            }
        )
    events.set_state("row-ended", {}, health=HEALTH_GONE, reason="ended")
    assert bot_id_mod.owned_addresses() == {"bot:aaa"}


@pytest.mark.asyncio
async def test_a_store_this_build_cannot_tell_writes_nothing(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A newer build's events store (after a downgrade) and one whose folder cannot be
    reached are not read as "no rows": no Bot is given an id that start."""
    import sqlite3

    from kiro_crew.dashboard.resource_event_sink import store_path
    from kiro_crew.events.api import Refused
    from kiro_crew.events.local import rows_in

    await _bots("reviewer")
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    path = store_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version=99")
    db.commit()
    db.close()
    with pytest.raises(Refused):
        rows_in(path)
    assert give_each_bot_one(bot_id_mod.owned_addresses) == {}
    assert _stored("reviewer") is ABSENT

    class _Unreachable(type(path)):  # type: ignore[misc,valid-type]
        def stat(self, *args: Any, **kwargs: Any) -> Any:
            raise PermissionError("the folder cannot be entered")

    with pytest.raises(PermissionError):
        rows_in(_Unreachable(path))  # not "no store"
