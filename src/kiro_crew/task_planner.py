"""Task planning — decomposition, task parsing, grouping, and plan management."""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.channel_spec_hooks import SessionSpecGate
from kiro_crew.constants import DENY_CAUSE_POLICY, DENY_CAUSE_SURFACE_POLICY
from kiro_crew.context_assembly.budget import window_for_provider_client
from kiro_crew.credential_cut import MARK, cut_head, without_credentials
from kiro_crew.deny_notice import host_reject_kwargs
from kiro_crew.executors import run_in_embed_pool, run_in_tool_gate_pool
from kiro_crew.hooks import TOOL_DENY, hook_gate_kwargs
from kiro_crew.llm_helpers import _extract_json_of_type, _steer_host_deny, read_llm_flag
from kiro_crew.permission_floor import OUTCOME_REJECTED_TRANSPORT_FLOOR
from kiro_crew.platform.context import redact_log_via_context
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, EVENT_TEXT_CHUNK
from kiro_crew.sandbox import SandboxCeilingUnsealable, SandboxUnavailableError
from kiro_crew.sel import sel
from kiro_crew.start_priority import StartPriority
from kiro_crew.task_model_retry import passes_with_time, retried_when_throttled
from kiro_crew.task_models import (
    SESSION_PREFIX,
    Project,
    Task,
    TaskStatus,
)
from kiro_crew.task_status_file import validate_status_file
from kiro_crew.tool_gate_busy import hook_gate_busy

if TYPE_CHECKING:
    from kiro_crew.context import ContextBuilder
    from kiro_crew.session import SessionManager

logger = logging.getLogger(__name__)

#: What the model is told when the planning (decomposition) phase refuses a tool
#: call it has no hook store to gate. Says what the surface permits -- nothing --
#: and nothing about the call itself, which was never judged.
_DECOMPOSITION_DENY_REASON = (
    "the planning phase runs no tools: it only decomposes the spec into steps and "
    "has no hook store to gate a tool call, so every call is refused here"
)


class PlanSandboxRefused(ValueError):
    """A plan the host could not make because it cannot sandbox the planning session.

    Its text is the failed plan's ordinary message; ``refusal`` is the refusal's own text,
    the machine owner's runbook, which only a caller answering that owner shows.
    """

    def __init__(self, message: str, refusal: str) -> None:
        super().__init__(message)
        self.refusal = refusal


# ── Name Resolution ──


def auto_name(spec_content: str, spec_path: str = "", first_step: str = "") -> str:
    """Derive a human-readable name from spec content.

    *first_step* stands in for the first-line fallback: a YAML workflow's first
    line is a key such as ``agents:``, never a name. Credentials are taken out of the
    whole text before a line is chosen: a line read alone (a private key's body line)
    can hold part of one that nothing recognises there. A spec with no usable line gives
    "", and the places that show a run fall back to its task id or spec file name.
    """
    lines = [line.strip() for line in without_credentials(spec_content).splitlines()]
    first = [line.strip() for line in without_credentials(first_step).splitlines()]
    return _named(lines, first, spec_path)


def _named(lines: list[str], first: list[str], spec_path: str) -> str:
    for line in lines:
        if line.startswith("# Task:"):
            return _short(line[7:].strip())
    for line in lines:
        if line.startswith("# ") and not line.startswith("# #"):
            return _short(line[2:].strip())
    if spec_path:
        return _short(without_credentials(Path(spec_path).stem).replace("_", " ").title())
    # Fallback: first non-empty line (of first_step, if any), cut at a word's end
    for line in first or lines:
        if line and line != MARK and not line.startswith(("#", "---", "```")):
            return _short(line)
    return ""


def _short(name: str) -> str:
    """*name*, already without credentials, in at most 60 characters.

    The cut drops a run with no space that it falls in, so a long file name or link
    would leave only the mark; that run was cleaned with the whole text, so its first
    60 characters are shown instead.
    """
    cut = cut_head(name, 60)
    return name[:60] if cut == MARK else cut


# ── Parallel Task Grouping ──


def group_parallel_tasks(
    tasks: list[Task],
    completed_indices: set[int] | None = None,
) -> list[list[Task]]:
    """Group tasks into sequential batches; independent tasks run in parallel."""
    if not tasks:
        return []

    groups: list[list[Task]] = []
    done: set[int] = set(completed_indices) if completed_indices else set()

    remaining = list(tasks)
    while remaining:
        ready: list[Task] = []
        blocked: list[Task] = []
        for task in remaining:
            if all(d in done for d in task.depends_on):
                ready.append(task)
            else:
                blocked.append(task)

        if not ready:
            for task in blocked:
                groups.append([task])
            break

        groups.append(ready)
        for task in ready:
            done.add(task.index)
        remaining = blocked

    return groups


# ── Dependency Normalization ──


