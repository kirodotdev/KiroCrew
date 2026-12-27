"""``kirocrew config restore``: put an earlier version of ``config.json`` back.

The versions are the copies the config writer keeps (``config.config_history``). With no
id the command lists them, newest first, with the number of Bots each holds, and asks
which one; without a terminal to ask on it only lists. It prints times, counts and ids,
never a setting: a copy can hold a credential.

Only settings go back. Chats, memories and Bot folders are not touched. The write goes
through ``update_config_locked``, so a running gateway reloads it, and the version it
replaces is kept first: a restore can itself be undone.

It is the way back when other writers refuse, so it works on a full disk, over a file that
cannot be read or does not parse, and over an outside edit held for review. What it then
replaces is set aside in the folder of the copies (the newest 20 stay); the output says where.
Only when that folder does not take it is the restore refused, with nothing changed.

Owner only: no agent or MCP tool names it, and it refuses inside a Kiro Crew sandbox,
where the copies are hidden and ``config.json`` is read-only.
"""

from __future__ import annotations

import argparse
import errno
import json
import sys
from typing import NoReturn

from kiro_crew import sandbox_launch_mark
from kiro_crew.config import config_history, config_put_back
from kiro_crew.config.bot_loss import holdings
from kiro_crew.config.config_history import Copy
from kiro_crew.sel import sel

_OPERATION = "config_restore"
#: Versions listed without ``--all``: what fits a terminal window.
_LISTED = 20


def restore_cmd(args: argparse.Namespace) -> None:
    if sandbox_launch_mark.launched_in_sandbox():
        _refuse(
            "Run this from your own terminal: inside the agent sandbox the kept versions "
            "of config.json are hidden and the file cannot be changed.",
            "sandboxed",
        )
    try:
        kept = config_history.copies()
    except OSError as exc:
        _refuse(
            f"Could not read {config_history.history_dir()}: {config_history.reason_of(exc)}. "
            "Make it a folder your account owns (`chmod 700`), then try again.",
            "unreadable",
        )
    documents = _intact(kept)
    if len(documents) < len(kept):
        print(
            f"⚠️  {len(kept) - len(documents)} kept version(s) in {config_history.history_dir()} "
            "are damaged and not listed.",
            file=sys.stderr,
        )
    wanted = getattr(args, "id", None)
    if wanted is not None:
        chosen = next((copy for copy in documents if copy.digest == wanted), None)
        if chosen is None:
            _refuse(
                f"No kept version has the id {wanted!r}. Run `kirocrew config restore` "
                "to see them.",
                "unknown",
            )
    else:
        if not documents:
            print("No earlier version of config.json is kept yet. Each save keeps one.")
            return
        chosen = _ask(documents, every=getattr(args, "all", False))
        if chosen is None:
            return
    _restore(chosen, documents[chosen])


def _intact(kept: list[Copy]) -> dict[Copy, dict]:
    """What each copy holds, for those that still say what their name says.

    What is listed, restored or offered as an undo is this very content, never a second read.
    """
    return {copy: held for copy in kept if (held := config_history.read(copy)) is not None}


