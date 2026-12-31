"""Authorship marker for MCP entries Kiro Crew writes into shared config files.

Kiro Crew writes MCP server entries into two files it does not own -- the
kiro-global ``~/.kiro/settings/mcp.json`` and the Claude Code sidecar
``~/.mcp.json`` -- and users hand-edit both. Every write needs an answer to one
question: did we write this entry?

Name presence in the dashboard store cannot answer it. A minimal ``{"url": ...}``
entry is byte-identical whether this emitter produced it or a user typed it, so
"our managed server moved url" and "a different server the user named the same"
reach the write as the same input. This module records authorship instead of
inferring it: an entry is ours iff it carries :data:`MARKER_KEY`.

The marker is a declaration of who may write, NOT a security boundary -- it
defends a shared file against our own writer, not against the file's owner. A
user can strip it (reclaiming the entry, so we stop rewriting) or add it
(volunteering the entry for management). Both directions are fail-safe; see
``docs/architecture/design-notes/mcp-entry-provenance.md``.

Reclamation is why a present unmarked entry is NEVER written, not even when its
bytes already match what this sync would emit. Those bytes are exactly what
stripping the marker off one of our own entries leaves behind, so "written
before the marker existed" and "deliberately reclaimed" are the same disk state
and no content test separates them. Stamping on the match would migrate the
first and silently undo the second, so the trade is made the other way:
reclamation is durable, and an entry written before the marker existed stays
unmanaged until it is authored again. Re-establishing management is a Disconnect
then Connect -- the delete removes the name from the shared file, and the next
sync resolves ABSENT to a stamped create.

The marker only ever appears on entries for names the store manages, and only in
files we do not own: the store itself is ours by definition, and the emitted
agent spec is rendered rather than owned, so both stay unmarked.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Collection, Mapping
from typing import Any, Final

logger = logging.getLogger(__name__)

# Passed as ``on_disk`` when the shared file holds NO entry under the name.
#
# Absence needs its own signal because ``None`` is a value a user can type: a
# hand-edited file can carry ``"notion": null``, and ``mapping.get(name)`` answers
# ``None`` for both that and a missing key. Collapsing them would make the one
# shape that occupies a name while carrying no marker look like a free slot, and
# the create branch would write over it. Every caller therefore reads the mapping
# with ``get(name, ABSENT)``.
ABSENT: Final = object()

# One reserved key. The ``x-`` extension namespace cannot collide with a kiro-cli
# field: its config structs derive ``rename_all = "camelCase"``, which can never
# produce a hyphen. Unknown keys are tolerated -- ``McpServerConfig`` is an
# untagged enum whose variants do not set ``deny_unknown_fields``, and the one
# JSON-schema validation runs against the re-serialized struct, after
# deserialization has already dropped anything unknown.
MARKER_KEY = "x-kirocrew"

# Inside the marker object, so the record can gain fields later without burning a
# second reserved key.
_MANAGED_FIELD = "managed"

# A SECOND reserved key, deliberately not a field inside :data:`MARKER_KEY`.
#
# The two records answer different questions about different files. The marker
# says "we authored this ENTRY in a file we do not own", and its invariant is
# that it appears only in such files -- the rendered agent spec stays unmarked,
# so a reader of a shared file cannot mistake output for authorship. This record
# says "we COMPUTED these FIELDS of this rendered entry, and here is what they
# were derived from", and it belongs only in the rendered agent spec, which is
# the one file that is simultaneously our output and an input to our next
# rebuild. Folding it into the marker object would put the marker into the very
# file whose exclusion is the marker's invariant, and would expose it to
# :func:`without_marker`, which the shared-entry copy path applies.
#
# The ``x-`` namespace argument for :data:`MARKER_KEY` covers this key too: a
# kiro-cli field can never contain a hyphen, and unknown keys are dropped at
# deserialization rather than rejected.
DERIVED_KEY = "x-kirocrew-derived"

# A THIRD reserved key: the agent-spec rebuild wrote this entry's
# ``disabled: true`` itself, because the entry's env holds a ``secret://``
# reference and the server is not routed through the MCP gateway, the one place
# the reference is resolved. It tells that mute apart from one the user wrote:
# the rebuild lifts it once the server is routed, and readers that offer the
# routing switch must not read it as the user turning the server off.
WITHHELD_KEY = "x-kirocrew-withheld"

#: The :data:`WITHHELD_KEY` value of a mute the rebuild wrote because the organization's
#: policy refuses the server (``mcp_server_policy``). Never ``True``, so
#: :func:`is_withheld_mute` is false for it: routing a server through the gateway lifts
#: the other mute and must not lift this one. The rebuild lifts both, on every pass.
WITHHELD_BY_POLICY = "policy"

# A FOURTH reserved key: the ``{app}:{server}`` source key of the app manifest
# declaration this agent-spec entry was mounted from. Written only by the two
# writers of app entries (the agent-spec rebuild and the app bridge's
# registration), so it records which app an entry belongs to however the rebuild
# aliased it: a user's own server never carries it, whatever its command, url,
# args or headers. The ``x-`` namespace argument for :data:`MARKER_KEY` covers it
# too: a kiro-cli field can never contain a hyphen, and unknown keys are dropped
# at deserialization rather than rejected.
SOURCE_KEY = "x-kirocrew-app-source"

# A FIFTH reserved key: Kiro Crew copied this entry into the rendered agent spec
# from a global MCP config (``~/.kiro/settings/mcp.json``). The spec is rebuilt on
# top of itself, so without it a copy outlives the server it was copied from once
# that file renames or removes it. The stamp only ever lets the rebuild REMOVE the
# entry or give it the launch a global now declares for it, never grant anything,
# so a stamp planted by hand costs that entry alone; an entry the user wrote
# carries none and is never removed.
COPIED_KEY = "x-kirocrew-copied"

# A SIXTH reserved key: the agent-spec rebuild wrote this entry's
# ``disabled: true`` itself, because its program was not found and the agent
# spec is the entry's only copy (no MCP config file declares it). Dropping it
# would lose the declaration for good; the mute keeps it out of every session
# instead, and the rebuild lifts it the first pass the program resolves again.
# It is not the user's mute: the MCP page lists the server with its "program not
# found" note, and the drop record still names it.
MISSING_KEY = "x-kirocrew-missing"

# A SEVENTH reserved key, on an entry in the MCP page's store: a change card added
# this server, so the rebuild mounts it and never gives it the whole-server grant
# a page add gets. The card shows the launch line, not an approval, so its calls
# keep asking. Only ever withholds: a hand-planted stamp costs that server its
# grant alone, and removing the server removes the stamp with it.
MOUNT_ONLY_KEY = "x-kirocrew-mount-only"

# An EIGHTH reserved key, beside the stamp above on an entry in the MCP page's store:
# the tools a person set to Ask on a server they added there. The stamp withholds the
# whole-server grant, and with this list the rebuild grants each other known tool by
# name. Read from that store and only beside the stamp, so a build without this key
# asks for every tool of the server and never runs one of these unasked.
ASK_TOOLS_KEY = "x-kirocrew-ask-tools"

# A NINTH reserved key, on an edition server's entry in the rendered agent spec:
# the ``env`` keys the rebuild itself wrote there from the edition's shipped env,
# each with a SHA-256 digest of the value it wrote (never the value, which can be
# a credential the dashboard and exports redact). A key whose value still has
# that digest is the rebuild's and follows the shipped env when it changes (a new
# install folder, say); a key the user set, or edited since, is not listed and
# keeps its value. Only ever lets the rebuild REPLACE a value with the edition's
# own, so a hand planted record costs that entry alone.
EDITION_ENV_KEY = "x-kirocrew-edition-env"


def env_value_digest(value: Any) -> str:
    """The digest :data:`EDITION_ENV_KEY` records for one env *value*."""
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def edition_env_record(entry: Any) -> dict[str, str]:
    """The env keys *entry*'s :data:`EDITION_ENV_KEY` says the rebuild wrote, with digests.

    Anything but an object of strings reads as no record (an older build's
    entry), so the entry keeps today's behaviour: every stored value is kept.
    """
    record = entry.get(EDITION_ENV_KEY) if isinstance(entry, dict) else None
    if not isinstance(record, dict):
        return {}
    return {k: v for k, v in record.items() if isinstance(k, str) and isinstance(v, str)}


def edition_owns(record: Mapping[str, str], env: Any, key: str) -> bool:
    """True when *env*'s value for *key* is still the one *record* says the rebuild wrote."""
    return isinstance(env, dict) and key in env and record.get(key) == env_value_digest(env[key])


