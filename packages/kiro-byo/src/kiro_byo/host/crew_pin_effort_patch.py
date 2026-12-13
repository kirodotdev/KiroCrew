"""Crew RC1 Bot/Worker pin storage seam; no global native effort enum mutation.

Validation of a BYO pin is against its concrete model, under the existing
Crew config lock and after the existing entitlement checks. Unknown host
shapes are refused. Older hosts without these owners retain native storage.
"""
from __future__ import annotations

import ast
from .crew_patch_common import PatchError

PREFIX = 'src/kiro_crew/'
RECORDS = PREFIX + 'dashboard/agent_admin/crew_records.py'
UPDATE = PREFIX + 'dashboard/agent_admin/crew_update.py'
FIELDS = PREFIX + 'config/sections_agent_fields.py'
LOADER = PREFIX + 'config/loader_pipeline.py'
RESOLVER = PREFIX + 'config/loader_config.py'
WORKER = PREFIX + 'dashboard/session_control_parts/session_create.py'
OWNERS = (RECORDS, UPDATE, FIELDS, LOADER, RESOLVER, WORKER)
LEGACY_MARK = '# Kiro BYO: model-scoped pin schema v1'
MARK = '# Kiro BYO: model-scoped pin schema v2'


def storage_value(value):
    from ..models.model_intelligence import _MANUAL_LEVELS
    return isinstance(value, str) and value in _MANUAL_LEVELS


def precheck(raw, native):
    if isinstance(raw, str) and storage_value(raw.strip()):
        return None  # final route/model validation is performed under lock
    return native(raw)


def validate_pin(raw, model, backend, native, *, catalog=None):
    if backend != 'kiro-byo' or not isinstance(raw, str) or not raw.strip():
        return native(raw)
    if catalog is None:
        from ..config import load_catalog_config
        from ..paths import use_app_home
        from kiro_crew.apps.manager import app_data_dir
        path = app_data_dir('kiro-byo') / 'config' / 'providers.json'
        try:
            with use_app_home(path.parents[1]):
                catalog = load_catalog_config(path)
        except Exception:
            return 'BYO model catalogue unavailable; reasoning_effort not saved'
    # Exact public ID, not a name or a fallback Type. Blank is inherit, not a pin.
    levels = next((m.selectable_effort_levels for key, m in catalog.public_models
                   if key == model), ())
    if raw.strip() in levels and storage_value(raw.strip()):
        return None
    return 'reasoning_effort not declared by the selected BYO model'


def _one(text, old, new):
    if text.count(old) != 1:
        raise PatchError('Crew model-scoped pin seam missing or ambiguous: ' + old.strip()[:90])
    return text.replace(old, new, 1)


_RECORD_PRE = '    effort_reason = _crew_effort_rejected(_raw_effort)\n'
_RECORD_PRE_NEW = ('    ' + MARK + '\n'
                   '    from kiro_byo.host.crew_pin_effort_patch import precheck as _byo_pin_precheck, validate_pin as _byo_validate_pin\n'
                   '    effort_reason = _byo_pin_precheck(_raw_effort, _crew_effort_rejected)\n')
_RECORD_LOCK = '        # Checked INSIDE the config lock, immediately before the binding is\n'
_RECORD_LOCK_NEW = '''        # Kiro BYO: validate the concrete model under Crew's existing config lock.
        _byo_pin_error = _byo_validate_pin(_raw_effort, model, _pin_entitlement_backend(cfg), _crew_effort_rejected)
        if _byo_pin_error:
            return web.json_response({"error": _byo_pin_error, "code": "invalid_reasoning_effort"}, status=400)
''' + _RECORD_LOCK
_UPDATE_PRE = '    if "reasoning_effort" in body:\n        effort_reason = _crew_effort_rejected(body["reasoning_effort"])\n'
_UPDATE_PRE_NEW = ('    ' + MARK + '\n'
                   '    from kiro_byo.host.crew_pin_effort_patch import precheck as _byo_pin_precheck, validate_pin as _byo_validate_pin\n'
                   '    if "reasoning_effort" in body:\n'
                   '        effort_reason = _byo_pin_precheck(body["reasoning_effort"], _crew_effort_rejected)\n')
