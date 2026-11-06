"""The config PATCH route: one validated write of the editable paths a request names.

``PATCH /api/config/kirocrew`` checks each path against the editable schema and the
governance pins, writes them under the config lock, and answers with the masked
view and whether a restart is needed.

Served through :mod:`kiro_crew.dashboard.handlers.core`, which callers and tests
import and patch; this module never imports it."""

from __future__ import annotations

import asyncio
import logging
import math
import re
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from aiohttp import web

from kiro_crew import beacon
from kiro_crew.config import session_environments as _session_environments
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections import DASHBOARD_KEYED_ENV_MAPS, merge_env_patch
from kiro_crew.config.sections_tailnet import TAILNET_OPENING_PATHS
from kiro_crew.config.strands_providers import (
    STRANDS_PROVIDERS_PATH,
    merge_strands_providers_patch,
)
from kiro_crew.config.superseded_defaults import ack_explicit_write_tree
from kiro_crew.dashboard.body_numbers import body_int
from kiro_crew.dashboard.config_all_settings import generic_value_error
from kiro_crew.dashboard.core_config_models import (
    _active_provider_and_pin_backend,
    _active_provider_name,
    _revalidate_role_pin_evidence,
    _validate_role_model,
)
from kiro_crew.dashboard.core_config_schema import _MOVED_CONFIG_FIELDS, _editable_config_spec
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.dashboard.handlers.core_config_view import (
    _config_body,
    _hot_apply_after_write,
    _kas_in_use,
)
from kiro_crew.dashboard.handlers.core_security import _sel
from kiro_crew.dashboard.handlers.terminal_session import _policy_refuses_terminal
from kiro_crew.metrics import kiro_export as _kiro_export
from kiro_crew.update_deferral import SkipListFull, merge_update_nudge_record

logger = logging.getLogger("kiro_crew.dashboard.handlers.core")


def _str_list_problem(value: object, spec: dict) -> str:
    """Why *value* is not a list *spec* (``max_items``, ``max_item_len``, ``item_pattern``)
    allows, or ""."""
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        return "must be a list of strings"
    if len(value) > spec["max_items"]:
        return f"must be at most {spec['max_items']} items"
    if any(len(item) > spec["max_item_len"] for item in value):
        return f"each item must be at most {spec['max_item_len']} characters"
    item_pattern = spec.get("item_pattern")
    if item_pattern and any(not re.fullmatch(item_pattern, item) for item in value):
        return "an item has the wrong shape"
    return ""


def _acp_backend_sandbox_refusal(stored: str, configured: tuple[str, object] | None = None) -> str:
    """The launch's refusal of the harness *stored* makes a session run, or ``""`` (blocking).

    ``""`` stores no choice: it is judged as the harness the gateway then runs, which a
    policy can make one this host's sandbox refuses.

    ``tool_gate.sandbox_floor_refusal`` at the tier a session of that harness starts
    at, the predicate a session start runs. Runs in a worker thread: it can probe for
    a sandbox backend. *configured* is ``agent.sandbox`` and ``agent.harness_sandbox``
    as already loaded, for a caller that must not load the config again.
    """
    from kiro_crew.agent_sdk.backends import backend_from_stored, resolve_selected_backend
    from kiro_crew.agent_sdk.tool_gate import (
        configured_harness_sandbox_mode,
        harness_sandbox_mode,
        sandbox_floor_refusal,
    )

    backend = resolve_selected_backend(backend_from_stored(stored))
    if configured is None:
        mode = configured_harness_sandbox_mode(backend)
    else:
        mode = harness_sandbox_mode(backend, *configured)
    return sandbox_floor_refusal(backend, mode)


def _beacon_governance_pinned_off() -> bool:
    """Return whether a ceiling pins ``capabilities.telemetry`` off (blocking).

    Delegates to ``beacon.is_governance_pinned_off`` rather than re-resolving, so
    the PATCH gate and the send gate can never disagree about whether a host is
    pinned — two independent resolutions would be two things to keep in sync.

    Runs in a worker thread (see the call site): the resolution reads the
    trust-root policy file and the active profile from disk.

    ``audit_tool``: this is an ENFORCEMENT decision (it refuses the write with a
    403), so it routes through the audited seam and lands a
    ``governance_decision`` SEL record — matching the send gate and both CLI
    refusals. The name is distinct per call site so the trail says which control
    refused. The dashboard route additionally logs its own ``config.patch`` denial
    via ``_log_sel``; that records the API call, while this records the governance
    decision behind it.
    """
    return beacon.is_governance_pinned_off(audit_tool="config_patch_dashboard")


def _tailnet_governance_pinned_off() -> bool:
    """Return whether a ceiling pins ``capabilities.tailnet_origin`` off (blocking).

    The tailnet twin of :func:`_beacon_governance_pinned_off`, and delegating for
    the same reason: ``tailnet.is_governance_pinned_off`` is the one resolution, so
    the PATCH gate, the startup derivation gate and the CLI gate cannot disagree
    about whether a host is pinned.

    Runs in a worker thread (see the call site): the resolution reads the
    trust-root policy file and the active profile from disk.

    ``audit_tool``: this is an ENFORCEMENT decision (it refuses the write with a
    403), so it routes through the audited seam and lands a
    ``governance_decision`` SEL record. The name is distinct per call site so the
    trail says which control refused; the route additionally logs its own
    ``config.patch`` denial via ``_log_sel``, which records the API call while
    this records the governance decision behind it.
    """
    from kiro_crew.dashboard import tailnet  # noqa: F811 - local: keeps the import edge lazy

    return tailnet.is_governance_pinned_off(audit_tool="config_patch_dashboard_tailnet")


