"""Keep BYO-patched dashboard code coherent across Crew's HTTP variants.

Crew ships immutable Vite chunks with precompressed siblings. Rather than
mutating binary siblings (and requiring a Brotli encoder on every platform),
serve the patched identity bytes for BYO-owned chunks only. The native route,
confinement, executor, ranges, conditional requests, and other assets remain
unchanged. The installer's existing source transaction owns the host seam.
"""
from __future__ import annotations

import ast
import hashlib
import json
import re
from pathlib import Path

from .crew_patch_common import PatchError

PREFIX = 'src/kiro_crew/'
OWNER = PREFIX + 'dashboard/dist_file_response.py'
MARK = '# Kiro BYO: coherent patched dashboard asset delivery v1'
ASSET_MARKERS = (
    '/* kiro-byo:bot-model-effort:v1 */',
    '/* kiro-byo:bot-model-effort:v2 */',
    '/* kiro-byo:bot-model-effort:v3 */',
    '/* kiro-byo:catalog-effort-metadata:v1 */',
    '/* kiro-byo:catalog-effort-refresh:v1 */',
    '/* kiro-byo:turn-model-display:v1 */',
    '/* kiro-byo:crew-profile-capabilities:v1 */',
    '/* kiro-byo:crew-editor-display:v1 */',
)
# Executed on the host's static-asset executor, never the event loop. Cache
# detection by filesystem identity. An unreadable or concurrently replaced
# file must not cause the old encoded sibling to be silently selected.
_HELPER = f'''{MARK}
from functools import lru_cache as _byo_asset_lru_cache

@_byo_asset_lru_cache(maxsize=512)
def _byo_asset_has_patch(path, stamp):
    # stamp includes the inode/size/mtime/ctime; changes invalidate detection.
    with path.open("rb") as source:
        content = source.read()
    return any(marker in content for marker in {tuple(m.encode() for m in ASSET_MARKERS)!r})


def _byo_open_dashboard_variant(path, accept_encoding):
    patched = False
    if path.suffix == ".js":
        stat = path.stat()
        patched = _byo_asset_has_patch(path, (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
    # Never serve an unpatched compressed representation of patched bytes.
    # Unrelated assets retain the original encoding selection and caching.
    return (*_open_variant(path, "" if patched else accept_encoding), patched)


'''
_LEGACY_HELPER = _HELPER.replace(repr(tuple(m.encode() for m in ASSET_MARKERS)), repr(tuple(m.encode() for m in ASSET_MARKERS[:5])))
_ANCHOR = 'def _conditional_status('
_OPEN = '''            fobj, st, encoding = await loop.run_in_executor(
                pool, _open_variant, self._path, accept_encoding
            )'''
_OPEN_NEW = '''            fobj, st, encoding, _byo_patched_asset = await loop.run_in_executor(
                pool, _byo_open_dashboard_variant, self._path, accept_encoding
            )'''
_ETAG = '''            etag = f"{st.st_mtime_ns:x}-{st.st_size:x}"'''
_ETAG_NEW = '''            if _byo_patched_asset:
                # A changed chunk retains Crew's original content-hashed name.
                # Never allow the old immutable cache policy on these bytes.
                self.headers[hdrs.CACHE_CONTROL] = "no-store"
                self.headers[hdrs.VARY] = hdrs.ACCEPT_ENCODING
            etag = f"{st.st_mtime_ns:x}-{st.st_size:x}"'''


def patch_owner(text: str) -> str:
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    tree = ast.parse(text)
    funcs = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    if not {'_open_variant', '_conditional_status'} <= funcs:
        raise PatchError('Crew static delivery owner changed')
    if MARK in text:
        if text.count(_LEGACY_HELPER) == 1 and _HELPER not in text:
            text = text.replace(_LEGACY_HELPER, _HELPER, 1)
        if not all(text.count(x) == 1 for x in (_HELPER, _OPEN_NEW, _ETAG_NEW)):
            raise PatchError('partial BYO static delivery patch')
        return text
    if not all(text.count(x) == 1 for x in (_ANCHOR, _OPEN, _ETAG)):
        raise PatchError('Crew static delivery contract changed; cannot safely serve patched assets')
    text = text.replace(_ANCHOR, _HELPER + _ANCHOR, 1).replace(_OPEN, _OPEN_NEW, 1).replace(_ETAG, _ETAG_NEW, 1)
    compile(text, OWNER, 'exec')
    return text




def installed_delivery(crew: Path) -> bool:
    try:
        path = crew / OWNER[len(PREFIX):]
        if not path.is_file() or path.is_symlink():
            return False
        source = path.read_text(encoding='utf-8-sig')
        return MARK in source and patch_owner(source) == source
    except (OSError, UnicodeError, PatchError, SyntaxError, ValueError):
        return False


def asset_revision(source: str) -> str:
    return hashlib.sha256(source.encode('utf-8')).hexdigest()[:20]


_MAP = re.compile(r'(<script\b[^>]*\btype\s*=\s*["\']importmap["\'][^>]*>)(.*?)(</script\s*>)', re.I | re.S)
_REVISION = '?kiro-byo-asset='


def revise_import_map(index: str, assets: dict[str, str]) -> str:
    """Map the original module URLs to content-versioned URLs, before module load.

    Chromium may already have cached the OLD compressed chunk for a year.
    A new URL is essential; no-store alone does not invalidate existing caches.
    Preserve native imports (react, vendor stubs, etc.) and update modulepreloads.
    """
    if not assets:
        return index
    matches = list(_MAP.finditer(index))
    if len(matches) > 1:
        raise PatchError('ambiguous Crew import map; cannot version BYO dashboard assets')
    versions = {path: path + _REVISION + asset_revision(source) for path, source in sorted(assets.items())}
    if matches:
        m = matches[0]
        try:
            data = json.loads(m[2])
        except json.JSONDecodeError as exc:
            raise PatchError('Crew import map is not valid JSON') from exc
        if not isinstance(data, dict) or not isinstance(data.get('imports', {}), dict):
            raise PatchError('Crew import map imports changed')
        imports = data.setdefault('imports', {})
        for path, value in list(imports.items()):
            if isinstance(value, str) and value.startswith(path + _REVISION):
                del imports[path]
        for path, version in versions.items():
            if path in imports:
                raise PatchError('Crew already maps BYO module path: ' + path)
            imports[path] = version
        payload = json.dumps(data, ensure_ascii=False, separators=(',', ':')).replace('<', '\\u003c')
        index = index[:m.start(2)] + payload + index[m.end(2):]
    else:
        head = re.search(r'<head\b[^>]*>', index, re.I)
        if not head:
            raise PatchError('Crew HTML head unavailable for BYO asset revision')
        payload = json.dumps({'imports': versions}, separators=(',', ':')).replace('<', '\\u003c')
        index = index[:head.end()] + '\n  <script type="importmap">' + payload + '</script>' + index[head.end():]
    # Native modulepreload links bypass import-map resolution; version those
    # literal URLs too. Do not touch vendor assets or unrelated attributes.
    for path, version in versions.items():
        pattern = re.compile(r'(\b(?:href|src)\s*=\s*)(["\'])' + re.escape(path) + r'(?:\?kiro-byo-asset=[a-f0-9]+)?\2')
        index = pattern.sub(lambda m: m[1] + m[2] + version + m[2], index)
    return index