_UPDATE_WORKER = '        effort_reason = _crew_effort_rejected(body["worker_reasoning_effort"])\n'
_UPDATE_WORKER_NEW = '        effort_reason = _byo_pin_precheck(body["worker_reasoning_effort"], _crew_effort_rejected)\n'
_UPDATE_LOCK = '        except CrewmateHarnessUnavailable as exc:\n            return web.json_response({"error": str(exc), "code": exc.code}, status=409)\n        agent = cfg.agents[name]\n'
_UPDATE_LOCK_NEW = '''            # Kiro BYO: check the actual pending pin/backend, not the old editor selection.
            if "reasoning_effort" in body and body["reasoning_effort"].strip():
                _byo_pin_error = _byo_validate_pin(body["reasoning_effort"], checked_model, _pin_entitlement_backend(cfg, name, pending_backend), _crew_effort_rejected)
                if _byo_pin_error:
                    return web.json_response({"error": _byo_pin_error, "code": "invalid_reasoning_effort"}, status=400)
            if "worker_reasoning_effort" in body and body["worker_reasoning_effort"].strip():
                _byo_pin_error = _byo_validate_pin(body["worker_reasoning_effort"], checked_worker or checked_model, _pin_entitlement_backend(cfg, name, pending_backend, for_workers=True), _crew_effort_rejected)
                if _byo_pin_error:
                    return web.json_response({"error": _byo_pin_error.replace("reasoning_effort", "worker_reasoning_effort"), "code": "invalid_worker_reasoning_effort"}, status=400)
''' + _UPDATE_LOCK
_FIELDS_OLD = '        if val and is_valid_effort(val):\n            return val\n'
_FIELDS_NEW = ('        ' + MARK + '\n'
               '        from kiro_byo.host.crew_pin_effort_patch import storage_value as _byo_storage_value\n'
               '        if val and (is_valid_effort(val) or _byo_storage_value(val)):\n            return val\n')
_FIELDS_FLAG = '\n# BYO pin storage capability (not a native provider effort enum).\n_KIRO_BYO_MODEL_PIN_SCHEMA = 1\n'


def coerce_stored_pin(raw, model, backend, native):
    """Decode only a concrete BYO crew pin; never widen native settings.

    The live catalogue is validated at write and ACP execution, not at generic
    config-file load (which must not recurse through the host App manager).
    """
    from ..protocol import parse_type_selection
    if backend != 'kiro-byo':
        return native(raw)
    if not isinstance(model, str) or not model.strip() or model.strip().lower() == 'auto' or parse_type_selection(model):
        return ''
    value = raw.strip() if isinstance(raw, str) else ''
    return value if storage_value(value) else ''


def reconcile_pin(body, field, stored, model, backend, native, *, changed):
    """Explicit invalid writes reject; implicit stale pins clear on route change."""
    if field in body:
        return validate_pin(body[field], model, backend, native)
    if changed and stored:
        error = validate_pin(stored, model, backend, native)
        if error:
            # Do not silently lose a pin if the catalogue couldn't be read.
            if 'catalogue unavailable' in error:
                return error
            body[field] = ''
    return None


_V1_PAIRS = {
    RECORDS: [(_RECORD_PRE, _RECORD_PRE_NEW), (_RECORD_LOCK, _RECORD_LOCK_NEW)],
    UPDATE: [(_UPDATE_PRE, _UPDATE_PRE_NEW), (_UPDATE_WORKER, _UPDATE_WORKER_NEW), (_UPDATE_LOCK, _UPDATE_LOCK_NEW)],
    FIELDS: [(_FIELDS_OLD, _FIELDS_NEW)],
}
_V2_UPDATE_LOCK = '            # Kiro BYO: validate explicit changes and reconcile inherited stale pins.\n            from kiro_byo.host.crew_pin_effort_patch import reconcile_pin as _byo_reconcile_pin\n            _prior = cfg.agents[name]\n            _dm_changed = harness_moves or checked_model != _prior.model\n            _worker_changed = _dm_changed or checked_worker != _prior.worker_model\n            if ("reasoning_effort" in body and body["reasoning_effort"].strip()) or ("reasoning_effort" not in body and _dm_changed and _prior.reasoning_effort):\n                _byo_pin_error = _byo_reconcile_pin(body, "reasoning_effort", _prior.reasoning_effort, checked_model, _pin_entitlement_backend(cfg, name, pending_backend), _crew_effort_rejected, changed=_dm_changed)\n                if _byo_pin_error:\n                    return web.json_response({"error": _byo_pin_error, "code": "invalid_reasoning_effort"}, status=400)\n            if ("worker_reasoning_effort" in body and body["worker_reasoning_effort"].strip()) or ("worker_reasoning_effort" not in body and _worker_changed and _prior.worker_reasoning_effort):\n                _byo_pin_error = _byo_reconcile_pin(body, "worker_reasoning_effort", _prior.worker_reasoning_effort, checked_worker or checked_model, _pin_entitlement_backend(cfg, name, pending_backend, for_workers=True), _crew_effort_rejected, changed=_worker_changed)\n                if _byo_pin_error:\n                    return web.json_response({"error": _byo_pin_error.replace("reasoning_effort", "worker_reasoning_effort"), "code": "invalid_worker_reasoning_effort"}, status=400)\n' + _UPDATE_LOCK

