"""The dynamic workflows: author, run, monitor, restart tools: what they advertise and what they do.

``schemas()`` returns the ADVERTISEMENT half of each tool -- its name, the
model-facing description, and the JSON Schema a call is validated against.
``HANDLERS`` maps each of those names to the function that runs it. Both halves
of a tool live here so its contract and its behavior are read together, and
``test_mcp_tool_registry`` fails if one arrives without the other.

Handlers reach this server's shared plumbing as attributes of ``mcp_core`` --
``mcp_core._post``, the identity resolvers, the governance vets. That is
deliberate rather than untidy: an attribute lookup resolves at CALL time, so a
test that rebinds one on the module still intercepts the handler. Importing
those names directly here would bind them at import time and silently escape
every existing patch site.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from kiro_crew import mcp_core
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.mcp_tools.catalog.workflows import (  # noqa: F401
    schemas,
)
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.validation import (
    WORKFLOW_AUTHOR_SCHEMA,
    WORKFLOW_LIBRARY_LIST_SCHEMA,
    WORKFLOW_RERUN_SCHEMA,
    WORKFLOW_RUN_ID_SCHEMA,
    WORKFLOW_RUN_SCHEMA,
    validate_tool_args,
)
from kiro_crew.workflows.library import command_ref


def _redact_obj(obj: Any) -> Any:
    """Recursively redact credentials + exfiltration URLs from a response.

    Keys are redacted too: agent output is parsed into these structures, so a
    credential can arrive as a mapping key and a values-only walk would let it
    through (see dashboard/handlers/workflows.py::_redact_obj).
    """
    if isinstance(obj, str):
        s, _ = redact_exfiltration_urls(obj)
        s, _ = redact_credentials(s)
        return s
    if isinstance(obj, list):
        return [_redact_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {_redact_obj(k): _redact_obj(v) for k, v in obj.items()}
    return obj


def _wf_return(
    tool: str, text: str, *, outcome: str = "success", session_key: str | None = None
) -> str:
    safe, _ = redact_exfiltration_urls(text)
    safe, _ = redact_credentials(safe)
    mcp_core.sel().log_tool_invocation(
        session_key=session_key if session_key is not None else mcp_core._resolve_session_key(),
        source="mcp",
        tool_name=tool,
        outcome=outcome,
    )
    return safe


def workflow_author(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, WORKFLOW_AUTHOR_SCHEMA)
    intent = (args.get("intent") or "").strip()
    if not intent:
        return _wf_return("workflow_author", "Error: intent is required", outcome="error")
    session_key, error = _workflow_identity()
    if not session_key:
        return _wf_return(name, error, outcome="error")
    d = mcp_core._post("/api/workflows/author", {"intent": intent}, session_key=session_key)
    if d.get("error"):
        return _wf_return(
            "workflow_author", f"workflow_author failed: {d['error']}", outcome="error"
        )
    if not d.get("ok"):
        return _wf_return(
            "workflow_author",
            "Could not author a valid workflow: " + "; ".join(d.get("errors", [])),
            outcome="error",
        )
    return _wf_return(
        "workflow_author",
        "Authored workflow. Review then run it with workflow_run(source=…):\n\n"
        f"{d.get('source', '')}",
    )


def _step_receipt(d: dict[str, Any]) -> str:
    """The run's MCP receipt line with the Runtime Fabric on; ``""`` off, as on main."""
    if runtime_fabric_on():
        from kiro_crew.worker_mcp_selection import step_receipt_line  # noqa: PLC0415

        return step_receipt_line(d, "ctx.agent(mcp_servers=[...])")
    return ""