def normalize_cross_group_deps(tasks: list[Task]) -> list[Task]:
    """Ensure cross-group deps are complete: if a task depends on any task
    in a prior group, it must depend on ALL tasks in that group that come
    before it. A member at or after the task's own index is unrelated work the
    wave only happens to hold (the parser keeps ``0 < d < i``), so it is not
    added; a declared dependency on a step of the plan is always kept.

    Used for parsed plans (LLM and YAML). User edits via update_plan_tasks
    bypass this to respect explicit dependency choices."""
    if not tasks:
        return tasks

    # Build groups via the same algorithm used at runtime
    groups: list[set[int]] = []
    done: set[int] = set()
    remaining = list(tasks)
    while remaining:
        ready = [t for t in remaining if all(d in done for d in t.depends_on)]
        if not ready:
            for t in remaining:
                groups.append({t.index})
            break
        groups.append({t.index for t in ready})
        done.update(t.index for t in ready)
        remaining = [t for t in remaining if t.index not in done]

    # Map each task index to its group index
    idx_to_group: dict[int, int] = {}
    for gi, g in enumerate(groups):
        for idx in g:
            idx_to_group[idx] = gi

    # Normalize: expand partial cross-group deps to full group deps
    for task in tasks:
        if not task.depends_on:
            continue
        dep_groups: set[int] = set()
        for d in task.depends_on:
            if d in idx_to_group:
                dep_groups.add(idx_to_group[d])
        full_deps: set[int] = set()
        for gi in dep_groups:
            full_deps.update(d for d in groups[gi] if d < task.index or d in task.depends_on)
        task.depends_on = sorted(full_deps)

    return tasks


