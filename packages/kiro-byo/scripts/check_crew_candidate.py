#!/usr/bin/env python3
"""Read-only static preflight for an explicitly supplied Crew package."""
import argparse
import ast
import json
from pathlib import Path
import subprocess
import sys
import tempfile

CORE = Path(__file__).resolve().parents[1]
# Always audit with the adapter in this source checkout, not an installed BYO.
sys.path.insert(0, str(CORE / 'src'))
from kiro_byo.host.integration_manager import _adapter_matches
from kiro_byo.host.model_labels import discover_dashboard_patches


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('crew_package', type=Path)
    parser.add_argument('--check-js', action='store_true')
    args = parser.parse_args()
    crew = args.crew_package.resolve()
    report = {'version': None, 'source_preflight': False, 'issues': [],
              'effective_seams': 0, 'js_checked': [],
              'js_preflight': 'not_run' if args.check_js else 'not_requested',
              'candidate_preflight': False,
              'windows_runtime_verified': False, 'release_approved': False}
    try:
        tree = ast.parse((crew / '__init__.py').read_text(encoding='utf-8-sig'))
        versions = [ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)
                    and any(isinstance(t, ast.Name) and t.id == '__version__' for t in n.targets)]
        if len(versions) != 1 or not isinstance(versions[0], str):
            raise ValueError('Unrecognized Crew version declaration')
        report['version'] = versions[0]
        # Literal upstream source, not the runtime version of a stamped distribution.
        if (crew / 'BUILD_VERSION').exists():
            raise ValueError('Stamped distribution: use installed-host preflight')
        adapter = CORE / 'integration/kiro_crew/current'
        ok, issues, manifest, _ = _adapter_matches(adapter, versions[0], crew)
        report.update(source_preflight=ok, issues=list(issues),
                      effective_seams=len(manifest.get('files', [])))
    except (OSError, UnicodeError, SyntaxError, ValueError) as exc:
        report['issues'].append(f'{type(exc).__name__}: {exc}')
    if report['source_preflight'] and args.check_js:
        try:
            with tempfile.TemporaryDirectory() as directory:
                for patch in discover_dashboard_patches(crew):
                    if patch.path.suffix == '.js':
                        file = Path(directory) / (patch.path.stem + '.mjs')
                        file.write_text(patch.patched, encoding='utf-8')
                        subprocess.run(['node', '--check', str(file)], check=True,
                                       capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30)
                        report['js_checked'].append(patch.path.name)
            report['js_preflight'] = 'passed' if report['js_checked'] else 'no_js_patches'
        except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
            report['js_preflight'] = 'failed'
            report['issues'].append(f'JS preflight: {type(exc).__name__}: {exc}')
    report['candidate_preflight'] = report['source_preflight'] and report['js_preflight'] in {
        'not_requested', 'passed', 'no_js_patches'}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['candidate_preflight'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
