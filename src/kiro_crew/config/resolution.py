"""Raw config overlay, preservation, and degraded-input resolution.

The loader imports and re-exports this module's names as its compatibility
facade.  Keep this module one-way: it must not import the loader, schema, or
validation modules.
"""

from __future__ import annotations

import difflib
import errno
import hashlib
import logging
import typing
from collections.abc import Callable
from dataclasses import fields, is_dataclass
from pathlib import Path

from kiro_crew.config.fields import _declared_fields
from kiro_crew.user_json import wide_encoding

logger = logging.getLogger("kiro_crew.config.loader")


# Top-level config.json keys that save() stamps itself rather than modelling as
# a section, plus RETIRED keys older builds materialized into every saved
# config. They are neither parsed into a field nor round-tripped through
# to_dict(), so every consumer that classifies top-level keys — the
# _extra_sections capture below and validation.py's unrecognized-key warning —
# must exclude them, or Kiro Crew warns the user about a key it wrote itself.
# A retired key is therefore silently ignored at load and dropped on the next
# save, never warned about and never resurrected.
#   * agent_template_pane — retired: the agent editor's Template pane renders
#     unconditionally now, so a stale materialized ``false`` must not warn.
#   * orchestrator — retired with chat Autopilot mode; its stage and plan
#     budgets have no reader, so a stale section loads as nothing.
CONFIG_RESERVED_TOP_KEYS: frozenset = frozenset({"meta", "agent_template_pane", "orchestrator"})

# Top-level config.json sections this core models AND round-trips through
# to_dict(). Any other top-level key found at load() is captured into
# KiroCrewConfig._extra_sections and re-emitted by to_dict() so an
# edition-contributed section (written by a companion) survives the save()/PATCH
# round-trip instead of being silently dropped.
#
# INVARIANT: this set must equal the top-level keys to_dict() emits (guarded by
# test_known_sections_equals_emitted_sections). It is the *emitted* set,
# not merely the *parsed* set: a section this core parses into a field must ALSO
# be emitted by to_dict() to be listed here — otherwise it would be excluded
# from _extra_sections capture yet dropped by to_dict(), losing it on save().
_KNOWN_CONFIG_SECTIONS: frozenset = frozenset(
    {
        "agent",
        "session",
        "memory",
        "slack",
        "publish",
        "telegram",
        "discord",
        "webex",
        "wakatime",
        "wecom",
        "weixin",
        "whatsapp",
        "feishu",
        "teams",
        "imessage",
        "dashboard",
        "tunnel",
        "hooks",
        "agents",
        "default_agent",
        "workspaces",
        "default_workspace",
        "memory_stores",
        "default_memory_store",
        "apps",
        "templates",
        "app_updates",
        "stt",
        "computer_use",
        "aws",
        "pods",
        "instances",
        "mcp_gateway",
        "mcp",
        "taskrunner",
        "watchdog",
        "work_ledger",
        "power",
        "resource_limits",
        "messaging",
        "cron",
        "cron_history",
        "decisions",
        "browser",
        "files",
        "app_hosts",
        "knowledge",
        "heartbeat",
        "monitoring",
        "skills",
        "session_summary",
        "session_environments",
        "telemetry",
        "channel_servers",
        "snapshot_dir",
        "timezone",
        "auto_update",
        "overnight_update",
        "registries",
        "market_registries",
        "connections_ui",
    }
)

# Section keys that to_dict() emits from somewhere OTHER than the section's own
# dataclass fields. They are recognized (never captured as unknown) for two
# distinct reasons, both of which make capture wrong:
#
#   * ``channels`` / ``dm_activation`` / ``trusted_bot_ids`` are emitted
#     CONDITIONALLY and dropped when empty, so their absence from the emitted
#     document is a deliberate deletion. Restoring them from a load-time capture
#     would resurrect a channel or an allow-list the caller just cleared.
#   * ``observe_max_messages`` / ``observe_ttl_hours`` are stored on the
#     TOP-LEVEL config object, not on SlackConfig, and to_dict() writes them into
#     the slack section unconditionally. Capturing them would be pure noise.
#
# Drift is caught by test_default_emitted_section_keys_are_all_recognized: every
# key a default config emits per section must be recognized here or be a field.
_SECTION_KEYS_EMITTED_ELSEWHERE: dict = {
    "slack": frozenset(
        {
            "channels",
            "dm_activation",
            "trusted_bot_ids",
            "observe_max_messages",
            "observe_ttl_hours",
        }
    ),
}

# Keys this version reads from the raw ``config.json`` and no section field declares, so
# the loaded config carries them only as preserved extra keys. ``config set`` refuses them
# like any undeclared key and says to edit the file, instead of that nothing reads them.
_SECTION_KEYS_READ_FROM_THE_FILE: dict = {
    "agent": frozenset({"kiro_hooks", "kiro_hooks_autoimport", "kiro_hooks_dir"}),
}

