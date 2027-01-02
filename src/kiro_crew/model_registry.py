"""Canonical model registry — single source of truth for model translation.

Canonical keys (e.g. ``opus-4.8-1m``) are versioned+capability identifiers used
on the wire (frontend <-> API) and in persisted ``agent.cc_model``. This module
translates canonical -> per-provider id and looks up context windows. The same
data file (``model_registry.json``) is imported by the frontend so both sides
agree without an API round-trip.

Translation boundary: canonical->provider-id happens once, in
``KiroCrewConfig.acp_effective_model``; everything below uses provider ids.

Lookups are O(1): the immutable registry is indexed into precomputed dicts once
at import (canonical/alias/provider-id -> canonical key, canonical -> provider
id, canonical -> window), so the per-session / per-token-record hot paths never
linear-scan.

Unknown-handling contract: translation is identity-preserving for values the
registry does not list — ``to_provider_id`` and ``from_provider_id`` return an
unrecognized input UNCHANGED (we never rewrite an operator's explicit id).

Context windows: :func:`model_window` is the SINGLE authority every consumer
(frontend via ``/api/models``, the context/memory budget scaler, the ACP
backfill, the live meter) resolves through. Its fallback order is live
``usage_update.size`` > kiro ``--list-models`` cache (:func:`refresh_kiro_windows`,
persisted) > static registry ``window`` literal > ``[1m]`` heuristic > ``None``.
There is no silent 200k default: a genuinely-unknown window returns ``None``; the
budget scaler substitutes :data:`REFERENCE_WINDOW_TOKENS` (1M), so an unknown model is
never wrongly shrunk, and ``/api/models`` leaves that row's window out.
Auto-compaction is percentage-driven and does NOT read this — it must stay that way.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, TypeGuard

from kiro_crew.atomic_write import atomic_write

logger = logging.getLogger(__name__)

_REGISTRY_FILE = Path(__file__).resolve().parent / "model_registry.json"

# Product-side concrete model-id shape used by the lesson writer. The trusted
# workflow keeps its own literal copy so a PR cannot weaken the gate by changing
# product code; a test pins the two spellings against silent drift.
MODEL_ID_LITERAL_PATTERN = (
    r"(claude-(opus|sonnet|haiku|fable)|"
    r"opus-[0-9]|sonnet-[0-9]|haiku-[0-9]|fable-[0-9]|gpt-[0-9])"
)

# The model ``kirocrew eval run --suite tasks`` pins every arm to unless
# ``--crew-model`` / ``--claude-model`` name another: one model, spelled as each
# harness names it, so the arms compare. A benchmark measures one stated model on
# purpose, so these are pins, not runtime defaults; an account without the model has
# its runs refused at start, which the runner records as VOID.
EVAL_CREW_MODEL = "claude-opus-5.5"
EVAL_CLAUDE_MODEL = "claude-opus-5-5"

# What a new Ask Kiro Crew chat runs on while ``agent.role_models.ask_panel`` is unset, by
# the owner's decision: a preference and no fallback. It is used only where the account's
# own list holds it, in that list's spelling, and the chat starts on the ordinary default
# everywhere else (docs/system-specs/common/model-selection.md, "The one shipped preference").
ASK_PANEL_MODEL = "claude-sonnet-5.6"

# Last-resort defaults, used only when model_registry.json did not load, so a
# corrupt registry cannot brick the claude_code provider. _FALLBACK_PROVIDER_IDS
# maps every claude_code canonical key and alias to its Bedrock provider id, so
# to_provider_id still rescues any persisted cc_model; otherwise a bare key like
# "sonnet-4.6-1m" reaches Bedrock as an invalid id (-32603 / 400). Mirror the
# registry's claude_code ids and aliases.
_FALLBACK_CANONICAL = "opus-4.8-1m"
_FALLBACK_PROVIDER_ID = "global.anthropic.claude-opus-4-8[1m]"
_FALLBACK_PROVIDER_IDS: dict[str, str] = {
    "fable-5-1m": "global.anthropic.claude-fable-5[1m]",
    "fable": "global.anthropic.claude-fable-5[1m]",
    "fable-5": "global.anthropic.claude-fable-5[1m]",
    "claude-fable-5": "global.anthropic.claude-fable-5[1m]",
    "opus-4.8-1m": "global.anthropic.claude-opus-4-8[1m]",
    "claude-opus-4.8": "global.anthropic.claude-opus-4-8[1m]",
    "claude-opus-4-8[1m]": "global.anthropic.claude-opus-4-8[1m]",
    "claude-opus-4.6": "global.anthropic.claude-opus-4-8[1m]",
    "claude-opus-4.6-1m": "global.anthropic.claude-opus-4-8[1m]",
    "opus-4.8": "global.anthropic.claude-opus-4-8",
    "claude-opus-4-8": "global.anthropic.claude-opus-4-8",
    "claude-opus-4.5": "global.anthropic.claude-opus-4-8",
    "opus-4.7-1m": "global.anthropic.claude-opus-4-7[1m]",
    "claude-opus-4.7": "global.anthropic.claude-opus-4-7[1m]",
    "claude-opus-4.7-1m": "global.anthropic.claude-opus-4-7[1m]",
    "claude-opus-4-7[1m]": "global.anthropic.claude-opus-4-7[1m]",
    "opus-5.5-1m": "global.anthropic.claude-opus-5-5[1m]",
    "opus": "global.anthropic.claude-opus-5-5[1m]",
    "claude-opus-5.5": "global.anthropic.claude-opus-5-5[1m]",
    "claude-opus-5-5": "global.anthropic.claude-opus-5-5[1m]",
    "claude-opus-5-5[1m]": "global.anthropic.claude-opus-5-5[1m]",
    "sonnet-5.5-1m": "global.anthropic.claude-sonnet-5-5[1m]",
    "sonnet": "global.anthropic.claude-sonnet-5-5[1m]",
    "claude-sonnet-5.5": "global.anthropic.claude-sonnet-5-5[1m]",
    "claude-sonnet-5-5": "global.anthropic.claude-sonnet-5-5[1m]",
    "claude-sonnet-5-5[1m]": "global.anthropic.claude-sonnet-5-5[1m]",
    "opus-5.6-1m": "global.anthropic.claude-opus-5-6[1m]",
    "claude-opus-5.6": "global.anthropic.claude-opus-5-6[1m]",
    "claude-opus-5-6": "global.anthropic.claude-opus-5-6[1m]",
    "claude-opus-5-6[1m]": "global.anthropic.claude-opus-5-6[1m]",
    "sonnet-5.6-1m": "global.anthropic.claude-sonnet-5-6[1m]",
    "claude-sonnet-5.6": "global.anthropic.claude-sonnet-5-6[1m]",
    "claude-sonnet-5-6": "global.anthropic.claude-sonnet-5-6[1m]",
    "claude-sonnet-5-6[1m]": "global.anthropic.claude-sonnet-5-6[1m]",
    "haiku-5.5-1m": "global.anthropic.claude-haiku-5-5[1m]",
    "haiku": "global.anthropic.claude-haiku-5-5[1m]",
    "claude-haiku-5.5": "global.anthropic.claude-haiku-5-5[1m]",
    "claude-haiku-5-5": "global.anthropic.claude-haiku-5-5[1m]",
    "claude-haiku-5-5[1m]": "global.anthropic.claude-haiku-5-5[1m]",
    "fable-5.1-1m": "global.anthropic.claude-fable-5-1[1m]",
    "claude-fable-5.1": "global.anthropic.claude-fable-5-1[1m]",
    "claude-fable-5-1": "global.anthropic.claude-fable-5-1[1m]",
    "claude-fable-5-1[1m]": "global.anthropic.claude-fable-5-1[1m]",
    "sonnet-4.6-1m": "global.anthropic.claude-sonnet-4-6[1m]",
    "claude-sonnet-4.6": "global.anthropic.claude-sonnet-4-6[1m]",
    "claude-sonnet-4.6-1m": "global.anthropic.claude-sonnet-4-6[1m]",
    "claude-sonnet-4-6[1m]": "global.anthropic.claude-sonnet-4-6[1m]",
    "claude-sonnet-4.5": "global.anthropic.claude-sonnet-4-6[1m]",
    "claude-sonnet-4.5-1m": "global.anthropic.claude-sonnet-4-6[1m]",
    "claude-sonnet-4": "global.anthropic.claude-sonnet-4-6[1m]",
    "claude-haiku-4.5": "global.anthropic.claude-sonnet-4-6[1m]",
    "auto": "",
}

# Bare family aliases Claude Code resolves to its OWN current model. On the
# ``claude_code`` provider ``to_provider_id`` passes one through UNCHANGED, rather
# than folding it onto the registry's fixed versioned id (which goes stale on
# every model release), but only when the claude backend advertised that exact
# alias (``advertised_models``). An unadvertised ``haiku`` or ``fable`` takes the
# registry fold.
#
# ``claude_code`` only: on the ``acp`` (kiro) path these spellings are distinct
# models (see ``to_acp_id``), so an ``acp`` caller still folds. ``haiku`` is
# included so Claude Code serves its real Haiku rather than the registry's
# versioned Haiku 5.5 id, or the Sonnet fold for ``claude-haiku-4.5``.
CLAUDE_CODE_PASSTHROUGH_ALIASES: frozenset[str] = frozenset({"sonnet", "opus", "haiku", "fable"})

#: Bare aliases that always stay bare; ``resolve_wire_model_id`` picks the versioned
#: id from the asking session's own list.
SESSION_PICKED_ALIASES: frozenset[str] = frozenset({"opus", "sonnet"})

_REGISTRY: dict[str, dict[str, Any]] = {}
try:
    with open(_REGISTRY_FILE, encoding="utf-8") as _f:
        _REGISTRY = {k: v for k, v in json.load(_f).items() if not k.startswith("_")}
except (OSError, ValueError):  # pragma: no cover - corrupt registry
    logger.warning("Could not load model_registry.json; using fallback default", exc_info=True)


# ── Kiro-list window cache (the authoritative per-model window source) ────────
# ``model_registry.json`` is a hand-kept fallback that covers only Anthropic
# models and drifts from what kiro-cli serves. ``chat --list-models --format
# json`` reports each model's ``context_window_tokens``, the ground truth;
# ``refresh_kiro_windows`` stores those rows here (keyed by kiro model id /
# model_name) and ``model_window`` reads this before the registry. It is
# persisted so a cold start still has the last-known windows.
#
# Runtime state, not committed data. A corrupt or missing cache falls back to
# the registry and heuristic; it never breaks import or overrides a live
# ``usage_update.size``.
_KIRO_WINDOWS: dict[str, int] = {}

# Static windows for models the registry does not carry and kiro-cli does not
# advertise, chiefly fully-qualified provider ids and legacy Claude snapshots.
# Kept here so ``model_window`` is the one backend authority
# (``website/src/model_tokens.json`` is only the frontend's copy). Read after the
# registry and before the ``[1m]`` heuristic; keys match exactly first, then by
# longest substring.
_SUPPLEMENTARY_WINDOWS: dict[str, int] = {
    # Fully-qualified inference-profile + on-demand model ids.
    "anthropic.claude-sonnet-4-20250514-v1:0": 200_000,
    "anthropic.claude-sonnet-4-20250514": 200_000,
    "anthropic.claude-3-7-sonnet-20250219-v1:0": 200_000,
    "anthropic.claude-3-5-sonnet-20241022-v2:0": 200_000,
    "us.anthropic.claude-sonnet-4-20250514-v1:0": 200_000,
    "us.anthropic.claude-3-7-sonnet-20250219-v1:0": 200_000,
    "claude-sonnet-4-20250514": 200_000,
    "claude-3-7-sonnet-20250219": 200_000,
    "claude-3-5-sonnet-20241022": 200_000,
    "amazon.nova-pro-v1:0": 300_000,
    "amazon.nova-lite-v1:0": 300_000,
    # Sub-1M models kiro-cli serves that the registry lacks. The
    # refresh_kiro_windows cache overrides these, but it is seeded only once
    # /api/models runs; a headless start (Slack, cron) would otherwise fall back
    # to the 1M reference and over-assemble context. Values are kiro-cli's
    # `chat --list-models --format json` context_window_tokens.
    "deepseek-3.2": 164_000,
    "minimax-m2.5": 196_000,
    "minimax-m2.1": 196_000,
    "minimax-m3": 1_000_000,
    "minimax-m2.7": 204_800,
    "glm-5": 200_000,
    "gpt-5.6-sol": 272_000,
    "gpt-5.6-terra": 272_000,
    "gpt-5.6-luna": 272_000,
    "qwen3-coder-next": 256_000,
    # Legacy / not-currently-served kiro ids, kept as harmless static floors.
    "kimi-k2.5": 256_000,
    "glm-4.7": 200_000,
    "glm-4.7-flash": 128_000,
    "qwen3-coder-480b": 256_000,
}


def _sidecar_path(name: str) -> Path:
    """A data-home sidecar path, resolved WITHOUT creating the data home.

    Importing this module must not mutate the host (a test collector imports it
    before any isolation fixture runs), so this uses ``peek_data_home()``, which
    resolves the same home as ``config_dir()`` but never ``mkdir``s it.
    ``atomic_write`` creates the parent for the writers. The deferred import of
    the stdlib-only ``config.paths`` leaf avoids a cycle.
    """
    from kiro_crew.config.paths import peek_data_home

    return peek_data_home() / name


# Bounds for the two persisted caches of backend-authored model ids,
# ``_KIRO_WINDOWS`` and ``_ADVERTISED_MODELS``, so an oversized payload cannot
# grow memory and disk without limit. One pair of constants for both, applied
# where ids are retained (the refresh and the sidecar load). An over-long id is
# refused, not truncated: a truncated id names a different model, or none. Real
# catalogs are a few dozen rows of ids under sixty characters.
ADVERTISED_MODELS_MAX_IDS = 512
ADVERTISED_MODEL_ID_MAX_CHARS = 256


def _retainable_model_id(value: object) -> TypeGuard[str]:
    """Whether *value* is a model id the runtime caches may retain."""
    return (
        isinstance(value, str)
        and bool(value.strip())
        and len(value) <= ADVERTISED_MODEL_ID_MAX_CHARS
    )


def _admit_ids(values: Iterable[object], store: str) -> list[str]:
    """The ONE admission every store of backend-authored model ids goes through.

    Dedups preserving order, refuses an id over ``ADVERTISED_MODEL_ID_MAX_CHARS``
    (never truncates: a truncated id names a different model, or none), stops
    admitting at ``ADVERTISED_MODELS_MAX_IDS`` distinct ids, and says the
    overflow ONCE per call with the store's name -- a shortened list otherwise
    reads exactly like a population that never named those ids. Non-string
    and blank entries are malformed, not refused, and are skipped silently.
    Used by the catalog refresh, the advertised refresh and both sidecar
    loaders, so no store admits what another refused.
    """
    admitted: list[str] = []
    seen: set[str] = set()
    refused = 0
    for value in values:
        if not _retainable_model_id(value):
            if isinstance(value, str) and value.strip():
                refused += 1
            continue
        if value in seen:
            continue
        if len(admitted) >= ADVERTISED_MODELS_MAX_IDS:
            refused += 1
            continue
        seen.add(value)
        admitted.append(value)
    if refused:
        logger.warning(
            "%s refused %d model id(s): over %d ids or over %d chars",
            store,
            refused,
            ADVERTISED_MODELS_MAX_IDS,
            ADVERTISED_MODEL_ID_MAX_CHARS,
        )
    return admitted


# A display label is advisory text, not an id, so it gets its own generous bound
# rather than the id-char limit: a backend's model description can be a sentence.
# Over-long text is TRUNCATED (unlike an id, where truncation would name a
# different model) because a clipped label is still a correct, if shorter, label.
ADVERTISED_LABEL_MAX_CHARS = 400


def _admit_label_rows(rows: object, kept_ids: Sequence[str]) -> dict[str, dict[str, str]]:
    """Admit ``{id: {"name", "description"}}`` label rows for already-kept ids.

    Labels are advisory: they decorate the id list the picker already trusts, so
    this keeps a label ONLY for an id that passed :func:`_admit_ids` (``kept_ids``)
    and silently drops anything else -- a label for a refused/unknown id, or a
    non-dict row. Each field is coerced to ``str`` and clamped to
    ``ADVERTISED_LABEL_MAX_CHARS``; an empty ``name`` AND empty ``description``
    yields no entry (nothing to show). Never raises.
    """
    if not isinstance(rows, dict):
        return {}
    kept = set(kept_ids)
    out: dict[str, dict[str, str]] = {}
    for model_id, row in rows.items():
        if model_id not in kept or not isinstance(row, dict):
            continue
        name = str(row.get("name", "") or "")[:ADVERTISED_LABEL_MAX_CHARS]
        description = str(row.get("description", "") or "")[:ADVERTISED_LABEL_MAX_CHARS]
        if not name and not description:
            continue
        out[model_id] = {"name": name, "description": description}
    return out


def _payload_labels(rows: Sequence[object]) -> dict[str, dict[str, object]]:
    """``{id: {"name", "description"}}`` from a raw ``availableModels`` payload."""
    raw: dict[str, dict[str, object]] = {}
    for row in rows:
        if isinstance(row, dict):
            model_id = row.get("modelId") or row.get("value") or ""
            if isinstance(model_id, str) and model_id.strip():
                raw[model_id] = {"name": row.get("name"), "description": row.get("description")}
    return raw


def _kiro_windows_cache_path() -> Path:
    """Path to the persisted kiro-window sidecar under the data home."""
    return _sidecar_path("model_windows.json")


def _load_kiro_windows() -> None:
    """Load the persisted kiro-window cache into ``_KIRO_WINDOWS`` (best-effort).

    Called once at import. A missing file is normal (first run); a corrupt file
    is logged and ignored (degrade to registry + heuristic), never raised. The
    same bounds as :func:`refresh_kiro_windows` apply: the sidecar is a persisted
    copy of the same population, and an oversized file must not re-admit what
    the refresh refused.
    """
    try:
        path = _kiro_windows_cache_path()
        if not path.is_file():
            return
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for mid in _admit_ids(data.keys(), "kiro window sidecar"):
                win = data[mid]
                if isinstance(win, int) and not isinstance(win, bool) and win > 0:
                    _KIRO_WINDOWS[mid] = win
    except (OSError, ValueError, TypeError):  # pragma: no cover - corrupt/absent cache
        logger.debug("kiro window cache unreadable; using registry fallback", exc_info=True)


_load_kiro_windows()


def admit_catalog_rows(rows: list[dict[str, Any]]) -> tuple[list[str], dict[str, int]]:
    """ONE bounded admission of a ``chat --list-models`` snapshot, for both caches.

    Returns ``(ids, windows)``: the ids the snapshot may retain -- each row's
    ``model_id`` and ``model_name`` (a stored pin and the picker use the name,
    the window authority is looked up by either), deduped in catalog order,
    at most ``ADVERTISED_MODELS_MAX_IDS`` distinct and each at most
    ``ADVERTISED_MODEL_ID_MAX_CHARS`` -- and the window for each admitted id
    whose row carries a valid ``context_window_tokens``. A row with no valid
    window is still an id (vocabulary does not depend on the window field).

    The admission answer is computed once and handed to BOTH stores by
    :func:`refresh_kiro_catalog`, so an id the count refuses gets no row in
    either: two stores admitting the same population independently is how one
    catalog splits into a model that is advertised but has no window. A
    malformed row is skipped, never fatal; an over-long id is refused, never
    truncated; the overflow is counted and said once per snapshot.
    """
    keys: list[object] = []
    row_windows: dict[str, int] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        raw = row.get("context_window_tokens")
        win: int | None = (
            raw if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0 else None
        )
        for key in (row.get("model_id"), row.get("model_name")):
            keys.append(key)
            if win is not None and isinstance(key, str):
                row_windows[key] = win
    ids = _admit_ids(keys, "kiro catalog")
    windows = {i: row_windows[i] for i in ids if i in row_windows}
    return ids, windows


def _replace_kiro_windows(windows: dict[str, int]) -> bool:
    """Make ``_KIRO_WINDOWS`` hold exactly *windows*; ``True`` when anything changed.

    The catalog is the ground truth for what kiro serves, so a snapshot REPLACES
    the cache: an id absent from the current catalog is evicted rather than kept
    forever, which is what keeps the store at the admission bound instead of
    growing across every catalog this install has ever seen. An empty snapshot
    is a no-op (a payload with no usable window must not wipe a good cache).
    Mutated in place, never rebound: readers hold the dict.
    """
    if not windows:
        return False
    if _KIRO_WINDOWS == windows:
        return False
    for stale in [k for k in _KIRO_WINDOWS if k not in windows]:
        del _KIRO_WINDOWS[stale]
    _KIRO_WINDOWS.update(windows)
    return True


def refresh_kiro_windows(rows: list[dict[str, Any]]) -> bool:
    """Ingest ``kiro-cli chat --list-models --format json`` rows into the window cache.

    Each row carries a structured ``context_window_tokens`` (the authoritative
    per-model window) keyed by ``model_id`` / ``model_name``. We index BOTH so a
    lookup by either spelling hits. Admission -- malformed rows, the id count and
    length bounds -- is :func:`admit_catalog_rows`; the snapshot then replaces
    the cache (see :func:`_replace_kiro_windows`).

    In-memory only, so it is safe on the event loop. Returns ``True`` when the
    cache changed; an async caller then offloads :func:`persist_kiro_windows` to
    an executor, and a sync caller may call it directly.
    """
    _ids, windows = admit_catalog_rows(rows)
    return _replace_kiro_windows(windows)


def refresh_kiro_catalog(rows: list[dict[str, Any]], namespace: str) -> tuple[bool, bool]:
    """Feed one ``--list-models`` snapshot to BOTH caches from ONE admission.

    Returns ``(windows_changed, advertised_changed)`` so the caller can offload
    :func:`persist_kiro_windows` / :func:`persist_advertised_models` for whichever
    store moved. *namespace* is the registry namespace the catalog's ids belong
    to (``acp`` for kiro/kas); the module does not import the backend table.

    The advertised bucket holds the admitted ids UNFILTERED: a deprecated or
    unentitled row is still a kiro id, and a vocabulary that omitted it would
    make a native pin read as foreign. Entitlement stays with the live
    ``session/new`` list downstream.
    """
    ids, windows = admit_catalog_rows(rows)
    windows_changed = _replace_kiro_windows(windows)
    advertised_changed = refresh_advertised_models(namespace, ids)
    _replace_catalog_rates(namespace, _catalog_rates(rows, ids))
    return windows_changed, advertised_changed


# Credit multiplier per model id (the ``rate_multiplier`` the picker's cost
# badge shows; Auto = 1.0), kept per registry namespace so a price is read back
# only for a session on that namespace, never for another harness whose ids fold
# onto these. In memory only and replaced by each snapshot: a stale price kept
# across a restart would route a turn on a price the account does not pay. A
# cold process has none, which readers treat as "price unknown".
_CATALOG_RATES: dict[str, dict[str, float]] = {}


def _priced(value: object) -> float | None:
    """*value* as a credit multiplier, or ``None`` when it is not a price.

    The same test the picker applies before it draws a badge: a finite number
    above zero. ``bool`` is refused, since ``True`` would read as a 1.0x price.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def _catalog_rates(rows: list[dict[str, Any]], ids: Sequence[str]) -> dict[str, float]:
    """The multiplier of every ADMITTED id whose row carries a price."""
    admitted = set(ids)
    rates: dict[str, float] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        rate = _priced(row.get("rate_multiplier"))
        if rate is None:
            continue
        for key in (row.get("model_id"), row.get("model_name")):
            if isinstance(key, str) and key in admitted:
                rates[key] = rate
    return rates