def workflow_run(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, WORKFLOW_RUN_SCHEMA)
    source = args.get("source") or ""
    workflow_ref = (args.get("workflow") or "").strip()
    intent = (args.get("intent") or "").strip()
    if not (source or workflow_ref or intent):
        return _wf_return(
            "workflow_run", "Error: provide either 'source' or 'intent'", outcome="error"
        )
    session_key, error = _workflow_identity()
    if not session_key:
        return _wf_return(name, error, outcome="error")
    wf_body: dict[str, Any] = {}
    if args.get("name"):
        wf_body["name"] = args["name"]
    if isinstance(args.get("args"), dict):
        wf_body["args"] = args["args"]
    if isinstance(args.get("budget_total"), int):
        wf_body["budget_total"] = args["budget_total"]
    # Opt-in title/folder for the fallback ``workflow-<run_id>`` slot. Both are
    # forwarded as-is: the title is cleaned where every run path converges on
    # applying it (the result injector), and the folder (id or '/'-path) is
    # resolved to an EXISTING folder id server-side by the run handler — nothing
    # is created, and a missing/ambiguous folder rejects the run. This tool
    # builds no dashboard client.
    fallback_title = (args.get("title") or "").strip()
    if fallback_title:
        wf_body["title"] = fallback_title
    fallback_folder = (args.get("folder") or "").strip()
    if fallback_folder:
        wf_body["folder"] = fallback_folder
    if workflow_ref:
        if args.get("input"):
            wf_body["input"] = args["input"]
        d = mcp_core._post(
            f"/api/workflows/definitions/{quote(workflow_ref, safe='')}/run",
            wf_body,
            session_key=session_key,
        )
        if d.get("error"):
            return _wf_return("workflow_run", f"workflow_run failed: {d['error']}", outcome="error")
        # A task-plan definition is handed to Task Runner (the reply carries its
        # ``task_id``): `execute_plan` schedules the plan and returns, so the plan is
        # still running when this answers, and its host run injects no result here
        # (``completion_injection=False``). Point the caller at the status read.
        task_plan = bool(d.get("task_id"))
        return _wf_return(
            "workflow_run",
            f"Started saved workflow `/workflow {workflow_ref}` as `{d.get('run_id')}` "
            f"from revision {d.get('revision')}. "
            + (
                f"It runs in the background; check back with workflow_status('{d.get('run_id')}')."
                if task_plan
                else "Its result will be injected here on completion."
            ),
        )
    if not source and intent:
        # Author-in-run (M6.7): returns a run_id INSTANTLY — the script is
        # authored inside the background run as a visible "Authoring" phase, so
        # the slow model call never blocks this tool (no 30s author timeout).
        wf_body["intent"] = intent
        d = mcp_core._post("/api/workflows/run_intent", wf_body, session_key=session_key)
        if d.get("error"):
            return _wf_return("workflow_run", f"workflow_run failed: {d['error']}", outcome="error")
        return _wf_return(
            "workflow_run",
            f"Started workflow run `{d.get('run_id')}`. It is authoring the workflow "
            "from your request now (watch the Authoring phase in the Workflows tab / "
            "chat activity), then runs in the background. Its result will be injected "
            f"here on completion — or check progress with workflow_status('{d.get('run_id')}')."
            + _step_receipt(d),
        )
    wf_body["source"] = source
    d = mcp_core._post("/api/workflows/run", wf_body, session_key=session_key)
    if d.get("error"):
        return _wf_return("workflow_run", f"workflow_run failed: {d['error']}", outcome="error")
    return _wf_return(
        "workflow_run",
        f"Started workflow run `{d.get('run_id')}` (name: {d.get('name') or '—'}). "
        "It runs in the background — monitor with workflow_status, and its result "
        "will be injected here on completion. You can keep working; check back with "
        f"workflow_status('{d.get('run_id')}')." + _step_receipt(d),
    )


def workflow_library_list(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, WORKFLOW_LIBRARY_LIST_SCHEMA)
    search = (args.get("search") or "").strip()
    path = "/api/workflows/definitions"
    if search:
        path += f"?q={quote(search, safe='')}"
    d = mcp_core._get(path)
    if d.get("error"):
        return _wf_return(
            "workflow_library_list", f"workflow_library_list: {d['error']}", outcome="error"
        )
    # A workflow neither of whose refs reaches it has no command that runs
    # it, so agents are never offered it.
    definitions = [item for item in d.get("definitions", []) if command_ref(item)]
    if not definitions:
        return _wf_return("workflow_library_list", "No saved workflows yet.")
    lines = [
        f"- `/workflow {command_ref(item)}` — {item.get('name') or item.get('slug')} "
        f"(revision {item.get('revision')}{_listed_id(item)})"
        for item in definitions
    ]
    return _wf_return("workflow_library_list", "Saved workflows:\n" + "\n".join(lines))


def _listed_id(item: dict[str, Any]) -> str:
    """The id clause of a listed workflow, or none when its id does not reach
    it: an agent that ran by it would get not found."""
    if item.get("id") in (item.get("shadowed_refs") or []):
        return ""
    return f", id `{item.get('id')}`"