# Section keys this build deliberately does NOT round-trip. Capture must skip
# them, because preserving them defeats the decision that removed them.
#
# Two reasons land here, each in its own map, and an entry must pick one:
#   * RENAMED (_SECTION_KEYS_RENAMED) — the reader still accepts the old
#     spelling but save() settles on the canonical one. Pinning the old spelling
#     would make the migration never finish. Only save() may drop one, because
#     it writes the canonical key in its place.
#   * RETIRED (_SECTION_KEYS_RETIRED) — the feature behind the key is gone.
#     Re-persisting the key would keep offering a setting with nothing behind it
#     (see TestSttRemovedFieldsAreInert). A raw write drops one too
#     (drop_retired_section_keys).
#
# The failure direction of THIS map is deliberate: forgetting an entry PRESERVES
# a key that could have been dropped, which is cosmetic. The reverse — dropping a
# key that should have been preserved — is the data loss this whole mechanism
# exists to stop, so preservation is the default and every exception is written
# down here. (_SECTION_KEYS_EMITTED_ELSEWHERE above does NOT share this safety:
# forgetting a conditionally-emitted key there resurrects a cleared value, and
# the default-config drift guard cannot see a key that is empty by default.)
_SECTION_KEYS_RENAMED: dict = {
    # RENAMED: agent.dangerously_skip_permissions is also read as the camelCase
    # `dangerouslySkipPermissions` (the spelling other agent tools use) and the
    # legacy `yolo`; save() writes only the canonical snake_case. Preserving the
    # older spellings would leave two of them in the file at once, so a user who
    # turns the canonical grant OFF could still have an old `yolo: true` sitting
    # beside it — a contradiction in the one key that controls standing,
    # unattended auto-approval. See sections_agent_permissions._read_skip_permissions.
    "agent": frozenset({"dangerouslySkipPermissions", "yolo"}),
    # RENAMED: knowledge.auto_add_documents was auto_ingest_doc_links;
    # sections._read_auto_add_documents still reads the old spelling.
    "knowledge": frozenset({"auto_ingest_doc_links"}),
}
_SECTION_KEYS_RETIRED: dict = {
    # RETIRED: agent.conductor_skill toggled a generated always-on
    # `conductor/SKILL.md` delegation guide (the dashboard "Orchestrator Mode"
    # switch). Crew routing goes through the `select_crew` / `route_crew` MCP
    # tools, so the flag has nothing behind it and is dropped on save.
    # RETIRED: agent.subagent_cpu_cost_cores priced a subagent start in CPU
    # cores. CPU never sizes subagent concurrency (memory does), so nothing read
    # it, and every saved config carried its 1.0 default.
    # RETIRED: agent.subagent_max_turns was a gateway-wide tool-call limit per
    # subagent. A run is bounded by its own spawn `max_turns`, the credit budget
    # (subagent_max_credits) and the optional deadline (subagent_timeout_secs),
    # so nothing reads it. Named once at load (warn_retired_section_keys) when
    # the value differs from the written defaults or the operator acknowledged it.
    "agent": frozenset({"conductor_skill", "subagent_cpu_cost_cores", "subagent_max_turns"}),
    # RETIRED: auto_discover_folder, auto_discover_dirname,
    # auto_ingest_chunk_budget, auto_register_project_docs and max_sources all
    # configured the automatic folder-registration paths, which are gone, so
    # nothing reads any of them. They are not renames of a surviving
    # field, so preserving them keeps dead settings in the file and lets the
    # close-match warning offer an unrelated field (e.g.
    # folder_ingest_chunk_budget) as a correction.
    "knowledge": frozenset(
        {
            "auto_discover_folder",
            "auto_discover_dirname",
            "auto_ingest_chunk_budget",
            "auto_register_project_docs",
            "max_sources",
        }
    ),
    # RETIRED: the out-of-band installs the removed local STT providers needed.
    "stt": frozenset({"whisper_path", "mlx_model", "parakeet_model", "device"}),
    # RETIRED: the built-in browser panel toggle and the browser CLI live-view
    # port pin went with the agent browser they configured; the browser tool has
    # one driver now. Named once at load (warn_retired_section_keys) so an
    # operator who set them learns the setting is gone, then dropped on save.
    "dashboard": frozenset({"use_builtin_browser", "browser_view_port"}),
    # RETIRED: the Settings -> Browser first-run step list it hid is gone (the
    # gateway installs the engine on its own). Only pre-release builds wrote it,
    # so it is dropped on save without a load-time warning.
    "browser": frozenset({"first_run_dismissed"}),
}
#: Retired ENTRIES of a map-valued section key, as ``{(section, key): names}``.
#: The loader already reads only the names it knows, so ``save()`` drops these;
#: a raw write keeps the rest of the map as stored, so it drops these here
#: (``drop_retired_section_keys``).
_MAP_ENTRIES_RETIRED: dict = {
    # RETIRED: the layout_harness preview switch gated nothing;
    # /developer/layout-editor opens with no switch.
    # RETIRED: dashboard_stale_wake; dashboard_stale_fields turned the wake on too.
    # RETIRED: kas_background_jobs graduated; KAS background jobs are always on.
    # RETIRED: dashboard_stale_fields; the out-of-date mark and the wake are always on
    # outside the LTS edition (dashboard_agentic.stale_fields_enabled).
    # RETIRED: webhooks graduated; Settings > Webhooks is always there.
    # RETIRED: background_compaction left Feature previews for session.background_compaction
    # (on by default); a stored preview switch is not carried over.
    ("dashboard", "feature_previews"): frozenset(
        {
            "layout_harness",
            "dashboard_stale_wake",
            "kas_background_jobs",
            "dashboard_stale_fields",
            "webhooks",
            "background_compaction",
        }
    ),
}
_SECTION_KEYS_DELIBERATELY_DROPPED: dict = {
    section: _SECTION_KEYS_RENAMED.get(section, frozenset())
    | _SECTION_KEYS_RETIRED.get(section, frozenset())
    for section in _SECTION_KEYS_RENAMED.keys() | _SECTION_KEYS_RETIRED.keys()
}

#: The subset of ``_SECTION_KEYS_RETIRED`` worth ONE load-time warning: keys an
#: operator set by hand whose feature is gone. Each maps to every default a build
#: that modelled it wrote into the configs it saved, so a key still at one of
#: those values is dropped without a notice unless the operator explicitly kept that value.
_RETIRED_SECTION_KEYS_WARNED: dict[str, dict[str, tuple]] = {
    "agent": {"subagent_max_turns": (0, 100, 1000)},
    "dashboard": {"use_builtin_browser": (True,), "browser_view_port": (0,)},
}


#: Sections that are MAPS OF NAMED RECORDS, each record a dataclass: the user
#: picks the record names, so the names themselves are never "unknown", but a
#: key INSIDE a record is parsed field-by-field and re-emitted with ``asdict``
#: exactly like a section field — so an unmodelled ``agents.<name>.<key>`` was
#: dropped on save just as ``agent.<key>`` was. Captured one level deeper, as
#: ``{section: {record_name: {key: value}}}``. ``hooks`` is NOT here: it is
#: emitted raw (``"hooks": self.hooks``) and round-trips whole.
_RECORD_MAP_SECTIONS: frozenset = frozenset(
    {"agents", "workspaces", "memory_stores", "apps", "templates"}
)

#: A map of named records NESTED in a modelled section, captured like
#: ``_RECORD_MAP_SECTIONS`` under its dotted path (``slack.channels`` is rebuilt
#: from ``cfg.slack_channels`` with ``asdict``, so an unmodelled key inside a
#: channel record was dropped on save). Value: the ``cfg`` attribute holding the
#: records.
_NESTED_RECORD_MAPS: dict[str, str] = {"slack.channels": "slack_channels"}


def _is_record_map(section: str) -> bool:
    return section in _RECORD_MAP_SECTIONS or section in _NESTED_RECORD_MAPS


