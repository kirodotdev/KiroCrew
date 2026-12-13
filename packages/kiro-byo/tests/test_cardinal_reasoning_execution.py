"""Reasoning contract regressions at the actual round initialization boundary."""
from types import SimpleNamespace
from dataclasses import replace
import pytest
from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.runtime.provider_round_projection import ProviderRoundProjectionMixin
from kiro_byo.cardinal.reasoning_control import transport_effort_level


class Harness(ProviderRoundProjectionMixin):
    def _advance_turn_phase(self, *args, **kwargs):
        pass


@pytest.mark.parametrize('supported,requires,expected', [
    (False, None, 'high'), (True, False, 'high'), (True, True, ''), (True, None, ''),
])
@pytest.mark.parametrize('locked', [True, False])
def test_concrete_off_preserves_independent_effort(supported, requires, expected, locked):
    model = ModelSpec('p', 'fixture', 'm', 'fixture', reasoning_supported=supported,
                      reasoning_can_disable=True, effort_requires_thinking=requires,
                      effort_supported_levels=('low', 'high'), effort_default_level='low')
    provider = ProviderSpec(id='p', name='fixture', type='openai-compatible', base_url='https://fixture.invalid', api_key='', models=(model,))
    session = SimpleNamespace(effort='high', effort_user_set=locked)
    state = Harness()._build_provider_loop_state(session, provider, model, mode_fallbacks=[],
        primary_effort='high', primary_thinking='off', relay=None, reasoning_profile=None, routing_signals=None)
    assert state.turn_effort == expected
    assert transport_effort_level(model, state.turn_thinking, state.turn_effort) == expected
