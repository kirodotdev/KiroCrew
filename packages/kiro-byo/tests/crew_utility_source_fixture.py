"""Derive *synthetic* older BYO patch states from an exact current fixed point.

This reverses only the byte-exact BYO-owned snippets; it does not reconstruct
an historical RC5 distribution. An actual RC5 archive remains a separate gate.
"""
from kiro_byo.host import crew_utility_identity as bridge, crew_background_budget as budget
from kiro_byo.host.backend_patch import inspect, patch_text


def previous_patch_state(name, text):
    state = inspect(name, text).state
    if state != 'patched':
        return text
    assert patch_text(name, text) == text
    if name == budget.OWNER:
        if bridge.BG_MODEL_MARK in text:
            for old, new in reversed(((bridge._BG_DRIVE_OLD, bridge._BG_DRIVE_NEW), (bridge._BG_RETRY_OLD, bridge._BG_RETRY_NEW), (bridge._BG_SCOPE_OLD, bridge._BG_SCOPE_NEW))):
                text = bridge._one(text, new, old)
        text = bridge._one(text, bridge.BG_FAILURE_NEW, bridge.BG_FAILURE_OLD)
        text = bridge._one(text, bridge.BG_ACQUIRE_NEW, bridge.BG_ACQUIRE_OLD)
        pairs = ((bridge.DECL_NEW, bridge.DETAIL_HELPER + bridge.DECL_NEW),
                 (bridge.YIELD_OLD, bridge.YIELD_NEW),
                 (bridge.DETAIL_SCOPE_OLD, bridge.DETAIL_SCOPE_NEW))
        for old, new in reversed(pairs):
            text = bridge._one(text, new, old)
        # v1 patch state is enough to exercise scoped-detail migration.
    elif name == bridge.PROMPT:
        text = bridge._one(text, bridge.WIRE_DETAIL, bridge.WIRE_NEW)
    elif name == bridge.TITLE:
        if bridge._TITLE_PRIORITY_MARK in text:
            text = bridge._one(text, bridge._TITLE_PRIORITY_NEW, bridge._TITLE_PRIORITY_OLD)
        text = bridge._one(text, bridge.TITLE_NEW, bridge.TITLE_ARG)
    else:
        if name == bridge._EXPLICIT_OWNER and bridge._EXPLICIT_FAILURE_MARK in text:
            for old, new in reversed(((bridge._EXPLICIT_FAILURE_OLD, bridge._EXPLICIT_FAILURE_NEW), (bridge._EXPLICIT_ROUTE_OLD, bridge._EXPLICIT_ROUTE_NEW))):
                text = bridge._one(text, new, old)
        for old, new in reversed(bridge.EXTRA_PATCHES[name]):
            text = bridge._one(text, new, old)
    assert patch_text(name, text) != text
    return text