def _walk(document: dict, path: str) -> object:
    """``document[a][b]`` for a dotted *path*, or None when a step is not a dict."""
    node: object = document
    for part in path.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


#: Digests of the ``(section, key list)`` pairs :func:`capture_extra_section_keys` has
#: logged in this process. The gateway rebuilds the config several times a second from
#: an unchanged file, so each distinct set of unmodelled keys is named once, not on
#: every load. A config write can carry any key names, so an entry is a 16-byte digest
#: and the count is bounded: when full the memory is cleared, which costs at most one
#: repeat of a line that is still true.
_LOGGED_EXTRA_KEY_SETS_MAX = 256
_logged_extra_key_sets: set[bytes] = set()


def _unknown_keys_of(raw: dict, obj: object, recognized_extra: frozenset) -> dict:
    dto: typing.Any = obj if isinstance(obj, type) else type(obj)
    declared = _declared_fields(dto)
    unserved = _unserved_fabric_names()
    return {
        k: v
        for k, v in raw.items()
        if (k in unserved or (k not in declared and k not in recognized_extra))
        and not k.startswith("_")
    }


def capture_extra_section_keys(data: dict, cfg: object) -> dict:
    """Unknown keys found INSIDE a modelled section, per section.

    The top-level counterpart of this is ``_extra_sections``: a whole section
    this core does not model survives a load/save round-trip. A key nested one
    level down had no such protection, so when a build stopped modelling
    ``<section>.<key>`` — a rename, a removal, or simply an older config written
    by a newer edition — the load ignored it and the next ``save()`` (triggered
    by anything at all: a log-level change, adding a workspace, editing an
    agent) rewrote the file without it. The operator's value was gone, silently,
    with no backup on that path.

    Two shapes of section are covered. A dataclass-backed section yields
    ``{key: value}``. A map of named records (``_RECORD_MAP_SECTIONS``) yields
    ``{record_name: {key: value}}``, because each record is itself parsed
    field-by-field and would otherwise lose its unmodelled keys the same way.
    A record map nested inside a section (``_NESTED_RECORD_MAPS``, today only
    ``slack.channels``) takes the record shape under its dotted path.
    ``hooks`` is neither: it is emitted raw and round-trips whole.

    A key is recognized — and so NOT captured — when it is a field of the
    section's dataclass (including private carriers, which to_dict() drops on
    purpose), when it is listed in ``_SECTION_KEYS_EMITTED_ELSEWHERE`` or
    ``_SECTION_KEYS_DELIBERATELY_DROPPED``, or when it starts with an underscore.
    Note what this deliberately does NOT cover: a key the schema DOES model but
    validation rejected (a bad enum value from an older build) stays dropped,
    because re-emitting it would make the rejection permanent and re-warn on
    every load.

    Capture is a no-op safety net rather than an override: to_dict() restores a
    captured key only if the emitted section lacks it, so a stale copy can never
    clobber a live value.
    """
    captured = _collect_extra_section_keys(data, cfg)
    # A key set is remembered only when its line is written, so turning DEBUG on
    # later still shows it.
    if not logger.isEnabledFor(logging.DEBUG):
        return captured
    for section, unknown in captured.items():
        record_map = _is_record_map(section)
        names = (
            ", ".join(f"{n}.{k}" for n, ks in sorted(unknown.items()) for k in ks)
            if record_map
            else ", ".join(sorted(unknown))
        )
        seen = hashlib.sha256(f"{section}\0{names}".encode("utf-8", "replace")).digest()[:16]
        if seen in _logged_extra_key_sets:
            continue
        if len(_logged_extra_key_sets) >= _LOGGED_EXTRA_KEY_SETS_MAX:
            _logged_extra_key_sets.clear()
        _logged_extra_key_sets.add(seen)
        logger.debug(
            "config: preserving unmodelled %s %s on round-trip: %s",
            section,
            "record key(s)" if record_map else "key(s)",
            names,
        )
    return captured


#: How close an unrecognized key must be to a real field of its section to be
#: reported as a likely misspelling (``difflib`` ratio).
_MISSPELLING_CUTOFF = 0.8


def warn_misspelled_section_keys(data: dict, cfg: object) -> None:
    """Warn about an unrecognized key that looks like a misspelled field.

    A key inside a modelled section that no field reads is kept in the file
    (:func:`capture_extra_section_keys`) and has no effect. When it is close to a
    real field of the same section (``agent.subagent_timeout_sec`` beside
    ``subagent_timeout_secs``) it is almost certainly a typo, and the setting the
    operator meant keeps its default with nothing saying so. One WARNING names
    every such key with the field it resembles.

    A key with no close field stays at the capture's DEBUG line: a config file can
    carry keys an older build wrote that this build does not model, and warning
    about those would report Kiro Crew's own bookkeeping as an operator mistake.
    """
    hints: list[str] = []
    for section, unknown in sorted(_collect_extra_section_keys(data, cfg).items()):
        owner = getattr(cfg, _NESTED_RECORD_MAPS.get(section, section), None)
        if _is_record_map(section):
            for name, keys in sorted(unknown.items()):
                record = owner.get(name) if isinstance(owner, dict) else None
                hints.extend(_misspelling_hints(f"{section}.{name}", keys, record))
        else:
            hints.extend(_misspelling_hints(section, unknown, owner))
    if hints:
        logger.warning(
            "Config: unrecognized keys inside known sections, kept in the file but "
            "not in effect: %s",
            "; ".join(hints),
        )


def warn_retired_section_keys(
    data: dict, *, read_acks: Callable[[], dict[str, object]] | None = None
) -> None:
    """Warn once per load about retired keys the operator changed or explicitly kept.

    The keys are inert (nothing reads them) and the next ``save()`` or locked write
    to ``config.json`` drops them (:data:`_SECTION_KEYS_DELIBERATELY_DROPPED`).
    """
    found: list[str] = []
    acks: dict[str, object] | None = None
    for section, defaults in sorted(_RETIRED_SECTION_KEYS_WARNED.items()):
        raw = data.get(section)
        if not isinstance(raw, dict):
            continue
        for key, written_defaults in sorted(defaults.items()):
            if key not in raw:
                continue
            dotted = f"{section}.{key}"
            stored = raw[key]
            if stored in written_defaults:
                if acks is None:
                    acks = read_acks() if read_acks is not None else {}
                if dotted not in acks:
                    continue
                kept = acks[dotted]
                if not (type(kept) is type(stored) and kept == stored):
                    continue
            found.append(dotted)
    if found:
        logger.warning(
            "Config: %s no longer exist and are ignored; they are dropped from "
            "config.json on the next save",
            ", ".join(found),
        )


