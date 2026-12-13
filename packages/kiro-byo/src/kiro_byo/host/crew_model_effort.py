"""Read-only model-scoped effort projection for Crew's native Bot editor.

The same selectable_effort_levels property backs ordinary Chat's cold bridge.
The editor uses the complete model declaration when the scoped storage seam
is installed. Older hosts must not advertise an unsavable value.
"""
from ..protocol import default_type_selection_id


def native_pin_levels(model, accepted_levels):
    from .crew_pin_effort_patch import storage_value
    try:
        from kiro_crew.config.sections_agent_fields import _KIRO_BYO_MODEL_PIN_SCHEMA
    except ImportError:
        _KIRO_BYO_MODEL_PIN_SCHEMA = 0
    levels = getattr(model, 'selectable_effort_levels', ())
    return list(dict.fromkeys(level for level in levels if level and (
        level in accepted_levels or (_KIRO_BYO_MODEL_PIN_SCHEMA in (1, 2) and storage_value(level))
    )))

def project_resolved_model(payload, catalog, accepted_levels):
    result = dict(payload)
    if payload.get('models_backend') not in (None, '', 'kiro-byo'):
        return result
    # Caller has verified the pin-catalogue route even when it equals the
    # global harness. Explicit identity prevents native UI guesses.
    result['models_backend'] = 'kiro-byo'
    result['kiro_byo_model_efforts'] = {
        key: native_pin_levels(model, accepted_levels)
        for key, model in catalog.public_models
    }
    # Keep Crew's native resolved-model fields accurate for the actual route.
    # Draft selections still use the editor catalogue, never this saved verdict.
    # A missing model is not evidence of a supported effort.
    # No rewrite of an explicit model or an official DM route. Keep protocol IDs.
    if catalog.mode_pack != 'core' and catalog.mode_type and catalog.public_models:
        default = default_type_selection_id(catalog)
        if not payload.get('harness') or payload.get('harness') == 'kiro-byo':
            for key in ('model', 'harness_model'):
                if key in result and str(result[key] or '').strip().lower() in ('', 'auto'):
                    result[key] = default
    served = result.get('harness_model') if 'harness_model' in result else result.get('model')
    levels = result['kiro_byo_model_efforts'].get(served)
    result['effort_supported'] = bool(levels)
    result['effort_levels'] = levels or []
    return result
