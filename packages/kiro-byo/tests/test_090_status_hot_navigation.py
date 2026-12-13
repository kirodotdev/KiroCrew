"""The BYO app shell is lazy and hot navigation does not scan host/provider state."""
from __future__ import annotations

import asyncio
from pathlib import Path

from backend.status_cache import StatusCache


def test_bounded_memory_ttl_and_cross_home_no_crosstalk(tmp_path: Path):
    now = [0.0]
    cache = StatusCache(ttl=20, max_homes=2, clock=lambda: now[0])
    a, b, c = (tmp_path / x for x in ('a','b','c'))
    rev = cache.revision(a)
    assert cache.store_if_unchanged(a, rev, b'{"home":"a"}')
    assert cache.read(a) == b'{"home":"a"}'
    assert cache.read(b) is None
    now[0] = 19.99
    assert cache.read(a) is not None
    now[0] = 20.01
    assert cache.read(a) is None
    cache.store_if_unchanged(a, cache.revision(a), b'a')
    cache.store_if_unchanged(b, cache.revision(b), b'b')
    cache.store_if_unchanged(c, cache.revision(c), b'c')
    assert cache.read(a) is None and cache.read(b) == b'b' and cache.read(c) == b'c'


def test_mutation_revision_fences_stale_inflight_reads(tmp_path: Path):
    cache = StatusCache()
    a = tmp_path / 'a'
    stale_read = cache.revision(a)
    cache.invalidate(a)
    assert not cache.store_if_unchanged(a, stale_read, b'older data')
    assert cache.read(a) is None
    newer = cache.revision(a)
    assert cache.store_if_unchanged(a, newer, b'new data')
    assert cache.read(a) == b'new data'
    cache.invalidate(a)
    assert cache.read(a) is None


def test_lazy_route_registration_and_mutation_fence_are_declared():
    text = (Path(__file__).resolve().parents[1] / 'backend/routes.py').read_text()
    body = text.split('def guarded(fn:', 1)[1].split('@guarded\nasync def get_status', 1)[0]
    assert 'if not _runtime_dependencies_loaded:' in body
    assert 'if changing:' in body
    assert body.count('_STATUS_CACHE.invalidate(home)') == 2
    assert 'finally:' in body


def test_status_handler_uses_on_demand_cached_response_and_does_not_cache_auth():
    text = (Path(__file__).resolve().parents[1] / 'backend/routes.py').read_text()
    block = text.split('async def get_status(',1)[1].split('@guarded\nasync def get_mode_sync',1)[0]
    assert '_STATUS_CACHE.read(cache_home)' in block
    assert '_STATUS_CACHE.store_if_unchanged(cache_home, revision, result.body)' in block
    assert 'Cache-Control' in block and 'no-store' in block
    assert 'Server-Timing' in block
    assert 'integration_status(' not in block


def test_oversized_status_response_never_persists_in_cache(tmp_path: Path):
    cache = StatusCache(ttl=20, max_payload_bytes=12)
    home = tmp_path / 'home'
    assert not cache.store_if_unchanged(home, cache.revision(home), b'0123456789abc')
    assert cache.read(home) is None
    assert cache.store_if_unchanged(home, cache.revision(home), b'0123456789ab')
    assert cache.read(home) == b'0123456789ab'


def test_revision_marker_observes_config_metadata_and_write_epoch(tmp_path):
    from backend.status_cache import state_revision
    home = tmp_path / 'app'
    old = state_revision(home, 0)
    assert old == state_revision(home, 0)
    (home / 'config').mkdir(parents=True)
    cfg = home / 'config' / 'providers.json'
    cfg.write_text('{}')
    created = state_revision(home, 0)
    assert created != old
    cfg.write_text('{"example":true}')
    assert state_revision(home, 0) != created
    assert state_revision(home, 1) != state_revision(home, 0)