def drop_retired_section_keys(data: dict) -> bool:
    """Remove the retired keys from a raw config document, in place.

    ``save()`` drops them because it rebuilds the document from the model; a
    write that edits the raw dict does not, so ``update_config_locked`` calls
    this for every write to ``config.json``. Only :data:`_SECTION_KEYS_RETIRED`
    and :data:`_MAP_ENTRIES_RETIRED` are touched: a RENAMED spelling is still
    read as the live value when the canonical key is absent, so a raw write
    must keep it. Returns whether anything was removed.
    """
    removed = False
    for section, keys in _SECTION_KEYS_RETIRED.items():
        raw = data.get(section)
        if not isinstance(raw, dict):
            continue
        for key in keys:
            if key in raw:
                del raw[key]
                removed = True
    for (section, key), names in _MAP_ENTRIES_RETIRED.items():
        raw = data.get(section)
        entries = raw.get(key) if isinstance(raw, dict) else None
        if not isinstance(entries, dict):
            continue
        for name in names:
            if name in entries:
                del entries[name]
                removed = True
    return removed


def _misspelling_hints(prefix: str, keys: dict, obj: object) -> list[str]:
    """``<prefix>.<key> (did you mean <prefix>.<field>?)`` for each key close to a field."""
    if obj is None or not is_dataclass(obj):
        return []
    names = [f.name for f in fields(obj) if not f.name.startswith("_")]
    names = [n for n in names if n not in _unserved_fabric_names()]
    hints: list[str] = []
    for key in sorted(keys):
        match = difflib.get_close_matches(key, names, n=1, cutoff=_MISSPELLING_CUTOFF)
        if match:
            hints.append(f"{prefix}.{key} (did you mean {prefix}.{match[0]}?)")
    return hints


def _collect_extra_section_keys(data: dict, cfg: object) -> dict:
    """The unknown keys :func:`capture_extra_section_keys` returns, without logging."""
    captured: dict = {}
    for section, raw in data.items():
        if section not in _KNOWN_CONFIG_SECTIONS or not isinstance(raw, dict):
            continue
        section_obj = getattr(cfg, section, None)
        extra = _SECTION_KEYS_EMITTED_ELSEWHERE.get(
            section, frozenset()
        ) | _SECTION_KEYS_DELIBERATELY_DROPPED.get(section, frozenset())

        if section in _RECORD_MAP_SECTIONS and isinstance(section_obj, dict):
            per_record: dict = {}
            for name, entry in raw.items():
                record = section_obj.get(name)
                # A flat legacy entry (a workspace written as a plain string) has
                # no nested keys to lose; a record the load did not build (it was
                # not a dict, or was rejected) has nothing to compare against.
                if not isinstance(entry, dict) or record is None or not is_dataclass(record):
                    continue
                unknown = _unknown_keys_of(entry, record, extra)
                if unknown:
                    per_record[name] = unknown
            if per_record:
                captured[section] = per_record
            continue

        for dotted, attr in _NESTED_RECORD_MAPS.items():
            head, _, sub = dotted.partition(".")
            records = getattr(cfg, attr, None)
            entries = raw.get(sub) if head == section else None
            if not isinstance(entries, dict) or not isinstance(records, dict):
                continue
            per_record = {}
            for name, entry in entries.items():
                record = records.get(name)
                if not isinstance(entry, dict) or record is None or not is_dataclass(record):
                    continue
                unknown = _unknown_keys_of(entry, record, frozenset())
                if unknown:
                    per_record[name] = unknown
            if per_record:
                captured[dotted] = per_record

        if section_obj is None or isinstance(section_obj, type) or not is_dataclass(section_obj):
            continue
        unknown = _unknown_keys_of(raw, section_obj, extra)
        if unknown:
            captured[section] = unknown
    return captured


#: The keys only the runtime fabric reads, per section: main never wrote them.
_FABRIC_FIELDS: tuple[tuple[str, str], ...] = (
    ("agent", "workflow_default_width"),
    ("dashboard", "session_create_rate"),
    ("resource_limits", "background_cpu_weight"),
    ("work_ledger", "auto_resume"),
    ("work_ledger", "auto_resume_tries"),
)


def _unserved_fabric_names() -> frozenset[str]:
    """Off, the fabric's field names, which main captured as unknown keys. On, none."""
    from kiro_crew.config.schema import served

    return frozenset(k for s, k in _FABRIC_FIELDS if not served(f"{s}.{k}"))


def hold_fabric_keys(data: dict, held: dict | None = None) -> dict:
    """Off, take the stored fabric keys out of *data*; with *held*, put them back as stored."""
    taken: dict = {}
    for s, k in _FABRIC_FIELDS:
        if isinstance(data.get(s), dict) and k in _unserved_fabric_names() and k in data[s]:
            taken[(s, k)] = data[s].pop(k)
        if held and (s, k) in held:
            data[s][k] = held[(s, k)]
    return taken


def drop_fabric_fields(emitted: dict) -> None:
    """With the runtime fabric off, *emitted* without the fabric's keys from the model:
    :func:`restore_extra_section_keys` then fills back the stored ones, as main did."""
    for section, key in _FABRIC_FIELDS:
        if isinstance(emitted.get(section), dict) and key in _unserved_fabric_names():
            emitted[section].pop(key, None)


def restore_extra_section_keys(emitted: dict, extra_keys: dict) -> None:
    """Fill captured unknown keys back into *emitted* (the to_dict() document).

    Fill only — a key already present in the emitted document is never
    overwritten, so a captured copy can neither clobber a live value nor undo a
    deliberate deletion. Handles both capture shapes (see
    :func:`capture_extra_section_keys`). Owned here beside the capture so the
    two shapes cannot drift apart.
    """
    for section, unknown in extra_keys.items():
        node = _walk(emitted, section)
        if not isinstance(node, dict):
            continue
        if _is_record_map(section):
            for name, record_unknown in unknown.items():
                record = node.get(name)
                if not isinstance(record, dict):
                    continue  # the record was deleted in memory: stay deleted
                for k, v in record_unknown.items():
                    if k not in record:
                        record[k] = v
            continue
        for k, v in unknown.items():
            if k not in node:
                node[k] = v


