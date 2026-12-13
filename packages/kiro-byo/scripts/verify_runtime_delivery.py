"""Verify an extracted installed Crew package using actual response and JS code.
Usage: PYTHONPATH=src python scripts/verify_runtime_delivery.py /path/to/kiro_crew
No writes to supplied package; no config, credentials or live provider calls.
Requires aiohttp, Node; optionally brotli for pre-patch evidence.
"""
import asyncio
import gzip
import json
import re
import subprocess
import sys
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from kiro_byo.host import crew_asset_delivery as delivery, model_labels as labels

async def main(crew):
    owner = crew / delivery.OWNER[len(delivery.PREFIX):]
    original = owner.read_text(encoding='utf-8')
    updated = delivery.patch_owner(original)
    pool = ThreadPoolExecutor(4)
    # Isolate the actual static response module from unrelated gateway startup.
    conditional = types.ModuleType('kiro_crew.dashboard.conditional_get')
    exec(compile((crew/'dashboard'/'conditional_get.py').read_text(), str(crew/'dashboard'/'conditional_get.py'), 'exec'), conditional.__dict__)
    executors = types.ModuleType('kiro_crew.executors');executors.static_asset_executor=lambda:pool
    sys.modules[conditional.__name__]=conditional;sys.modules[executors.__name__]=executors
    namespace={'__name__':'crew_actual_response'}
    exec(compile(updated,str(owner),'exec'),namespace)
    Response=namespace['DistFileResponse']
    dist=crew/'static'/'dist'
    report=labels.dashboard_effort_report(crew)
    modules=sorted(set(report['editor_v3']+report['catalog_metadata']+report['catalog_refresh']+report['profile_capabilities']+report['turn_model_display']+report['editor_display']))
    assert len(modules)>=3, modules
    paths={Path(rel).name:crew/rel for rel in modules}
    # Also verify that a genuinely untouched asset keeps native encoding.
    for path in (dist/'assets').glob('*.js'):
        if path.name not in paths and path.with_name(path.name+'.gz').is_file():
            untouched=path;break
    paths[untouched.name]=untouched
    async def serve(request):
        response=Response(paths[request.match_info['name']]);response.headers['Cache-Control']='public, max-age=31536000, immutable';return response
    app=web.Application();app.router.add_get('/assets/{name}',serve)
    count=0
    try:
        async with TestClient(TestServer(app), auto_decompress=False) as client:
            for name,path in paths.items():
                is_patched=name!=untouched.name
                for enc in ('br, gzip','gzip','identity'):
                    async with client.get('/assets/'+name+'?kiro-byo-asset=verification',headers={'Accept-Encoding':enc}) as response:
                        body=await response.read();assert response.status==200
                        if is_patched:
                            assert body==path.read_bytes(), (name,enc)
                            assert response.headers.get('Content-Encoding') is None
                            assert response.headers['Cache-Control']=='no-store'
                        else:
                            assert response.headers['Cache-Control'].endswith('immutable')
                            if enc=='gzip':
                                assert response.headers.get('Content-Encoding')=='gzip'
                                assert gzip.decompress(body)==path.read_bytes()
                            if enc=='identity': assert body==path.read_bytes()
                        count+=1
        print('actual Crew HTTP responses passed:',count)
        # Execute the precise patched declaration from the real compiled Bot
        # hook, not a handwritten equivalent. Supply deterministic model rows.
        editor=crew/report['editor_v3'][0];source=editor.read_text()
        marker=labels._BOT_EFFORT_V3;at=source.index(marker)
        start=source.rfind(',',0,at)+1
        end=source.index(',z=(0,y.useCallback)',at)
        declaration=source[start:end]
        assert declaration.startswith('Rt=') and ',zt=' in declaration
        js='''const levels=['minimal','low','medium','high','xhigh','max'];
function read(w,Lt,rows){let T={data:rows},se=()=>false;let '''+declaration+''';return [Rt,zt]}
for(let n=0;n<=6;n++){let expected=levels.slice(0,n);let out=read({models_backend:'kiro-byo',effort_supported:false},'model',[{name:'model',kiro_byo_pin_effort_levels:expected}]);if(JSON.stringify(out)!==JSON.stringify([n>0,expected]))throw Error(JSON.stringify(out));}
let type=read({models_backend:'kiro-byo',effort_supported:true},'kiro-byo-type:tiga:multi',[{name:'kiro-byo-type:tiga:multi',kiro_byo_pin_effort_levels:[]}]);if(JSON.stringify(type)!=='[false,[]]')throw Error('Type');
console.log('actual compiled Bot editor: 0–6 levels + Type passed')'''
        subprocess.run(['node','-e',js],check=True)
        from kiro_byo.host import crew_model_ui_contract as ui
        profile=(crew/report['profile_capabilities'][0]).read_text()
        assert ui.LEVEL_RESOLVER in profile
        at=profile.index('_kiroByoLevelsFor=model=>'); end=profile.index(',_kiroByoDisplay=',at)
        declaration=profile[at:end]
        js="const levels=['minimal','low','medium','high','xhigh','max'];"+"function read(model,backend,rows){let _kiroByoBackend=backend,B='',j={data:rows},P={};const "+declaration+";return _kiroByoLevelsFor(model)};"+"for(let n=0;n<=6;n++){let expected=levels.slice(0,n);if(JSON.stringify(read('m','kiro-byo',[{name:'m',kiro_byo_pin_effort_levels:expected}]))!==JSON.stringify(expected))throw Error('profile '+n)};if(read('m','kas',[])!==undefined)throw Error('native route');if(read('kiro-byo-type:tiga:multi','kiro-byo',[]).length)throw Error('Type');console.log('actual profile model resolver: 0–6, native route, Type passed');"
        subprocess.run(['node','-e',js],check=True)
        footer=(crew/report['turn_model_display'][0]).read_text()
        assert ui.DISPLAY_RESOLVER in footer
        marker=footer.index(ui.DISPLAY_RESOLVER)
        start=marker;end=footer.index(',` ·`]',start)
        expr=footer[start:end]
        # Execute exact native render expression against protocol IDs.
        js="function display(model){let De={model},r0=x=>x;return "+expr+"};if(display('kiro-byo-type:tiga:multi')!=='Multi Type'||display('native.model')!=='native.model')throw Error('footer');console.log('actual native footer label passed');"
        subprocess.run(['node','-e',js],check=True)
    finally:
        pool.shutdown(wait=True)

if __name__=='__main__':
    asyncio.run(main(Path(sys.argv[1])))
