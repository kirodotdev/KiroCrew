"""Config validation + the validated-data cache for KiroCrew.

Extracted from ``config/loader.py`` so the schema-driven validation logic and
the process-global validated-config cache live apart from the config DTO
definitions and the loader's read/merge orchestration.

What lives here:
- Schema-introspection helpers (``_is_sensitive_path``, ``_mask_value``,
  ``_apply_field_default``, …) used while validating.
- ``validate_config_data()`` — runs Draft-07 schema validation
  (``schema_check``), logs human-readable warnings, and removes invalid values
  in-place so the loader falls back to field defaults. Never raises.
- ``ConfigCache`` — a small wrapper around the process-global validated-data
  cache, with an explicit ``clear()`` (replacing the bare module globals that
  were impossible to reset/inject in tests).

What deliberately stays in ``config/loader_document.py``:
- ``_config_fingerprint()`` — it reads ``config_path()`` / ``config_local_path()``,
  which the test suite patches via ``kiro_crew.config.loader.config_path``; keeping
  it there preserves that monkeypatch seam. The loader computes the fingerprint
  and passes it in, so this module never resolves config paths itself.

Logging note: config-validation warnings ("unrecognized top-level keys",
"deprecated field", "enum violation", …) are emitted on the
``kiro_crew.config.loader`` logger — not this module's ``__name__`` logger — to
preserve the loader's observable warning channel (asserted by the test suite).
All names here are re-exported from ``config/loader.py`` for backward
compatibility.
"""

from __future__ import annotations

import hashlib
import logging
import threading
from typing import Any, Iterable

from kiro_crew.apps.builtin_host_grants import config_top_keys as _builtin_config_top_keys
from kiro_crew.config import schema_check
from kiro_crew.config.fields import _coerce_bool
from kiro_crew.user_json import copy_json_document

# Top-level config.json sections an app owns and reads from the file directly,
# with no modelled field in this core. Installed apps and companion plugins add
# their manifest declarations at validation time. This literal remains the
# compatibility fallback for keys that predate that manifest field. Not in
# _KNOWN_CONFIG_SECTIONS
# (no dataclass parses them) and not in CONFIG_RESERVED_TOP_KEYS (they must
# survive save(), not be dropped by it): the loader already captures them into
# _extra_sections and re-emits them like any other unmodelled section. The one
# thing that sets them apart is that they are NOT unrecognized -- the product
# itself tells the operator to write them -- so the unrecognized-top-level-key
# warning below skips them, or every launch scolds the user for following Kiro
# Crew's own instructions. Private to this module because that warning is the
# only consumer. The members are not spelled here: a shipped built-in declares its
# own in its host grants (``config_top_keys``, read through
# ``kiro_crew.apps.builtin_host_grants``), so this core names no app and the set is
# empty when no built-in declares one. Read once at import, so validation itself
# stays the in-memory-only consumer the extension registry below requires.
_APP_OWNED_TOP_KEYS: frozenset = _builtin_config_top_keys()

# Top-level config.json sections THIS CORE reads, but does not model as a
# dataclass field: the settings UI persists them, or the docs tell the operator to
# write them, and a core module reads them back -- so, exactly like the keys save()
# stamps (CONFIG_RESERVED_TOP_KEYS), the product put them there and warning
# "unrecognized" about them is a false positive. They differ from the reserved
# keys in that they carry live operator settings that must survive save(): the
# loader captures them into _extra_sections and re-emits them via to_dict(), so
# they are NOT reserved (reserved keys are dropped on save). They differ from
# _APP_OWNED_TOP_KEYS only in who owns the reader -- core here, a builtin app
# there -- which is why they are a separate set and not a host-grant declaration:
# a core-owned section has no app to declare itself through.
# Excluded only in the shape the reader keeps -- a JSON object -- so a scalar
# written by hand keeps the one warning that says it is being ignored.
#   * voice_reply -- the dashboard/Slack voice settings block. Written by
#     slack/interactions_modals.py (``data.setdefault("voice_reply", {})``) and
#     dashboard/chat_voice.py (persisted with json.dump), and read back on
#     startup by slack/handler_runtime/voice.py::load_voice_reply_config
#     (``cfg.raw.get("voice_reply")``), and also by
#     telegram/transport_dispatch.py (``raw.get("voice_reply")``). No
#     SCHEMA_REGISTRY entry.
#   * connections -- the Connections block. The Settings → Connections & MCP OAuth app form
#     writes ``connections.oauth_clients.<slug>.client_id``
#     (dashboard/handlers/connections.py::_write_oauth_client), read back by
#     connections/oauth_clients.py::_config_client_id; the
#     ``connections.tool_aliases`` gate is read by
#     agent_materialization/mcp_aliases.py. No SCHEMA_REGISTRY entry.
#   * sel -- the operator's raise of the security event log's keep count,
#     ``sel.keep``, written by hand as configuration.md says and read by
#     sel_rotation._read_operator_keep in every process that trims the log. No
#     SCHEMA_REGISTRY entry, so Crew never writes a default copy of it.
_CORE_OWNED_TOP_KEYS: frozenset = frozenset({"voice_reply", "connections", "sel"})

# Core-owned top-level sections whose kept shape is a JSON *array*, not an
# object. Same rationale as _CORE_OWNED_TOP_KEYS, but the reader keeps a list,
# so the dict gate below would still report them. Excluded only when the value
# is a list, so a non-list written by hand keeps the one warning that says it is
# being ignored.
#   * channel_presets -- the persistent-channel message presets. The operator
#     sets this list in config.json (documented in
#     docs/system-specs/modules/persistent-agent-channels.md) and the dashboard
#     reads it back via dashboard/handlers_channel.py::_load_presets, served at
#     GET /api/channels/presets. No SCHEMA_REGISTRY entry.
_CORE_OWNED_TOP_LIST_KEYS: frozenset = frozenset({"channel_presets"})

