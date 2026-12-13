"""Delivery contract: patched bytes, not stale precompressed variants or cache keys."""
import gzip
import json
import re
from pathlib import Path

import pytest
from kiro_byo.host import crew_asset_delivery as delivery
from kiro_byo.host.crew_patch_common import PatchError


def test_native_delivery_patch_fixed_point_and_refusal():
    source = '''def _open_variant(path, accept_encoding):
    return path, None, accept_encoding

def _conditional_status():
    pass

class Response:
    async def prepare(self):
        try:
'''+delivery._OPEN+'''
        except OSError:
            raise
        try:
'''+delivery._ETAG+'''
        finally:
            pass
'''
    result = delivery.patch_owner(source)
    assert delivery.patch_owner(result) == result
    with pytest.raises(PatchError):
        delivery.patch_owner(source.replace('fobj, st, encoding', 'fobj, stats, encoding'))
    with pytest.raises(PatchError):
        delivery.patch_owner(result.replace('"no-store"', '"immutable"'))


def test_patched_variants_and_unrelated_assets(tmp_path):
    # Execute the exact helper that is inserted into Crew's static server.
    def native_open(path, enc):
        if 'br' in enc and path.with_name(path.name+'.br').exists():
            return path.with_name(path.name+'.br').read_bytes(), None, 'br'
        if 'gzip' in enc and path.with_name(path.name+'.gz').exists():
            return gzip.decompress(path.with_name(path.name+'.gz').read_bytes()), None, 'gzip'
        return path.read_bytes(), None, None
    namespace = {'_open_variant': native_open}
    exec(delivery._HELPER, namespace)
    open_variant = namespace['_byo_open_dashboard_variant']
    path = tmp_path/'chunk.js'
    old = b'const x=0;'
    path.write_bytes(old)
    path.with_name(path.name+'.br').write_bytes(old)
    path.with_name(path.name+'.gz').write_bytes(gzip.compress(old))
    assert open_variant(path, 'br,gzip') == (old, None, 'br', False)
    updated = delivery.ASSET_MARKERS[2].encode()+b'const x=1;'
    path.write_bytes(updated)
    for enc in ('br,gzip', 'gzip', '', 'identity'):
        assert open_variant(path, enc) == (updated, None, None, True)
    path.write_bytes(old)
    assert open_variant(path,'gzip') == (old,None,'gzip',False)


def test_revision_preserves_native_imports_and_is_idempotent():
    initial = '<head><script type="importmap">{"imports":{"react":"/vendor/react.mjs"}}</script><script type="module" src="/assets/main.js"></script><link rel="modulepreload" href="/assets/chunk.js"></head>'
    asset = {'/assets/chunk.js':'/* patch */ const y=2;'}
    updated = delivery.revise_import_map(initial, asset)
    assert delivery.revise_import_map(updated, asset) == updated
    mapping = json.loads(delivery._MAP.search(updated)[2])['imports']
    assert mapping['react']=='/vendor/react.mjs'
    url = mapping['/assets/chunk.js']
    assert url == '/assets/chunk.js?kiro-byo-asset='+delivery.asset_revision(asset['/assets/chunk.js'])
    assert f'href="{url}"' in updated
    assert 'src="/assets/main.js"' in updated
    new_asset = {'/assets/chunk.js':'/* patch */ const y=3;'}
    revised = delivery.revise_import_map(updated,new_asset)
    assert url not in revised
    assert delivery.revise_import_map(revised,new_asset)==revised


def test_delivery_diagnostic_does_not_accept_stale_siblings(tmp_path):
    from kiro_byo.host import model_labels as labels
    dist = tmp_path/'static'/'dist';dist.mkdir(parents=True)
    asset = dist/'editor.js'
    asset.write_text(' '.join(delivery.ASSET_MARKERS[2:]))
    asset.with_name('editor.js.gz').write_bytes(gzip.compress(b'old'))
    report = labels.dashboard_effort_report(tmp_path)
    assert 'static_asset_delivery' in report['missing']
    assert 'static_asset_revision' in report['missing']
    assert not report['static_complete']
