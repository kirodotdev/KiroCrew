"""Sidecar store for KiroCrew's per-agent bookkeeping.

kiro-cli validates ``~/.kiro/agents/*.json`` with serde ``deny_unknown_fields``
and rejects the *entire* spec on any unknown key, then silently falls back to
the default agent (``--agent <name>`` resolves to default with only a stderr
"no agent with name X found" line). KiroCrew therefore keeps its private
per-agent bookkeeping OUT of the kiro spec and in this sidecar, so every spec
stays schema-valid for kiro-cli.

Two values are tracked per agent, plus fork lineage, all kept in this sidecar
rather than the kiro spec:

- ``model_managed`` (bool): whether an agent's ``model`` should track the
  shipped ``defaults.json`` (so a default bump propagates) or is an explicit
  user pick frozen against future bumps.
- ``cc_model`` (str): a per-agent model for the ``claude_code`` provider (that
  backend can't pick a per-agent model from ``--agent`` the way kiro-cli does).
- ``forked_from`` / ``private_to`` (str): recorded on a template that is one
  crew's private copy of another template (blueprint semantics — editing a
  crew's definition forks a copy instead of mutating the shared file).
- ``managed_digest`` (str): the SHA-256 of the exact spec bytes the installer
  last wrote at an OWNED filename whose stem was a user-creatable name before it
  became owned (today only ``kirocrew-dashboard-author``). It is the installer's
  record that THIS file is its own managed write: a rebuild overwrites the spec
  only when the file on disk reproduces this digest, so a user artefact that
  happens to sit at the stem -- or a copy of another agent renamed onto it -- is
  never read as managed and overwritten. Smallest possible ownership record: one
  string per owned name, in this one file, no second store.

State file (``~/.kiro/crew/agent_model_state.json``, honoring ``KIROCREW_HOME``)::

    {
      "kirocrew":           {"model_managed": true},
      "kirocrew-heartbeat": {"cc_model": "auto"}
    }

This is a near-leaf module: it imports only the stdlib plus the leaf
``config.paths``, ``atomic_write`` and ``unchanged_file`` helpers, so it never
participates in the ``agent`` <-> ``config.loader`` import cycle.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import math
import os
import stat
import threading
from pathlib import Path
from typing import Any, Callable, Iterator, MutableMapping

from kiro_crew.agent_capabilities_resources import object_resource_key
from kiro_crew.atomic_write import atomic_write, on_event_loop
from kiro_crew.bounded_read import bounded_read
from kiro_crew.config.paths import config_dir
from kiro_crew.unchanged_file import already_holds

logger = logging.getLogger(__name__)

_STATE_FILENAME = "agent_model_state.json"
_MODEL_MANAGED = "model_managed"
_CC_MODEL = "cc_model"
# Fork lineage: a private copy created so a crew's definition edits stop
# landing on the shared template ("blueprint" semantics, copy-on-first-edit).
_MIRRORED_FROM = "mirrored_from"
_MIRRORED_STAT = "mirrored_stat"
_FORKED_FROM = "forked_from"
_PRIVATE_TO = "private_to"
# Installer-recorded ownership for a spec at an owned filename that was a
# user-creatable name before it became owned (today: kirocrew-dashboard-author).
# Holds the SHA-256 of the exact spec bytes the installer last wrote there, so
# "is this file our own managed write?" is answered by a digest the installer
# recorded, not by marks a user artefact could carry by coincidence.
_MANAGED_DIGEST = "managed_digest"
# The digest of the bytes a managed writer is ABOUT to write, recorded before the spec
# file is replaced and promoted to _MANAGED_DIGEST once the write lands. Two slots make the
# write crash-safe: the file reproduces one of them at every instant (see
# ``managed_digest_matches``).
_MANAGED_DIGEST_PENDING = "managed_digest_pending"

# Guards in-process read-modify-write races (e.g. dashboard PATCH vs gateway
# refresh). ``atomic_write`` makes each WRITE atomic, but two processes can
# still interleave read-modify-write and the later stale snapshot wins —
# ``_locked()`` below adds the cross-process half.
_lock = threading.RLock()


@contextlib.contextmanager
def _locked() -> Iterator[None]:
    """Hold the in-process lock AND a cross-process advisory file lock.

    A dashboard fork (gateway process) racing a CLI model-state write is two
    processes doing read-modify-write on the same file; without this, the
    later whole-file replacement silently erases the other's entry (e.g. fork
    lineage — the private copy then surfaces as shared). Sidecar lockfile, not
    the state file's own fd, because ``atomic_write`` replaces the inode.
    """
    with _lock:
        # Lazy: platform_compat pulls in executors, and this module's
        # near-leaf import contract is what keeps it out of the
        # agent <-> config.loader cycle.
        from kiro_crew.platform_compat import file_lock, open_create_or_existing

        lock_path = _state_path().with_suffix(".json.lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = open_create_or_existing(
            lock_path,
            os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0),
            0o600,
        )
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("agent_state_lock_invalid")
            with file_lock(fd, exclusive=True, wait=True):
                yield
        finally:
            os.close(fd)


def _state_path() -> Path:
    """Return the sidecar path (resolved fresh so KIROCREW_HOME is honored)."""
    return config_dir() / _STATE_FILENAME


def _read(*, strict: bool = False) -> dict:
    """Load the sidecar. ``strict`` distinguishes ABSENT from UNREADABLE.

    Getters read lenient: a corrupt sidecar degrading to "no info" keeps the
    roster and provenance displays alive. MUTATORS must read strict — a
    read-modify-write that collapsed an unreadable-but-present file to ``{}``
    would then ``_write`` the empty dict back, silently erasing every agent's
    model and lineage state with no recovery. Only a genuinely missing file is
    empty; an existing file that cannot be read or parsed propagates.
    """
    try:
        path = _state_path()
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("agent_state_file_invalid")
        fd = os.open(
            path,
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_BINARY", 0),
        )
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > STATE_MAX_BYTES
            ):
                raise ValueError("agent_state_file_invalid")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = bounded_read(stream, STATE_MAX_BYTES + 1)
            if len(raw) > STATE_MAX_BYTES:
                raise ValueError("agent_state_too_large")
            data = json.loads(raw)
        finally:
            os.close(fd)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        if strict:
            raise
        return {}
    if not isinstance(data, dict):
        if strict:
            raise ValueError(f"{_state_path()} does not hold a JSON object")
        return {}
    return data


STATE_MAX_BYTES = 8 * 1024 * 1024

#: Moved by every write of this process, under ``_lock``.
_writes = 0


def state_writes() -> int:
    """How often this process has written the sidecar.

    A kept answer that read the sidecar ends with the next write of this process, which its
    file's stamp alone would show only to a reader that looks at the file.
    """
    return _writes


def _write(data: dict, *, on_staged: Callable[[int], None] | None = None) -> None:
    payload = json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n"
    encoded = payload.encode("utf-8")
    if len(encoded) > STATE_MAX_BYTES:
        raise ValueError("agent_state_too_large")
    path = _state_path()
    # Every sandboxed spawn pins this file read-only, and a rename-in-place write
    # gives it a new inode even when nothing changed, which refuses any spawn that
    # starts in that second. Each agent-config rebuild writes here, so an unchanged
    # document is left as it is.
    if already_holds(path, encoded, mode=0o600):
        return
    global _writes
    try:
        # Synced: a power cut could otherwise leave the renamed file empty, and every chat
        # refuses to start while this file cannot be read.
        atomic_write(
            path, payload, restrict_to_owner=True, fsync=not on_event_loop(), on_staged=on_staged
        )
    finally:
        _writes += 1  # also for a write that failed after its rename


# Schema-v1 section names live with their strict reader, below the resolver in
# the import graph. The writer/resolver use this same tuple.
CAPABILITY_SECTIONS = (
    "mcpServers",
    "tools",
    "allowedTools",
    "autoApprove",
    "skills",
    "prompt",
    "model",
    "resources",
)


#: The fields of an ``mcpServers`` entry that say what it starts or reaches, and whether.
_LAUNCH_FIELDS = ("type", "command", "args", "env", "url", "headers", "disabled")


def capability_launch_fields(entry: object) -> dict[str, Any] | None:
    """The fields of *entry* that say what it starts, or ``None`` when one has the wrong type.

    Every other key is left out unread: extra metadata can be any shape or depth. A blank
    ``command`` on an entry reached at its ``url`` is the agent schema's default, so it is
    left out too.
    """
    from kiro_crew.mcp_cleanup import mcp_entry_is_remote

    if not isinstance(entry, dict):
        return None
    fields = {key: entry[key] for key in _LAUNCH_FIELDS if key in entry}
    if fields.get("command") == "" and mcp_entry_is_remote(fields):
        del fields["command"]
    return fields if capability_transport_fields_valid(fields) else None


def capability_transport_fields_valid(value: object) -> bool:
    """Check known wire fields without imposing the editor's request allowlist.

    Whole source transports may carry metadata or be policy-only entries.
    In particular, native OAuth permits nested oauthScopes, not just strings.
    """
    if not isinstance(value, dict):
        return False
    for field in ("command", "type"):
        if field in value and (not isinstance(value[field], str) or not value[field]):
            return False
    # ``url`` is meaningless for a stdio transport (one with a ``command``),
    # so a present-but-empty string there means the same as the field being
    # absent. A remote-only entry has no such fallback, so an empty ``url``
    # stays invalid there, the same as a non-string value everywhere.
    if "url" in value and not isinstance(value["url"], str):
        return False
    if value.get("url") == "" and "command" not in value:
        return False
    for field in ("args", "disabledTools", "oauthScopes"):
        if field in value and (
            not isinstance(value[field], list)
            or not all(isinstance(item, str) for item in value[field])
        ):
            return False
    for field in ("env", "headers"):
        if field in value and (
            not isinstance(value[field], dict)
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in value[field].items())
        ):
            return False
    if "disabled" in value and type(value["disabled"]) is not bool:
        return False
    if "timeout" in value:
        timeout = value["timeout"]
        if type(timeout) not in (int, float) or timeout <= 0:
            return False
        if isinstance(timeout, float) and not math.isfinite(timeout):
            return False
    if "oauth" in value:
        oauth = value["oauth"]
        if not isinstance(oauth, dict):
            return False
        for field in ("clientId", "clientSecret", "redirectUri", "clientMetadataUrl"):
            if field in oauth and not isinstance(oauth[field], str):
                return False
        if "oauthScopes" in oauth and (
            not isinstance(oauth["oauthScopes"], list)
            or not all(isinstance(scope, str) for scope in oauth["oauthScopes"])
        ):
            return False
    return True


def _capability_value_valid(section: str, key: str, value: object) -> bool:
    """Validate persisted rows, not the editor's pre-resolution request format."""
    if section == "mcpServers":
        # Source transports are preserved whole; approvals live separately.
        return (
            isinstance(value, dict)
            and "autoApprove" not in value
            and capability_transport_fields_valid(value)
        )
    if section in ("tools", "allowedTools", "autoApprove"):
        return value is True
    if section in ("prompt", "model"):
        return key == section and isinstance(value, str)
    if section == "resources":
        # A knowledge base is an object row, keyed as ``_rows`` keys it.
        if isinstance(value, dict):
            return key == object_resource_key(value)
        return isinstance(value, str) and value == key
    # Skill requests use True, but the writer persists the resolved catalog URI.
    return isinstance(value, str)


