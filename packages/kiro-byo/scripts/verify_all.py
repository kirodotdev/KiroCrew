#!/usr/bin/env python3
"""Fail-closed, cross-platform BYO developer verification gate.

Runs every required offline check independently and preserves raw output per step.
A missing interpreter, missing Node, missing ZIP, or missing pytest dependency is
NOT a pass and is shown as '未能运行'. The gate is not Windows/API certification.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
SOURCE = CORE.parent
STEP_NAMES = ('pytest_core_gaia', 'node_tests', 'verify_locales', 'verify_055', 'crew_current_transaction')


def classify(exit_code: int | None, output: str, *, launch_error: bool = False) -> str:
    if launch_error:
        return '未能运行'
    if exit_code == 0:
        return '通过'
    # A missing runtime/dependency is *not* evidence that tests were run.
    dependency_markers = (
        'No module named pytest', 'ModuleNotFoundError:', 'Cannot find module',
        'ERR_MODULE_NOT_FOUND', 'command not found', 'not recognized as an internal',
        'No such file or directory',
    )
    return '未能运行' if any(marker in output for marker in dependency_markers) else '失败'


def verify(*, tiga: Path, dyna: Path, gaia: Path, report_dir: Path,
           python: str = sys.executable, node: str = 'node', crew_zip: Path | None = None) -> tuple[bool, dict]:
    if report_dir.resolve().is_relative_to(SOURCE.resolve()):
        raise ValueError('report-dir must be outside Core/Tiga/Dyna/Gaia source root')
    report_dir.mkdir(parents=True, exist_ok=True)
    tests = sorted((CORE / 'tests').glob('*.mjs'))
    env = os.environ.copy()
    env['PYTHONPATH'] = os.pathsep.join([str(SOURCE), str(CORE / 'src'), str(CORE), str(SOURCE / 'Gaia'), str(SOURCE / 'Gaia/tests'), str(CORE / 'tests'),
                                         env.get('PYTHONPATH', '')]).strip(os.pathsep)
    if crew_zip is not None and crew_zip.is_file():
        env['BYO_CREW_SOURCE_ZIP'] = str(crew_zip.resolve())
    else:
        env.pop('BYO_CREW_SOURCE_ZIP', None)
    commands = {
        'crew_current_transaction': [python, '-m', 'pytest', '-q', 'Core/tests/test_current_crew_install_transaction.py'],
        'pytest_core_gaia': [python, '-m', 'pytest', '-q', '--import-mode=importlib', 'Core/tests'],
        'node_tests': [node, '--test', *(str(p.relative_to(SOURCE)) for p in tests)],
        'verify_locales': [python, str(CORE / 'scripts/verify_locales.py')],
        'verify_055': [python, str(CORE / 'scripts/verify_055_plugin_integration.py'),
                       '--tiga', str(tiga), '--dyna', str(dyna), '--gaia', str(gaia)],
    }
    outcomes = {}
    for name in STEP_NAMES:
        command = commands[name]
        missing = []
        if name == 'node_tests' and not tests:
            missing.append('Node test files are absent')
        if name == 'crew_current_transaction' and (crew_zip is None or not crew_zip.is_file()):
            missing.append('Current Crew source ZIP required')
        if name == 'verify_055':
            missing.extend(f'{key} ZIP missing: {path}' for key, path in
                           (('Tiga', tiga), ('Dyna', dyna), ('Gaia', gaia)) if not path.is_file())
        if missing:
            output = '\n'.join(missing) + '\n'
            result = {'status': '未能运行', 'exit_code': None, 'command': command}
        else:
            try:
                completed = subprocess.run(command, cwd=SOURCE, env=env,
                                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                           text=True, encoding='utf-8', errors='replace',
                                           timeout=900, check=False)
                output = completed.stdout
                result = {'status': classify(completed.returncode, output),
                          'exit_code': completed.returncode, 'command': command}
            except subprocess.TimeoutExpired as exc:
                partial = exc.output or ""
                if isinstance(partial, bytes):
                    partial = partial.decode("utf-8", errors="replace")
                output = f"{partial}\n{type(exc).__name__}: {exc}\n"
                result = {'status': '超时', 'exit_code': None, 'command': command}
            except OSError as exc:
                output = f'{type(exc).__name__}: {exc}\n'
                result = {'status': '未能运行', 'exit_code': None, 'command': command}
        (report_dir / (name + '.log')).write_text(output, encoding='utf-8')
        result['raw_output'] = name + '.log'
        outcomes[name] = result
        print(f'[{name}] {result["status"]} (exit={result["exit_code"]})', flush=True)
        if result['status'] != '通过':
            print('  ' + output[-1200:].replace('\n', '\n  '), flush=True)
    approved = all(row['status'] == '通过' for row in outcomes.values())
    manifest = {'created_utc': datetime.now(timezone.utc).isoformat(),
                'gate': 'PASS' if approved else 'FAIL',
                'windows_e2e': '未验证', 'provider_api_e2e': '未验证',
                'release_approved': False, 'steps': outcomes}
    (report_dir / 'gate.json').write_text(json.dumps(manifest, ensure_ascii=False,
                                                    indent=2) + '\n', encoding='utf-8')
    return approved, manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tiga', type=Path, required=True)
    parser.add_argument('--dyna', type=Path, required=True)
    parser.add_argument('--gaia', type=Path, required=True)
    parser.add_argument('--report-dir', type=Path, required=True,
                        help='Outside the source tree; raw stdout and gate.json written here')
    parser.add_argument('--node', default='node')
    parser.add_argument('--crew-zip', type=Path, required=True)
    args = parser.parse_args()
    approved, result = verify(tiga=args.tiga.resolve(), dyna=args.dyna.resolve(),
                              gaia=args.gaia.resolve(), report_dir=args.report_dir.resolve(),
                              node=args.node, crew_zip=args.crew_zip.resolve())
    print('GATE: PASS' if approved else 'GATE: FAIL')
    if not approved:
        print('失败/未能运行：' + ', '.join(f'{k}={v["status"]}' for k, v in result['steps'].items()
                                     if v['status'] != '通过'))
    print('原始输出目录：' + str(args.report_dir.resolve()))
    return 0 if approved else 1


if __name__ == '__main__':
    raise SystemExit(main())
