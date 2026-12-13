"""Strict, content-free observation of Crew-authorized specialist tool results.

This adapter summarizes an *existing* native tool result after the host gate. It
never executes, retries, polls, probes, opens media, or treats a returned status
as task-quality or provider-capability certification. This is a turn/model
observation: the selected Chat model requested the tool; the specialist model
is deliberately not inferred from a human-readable result.
"""
from __future__ import annotations

import json
import math
import re
from typing import Any
from .cardinal.media_contracts import MEDIA_TASKS

from .cardinal.specialist_receipt_contracts import (
    TOOL_TASKS, TASK_TOOL_PAIRS, TASK_TO_TOOL, SPECIALIST_TOOLS, VIDEO_ACTIONS,
    INPUT_DIGEST_RECEIPTS, TASK_RESULT_STATES, RESULT_STATES,
    _UNCERTAIN_STATES, _OUTPUT_STATES, _PENDING_STATES,
)
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")

def _saved_media_receipt(payload: dict[str, Any]) -> bool:
    """Check the existing native sink's bounded *receipt*, not the file itself.

    Actual bytes were verified by the authorized workspace sink before the tool
    returned. This observation must never grant file access or treat an
    untrusted path/length alone as an integrity proof.
    """
    if (payload.get("integrity_check") != "sha256_verified"
            or not isinstance(payload.get("path"), str) or not payload["path"]
            or type(payload.get("bytes")) is not int or not 0 < payload["bytes"] <= 96 * 1024 * 1024):
        return False
    return (isinstance(payload.get("sha256"), str)
            and _SHA256.fullmatch(payload["sha256"]) is not None)

def specialist_turn_receipt(groups: list[tuple[tuple[str, str], ...]]) -> str:
    """Fail-closed, content-free per-turn specialist execution summary.

    Each group corresponds to exactly one attempted specialist tool call.
    A hybrid retrieval call may report two tasks. Missing/invalid observations
    NEVER inherit a nearby successful specialist's status.
    """
    if not groups:
        return "not_observed"
    pending = False
    for group in groups:
        if not group:
            return "unconfirmed"
        for task, state in group:
            if not isinstance(task, str) or not isinstance(state, str) or (
                    state not in TASK_RESULT_STATES.get(task, ())):
                return "unconfirmed"
            if state in _PENDING_STATES:
                pending = True
            elif state not in _OUTPUT_STATES:
                return "unconfirmed"
    return "pending" if pending else "outputs_reported"


def _single_observation(
    name: str, result_text: str, *, interrupt: str = "", arguments: Any = None,
) -> dict[str, str] | None:
    """Convert a tool result to fixed enums only; never store raw text/paths.

    An HTTP request may already have consumed money when the tool reports an
    error or the user cancels. Therefore neither state means 'not executed',
    and a video submit receipt is NOT a finished video or a saved file.
    """
    task = TOOL_TASKS.get(name)
    if name == "media_specialist" and isinstance(arguments, dict):
        value = arguments.get("task")
        if isinstance(value, str) and value in MEDIA_TASKS:
            task = value
    if name == "analyze_image" and (not isinstance(arguments, dict) or arguments.get("mode", "describe") != "ocr"):
        task = "multimodal_understanding"
    if task is None:
        return None
    action = ""
    if name == "video_task" and isinstance(arguments, dict):
        value = arguments.get("action")
        if isinstance(value, str) and value in VIDEO_ACTIONS:
            action = value

    observation = {"task": task, "tool": name, "state": "unconfirmed"}
    if action:
        observation["action"] = action
    if interrupt in ("cancelled", "steered"):
        observation["state"] = "interrupted_unknown"
        return observation
    if not isinstance(result_text, str) or len(result_text) > 256 * 1024:
        return observation
    try:
        payload = json.loads(result_text)
    except (ValueError, TypeError):
        return observation
    if not isinstance(payload, dict) or "error" in payload:
        return observation

    # A pinned input must match the observed native receipt before projecting
    # any execution outcome. Never copy the digest into the observation.
    if isinstance(arguments, dict) and name in INPUT_DIGEST_RECEIPTS:
        expected = arguments.get("expected_sha256", "")
        if expected != "" and (not isinstance(expected, str) or not _SHA256.fullmatch(expected)
                or payload.get(INPUT_DIGEST_RECEIPTS[name]) != expected
                or (name == "video_task" and payload.get("reference_image_used") is not True)):
            return observation

    saved = _saved_media_receipt(payload)
    if name == "media_specialist":
        if saved and payload.get("task") == task:
            observation["state"] = "output_reported_saved"
    elif name in {"generate_image", "synthesize_speech"}:
        if saved:
            observation["state"] = "output_reported_saved"
    elif name == "transcribe_audio":
        if isinstance(payload.get("text"), str) and bool(payload["text"].strip()):
            observation["state"] = "text_reported_returned"
    elif name in {"analyze_image", "consult_text"}:
        if (payload.get("status") == "text_reported_not_accuracy_verified"
                and isinstance(payload.get("text"), str) and payload["text"].strip()):
            observation["state"] = "text_reported_returned"
    elif name == "extract_structured":
        if (payload.get("status") == "schema_validated_not_task_quality_verified"
                and isinstance(payload.get("value"), dict)):
            observation["state"] = "schema_validated_returned"
    elif name == "video_task":
        # A remote status alone does not establish which paid local job was
        # observed. Compare the already-validated tool arguments against the
        # local job ID returned by the native journal. This projection never
        # calls a provider or opens a user file.
        local_id = payload.get("local_id")
        if not (action and isinstance(local_id, str) and _SHA256.fullmatch(local_id)):
            return observation
        if action != "submit":
            if not isinstance(arguments, dict) or arguments.get("job_id") != local_id:
                return observation
        remote_id = payload.get("remote_id")
        if isinstance(arguments, dict) and "remote_id" in arguments and arguments["remote_id"] != remote_id:
            return observation
        if action == "reconcile" and (not isinstance(arguments, dict)
                or arguments.get("remote_id") != remote_id):
            return observation
        if action in {"status", "reconcile", "cancel", "download"} or (
                action == "submit" and payload.get("duplicate_blocked") is not True):
            if not isinstance(remote_id, str) or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", remote_id) is None:
                return observation
        remote_state = payload.get("status")
        if payload.get("duplicate_blocked") is True and action == "submit":
            observation["state"] = "duplicate_blocked"
        elif action == "submit":
            observation["state"] = (
                "submitted_pending" if remote_state in ("queued", "in_progress")
                else "remote_reported_complete" if remote_state == "completed"
                else "unconfirmed"
            )
        elif action in ("status", "reconcile"):
            observation["state"] = (
                "remote_reported_complete" if remote_state == "completed"
                else "remote_reported_cancelled" if remote_state == "cancelled"
                else "remote_pending" if remote_state in ("queued", "in_progress")
                else "unconfirmed"
            )
        elif action == "download":
            video_saved = (
                payload.get("status") == "completed"
                and isinstance(payload.get("local_id"), str)
                and _SHA256.fullmatch(payload["local_id"]) is not None
                and _saved_media_receipt(payload)
                # The bytes alone cannot prove that another job's authentic
                # BYO video was not attributed to this local job. Older
                # filename-unbound receipts remain inspectable but uncertain.
                and payload.get("job_binding") == "local_job_id"
            )
            observation["state"] = (
                "existing_result" if video_saved and payload.get("already_saved") is True
                else "output_reported_saved" if video_saved and payload.get("already_saved") is not True
                else "unconfirmed"
            )
        elif action == "cancel" and remote_state == "cancelled":
            observation["state"] = "remote_reported_cancelled"
    return observation


