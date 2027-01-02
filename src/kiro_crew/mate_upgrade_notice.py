"""The one notice a crewmate moved onto its worker at upgrade gives its user.

The migration marks it owed; ``mate_thread_wakes`` delivers it once, after an
``O_EXCL`` marker claim. A crewmate the migration left where it was owes its
own notice, naming why, through the same claim. Blocking file I/O.
"""

from __future__ import annotations

import json
import logging
import os
import time
from contextlib import suppress

from kiro_crew import crewmate_prompts
from kiro_crew import members as members_mod
from kiro_crew.member_folder import open_member_folder

logger = logging.getLogger(__name__)

#: Written by the migration for each crewmate it moved.
NOTICE_OWED_FILENAME = "worker_notice_owed.json"
#: Claimed once, right before the notice is delivered.
NOTICE_CLAIMED_FILENAME = "worker_notice_claimed.json"

#: The envelope the hidden notice turn opens with.
WORKER_UPGRADE_PREFIX = "[Worker upgrade]"

NOTICE_PROMPT = WORKER_UPGRADE_PREFIX + crewmate_prompts.text("upgrade_notice")

#: Written by the migration for each crewmate it left where it was, with why.
KEPT_OWED_FILENAME = "worker_kept_owed.json"
#: Claimed once, right before that notice is delivered.
KEPT_CLAIMED_FILENAME = "worker_kept_claimed.json"

#: Written by ``mate_policy_repair`` for each moved crewmate whose old agent's
#: restrictions it put back, with what it did.
POLICY_OWED_FILENAME = "worker_policy_owed.json"
#: Claimed once, right before that notice is delivered.
POLICY_CLAIMED_FILENAME = "worker_policy_claimed.json"


def policy_notice_prompt(change: str, *, fresh: bool = False) -> str:
    """The hidden turn that tells a crewmate's user its old restrictions apply again.

    *fresh*: the crewmate moved at this start, so no earlier work ran without them.
    """
    piece = "upgrade_notice_held" if fresh else "upgrade_notice_policy"
    return WORKER_UPGRADE_PREFIX + crewmate_prompts.fill(piece, change=change)


def mark_policy_owed(name: str, change: str, *, held: bool = False, fresh: bool = False) -> None:
    """Record that crewmate *name* owes its user the restored-restrictions *change*. Never raises.

    *held* says some restriction could not be carried and now asks a person
    (``mate_held_rules``): the dashboard bell gets a note too, with a link to the Bot.
    """
    try:
        record: dict[str, object] = {"member": name, "change": change}
        if held:
            record["held"] = True
        if fresh:
            record["fresh"] = True
        _write_owed(name, POLICY_OWED_FILENAME, record)
    except Exception:  # noqa: BLE001 - no notice is the safe direction
        logger.warning("could not record the policy notice owed by %r", name, exc_info=True)


def owe_another_policy_notice(name: str, change: str, *, held: bool = False) -> None:
    """:func:`mark_policy_owed` for a crewmate that may have been told once already.

    A notice already claimed is owed again, with only *change*; one still pending keeps
    its own change beside *change*, so neither is lost. Never raises.
    """
    try:
        with open_member_folder(members_mod.member_slug(name)) as folder:
            try:
                os.stat(folder.leaf(POLICY_CLAIMED_FILENAME), dir_fd=folder.fd)
                claimed = True
            except FileNotFoundError:
                claimed = False
            pending: dict[str, object] = {}
            if not claimed:
                try:
                    with open(
                        folder.leaf(POLICY_OWED_FILENAME),
                        encoding="utf-8",
                        opener=lambda p, f: os.open(p, f, dir_fd=folder.fd),
                    ) as fh:
                        read = json.load(fh)
                except FileNotFoundError:
                    read = None
                except (OSError, ValueError):
                    logger.warning(
                        "could not read the pending policy notice for %r", name, exc_info=True
                    )
                    return
                if isinstance(read, dict) and read.get("member") == name:
                    pending = read
            earlier = pending.get("change")
            record: dict[str, object] = {
                "member": name,
                "change": f"{earlier}; and {change}" if isinstance(earlier, str) else change,
            }
            if held or pending.get("held") is True:
                record["held"] = True
            folder.write(POLICY_OWED_FILENAME, json.dumps(record) + "\n")
            if claimed:
                os.unlink(folder.leaf(POLICY_CLAIMED_FILENAME), dir_fd=folder.fd)
    except Exception:  # noqa: BLE001 - no notice is the safe direction
        logger.warning("could not record another policy notice for %r", name, exc_info=True)


def claim_policy_notice(slug: str, member: str) -> tuple[str, bool]:
    """Claim *member*'s restored-restrictions notice once: its prompt (``""`` when none
    is owed) and whether a limit is held for a person."""
    record = _claim(slug, member, POLICY_OWED_FILENAME, POLICY_CLAIMED_FILENAME)
    change = record.get("change") if record else None
    if not (isinstance(change, str) and change):
        return "", False
    fresh = bool(record and record.get("fresh") is True)
    return policy_notice_prompt(change, fresh=fresh), bool(record and record.get("held") is True)


