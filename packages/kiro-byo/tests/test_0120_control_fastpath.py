"""Control reads must not queue behind inference, acquire secrets or fake KAS."""
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from zipfile import ZipFile
import pytest
from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.host import crew_utility_identity as bridge
from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from test_0103_utility_identity import session


def frame(i, method, params):
    return {"jsonrpc":"2.0","id":i,"method":method,"params":params}


def test_control_read_bypasses_full_pool(monkeypatch):
    wire=io.StringIO()
    incoming=[frame(1,'initialize',{}),frame(2,'_kiro/configuration/getState',{'observer':'connection'}),frame(3,'_kiro/configuration/getState',{'observer':'session'})]
    server=AcpServer(stdin=io.StringIO(''.join(json.dumps(x)+'\n' for x in incoming)),stdout=wire)
    monkeypatch.setattr(server,'_config',lambda:pytest.fail('control read must not touch config or secrets'))
    for _ in range(32): assert server._inbound_slots.acquire(blocking=False)
    assert server.run()==0
    rows={x['id']:x for x in map(json.loads,wire.getvalue().splitlines())}
    assert rows[2]['result']=={'view':{'observer':'connection'},'settings':[]}
    assert rows[3]['error']['code']==-32602
    kiro=rows[1]['result']['agentCapabilities']['_meta']['kiro']
    assert not kiro.get('sharedModelPicker') and not kiro.get('configurationState')


def test_real_child_control_with_invalid_config(tmp_path):
    (tmp_path/'config').mkdir();(tmp_path/'config/providers.json').write_text('invalid json')
    source=Path(__file__).resolve().parents[1]/'src'
    requests=[frame(1,'initialize',{'protocolVersion':1}),frame(2,'_kiro/configuration/getState',{'observer':'connection'}),frame(3,'session/new',{'cwd':str(tmp_path),'mcpServers':[]})]
    result=subprocess.run([sys.executable,'-u','-m','kiro_byo','acp'],input=''.join(json.dumps(x)+'\n' for x in requests),text=True,capture_output=True,timeout=10,env={**os.environ,'PYTHONPATH':str(source),'KIRO_BYO_HOME':str(tmp_path)})
    assert result.returncode==0,result.stderr
    rows={x['id']:x for x in map(json.loads,result.stdout.splitlines()) if 'id' in x}
    assert rows[2]['result']['settings']==[] and rows[3]['error']['code']==-32602
    assert 'harness=kiro-byo' in result.stderr and 'method=_kiro/configuration/getState' in result.stderr


def test_catalogue_filter_matches_previous_behavior():
    providers=tuple(ProviderSpec(f'p{i}',f'Provider {i}','openai-compatible','https://example.invalid/v1','',tuple(ModelSpec(f'p{i}',f'Provider {i}',f'm{j}',f'Shared {j}') for j in range(40))) for i in range(3))
    cfg=KiroByoConfig(providers,mode_pack='core'); s=session();s.model=cfg.public_models[-1][0]
    old=AcpServer.models_payload(s.model,cfg,include_types=False)
    old['availableModels']=[x for x in old['availableModels'] if cfg.resolve_model(x['modelId']) is not None]
    assert AcpServer._session_models_payload(s,cfg)==old
    assert len(old['availableModels'])==120 and len({x['modelId'] for x in old['availableModels']})==120
    s.model='auto';assert AcpServer._session_models_payload(s,cfg)['currentModelId']==''


def test_real_crew_timeout_provenance():
    archive=os.getenv('BYO_CREW_SOURCE_ZIP')
    if not archive:pytest.skip('Crew source not supplied')
    with ZipFile(archive) as z:
        old=z.read(bridge.CONTROL_WIRE_OWNER.removeprefix('src/')).decode('utf-8-sig')
    new=bridge.patch_control_wire(old)
    assert bridge.patch_control_wire(new)==new
    assert 'acp_control_provenance harness=%s pid=%s method=%s' in new
    assert bridge._one(new,bridge._CONTROL_NEW,bridge._CONTROL_OLD)==old.replace('\r\n','\n')
