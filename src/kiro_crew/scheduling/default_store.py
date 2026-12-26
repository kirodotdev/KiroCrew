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
from typing import Any

#: The switch that turns schedules off for this computer.
OFF_ENV = "KIROCREW_SCHEDULES"
#: The inbox file and account when the setting names none.
DEFAULT_ENTRY: dict[str, str] = {"path": "schedule-wakes.db", "account": "crew"}


def switched_off() -> bool:
    return os.environ.get(OFF_ENV, "").strip().lower() in ("0", "false", "no", "off")


def effective_entry(configured: object) -> Any:
    """The inbox entry schedules use: the local default when the setting is empty, else
    the setting as written, which the gateway refuses by name when it is not an inbox
    (``chat_wakes.entry_error``). None when schedules are switched off."""
    if switched_off():
        return None
    if configured is None or configured == {}:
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