def kept_notice_prompt(reason: str) -> str:
    """The hidden turn that tells a crewmate's user why it was not moved."""
    return WORKER_UPGRADE_PREFIX + crewmate_prompts.fill("upgrade_notice_kept", reason=reason)


def _write_owed(name: str, filename: str, record: dict[str, object]) -> None:
    """Write *record* as *filename* in crewmate *name*'s folder, through the held folder."""
    with open_member_folder(members_mod.member_slug(name)) as folder:
        folder.write(filename, json.dumps(record) + "\n")


def notice_prompt(changes: str = "") -> str:
    """The hidden turn that tells a moved crewmate's user; *changes* names what moved differently."""
    if not changes:
        return NOTICE_PROMPT
    return NOTICE_PROMPT + crewmate_prompts.fill("upgrade_notice_changes", changes=changes)


def mark_notice_owed(name: str, changes: str = "") -> None:
    """Record that crewmate *name* owes its upgrade notice, naming *changes*. Never raises.

    *changes* is the migration's own sentence on what the move did not carry over
    and what it withheld; empty when the worker grants exactly what the old agent did.
    """
    try:
        record: dict[str, object] = (
            {"member": name, "changes": changes} if changes else {"member": name}
        )
        _write_owed(name, NOTICE_OWED_FILENAME, record)
    except Exception:  # noqa: BLE001 - no notice is the safe direction
        logger.warning("could not record the upgrade notice owed by %r", name, exc_info=True)


def mark_kept_owed(name: str, reason: str) -> None:
    """Record that crewmate *name*, left where it was, owes its user *reason*. Never raises."""
    try:
        _write_owed(name, KEPT_OWED_FILENAME, {"member": name, "reason": reason})
    except Exception:  # noqa: BLE001 - no notice is the safe direction
        logger.warning("could not record the kept notice owed by %r", name, exc_info=True)


def clear_kept_owed(name: str) -> None:
    """Drop crewmate *name*'s unclaimed kept notice: it has moved. Never raises."""
    try:
        with open_member_folder(members_mod.member_slug(name)) as folder:
            with suppress(FileNotFoundError):
                os.unlink(folder.leaf(KEPT_OWED_FILENAME), dir_fd=folder.fd)
    except Exception:  # noqa: BLE001 - the moved-notice guard in claim_kept_notice still holds
        logger.warning("could not clear the kept notice owed by %r", name, exc_info=True)


def _claim(slug: str, member: str, owed: str, claimed: str) -> dict | None:
    """The owed record, claimed once; ``None`` when not owed or already claimed.

    The owed record must name this member. ``O_CREAT | O_EXCL`` on the claim
    marker is the guard: atomic across tasks and processes. The record is read
    by path (a read only); the marker is created in the held member folder.
    """
    try:
        directory = members_mod.member_dir(slug)
        record = json.loads((directory / owed).read_text(encoding="utf-8"))
    except (OSError, ValueError, members_mod.MemberSlugError):
        return None
    if not isinstance(record, dict) or record.get("member") != member:
        return None
    try:
        with open_member_folder(slug) as folder:
            fd = os.open(
                folder.leaf(claimed),
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
                dir_fd=folder.fd,
            )
    except FileExistsError:
        return None
    except (OSError, members_mod.MemberSlugError):
        logger.warning("could not claim the upgrade notice for %r", member, exc_info=True)
        return None
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"member": member, "ts": time.time()}, fh)
    return record


def claim_notice(slug: str, member: str) -> bool:
    """Claim *member*'s owed notice once. True exactly once, and only when owed."""
    return bool(claim_notice_prompt(slug, member))


def claim_notice_prompt(slug: str, member: str) -> str:
    """Claim *member*'s owed notice once: its prompt, ``""`` when not owed or claimed.

    The prompt names what changed when the migration recorded it (:func:`notice_prompt`),
    so a move that dropped or withheld something is told in this one notice.
    """
    record = _claim(slug, member, NOTICE_OWED_FILENAME, NOTICE_CLAIMED_FILENAME)
    if record is None:
        return ""
    changes = record.get("changes")
    return notice_prompt(changes if isinstance(changes, str) else "")


def claim_kept_notice(slug: str, member: str) -> str:
    """Claim *member*'s kept notice once: its prompt, or ``""`` when none is owed.

    Never once the crewmate has moved (its moved notice is owed or claimed),
    even if a kept record from an earlier start was left behind.
    """
    try:
        directory = members_mod.member_dir(slug)
    except members_mod.MemberSlugError:
        return ""
    if (directory / NOTICE_OWED_FILENAME).exists() or (
        directory / NOTICE_CLAIMED_FILENAME
    ).exists():
        return ""
    record = _claim(slug, member, KEPT_OWED_FILENAME, KEPT_CLAIMED_FILENAME)
    reason = record.get("reason") if record else None
    return kept_notice_prompt(reason) if isinstance(reason, str) and reason else ""
