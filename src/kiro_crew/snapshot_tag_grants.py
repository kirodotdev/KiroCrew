"""The ``tag-grants`` snapshot component: agent tag write grants, carried as pending.

Each row of the protected grant store (``tag-grants/agent-tag-policy.json``) is
signed with a key certified by the source install's own secret, so the file
cannot be copied to another host and no restore may sign it there: that would
mint agent authority from a bundle's bytes. Instead a snapshot carries each
custom grant's POLICY only (``{"policy": ...}`` per tag, no status bit),
unsigned, in :data:`CARRIED_TAG_GRANTS` at the bundle
root, and a restore writes it to the pending list inside the same protected
leaf (:func:`kiro_crew.dashboard.chat_tag_grants.add_pending_grants`). Every
restored custom tag stays human-only until the dashboard owner confirms its
carried policy in the tag manager, and only that confirmation signs a grant,
with the restoring host's key.

Both directions are skipped inside a Kiro Crew sandbox, where the ``tag-grants``
leaf is masked: a sandboxed process sees an empty stand-in, not the store.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from kiro_crew import sandbox_launch_mark
from kiro_crew.snapshot_components import _CARRIED_DOCUMENT_COMPONENTS, _MAX_CARRIED_BYTES

#: The bundle-root file the component carries. Never a data-home path: a restore
#: never installs it, it reads it.
CARRIED_TAG_GRANTS = _CARRIED_DOCUMENT_COMPONENTS["tag-grants"]


def stage_carried_grants(mc: Path, stage: Path, record_skip: Callable[[str, str], None]) -> None:
    """Write *mc*'s verified custom grants, unsigned, into the staging tree *stage*."""
    from kiro_crew import pinned_fs
    from kiro_crew.dashboard import chat_tag_grants

    if sandbox_launch_mark.launched_in_sandbox():
        record_skip(pinned_fs.SKIP_MASKED_BY_SANDBOX, str(mc / "tag-grants"))
        return
    try:
        carried = chat_tag_grants.carried_grants_from_store(mc)
    except (OSError, chat_tag_grants.GrantStoreUnreadable):
        # An omission, not an empty set: `--keep` then keeps an older bundle that
        # still carries this host's grants instead of pruning it.
        record_skip(pinned_fs.SKIP_UNREADABLE_ENTRY, str(mc / "tag-grants"))
        return
    # Written even when empty, so the bundle carries the component it declares.
    document = {"version": 1, "grants": carried}
    (stage / CARRIED_TAG_GRANTS).write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def read_carried_grants(snap: Path) -> dict[str, str]:
    """The bundle's carried grants, validated, as ``{tag_id: policy}``; ``{}`` when none.

    Raises ``ValueError`` for a copy that is not a document this component writes,
    which the restore reports instead of recording any of it.
    """
    from kiro_crew.dashboard import chat_tag_grants

    src = snap / CARRIED_TAG_GRANTS
    if not src.exists():
        return {}
    if src.is_symlink() or not src.is_file() or src.stat().st_size > _MAX_CARRIED_BYTES:
        raise ValueError(f"{CARRIED_TAG_GRANTS} is not a regular file under the size bound")
    try:
        return chat_tag_grants.parse_carried_grants(json.loads(src.read_text(encoding="utf-8")))
    except (ValueError, RecursionError, chat_tag_grants.GrantStoreUnreadable) as exc:
        raise ValueError(f"{CARRIED_TAG_GRANTS} is not a carried-grants document: {exc}") from exc


def restore_pending_grants(snap: Path) -> None:
    """Add the bundle's carried grants to this host's pending list, and say so.

    Called after a restore succeeded. Only a tag in this host's ``tags.json`` as
    it stands then keeps its grant, and pending entries for tags absent from it
    are pruned. That file is the restored one only when the bundle carries it;
    otherwise it is this host's own. The check narrows what is offered, it is not
    the guard: ``tags.json`` is agent-writable, so an agent can add an id before
    or after a restore. What keeps a pending grant from authorizing anything is
    the dashboard owner's confirm, which shows the carried policy and is the only
    path that signs a grant. A failure here leaves every carried tag human-only,
    which is the state without this component, so it is reported and never
    turns a finished restore into a failed one.
    """
    from kiro_crew.dashboard import chat_tag_grants

    try:
        carried = read_carried_grants(snap)
    except (OSError, ValueError) as exc:
        print(f"  ↩️  tag-grants: not restored ({exc})")
        return
    if sandbox_launch_mark.launched_in_sandbox():
        if carried:
            print("  ↩️  tag-grants: not restored inside a sandbox; run the restore outside it")
        return
    try:
        known = chat_tag_grants.vocabulary_tag_ids()
    except (OSError, ValueError) as exc:
        if carried:
            print(f"  ↩️  tag-grants: not restored (the tag list could not be read: {exc})")
        return
    dropped = carried.keys() - known
    if dropped:
        print(
            f"  ↩️  tag-grants: {len(dropped)} agent permission(s) not restored: "
            "no such tag on this computer"
        )
        carried = {tag_id: policy for tag_id, policy in carried.items() if tag_id in known}
    # A tag this computer already settled has a grant row: the tag manager never
    # offers a pending entry for it, so one would only linger, unconfirmable.
    chat_tag_grants.refresh_cache()
    with_row = {tag_id for tag_id in known if chat_tag_grants.has_grant_row(tag_id)}
    settled = carried.keys() & with_row
    if settled:
        print(
            f"  ↩  tag-grants: {len(settled)} agent permission(s) not restored: "
            "the tag already has a permission on this computer"
        )
        carried = {tag_id: policy for tag_id, policy in carried.items() if tag_id not in settled}
    try:
        # Always, even with nothing left to add: this is what prunes pending
        # entries for tags that left the list without the delete route, or
        # that this computer settled since.
        chat_tag_grants.add_pending_grants(carried, keep=known - with_row)
    except (OSError, RuntimeError) as exc:
        print(f"  ↩️  tag-grants: could not record the carried grants ({exc})")
        return
    if not carried:
        return
    print(
        f"  ✅ tag-grants: {len(carried)} agent permission(s) carried as pending. "
        "Confirm each one in the tag manager; until then those tags are human-only."
    )