# Keep Crew's generic coerce_effort unchanged. Explicit crew-only readers use a
# second function, with the stored model and harness identity as inputs.
_V2_FLAG = '\n' + MARK + '\n_KIRO_BYO_MODEL_PIN_SCHEMA = 2\n'
_V2_FIELDS = """def _byo_coerce_crew_pin(raw, model, backend):
    from kiro_byo.host.crew_pin_effort_patch import coerce_stored_pin
    return coerce_stored_pin(raw, model, backend, coerce_effort)


"""
_SCOPED = {
    RECORDS: [(_RECORD_PRE, _RECORD_PRE_NEW), (_RECORD_LOCK, _RECORD_LOCK_NEW.replace("_pin_entitlement_backend(cfg)", '_pin_entitlement_backend(cfg) if _raw_effort.strip() else ""'))],
    UPDATE: [(_UPDATE_PRE,_UPDATE_PRE_NEW), (_UPDATE_WORKER,_UPDATE_WORKER_NEW), (_UPDATE_LOCK,_V2_UPDATE_LOCK),
             ('return (crew.kiro_agent, coerce_effort(crew.reasoning_effort))', 'return (crew.kiro_agent, crew.reasoning_effort)')],
    FIELDS: [('def worker_session_defaults(crew: "KiroCrewAgentConfig")', _V2_FIELDS+'def worker_session_defaults(crew: "KiroCrewAgentConfig", *, backend: str = "")'),
             ('coerce_effort(crew.worker_reasoning_effort)', '_byo_coerce_crew_pin(crew.worker_reasoning_effort, crew.worker_model or crew.model, backend or crew.acp_backend)'),
             ('coerce_effort(crew.reasoning_effort)', '_byo_coerce_crew_pin(crew.reasoning_effort, crew.model, backend or crew.acp_backend)')],
    LOADER: [('    raw_agents = data.get("agents", {})\n    agents: dict[str, KiroCrewAgentConfig] = {}', '    _byo_agent_config = _build_agent_config(agent_data)\n    raw_agents = data.get("agents", {})\n    agents: dict[str, KiroCrewAgentConfig] = {}'),
             ('agent=_build_agent_config(agent_data),', 'agent=_byo_agent_config,'),
             ('                raw_worker_model = crew.get("worker_model")', '                '+MARK+'\n                from kiro_byo.host.crew_pin_effort_patch import coerce_stored_pin as _byo_coerce_stored_pin\n                _byo_backend = crew.read("acp_backend", _safe_str).strip() or _byo_agent_config.member_acp_backend\n                raw_worker_model = crew.get("worker_model")'),
             ('coerce_effort(crew.get("reasoning_effort"))', '_byo_coerce_stored_pin(crew.get("reasoning_effort"), raw_model, _byo_backend, coerce_effort)'),
             ('coerce_effort(crew.get("worker_reasoning_effort"))', '_byo_coerce_stored_pin(crew.get("worker_reasoning_effort"), raw_worker_model or raw_model, _byo_backend, coerce_effort)')],
    RESOLVER: [('        return coerce_effort(crew.reasoning_effort) if crew is not None else ""', '        '+MARK+'\n        from kiro_byo.host.crew_pin_effort_patch import coerce_stored_pin as _byo_coerce_stored_pin\n        return _byo_coerce_stored_pin(crew.reasoning_effort, crew.model, crew.acp_backend or self.agent.member_acp_backend, coerce_effort) if crew is not None else ""'),
               ('pinned = coerce_effort(crew.reasoning_effort)', 'pinned = self.crew_pinned_effort(agent, crew_agent)')],
    WORKER: [('            worker_model, worker_effort = worker_session_defaults(crewmate)\n            explicit_worker_effort = coerce_effort(crewmate.worker_reasoning_effort)', '            '+MARK+'\n            from kiro_byo.host.crew_pin_effort_patch import coerce_stored_pin as _byo_coerce_stored_pin\n            _byo_backend = crewmate.acp_backend or cfg.agent.member_acp_backend\n            worker_model, worker_effort = worker_session_defaults(crewmate, backend=_byo_backend)\n            explicit_worker_effort = _byo_coerce_stored_pin(crewmate.worker_reasoning_effort, crewmate.worker_model or crewmate.model, _byo_backend, coerce_effort)')],
}

