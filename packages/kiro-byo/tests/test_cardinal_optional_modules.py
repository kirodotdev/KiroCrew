"""Check actual package removal/restoration in clean interpreter processes."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

CORE = Path(__file__).resolve().parents[1]

SCRIPT = r'''
import json, sys
from pathlib import Path
from kiro_byo.cardinal_modules.catalog import status
from kiro_byo.config import load_catalog_config, load_config, ModelSpec, ProviderSpec, _ALLOWED_TRANSPORTS
from kiro_byo.providers.registry import _ADAPTERS, adapter_for
from kiro_byo.providers.base import ProviderError
from kiro_byo.native_tools import NativeToolRuntime, NativeInvocation, ToolValidationError
from kiro_byo.native_specs import NATIVE_TOOL_SPECS
from kiro_byo.runtime.native_tool_contract import NativeToolSpec
from kiro_byo.specialist_tool_evidence import SPECIALIST_TOOLS
from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.cardinal.system import CardinalSystem

byom, tools = (x == '1' for x in sys.argv[1:3])
assert status() == {'byom': byom, 'tool_layer': tools, 'format_module': True}
config = load_catalog_config()
assert bool(config.models) == byom
assert bool(config.public_models) == byom
assert set(_ADAPTERS) == (set(_ALLOWED_TRANSPORTS) if byom else set())
if byom:
    assert {"xiaomi-mimo-chat", "xiaomi-mimo-responses"} <= set(_ADAPTERS)
assert {s.name for s in NATIVE_TOOL_SPECS} & SPECIALIST_TOOLS == (SPECIALIST_TOOLS if tools else set())
assert 'read' in {s.name for s in NATIVE_TOOL_SPECS}
if not byom:
    class NoCredentials:
        def get(self, *args):
            raise AssertionError('removed BYOM accessed credentials')
    assert not load_config(NoCredentials()).models
    try:
        adapter_for(ProviderSpec('p','P','openai-compatible','https://example.invalid','',()))
    except ProviderError:
        pass
    else:
        raise AssertionError('removed BYOM still resolves adapter')
if not tools:
    runtime = NativeToolRuntime(Path.cwd())
    assert runtime.has_tool('read')
    assert not (set(s.name for s in runtime.specs()) & SPECIALIST_TOOLS)
    for name in SPECIALIST_TOOLS:
        stale = NativeInvocation(NativeToolSpec(name,'stale',{'type':'object'},'other','fs_read'),{})
        for operation in (runtime.preflight, runtime.execute):
            try:
                operation(stale)
            except ToolValidationError:
                pass
            else:
                raise AssertionError('removed tool accepted stale invocation: '+name)
print('OK', status())
'''


def test_physical_remove_and_restore(tmp_path):
    src = tmp_path / 'src'
    shutil.copytree(CORE / 'src', src, ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    home = tmp_path / 'home'
    (home / 'config').mkdir(parents=True)
    path = home / 'config' / 'providers.json'
    path.write_text(json.dumps({'providers':[{'id':'demo','name':'Demo','type':'openai-compatible',
        'base_url':'https://example.invalid/v1','models':['test-chat'],'credential_ref':'missing-demo'}],
        'default_model':'demo/test-chat'}))
    before = path.read_bytes()
    packages = src / 'kiro_byo' / 'cardinal_modules'
    removed = tmp_path / 'removed'
    removed.mkdir()
    def check(byom, tools):
        for name, wanted in [('byom', byom),('tool_layer', tools)]:
            present = packages / name
            archived = removed / name
            if wanted and not present.exists(): archived.rename(present)
            elif not wanted and present.exists(): present.rename(archived)
        env = {**os.environ,'PYTHONPATH':str(src),'KIRO_BYO_HOME':str(home)}
        result = subprocess.run([sys.executable,'-S','-c',SCRIPT,str(int(byom)),str(int(tools))],
            cwd=tmp_path,env=env,text=True,capture_output=True,timeout=20)
        assert result.returncode == 0, result.stdout + result.stderr
        assert path.read_bytes() == before
    for pair in [(True,True),(True,False),(False,False),(False,True),(True,True)]:
        check(*pair)
