"""Crew cold Type helper insertion must share one verified source anchor."""
from __future__ import annotations

import hashlib
import inspect

import pytest

from kiro_byo.host import crew_shared_patch as shared


_HOST = '''from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO_BYO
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
async def api_chat_slot_reasoning_effort(slot):
    session_key = effective_session_key(slot)
    _live = state.sessions.get_provider(effective_session_key(slot))
    await _remember_reasoning_effort_for_restore()
    return None
'''

_COLD = "async def _kiro_byo_cold_selection_capabilities(slot):\n    pass\n"
_TYPE = "async def _kiro_byo_type_selection_active(slot):\n    pass\n"

@pytest.mark.parametrize("cold_present,type_present", [(True,True),(True,False),(False,True),(False,False)])
def test_helper_insertion_four_host_shapes(cold_present: bool, type_present: bool):
    text = _HOST
    if not cold_present:
        text = text.replace(_COLD, "")
    if not type_present:
        text = text.replace(_TYPE, "")
    result = shared._patch_chat_handlers(text)
    compile(result, "<synthetic-Crew-host>", "exec")
    assert result.count('async def _kiro_byo_cold_selection_capabilities(') == 1
    assert result.count('async def _kiro_byo_type_selection_active(') == 1
    assert shared._patch_chat_handlers(result) == result
    # Compare the host patch bytes against the pre-change baseline too.
    assert hashlib.sha256(result.encode('utf-8')).hexdigest() == _EXPECTED_HASHES[(cold_present, type_present)]


def test_unique_anchor_discovery_in_shared_crew_patch():
    source = inspect.getsource(shared._patch_chat_handlers)
    assert source.count('and node.name == "_configured_backend_for_slot"') == 1

_EXPECTED_HASHES = {(True, True): "634c4da9513b14d4099e194674b02721b876c6934a0ecc590334bbb5d8dcd552",
    (True, False): "a339f92f1f7ff0edcb29bb6f3a17b017c797e4d0f89b26f83d68dea100c85e7c",
    (False, True): "2f95f4413f97c1703785eb5da4cad4f6aeb6f4baef9c75366d45fac0e2736d6c",
    (False, False): "a339f92f1f7ff0edcb29bb6f3a17b017c797e4d0f89b26f83d68dea100c85e7c"}


def test_missing_crew_backend_anchor_still_fails_closed():
    text = _HOST.replace("async def _configured_backend_for_slot(slot):\n    pass\n", "")
    text = text.replace(_COLD, "").replace(_TYPE, "")
    with pytest.raises(shared.PatchError, match="Crew anchor missing: function _configured_backend_for_slot"):
        shared._patch_chat_handlers(text)
