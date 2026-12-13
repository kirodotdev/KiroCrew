"""UI-only adapter for Crew's own context preferences (rc.6 contract).

The host configuration is authoritative. No replicated preferences, background
polling, session mutation or automatic paid compaction is introduced.
"""
from __future__ import annotations
import hashlib
import json
import math
from typing import Any

_KEYS = ('autocompact_pct', 'compact_wait_secs')


def _section(doc: dict) -> dict:
    node = doc.get('session', {})
    if not isinstance(node, dict):
        raise ValueError('Crew session configuration is not an object')
    return node


def _revision(doc: dict) -> str:
    section = _section(doc)
    values = {k: section[k] for k in _KEYS if k in section}
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _validate(key: str, value: Any) -> float:
    if key not in _KEYS or type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError('Invalid Crew context setting')
    if key == 'autocompact_pct' and not 5 <= value <= 90:
        raise ValueError('Compression threshold must be 5–90%')
    if key == 'compact_wait_secs' and value != 0 and not 60 <= value <= 3600:
        raise ValueError('Compression timeout must be 0 or 60–3600 seconds')
    return float(value)


def _read(loader: Any) -> dict:
    cfg = loader.KiroCrewConfig.load()
    base = loader.read_config_for_update(loader.config_path())
    local = loader.read_config_for_update(loader.config_local_path())
    effective = {k: _validate(k, getattr(cfg.session, k)) for k in _KEYS}
    overlay = _section(local)
    return {'available': True, 'values': effective, 'revision': _revision(base),
            'writable': {k: k not in overlay for k in _KEYS}}


def read_crew_context() -> dict:
    try:
        from kiro_crew.config import loader
        return _read(loader)
    except Exception:
        return {'available': False, 'writable': {}, 'values': {}}


def write_crew_context(key: str, value: Any, expected: Any, revision: str, *, loader: Any = None) -> dict:
    desired = _validate(key, value)
    expected = _validate(key, expected)
    if not isinstance(revision, str) or len(revision) != 64:
        raise ValueError('Refresh Crew settings before saving')
    if loader is None:
        from kiro_crew.config import loader
    current = _read(loader)
    if not current['writable'].get(key):
        raise ValueError('Crew local configuration overrides this setting; edit in Crew')
    if current['revision'] != revision or current['values'][key] != expected:
        raise ValueError('Crew settings changed; refresh before saving')
    if desired == expected:
        return current
    def mutate(doc: dict) -> dict:
        if _revision(doc) != revision:
            raise ValueError('Crew settings changed; refresh before saving')
        if key in _section(loader.read_config_for_update(loader.config_local_path())):
            raise ValueError('Crew local configuration overrides this setting')
        doc.setdefault('session', {})[key] = desired
        return doc
    loader.update_config_locked(loader.config_path(), mutate=mutate)
    after = _read(loader)
    if after['values'][key] != desired:
        raise ValueError('Crew effective value differs after save; refresh in Crew')
    return after
