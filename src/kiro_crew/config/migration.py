"""The write-back migrations a config load can apply to ``config.json``.

Owns what a migration changes: the ids a load records as pending, the one-shot
``connections_ui`` marker name, the legacy ``skills.lazy_load`` cohort test, the
transform that re-applies each pending
migration to the document read inside the write lock, the once-per-process
report of stored superseded defaults, and the in-memory half of an adoption.
When and how the result is written -- the backup, the locked atomic write and
their failure handling -- stays with the loader, which passes the adoption
ledger writer this transform calls. A name this module reads is patched here,
not on the loader. This module imports neither the loader nor schema/validation.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from dataclasses import MISSING, asdict
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew import edition
from kiro_crew.config import windows_exec_adoption
from kiro_crew.config.sections import DEFAULT_KIRO_TEMPLATE, KiroCrewAgentConfig, WorkspaceConfig
from kiro_crew.config.superseded_defaults import (
    LEGACY_LAZY_LOAD_ADOPTION,
    _section_of,
    _split_dotted,
    adopted_superseded_if_readable,
    auto_adoptable,
    drift_summary,
    drop_drifted_keys,
    stored_value_or_none,
    superseded_default_drift,
)

if TYPE_CHECKING:
    from kiro_crew.config.loader import KiroCrewConfig

logger = logging.getLogger("kiro_crew.config.loader")


#: The write-back migrations a load can find pending, as recorded by
#: :func:`~kiro_crew.config.loader.persist_write_back` and re-checked against the
#: on-disk document by :func:`apply_document_migrations`.
MIGRATE_WORKSPACES = "workspaces"
MIGRATE_AGENTS = "agents"
MIGRATE_DEFAULT_AGENT = "default_agent"
MIGRATE_CONNECTIONS_UI = "connections_ui"
#: Un-materialize the stored values that still hold a superseded default an entry
#: marked ``auto_adopt``. Unlike the three above, this one carries a payload: the
#: keys the load decided on travel separately in ``adopt_keys``, because the set is
#: per-install rather than a fixed schema shape.
MIGRATE_SUPERSEDED_DEFAULTS = "superseded_defaults"

#: Sidecar marker recording that the one-shot ``connections_ui`` launch
#: migration ran. Pre-launch builds materialized ``connections_ui: false`` into
#: every config they saved (the key was the opt-in gate then, so a stored false
#: was default noise, never a choice); post-launch the same bytes are the
#: deliberate opt-out. The marker is the boundary between those two readings:
#: a stored false found BEFORE it exists is stripped once if a pre-launch build
#: wrote it (:func:`connections_ui_strip_due`); any other false is honoured
#: forever. It lives beside ``config.json`` rather
#: than inside it for the same reason as the superseded-defaults ack file — a
#: full ``to_dict()`` rewrite carries only schema fields and would drop it.
CONNECTIONS_UI_MIGRATION_MARKER = "connections_ui_migrated.json"

#: The field this build adds to that marker when it writes it, so on a home no earlier
#: build used. A marker without it is an earlier build's: the gateway's start reads
#: that as an upgrade and keeps Task Runner as it was
#: (``taskrunner_switch.settle_task_runner_default``).
NEW_HOME_MARKER_FIELD = "taskrunner_new_home"

#: Remove a ``skills.lazy_load: false`` that a 0.6.x-or-earlier build materialized.
#: Those builds wrote every default into ``config.json``, and their default was
#: ``false`` -- the full skills listing. Since 0.7.0 ``false`` selects the short skill
#: entry and the default is ``true``, so on an upgraded install the bytes nobody chose
#: select the narrowest mode. Nobody on 0.6.x could have chosen the short entry,
#: because it did not exist yet; that is what makes a rewrite sound here where the
#: generic one is not.
MIGRATE_SKILLS_LAZY_LOAD = "skills_lazy_load"
LAZY_LOAD_KEY = LEGACY_LAZY_LOAD_ADOPTION[0]

#: Carry the template plain sessions ran before they were template sessions into
#: ``agent.default_agent``, so an upgrade does not switch it. Such a document
#: holds that template only on the roster default's row (the top-level
#: ``default_agent``): the reserved ``default`` crewmate bound to a template of
#: its own (``default`` -> ``default-2``), a template a picker star enrolled as
#: an alias, or an existing crewmate the star pointed at because it already ran
#: the chosen template. The resolver reads ``agent.default_agent`` alone, so
#: without this seed every agent-less session switches template on the first
#: load of such a document. Only the template is carried: the row's folder,
#: store and model pin stay the crewmate's own.
#: Once per document, decided by its writer stamp: a ``config.json`` that a build
#: with the rule wrote (``_TEMPLATE_RULE_LINE``) holds no such pick, because
#: plain sessions there already ran ``agent.default_agent``. A later change to
#: the roster default's row (a private copy a capabilities save or a fork binds,
#: another template, another roster default) is that crewmate's own and is never
#: carried. Any stored value, even ``kirocrew``, is also a choice already made.
MIGRATE_STAR_DEFAULT_TEMPLATE = "star_default_template"

#: Write ``slack.shared_access.verify_with_slack: true`` into a config that already
#: shares Slack access (``enabled: true``) and does not name the key. Such an install
#: was admitting listed IDs only after Slack confirmed them, and the key's default
#: (``false``, list-only) would drop that check on upgrade. A stored value, either
#: way, is the owner's choice and is never touched; a config with sharing off, and a
#: config with no ``slack.shared_access`` at all, are left as they are and read the
#: default. Decided on the base document, re-decided inside the write lock.
MIGRATE_SHARED_ACCESS_VERIFY = "shared_access_verify"

#: The newest release line whose writes are rewritten (the legacy ``skills.lazy_load``
#: and ``connections_ui`` values). ``CONNECTIONS_UI_MIGRATION_MARKER``
#: first shipped in 0.7.0 (0.7.0-insider.1) and every clean load of a later build
#: writes it, so "stamped by this line or older AND no marker" proves that no 0.7+
#: build has ever loaded the document -- and therefore that nobody chose ``false``
#: under its current meaning.
_LEGACY_LAZY_LOAD_LINE = (0, 6)

#: The first release line whose plain sessions run ``agent.default_agent`` instead
#: of the roster default's row. Its pre-releases count as written with the rule.
#: Every gateway start of such a build restamps ``config.json`` (the refresh holds
#: the old stamp while ``config.json`` alone makes the carry due), so the stamp
#: tells a pre-rule document from one whose roster default changed after the
#: upgrade. The LTS edition numbers its own releases from 0.1.0 and every one of
#: them has the rule, so an LTS build reads any readable stamp as written with it.
_TEMPLATE_RULE_LINE = (0, 10)

# ``major.minor.patch`` plus at most a short suffix (``-insider.3``, ``.10``, ``rc1``).
# Anything else is a stamp this cannot read, which is never proof.
_VERSION_STAMP = re.compile(
    r"(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?:[A-Za-z.+\-][0-9A-Za-z.+\-]{0,48})?"
)


def _legacy_writer_stamp(data: dict) -> str | None:
    """The ``meta.lastTouchedVersion`` of *data* when it names 0.6.x or older.

    ``None`` for every other case -- a newer build, and also an absent, non-object or
    unparsable ``meta``: an unknown writer is not a provable one. The stamp is
    returned so the notice can name the build.
    """
    meta = data.get("meta")
    stamp = meta.get("lastTouchedVersion") if isinstance(meta, dict) else None
    if not isinstance(stamp, str):
        return None
    match = _VERSION_STAMP.fullmatch(stamp)
    if match is None or (int(match[1]), int(match[2])) > _LEGACY_LAZY_LOAD_LINE:
        return None
    return stamp


def pre_launch_connections_ui_false(base_data: dict) -> bool:
    """Whether *base_data* holds the ``connections_ui: false`` a pre-launch build wrote.

    *base_data* is ``config.json`` alone: an exact ``false`` in a document whose
    ``meta.lastTouchedVersion`` names 0.6.x or older. An absent, unparsable or newer
    stamp is not that writer, so its ``false`` is a choice.
    """
    return base_data.get("connections_ui") is False and _legacy_writer_stamp(base_data) is not None


def connections_ui_strip_due(base_data: dict, *, connections_marker: Path) -> bool:
    """Whether a load should strip *base_data*'s pre-launch ``connections_ui: false``.

    Due until *connections_marker* exists. ``refresh_config_meta_stamp`` holds its
    refresh while this is due: a stamping write by this build would end the proof.
    """
    return not connections_marker.exists() and pre_launch_connections_ui_false(base_data)


def _stores_lazy_load_false(data: dict) -> bool:
    skills = data.get("skills")
    return isinstance(skills, dict) and skills.get("lazy_load") is False


def legacy_lazy_load_rewrite_due(base_data: dict, *, connections_marker: Path) -> str | None:
    """Whether this load should remove a legacy ``skills.lazy_load: false``.

    *base_data* is ``config.json`` alone, before the overlay merge: the overlay is
    the operator's live choice and the stale materialization only ever landed in the
    base. Returns the writer's version stamp when every condition holds, else
    ``None``:

    * the base stores exactly ``false`` (an explicit ``true`` is never touched);
    * ``meta.lastTouchedVersion`` names 0.6.x or older -- read BEFORE a stamping write
      by this build replaces it, which is why the decision is taken on the load and
      why ``refresh_config_meta_stamp`` holds its refresh while this is due;
    * *connections_marker* does not exist, so no 0.7+ build has loaded this home;
    * the adoption ledger is readable and does not already name the key, which keeps
      it one-shot even if the marker is later deleted. An unreadable ledger is
      unknown, never "not yet", so it declines.

    Every declining branch leaves the value exactly as stored.
    """
    if not _stores_lazy_load_false(base_data):
        return None
    stamp = _legacy_writer_stamp(base_data)
    if stamp is None or connections_marker.exists():
        return None
    adopted = adopted_superseded_if_readable()
    if adopted is None or LAZY_LOAD_KEY in adopted:
        return None
    return stamp


def star_default_template_due(
    stored_template: object, default_alias: object, rows: object, *, writer_stamp: object
) -> str | None:
    """The template plain sessions ran before they were template sessions, when a
    document still carries it only on the roster's default alias; ``None`` when
    there is nothing to carry.

    All must hold, on the document as given: *writer_stamp* (``config.json``'s
    ``meta.lastTouchedVersion``) does not name a build of ``_TEMPLATE_RULE_LINE``
    or later (on an LTS build, any readable stamp), whose roster default row is a
    crewmate's template and not a pick for plain sessions; an absent or unreadable
    stamp proves no such writer, so it does not stop the carry.
    ``agent.default_agent`` is unset
    (any stored value, the stock template included, is a choice already made in
    the field: resetting the star to ``kirocrew`` stores that name, and a later
    load must not put the alias's template back); the top-level
    ``default_agent`` names a row; and that row's template is not the stock one,
    which would be a no-op. Plain sessions ran that row's template whatever the
    row is called and whatever folder, store or model it also binds, so only
    the template is carried and the rest stays the crewmate's own (RFC §5).

    Pure over plain values and the build's edition, so the in-memory half (the
    merged config) and the on-disk half (the base document inside the lock)
    apply one rule. Known
    limit: a writer that restamps the file before the carry lands (a settings
    save after a first load that could not write) ends it, and plain sessions
    then run ``kirocrew``; a template only ``config.local.json`` puts on the
    roster default's row is carried in memory only, so the first gateway
    start's restamp, which reads ``config.json`` alone, ends it in that run;
    a pre-rule document an LTS build opens first is not carried.
    """
    if isinstance(writer_stamp, str):
        match = _VERSION_STAMP.fullmatch(writer_stamp)
        if match is not None and (
            edition.is_lts() or (int(match[1]), int(match[2])) >= _TEMPLATE_RULE_LINE
        ):
            return None
    if isinstance(stored_template, str) and stored_template:
        return None
    if not isinstance(default_alias, str) or not default_alias:
        return None
    row = rows.get(default_alias) if isinstance(rows, dict) else None
    if not isinstance(row, dict):
        return None
    kiro = row.get("kiro_agent")
    if not isinstance(kiro, str) or not kiro or kiro == DEFAULT_KIRO_TEMPLATE:
        return None
    return kiro


def resolved_default_row(stored: object, rows: object) -> str:
    """The roster default a load uses: *stored* when it names a row of *rows*, else
    ``"default"`` when that row exists or there are no rows, else the first row."""
    known = rows if isinstance(rows, dict) else {}
    if isinstance(stored, str) and stored and stored in known:
        return stored
    if "default" in known or not known:
        return "default"
    return next(iter(known))


def star_default_template_due_on(document: dict) -> str | None:
    """:func:`star_default_template_due` read off one ``config.json`` document."""
    section = document.get("agent")
    meta = document.get("meta")
    return star_default_template_due(
        section.get("default_agent") if isinstance(section, dict) else None,
        document.get("default_agent"),
        document.get("agents"),
        writer_stamp=meta.get("lastTouchedVersion") if isinstance(meta, dict) else None,
    )


def shared_access_verify_due(data: dict, overlay: dict | None = None) -> dict | None:
    """The stored ``slack.shared_access`` section when it needs ``verify_with_slack: true``.

    ``None`` unless the section holds ``enabled: true`` (the literal, as the builder
    reads it) and no ``verify_with_slack`` key at all: any stored value, ``false``
    and a malformed one included, is a choice already made and is never rewritten.
    *overlay* is ``config.local.json`` when the load has it: a key it names wins over
    the base, so nothing is due. Pure over the documents, so the load's decision and
    the write inside the lock apply one rule.
    """
    overlay_slack = overlay.get("slack") if overlay else None
    overlay_shared = overlay_slack.get("shared_access") if isinstance(overlay_slack, dict) else None
    if isinstance(overlay_shared, dict) and "verify_with_slack" in overlay_shared:
        return None
    slack = data.get("slack")
    shared = slack.get("shared_access") if isinstance(slack, dict) else None
    if not isinstance(shared, dict) or shared.get("enabled") is not True:
        return None
    return None if "verify_with_slack" in shared else shared


def base_shared_access_verify_due(path: Path) -> bool:
    """Whether ``config.json`` ITSELF (not the merged view) needs ``verify_with_slack: true``.

    The load's document is the base with ``config.local.json`` merged over it, so a
    section the overlay alone turns on looks due there while the base holds nothing
    to write. This reads the base file, and only when the merged view already looks
    due, so an ordinary load pays nothing. An unreadable file is never due.
    """
    # Function-local: this module sits under the loader_* owners and imports none
    # of them at module scope (test_config_module_boundaries pins the layering).
    from kiro_crew.config.loader_locations import read_config_text

    try:
        raw = json.loads(read_config_text(path))
    except (OSError, ValueError, RecursionError):
        return False
    return isinstance(raw, dict) and shared_access_verify_due(raw) is not None


def apply_document_migrations(
    data: dict,
    pending: frozenset[str],
    *,
    overlay_kiro_agent: str | None,
    default_kiro_agent: str,
    adopt_keys: frozenset[str] = frozenset(),
    recorded_adoptions: list[str] | None = None,
    record_adoptions: Callable[[dict[str, object]], object],
    dispatch: Callable[[str], str] = lambda name: name,
) -> bool:
    """Apply the pending write-back migrations to a raw config document in place.

    *data* is ``config.json`` as read **inside the write lock**, not the merged
    snapshot the calling load parsed. That is the whole point: the migration is
    expressed as a delta against the document that is actually on disk right now,
    so a config write that landed after this load's read survives instead of being
    replaced by a re-serialization of the older snapshot.

    *pending* names the migrations the load decided on, so this never widens what
    the migration writes. The load's decisions are taken against the MERGED
    base+overlay view; the overlay is user-owned and never written back, so a
    migration the merged view did not ask for must not be invented here.

    The seeded agent's kiro agent resolves the same three-way precedence the
    loader itself applies, because it has to be the MERGED effective value (that
    is what the default crew dispatched before the migration) computed against a
    CURRENT base: *overlay_kiro_agent* first, since ``config.local.json`` wins the
    deep-merge and the base can say nothing about it; then the base document's own
    ``agent.default_agent`` as read here, so a ``config set`` that landed after
    the load's read is honored rather than reverted; then *default_kiro_agent*,
    the value the load resolved, which is the only one carrying the dataclass
    default. Taking any single one of the three is wrong in a different direction.

    Every entry is re-checked against *data* before it is applied, which makes the
    function idempotent and makes a concurrent writer that already migrated a
    no-op rather than a second rewrite. Returns True when anything changed; the
    caller skips the write entirely when it returns False.

    *record_adoptions* writes the adoption ledger; the loader passes the one it
    exposes, so the ledger write is the same seam its write-back path reaches.
    """
    changed = False

    # Flat workspace strings -> {"dir": ...}. Per entry, and only for entries the
    # document still holds as a string: a workspace added or rewritten by another
    # writer since this load's read is left exactly as that writer left it.
    if MIGRATE_WORKSPACES in pending:
        raw_workspaces = data.get("workspaces")
        if isinstance(raw_workspaces, dict):
            for name, value in list(raw_workspaces.items()):
                if isinstance(value, str):
                    raw_workspaces[name] = asdict(WorkspaceConfig(dir=value))
                    changed = True

    # Seed the default agent when the document still has none.
    if MIGRATE_AGENTS in pending:
        stored_agents = data.get("agents")
        if not isinstance(stored_agents, dict) or not stored_agents:
            stored_agent_section = data.get("agent")
            stored_kiro = (
                stored_agent_section.get("default_agent")
                if isinstance(stored_agent_section, dict)
                else None
            )
            base_kiro = stored_kiro if isinstance(stored_kiro, str) and stored_kiro else None
            data["agents"] = {
                "default": asdict(
                    KiroCrewAgentConfig(
                        kiro_agent=overlay_kiro_agent or base_kiro or default_kiro_agent,
                        workspace="default",
                        memory_store="default",
                    )
                )
            }
            changed = True

    # Strip the pre-launch materialized ``connections_ui: false``. Re-checked
    # against *data*: only an exact stored ``false`` a pre-launch build wrote is
    # touched, so a concurrent writer that removed the key, set it ``true``, or
    # re-stamped the document (``kirocrew config set``, a settings save) is left alone.
    # The one-shot boundary (a deliberate post-launch ``false`` must survive
    # every later load) is enforced by the caller via the marker file — this
    # delta is only ever pending on a load that found no marker.
    if MIGRATE_CONNECTIONS_UI in pending:
        if pre_launch_connections_ui_false(data):
            del data["connections_ui"]
            changed = True

    # Point default_agent at an agent that exists. Resolved against the
    # document's OWN agents (after any seeding above), so a concurrent writer's
    # newly added agent is a valid target rather than something we overwrite.
    if MIGRATE_DEFAULT_AGENT in pending:
        stored_default = data.get("default_agent")
        resolved = resolved_default_row(stored_default, data.get("agents"))
        if resolved != stored_default:
            data["default_agent"] = resolved
            changed = True

    # Carry a pre-rule star pick into ``agent.default_agent``. Re-detected on
    # *data*: a document another writer already seeded, or wrote with its own
    # stamp since this load's read (a rebind of the star row), answers None here
    # and is left alone. The stored value is the row's ``kiro_agent`` resolved to
    # the name kiro-cli declares (*dispatch*), the same mapping the crewmate path
    # applies at dispatch time, since the template path reads this field verbatim.
    if MIGRATE_STAR_DEFAULT_TEMPLATE in pending:
        carried = star_default_template_due_on(data)
        if carried is not None:
            section = data.get("agent")
            if not isinstance(section, dict):
                section = {}
                data["agent"] = section
            section["default_agent"] = dispatch(carried)
            changed = True

    # Keep the Slack check for an install that already shares access. Re-detected on
    # *data*: a key another writer stored since this load's read is left alone.
    if MIGRATE_SHARED_ACCESS_VERIFY in pending:
        due = shared_access_verify_due(data)
        if due is not None:
            due["verify_with_slack"] = True
            changed = True

    # Un-materialize the auto-adopting superseded defaults this load found. Four
    # properties are load-bearing and all four live here rather than at the call
    # site, because this is the only code that runs inside the config write lock:
    #
    # * RE-DETECTED against *data*, so a value another writer changed since this
    #   load's read is left alone -- the same rule every migration above follows,
    #   and the reason a live ``config set`` is never clobbered;
    # * the ledger is written BEFORE the removal is reported as done. A removal
    #   whose record did not land would repeat on the next load, and repeating is
    #   the one failure that can override a value the operator restored. A failing
    #   record therefore propagates and aborts the whole migration write;
    # * every key it records is reported back through *recorded_adoptions*, because
    #   writing the ledger first leaves a known residual: if the config write then
    #   fails, the key is marked adopted while the stale value is still stored, and
    #   the one-shot filter never revisits it. Nothing rolls the ledger back -- see
    #   ``record_adoptions`` for why that residual is the one chosen -- so the caller
    #   uses the list only to decide which keys the IN-MEMORY half may apply: those
    #   whose removal it saw land, and no others;
    # * ``drop_drifted_keys`` REMOVES the key rather than writing the new number, so
    #   the field resolves through ``data.get(key, DEFAULT)`` until the next full
    #   rewrite of the document re-materializes it.
    #
    # Lock order is config-then-ack, matching ``record_acks`` -- the only two sites
    # that nest these locks, and they nest them the same way.
    #
    # The legacy ``skills.lazy_load: false`` removal rides the same four rules. Its
    # re-detection is "still an exact stored false, still stamped by 0.6.x or older":
    # ``kirocrew config set`` and every settings save re-stamp the document, so a
    # value set since this load's read is never undone. Both go to the ledger in ONE
    # record, so a failed record cannot leave one half marked adopted with nothing
    # removed.
    to_record: dict[str, object] = {}
    if MIGRATE_SUPERSEDED_DEFAULTS in pending and adopt_keys:
        for entry in auto_adoptable(data):
            if entry.dotted_key in adopt_keys:
                to_record[entry.dotted_key] = stored_value_or_none(data, entry.dotted_key)
    if (
        MIGRATE_SKILLS_LAZY_LOAD in pending
        and _stores_lazy_load_false(data)
        and _legacy_writer_stamp(data) is not None
    ):
        to_record[LAZY_LOAD_KEY] = False
    # Audit-or-keep for the one row that loosens the sandbox (Windows stale false).
    windows_exec_adoption.audit_or_keep(to_record)
    if to_record:
        record_adoptions(to_record)
        if recorded_adoptions is not None:
            recorded_adoptions.extend(to_record)
        if drop_drifted_keys(data, list(to_record)):
            changed = True

    return changed


def _overlay_supplies(local_data: dict, dotted_key: str) -> bool:
    """True when ``config.local.json`` itself carries *dotted_key*.

    The overlay wins the deep-merge, so where it names a field the base cannot be
    the effective value. Adopting such a key in memory would replace the operator's
    live overlay choice with a default -- the one thing an automatic adoption must
    never do.
    """
    sections, field = _split_dotted(dotted_key)
    section = _section_of(local_data, sections)
    return section is not None and field in section


def _adopt_in_memory(cfg: KiroCrewConfig, dotted_key: str, old_default: object) -> None:
    """Move one parsed field from *old_default* to the LIVE dataclass default.

    The dataclass default is read rather than the registry's ``new_default`` on
    purpose. Both sides of a registry row are history, so on a key whose default
    moved twice the matching row's ``new_default`` is an intermediate value, while
    the field's own default is what the removal on disk will resolve to. Reading it
    here keeps memory and disk agreeing on one number.

    The guard is exact-value, not just key presence: a field whose parsed value
    differs from *old_default* was clamped or coerced on the way in, and replacing
    that would discard the loader's own correction rather than a stale default.
    """
    sections, field = _split_dotted(dotted_key)
    target: object = cfg
    for name in sections:
        target = getattr(target, name, None)
    if target is None:
        return
    fields_map = getattr(type(target), "__dataclass_fields__", {})
    spec = fields_map.get(field)
    if spec is None or getattr(target, field, None) != old_default:
        return
    if dotted_key == "agent.sandbox_allow_unsandboxed_exec":
        # The one field whose absent value is NOT its dataclass default: the loader
        # resolves an undeclared key through the platform, so memory must too.
        from kiro_crew.config.loader_document import unsandboxed_exec_platform_default

        setattr(target, field, unsandboxed_exec_platform_default())
        return
    live_default = spec.default
    if live_default is MISSING:
        return
    setattr(target, field, live_default)
    if dotted_key == "mcp_gateway.enabled":
        from kiro_crew.edition_locks import runtime_fabric_on

        # The previews this load read stand in for its raw document (before the freeze).
        previews = getattr(cfg.dashboard, "feature_previews", None)
        if runtime_fabric_on({"dashboard": {"feature_previews": previews}}):
            from kiro_crew.config.integration_sections_fabric import (  # noqa: PLC0415
                reresolve_stub_servers,
            )

            reresolve_stub_servers(cfg, live_default)


#: LogRecord attribute that keeps a record off a short-lived command's terminal
#: (``cli_logging._not_a_terminal_notice``); the gateway's own log still carries it.
GATEWAY_LOG_ONLY = "kirocrew_gateway_log_only"

# Keys already warned about in this process. The gateway loads config repeatedly
# and a superseded default is per-install information, not per-load, so it is
# said once; ``doctor`` is the surface that renders it again on demand.
_REPORTED_SUPERSEDED_KEYS: set[str] = set()


def _report_superseded_defaults(base_data: dict, *, skip: set[str] | None = None) -> None:
    """Warn once when stored base values still hold a superseded default.

    *base_data* is the ``config.json`` document as read, BEFORE the
    ``config.local.json`` overlay is merged over it. Reporting on the base is the
    point: the overlay is a separate user-owned file whose value is the operator's
    live choice, so it neither proves nor disproves what the base has materialized.

    Reads only. This deliberately does NOT correct the value -- for a key that also
    has a documented escape hatch, a stored old default and a deliberate opt-out
    are the same bytes on disk, so a rewrite cannot correct one without overriding
    the other. Telling the operator is the part that can be done without guessing.

    ONE line naming every drifted key, not one line per key. The registry is
    append-only, so a per-key line means the log noise on a long-lived install
    grows with every default the project ever changes. The line is marked
    ``GATEWAY_LOG_ONLY``: on a short-lived ``kirocrew`` command the once-per-process
    guard below buys nothing, because there the process IS the invocation, so the
    terminal would print it on every command. The per-key detail
    belongs on the surface the operator asked for: ``kirocrew config defaults``,
    and ``doctor``. It is also emitted at debug here, so a gateway run with
    ``-vv`` still carries the full text in its own log. The one exception is the
    note of a row marked ``meaning_moved``: its stored value now selects a
    different behaviour from the one an operator who chose it got, so the line
    carries that note for someone who would otherwise ``--keep`` it unread.

    Keys already named in this process are not repeated, so a gateway that loads
    config many times says it once. An acknowledged key is not reported at all --
    ``superseded_default_drift`` filters it -- which is what makes this line
    answerable instead of permanent.

    *skip* names the keys this load is ADOPTING. They are excluded because the line
    tells the operator to run a command, and pointing them at a command for a key
    that is being fixed in the same load is worse than saying nothing: by the time
    they read it the key is already gone from the file.
    """
    skipped = skip or set()
    drifted = [
        e
        for e in superseded_default_drift(base_data)
        if e.dotted_key not in _REPORTED_SUPERSEDED_KEYS and e.dotted_key not in skipped
    ]
    if not drifted:
        return
    for entry in drifted:
        _REPORTED_SUPERSEDED_KEYS.add(entry.dotted_key)
        logger.debug("Superseded default in stored config: %s", drift_summary(entry))
    # Only a moved MEANING earns line space: an operator who never opens 'config
    # defaults' must still read what the stored value selects now before choosing
    # '--keep'. Every other note stays on the per-key surfaces.
    notes = "".join(f" {e.dotted_key}: {e.note}." for e in drifted if e.meaning_moved and e.note)
    logger.warning(
        "%d stored config value(s) still hold a superseded default: %s. "
        "Run 'kirocrew config defaults' to see each one, '--adopt' to take the "
        "current defaults, or '--keep' to affirm yours and stop this notice.%s",
        len(drifted),
        ", ".join(e.dotted_key for e in drifted),
        notes,
        extra={GATEWAY_LOG_ONLY: True},
    )
