"""Current Crew RC6+ semantic integration. The internal module name is stable;
no pre-RC6 host adapter is selected. Every required owner must converge before writes.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass

from . import crew_current_patch as base
from . import crew_provider_labels as labels
from . import crew_knowledge_patch as knowledge
from . import crew_pin_effort_patch as pins
from . import crew_asset_delivery as delivery
from . import crew_background_budget as background
from . import crew_utility_identity as utility
from .crew_patch_common import PatchError

_SESSION_CREATE = "src/kiro_crew/acp/runtime_session_create.py"
_SESSION_SETUP = "src/kiro_crew/acp/runtime_session_setup.py"

TARGET_FILES = (*base.TARGET_FILES, _SESSION_CREATE, _SESSION_SETUP, labels.OWNER, knowledge.OWNER, knowledge.SESSION_OWNER, *pins.OWNERS, delivery.OWNER, background.OWNER, utility.MODEL_OWNER, utility.STREAM_OWNER, *utility.OWNERS, *utility.EXTRA_OWNERS, *utility.TEARDOWN_OWNERS, utility.CONTROL_WIRE_OWNER)
_SESSION_LOAD = "src/kiro_crew/acp/runtime_session_load.py"


# The existing mirror return is a host-owned, per-call value. Thread it through
# create/load rather than reading the App grant again in session_extras.
_BOT_SNAPSHOT_PRE_WORKER = ('**({"byo_mirror_snapshot": (mirrored.agent_spec, '
                     'mirrored.derived_spec_snapshot, tuple(e.get("name") for e in mcp_servers '
                     'if isinstance(e, dict)))} if self.acp_backend == "kiro-byo" '
                     'and active_agent == "kirocrew-mate-conductor" and mirrored is not None else {}),')


# Carry the exact host projection to all mirrored BYO sessions. Its fourth
# element is Crew's structured per-tool deny set (never a lossy public name).
_BOT_SNAPSHOT_ARG = _BOT_SNAPSHOT_PRE_WORKER.replace(
    'if isinstance(e, dict)))}',
    'if isinstance(e, dict)), mirrored.denied_tools)}',
).replace('and active_agent == "kirocrew-mate-conductor" and mirrored is not None',
          'and mirrored is not None')

def _bot_snapshot_call(text: str, owner: str) -> str:
    tree = ast.parse(text)
    functions = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == owner]
    if len(functions) != 1:
        raise PatchError("Crew Bot snapshot owner changed")
    fn = functions[0]
    calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute) and n.func.attr == "_kas_custom_agents"]
    if len(calls) != 1:
        raise PatchError("Crew Bot snapshot call changed")
    call = calls[0]
    if not any(k.arg == "session_cwd" and isinstance(k.value, ast.Name)
               and k.value.id == "session_work_dir" for k in call.keywords):
        raise PatchError("Crew Bot snapshot session scope changed")
    lines = text.splitlines(keepends=True)
    fragment = "".join(lines[call.lineno-1:call.end_lineno])
    if _BOT_SNAPSHOT_ARG in fragment:
        return text
    if _BOT_SNAPSHOT_PRE_WORKER in fragment:
        if fragment.count(_BOT_SNAPSHOT_PRE_WORKER) != 1:
            raise PatchError("ambiguous BYO Bot snapshot seam")
        return text.replace(_BOT_SNAPSHOT_PRE_WORKER, _BOT_SNAPSHOT_ARG, 1)
    if "byo_mirror_snapshot" in fragment:
        raise PatchError("unrecognized BYO Bot snapshot seam")
    anchor = [i for i in range(call.lineno-1, call.end_lineno)
              if lines[i].strip() == 'session_cwd=session_work_dir,']
    if len(anchor) != 1:
        raise PatchError("Crew Bot snapshot argument anchor changed")
    i = anchor[0]
    indent = lines[i][:len(lines[i])-len(lines[i].lstrip())]
    ending = "\r\n" if lines[i].endswith("\r\n") else "\n"
    lines.insert(i+1, indent + _BOT_SNAPSHOT_ARG + ending)
    return "".join(lines)


def _bot_snapshot_setup(text: str) -> str:
    tree = ast.parse(text)
    functions = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "_kas_custom_agents"]
    if len(functions) != 1:
        raise PatchError("Crew custom agent snapshot owner changed")
    fn = functions[0]
    lines = text.splitlines(keepends=True)
    fragment = "".join(lines[fn.lineno-1:fn.end_lineno])
    arg = '    byo_mirror_snapshot: Any = None,'
    forward = '        **({"byo_mirror_snapshot": byo_mirror_snapshot} if self.acp_backend == "kiro-byo" and byo_mirror_snapshot is not None else {}),'
    if arg in fragment and forward in fragment:
        return text
    if "byo_mirror_snapshot" in fragment:
        raise PatchError("unrecognized BYO custom agent snapshot seam")
    anchors = []
    for before, after in [('    session_cwd: str | Path | None = None,',arg),
                          ('        **worker,',forward)]:
        idx = [i for i in range(fn.lineno-1,fn.end_lineno) if lines[i].rstrip("\r\n") == before]
        if len(idx) != 1:
            raise PatchError("Crew custom agent snapshot anchor changed")
        anchors.append((idx[0],after))
    for i, line in sorted(anchors,reverse=True):
        ending = "\r\n" if lines[i].endswith("\r\n") else "\n"
        lines.insert(i+1,line+ending)
    return "".join(lines)


def _load_session(text: str) -> str:
    tree = ast.parse(text)
    func = next((n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)
                 and n.name == "load_session"), None)
    if func is None or func.end_lineno is None:
        raise PatchError("Crew current load_session owner moved")
    lines = text.splitlines(keepends=True)
    body = "".join(lines[func.lineno - 1:func.end_lineno])
    # rc.3 must preserve the SAME permission, projection and MCP setup on
    # session/load as on session/new. A matching KAS if-guard alone is not
    # proof of a safe resume path; abort before touching Crew files when any
    # of these independent lifecycle edges moves.
    required_resume_edges = (
        "await handle.apply_session_permission_routing()",
        "self._harness.record_session_projection(",
        "await self.terminate_session(resume_sid)",
        "self._start_mount_check(",
    )
    missing = [edge for edge in required_resume_edges if edge not in body]
    if missing:
        raise PatchError("Crew current session/load safety edges moved: " + ", ".join(missing))
    # The RC2/RC3 formatting of both the acp.types import and the KAS
    # projection guard may change without changing semantics. The shared
    # implementation proves the exact AST comparison and host projection call
    # before patching only the expression. Never replace entire lines based
    # on indentation, and never broaden another KAS branch.
    return _bot_snapshot_call(base._load(text), "load_session")


def patch_text(relative: str, text: str) -> str:
    relative = relative.replace("\\", "/")
    if relative == utility.CONTROL_WIRE_OWNER:
        return utility.patch_control_wire(text)
    if relative == utility.STREAM_OWNER:
        return utility.patch_stream_owner(text)
    if relative == utility.MODEL_OWNER:
        return utility.patch_model_owner(text)
    if relative == background.OWNER:
        return utility.patch_background(text)
    if relative in utility.TEARDOWN_OWNERS:
        return utility.patch_teardown_owner(relative, text)
    if relative in (*utility.OWNERS, *utility.EXTRA_OWNERS):
        return utility.patch_owner(relative, text)
    if relative == delivery.OWNER:
        return delivery.patch_owner(text)
    if relative in pins.OWNERS:
        return pins.patch_owner(relative, text)
    if relative == knowledge.OWNER:
        return knowledge.patch_owner(text)
    if relative == knowledge.SESSION_OWNER:
        return knowledge.patch_session_owner(text)
    if relative == labels.OWNER:
        return labels.patch_owner(text)
    if relative == labels.TYPES:
        if not labels.split_layout(text):
            raise PatchError("Crew current provider label split owner required")
        return labels.patch_facade(text)
    if relative == _SESSION_LOAD:
        return _load_session(text)
    if relative == _SESSION_CREATE:
        return _bot_snapshot_call(text, "create_session")
    if relative == _SESSION_SETUP:
        return _bot_snapshot_setup(text)
    if relative not in TARGET_FILES:
        raise PatchError(f"Crew current has no audited transform for {relative}")
    # Do not clone 0.11 patch code; the reused semantic method itself fails
    # if upstream changes its anchor or any BYO-owned precondition.
    return base.patch_text(relative, text)


@dataclass(frozen=True)
class TransformInspection:
    state: str
    detail: str = ""


def inspect(relative: str, text: str) -> TransformInspection:
    try:
        updated = patch_text(relative, text)
        if updated == text:
            return TransformInspection("patched", "current exact owned fixed point")
        if relative == knowledge.OWNER and knowledge._MARK in text and patch_text(relative, updated) == updated:
            return TransformInspection("upgradeable", "verified current Knowledge fallback migration")
        if relative == _SESSION_CREATE and _BOT_SNAPSHOT_PRE_WORKER in text and _bot_snapshot_call(text, "create_session") == updated:
            return TransformInspection("upgradeable", "verified Worker projection handoff migration")
        if relative == _SESSION_LOAD and _bot_snapshot_call(text, "load_session") == updated:
            return TransformInspection("upgradeable", "verified session/load gains exact Bot projection handoff")
        if "kiro_byo" in text.lower() or "kirobyo" in text.lower():
            if relative in (*pins.OWNERS, delivery.OWNER, background.OWNER, knowledge.SESSION_OWNER, utility.MODEL_OWNER, utility.STREAM_OWNER, *utility.OWNERS, *utility.EXTRA_OWNERS, *utility.TEARDOWN_OWNERS) and patch_text(relative, updated) == updated:
                # The owner transform accepts only its exact old owned block or exact native seams.
                return TransformInspection("upgradeable", "verified BYO pin/delivery schema migration")
            # Only independently AST-proven BYO-owned migrations are accepted.
            # Each must independently prove that Crew-owned AST is untouched.
            if relative.replace("\\", "/") in {
                "src/kiro_crew/agent_sdk/backends_mcp.py",
                "src/kiro_crew/agent_sdk/backends_routing.py",
                "src/kiro_crew/acp/types.py",
                "src/kiro_crew/dashboard/handlers/agents.py",
                "src/kiro_crew/dashboard/chat_api/slot_effort.py",
                "src/kiro_crew/providers/mirrors/registry.py",
                "src/kiro_crew/config/loader_builders.py",
            }:
                prior = base.inspect(relative, text)
                if prior.state == "upgradeable" and patch_text(relative, updated) == updated:
                    return TransformInspection("upgradeable", prior.detail)
            return TransformInspection("incompatible", "unrecognized partial BYO current patch")
        if patch_text(relative, updated) != updated:
            return TransformInspection("incompatible", "current transform did not converge")
        compile(updated, relative, "exec")
        return TransformInspection("clean", "current source transform converges")
    except (PatchError, SyntaxError, ValueError) as exc:
        return TransformInspection("incompatible", str(exc))
