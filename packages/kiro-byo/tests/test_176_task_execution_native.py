"""Offline contract of the native Cron execution settings route, no Crew install required."""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest


def test_native_execution_settings_patch():
    source = Path(__file__).resolve().parents[1] / 'backend/routes.py'
    tree = ast.parse(source.read_text(encoding='utf-8'))
    names = {'_task_execution_settings', 'update_task_execution', '_native_cron_job', '_task_execution_kind'}
    nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    for node in nodes:
        node.decorator_list = []
    job = SimpleNamespace(id='one', approval_mode='', hide_in_chat=False, model='mimo', minimal_context=True, persistent_session=False)
    calls = []
    class Service:
        async def list_jobs_async(self, **kwargs):
            return [job]
        async def update_job_async(self, job_id, **kwargs):
            calls.append(kwargs)
            for k, v in kwargs.items():
                setattr(job, k, v)
            return job
    service = Service()
    async def verify():
        pass
    ns = dict(Any=Any, asyncio=asyncio, web=SimpleNamespace(Request=Any, Response=Any),
              _CRON_APP_WRITE_LOCK=asyncio.Lock(), _require_byo_main_backend=lambda: None,
              _cron_service=lambda _: service, _verify_byo_after_cron_write=verify,
              _ok=lambda x: x, IntegrationError=RuntimeError)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), 'exec'), ns)
    async def put(**body):
        async def json():
            return body
        return await ns['update_task_execution'](SimpleNamespace(json=json, match_info={'job_id': 'one'}), None)
    async def scenario():
        assert ns['_task_execution_settings'](job) == {'approval_mode':'', 'hide_in_chat':False}
        job.hide_in_chat=True  # simulated native UI edit, visible on next native read
        assert ns['_task_execution_settings'](job)['hide_in_chat'] is True
        result=await put(approval_mode='auto', expected_approval_mode='')
        assert result['task']['verified'] and job.hide_in_chat is True
        await put(hide_in_chat=False, expected_hide_in_chat=True)
        assert job.approval_mode=='auto' and job.hide_in_chat is False
        assert calls==[{'approval_mode':'auto'}, {'hide_in_chat':False}]
        assert job.model=='mimo' and job.minimal_context is True and job.persistent_session is False
        with pytest.raises(ValueError):
            await put(approval_mode='', expected_approval_mode='')
        with pytest.raises(ValueError):
            await put(hide_in_chat='false', expected_hide_in_chat=False)
        with pytest.raises(ValueError):
            await put(persistent_session=True)
        job.script='script.py:run'
        with pytest.raises(ValueError):
            await put(hide_in_chat=True, expected_hide_in_chat=False)
        job.script=''
        del job.hide_in_chat
        with pytest.raises(RuntimeError):
            await put(hide_in_chat=True, expected_hide_in_chat=False)
        assert len(calls)==2
    asyncio.run(scenario())
