"""The settings a change card can target: lookup, search, diagnosis and value checks.

Reading a setting's current value, resolving a setting from the generated settings
registry, :func:`find_settings` and its localized rows, the settings diagnosis
(non-default values, recent dashboard changes, ranked findings), and the checks a
proposed value passes against its spec. A new setting lookup or check goes here.

Served through :mod:`kiro_crew.dashboard.change_cards`, which callers import and tests
patch; its mirror (:mod:`kiro_crew._facade_mirror`) carries such a patch to this module,
and this module never imports it.
"""

from __future__ import annotations

import functools
import json
import logging
import math
import re
from pathlib import Path
from typing import Any

from kiro_crew import change_card_catalog as catalog
from kiro_crew.config.schema import requires_restart
from kiro_crew.dashboard.change_cards_records import _MESSAGE_MAX, _jsonable
from kiro_crew.update_deferral import with_skip_list

logger = logging.getLogger("kiro_crew.dashboard.change_cards")


# ── current-state readers ──


def _config_value(path: str) -> Any:
    from kiro_crew.config.loader import KiroCrewConfig

    obj: Any = KiroCrewConfig.load()
    if path == "memory.pinned_memory":
        # The runtime's reading, so a half-read config reads off here too: the
        # cards, find_setting and a PATCH's recorded before value all read it here.
        from kiro_crew import pinned_memory

        return pinned_memory.effective_mode(obj)
    for segment in path.split("."):
        if isinstance(obj, dict):
            obj = obj.get(segment)
        else:
            obj = getattr(obj, segment, None)
        if obj is None:
            return None
    return _jsonable(obj)


_REGISTRY_PATH = Path(__file__).resolve().parents[1] / "docs" / "settings-registry.generated.json"
_FIND_LIMIT = 10
#: Most entries of a string-list setting find_setting echoes as its current value.
_FIND_LIST_ITEMS = 50
#: Id / config-key segments whose CURRENT VALUE is never echoed to the agent.
_SENSITIVE_SEGMENTS = frozenset(
    {"token", "secret", "password", "key", "credential", "credentials", "client", "id"}
)


