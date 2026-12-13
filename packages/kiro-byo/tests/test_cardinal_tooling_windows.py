"""Built-in tool boundary and Windows encoding contracts; no Windows host claim."""
import base64
import codecs
import hashlib
import importlib
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from kiro_byo.native_tools import NativeToolRuntime, NativeToolError
from kiro_byo.tooling.terminal_encoding import decode_terminal_output
from kiro_byo.process_manager import ByteRingBuffer


@pytest.fixture
def runtime(tmp_path):
    rt = NativeToolRuntime(tmp_path)
    yield rt
    rt.close()


def call(rt, name, **args):
    return rt.execute(rt.validate(name, args)).text


@pytest.mark.parametrize('name', ['native_tools', 'native_specs', 'stream_text', 'web_tools', 'web_read', 'process_manager', 'code_intelligence', 'crew_document_read'])
def test_tool_import_identity(name):
    assert importlib.import_module('kiro_byo.' + name) is importlib.import_module('kiro_byo.tooling.' + name)


@pytest.mark.parametrize('encoding,bom,codec', [
    ('utf-8', b'', 'utf-8'), ('utf-8-sig', codecs.BOM_UTF8, 'utf-8'),
    ('utf-16-le', codecs.BOM_UTF16_LE, 'utf-16-le'), ('utf-16-be', codecs.BOM_UTF16_BE, 'utf-16-be'),
    ('cp932', b'', 'cp932'), ('gb18030', b'', 'gb18030'),
    ('cp949', b'', 'cp949'), ('cp1252', b'', 'cp1252'),
])
def test_read_write_edit_preserve_encoding(runtime, tmp_path, encoding, bom, codec):
    path = '资料 日本語.txt'
    text = 'café' if codec == 'cp1252' else '日本語'
    original = text + '\r\nA\r\n'
    call(runtime, 'write', path=path, content=original, encoding=encoding)
    raw = bom + original.encode(codec)
    assert (tmp_path/path).read_bytes() == raw
    digest = hashlib.sha256(raw).hexdigest()
    assert digest in call(runtime, 'read', path=path, encoding=encoding, include_sha256=True)
    assert text in call(runtime, 'read', path=path, encoding=encoding, mode='stream')
    call(runtime, 'edit', path=path, encoding=encoding, old_text='A', new_text='B', expected_sha256=digest)
    assert (tmp_path/path).read_bytes() == bom + (text + '\r\nB\r\n').encode(codec)


def test_legacy_edit_cannot_silently_replace_unencodable_text(runtime, tmp_path):
    p = tmp_path/'legacy.txt'; original = '日本語'.encode('cp932'); p.write_bytes(original)
    with pytest.raises(NativeToolError):
        call(runtime, 'edit', path=p.name, encoding='cp932', old_text='日本語', new_text='🌱')
    assert p.read_bytes() == original
    with pytest.raises(NativeToolError):
        call(runtime, 'read', path=p.name)


def test_bom_conflict_and_bomless_utf16(runtime, tmp_path):
    p = tmp_path/'legacy.txt'; p.write_bytes('日本語'.encode('utf-16-be'))
    assert '日本語' in call(runtime, 'read', path=p.name, encoding='utf-16-be')
    p.write_bytes(codecs.BOM_UTF16_LE + '日本語'.encode('utf-16-le'))
    for mode in ('snapshot', 'stream'):
        with pytest.raises(NativeToolError, match='conflicts'):
            call(runtime, 'read', path=p.name, mode=mode, encoding='cp932')


def test_read_image_guidance(runtime, tmp_path):
    p = tmp_path/'图.png'; p.write_bytes(b'\x89PNG\r\n\x1a\n')
    with pytest.raises(NativeToolError, match='not an image viewer'):
        call(runtime, 'read', path=p.name)


def test_windows_command_unicode_and_quotes():
    original = 'Write-Output "中文 日本語"\nGet-ChildItem -LiteralPath "C:\\测试 path"'
    with patch('kiro_byo.tooling.native_tools.os.name', 'nt'), patch('kiro_byo.tooling.native_tools.shutil.which', return_value='pwsh.exe'):
        argv = NativeToolRuntime._shell_argv(original)
    assert argv[0] == 'pwsh.exe' and argv[-2] == '-EncodedCommand'
    assert base64.b64decode(argv[-1]).decode('utf-16-le') == original


def test_terminal_legacy_and_unicode_output():
    text = '日本語'
    assert decode_terminal_output(text.encode('utf-8')) == text
    assert decode_terminal_output(codecs.BOM_UTF16_LE + text.encode('utf-16-le')) == text
    # Simulated fallback on this Linux host; not a Windows codepage probe.
    if os.name != 'nt':
        with patch('kiro_byo.tooling.terminal_encoding.locale.getpreferredencoding', return_value='cp932'):
            assert decode_terminal_output(text.encode('cp932'), windows=True) == text
    buf = ByteRingBuffer(4096)
    buf.append(codecs.BOM_UTF8 + text.encode('utf-8'))
    assert buf.tail_text(256) == text


@pytest.mark.skipif(os.name != 'nt', reason='Windows ANSI requires actual system codepage')
def test_windows_ansi_ascii_roundtrip(runtime, tmp_path):
    call(runtime, 'write', path='ansi.txt', content='ASCII text', encoding='ansi')
    assert 'ASCII text' in call(runtime, 'read', path='ansi.txt', encoding='ansi')
