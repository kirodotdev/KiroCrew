"""Source-guarded, finite Crew-owned deadlines for BYO utility one-liners.

Only audited dashboard surfaces receive bounded time. The acquired
session's actual backend is authoritative, not model name or configured default.
No new worker, retry, permission, or cancellation mechanism is introduced.
"""
from __future__ import annotations

import ast
from .crew_patch_common import PatchError

PREFIX = 'src/kiro_crew/'
OWNER = PREFIX + 'llm_helpers_parts/background_turns.py'
MARK = '# kiro_byo: bounded dashboard utility deadline v1'
OLD = '''    async def _run(model_to_use: str | None) -> str:
        if timeout is not None:
            return await asyncio.wait_for(_drive(model_to_use), timeout)
        return await _drive(model_to_use)
'''
NEW = '''    async def _run(model_to_use: str | None) -> str:
        if timeout is not None:
            # kiro_byo: bounded dashboard utility deadline v1
            effective_timeout = timeout
            if (getattr(session, "backend", "") == "kiro-byo"
                    and not strict_model and confirm_session is None):
                if sel_source == "chat_title" and timeout == 30.0:
                    effective_timeout = 60.0
                elif sel_source == "dynamic_dashboard_card" and timeout == 45.0:
                    effective_timeout = 75.0
            if effective_timeout != timeout:
                logger.debug("BYO dashboard utility budget: surface=%s timeout=%s", sel_source, effective_timeout)
            return await asyncio.wait_for(_drive(model_to_use), effective_timeout)
        return await _drive(model_to_use)
'''

# The prior 75s inner budget exceeded Crew's 60s outer status-card budget.
# Restore the native 45s inner deadline, leaving room for host cleanup.
LEGACY_NEW = NEW
NEW = NEW.replace("                elif sel_source == \"dynamic_dashboard_card\" and timeout == 45.0:\n                    effective_timeout = 75.0\n", "")


def migrate_deadline(text: str) -> str:
    if LEGACY_NEW in text:
        if text.count(LEGACY_NEW) != 1:
            raise PatchError("ambiguous legacy utility deadline")
        return text.replace(LEGACY_NEW, NEW, 1)
    return text


def patch_owner(text: str) -> str:
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    text = migrate_deadline(text)
    tree = ast.parse(text)
    owners = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'run_bg_oneliner']
    if len(owners) != 1:
        raise PatchError('Crew background one-liner owner moved')
    owner = owners[0]
    args = {n.arg for n in (*owner.args.args, *owner.args.kwonlyargs)}
    if not {'timeout', 'sel_source', 'strict_model', 'confirm_session'} <= args:
        raise PatchError('Crew background one-liner budget contract changed')
    body = ast.get_source_segment(text, owner) or ''
    if not all(edge in body for edge in ('session = await sessions.get_bg_session(start_priority=start_priority)',
                                        'async def _drive(', 'finally:', 'await session.destroy(')):
        raise PatchError('Crew background acquisition or cleanup contract changed')
    if MARK in text:
        if text.count(MARK) != 1 or text.count(NEW) != 1 or NEW not in body:
            raise PatchError('partial BYO utility budget patch')
        return text
    if text.count(OLD) != 1 or OLD not in body:
        raise PatchError('Crew background wait_for contract changed')
    patched = text.replace(OLD, NEW, 1)
    compile(patched, OWNER, 'exec')
    return patched