def record_edition_env(entry: dict[str, Any], keys: Collection[str]) -> None:
    """Record *entry*'s current env values for *keys* as the rebuild's own, in place.

    Replaces any earlier record; with no such key in the env the record is removed.
    The search path (``PATH`` in any casing) is never recorded: emission rewrites it
    from the host's own search path and canonical key, so it is not a value the
    rebuild wrote verbatim, and it stays as the agent spec holds it.
    """
    env = entry.get("env")
    owned = {
        k: env_value_digest(env[k])
        for k in keys
        if isinstance(env, dict) and k in env and k.upper() != "PATH"
    }
    entry.pop(EDITION_ENV_KEY, None)
    if owned:
        entry[EDITION_ENV_KEY] = owned


def follow_emitted_env(entry: dict[str, Any], before: Any) -> None:
    """Move *entry*'s record onto the env its rebuild just emitted from *before*, in place.

    Emission expands a value (a home reference takes its folder), so a key the rebuild owns in *before* is recorded at
    its emitted value; any other key leaves the record.
    """
    record = edition_env_record(entry)
    if record:
        record_edition_env(entry, [k for k in record if edition_owns(record, before, k)])


def ask_tools(entry: Any) -> list[str] | None:
    """The tools a stamped store *entry* keeps on Ask, or ``None`` when it holds no list."""
    if not isinstance(entry, dict) or entry.get(MOUNT_ONLY_KEY) is not True:
        return None
    listed = entry.get(ASK_TOOLS_KEY)
    if not isinstance(listed, list) or not all(isinstance(t, str) for t in listed):
        return None
    return listed


