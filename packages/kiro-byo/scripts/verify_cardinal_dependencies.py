#!/usr/bin/env python3
"""Audit actual Python imports across Cardinal functional ownership boundaries.

Existing cross-owner edges are recorded separately from lifecycle dependencies.
A new owner-to-owner edge requires explicit review; historical cycles are not
silently called an acyclic runtime contract. Dynamic imports cannot be proved
by this static gate and still need integration tests.
"""
from __future__ import annotations

import ast
from importlib.util import resolve_name
import json
from pathlib import Path
import runpy

ROOT = Path(__file__).resolve().parents[1]


def actual_edges(root: Path) -> dict[tuple[str, str], set[str]]:
    pkg = root / 'src/kiro_byo'
    owner_of = runpy.run_path(str(pkg / 'cardinal/module_registry.py'))['owner_of']
    edges: dict[tuple[str, str], set[str]] = {}
    for source in sorted(pkg.rglob('*.py')):
        rel = source.relative_to(pkg).as_posix()
        owner = owner_of(rel)
        if not owner:
            continue  # existing ownership gate rejects this separately
        package = '.'.join(('kiro_byo', *source.relative_to(pkg).parent.parts))
        for node in ast.walk(ast.parse(source.read_text(encoding='utf-8-sig'), filename=rel)):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = resolve_name('.' * node.level + (node.module or ''), package) if node.level else node.module or ''
                names = [base, *(base + '.' + alias.name for alias in node.names if alias.name != '*')]
            for name in names:
                if not name.startswith('kiro_byo.'):
                    continue
                path = pkg.joinpath(*name.split('.')[1:])
                target = path.with_suffix('.py') if path.with_suffix('.py').is_file() else path / '__init__.py'
                if not target.is_file():
                    continue
                target_rel = target.relative_to(pkg).as_posix()
                target_owner = owner_of(target_rel)
                if target_owner and target_owner != owner:
                    edges.setdefault((owner, target_owner), set()).add(f'{rel} -> {target_rel}')
    return edges


def verify(root: Path = ROOT) -> dict:
    actual = actual_edges(root)
    policy = json.loads((root / 'docs/cardinal_dependency_allowlist.json').read_text(encoding='utf-8'))
    permitted = {tuple(edge) for edge in policy['allowed_owner_edges']}
    new = sorted(set(actual) - permitted)
    return {'passed': not new, 'actual_owner_edges': len(actual),
            'new_owner_edges': [{'from': a, 'to': b, 'imports': sorted(actual[(a,b)])} for a,b in new],
            'existing_edges': [list(edge) for edge in sorted(actual)],
            'scope': 'static_python_imports_not_runtime_calls'}


if __name__ == '__main__':
    report = verify()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report['passed'] else 1)
