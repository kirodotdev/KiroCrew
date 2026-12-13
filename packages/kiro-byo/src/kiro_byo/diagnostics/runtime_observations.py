"""Versioned, read-only observations of retained model adapter rounds.

No new persistence, model-quality scoring, authority or network attestation.
An adapter invocation may include multiple HTTP attempts or fail before HTTP.
Turn outcomes and round observations have different denominators; never add them.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from statistics import median
from typing import Any, Iterable, Mapping

from ..providers.usage_receipt import usage_facts

_VERSION = 1
_WORKLOADS = frozenset({'chat', 'background', 'knowledge.extract'})
_ROLES = frozenset({'lead', 'worker', 'subagent', 'review', 'compaction'})
_AUX_ROLES = frozenset({'subagent', 'review', 'compaction'})
_HOST_ROLES = frozenset({'bot', 'worker', 'conductor'})
_FAILURES = {
    'transport': 'transport', 'timeout': 'timeout', 'rate_limit': 'rate_limit',
    'overloaded': 'overloaded', 'auth': 'authentication', 'provider': 'provider_unspecified',
    'request_rejected': 'request_rejected', 'local_capacity': 'local_capacity',
    'local_wire_mismatch': 'local_contract', 'policy': 'local_contract',
    'validation': 'local_contract', 'control': 'host_control', 'protocol': 'protocol',
}
_TERMINALS = frozenset(f'provider.{scope}.{status}'
                       for scope in ('round', 'auxiliary')
                       for status in ('completed', 'failed', 'interrupted'))
_TURN_OUTCOMES = frozenset({'success', 'error', 'cancelled', 'interrupted'})
_CANCEL_SOURCES = {
    'client_session_close': 'host_session_close', 'client_session_cancel': 'host_cancel_request',
    'client_session_delete': 'host_session_delete', 'session_replaced': 'session_replaced',
    'server_shutdown': 'server_shutdown',
}


def _enum(value: Any, allowed: Any, fallback: str) -> str:
    return value if isinstance(value, str) and value in allowed else fallback


def _ms(value: Any) -> float | None:
    if type(value) not in (int, float):
        return None
    try:
        return round(float(value), 2) if 0 <= value <= 86_400_000 and math.isfinite(value) else None
    except OverflowError:
        return None


def _binding(value: Any) -> str:
    return value if isinstance(value, str) and re.fullmatch(r'[0-9a-f]{32}', value) else ''


def round_observation_fields(*, binding: str, workload: str, entered: bool | None,
                             elapsed_ms: float | None, queue_ms: float | None, host_role: str = "") -> dict[str, Any]:
    return {'observation_version': _VERSION, 'deployment_binding': _binding(binding),
            'workload': _enum(workload, _WORKLOADS, 'unknown'),
            'host_role': _enum(host_role, _HOST_ROLES, 'unknown'), 'adapter_entered': entered,
            'upstream_elapsed_ms': _ms(elapsed_ms) if entered is True else None,
            'local_queue_ms': _ms(queue_ms)}


def failure_observation_fields(exc: BaseException, session: Any, provider: Any, model: Any) -> dict[str, Any]:
    from ..models.deployment_binding import execution_binding
    captured = getattr(exc, 'round_observation', None)
    if isinstance(captured, dict) and captured.get('observation_version') == _VERSION:
        return round_observation_fields(binding=captured.get('deployment_binding', ''),
            workload=captured.get('workload', ''), entered=captured.get('adapter_entered'),
            elapsed_ms=captured.get('upstream_elapsed_ms'), queue_ms=captured.get('local_queue_ms'),
            host_role=captured.get('host_role', ''))
    # Admission rejects before the adapter. Other early/legacy exits lack a
    # trustworthy dispatch clock, so leave the measurements unknown.
    local = (getattr(exc, 'category', '') == 'local_capacity'
             or getattr(exc, 'transport_phase', '') == 'local_admission')
    return round_observation_fields(binding=execution_binding(provider, model),
        workload=getattr(session, 'active_workload', '') or 'chat', entered=False if local else None,
        elapsed_ms=None, queue_ms=getattr(exc, 'local_queue_ms', None) if local else None,
        host_role=confirmed_host_role(session))



def confirmed_host_role(session: Any) -> str:
    """Read the existing ACP projection; never infer host identity from a prompt."""
    from ..host.crew_session_options import options_for
    options = options_for(session)
    if getattr(options, 'crew_managed', False) and getattr(options, 'confirmed', False):
        return _enum(getattr(options, 'orchestration_role', ''), _HOST_ROLES, 'unknown')
    return 'unknown'


def auxiliary_observer(owner: Any, session: Any, provider: Any, model: Any, role: str):
    """Optional session-bound metadata callback; no independent task or log store.

    Only explicit auxiliary registry callers opt in. Main/relay rounds retain
    their existing events. The host's privacy floor applies both before and
    after the call, and no trace failure may change the provider outcome.
    """
    from ..host.crew_session_options import options_for
    from ..models.deployment_binding import execution_binding
    from ..providers.base import ProviderInterrupted
    from .runtime_trace import trace_mode

    try:
        if (role not in _AUX_ROLES or getattr(owner, 'runtime_trace', None) is None
                or getattr(session, 'host_options_pending', False)
                or not options_for(session).allows_runtime_evidence or trace_mode() == 'off'):
            return None
        binding = execution_binding(provider, model)
        host_role = confirmed_host_role(session)
        workload = getattr(session, 'active_workload', '') or 'chat'
    except Exception:
        return None  # Observation must never prevent model dispatch.

    def observe(entered: bool, elapsed_ms: float | None, queue_ms: float | None,
                error: Exception | None) -> None:
        try:
            if (getattr(session, 'host_options_pending', False)
                    or not options_for(session).allows_runtime_evidence or trace_mode() == 'off'):
                return
            cancel_event = getattr(session, 'cancel_event', None)
            cancelled = cancel_event is not None and cancel_event.is_set()
            source = getattr(session, 'cancel_source', '') if cancelled else ''
            source = _enum(source, _CANCEL_SOURCES, '')
            if error is None:
                status = 'completed'
            elif isinstance(error, ProviderInterrupted) or cancelled:
                status = 'interrupted'
            else:
                status = 'failed'
            data = {'provider_id': provider.id, 'model': model.model_id, 'role': role,
                    'requested_model': model.model_id,
                    **round_observation_fields(binding=binding, workload=workload, entered=entered,
                        elapsed_ms=elapsed_ms, queue_ms=queue_ms, host_role=host_role)}
            if status == 'failed':
                data['error_category'] = _enum(getattr(error, 'category', ''), _FAILURES, 'unknown')
            elif status == 'interrupted':
                data['cancel_source'] = source
            owner._runtime_event(f'provider.auxiliary.{status}', session, data=data)
        except Exception:
            pass
    return observe


def _identifier(value: Any) -> str:
    return value if isinstance(value, str) and 0 < len(value) <= 256 and value.isprintable() else ''


def retained_execution_evidence(events: Iterable[Mapping[str, Any]],
                                turns: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Project only terminal metadata. Old mixed-clock observations are excluded.

    Partition by configured connection, requested model, binding, role, workload.
    A blank binding remains explicitly historical/unbound. No join by model name,
    no extrapolation beyond retained events, no claims of successful task quality.
    """
    groups: dict[tuple[str, ...], dict[str, Any]] = {}
    legacy, invalid = 0, 0
    for row in events:
        if not isinstance(row, Mapping):
            continue
        name = _enum(row.get('event'), _TERMINALS, '')
        if not name:
            continue
        data = row.get('data')
        if not isinstance(data, Mapping):
            invalid += 1
            continue
        if type(data.get('observation_version')) is not int or data['observation_version'] != _VERSION:
            legacy += 1
            continue
        provider = _identifier(data.get('provider_id'))
        model = _identifier(data.get('requested_model') if name.endswith('.completed') else data.get('model'))
        if not provider or not model:
            invalid += 1
            continue
        binding = _binding(data.get('deployment_binding'))
        role = _enum(data.get('role'), _ROLES, 'unknown')
        workload = _enum(data.get('workload'), _WORKLOADS, 'unknown')
        host_role = _enum(data.get('host_role'), _HOST_ROLES, 'unknown')
        # Separate main-registry elapsed time from auxiliary dispatch time.
        scope = 'auxiliary_adapter_dispatch' if name.startswith('provider.auxiliary.') else 'main_registry_call'
        if (scope == 'auxiliary_adapter_dispatch' and role not in _AUX_ROLES
                or scope == 'main_registry_call' and role in _AUX_ROLES):
            invalid += 1
            continue
        key = (provider, model, binding, role, workload, host_role, scope)
        group = groups.setdefault(key, {'outcomes': Counter(), 'adapter_samples': 0,
            'adapter_elapsed': [], 'returned_elapsed': [], 'queue': [], 'entered_unknown': 0, 'not_entered': 0,
            'cancel_sources': Counter()})
        if name.endswith('.completed'):
            outcome = 'adapter_returned'
        elif name.endswith('.interrupted'):
            source = data.get('cancel_source')
            outcome = ('control_interrupted' if scope == 'auxiliary_adapter_dispatch'
                       and not (isinstance(source, str) and source in _CANCEL_SOURCES) else 'host_control')
            group['cancel_sources'][_CANCEL_SOURCES.get(source, 'unknown') if isinstance(source, str) else 'unknown'] += 1
        else:
            cat = data.get('error_category')
            outcome = _FAILURES.get(cat, 'unknown_failure') if isinstance(cat, str) else 'unknown_failure'
        group['outcomes'][outcome] += 1
        entered = data.get('adapter_entered')
        if entered is True:
            group['adapter_samples'] += 1
            elapsed = _ms(data.get('upstream_elapsed_ms'))
            if elapsed is not None:
                group['adapter_elapsed'].append(elapsed)
                if outcome == 'adapter_returned':
                    group['returned_elapsed'].append(elapsed)
        elif entered is False:
            group['not_entered'] += 1
        else:
            group['entered_unknown'] += 1
        queue = _ms(data.get('local_queue_ms'))
        if queue is not None:
            group['queue'].append(queue)
    models = []
    for (provider, model, binding, role, workload, host_role, scope), g in sorted(groups.items()):
        models.append({'provider_id': provider, 'model_id': model, 'deployment_binding': binding,
            'binding_scope': 'revision_scoped_not_attested' if binding else 'historical_unbound',
            'role': role, 'workload': workload, 'host_role': host_role, 'measurement_scope': scope,
            'outcomes': dict(g['outcomes']),
            'adapter_samples': g['adapter_samples'], 'not_entered': g['not_entered'],
            'entered_unknown': g['entered_unknown'], 'cancel_sources': dict(g['cancel_sources']),
            'adapter_elapsed_samples': len(g['adapter_elapsed']),
            'median_adapter_elapsed_ms': median(g['adapter_elapsed']) if g['adapter_elapsed'] else None,
            'returned_elapsed_samples': len(g['returned_elapsed']),
            'median_returned_adapter_elapsed_ms': median(g['returned_elapsed']) if g['returned_elapsed'] else None,
            'queue_samples': len(g['queue']),
            'median_local_queue_ms': median(g['queue']) if g['queue'] else None})
    turn_counts: Counter[str] = Counter()
    cancel_counts: Counter[str] = Counter()
    for row in turns:
        if not isinstance(row, Mapping) or row.get("accounting_only") is True:
            continue
        outcome = _enum(row.get('outcome'), _TURN_OUTCOMES, 'unknown')
        turn_counts[outcome] += 1
        if outcome == 'cancelled':
            source = row.get('cancel_source')
            cancel_counts[_CANCEL_SOURCES.get(source, 'unknown') if isinstance(source, str) else 'unknown'] += 1
    return {'version': _VERSION, 'scope': 'retained_session_model_adapter_rounds',
            'quality_verified': False, 'coverage': 'partial_not_http_attempts_or_task_success',
            'legacy_terminal_events': legacy, 'invalid_terminal_events': invalid,
            'models': models, 'turn_outcomes': dict(turn_counts), 'turn_cancel_sources': dict(cancel_counts)}


def record_auxiliary_usage(owner: Any, session: Any, provider: Any, usage: Any, role: str) -> None:
    """Returned review/compaction response, even if its result isn't applied."""
    try:
        owner._runtime_event("account.auxiliary.completed", session,
                             data={"provider_id": provider.id, "role": role, **usage_facts(usage)})
    except Exception:
        pass  # Optional diagnostics must never change execution or trigger retries.