# Top-level config.json RECORDS this core writes for itself, as opposed to the
# settings above that an operator writes and a core module reads. Warning
# "unrecognized" about them is the same false positive -- the product put them
# there -- but they are kept out of _CORE_OWNED_TOP_KEYS, whose members each
# name a reader (test_config_core_owned_sections.py pins that). Like those, they
# round-trip through _extra_sections (they are NOT reserved, which save() drops),
# and they are excluded only in the shape the writer emits, a JSON object.
#   * removedTools -- the shipped tools a person removed in the dashboard's Agent
#     Config tab, written by dashboard/agent_admin/agent_config.py
#     (``_record_removed_tools``, ``PUT /api/agent/config``).
_CORE_WRITTEN_TOP_RECORD_KEYS: frozenset = frozenset({"removedTools"})

#: Validation runs through the in-house Draft-07 checker (``config.schema_check``);
#: jsonschema is not imported. Callers and tests read or patch this flag, and
#: ``False`` turns validation off, the path the tests exercise.
_HAS_JSONSCHEMA = True

# Config-validation warnings are part of the loader's observable contract, so
# they are emitted on the loader's logger channel (see module docstring).
logger = logging.getLogger("kiro_crew.config.loader")

#: What a present non-string ``agent.acp_backend`` is replaced with in the loaded
#: data: the Kiro CLI floor for an unusable value, kept apart from a stored Kiro
#: CLI pick (``"kiro"``). Never written to disk: full-document saves restore the
#: harness fields from the file (``_restore_stored_harness_fields``).
MALFORMED_BACKEND_FLOOR = "\x00malformed-acp-backend"

# Deprecated fields survive load and save, so repeated config reads cannot clear
# their warning. A digest remembers each observed field value for this process
# without retaining configured credentials in the warning registry. Step 2b's
# approve patterns are remembered here the same way.
_REPORTED_DEPRECATED_FIELDS: set[tuple[str, bytes]] = set()
_DEPRECATED_WARNING_LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# Schema-introspection helpers
# ---------------------------------------------------------------------------


def _lookup_schema_node(schema: dict, dot_path: str) -> dict | None:
    """Walk the JSON Schema tree to find the node for a dot-separated path."""
    parts = dot_path.split(".")
    node = schema
    for part in parts:
        # Numeric path components (array indices like "0", "1") are consumed
        # by descending into the schema's `items` — they carry no property
        # name, just signal "inside an array element".
        if part.isdigit():
            items = node.get("items", {})
            if items:
                node = items
            else:
                return None
            continue
        props = node.get("properties", {})
        if part in props:
            node = props[part]
        else:
            # For array-typed fields, descend into items.properties
            items = node.get("items", {})
            items_props = items.get("properties", {})
            if part in items_props:
                node = items_props[part]
            else:
                return None
    return node


def _is_sensitive_path(schema: dict, dot_path: str) -> bool:
    """Return True if the field at *dot_path*, or any field holding it, is sensitive.

    A value inside a sensitive container (an entry of ``telemetry.otlp_endpoints``)
    is as secret as the container, though its generated ``items`` schema carries
    no ``x-meta`` of its own.
    """
    parts = dot_path.split(".")
    for end in range(len(parts), 0, -1):
        node = _lookup_schema_node(schema, ".".join(parts[:end]))
        if node is not None and node.get("x-meta", {}).get("sensitive", False):
            return True
    return False


def _is_deprecated_path(schema: dict, dot_path: str) -> bool:
    """Return True if the field at *dot_path* is marked deprecated."""
    node = _lookup_schema_node(schema, dot_path)
    if node is None:
        return False
    return node.get("x-meta", {}).get("deprecated", False)


def _holds_nothing(value: object) -> bool:
    """True for a stored value with nothing in it: null, or an empty map/list/string.

    Deliberately NOT plain falsiness: ``False`` and ``0`` are real settings an
    operator chose, and a deprecated flag set to ``False`` still deserves the
    deprecation notice.
    """
    return value is None or (isinstance(value, (dict, list, str)) and not value)


def _is_own_default(value: object, default: object) -> bool:
    """True when a stored value is the field's own default.

    Such a value behaves exactly as an absent key, so there is nothing for the
    operator to migrate. A bool never equals a number here, so a deprecated
    flag's ``False`` is not read as a numeric ``0`` default or the reverse.
    """
    return isinstance(value, bool) == isinstance(default, bool) and value == default


#: Deprecated fields no owner is told about: they change nothing, and Kiro Crew wrote them
#: itself. Earlier builds saved ``agent.kas_bundle`` with an API key and from the engine
#: switch; ``loader_builders._note_kas_bundle_ignored`` logs a saved one.
_IGNORED_AND_SELF_WRITTEN = frozenset({"agent.kas_bundle"})


def _get_help_text(schema: dict, dot_path: str) -> str:
    """Return the help text for the field at *dot_path*."""
    node = _lookup_schema_node(schema, dot_path)
    if node is None:
        return ""
    return node.get("x-meta", {}).get("help", "")


def _mask_value(value: object, sensitive: bool) -> str:
    """Return a display string for a value, masking if sensitive."""
    if sensitive:
        return '"***"'
    return repr(value)


def _dot_path_from_json_path(path: list) -> str:
    """Convert a jsonschema error path (deque of keys) to a dot-separated string."""
    return ".".join(str(p) for p in path)


def _actual_type_name(value: object) -> str:
    """Return a human-readable type name for a JSON value."""
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    if value is None:
        return "null"
    return type(value).__name__