@functools.lru_cache(maxsize=1)
def settings_registry() -> tuple[dict[str, Any], ...]:
    """The packaged Settings registry (id, label, tab, description, hint, configKey)."""
    try:
        data = json.loads(_REGISTRY_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("settings registry unreadable", exc_info=True)
        return ()
    entries = data.get("settings") if isinstance(data, dict) else None
    return tuple(e for e in entries or () if isinstance(e, dict) and isinstance(e.get("id"), str))


def _help_text(entry: dict[str, Any]) -> str:
    """All of a registry row's help, tip first: its ``hint`` (shown only behind
    the row's info tip) then its ``description`` (shown on the row). Settings
    search matches on both; every answer keeps them apart so a reader that
    quotes on-row copy can take ``description`` alone."""
    parts = (entry.get("hint"), entry.get("description"))
    return " ".join(str(p) for p in parts if isinstance(p, str) and p)


def _registry_entry(setting_id: str) -> dict[str, Any] | None:
    return next((e for e in settings_registry() if e["id"] == setting_id), None)


def _editable_config() -> dict[str, dict[str, Any]]:
    from kiro_crew.dashboard.handlers.core import _EDITABLE_CONFIG

    return _EDITABLE_CONFIG


def _dashboard_allowed(key: str) -> tuple[Any, ...]:
    if key == "default_memory_mode":
        from kiro_crew.dashboard.state import VALID_MEMORY_MODES

        return tuple(VALID_MEMORY_MODES)
    return catalog.DASHBOARD_KEYS[key]


def _dashboard_target(key: str, label: str) -> dict[str, Any]:
    return {
        "store": catalog.STORE_DASHBOARD,
        "key": key,
        "label": label,
        "allowed": list(_dashboard_allowed(key)),
    }


def spec_allowed_values(spec: dict[str, Any]) -> list[Any] | None:
    """The values a config-route setting accepts, when it is a closed set."""
    if spec.get("type") == "enum":
        return list(spec["values_fn"]()) if "values_fn" in spec else list(spec.get("values", []))
    if spec.get("type") == "bool":
        return [True, False]
    if spec.get("type") == "str" and "values" in spec:
        return list(spec["values"])
    return None


def _dashboard_list_target(key: str, label: str) -> dict[str, Any]:
    """A string-list dashboard setting, edited one item at a time."""
    return {"store": catalog.STORE_DASHBOARD, "key": key, "label": label, "list": True}


def _refuse_locked(path: str) -> None:
    """Refuse a config path this build ignores; the settings route refuses it too (RFC D12)."""
    from kiro_crew.edition_locks import LOCKED_REASON, config_path_locked

    if config_path_locked(path):
        # A card for it would offer a switch that does nothing.
        raise catalog.CardCatalogError("setting_not_editable", f"'{path}' is {LOCKED_REASON}")


def _kirocrew_target(path: str, label: str, spec: dict[str, Any]) -> dict[str, Any]:
    _refuse_locked(path)
    if path == "dashboard.terminal.enabled":
        raise catalog.CardCatalogError(
            "no_write_path",
            f"'{label}' ends every running shell, which only its Settings row confirms; "
            "offer the guide's settings.show action so the user changes it there",
        )
    if spec.get("type") == "str_list":
        # A card carries no config-list value (see ``_CANNOT_WIDEN_SETTINGS``).
        raise catalog.CardCatalogError(
            "no_write_path",
            f"'{label}' is a list a card cannot change; offer the guide's settings.show "
            "action so the user changes it on the Settings page",
        )
    target: dict[str, Any] = {"store": catalog.STORE_KIROCREW, "key": path, "label": label}
    allowed = spec_allowed_values(spec)
    if allowed is not None:
        target["allowed"] = allowed
    target["spec"] = spec
    return target


def resolve_setting(params: dict[str, Any]) -> dict[str, Any]:
    """Where a ``setting.change`` writes: ``{store, key, label, allowed?, spec?}``.

    A registry id resolves from data: a dashboard-config control the Settings page
    writes through ``PUT /api/dashboard/config``
    (``change_card_catalog.DASHBOARD_SETTINGS``), else its ``configKey`` when the
    config route accepts that key, except a ``str_list`` key, which a card cannot
    carry. Anything else has no write path a card may use. Raises
    :class:`kiro_crew.change_card_catalog.CardCatalogError`.
    """
    editable = _editable_config()
    err = catalog.CardCatalogError
    if "setting_id" in params:
        sid = params["setting_id"]
        entry = _registry_entry(sid)
        if entry is None and _is_path(sid, editable):
            # A dotted config key given where a find_setting id goes: name the parameter.
            raise err(
                "unknown_setting",
                f"'{sid[:80]}' is a dotted setting key, not a find_setting id: "
                "setting.change takes `path` (the dotted setting key); got `setting_id`",
            )
        if entry is None:
            raise err("unknown_setting", f"no setting '{sid[:80]}'; search with find_setting")
        label = str(entry.get("label") or sid)
        if sid in catalog.DASHBOARD_SETTINGS:
            return _dashboard_target(catalog.DASHBOARD_SETTINGS[sid][0], label)
        if sid in catalog.DASHBOARD_LIST_SETTINGS:
            return _dashboard_list_target(catalog.DASHBOARD_LIST_SETTINGS[sid][0], label)
        key = entry.get("configKey")
        if isinstance(key, str) and key in editable:
            return _kirocrew_target(key, label, editable[key])
        if isinstance(key, str) and key.startswith("dashboard."):
            suffix = key.split(".", 1)[1]
            if suffix in catalog.DASHBOARD_KEYS:
                return _dashboard_target(suffix, label)
        raise err(
            "no_write_path",
            f"'{label}' cannot be changed by a card; offer the guide's settings.show "
            f"action ('{sid}') so the user changes it on the Settings page",
        )
    path = params["path"]
    if path in editable:
        return _kirocrew_target(path, path, editable[path])
    if path.startswith("dashboard.") and path.split(".", 1)[1] in catalog.DASHBOARD_KEYS:
        return _dashboard_target(path.split(".", 1)[1], path)
    if path.startswith("dashboard.") and path.split(".", 1)[1] in catalog.DASHBOARD_LIST_KEYS:
        return _dashboard_list_target(path.split(".", 1)[1], path)
    if _registry_entry(path) is not None:
        raise err(
            "setting_not_editable",
            f"'{path[:80]}' is a find_setting id, not a dotted setting key: "
            "setting.change takes `setting_id` (the find_setting id); got `path`",
        )
    raise err("setting_not_editable", f"'{path}' is not a dashboard setting")


def _is_path(path: str, editable: dict[str, Any]) -> bool:
    """Whether *path* is a dotted config key, the value ``setting.change`` takes as ``path``."""
    if path in editable:
        return True
    suffix = path.split(".", 1)[1] if path.startswith("dashboard.") else ""
    return suffix in catalog.DASHBOARD_KEYS or suffix in catalog.DASHBOARD_LIST_KEYS


def read_setting_value(target: dict[str, Any]) -> Any:
    """The current value from the same store the card writes."""
    if target["store"] == catalog.STORE_DASHBOARD:
        return _config_value(f"dashboard.{target['key']}")
    value = _config_value(target["key"])
    if target["key"] == "dashboard.update_nudge":
        # The PATCH route's own clock stamp: a card neither writes nor restores it.
        value.pop("stored_at", None)
        # A card reads and restores the whole record, skip list included, so its
        # Undo replaces the list instead of merging into it.
        value = with_skip_list(value)
    return value


def check_target_params(target: dict[str, Any], params: dict[str, Any]) -> None:
    """Refuse a ``value`` on a string-list setting and an ``op`` on any other."""
    err = catalog.CardCatalogError
    if target.get("list"):
        if "op" not in params:
            raise err(
                "list_setting",
                f"'{target['label']}' is a list; pass 'op' ('add' or 'remove') and one 'item'",
            )
        return
    if "op" in params:
        raise err("not_a_list", f"'{target['label']}' is not a list; pass 'value' instead")
    check_target_value(target, params["value"])


def check_target_value(target: dict[str, Any], value: Any) -> None:
    allowed = target.get("allowed")
    if allowed is not None and not catalog.value_allowed(value, allowed):
        raise catalog.CardCatalogError("invalid_value", f"value must be one of {allowed}")
    if "spec" in target:
        check_setting_value(target["spec"], value)


def _stem(word: str) -> str:
    for suffix, repl in (("ies", "y"), ("ing", ""), ("er", ""), ("ed", ""), ("es", ""), ("s", "")):
        if len(word) > len(suffix) + 2 and word.endswith(suffix):
            return word[: -len(suffix)] + repl
    return word


def _value_withheld(entry: dict[str, Any]) -> bool:
    text = f"{entry.get('id', '')}.{entry.get('configKey', '')}".lower()
    return bool(set(re.split(r"[-._%:]+", text)) & _SENSITIVE_SEGMENTS)


#: Question words that name no setting ("how do I ..."). :func:`find_settings`
#: drops them from a query unless nothing else is left.
_FIND_STOPWORDS = frozenset(
    "a an and are as at be by can could do does did for from get how i if in is it its"
    " me my of on or our should so that the their them then there these this those to"
    " up us was we what when where which who why will with would you your".split()
)

#: Former names people still ask for a setting by, keyed by the id the setting
#: has. Each name is its words as :func:`find_settings` stems a query's words.
#: A name counts only when the query holds every word of it; its words that the
#: row holds nowhere are then words of the row's name. No answer carries them.
_FORMER_NAMES: dict[str, tuple[frozenset[str], ...]] = {
    # "KAS sub-agents", "KAS subagents": KAS is the engine's former name.
    "developer.kiro-agent-sub-agents": (
        frozenset({"kas", "sub", "agent"}),
        frozenset({"kas", "subagent"}),
    ),
    # "Attach screenshots".
    "computer-use.automatic-screenshots-in-chats": (frozenset({"attach", "screenshot"}),),
    # "Max tree nodes", and the words for it that only that name explained.
    "computer-use.controls-read-per-window": (
        frozenset({"max", "tree", "nod"}),
        frozenset({"accessibility", "tree", "size"}),
        frozenset({"ui", "tree", "limit"}),
        frozenset({"element", "limit"}),
    ),
    # "Dictation panel".
    "voice.animation-while-recording": (
        frozenset({"dictation", "panel"}),
        frozenset({"dictation", "window"}),
        frozenset({"transcript", "panel"}),
    ),
    # "Slide up and right to send".
    "voice.slide-to-send-on-the-phone": (frozenset({"slide", "right", "send"}),),
}


# shortcut: three texts per registry row keeps 1,365 rows cached; raise the size
# when the packaged registry outgrows that (test_find_setting_stem_cache.py's
# packaged case then fails, as a full scan misses every cached text).
@functools.lru_cache(maxsize=4096)
def _stems(text: str) -> frozenset[str]:
    """The words of *text* and their stems, split on anything not a letter or digit
    (so ``_``, ``-`` and ``.`` in an id or config key break words too). The raw
    word stays in, so ``providers`` (stem ``provider``) still finds ``provider``
    (stem ``provid``). Cached per text: :func:`find_settings` stems the same
    packaged registry rows on every call."""
    return frozenset(t for w in re.findall(r"[a-z0-9]+", text.lower()) for t in (w, _stem(w)))


def _reaches(word: str, stems: frozenset[str]) -> bool:
    """*word* starts one of *stems*: ``compact`` finds ``compaction``, ``do`` never
    finds ``window``."""
    return any(s.startswith(word) for s in stems)


#: Endings that leave a word the same word: ``updat`` + ``e``, ``automatic`` + ``ally``.
_FIND_TAILS = frozenset({"", "e", "s", "es", "ed", "er", "ing", "ly", "ally"})


def _fit(word: str, stems: frozenset[str]) -> float:
    """How well *word* meets *stems*: 1 for the same word, half for only the start
    of a longer one, so ``mode`` ranks Mode above every ``model`` setting."""
    if any(s.startswith(word) and s[len(word) :] in _FIND_TAILS for s in stems):
        return 1.0
    return 0.5 if _reaches(word, stems) else 0.0


def find_settings(query: str) -> list[dict[str, Any]]:
    """Up to ten registry matches for *query*, best first. Never a credential value."""
    raw = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 1]
    kept = [w for w in raw if w not in _FIND_STOPWORDS] or raw
    words = list(dict.fromkeys(_stem(w) for w in kept))
    if not words:
        return []
    scored = []
    entries = settings_registry()
    hays = []
    for entry in entries:
        title = _stems(f"{entry['id']} {entry.get('label', '')}")
        hay = title | _stems(f"{_help_text(entry)} {entry.get('configKey') or ''}")
        hays.append((title, hay))
    # How rare each word is: a word few settings hold weighs most, so "verbosity"
    # outranks a "change" that dozens of rows share. Never zero, so a query of
    # one common word still ranks the rows that hold it.
    n = len(hays)
    weight = {
        w: math.log((n + 1) / (sum(1 for _t, h in hays if _reaches(w, h)) or 1)) for w in words
    }
    for entry, (title, hay) in zip(entries, hays):
        for name in _FORMER_NAMES.get(entry["id"], ()):
            if name.issubset(words):
                lost = frozenset(w for w in name if not _reaches(w, hay))
                title, hay = title | lost, hay | lost
        # What people call the row (``settingsKeywords.ts``), which it need not show. Below
        # the row's own text, so a word it shows always outranks one it does not.
        called = _stems(entry.get("searchWords") or "")
        hit = [w for w in words if _reaches(w, hay) or _reaches(w, called)]
        score = sum(
            weight[w] * max(3 * _fit(w, title), _fit(w, hay), 0.5 * _fit(w, called)) for w in hit
        )
        if entry["id"] == query.strip():
            score += 100
        if hit:
            # On a tie, the setting whose name says least besides the query wins.
            scored.append((score, len(hit), len(title), entry))
    scored.sort(key=lambda row: (-row[0], -row[1], row[2], row[3]["id"]))
    out = []
    for *_rank, entry in scored[:_FIND_LIMIT]:
        row: dict[str, Any] = {
            "setting_id": entry["id"],
            "label": entry.get("label", ""),
            # On-row text and tip text stay apart, as the registry keeps them:
            # `description` is what the row shows, `hint` sits behind its tip.
            "description": str(entry.get("description") or "")[:400],
            "tab": entry.get("tab", ""),
            "writable": False,
            "current_value": None,
        }
        try:
            target: dict[str, Any] | None = resolve_setting({"setting_id": entry["id"]})
        except catalog.CardCatalogError:
            target = None
        if isinstance(entry.get("hint"), str) and entry["hint"]:
            row["hint"] = entry["hint"][:400]
        if target is not None:
            row["writable"] = True
            if target.get("store") == catalog.STORE_KIROCREW and requires_restart(
                str(target.get("key") or "")
            ):
                # Most settings apply live; only a schema-marked one waits for a
                # restart, so the agent names a restart only when this says so.
                row["restart_required"] = True
            from kiro_crew.config.component_restart import restarts_part

            part = (
                restarts_part(str(target.get("key") or ""))
                if target.get("store") == catalog.STORE_KIROCREW
                else None
            )
            if part is not None:
                # Restarts its part alone; the card names it and what it interrupts.
                row["restarts_part"] = part.label
                row["interrupts"] = part.interrupts
            if target.get("allowed") is not None:
                row["allowed_values"] = target["allowed"]
            if target.get("list"):
                row["value_type"] = "string_list"
                row["ops"] = list(catalog._LIST_OPS)
            if not _value_withheld(entry):
                value = read_setting_value(target)
                if target.get("list"):
                    row["current_value"] = catalog.string_items(value)[:_FIND_LIST_ITEMS]
                else:
                    row["current_value"] = None if isinstance(value, (dict, list)) else value
        out.append(row)
    return out