def _replace_catalog_rates(namespace: str, rates: dict[str, float]) -> None:
    """Make *namespace*'s prices exactly *rates*; an empty snapshot is a no-op."""
    if not rates:
        return
    _CATALOG_RATES[namespace] = dict(rates)


def rate_multiplier(model_id: str, namespace: str) -> float | None:
    """*model_id*'s credit multiplier in *namespace*'s last catalog, or ``None``.

    *namespace* is the registry namespace of the session asking
    (``agent_sdk.backends.model_registry_namespace``); a namespace no catalog was
    read for has no prices. Asked as written, then case-folded, then on the
    dot/dash fold the picker's ``normalizeModelKey`` applies, because a session
    advertises the spelling its own backend uses and the catalog may print another.
    """
    rates = _CATALOG_RATES.get(namespace)
    name = str(model_id or "").strip()
    if not rates or not name:
        return None
    for candidate in (name, name.lower()):
        found = rates.get(candidate)
        if found is not None:
            return found
    folded = name.lower().replace(".", "-")
    for key, rate in rates.items():
        if key.lower().replace(".", "-") == folded:
            return rate
    return None


def persist_kiro_windows() -> None:
    """Write the in-memory kiro-window cache to disk (best-effort, blocking I/O).

    Kept apart from :func:`refresh_kiro_windows` so an async caller can offload
    only this step. Written with :func:`kiro_crew.atomic_write.atomic_write`, no
    ``fsync`` and the umask default mode. A failure is logged, not raised: the
    in-memory cache is authoritative for this process.

    Runs on an executor thread while the event loop may mutate
    ``_KIRO_WINDOWS``, so it snapshots with ``dict(...)`` (a C-level copy that
    holds the GIL) before serializing, avoiding "dictionary changed size during
    iteration".
    """
    try:
        snapshot = dict(_KIRO_WINDOWS)  # atomic under the GIL; safe vs. concurrent mutation
        path = _kiro_windows_cache_path()
        atomic_write(path, json.dumps(snapshot))
    except OSError:  # pragma: no cover - disk full / perms
        logger.debug("Could not persist kiro window cache", exc_info=True)


