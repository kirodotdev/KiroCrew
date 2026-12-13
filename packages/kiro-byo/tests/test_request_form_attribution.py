"""Read the executed form from immutable telemetry, never the current mode."""
import json
import pytest
from kiro_byo.diagnostics.resource_attribution import record_form, public_attribution
from kiro_byo.diagnostics.record_quick import quick_turn_snapshot
from kiro_byo.diagnostics.record_center import records_snapshot
from kiro_byo.cardinal.management_composition import records_dashboard_snapshot
from kiro_byo.paths import use_app_home

@pytest.mark.parametrize('pack,policy', [('tiga',p) for p in ('sky','multi','power','glitter')]+[('dyna',p) for p in ('miracle','flash','strong')]+[('custom','new_form')])
@pytest.mark.parametrize('outcome', ['success','cancelled','failed'])
def test_routed_form_retained_on_fallback(pack,policy,outcome):
    row={'mode_pack':pack,'mode_type':policy,'outcome':outcome,'served_model':'unrelated-model', 'fallbacks':1,'request_source':'worker','request_source_basis':'host_role'}
    assert record_form(row)=={'kind':'form','pack':pack,'policy':policy,'basis':'turn_route'}
    assert public_attribution(row)['request_source']=='worker'
    assert 'request_form' not in row

@pytest.mark.parametrize('row,kind,basis', [
    ({'selection_kind':'concrete','mode_type':'concrete'}, 'direct','concrete_selection'),
    ({'selection_source':'background_type','selection_kind':'concrete','mode_type':'concrete','background_mode_pack':'tiga','background_mode_type':'multi'},'none','not_applicable'),
    ({'selection_source':'background_auto_old','background_mode_pack':'dyna','background_mode_type':'flash'},'none','not_applicable'),
    ({'selection_source':'background_type','selection_kind':'concrete','mode_type':'concrete','selection_requested':'kiro-byo-type:tiga:multi'},'none','not_applicable'),
    ({'selection_kind':'type','mode_type':'concrete'},'unknown','unknown'),
    ({'selection_kind':'concrete','mode_type':'concrete','background_mode_pack':'tiga','background_mode_type':'multi'},'unknown','unknown'),
    ({'mode_type':'concrete'},'unknown','unknown'),
    ({'served_model':'Sky','mode_pack':[],'mode_type':{}},'unknown','unknown'),
    ({'mode_pack':'tiga','mode_type':'../multi'},'unknown','unknown'),
    ({},'unknown','unknown')])
def test_evidence_boundaries(row,kind,basis):
    f=record_form(row)
    assert (f['kind'],f['basis'])==(kind,basis)


def test_preview_full_and_unified_identical_without_rewriting_journal(tmp_path):
    path=tmp_path/'data'/'telemetry'/'turns.jsonl'
    path.parent.mkdir(parents=True)
    rows=[{'timestamp':i+1,'turn_id':str(i),'outcome':'success','input_tokens':i+1,**row} for i,row in enumerate([
        {'mode_pack':'tiga','mode_type':'multi'},
        {'selection_kind':'concrete','mode_type':'concrete'},
        {'selection_source':'background_type','mode_type':'concrete','background_mode_pack':'dyna','background_mode_type':'strong'},
        {}])]
    raw=''.join(json.dumps(row)+'\n' for row in rows).encode();path.write_bytes(raw)
    with use_app_home(tmp_path):
        preview=quick_turn_snapshot()['diagnostics']
        full=records_dashboard_snapshot()['diagnostics']
        assert preview['turns']==full['turns']
        assert preview['summary']['input_tokens']==full['summary']['input_tokens']==10
        unified=records_snapshot(turns=rows,trace_rows=[],run_rows=[])['events']
        assert [e['request_form'] for e in reversed(unified)]==[t['request_form'] for t in preview['turns']]
    assert path.read_bytes()==raw
