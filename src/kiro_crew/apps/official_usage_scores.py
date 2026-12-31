"""The usage-scores document: one aggregate score per official app.

WHAT THIS IS. ``usage-scores.json`` is published beside ``official-registry.json``
and carries one number per app name: how well the app holds the people who turn
it on (the share who open it, shrunk toward the catalog-wide rate for small
apps, times one minus the uninstall share). Discover's Recommended order reads
it, so a ranking change is a catalog publish, never a client release.

WHY IT IS ITS OWN DOCUMENT. Same reason as ``official_category_order``: each
document carries its own schema gate, so a new shape for one never discards
another on clients that have not shipped support yet.

WHAT THIS DOES NOT DO.

- **No counts.** Only the score is published or read; nothing here can say how
  many people use an app.
- **No signature verification.** Same basis as the other documents: TLS to our
  own origin. The worst a hostile document achieves is a reordered list.

Every failure degrades to ``{}``, and with no scores the list keeps name order.
"""

from __future__ import annotations

import json
import logging
import math
import time
from pathlib import Path
from typing import Any

from kiro_crew.apps.manifest import app_name_error
from kiro_crew.apps.official_catalog import OFFICIAL_CATALOG_BASE, fetch_document
from kiro_crew.atomic_write import atomic_write, read_bytes_with_retry
from kiro_crew.config.loader import config_dir

logger = logging.getLogger(__name__)

#: This document's own schema version; see ``official_category_order`` for why
#: each reader owns its constant.
SUPPORTED_SCHEMA_VERSION = 1

OFFICIAL_USAGE_SCORES_URL = f"{OFFICIAL_CATALOG_BASE}usage-scores.json"

#: The same TTLs as the documents published beside it.
CACHE_TTL = 3600
FAILURE_TTL = 60

#: The schema's ceiling, applied here so a malformed document cannot grow the
#: response without bound. Entries past it are dropped, not the document.
MAX_SCORES = 2000

_FAILED_KEY = "_fetchFailedAt"


def _cache_path() -> Path:
    return config_dir() / "cache" / "official-usage-scores.json"


def _read_cache() -> dict[str, Any] | None:
    """The cached document, the failure sentinel inside its window, or None."""
    path = _cache_path()
    try:
        if not path.is_file():
            return None
        age = time.time() - path.stat().st_mtime
        data = json.loads(read_bytes_with_retry(path).decode("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if _FAILED_KEY in data:
        return data if age <= FAILURE_TTL else None
    return data if age <= CACHE_TTL else None


def _write_cache(doc: dict[str, Any]) -> None:
    try:
        atomic_write(_cache_path(), json.dumps(doc))
    except OSError:
        logger.debug("could not cache the usage-scores document", exc_info=True)


def _write_failure() -> None:
    _write_cache({_FAILED_KEY: time.time()})


def forget_cache() -> None:
    """Drop the cached document and any failure memory; the next read re-fetches."""
    try:
        _cache_path().unlink(missing_ok=True)
    except OSError:
        logger.debug("could not drop the usage-scores cache", exc_info=True)


def _download() -> dict[str, Any] | None:
    """GET the document through the registry module's fetch seam (https-only, capped)."""
    return fetch_document(OFFICIAL_USAGE_SCORES_URL)


def _load_document(fetcher: Any = None) -> dict[str, Any] | None:
    doc = _read_cache()
    if doc is not None and _FAILED_KEY in doc:
        return None
    if doc is None:
        doc = (fetcher or _download)()
        if doc is None:
            _write_failure()
        else:
            _write_cache(doc)
    if doc is None:
        return None
    version = doc.get("schemaVersion")
    # `type(...) is int`: `True == 1` and `1.0 == 1` must not pass the gate.
    if type(version) is not int or version != SUPPORTED_SCHEMA_VERSION:
        logger.warning(
            "usage-scores document declares schemaVersion %r, expected %r; ignoring it",
            version,
            SUPPORTED_SCHEMA_VERSION,
        )
        return None
    return doc


def load_usage_scores(fetcher: Any = None) -> dict[str, float]:
    """Published scores by app name, or ``{}`` when there are none to use.

    Nothing read here may raise: a malformed entry drops that entry only. A score
    must be a finite number in [0, 1] under a name ``app_name_error`` admits; a
    bool is not a number here even though Python says it is one.

    *fetcher* is injected by tests.
    """
    doc = _load_document(fetcher)
    if doc is None:
        return {}
    raw = doc.get("scores")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, float] = {}
    for name, score in raw.items():
        if len(out) >= MAX_SCORES:
            break
        # The one app-name contract (kebab-case, length cap, reserved names), so a
        # malformed document cannot keep names longer than any app can have.
        if not isinstance(name, str) or app_name_error(name) is not None:
            continue
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            continue
        value = float(score)
        if not math.isfinite(value) or not 0.0 <= value <= 1.0:
            continue
        out[name] = value
    return out


__all__ = ["forget_cache", "load_usage_scores", "MAX_SCORES", "OFFICIAL_USAGE_SCORES_URL"]
