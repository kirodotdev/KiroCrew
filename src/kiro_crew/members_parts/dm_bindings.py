"""The crew-to-thread binding of a member's DM thread, kept under ``member-records/``.

Its containment-checked path, the read and the atomic write, the slug a DM slot key
names, the resolution of a slot without letting a newer generation adopt its history,
and the crewmate identity a session or a request may claim through it.

:mod:`kiro_crew.members` stays the import path and the patch surface; see
:mod:`kiro_crew.members_parts`.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from kiro_crew import member_records, platform_compat
from kiro_crew.atomic_write import atomic_write, read_bytes_with_retry
from kiro_crew.members_parts.member_sessions import (
    _slot_part,
    is_member_session_key,
    member_slot_key,
)
from kiro_crew.members_parts.member_space import (
    DM_BINDINGS_DIR_NAME,
    DM_SLOT_KEY_PREFIX,
    MEMBER_NAME_MAX_CHARS,
    MEMORY_STORE_SLOT_SUFFIX,
    MemberSlugError,
    _stable_member_slug,
    slug_for_name,
    validate_slug,
)

# Logs under the facade's name, which operators and tests filter on.
logger = logging.getLogger("kiro_crew.members")


def dm_binding_path(slug: str) -> Path:
    """Absolute path to one member's DM-thread binding, containment-checked.

    Lives under the gateway-only ``member-records/`` leaf (see the note on
    ``DM_BINDINGS_DIR_NAME``): the OS sandbox masks it and agent file tools
    refuse it; the gateway opens it directly. One flat ``<slug>.json`` per
    member — the slug is already validated to a safe charset, so the filename
    cannot traverse. Does NOT create the directory; :func:`write_dm_binding`
    does on demand.
    """
    validate_slug(slug)
    root = member_records.records_dir(DM_BINDINGS_DIR_NAME).resolve()
    target = (root / f"{slug}.json").resolve()
    # Defence in depth behind validate_slug, mirroring member_dir: a symlinked
    # component must not land the binding outside its records directory.
    if target.parent != root and root not in target.parents:
        raise MemberSlugError(f"member slug {slug!r} escapes {root}")
    return target


def read_dm_binding(slug: str) -> dict | None:
    """Return a member's DM-thread binding, or ``None`` when absent/unusable.

    Total by contract, like :func:`read_activity`: a bad slug, a missing file,
    an unreadable file, or a malformed payload all read as "not bound" — the
    binding is idempotently re-creatable, so degrading to re-creation is
    always safe and the caller needs no try/except.

    Blocking file IO: call via ``asyncio.to_thread`` from async code. The read
    goes through :func:`read_bytes_with_retry`, which retries a transient
    Windows sharing violation (an AV/indexer handle on the file this
    function's write-side twin, :func:`write_dm_binding`, just atomically
    replaced) — off-loop only, matching this function's own calling contract.
    """
    data = _read_canonical_binding(slug)
    if data is None:
        return None
    outcome = _resolve_canonical_binding(slug, data)
    return outcome if isinstance(outcome, dict) else None


class DmBindingOutcome(Enum):
    """Non-binding answers: only confirmed absence permits pruning a reopen seed."""

    UNKNOWN = "unknown"
    CONFIRMED_ABSENT = "confirmed_absent"


def resolve_dm_binding_outcome(slot_key: str) -> dict | DmBindingOutcome:
    """Resolve one canonical read, distinguishing absence from uncertainty.

    Total and blocking: async callers must use ``asyncio.to_thread``.
    """
    try:
        slug = slug_from_dm_slot_key(slot_key)
        if slug is None:
            return DmBindingOutcome.UNKNOWN
        data = _read_canonical_binding(slug)
        if data is None or data["slot_key"] != slot_key:
            return DmBindingOutcome.UNKNOWN
        return _resolve_canonical_binding(slug, data, require_healthy_config=True)
    except Exception:
        return DmBindingOutcome.UNKNOWN


def _resolve_canonical_binding(
    slug: str, data: dict, *, require_healthy_config: bool = False
) -> dict | DmBindingOutcome:
    """The crewmate check :func:`read_dm_binding` and :func:`resolve_dm_binding_outcome` share.

    The resolved binding, or a :class:`DmBindingOutcome` when it does not resolve to one
    crewmate.
    """
    # And the member must actually BELONG to this slug: a tampered binding file
    # for slug A naming crew B (a real, registered crew whose slug
    # differs) would otherwise pin A's thread — and A's restored transcript —
    # to B's identity. Colliding names are fine: every name that slugifies to
    # this slug passes; anything else reads as absent.
    if data.get("member_id") == slug:
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG
        from kiro_crew.execution_context import member_config_for_id

        try:
            config = KiroCrewConfig.load()
        except ValueError:
            return DmBindingOutcome.UNKNOWN
        # A unique match resolves whatever the health markers say: they stay
        # sticky until restart, so a boot read that failed mid-write would
        # otherwise block every later retry. Two matches are never absence.
        try:
            alias, _ = member_config_for_id(config, slug)
        except ValueError:
            pass
        else:
            data["member"] = alias
            return data
        if any(getattr(m, "member_id", "") == slug for m in config.agents.values()):
            return DmBindingOutcome.UNKNOWN
        # No match: either lost file, or an agents/whole-config marker, can
        # hide the crewmate. Unrelated degraded sections do not hide agents.
        if require_healthy_config and (
            config._base_unreadable
            or config._overlay_unreadable
            or config.degraded_sections & {"agents", DEGRADED_WHOLE_CONFIG}
        ):
            return DmBindingOutcome.UNKNOWN
        return DmBindingOutcome.CONFIRMED_ABSENT
    elif slug_for_name(data["member"]) != slug:
        return DmBindingOutcome.UNKNOWN
    return data


def dm_binding_depends_on_config(slot_key: str) -> bool:
    """Whether *slot_key*'s binding is well formed on disk and names its crewmate by id.

    Such a binding resolves only through the Crew config (the crewmate whose
    ``member_id`` it names), so when :func:`read_dm_binding_for_slot` answers
    ``None`` for it, the answer is the config's at that moment, not the
    binding's: a config read that saw no such crewmate, or two. A restore that
    gets that answer keeps the thread for a later attempt instead of dropping
    it, since a config rewrite can bring the crewmate back. A binding that is
    absent, malformed or of another generation is not this case. Total and
    blocking file IO, like :func:`read_dm_binding`; reads no config.
    """
    slug = slug_from_dm_slot_key(slot_key)
    if slug is None:
        return False
    data = _read_canonical_binding(slug)
    return data is not None and data["slot_key"] == slot_key and data.get("member_id") == slug


def _read_canonical_binding(slug: str) -> dict | None:
    """The binding file's payload when it is well formed and canonical for *slug*.

    Everything :func:`read_dm_binding` checks before it resolves the crewmate;
    total in the same way.
    """
    try:
        path = dm_binding_path(slug)
    except (MemberSlugError, OSError, RuntimeError):
        # dm_binding_path touches the real filesystem (its one-time records move
        # creates directories), so an unreadable directory or a symlink loop
        # raises here. read_dm_binding never raises: every such state reads as
        # "not bound", which boot-time restore relies on.
        return None
    try:
        raw = read_bytes_with_retry(path).decode("utf-8")
    except (OSError, UnicodeError):
        # Invalid UTF-8 is the same totality case as an unreadable file: the
        # binding reads as absent, never as a 500 out of every member API.
        return None
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    # A binding is only usable if it names the thread's slot and the exact
    # member it belongs to. Slugification is lossy (two crew names can share
    # one slug and therefore one binding file), so the slug alone does not
    # attribute the thread: :func:`_resolve_canonical_binding` resolves the
    # crewmate from the payload, by a ``member_id`` equal to the slug (looked
    # up in the Crew config) or by a ``member`` name that slugifies to it.
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("slot_key"), str)
        or not data["slot_key"]
        or not isinstance(data.get("member"), str)
        or not data["member"]
    ):
        return None
    # The slot key is a pure derivation of the slug; any other value is a
    # malformed or tampered binding. Accepting it would let the binding point the
    # roster (and the page, which trusts `bound` rows enough to skip the
    # create POST) at an arbitrary unrelated session. Treat non-canonical as
    # absent — the thread endpoint then repairs it to the derived key.
    generation = data.get("memory_store", "")
    if not isinstance(generation, str):
        return None
    try:
        canonical = member_slot_key(slug, generation)
    except ValueError:
        return None
    if data["slot_key"] != canonical:
        return None
    return data


def write_dm_binding(
    slug: str,
    *,
    member: str,
    slot_key: str,
    memory_store: str = "",
    only_if_absent: bool = False,
) -> dict:
    """Persist a member's DM-thread binding atomically; return the record.

    ``slot_key`` must be the slug's own derivation — the same canonicality
    invariant :func:`read_dm_binding` enforces on the way back. Writing any
    other value would produce a binding that always reads as absent, so the
    mismatch is a caller bug worth failing loudly on.

    Raises :class:`MemberSlugError` on a bad slug and lets ``OSError``
    propagate: unlike the advisory activity log, the caller (the thread
    get-or-create endpoint) must know the binding did not land so it can
    report failure instead of advertising a thread that will not be found
    again.

    The write is atomic (unique temp file + rename), so a torn file is never
    observable, and fsynced, for the reason given at the write below.

    With *only_if_absent* the record is created only where no entry is at the path,
    through the no-replace publish of the crewmate files
    (``mate_config._publish_if_absent``: a synced ``0o600`` file published by
    ``owner_only_files.publish_staged_once``, on Windows by a rename that refuses a taken
    name), and the directory is synced after it. An
    entry already there (a file, a link, anything) is left byte for byte and
    ``FileExistsError`` is raised: this write works on the entry itself, not on what a
    link there resolves to. A link that leaves the records folder is refused earlier,
    by :func:`dm_binding_path`, with :class:`MemberSlugError`. The instance import
    writes this way, so it never replaces a binding that a thread open published
    first.
    """
    path = dm_binding_path(slug)
    if only_if_absent:
        # dm_binding_path returns what the name resolves to. A no-replace write must
        # refuse a link that stands at the name, never follow it, so it works on the
        # entry itself. With no link there the two paths are equal.
        path = member_records.records_dir(DM_BINDINGS_DIR_NAME).resolve() / f"{slug}.json"
    if slot_key != member_slot_key(slug, memory_store):
        raise ValueError(
            f"non-canonical dm binding slot_key {slot_key!r} for slug {slug!r} "
            f"(expected {member_slot_key(slug, memory_store)!r}); such a binding always reads back as absent"
        )
    binding = {
        "member_id": slug if _stable_member_slug(slug, member) else "",
        "member": member,
        "slug": slug,
        "slot_key": slot_key,
        "created_ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if memory_store:
        binding["memory_store"] = memory_store
    path.parent.mkdir(parents=True, exist_ok=True)
    # The records leaf is owner-only (the sandbox precreates it 0o700); a
    # parents=True mkdir would otherwise leave a default-mode directory chain.
    # Best-effort: the sandbox mask and the sensitive-path floor are the real fences, the mode is
    # defence in depth, and a chmod failure must not cost the thread its binding.
    for _dir in (path.parent, path.parent.parent):
        try:
            platform_compat.restrict_dir_to_owner(_dir)
        except OSError:
            logger.debug("could not tighten mode on %s", _dir, exc_info=True)
    text = json.dumps(binding, ensure_ascii=False)
    if only_if_absent:
        # The crewmate files' own staging, over the shared no-replace publish.
        from kiro_crew.atomic_write import fsync_dir
        from kiro_crew.mate_config import _publish_if_absent

        if not _publish_if_absent(path, text):
            raise FileExistsError(f"a DM binding is already at {path}")
        # As durable as the replacing write below: the staged file is synced before
        # the publish, and the directory entry after it.
        fsync_dir(path.parent, best_effort=True)
        return binding
    # fsync: the orphan-history guard REFUSES to rebind a slug whose binding is
    # gone but whose transcript survives, so a binding lost to a power failure
    # would strand the transcript behind member_binding_missing. The binding
    # must be at least as durable as the transcript it attributes.
    atomic_write(path, text, fsync=True)
    return binding


def slug_from_dm_slot_key(slot_key: str) -> str | None:
    """The member slug a DM slot key names, or ``None`` if it names no member.

    A V2 member opts into a memory store, and ``member_slot_key`` then appends
    ``.memory-<store>`` to the key. That suffix is part of the SLOT's identity,
    never of the slug, so every reader of a slot key has to drop it -- and a
    reader that forgets sees a slug carrying a ``.``, which ``validate_slug``
    rejects. One spelling here so a third reader cannot drift from the other
    two.
    """
    if not slot_key.startswith(DM_SLOT_KEY_PREFIX):
        return None
    return slot_key[len(DM_SLOT_KEY_PREFIX) :].split(MEMORY_STORE_SLOT_SUFFIX, 1)[0]


def read_dm_binding_for_slot(slot_key: str) -> dict | None:
    """Resolve a member slot without letting a newer generation adopt its history."""
    slug = slug_from_dm_slot_key(slot_key)
    if slug is None:
        return None
    binding = read_dm_binding(slug)
    return binding if binding is not None and binding["slot_key"] == slot_key else None


def member_identity_for_session(session_key: str | None) -> dict[str, str] | None:
    """``{"slug", "name"}`` of the crewmate whose pinned DM session this is, else ``None``.

    Accepts every spelling :func:`is_member_session_key` does. The name comes
    from the slot's live DM binding, never from the key: slugification
    is lossy, and a key whose binding is gone or belongs to another generation
    names no crewmate. Total, and blocking file IO like :func:`read_dm_binding`.
    """
    if not session_key or not is_member_session_key(session_key):
        return None
    key = _slot_part(session_key)
    binding = read_dm_binding_for_slot(key)
    slug = slug_from_dm_slot_key(key)
    if binding is None or not slug:
        return None
    name = binding["member"]
    # The payload refuses a member past this bound, and a refused payload drops
    # the whole note; an unattributable note must still be delivered.
    if len(name) > MEMBER_NAME_MAX_CHARS:
        return None
    return {"slug": slug, "name": name}


def attributable_session_key(request: Any) -> str:
    """The request's ``X-Session-Key`` when it may name a note's crewmate, else ``""``.

    Over TCP loopback the header alone is the caller's word, so an app token
    holding a send grant could declare a crewmate's DM key and put that
    crewmate's face on its own note. The key counts only once
    :func:`kiro_crew.member_memory_auth.session_key_is_attested` binds it to
    the caller (the Unix-socket peer attestation, or a signed per-session
    token that verifies to it), and never for an app caller
    (``request["app"]``), whose notes are the app's own. Blocking file IO on
    the token branch; callers on an event loop must offload it.
    """
    from kiro_crew.member_memory_auth import session_key_is_attested

    if request.get("app"):
        return ""
    key = request.headers.get("X-Session-Key", "")
    if not isinstance(key, str) or not key:
        return ""
    return key if session_key_is_attested(request, key) else ""
