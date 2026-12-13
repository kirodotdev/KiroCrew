"""Explicit Windows text encodings; automatic file detection is conservative."""
from __future__ import annotations
import codecs
import os

TEXT_ENCODINGS = ('auto', 'utf-8', 'utf-8-sig', 'utf-16-le', 'utf-16-be', 'cp932', 'shift_jis', 'ascii', 'gb18030', 'cp949', 'cp1252', 'big5', 'euc_jp', 'utf-32-le', 'utf-32-be', 'ansi')
WRITE_ENCODINGS = tuple(e for e in TEXT_ENCODINGS if e != 'auto')
BOMS = ((codecs.BOM_UTF32_LE, 'utf-32-le'), (codecs.BOM_UTF32_BE, 'utf-32-be'),
        (codecs.BOM_UTF16_LE, 'utf-16-le'), (codecs.BOM_UTF16_BE, 'utf-16-be'), (codecs.BOM_UTF8, 'utf-8'))


def resolve_codec(encoding: str) -> str:
    if encoding == 'ansi':
        if os.name != 'nt':
            raise ValueError('ANSI depends on the Windows system code page; choose an explicit code page on other systems')
        import ctypes
        return f'cp{ctypes.windll.kernel32.GetACP()}'
    return 'utf-8' if encoding == 'utf-8-sig' else encoding


def select_codec(prefix: bytes, requested: str = 'auto') -> tuple[str, bytes]:
    for bom, codec in BOMS:
        if prefix.startswith(bom):
            if requested != 'auto' and resolve_codec(requested) != codec:
                raise ValueError('explicit encoding conflicts with Unicode BOM; use auto or the matching encoding')
            return codec, bom
    if requested == 'utf-8-sig':
        raise ValueError('UTF-8 BOM requested but no BOM was found; use utf-8 or auto')
    return ('utf-8' if requested == 'auto' else resolve_codec(requested)), b''


def decode_text(raw: bytes, requested: str = 'auto') -> tuple[str, str, bytes]:
    codec, bom = select_codec(raw[:4], requested)
    text = raw[len(bom):].decode(codec, errors='strict')
    if '\x00' in text:
        raise ValueError('binary files are not supported by native text tools')
    return text, codec, bom


def encode_text(text: str, requested: str = 'utf-8') -> bytes:
    codec = resolve_codec(requested)
    bom = {'utf-8-sig': codecs.BOM_UTF8, 'utf-16-le': codecs.BOM_UTF16_LE, 'utf-16-be': codecs.BOM_UTF16_BE, 'utf-32-le': codecs.BOM_UTF32_LE, 'utf-32-be': codecs.BOM_UTF32_BE}.get(requested, b'')
    return bom + text.encode(codec, errors='strict')
