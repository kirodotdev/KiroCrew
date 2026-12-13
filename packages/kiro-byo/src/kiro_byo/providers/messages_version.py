"""Version policy for Messages wire format; no network probes or provider forks."""
from __future__ import annotations
from typing import Any
from ..resource_contracts import ProviderSpec
from .base import ProviderError

LEGACY = '2023-06-01'
CURRENT = '2026-10-21'
SUPPORTED = frozenset({LEGACY, CURRENT})
SAMPLING_DEFAULTS = {'temperature': 1, 'top_p': 1, 'top_k': 0}


def explicit_version(provider: ProviderSpec) -> str | None:
    values = {str(v) for k, v in provider.headers.items() if k.lower() == 'anthropic-version'}
    if len(values) > 1:
        raise ProviderError('Conflicting Messages API version headers', failover_allowed=False)
    return next(iter(values), None)


def has_custom_sampling(provider: ProviderSpec) -> bool:
    sampling = {k: provider.extra_body[k] for k in SAMPLING_DEFAULTS if k in provider.extra_body}
    if provider.temperature is not None:
        sampling['temperature'] = provider.temperature
    return any(v is not None and v != SAMPLING_DEFAULTS[k] for k, v in sampling.items())


def messages_version(provider: ProviderSpec) -> str:
    """Official endpoint defaults to current; relays keep legacy unless opted in.

    Explicit old versions and existing non-default sampling stay compatible.
    No retry or version downgrade after a request has been dispatched.
    """
    version = explicit_version(provider)
    if version is not None:
        return version
    if provider.base_url.rstrip('/') in {'https://api.anthropic.com/v1', 'https://api.anthropic.com/v1/messages'} and not has_custom_sampling(provider):
        return CURRENT
    return LEGACY


def project_current_body(body: dict[str, Any]) -> None:
    """Only request-local structures are modified. Assistant evidence stays intact."""
    for key in SAMPLING_DEFAULTS:
        body.pop(key, None)
    def user_content(value: Any) -> None:
        if isinstance(value, list):
            for item in value:
                user_content(item)
        elif isinstance(value, dict):
            if value.get('type') == 'text':
                value.pop('citations', None)
            if value.get('type') in {'search_result', 'tool_result'}:
                user_content(value.get('content'))
    for row in body.get('messages', []):
        if row.get('role') == 'user':
            user_content(row.get('content'))
        elif row.get('role') == 'assistant' and isinstance(row.get('content'), list):
            if any(isinstance(b, dict) and b.get('type') == 'document' for b in row['content']):
                raise ProviderError('Messages API 2026-10-21 requires top-level document blocks in user messages; use the original API version for this history', failover_allowed=False)
