"""The chat notice for a folder's own Claude Code settings files that a session left out.

A Claude session leaves out ``<folder>/.claude/settings.json`` and a project-owned
``settings.local.json`` until the owner turns them on for that folder
(:mod:`kiro_crew.agent_sdk.claude_project_settings_gate`). One row per folder says so,
lists what the files would run or approve, and carries the same Turn on link as the
KAS project-hooks row (``website/src/pages/chat/ProjectHooksNotice.tsx``), whose
``on`` records the files' digests.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

logger = logging.getLogger(__name__)

#: How many held keys the row's sentence names; the rest are counted. Every value
#: and command is still in the row's list (or, past its bound, in the CLI's status).
_KEYS_NAMED = 20


def claude_project_settings_text(
    paths: list[str],
    keys: list[str],
    *,
    on: bool,
    unread: list[str] | None = None,
    turn_on: bool = True,
) -> str:
    """The row's English: what is held, from where, and what turning it on does.

    *unread* names held files whose deny and ask rules could not be read safely.
    *turn_on* False is a row that offers no Turn on (it cannot show a file, or lists
    too many rows): its sentence names no Show commands or Turn on, and the caller adds
    what that row says to do instead.
    """
    from kiro_crew.agent_sdk.claude_project_settings_gate import (
        SENSITIVE,
        TOO_LARGE,
        UNREADABLE,
    )
    from kiro_crew.agent_sdk.claude_skill_hooks import CUT_PREFIX, LONG_PREFIX, UNSHOWN_PREFIX

    files = ", ".join(paths)
    tail = (
        f" {', '.join(unread)} could not be read safely, so its deny and ask rules do "
        "not apply in this session."
        if unread and not on
        else ""
    )
    if on:
        return (
            f"ℹ This folder's Claude Code settings ({files}) are turned on. "
            "They load from your next session, until the files change. They also load "
            "in other worktrees of this repository with the same files, and Turn off in "
            "any of them turns them off in all of them."
        )
    from kiro_crew.dashboard.claude_settings_words import joined, key_words

    # A file the row cannot show names its marker as its one key; the caller's own
    # sentence says what that file needs, so the marker is not named as a setting.
    shown = [
        k
        for k in keys
        if k not in (UNREADABLE, TOO_LARGE, SENSITIVE)
        and not k.startswith((CUT_PREFIX, LONG_PREFIX, UNSHOWN_PREFIX))
    ]
    words = [key_words(k) for k in shown[:_KEYS_NAMED]]
    if len(shown) > _KEYS_NAMED:
        words.append(f"{len(shown) - _KEYS_NAMED} more settings")
    sets = (
        f" {files} sets {joined(words)}. These can run commands on this computer or "
        "approve tools without asking you."
        if words
        else ""
    )
    lead = "ℹ This folder's Claude Code settings are off in this session." + sets
    if not turn_on:
        return lead + tail
    return (
        lead + " Open Show commands to read them first. Turn on loads them from your "
        "next session, in this folder and in other worktrees of this repository with the "
        "same files. After you turn them on, Turn off undoes it." + tail
    )


def too_many_rows_text(folder: str, count: int, limit: int) -> str:
    """The row's English when its commands and values do not all fit: no Turn on here."""
    from kiro_crew.shell_quoting import shell_quoted

    # The folder is pasted into a shell, so it is quoted as one argument.
    quoted = shell_quoted(folder)
    # Each command stands on its own line (the card draws it as code), so no word or
    # full stop of the sentence reads as part of it.
    return (
        f" It sets {count} commands and values, {count - limit} more than this row can "
        "list, so it cannot be turned on here. To read them all, run this in a "
        f"terminal:\nkirocrew project-settings status {quoted}\nThen, to turn them on, "
        f"run:\nkirocrew project-settings allow {quoted}"
    )


def crew_command_lines(folder: str, content: str) -> list[str]:
    """The ``kirocrew project-settings`` lines Crew wrote for *folder* that *content* holds."""
    from kiro_crew.shell_quoting import shell_quoted

    quoted = shell_quoted(folder)
    lines = content.split("\n")
    return [
        line
        for line in (
            f"kirocrew project-settings status {quoted}",
            f"kirocrew project-settings allow {quoted}",
        )
        if line in lines
    ]