def localize_setting_rows(rows: list[dict[str, Any]], ui_lang: str) -> list[dict[str, Any]]:
    """*rows* from :func:`find_settings` with labels as the user's screen shows them.

    The registry is English. Each row the dashboard location index holds gets
    its on-screen ``label`` and Settings ``path`` in *ui_lang* (English when
    that is blank or not shipped), plus ``label_locale``; a row the index does
    not hold keeps its registry label. Never raises.
    """
    from kiro_crew.ui_index import setting_labels

    try:
        shown = setting_labels([str(r.get("setting_id") or "") for r in rows], ui_lang or None)
    except Exception:  # a label lookup must never fail the search
        logger.debug("setting label lookup failed", exc_info=True)
        return rows
    locale = ui_lang or "en"
    out = []
    for row in rows:
        hit = shown.get(str(row.get("setting_id") or ""))
        if hit is None:
            out.append(row)
            continue
        out.append({**row, "label": hit["label"], "path": hit["path"], "label_locale": locale})
    return out


# ── settings diagnosis ──

#: Most ``Dashboard: ...`` history lines one diagnosis returns, newest first.
DIAGNOSE_RECENT_MAX = 50
#: How far back the diagnosis reads Global memory history for those lines.
_DIAGNOSE_HISTORY_DAYS = 90
#: A single value longer than this (as JSON) is summarized instead of echoed.
_DIAGNOSE_VALUE_MAX = 400
#: The whole diagnosis, as JSON, stays under this many characters.
DIAGNOSE_OUTPUT_MAX = 48_000
_DASHBOARD_LINE = "Dashboard: "
_KIROCREW_STORE = "kirocrew"
_DASHBOARD_PREFIX = "dashboard."


