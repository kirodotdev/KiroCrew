"""Crew-compatible usage/tokens shard probe and explicit opt-in writer.

Crew keeps one JSONL day shard per local date under
``<crew_data_home>/usage/tokens/YYYY-MM-DD.jsonl``.  The installed Crew writer
(``dashboard/chat_turn/turn_stats.py`` -> ``persist_token_record_async``) builds
a row via ``dashboard/handlers/usage.py::_build_token_record`` and persists it
for an agent turn when ``usage_has_billing`` is true.  Crew obtains those token
counters from the ACP PromptResponse: ``inputTokens``, ``outputTokens``,
``cachedReadTokens`` and ``cachedWriteTokens`` (flat or under ``usage``).

Kiro BYO already reports exactly those fields from
``runtime/provider_round_projection.py``.  Crew therefore writes BYO turns into
its own shard, and BYO must not append a second row by default or the same turn
would be counted twice.

The module consequently exposes:

* ``probe_crew_usage`` - the default integration point. Reports the resolved
  path/schema and who is expected to write. No filesystem mutation.
* ``build_crew_usage_row`` - pure mapping onto Crew's exact row schema. Crew
  owned identity fields (``slot``/``app``) must be supplied by the caller;
  this module never guesses them.
* ``maybe_write_crew_usage`` - explicit opt-in fallback for embedding hosts
  where Crew does not persist PromptResponse usage. Gated by
  ``KIRO_BYO_CREW_USAGE_WRITE``, applies Crew's billing gate, deduplicates
  identical rows, and never raises into the turn.

The ACP server itself does not call the writer. Crew owns the row's ``slot``
and ``app`` identity and already persists the row from the PromptResponse
counters BYO sends, so auto-wiring would duplicate billing and would require
BYO to guess host-owned identity. An embedding host that knows both values can
call the writer directly; the env gate still applies.

Rows contain counters and timings only: no prompt text, tool arguments,
credentials or workspace paths.
"""

from __future__ import annotations

import importlib.util
import json
import math
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from ..paths import crew_data_home
from ..state_io import DIAGNOSTIC_MAX_ROW_BYTES, _diagnostic_tail, _file_transaction_lock
from .telemetry import TurnTelemetry, build_usage_breakdown

CREW_USAGE_WRITE_ENV = "KIRO_BYO_CREW_USAGE_WRITE"
CREW_USAGE_HARNESS = "kiro_byo"
CREW_TOKEN_RECORD_TYPE = "tokens"

# Field names and defaults are taken from Crew's ``_build_token_record``.
CREW_REQUIRED_FIELDS = (
    "_type", "ts", "slot", "app", "provider", "model", "input", "output",
    "cache_create", "cache_read", "cost", "credits", "turns", "duration_ms",
    "surface", "agent", "context_used", "context_window", "context_sum",
    "stop_reason",
)
CREW_OPTIONAL_FIELDS = ("delivered", "transcript", "harness", "acp_session_id", "tool_calls")

# Crew's own write gate. A row with all of these at zero is not persisted by
# Crew and must not be invented by BYO either.
_BILLED_FIELDS = ("credits", "cost", "input", "output", "cache_create", "cache_read")

# Exact-repeat detection. ``ts`` is derived from the turn completion time, so
# a retry of the same telemetry row produces the same values.
_DEDUPE_FIELDS = (
    "_type", "ts", "acp_session_id", "input", "output",
    "cache_create", "cache_read", "duration_ms",
)
_DEDUPE_SCAN_ROWS = 4096
_TRUTHY = frozenset({"1", "true", "yes", "on", "byo"})

_MAX_COUNT = 1_000_000_000_000


