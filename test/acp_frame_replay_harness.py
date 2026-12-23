"""Replay recorded ACP frames into the events the dispatch layer makes of them.

Shared by ``test/test_acp_frame_replay.py`` (read-only) and
``scripts/update_acp_frame_snapshots.py`` (the writer), since a test must not create
files in the repo (AUTOSDE ``no-test-side-effects``). It lives under ``test/`` because
importing ``kiro_crew.acp._dispatch`` from ``src/`` would grow the
``check_agent_sdk_boundary.py`` baseline.
"""

from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path
from typing import Any

from kiro_crew.acp._dispatch import (
    agent_version_from_init,
    build_permission_event,
    classify_notification,
    parse_claude_compaction_notice,
    parse_metadata,
    parse_prompt_token_usage,
    parse_session_modes,
    parse_session_update,
    parse_text_chunk,
    parse_todo_snapshot,
    parse_usage_cost,
    parse_usage_update,
)
from kiro_crew.acp.elicitation import ElicitationParseError, parse_elicitation_request
from kiro_crew.acp.engine_fallback import normalize_kiro_v2
from kiro_crew.acp.harness.pi_steer import model_error_line, steer_echo_seq
from kiro_crew.acp.harness_notices import parse_notice
from kiro_crew.acp.plan_checklist import plan_todo_snapshot
from kiro_crew.acp.raw_sdk_tasks import METHOD_CLAUDE_SDK_MESSAGE, sdk_message
from kiro_crew.acp.raw_sdk_workflow_cards import WorkflowRun, merge_rows, roster_rows
from kiro_crew.acp.types import EVENT_TOOL_CALL_FACTS, AcpEvent, JsonRpcMessage
from kiro_crew.acp_backends import POLICY_ID_BY_BACKEND


def fixture_dir_name(backend: str) -> str:
    """Return the corpus directory name for a backend id.

    kiro-cli's id is the empty string, so this reuses ``POLICY_ID_BY_BACKEND``
    rather than a second table. An unknown id raises ``KeyError``.
    """
    return POLICY_ID_BY_BACKEND[backend]


#: The corpus root. Resolved from this file so a script and a test agree.
CORPUS = Path(__file__).resolve().parent / "fixtures" / "acp_frames"

#: Recording provenance values a fixture's ``_meta`` may declare. "live" means it
#: came off a real backend's wire; "synthesized" means it was written from the
#: shapes this repo parses. The corpus is only trustworthy if the difference is
#: stated per file rather than assumed, so an unknown value fails.
RECORDED_KINDS = frozenset({"live", "synthesized"})

#: Every action ``classify_notification`` can return. Pinned as a tuple, not
#: derived, because the point is to fail when production grows an action
#: :func:`replay_frames` does not replay — deriving it from the same source would
#: make the check agree with itself.
HANDLED_ACTIONS = (
    "permission",
    "steer",
    "update",
    "metadata",
    "compaction",
    "clear",
    "agent_switched",
    "mcp_oauth_request",
    "mcp_server_initialized",
    "mcp_server_init_failure",
    "subagent_list",
    "subagent_activity",
    "elicitation",
    "model_fallback",
    "server_request_unknown",
    "skip",
)


# ── corpus discovery ────────────────────────────────────────────────────────


def backend_dirs() -> list[Path]:
    if not CORPUS.is_dir():
        return []
    return sorted(p for p in CORPUS.iterdir() if p.is_dir())


def fixture_files() -> list[Path]:
    return sorted(path for d in backend_dirs() for path in sorted(d.glob("*.jsonl")))


def fixture_ids() -> list[str]:
    return [f"{path.parent.name}/{path.name}" for path in fixture_files()]


def expected_path(fixture: Path) -> Path:
    return fixture.with_suffix(".expected.json")


class FixtureError(Exception):
    """A fixture file is not shaped like a fixture."""