def cannot_show_text(folder: str, blocked: list[tuple[str, str]]) -> str:
    """The row's English when a held file's content cannot be shown: no Turn on here.

    *blocked* is each such file's path and its marker key. A file no yes can cover
    (over the size bound, or a link to a protected file: it gets no digest) is named
    with the one change that lets it load, and the row never names
    ``kirocrew project-settings allow``, which refuses it too.
    """
    from kiro_crew.agent_sdk import claude_project_settings_gate as gate
    from kiro_crew.agent_sdk import claude_skill_hooks as skills

    bound = gate.APPROVABLE_MAX_BYTES // (1024 * 1024)
    parts: list[str] = []
    for path, key in blocked:
        if key == gate.TOO_LARGE:
            parts.append(f" {path} is over {bound} MB; make it smaller.")
        elif key == gate.SENSITIVE:
            parts.append(f" {path} links to a protected file; replace the link with a real file.")
        elif key.startswith(skills.CUT_PREFIX):
            why = key[len(skills.CUT_PREFIX) : -1]
            # The row's own path is the consent name (.claude/skills); the files are
            # anywhere under .claude, and *why* names the one that caused the cut.
            parts.append(
                f" Kiro Crew could not check every file under {os.path.dirname(path)}: "
                f"{why}. Remove or shorten some, or end the front matter."
            )
        else:
            if key.startswith((skills.LONG_PREFIX, skills.UNSHOWN_PREFIX)):
                # The row's own path is the consent name; name the file itself.
                long = key.startswith(skills.LONG_PREFIX)
                prefix = skills.LONG_PREFIX if long else skills.UNSHOWN_PREFIX
                name = key[len(prefix) : -1]
                parts.append(
                    f" This row cannot show all of {os.path.dirname(os.path.dirname(path))}"
                    f"/{name}: {'a line of it' if long else 'it'} is too long."
                )
            else:
                parts.append(f" This row cannot show what {path} sets.")
    if any(
        key in (gate.TOO_LARGE, gate.SENSITIVE) or key.startswith(skills.CUT_PREFIX)
        for _path, key in blocked
    ):
        return "".join(parts) + (
            " Until then, kirocrew project-settings allow cannot turn it on either. A new "
            "chat then lists it again."
        )
    from kiro_crew.shell_quoting import shell_quoted

    return "".join(parts) + (
        " Read the file yourself. Then, to turn it on, run this in a terminal:\n"
        f"kirocrew project-settings allow {shell_quoted(folder)}"
    )


def notice_rows_by_folder(hold: Any) -> dict[str, dict[str, Any]]:
    """For each folder a held file belongs to: its paths, keys and command rows."""
    from kiro_crew.agent_sdk.claude_project_settings_gate import (
        SENSITIVE,
        TOO_LARGE,
        UNREADABLE,
    )
    from kiro_crew.agent_sdk.claude_skill_hooks import (
        CUT_PREFIX,
        LONG_PREFIX,
        SKILL_HOOKS_NAME,
        UNSHOWN_PREFIX,
        repack,
    )
    from kiro_crew.dashboard.chat_runner import _redact_display_text
    from kiro_crew.dashboard.claude_settings_words import value_row

    _UNSHOWABLE = (UNREADABLE, TOO_LARGE, SENSITIVE)
    by_folder: dict[str, dict[str, Any]] = {}
    for held in hold.files:
        entry = by_folder.setdefault(
            str(held.folder),
            {"paths": [], "keys": [], "rows": [], "unread": [], "prints": {}, "blocked": []},
        )
        entry["paths"].append(str(held.path))
        # A file the row cannot show carries one marker key: kept per file, so the
        # row can name the file and the one change it needs.
        entry["blocked"].extend(
            (str(held.path), k)
            for k in held.keys
            if k in _UNSHOWABLE or k.startswith((CUT_PREFIX, LONG_PREFIX, UNSHOWN_PREFIX))
        )
        if getattr(held, "digest", ""):
            entry["prints"][held.path.name] = held.digest
        if held.path in getattr(hold, "restrictions_unread", ()):
            entry["unread"].append(str(held.path))
        # A dict, not a list scan: a file can set a very large number of keys. Each
        # name is cut like a command (`_cut_hook_command`), since the repository
        # chose its length; the digest still covers the whole file.
        entry["keys"] = list(dict.fromkeys([*entry["keys"], *map(_cut, held.keys)]))
        # Values first: a key's value can grant on its own, beside any hook. Each is
        # labelled in plain words, an ``env`` one as its NAME=value pairs.
        entry["rows"].extend(value_row(_cut(name), text) for name, text in held.values)
        hooks = held.hooks
        if held.path.name == SKILL_HOOKS_NAME:
            # A skill file's rows are redacted whole, then packed again: a
            # credential split across rows would not be recognised in any one row.
            hooks = repack(hooks, _redact_display_text)
        entry["rows"].extend((_cut(event), command) for event, command in hooks)
    return by_folder


def _cut(name: str) -> str:
    from kiro_crew.dashboard.chat_runner import _cut_hook_command

    return _cut_hook_command(name)


