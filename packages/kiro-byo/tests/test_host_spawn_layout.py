"""Execute the shipped host startup seam against the actual runtime layout."""
from __future__ import annotations

import ast
import asyncio
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

CORE = Path(__file__).resolve().parents[1]
REL = Path('kiro_crew/acp/harness/kiro_byo.py')
OVERLAY = CORE / 'integration/kiro_crew/current/overlay/src' / REL


def load_spawn_seam(adapter):
    tree = ast.parse(adapter.read_text(encoding='utf-8'))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'KiroByoHarness')
    cls.bases = []
    cls.body = [n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and n.name in {'_installed_runtime_root', '_installed_app_home', 'resolve_spawn'}]
    scope = dict(__file__=str(adapter), Path=Path, json=json, sys=sys,
                 launch=SimpleNamespace(resolve_self_served_launch=AsyncMock(
                     return_value=('obsolete-binary', ['obsolete'], 'BYO', 'BYO stderr'))),
                 SpawnPlan=SimpleNamespace)
    tree = ast.Module(body=[ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0), cls], type_ignores=[])
    exec(compile(ast.fix_missing_locations(tree), str(adapter), 'exec'), scope)
    harness = scope['KiroByoHarness']()
    harness.backend = 'kiro-byo'
    return harness, scope['launch'].resolve_self_served_launch


def assert_installed_spawn(crew, home):
    runtime = crew.parent / 'kiro_byo'
    assert not (runtime / 'acp_server.py').exists()
    harness, launch = load_spawn_seam(crew.parent / REL)
    assert harness._installed_runtime_root() == runtime
    assert Path(harness._installed_app_home()) == home.resolve()
    plan = asyncio.run(harness.resolve_spawn(None))
    assert plan.argv == [str(Path(sys.executable).resolve()), '-I', '-u', '-m', 'kiro_byo', 'acp']
    launch.assert_awaited_once_with('kiro-byo')
    return plan


@pytest.fixture
def installed(tmp_path):
    crew = tmp_path / 'kiro_crew'
    adapter = tmp_path / REL
    adapter.parent.mkdir(parents=True)
    shutil.copyfile(OVERLAY, adapter)
    runtime = tmp_path / 'kiro_byo'
    shutil.copytree(CORE / 'src/kiro_byo', runtime, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    home = tmp_path / 'data-home'
    home.mkdir()
    (runtime / '_bootstrap_state.json').write_text(json.dumps({'kiro_byo_home': str(home)}))
    return crew, home


def test_nested_acp_layout_is_accepted(installed):
    assert_installed_spawn(*installed)


@pytest.mark.parametrize('member', ['__main__.py', 'cli.py', 'acp/__init__.py',
                                    'acp/acp_adapter.py', 'acp/acp_server.py', '_bootstrap_state.json'])
def test_missing_runtime_member_refuses_before_launch(installed, member):
    crew, _ = installed
    runtime = crew.parent / 'kiro_byo'
    (runtime / member).unlink()
    harness, launch = load_spawn_seam(crew.parent / REL)
    with pytest.raises(RuntimeError, match='Missing:') as error:
        asyncio.run(harness.resolve_spawn(None))
    assert member in str(error.value)
    launch.assert_not_awaited()


def test_invalid_data_binding_refuses_spawn(installed):
    crew, home = installed
    home.rmdir()
    harness, _ = load_spawn_seam(crew.parent / REL)
    with pytest.raises(RuntimeError, match='data binding is invalid'):
        asyncio.run(harness.resolve_spawn(None))