def crew_usage_schema() -> dict[str, Any]:
    """Describe the observed Crew token-shard contract (read-only evidence)."""
    return {
        "path": {
            "relative_directory": "usage/tokens",
            "filename": "YYYY-MM-DD.jsonl",
            "date_basis": "local_timezone",
        },
        "format": "jsonl",
        "record": {
            "type": CREW_TOKEN_RECORD_TYPE,
            "required_fields": list(CREW_REQUIRED_FIELDS),
            "optional_fields": list(CREW_OPTIONAL_FIELDS),
        },
        "write_gate": {
            "name": "usage_has_billing",
            "non_zero_fields": list(_BILLED_FIELDS),
        },
        "byo_field_map": {
            "input": "turn_totals.input_tokens + decision_usage.input_tokens",
            "output": "turn_totals.output_tokens + decision_usage.output_tokens",
            "cache_create": "turn_totals.cached_write_tokens + decision_usage.cached_write_tokens",
            "cache_read": "turn_totals.cached_read_tokens + decision_usage.cached_read_tokens",
            "duration_ms": "turn.total_ms",
            "context_used": "context.used_tokens (0 when unavailable)",
            "context_window": "context.window_tokens (0 when unavailable)",
            "context_sum": "0 (BYO has no Crew compaction sum counter)",
            "cost": "0.0 (no USD billing in BYO telemetry)",
            "credits": "0 (metering credits are host metadata, not BYO counters)",
            "turns": "1 (one completed prompt turn per row)",
        },
        "evidence": {
            "writer": "dashboard/chat_turn/turn_stats.py::persist_token_record_async",
            "row_builder": "dashboard/handlers/usage.py::_build_token_record",
            "reader": "usage_store.py (data_home()/usage/tokens day shards)",
            "prompt_response_fields": (
                "inputTokens", "outputTokens", "cachedReadTokens", "cachedWriteTokens",
            ),
            "byo_reports_prompt_response_tokens": True,
            "byo_writes_crew_readable_transcript": False,
            "conclusion": (
                "Crew persists BYO prompt-response usage itself; BYO must not write "
                "a second row unless the host explicitly disables that writer."
            ),
        },
    }


def _crew_package_name() -> str:
    """Report install presence without importing Crew internals."""
    for name in ("kiro_crew", "kirocrew"):
        try:
            if importlib.util.find_spec(name) is not None:
                return name
        except (ImportError, ValueError):
            continue
    return ""


def _write_mode() -> tuple[bool, str]:
    raw = os.environ.get(CREW_USAGE_WRITE_ENV, "").strip().lower()
    requested = raw in _TRUTHY
    return requested, ("byo" if requested else "crew")


def _local_iso(timestamp: Any) -> str:
    if isinstance(timestamp, bool):
        raise ValueError("invalid turn timestamp")
    value = float(timestamp)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("invalid turn timestamp")
    try:
        # ``astimezone()`` is inside the guard too: some Windows CRT builds
        # reject epoch-near values in either conversion.
        moment = datetime.fromtimestamp(value).astimezone()
    except (OSError, OverflowError, ValueError) as exc:
        raise ValueError("invalid turn timestamp") from exc
    return moment.isoformat()


def _shard_path(home: Path, timestamp_text: Any) -> Path:
    if not isinstance(timestamp_text, str) or not timestamp_text.strip():
        raise ValueError("invalid row timestamp")
    try:
        parsed = datetime.fromisoformat(timestamp_text)
    except ValueError as exc:
        raise ValueError("invalid row timestamp") from exc
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return home / "usage" / "tokens" / f"{parsed.astimezone():%Y-%m-%d}.jsonl"


def _count(value: Any) -> int:
    """Clamp counters to the same bounded integer domain used elsewhere."""
    if isinstance(value, bool):
        return 0
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    if not math.isfinite(number) or number < 0:
        return 0
    return min(int(round(number)), _MAX_COUNT)


def _combined_count(first: Any, second: Any) -> int:
    return min(_MAX_COUNT, _count(first) + _count(second))


def usage_has_billing(row: dict[str, Any]) -> bool:
    """Mirror Crew's gate: at least one billable counter is non-zero."""
    for key in _BILLED_FIELDS:
        value = row.get(key, 0)
        if isinstance(value, bool):
            continue
        try:
            if math.isfinite(float(value)) and float(value) != 0:
                return True
        except (TypeError, ValueError, OverflowError):
            continue
    return False