# ── Provider advertised-model cache (the authoritative per-provider id list) ──
# A provider's own advertised model list is the ground truth, since the
# registry drifts. kiro-cli advertises via ``chat --list-models``;
# claude-agent-acp in its ``session/new`` response
# (``AcpClient._capture_available_models``). Consumers read this instead of the
# static ``available_models(provider)`` allowlist, chiefly the claude_code
# ``settings.local.json`` ``availableModels`` seed: seeding only the registry's
# ids collapses a served-but-unlisted model, e.g. a new Opus, to the base window.
#
# Runtime state. A corrupt or missing cache falls back to the registry
# allowlist and never breaks import.
_ADVERTISED_MODELS: dict[str, list[str]] = {}

# Native display labels a backend advertised for its ids, per namespace:
# ``{namespace: {model_id: {"name": str, "description": str}}}``. Kept beside
# ``_ADVERTISED_MODELS`` (a plain id list) so the cold picker path, with no live
# session, can show each model's own name and description across a harness
# switch or restart. Same fall-back-silently contract.
_ADVERTISED_META: dict[str, dict[str, dict[str, str]]] = {}

# Per namespace, a ``session/new`` list that dropped a cached id and is waiting
# for the same list to be read again before it may shrink the cache (see
# ``confirm_shrink`` on :func:`refresh_advertised_models`). In memory only, so
# a restart never inherits a half-confirmed shrink.
_PENDING_ADVERTISED_SHRINK: dict[str, list[str]] = {}

# Reserved top-level sidecar key under which the label block is persisted. A
# namespace can never collide with it: ``model_id_namespace`` values are plain
# identifiers, and the loader skips this key so an old reader (which treats every
# top-level key as ``namespace -> [ids]``) and a key named here never meet.
_ADVERTISED_META_SIDECAR_KEY = "__labels__"

# Inference-profile prefixes stripped when folding an advertised provider id to
# a comparison key. Longest-first so ``global.anthropic.`` wins over a bare
# ``anthropic.`` that is a suffix of it.
_PROVIDER_ID_PREFIXES: tuple[str, ...] = (
    "global.anthropic.",
    "us.anthropic.",
    "eu.anthropic.",
    "apac.anthropic.",
    "anthropic.",
)


def _advertised_models_cache_path() -> Path:
    """Path to the persisted advertised-model sidecar under the data home."""
    return _sidecar_path("provider_models.json")


def _load_advertised_models() -> None:
    """Load the persisted advertised-model cache into ``_ADVERTISED_MODELS``.

    Called once at import. A missing file is normal (first run); a corrupt file
    is logged and ignored (degrade to the registry allowlist), never raised.
    """
    try:
        path = _advertised_models_cache_path()
        if not path.is_file():
            return
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            meta_block = data.get(_ADVERTISED_META_SIDECAR_KEY)
            for provider, ids in data.items():
                # The reserved label block is not a namespace; hydrate it below.
                if provider == _ADVERTISED_META_SIDECAR_KEY:
                    continue
                if isinstance(provider, str) and isinstance(ids, list):
                    # Same admission as the refresh: the sidecar is a persisted
                    # copy of the same population, and an oversized file must
                    # not re-admit what the refresh refused.
                    clean = _admit_ids(ids, f"advertised-model sidecar for {provider}")
                    if clean:
                        _ADVERTISED_MODELS[provider] = clean
            # Labels are advisory: load only for ids that survived admission, and
            # tolerate any shape (a legacy sidecar has no block at all). A bad
            # block never blocks the id list the picker falls back to.
            if isinstance(meta_block, dict):
                for provider, rows in meta_block.items():
                    if not isinstance(provider, str) or not isinstance(rows, dict):
                        continue
                    kept = _ADVERTISED_MODELS.get(provider, ())
                    labels = _admit_label_rows(rows, kept)
                    if labels:
                        _ADVERTISED_META[provider] = labels
    except (OSError, ValueError, TypeError):  # pragma: no cover - corrupt/absent cache
        logger.debug("advertised-model cache unreadable; using registry allowlist", exc_info=True)


_load_advertised_models()