#: Exact dot-paths whose malformed values must SURVIVE advisory validation.
#:
#: ``_apply_field_default`` repairs a violating value by removing it so the
#: loader falls back to defaults. Whether that repair is safe depends on the
#: DIRECTION of the field's default:
#:
#: * ``publish`` (the section) and ``publish.allowed_destinations``: the
#:   default is **open** (no restriction), so repairing a malformed narrowing
#:   silently widens it to allow-all with no denial and no audit record.
#:   The loader's recording coercion (``_coerced_section``) and the
#:   gate's fail-closed checks are the honest handlers — but they can only run
#:   if validation leaves the evidence in place. Keeping the value also keeps
#:   security behaviour identical whether or not ``jsonschema`` is installed
#:   (validation is a no-op without it), which is the split that let this gap
#:   ship unnoticed.
#:
#: * Every OTHER publish field stays repairable, deliberately. For a field
#:   whose default is **restrictive** the repair is the safe direction, and
#:   preserving the malformed value can itself widen: a dict-shaped
#:   ``publish.relocate_roots`` of ``{"/etc": false}`` iterates as its keys in
#:   the loader's comprehension and would inject ``/etc`` as an allowed
#:   relocate root, where the repaired default ``[]`` means home-only.
#:
#: * ``dashboard`` (the section) and ``dashboard.tailscale``: same open
#:   direction, one narrowing deeper. ``dashboard.tailscale.allowed_logins``
#:   is the ONLY restriction on which tailnet peer may authenticate, and its
#:   default is the empty list — which the loader turns into
#:   ``trust_identity = False``, i.e. **no login restriction at all**. So
#:   repairing either enclosing object dropped the operator's allowlist and
#:   admitted every tailnet peer holding a token, where before only an
#:   allowlisted login was admitted. Note the deeper
#:   ``dashboard.tailscale.allowed_logins`` itself needs no entry: at three
#:   segments it is already past ``_apply_field_default``'s depth cap, so a
#:   malformed list value is kept today.
#:
#: * ``memory``: new private provisioning defaults to enabled. Preserve an
#:   unreadable section so the loader records its degradation and the creation
#:   guard refuses instead of treating the operator's setting as absent.
#:
#: * ``hooks`` (the section) and ``hooks.confirm_tools``: the confirm list's
#:   default is **open** (no call asks), so repairing a malformed list -- or a
#:   non-object section that carried it, which an overlay can use to replace the
#:   base file's -- to absent would let every static grant and
#:   ``auto_approve_tools`` grant it was written to withhold through. Preserved,
#:   the loader records a non-object section as degraded (``_coerced_section``)
#:   and ``governance._confirm_tool_patterns`` reads it, or a present non-list
#:   value, as an unknown list, so the writers and the gate withhold instead.
#:
#: * ``agent`` (the section): ``agent.kas_persist_mcp_sign_in`` and
#:   ``agent.kas_api_key_sign_in`` default to on, so an overlay whose ``agent`` is
#:   not an object (``{"agent": null}``) and replaces the base file's section
#:   would, repaired to absent, drop a stored ``false`` and start storing OAuth
#:   tokens or hand ``KIRO_API_KEY`` to the engine. Preserved, ``_coerced_section``
#:   records ``agent`` as degraded, and ``kas_secret_storage.persistence_enabled``
#:   and ``auth.bridge.api_key_sign_in_setting`` read it as off, so sign-ins stay
#:   in memory and the key stays unused.
#:
#: * ``workspaces``: the table names WHERE the Global V1 memory workspaces
#:   live, some possibly at absolute directories outside the data home, and the
#:   folder-steering memory-store fence is built from it. Repairing a malformed
#:   table to ``{}`` reads as "no workspaces configured", and a fence built
#:   from that covers only the default directory -- so a steering root that
#:   contains an operator's external workspace would be admitted and read.
#:   Preserved, the loader records ``DEGRADED_WORKSPACES`` and the fence
#:   refuses every root until the table is readable again.
#:
#: * ``mcp_gateway`` (the section): ``apps_enabled`` and
#:   ``forward_declared_env`` default to on, so an overlay whose ``mcp_gateway``
#:   is not an object and replaces the base file's section would, repaired to
#:   absent, drop a stored ``false``. Preserved, ``_coerced_section`` records
#:   ``mcp_gateway`` as degraded and both gates read it as off.
#:
#: * ``mcp`` (the section): ``protect_kiro_permission_rules`` defaults to off,
#:   so an overlay whose ``mcp`` is not an object and replaces the base file's
#:   section would, repaired to absent, drop a stored ``true`` and open the
#:   fence. Preserved, ``_coerced_section`` records ``mcp`` as degraded and
#:   ``security.paths._permission_rule_rows`` keeps the fence on; the section's
#:   other settings read their defaults.
#:
#: * ``monitoring`` (the section): ``require_system_cli`` defaults to off, so a
#:   ``monitoring`` that is not an object, repaired to absent, would drop a stored
#:   ``true`` and let the monitors run a user-owned provider CLI. Preserved,
#:   ``_coerced_section`` records ``monitoring`` as degraded and
#:   ``monitoring.provider_cli.monitors_require_system_cli`` answers on; the
#:   section's other settings read their defaults.
#:
#: * ``tunnel.relay_enabled``: unset (the default) hosts a Crew that has a team
#:   key or a workload identity, so repairing a quoted ``"false"`` to absent would
#:   turn such a Crew ON. Preserved, the value is not a boolean, and the section
#:   builder (``section_builders._relay_enabled``) reads anything but a boolean or
#:   ``null`` as off, which is the gate every relay reader asks.
#:
#: * ``tunnel.relay_lease_region``: a value the person did not give (absent, null,
#:   empty or blank) leases from us-east-1; any value they gave must be a known
#:   Region, or the relay refuses and sends nothing. So a given bad value is preserved,
#:   never repaired to ``""``: the section builder passes it through and
#:   ``RelaySettings.validate`` refuses it, naming the setting.
#:
#: * ``dashboard.feature_previews``: absent turns the ``FEATURE_PREVIEW_DEFAULT_ON``
#:   previews on, so repairing a ``false`` written in place of the map to absent would
#:   turn them ON. Preserved, the loader
#:   (``loader_builders._feature_previews``) reads a value that is not an object as
#:   every default-on preview off.
#:
#: Exact-match only: this is a per-path judgment, not a subtree rule. The
#: registry is only half of a fix — a preserved value changes nothing unless a
#: gate reads it: for most paths the loader RECORDS the degradation and a gate
#: reads ``KiroCrewConfig.degraded_sections``; for ``tunnel.relay_enabled`` and
#: ``tunnel.relay_lease_region`` the section builder and its reader are the gate
#: (bullets above). Adding a path without a gate just keeps evidence nobody reads.
_FAIL_CLOSED_PATHS = frozenset(
    {
        "agent",
        "publish",
        "publish.allowed_destinations",
        "dashboard",
        "dashboard.tailscale",
        "dashboard.feature_previews",
        "memory",
        "workspaces",
        "hooks",
        "hooks.confirm_tools",
        "mcp_gateway",
        "mcp",
        "monitoring",
        "tunnel.relay_enabled",
        "tunnel.relay_lease_region",
    }
)