def probe_crew_usage(turn: TurnTelemetry | None = None) -> dict[str, Any]:
    """Read-only capability report for the Crew usage/tokens contract."""
    requested, mode = _write_mode()
    result: dict[str, Any] = {
        "available": False,
        "data_home": None,
        "shard_dir": None,
        "shard_path": None,
        "shard_exists": False,
        "expected_writer": "unknown",
        "write_mode": mode,
        "write_requested": requested,
        "byo_should_write": False,
        "crew_package": _crew_package_name(),
        "reason": "crew_data_home_unknown",
        "schema": crew_usage_schema(),
    }
    try:
        home = crew_data_home()
    except OSError:
        home = None
    if home is None:
        return result
    result["available"] = True
    result["data_home"] = str(home)
    result["shard_dir"] = str(home / "usage" / "tokens")
    result["expected_writer"] = "crew"
    result["reason"] = "crew_persists_acp_prompt_response_usage"
    if turn is not None:
        try:
            shard = _shard_path(home, _local_iso(turn.completed_at or turn.timestamp))
        except (TypeError, ValueError, OverflowError):
            shard = None
        if shard is not None:
            result["shard_path"] = str(shard)
            try:
                result["shard_exists"] = bool(shard.is_file())
            except OSError:
                result["shard_exists"] = False
    return result