def _validate_capability_rows(value: dict) -> None:
    for field in ("accepted", "overrides"):
        sections = value[field]
        if set(sections) != set(CAPABILITY_SECTIONS):
            raise ValueError("capability_state_invalid")
        for section, rows in sections.items():
            if not isinstance(rows, dict):
                raise ValueError("capability_state_invalid")
            for key, row in rows.items():
                if not isinstance(key, str) or (section in ("prompt", "model") and key != section):
                    raise ValueError("capability_state_invalid")
                if field == "overrides":
                    if not isinstance(row, dict):
                        raise ValueError("capability_state_invalid")
                    if row.get("action") == "remove" and set(row) == {"action"}:
                        continue
                    if row.get("action") != "set" or set(row) != {"action", "value"}:
                        raise ValueError("capability_state_invalid")
                    row = row["value"]
                if not _capability_value_valid(section, key, row):
                    raise ValueError("capability_state_invalid")


def _capability_parent_valid(value: object) -> bool:
    """Validate the pinned descriptor consumed by resolution and publication."""
    return (
        isinstance(value, dict)
        and all(
            isinstance(value.get(key), str) and value[key] for key in ("name", "source", "path")
        )
        and value.get("scope") in ("global", "project")
        # An empty project is the supported global-only resolution context.
        and isinstance(value.get("project"), str)
    )