class _ConfigKeyAlreadySet(Exception):
    """A conditional config write found an existing leaf under the write lock."""


class _UnknownDefaultProfile(Exception):
    """A ``session_environments.default_profile`` write names no saved profile."""


def _check_default_profile_is_saved(section: object, value: object) -> None:
    """Refuse a default profile id the saved section does not hold, as a whole
    section save does: a dangling default runs every new chat locally and makes
    the next Settings save fail. "" (this machine) is always allowed. Any
    provider's profile list may hold it."""
    if not value:
        return
    if value not in (_profile_ids(section) if isinstance(section, dict) else set()):
        raise _UnknownDefaultProfile(f"default_profile {value!r} is not one of the saved profiles")


def _drop_retired_keys(section: object) -> None:
    """Remove a removed provider's saved list (``RETIRED_SECTION_KEYS``) in place.

    Run under the config lock on the saved section before every
    ``session_environments`` write applies, so the first write after the
    upgrade migrates it. A default naming only one of its profiles becomes ""
    (this machine), as the loader reads it (``names_retired_profile``); one
    an active profile also holds is kept. With the list gone, a later write,
    or a later choice of an active profile that reuses the id, is never
    mistaken for that old default.
    """
    from kiro_crew.config.session_environments import RETIRED_SECTION_KEYS, names_retired_profile

    if not isinstance(section, dict) or not any(k in section for k in RETIRED_SECTION_KEYS):
        return
    if names_retired_profile(section):
        section["default_profile"] = ""
    for key in RETIRED_SECTION_KEYS:
        section.pop(key, None)


def _session_environment_key_validators() -> dict[str, Any]:
    """The loader's own validator for each optional ``session_environments`` key.

    One entry per ``SECTION_OPTIONAL_KEYS`` key (a test pins that), so a key a
    later provider adds is carried by :func:`_keep_omitted_session_environment_keys`
    only once it has a validator here: an unvalidated saved value is never kept.
    """
    from kiro_crew.config.session_environments import (
        validate_default_profile,
        validate_stop_on_shutdown,
    )

    return {
        "default_profile": validate_default_profile,
        "sprites_profiles": _keep_saved_profiles("sprites_profiles"),
        "boxd_profiles": _keep_saved_profiles("boxd_profiles"),
        "stop_on_shutdown": validate_stop_on_shutdown,
    }


def _keep_saved_profiles(key: str) -> Callable[[object], list[dict[str, Any]]]:
    """The saved Sprites or boxd profiles the loader keeps, entry by entry.

    The loader drops a malformed or duplicate entry and keeps every valid one, so
    an omitted list is carried the same way: one hand-edited entry does not take
    the valid profiles (or a default naming one) with it. A list with no entry
    the loader keeps, or a value that is not a list, carries nothing.
    """
    from kiro_crew.config.session_environments import (
        SessionEnvironmentsError,
        load_boxd_profiles,
        load_sprites_profiles,
    )

    load = {
        "sprites_profiles": load_sprites_profiles,
        "boxd_profiles": load_boxd_profiles,
    }[key]

    def keep(value: object) -> list[dict[str, Any]]:
        if not isinstance(value, list):
            raise SessionEnvironmentsError(f"{key} must be a list")
        kept = load({key: value})
        if value and not kept:
            raise SessionEnvironmentsError(f"{key} has no profile the loader keeps")
        return kept

    return keep


def _keep_omitted_session_environment_keys(saved: object, value: dict) -> dict:
    """A whole ``session_environments`` save with an optional key left out keeps
    that key's saved value, as the section's contract says. An agent's change card
    may carry only the required keys, and a Settings tab opened before this build
    added a provider does not know that provider's profile list; neither may wipe
    what it never showed. Every ``SECTION_OPTIONAL_KEYS`` key is kept this way;
    any other stored key is replaced with the section. A saved value is carried as
    the loader reads it: a profile list keeps each entry the loader keeps, a value
    it would not accept at all (a hand edit) is not carried, and a saved default profile
    that no profile list of the merged section has is dropped rather than kept
    dangling. Profile lists are merged first, so a default naming a kept Sprites
    or boxd profile survives a save that omitted that list. A retired key
    (``RETIRED_SECTION_KEYS``) is not carried, so a save drops it from disk."""
    from kiro_crew.config.session_environments import (
        SECTION_OPTIONAL_KEYS,
        SessionEnvironmentsError,
    )

    validators = _session_environment_key_validators()
    if not isinstance(saved, dict):
        return value
    merged = dict(value)
    # Lists before scalars: the default is judged against every merged list.
    for key in sorted(SECTION_OPTIONAL_KEYS, key=lambda k: k == "default_profile"):
        if key in merged or key not in saved:
            continue
        validate = validators.get(key)
        if validate is None:
            continue
        try:
            kept = validate(saved[key])
        except SessionEnvironmentsError:
            continue
        if key == "default_profile" and kept and kept not in _profile_ids(merged):
            continue
        merged[key] = kept
    return merged


def _drop_dangling_default_profile(section: object) -> None:
    """Drop a saved default that no profile list of ``section`` still holds.

    Run on the merged section after every ``session_environments`` write, under
    the config lock. A saved default can name a profile no list holds any more
    (one of the removed Kiro Cloud Sessions profiles, say; a Sprites or boxd list
    write that would remove it is refused before it gets here); left in place,
    that default would run every new chat on this machine and make the next
    whole-section save fail.
    It is dropped, as a whole-section save that removes the default's profile
    drops it, rather than refusing the write. "" (this machine) is kept. A
    hand-edited default that is not a string the loader would never read either,
    so it is dropped too rather than failing the unrelated write.
    """
    if not isinstance(section, dict):
        return
    default = section.get("default_profile")
    if default and (not isinstance(default, str) or default not in _profile_ids(section)):
        del section["default_profile"]


