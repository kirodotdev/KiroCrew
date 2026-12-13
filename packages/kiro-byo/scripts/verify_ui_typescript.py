#!/usr/bin/env python3
"""Developer-only TS 5.8.3 rebuild/check. User installs need only committed .mjs."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

CORE = Path(__file__).resolve().parents[1]
VERSION = '5.8.3'
SOURCE = 'tools/typescript/locale_gate.mts'
OUTPUT = 'ui/locale_gate.mjs'
STAMP = 'tools/typescript/locale_gate.manifest.json'
MODULES = ('locale_gate', 'thinking_queue', 'perf_state')

def module_paths(name: str) -> tuple[str, str, str]:
    if name not in MODULES:
        raise ValueError('unknown TypeScript module')
    return f'tools/typescript/{name}.mts', f'ui/{name}.mjs', f'tools/typescript/{name}.manifest.json'

FLAGS = ('--strict', '--target', 'ES2022', '--module', 'NodeNext', '--moduleResolution', 'NodeNext',
         '--newLine', 'lf', '--noEmitOnError', '--pretty', 'false')


def expected_stamp(root: Path = CORE, name: str = 'locale_gate') -> dict:
    source, output, _ = module_paths(name)
    return {'compiler': f'TypeScript {VERSION}', 'flags': list(FLAGS),
            'source': source, 'output': output,
            'source_sha256': hashlib.sha256((root / source).read_bytes()).hexdigest(),
            'output_sha256': hashlib.sha256((root / output).read_bytes()).hexdigest()}


def check_stamp(root: Path = CORE) -> None:
    for name in MODULES:
        _, _, stamp = module_paths(name)
        if json.loads((root / stamp).read_text(encoding='utf-8')) != expected_stamp(root, name):
            raise ValueError(f'TypeScript source or emitted UI is stale: {name}; rebuild with pinned tsc')


def compile_outputs(tsc: str) -> dict[str, bytes]:
    compiler = shutil.which(tsc)
    if not compiler:
        raise RuntimeError('tsc unavailable; compiler validation NOT RUN')
    version = subprocess.check_output([compiler, '--version'], text=True).strip()
    if version != 'Version ' + VERSION:
        raise RuntimeError(f'expected TypeScript {VERSION}; got {version}')
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([compiler, *FLAGS, '--outDir', tmp,
                        *(str(CORE / module_paths(name)[0]) for name in MODULES)], check=True)
        return {name: (Path(tmp) / f'{name}.mjs').read_bytes() for name in MODULES}


def compile_output(tsc: str) -> bytes:
    """Legacy developer helper for the original locale module."""
    return compile_outputs(tsc)['locale_gate']


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--write', action='store_true')
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--stamp-check', action='store_true')
    parser.add_argument('--tsc', default='tsc')
    args = parser.parse_args()
    if args.stamp_check:
        check_stamp()
        print('PASS: source/output fingerprint (no compiler invoked)')
        return
    outputs = compile_outputs(args.tsc)
    if args.write:
        for name, content in outputs.items():
            _, output, stamp = module_paths(name)
            (CORE / output).write_bytes(content)
            (CORE / stamp).write_text(json.dumps(expected_stamp(CORE, name), indent=2, sort_keys=True)+'\n', encoding='utf-8', newline='\n')
    else:
        check_stamp()
        for name, content in outputs.items():
            _, output, _ = module_paths(name)
            if (CORE / output).read_bytes() != content:
                raise ValueError(f'checked-in UI differs from pinned compiler output: {name}')
    print('PASS: strict TypeScript '+VERSION+' and reproducible emitted .mjs')


if __name__ == '__main__':
    main()