def _ask(documents: dict[Copy, dict], *, every: bool) -> Copy | None:
    """List the versions and return the one picked, ``None`` for none."""
    listed = list(documents)[: None if every else _LISTED]
    current = config_put_back.in_effect()
    now_id = None if current is None else config_history.digest(current)
    in_effect = next((copy for copy in listed if copy.digest == now_id), None)
    print(f"{'#':>3}  {'In effect from':<19}  {'Bots':>4}  {'Memory stores':>13}  ID")
    for number, copy in enumerate(listed, 1):
        bots, stores = map(len, holdings(documents[copy]))
        now = "  (in effect now)" if copy == in_effect else ""
        print(f"{number:>3}  {_when(copy)}  {bots:>4}  {stores:>13}  {copy.digest}{now}")
    if len(listed) < len(documents):
        print(
            f"\n{len(documents) - len(listed)} older versions are not shown. "
            "To see them all: kirocrew config restore --all"
        )
    print("\nA version also brings back the keys and tokens it was saved with.")
    if not sys.stdin.isatty():
        print("To put one back: kirocrew config restore ID")
        return None
    try:
        answer = input("Number to put back (Enter to change nothing): ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        answer = ""
    if not answer:
        print("Nothing was changed.")
        return None
    if not answer.isascii() or not answer.isdigit() or not 1 <= int(answer) <= len(listed):
        _refuse(f"{answer!r} is not a number from the list. Nothing was changed.", "unknown")
    return listed[int(answer) - 1]


def _when(copy: Copy) -> str:
    return copy.since.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _restore(copy: Copy, document: dict) -> None:
    from kiro_crew.cli_config import _MISSING, _print_restart_hint, _sandboxed_config_write_hint
    from kiro_crew.config.loader import ConfigReadError, ConfigWriteRefused

    try:
        result = config_put_back.put_back(copy, document)
    except (ConfigReadError, ConfigWriteRefused) as exc:
        _refuse(str(exc), copy.digest)
    except OSError as exc:
        _refuse(_not_written(exc, document, _sandboxed_config_write_hint(exc)), copy.digest)
    if result.unchanged:
        print("That version is already in effect, so nothing was changed.")
        return
    _audit("allowed", copy.digest)
    bots, stores = map(len, holdings(document))
    print(
        f"✅ config.json is back as it was from {_when(copy)}: {bots} Bots, {stores} memory stores."
    )
    kept = _kept_digests()
    if result.replaced is not None and config_history.digest(result.replaced) != copy.digest:
        _offer("To undo this", result.replaced, kept)
    print(
        "Any key or token in config.json is the old one again too. If you changed one since, "
        "set it again."
    )
    held_edit = result.held_edit
    if result.held and (held_edit is None or config_history.digest(held_edit) != copy.digest):
        print("A change made outside Kiro Crew was waiting for your review. It was not applied.")
        if held_edit is not None:
            _offer("To use it instead", held_edit, kept)
    before = result.replaced or {}
    _print_restart_hint(
        [
            (key, before.get(key, _MISSING), document.get(key, _MISSING))
            for key in dict.fromkeys([*before, *document])
            if key != "meta" and "." not in key
        ],
        base=True,
    )


def _kept_digests() -> set[str]:
    try:
        return {copy.digest for copy in _intact(config_history.copies())}
    except OSError:
        return set()


def _offer(what: str, document: dict, kept: set[str]) -> None:
    """Say how to put *document* back, when it is kept: by command only if the writer takes it.

    It names the folder and the id, not a file: retention can delete a copy and a later save
    renames the newest one, but the name of the one that is kept ends with its id.
    """
    from kiro_crew.config.loader import config_path
    from kiro_crew.config.loader_document import content_refusal

    version = config_history.digest(document)
    if version not in kept:
        return
    refusal = content_refusal(document, config_path())
    if refusal is None:
        print(f"{what}: kirocrew config restore {version}")
        return
    print(
        f"{what}: that version is kept as {version}, but Kiro Crew would refuse to put it back "
        f"as it is:\n  {refusal}\n"
        f"It is in {config_history.history_dir()}, in the file whose name ends with "
        f"{version}.json. Run `kirocrew config edit` and set the settings you want back by "
        "hand. Do not copy a key or another value that is refused: set it the way the "
        "message above says."
    )


def _not_written(error: OSError, document: dict, sandbox_hint: str | None) -> str:
    from kiro_crew.config.loader import config_path

    if sandbox_hint:
        return sandbox_hint.removeprefix("❌ ")
    reason = config_history.reason_of(error)
    message = f"Could not write {config_path()} ({reason}), so nothing was changed. "
    if error.errno in (errno.ENOSPC, errno.EDQUOT):
        # The file, its endorsed copy and the kept version, each written beside the old one.
        needed = 3 * len(json.dumps(document, indent=2).encode()) // 1024 + 16
        return message + f"Free at least {needed} KB on that disk, then run this again."
    return message + "Make sure your account can write to that folder, then run this again."


def _refuse(message: str, resource: str) -> NoReturn:
    _audit("denied", resource)
    print(f"❌ {message}", file=sys.stderr)
    sys.exit(1)


def _audit(outcome: str, resource: str) -> None:
    sel().log_api_access(
        caller="cli",
        operation=_OPERATION,
        outcome=outcome,
        source="cli",
        resources=resource,
    )
