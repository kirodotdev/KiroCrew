"""Where a chat's schedules wait when ``channel_servers.wakes`` names no inbox.

Schedules are on for everyone. With the setting empty they use one local file under the
channel host's state folder, which agents cannot write, and nothing is made or started
until the first schedule is set. The setting only points to another inbox (a remote
service, or another file). ``KIROCREW_SCHEDULES=0`` (or ``false``, ``no``, ``off``) turns
the whole thing off: no tool is listed and nothing starts.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, NamedTuple

#: The switch that turns schedules off for this computer.
OFF_ENV = "KIROCREW_SCHEDULES"
#: The inbox file and account when the setting names none.
DEFAULT_ENTRY: dict[str, str] = {"path": "schedule-wakes.db", "account": "crew"}


def switched_off() -> bool:
    return os.environ.get(OFF_ENV, "").strip().lower() in ("0", "false", "no", "off")


def effective_entry(configured: object) -> Any:
    """The inbox entry schedules use: the local default when the setting is empty, else
    the setting as written, which the gateway refuses by name when it is not an inbox
    (``chat_wakes.entry_error``), ``null`` too. The off switch is :func:`switched_off`,
    which every caller asks first, so no setting can be read as it."""
    if configured == {}:
        return dict(DEFAULT_ENTRY)
    return configured


def is_default(entry: object) -> bool:
    return entry == DEFAULT_ENTRY


def has_local_state() -> bool:
    """Whether a schedule was ever set here with the default entry: its store or its inbox
    file is on disk. Blocking: two ``stat`` calls."""
    from kiro_crew.channel_host.boot import STATE_DIRNAME
    from kiro_crew.config.paths import data_home
    from kiro_crew.scheduling.chat_wakes import store_dir

    store = store_dir()
    inbox: Path = data_home() / STATE_DIRNAME / DEFAULT_ENTRY["path"]
    return inbox.exists() or (store / "cron-store" / "crons.json").exists()


class Inbox(NamedTuple):
    """The chat inbox a gateway starts: its entry, and whether it is the local default,
    which starts nothing until the first schedule."""

    entry: Any
    lazy: bool


def inbox(configured: object, *, no_crons: bool = False) -> Inbox | None:
    """Whether the chat inbox starts on this gateway, and with which entry; None when it
    does not. The one answer the gateway's start, both event sinks, the tool listing and
    the schedule route ask, so none of them reads the setting itself.

    ``KIROCREW_SCHEDULES=0`` stops it for every entry. ``--no-crons`` holds back the local
    default only: an entry the setting names starts as it always did. A value this build
    cannot use is returned as written, so the start refuses it by name."""
    if switched_off():
        return None
    if configured == {}:
        return None if no_crons else Inbox(dict(DEFAULT_ENTRY), True)
    return Inbox(configured, False)


def events_not_running() -> str:
    """What an MCP event call answers while the gateway holds no event source. A saved
    switch that is on is named as such: "off" would send the person to a switch that
    already is where it should be. Reads the config file, so call it off the loop."""
    from kiro_crew.config import KiroCrewConfig

    if not KiroCrewConfig.load().mcp_gateway.event_subscriptions.enabled:
        return "MCP event subscriptions are off on this Kiro Crew."
    return (
        "MCP event subscriptions are turned on in the settings, but they are not running. "
        "They start with the gateway, and need an inbox named in channel_servers.wakes and at "
        "least one local MCP server listed in mcp_gateway.stub_servers. If one was missing, "
        "restart the gateway after you add it. If neither was, the gateway's log says why; a "
        "start that failed because something was busy is tried again by itself."
    )


def events_inbox(configured: object, *, no_crons: bool = False) -> Any | None:
    """The entry the Event service sinks send through, or None: then resource wakes go
    straight into the chat and MCP event subscriptions are off. Only an entry the setting
    names and this build can use; the local default carries schedules, not events."""
    found = inbox(configured, no_crons=no_crons)
    if found is None or found.lazy:
        return None
    from kiro_crew.scheduling.chat_wakes import entry_error

    return None if entry_error(found.entry) else found.entry