def _is_flat_workspace_string(dot_path: str, value: object) -> bool:
    """Whether *value* is the flat ``workspaces.<name>: "<dir>"`` form."""
    parts = dot_path.split(".")
    return len(parts) == 2 and parts[0] == "workspaces" and isinstance(value, str)


def _apply_field_default(data: dict, dot_path: str) -> bool:
    """Remove the invalid value at *dot_path* so the loader falls back to defaults.

    Only handles top-level and one-level nested paths (e.g. ``agent.provider``);
    returns whether the value was actually removed. The depth cap is
    deliberate: deeper paths reach values inside dict-typed fields
    (``memory_stores.<name>.embedding_provider``, declared terminal sub-keys)
    that the LOADER tolerates and round-trips even where the generated schema
    is stricter — removing them here would make validation destroy
    loader-valid data. Callers use the return value to log honestly: a kept
    value must not be reported as "using default".

    Values at a fail-closed path (see :data:`_FAIL_CLOSED_PATHS`) are never
    removed: repairing them to their open defaults silently widens a security
    narrowing, and the loader/gate pair downstream turns the preserved
    malformed value into a recorded degradation and a denial instead.
    """
    if dot_path in _FAIL_CLOSED_PATHS:
        return False
    parts = dot_path.split(".")
    if len(parts) == 1:
        data.pop(parts[0], None)
        return True
    if len(parts) == 2:
        section = data.get(parts[0])
        if isinstance(section, dict):
            section.pop(parts[1], None)
            return True
    return False


#: The spellings :func:`~kiro_crew.config.fields._coerce_bool` reads as a bool.
_BOOL_SPELLINGS = frozenset({"true", "false", "1", "0", "yes", "no", "on", "off"})


def _quoted_bool_hint(expected: object, value: object, sensitive: bool) -> str:
    """The fix to name when a boolean field holds a quoted boolean such as ``"false"``.

    The value is still refused (the setting reads as its default); the hint only
    tells the operator why their ``"false"`` did nothing and how to write it.
    Empty for any other mismatch, and for a sensitive path, whose value is masked.
    """
    types = expected if isinstance(expected, list) else [expected]
    if sensitive or "boolean" not in types or not isinstance(value, str):
        return ""
    if value.strip().lower() not in _BOOL_SPELLINGS:
        return ""
    return "; a quoted boolean is ignored: write true or false without quotes to set it"


def _coerce_legacy_numeric_values(data: dict, schema: dict) -> None:
    """Normalize legacy numeric strings before JSON Schema validation.

    Older config writers persisted some numeric fields as strings. The loader
    still accepts those values, so validation must not discard them before the
    field-level compatibility parsers can run. Malformed and non-finite values
    remain unchanged and are handled by the normal validation/loader fallback.
    """
    properties = schema.get("properties", {})
    if not isinstance(properties, dict):
        return
    for key, node in properties.items():
        if key not in data or not isinstance(node, dict):
            continue
        value = data[key]
        raw_type = node.get("type")
        types = raw_type if isinstance(raw_type, list) else [raw_type]
        if "integer" in types:
            if isinstance(value, str):
                try:
                    data[key] = int(value)
                except (TypeError, ValueError, OverflowError):
                    pass
            elif isinstance(value, float) and value.is_integer():
                data[key] = int(value)
        elif "number" in types and isinstance(value, str):
            try:
                numeric_value = float(value)
            except (TypeError, ValueError, OverflowError):
                continue
            if numeric_value == numeric_value and numeric_value not in (
                float("inf"),
                float("-inf"),
            ):
                data[key] = numeric_value
        elif isinstance(value, dict):
            _coerce_legacy_numeric_values(value, node)


# ---------------------------------------------------------------------------
# Validated-data cache
#
# KiroCrewConfig.load() is called on per-message / per-request hot paths (skill
# triggering, context build, dashboard handlers). The expensive part is NOT the
# dataclass construction — it is reading config.json (+ config.local.json),
# json.loads, _deep_merge, and the full JSON Schema validation against the whole
# config schema. We cache ONLY that validated, merged dict, keyed on a cheap
# fingerprint (path + st_mtime_ns + st_size + st_mode) of both files, computed by
# the loader. On a cache hit load() still builds fresh dataclasses from a deep
# copy, so the 100+ callers that mutate the returned config in place (settings
# handlers, the write-back migration) never corrupt the shared cache.
# mtime-keying (not a blind TTL) means a runtime edit — e.g. via the dashboard
# settings handler that calls save() — is reflected on the very next load();
# save() also invalidates eagerly.
# ---------------------------------------------------------------------------


