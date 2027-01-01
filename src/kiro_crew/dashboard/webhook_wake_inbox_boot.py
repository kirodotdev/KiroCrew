"""When the gateway starts :mod:`kiro_crew.dashboard.webhook_wake_inbox`.

Kept apart so a gateway with ``channel_servers.webhook_wake_inbox`` off, and no message
kept by an earlier life, never imports that module: ``POST /api/hooks/send`` then runs
exactly as it does without the setting.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

SWITCH_FIELD = "webhook_wake_inbox"
#: The switch it is a choice under: whether a waiting message survives a restart at all.
PARENT_FIELD = "webhook_inbox"
TEXTS_FILENAME = "wake-texts.db"


def texts_path() -> Path:
    """The hidden half of each kept message, in the webhooks folder the sandbox hides."""
    from kiro_crew import webhooks

    return Path(webhooks.config_dir()) / webhooks.SECRETS_DIRNAME / TEXTS_FILENAME


def local_entry(entry: object) -> bool:
    """Whether a wake inbox entry is a file on this computer: webhook text never leaves it
    because of this setting."""
    return isinstance(entry, dict) and "path" in entry and "url" not in entry


def local_inbox(cfg: Any, *, no_crons: bool = False) -> bool:
    """Whether the gateway that boots from *cfg* starts a chat inbox on this computer: the
    one test the start of webhook messages through it makes, also what the Developer row
    reads (``dev_switches_at_start``). Schedules off, or an inbox elsewhere, is no."""
    from kiro_crew.scheduling.chat_wakes import entry_error
    from kiro_crew.scheduling.default_store import inbox

    found = inbox(getattr(getattr(cfg, "channel_servers", None), "wakes", {}), no_crons=no_crons)
    # An entry the start refuses (``entry_error``) starts no inbox either.
    return found is not None and local_entry(found.entry) and not entry_error(found.entry)


def has_texts() -> bool:
    """Whether an earlier life kept a message here. Blocking: one ``stat``. Only a file
    that is not there says no: one that cannot be read now (a permission error) may still
    hold messages, so it says yes and they wait (``Path.exists`` is False for any
    ``OSError`` from Python 3.14 on)."""
    import os

    try:
        os.stat(texts_path())
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def note_hard_stop(chat: str, at: float) -> None:
    """A hard Stop emptied *chat*'s queue at *at*: nothing kept of it from before runs in
    this process (``webhook_wake_inbox.note_hard_stop``)."""
    import sys

    started = sys.modules.get("kiro_crew.dashboard.webhook_wake_inbox")
    if started is not None:
        started.note_hard_stop(chat, at)


async def on_hard_stop(chat: str, at: float) -> bool:
    """Write that cutoff: also before the gateway's start opened the module, when a message
    an earlier life kept may wait. False when it could not be written."""
    import sys

    if sys.modules.get("kiro_crew.dashboard.webhook_wake_inbox") is None and not (
        await asyncio.to_thread(has_texts)
    ):
        return True  # Nothing was ever kept: nothing to stop.
    from kiro_crew.dashboard import webhook_wake_inbox

    return bool(await webhook_wake_inbox.on_hard_stop(chat, at))


def bot_reader_left() -> None:
    """The MCP event source stopped its Bot handler: a webhook to a Bot still needs one."""
    import sys

    started = sys.modules.get("kiro_crew.dashboard.webhook_wake_inbox")
    running = started.running() if started is not None else None
    if running is not None:
        running.ensure_bot_reader()


async def texts_gone(event_ids: list[str]) -> None:
    """These webhook messages' rows were acknowledged with no hand-over (a deleted Bot's,
    or one a look dropped): their texts go too, also while the reader is not up."""
    import sys

    if sys.modules.get("kiro_crew.dashboard.webhook_wake_inbox") is None and not (
        await asyncio.to_thread(has_texts)
    ):
        return  # Nothing was ever kept.
    from kiro_crew.dashboard import webhook_wake_inbox

    await webhook_wake_inbox.texts_gone(event_ids)


#: The type of a webhook message's row in a wake inbox.
EVENT_TYPE = "kiro.webhook.message"
#: Its kind in ``channel_host.held_text``: a row names its hidden text as any held text does.
HELD_KIND = "webhook"


class _HeldWebhookTexts:
    """``held_text``'s store for webhook rows. Their sender hands them over itself
    (``webhook_wake_inbox.receive``), so the shared readers never read or show one; what
    reaches here is a row they let go with no hand-over (a look that dropped it): its text
    goes, only if it was kept for that inbox, and also while this side is not up."""

    def text(self, ref: str, address: str) -> str | None:
        return None  # Never asked: this kind hands its rows over itself.

    def let_go(self, ref: str, address: str) -> None:
        if not has_texts():
            return
        from kiro_crew.dashboard.webhook_wake_inbox import _Texts

        _Texts(texts_path()).remove_for(ref, address)

    def lost(self, ref: str, address: str) -> None:
        return None  # Never told: this kind records its own (``webhook_wake_inbox._lost``).


_HELD = _HeldWebhookTexts()


def register_held() -> None:
    """Tell ``held_text`` this kind hands its rows over itself, whatever the switches
    say: a row of it is then never held, resolved or shown by the shared readers' rules,
    also with this side not up (it waits in :func:`takes`' hand-over instead)."""
    from kiro_crew.channel_host import held_text

    held_text.register(HELD_KIND, _HELD, hands_over=True)


async def takes(inbox: str, event: dict[str, Any]) -> bool:
    """Whether *event*, read from *inbox*, is a webhook row this gateway signed: the wake
    readers hand such a row to ``webhook_wake_inbox``. Any other row, an unsigned one of
    this type too, takes the path it takes today."""
    if event.get("type") != EVENT_TYPE:
        return False
    from kiro_crew.channel_host import wake_rights

    def signed() -> bool:
        # A row that cannot be checked now (the signing key is unreadable) is taken too:
        # its hand-over keeps it waiting, never shows it as an outside event.
        found = wake_rights.event_follows(inbox, event)
        return found is not None or not wake_rights.key_readable()

    return await asyncio.to_thread(signed)


def switched_on(cfg: Any) -> bool:
    """Whether new messages are kept through the chat's inbox: only with
    ``channel_servers.webhook_inbox`` on too, as the Developer page draws it (a choice of
    where the messages that switch keeps wait). The one test the start and its mark make;
    with the parent off, messages kept earlier still run (:func:`start`)."""
    servers = getattr(cfg, "channel_servers", None)
    return (
        getattr(servers, PARENT_FIELD, False) is True
        and getattr(servers, SWITCH_FIELD, False) is True
    )


def mark_starting(cfg: Any) -> None:
    """Before the dashboard listens: with the setting on, a message that comes before the
    channel start opened the inbox is refused (503), never held in memory only."""
    from kiro_crew.edition_locks import locked_off

    if switched_on(cfg) and not locked_off():
        from kiro_crew.dashboard import webhook_wake_inbox

        webhook_wake_inbox.mark_starting()


async def start(orch: Any, cfg: Any) -> None:
    """After the chat wakes started: the writer side with the setting on, and the reader
    side whenever a message an earlier life kept may wait."""
    register_held()
    on = switched_on(cfg)
    if not on and not await asyncio.to_thread(has_texts):
        return
    from kiro_crew.dashboard import webhook_wake_inbox

    # A local chat inbox that should run: one that did not start is a failure, not "off".
    expected = local_inbox(cfg, no_crons=getattr(orch, "_no_crons", False))
    await webhook_wake_inbox.start_webhook_wake_inbox(orch, switched_on=on, wakes_expected=expected)