def asked_by_mount(
    store: Mapping[str, Any], mounts: Mapping[str, str], mount_only: frozenset[str]
) -> dict[str, set[str]]:
    """The tools set to Ask on each mount the page's *store* keeps such a list for.

    *mounts* maps each server name to its mount. Names that share one share its lists,
    and one of them in *mount_only* with no list leaves the mount out: that one takes no
    grant at all.
    """
    asked: dict[str, set[str]] = {}
    for name, mount in mounts.items():
        if (listed := ask_tools(store.get(name))) is not None:
            asked.setdefault(mount, set()).update(listed)
    for name, mount in mounts.items():
        if name in mount_only and ask_tools(store.get(name)) is None:
            asked.pop(mount, None)
    return asked


def mount_only_entry_names(*scopes: Mapping[str, Any]) -> frozenset[str]:
    """The server names any of *scopes* lists with the :data:`MOUNT_ONLY_KEY` stamp.

    Every scope counts: an unstamped copy of the entry in another file must not
    hand back the grant the stamp withholds.
    """
    return frozenset(
        name
        for scope in scopes
        for name, entry in scope.items()
        if isinstance(entry, dict) and entry.get(MOUNT_ONLY_KEY) is True
    )


def is_withheld_mute(entry: Any) -> bool:
    """True when *entry*'s mute is the rebuild's :data:`WITHHELD_KEY` mute."""
    return isinstance(entry, dict) and entry.get(WITHHELD_KEY) is True


def is_missing_mute(entry: Any) -> bool:
    """True when *entry*'s mute is the rebuild's :data:`MISSING_KEY` mute."""
    return isinstance(entry, dict) and entry.get(MISSING_KEY) is True


def is_rebuild_mute(entry: Any) -> bool:
    """True when the rebuild muted *entry*, for whichever reason, and not the user."""
    return (
        is_withheld_mute(entry)
        or is_missing_mute(entry)
        or (isinstance(entry, dict) and entry.get(WITHHELD_KEY) == WITHHELD_BY_POLICY)
    )


# Inside the record: what the field was derived FROM, and what we EMITTED. The
# second is the ownership proof -- see :func:`source_view`.
_FROM_FIELD = "from"
_EMITTED_FIELD = "emitted"

# The record describes the ONE field the rebuild computes from a source value and
# therefore must not re-consume as if the user had written it: the resolved absolute
# ``command``. It is stored FLAT -- the two keys above sit directly under
# :data:`DERIVED_KEY` -- rather than nested under a field name. There is one field,
# and the reader already fails open, so a later second field can widen the shape
# without a migration; nesting now would be structure for a variant that does not
# exist.
#
# The rebuild's other computed field is the expanded ``env.PATH``, and for the
# servers this record serves -- ones no other source declares -- it needs no record:
# the declaration IS the stored value, so a user narrowing it edits the field
# directly, the ownership guard reads that as theirs, and the next emit expands what
# they wrote. ``env.PATH`` becomes irrevocable only when the declaration lives in a
# DIFFERENT file from the expansion, which is the scope-owned case this record
# deliberately excludes.
_COMMAND: Final = "command"


