"""A Telegram list reply that outgrows one message arrives whole, in parts.

``/cron list`` and ``/spawn list`` answer with one row per job or subagent.
Rendered to Telegram HTML each row is about 100 characters, so a list of a few
dozen rows passes the 4,096-unit cap of one message. Sent as one message, the
client's cap cuts its tail, so the last jobs are missing and nothing says so;
the reply goes out in parts instead. The real command handlers send through the real
``TelegramClient`` against a loopback fake of the Bot API, and the test reads the
messages that fake received.
"""

from __future__ import annotations

from types import MethodType, SimpleNamespace
from typing import Any

import pytest
from telegram_wire_helpers import TelegramWire, telegram_wire

from kiro_crew.cron import CronService
from kiro_crew.telegram.client import TELEGRAM_MAX_TEXT
from kiro_crew.telegram.dispatch import commands as tg_commands
from kiro_crew.telegram.transport_dispatch import TelegramDispatcher

CHAT = 7


def _units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _dispatcher(wire: TelegramWire, **services: Any) -> Any:
    """The bound pieces of ``TelegramDispatcher`` the list commands use."""
    me = SimpleNamespace(client=wire.client, **services)
    me._reply = MethodType(TelegramDispatcher._reply, me)
    me._reply_markdown = MethodType(TelegramDispatcher._reply_markdown, me)
    me._rotated_session_key = lambda route: "telegram:7"
    return me


def _texts(wire: TelegramWire) -> list[str]:
    return [str(call.get("text")) for call in wire.messages()]


def _assert_whole_and_in_order(wire: TelegramWire, ids: list[str]) -> None:
    texts = _texts(wire)
    shown = "\n".join(texts)
    assert [i for i in ids if i not in shown] == [], f"{len(texts)} message(s) lost rows"
    assert all(_units(t) <= TELEGRAM_MAX_TEXT for t in texts), [_units(t) for t in texts]
    assert all(t.count("<code>") == t.count("</code>") for t in texts), texts
    assert [shown.index(i) for i in ids] == sorted(shown.index(i) for i in ids)


def _cron_jobs(tmp_path: Any, count: int, text: str) -> tuple[CronService, list[str]]:
    svc = CronService(base_dir=tmp_path)
    jobs = [svc.add_job(f"job{n}", text.format(n=n), cron_expr="*/5 * * * *") for n in range(count)]
    return svc, [job.id for job in jobs]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("count", "text"),
    [
        (45, "Check the nightly build number {n} and report back to me please"),
        (45, "🔔 Remind me about item {n} 📅 and the 🚀 launch review 🎯 with the whole team 🙂"),
        (60, "短い要約を毎朝送ってください、項目 {n} の状況と次の予定もお願いします"),
    ],
    ids=["ascii", "emoji", "cjk"],
)
async def test_a_long_cron_list_arrives_whole(tmp_path, monkeypatch, count, text) -> None:
    svc, ids = _cron_jobs(tmp_path, count, text)
    async with telegram_wire(monkeypatch) as wire:
        me = _dispatcher(wire, cron_service=svc)
        await tg_commands._handle_cron(me, CHAT, "list", caller="1")
        _assert_whole_and_in_order(wire, ids)
        assert len(wire.messages()) >= 2
        assert all(call.get("parse_mode") == "HTML" for call in wire.messages())


@pytest.mark.asyncio
async def test_every_part_of_a_long_list_lands_in_the_commands_forum_topic(
    tmp_path, monkeypatch
) -> None:
    svc, ids = _cron_jobs(tmp_path, 45, "Check the nightly build number {n} and report back")
    async with telegram_wire(monkeypatch) as wire:
        me = _dispatcher(wire, cron_service=svc)
        await tg_commands._handle_cron(me, CHAT, "list", caller="1", thread=42)
        _assert_whole_and_in_order(wire, ids)
        assert len(wire.messages()) >= 2
        assert [call.get("message_thread_id") for call in wire.messages()] == [42] * len(
            wire.messages()
        )


@pytest.mark.asyncio
async def test_a_refused_part_stops_the_rest_of_the_list(tmp_path, monkeypatch) -> None:
    svc, ids = _cron_jobs(tmp_path, 45, "Check the nightly build number {n} and report back")
    async with telegram_wire(monkeypatch) as wire:
        wire.fail("sendMessage", 403, "Forbidden: bot was blocked by the user")
        me = _dispatcher(wire, cron_service=svc)
        await tg_commands._handle_cron(me, CHAT, "list", caller="1")
        texts = _texts(wire)
        assert ids[0] in texts[0]
        assert len(set(texts)) == 1, "only the first part may be sent (and its retry)"


@pytest.mark.asyncio
async def test_an_uncuttable_part_goes_out_as_the_composed_redactor_left_it(
    tmp_path, monkeypatch
) -> None:
    svc, _ = _cron_jobs(tmp_path, 45, "Check the nightly build number {n} and report back")

    def _one_graded_part(text: str, limit: int, redactor: Any) -> list[str]:
        return [text.replace("nightly", "[REDACTED]")]

    monkeypatch.setattr(tg_commands, "_split_markdown_bounded", _one_graded_part)
    async with telegram_wire(monkeypatch) as wire:
        me = _dispatcher(wire, cron_service=svc)
        await tg_commands._handle_cron(me, CHAT, "list", caller="1")
        texts = _texts(wire)
        assert len(texts) == 1
        assert "nightly" not in texts[0]
        assert "[REDACTED]" in texts[0]


@pytest.mark.asyncio
async def test_a_short_cron_list_is_still_one_message(tmp_path, monkeypatch) -> None:
    svc, ids = _cron_jobs(tmp_path, 5, "Check the nightly build number {n} and report back")
    async with telegram_wire(monkeypatch) as wire:
        me = _dispatcher(wire, cron_service=svc)
        await tg_commands._handle_cron(me, CHAT, "list", caller="1")
        assert len(wire.messages()) == 1
        _assert_whole_and_in_order(wire, ids)


@pytest.mark.asyncio
async def test_a_long_spawn_list_arrives_whole(monkeypatch) -> None:
    running = [
        SimpleNamespace(
            id=f"sa{n:03d}", started=0.0, task=f"Audit module {n} and summarise findings"
        )
        for n in range(80)
    ]
    manager = SimpleNamespace(running=running, max_concurrent=64)
    async with telegram_wire(monkeypatch) as wire:
        me = _dispatcher(wire, subagent_manager=manager)
        await tg_commands._handle_spawn(me, ("dm", "1"), CHAT, "list")
        _assert_whole_and_in_order(wire, [agent.id for agent in running])
        assert len(wire.messages()) >= 2
