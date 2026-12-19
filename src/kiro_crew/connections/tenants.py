"""This install's tenant for each per-tenant Connections provider.

A registry entry whose ``mcp_url`` carries ``{tenant}`` (see
:data:`kiro_crew.connections.registry.TENANT_PLACEHOLDER`) needs one value from
the install: the label of its own host at that vendor. The card's address field
saves it in ``config.json`` under ``connections.tenants.<slug>``, and
:func:`configured_tenant` reads it back for the registry accessors, which fill it
into ``mcp_url``.

The stored value is a bare DNS label, re-checked on every read, so a hand edit
that wrote a URL or a stray host reads as "no tenant" and can never steer the
address anywhere but the vendor domain the registry names.

Where it is read from
---------------------
The registry accessors run on the gateway's event loop (the status poll, the mint
handler), so in the gateway the read touches no file: it answers from the config
watcher's last applied snapshot (:func:`kiro_crew.config.live.snapshot`), which
the watcher reloads off the loop when ``config.json`` changes. A tenant the
address route has just saved is answered from :func:`remember_tenant` until that
snapshot is replaced, so the Connect that follows the save does not race the
watcher's reload. A process with no watcher (the CLI, the L0 probe, a test)
reads ``config.json`` itself; none of those run the gateway loop.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Mapping

#: ``config.json`` path: ``connections.tenants.<slug>`` -> label.
CONFIG_ROOT_KEY = "connections"
CONFIG_TENANTS_KEY = "tenants"

_cache_lock = threading.Lock()
# (path, inode, mtime_ns, size) -> the parsed tenants map; one entry, refreshed on
# change. The locked writer renames a new file into place, so the inode moves on
# every write even when the clock tick and the size do not. Watcher-less processes only.
_cache: tuple[tuple[str, int, int, int], dict[str, str]] | None = None
# slug -> (label, the watcher snapshot object in force when it was saved). Dropped
# for a slug once the watcher applies a newer snapshot, which then carries the
# saved value itself.
_saved: dict[str, tuple[str, object]] = {}


def tenants_from_config(config: Mapping[str, Any] | None) -> dict[str, str]:
    """``slug -> label`` from a parsed ``config.json``, keeping only valid labels."""

    from kiro_crew.connections.registry import TENANT_LABEL_PATTERN

    if not isinstance(config, Mapping):
        return {}
    root = config.get(CONFIG_ROOT_KEY)
    tenants = root.get(CONFIG_TENANTS_KEY) if isinstance(root, Mapping) else None
    if not isinstance(tenants, Mapping):
        return {}
    return {
        slug: label
        for slug, label in tenants.items()
        if isinstance(slug, str)
        and isinstance(label, str)
        and TENANT_LABEL_PATTERN.fullmatch(label)
        and not label.startswith("xn--")
    }


def _config_file() -> Path:
    from kiro_crew.config.loader_locations import config_path

    return config_path()


def _read_tenants_from_disk() -> dict[str, str]:
    """The tenants map from the live ``config.json``; unreadable reads as empty."""

    global _cache
    path = _config_file()
    try:
        stat = path.stat()
    except OSError:
        return {}
    key = (str(path), stat.st_ino, stat.st_mtime_ns, stat.st_size)
    with _cache_lock:
        if _cache is not None and _cache[0] == key:
            return dict(_cache[1])
    from kiro_crew.config.loader_locations import read_config_text

    try:
        parsed = json.loads(read_config_text(path))
    except (OSError, ValueError):
        return {}
    tenants = tenants_from_config(parsed)
    with _cache_lock:
        _cache = (key, tenants)
    return dict(tenants)


def _snapshot() -> Any:
    from kiro_crew.config import live

    return live.snapshot()


def configured_tenant(slug: str) -> str | None:
    """This install's tenant label for ``slug``, or ``None`` when none is stored."""

    snap = _snapshot()
    if snap is None:
        return _read_tenants_from_disk().get(slug)
    with _cache_lock:
        saved = _saved.get(slug)
        if saved is not None and saved[1] is not snap:
            del _saved[slug]
            saved = None
    if saved is not None:
        return saved[0]
    extra = getattr(snap, "_extra_sections", None)
    return tenants_from_config(extra if isinstance(extra, Mapping) else None).get(slug)


def remember_tenant(slug: str, label: str) -> None:
    """Answer ``label`` for ``slug`` until the config watcher applies a newer snapshot.

    Called by the address route after its ``config.json`` write has committed.
    """

    snap = _snapshot()
    if snap is None:
        return
    with _cache_lock:
        _saved[slug] = (label, snap)


def set_tenant_in_config(config: dict, slug: str, label: str) -> dict:
    """Write ``label`` for ``slug`` into a ``config.json`` document; the locked writer's mutate."""

    root = config.get(CONFIG_ROOT_KEY)
    if not isinstance(root, dict):
        root = {}
        config[CONFIG_ROOT_KEY] = root
    tenants = root.get(CONFIG_TENANTS_KEY)
    if not isinstance(tenants, dict):
        tenants = {}
        root[CONFIG_TENANTS_KEY] = tenants
    tenants[slug] = label
    return config