def _command_record(entry: object) -> dict[str, str] | None:
    """The readable command record on ``entry``, or None.

    Fails open in the direction of TODAY's behavior: anything other than the exact
    shape reads as "no record", so the caller keeps consuming the stored value
    exactly as it did before this key existed. That is what makes a config written
    by an older build, or one whose record a user mangled, degrade to the previous
    behavior rather than to a dropped server.
    """
    if not isinstance(entry, dict):
        return None
    record = entry.get(DERIVED_KEY)
    if not isinstance(record, dict):
        return None
    src = record.get(_FROM_FIELD)
    emitted = record.get(_EMITTED_FIELD)
    # BOTH must be non-empty strings. ``emitted`` is the ownership proof, so a
    # record without it cannot establish anything. ``from`` is what a restore writes
    # back, and a blank or absent one would make the restore DELETE or empty the
    # command -- which drops the server on the next resolution. That is the opposite
    # of this reader's contract: an unreadable record must degrade to the behavior
    # that predates the key, never to a lost server. There is no "the source carried
    # no such field" case to represent, because a record is only ever written for a
    # command that resolved, and the candidate it resolved from carried one.
    if not (isinstance(src, str) and src) or not (isinstance(emitted, str) and emitted):
        return None
    return {_FROM_FIELD: src, _EMITTED_FIELD: emitted}


def record_derived(entry: dict[str, Any], command_source: tuple[str, str] | None) -> dict[str, Any]:
    """Copy of ``entry`` recording what its ``command`` was derived FROM.

    ``command_source`` is ``(source, emitted)``: the value the rebuild resolved
    from, and the value it wrote. Pass ``None`` to record nothing, which is how a
    caller declines to claim a field it did not author.

    Both halves are load-bearing and both must be non-empty: the source is what a
    later rebuild re-derives from, and the emitted value is the only proof that the
    field on disk is still ours. A record written with either one blank is not
    readable back (see :func:`_command_record`), so it degrades to pre-record
    behavior rather than to a restore that empties the command.

    Both halves are load-bearing. The source is what a later rebuild re-derives
    from; the emitted value is the only proof that the field on disk is still ours.

    Keeping the source IN the entry is what makes the record safe for a server whose
    only persisted home is this file. Dropping the computed field on readback
    instead would be correct for a server that also lives in a scope config and
    destructive for one that does not.
    """
    out = {k: v for k, v in entry.items() if k != DERIVED_KEY}
    if command_source is None:
        return out
    out[DERIVED_KEY] = {
        _FROM_FIELD: command_source[0],
        _EMITTED_FIELD: command_source[1],
    }
    return out


def recorded_source(entry: object) -> tuple[str, str] | None:
    """The readable ``(source, emitted)`` pair on ``entry``, or None.

    For a caller that decides NOT to act on the record this pass but must not lose
    it: re-recording the pair verbatim keeps the original source available, so a
    later rebuild can still re-derive once whatever blocked it clears. Recording the
    currently-emitted value as its own source instead would quietly retire the
    record's only useful fact.
    """
    record = _command_record(entry)
    if record is None:
        return None
    src = record[_FROM_FIELD]
    emitted = record[_EMITTED_FIELD]
    assert isinstance(src, str) and isinstance(emitted, str)  # _command_record checks
    return (src, emitted)


def command_is_ours(entry: object) -> bool:
    """True when the stored ``command`` is still exactly what we recorded emitting.

    The caller needs this BEFORE :func:`source_view` rewrites anything, to decide
    what it may record on the way out. A field that was not ours on the way in and
    that the caller did not compute must not be recorded, or the next rebuild reads
    our claim as proof and overwrites the user's value -- the reclamation hazard
    this module's entry-level marker documents, one pass later.
    """
    record = _command_record(entry)
    if record is None or not isinstance(entry, dict):
        return False
    return entry.get(_COMMAND) == record[_EMITTED_FIELD]


