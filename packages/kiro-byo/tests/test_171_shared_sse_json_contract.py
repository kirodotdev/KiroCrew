"""SSE parsing must stay provider-neutral; semantic events remain vendor-owned."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from kiro_byo.providers.base import ProviderTransportError
from kiro_byo.providers import http_sse


@pytest.mark.parametrize("raw,expected", [
    ('{"type":"message","n":5}', {'type': 'message', 'n': 5}),
    ('{}', {}),
    ('{"value":null}', {'value': None}),
])
def test_sse_object_contract(raw, expected):
    assert http_sse.parse_sse_json_object(raw) == expected


@pytest.mark.parametrize("raw,expected,cause", [
    ('{broken', 'upstream SSE event was not valid JSON', True),
    ('[]', 'upstream SSE event was not a JSON object', False),
    ('null', 'upstream SSE event was not a JSON object', False),
    ('42', 'upstream SSE event was not a JSON object', False),
])
def test_sse_rejection_contract(raw, expected, cause):
    with pytest.raises(ProviderTransportError, match='^' + expected + '$') as error:
        http_sse.parse_sse_json_object(raw)
    assert (error.value.__cause__ is not None) == cause


def test_only_http_sse_owns_shared_envelope_parser():
    root = Path(__file__).resolve().parents[1] / 'src' / 'kiro_byo' / 'providers'
    for name in ('anthropic_messages', 'gemini_interactions', 'responses_api',
                 'cohere_v2', 'chat_completions_common'):
        codec_root = root if name == 'chat_completions_common' else root / 'wire'
        path = codec_root / (name + '.py')
        tree = ast.parse(path.read_text(encoding='utf-8'))
        assert sum(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and
                   n.func.id == '_parse_sse_json_object' for n in ast.walk(tree)) == 1
        # Do not accidentally reimplement this envelope in another provider.
        assert 'upstream SSE event was not valid JSON' not in path.read_text()
