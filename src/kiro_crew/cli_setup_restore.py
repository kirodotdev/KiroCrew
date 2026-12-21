"""First-run memory restore from the owner's terminal, before starting the new home.

The source home supplies the existing Kiro sign-in. Neither the picker nor normal
setup creates the destination; the installer publishes it exclusively after staging.
"""

from __future__ import annotations

import os
import re
import stat
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from kiro_crew import platform_compat, sandbox_launch_mark, workload_identity
from kiro_crew.auth.bridge import default_token_store
from kiro_crew.auth.store import TokenStore
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.paths import (
    peek_data_home,
    scratch_root_owner_refusal,
    scratch_root_writer_refusal,
)
from kiro_crew.constants import WINDOWS_DEVICE_STEMS
from kiro_crew.mcp_caller import SOURCE_PROTECTED, resolve_own_identity
from kiro_crew.memory_cloud_sync.cloud import CloudError, SyncRefused
from kiro_crew.memory_cloud_sync.restore_snapshot import InvalidSnapshot
from kiro_crew.platform import boot_platform
from kiro_crew.sandbox_unavailable import agent_confinement_evidence


class _Refused(Exception):
    """A fixed diagnostic safe to show to the operator. *code* names it for the dashboard."""

    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code


def _owner_terminal() -> None:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise _Refused("Run memory restore from your own interactive terminal.")
    if sandbox_launch_mark.launched_in_sandbox() or agent_confinement_evidence() is not None:
        raise _Refused("An agent shell cannot restore cloud memory.")
    if workload_identity.active():
        raise _Refused("Memory restore needs a person’s Kiro sign-in.")
    identity = resolve_own_identity()
    if identity.session_key or identity.failed or identity.source == SOURCE_PROTECTED:
        raise _Refused("Cannot establish a local operator outside an agent session.")


def _restore_available() -> None:
    """Refuse a host that cannot restore, before a home is inspected or a sign-in read."""
    from kiro_crew.memory_cloud_sync import control

    if not control.host_can_restore():
        raise _Refused(
            "Memory restore is not available on this operating system. "
            "It needs Linux or macOS. Nothing was restored."
        )


def _sync_allowed() -> None:
    """Refuse when this Crew's own controls turn account memory sync off.

    Called once the signed-in home's policy is installed and before anything is
    listed, so a refused restore sends no request. Each request asks again when it
    is sent (:func:`kiro_crew.memory_cloud_sync.cloud.still_allowed`), and a restore
    stopped there ends with the same sentence.
    """
    from kiro_crew.memory_cloud_sync import control

    refused = control.refusal(audit_tool="memory_restore_cli")
    if refused:
        raise _Refused(_sync_refused(refused))


def _sync_refused(refused: str) -> str:
    """What the owner is told for the answer *refused* of this Crew's own controls."""
    from kiro_crew.memory_cloud_sync import control

    if refused == control.OFF_POLICY:
        return (
            "Your administrator's security policy does not allow memory sync with the "
            f"Kiro account ({control.SCOPE}). Nothing was restored."
        )
    if refused == control.OFF_SETTING:
        return (
            f"Memory sync with the Kiro account is turned off in this Crew ({control.SETTING}). "
            "Turn it on to restore. Nothing was restored."
        )
    return "Could not read this Crew's settings. Nothing was restored."


def _destination(home: Path, name: str) -> Path:
    # A sibling, not an arbitrary path relative to the current directory or a
    # subdirectory inside a gateway's live home. Reserve device names on all OSes.
    if (
        not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", name)
        or name.lower() in WINDOWS_DEVICE_STEMS
    ):
        raise _Refused(
            "Choose a new directory name using letters, numbers, hyphens or underscores."
        )
    unsafe = _Refused("Use your own private, signed-in Crew data home in a directory you control.")
    if platform_compat.IS_WINDOWS:
        if (
            home.drive.startswith("\\\\")
            or platform_compat.first_linked_ancestor(home)
            or platform_compat.is_link_or_junction(home)
            or scratch_root_owner_refusal(home)
            or scratch_root_owner_refusal(home.parent)
            or scratch_root_writer_refusal(home)
        ):
            raise unsafe
    else:
        # getattr: os.geteuid is absent on Windows; -1 owns no file, so the check refuses there.
        uid = getattr(os, "geteuid", lambda: -1)()
        for part in (*reversed(home.parents), home):
            try:
                node = part.lstat()
            except OSError:
                raise unsafe from None
            if not stat.S_ISDIR(node.st_mode) or node.st_uid not in (0, uid):
                raise unsafe
            if part == home:
                if node.st_uid != uid or node.st_mode & 0o077:
                    raise unsafe
            elif part == home.parent:
                if node.st_uid != uid or node.st_mode & 0o022:
                    raise unsafe
            elif node.st_mode & 0o022 and not node.st_mode & stat.S_ISVTX:
                raise unsafe
    destination = home.with_name(name)
    try:
        destination.lstat()  # An empty dir or dangling link is occupied too.
    except FileNotFoundError:
        return destination
    raise _Refused("That data home already exists. Choose an unused directory name.")


_T = TypeVar("_T")


