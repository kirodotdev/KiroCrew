"""``kirocrew project-settings [status|allow|hold] <folder>``: the folder yes, from a terminal.

The same per-folder choice the dashboard's Turn on link records
(:func:`kiro_crew.project_hooks_consent.set_choice`), for a gateway with no dashboard
(``--headless``, ``--slack-only``). ``allow`` lets a Claude session load the folder's
own ``.claude`` settings files as they are now -- the files ``status`` lists, and only
those: like the dashboard's Claude settings Turn on, it leaves the folder's KAS hooks
and opencode / MiMo project config as they were. ``hold`` turns every tier off again
(the Claude settings, the KAS hooks and the opencode / MiMo config), which only
narrows what loads.

Host-only: refused from inside an agent session (:func:`kiro_crew.cloud.aws._in_agent_session`),
so an agent cannot approve its own repository. Inside the sandbox the record is also
mounted read-only, which is the fence that holds whatever this check sees.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

from kiro_crew.shell_quoting import shell_quoted

_ACTIONS = (
    ("status", "Show which of a folder's Claude Code settings files wait for your yes"),
    ("allow", "Let a folder's own Claude Code settings files load, as they are now"),
    ("hold", "Hold a folder's own Claude Code settings, agent hooks and opencode/MiMo config"),
)


def register_parser(sub: Any) -> None:
    from kiro_crew import cli_help

    parser = cli_help.add_command(sub, "project-settings")
    actions = parser.add_subparsers(dest="project_settings_action")
    for name, help_text in _ACTIONS:
        action = actions.add_parser(name, help=help_text)
        action.add_argument("folder", help="The project folder")


def _audit(outcome: str, folder: str) -> None:
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="cli",
            operation=f"project_hooks_consent.{outcome}",
            outcome=outcome,
            source="cli",
            resources=folder[:200],
        )
    except Exception:  # noqa: BLE001 - an audit failure must not fail the command
        pass


def _shown(value: object) -> str:
    """*value* as one terminal line that reads as it is written.

    The repository chose these bytes, and the owner reads them here before a yes: a
    control or invisible character (an escape sequence, a carriage return, a bidi
    override) could make a command read as another. Such a text is printed with
    every character beyond plain ASCII escaped, so nothing in it is hidden or cut.
    """
    from kiro_crew.terminal_safe import reads_as_written

    text = str(value)
    if reads_as_written(text) and "\r" not in text and "\n" not in text:
        return text
    return text.encode("unicode_escape").decode("ascii")


def _cut_row(item: Any) -> bool:
    from kiro_crew.agent_sdk.claude_skill_hooks import CUT_PREFIX

    return any(k.startswith(CUT_PREFIX) for k in item.keys)


def _unshown_row(item: Any) -> bool:
    from kiro_crew.agent_sdk.claude_skill_hooks import UNSHOWN_PREFIX

    return any(k.startswith(UNSHOWN_PREFIX) for k in item.keys)


def _status(folder: str) -> int:
    from kiro_crew.agent_sdk.claude_project_settings_gate import folder_hold
    from kiro_crew.security import redact_credentials

    held = folder_hold(folder).files
    if not held:
        print(f"Nothing held in {_shown(folder)}: its Claude Code settings load as they are.")
        return 0
    from kiro_crew.agent_sdk.claude_skill_hooks import SKILL_HOOKS_NAME, UNSHOWN_PREFIX, repack

    for item in held:
        keys = ", ".join(_shown(k) for k in item.keys)
        print(f"held: {_shown(item.path)} sets {keys}")
        for key, value in item.values:
            print(f"   sets {_shown(key)}: {_shown(redact_credentials(value)[0])}")
        hooks: list[tuple[str, str]] = list(item.hooks)
        if item.path.name == SKILL_HOOKS_NAME:
            # A skill file's rows are redacted whole, then packed again: a
            # credential split across rows would not be recognised in any one row.
            hooks = repack(hooks, lambda text: redact_credentials(text)[0])
        for event, command in hooks:
            print(f"   runs on {_shown(event)}: {_shown(redact_credentials(command)[0])}")
        for k in item.keys:
            if k.startswith(UNSHOWN_PREFIX):
                where = os.path.join(str(item.folder), *k[len(UNSHOWN_PREFIX) : -1].split("/"))
                print(f"   too long to show here: read {_shown(where)} yourself first")
    # Each file is covered by its own folder's yes: a repository root's
    # settings.local.json by the root's, not the sub-folder's.
    # A folder with a skills row whose scan was cut cannot load its project tier
    # after an allow either: that row has no digest, so no allow is offered there.
    # Nor is one offered for a folder whose hook text this status could not show.
    cut = {str(item.folder) for item in held if _cut_row(item) or _unshown_row(item)}
    for owner in dict.fromkeys(str(item.folder) for item in held):
        if owner not in cut:
            print(
                f"To let them load: kirocrew project-settings allow {_shown(shell_quoted(owner))}"
            )
    return 0


def run(args: argparse.Namespace) -> None:
    sys.exit(_run(args))


def _run(args: argparse.Namespace) -> int:
    from kiro_crew import project_hooks_consent
    from kiro_crew.cloud.aws import _in_agent_session

    action = getattr(args, "project_settings_action", None)
    folder = str(getattr(args, "folder", "") or "")
    if action is None:
        print("Usage: kirocrew project-settings {status,allow,hold} <folder>", file=sys.stderr)
        return 2
    key = project_hooks_consent.folder_key(folder)
    if key is None:
        print(f"❌ {_shown(folder)} is not an existing folder.", file=sys.stderr)
        return 1
    if action == "status":
        return _status(key)
    if _in_agent_session():
        _audit("denied", key)
        print(
            "❌ Only you can change this, from your own terminal: this command was run "
            "from inside an agent session.",
            file=sys.stderr,
        )
        return 1
    if action == "allow":
        from kiro_crew.agent_sdk.claude_project_settings_gate import folder_hold

        # A row the scan could not check whole has no digest, so no yes covers it:
        # refused before anything is saved, not after.
        blocked = [
            i
            for i in folder_hold(key).files
            if _cut_row(i) and project_hooks_consent.folder_key(i.folder) == key
        ]
        if blocked:
            for item in blocked:
                keys = ", ".join(_shown(k) for k in item.keys)
                print(f"❌ Not saved: {_shown(item.path)} {keys}", file=sys.stderr)
            return 1
    try:
        if action == "allow":
            # Only what ``status`` showed: the Claude settings files.
            project_hooks_consent.set_choice(key, True, tier=project_hooks_consent.TIER_CLAUDE)
        else:
            project_hooks_consent.set_choice(key, False)
    except (ValueError, OSError, project_hooks_consent.StoreFull) as exc:
        print(f"❌ Could not record the choice: {_shown(exc)}", file=sys.stderr)
        return 1
    _audit("enabled" if action == "allow" else "disabled", key)
    if action == "allow":
        from kiro_crew.agent_sdk.claude_project_settings_gate import folder_hold

        left = folder_hold(key).files
        cut = {str(item.folder) for item in left if _cut_row(item)}
        if left:
            # A file of another folder (a repository root's), or one no yes can
            # cover (not a regular file, or past the size bound).
            for item in left:
                owner = project_hooks_consent.folder_key(item.folder) or str(item.folder)
                fix = (
                    f" (run: kirocrew project-settings allow {_shown(shell_quoted(owner))})"
                    if owner != key and str(item.folder) not in cut
                    else ""
                )
                keys = ", ".join(_shown(k) for k in item.keys)
                print(f"❌ still held: {_shown(item.path)} {keys}{fix}", file=sys.stderr)
            return 1
        print(f"✅ {_shown(key)}: its settings load from the next session, until they change.")
    else:
        print(
            f"✅ {_shown(key)}: its settings are held again from the next session. Project "
            "settings it shares with other worktrees of its repository are off there too."
        )
    return 0
