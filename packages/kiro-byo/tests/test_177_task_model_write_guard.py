"""Native scheduled model writes must be explicit, typed and snapshot-bound."""
import ast
import asyncio
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from kiro_byo.protocol import parse_type_selection


@pytest.fixture
def scenario():
    source = Path(__file__).resolve().parents[1] / 'backend/routes.py'
    tree = ast.parse(source.read_text(encoding='utf-8'))
    names = {'update_task_model', '_native_cron_job', '_task_execution_kind'}
    nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    for node in nodes:
        node.decorator_list = []
    job = SimpleNamespace(id='one', model='mimo', approval_mode='auto', hide_in_chat=True)
    writes = []
    class Service:
        async def list_jobs_async(self, **kwargs):
            return [job]
        async def update_job_async(self, job_id, **kwargs):
            writes.append(kwargs)
            for key, value in kwargs.items():
                setattr(job, key, value)
            return job
    service = Service()
    async def home(_): return Path('.')
    async def verify(): pass
    ns = dict(Any=Any, asyncio=asyncio, web=SimpleNamespace(Request=Any, Response=Any),
              _CRON_APP_WRITE_LOCK=asyncio.Lock(), _require_byo_main_backend=lambda: None,
              _crew_linkage_sync=lambda: {'main': {'configured_backend': 'kiro-byo'}},
              _cron_service=lambda _: service, _verify_byo_after_cron_write=verify,
              _ok=lambda x: x, IntegrationError=RuntimeError, _app_home=home,
              use_app_home=lambda _: nullcontext(), load_config=lambda _: None,
              default_credential_store=lambda: None, _selection_ids=lambda _: {'mimo','other','kiro-byo-type:tiga:multi'},
              parse_type_selection=parse_type_selection,
              model_pin_allowed=lambda **_: True)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), 'exec'), ns)
    def put(body):
        async def json(): return body
        return asyncio.run(ns['update_task_model'](SimpleNamespace(json=json, match_info={'job_id':'one'}), None))
    return put, job, writes


@pytest.mark.parametrize('body', [
    {}, {'expected_model':'mimo'}, {'model':None,'expected_model':'mimo'},
    {'model':False,'expected_model':'mimo'}, {'model':0,'expected_model':'mimo'},
    {'model':'other'}, {'model':'other','expected_model':None},
    {'model':'other','expected_model':False},
    {'model':'other','expected_model':'mimo','hide_in_chat':False},
])
def test_invalid_model_mutations_do_not_write(scenario, body):
    put, job, writes = scenario
    with pytest.raises(ValueError): put(body)
    assert job.model == 'mimo' and writes == []


def test_valid_pin_clear_and_stale_guard(scenario):
    put, job, writes = scenario
    assert put({'model':'other','expected_model':'mimo'})['task']['verified']
    with pytest.raises(ValueError): put({'model':'','expected_model':'mimo'})
    assert put({'model':'','expected_model':'other'})['task']['verified']
    assert writes == [{'model':'other'}, {'model':''}]
    assert job.approval_mode == 'auto' and job.hide_in_chat is True


def test_form_pin_is_not_a_scheduled_model(scenario):
    put, job, writes = scenario
    with pytest.raises(ValueError):
        put({'model':'kiro-byo-type:tiga:multi','expected_model':'mimo'})
    assert job.model == 'mimo' and writes == []