def build_crew_usage_row(
    turn: TurnTelemetry,
    *,
    slot: str,
    app: str,
    agent: str = "",
    surface: str = "",
    stop_reason: str = "",
    provider: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Map one completed turn onto Crew's observed row schema.

    ``slot`` and ``app`` are Crew-owned identity values. They must be supplied
    explicitly; a guessed value would misattribute the row in Crew's dashboard.
    Token columns mirror BYO's ACP PromptResponse totals: provider-wide round
    counters plus the separately logged routing-decision receipt, which Crew
    bills in the same prompt response. ``cost``/``credits`` remain zero because
    BYO receives no USD or credit billing from the provider, and ``context_sum``
    remains zero because BYO has no Crew compaction sum counter.
    """
    if not isinstance(slot, str) or not slot.strip():
        raise ValueError("crew usage row requires an explicit slot")
    if not isinstance(app, str) or not app.strip():
        raise ValueError("crew usage row requires an explicit app")
    breakdown = build_usage_breakdown(turn)
    totals = breakdown["turn_totals"]
    context = breakdown["context"]
    decision = breakdown["decision_usage"] or {}
    resolved_stop = stop_reason if isinstance(stop_reason, str) else ""
    if not resolved_stop and turn.outcome == "cancelled":
        resolved_stop = "cancelled"
    row: dict[str, Any] = {
        "_type": CREW_TOKEN_RECORD_TYPE,
        "ts": _local_iso(turn.completed_at or turn.timestamp),
        "slot": slot.strip(),
        "app": app.strip(),
        "provider": provider if isinstance(provider, str) and provider else str(turn.provider_id or ""),
        "model": model if isinstance(model, str) and model else str(turn.served_model or ""),
        "input": _combined_count(totals["input_tokens"], decision.get("input_tokens")),
        "output": _combined_count(totals["output_tokens"], decision.get("output_tokens")),
        "cache_create": _combined_count(
            totals["cached_write_tokens"], decision.get("cached_write_tokens")),
        "cache_read": _combined_count(
            totals["cached_read_tokens"], decision.get("cached_read_tokens")),
        "cost": 0.0,
        "credits": 0,
        "turns": 1,
        "duration_ms": _count(turn.total_ms),
        "surface": surface if isinstance(surface, str) else "",
        "agent": agent if isinstance(agent, str) else "",
        "context_used": _count(context["used_tokens"]),
        "context_window": _count(context["window_tokens"]),
        "context_sum": 0,
        "stop_reason": resolved_stop,
        "harness": CREW_USAGE_HARNESS,
    }
    if turn.session_id:
        row["acp_session_id"] = str(turn.session_id)
    return row


def _row_line(row: dict[str, Any]) -> bytes:
    try:
        line = (json.dumps(row, ensure_ascii=False, separators=(",", ":"),
                           allow_nan=False) + "\n").encode("utf-8")
    except (TypeError, ValueError, OverflowError, UnicodeError, RecursionError) as exc:
        raise ValueError("crew usage row is not JSON-serializable") from exc
    if len(line) > DIAGNOSTIC_MAX_ROW_BYTES:
        raise ValueError("crew usage row exceeds the diagnostic row cap")
    return line


def _row_already_present(path: Path, row: dict[str, Any]) -> bool:
    if not path.is_file():
        return False
    wanted = tuple(row.get(key) for key in _DEDUPE_FIELDS)
    with path.open("rb") as handle:
        # Bounded tail scan: a duplicated completion is written immediately,
        # never thousands of same-day rows later.
        raw_rows = _diagnostic_tail(handle, _DEDUPE_SCAN_ROWS)
    for raw in raw_rows:
        try:
            existing = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeError):
            continue
        if isinstance(existing, dict) and tuple(existing.get(key) for key in _DEDUPE_FIELDS) == wanted:
            return True
    return False


def write_crew_usage_row(row: dict[str, Any], *, shard_path: Path | None = None) -> dict[str, Any]:
    """Append one already-built row, idempotently and without raising.

    The caller is responsible for opt-in and for supplying Crew-owned identity
    fields. Existing rows are never trimmed or rewritten; Crew owns retention.
    """
    path: Path | None = shard_path
    try:
        if path is None:
            home = crew_data_home()
            if home is None:
                return {"status": "unavailable", "reason": "crew_data_home_unknown",
                        "shard_path": None}
            path = _shard_path(home, row.get("ts"))
        if not usage_has_billing(row):
            return {"status": "skipped", "reason": "usage_has_billing_false",
                    "shard_path": str(path)}
        line = _row_line(row)
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise PermissionError("refusing redirected crew usage shard")
        with _file_transaction_lock(path):
            if _row_already_present(path, row):
                return {"status": "duplicate", "reason": "row_already_present",
                        "shard_path": str(path)}
            with path.open("a+b") as handle:
                handle.seek(0, os.SEEK_END)
                if handle.tell():
                    handle.seek(-1, os.SEEK_END)
                    if handle.read(1) != b"\n":
                        handle.write(b"\n")
                handle.write(line)
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    # Durability is best-effort; the append already succeeded.
                    pass
        return {"status": "appended", "reason": "row_written", "shard_path": str(path)}
    except Exception as exc:
        # Accounting must never fail the turn. Only the error type is exposed.
        return {"status": "failed", "reason": "write_error",
                "error_type": type(exc).__name__,
                "shard_path": str(path) if path is not None else None}


def report_crew_usage(
    turn: TurnTelemetry,
    *,
    slot: str = "",
    app: str = "",
    agent: str = "",
    surface: str = "",
    stop_reason: str = "",
) -> dict[str, Any]:
    """Probe plus a mapped row preview; no write under any environment value."""
    report = probe_crew_usage(turn)
    report["byo_row"] = None
    report["byo_row_withheld"] = True
    report["withheld_reason"] = ""
    try:
        report["byo_row"] = build_crew_usage_row(
            turn, slot=slot, app=app, agent=agent, surface=surface, stop_reason=stop_reason)
        report["byo_row_withheld"] = False
    except (TypeError, ValueError, OverflowError) as exc:
        report["withheld_reason"] = f"row_not_built:{type(exc).__name__}"
    return report


def maybe_write_crew_usage(
    turn: TurnTelemetry,
    *,
    slot: str,
    app: str,
    agent: str = "",
    surface: str = "",
    stop_reason: str = "",
) -> dict[str, Any]:
    """Opt-in fallback writer. Disabled unless ``KIRO_BYO_CREW_USAGE_WRITE``.

    The default result is a capability report stating that Crew is expected to
    persist the row. When explicitly enabled, the writer still refuses rows
    Crew's billing gate would ignore, deduplicates exact repeats, and returns a
    status instead of raising.
    """
    probe = probe_crew_usage(turn)
    if not probe["write_requested"]:
        return {**probe, "status": "disabled",
                "reason": "crew_is_expected_writer"}
    try:
        row = build_crew_usage_row(
            turn, slot=slot, app=app, agent=agent, surface=surface, stop_reason=stop_reason)
    except (TypeError, ValueError, OverflowError) as exc:
        return {**probe, "status": "skipped", "reason": "row_not_built",
                "error_type": type(exc).__name__}
    result = write_crew_usage_row(row)
    return {
        **probe,
        **result,
        "writer": "byo" if result.get("status") == "appended" else probe["expected_writer"],
        "row_billed": usage_has_billing(row),
    }
