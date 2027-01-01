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
import re
import shlex
import sys
from typing import NoReturn

from kiro_crew import sandbox_launch_mark
from kiro_crew.cli_config_values import _parse_value
from kiro_crew.config import config_history, config_put_back, migration
from kiro_crew.config.bot_loss import holdings
from kiro_crew.config.config_history import Copy
from kiro_crew.platform_compat import IS_POSIX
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
    damaged = [copy for copy in kept if copy not in documents and not config_history.gone(copy)]
    if damaged:
        print(
            f"⚠️  {len(damaged)} kept version(s) in {config_history.history_dir()} "
            "are damaged and not listed.",
            file=sys.stderr,
        )
    wanted = getattr(args, "id", None)
    if wanted is not None:
        chosen = _named(documents, wanted)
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


def _named(documents: dict[Copy, dict], wanted: str) -> Copy | None:
    """The newest version with that id. When its settings are in effect already, one that would
    still change something comes first: a restore of the one in effect would do nothing.
    """
    same = [copy for copy in documents if copy.digest == wanted]
    current = config_put_back.in_effect() if len(same) > 1 else None
    if current is not None and config_history.digest(current) == wanted:
        for copy in same:
            if not config_put_back.in_effect_as(documents[copy], current):
                return copy
    return same[0] if same else None


def _ask(documents: dict[Copy, dict], *, every: bool) -> Copy | None:
    """List the versions and return the one picked, ``None`` for none."""
    listed = list(documents)[: None if every else _LISTED]
    current = config_put_back.in_effect()
    now_id = None if current is None else config_history.digest(current)
    in_effect = next(
        (
            copy
            for copy in listed
            if current is not None
            and copy.digest == now_id
            and config_put_back.in_effect_as(documents[copy], current)
        ),
        None,
    )
    print(f"{'#':>3}  {'In effect from':<19}  {'Bots':>4}  {'Memory stores':>13}  ID")
    for number, copy in enumerate(listed, 1):
        bots, stores = map(len, holdings(documents[copy])[:2])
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


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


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
    bots, stores = map(len, holdings(document)[:2])
    print(
        f"✅ config.json is back as it was from {_when(copy)}: "
        f"{_count(bots, 'Bot')}, {_count(stores, 'memory store')}."
    )
    kept = {kept_copy.digest for kept_copy in _kept()}
    if result.replaced is not None and config_history.digest(result.replaced) != copy.digest:
        _offer("To undo this", result.replaced, kept)
    elif result.replaced is not None:
        # Only the template the next load carries differs, so the same id may not undo it.
        brings = config_put_back.template_brought(document)
        brought = config_put_back.template_brought(result.replaced)
        if brings != brought:
            _print_template_undo(brings, brought)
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


def _print_template_undo(brings: str | None, brought: str | None) -> None:
    """Say what chats without a Bot run now, and the command that gives them *brought* again:
    the name the load stores for it, or the stock template when it carried none."""
    from kiro_crew.config.loader_snapshots import dispatch_kiro_agent

    now = (
        "Chats without a Bot use the default Bot's template again."
        if brings is not None
        else "Chats without a Bot no longer use the default Bot's template."
    )
    name = migration.DEFAULT_KIRO_TEMPLATE if brought is None else dispatch_kiro_agent(brought)
    # `config set` reads true, false and numbers first, then JSON: a name such as 007 arrives
    # as text only as a JSON string. That one shows letters such as é as they are, and escapes a
    # name with a character that does not print.
    as_json = json.dumps(name, ensure_ascii=not name.isprintable())
    value = name if _parse_value(name) == name else as_json
    # On Windows cmd takes only double quotes, in which PowerShell reads a few signs itself.
    quoted = shlex.quote(value) if IS_POSIX or shlex.quote(value) == value else f'"{value}"'
    if not name.isprintable() or not (IS_POSIX or re.fullmatch(r"[\w .+-]+", value)):
        # A name the terminal cannot show or take as typed is not put in a command to copy. The
        # file takes the JSON string.
        print(
            f"{now} To undo this, set agent.default_agent back to {as_json} "
            "with `kirocrew config edit`."
        )
        return
    print(f"{now} To undo this: kirocrew config set agent.default_agent {quoted}")


def _kept() -> dict[Copy, dict]:
    try:
        return _intact(config_history.copies())
    except OSError:
        return {}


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
