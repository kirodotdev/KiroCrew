#!/usr/bin/env python3
"""Offline maintenance of the three reviewed Cardinal executable modules.

Only the extracted BYO App tree is changed, never Crew or user data. Shut down
Crew first, then use its existing App install/update integration flow. Packages
must match the inventory shipped with this trusted Core build; this is integrity
checking, not a signature or a sandbox for arbitrary third-party Python.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import stat
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent
NAMES = ('byom', 'tool_layer', 'format_module')
FORMAT = 'kiro-byo-cardinal-module'
MAX_BYTES = 8 * 1024 * 1024


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _link(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction())


def _root(root: Path) -> Path:
    root = root.absolute()
    for path in (root, *root.parents):
        if _link(path):
            raise ValueError(f'linked App path refused: {path}')
    for rel in ('src', 'src/kiro_byo', 'src/kiro_byo/cardinal_modules'):
        path = root / rel
        if _link(path) or not path.is_dir():
            raise ValueError(f'invalid App module directory: {path}')
    if json.loads((root / 'app.json').read_text(encoding='utf-8')).get('name') != 'kiro-byo':
        raise ValueError('not a Kiro BYO App tree')
    return root


def _inventory(root: Path, name: str) -> dict:
    if name not in NAMES:
        raise ValueError('unknown Cardinal module')
    data = json.loads((root / 'cardinal_module_manifest.json').read_text(encoding='utf-8'))
    manifest = data[name]
    if (manifest['format'] != FORMAT or manifest['api'] != 1 or manifest['id'] != name
            or manifest['core_version'] != (root / 'VERSION').read_text(encoding='utf-8').strip()):
        raise ValueError('module manifest is incompatible with Core')
    files = manifest['files']
    if not isinstance(files, dict) or '__init__.py' not in files or any(
        not isinstance(p, str) or Path(p).name != p or not p.endswith('.py') or '\\' in p
        or '/' in p or ':' in p or not isinstance(h, str) or len(h) != 64
        for p, h in files.items()
    ):
        raise ValueError('invalid Core module inventory')
    return manifest


def _directory(root: Path, name: str) -> Path:
    return root / 'src' / 'kiro_byo' / 'cardinal_modules' / name


def _state(directory: Path, manifest: dict) -> str:
    if _link(directory):
        return 'invalid'
    if not directory.exists():
        return 'absent'
    if not directory.is_dir():
        return 'invalid'
    files = {}
    for path in directory.iterdir():
        if _link(path):
            return 'invalid'
        if path.name == '__pycache__' and path.is_dir():
            continue
        if not path.is_file() or path.stat().st_size > MAX_BYTES:
            return 'invalid'
        files[path.name] = _sha(path.read_bytes())
    return 'installed' if files == manifest['files'] else 'invalid'


def status(root: Path) -> dict[str, str]:
    root = _root(root)
    return {name: _state(_directory(root, name), _inventory(root, name)) for name in NAMES}


def _payload(archive: Path, manifest: dict) -> dict[str, bytes]:
    if archive.stat().st_size > MAX_BYTES:
        raise ValueError('module archive exceeds size limit')
    expected = {'manifest.json', *('payload/' + p for p in manifest['files'])}
    with zipfile.ZipFile(archive) as z:
        entries = z.infolist()
        names = [item.filename for item in entries]
        if len(names) != len(expected) or set(names) != expected:
            raise ValueError('unexpected, missing or duplicate archive entry')
        if sum(item.file_size for item in entries) > MAX_BYTES or any(
            item.is_dir() or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)
            for item in entries
        ):
            raise ValueError('invalid or oversized module entry')
        if json.loads(z.read('manifest.json')) != manifest:
            raise ValueError('module manifest does not match this Core build')
        content = {p: z.read('payload/' + p) for p in manifest['files']}
        if {p: _sha(data) for p, data in content.items()} != manifest['files']:
            raise ValueError('module payload checksum mismatch')
        return content


def install(root: Path, name: str, archive: Path) -> str:
    root = _root(root)
    manifest = _inventory(root, name)
    content = _payload(archive, manifest)  # validate before any mutation
    target = _directory(root, name)
    state = _state(target, manifest)
    if state == 'installed':
        return 'already installed'
    if state != 'absent':
        raise ValueError('existing module is modified or incomplete; refusing overwrite')
    with tempfile.TemporaryDirectory(prefix='.cardinal-stage-', dir=target.parent) as staging:
        staged = Path(staging) / name
        staged.mkdir()
        for file, data in content.items():
            (staged / file).write_bytes(data)
        if target.exists() or _link(target):
            raise ValueError('target changed during installation')
        staged.rename(target)
    return 'installed'


def remove(root: Path, name: str) -> str:
    root = _root(root)
    target = _directory(root, name)
    state = _state(target, _inventory(root, name))
    if state == 'absent':
        return 'already absent'
    if state != 'installed':
        raise ValueError('existing module is modified or incomplete; refusing removal')
    # Rename first: Core sees the complete module or no module. The temporary
    # directory is in the same filesystem. This is offline maintenance only.
    with tempfile.TemporaryDirectory(prefix='.cardinal-remove-', dir=target.parent) as staging:
        staged = Path(staging) / name
        target.rename(staged)
        shutil.rmtree(staged)
    return 'removed'


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('status')
    for command in ('install', 'remove'):
        action = sub.add_parser(command)
        action.add_argument('name', choices=NAMES)
        if command == 'install':
            action.add_argument('archive', type=Path)
        action.add_argument('--crew-stopped', action='store_true', required=True,
                            help='confirm Crew and BYO ACP processes are stopped')
    args = parser.parse_args()
    try:
        if args.command == 'status':
            result = status(ROOT)
        else:
            result = {'result': (install(ROOT, args.name, args.archive) if args.command == 'install'
                                 else remove(ROOT, args.name)), 'modules': status(ROOT),
                      'next': 'Use the existing Crew App installation/integration update flow, then restart Crew.'}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as exc:
        parser.exit(1, f'Cardinal module maintenance refused: {exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
