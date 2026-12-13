"""Cold UI status should avoid serial host/catalog work and report timings."""
from pathlib import Path


def test_host_checks_begin_before_independent_provider_catalogue_read():
    text=(Path(__file__).resolve().parents[1]/'backend/routes.py').read_text()
    block=text.split('async def get_status(',1)[1].split('@guarded\nasync def get_mode_sync',1)[0]
    assert 'asyncio.create_task(asyncio.to_thread(quick_integration_status' in block
    assert 'asyncio.create_task(asyncio.to_thread(_harness_state' in block
    assert block.index('asyncio.create_task(asyncio.to_thread(quick_integration_status') < block.index('catalog, diagnostics = await asyncio.gather(')
    assert '("home", t_home - t_start)' in block
    assert '("host", t_integration - t_eligibility)' in block


def test_legacy_data_migration_stays_required_before_status_catalogue():
    text=(Path(__file__).resolve().parents[1]/'backend/routes.py').read_text()
    block=text.split('async def get_status(',1)[1].split('@guarded\nasync def get_mode_sync',1)[0]
    assert block.index('home = await _app_home(ctx)') < block.index('catalog, diagnostics = await asyncio.gather(')
    assert '_STATUS_CACHE.store_if_unchanged(cache_home, revision, result.body)' in block