def _profile_ids(section: dict) -> set[str]:
    """Every profile id across the section's profile lists, of any provider,
    read the way the loader reads each list: a hand-edited entry it drops (an
    id that is not a string, say) names no profile and cannot fail the write."""
    from kiro_crew.config.session_environments import (
        load_boxd_profiles,
        load_session_environments,
        load_sprites_profiles,
    )

    _coder_url, coder = load_session_environments(section)
    return {
        item["id"]
        for item in (
            *coder,
            *load_sprites_profiles(section),
            *load_boxd_profiles(section),
        )
    }


@dataclass(frozen=True)
class _ConfigValueRefusal:
    """Why a config write refuses a value: the answer's parts and its audit resource."""

    message: str
    resources: str
    status: int
    code: str | None


@dataclass(frozen=True)
class _CheckedConfigValue:
    """The value a config write stores, and the note on it when a clamp moved it."""

    value: Any
    clamp_notice: dict | None


async def _check_config_value(
    request: web.Request,
    path_key: str,
    spec: dict,
    value: Any,
    *,
    unset: bool = False,
    new_backend: str | None = None,
) -> _CheckedConfigValue | _ConfigValueRefusal:
    """Check *value* for *path_key* against *spec*: what to store, or the refusal.

    The one check of a value the config PATCH and the Crew API's gateway settings
    share. It writes and audits nothing. *new_backend* is the harness the same save
    selects, which a model pin is then judged on; ``None`` judges it on the saved one.
    """

    def _deny(
        msg: str, resources: str = "", status: int = 400, *, code: str | None = None
    ) -> _ConfigValueRefusal:
        return _ConfigValueRefusal(msg, resources or msg, status, code)

    clamp_notice: dict | None = None
    if spec.get("generic") and not unset:
        reason = await asyncio.to_thread(generic_value_error, path_key, value)
        if reason:
            return _deny(reason, f"{path_key}={value}")

    # Validate value
    if unset:
        pass
    elif value is None and spec.get("generic"):
        # The generic check above passes a null only for a nullable key, which
        # stores it as written: a config saved from the defaults holds one there.
        pass
    elif spec["type"] == "enum":
        # ``values_fn`` (the same hook the ``str`` branch already carries) is for an
        # enum whose membership is not knowable at import: it can widen after boot
        # when an edition registers a backend. A static ``values`` list would be
        # read before that happened.
        allowed = list(spec["values_fn"]()) if "values_fn" in spec else spec["values"]
        if value not in allowed:
            return _deny(f"invalid value, must be one of {allowed}", f"{path_key}={value}")
        # Store the member that matched, not the value sent: ``15.0`` equals the
        # choice ``15``, but the loader reads only the int and would run the default.
        value = allowed[allowed.index(value)]
    elif spec["type"] == "int" and spec.get("allow_auto") and value == "auto":
        pass  # the one word an ``int | str`` field takes besides a number
    elif spec["type"] == "int":
        raw = value
        try:
            value = body_int(value)
        except (TypeError, ValueError):
            return _deny("must be an integer", f"{path_key}={value}")
        if isinstance(raw, bool) or (isinstance(raw, float) and raw != value):
            # Saved as before (back-compat), but said: `true` lands as 1 and
            # 3600.9 as 3600, which no caller meant.
            logger.warning(
                "config PATCH %s: %r is not a whole number; read as %d", path_key, raw, value
            )
        lo, hi = spec.get("min", 0), spec.get("max", 999999)
        if "off_value" in spec and value == spec["off_value"]:
            pass  # the one value its loader keeps outside the range: the off switch
        elif value < lo or value > hi:
            off = f", or {spec['off_value']}" if "off_value" in spec else ""
            return _deny(f"must be between {lo} and {hi}{off}", f"{path_key}={value}")
    elif spec["type"] == "bool":
        if not isinstance(value, bool):
            return _deny("must be a boolean", f"{path_key}={value}")
    elif spec["type"] == "float":
        clamp_fn = spec.get("clamp_fn")
        if clamp_fn is not None and isinstance(value, bool):
            # bool is an int subclass: `true` must not save as a 1 s budget.
            return _deny("must be a number", f"{path_key}={value}")
        if isinstance(value, bool):
            # No clamp here, so `true` still saves as 1.0 as before; logged.
            logger.warning(
                "config PATCH %s: %r is not a number; read as %r", path_key, value, float(value)
            )
        try:
            value = float(value)
        except (TypeError, ValueError, OverflowError):  # a 400-digit integer is valid JSON
            return _deny("must be a number", f"{path_key}={value}")
        if not math.isfinite(value):
            return _deny("must be a finite number", f"{path_key}={value}")
        lo, hi = spec.get("min", 0.0), spec.get("max", 999999.0)
        if clamp_fn is not None:
            stored = float(clamp_fn(value))
            if stored != value:
                clamp_notice = {
                    "path": path_key,
                    "requested": value,
                    "stored": stored,
                    "min": float(lo),
                    "max": float(hi),
                }
            value = stored
        elif "exclusive_min" in spec and not spec["exclusive_min"] < value <= hi:
            return _deny(
                f"must be more than {spec['exclusive_min']} and at most {hi}", f"{path_key}={value}"
            )
        elif value < lo or value > hi:
            return _deny(f"must be between {lo} and {hi}", f"{path_key}={value}")
    elif spec["type"] == "str":
        if not isinstance(value, str):
            return _deny("must be a string", f"{path_key}={value}")
        max_len = spec.get("max_len", 256)
        if len(value) > max_len:
            return _deny(f"must be at most {max_len} characters", f"{path_key}={value}")
        if "values" in spec and value not in spec["values"]:
            return _deny(f"invalid value, must be one of {spec['values']}", f"{path_key}={value}")
        pattern = spec.get("pattern")
        if pattern and not re.fullmatch(pattern, value):
            return _deny(f"invalid value for {path_key}", f"{path_key}={value}")
        values_fn = spec.get("values_fn")
        if values_fn and value not in values_fn():
            return _deny(f"invalid value for {path_key}", f"{path_key}={value}")
        validate_fn = spec.get("validate_fn")
        if validate_fn:
            # Resolved OFF the loop and handed down. Every validator here rejects a
            # model pin the account cannot use, and the check behind them reads the
            # configured provider from disk when nobody supplies it -- a file read and
            # a schema validation, inline in this handler, for every one of the five
            # keys that carry a hook. One hop per request, and only for a key that has
            # a validator at all. A ``validate_fn`` added later takes the provider as
            # its third argument for this reason.
            if validate_fn is _validate_role_model:
                # The validator is synchronous and judges the pin against the live
                # snapshot as it stands; revalidate that snapshot first so a
                # startup-race answer cannot deny a pin the account is entitled to.
                # Both steps are scoped to the default harness the pin runs on, so
                # the newest live session of ANOTHER harness (a member DM) is never
                # the evidence that judges it.
                provider, pin_backend = await asyncio.to_thread(_active_provider_and_pin_backend)
                if new_backend is not None:
                    pin_backend = new_backend
                pending = await _revalidate_role_pin_evidence(value, request, backend=pin_backend)
                if pending:
                    return _deny(pending, f"{path_key}={value}")
                reason = validate_fn(value, request, provider, backend=pin_backend)
            else:
                provider = await asyncio.to_thread(_active_provider_name)
                reason = validate_fn(value, request, provider)
            if reason:
                return _deny(reason, f"{path_key}={value}")
    elif spec["type"] == "str_list":
        # The audit resource is the key alone: the refused value can be up to the whole
        # request body, and a list is no shorter in the log than in config.json.
        problem = _str_list_problem(value, spec)
        if problem:
            return _deny(problem, path_key)
    elif spec["type"] == "dict":
        # One-level record written ATOMICALLY as a single value, for settings
        # where multiple scalar fields form one verdict and a partial write is
        # itself the bug (e.g. the update popup's version+snooze+skip record).
        # Strict by design: every declared key present, no undeclared keys,
        # each value validated against its scalar subspec — so this cannot
        # become a generic JSON passthrough.
        if not isinstance(value, dict):
            return _deny("must be an object", f"{path_key}={value}")
        if path_key == "dashboard.update_nudge":
            # Stamped below from this host's clock; a read-back record's own is dropped.
            value = {k: v for k, v in value.items() if k != "stored_at"}
        keys_spec = spec["keys"]
        unknown = set(value) - set(keys_spec)
        if unknown:
            return _deny(f"unknown key(s): {sorted(unknown)}", f"{path_key}={value}")
        missing = {k for k, s in keys_spec.items() if not s.get("optional")} - set(value)
        if missing:
            return _deny(f"missing key(s): {sorted(missing)}", f"{path_key}={value}")
        validated: dict = {}
        for sub_key, sub_spec in keys_spec.items():
            if sub_key not in value:
                continue
            sub_val = value[sub_key]
            if sub_spec["type"] == "str_list":
                problem = _str_list_problem(sub_val, sub_spec)
                if problem:
                    return _deny(f"{sub_key}: {problem}", f"{path_key}={value}")
            elif sub_spec["type"] == "str":
                if not isinstance(sub_val, str):
                    return _deny(f"{sub_key} must be a string", f"{path_key}={value}")
                if len(sub_val) > sub_spec.get("max_len", 256):
                    return _deny(
                        f"{sub_key} must be at most {sub_spec.get('max_len', 256)} characters",
                        f"{path_key}={value}",
                    )
            elif sub_spec["type"] == "bool":
                if not isinstance(sub_val, bool):
                    return _deny(f"{sub_key} must be a boolean", f"{path_key}={value}")
            elif sub_spec["type"] == "float":
                # bool is an int subclass; refuse it before coercion so
                # `true` cannot silently store 1.0.
                if isinstance(sub_val, bool):
                    return _deny(f"{sub_key} must be a number", f"{path_key}={value}")
                try:
                    sub_val = float(sub_val)
                except (TypeError, ValueError, OverflowError):
                    return _deny(f"{sub_key} must be a number", f"{path_key}={value}")
                if not math.isfinite(sub_val):
                    return _deny(f"{sub_key} must be a finite number", f"{path_key}={value}")
                lo, hi = sub_spec.get("min", 0.0), sub_spec.get("max", 999999.0)
                if sub_val < lo or sub_val > hi:
                    return _deny(f"{sub_key} must be between {lo} and {hi}", f"{path_key}={value}")
            else:
                return _deny("unsupported config type", f"{path_key}={value}", 500)
            validated[sub_key] = sub_val
        value = validated
    elif spec["type"] == "normalized":
        # A structured value: the shared normalizer raises ``ValueError`` naming
        # the field, or returns the value to store.
        try:
            value = spec["normalize"](value)
        except ValueError as exc:
            return _deny(str(exc), path_key)
    else:
        return _deny("unsupported config type", f"{path_key}={value}", 500)

    # The terminal's default shell must name a program that exists — "" clears
    # the setting (restores the $SHELL / platform default). shutil.which stats
    # every PATH entry, so the probe runs off-loop (same rationale as the
    # governance reads below); the spawn path re-validates at open time and
    # falls back regardless, so this gate is a UX surface, not the safety
    # boundary — it exists to refuse a typo visibly at save time instead of
    # letting it be discovered as a silently different shell on the next
    # terminal open. The body carries a machine-readable `code` (the AGENTS
    # contract for new non-2xx JSON): the Settings field maps it to a catalog
    # key, since rendering this English sentence verbatim would ship an
    # untranslated string into a 12-language dashboard.
    if path_key == "dashboard.terminal.shell" and value.strip():
        resolved = await asyncio.to_thread(shutil.which, value.strip())
        if not resolved:
            return _deny(
                "must be an executable shell (an absolute path or a "
                "command on PATH); leave empty to use the system default",
                f"{path_key}={value}",
                code="shell_not_executable",
            )

    # A harness every session start refuses on this host (an enforced harness whose
    # credential mask cannot apply here) is refused with the launch's own sentence,
    # so a save cannot store a choice that fails only at the next session (or, for
    # the extraction harness, at every extraction worker's start). An empty extraction
    # harness picks none of its own: that pool then follows ``agent.acp_backend``.
    if path_key == "agent.acp_backend" or (path_key == "knowledge.extraction_backend" and value):
        refusal = await asyncio.to_thread(_acp_backend_sandbox_refusal, value)
        if refusal:
            return _deny(refusal, f"{path_key}={value}", 409, code="acp_backend_sandbox_refused")
    return _CheckedConfigValue(value, clamp_notice)


