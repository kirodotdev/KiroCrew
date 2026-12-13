"""Crew effort-guard refactor: retain both verified host anchor shapes verbatim."""
from __future__ import annotations

import hashlib
import inspect

import pytest

from kiro_byo.host import crew_shared_patch


HEADER = '''from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO_BYO
async def _kiro_byo_cold_selection_capabilities(slot):
    pass
async def _kiro_byo_type_selection_active(slot):
    pass
async def _configured_backend_for_slot(slot):
    pass
async def api_chat_slot_selection_capabilities(slot):
    _byo_capabilities = await _kiro_byo_cold_selection_capabilities(slot)
    # Kiro BYO Type owns reasoning effort; suppress Crew backend fallback.
    return None
'''


def _host_fixture(live: bool) -> str:
    effort = '''async def api_chat_slot_reasoning_effort(slot):
    session_key = effective_session_key(slot)
'''
    if live:
        effort += '''    _live = state.sessions.get_provider(effective_session_key(slot))
'''
    effort += '''    await _remember_reasoning_effort_for_restore()
    return None
'''
    return HEADER + '\n' + effort


@pytest.mark.parametrize(('live', 'digest'), [
    (True, 'b4fbb097999422fe1f78b07f3343523edafa9aa4bbfc8165ab59b88a429a73c1'),
    (False, 'e733c5726a952bdfcf3c4e864e519a3b420d0e5f482ba181203306ecf8214084'),
])
def test_crew_effort_two_anchor_outputs_are_unchanged(live: bool, digest: str) -> None:
    patched = crew_shared_patch._patch_chat_handlers(_host_fixture(live))
    compile(patched, '<synthetic-crew-seam>', 'exec')
    assert hashlib.sha256(patched.encode('utf-8')).hexdigest() == digest
    assert patched.count('"code": "effort_managed_by_type"') == 1
    assert crew_shared_patch._patch_chat_handlers(patched) == patched


def test_crew_effort_rejection_has_single_implementation() -> None:
    source = inspect.getsource(crew_shared_patch._patch_chat_handlers)
    assert source.count('"if _byo_backend == ACP_BACKEND_KIRO_BYO and await _kiro_byo_type_selection_active(slot):"') == 1


def test_byo_registered_into_crew_advertised_effort_set_with_effortlevel_id() -> None:
    """Block 3: the seam that makes Crew read effort name-free.

    Crew's effort control falls back to a model-NAME heuristic
    (``kiro_crew.effort.model_supports_effort``) unless the backend is a member
    of ``ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION`` -- then it reads the
    advertised ``effortLevel`` option (which BYO builds from the drawer's
    declared ``effort_supported_levels``). This proves the patch registers
    ``kiro-byo`` into that set and names the ``effortLevel`` config id, so the
    name-free path stays wired across refactors.
    """
    source = inspect.getsource(crew_shared_patch._patch_backends)
    assert "ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION" in source
    assert source.count('ACP_BACKEND_KIRO_BYO: "effortLevel",') == 1
    assert "EFFORT_CONFIG_OPTION_IDS" in source