def _validate_capability_metadata(value: dict) -> None:
    """Optional bookkeeping stays optional, but present values must be usable."""
    for field in ("materialized", "revision"):
        if field in value and not isinstance(value[field], str):
            raise ValueError("capability_state_invalid")
    if "governance_generation" in value and (
        type(value["governance_generation"]) is not int or value["governance_generation"] < 0
    ):
        raise ValueError("capability_state_invalid")
    if "reviewed_keys" in value and (
        not isinstance(value["reviewed_keys"], list)
        or not all(isinstance(key, str) for key in value["reviewed_keys"])
    ):
        raise ValueError("capability_state_invalid")
    for field in ("catalog", "ordinary", "ordinary_local"):
        if field not in value:
            continue
        mapping = value[field]
        if not isinstance(mapping, dict) or not all(isinstance(key, str) for key in mapping):
            raise ValueError("capability_state_invalid")
        if field == "catalog" and not all(isinstance(uri, str) for uri in mapping.values()):
            raise ValueError("capability_state_invalid")
        if field == "ordinary_local" and not all(type(flag) is bool for flag in mapping.values()):
            raise ValueError("capability_state_invalid")


def get_capabilities(name: str) -> dict | None:
    """Read inheritance intent strictly; corruption must not become legacy mode."""
    with _lock:
        entry = _read(strict=True).get(name, {})
    if not isinstance(entry, dict):
        raise ValueError("capability_state_invalid")
    if "capabilities" not in entry:
        return None
    value = entry["capabilities"]
    if (
        not isinstance(value, dict)
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != 1
    ):
        raise ValueError("capability_state_invalid")
    if (
        not _capability_parent_valid(value.get("parent"))
        or not isinstance(value.get("accepted"), dict)
        or not isinstance(value.get("overrides"), dict)
        or value.get("status") not in ("saved", "pending")
    ):
        raise ValueError("capability_state_invalid")
    _validate_capability_rows(value)
    _validate_capability_metadata(value)
    return value