def read_fixture(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Split a fixture into its ``_meta`` header and its frames.

    The header is a frame-shaped line carrying only ``_meta``, so a fixture is
    still valid JSONL and a reader that does not care about provenance can skip
    it on the same ``_meta`` key it would skip any other non-frame line.
    """
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not lines:
        raise FixtureError(f"{path.name} is empty")
    header = json.loads(lines[0])
    if not isinstance(header, dict) or "_meta" not in header:
        raise FixtureError(
            f"{path.name}: the first line must be a {{'_meta': ...}} provenance header, "
            "so a reviewer can tell a live capture from a synthesized one"
        )
    frames: list[dict[str, Any]] = []
    for number, line in enumerate(lines[1:], start=2):
        frame = json.loads(line)
        if not isinstance(frame, dict):
            raise FixtureError(
                f"{path.name}:{number}: a frame must be a JSON object, got "
                f"{type(frame).__name__}; JSON-RPC frames are objects, so this line "
                "is not something a backend wrote"
            )
        frames.append(frame)
    return header["_meta"], frames


# ── replay ──────────────────────────────────────────────────────────────────


#: Fields read from the frame as they are. Repeating a call's input and edits in every
#: snapshot would bury what the parsers make of them; ``test_crew_tool_facts_corpus.py``
#: checks them over the same corpus.
_RAW_FIELDS = frozenset({"tool_facts", "engine_options", "engine_stop_reason"})


def event_dict(event: AcpEvent) -> dict[str, Any]:
    """Serialize an event, dropping fields still at their default.

    Defaults are dropped so a snapshot shows what a frame actually produced
    rather than 30 zero-valued fields, and so ADDING a field to ``AcpEvent``
    does not rewrite every expected file. Removing or renaming one that a
    fixture exercises still fails, which is the direction that matters.
    """
    defaults = {f.name: f.default for f in dataclasses.fields(AcpEvent)}
    out: dict[str, Any] = {}
    for name, value in dataclasses.asdict(event).items():
        if name in _RAW_FIELDS:
            continue
        if name == "usage":
            usage = {k: v for k, v in value.items() if v}
            if usage:
                out[name] = usage
            continue
        if value == defaults.get(name):
            continue
        if name == "offered_allow":
            # The same classification the entry's ``recorded_options`` snapshots.
            continue
        if value in (None, "", 0, 0.0, False, [], {}):
            continue
        if name == "tool_output_credentials":
            # Fingerprints are keyed per process (credential_sources), so the
            # snapshot records that one was taken and its source, not the hash.
            value = [["<fingerprint>", *rest] for _fp, *rest in value]
        out[name] = value
    return out


def _response_summary(msg: JsonRpcMessage) -> dict[str, Any]:
    """Summarize a response frame through the parsers its awaiting caller uses.

    A response carries no method, so which request it answers is not knowable
    from the frame alone — the runtime matches it by id. Rather than fake that
    bookkeeping, every response parser runs and only the ones that find
    something contribute, which is shape-driven and stable.
    """
    result = msg.result if isinstance(msg.result, dict) else {}
    summary: dict[str, Any] = {"frame": "response", "id": msg.id}
    if msg.error is not None:
        summary["error"] = msg.error
        return summary

    version = agent_version_from_init(result)
    if version:
        summary["agent_version"] = version
    if "protocolVersion" in result:
        summary["protocol_version"] = result["protocolVersion"]
    if "agentCapabilities" in result:
        summary["agent_capabilities"] = result["agentCapabilities"]
    if "sessionId" in result:
        summary["session_id"] = result["sessionId"]

    mode_ids, current_mode, advertised = parse_session_modes(result)
    if advertised or mode_ids or current_mode:
        summary["modes"] = {
            "ids": mode_ids,
            "current": current_mode,
            "advertised": advertised,
        }
    if "configOptions" in result:
        summary["config_options"] = result["configOptions"]

    tokens = parse_prompt_token_usage(result)
    if tokens is not None:
        summary["prompt_tokens"] = list(tokens)
    if "stopReason" in result:
        summary["stop_reason"] = result["stopReason"]
    return summary


def replay_frames(
    frames: list[dict[str, Any]], *, gate_envelope_nonce: str | None = None
) -> list[dict[str, Any]]:
    """Turn a raw frame sequence into the snapshot form.

    Mirrors the reader loops: classify, then parse. Caches are per replay, so a
    ``tool_call_update`` recovers its ``tool_call``'s input. ``gate_envelope_nonce`` is
    the fixture's ``_meta.gate_envelope_nonce``; absent, no frame is an envelope.

    The crew log flag is forced on (parsers record byte count and digest only then),
    here so the writer and the test agree, and restored for other tests.
    """
    prior = os.environ.get("KIROCREW_CREW_LOG")
    os.environ["KIROCREW_CREW_LOG"] = "1"
    try:
        return _replay(frames, gate_envelope_nonce=gate_envelope_nonce)
    finally:
        if prior is None:
            os.environ.pop("KIROCREW_CREW_LOG", None)
        else:
            os.environ["KIROCREW_CREW_LOG"] = prior


def _replay(
    frames: list[dict[str, Any]], *, gate_envelope_nonce: str | None = None
) -> list[dict[str, Any]]:
    """The replay itself. See :func:`replay_frames` for the flag it runs under."""
    caches: dict[str, Any] = {
        "tool_input_cache": {},
        "shell_cache": {},
        "raw_params_cache": {},
        "mcp_server_name_cache": {},
        "tool_name_cache": {},
        "tool_input_redacted_cache": {},
        "cache_scope": "replay",
    }

    out: list[dict[str, Any]] = []
    for raw in frames:
        msg = JsonRpcMessage.from_dict(raw)

        # A response (id, and a result or error, but no method) is routed by id
        # to its awaiting caller, never through classify_notification.
        if msg.method is None and msg.id is not None and (msg.result is not None or msg.error):
            out.append(_response_summary(msg))
            continue

        action = classify_notification(msg)
        entry: dict[str, Any] = {"frame": msg.method or "", "action": action}
        params = msg.params if isinstance(msg.params, dict) else {}
        update = params.get("update") if isinstance(params.get("update"), dict) else {}

        if action == "permission":
            event, options = build_permission_event(
                msg, gate_envelope_nonce=gate_envelope_nonce, **caches
            )
            entry["events"] = [event_dict(event)]
            entry["recorded_options"] = options
        elif action in ("update", "subagent_activity"):
            discriminant = update.get("sessionUpdate", "")
            entry["session_update"] = discriminant
            entry["events"] = [
                event_dict(e)
                for e in parse_session_update(update, **caches)
                if e.kind != EVENT_TOOL_CALL_FACTS
            ]
            if discriminant in ("agent_message_chunk", "agent_thought_chunk"):
                text, thinking = parse_text_chunk(update)
                entry["text_chunk"] = {"text": text, "thinking": thinking}
                if text:
                    notice = parse_claude_compaction_notice(text)
                    if notice is not None:
                        entry["compaction_notice"] = list(notice)
                    # pi's gate extension reports a consumed steer as a pi-acp NOTIFY
                    # chunk; ``acp.pi_steer_turn.echo_event`` reads it with the
                    # same nonce the permission builder is handed.
                    pi_acp = (update.get("_meta") or {}).get("piAcp")
                    if gate_envelope_nonce and isinstance(pi_acp, dict) and "notify" in pi_acp:
                        seq = steer_echo_seq(text, gate_envelope_nonce)
                        if seq is not None:
                            entry["pi_steer_consumed"] = seq
                        # Its failed-model-call report, which fails the turn.
                        failure = model_error_line(text, gate_envelope_nonce)
                        if failure is not None:
                            entry["pi_model_error"] = failure
            if discriminant == "usage_update":
                entry["usage"] = list(parse_usage_update(update))
                entry["usage_cost"] = parse_usage_cost(update)
            if discriminant == "tool_call_update":
                todo = parse_todo_snapshot(
                    update, caches["tool_name_cache"], cache_scope=caches["cache_scope"]
                )
                if todo is not None:
                    entry["todo"] = todo
            if discriminant == "plan":
                # ``AcpClient`` reads this through ``acp.plan_checklist.todo_event``,
                # gated on ``ACP_BACKENDS_PLAN_CHECKLIST``; the snapshot pins the parse.
                plan_todo = plan_todo_snapshot(update)
                if plan_todo is not None:
                    entry["todo"] = plan_todo
            if discriminant == "notice":
                # ``AcpClient`` reads this through ``acp.harness_notices.text_chunk``,
                # gated on ``ACP_BACKENDS_HARNESS_NOTICES``; the snapshot pins the parse.
                harness_notice = parse_notice(update)
                if harness_notice is not None:
                    entry["harness_notice"] = dataclasses.asdict(harness_notice)
        elif action == "model_fallback":
            entry["model_fallback"] = [
                dataclasses.asdict(notice) for notice in normalize_kiro_v2(update)
            ]
        elif action == "steer":
            entry["session_update"] = update.get("sessionUpdate", "")
        elif action == "metadata":
            context_pct, credits = parse_metadata(params)
            entry["metadata"] = {"context_pct": context_pct, "credits": credits}
        elif action == "elicitation":
            # Both wires (`elicitation/create` flat, `_kiro/mcp/elicitation`
            # nested) read into the one request the card renders; a shape the
            # card cannot draw is what the drivers answer `decline` to.
            try:
                entry["elicitation"] = parse_elicitation_request(msg).as_dict()
            except ElicitationParseError as exc:
                entry["elicitation_refused"] = str(exc)
        else:
            # compaction / clear / agent_switched / mcp_* / subagent_list /
            # server_request_unknown / skip carry no parser in _dispatch; the
            # handlers read params directly, so the params ARE the behaviour.
            if params:
                entry["params"] = params
            sdk = sdk_message(params) if msg.method == METHOD_CLAUDE_SDK_MESSAGE else None
            if sdk is not None:
                # ``AcpClient`` reads this through ``acp.raw_sdk_tasks``, gated on
                # ``ACP_BACKENDS_RAW_SDK_TASKS``; the snapshot pins the subtypes it
                # takes and the cards a Workflow run's rows make.
                entry["raw_sdk_subtype"] = sdk["subtype"]
                if isinstance(sdk.get("workflow_progress"), list):
                    run = WorkflowRun(task_id=str(sdk.get("task_id") or ""))
                    merge_rows(run, sdk["workflow_progress"])
                    entry["workflow_cards"] = roster_rows(run)
        out.append(entry)
    return out


def snapshot_json(replayed: list[dict[str, Any]]) -> str:
    """Render a replay result in the stable on-disk form."""
    return json.dumps(replayed, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