def _as_signed_in_owner(
    store: TokenStore, action: Callable[[], _T], expected: str | None = None, *, wait: bool = True
) -> tuple[str, _T]:
    """Bind one synchronous operation to a completed sign-in, not its display label.

    Local KAS keeps pending approvals and profile choices in memory, outside the
    vault. Its sign-in generation moves just before the approved token is saved,
    so a generation alone cannot prove there is a credential to use.

    A logout/login takes this same lock. The cloud call may renew its credential
    under a refresh lock (the vault's supported lock order); do not hold the
    sign-out lock while the owner is at the prompt.

    With ``wait=False`` a lock somebody else holds is a refusal (``in_progress``)
    and *action* does not run: a gateway start must not wait behind a restore that
    keeps the lock for its whole download.
    """
    result: tuple[str, _T] | None = None

    def run() -> None:
        nonlocal result
        generation = store.signin_generation()
        if expected is not None and expected != generation:
            raise _Refused(
                "The Kiro sign-in changed. Run setup again to choose a backup.", "sign_in_changed"
            )
        token = store.resolve()
        if (
            not generation
            or token is None
            or not token.is_usable()
            or store.refresh_rejected_strict(token.identity)
            or store.refused_in_process(token)
        ):
            raise _Refused(
                "Sign in with `kirocrew kas login` in your current home first.", "not_signed_in"
            )
        result = generation, action()

    if wait:
        store.with_signout_lock(run)
    elif not store.try_with_signout_lock(run):
        raise _Refused("The Kiro sign-in is in use by another command. Try again.", "in_progress")
    assert result is not None
    return result


def _shown_label(label: str) -> str:
    # Labels are cloud data, never a place to show paths, URLs, control sequences
    # or a credential-shaped value. Keep the numbered choice even for a bad label.
    from kiro_crew.memory_cloud_sync.restore_remote import safe_label

    return safe_label(label) or "Unnamed instance"


def _pick(instances: dict[str, str]) -> str | None:
    if not instances:
        print("No Crew memory backups were found for this sign-in.")
        return None
    choices = list(instances.items())
    labels = [_shown_label(label) for _, label in choices]
    counts = Counter(labels)
    for index, ((instance_id, _), label) in enumerate(zip(choices, labels, strict=True), 1):
        # Hostnames repeat. Show a stable discriminator only for repeated labels.
        suffix = (
            f" ({instance_id})"
            if counts[label] > 1 and re.fullmatch(r"[0-9a-f]{32}", instance_id)
            else ""
        )
        print(f"  {index}. {label}{suffix}")
    answer = input(
        "Restore memory from which instance? Enter a number, or press Enter to cancel: "
    ).strip()
    if not answer:
        print("Restore cancelled.")
        return None
    for index, (instance_id, _) in enumerate(choices, 1):
        if answer == str(index):
            return instance_id
    raise _Refused("Choose a number from the list. Nothing was restored.")


def restore_memory(name: str) -> None:
    """Run the restore-only setup branch. Never fall through to the normal wizard."""
    try:
        _restore_available()
        home = peek_data_home()
        # Identity resolution can consult files in the current home. Verify it
        # exists and belongs to the operator BEFORE that lookup can create it.
        destination = _destination(home, name)
        _owner_terminal()
        boot_platform(KiroCrewConfig.load())  # Honor the signed-in home's edition policy.
        from kiro_crew.memory_cloud_sync.restore import list_instances, restore_instance
        from kiro_crew.memory_cloud_sync.service import _shared_crew

        if _shared_crew():
            raise _Refused("Restore needs a verified personal Crew home.")
        _sync_allowed()
        store = default_token_store()
        generation, instances = _as_signed_in_owner(store, list_instances)
        selected = _pick(instances)
        if selected is None:
            return
        _destination(home, name)  # A gateway may have claimed the name while we waited.
        _, count = _as_signed_in_owner(
            store, lambda: restore_instance(selected, destination=destination), generation
        )
    except _Refused as exc:
        raise SystemExit(str(exc)) from None
    except (EOFError, KeyboardInterrupt):
        raise SystemExit("Memory restore interrupted.") from None
    except InvalidSnapshot as exc:
        # This type carries only the line number, never the rejected record.
        raise SystemExit(f"{exc} Nothing was restored.") from None
    except SyncRefused as exc:
        # Turned off, or forbidden, after the entry check: the request was not sent.
        raise SystemExit(_sync_refused(exc.kind)) from None
    except CloudError as exc:
        message = {
            "kiro_region_unsupported": "No verified Kiro Files endpoint for this sign-in region.",
            "account_unverified": "Could not verify the source account. Nothing was restored.",
            "gone": "The memory snapshot expired. Wait for a new snapshot and try again.",
            "conflict": "The source changed. Wait for an updated snapshot and try again.",
            "not_found": "The selected backup is no longer available to this sign-in.",
        }.get(exc.kind, "Could not verify the cloud backup. Nothing was restored.")
        raise SystemExit(message) from None
    except Exception:
        # An upstream or filesystem exception can contain a URL, path, or token.
        raise SystemExit(
            "Could not complete memory restore. Check your sign-in and the new home before trying again."
        ) from None
    print(
        f"Restored {count:d} memory records. Set KIROCREW_HOME to the new directory "
        "before running setup or starting Crew."
    )
