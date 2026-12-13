"""Best-effort display decoding for redirected Windows terminal streams.
File edits never use this fallback: display-only guessing must not rewrite files.
"""
from __future__ import annotations
import locale
import os
from .text_encoding import BOMS


def decode_terminal_output(data: bytes, *, windows: bool | None = None,
                           prefix: bytes | None = None, offset: int = 0) -> str:
    """Display only: a retained stream tail can no longer contain its BOM."""
    for bom, codec in BOMS:
        if (prefix if prefix is not None else data).startswith(bom):
            if offset < len(bom):
                data = data[len(bom)-offset:]
                offset = len(bom)
            unit = 4 if codec.startswith('utf-32') else 2 if codec.startswith('utf-16') else 1
            if unit > 1:
                data = data[(-(offset-len(bom))) % unit:]
                # Polls can end inside a code unit; the next poll can show it.
                data = data[:len(data) - len(data) % unit]
                if unit == 2 and len(data) >= 2:
                    endian = 'little' if codec.endswith('le') else 'big'
                    if 0xDC00 <= int.from_bytes(data[:2], endian) <= 0xDFFF:
                        data = data[2:]
            elif offset > len(bom):
                skip = 0
                while skip < min(3, len(data)) and data[skip] & 0xC0 == 0x80:
                    skip += 1
                data = data[skip:]
            return data.decode(codec, errors='replace')
    if offset:
        # Only use a trimmed UTF-8 candidate if it actually decodes; keep
        # the original bytes for legacy codepage fallback.
        start = 0
        while start < min(3, len(data)) and data[start] & 0xC0 == 0x80:
            start += 1
        try:
            return data[start:].decode('utf-8', errors='strict')
        except UnicodeError:
            pass
    try:
        return data.decode('utf-8', errors='strict')
    except UnicodeError:
        pass
    if windows is None:
        windows = os.name == 'nt'
    if windows:
        # PowerShell/native programs may use different codepages. Prefer the
        # active OEM console encoding, then the system ANSI codepage.
        candidates = []
        if os.name == 'nt':
            import ctypes
            kernel = ctypes.windll.kernel32
            candidates.extend(f'cp{cp}' for cp in (kernel.GetConsoleOutputCP(), kernel.GetOEMCP(), kernel.GetACP()) if cp)
        candidates.append(locale.getpreferredencoding(False))
        for codec in dict.fromkeys(candidates):
            try:
                return data.decode(codec, errors='strict')
            except (UnicodeError, LookupError):
                continue
    return data.decode('utf-8', errors='replace')
