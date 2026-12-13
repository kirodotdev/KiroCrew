"""Offline source seam and 0–6 model-declared effort contract, not Windows E2E."""
import sys
from types import SimpleNamespace, ModuleType
import pytest
from kiro_byo.config import ModelSpec
from kiro_byo.host.crew_model_effort import native_pin_levels, project_resolved_model
from kiro_byo.cardinal.reasoning_options import ReasoningOptionsMixin
from kiro_byo.host.crew_pin_effort_patch import (validate_pin, precheck, storage_value,
    patch_owner, RECORDS, UPDATE, FIELDS, _RECORD_PRE, _RECORD_LOCK,
    _UPDATE_PRE, _UPDATE_WORKER, _UPDATE_LOCK)
from kiro_byo.host.crew_patch_common import PatchError

LEVELS=('minimal','low','medium','high','xhigh','max')
NATIVE=set(LEVELS[1:])|{''}

def native(raw):
    return None if isinstance(raw,str) and raw.strip() in NATIVE else 'native rejects'

@pytest.mark.parametrize('count',range(7))
def test_declaration_to_editor_save_and_acp(count,monkeypatch):
    module=ModuleType('kiro_crew.config.sections_agent_fields')
    module._KIRO_BYO_MODEL_PIN_SCHEMA=2
    monkeypatch.setitem(sys.modules,module.__name__,module)
    levels=LEVELS[:count]
    model=ModelSpec('fixture','Fixture','m','m',effort_supported_levels=levels)
    catalog=SimpleNamespace(public_models=[('m',model)],mode_pack='core',mode_type='')
    assert model.selectable_effort_levels==levels
    assert native_pin_levels(model,NATIVE)==list(levels)
    assert project_resolved_model({'harness':'kiro-byo','model':'m'},catalog,NATIVE)['effort_levels']==list(levels)
    for val in LEVELS:
        assert (validate_pin(val,'m','kiro-byo',native,catalog=catalog) is None)==(val in levels)
    for val in ('','  '):
        assert validate_pin(val,'m','kiro-byo',native,catalog=catalog) is None
    assert validate_pin('minimal','m','kas',native,catalog=catalog)=='native rejects'
    assert validate_pin('low','kiro-byo-type:tiga:multi','kiro-byo',native,catalog=catalog)
    assert validate_pin('bogus','m','kiro-byo',native,catalog=catalog)
    options=ReasoningOptionsMixin._effort_config(model,'')
    assert ([x['value'] for x in options['options']] if options else [])==list(levels)


def test_storage_read_preserves_supported_pin_vocabulary():
    source='def is_valid_effort(v): return v in '+repr(NATIVE-{''})+'\n'+'def coerce_effort(raw):\n    if isinstance(raw, str):\n        val = raw.strip()\n        if val and is_valid_effort(val):\n            return val\n    return ""\n'
    source += 'def worker_session_defaults(crew: "KiroCrewAgentConfig"):\n    worker_effort = coerce_effort(crew.worker_reasoning_effort)\n    return crew.model, worker_effort or coerce_effort(crew.reasoning_effort)\n'
    source = 'from __future__ import annotations\n' + source
    patched=patch_owner(FIELDS,source)
    assert patch_owner(FIELDS,patched)==patched
    ns={};exec(patched,ns)
    assert ns['coerce_effort']('minimal')==''
    assert ns['_byo_coerce_crew_pin']('minimal','m','kiro-byo')=='minimal'
    assert ns['_byo_coerce_crew_pin']('minimal','m','kas')==''
    assert ns['_byo_coerce_crew_pin']('minimal','kiro-byo-type:tiga:multi','kiro-byo')==''
    assert ns['coerce_effort']('invalid')==''
    assert not ns['is_valid_effort']('minimal')  # native enum untouched


def test_create_update_owner_contracts_and_fixed_point():
    record='def create():\n'+_RECORD_PRE+'    if True:\n'+_RECORD_LOCK+'        pass\n'
    update='def update():\n'+_UPDATE_PRE+'        pass\n    if "worker_reasoning_effort" in body:\n'+_UPDATE_WORKER+'        pass\n    if True:\n        try:\n            checked_model = "m"\n            checked_worker = "m"\n'+_UPDATE_LOCK+'        pass\n'
    update += '\ndef _effort_inputs(crew):\n    return (crew.kiro_agent, coerce_effort(crew.reasoning_effort))\n'
    for owner,source in ((RECORDS,record),(UPDATE,update)):
        patched=patch_owner(owner,source)
        assert '_byo_validate_pin' in patched
        assert patch_owner(owner,patched)==patched
        with pytest.raises(PatchError):
            patch_owner(owner,source.replace('_crew_effort_rejected','changed'))
    assert precheck('minimal',native) is None
    assert precheck('bad',native)=='native rejects'