def refresh_advertised_models(
    provider: str,
    ids: Sequence[str],
    rows: Sequence[object] | None = None,
    *,
    confirm_shrink: bool = False,
) -> bool:
    """Ingest a provider's advertised model ids into the cache.

    In-memory only, so it is safe on the event loop. Returns ``True`` when the
    cache changed; an async caller then offloads
    :func:`persist_advertised_models` to an executor.

    An empty ``ids`` is a no-op returning ``False``: a backend that advertised
    nothing must not wipe a good cached list. The stored list is deduped in order.

    ``rows`` is the optional ``availableModels`` payload
    (``[{"modelId", "name", "description"}, ...]``). When given, each kept id's
    label goes into ``_ADVERTISED_META`` for the cold picker path; when omitted,
    labels are left alone. A label change alone also returns ``True``.

    Ids are admitted by :func:`_admit_ids`, the same bounds the catalog refresh
    uses; an id past either bound is refused and gets no entry anywhere.

    ``confirm_shrink=True`` is for an entitlement-filtered ``session/new`` list,
    which a session born while an entitlement lookup races a token refresh can
    answer with a degraded subset. Such a list that drops a cached id is held,
    not applied: the cache keeps every id it had and gains only the list's
    additions. Reading the same list again confirms it and replaces the cache,
    so a real entitlement downgrade still narrows it, one session later. The
    default keeps plain replace for an unfiltered catalog such as kiro's
    ``--list-models``.
    """
    clean = _admit_ids(ids, f"advertised-model cache for {provider}")
    if not clean:
        return False
    held = False
    if confirm_shrink:
        cached = _ADVERTISED_MODELS.get(provider) or []
        dropped = set(cached) - set(clean)
        held = bool(dropped) and _PENDING_ADVERTISED_SHRINK.get(provider) != clean
        if held:
            _PENDING_ADVERTISED_SHRINK[provider] = clean
            logger.info(
                "advertised-model cache for %s: holding a list that drops %d cached id(s) "
                "until a second read confirms it",
                provider,
                len(dropped),
            )
            clean = _admit_ids([*cached, *clean], f"advertised-model cache for {provider}")
        else:
            _PENDING_ADVERTISED_SHRINK.pop(provider, None)
    changed = False
    if _ADVERTISED_MODELS.get(provider) != clean:
        _ADVERTISED_MODELS[provider] = clean
        changed = True
    if rows is not None:
        # Labels are admitted against the ids that survived above.
        labels = _admit_label_rows(_payload_labels(rows), clean)
        if held:
            # A held id keeps the label it had: this read carries no row for it.
            labels = {**_admit_label_rows(_ADVERTISED_META.get(provider) or {}, clean), **labels}
        if (_ADVERTISED_META.get(provider) or {}) != labels:
            if labels:
                _ADVERTISED_META[provider] = labels
            else:
                _ADVERTISED_META.pop(provider, None)
            changed = True
    return changed


#: Told, on the event loop, after a per-chat session's capture changed the cache, so a
#: picker that already holds a list reads again (the dashboard registers its
#: ``models_changed`` broadcast). A harness with no shared runtime has no cold probe,
#: and a session whose start is refused sends no ``spawned`` frame either.
_advertised_models_changed: Callable[[], None] | None = None


def on_advertised_models_changed(listener: Callable[[], None] | None) -> None:
    """Register the one consumer told when a session changed the cache; ``None`` unregisters."""
    global _advertised_models_changed
    _advertised_models_changed = listener


def notify_advertised_models_changed() -> None:
    """Tell the registered consumer the cache changed. Never raises."""
    listener = _advertised_models_changed
    if listener is None:
        return
    try:
        listener()
    except Exception:  # noqa: BLE001 - a consumer's failure does not undo the capture
        logger.debug("advertised-models listener failed", exc_info=True)


def persist_advertised_models() -> None:
    """Write the in-memory advertised-model cache to disk (best-effort, blocking).

    Same contract as :func:`persist_kiro_windows`: atomic write, failures
    logged, and a ``dict(...)`` snapshot so a concurrent refresh cannot change
    the dict mid-serialize.
    """
    try:
        snapshot: dict[str, object] = {p: list(v) for p, v in dict(_ADVERTISED_MODELS).items()}
        # Labels go under a reserved key the loader skips, so a reader that
        # treats every top-level key as ``namespace -> [ids]`` never trips on it.
        meta = {
            p: {mid: dict(lbl) for mid, lbl in rows.items()}
            for p, rows in dict(_ADVERTISED_META).items()
            if rows
        }
        if meta:
            snapshot[_ADVERTISED_META_SIDECAR_KEY] = meta
        path = _advertised_models_cache_path()
        atomic_write(path, json.dumps(snapshot))
    except OSError:  # pragma: no cover - disk full / perms
        logger.debug("Could not persist advertised-model cache", exc_info=True)


def advertised_models(provider: str) -> list[str]:
    """The provider ids ``provider`` last advertised, or ``[]`` on a cold cache."""
    return list(_ADVERTISED_MODELS.get(provider, ()))


def advertised_model_rows(provider: str) -> list[dict[str, str]]:
    """Advertised ids for ``provider`` as picker rows, carrying native labels.

    ``[{"model_name", "display_name", "description"}, ...]`` in cached id order.
    ``display_name`` is the backend's persisted ``name``, else the id, so the
    cold picker path shows the labels a live session would. Entitlement checks
    use the id-only :func:`advertised_models`.
    """
    return _picker_rows(_ADVERTISED_MODELS.get(provider, ()), _ADVERTISED_META.get(provider, {}))


def _picker_rows(ids: Iterable[str], labels: dict[str, dict[str, str]]) -> list[dict[str, str]]:
    """``[{"model_name", "display_name", "description"}]``; the id stands in for a missing name."""
    return [
        {
            "model_name": mid,
            "display_name": labels.get(mid, {}).get("name", "") or mid,
            "description": labels.get(mid, {}).get("description", ""),
        }
        for mid in ids
    ]


def live_advertised_model_rows(advertised: Sequence[object]) -> list[dict[str, str]]:
    """Picker rows for a LIVE session's ``availableModels``, under the cache's bounds.

    Ids go through :func:`_admit_ids` and labels through :func:`_admit_label_rows`,
    the admission the cache is filled through.
    """
    ids = [row.get("modelId") for row in advertised if isinstance(row, dict)]
    kept = _admit_ids(ids, "live advertised models")
    return _picker_rows(kept, _admit_label_rows(_payload_labels(advertised), kept))


def _normalize_advertised_key(provider_id: str) -> str:
    """Reduce a provider id to a spelling-agnostic comparison key.

    Strips a leading inference-profile prefix and a trailing ``[1m]`` / ``-1m``
    window marker, unifies ``.``/``-`` separators, and lowercases — so the
    versioned id a backend advertises (``global.anthropic.claude-opus-5[1m]``)
    and the bare id a caller may hold (``claude-opus-5``) fold to the same key
    (``claude-opus-5``). Used only to match a stored id against the advertised
    set; never persisted or sent on the wire.
    """
    s = provider_id.strip().lower()
    for pfx in _PROVIDER_ID_PREFIXES:
        if s.startswith(pfx):
            s = s[len(pfx) :]
            break
    s = s.replace("[1m]", "")
    s = re.sub(r"[-.]1m$", "", s)
    s = s.replace(".", "-")
    return s.strip("-")


def strip_provider_id_prefix(provider_id: str) -> str:
    """Peel ONE leading inference-profile prefix, returned in WIRE form.

    The wire-spelling counterpart of the prefix strip inside
    :func:`_normalize_advertised_key`: when a prefixed id
    (``global.anthropic.claude-opus-4-8[1m]``) is rejected by an adapter whose
    accepted set carries the bare spelling, the retry candidate is this
    function's output (``claude-opus-4-8[1m]``). Unchanged when no known
    prefix matches.
    """
    s = provider_id.strip()
    for pfx in _PROVIDER_ID_PREFIXES:
        if s.lower().startswith(pfx):
            return s[len(pfx) :]
    return s


_EFFORT_SUFFIX_RE = re.compile(r"^(?P<base>[^\[\]]+?)\[(?P<suffix>[^\[\]]+)\]$")
# A bracket suffix naming a CONTEXT WINDOW (``[1m]``, ``[200k]``), not an effort.
_WINDOW_SUFFIX_RE = re.compile(r"^\d+[mk]?$", re.IGNORECASE)


def split_effort_suffix(model_id: str) -> tuple[str, str]:
    """Split a ``<model>[<effort>]`` id into ``(model, effort)``.

    codex-acp advertises its ``models.availableModels`` as one entry per
    model x reasoning effort, spelled ``gpt-6-astra[max]`` -- the shape its
    legacy ``session/set_model`` accepts. Its ``model`` config option, the
    channel Crew switches models on, accepts only the bare ``gpt-6-astra`` and
    takes the effort through a separate ``reasoning_effort`` option. This is the
    seam between the two spellings.

    Returns ``(model_id, "")`` when there is nothing to split: no bracket
    suffix, or a suffix that names a context WINDOW (``[1m]``) rather than an
    effort -- that one is part of the model id claude-agent-acp serves and must
    reach the wire intact.
    """
    m = _EFFORT_SUFFIX_RE.match(model_id.strip())
    if not m:
        return model_id, ""
    suffix = m.group("suffix").strip()
    if not suffix or _WINDOW_SUFFIX_RE.match(suffix):
        return model_id, ""
    return m.group("base"), suffix


def _is_1m_id(model_id: str) -> bool:
    """True if ``model_id`` names a 1M-window variant (``[1m]`` suffix or a
    standalone ``1m`` token)."""
    low = model_id.lower()
    return "[1m]" in low or _has_1m_token(low)


def _dedup_window_siblings(ids: Sequence[str]) -> list[str]:
    """Drop a base-window id when a 1M-window sibling with the same base is present.

    claude-agent-acp reads ``[1m]`` as a window modifier on one base model and
    dedups ``availableModels`` by base name, so seeding both
    ``global.anthropic.claude-opus-4-8[1m]`` and its 200K sibling lets it serve
    200K for an Opus 4.8 pick. When two ids share a normalized base key, keep
    only the 1M one; otherwise keep order and drop exact duplicates.
    """
    has_1m = {_normalize_advertised_key(m) for m in ids if _is_1m_id(m)}
    out: list[str] = []
    seen: set[str] = set()
    for mid in ids:
        key = _normalize_advertised_key(mid)
        if key and not _is_1m_id(mid) and key in has_1m:
            continue  # a 1M sibling supersedes this base-window spelling
        if mid in seen:
            continue
        seen.add(mid)
        out.append(mid)
    return out