def _step_number(value: Any) -> int | None:
    """*value* as the whole number that names a step, else None.

    JSON can write one as ``2.0``. NaN, infinity, a fraction and a boolean name no step.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value) if isinstance(value, int) or value.is_integer() else None


def dep_indices(deps: list, index: int, first: int = 1) -> list[int]:
    """The entries of *deps* naming a step from *first* up to the one before *index*."""
    numbers = [_step_number(d) for d in deps]
    return [n for n in numbers if n is not None and first <= n < index]


# ── Task Parsing ──


def _first_step_number(data: list[Any]) -> int:
    """The number a plan reply gives its first step: 1 as the prompt asks, or 0.

    A step cannot depend on itself, so a dependency on the step just before it in a
    count from 1 rules a count from 0 out, and a dependency on 0 rules a count from 1
    out. With neither, the reply's own ``step`` numbers decide, when they agree. Only
    what ``parse_tasks`` itself reads counts: entries with a title, and dependencies
    that name an earlier step, which the first step has none of.
    """
    names_zero = False
    offsets: set[int] = set()
    for position, item in enumerate(data, 1):
        if not isinstance(item, dict) or "title" not in item:
            continue
        number = _step_number(item.get("step"))
        if number is not None:
            offsets.add(position - number)
        deps = item.get("depends_on")
        if position == 1 or not isinstance(deps, list):
            continue
        named = dep_indices(deps, position, first=0)
        if position - 1 in named:
            return 1
        names_zero = names_zero or 0 in named
    return 0 if names_zero or offsets == {1} else 1


def _plan_shaped(parsed: Any) -> bool:
    """True when a parsed JSON value carries at least one title-bearing task.

    Mirrors the key precedence in ``parse_tasks``: a dict's ``tasks``/``steps``
    list, or a bare list. An empty or title-less plan is NOT plan-shaped — an
    example snippet like ``{"steps": []}`` in the preamble must not be selected
    over the real body that follows. A genuinely empty plan as the whole
    response is still honored through the extractor's first-match fallback.
    """
    if isinstance(parsed, dict):
        parsed = parsed.get("tasks", parsed.get("steps"))
    if not isinstance(parsed, list):
        return False
    return any(isinstance(item, dict) and "title" in item for item in parsed)


def approval_flag(value: object) -> bool:
    """A step's approval flag from a plan reply or a plan edit.

    The text ``"false"`` is no approval, as the boolean is. A value that names no
    boolean keeps its truthiness, so an unclear flag asks rather than runs.
    """
    flag = read_llm_flag(value)
    return bool(value) if flag is None else flag


def parse_tasks(text: str) -> list[Task]:
    """Parse LLM output into Task objects.

    Accepts either:
    - A JSON object with "steps" key (preferred)
    - A plain JSON array of tasks (backward compat)

    Tolerates a prose preamble/suffix around the JSON body: when the direct
    parse fails, the shared prose-tolerant extractor finds the embedded JSON,
    preferring a plan-shaped value so a trivial parseable token in the
    preamble (e.g. ``[1]`` or an example ``{"steps": []}``) cannot mask the
    real body.
    """
    text = text.strip()
    if not text:
        return []

    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()

    try:
        parsed: Any = json.loads(text)
    except (json.JSONDecodeError, RecursionError):
        parsed = _extract_json_of_type(text, (dict, list), prefer=_plan_shaped)
        if parsed is None:
            # Bound the payload: an uncapped ERROR record would evict the
            # rotating gateway.log window other subsystems tail, and the raw
            # LLM text can echo credentials or exfiltration URLs, so redact
            # before the bounded slice is written to log surfaces.
            #
            # Through the CONTEXT (`redact_log_via_context`) so a loaded
            # companion's extra credential regexes apply -- an LLM response can
            # echo a host-specific token shape the OSS baseline does not know.
            # The `_log_` spelling because this is a diagnostic path: it must not
            # raise, and on a process with no composed context it keeps the
            # baseline rather than blanking the snippet. It also subsumes the
            # URL-before-credential ordering this site would otherwise spell out by
            # hand -- `security.redact` runs the exfil pass first for exactly
            # that reason (replacing a credential inside a URL would split it so
            # the URL redactor no longer matches).
            snippet = redact_log_via_context(text)
            logger.error("Failed to parse tasks JSON (%d chars): %.500s", len(text), snippet)
            return []

    if isinstance(parsed, dict):
        data = parsed.get("tasks", parsed.get("steps", []))
    elif isinstance(parsed, list):
        data = parsed
    else:
        return []

    if not isinstance(data, list):
        return []

    shift = 1 - _first_step_number(data)
    tasks: list[Task] = []
    for i, item in enumerate(data, 1):
        if isinstance(item, dict) and "title" in item:
            deps = item.get("depends_on", [])
            if not isinstance(deps, list):
                deps = []
            valid_deps = [d + shift for d in dep_indices(deps, i - shift, first=1 - shift)]
            raw_description = item.get("description")
            if item["title"] is None:
                # A null title is named from the first line of the description, else by
                # position, so the step stays in the plan, the steps that depend on it keep
                # it, and the title stays one line.
                text = "" if raw_description is None else str(raw_description)
                first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
                title = first_line or f"Step {i}"
            else:
                title = str(item["title"])
            # A null description reads as the title, as when the key is absent.
            tasks.append(
                Task(
                    index=i,
                    title=title,
                    description=title if raw_description is None else str(raw_description),
                    requires_approval=approval_flag(item.get("requires_approval")),
                    force_approval=approval_flag(item.get("force_approval")),
                    depends_on=valid_deps,
                )
            )
    return normalize_cross_group_deps(tasks)


# ── LLM Decomposition ──


@retried_when_throttled
async def decompose(
    spec: str,
    sessions: SessionManager,
    ctx: ContextBuilder | None = None,
    work_dir: str = "",
    task_id: str = "",
    agent: str = "",
    start_priority: StartPriority = StartPriority.BACKGROUND,
    context_groups: frozenset[str] | None = None,
    memory_shadow: bool = False,
    retry_left: bool = False,
) -> list[Task]:
    """Use LLM to break a spec into ordered implementation tasks.

    ``start_priority`` orders the decompose session's start: FOREGROUND only when a
    person is waiting on the plan (rule: ``kiro_crew.start_priority``).
    ``context_groups`` and ``memory_shadow`` carry the run's memory scope
    (``inclusion.run_scope``), so the planning turn gets what its steps get.
    """
    prompt = (
        "You are a task decomposition agent. Break this specification "
        "into concrete, ordered implementation steps. Each step should "
        "be a single, actionable code change or command.\n\n"
        f"Working directory: {work_dir}\n"
        "ALL files MUST be created in this directory. Use absolute paths.\n\n"
        "Rules:\n"
        "- Each step should be independently testable\n"
        "- Include file paths when applicable\n"
        "- Keep steps small and focused\n"
        "- Order by dependency (implement before test)\n"
        "- Number the steps from 1: the first step is step 1, never step 0\n"
        "- depends_on lists the numbers of the steps that must be done first\n"
        "- A step can ONLY depend on earlier steps (lower numbers)\n"
        "- Default to sequential: step N depends on step N-1 "
        "unless steps are truly independent\n"
        "- Only omit depends_on (or use []) for steps that can genuinely "
        "run in parallel\n"
        "- The LAST step must be the final verification/test step\n"
        "- Mark destructive steps with requires_approval: true\n"
        "- Mark steps that MUST block (even in auto-approve mode) with force_approval: true\n\n"
        "Return a JSON object:\n"
        '  "steps": array of step objects with keys:\n'
        '    "step": int, the number of the step, counted from 1,\n'
        '    "title": string, "description": string,\n'
        '    "depends_on": [step numbers] (optional, default []),\n'
        '    "requires_approval": bool (optional, default false),\n'
        '    "force_approval": bool (optional, default false — always blocks)\n\n'
        "Example:\n"
        '{"steps": [\n'
        '  {"step": 1, "title": "Create foo.py", "description": "Create...",'
        ' "depends_on": []},\n'
        '  {"step": 2, "title": "Add tests", "description": "Test...",'
        ' "depends_on": [1]},\n'
        '  {"step": 3, "title": "Run the tests", "description": "Run...",'
        ' "depends_on": [2]}]}\n\n'
        "Respond with ONLY valid JSON, no markdown fences.\n\n"
        f"## Specification\n\n{spec}"
    )

    session_key = (
        f"{SESSION_PREFIX}:{task_id}:decompose" if task_id else f"{SESSION_PREFIX}:decompose"
    )
    # Route onto the run's shared AcpRuntime (one process per run), keyed by the
    # run's task_id. get_or_create would cold-start a dedicated process instead.
    parent_key = f"{SESSION_PREFIX}:{task_id}:runtime" if task_id else f"{SESSION_PREFIX}:runtime"
    from kiro_crew.context import inherit_session_memory

    memory_store = await inherit_session_memory(ctx, parent_key, session_key)
    try:
        client, is_new, _resumed = await sessions.open_task_session(
            parent_key,
            session_key,
            agent=agent or None,
            cwd=work_dir or None,
            start_priority=start_priority,
        )
        if ctx:
            from kiro_crew.context_assembly import inclusion

            _span: list[int] = []
            # Off-loop: build_message embeds the episodic query (blocking urllib).
            full_prompt, _ = await run_in_embed_pool(
                ctx.build_message,
                prompt,
                is_new,
                session_key,
                # Headless: no user reads the decomposition turn live.
                interactive=False,
                # Its reply is the plan: the steps are what runs side by side.
                can_split=False,
                agent=agent or None,
                project=work_dir or None,
                memory_store=memory_store,
                model_window=window_for_provider_client(client),
                context_provider=client,
                resumed=_resumed,
                # Triggers read the spec, not the decomposition instructions.
                skill_trigger_text=spec,
                context_groups=context_groups,
                **inclusion.shadow_span_kwargs(prompt, _span, memory_shadow),
            )
            if memory_shadow and is_new:
                inclusion.log_memory_shadow("task plan", session_key, full_prompt, _span)
        else:
            full_prompt = prompt

        # Not a person's turn: a person-only directive is refused and audited;
        # the JSON text is left as it is, so the refusal lives in its SEL row.
        from kiro_crew.dashboard.session_directive_apply import person_only_directive_refuser

        _refuse_person_only = person_only_directive_refuser(session_key, [])
        _spec_gate = SessionSpecGate(client, session_key)
        text = ""
        async for event in client.stream(full_prompt):
            await _refuse_person_only(event)
            if event.kind == EVENT_TEXT_CHUNK:
                text += event.text
            elif event.kind == EVENT_PERMISSION_REQUEST:
                # The agent spec's own PreToolUse hooks first, as on a step's turn.
                _spec_refusal = await _spec_gate.refusal(event) if _spec_gate.gated else None
                if _spec_refusal is not None:
                    sel().log_tool_invocation(
                        session_key=session_key,
                        agent=agent or "kirocrew",
                        source="taskrunner",
                        tool_name=event.title,
                        tool_kind=event.tool_kind,
                        outcome="rejected",
                        request_id=event.request_id,
                        metadata={"phase": "decomposition", "reason": "spec_hook_deny"},
                    )
                    _why = _spec_refusal[0]
                    _sent = host_reject_kwargs(event, _why)
                    await _steer_host_deny(
                        client, event, _why, cause=DENY_CAUSE_POLICY, reason_sent=bool(_sent)
                    )
                    await client.reject_tool(event.request_id, **_sent)
                    continue
                # Gate decomposition-phase tool calls through the
                # same deny-list/hook check used during execution, instead of
                # unconditionally approving. A prompt-injection embedded in the
                # spec content could otherwise trigger dangerous tools (fs/exec)
                # during the planning phase, bypassing the execution-phase gate.
                if ctx is not None and getattr(ctx, "hooks", None) is not None:
                    hook_result = await run_in_tool_gate_pool(
                        ctx.hooks.on_tool_call,
                        event.title,
                        on_queue_timeout=hook_gate_busy,
                        session_key=session_key,
                        agent=agent,
                        **hook_gate_kwargs(event),
                    )
                    if hook_result.action == TOOL_DENY:
                        # Audit FIRST, then tell the model in-band that the
                        # HOST refused this (a rejected permission reaches it
                        # as kiro-cli's "User denied tool execution"), then
                        # answer the wire. The hook judged the call itself: a
                        # policy verdict, with the hook's own reason.
                        _why = hook_result.reason or ""
                        _sent = host_reject_kwargs(event, _why)
                        sel().log_tool_invocation(
                            session_key=session_key,
                            agent=agent or "kirocrew",
                            source="taskrunner",
                            tool_name=event.title,
                            tool_kind=event.tool_kind,
                            outcome="denied",
                            request_id=event.request_id,
                            error="hook_deny",
                            metadata={
                                "phase": "decomposition",
                                **({"rule_id": hook_result.tier} if hook_result.tier else {}),
                            },
                        )
                        await _steer_host_deny(
                            client, event, _why, cause=DENY_CAUSE_POLICY, reason_sent=bool(_sent)
                        )
                        await client.reject_tool(event.request_id, **_sent)
                        continue
                else:
                    # Deny-by-default: with no hook store there is nothing to
                    # gate the request, so reject rather than fall through to
                    # approve. Decomposition normally only emits JSON (no tool
                    # calls), so this blocks only the anomalous/injection case.
                    # The SURFACE refuses the call (nothing about it was
                    # judged), so the notice says what this phase permits.
                    _sent = host_reject_kwargs(
                        event, _DECOMPOSITION_DENY_REASON, cause=DENY_CAUSE_SURFACE_POLICY
                    )
                    sel().log_tool_invocation(
                        session_key=session_key,
                        agent=agent or "kirocrew",
                        source="taskrunner",
                        tool_name=event.title,
                        tool_kind=event.tool_kind,
                        outcome="denied",
                        request_id=event.request_id,
                        error="no_hook_store",
                        metadata={"phase": "decomposition"},
                    )
                    await _steer_host_deny(
                        client,
                        event,
                        _DECOMPOSITION_DENY_REASON,
                        cause=DENY_CAUSE_SURFACE_POLICY,
                        reason_sent=bool(_sent),
                    )
                    await client.reject_tool(event.request_id, **_sent)
                    continue
                # An organisation's ``ask`` on a KAS web call (``web_ask_rule``):
                # this phase has nobody to ask, so it is refused, never approved.
                from kiro_crew.web_ask_rule import held_phrases

                _web_held = held_phrases(event)
                if _web_held:
                    _why = (
                        "; ".join(_web_held)
                        + ", so a person must approve it, and this phase has no approver"
                    )
                    _sent = host_reject_kwargs(event, _why, cause=DENY_CAUSE_SURFACE_POLICY)
                    sel().log_tool_invocation(
                        session_key=session_key,
                        agent=agent or "kirocrew",
                        source="taskrunner",
                        tool_name=event.title,
                        tool_kind=event.tool_kind,
                        outcome="denied",
                        request_id=event.request_id,
                        error="web_ask_rule",
                        metadata={"phase": "decomposition"},
                    )
                    await _steer_host_deny(
                        client,
                        event,
                        _why,
                        cause=DENY_CAUSE_SURFACE_POLICY,
                        reason_sent=bool(_sent),
                    )
                    await client.reject_tool(event.request_id, **_sent)
                    continue
                approval_sent = await client.approve_tool(event.request_id)
                sel().log_tool_invocation(
                    session_key=session_key,
                    agent=agent or "kirocrew",
                    source="taskrunner",
                    tool_name=event.title,
                    tool_kind=event.tool_kind,
                    outcome=(
                        "auto_approved"
                        if approval_sent is not False
                        else OUTCOME_REJECTED_TRANSPORT_FLOOR
                    ),
                    request_id=event.request_id,
                    metadata={"phase": "decomposition"},
                )
            elif event.kind == EVENT_COMPLETE:
                break

        return parse_tasks(text)
    except (SandboxCeilingUnsealable, SandboxUnavailableError):
        # The host cannot sandbox the planning session. The refusal's own text names
        # the host's remedy, so it reaches the caller instead of becoming an empty plan
        # behind a stack trace.
        raise
    except Exception as exc:
        if retry_left and passes_with_time(exc):
            raise
        logger.exception("Decomposition failed")
        return []
    finally:
        sessions.release(session_key)
        await sessions.reset(session_key)


# ── Plan Serialization ──


def plan_to_chat_context(run: Project) -> str:
    """Serialize a planned run for chat round-trip."""
    parts: list[str] = [f"# Task Plan: {run.task_id}\n"]

    if run.original_input:
        parts.append("## Original Input\n")
        parts.append(cut_head(run.original_input, 3000) + "\n")

    if run.spec_content and run.spec_content != run.original_input:
        parts.append("## Spec\n")
        parts.append(cut_head(run.spec_content, 3000) + "\n")

    # Grouped tasks
    completed = {t.index for t in run.tasks if t.status in (TaskStatus.PASSED, TaskStatus.SKIPPED)}
    groups = group_parallel_tasks(run.tasks, completed)
    parts.append("## Execution Plan\n")
    for gi, group in enumerate(groups, 1):
        label = f"### Group {gi}" + (" (parallel)" if len(group) > 1 else "")
        parts.append(label)
        for t in group:
            dep_str = (
                f" (depends on: {', '.join(str(d) for d in t.depends_on)})" if t.depends_on else ""
            )
            parts.append(f"{t.index}. **{t.title}**{dep_str}")
            if t.description and t.description != t.title:
                parts.append(f"   {cut_head(t.description, 200)}")
        parts.append("")

    # JSON block for round-trip
    tasks_json = [
        {
            "title": t.title,
            "description": t.description,
            "depends_on": t.depends_on,
            "requires_approval": t.requires_approval,
            # Always explicit, so update_plan_tasks never fills it in by position
            # after a step is inserted or deleted.
            "force_approval": t.force_approval,
            # Always explicit too: an edit that carries it on its steps is read by
            # that, never by position.
            "status_file": t.status_file,
        }
        for t in run.tasks
    ]
    parts.append("## Tasks JSON\n")
    parts.append("```json")
    # Non-ASCII text stays as written: the person reads this block, and escaped
    # they would read `\u00e9` for `é` beside the same step written plainly above.
    parts.append(json.dumps(tasks_json, indent=2, ensure_ascii=False))
    parts.append("```\n")
    parts.append(
        "Discuss the plan naturally. When you suggest changes, always include "
        "the complete updated tasks array at the end of your response as a "
        "```json code block. This enables the 'Apply to Tasks' button for the user. "
        "depends_on lists step numbers, and the first step is step 1."
    )
    parts.append(f"\n<!-- plan_task_id:{run.task_id} -->")

    return "\n".join(parts)


# ── Plan Update ──


def masked_step_text(text: str) -> str:
    """A step's title or description as the dashboard's task routes serve it.

    The URL pass, then the credential pass, byte for byte what those routes
    apply. Not the context spelling this module logs through: the result is
    compared with, or answered beside, what those routes served.
    """
    from kiro_crew.security import redact_exfiltration_urls_then_credentials

    return redact_exfiltration_urls_then_credentials(text)


def unmasked_step_text(sent: str, stored: str, *, strip: bool = False) -> str:
    """Return *stored* when *sent* is the masked form of it, else *sent*.

    The dashboard reads a step's title and description with every credential and
    keyed URL replaced by a placeholder, and its step editor sends the text it
    read back. Storing that would replace the secret in a step nobody edited with
    the placeholder for good. Text the person changed is not the masked form of
    what is stored, so it is stored as sent, placeholder included.

    ``strip`` is for a write that strips the text first: the two are compared,
    and the stored text returned, stripped.
    """
    if not stored or sent == stored:
        return sent
    masked = masked_step_text(stored)
    if masked == stored:
        return sent
    if strip:
        masked, stored = masked.strip(), stored.strip()
    return stored if sent == masked else sent


def update_plan_tasks(run: Project, tasks: list[dict]) -> Project:
    """Replace tasks on a planned run. Returns the updated run."""
    updatable = {"planned", "cancelled", "failed"}
    if run.status not in updatable:
        raise ValueError(f"Run {run.task_id} is not in an updatable state (status={run.status})")
    if not isinstance(tasks, list):
        raise ValueError("steps must be a list")
    new_tasks: list[Task] = []
    existing_map = {t.index: t for t in run.tasks} if run.tasks else {}
    # The plan chat's Tasks JSON carries status_file on every step; the step
    # editor, which edits steps in place, carries it on none.
    edit_names_status_file = any(isinstance(item, dict) and "status_file" in item for item in tasks)
    # A title or description keeps the stored text of its index when three things
    # hold: it is the masked form of that stored text, no other stored text of the
    # field masks to it, and no other row of this save sends it. A caller may have
    # moved, inserted or removed steps, so the row at an index can be another step.
    # A row that was read from a stored step sends that step's masked text; if only
    # one stored text masks to it, the text it was read from and the text at its
    # index are the same text. A row that copies another sends its text twice, and
    # neither is kept. So a kept text is the row's own, never another step's or the
    # other field's.
    # shortcut: steps that mask alike lose their tokens on a save; keep them once
    # a save names each step by an id of its own.
    masked_titles: dict[str, set[str]] = {}
    masked_descriptions: dict[str, set[str]] = {}
    for old in existing_map.values():
        for masked_as, raw in ((masked_titles, old.title), (masked_descriptions, old.description)):
            if raw:
                masked_as.setdefault(masked_step_text(raw), set()).add(raw)
    rows = [item for item in tasks if isinstance(item, dict) and "title" in item]
    sent_titles = Counter(t for r in rows if isinstance(t := r.get("title"), str))
    sent_descriptions = Counter(d for r in rows if isinstance(d := r.get("description"), str))
    for i, item in enumerate(tasks, 1):
        if not isinstance(item, dict) or "title" not in item:
            continue
        # A null description is accepted and stored as the title, as when the key is absent.
        desc = item.get("description")
        if not isinstance(item["title"], str) or not (desc is None or isinstance(desc, str)):
            raise ValueError(f"Step {i}: title and description must be strings")
        title = item["title"]
        if i in existing_map:
            old = existing_map[i]
            if sent_titles[title] == 1 and masked_titles.get(title) == {old.title}:
                title = old.title
            if (
                desc is not None
                and sent_descriptions[desc] == 1
                and masked_descriptions.get(desc) == {old.description}
            ):
                desc = old.description
        deps = item.get("depends_on", [])
        if not isinstance(deps, list):
            deps = []
        valid_deps = dep_indices(deps, i)
        # force_approval is user-controlled. Preserve existing value when key absent
        # to avoid silent gate removal by callers that don't include the field.
        if "force_approval" in item:
            new_fa = approval_flag(item["force_approval"])
        else:
            new_fa = existing_map[i].force_approval if i in existing_map else False
        # An item that names status_file sets it (null or "" clears it), so a step
        # inserted, removed or moved in the chat JSON keeps its own. Only an edit
        # that names it on no item, an in-place edit, keeps the old step's at the
        # same index, where the index is the step's identity.
        if "status_file" in item:
            raw_status_file = item["status_file"]
            status_file = (
                ""
                if raw_status_file is None or raw_status_file == ""
                else validate_status_file(str(item["title"]), raw_status_file)
            )
        elif edit_names_status_file or i not in existing_map:
            status_file = ""
        else:
            status_file = existing_map[i].status_file
        new_tasks.append(
            Task(
                index=i,
                title=title,
                description=title if desc is None else desc,
                requires_approval=approval_flag(item.get("requires_approval")),
                force_approval=new_fa,
                status_file=status_file,
                depends_on=valid_deps,
            )
        )
    if not new_tasks:
        raise ValueError("No valid tasks")
    run.tasks = new_tasks  # skip normalize — respect user's explicit dep edits
    run.status = "planned"
    run.error = ""
    run.replan_count = 0
    return run


# ── YAML Workflow Decomposition ──

_YAML_ALLOWED_AGENT_KEYS = frozenset(
    {
        "agent",
        "timeout",
        "depends_on",
        "description",
        "prompt",
        "shell",
        "requires_approval",
        "force_approval",
        "status_file",
    }
)
_YAML_APPROVAL_KEYS = ("requires_approval", "force_approval")


def _check_acyclic(tasks: list[Task]) -> None:
    """Raise ValueError if the task dependency graph contains a cycle (iterative DFS)."""
    white, gray, black = 0, 1, 2
    color = {t.index: white for t in tasks}
    adj = {t.index: t.depends_on for t in tasks}
    for start in (t.index for t in tasks):
        if color[start] != white:
            continue
        stack = [(start, iter(adj.get(start, [])))]
        color[start] = gray
        while stack:
            node, children = stack[-1]
            try:
                dep = next(children)
                if color[dep] == gray:
                    raise ValueError(
                        f"Cycle detected: task {node} and task {dep} form a circular dependency"
                    )
                if color[dep] == white:
                    color[dep] = gray
                    stack.append((dep, iter(adj.get(dep, []))))
            except StopIteration:
                color[node] = black
                stack.pop()


_MAX_YAML_CHARS = 256 * 1024
_MAX_AGENTS = 50


def decompose_yaml(yaml_content: str) -> list[Task]:
    """Parse a YAML workflow definition directly into Task objects.

    Bypasses the LLM decomposer entirely — depends_on is enforced as-is.

    Every "this is not a valid workflow spec" outcome leaves here as
    ``ValueError``, INCLUDING an unparseable document. Callers distinguish a
    rejected spec from a broken runtime by that class alone (``taskrunner``
    decides between the LLM fallback and a hard failure on it), so leaking
    ``yaml``'s own exception hierarchy through would make a syntax error — the
    most ordinary way for a hand-written spec to be wrong — take the runtime
    path instead.
    """
    if len(yaml_content) > _MAX_YAML_CHARS:
        raise ValueError(f"YAML too large ({len(yaml_content)} bytes, max {_MAX_YAML_CHARS})")
    try:
        import yaml as _yaml  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ImportError(
            "PyYAML is required for YAML workflow decomposition: pip install PyYAML"
        ) from exc
    from kiro_crew.yaml_safe import NestingCappedSafeLoader

    # The capped loader refuses a plan nested past the cap as a YAMLError, so
    # the parse never reaches the recursion limit, where a finalizer the
    # garbage collector runs fails for lack of stack.
    # Building the loader runs the reader's printable check, so it sits inside
    # the handler too.
    try:
        loader = NestingCappedSafeLoader(yaml_content)
        try:
            wf = loader.get_single_data()
        finally:
            loader.dispose()
    except _yaml.YAMLError as exc:
        raise ValueError(f"YAML is not parseable: {exc}") from exc
    if not wf or not isinstance(wf, dict) or "agents" not in wf:
        raise ValueError("YAML must have an 'agents' key with agent definitions")

    agents = wf["agents"]
    if not isinstance(agents, dict):
        raise ValueError("'agents' must be a mapping of agent names to specs")
    if not agents:
        raise ValueError("'agents' mapping is empty — define at least one agent")
    if len(agents) > _MAX_AGENTS:
        raise ValueError(f"Too many agents ({len(agents)}, max {_MAX_AGENTS})")
    agent_names = list(agents.keys())
    name_to_idx = {name: i + 1 for i, name in enumerate(agent_names)}

    tasks: list[Task] = []
    for i, (name, spec) in enumerate(agents.items(), 1):
        if not isinstance(name, str):
            raise ValueError(f"Agent name must be a string, got {type(name).__name__}: {name!r}")
        if spec is None:
            spec = {}
        if not isinstance(spec, dict):
            raise ValueError(f"Agent '{name}' spec must be a mapping, got {type(spec).__name__}")
        bad_keys = set(spec.keys()) - _YAML_ALLOWED_AGENT_KEYS
        if bad_keys:
            raise ValueError(f"Agent '{name}' has unknown keys: {bad_keys}")
        for string_key in ("description", "prompt", "shell", "agent", "timeout"):
            if string_key in spec and not isinstance(spec[string_key], str):
                raise ValueError(f"Agent '{name}' {string_key} must be a string")
        for approval_key in _YAML_APPROVAL_KEYS:
            if approval_key in spec and not isinstance(spec[approval_key], bool):
                raise ValueError(f"Agent '{name}' {approval_key} must be a boolean")
        status_file = (
            validate_status_file(name, spec["status_file"]) if "status_file" in spec else ""
        )

        deps = spec.get("depends_on", [])
        if deps is None:
            deps = []
        if not isinstance(deps, list):
            raise ValueError(f"Agent '{name}' depends_on must be a list")
        dep_indices = []
        for d in deps:
            if not isinstance(d, str):
                raise ValueError(
                    f"Agent '{name}' depends_on entries must be strings, got {type(d).__name__}: {d!r}"
                )
            if d not in name_to_idx:
                raise ValueError(f"Agent '{name}' depends on unknown agent '{d}'")
            dep_indices.append(name_to_idx[d])

        prompt = spec.get("prompt", spec.get("shell", ""))
        description = (
            f"Agent: {spec.get('agent', name)}\n"
            f"Timeout: {spec.get('timeout', '45m')}\n\n{prompt}"
        ).strip()

        tasks.append(
            Task(
                index=i,
                title=spec.get("description", name.replace("-", " ").title()),
                description=description,
                depends_on=dep_indices,
                requires_approval=spec.get("requires_approval", False),
                force_approval=spec.get("force_approval", False),
                status_file=status_file,
            )
        )

    _check_acyclic(tasks)
    return normalize_cross_group_deps(tasks)


# Matches the "Agent: ...\nTimeout: ...\n\n<prompt>" preamble that decompose_yaml
# packs into Task.description on import, so export can round-trip it back out into
# the dedicated `agent`/`timeout`/`prompt` YAML keys instead of double-wrapping.
# The prompt part is optional: an agent with no prompt or shell is stripped down
# to the bare "Agent: ...\nTimeout: ..." pair on import.
_YAML_PREAMBLE_RE = re.compile(
    r"^Agent:[ \t]*(?P<agent>[^\n]*)\nTimeout:[ \t]*(?P<timeout>[^\n]*)(?:\n\n(?P<prompt>.*))?$",
    re.DOTALL,
)


def _slugify_agent_name(title: str, index: int, used: set[str]) -> str:
    """Derive a unique, YAML-safe agent key from a task title (deduped with -N suffix)."""
    base = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    if not base:
        base = f"task-{index}"
    name = base
    n = 2
    while name in used:
        name = f"{base}-{n}"
        n += 1
    used.add(name)
    return name


def plan_to_yaml(tasks: list[Task]) -> str:
    """Serialize a plan's tasks into the ``agents:`` YAML workflow schema.

    Inverse of :func:`decompose_yaml` — the emitted YAML re-imports through
    ``decompose_yaml`` to the same task graph (titles + dependency structure).
    ``depends_on`` is emitted as agent-name references (not indices) so the DAG
    survives re-import's renumbering. Approval gates and a step's declared
    ``status_file`` round-trip so saving a reusable plan never weakens it.
    """
    if not tasks:
        raise ValueError("no tasks to export")
    try:
        import yaml as _yaml  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ImportError(
            "PyYAML is required for YAML workflow export: pip install PyYAML"
        ) from exc

    ordered = sorted(tasks, key=lambda t: t.index)
    used: set[str] = set()
    idx_to_name: dict[int, str] = {
        t.index: _slugify_agent_name(t.title, t.index, used) for t in ordered
    }

    agents: dict[str, Any] = {}
    for t in ordered:
        spec: dict[str, Any] = {"description": t.title or idx_to_name[t.index]}
        m = _YAML_PREAMBLE_RE.match(t.description or "")
        if m:
            agent_val = m.group("agent").strip()
            timeout_val = m.group("timeout").strip()
            if agent_val:
                spec["agent"] = agent_val
            if timeout_val:
                spec["timeout"] = timeout_val
            prompt = m.group("prompt") or ""
        else:
            prompt = t.description or ""
        spec["prompt"] = prompt
        deps = [idx_to_name[d] for d in t.depends_on if d in idx_to_name]
        if deps:
            spec["depends_on"] = deps
        if t.requires_approval:
            spec["requires_approval"] = True
        if t.force_approval:
            spec["force_approval"] = True
        if t.status_file:
            spec["status_file"] = t.status_file
        agents[idx_to_name[t.index]] = spec

    return _yaml.safe_dump(
        {"agents": agents}, sort_keys=False, allow_unicode=True, default_flow_style=False
    )