def workflow_status(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, WORKFLOW_RUN_ID_SCHEMA)
    run_id = args.get("run_id", "")
    session_key, error = _workflow_identity()
    if not session_key:
        return _wf_return(name, error, outcome="error", session_key="")
    d = mcp_core._get(f"/api/workflows/runs/{run_id}", session_key=session_key)
    # A *failed* run's snapshot legitimately carries its own ``error`` field
    # (its failure message) alongside ``run_id`` — that is NOT a transport
    # error. Only bail early when the response is a bare transport/404 error
    # (``{"error": ...}`` with no ``run_id``); otherwise report the run,
    # including its failure message.
    if d.get("error") and "run_id" not in d:
        return _wf_return(
            "workflow_status",
            f"workflow_status: {d['error']}",
            outcome="error",
            session_key=session_key,
        )
    # ``error`` (and ``name``) are LLM-derived — redact before surfacing them
    # to the dashboard/chat (credentials + exfiltration URLs).
    safe_err = _redact_obj(d["error"]) if d.get("error") else ""
    safe_name = _redact_obj(d.get("name") or "—")
    # The same two counts the [Workflow completion event] reports. A run whose
    # every agent call failed still ends ``finished``, so without them a later
    # status read looks clean. Positive ints only: a clean run's line is unchanged.
    warnings = ""
    error_count = d.get("agent_error_count")
    if _positive_int(error_count):
        warnings += f"; {error_count} agent call(s) failed (see `agent_errors` in workflow_result)"
    partial_count = d.get("partial_result_count")
    if _positive_int(partial_count):
        warnings += f"; {partial_count} agent result(s) preserved (see `partial_results` in workflow_result)"
    return _wf_return(
        "workflow_status",
        f"Run `{d.get('run_id')}` ({safe_name}): **{d.get('status')}** "
        f"— {d.get('event_count', 0)} events"
        + (f"; error: {safe_err}" if safe_err else "")
        + warnings,
        session_key=session_key,
    )


def _positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def workflow_result(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, WORKFLOW_RUN_ID_SCHEMA)
    run_id = args.get("run_id", "")
    session_key, error = _workflow_identity()
    if not session_key:
        return _wf_return(name, error, outcome="error", session_key="")
    d = mcp_core._get(f"/api/workflows/runs/{run_id}", session_key=session_key)
    # As in workflow_status: a failed run carries its own ``error`` in the
    # snapshot. Distinguish a real transport error (no ``run_id``) from a
    # failed-but-readable run so a failed run still returns its full event
    # stream instead of masquerading as a transport failure.
    if d.get("error") and "run_id" not in d:
        return _wf_return(
            "workflow_result",
            f"workflow_result: {d['error']}",
            outcome="error",
            session_key=session_key,
        )
    # ``result`` / ``error`` / ``events`` are LLM-derived (agent outputs, log
    # lines) — recursively redact credentials + exfiltration URLs before
    # returning them through this MCP tool to the dashboard/chat surface.
    # ``partial_results`` / ``agent_errors`` carry the same class of content and
    # MUST be projected here: when a run ends without a usable return value they
    # are the only surviving output, and the completion message points the reader
    # at this tool to read them. Omitting them made that instruction a dead end.
    # Oversize payloads are handled by the MCP gateway's existing result spill.
    wf_payload: dict[str, Any] = {
        "run_id": d.get("run_id"),
        "status": d.get("status"),
        "result": _redact_obj(d.get("result")),
        "error": _redact_obj(d.get("error")),
        # A running call's ``agent_progress`` is for the run view, not the model.
        "events": _redact_obj(
            [
                _without_result_copy(e, d.get("result"))
                for e in d.get("events", [])
                if e.get("type") != "agent_progress"
            ]
        ),
    }
    if d.get("agent_results"):
        wf_payload["agent_results"] = _redact_obj(d.get("agent_results"))
    if d.get("partial_results"):
        wf_payload["partial_results"] = _redact_obj(d.get("partial_results"))
    if d.get("agent_errors"):
        wf_payload["agent_errors"] = _redact_obj(d.get("agent_errors"))
    return _wf_return(
        "workflow_result",
        json.dumps(wf_payload, indent=2, default=str),
        session_key=session_key,
    )