def seed_available_models(provider: str) -> list[str]:
    """The ``availableModels`` allowlist to seed for ``provider``.

    Provider-advertised ONLY: the ids ``provider`` served on a real
    ``session/new`` (cached by :func:`refresh_advertised_models`). A cold cache
    returns ``[]``, which callers read as "seed no allowlist", NOT as "fall back
    to the static registry".

    A registry fallback would be harmful: the adapter unions ``availableModels``
    across every settings source, so a served model the registry never listed
    would contribute no ``[1m]`` id and the pick would resolve to 200K. Seeding
    nothing leaves the adapter its own list, which already has the right ids.

    The result goes through :func:`_dedup_window_siblings`, since a backend can
    advertise both a base-window id and its 1M sibling.
    """
    return _dedup_window_siblings(advertised_models(provider))


def resolve_wire_model_id(
    model_id: str, provider: str, *, advertised: Sequence[str] | None = None
) -> str:
    """Fold a stored provider-model id onto the spelling ``provider`` advertised.

    An id the registry does not carry passes through :func:`to_provider_id` bare,
    and sent as-is it can collapse to the base window because it never matches
    the versioned id in the seeded ``availableModels``. When the provider
    advertised a matching id, this returns that one so wire and seed agree.

    Returns ``model_id`` UNCHANGED when it is empty or ``auto``, the cache is
    cold, it is already advertised, or no advertised id shares its normalized
    key: it only tightens a bare id onto a served one. Among several matches a
    1M variant wins.

    The key compare only bridges spelling, so it cannot fold the dotted
    ``global.anthropic.claude-fable-5[1m]`` onto an adapter that advertises the
    bare family alias ``fable`` instead: the two share no normalized key. When it
    misses, an advertised id that is a VERSION-LESS alias of ``model_id``'s own
    registry entry is accepted. Versioned aliases are excluded on purpose: an
    entry also lists substitution aliases (``claude-haiku-4.5`` under Sonnet,
    because the claude backend serves no Haiku), and folding onto one of those
    would send a different model the provider really does serve. On ``claude_code``
    an unmatched bare ``opus`` / ``sonnet`` takes the newest advertised id of its
    family.

    A non-empty *advertised*, the asking session's own list, keeps an id it
    spells and replaces the shared cache for a bare ``opus`` / ``sonnet``. When
    the shared cache is warm it also replaces it for an id the session lists in
    another prefix spelling, so the cache's bare ``opus`` cannot absorb it.
    """
    if not model_id or model_id == "auto":
        return model_id
    if advertised and model_id in advertised:
        return model_id
    want = _normalize_advertised_key(model_id)
    adv = advertised_models(provider)
    if advertised and (
        model_id in SESSION_PICKED_ALIASES
        or (adv and want in {_normalize_advertised_key(a) for a in advertised})
    ):
        adv = list(advertised)
    if not adv or model_id in adv or not want:
        return model_id
    matches = [a for a in adv if _normalize_advertised_key(a) == want]
    if not matches:
        matches = _family_alias_matches(model_id, provider, adv)
    if not matches and provider == "claude_code":
        return _newest_advertised(model_id, adv) or model_id
    if not matches:
        return model_id
    return preferred_advertised_spelling(_with_1m_spellings(model_id, matches, adv))


def _with_1m_spellings(model_id: str, matches: Sequence[str], adv: Sequence[str]) -> list[str]:
    """*matches* plus each one's advertised ``[1m]`` spelling, for a 1M pin.

    A bare family alias (``sonnet``) and its ``sonnet[1m]`` share no normalized
    key with a dotted 1M pin, so only the bare one matches; offering the 1M one
    lets :func:`preferred_advertised_spelling` pick it, the id the seed keeps.
    A key-compare match already holds its ``[1m]`` sibling (the key folds the
    window marker), so only the family-alias fallback gains an id here. A 1M
    pin carries the window marker or has a 1M served window
    (:func:`_registry_window`, so a 200K substitution alias stays 200K).
    """
    if not (_is_1m_id(model_id) or (_registry_window(model_id) or 0) >= 1_000_000):
        return list(matches)
    by_lower = {a.lower(): a for a in adv}
    extra = [by_lower[f"{m.lower()}[1m]"] for m in matches if f"{m.lower()}[1m]" in by_lower]
    return [*matches, *extra]


def _family_alias_matches(model_id: str, provider: str, adv: Sequence[str]) -> list[str]:
    """Advertised ids that are a version-less alias of ``model_id``'s registry entry."""
    key = _resolve_canonical(model_id, provider)
    if key is None:
        return []
    entry = _REGISTRY[key]
    aliases = [*entry.get("aliases", []), *entry.get("claude_code_aliases", [])]
    family = {alias.lower() for alias in aliases if not any(ch.isdigit() for ch in alias)}
    return [a for a in adv if a.lower() in family]


def preferred_advertised_spelling(matches: Sequence[str]) -> str:
    """The one advertised spelling to send when several fold to one model.

    A 1M-window variant wins over a base one, then the shortest spelling.
    :func:`resolve_wire_model_id` and
    :func:`kiro_crew.acp.client.resolve_pin_spelling` share it so the wire and
    the display never pick different spellings for one pin. ``""`` when
    *matches* is empty.
    """
    ordered = sorted(matches, key=lambda a: (0 if _is_1m_id(a) else 1, len(a)))
    return ordered[0] if ordered else ""


_OPUS_SONNET_VERSION = re.compile(r"claude-(opus|sonnet)-(\d+)(?:-(\d{1,2}))?(?:[-@]|$)")


def _newest_advertised(alias: str, advertised: Sequence[str]) -> str:
    """Newest advertised id of the opus/sonnet *alias*; a trailing date is no minor."""
    by_version: dict[tuple[int, int], list[str]] = {}
    for adv in advertised:
        m = _OPUS_SONNET_VERSION.match(_normalize_advertised_key(adv))
        if m and m[1] == alias:
            by_version.setdefault((int(m[2]), int(m[3] or 0)), []).append(adv)
    return preferred_advertised_spelling(by_version[max(by_version)]) if by_version else ""


# ── Precomputed indices (built once; the registry is immutable after import) ──
# canonical key / alias / per-provider id  ->  canonical key, keyed by provider.
_CANONICAL_INDEX: dict[str, dict[str, str]] = {}
# The same index keyed by the LOWERCASED spelling, for the one lookup that must
# match a hand-typed id case-insensitively (:func:`registered_model_key`). Kept
# separate so the exact-spelling index and its consumers are unchanged.
_CANONICAL_INDEX_FOLDED: dict[str, dict[str, str]] = {}
# canonical key -> default flag, for cheap default resolution per provider.
_DEFAULTS: dict[str, str] = {}


def _build_indices() -> None:
    """(Re)build the lookup indices from ``_REGISTRY``. Idempotent."""
    _CANONICAL_INDEX.clear()
    _CANONICAL_INDEX_FOLDED.clear()
    _DEFAULTS.clear()
    for key, entry in _REGISTRY.items():
        for alias in entry.get("claude_code_aliases", []):
            _CANONICAL_INDEX.setdefault("claude_code", {}).setdefault(alias, key)
    for key, entry in _REGISTRY.items():
        for provider, pid in entry.get("providers", {}).items():
            canonical_of = _CANONICAL_INDEX.setdefault(provider, {})
            canonical_of[key] = key
            if pid:
                canonical_of[pid] = key
            for alias in entry.get("aliases", []):
                canonical_of.setdefault(alias, key)
            if entry.get("default"):
                _DEFAULTS.setdefault(provider, key)
    for provider, idx in _CANONICAL_INDEX.items():
        folded = _CANONICAL_INDEX_FOLDED.setdefault(provider, {})
        for spelling, key in idx.items():
            folded.setdefault(spelling.lower(), key)


_build_indices()


def _resolve_canonical(canonical_or_id: str, provider: str) -> str | None:
    """Resolve a canonical key, alias, or provider id to its canonical key.

    Returns None if the value matches nothing in the registry for ``provider``.
    """
    return _CANONICAL_INDEX.get(provider, {}).get(canonical_or_id)


def registered_model_key(model_id: str) -> str | None:
    """The canonical key *model_id* names in ANY namespace's static index, or ``None``.

    The effort suffix is a per-request dial, not identity, so it is split off
    first, and the lookup is case-insensitive: a hand-typed ``CLAUDE-OPUS-4-8``
    is the same registered model as ``claude-opus-4-8``, and reading it as
    unknown would let the distinct-model guard wave it through. An id the
    shipped registry does not carry -- a model newer than the file, a harness
    the file never lists -- answers ``None``, which callers must read as
    "unknown", never as "different".
    """
    stripped = model_id.strip().lower()
    if not stripped:
        return None
    base, _effort = split_effort_suffix(stripped)
    for namespace in sorted(_CANONICAL_INDEX_FOLDED):
        folded = _CANONICAL_INDEX_FOLDED[namespace]
        key = folded.get(stripped) or folded.get(base)
        if key is not None:
            return key
    return None


def lacks_acp_id(model_id: str) -> bool:
    """True when *model_id* names a registered row other than ``auto`` with no kiro-cli id."""
    key = registered_model_key(model_id)
    return key is not None and key != "auto" and not _REGISTRY[key].get("providers", {}).get("acp")


def same_registered_model(a: str, b: str) -> bool:
    """False only when the registry knows BOTH ids and says they are different models.

    :func:`catalog_key` folds the window marker, so ``claude-opus-4-8`` (200K)
    and ``claude-opus-4.8`` (the 1M model, in kiro's spelling) share a key
    although the registry lists them as two canonical models. A spelling fold
    that let one stand in for the other would send a pin's neighbour with a
    different context window. Two ids the registry cannot both place are not
    known to differ, and the fold keeps its answer for them.
    """
    ka = registered_model_key(a)
    kb = registered_model_key(b)
    return ka is None or kb is None or ka == kb


#: Digests of the ``(value, provider)`` pairs whose pass-through :func:`to_provider_id`
#: has logged in this process. Every config load translates the same configured ids
#: again, so the DEBUG line names each pair once. Request handlers pass ids too, so an
#: entry is a 16-byte digest whatever the id's length, and the count is bounded: when
#: full the memory is cleared, which costs at most one repeat of a line that is still
#: true. A race between two threads costs at most one duplicate line.
_PASSTHROUGH_LOGGED_MAX = 256
_passthrough_logged: set[bytes] = set()