def _finite_score(value: Any) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _retrieval_observations(result_text: str, *, interrupt: str, arguments: Any) -> list[dict[str, str]]:
    """Observe only explicitly executed retrieval wires, never inferred knowledge quality.

    An explicit requested mode is still useful as an *uncertain tool attempt*
    after an error. For ``auto``, no task is guessed on failure; only the
    successful result's fixed method enum identifies actual execution paths.
    """
    mode = arguments.get("mode", "auto") if isinstance(arguments, dict) else "auto"
    methods = {"embedding": ("embedding",), "rerank": ("rerank",),
               "hybrid": ("embedding", "rerank"),
               "auto": ()}
    if not isinstance(mode, str) or mode not in methods:
        return []
    known_tasks = methods[mode]
    state = "interrupted_unknown" if interrupt in {"cancelled", "steered"} else "unconfirmed"
    if state == "unconfirmed" and isinstance(result_text, str) and len(result_text) <= 256 * 1024:
        try:
            payload = json.loads(result_text)
        except (TypeError, ValueError):
            payload = None
        if isinstance(payload, dict) and "error" not in payload:
            method = payload.get("method")
            actual = ({"embedding": ("embedding",), "rerank": ("rerank",),
                       "embedding+rerank": ("embedding", "rerank")}.get(method)
                      if isinstance(method, str) else None)
            results = payload.get("results")
            # When the original Crew tool arguments are available, an
            # independently checked result cannot omit requested rows or
            # substitute another document. Never copy documents into trace.
            has_documents = isinstance(arguments, dict) and "documents" in arguments
            docs = arguments.get("documents") if has_documents else None
            top_n = arguments.get("top_n", 5) if isinstance(arguments, dict) else 5
            has_input_contract = (isinstance(docs, list) and 1 <= len(docs) <= 20
                                  and all(isinstance(doc, str) for doc in docs)
                                  and type(top_n) is int and 1 <= top_n <= 10)
            expected = (min(top_n, len(docs), 12 if actual and "rerank" in actual else 20)
                        if has_input_contract else None)
            # A bare result JSON cannot attest which paid search input was
            # executed. The native tool always receives explicit documents;
            # without them keep a mode-scoped *attempt* only.
            consistent_input = (has_input_contract and
                isinstance(results, list) and len(results) == expected
                and all(isinstance(row, dict) and type(row.get("index")) is int
                        and 0 <= row["index"] < len(docs)
                        and row.get("text") == docs[row["index"]] for row in results)
            )
            if (actual is not None and (mode == "auto" or actual == known_tasks)
                    and consistent_input
                    and isinstance(results, list) and 1 <= len(results) <= 20
                    and all(isinstance(row, dict) and type(row.get("index")) is int
                            and 0 <= row["index"] < 20 and _finite_score(row.get("score"))
                            for row in results)
                    and len({row["index"] for row in results}) == len(results)):
                known_tasks = actual
                state = "scores_reported"
    return [{"task": task, "tool": "semantic_search", "state": state} for task in known_tasks]


def specialist_tool_observations(
    name: str, result_text: str, *, interrupt: str = "", arguments: Any = None,
) -> list[dict[str, str]]:
    """Zero, one or two bounded observations from one already-authorized call."""
    if name == "semantic_search":
        return _retrieval_observations(result_text, interrupt=interrupt, arguments=arguments)
    single = _single_observation(name, result_text, interrupt=interrupt, arguments=arguments)
    return [single] if single is not None else []


def specialist_tool_observation(
    name: str, result_text: str, *, interrupt: str = "", arguments: Any = None,
) -> dict[str, str] | None:
    """Legacy single-task helper. Batch runtime uses the plural form."""
    observations = specialist_tool_observations(name, result_text, interrupt=interrupt, arguments=arguments)
    return observations[0] if observations else None
