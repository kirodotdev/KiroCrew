"""Format is data; tools and transport own operation, approval and wire policy."""
import ast
import base64
import json
import wave
from pathlib import Path

import pytest
from kiro_byo.cardinal_modules.format_module import formats
from kiro_byo.native_tools import NativeToolRuntime

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jH1sAAAAASUVORK5CYII=')


def test_format_does_not_import_tool_or_wire_layers():
    for p in Path(formats.__file__).parent.glob('*.py'):
        for node in ast.walk(ast.parse(p.read_text(encoding='utf-8'))):
            if isinstance(node, ast.ImportFrom):
                assert not any(part in (node.module or '').split('.') for part in ('tooling', 'mcp_result_media', 'providers', 'tool_layer', 'byom')), p.name


def test_original_media_is_bytes_and_budget_owned_by_caller(tmp_path):
    path = tmp_path/'画.png'; path.write_bytes(PNG)
    assert formats.read_raster(path.resolve(), lambda: None, max_bytes=len(PNG)) == ('image/png', PNG)
    with pytest.raises(formats.FormatError):
        formats.read_raster(path.resolve(), lambda: None, max_bytes=len(PNG)-1)
    rt = NativeToolRuntime(tmp_path)
    try:
        result = rt.execute(rt.validate('read', {'path': path.name, 'mode': 'media'}))
        assert result.inline_images == (('image/png', base64.b64encode(PNG).decode('ascii')),)
        assert base64.b64encode(PNG).decode('ascii') not in result.text
    finally:
        rt.close()


def test_wave_source_metadata(tmp_path):
    path = tmp_path/'音声.wav'
    with wave.open(str(path), 'wb') as f:
        f.setnchannels(2); f.setsampwidth(2); f.setframerate(16000); f.writeframes(b'\0'*640)
    raw = path.read_bytes()
    r = formats.inspect(path.resolve(), lambda: None)
    d = r['header_details']
    assert (d['channels'], d['sample_rate_hz'], d['bits_per_sample'], d['declared_data_bytes']) == (2, 16000, 16, 640)
    assert d['declared_sample_frames'] == 160
    assert path.read_bytes() == raw
    assert 'metadata only' in r['coverage']
    assert 'conditional_read_paths' not in r


def test_flac_streaminfo_metadata(tmp_path):
    # FLAC STREAMINFO fixed metadata block, not a decoded audio stream.
    fields = (48000 << 44) | (1 << 41) | (23 << 36) | 96000
    raw = b'fLaC\x80\x00\x00\x22' + b'\x00'*10 + fields.to_bytes(8,'big') + b'\x00'*16
    path = tmp_path/'音声.flac'; path.write_bytes(raw)
    d = formats.inspect(path.resolve(), lambda: None)['header_details']
    assert (d['channels'], d['sample_rate_hz'], d['bits_per_sample'], d['declared_total_samples']) == (2, 48000, 24, 96000)


def test_png_dimensions_and_malformed_wave_are_hints(tmp_path):
    path = tmp_path/'test.png'; path.write_bytes(PNG)
    assert formats.inspect(path.resolve(), lambda: None)['header_details']['width_px'] == 1
    p = tmp_path/'bad.wav'; p.write_bytes(b'RIFF\xff\xff\xff\xffWAVEfmt \xff\xff\xff\xff')
    d = formats.inspect(p.resolve(), lambda: None)['header_details']
    assert 'channels' not in d


def test_read_route_projection_separate_from_format(tmp_path):
    path = tmp_path/'sample.png'; path.write_bytes(PNG)
    raw_info = formats.inspect(path.resolve(), lambda: None)
    assert 'conditional_read_paths' not in raw_info and 'next_step' not in raw_info
    rt = NativeToolRuntime(tmp_path)
    try:
        result = json.loads(rt.execute(rt.validate('read', {'path': path.name, 'mode': 'format'})).text)
        assert result['conditional_read_paths'][0]['mode'] == 'media'
        assert all(result[k] == v for k, v in raw_info.items())
    finally:
        rt.close()


def test_public_data_contract_without_optional_modules(tmp_path):
    """Physical isolation in a fresh interpreter, not a patched availability flag."""
    import os
    import shutil
    import subprocess
    import sys
    source = tmp_path / 'src'
    shutil.copytree(Path(formats.__file__).parents[3], source,
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    modules = source / 'kiro_byo' / 'cardinal_modules'
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / '字幕.ass').write_bytes('[Events]\r\nDialogue: 日本語\r\n'.encode('cp932'))
    (workspace / '画像.png').write_bytes(PNG)
    for name in ('byom', 'tool_layer'):
        shutil.rmtree(modules / name)
    env = {**os.environ, 'PYTHONPATH': str(source), 'KIRO_BYO_HOME': str(tmp_path / 'home')}
    script = r'''
from pathlib import Path
from kiro_byo.cardinal_modules.format_module.formats import inspect, read_raster
from kiro_byo.data_encoding import decode_text
from kiro_byo.cardinal_modules.catalog import status
assert status() == {'byom': False, 'tool_layer': False, 'format_module': True}
p = Path('画像.png').resolve()
assert read_raster(p, lambda: None, max_bytes=1024)[1] == p.read_bytes()
assert inspect(p, lambda: None)['header_details']['width_px'] == 1
assert '日本語' in decode_text(Path('字幕.ass').read_bytes(), 'cp932')[0]
'''
    result = subprocess.run([sys.executable, '-S', '-c', script], cwd=workspace,
                            env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    shutil.rmtree(modules / 'format_module')
    script = r'''
from pathlib import Path
from kiro_byo.native_tools import NativeToolRuntime, NativeToolError
from kiro_byo.cardinal_modules.catalog import status
assert not any(status().values())
rt = NativeToolRuntime(Path.cwd())
try:
    result = rt.execute(rt.validate('read', {'path':'字幕.ass', 'encoding':'cp932'}))
    assert '日本語' in result.text
    try:
        rt.execute(rt.validate('read', {'path':'画像.png', 'mode':'media'}))
    except NativeToolError as exc:
        assert 'not installed' in str(exc)
    else:
        raise AssertionError('absent format module silently accepted media')
finally:
    rt.close()
'''
    result = subprocess.run([sys.executable, '-S', '-c', script], cwd=workspace,
                            env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
