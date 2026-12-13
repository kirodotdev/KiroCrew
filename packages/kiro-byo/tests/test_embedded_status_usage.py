"""The installed App runs in a package, without a top-level kiro_byo import.
Exercise the real bounded ledgers and routes in an isolated process; mock only
Crew host checks, catalog/credential acquisition and host data preparation.
"""
import subprocess
import sys
from pathlib import Path


def test_embedded_status_accounts_and_records_share_app_home(tmp_path):
    root = Path(__file__).resolve().parents[2]
    code = r'''
import asyncio, importlib.abc, json, sys, types
from pathlib import Path
sys.path.insert(0, sys.argv[1])
class RejectStandalone(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'kiro_byo' or fullname.startswith('kiro_byo.'):
            raise ModuleNotFoundError('standalone BYO is not installed')
sys.meta_path.insert(0, RejectStandalone())
crew=types.ModuleType('kiro_crew'); crew.__path__=[]
apps=types.ModuleType('kiro_crew.apps'); apps.__path__=[]
reg=types.ModuleType('kiro_crew.apps.route_registry'); reg.AppRoute=lambda *a,**k:(a,k)
sys.modules.update({'kiro_crew':crew,'kiro_crew.apps':apps,'kiro_crew.apps.route_registry':reg})
from Core.backend import routes, engine_panel
from Core.src.kiro_byo import mode_plugin_install
routes._load_runtime_dependencies()
home=Path(sys.argv[2]); ctx=types.SimpleNamespace(data_dir=home)
routes._prepared_data_homes.add(home)
p=home/'data/runtime_trace/events.jsonl'; p.parent.mkdir(parents=True)
p.write_text(json.dumps({'event':'provider.round.completed','turn_id':'turn1','timestamp':105,'data':{'provider_id':'deepseek','input_tokens':120,'output_tokens':7}})+'\n')
routes.quick_integration_status=lambda *a: {'supported':True,'installed':True,'active':True}
routes._harness_state=lambda: {'native_engine':{}}
engine_panel.project_host_and_native_status=lambda integ,*a:integ
routes.default_credential_store=lambda:types.SimpleNamespace(backend_name='test')
providers=[{'id':'deepseek','models':[{'id':'deepseek-test'},{'id':'second'},{'id':'hidden','hidden':True}]},{'id':'off','enabled':False,'models':[{'id':'other'}]}]
routes.read_status_catalog=lambda **kw:(providers,{}, {}, {}, {})
routes.list_providers=lambda **kw:providers
routes.account_statuses=lambda *a:[{'provider_id':'deepseek','status':'ok'}]
routes._attach_execution_status=lambda *a:None
routes.capability_report=lambda:{}
routes.advertised_native_tool_names=lambda:[]
mode_plugin_install.status=lambda:{}
async def run():
    async def read(fn, query={}):
        response=await fn(types.SimpleNamespace(method='GET',query=query),ctx)
        assert response.status==200,(fn,response.status,response.body)
        return json.loads(response.body)
    preview=await read(routes.get_status_preview)
    assert preview['partial'] and not preview['ready']
    assert preview['overview']['model_count']==2
    status=await read(routes.get_status)
    assert status['ready'] and not status.get('partial')
    assert status['overview']['model_count']==2
    local=await read(routes.get_accounts,{'local_only':'1'})
    official=await read(routes.get_accounts)
    dashboard=await read(routes.get_records_dashboard)
    diagnostics=await read(routes.get_diagnostics)
    expected=local['total']
    assert expected['input_tokens']==120 and expected['output_tokens']==7
    assert local['usage']['deepseek']['completed_rounds']==1
    assert status['diagnostics']['usage_summary']==expected
    assert dashboard['diagnostics']['usage_summary']==expected
    assert diagnostics['summary']['usage_summary']==expected
    assert official['accounts'][0]['local_usage']['input_tokens']==120
asyncio.run(run())
assert 'kiro_byo' not in sys.modules
'''
    result=subprocess.run([sys.executable,'-I','-c',code,str(root),str(tmp_path)],capture_output=True,text=True,timeout=40)
    assert result.returncode==0,result.stdout+result.stderr