def _config_leaf_section(data: dict, parts: list[str]) -> dict:
    """The object of *data* that holds the leaf *parts* names, made where it is missing."""
    section = data
    for part in parts[:-1]:
        nxt = section.setdefault(part, {})
        if not isinstance(nxt, dict):
            raise ValueError(f"config section '{part}' is not an object")
        section = nxt
    return section


async def _record_backend_setup(request: web.Request, backend: str) -> bool:
    """Record first-run setup as done by the choice of *backend*; ``False`` when that fails."""
    from kiro_crew.kiro_prerequisite import KiroPrerequisiteService

    prerequisite = request.app.get("kiro_prerequisite_service")
    if (
        isinstance(prerequisite, KiroPrerequisiteService)
        and not prerequisite.initial_setup_complete
    ):
        try:
            await prerequisite.record_independent_backend_setup(backend)
        except Exception:
            logger.warning("Could not record independent backend setup", exc_info=True)
            return False
    return True


async def api_kirocrew_config_patch(request: web.Request) -> web.Response:
    """PATCH /api/config/kirocrew — update a single config field."""
    from kiro_crew.config.loader import (
        ConfigReadError,
        ConfigWriteRefused,
        config_path,
        overlay_pins,
        update_config_locked,
    )

    caller = request.get("user")
    if not caller:
        logger.warning(
            "config.patch called without authenticated user; falling back to 'dashboard'"
        )
        caller = "dashboard"

    def _log_sel(outcome: str, resources: str) -> None:
        _sel().log_api_access(
            caller=caller,
            operation="config.patch",
            outcome=outcome,
            source="dashboard",
            resources=resources,
        )

    def _deny(
        msg: str, resources: str = "", status: int = 400, *, code: str | None = None
    ) -> web.Response:
        _log_sel("denied", resources or msg)
        payload = {"error": msg} if code is None else {"error": msg, "code": code}
        return web.json_response(payload, status=status)

    denied = await require_owner_dashboard_request(request, "config.patch")
    if denied is not None:
        return denied

    try:
        body = await request.json()
    except Exception:
        return _deny("invalid JSON", "invalid JSON body", code="invalid_json")
    if not isinstance(body, dict):
        return _deny("invalid JSON", "invalid JSON body", code="body_not_object")

    path_key = body.get("path", "")
    if not isinstance(path_key, str):
        return _deny("path must be a string", code="invalid_field_type")
    value: Any = body.get("value")
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane
    from kiro_crew.shared_crew.teammate_access import owner_only_config_key_refusal

    message = owner_only_config_key_refusal(path_key)
    if message is not None and not is_host_owner_dashboard_request(request):
        # A Shared Crew teammate passes the owner gate above; these keys stay the
        # machine owner's (``teammate_rules``).
        return _deny(
            message,
            f"owner-only key {path_key}",
            status=403,
            code="owner_only",
        )
    # A Remote Crew pane relay gives no standing grant to the host's Terminal, so the
    # owner's own Terminal keys are refused through one too.
    if (
        message is not None
        and path_key.startswith("dashboard.terminal.")
        and relayed_by_pane(request)
    ):
        return _deny(
            "only the Crew owner can change the Terminal",
            path_key,
            status=403,
            code="owner_only",
        )
    if_unset = body.get("if_unset", False)
    if not isinstance(if_unset, bool):
        return _deny("if_unset must be a boolean")

    spec = _editable_config_spec(path_key)
    if not spec:
        # `agent.apps_allow_third_party` was deliberately REMOVED from the editable
        # set. It is not an ordinary preference: turning it off has to stop the code
        # it was admitting, which means a teardown sweep (shutdown hooks, backend
        # processes, cron deregistration) that this generic read-modify-write knows
        # nothing about. A plain PATCH here would flip the flag and leave every app
        # it admitted still executing — trust withdrawn on paper only. The dedicated
        # endpoint owns that sequencing, so point the caller at it instead of
        # silently accepting a write that cannot honour the setting's meaning.
        if path_key in _MOVED_CONFIG_FIELDS:
            return _deny(_MOVED_CONFIG_FIELDS[path_key], f"{path_key}={value}")
        return _deny(f"field not editable: {path_key}", f"{path_key}={value}")

    from kiro_crew.edition_locks import LOCKED_BY_POLICY, config_path_locked

    if config_path_locked(path_key):
        # An LTS build ignores this value (RFC D3, D12), so saving it would only
        # show a switch that does nothing.
        _log_sel("denied", f"{path_key}={value}")
        return web.json_response(
            {"error": LOCKED_BY_POLICY, "code": "locked_by_policy"}, status=409
        )

    # ``unset`` removes the stored value so the field reads its default again,
    # including a later release's default. Only a schema-derived rule allows it: a
    # curated key may carry guards (an enable refused under policy) that a removal
    # would step around, unless its entry says ``resettable``.
    unset = body.get("unset", False)
    if not isinstance(unset, bool):
        return _deny("unset must be a boolean")
    if unset and (if_unset or not (spec.get("generic") or spec.get("resettable"))):
        return _deny(f"unset is not allowed for {path_key}", path_key)
    checked = await _check_config_value(request, path_key, spec, value, unset=unset)
    if isinstance(checked, _ConfigValueRefusal):
        return _deny(checked.message, checked.resources, checked.status, code=checked.code)
    value, clamp_notice = checked.value, checked.clamp_notice

    # ── Governance: refuse a write an enterprise ceiling has pinned ──
    # Only re-ENABLING is refused. Writing `false` is always allowed even under a
    # ceiling that already forbids the beacon: the ceiling is a floor on privacy,
    # so a narrower local choice composes with it (tightest-wins), and refusing it
    # would leave a user unable to record the stricter preference they already have
    # in effect — which would also strand them if the policy were later lifted.
    #
    # The 403 exists so a pinned host cannot be left storing `true` behind a toggle
    # that does nothing: `should_send` already blocks the egress, so without this
    # the config file and the UI would both claim "on" while nothing is ever sent.
    if path_key == "telemetry.beacon_enabled" and value is True:
        # to_thread: resolving the ceiling reads the trust-root policy file and
        # the active profile from disk, which must not block the event loop.
        pinned = await asyncio.to_thread(_beacon_governance_pinned_off)
        if pinned:
            return _deny(
                "telemetry is disabled by your administrator's security policy",
                f"{path_key}={value}",
                403,
            )

    # The dashboard's Terminal switch under a security policy that refuses the
    # terminal: the enable is refused with a code the Settings row turns into its
    # locked presentation, so the switch cannot store `true` behind a refusal.
    # Turning it off stays writable, a narrower local choice that composes.
    if path_key == "dashboard.terminal.enabled" and value is True:
        if await asyncio.to_thread(_policy_refuses_terminal):
            _log_sel("denied", f"{path_key}={value}")
            return web.json_response(
                {
                    "error": "the terminal is disabled by your administrator's security policy",
                    "code": "terminal_locked_by_policy",
                },
                status=403,
            )

    # Local metric collection is offered as local-only ("Nothing is exported"), and
    # that promise has to hold for every state this route can reach. It would not:
    # `_build_recorder` attaches an OTLP reader for every destination the active
    # telemetry provider supplies (see metrics/provider.py), so on a host where
    # egress is configured (through `telemetry.otlp_endpoint` or any
    # `telemetry.otlp_endpoints` entry for the default provider, or an edition's
    # own collector), enabling
    # collection from the
    # dashboard would start network egress
    # under a switch that says it does not. Refuse the ENABLE there and let the
    # config file — which is where the endpoint was chosen — be where that decision
    # is made. Disabling stays writable for the same reason as the beacon above: a
    # narrower local choice always composes.
    if path_key == "telemetry.enabled" and value is True:
        try:
            # to_thread: a config load is a fingerprint-cache hit in the steady
            # state, but a full read plus schema validation (~14ms) when the file
            # changed — and this handler runs on the event loop.
            cfg = await asyncio.to_thread(KiroCrewConfig.load)
            # Resolved posture, not the raw endpoint strings: the DEFAULT provider
            # derives its destinations from telemetry.otlp_endpoint(s), but an
            # edition may supply its own collector with that key empty. Asking the
            # same resolver _build_recorder uses is what keeps this refusal and
            # the actual egress from disagreeing. It RAISES when posture cannot be
            # established, which the handler below turns into a refusal: reading a
            # transient provider error as "no egress" would permit an enable that
            # the recovered provider then turns into egress.
            # The built-in Kiro destination does not count: the privacy notice
            # names it, and it exports only once that notice was shown.
            egress = await asyncio.to_thread(
                _kiro_export.egress_needs_written_opt_in, cfg.telemetry
            )
        except Exception:
            # Unreadable config, or egress posture that could not be resolved:
            # fail closed rather than enabling collection whose egress posture
            # cannot be established.
            logger.warning(
                "telemetry config or egress posture unreadable; refusing to enable",
                exc_info=True,
            )
            return _deny(
                "could not establish the telemetry egress posture",
                f"{path_key}={value}",
                409,
            )
        if egress:
            return _deny(
                "this host is configured to export metrics off the machine, so "
                "enabling collection here would also start that export. Enable it "
                "in the config file instead, where the destination is configured.",
                f"{path_key}={value}",
                409,
            )

    # Same rule, same direction, for the tailnet origin derivation. `false` stays
    # writable under a ceiling that already forbids it, for the same reason as
    # above: the ceiling is a floor, a narrower local choice composes with it, and
    # refusing the write would strand the user if the policy were later lifted.
    # The 403 exists so a pinned host cannot store `true` behind a control that
    # does nothing — `resolve_tailnet_host` already refuses to derive, so without
    # this the config file and the card would both claim "on" while no origin is
    # ever added.
    if path_key in TAILNET_OPENING_PATHS and value is True:
        pinned = await asyncio.to_thread(_tailnet_governance_pinned_off)
        if pinned:
            return _deny(
                "tailnet access is disabled by your administrator's security policy",
                f"{path_key}={value}",
                403,
            )

    # 409, not 200, when config.local.json sets this key: the overlay deep-merges
    # over config.json, so writing the base file would change nothing in force,
    # and a success answer lets an optimistic picker show the pick until the next
    # refetch snaps it back to the overlay's value. Same refusal the auto-update
    # switch and the trust settings give an overlay-owned key. A whole-section
    # (object) value is left alone: the overlay merges INTO it key by key, so the
    # keys it does not name still take effect.
    # A harness env map is a keyed change (see ``_validate_env_patch``), so the
    # overlay question is asked per key it names: a reference config.local.json
    # supplies would win over the base file and keep pointing at whatever the
    # change removed or replaced.
    if path_key in DASHBOARD_KEYED_ENV_MAPS and isinstance(value, dict):
        for env_name in value:
            if await asyncio.to_thread(overlay_pins, *path_key.split("."), env_name):
                _log_sel("denied", f"{path_key}.{env_name}=overlay_owned")
                return web.json_response(
                    {
                        "error": (
                            f"{path_key} entry {env_name!r} is set in "
                            "config.local.json, which overrides this setting. Change "
                            "or remove it there."
                        ),
                        "code": "config_overlay_owned",
                        "overlay_override": True,
                    },
                    status=409,
                )
    # The provider list is a keyed change too, but config.local.json can only
    # replace the list whole, so the overlay question is asked of the whole list.
    if (
        not isinstance(value, dict) or path_key == STRANDS_PROVIDERS_PATH
    ) and await asyncio.to_thread(overlay_pins, *path_key.split(".")):
        _log_sel("denied", f"{path_key}=overlay_owned")
        return web.json_response(
            {
                "error": (
                    f"{path_key} is set in config.local.json, which overrides this "
                    "setting. Change or remove it there."
                ),
                "code": "config_overlay_owned",
                "overlay_override": True,
            },
            status=409,
        )

    # Read, update, write — serialized across processes via update_config_locked.
    cfg_path = config_path()
    from kiro_crew.dashboard.handlers.agents import _get_config_lock  # noqa: F811

    unreadable = False
    async with _get_config_lock():
        parts = path_key.split(".")

        def _mutate_config_patch(data: dict) -> dict | None:
            """Apply a single dotted-key assignment to the raw config dict."""
            if if_unset:
                # Raw presence, not the loaded default: a stored default is a
                # choice too. Check under the write lock so no save can race it.
                existing = data
                for part in parts[:-1]:
                    child = existing.get(part)
                    if not isinstance(child, dict):
                        break
                    existing = child
                else:
                    if parts[-1] in existing:
                        raise _ConfigKeyAlreadySet
            # Walk (creating) intermediate objects, then set the leaf. Handles
            # arbitrary depth uniformly — 1-level ("auto_update"), 2-level
            # ("agent.model"), and 3-level ("agent.role_models.background") —
            # instead of special-cases that would clobber a whole section for a
            # 3-level key.
            if unset:
                # Remove the leaf only; a missing or non-object parent has nothing
                # stored to remove. The emptied parent stays: it reads as defaults.
                parent = data
                for part in parts[:-1]:
                    child = parent.get(part)
                    if not isinstance(child, dict):
                        return data
                    parent = child
                parent.pop(parts[-1], None)
                return data
            section = _config_leaf_section(data, parts)
            stored = value
            if parts[0] == "session_environments":
                _drop_retired_keys(section if len(parts) > 1 else section.get(parts[0]))
            if path_key == "session_environments.default_profile":
                # Under the lock, against the profiles saved at this write.
                _check_default_profile_is_saved(section, value)
            if path_key in (
                "session_environments.sprites_profiles",
                "session_environments.boxd_profiles",
            ):
                # A list may not drop the profile the saved default names: every
                # new chat would then run locally, and the next whole save fail. A
                # default that names no saved profile has none to drop; it is
                # dropped below, as by every other write to the section.
                default = section.get("default_profile")
                if default and isinstance(default, str) and default in _profile_ids(section):
                    _check_default_profile_is_saved({**section, parts[-1]: value}, default)
            if path_key in DASHBOARD_KEYED_ENV_MAPS:
                # A keyed change, merged under the lock with the map saved now.
                stored = merge_env_patch(section.get(parts[-1]), value)
            if path_key == STRANDS_PROVIDERS_PATH:
                # By id, under the lock, with the list saved now.
                stored = merge_strands_providers_patch(section.get(parts[-1]), value)
            if path_key == "dashboard.update_nudge":
                # This host's clock beside the browser's ``snoozed_until``.
                # Nothing decides an install from the record
                # (update_deferral.py); skips merge with the saved ones under the lock, so a verdict
                # from a dashboard holding a stale record cannot erase a skip.
                stored = {
                    **merge_update_nudge_record(section.get(parts[-1]), value),
                    "stored_at": time.time(),
                }
            if path_key == "session_environments" and isinstance(value, dict):
                # Under the lock, so it merges with what is saved at this write.
                stored = _keep_omitted_session_environment_keys(section.get(parts[-1]), value)
                # The submitted default must name a profile of the merged
                # section, which includes a provider list the save omitted.
                _check_default_profile_is_saved(stored, value.get("default_profile"))
            section[parts[-1]] = stored
            if parts[0] == "session_environments":
                # On the merged section, under the lock: a leaf write of one
                # provider's list, or a whole-section save that preserved one,
                # must not leave an id naming profiles of two providers.
                _session_environments.check_profile_ids_unique(data.get("session_environments"))
                _drop_dangling_default_profile(data.get("session_environments"))
            # Saving the old default of an auto-adopting superseded-default row
            # (a 7200 turn limit) is an explicit choice. Ack it here, under the
            # config lock and before the write, so the reload this write triggers
            # does not adopt it away. A failed ack raises OSError and aborts the
            # write, rather than saving a value the next load would delete. A whole
            # section acks each key in it (``memory`` carries ``memory.index.mode``).
            ack_explicit_write_tree(path_key, value)
            return data

        try:
            await asyncio.to_thread(update_config_locked, cfg_path, mutate=_mutate_config_patch)
        except SkipListFull as exc:
            # Refused under the lock, before any write: the popup shows the
            # failure instead of the gateway evicting a skip that still holds.
            _log_sel("denied", f"{path_key}=skip_list_full")
            return web.json_response({"error": str(exc), "code": "skip_list_full"}, status=409)
        except _UnknownDefaultProfile as exc:
            _log_sel("denied", f"{path_key}=unknown_profile")
            return web.json_response({"error": str(exc), "code": "unknown_profile"}, status=400)
        except _ConfigKeyAlreadySet:
            _log_sel("denied", f"{path_key}=already_set")
            return web.json_response(
                {"error": f"{path_key} is already set", "code": "already_set"}, status=409
            )
        except ConfigReadError:
            _log_sel("error", f"{path_key}=read_failed")
            unreadable = True
        except ConfigWriteRefused as exc:
            # A ``ValueError`` too, so it must be caught before the arm below: the
            # publish floor refusing a plaintext ``agent.deepseek_env`` value is the
            # operator's own input being declined (400), not a server failure, and
            # the message -- env-var keys only, never the value -- is the instruction.
            _log_sel("denied", f"{path_key}=write_refused")
            return web.json_response({"error": str(exc), "code": exc.code}, status=400)
        except _session_environments.ProfileIdCollision as exc:
            # A ``ValueError`` too: the operator's input, refused before any write.
            _log_sel("denied", f"{path_key}=profile_id_collision")
            return web.json_response(
                {"error": str(exc), "code": "profile_id_collision"}, status=400
            )
        except ValueError as exc:
            _log_sel("error", f"{path_key}=section_not_dict")
            return web.json_response({"error": str(exc)}, status=500)
        except OSError:
            _log_sel("error", f"{path_key}=write_failed")
            return web.json_response({"error": "failed to write config file"}, status=500)
    if unreadable:
        # Rung after the config lock is released, as dashboard_config.py does, so
        # other saves do not wait behind a refusal while the note is stored.
        from kiro_crew.config.syntax_report import config_unreadable_fields
        from kiro_crew.notifications.config_syntax_note import ring_for_refused_save

        await ring_for_refused_save(request.app.get("state"))
        # The owner's own file path and the parser's position: the screens drawn
        # before the app (prerequisite gate, Harness setup) save through this
        # route and can't open the bell note, so their sentence names them.
        # line, column and reason are null when the file parses but still isn't
        # one settings object: there is no position to name.
        where = await asyncio.to_thread(config_unreadable_fields)
        return web.json_response(
            {
                "error": "failed to read config file",
                "code": "config_unreadable",
                "path": where["path"],
                "line": where.get("line"),
                "column": where.get("column"),
                "reason": where.get("reason"),
            },
            status=500,
        )

    # A structured value is audited by path only; a whole record would bloat each line.
    if unset:
        _log_sel("success", f"{path_key} unset")
    else:
        _log_sel("success", path_key if spec["type"] == "normalized" else f"{path_key}={value}")

    # Everything a running gateway does in response to this write lives behind
    # ``config.live.subscribe`` (the provider switch and role-model rebuild are
    # registered in ``server.py``; session defaults, subagent budgets and the
    # metrics recorder by their owners), so a dashboard PATCH, ``kirocrew config
    # set`` and an ``$EDITOR`` save all apply identically. Waiting for the cycle
    # here means the masked config returned below is the one already in force.
    if path_key == "dashboard.terminal.enabled":
        from kiro_crew.dashboard.handlers import terminal_session

        # The applier runs off this cycle, or not at all before the watcher starts:
        # the list read this write's caller sends next must not get the 30 s answer.
        terminal_session._enabled_cache[1] = float("-inf")
    await _hot_apply_after_write()

    from kiro_crew.config import live

    applied = live.snapshot()
    if applied is None:
        applied = await asyncio.to_thread(KiroCrewConfig.load)
    if path_key == "agent.acp_backend" and not await _record_backend_setup(
        request, applied.agent.acp_backend
    ):
        return web.json_response(
            {
                "error": "Agent selection was saved, but setup completion could not be recorded. Try again.",
                "code": "setup_marker_write_failed",
                "config_saved": True,
            },
            status=503,
        )
    payload = _config_body(applied, await _kas_in_use(applied))
    if clamp_notice is not None:
        payload["clamp_notice"] = clamp_notice
    return web.json_response(payload)
