"""``kirocrew config pending``: apply or discard a settings file changed outside Kiro Crew.

Where the sandbox seals the keystone files, a file whose on-disk bytes differ from its
endorsed copy is pending (``config.loosening_provenance.pending_changes``): it keeps
loading as the endorsed copy and its ordinary saves are refused until the owner decides.
Settings > Security is where the dashboard decides; this command is the same decision
for a gateway running without the dashboard (``--slack-only``). Apply and Discard run
the Settings routes' own writer (``dashboard.handlers.config_pending.resolve_pending``)
and name the version the owner was shown, so a later edit cannot ride the decision.

Owner only: no agent or MCP tool names it, and Apply and Discard refuse inside a Kiro
Crew sandbox, whose read-only bind on the endorsed copies refuses the write anyway.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import NoReturn

from kiro_crew import sandbox_launch_mark
from kiro_crew.config import loosening_provenance as lp
from kiro_crew.sel import sel


def pending_cmd(args: argparse.Namespace) -> None:
    action = getattr(args, "pending_action", None) or "list"
    if action == "list":
        _list()
    else:
        _resolve(args.file, apply=action == "apply", signature=args.signature)


def _list() -> None:
    pending = lp.pending_changes()
    if not pending:
        print("Nothing is held for review.")
    for entry in pending:
        leaf, signature = entry["leaf"], entry["signature"]
        if entry["removed"]:
            print(f"{leaf} was removed outside Kiro Crew; the saved version stays in effect.")
        elif not entry["disk_valid"]:
            print(
                f"{leaf} was changed outside Kiro Crew and is not valid JSON; "
                "it can only be discarded."
            )
        else:
            print(f"{leaf} was changed outside Kiro Crew; the saved version stays in effect.")
            for row in entry["changes"]:
                print(f"  {lp.change_line(row)}")
            if not entry["changes"] and not entry["truncated"]:
                # The bytes differ and no key does, as Settings > Security says it.
                print("  No setting changed; only the file's layout is different.")
            if entry["truncated"]:
                print("  (more changes not shown)")
            print(f"  Apply:   kirocrew config pending apply {leaf} {signature}")
        print(f"  Discard: kirocrew config pending discard {leaf} {signature}")


def _resolve(leaf: str, *, apply: bool, signature: str) -> None:
    from kiro_crew.config.loader import ConfigReadError, ConfigWriteRefused
    from kiro_crew.dashboard.handlers import config_pending
    from kiro_crew.dashboard.handlers.computer_use import StateCorruptError
    from kiro_crew.dashboard.handlers.security_audit import ConfigCorruptError

    op = config_pending.OP_APPLY if apply else config_pending.OP_DISCARD
    if sandbox_launch_mark.launched_in_sandbox():
        _refuse(
            op,
            f"{leaf}=sandboxed",
            "Run this from your own terminal: inside the agent sandbox a change to the "
            "files that confine the agent can be neither applied nor discarded.",
        )
    # Only a file listed at this version is resolved; this is also what limits the file
    # name to a protected leaf. Off the event loop, so the host check is the writer's.
    if not any(p["leaf"] == leaf and p["signature"] == signature for p in lp.pending_changes()):
        _refuse(op, f"{leaf}=changed", _not_pending(leaf))
    try:
        # The config watcher adopts every key a config Apply moves but a restart-marked
        # one. Both views are read before the write and bound to the listed version, so
        # a save landing after it is never named as this Apply's.
        restart_keys = _apply_restart_keys(leaf, signature) if apply else []
        restart = asyncio.run(config_pending.resolve_pending(None, leaf, apply, signature))
    except lp.PendingChanged:
        _refuse(op, f"{leaf}=changed", _not_pending(leaf))
    except lp.PendingInvalid:
        _refuse(op, f"{leaf}=invalid", f"{leaf} is not valid JSON, so it cannot be applied.")
    except lp.PendingRemoved:
        _refuse(op, f"{leaf}=removed", f"{leaf} was removed; discard to put it back.")
    except ConfigWriteRefused as exc:
        _refuse(op, f"{leaf}=refused", f"{leaf} was not changed: {exc}")
    except (ConfigReadError, ConfigCorruptError, StateCorruptError, OSError) as exc:
        _refuse(op, f"{leaf}=unwritable", f"{leaf} could not be written: {exc}", outcome="error")
    _audit(op, "ok", leaf)
    if not apply:
        print(f"✅ Discarded the outside change to {leaf}; the saved version is back.")
        return
    print(f"✅ Applied the outside change to {leaf}.")
    if restart:
        print("Restart the gateway for a running instance to pick it up.")
    elif restart_keys:
        print(
            "Restart the gateway for a running instance to pick up: "
            + ", ".join(restart_keys)
            + " (kirocrew restart)"
        )


_ABSENT = object()


def _apply_restart_keys(leaf: str, signature: str) -> list[str]:
    """The restart-marked keys whose loaded value an Apply of *leaf* at *signature* moves.

    ``[]`` for a leaf other than ``config.json`` or ``config.local.json``. *before* is
    each file as the loader reads it now (a pending one as its endorsed copy); *after*
    swaps in *leaf*'s listed on-disk version. Each merges ``config.local.json`` over
    ``config.json`` and reads a renamed key's older spelling under its current name,
    as the load does.
    """
    from kiro_crew.config.loader_locations import (
        config_local_path,
        config_path,
        read_endorsed_config_text,
    )
    from kiro_crew.config.resolution import _canonical_renamed_keys, _deep_merge

    paths = {lp.LEAF_CONFIG: config_path(), lp.LEAF_CONFIG_LOCAL: config_local_path()}
    if leaf not in paths:
        return []

    def loaded(path: Path) -> dict:
        # Parsed as the listing parses a leaf, so its nesting bound holds for the walk.
        try:
            return lp._parse_object(read_endorsed_config_text(path).encode("utf-8")) or {}
        except (OSError, ValueError):
            return {}

    before: dict = {}
    after: dict = {}
    for name, path in paths.items():
        doc = loaded(path)
        before = _deep_merge(before, doc)
        if name == leaf:
            # Refuses as the writer does: changed since listed, removed, or not an object.
            doc = lp.read_pending_disk(leaf, signature)
        after = _deep_merge(after, doc)
    return _restart_keys(_canonical_renamed_keys(before), _canonical_renamed_keys(after))


def _restart_keys(before: dict, after: dict) -> list[str]:
    """Each restart-marked key whose loaded value moved, named as the listing names a key.

    Walked as the listing's diff walks: a section added, removed or replaced whole moves
    every key beneath it, each checked as ``config set`` checks the key it addresses.
    """
    from kiro_crew.cli_config import _addressable_key
    from kiro_crew.config.schema import requires_restart
    from kiro_crew.user_json import strict_json_equal

    keys: list[str] = []

    def note(path: list[str]) -> None:
        addressable = _addressable_key(tuple(path))
        if not addressable or not requires_restart(addressable):
            return
        # JSON-quoted, as ``lp.change_line`` quotes it: a key the edit wrote cannot drive
        # the terminal.
        shown = json.dumps(".".join(lp._shown_path(path)))
        if shown not in keys:
            keys.append(shown)

    def leaves(value: object, path: list[str]) -> None:
        if isinstance(value, dict) and value:
            for key in sorted(value, key=str):
                leaves(value[key], path + [str(key)])
        elif value is not _ABSENT:
            note(path)

    def walk(old: object, new: object, path: list[str]) -> None:
        if isinstance(old, dict) and isinstance(new, dict):
            for key in sorted(set(old) | set(new), key=str):
                walk(old.get(key, _ABSENT), new.get(key, _ABSENT), path + [str(key)])
            return
        if old is not _ABSENT and new is not _ABSENT and strict_json_equal(old, new):
            return
        leaves(old, path)
        leaves(new, path)

    walk(before, after, [])
    return keys


def _not_pending(leaf: str) -> str:
    return (
        f"{leaf} is not held for review at that version. "
        "Run `kirocrew config pending` to see what is."
    )


def _refuse(op: str, resources: str, message: str, *, outcome: str = "denied") -> NoReturn:
    _audit(op, outcome, resources)
    print(f"❌ {message}", file=sys.stderr)
    sys.exit(1)


def _audit(op: str, outcome: str, resources: str) -> None:
    sel().log_api_access(
        caller="cli", operation=op, outcome=outcome, source="cli", resources=resources
    )