# Worker dispatch accepts expanded vocabulary provisionally, then validates
# against the selected child route after Crew's existing entitlement checks.
_SCOPED[WORKER] += [
    ('    if reasoning_effort is not None and reasoning_effort != "":\n        if not is_valid_effort(reasoning_effort):',
     '    from kiro_byo.host.crew_pin_effort_patch import storage_value as _byo_storage_value, validate_pin as _byo_validate_child_pin\n    _byo_inherited_backend = ""\n    if reasoning_effort is not None and reasoning_effort != "":\n        if not is_valid_effort(reasoning_effort) and not _byo_storage_value(reasoning_effort):'),
    ('                reasoning_effort = worker_effort\n                inherited_fields.append("reasoning_effort")',
     '                reasoning_effort = worker_effort\n                _byo_inherited_backend = _byo_backend\n                inherited_fields.append("reasoning_effort")'),
    ('    effort_name = reasoning_effort or ""',
     '''    if reasoning_effort:
        _byo_child_route = backend_to_stored(child_backend)
        _byo_inherited = "reasoning_effort" in inherited_fields
        _byo_child_error = None
        if _byo_child_route == "kiro-byo":
            _byo_child_error = _byo_validate_child_pin(reasoning_effort, model_name, _byo_child_route, lambda value: None if is_valid_effort(value) else "invalid effort")
        elif _byo_inherited and _byo_inherited_backend == "kiro-byo":
            _byo_child_error = "BYO effort cannot cross into another harness"
        elif not is_valid_effort(reasoning_effort):
            _byo_child_error = "invalid effort for selected harness"
        if _byo_child_error:
            if not _byo_inherited:
                raise SessionControlError(_byo_child_error, code="effort_rejected")
            inherited_fields.remove("reasoning_effort")
            reasoning_effort = ""
    effort_name = reasoning_effort or ""'''),
]


def patch_owner(relative, text):
    text = text.replace('\r\n','\n')
    pairs = _SCOPED[relative]
    if relative == LOADER and MARK in text:
        bad = '_byo_backend = crew.read("acp_backend", _safe_str).strip() or cfg.agent.member_acp_backend'
        if bad in text:
            for old, new in reversed(pairs[2:]):
                text = _one(text, new.replace('_byo_agent_config.member_acp_backend', 'cfg.agent.member_acp_backend'), old)
    if MARK in text:
        if not all(text.count(new) == 1 for _, new in pairs) or (relative == FIELDS and text.count(_V2_FLAG) != 1):
            raise PatchError('partial BYO model pin patch v2')
        return text
    if LEGACY_MARK in text:
        if relative not in _V1_PAIRS:
            raise PatchError('unexpected legacy pin owner')
        for old, new in reversed(_V1_PAIRS[relative]):
            text = _one(text, new.replace(MARK, LEGACY_MARK), old)
        if relative == FIELDS:
            text = _one(text, _FIELDS_FLAG, '')
        if LEGACY_MARK in text:
            raise PatchError('partial legacy pin owner')
    ast.parse(text)
    for old,new in pairs:
        text = _one(text, old, new)
    if relative == FIELDS:
        text += _V2_FLAG
    compile(text, relative, 'exec')
    return text