def drop_extra_section_keys(document: dict, extra_keys: dict) -> None:
    """Remove captured unknown keys from *document* (a browser-facing view).

    The masked config response masks by SCHEMA path, so an unknown key is
    invisible to its sensitivity walk — a credential a previous build stored
    under a since-renamed key would ship verbatim. Preserving such a key for
    save() is the point of the capture; showing it to the browser is not. Same
    shape handling as :func:`restore_extra_section_keys`.
    """
    for section, unknown in extra_keys.items():
        node = _walk(document, section)
        if not isinstance(node, dict):
            continue
        if _is_record_map(section):
            for name, record_unknown in unknown.items():
                record = node.get(name)
                if isinstance(record, dict):
                    for k in record_unknown:
                        record.pop(k, None)
            continue
        for k in unknown:
            node.pop(k, None)


#: Unmodelled keys whose readers merge config.local.json over config.json, so the
#: overlay's value is the one in effect and ``to_dict(live=True)`` reports it. Every
#: other unmodelled key's reader takes config.json alone (``connections``,
#: ``dashboard.export_include_layer_b``), so it is reported as config.json's copy.
#: ``None`` is a whole section (or a top-level list); a set, keys of a modelled one.
OVERLAY_READ_UNMODELLED_KEYS: dict[str, frozenset[str] | None] = {
    "voice_reply": None,  # slack/handler_runtime/voice.py::load_voice_reply_config
    "sel": None,  # sel_rotation.py::_read_operator_keep
    "channel_presets": None,  # dashboard/handlers_channel.py::_load_presets
    # dashboard/state_parts/dashboard_services.py::effective_max_background_turns
    "dashboard": frozenset({"max_background_turns"}),
}


def overlay_read_view(data: dict, base_shadow: dict) -> dict | None:
    """``build_config``'s ``{**data, **base_shadow}`` with each key above as it loads, or
    None when config.local.json shadows none of their sections, where the views agree."""
    shadowed = [s for s in OVERLAY_READ_UNMODELLED_KEYS if s in base_shadow and s in data]
    if not shadowed:
        return None
    view = {**data, **base_shadow}
    for section in shadowed:
        keys, merged, base = OVERLAY_READ_UNMODELLED_KEYS[section], data[section], view[section]
        if keys is None:
            view[section] = merged
            continue
        # Each listed key as the merged document holds it, or absent, as its reader sees it.
        part = {k: v for k, v in base.items() if k not in keys} if isinstance(base, dict) else {}
        if isinstance(merged, dict):
            part.update((k, merged[k]) for k in keys if k in merged)
        view[section] = part
    return view


#: The runtime fabric's settings main's loader dropped from a stored file
#: (``ResourceLimitsConfig.from_raw`` keeps only the keys it models), so main's
#: ``to_dict()`` never held them. Main kept the others as keys it does not read.
_FABRIC_KEYS_MAIN_DROPPED = frozenset({"resource_limits.background_cpu_weight"})


def drop_unserved_fabric_keys(document: dict, *, main_kept: bool) -> None:
    """Remove from *document* (a ``to_dict()`` copy a reader shows or checks) the
    runtime fabric's settings :func:`schema.served` refuses: the ones main kept
    when *main_kept*, else the ones main's loader dropped.

    Off, a stored one is still in ``to_dict()`` (:func:`drop_fabric_fields` keeps
    it, so a save does not lose it), yet it is a modelled field, so
    :func:`drop_extra_section_keys` does not remove it. A reader that shows main's
    view calls this after that drop: with both halves when main dropped the key
    everywhere, with ``main_kept=False`` when main showed its unread keys.
    """
    from kiro_crew.config.schema import served

    for section, name in _FABRIC_FIELDS:
        path, block = f"{section}.{name}", document.get(section)
        if (path in _FABRIC_KEYS_MAIN_DROPPED) == main_kept or not isinstance(block, dict):
            continue
        if not served(path):
            block.pop(name, None)


#: A legacy top-level section name the loader still reads, mapped to its current
#: name: ``build_config`` takes the legacy section from the merged document when
#: that document has no section under the current name.
_LEGACY_SECTION_ALIASES: dict[str, str] = {"wechat": "wecom"}


def overlay_keys_not_in_effect(
    overlay: dict, config_cls: type, base: dict | None = None
) -> set[tuple[str, ...]]:
    """The unmodelled key paths of *overlay* whose value no reader takes.

    The readers of :data:`OVERLAY_READ_UNMODELLED_KEYS` merge the overlay over
    config.json. The paths returned are the other unmodelled keys: a top-level key
    outside the modelled sections, and a key the capture lists directly inside a
    modelled section or a named record. Such a key is kept in the file and not in
    effect; its reader, where it has one, takes config.json alone. Each path names
    the key itself, as segments, and stands for everything under it. A key deeper
    inside a modelled field's own object is not judged here.

    The capture is run against the model's shape, not a loaded config:
    *config_cls* built with its defaults gives each section, and each record the
    overlay names stands in by its map's record type. Whether the loader builds
    that record is not asked (it skips an empty ``apps`` or ``templates`` name and
    drops an unsafe ``agents`` row), so a modelled field of a record it does not
    build is not listed.

    A legacy section alias (:data:`_LEGACY_SECTION_ALIASES`) is in effect, and not
    listed, when neither *overlay* nor *base* (config.json) holds its current name.
    """
    shape = config_cls()
    hints = typing.get_type_hints(config_cls)
    record_maps = [(name, name) for name in _RECORD_MAP_SECTIONS] + list(
        _NESTED_RECORD_MAPS.items()
    )
    for dotted, attr in record_maps:
        records = _walk(overlay, dotted)
        if isinstance(records, dict):
            setattr(shape, attr, dict.fromkeys(records, typing.get_args(hints[attr])[1]))
    present = set(overlay) | set(base or ())
    paths: set[tuple[str, ...]] = {
        (top,)
        for top in overlay
        if top not in _KNOWN_CONFIG_SECTIONS
        and top not in OVERLAY_READ_UNMODELLED_KEYS
        and not (top in _LEGACY_SECTION_ALIASES and _LEGACY_SECTION_ALIASES[top] not in present)
    }
    for section, unknown in _collect_extra_section_keys(overlay, shape).items():
        head = tuple(section.split("."))
        if _is_record_map(section):
            paths.update(head + (name, key) for name, keys in unknown.items() for key in keys)
        else:
            merged = OVERLAY_READ_UNMODELLED_KEYS.get(section) or frozenset()
            paths.update(head + (key,) for key in unknown if key not in merged)
    # Off, a fabric setting is modelled here and read by nothing, as main lists it.
    unserved = _unserved_fabric_names()
    for section, key in _FABRIC_FIELDS:
        block = overlay.get(section)
        if key in unserved and isinstance(block, dict) and key in block:
            paths.add((section, key))
    return paths


