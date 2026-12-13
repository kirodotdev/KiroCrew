"""Exercise real RC5 source seams, per-turn classification and isolation."""
import asyncio
from contextvars import ContextVar
from dataclasses import replace
import json
import os
from pathlib import Path
from types import SimpleNamespace
import textwrap
import zipfile
import pytest
from kiro_byo.host import crew_utility_identity as bridge, crew_background_budget as budget
from kiro_byo.host.backend_patch import inspect, patch_text
from kiro_byo.host.crew_patch_common import PatchError
from kiro_byo.diagnostics.utility_purpose import (admitted_utility_purpose, MEMORY_PURPOSES,
    KNOWLEDGE_PURPOSES, PURPOSES, PURPOSE_SOURCE, utility_output_budget)
from kiro_byo.diagnostics.resource_attribution import attribute_session, public_attribution, SOURCE_GROUPS, SOURCES
from kiro_byo.diagnostics.telemetry import TurnTelemetryStore
from kiro_byo.cardinal.background_reasoning import background_round_controls
from kiro_byo.config import ProviderSpec
from test_0103_utility_identity import session, model
from crew_utility_source_fixture import previous_patch_state


def test_all_native_lite_purposes_classify_once(tmp_path):
    assert len(PURPOSES)==39
    assert len(SOURCE_GROUPS)==6
    assert set().union(*SOURCE_GROUPS.values())==SOURCES
    assert sum(map(len,SOURCE_GROUPS.values()))==len(SOURCES)==23
    rows=[]
    for purpose in sorted(PURPOSES):
        s=session(purpose)
        s.host_options=replace(s.host_options,confirmed=True,attribution_channel='background')
        assert admitted_utility_purpose(s,{'_meta':{'kiro':{'byoUtilitySurface':purpose}}})==purpose
        source,basis,parent=attribute_session(s)
        assert source==PURPOSE_SOURCE.get(purpose,'background')
        row=public_attribution({'request_source':source,'request_source_basis':basis,'request_utility_purpose':purpose,'input_tokens':10,'output_tokens':2})
        assert row['request_utility_purpose']==purpose
        assert row['request_source_group']==('chat' if source == 'native_decision' else 'knowledge' if source in {'consolidation','knowledge'} else 'system')
        rows.append(row)
    result=TurnTelemetryStore(tmp_path/'ledger.jsonl').summary(rows=rows)
    for key in ('turns','input_tokens','output_tokens'):
        assert sum(b[key] for b in result['by_request_group'].values())==result[key]
        assert sum(b[key] for b in result['by_request_purpose'].values())==result[key]
        assert sum(b[key] for b in result['by_request_source'].values())==result[key]
    assert len(result['by_request_group'])==6


@pytest.mark.parametrize('purpose',sorted(MEMORY_PURPOSES|KNOWLEDGE_PURPOSES|{'wake_judge','suggestions','slack_code_channel_router'}))
def test_complex_tasks_never_receive_small_output_or_thinking_override(purpose):
    s=session(purpose);m=model();p=ProviderSpec('mimo','MiMo','xiaomi-mimo-chat','https://example.invalid/v1','',(m,))
    assert utility_output_budget(s,p,m,'off','',role='lead',tools=[])==(p,m,0)
    assert background_round_controls(s,m,p.type,'on','',role='lead')[:2]==('on','')


def test_external_title_budget_and_no_foreground_override():
    s=session('external_auto_title');m=model();p=ProviderSpec('mimo','MiMo','xiaomi-mimo-chat','https://example.invalid/v1','',(m,))
    assert background_round_controls(s,m,p.type,'on','',role='lead')[:2]==('off','')
    assert utility_output_budget(s,p,m,'off','',role='lead',tools=[])[2]==128
    s.active_workload='chat'
    assert utility_output_budget(s,p,m,'off','',role='lead',tools=[])[2]==0
    s.host_options=replace(s.host_options,attribution_channel='cron')
    s.active_utility_purpose='knowledge_extraction'
    assert attribute_session(s)[0]=='cron'
    assert public_attribution({'request_source':'cron','request_source_basis':'host_channel','request_utility_purpose':'knowledge_extraction'})['request_utility_purpose']==''


def test_scoped_detail_concurrent_nested_and_cancelled():
    ns={'ContextVar':ContextVar}
    exec(bridge.DETAIL_HELPER,ns)
    helper=ns['_byo_scoped_utility'];ctx=ns['_byo_utility_detail'];seen=[]
    async def inner(expected,fail=False):
        await asyncio.sleep(0)
        assert ctx.get()==expected
        seen.append(expected)
        if fail: raise asyncio.CancelledError
        return ctx.get()
    async def outer():
        assert await helper('memory_kind_label',inner,'memory_kind_label')=='memory_kind_label'
        assert ctx.get()=='skill_detection'
        return await inner('skill_detection')
    async def main():
        results=await asyncio.gather(helper('skill_detection',outer),helper('knowledge_source_summary',inner,'knowledge_source_summary'))
        assert results==['skill_detection','knowledge_source_summary']
        with pytest.raises(asyncio.CancelledError):await helper('member_lessons_export',inner,'member_lessons_export',True)
        assert ctx.get()==''
    asyncio.run(main())
    assert set(seen)=={'memory_kind_label','skill_detection','knowledge_source_summary','member_lessons_export'}


@pytest.mark.parametrize("archive_env", ["BYO_CREW_SOURCE_ZIP", "BYO_CREW_RC5_SOURCE_ZIP"])
def test_actual_rc5_extended_source_and_v1_migration(archive_env):
    archive=os.getenv(archive_env)
    if not archive: pytest.skip('Crew source archive not supplied')
    with zipfile.ZipFile(archive) as z:
        for name in (budget.OWNER,*bridge.OWNERS,*bridge.EXTRA_OWNERS):
            original=z.read(name.removeprefix('src/')).decode('utf-8-sig').replace('\r\n','\n').replace('\r','\n')
            supplied=original
            if archive_env == 'BYO_CREW_SOURCE_ZIP' and inspect(name,supplied).state == 'patched':
                original=previous_patch_state(name,supplied)
                assert patch_text(name,original)==supplied
            new=patch_text(name,original)
            assert new!=original
            assert patch_text(name,new)==new
            assert inspect(name,new).state=='patched'
            compile(new,name,'exec')
            if name==budget.OWNER:
                assert bridge.DETAIL_MARK in new and bridge.YIELD_NEW.replace(bridge._BG_SCOPE_OLD,bridge._BG_SCOPE_NEW) in new
                assert patch_text(name,previous_patch_state(name,new))==new
            elif name==bridge.PROMPT:
                assert patch_text(name,bridge._patch_identity_owner(name,original))==new
                assert bridge.WIRE_DETAIL in new
            elif name in bridge.EXTRA_OWNERS:
                old,new_anchor=bridge.EXTRA_PATCHES[name][0]
                # A partially changed owned call must not silently apply.
                with pytest.raises(PatchError): patch_text(name,new.replace(new_anchor,new_anchor.replace('kiro_byo','broken'),1))