def to_provider_id(canonical_or_id: str, provider: str) -> str:
    """Translate a canonical key (or alias / known provider id) to a provider id.

    - Known canonical key or alias -> its provider id (``""`` for ``auto``).
    - A value already equal to a registry provider id -> itself.
    - A kiro dotted id (e.g. ``claude-opus-4.6``) listed in an entry's
      ``aliases`` -> that entry's provider id.
    - ``""`` -> ``""`` (means "no override / let the backend pick").
    - Any OTHER unrecognized value (a real-but-unregistered Bedrock id, e.g. a
      regional ``us.anthropic.…`` profile or a future model) -> passed through
      UNCHANGED, so an operator's explicit id is never rewritten to the default.
      The factory resolves the unset case first, so "" here means an explicit Auto.
    """
    if canonical_or_id == "":
        return ""
    # Bare aliases stay bare on claude_code; see ``CLAUDE_CODE_PASSTHROUGH_ALIASES``.
    if provider == "claude_code" and (
        canonical_or_id in SESSION_PICKED_ALIASES
        or (
            canonical_or_id in CLAUDE_CODE_PASSTHROUGH_ALIASES
            and canonical_or_id in advertised_models("claude_code")
        )
    ):
        return canonical_or_id
    key = _resolve_canonical(canonical_or_id, provider)
    if key is not None:
        return _REGISTRY[key].get("providers", {}).get(provider, "")
    # Reached with a claude_code key only when the registry failed to load: the
    # fallback table rescues it, so Bedrock never gets a bare key (-32603/400).
    if provider == "claude_code":
        rescued = _FALLBACK_PROVIDER_IDS.get(canonical_or_id)
        if rescued is not None:
            return rescued
    # Unrecognized: pass through unchanged rather than clobbering an explicit
    # choice. Log once per (value, provider) so an unexpected value is still
    # diagnosable without repeating on every config load. Remember a pair only
    # when the line is written, so turning DEBUG on later still shows it.
    if logger.isEnabledFor(logging.DEBUG):
        pair = f"{provider}\0{canonical_or_id}".encode("utf-8", "replace")
        seen = hashlib.sha256(pair).digest()[:16]
        if seen not in _passthrough_logged:
            if len(_passthrough_logged) >= _PASSTHROUGH_LOGGED_MAX:
                _passthrough_logged.clear()
            _passthrough_logged.add(seen)
            logger.debug(
                "Model %r not in registry for provider %s; passing through",
                canonical_or_id,
                provider,
            )
    return canonical_or_id


def from_provider_id(provider_id: str, provider: str) -> str:
    """Reverse lookup: provider id -> canonical key (``provider_id`` if unknown).

    ``""`` maps to ``""`` (NOT to the ``auto`` canonical key): an empty/unset
    provider id means "no model", not "Auto".
    """
    if provider_id == "":
        return ""
    key = _CANONICAL_INDEX.get(provider, {}).get(provider_id)
    return key if key is not None else provider_id


def to_acp_id(canonical_or_id: str) -> str:
    """Translate a value to a kiro-cli (``acp`` provider) model id.

    UNLIKE :func:`to_provider_id`, this resolves ONLY canonical registry keys
    (e.g. ``opus-4.8-1m`` -> ``claude-opus-4.8``, ``auto`` -> ``""``). Everything
    else — kiro-cli's own bare dotted ids AND the registry aliases that spell
    them (``claude-haiku-4.5``, ``claude-sonnet-4.5``, ``claude-sonnet-4``,
    ``claude-opus-4.6``, …) — is passed through UNCHANGED.

    Those aliases exist to fold claude-agent-acp's ids for dropdown dedup, and on
    claude_code ``to_provider_id`` downgrades them (``claude-haiku-4.5`` ->
    Sonnet). kiro-cli serves each as a distinct model, so resolving the alias
    here would run e.g. the Haiku-pinned ``kirocrew-knowledge`` agent on Sonnet.
    Only canonical keys, which kiro cannot parse, need translating.
    """
    if canonical_or_id == "":
        return ""
    # Only a top-level canonical key gets translated; an alias/native id/unknown
    # value is left as-is (kiro accepts its own ids verbatim).
    entry = _REGISTRY.get(canonical_or_id)
    if entry is not None:
        return entry.get("providers", {}).get("acp", "")
    return canonical_or_id


# The index that carries window sizes. A window belongs to the model, not the
# provider, and this is the one index model_registry.json fills; its ``aliases``
# already include every kiro-advertised spelling. Named for the registry key,
# not because windows are claude_code-only.
_WINDOW_INDEX = "claude_code"

# The reference/full window a caller should assume when the true window is
# genuinely unknown. Deliberately 1M (not 200k): the default deployment runs
# ``acp`` + ``auto`` on a 1M model, and treating unknown as the reference means
# the context-budget scaler never silently SHRINKS an unresolved model's budget.
REFERENCE_WINDOW_TOKENS = 1_000_000


def _has_1m_token(lowered: str) -> bool:
    """True if ``lowered`` contains a standalone ``1m`` token (not ``10m`` etc.)."""
    return re.search(r"(^|[^a-z0-9])1m([^a-z0-9]|$)", lowered) is not None


def _registry_window(canonical_or_id: str) -> int | None:
    """The static-registry window for an id, or None if the registry omits it.

    Resolves against the **acp** index first, then claude_code. kiro serves
    ``claude-haiku-4.5`` / ``claude-sonnet-4.5`` / ``claude-sonnet-4`` at 200K,
    while the claude_code index folds them onto ``sonnet-4.6-1m`` (1M) for
    dropdown dedup; the window as served on the default acp provider wins.
    """
    for provider in ("acp", _WINDOW_INDEX):
        key = _resolve_canonical(canonical_or_id, provider)
        if key is not None:
            win = _REGISTRY[key].get("window")
            if isinstance(win, int) and win > 0:
                return int(win)
    return None


def _supplementary_window(model: str) -> int | None:
    """Window from the supplementary Bedrock/legacy map (exact, then longest
    substring — Bedrock ids embed the dotted model name), or None if absent."""
    if model in _SUPPLEMENTARY_WINDOWS:
        return _SUPPLEMENTARY_WINDOWS[model]
    # Longest key first, so a specific id wins over a shorter embedded match.
    for key in sorted(_SUPPLEMENTARY_WINDOWS, key=len, reverse=True):
        if key in model:
            return _SUPPLEMENTARY_WINDOWS[key]
    return None


# Windows an operator declared for exact model ids (``agent.model_context_tokens``): the
# one tier a person can set. The config appliers replace it whole, at boot and on reload.
_OPERATOR_WINDOWS: dict[str, int] = {}


def apply_operator_windows(windows: Mapping[str, int]) -> None:
    """Make *windows* the whole set of operator-declared served windows.

    Replaces, never merges, so an id the operator removed or renamed stops resolving at
    once. The set is copied and swapped in as one reference, so a reader on another thread
    sees the old set or the new one, never a half-built one.
    """
    global _OPERATOR_WINDOWS
    _OPERATOR_WINDOWS = dict(windows)


def model_window(canonical_or_id: str, *, live_tokens: int | None = None) -> int | None:
    """THE central model -> context-window resolver. Single source of truth.

    Fallback order (first hit wins), most-authoritative first:

    1. ``live_tokens`` — the served window from kiro's per-turn
       ``usage_update.size`` (or any live signal the caller already has). Wins
       over everything: it is what the backend is ACTUALLY billing against.
    2. Operator-declared window (``agent.model_context_tokens``, see
       :func:`apply_operator_windows`) — the window the operator says this exact id is
       SERVED with. It outranks the catalog and the registry because a served limit is
       narrower than the architecture maximum those advertise.
    3. Kiro-list cache — the structured ``context_window_tokens`` from
       ``kiro-cli chat --list-models`` (see :func:`refresh_kiro_windows`),
       keyed by the kiro model id/name. Correct for EVERY model kiro serves,
       including non-Anthropic (GPT 272k, DeepSeek 164k, Qwen 256k) and the
       sonnet/haiku ids the static registry folds onto a 1M canonical.
    4. Static registry — the hand-maintained ``window`` literal (Anthropic ids).
    5. Supplementary map — Bedrock/legacy ids (:data:`_SUPPLEMENTARY_WINDOWS`),
       exact then longest-substring.
    6. ``[1m]``/``-1m`` heuristic -> 1M (forward-compat for an unlisted 1M id).
    7. ``None`` — genuinely unknown. The budget scaler treats None as
       :data:`REFERENCE_WINDOW_TOKENS` (never a silent 200k), so an unknown
       model keeps the full budget rather than being wrongly shrunk.

    NOTE: there is intentionally no silent 200k default — that literal, which
    caused GPT/DeepSeek/etc. to under-report and the alias fold to over-report,
    is gone. A concrete 200k only ever comes from a source that really says 200k
    (an operator declaration, the kiro list, a registry entry, or a live usage_update).
    """
    if isinstance(live_tokens, int) and not isinstance(live_tokens, bool) and live_tokens > 0:
        return live_tokens
    declared = _OPERATOR_WINDOWS.get(canonical_or_id)
    if declared:
        return declared
    cached = _KIRO_WINDOWS.get(canonical_or_id)
    if cached:
        return cached
    reg = _registry_window(canonical_or_id)
    if reg is not None:
        return reg
    supp = _supplementary_window(canonical_or_id)
    if supp is not None:
        return supp
    lowered = canonical_or_id.lower()
    if "[1m]" in lowered or _has_1m_token(lowered):
        return 1_000_000
    return None


def window_source(canonical_or_id: str) -> str:
    """Diagnostic: which tier :func:`model_window` resolves ``id`` from.

    One of ``"operator"``, ``"kiro-list"``, ``"registry"``, ``"supplementary"``,
    ``"heuristic"``, ``"unknown"``. (The ``"live"`` tier is per-call via ``live_tokens`` and
    not reflected here.)
    """
    if _OPERATOR_WINDOWS.get(canonical_or_id):
        return "operator"
    if _KIRO_WINDOWS.get(canonical_or_id):
        return "kiro-list"
    if _registry_window(canonical_or_id) is not None:
        return "registry"
    if _supplementary_window(canonical_or_id) is not None:
        return "supplementary"
    lowered = canonical_or_id.lower()
    if "[1m]" in lowered or _has_1m_token(lowered):
        return "heuristic"
    return "unknown"