def _deep_merge(base: dict, overlay: dict) -> dict:
    """Recursively merge *overlay* into *base*, returning a new dict.

    - Dict values are merged recursively
    - All other types in overlay replace base values
    - Keys in overlay not in base are added
    """
    result = dict(base)
    for key, value in overlay.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


#: Renamed keys a reader still accepts, per section: each canonical key and its
#: older spellings, in the order the reader tries them
#: (``sections_agent_permissions._read_skip_permissions``,
#: ``memory_sections._read_auto_add_documents``).
_RENAMED_KEY_SPELLINGS: dict[str, dict[str, tuple[str, ...]]] = {
    "agent": {"dangerously_skip_permissions": ("dangerouslySkipPermissions", "yolo")},
    "knowledge": {"auto_add_documents": ("auto_ingest_doc_links",)},
}

#: Renamed keys whose reader skips any spelling that is not a real bool and
#: moves on to the next one.
_RENAMED_KEYS_READ_AS_REAL_BOOL: frozenset[tuple[str, str]] = frozenset(
    {("agent", "dangerously_skip_permissions")}
)


def _reader_uses(body: dict, spelling: str, real_bool: bool) -> bool:
    """True when a reader would take *spelling*'s value from *body*."""
    return spelling in body and (not real_bool or isinstance(body[spelling], bool))


def _canonical_renamed_keys(doc: dict) -> dict:
    """*doc* with each older spelling of a renamed key under its current name.

    ``save()`` emits only the current name, in the form the reader produced, so
    :func:`_subtract_overlay` can match a renamed key only when the overlay and
    the stored base carry it the same way. The spelling the reader would use
    wins, as at load: the first one present, or for a key in
    :data:`_RENAMED_KEYS_READ_AS_REAL_BOOL` the first one holding a real bool.
    An older spelling's value is converted as its reader converts it. A current
    name the reader would use is left alone.
    """
    result = dict(doc)
    for section, renames in _RENAMED_KEY_SPELLINGS.items():
        body = result.get(section)
        if not isinstance(body, dict):
            continue
        body = dict(body)
        for canonical, older in renames.items():
            real_bool = (section, canonical) in _RENAMED_KEYS_READ_AS_REAL_BOOL
            if _reader_uses(body, canonical, real_bool):
                continue
            for spelling in older:
                if _reader_uses(body, spelling, real_bool):
                    # The real-bool reader returns the value as is; the other
                    # reader returns ``bool(value)``.
                    body[canonical] = body[spelling] if real_bool else bool(body[spelling])
                    break
        result[section] = body
    return result


def _overlay_under_current_names(overlay: dict) -> dict:
    """*overlay* as the load merges it: a renamed key it spells the old way goes
    under the current name, which the reader tries first, so the overlay wins.

    An older spelling never turns ``agent.dangerously_skip_permissions`` ON over
    what ``config.json`` holds: such an overlay was ignored until now, and the
    owner may since have turned auto-approve off in Settings. It only pins it off.
    """
    result = _canonical_renamed_keys(overlay)
    key = "dangerously_skip_permissions"
    agent, written = result.get("agent"), overlay.get("agent")
    if isinstance(agent, dict) and isinstance(written, dict):
        if agent.get(key) is True and written.get(key) is not True:
            result["agent"] = dict(written)
    return result


def _restore_stored_renamed_spellings(saved: dict, stored: dict, overlay: dict) -> None:
    """Put back, under its own spelling, a renamed key the base file stores.

    :func:`_subtract_overlay` drops a renamed key's current name from *saved*
    when the overlay owns it and *stored* (``config.json``) holds it only under
    an older spelling. The base value is written back under the spelling the
    base used, never under the current name: the current name would outrank an
    older spelling the overlay still uses and flip what loads.
    """
    for section, renames in _RENAMED_KEY_SPELLINGS.items():
        ov_body = overlay.get(section)
        base_body = stored.get(section)
        if not isinstance(ov_body, dict) or not isinstance(base_body, dict):
            continue
        out = saved.get(section)
        for canonical, older in renames.items():
            real_bool = (section, canonical) in _RENAMED_KEYS_READ_AS_REAL_BOOL
            if canonical not in ov_body or (
                isinstance(out, dict) and _reader_uses(out, canonical, real_bool)
            ):
                continue
            for spelling in (canonical, *older):
                if _reader_uses(base_body, spelling, real_bool):
                    if not isinstance(out, dict):
                        out = saved[section] = {}
                    out[spelling] = base_body[spelling]
                    break


def _subtract_overlay(merged: dict, overlay: dict, base: dict | None = None) -> dict:
    """Remove leaf values from *merged* that are owned by the overlay.

    For nested dicts, recurse. For leaf keys present in both overlay and
    merged with the same value, remove from the result so they only live
    in config.local.json.

    *base* is what ``config.json`` itself stores. A leaf it holds is the base
    file's own value, so an overlay-owned leaf goes back to that stored value
    instead of being removed: the overlay wins at load either way, and dropping
    the overlay later still finds the base value underneath.
    """
    result = dict(merged)
    for key, ov_value in overlay.items():
        if key not in result:
            continue
        base_value = base.get(key) if isinstance(base, dict) else None
        stored = isinstance(base, dict) and key in base
        if isinstance(ov_value, dict) and isinstance(result[key], dict):
            cleaned = _subtract_overlay(
                result[key], ov_value, base_value if isinstance(base_value, dict) else None
            )
            if cleaned:
                result[key] = cleaned
            else:
                del result[key]
        elif result[key] == ov_value:
            if stored:
                result[key] = base_value
            else:
                del result[key]
    return result


#: Marker used in :attr:`KiroCrewConfig.degraded_sections` for "a whole config
#: FILE could not be read" (unparseable, or a top level that is not a JSON
#: object), as opposed to one named section being malformed. A gate that reads
#: any security value must treat it exactly like its own section being
#: degraded: the operator's settings are unknown either way.
DEGRADED_WHOLE_CONFIG = "*"

#: ``degraded_sections`` key for "the operator wrote a tailnet identity policy
#: this load could not read". Its own key rather than reusing ``"dashboard"``
#: so the tailnet gate denies on exactly the narrowing it enforces, and an
#: unrelated malformed ``dashboard`` value does not.
DEGRADED_TAILSCALE = "dashboard.tailscale"