def _without_result_copy(event: dict[str, Any], result: Any) -> dict[str, Any]:
    """``event`` without the copy of the run's ``result`` a ``run_finished`` event holds.

    The reply already carries that result as ``result``; sent twice, a reply
    reaches the tool's size cut at half the result size. A copy that differs is kept.
    """
    data = event.get("data")
    if event.get("type") != "run_finished" or not isinstance(data, dict):
        return event
    if "result" not in data or data["result"] != result:
        return event
    return {**event, "data": {k: v for k, v in data.items() if k != "result"}}


def workflow_list(name: str, args: dict[str, Any]) -> str:
    session_key, error = _workflow_identity()
    if not session_key:
        return _wf_return(name, error, outcome="error", session_key="")
    d = mcp_core._get("/api/workflows/runs", session_key=session_key)
    if d.get("error"):
        return _wf_return(
            "workflow_list",
            f"workflow_list: {d['error']}",
            outcome="error",
            session_key=session_key,
        )
    runs = d.get("runs", [])
    if not runs:
        return _wf_return("workflow_list", "No workflow runs yet.", session_key=session_key)
    lines = [
        f"- `{r.get('run_id')}` {r.get('name') or '—'} → {r.get('status')} "
        f"({r.get('event_count', 0)} events)"
        for r in runs
    ]
    return _wf_return(
        "workflow_list",
        "Workflow runs (newest first):\n" + "\n".join(lines),
        session_key=session_key,
    )


def workflow_cancel(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, WORKFLOW_RUN_ID_SCHEMA)
    run_id = args.get("run_id", "")
    session_key, error = _workflow_identity()
    if not session_key:
        return _wf_return(name, error, outcome="error")
    d = mcp_core._post(f"/api/workflows/runs/{run_id}/cancel", {}, session_key=session_key)
    if d.get("error"):
        return _wf_return("workflow_cancel", f"workflow_cancel: {d['error']}", outcome="error")
    if not d.get("cancelled") and _no_such_run(run_id, session_key):
        # The route answers ``cancelled: false`` for an id it does not hold too.
        return _wf_return("workflow_cancel", f"workflow_cancel: {_NO_SUCH_RUN}", outcome="error")
    return _wf_return(
        "workflow_cancel",
        f"Run `{run_id}`: {'cancelled' if d.get('cancelled') else 'not cancellable (already done?)'}",
    )


#: What ``GET /api/workflows/runs/{id}`` answers, with a 404, for a run it does not hold.
_NO_SUCH_RUN = "no such run"


def _no_such_run(run_id: str, session_key: str) -> bool:
    """True only when the run read says the gateway holds no run *run_id*."""
    d = mcp_core._get(f"/api/workflows/runs/{run_id}", session_key=session_key)
    return "run_id" not in d and d.get("error") == _NO_SUCH_RUN


def workflow_rerun_subtree(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, WORKFLOW_RERUN_SCHEMA)
    run_id = args.get("run_id", "")
    from_index = args.get("from_index", 0)
    session_key, error = _workflow_identity()
    if not session_key:
        return _wf_return(name, error, outcome="error")
    d = mcp_core._post(
        f"/api/workflows/runs/{run_id}/rerun",
        {"from_index": from_index if isinstance(from_index, int) else 0},
        session_key=session_key,
    )
    if d.get("error"):
        return _wf_return(
            "workflow_rerun_subtree", f"workflow_rerun_subtree: {d['error']}", outcome="error"
        )
    return _wf_return(
        "workflow_rerun_subtree",
        f"Re-running `{run_id}` as `{d.get('run_id')}` "
        f"(replaying calls before index {d.get('replayed_before')}). "
        f"Monitor with workflow_status('{d.get('run_id')}').",
    )


HANDLERS: dict[str, Callable[[str, dict[str, Any]], str]] = {
    "workflow_author": workflow_author,
    "workflow_run": workflow_run,
    "workflow_library_list": workflow_library_list,
    "workflow_status": workflow_status,
    "workflow_result": workflow_result,
    "workflow_list": workflow_list,
    "workflow_cancel": workflow_cancel,
    "workflow_rerun_subtree": workflow_rerun_subtree,
}


def _workflow_identity() -> tuple[str, str]:
    return mcp_core.require_strict_session_key(
        "Cannot verify the current workflow caller. No workflow action was performed."
    )