def window(canonical_or_id: str) -> int:
    """Back-compat shim: :func:`model_window` with the unknown case resolved to
    the 1M reference.

    Prefer :func:`model_window` in new code — it returns ``None`` for a genuinely
    unknown model so the caller can decide the fail-safe. This shim exists for
    callers that need a concrete int and are content with the reference default.
    It returns ``REFERENCE_WINDOW_TOKENS`` for unknown ids rather than a silent
    200k that would shrink unknown models' budgets.
    """
    return model_window(canonical_or_id) or REFERENCE_WINDOW_TOKENS


def has_known_window(canonical_or_id: str) -> bool:
    """True if the window for ``id`` comes from a real source (an operator
    declaration, the kiro list or the static registry) — NOT the ``[1m]`` heuristic or
    the unknown fallback.

    Lets the context-budget scaler tell a genuinely-known window apart from a
    guessed/unknown one so it never shrinks an unknown model's budget. Now also
    True for kiro-list-cached non-Anthropic models (GPT/DeepSeek/Qwen) and the
    supplementary fully-qualified/legacy id map, which is what lets the ACP
    backfill report the model's real window.
    """
    return (
        bool(_OPERATOR_WINDOWS.get(canonical_or_id))
        or bool(_KIRO_WINDOWS.get(canonical_or_id))
        or _registry_window(canonical_or_id) is not None
        or _supplementary_window(canonical_or_id) is not None
    )


def catalog_namespaces() -> frozenset[str]:
    """Every namespace that has a model catalog to answer questions about.

    The union of the STATIC index (the ``providers`` keys in
    ``model_registry.json``) and the RUNTIME advertised-model cache (one bucket
    per namespace, filled by :func:`refresh_advertised_models`). Both halves are
    needed: the static JSON carries only ``acp`` and ``claude_code``, so a
    harness whose ids the file never lists — codex, opencode, goose, pi,
    deepseek — is known ONLY through what it advertised on a past session.

    A namespace absent from both has nothing to say about any id, which is a
    different answer from "does not serve it" and callers must be able to tell
    the two apart.
    """
    return frozenset(_CANONICAL_INDEX) | frozenset(_ADVERTISED_MODELS)


def catalog_key(model_id: str) -> str:
    """One comparison key for a model id, for matching two catalogs' spellings.

    :func:`_normalize_advertised_key` already folds the inference-profile prefix
    and the window marker; this adds the EFFORT suffix, because effort is a
    per-request dial rather than part of the model's identity -- a catalog that
    advertises ``openai.gpt-5.6-sol[low]`` is advertising the same model a pin
    spells ``openai.gpt-5.6-sol[xhigh]``. Both sides of a comparison must be
    folded with this same function or the two spellings never meet; a normalizer
    applied to only one side is the shape of bug it exists to prevent.

    ``""`` for an empty id and for the ``auto`` sentinel: neither names a model.
    """
    s = model_id.strip()
    if not s or s == "auto":
        return ""
    base, _effort = split_effort_suffix(s)
    return _normalize_advertised_key(base or s)


def namespace_vocabulary(
    model_id: str,
    namespace: str,
    advertised: "Sequence[str] | None" = None,
) -> bool:
    """Whether *model_id* is one of *namespace*'s OWN model ids.

    A vocabulary answer is distinct from entitlement, and the distinction is
    load-bearing. "Is this id in my vocabulary" decides whether a pin was chosen
    for some OTHER harness. "Can this account run it" is entitlement, which
    ``acp.client.model_is_unusable`` owns. An advertised list answers the second
    directly and the first only positively: a list is what the account may run,
    so an id missing from it may be unentitled rather than foreign.

    So presence is taken from any source, while ABSENCE is never proof on its own:

    * *advertised* -- the ids this session's harness listed, freshest of the three;
    * the cross-session advertised cache for *namespace*;
    * the static index, but ONLY where the id is a genuine id of this namespace.

    The static clause round-trips through :func:`to_provider_id` on purpose. An
    entry can be an ALIAS that folds onto a different model: ``claude-haiku-4.5``
    resolves in the ``claude_code`` index, yet its provider id is Sonnet, because
    that backend serves no Haiku and the alias exists for dropdown dedup. Reading
    such an alias as vocabulary lets a pin survive into a silent substitution.
    An id the index does not resolve at all is not vocabulary either, which is
    what keeps one harness's ids out of another's answer.
    """
    wanted = catalog_key(model_id)
    if not wanted or not namespace:
        return False
    if advertised and any(catalog_key(a) == wanted for a in advertised):
        return True
    cached = _ADVERTISED_MODELS.get(namespace)
    if cached and any(catalog_key(a) == wanted for a in cached):
        return True
    stripped = model_id.strip()
    key = _resolve_canonical(stripped, namespace)
    # A canonical key belongs to its namespace. An alias resolves to a different
    # key, so it continues to the round-trip and cannot pass as vocabulary.
    if key == stripped:
        return True
    if key is None:
        base, _effort = split_effort_suffix(stripped)
        key = _resolve_canonical(base, namespace)
    if key is None:
        return False
    provider_id = _REGISTRY[key].get("providers", {}).get(namespace, "")
    return bool(provider_id) and catalog_key(provider_id) == wanted


def get_entry(canonical_key: str) -> dict[str, Any] | None:
    """Return the registry entry for a canonical key, or None if unknown.

    Public accessor for registry metadata (display name, description, window,
    aliases, provider ids). Prefer this over reaching into ``_REGISTRY`` directly.
    """
    return _REGISTRY.get(canonical_key)


def available_models(provider: str) -> list[str]:
    """Non-empty provider ids for ``provider`` (the settings.json allowlist).

    Default-first (like ``display_list``), so the id the claude-agent-acp adapter
    picks when no explicit model is written — ``resolveModelPreference()`` takes
    the first entry of ``(SDK list ∩ availableModels)``, which happens on the
    ``auto`` path where ``settings.local.json`` omits the ``model`` key — is the
    registry default, not whichever entry happens to be first in the JSON.
    """
    out: list[str] = []
    items = sorted(_REGISTRY.items(), key=lambda kv: (not kv[1].get("default"), 0))
    for _key, entry in items:
        pid = entry.get("providers", {}).get(provider)
        if pid:
            out.append(pid)
    return out


def default(provider: str) -> str:
    """Canonical key of the provider's default model (registry fallback if none)."""
    return _DEFAULTS.get(provider, _FALLBACK_CANONICAL)


def acp_id_correction(candidate: str) -> str | None:
    """The real kiro-cli id for a value the registry knows by a WRONG spelling.

    Returns ``None`` when *candidate* is already a valid kiro-cli id, is empty
    or ``auto``, or is unrecognized entirely (an unregistered-but-real id — a
    regional profile or a future model — must not be second-guessed).

    This exists because the spellings of one model are not interchangeable on
    the wire, and a spec pinning the wrong one is read by kiro-cli when the child
    starts: the process dies seconds later with no turn taken.
    :func:`to_acp_id` deliberately does not fold aliases (that would silently
    downgrade a Haiku-pinned agent to Sonnet), so the wrong spelling reaches the
    child unchanged. The information needed to name the right one is already in
    the registry.

    Resolution deliberately spans EVERY provider index, not just ``acp``.
    :func:`_build_indices` puts each entry's aliases into every provider's index
    but each provider's own id only into its own, so an ``acp``-only lookup
    catches the prefix-stripped alias (``claude-opus-4-8``) while missing the
    registered id it was stripped from
    (``global.anthropic.claude-opus-4-8``) — the same mistake in the form
    someone copying from Bedrock is likelier to make. So the rule is one rule:
    any spelling the registry recognizes for a model, that is not what kiro-cli
    serves, resolves to what kiro-cli serves.

    ``acp`` is consulted first so a value that provider already knows keeps its
    own reading; the rest are visited in sorted order, so the answer never
    depends on registry insertion order.
    """
    if not candidate or candidate == "auto":
        return None
    if candidate in set(available_models("acp")):
        return None
    for provider in ["acp", *sorted(p for p in _CANONICAL_INDEX if p != "acp")]:
        canonical = _resolve_canonical(candidate, provider)
        if canonical is None:
            continue
        corrected = (_REGISTRY.get(canonical) or {}).get("providers", {}).get("acp", "")
        if corrected:
            return corrected
    return None


def is_canonical_key(name: str) -> bool:
    """True if ``name`` is a top-level canonical registry key (e.g. ``fable-5-1m``).

    Distinguishes a canonical KEY from a provider alias or id: ``claude-fable-5``
    is an alias (False), ``fable-5-1m`` is a key (True). The set-model guard uses
    this to reject canonical keys on non-``claude_code`` providers, where they are
    display-only identifiers the ACP CLI rejects as model ids (-32603 "model not
    available"). ``auto`` is a registry key too, so callers that must permit the
    Auto sentinel check for it separately.
    """
    return name in _REGISTRY


# Region/vendor routing prefix a Bedrock inference-profile id carries
# (``global.anthropic.claude-opus-4-8[1m]``, ``us.anthropic.…``). A
# provider-prefixed id is not itself a registry key/alias, so :func:`canonical_key`
# peels this and retries the lookup. Same shape the frontend shares via
# ``fmtTurnModel`` (chat/AssistantMessage.tsx) and ``canonicalKey``
# (providers/modelRegistry.ts).
_ROUTING_PREFIX_RE = re.compile(
    r"^(?:(?:us|eu|apac|global)\.)?(?:anthropic|amazon|openai|bedrock)\."
)