#: ``degraded_sections`` key for "the ``workspaces`` table could not be read"
#: (a non-object value). The table names WHERE the Global V1 memory workspaces
#: live, some possibly at absolute directories outside the data home; a fence
#: built without it covers only the default directory, so a consumer that
#: fences memory stores (folder steering) treats this like the whole config
#: being unreadable and fails closed.
DEGRADED_WORKSPACES = "workspaces"


def tailnet_identity_unknown(sections: frozenset[str]) -> bool:
    """Whether *sections* means the tailnet login allowlist could not be read.

    Three shapes lose it, at three depths: an unreadable config FILE, an
    unreadable ``dashboard`` section, and an unreadable ``dashboard.tailscale``
    value. All three resolve ``allowed_logins`` to the empty list, which the
    loader turns into ``trust_identity = False`` — i.e. no login restriction —
    so the gate has to treat them alike.

    Lives here, beside the keys it names, because BOTH server startup surfaces
    ask it. Asking twice in two places is how the tailnet feature shipped a
    drift bug before (see ``governed_tailnet_trust``).
    """
    return bool(sections & {DEGRADED_WHOLE_CONFIG, "dashboard", DEGRADED_TAILSCALE})


def tailnet_effective_allowed_logins(
    sections: frozenset[str], allowed_logins: list[str] | tuple[str, ...]
) -> tuple[str, ...]:
    """The parsed allowlist reduced to what is safe to ENFORCE from *sections*.

    Degradation comes in two severities and only one of them invalidates the
    value that was parsed:

    * A whole config FILE could not be read (:data:`DEGRADED_WHOLE_CONFIG`).
      ``config.local.json`` is deep-merged OVER ``config.json``, and an overlay
      may exist precisely to NARROW the base -- so a lost overlay leaves the
      base's wider list standing and every login the operator removed is
      admitted again. The parsed list is not the effective policy, it is a
      stale one, so nothing may be enforced from it: the allowlist is empty and
      every peer is denied, matching how the publish gate treats an unreadable
      file.
    * A section or field inside a file that WAS read (``dashboard``,
      :data:`DEGRADED_TAILSCALE`). Whatever parsed is literally what the
      operator wrote in a file this load could see, so it is kept: access
      narrows to the entries that survived, and the administrator whose own
      login parsed fine is not locked out mid-repair.

    Both cases still enforce -- see :func:`tailnet_identity_unknown`. This
    decides only WHOSE logins may satisfy that enforcement.
    """
    if DEGRADED_WHOLE_CONFIG in sections:
        return ()
    return tuple(allowed_logins)


#: Sections observed malformed by ANY read in this process, remembered for its
#: lifetime.
#:
#: Stickiness is the point, not an optimization. ``load()`` runs a migration
#: that REWRITES ``config.json`` in normalized form, so the very first load
#: repairs the file: a second load — including the one a security gate makes
#: moments later in the same request — sees a clean file with the malformed
#: section silently gone, and an empty allowlist that reads as "operator
#: configured nothing". Remembering keeps the answer truthful for as long as the
#: process could still act on that value.
#:
#: The operator's fix is to correct the file and restart the gateway, which is
#: the same ceremony every other boot-time config decision already requires. A read
#: the host was too short of descriptors or memory to make is kept apart, in
#: :data:`_OBSERVED_SHORTAGES`.
_OBSERVED_DEGRADED_SECTIONS: set[str] = set()

#: Whole-file marks of reads that failed on a host shortage (:func:`_mark_file_degraded`).
#: Such a read degrades only its own load, so no later load consults this. It is part of
#: :func:`observed_degraded_sections`, whose callers hold values without their flags.
_OBSERVED_SHORTAGES: set[str] = set()


def observed_degraded_sections() -> frozenset[str]:
    """Every degradation this process has observed, read-only (see above).

    For a gate whose config snapshot can come from a path that does not carry
    ``degraded_sections`` along (a live reload that copies fields onto a cached
    config): the sticky record is the one answer every path agrees on.
    """
    return frozenset(_OBSERVED_DEGRADED_SECTIONS | _OBSERVED_SHORTAGES)


def degraded_now(cfg: object) -> frozenset[str]:
    """The sections the read that built *cfg* discarded: what a live applier waits on.

    ``degraded_sections`` adds every section this process has EVER seen malformed,
    which keeps a gate closed (see above) but, keyed on by an applier, would hold every
    later change of a section repaired since until a restart, with nothing saying so.
    The loader writes nothing back over a load that degraded a section, so a section
    this read finds whole is what the owner wrote, the value a restart would load. A
    config built without a read (a test's, a hand-made snapshot) carries no per-read
    record and answers with ``degraded_sections``. On the watcher's snapshot a section
    a read discarded whole is named only while the snapshot holds it as defaults (the
    watcher keeps the last section a read parsed), and one a read dropped a part of is
    named with what loaded; :func:`held_as_defaults` tells them apart.
    """
    read = getattr(cfg, "_read_degraded_sections", None)
    if isinstance(read, frozenset):
        return read
    return frozenset(getattr(cfg, "degraded_sections", None) or ())


def whole_discards(data: dict, names: typing.Iterable[str]) -> frozenset[str]:
    """Which of *names*, the sections a read discarded, it discarded whole.

    Read from the merged document *data* the build read: a name is whole when its
    value there is not an object, an absent one included, since validation removes a
    value it repairs to the default. A section the read named for a dropped part (a
    row, an entry, a list item) is still an object there.
    """
    whole = set()
    for name in names:
        node: typing.Any = data
        for part in name.split("."):
            node = node.get(part) if isinstance(node, dict) else None
        if not isinstance(node, dict):
            whole.add(name)
    return frozenset(whole)


def held_as_defaults(cfg: object) -> frozenset[str]:
    """The sections of ``degraded_now(cfg)`` whose values are defaults, not what loaded.

    A config built without a read carries no record of which were whole, and answers
    with every name it carries.
    """
    now = degraded_now(cfg)
    whole = getattr(cfg, "_read_whole_discards", None)
    return now & whole if isinstance(whole, frozenset) else now