def get_publish_info(name: str) -> dict | None:
    """Read a publish receipt without treating corrupt intent as absence."""
    with _lock:
        entry = _read(strict=True).get(name, {})
    if not isinstance(entry, dict):
        raise ValueError("publish_state_invalid")
    if "publish" not in entry:
        return None
    value = entry["publish"]
    if (
        not isinstance(value, dict)
        or not all(
            isinstance(value.get(key), str) and value[key]
            for key in ("member", "source", "source_digest", "digest")
        )
        or not _capability_parent_valid(value.get("parent"))
    ):
        raise ValueError("publish_state_invalid")
    return value


def _entry(data: dict, name: str) -> dict:
    entry = data.get(name)
    return entry if isinstance(entry, dict) else {}


def get_model_managed(name: str, *, strict: bool = False) -> bool | None:
    """Return the agent's managed flag, or ``None`` when unset (legacy status).

    ``strict`` propagates the unreadable-sidecar error instead of degrading it to
    ``None``, for the reason :func:`_read` gives about mutators: a caller whose
    answer feeds a WRITE cannot treat "the file will not parse" as "no opinion
    recorded". Both map to ``None`` here, and one of them means the spec may be
    rewritten while the other means ownership is unknown. A display caller still
    wants the lenient default -- a corrupt sidecar should grey out a roster badge,
    not raise through a page render.
    """
    with _lock:
        value = _entry(_read(strict=strict), name).get(_MODEL_MANAGED)
    return bool(value) if isinstance(value, bool) else None