def _key_withheld(key: str, setting_id: str = "") -> bool:
    """The :func:`find_settings` credential test, applied to one config key path.

    A config path also splits on ``_`` (``slack.bot_token``), because a dotted
    path has no registry id whose hyphens would otherwise carry the split.
    """
    if _value_withheld({"id": setting_id, "configKey": key}):
        return True
    return _value_withheld({"id": "", "configKey": key.replace("_", ".")})


def _schema_sensitive(key: str) -> bool:
    """True when the config schema marks *key*, or a field holding it, sensitive.

    The key-name test above only catches names that look like a credential. A
    field the schema marks sensitive (``telemetry.otlp_endpoint``, the
    ``telemetry.otlp_endpoints`` list) can hold one under any name, so it is
    withheld too. A key the schema does not describe answers False.
    """
    from kiro_crew.config.schema import JSON_SCHEMA
    from kiro_crew.config.validation import _is_sensitive_path

    try:
        return bool(_is_sensitive_path(JSON_SCHEMA, key))
    except Exception:  # an unreadable schema node must withhold, not echo
        logger.debug("sensitive-path lookup failed for %s", key, exc_info=True)
        return True


def _scrub(value: Any) -> Any:
    """*value* with every credential-like nested key reduced to ``{set: bool}``
    and every string run through the credential redactor."""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if _key_withheld(str(k)):
                out[str(k)] = {"set": v not in (None, "", [], {})}
            else:
                out[str(k)] = _scrub(v)
        return out
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    if isinstance(value, str) and value:
        from kiro_crew.platform import redact_via_context

        return redact_via_context(value)
    return value


