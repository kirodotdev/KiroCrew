"""Bounded, local execution-time decisions over an already admitted Type.

No new provider calls, permission grants, or durable task graph changes. A
provider-private continuation, uncertain tool effects, or unknown capability
vetoes migration. Policy packs remain authoritative for eligible deployments.
"""
from __future__ import annotations

from ..host.crew_session_options import options_for
from .reasoning_control import effort_is_active
from ..providers.transport_binding import _effective_provider
from ..providers.base import ProviderError
from .context_budget import _token_estimate
from ..session.tool_transcript_repair import missing_tail_tool_results, MISSING_TOOL_RESULT
from .form_decision import replan_effort


def eligible(config, session, decision):
    from ..protocol import parse_type_selection
    selected = parse_type_selection(getattr(session, 'model', ''))
    return (getattr(config, 'form_decision_mode', '') == 'ai'
            and getattr(decision, 'selection_source', '') == 'ai_form_decision'
            and selected is not None and (selected.mode_id, selected.type_id) == (getattr(decision, 'pack', None), getattr(decision, 'policy', None))
            and not getattr(session, 'host_options_pending', False)
            and options_for(session).allows_learning
            and not options_for(session).orchestration_role
            and not options_for(session).side_read_only
            and not getattr(session, 'thinking_user_set', False)
            and not getattr(session, 'effort_user_set', False)
            and not session.cancel_event.is_set() and not session.steer_event.is_set())


def feedback_effort(model, session, profile, signals, thinking, baseline, previous,
                    *, event, progress_batches):
    """Use previous *completed* wire effort, not a fresh baseline on each step.

    Escalate a single declared step on a guard warning; decay toward the policy
    baseline only after two distinct, non-stagnant read batches. Never lower
    below the policy's baseline, alter a lock or change thinking mode here.
    """
    if (getattr(profile, 'effort', '') != 'adaptive_per_call'
            or getattr(session, 'thinking_user_set', False)
            or getattr(session, 'effort_user_set', False)
            or not effort_is_active(model, thinking)):
        return baseline
    levels = tuple(model.selectable_effort_levels)
    if baseline not in levels or previous not in levels:
        return replan_effort(model, session, profile, signals, thinking, baseline) if event == 'guard' else baseline
    index = max(levels.index(baseline), levels.index(previous))
    if event == 'guard':
        # An actual guard warning is stronger than the original task prior.
        index = min(index + 1, len(levels)-1)
    elif event == 'read_progress' and progress_batches >= 2:
        index = max(levels.index(baseline), index-1)
    return levels[index]


def portable_text_transcript(messages):
    """Strict whitelist; do not drop opaque keys or repair missing calls to switch."""
    if not messages or missing_tail_tool_results(messages):
        return False
    pending = set()
    for row in messages:
        if not isinstance(row, dict) or set(row) - {'role','content','tool_calls','tool_call_id'}:
            return False
        role = row.get('role')
        content = row.get('content')
        if role not in {'system','user','assistant','tool'} or (content is not None and not isinstance(content, str)):
            return False
        if role == 'tool':
            cid = row.get('tool_call_id')
            if not isinstance(cid, str) or cid not in pending or not isinstance(content, str) or MISSING_TOOL_RESULT in content:
                return False
            pending.remove(cid)
            continue
        if pending:
            return False
        calls = row.get('tool_calls', [])
        if not isinstance(calls, list) or (calls and role != 'assistant'):
            return False
        for call in calls:
            if not isinstance(call, dict) or set(call) != {'id','type','function'} or call['type'] != 'function':
                return False
            cid, fn = call['id'], call['function']
            if not isinstance(cid, str) or not cid or cid in pending or not isinstance(fn, dict) or set(fn) != {'name','arguments'} or not all(isinstance(v, str) for v in fn.values()):
                return False
            pending.add(cid)
    return not pending


def stronger_lead(decision, provider, model, messages, tools, *, context_limit=None):
    """One same-connection, stateless-chat upgrade from the admitted pool.

    Quality is a routing prior, not measured correctness. Require a meaningful
    quality gap, comparable score and reliability, known text/tool capability
    and enough context headroom. No vendor-specific allowlist or extra scan.
    """
    if not portable_text_transcript(messages):
        return None
    try:
        transport = _effective_provider(provider, model).type
    except ProviderError:
        return None
    if transport not in {'openai-compatible','openai-chat-completions'}:
        return None
    rows = decision.execution_fallbacks[:50]
    current = next((r for r in rows if r.provider.id == provider.id and r.model.model_id == model.model_id), None)
    if current is None:
        return None
    needed = 2 * (_token_estimate(messages) + _token_estimate(tools)) + 4096
    viable = []
    for row in rows:
        candidate = row.model
        if (row.provider != provider or candidate.model_id == model.model_id
                or candidate.tool_use is not True or 'text' not in candidate.input_modalities
                or not candidate.context_window or not candidate.max_output_tokens
                or row.quality < current.quality + .08 or row.reliability < current.reliability - .03
                or row.score < current.score - .10):
            continue
        window = min(candidate.context_window, context_limit) if context_limit else candidate.context_window
        if needed + candidate.max_output_tokens > window:
            continue
        try:
            if _effective_provider(row.provider, candidate).type != transport:
                continue
        except ProviderError:
            continue
        viable.append(row)
    return max(viable, key=lambda r: (r.quality, r.score, r.reliability), default=None)