async def surface_claude_project_settings(state: Any, slot: Any, client: Any) -> None:
    """One notice row per folder on a new Claude session whose folder settings are held.

    Best-effort: a failed check renders nothing rather than failing the turn.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_SEED_LOCAL_SETTINGS
    from kiro_crew.agent_sdk.capabilities import capabilities_of

    try:
        if capabilities_of(client).backend not in ACP_BACKENDS_SEED_LOCAL_SETTINGS:
            return
    except Exception:  # noqa: BLE001 - a notice must never fail a turn
        return
    from kiro_crew.agent_sdk.claude_project_settings_gate import (
        session_excludes_project_settings,
    )

    try:
        if session_excludes_project_settings(client):
            # This session leaves every project tier out for the user's own
            # settings.local.json, so a yes would load nothing: no Turn on to offer.
            return
    except Exception:  # noqa: BLE001 - a notice must never fail a turn
        return
    await _surface_for_folder(state, slot, getattr(client, "cwd", ""))


async def offer_settings_for_refused_start(
    state: Any, slot: Any, exc: BaseException
) -> BaseException | None:
    """Show the Turn on row a chat refused for its held settings files needs.

    Only a ``ClaudeHeldProjectSettingsUnroutable`` gets it: an adapter too old to
    leave those files out refused the start, and turning them on lets the chat start
    as before. Returns that refusal worded for the chat: pointing at the row's Turn on
    when one is shown, else at what the row says to do (a row that cannot show a file,
    or lists too many, offers no Turn on, and names its own folder's step). ``None``
    for any other refusal, and the caller keeps *exc*.
    """
    from kiro_crew.agent_sdk.held_project_refusal import ClaudeHeldProjectSettingsUnroutable

    if not isinstance(exc, ClaudeHeldProjectSettingsUnroutable) or not exc.folder:
        return None
    shown = await _surface_for_folder(state, slot, exc.folder, again=True)
    return exc.with_prompt_shown() if shown else exc.with_row_without_turn_on()


async def _surface_for_folder(state: Any, slot: Any, work_dir: Any, *, again: bool = False) -> int:
    """The rows for *work_dir*'s held files; returns how many of them offer a Turn on.

    A row that cannot show a file, or lists too many rows, is still shown but offers no
    Turn on, so it is not counted.

    *again* shows a row this chat already showed once more, for a refused start whose
    text points at it.
    """
    from kiro_crew.agent_sdk.claude_project_settings_gate import folder_hold
    from kiro_crew.dashboard.chat_runner import (
        _PROJECT_HOOK_ROWS,
        PROJECT_HOOKS_NOTICE_OFF,
        _project_hook_rows,
        _redact_display_text,
    )
    from kiro_crew.dashboard.chat_utils import SPEC_HOOKS_NOTICE_KIND
    from kiro_crew.dashboard.session_notice_marks import _session_notice_is_new
    from kiro_crew.dashboard.state import append_and_surface
    from kiro_crew.project_hooks_consent import folder_key

    try:
        if not isinstance(work_dir, str) or not work_dir:
            return 0
        hold = await asyncio.to_thread(folder_hold, work_dir)
        by_folder = await asyncio.to_thread(notice_rows_by_folder, hold)
        keys_of = {f: await asyncio.to_thread(folder_key, f) for f in by_folder}
    except Exception:  # noqa: BLE001 - a notice must never fail a turn
        logger.debug("could not check the folder's Claude settings for the notice", exc_info=True)
        return 0
    shown = 0
    for folder, entry in by_folder.items():
        key = keys_of.get(folder)
        if not key:
            continue
        more = ""
        if entry["blocked"]:
            # A file whose content this row cannot show is never turned on from it.
            more = cannot_show_text(key, entry["blocked"])
        elif len(entry["rows"]) > _PROJECT_HOOK_ROWS:
            # The owner could not read every row before a click, so the row offers
            # no Turn on and names the command that lists them all.
            more = too_many_rows_text(key, len(entry["rows"]), _PROJECT_HOOK_ROWS)
        # A row with no Turn on gets the sentence that names neither Show commands
        # nor Turn on: it says what that row needs instead (*more*).
        text = _redact_display_text(
            claude_project_settings_text(
                entry["paths"],
                entry["keys"],
                on=False,
                unread=entry["unread"],
                turn_on=not more,
            )
        )
        # What a Turn on from this row may cover: each held file's digest, taken in
        # the same read as the rows it shows. A changed file shows a new row.
        prints: dict[str, str] = entry["prints"]
        if not _session_notice_is_new(slot, text, key, *sorted(prints.items())) and not again:
            continue
        if more:
            content = _redact_display_text(text + more)
            append_and_surface(
                state,
                slot,
                "notice",
                content,
                "msg msg-info",
                # The commands Crew wrote into this row: the card draws only these lines
                # as code, never a line the repository's own text added.
                meta={"notice_commands": crew_command_lines(key, content)},
            )
            continue
        append_and_surface(
            state,
            slot,
            "notice",
            text,
            "msg msg-info",
            meta={
                "kind": SPEC_HOOKS_NOTICE_KIND,
                "project_hooks": PROJECT_HOOKS_NOTICE_OFF,
                "project_hooks_folder": key,
                # The card reads back this tier's state, not a KAS agent's hooks.
                "project_hooks_tier": "claude",
                "project_hooks_commands": _project_hook_rows(tuple(entry["rows"])),
                # Sent back with Turn on: the gateway refuses it once these differ.
                "project_hooks_claude_prints": prints,
                "project_hooks_saved_text": _redact_display_text(
                    claude_project_settings_text(entry["paths"], entry["keys"], on=True)
                ),
            },
        )
        shown += 1
    return shown