def set_model_managed(name: str, value: bool) -> None:
    with _locked():
        data = _read(strict=True)
        entry = data.get(name)
        if not isinstance(entry, dict):
            entry = {}
        entry[_MODEL_MANAGED] = bool(value)
        data[name] = entry
        _write(data)


def claim_model_managed_if_unset(name: str, value: bool = True) -> bool:
    """Record *value* as *name*'s managed flag only when it holds none; True if claimed.

    The read and the write share one cross-process lock, so an explicit pick a
    model editor records concurrently is never overwritten. Strict: an
    unreadable sidecar raises rather than reading as unset.
    """
    with _locked():
        data = _read(strict=True)
        entry = data.get(name)
        if not isinstance(entry, dict):
            entry = {}
        if _MODEL_MANAGED in entry:
            return False
        entry[_MODEL_MANAGED] = bool(value)
        data[name] = entry
        _write(data)
        return True


def get_cc_model(name: str, *, strict: bool = False) -> str | None:
    """Return the agent's claude_code-provider model, or ``None`` when unset.

    ``strict`` raises on an unreadable sidecar, as :func:`get_model_managed` does.
    """
    with _lock:
        value = _entry(_read(strict=strict), name).get(_CC_MODEL)
    return value if isinstance(value, str) and value else None


def set_cc_model(name: str, value: str | None) -> None:
    """Set (or clear, when ``value`` is falsy) the agent's claude_code model."""
    with _locked():
        data = _read(strict=True)
        entry = data.get(name)
        if not isinstance(entry, dict):
            entry = {}
        if value:
            entry[_CC_MODEL] = str(value)
        else:
            entry.pop(_CC_MODEL, None)
        if entry:
            data[name] = entry
        else:
            data.pop(name, None)
        _write(data)


def get_mirrored_from(name: str) -> str | None:
    """Return the fingerprint of the default spec this agent was mirrored from.

    A DERIVED agent (today only ``kirocrew-worker``) is a function of
    ``kirocrew.json``, and this is the only durable record of WHICH generation of
    that file it was derived from. It lives in the sidecar rather than in the spec
    for the reason the whole sidecar exists: kiro-cli validates a spec with
    ``deny_unknown_fields`` and DROPS one carrying a key it does not know, so a
    bookkeeping field written into the spec would cost the agent its existence.
    """
    with _lock:
        value = _entry(_read(), name).get(_MIRRORED_FROM)
    return value if isinstance(value, str) and value else None


def set_mirrored_from(name: str, value: str | None) -> None:
    """Record (or clear) the default-spec fingerprint an agent was derived from."""
    with _locked():
        data = _read(strict=True)
        entry = data.get(name)
        if not isinstance(entry, dict):
            entry = {}
        if value:
            entry[_MIRRORED_FROM] = str(value)
        else:
            entry.pop(_MIRRORED_FROM, None)
        if entry:
            data[name] = entry
        else:
            data.pop(name, None)
        _write(data)


def get_mirrored_stat(name: str) -> str | None:
    """Return the file IDENTITY of the default spec this agent was mirrored from.

    Paired with :func:`get_mirrored_from`: the fingerprint says WHAT was mirrored, this
    says which file instance it was read from. A caller compares it against the file's
    current identity to decide whether hashing is needed at all -- an equality test on
    one file, never an ordering test between two, because "newer" is not a property a
    restored backup or a clock that steps backwards respects.
    """
    with _lock:
        value = _entry(_read(), name).get(_MIRRORED_STAT)
    return value if isinstance(value, str) and value else None


def set_mirrored_stat(name: str, value: str | None) -> None:
    """Record (or clear) the default-spec file identity an agent was derived from."""
    with _locked():
        data = _read(strict=True)
        entry = data.get(name)
        if not isinstance(entry, dict):
            entry = {}
        if value:
            entry[_MIRRORED_STAT] = str(value)
        else:
            entry.pop(_MIRRORED_STAT, None)
        if entry:
            data[name] = entry
        else:
            data.pop(name, None)
        _write(data)


