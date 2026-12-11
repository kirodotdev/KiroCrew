"""What a ``PUT /api/decisions/provider`` body names.

The route (``handlers/decisions.py``) writes an endpoint, a model and a timeout,
and takes none of them from the body: the body names a decision model by its id,
and this module builds the three values for it. That is what keeps a URL out of
the route.

Split from ``handlers/decisions.py`` for its size.
"""

from __future__ import annotations


def provider_target(body: object) -> tuple[str, str, int] | None:
    """``(endpoint, model, timeout_ms)`` for a valid body, else ``None``.

    A SageMaker body raises ``decisions_sagemaker.ProviderRefused`` naming what is
    wrong with it. A local preset's port is the gateway's to choose: the one already in use when
    the preset is running, else the preset's default, else any free port. It is
    never taken from the body. An entry an edition registered is named by its id
    alone, like a local preset. Filesystem and socket IO.
    """
    from kiro_crew.config.sections import (
        DECISION_PROVIDER_ENDPOINT_DEFAULT,
        DECISION_PROVIDER_MODEL_DEFAULT,
    )
    from kiro_crew.dashboard.handlers.decisions_entries import entry_target
    from kiro_crew.dashboard.handlers.decisions_sagemaker import (
        PRESET_SAGEMAKER,
        sagemaker_target,
    )
    from kiro_crew.decisions import local_models
    from kiro_crew.decisions.local_runtime import free_port, get_runtime

    if isinstance(body, dict) and body.get("preset") == PRESET_SAGEMAKER:
        return sagemaker_target(body)
    if not isinstance(body, dict) or set(body) != {"preset"}:
        return None
    preset = body.get("preset")
    if preset == local_models.PRESET_JEV:
        return DECISION_PROVIDER_ENDPOINT_DEFAULT, DECISION_PROVIDER_MODEL_DEFAULT, 1000
    if preset == local_models.PRESET_NONE:
        return local_models.ENDPOINT_NONE, DECISION_PROVIDER_MODEL_DEFAULT, 1000
    model = local_models.get(preset)
    if model is None:
        # Not a built-in id: a registered entry's, or nothing the route knows.
        return entry_target(body)
    from kiro_crew.decisions.local_runtime import STATE_RUNNING

    status = get_runtime().status()
    # Only a RUNNING server holds its port for itself. After an error -- a port
    # another program took, among others -- a retry probes again.
    if status["preset"] == model.id and status["state"] == STATE_RUNNING and status["port"]:
        port = int(status["port"])
    else:
        port = free_port(model.default_port)
    return local_models.endpoint_for(port), model.model, model.timeout_ms