def _bounded(value: Any) -> Any:
    """*value*, or a short summary of it when its JSON is longer than the cap."""
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    if len(text) <= _DIAGNOSE_VALUE_MAX:
        return value
    summary: dict[str, Any] = {"truncated": True, "type": type(value).__name__}
    if isinstance(value, dict):
        summary["size"] = len(value)
        summary["keys"] = sorted(str(k) for k in value)[:20]
    elif isinstance(value, list):
        summary["size"] = len(value)
    else:
        summary["preview"] = text[: _DIAGNOSE_VALUE_MAX // 2]
    return summary


def _flatten_like(default: Any, current: Any, prefix: str, out: dict[str, tuple[Any, Any]]) -> None:
    """Pair leaves of *current* with *default*, descending only where the default
    itself is a non-empty mapping; an empty default (a roster, a free-form map)
    stays one leaf so a whole collection compares as one setting."""
    if isinstance(default, dict) and default:
        cur = current if isinstance(current, dict) else {}
        for key in sorted(set(default) | set(cur), key=str):
            path = f"{prefix}.{key}" if prefix else str(key)
            _flatten_like(default.get(key), cur.get(key), path, out)
        return
    out[prefix] = (default, current)


def _registry_by_config_key() -> dict[str, dict[str, Any]]:
    by_key: dict[str, dict[str, Any]] = {}
    for entry in settings_registry():
        key = entry.get("configKey")
        if isinstance(key, str) and key:
            by_key.setdefault(key, entry)
    for sid, (dkey, _allowed) in catalog.DASHBOARD_SETTINGS.items():
        dash_entry = _registry_entry(sid)
        if dash_entry is not None:
            by_key.setdefault(f"{_DASHBOARD_PREFIX}{dkey}", dash_entry)
    return by_key


def non_default_settings() -> list[dict[str, Any]]:
    """Every config and dashboard-config leaf whose value differs from its default.

    The defaults are the dataclass defaults (``KiroCrewConfig()``), the same ones
    ``config.json`` falls back to, compared with the loaded configuration.
    """
    from kiro_crew import pinned_memory
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig.load()
    live = _jsonable(cfg.to_dict(live=True))
    if isinstance(live.get("memory"), dict):
        # The runtime's reading, so a half-read config is not listed as the default.
        live["memory"]["pinned_memory"] = pinned_memory.effective_mode(cfg)
    pairs: dict[str, tuple[Any, Any]] = {}
    _flatten_like(_jsonable(KiroCrewConfig().to_dict()), live, "", pairs)
    registry = _registry_by_config_key()
    rows = []
    for key, (default, current) in pairs.items():
        if default == current:
            continue
        entry = registry.get(key)
        row: dict[str, Any] = {
            "key": key,
            "store": (
                catalog.STORE_DASHBOARD if key.startswith(_DASHBOARD_PREFIX) else _KIROCREW_STORE
            ),
        }
        if entry is not None:
            row["setting_id"] = entry["id"]
            row["label"] = str(entry.get("label") or "")
        if _key_withheld(key, row.get("setting_id", "")) or _schema_sensitive(key):
            row["current"] = {"set": current not in (None, "", [], {})}
            row["default"] = {"set": default not in (None, "", [], {})}
        else:
            row["current"] = _bounded(_scrub(current))
            row["default"] = _bounded(_scrub(default))
        rows.append(row)
    return rows


def recent_dashboard_changes(limit: int = DIAGNOSE_RECENT_MAX) -> list[dict[str, Any]]:
    """The newest ``Dashboard: ...`` lines in Global memory history, newest first.

    Those are the lines :func:`kiro_crew.dashboard.handlers.change_cards._record_memory`
    writes for every owner mutation through a settings route, by hand or by card.
    """
    from datetime import timedelta

    from kiro_crew.context import ContextBuilder
    from kiro_crew.memory import memory_now
    from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE

    since = memory_now().date() - timedelta(days=_DIAGNOSE_HISTORY_DAYS)
    # The operator's own Global history, deliberately: that is where the
    # "Dashboard: ..." lines are written, whichever member is asking.
    memory = ContextBuilder.get_memory_for(memory_store=DEFAULT_MEMORY_STORE)
    entries = memory.read_history_entries(since=since)
    found: list[dict[str, Any]] = []
    for entry in reversed(entries or []):
        day = str(entry.get("date") or "")
        lines: list[dict[str, Any]] = []
        time_label = ""
        for raw in str(entry.get("content") or "").splitlines():
            line = raw.strip()
            if line.startswith("#### "):
                time_label = line[5:].strip()
            elif line.startswith(_DASHBOARD_LINE):
                lines.append({"date": day, "time": time_label, "line": line[:_MESSAGE_MAX]})
        found.extend(reversed(lines))
        if len(found) >= limit:
            break
    return found[: max(0, min(limit, DIAGNOSE_RECENT_MAX))]


#: Probe statuses, most severe first (``diagnose_probes`` sorts the same way).
_FINDING_RANK = {"problem": 0, "warn": 1, "unknown": 2, "ok": 3}

#: Words a diagnosis topic carries that name no setting ("why did my ... change").
_TOPIC_STOPWORDS = frozenset(
    "the and for but not you your our are was were has have had did does doing done "
    "why what when where which who how this that these those with from into onto "
    "about after before again just still can cant could would should will wont "
    "any all some its it's mine there their them then than also very much more "
    "now new old get got set setting settings change changed changes changing "
    "option options value values thing things work working broken stop stopped "
    "anymore suddenly someone something happen happened".split()
)


def _topic_tokens(topic: str) -> list[str]:
    """The meaningful, stemmed words of *topic*: lower-cased, split on anything
    that is not a letter or digit, stopwords and words under three letters dropped."""
    words = re.findall(r"[a-z0-9]+", topic.lower())
    out: list[str] = []
    for word in words:
        if len(word) < 3 or word in _TOPIC_STOPWORDS:
            continue
        stem = _stem(word)
        if stem not in out:
            out.append(stem)
    return out


def _token_hits(tokens: list[str], *texts: Any) -> int:
    """How many of *tokens* occur in any of *texts*, case-insensitively."""
    hay = " ".join(str(t) for t in texts if t).lower()
    return sum(1 for tok in tokens if tok in hay)


def _row_hits(tokens: list[str], row: dict[str, Any]) -> int:
    entry = _registry_entry(row["setting_id"]) if row.get("setting_id") else None
    extra = (_help_text(entry), entry.get("searchWords"), entry.get("tab")) if entry else ()
    return _token_hits(tokens, row["key"], row.get("setting_id"), row.get("label"), *extra)


def _finding_hits(tokens: list[str], item: dict[str, Any]) -> int:
    evidence = item.get("evidence")
    sid = evidence.get("setting_id") if isinstance(evidence, dict) else None
    entry = _registry_entry(sid) if isinstance(sid, str) else None
    label = entry.get("label") if entry else None
    return _token_hits(tokens, item.get("id"), item.get("summary"), sid, label)


def _ranked(items: list[dict[str, Any]], hits: Any) -> list[dict[str, Any]]:
    """The items with at least one token hit, most hits first (stable otherwise)."""
    scored = [(hits(item), i, item) for i, item in enumerate(items)]
    return [item for n, _i, item in sorted(scored, key=lambda s: (-s[0], s[1])) if n]


def diagnose_settings(
    topic: str = "", app: Any = None, *, include_history: bool = True
) -> dict[str, Any]:
    """``{findings, non_default, recent_changes, truncated[, topic_matched]}``.

    ``findings`` come from :mod:`kiro_crew.diagnose_probes`, problems first.
    *topic* keeps rows and ``ok`` findings that match any of its meaningful
    words; a non-``ok`` finding is always kept, and a topic that matches
    nothing returns the unfiltered result with ``topic_matched: false``. With
    ``include_history`` false Global memory history is not read. A
    credential-like setting reports only whether it is set; the JSON is cut to
    :data:`DIAGNOSE_OUTPUT_MAX` characters and ``truncated`` says so.
    """
    from kiro_crew.diagnose_probes import run_probes

    topic = (topic or "").strip()
    findings = run_probes(app, topic)
    rows = non_default_settings()
    changes = recent_dashboard_changes() if include_history else []
    result: dict[str, Any] = {
        "findings": findings,
        "non_default": rows,
        "recent_changes": changes,
        "truncated": False,
    }
    tokens = _topic_tokens(topic) if topic else []
    if topic:
        f_rows = _ranked(rows, lambda r: _row_hits(tokens, r))
        f_changes = _ranked(changes, lambda c: _token_hits(tokens, c["line"]))
        matched_findings = _ranked(findings, lambda f: _finding_hits(tokens, f))
        matched = bool(f_rows or f_changes or matched_findings)
        result["topic_matched"] = matched
        if matched:
            kept = {id(f) for f in matched_findings}
            others = [f for f in findings if id(f) not in kept and f.get("status") != "ok"]
            result["findings"] = sorted(
                matched_findings + others,
                key=lambda f: _FINDING_RANK.get(str(f.get("status")), 9),
            )
            result["non_default"] = f_rows
            result["recent_changes"] = f_changes
    while len(json.dumps(result, ensure_ascii=False, default=str)) > DIAGNOSE_OUTPUT_MAX:
        result["truncated"] = True
        if result["non_default"]:
            result["non_default"].pop()
        elif result["recent_changes"]:
            result["recent_changes"].pop()
        elif result["findings"]:
            result["findings"].pop()
        else:
            break
    return result


def setting_spec(path: str) -> dict[str, Any]:
    """The editable-config entry for *path*, as the settings route enforces it."""
    from kiro_crew.dashboard.handlers.core import _EDITABLE_CONFIG

    spec = _EDITABLE_CONFIG.get(path)
    if not spec:
        raise catalog.CardCatalogError(
            "setting_not_editable", f"'{path}' is not a dashboard setting"
        )
    _refuse_locked(path)
    return spec


def check_setting_value(spec: dict[str, Any], value: Any) -> None:
    """The same shape checks the settings route runs, so a card fails up front."""
    kind = spec.get("type")
    err = catalog.CardCatalogError
    if kind == "enum":
        allowed = list(spec["values_fn"]()) if "values_fn" in spec else spec.get("values", [])
        if value not in allowed:
            raise err("invalid_value", f"value must be one of {allowed}")
    elif kind == "bool":
        if not isinstance(value, bool):
            raise err("invalid_value", "value must be true or false")
    elif kind == "int" and spec.get("allow_auto") and value == "auto":
        pass  # as the settings route: an ``int | str`` field's one word
    elif kind in ("int", "float"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise err("invalid_value", "value must be a number")
        lo, hi = spec.get("min", 0), spec.get("max", 999999)
        # ``off_value`` turns the setting off and lies outside the range, as the route reads it.
        if "off_value" in spec and value == spec["off_value"]:
            return
        if value < lo or value > hi:
            off = f", or {spec['off_value']}" if "off_value" in spec else ""
            raise err("invalid_value", f"value must be between {lo} and {hi}{off}")
    elif kind == "str":
        if not isinstance(value, str) or len(value) > spec.get("max_len", 256):
            raise err("invalid_value", "value must be a short string")
        if "values" in spec and value not in spec["values"]:
            raise err("invalid_value", f"value must be one of {spec['values']}")
        pattern = spec.get("pattern")
        if pattern and not re.fullmatch(pattern, value):
            raise err("invalid_value", "value has an invalid format")
    elif kind == "str_list":
        from kiro_crew.dashboard.handlers.core import _str_list_problem

        problem = _str_list_problem(value, spec)
        if problem:
            raise err("invalid_value", f"value: {problem}")
    elif kind == "dict":
        # Every key, optional ones too: a card writes and restores a WHOLE
        # record, which the route stores as sent (the update popup's skip list
        # is merged only for a verdict that omits it).
        if not isinstance(value, dict) or set(value) != set(spec.get("keys", {})):
            raise err("invalid_value", "value must be a record with every declared key")
    elif kind == "normalized":
        # The route's own normalizer, so a value it would refuse never reaches
        # the user as a card (it raises ``ValueError`` naming the field).
        try:
            spec["normalize"](value)
        except ValueError as exc:
            raise err("invalid_value", str(exc)) from exc