def spec_digest(config: MutableMapping[str, object] | dict) -> str:
    """SHA-256 of a spec's CANONICAL bytes, as the installer writes them.

    The ownership record is a digest of the exact bytes
    :func:`kiro_crew.agent._atomic_json_write` lands on disk --
    ``json.dump(data, indent=2)`` then a trailing newline -- so a spec read back
    from the file and re-serialized the same way hashes to the value the installer
    recorded when it wrote it. Any field reorder, retype or edit changes the digest,
    which is the point: a file whose bytes do not reproduce the recorded digest is
    not this installer's last managed write and must not be overwritten.

    ``sort_keys`` is deliberately NOT set: the installer does not sort, so the digest
    is taken over the bytes actually written, not a normalized form that would differ
    from the file on disk.
    """
    payload = json.dumps(config, indent=2) + "\n"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def get_managed_digest(name: str, *, strict: bool = False) -> str | None:
    """Return the installer-recorded digest of *name*'s last managed write, or ``None``.

    ``None`` means NO ownership was recorded for this name -- there is no managed write to
    confirm the on-disk file against, so the file is treated as a user artefact. ``strict``
    propagates an unreadable sidecar instead of degrading it to ``None``, for the reason
    :func:`get_fork_info` gives: a caller whose answer decides an OVERWRITE must not read
    "the sidecar will not parse" as "no ownership recorded" -- an unverifiable file is a
    user file. Display/read callers stay lenient.
    """
    with _lock:
        value = _entry(_read(strict=strict), name).get(_MANAGED_DIGEST)
    return value if isinstance(value, str) and value else None


def set_managed_digest(name: str, value: str | None) -> None:
    """Record (or clear, when *value* is falsy) the FINALIZED digest of *name*'s last
    managed write. Prefer the two-phase :func:`begin_managed_write` /
    :func:`finalize_managed_write` pair for a writer that replaces the spec: a bare
    finalized set recorded AFTER the file write leaves a crash window where the bytes and
    the record disagree permanently. This stays for callers that only need to seed or clear
    the record.
    """
    with _locked():
        data = _read(strict=True)
        entry = data.get(name)
        if not isinstance(entry, dict):
            entry = {}
        if value:
            entry[_MANAGED_DIGEST] = str(value)
        else:
            entry.pop(_MANAGED_DIGEST, None)
        if entry:
            data[name] = entry
        else:
            data.pop(name, None)
        _write(data)


def managed_digest_matches(name: str, candidate: str, *, strict: bool = False) -> bool:
    """Does *candidate* reproduce EITHER the finalized or the pending managed digest of
    *name*? This is the ownership confirmation every reader uses.

    Two recorded values, because a managed writer replaces the spec in a step distinct from
    recording its digest, and either step can be interrupted (process death, or a strict
    sidecar read/write raising). :func:`begin_managed_write` records the NEW bytes' digest as
    PENDING before the file is replaced; :func:`finalize_managed_write` promotes it to the
    finalized slot after. So at every instant between a managed write starting and finishing,
    the file on disk reproduces one of the two recorded digests:

    * before the file is replaced -- the OLD bytes still match the finalized digest;
    * after the file is replaced, before finalize -- the NEW bytes match the pending digest;
    * after finalize -- the NEW bytes match the finalized digest (pending cleared).

    A crash in any window therefore leaves the file still confirmable, so a later rebuild
    refreshes it (re-filtering its grants against the live ceiling) instead of reading its
    own file as foreign and freezing it. ``strict`` propagates an unreadable sidecar, for
    the reason :func:`get_managed_digest` gives.
    """
    with _lock:
        entry = _entry(_read(strict=strict), name)
    for key in (_MANAGED_DIGEST, _MANAGED_DIGEST_PENDING):
        recorded = entry.get(key)
        if isinstance(recorded, str) and recorded and recorded == candidate:
            return True
    return False