def reset_degraded_observations() -> None:
    """Forget every degradation this process has observed.

    The observations are deliberately sticky for the life of a gateway (see
    :data:`_OBSERVED_DEGRADED_SECTIONS`), so the ONLY legitimate callers are
    tests, which share one interpreter and would otherwise let one case's
    malformed config deny in the next. Production clears it by restarting,
    which is the same ceremony every other boot-time config decision requires.
    """
    _OBSERVED_DEGRADED_SECTIONS.clear()
    _OBSERVED_SHORTAGES.clear()
    _LOGGED_NOT_UTF8.clear()


#: LogRecord attribute, true for a notice the gateway's terminal gets from the start
#: report or the live watcher, which know which settings are in effect.
NOT_UTF8_NOTICE = "kirocrew_not_utf8_notice"
NOT_UTF8_AT = "is not UTF-8 text at line"

#: What :func:`log_unread_config` logged. :func:`reset_degraded_observations` clears it.
_LOGGED_NOT_UTF8: set[str] = set()


class ConfigNotUtf8Error(UnicodeDecodeError):
    """A config file that does not decode, named by its path, line and column.

    The text quotes nothing from the file: the line can hold a credential. A file
    saved as UTF-16 or UTF-32 (Windows PowerShell 5.1's ``>``, Notepad's "Unicode")
    is named as such, from its first byte: no single character in it is wrong.
    """

    def __init__(self, path: Path, error: UnicodeDecodeError) -> None:
        super().__init__(error.encoding, error.object, error.start, error.end, error.reason)
        self.path = path
        #: ``"UTF-16"`` or ``"UTF-32"`` when the whole file is in that encoding, else None.
        self.wide_encoding = wide_encoding(bytes(error.object))
        if self.wide_encoding is not None:
            self.line, self.column = 1, 1
            self.fix = "open the file in a text editor and choose UTF-8 as the encoding"
            return
        before = error.object[: error.start].decode("utf-8", "replace").removeprefix("\ufeff")
        lines = before.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        self.line = len(lines)
        self.column = len(lines[-1]) + 1
        self.fix = (
            "open the file in a text editor, check the character there "
            "and choose UTF-8 as the encoding"
        )

    def summary(self) -> str:
        at = f"{self.path} {NOT_UTF8_AT} {self.line}, column {self.column}"
        if self.wide_encoding is not None:
            return f"{at}: it is saved as {self.wide_encoding}."
        return f"{at}."

    def __str__(self) -> str:
        return f"{self.summary()} To fix it: {self.fix}, then save it."


def log_unread_config(log: logging.Logger, message: str, error: Exception) -> None:
    """Log *message* and *error*; a file that is not UTF-8 once for each such place."""
    if not isinstance(error, ConfigNotUtf8Error):
        log.warning("%s: %s", message, error)
    elif str(error) not in _LOGGED_NOT_UTF8:
        _LOGGED_NOT_UTF8.add(str(error))
        text = "Failed to load config: %s Until then Kiro Crew ignores this file."
        log.warning(text, error, extra={NOT_UTF8_NOTICE: True})


#: The host was short of descriptors or memory, which says nothing about the file.
#: ``EIO`` and ``EACCES`` are absent on purpose: there the file itself is unreadable.
_HOST_SHORTAGE_ERRNOS = frozenset({errno.EMFILE, errno.ENFILE, errno.ENOMEM})


def whole_file_marks(name: str) -> frozenset[str]:
    """The ``degraded_sections`` keys for config file *name* not read as a JSON object.

    The generic marker (so a gate can ask one question) and the file's name (so the
    refusal can tell the operator which file to go and fix).
    """
    return frozenset({DEGRADED_WHOLE_CONFIG, f"{DEGRADED_WHOLE_CONFIG}{name}"})


def _mark_file_degraded(path: Path, error: Exception | None = None) -> bool:
    """Remember that a whole config FILE could not be read; True for a host shortage.

    A host shortage (*error*) is remembered apart and closes no later load: that read
    saw none of the file, so no write-back can have hidden damage in it, and the next
    whole read is the truth. The load it failed in is still degraded
    (``ConfigDocument.unread_marks``).
    """
    shortage = isinstance(error, OSError) and error.errno in _HOST_SHORTAGE_ERRNOS
    record = _OBSERVED_SHORTAGES if shortage else _OBSERVED_DEGRADED_SECTIONS
    record.update(whole_file_marks(path.name))
    return shortage


def degraded_config_files(sections: frozenset[str]) -> list[str]:
    """The config file names inside a ``degraded_sections`` set."""
    return sorted(
        s[len(DEGRADED_WHOLE_CONFIG) :]
        for s in sections
        if s.startswith(DEGRADED_WHOLE_CONFIG) and s != DEGRADED_WHOLE_CONFIG
    )


def _coerced_section(data: dict, key: str, degraded: set[str]) -> dict:
    """Return ``data[key]`` as a dict, RECORDING the coercion when it is not one.

    The loader must keep degrading — a malformed section cannot be allowed to
    take the whole process down — but it must stop doing so SILENTLY. Every
    section read goes through here so the "was this value real, or invented by
    the parser" question has one answer for every consumer, instead of each
    security gate growing its own shadow parser beside the loader.

    An ABSENT section is not degraded: that is the genuine unconfigured state.
    """
    if key not in data:
        return {}
    value = data[key]
    if isinstance(value, dict):
        return value
    degraded.add(key)
    _OBSERVED_DEGRADED_SECTIONS.add(key)
    # Once per disk read of the config files: ``load()`` runs this on every call.
    from kiro_crew.config.sections_agent_fields import _warn_agent_field_once

    _warn_agent_field_once(
        "config: '%s' section is not a JSON object (got %s) — using defaults; "
        "any setting it carried is NOT in effect",
        key,
        type(value).__name__,
    )
    return {}


def _fail_closed_project_skills_config(
    data: dict, *, config_source_unreadable: bool = False
) -> None:
    """Preserve the project-skills off-switch's fail-closed semantics.

    Optional JSON Schema validation removes invalid fields before dataclass
    construction. Normalizing this security switch first keeps an invalid
    value distinct from an absent value, whose documented default is enabled.
    """
    if config_source_unreadable:
        skills = data.get("skills")
        if not isinstance(skills, dict):
            skills = {}
            data["skills"] = skills
        skills["project_skills_enabled"] = False
        return

    if "skills" not in data:
        return

    skills = data["skills"]
    if not isinstance(skills, dict):
        data["skills"] = {"project_skills_enabled": False}
        return

    if "project_skills_enabled" in skills and not isinstance(
        skills["project_skills_enabled"], bool
    ):
        skills["project_skills_enabled"] = False