class ConfigCache:
    """Thread-safe cache of one validated, merged config dict keyed on a fingerprint.

    Replaces the bare ``_CONFIG_CACHE`` module global so the cache can be reset
    deterministically in tests via :meth:`clear`. The loader owns fingerprint
    computation and passes it in; this object never stats the config files.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # (fingerprint, deep-copyable validated data dict, opaque sidecar,
        #  digest of the bytes that read parsed)
        self._entry: tuple[tuple, dict, dict, str | None] | None = None
        # Monotonic invalidation token. A loader captures this before disk I/O;
        # clear() advances it so that reader cannot publish a pre-write snapshot
        # afterward even when a coarse filesystem reports the same fingerprint.
        self._generation = 0

    def generation(self) -> int:
        """Return the current invalidation token for a prospective disk read."""
        with self._lock:
            return self._generation

    def get(self, fingerprint: tuple) -> dict | None:
        """Return a deep copy of the cached dict if *fingerprint* matches, else None.

        The deep copy is mandatory: load() and its callers mutate the returned
        structure (the write-back migration adds a default agent; settings
        handlers assign nested fields), so the cached original must never be
        handed out.
        """
        with self._lock:
            if self._entry is not None and self._entry[0] == fingerprint:
                return copy_json_document(self._entry[1])
        return None

    def get_with_sidecar(self, fingerprint: tuple) -> tuple[dict, dict, str | None] | None:
        """Return ``(data, sidecar, content_digest)`` from ONE lock hold, else None.

        The sidecar carries facts about the SAME read that the merged dict cannot
        express — today, the pre-overlay base values the loader needs to round-trip
        unknown keys correctly. The two halves describe one read and must be
        served together: a ``save()`` on another thread calls ``clear()``, and
        fetching them in two steps let the dict land before the clear and the
        sidecar after it — a merged document with an EMPTY base shadow, which the
        loader would then capture from as if no overlay existed, deleting shadowed
        base keys on the next save. There is deliberately no separate sidecar
        accessor: the lock makes the pair all-or-nothing.

        ``content_digest`` is the third fact about that one read and leaves under the
        same hold for the same reason: it says WHICH BYTES this entry was parsed
        from, which the fingerprint cannot. A fingerprint is stat metadata, so a
        replacement landing the same byte count can present an identical one, and a
        caller would then pair this entry's data with a digest of different bytes.
        ``None`` means the storing caller named none -- it did no disk read, or could
        not read the files whole -- so a caller needing provenance must treat it as
        unknown rather than as a match.
        """
        with self._lock:
            if self._entry is not None and self._entry[0] == fingerprint:
                return (
                    copy_json_document(self._entry[1]),
                    copy_json_document(self._entry[2]),
                    self._entry[3],
                )
        return None

    def store(
        self,
        data: dict,
        fingerprint: tuple,
        sidecar: dict | None = None,
        *,
        expected_generation: int | None = None,
        content_digest: str | None = None,
    ) -> bool:
        """Cache *data* when no invalidation occurred since its disk read began.

        *fingerprint* MUST be the one captured BEFORE the files were read (by
        ``load()``), not a fresh stat. Normally a write changes that fingerprint,
        so the next ``load()`` misses. A same-size replacement on a coarse-time
        filesystem can remain indistinguishable, however; *expected_generation*
        closes that gap. ``clear()`` advances the token, and a reader holding an
        older token is refused rather than restoring stale data after the clear.

        *content_digest* is the digest of the bytes this *data* was parsed from, so
        the entry can answer which content it represents rather than only which stat
        signature it was filed under. A caller that read no bytes has none to give
        and passes nothing, which records the provenance as unknown.

        Returns whether the value was stored. Callers that do not perform disk
        I/O may omit *expected_generation* and retain the original unconditional
        cache-insertion behavior.
        """
        with self._lock:
            if expected_generation is not None and expected_generation != self._generation:
                return False
            self._entry = (
                fingerprint,
                copy_json_document(data),
                copy_json_document(sidecar or {}),
                content_digest,
            )
            return True

    def clear(self) -> None:
        """Drop the cached config and invalidate every in-flight disk read."""
        with self._lock:
            self._entry = None
            self._generation += 1


# Process-global cache instance.
_CONFIG_CACHE = ConfigCache()
# Back-compat alias for callers still referencing the module-level global
# `kiro_crew.config.loader._CONFIG_CACHE_LOCK`. Do NOT acquire this externally —
# all locking is internal to ConfigCache; the alias can be dropped once nothing
# references that name.
_CONFIG_CACHE_LOCK = _CONFIG_CACHE._lock


# Top-level config keys declared by installed extension manifests, one immutable
# snapshot per fixed discovery source. Each manifest parser bounds its own
# declaration; validation reads only this in-memory union.
_EXTENSION_CONFIG_KEY_SOURCES = ("apps", "plugins")
_extension_config_keys_lock = threading.Lock()
_extension_config_keys: dict[str, frozenset[str]] = {
    source: frozenset() for source in _EXTENSION_CONFIG_KEY_SOURCES
}


def replace_extension_config_keys(source: str, keys: Iterable[str]) -> frozenset[str]:
    """Atomically publish one fixed discovery source's key snapshot.

    Discovery and lifecycle code call this after filesystem or distribution-
    metadata work. Unknown source names are ignored so the process-global
    registry cannot grow with caller-controlled identifiers. Returns the
    snapshot now held for *source*.
    """
    if source not in _EXTENSION_CONFIG_KEY_SOURCES:
        logger.debug("Ignoring unknown extension config-key source %r", source)
        return frozenset()
    snapshot = frozenset(keys)
    with _extension_config_keys_lock:
        _extension_config_keys[source] = snapshot
    return snapshot


def extension_config_keys(source: str) -> frozenset[str]:
    """Return the published snapshot for one fixed discovery source."""
    with _extension_config_keys_lock:
        return _extension_config_keys.get(source, frozenset())


def _installed_extension_config_keys() -> set[str]:
    """Return the in-memory union of app and companion declarations.

    Never raises, imports modules, reads files, or inspects distributions.
    """
    try:
        with _extension_config_keys_lock:
            return set().union(*_extension_config_keys.values())
    except Exception:
        logger.debug("Could not read extension config key registry", exc_info=True)
        return set()


def prime_extension_config_keys() -> None:
    """Populate app and admitted-plugin key snapshots before first validation.

    This is synchronous startup work. Callers invoke it before creating an
    asyncio event loop; validation itself remains an in-memory-only consumer.
    """
    # The owner, not the ``apps.manager`` facade: the scan needs only the records, and
    # the facade's install and lifecycle owners would load in every MCP helper at start.
    from kiro_crew.apps.manager_records import refresh_app_config_keys
    from kiro_crew.platform.discovery import refresh_installed_plugin_config_keys

    refresh_app_config_keys()
    refresh_installed_plugin_config_keys()


#: ``(schema, validator)`` for the last schema validated. Holding the schema keeps
#: its ``id`` from being reused; a different schema object builds a new validator.
_VALIDATOR_CACHE: list[tuple[dict, Any]] = []  # process-cache-ok: keyed by schema object identity


def _schema_validator(schema: dict) -> Any:
    """A validator for *schema*, checked once and reused.

    Checking the schema (``schema_check.check_schema``, which refuses any keyword
    the checker does not implement) is work the config schema needs only once:
    it is built once at import, so repeating it would cost every config load.
    """
    if _VALIDATOR_CACHE and _VALIDATOR_CACHE[0][0] is schema:
        return _VALIDATOR_CACHE[0][1]
    schema_check.check_schema(schema)
    validator = schema_check.SchemaChecker(schema)
    _VALIDATOR_CACHE[:] = [(schema, validator)]
    return validator


def validate_config_data(data: dict) -> dict:
    """Validate *data* against the config JSON Schema.

    Logs warnings for any issues found and mutates *data* in-place to
    remove invalid values (so the loader falls back to field defaults).
    Always returns *data* — never raises.
    """
    if not _HAS_JSONSCHEMA:
        return data

    # circular import: schema.py imports KiroCrewConfig from config.loader, which
    # re-exports this module — importing schema at module level here would close
    # a config.loader -> validation -> schema -> loader cycle at import time.
    from kiro_crew.config.loader import (
        CONFIG_RESERVED_TOP_KEYS,
        _validated_stt_model,
        _validated_stt_provider,
    )
    from kiro_crew.config.schema import JSON_SCHEMA, SCHEMA_REGISTRY

    # 1. Detect unrecognized top-level keys. The schema registry models only the
    # config's *sections*, so the keys save() stamps itself are not in it and
    # must be excluded — otherwise every load of a config Kiro Crew has ever
    # saved warns about Kiro Crew's own bookkeeping. A section a builtin app owns
    # and reads from the file directly (_APP_OWNED_TOP_KEYS), or that this core
    # reads without a dataclass model (_CORE_OWNED_TOP_KEYS), is not in the
    # registry either and is excluded for the same reason: the product told the
    # operator to write it, or wrote it itself. Excluded only in the
    # shape the reader keeps -- a JSON object. A reader keeps only a dict and
    # silently falls back on anything else, so a scalar written by hand would
    # otherwise lose the one warning that tells the operator it is being ignored.
    # A core-owned section whose reader keeps a list instead
    # (_CORE_OWNED_TOP_LIST_KEYS) is excluded only when its value is a list, for
    # the same reason. A record this core writes for itself
    # (_CORE_WRITTEN_TOP_RECORD_KEYS) is excluded only in the object shape its
    # writer emits.
    known_top_keys = {e.path for e in SCHEMA_REGISTRY if "." not in e.path and e.path != "*"}
    declared_app_keys = set(_APP_OWNED_TOP_KEYS)
    declared_app_keys.update(_installed_extension_config_keys())
    app_owned_sections = {k for k in declared_app_keys if isinstance(data.get(k), dict)}
    core_owned_sections = {k for k in _CORE_OWNED_TOP_KEYS if isinstance(data.get(k), dict)}
    core_owned_lists = {k for k in _CORE_OWNED_TOP_LIST_KEYS if isinstance(data.get(k), list)}
    core_records = {k for k in _CORE_WRITTEN_TOP_RECORD_KEYS if isinstance(data.get(k), dict)}
    unknown = sorted(
        set(data.keys())
        - known_top_keys
        - CONFIG_RESERVED_TOP_KEYS
        - app_owned_sections
        - core_owned_sections
        - core_owned_lists
        - core_records
    )
    if unknown:
        logger.warning("Config: unrecognized top-level keys: %s", ", ".join(unknown))

    # 2. Detect deprecated fields and log warnings. A deprecated key that holds
    # nothing (an empty map/list/string, or null) carries nothing for the
    # operator to migrate, so it is not announced: warning on bare presence would
    # scold an install whose earlier build materialized the key's empty default
    # into every save, which the operator never wrote and cannot act on. The
    # same holds for a key holding the field's own default: the default-config
    # writer serializes every field, so a config Kiro Crew has just created
    # already carries it, and the loader would warn about its own write.
    for entry in SCHEMA_REGISTRY:
        if not entry.deprecated or entry.path in _IGNORED_AND_SELF_WRITTEN:
            continue
        parts = entry.path.split(".")
        # Check if the deprecated key is present in data
        node = data
        found = True
        for p in parts:
            if isinstance(node, dict) and p in node:
                node = node[p]
            else:
                found = False
                break
        if found and not _holds_nothing(node) and not _is_own_default(node, entry.default_value):
            value_digest = hashlib.sha256(repr(node).encode("utf-8")).digest()
            warning_key = (entry.path, value_digest)
            with _DEPRECATED_WARNING_LOCK:
                if warning_key in _REPORTED_DEPRECATED_FIELDS:
                    continue
                _REPORTED_DEPRECATED_FIELDS.add(warning_key)
            logger.warning(
                "Config: deprecated field '%s': %s",
                entry.path,
                entry.help,
            )

    # 2b. An approve pattern in the MCP wire spelling, bare or after the ``Running: ``
    # title prefix, grants nothing to an MCP call whose identity is verified: the gate
    # matches those only as ``@server/tool`` or ``Running: @server/tool``
    # (``gate_tiers._tier_operator_grants``). Warned once per pattern, like step 2.
    hooks = data.get("hooks")
    approve = hooks.get("auto_approve_tools") if isinstance(hooks, dict) else None
    for pattern in approve if isinstance(approve, list) else ():
        spelled = pattern.lower() if isinstance(pattern, str) else ""
        if spelled.startswith("running:"):
            spelled = spelled[len("running:") :].lstrip()
        if not spelled.startswith("mcp__"):
            continue
        warning_key = ("hooks.auto_approve_tools", hashlib.sha256(repr(pattern).encode()).digest())
        with _DEPRECATED_WARNING_LOCK:
            if warning_key in _REPORTED_DEPRECATED_FIELDS:
                continue
            _REPORTED_DEPRECATED_FIELDS.add(warning_key)
        logger.warning(
            "Config: hooks.auto_approve_tools pattern %r never approves an MCP call whose "
            "identity is verified; write it as '@<server>/<tool>'",
            pattern,
        )

    # 3. Normalize case-insensitive enum fields before validation
    agent = data.get("agent")
    if isinstance(agent, dict) and isinstance(agent.get("log_level"), str):
        agent["log_level"] = agent["log_level"].upper()
    # These two loaders fold case (and, for the heartbeat key, spaces) before
    # matching, so a stored "Dashboard" or "WAL" is a valid value; spelled the
    # loader's way here, the enum check keeps it instead of popping it.
    if isinstance(agent, dict) and isinstance(agent.get("task_store_journal_mode"), str):
        agent["task_store_journal_mode"] = agent["task_store_journal_mode"].lower()
    heartbeat = data.get("heartbeat")
    if isinstance(heartbeat, dict) and isinstance(heartbeat.get("default_deliver"), str):
        heartbeat["default_deliver"] = heartbeat["default_deliver"].strip().lower()

    # 3b. ``auto_update`` decides whether an unattended installer runs, and its
    # two wrong answers are not symmetric, so a type mismatch must not be
    # "repaired" to this field's True default: a hand-edited ``"false"`` (or a
    # ``0``) would then install on a host whose owner wrote the opposite. A
    # recognized spelling becomes its bool here, before the type check sees it,
    # and anything else unreadable becomes False. The loader applies the same
    # rule (``fields._coerce_bool``) for a host without ``jsonschema``.
    for key in ("auto_update", "overnight_update"):
        if key in data and not isinstance(data[key], bool):
            data[key] = _coerce_bool(data[key], False)

    # 3c. A retired verbosity level is renamed, not rejected: the enum check
    # would otherwise delete it and drop the user back to the verbose default.
    dashboard = data.get("dashboard")
    if isinstance(dashboard, dict) and "verbosity" in dashboard:
        from kiro_crew.config.sections import normalize_verbosity

        dashboard["verbosity"] = normalize_verbosity(dashboard["verbosity"])

    # 3a. Resolve the STT provider and model through the loader's own degradation
    # rules before the enum check can discard them. Both fields accept values that
    # are deliberately absent from their enum (a retired provider, and a model name
    # the catalog maps onto a current entry), and the loader answers each with a
    # specific warning and a specific replacement. An enum violation instead
    # deletes the key, so the parse site would fall back to the plain default and
    # the operator would be told only that a value was rejected. Normalizing here
    # makes the resolved value and the log identical whether or not ``jsonschema``
    # is installed, which is the whole point: this function is a no-op without it.
    stt = data.get("stt")
    # An edition-registered provider passes the resolver above but is not in the
    # schema's enum, which lists only the built-ins (the schema is built once at
    # import, before any context exists). Held aside across the enum check and put
    # back after it, so the check cannot delete a value the resolver accepted.
    registered_stt_provider: str | None = None
    if isinstance(stt, dict):
        if "provider" in stt:
            stt["provider"] = _validated_stt_provider(stt["provider"])
            from kiro_crew.config.sections_stt import _VALID_STT_PROVIDERS

            if stt["provider"] not in _VALID_STT_PROVIDERS:
                registered_stt_provider = stt.pop("provider")
        if "model" in stt:
            # The sibling pair travels with the name: ``custom`` is only a usable
            # selection when both halves are set, and validating it without them
            # rewrites a correctly configured custom model back to the default here,
            # before the parse site ever sees it.
            stt["model"] = _validated_stt_model(
                stt["model"],
                custom_path=stt.get("custom_model_path", ""),
                custom_sha256=stt.get("custom_model_sha256", ""),
            )
        # `"auto"` is a documented spelling of 0, so it must become the int before
        # the integer type check deletes it with a misleading "wrong type" notice.
        if "threads" in stt:
            from kiro_crew.config.sections import _validated_stt_threads

            stt["threads"] = _validated_stt_threads(stt["threads"])

    # 3d. The harness fields have a product default distinct from their safety
    # floor. Absent or "" is "no choice" and takes the default, but a PRESENT
    # malformed value must not be deleted into that same absence by jsonschema:
    # it is an unusable explicit choice and resolves to the Kiro CLI floor,
    # stored as ``"kiro"`` (harness-parity H3). Normalize it before type
    # validation so jsonschema-backed loads keep that distinction. jsonschema is
    # a pinned runtime dependency; the early no-jsonschema return is an
    # import-failure survival path and keeps its field-default fallback.
    if isinstance(agent, dict):
        for harness_key in ("acp_backend", "member_acp_backend"):
            if harness_key in agent and not isinstance(agent[harness_key], str):
                from kiro_crew.agent_sdk.backends import (
                    backend_to_stored,
                    fallback_backend,
                    governance_floor_backend,
                    landing_label,
                )

                # Named by where the loader lands it (``fallback_backend``), so a
                # policy that denied the floor is not reported as the floor.
                logger.warning(
                    "Ignoring agent.%s %r (not a backend id); using %s",
                    harness_key,
                    agent[harness_key],
                    landing_label(fallback_backend()),
                )
                # ``agent.acp_backend`` gets a marker, not a backend id: the loader
                # reads it as where an unusable choice lands (``_read_backend_choice``),
                # the floor unless a policy denied it.
                agent[harness_key] = (
                    MALFORMED_BACKEND_FLOOR
                    if harness_key == "acp_backend"
                    else backend_to_stored(governance_floor_backend())
                )

    # 3e. ``memory.inject_lessons_per_turn`` was a boolean before it had a shadow
    # mode. Map a stored bool to its mode here, or the type check below would
    # replace a stored ``true`` with the default, ``off``.
    memory = data.get("memory")
    if isinstance(memory, dict) and isinstance(memory.get("inject_lessons_per_turn"), bool):
        from kiro_crew.config.memory_sections import inject_lessons_per_turn_mode_from

        memory["inject_lessons_per_turn"] = inject_lessons_per_turn_mode_from(
            memory["inject_lessons_per_turn"]
        )
    # 3f. A stage whose ``shadow`` mode is gone reads a stored ``shadow`` as its
    # default, ``enforce``; mapped here so the enum check does not warn on every load.
    if isinstance(memory, dict):
        from kiro_crew.config.memory_sections import SHADOW_RETIRED_STAGES

        for name in SHADOW_RETIRED_STAGES:
            if memory.get(name) == "shadow":
                memory[name] = "enforce"
    # 3g. A bare ``normal`` in ``dashboard.default_approval_mode`` is the old default
    # every full save wrote; the loader reads it as All chats off
    # (``_default_approval_mode_from``), so it is checked as ``off`` and loads quietly.
    dashboard = data.get("dashboard")
    if isinstance(dashboard, dict) and dashboard.get("default_approval_mode") == "normal":
        from kiro_crew.config.sections_dashboard import ALL_CHATS_OFF

        dashboard["default_approval_mode"] = ALL_CHATS_OFF

    # 3h. A start mode of Ask Kiro Crew nobody can read becomes the strictest one here: the
    # enum check would drop it, and an absent one is the default, which is wider. So does a
    # section that is no object: the type check would drop it with the mode it may have held.
    if not isinstance(data.get("computer_use", {}), dict):
        logger.warning("Config: computer_use is not a JSON object; using its defaults")
        data["computer_use"] = {"desktop_agent": None}
    computer_use = data.get("computer_use", {})
    if not isinstance(computer_use.get("desktop_agent", {}), dict):
        computer_use["desktop_agent"] = {"start_mode": None}
    panel = computer_use.get("desktop_agent", {})
    if "start_mode" in panel:
        from kiro_crew.config.sections_computer_use import desktop_agent_start_mode

        read = desktop_agent_start_mode(panel["start_mode"])
        if read != panel["start_mode"]:
            logger.warning("Config: unknown computer_use.desktop_agent.start_mode; using %s", read)
            panel["start_mode"] = read

    # 4. Preserve numeric values written by older config writers.
    _coerce_legacy_numeric_values(data, JSON_SCHEMA)

    # 5. Run schema validation (``schema_check``: jsonschema's errors, in its order)
    validator = _schema_validator(JSON_SCHEMA)
    if not validator.is_valid(data):
        for err in validator.iter_errors(data):
            dot_path = _dot_path_from_json_path(err.absolute_path)
            if not dot_path:
                # Root-level schema error — skip
                continue

            sensitive = _is_sensitive_path(JSON_SCHEMA, dot_path)
            value = err.instance
            display_val = _mask_value(value, sensitive)

            # Determine error type. The trailing clause of each warning must
            # be TRUE: _apply_field_default is depth-capped (see its
            # docstring), so a violation at a deeper path — a declared dict
            # sub-key like dashboard.terminal.shell — keeps its value, and
            # reporting "using default" there would misdirect anyone debugging
            # why the setting still misbehaves. Deep values are coerced or
            # re-validated by their consumers instead.
            if err.validator == "enum":
                allowed = err.schema.get("enum", [])
                removed = _apply_field_default(data, dot_path)
                logger.warning(
                    "Config: enum violation at '%s': " "allowed values %s, got %s; %s",
                    dot_path,
                    allowed,
                    display_val,
                    "using default" if removed else "value kept (validated by its consumer)",
                )
            elif err.validator == "type":
                if _is_flat_workspace_string(dot_path, value):
                    # The loader migrates this form to {"dir": ...} and writes
                    # it back, so the string stays for it to read.
                    logger.info("Config: flat workspace string at '%s' is migrated", dot_path)
                    continue
                expected = err.schema.get("type", "unknown")
                actual = _actual_type_name(value)
                removed = _apply_field_default(data, dot_path)
                logger.warning(
                    "Config: type mismatch at '%s': " "expected %s, got %s (value: %s); %s%s",
                    dot_path,
                    expected,
                    actual,
                    display_val,
                    "using default" if removed else "value kept (validated by its consumer)",
                    _quoted_bool_hint(expected, value, sensitive),
                )
            else:
                # Generic validation error
                removed = _apply_field_default(data, dot_path)
                logger.warning(
                    "Config: validation error at '%s': %s; %s",
                    dot_path,
                    err.message,
                    "using default" if removed else "value kept (validated by its consumer)",
                )

    if registered_stt_provider is not None and isinstance(data.get("stt"), dict):
        data["stt"]["provider"] = registered_stt_provider

    return data