def begin_managed_write(name: str, pending: str, *, current: str | None = None) -> None:
    """Record *pending* (the digest of the bytes about to be written) BEFORE the spec file
    is replaced. *current* is the digest of the spec CURRENTLY on disk, which the caller has
    just read and confirmed; it is written to the finalized slot so the on-disk file matches
    a recorded digest no matter how a prior or this write was interrupted. Call under the
    same spec lock as the write.

    Why *current* and not "promote the prior pending": a prior write can be interrupted in
    two ways, and only the caller knows which the file reflects. If its file replace landed,
    the file matches the prior pending; if it failed before the replace, the file still
    matches the prior finalized. Writing the digest of the ACTUAL on-disk bytes to finalized
    here covers both: this write's own replace failing then leaves finalized=current (still
    matching the unchanged file) and pending=the-new-digest, so the spec stays confirmable
    and the next rebuild refreshes it rather than freezing. When *current* is omitted (a
    first install, nothing on disk) only the pending slot is set.
    """
    with _locked():
        data = _read(strict=True)
        entry = data.get(name)
        if not isinstance(entry, dict):
            entry = {}
        if isinstance(current, str) and current:
            entry[_MANAGED_DIGEST] = current
        # Bytes that reproduce the finalized digest keep the file confirmable at every
        # instant without a pending record, so an unchanged refresh leaves the sidecar
        # untouched. A pending already recorded is still overwritten, so finalize never
        # promotes a stale one.
        if str(pending) != entry.get(_MANAGED_DIGEST) or _MANAGED_DIGEST_PENDING in entry:
            entry[_MANAGED_DIGEST_PENDING] = str(pending)
        data[name] = entry
        _write(data)


def finalize_managed_write(name: str) -> None:
    """Promote the pending digest to the finalized slot and clear pending, AFTER the spec
    file has been replaced. A no-op finalized value is left untouched when no pending exists
    (nothing was begun). Call under the same spec lock as the write.
    """
    with _locked():
        data = _read(strict=True)
        entry = data.get(name)
        if not isinstance(entry, dict):
            return
        pending = entry.pop(_MANAGED_DIGEST_PENDING, None)
        if isinstance(pending, str) and pending:
            entry[_MANAGED_DIGEST] = pending
        if entry:
            data[name] = entry
        else:
            data.pop(name, None)
        _write(data)


def get_fork_info(name: str, *, strict: bool = False) -> dict | None:
    """Return ``{"forked_from": str, "private_to": str}`` for a forked copy, else None.

    A template spec cannot carry this itself (kiro-cli rejects unknown fields),
    so lineage lives here: ``forked_from`` names the template the copy was made
    from, ``private_to`` names the ONE crew whose edits land on this copy.

    ``strict`` propagates an unreadable sidecar instead of degrading it to
    "not a fork" — the spawn gate needs the distinction (an agent it cannot
    VERIFY as a non-fork must not pass), while display callers stay lenient.
    """
    with _lock:
        entry = _entry(_read(strict=strict), name)
    origin = entry.get(_FORKED_FROM)
    owner = entry.get(_PRIVATE_TO)
    if isinstance(origin, str) and origin and isinstance(owner, str) and owner:
        return {_FORKED_FROM: origin, _PRIVATE_TO: owner}
    return None


def set_fork_info(name: str, forked_from: str, private_to: str) -> None:
    """Record that template *name* is *private_to*'s copy of *forked_from*."""
    with _locked():
        data = _read(strict=True)
        entry = data.get(name)
        if not isinstance(entry, dict):
            entry = {}
        entry[_FORKED_FROM] = str(forked_from)
        entry[_PRIVATE_TO] = str(private_to)
        data[name] = entry
        _write(data)