def canonical_key(name: str) -> str | None:
    """Canonical registry key for ``name``, resolved provider-aware, or ``None``.

    Resolution order is the acp (kiro-cli) index FIRST, then ``claude_code`` --
    the SAME order :func:`_registry_window` uses, and for the same reason: the
    ``claude_code`` index deliberately aliases kiro's distinct models onto one
    canonical for claude-agent-acp dropdown dedup (``claude-haiku-4.5`` /
    ``claude-sonnet-4.5`` / ``claude-sonnet-4`` -> ``sonnet-4.6-1m``;
    ``claude-opus-4.6`` -> ``opus-4.8-1m``), while kiro -- the fork's shipping
    harness -- serves each as a DISTINCT real model with its own acp-index
    canonical entry. Resolving the acp view first keeps those apart.

    Accepts a canonical key (resolves to itself), a registry alias, or a
    per-provider id -- with or without a region/vendor routing prefix
    (``us.anthropic.…``, ``global.anthropic.…``) -- and returns ``None`` for
    anything the registry does not list. A provider-prefixed id is not itself a
    registry key/alias, so the prefix is peeled and the lookup retried (the "fold
    a provider/partition prefix" half of the fold). This is the single "which
    registry model is this id?" fold shared by ``_normalize_model_key``
    (dashboard/handlers/agents.py) and the frontend ``canonicalKey``
    (providers/modelRegistry.ts) -- the peel lives HERE so any backend caller of
    this documented fold gets both halves, not just the dashboard handler.
    """
    for provider in ("acp", "claude_code"):
        key = _resolve_canonical(name, provider)
        if key is not None:
            return key
    stripped = _ROUTING_PREFIX_RE.sub("", name)
    if stripped != name:
        for provider in ("acp", "claude_code"):
            key = _resolve_canonical(stripped, provider)
            if key is not None:
                return key
    return None


def _is_family_alias_of(model_id: str, key: str) -> bool:
    """True when *model_id* is a version-less alias (``opus``) that row *key* lists.

    Mirrors ``isFamilyAliasOf`` in ``website/src/providers/modelRegistry.ts``. A
    versioned alias never qualifies: a row also lists substitution aliases that
    name another model.
    """
    alias = (model_id or "").strip().lower()
    if not alias or any(ch in "0123456789" for ch in alias):
        return False
    row = _REGISTRY.get(key, {})
    return any(
        a.lower() == alias for a in (*row.get("aliases", []), *row.get("claude_code_aliases", []))
    )


_VERSION_TAIL_RE = re.compile(r"(?::\d+|-v\d+(?::\d+)?|-\d{6,})$", re.ASCII)
_RAW_ROUTING_PREFIX_RE = re.compile(r"^(?:[a-z]{2}-)?(?:anthropic-|openai-|bedrock-|global-)+")


# Keep textually equal to `claudeFamily` in website/src/providers/modelRegistry.ts.
_CLAUDE_FAMILY_RE = re.compile(
    r"(?:arn:[^:]*:bedrock:[^:]*:[^:]*:(?:foundation-model|inference-profile)/)?"
    r"(?:(?:(?:us|eu|apac|global|au|us-gov|jp)\.)?(?:anthropic|amazon|openai|bedrock)[./])?"
    r"(?:claude-(?:\d+(?:[-.]\d+)?-)?)?(opus|sonnet|haiku)(?![a-z])",
    re.ASCII,
)


def _served_family(model_id: str) -> str:
    """The Claude family (``opus``, ``sonnet``, ``haiku``) an id names, else ``""``.

    Read only off a Claude id shape, never a registry alias list: the Sonnet row
    lists ``claude-haiku-4.5``, and ``acme-opus-x`` names no family.
    """
    match = _CLAUDE_FAMILY_RE.match(model_id.strip().lower())
    return match.group(1) if match else ""


def is_family_change(alias: str, served: str) -> bool:
    """True when *served* is another model family than the bare *alias* (``opus``).

    An id naming no Claude family is a change only when the registry knows it, so an
    opaque id leaves only the version unknown.
    """
    family = _served_family(served)
    if family:
        return family != alias.strip().lower()
    return bool(served.strip()) and canonical_key(served.strip().lower()) is not None


def is_window_downgrade(requested: str, picked: str, served: str) -> bool:
    """True when a ``[1m]`` on a bare opus/sonnet pin or pick promised more window than *served* has.

    It only adds a note: any other answer leaves the verdict to the same pin and pick
    without the suffix. Mirrors the window block of ``isModelDowngrade`` in
    ``website/src/lib/subagentCompletion.ts``.
    """
    asked, pick = (s.strip().lower() for s in (requested, picked))
    family = asked.partition("[")[0]
    bare = family in SESSION_PICKED_ALIASES and pick.partition("[")[0] in (
        "",
        *SESSION_PICKED_ALIASES,
    )
    if not (bare and "[1m]" in (asked[-4:], pick[-4:])):
        return False
    key = canonical_key(served.strip().lower())
    window = _registry_window(key) if key else None
    return window is not None and window < REFERENCE_WINDOW_TOKENS


def is_model_downgrade(requested: str, served: str, picked: str = "") -> bool:
    """True only when a pinned *requested* model and a known *served* one are different models.

    Mirrors ``isModelDowngrade`` in ``website/src/lib/subagentCompletion.ts``. The
    no-note case for an unknown pick is ``SubagentInfo.served_model_downgrade``'s.
    No pin (``""``, ``auto``, ``default``) or no served id is never a downgrade.
    When the registry knows both ids their canonical keys decide, and a bare
    family alias listed on the other side's row is the same model. Otherwise both
    raw folds are compared, and a difference that is only a routing prefix or a
    version tail is inconclusive, because a missed downgrade is safer than a false
    one. *picked*, the id the run's backend chose for a bare pin (``opus``),
    replaces *requested* only when *requested* is that bare alias; a versioned pin
    is compared as asked.
    """
    req = (requested or "").strip()
    res = (served or "").strip()
    if not req or not res:
        return False
    if req.lower() in ("auto", "default"):
        return False
    alias = req.lower().partition("[")[0]  # a window suffix leaves the pick versionless
    if alias in SESSION_PICKED_ALIASES:
        if is_window_downgrade(req, picked or "", res):
            return True
        pick = (picked or "").strip()
        bare_pick = pick.lower().partition("[")[0] in ("", *SESSION_PICKED_ALIASES)
        req = (pick.partition("[")[0] if bare_pick else pick) or alias  # versioned keeps `[1m]`
        served_family = _served_family(res)
        if served_family and served_family != (_served_family(req) or alias):
            return True
        if res.lower().partition("[")[0] in SESSION_PICKED_ALIASES:
            res = res.partition("[")[0]  # the window was settled above
    req_fold = req.lower().replace(".", "-")
    req_canon = canonical_key(req.lower())
    res_canon = canonical_key(res.lower())
    res_fold = res.lower().replace(".", "-")
    if (req_canon or req_fold) == (res_canon or res_fold):
        return False
    if req_canon is not None and res_canon is not None:
        if _is_family_alias_of(res, req_canon) or _is_family_alias_of(req, res_canon):
            return False
        return req_canon != res_canon
    p_req = _RAW_ROUTING_PREFIX_RE.sub("", req_fold)
    p_res = _RAW_ROUTING_PREFIX_RE.sub("", res_fold)
    req_tail = bool(_VERSION_TAIL_RE.search(p_req))
    res_tail = bool(_VERSION_TAIL_RE.search(p_res))
    bare_req = _VERSION_TAIL_RE.sub("", p_req) if req_tail and not res_tail else p_req
    bare_res = _VERSION_TAIL_RE.sub("", p_res) if res_tail and not req_tail else p_res
    if not bare_req or not bare_res or bare_req == bare_res:
        return False
    short, long = sorted((bare_req, bare_res), key=len)
    return not long.endswith("-" + short)


def canonicalize_for_provider(stored_model: str, provider: str) -> str:
    """Map a stored model string to its canonical registry key — but ONLY for
    ``claude_code``, where the wire/dropdown values are canonical keys.

    Single home for the "canonicalize a persisted/advertised model iff it's a
    claude_code value" rule, rather than ad-hoc provider gates in usage.py,
    chat_persistence, and chat_runner. For any other provider the
    value is returned unchanged, so a kiro/acp model that happens to share a
    registry alias spelling is never rewritten. ``from_provider_id`` resolves
    canonical keys, provider ids, AND aliases, so a bare ``opus`` or a
    ``global.anthropic.…`` id both collapse to the canonical key.
    """
    if not stored_model or provider != "claude_code":
        return stored_model
    return from_provider_id(stored_model, provider)


def supports_effort(canonical_or_id: str) -> bool | None:
    """Registry-declared effort support for a model, or None if not declared.

    Callers fall back to their own heuristic when this returns None (the registry
    only declares the flag on some entries).
    """
    key = _resolve_canonical(canonical_or_id, "claude_code")
    if key is None:
        # An acp-only row (Ergo) still declares its own capability; the
        # claude_code index is where the other rows are, so keep it first.
        key = _resolve_canonical(canonical_or_id, "acp")
    if key is None:
        return None
    val = _REGISTRY[key].get("supports_effort")
    return bool(val) if val is not None else None


def supports_image(canonical_or_id: str) -> bool | None:
    """Registry-declared image-input support for a model, or None if unknown.

    This is a MODEL capability, separate from the harness's
    ``promptCapabilities.image`` handshake flag: a harness may accept image
    blocks while the selected model cannot read them. Amazon Ergo is the
    current case; its model card lists text as the only input modality.
    """
    key = canonical_key(canonical_or_id)
    if key is None:
        return None
    val = _REGISTRY[key].get("supports_image")
    return bool(val) if val is not None else None


def released_at(name: str) -> str | None:
    """Registry-declared ISO release date (``YYYY-MM-DD``) for a model, or None."""
    key = canonical_key(name)
    val = _REGISTRY[key].get("released_at") if key is not None else None
    return str(val) if val else None


def display_list(provider: str) -> list[dict[str, str]]:
    """Dropdown rows ``{model_name(canonical), display_name, description}``.

    Default first, then declared order. Only entries that support ``provider``.
    """
    rows: list[dict[str, str]] = []
    items = sorted(_REGISTRY.items(), key=lambda kv: (not kv[1].get("default"), 0))
    for key, entry in items:
        if provider not in entry.get("providers", {}):
            continue
        rows.append(
            {
                "model_name": key,
                "display_name": str(entry.get("display", key)),
                "description": str(entry.get("description", "")),
            }
        )
    return rows
