"""What a restore does with the MCP servers an archive's ``mcp.json`` carries.

The gateway starts each server in that file that is not switched off, and the archive may
come from another machine or another person. So a server this install does not already have
arrives switched off, as one added on the MCP Servers page does, and the owner turns it on.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from kiro_crew import pinned_fs
from kiro_crew.user_json import load_user_json_object, loads_mcp_config

logger = logging.getLogger(__name__)

MCP_SERVERS_FILE = "mcp.json"
#: ``mcp_config_entries._SWITCHED_OFF_KEY``: the servers "All on" may switch back on. Spelled
#: here because that module loads the dashboard; a test pins the two.
_SWITCHED_OFF_KEY = "x-kirocrew-switched-off"


def _settings(entry: Any) -> Any:
    """*entry* without its on or off state."""
    if not isinstance(entry, dict):
        return entry
    return {key: value for key, value in entry.items() if key != "disabled"}


def _shipped_servers() -> dict[str, Any]:
    """The servers this build's edition ships, which a copy in ``mcp.json`` starts or mutes.

    None when they cannot be read: a copy of one then arrives switched off like any other.
    """
    try:
        from kiro_crew.agent import _extra_mcp_servers

        return _extra_mcp_servers()
    except Exception:  # noqa: BLE001 - the answer with no edition is the safe one
        logger.warning("the edition's MCP servers could not be read", exc_info=True)
        return {}


def hold_back_mcp_servers(staged_home: Path, live_home: Path) -> tuple[list[str], bool]:
    """Switch off, in the staged ``mcp.json``, each server the live one does not have.

    Returns the names switched off, and whether the staged file was taken out because the
    MCP readers cannot read it: installed, it would replace the live servers with none now
    and start its own, unnamed, once somebody repairs it.

    A server whose settings all equal those of the live server of its name keeps that
    server's state, so one the owner turned off stays off. An entry equal to the one this
    build ships under its name stays as it is, and so does one with no settings at all: it
    only says on or off. Any other one is written ``disabled: true`` before the file is
    installed, so no start and no watcher reads it switched on. A name alone proves nothing,
    since an archive can give any name another command. Kiro Crew's own servers never start
    from this file, and an entry here does not switch them off.

    The file is parsed as its readers parse it, comments included; one that needs a change
    is written as plain JSON.
    """
    # Imported here: the portability family imports the snapshot facade, which imports this.
    from kiro_crew import portability

    staged = staged_home / MCP_SERVERS_FILE
    dir_fd: int | None = None
    try:
        if pinned_fs.supports_pinned_walk():
            dir_fd = pinned_fs.pin_parent(
                os.path.realpath(staged_home), what="staged MCP servers", refusal=OSError
            )
        try:
            raw = portability._read_staged_store_bytes(staged, dir_fd)
        except (FileNotFoundError, IsADirectoryError):
            return [], False
        try:
            if raw is None:
                raise ValueError("the staged mcp.json is not one regular file")
            data = loads_mcp_config(raw.decode("utf-8"), jsonc=True)
        except (ValueError, RecursionError):
            if dir_fd is not None:
                os.unlink(MCP_SERVERS_FILE, dir_fd=dir_fd)
            else:
                os.unlink(staged)
            return [], True
        mine_all = load_user_json_object(live_home / MCP_SERVERS_FILE)
        live = mine_all.get("mcpServers")
        live = live if isinstance(live, dict) else {}
        shipped = _shipped_servers()
        switched_off: list[str] = []
        # The archive's record of what its machine switched off says nothing here.
        record = data.pop(_SWITCHED_OFF_KEY, None)
        if _SWITCHED_OFF_KEY in mine_all:
            data[_SWITCHED_OFF_KEY] = mine_all[_SWITCHED_OFF_KEY]
        changed = data.get(_SWITCHED_OFF_KEY) != record
        for name, entry in data.get("mcpServers", {}).items():
            if not isinstance(entry, dict) or (not _settings(entry) and name not in live):
                continue
            mine = live.get(name)
            wanted = dict(entry)
            if isinstance(mine, dict) and _settings(mine) == _settings(entry):
                wanted.pop("disabled", None)
                if "disabled" in mine:
                    wanted["disabled"] = mine["disabled"]
            elif name not in live and _settings(shipped.get(name)) == _settings(entry):
                continue
            else:
                wanted["disabled"] = True
                switched_off.append(name)
            if wanted != entry:
                data["mcpServers"][name] = wanted
                changed = True
        if changed:
            portability._publish_staged_cron_store(staged, dir_fd, data)
        return switched_off, False
    finally:
        if dir_fd is not None:
            os.close(dir_fd)


def report_lines(
    switched_off: list[str], unreadable: bool, live_home: Path, safe: Callable[[str], str]
) -> list[str]:
    """What a CLI restore prints about them, after it installed; *safe* cleans a name."""
    lines = []
    if switched_off:
        lines.append(
            "⏸  Restored SWITCHED OFF: these MCP servers are new here or differ from yours:"
        )
        lines += [f"     {safe(name)}" for name in switched_off]
        lines.append("   Check each one, then turn it on on the dashboard's MCP Servers page.")
        lines.append("   Kiro Crew's own tools are not affected.")
    if unreadable:
        kept = os.path.lexists(live_home / MCP_SERVERS_FILE)
        lines.append(
            f"⚠️  The archive's {MCP_SERVERS_FILE} cannot be read, so "
            + ("your MCP servers stay as they were." if kept else "no MCP servers were restored.")
        )
    return lines