def clear_fork_info(name: str, *, before_landing: Callable[[], None] | None = None) -> None:
    """Drop *name*'s lineage so it lists as a shared template again.

    *before_landing* runs once the document without it is written out and only its rename is
    left, so what that does and the drop happen together: one that raises leaves the lineage,
    and after it the drop needs no disk space.

    Only the fork fields go; ``model_managed`` / ``cc_model`` stay, which is
    what distinguishes this from :func:`prune`. A publish records lineage
    before its destination file exists and calls this once the crew's
    binding has moved onto the new name.
    """
    with _locked():
        data = _read(strict=True)
        entry = data.get(name)
        if not isinstance(entry, dict):
            return
        entry.pop(_FORKED_FROM, None)
        entry.pop(_PRIVATE_TO, None)
        if entry:
            data[name] = entry
        else:
            data.pop(name, None)
        if before_landing is None:
            _write(data)
        else:
            _write(data, on_staged=lambda _fd: before_landing())


def all_fork_info() -> dict[str, dict]:
    """Map of template name -> fork info for every recorded fork (one read).

    Bulk form for scans (``list_agents`` enriches every row); per-name callers
    use :func:`get_fork_info`.
    """
    with _lock:
        data = _read(strict=True)
    out: dict[str, dict] = {}
    for name, entry in data.items():
        if not isinstance(entry, dict):
            continue
        origin = entry.get(_FORKED_FROM)
        owner = entry.get(_PRIVATE_TO)
        if isinstance(origin, str) and origin and isinstance(owner, str) and owner:
            out[name] = {_FORKED_FROM: origin, _PRIVATE_TO: owner}
    return out


def prune(name: str) -> None:
    """Drop an agent's entry entirely (call when the agent is deleted)."""
    with _locked():
        data = _read(strict=True)
        if name in data:
            data.pop(name, None)
            _write(data)


def lift_and_strip_bookkeeping(config: MutableMapping[str, object], name: str) -> bool:
    """Lift ``model_managed`` / ``cc_model`` into the sidecar when unset; strip both.

    kiro-cli rejects unknown fields on the whole agent spec. Every writer that
    persists a kiro agent JSON must run this so those keys, owned only by
    Kiro Crew, never land on disk. When the sidecar already holds a value, a
    stale key in *config* is discarded rather than clobbering the
    authoritative sidecar (same rule as ``migrate_agent_specs`` /
    ``_refresh_dynamic_fields`` / the per-agent PATCH handler).

    A key is only LIFTED when it has the right type — ``bool`` for
    ``model_managed``, non-empty ``str`` for ``cc_model`` — mirroring the read
    guards in :func:`get_model_managed` / :func:`get_cc_model`. A hand-edited
    PUT body (the dashboard's free-text Agent Config textarea) can carry e.g.
    ``"model_managed": "false"``, and ``bool("false")`` is ``True``: silently
    coercing that would flip the flag's meaning rather than just ignore the
    bad value. The key is ALWAYS stripped from *config* regardless of type,
    since it must never reach the kiro spec either way.

    The unset check reads strict: a present but unreadable sidecar raises
    (``OSError`` / ``ValueError``) instead of reading as unset, so a transient
    read error can't lift a stale spec value over the owner's recorded one.

    Returns True if either key was present on *config* (and removed).
    """
    changed = False
    if _MODEL_MANAGED in config:
        value = config[_MODEL_MANAGED]
        if isinstance(value, bool):
            # One strict, locked set-if-unset: a concurrent writer (e.g. an
            # explicit-model PATCH racing a stale config PUT) can't sneak a
            # value in between the check and the lift, and an unreadable
            # sidecar raises rather than reading as "unset" -- a lenient read
            # would lift a stale spec flag over the owner's recorded pick.
            claim_model_managed_if_unset(name, value)
        else:
            logger.warning("Discarding non-bool model_managed=%r for agent %r", value, name)
        config.pop(_MODEL_MANAGED, None)
        changed = True
    if _CC_MODEL in config:
        value = config[_CC_MODEL]
        if isinstance(value, str):
            with _lock:
                if value and get_cc_model(name, strict=True) is None:
                    set_cc_model(name, value)
        elif value:
            logger.warning("Discarding non-string cc_model=%r for agent %r", value, name)
        config.pop(_CC_MODEL, None)
        changed = True
    return changed