def source_view(entry: object) -> dict[str, Any]:
    """Copy of ``entry`` with a ``command`` STILL ours restored to its source value.

    This is what a rebuild must read instead of its own previous output. Without it,
    a field the rebuild computed reads back as the user's and can never be
    re-derived, so a moved binary or a changed setting cannot take effect.

    **Only valid for an entry no other config source declares.** The caller must not
    apply this to a server that also lives in a scope config: the record holds what
    the PREVIOUS rebuild derived from, and because the entry is the caller's first
    resolution candidate, restoring it would pre-empt a live declaration edited
    since. Choosing between the two correctly means selecting a per-field source
    AFTER resolution -- the merge decides a winner by which command resolves and
    adopts that winner's ``args``/``env`` as a unit -- which is a merge precedence
    question, not a provenance one. The caller therefore restricts this to the entry
    that has no other source to lose to.

    The field is restored only while the stored value is byte-identical to what we
    recorded emitting. Anything else means someone edited it since -- the user by
    hand, or another writer -- and an edited field is theirs, so it is left exactly
    as it is. This is the entry-level marker's reclamation rule at field
    granularity, and it is why the record carries the emitted value as well as the
    source: without that proof, restoring would silently revert hand edits.

    The record itself is removed from the returned copy: it describes the emitted
    entry, and the next emit writes a fresh one.
    """
    if not isinstance(entry, dict):
        return {}
    out = {k: v for k, v in entry.items() if k != DERIVED_KEY}
    if not command_is_ours(entry):
        return out
    record = _command_record(entry)
    assert record is not None  # command_is_ours implies a readable record
    # A readable record's source is a non-empty string by construction, so the
    # restore can only ever REPLACE the command -- never delete or empty it, which
    # would drop the server on the next resolution.
    out[_COMMAND] = record[_FROM_FIELD]
    return out


def is_marked(entry: object) -> bool:
    """True when ``entry`` carries our authorship marker.

    Anything other than the exact shape reads as unmarked -- ``null``, a string, a
    dict whose ``managed`` is the string ``"yes"``. The predicate fails safe in
    the direction of NOT writing: a marker we cannot read is a marker we did not
    write. It says nothing about whether the name is PRESENT -- that is
    :data:`ABSENT`'s job, and :func:`resolve_write` asks it first.
    """
    if not isinstance(entry, dict):
        return False
    marker = entry.get(MARKER_KEY)
    return isinstance(marker, dict) and marker.get(_MANAGED_FIELD) is True


def stamp(entry: dict[str, Any]) -> dict[str, Any]:
    """Copy of ``entry`` carrying the marker."""
    return {**entry, MARKER_KEY: {_MANAGED_FIELD: True}}


def without_marker(entry: object) -> dict[str, Any]:
    """Copy of ``entry`` with the marker removed.

    The marker records who wrote an entry in a file we do not own, so it is
    stripped where a shared entry is copied into the rendered agent spec -- that
    spec is output, and the key would say nothing to the runtime reading it.

    A non-dict answers as an empty dict so callers can strip uniformly without
    first re-checking a shape the marker predicate already tolerates.
    """
    if not isinstance(entry, dict):
        return {}
    return {k: v for k, v in entry.items() if k != MARKER_KEY}


def resolve_write(
    *,
    name: str,
    on_disk: object,
    candidate: dict[str, Any],
    store_managed: bool,
    surface: str,
) -> dict[str, Any] | None:
    """The entry to write for ``name``, or None to leave what is on disk alone.

    ``candidate`` is what this sync would write; ``on_disk`` is the current entry
    in the shared file, if any. ``store_managed`` is the store-side half of the
    predicate (see :func:`kiro_crew.mcp_discovery.kirocrew_managed_names`) and
    stays a necessary precondition -- the marker narrows who may be rewritten, it
    does not widen it.

    Three outcomes:

    * **create** -- the name is ABSENT from the file. We are authoring the entry,
      so it is stamped, but only for a name the store manages: a marker on a name
      we do not manage would claim an entry no later write is allowed to touch
      anyway. Only :data:`ABSENT` reaches this branch; a present value we cannot
      parse (a string, ``null``, a list) is NOT a free slot -- it occupies the
      name and cannot carry a marker, so the invariant reads it as the user's and
      it declines below.
    * **rewrite** -- the entry carries our marker. This is scope propagation,
      now gated on proof rather than on a name.
    * **decline** -- the entry is present and unmarked. Nothing proves we wrote
      it, so it is left exactly as it is and the divergence is logged. There is
      no content test that could widen this: an unmarked entry whose bytes match
      our emit is BOTH a pre-marker entry and a deliberately reclaimed one, so
      stamping it would undo the reclamation the marker promises.
    """
    if on_disk is ABSENT:
        return stamp(candidate) if store_managed else candidate
    if not store_managed:
        return None
    if is_marked(on_disk):
        return stamp(candidate)
    logger.warning(
        "Declining to rewrite unmarked MCP entry %r in %s: the name is managed but "
        "the entry carries no Kiro Crew marker, so it reads as hand-authored and is "
        "left as-is",
        name,
        surface,
    )
    return None
