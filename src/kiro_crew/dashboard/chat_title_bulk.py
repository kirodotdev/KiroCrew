from __future__ import annotations

import asyncio
import itertools
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew.dashboard.chat_title import (
    _TITLE_ORIGIN_USER,
    _TITLE_PROMPT_ROLES,
    CancelledAfterSave,
    _is_member_thread,
    _model_manual_title,
    save_regenerated_title,
)
from kiro_crew.dashboard.chat_utils_display import _redact_for_display
from kiro_crew.dashboard.create_rate_limit import GENERATE_TITLE, allow_create, has_create_budget
from kiro_crew.dashboard.handlers._shared import (
    read_bounded_json,
    require_owner_for_dashboard_caller,
)
from kiro_crew.dashboard.slot_persistence.metadata_values import _rehydrate_title_origin
from kiro_crew.dashboard.state import load_window_off_loop
from kiro_crew.dashboard.transcript_binding import binding_tabs
from kiro_crew.sel import sel

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

BULK_TITLE_CONCURRENCY = 2

_run_ids = itertools.count(1)

_RETITLED = "retitled"
_UNCHANGED = "unchanged"
_FAILED = "failed"


@dataclass
class _BulkTitleRun:
    id: int
    total: int
    retitled: int = 0
    unchanged: int = 0
    failed: int = 0
    failed_sessions: list[dict[str, str]] = field(default_factory=list)

    def record_failure(self, slot: Any) -> None:
        self.failed += 1
        title = _redact_for_display(slot.title or "")
        self.failed_sessions.append({"key": slot.key, "title": title})

    @property
    def done(self) -> int:
        return self.retitled + self.unchanged + self.failed

    @property
    def finished(self) -> bool:
        return self.done >= self.total

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "total": self.total,
            "done": self.done,
            "retitled": self.retitled,
            "unchanged": self.unchanged,
            "failed": self.failed,
            "failed_sessions": list(self.failed_sessions),
            "finished": self.finished,
        }


def _current_run(state: DashboardState) -> _BulkTitleRun | None:
    run = getattr(state, "_bulk_title_run", None)
    return run if isinstance(run, _BulkTitleRun) else None


@dataclass
class _BulkTitlePlan:
    queued: list[Any] = field(default_factory=list)
    skipped_running: list[str] = field(default_factory=list)
    skipped_renamed: list[str] = field(default_factory=list)
    skipped_recent: list[str] = field(default_factory=list)
    skipped_empty: list[str] = field(default_factory=list)
    renamed: int = 0

    def to_json(self, *, dry_run: bool, run: _BulkTitleRun | None = None) -> dict[str, Any]:
        return {
            "ok": True,
            "dry_run": dry_run,
            "run_id": run.id if run is not None else None,
            "queued": [slot.key for slot in self.queued],
            "skipped_running": self.skipped_running,
            "skipped_renamed": self.skipped_renamed,
            "skipped_recent": self.skipped_recent,
            "skipped_empty": self.skipped_empty,
            "renamed": self.renamed,
        }


def _is_busy(slot: Any) -> bool:
    return bool(slot.running or slot.linked_turn_running)


def _binding_busy(state: DashboardState, slot: Any) -> bool:
    return any(_is_busy(tab) for tab in binding_tabs(state, slot))


def _binding_member_thread(state: DashboardState, slot: Any) -> bool:
    return any(_is_member_thread(tab) for tab in binding_tabs(state, slot))


def _renamed(state: DashboardState, slot: Any) -> bool:
    return any(tab._title_origin == _TITLE_ORIGIN_USER for tab in binding_tabs(state, slot))


_Epochs = dict[str, tuple[Any, int]]


def _binding_epochs(state: DashboardState, slots: list[Any]) -> _Epochs:
    return {tab.key: (tab, tab._title_epoch) for slot in slots for tab in binding_tabs(state, slot)}


def _epoch_at_start(epochs: _Epochs, tab: Any) -> int:
    seen = epochs.get(tab.key)
    return seen[1] if seen is not None and seen[0] is tab else 0


def _binding_moved(state: DashboardState, slot: Any, epochs: _Epochs, *, skip: Any = None) -> bool:
    return any(
        tab is not skip and tab._title_epoch != _epoch_at_start(epochs, tab)
        for tab in binding_tabs(state, slot)
    )


def _renamed_on_disk(metadata: Mapping[str, Any]) -> bool:
    title = metadata.get("title")
    titled = isinstance(title, str) and bool(title)
    return _rehydrate_title_origin(titled, metadata.get("title_origin")) == _TITLE_ORIGIN_USER


def _has_conversation(slot: Any) -> bool:
    return any(m.get("role") in _TITLE_PROMPT_ROLES for m in slot.sidebar_messages())


def plan_bulk_titles(state: DashboardState, *, include_renamed: bool) -> _BulkTitlePlan:
    plan = _BulkTitlePlan()
    under_construction = _under_construction(state)
    planned: list[Any] = []
    for key, slot in list(state._slots.items()):
        if slot.is_closing or key in under_construction or _binding_member_thread(state, slot):
            continue
        binding = getattr(slot, "_binding", None)
        if binding is not None and any(binding is seen for seen in planned):
            continue
        planned.append(binding)
        renamed = _renamed(state, slot)
        if _binding_busy(state, slot):
            plan.skipped_running.append(key)
            continue
        if renamed:
            plan.renamed += 1
            if not include_renamed:
                plan.skipped_renamed.append(key)
                continue
        if not _has_conversation(slot):
            plan.skipped_empty.append(key)
        elif not has_create_budget(GENERATE_TITLE, key):
            plan.skipped_recent.append(key)
        else:
            plan.queued.append(slot)
    return plan


def _under_construction(state: DashboardState) -> Any:
    return getattr(state, "_slots_under_construction", None) or ()


def _still_current(state: DashboardState, slot: Any) -> bool:
    return (
        state._slots.get(slot.key) is slot
        and not slot.is_closing
        and slot.key not in _under_construction(state)
    )


def _push_binding(state: DashboardState, slot: Any, title: str) -> None:
    for tab in binding_tabs(state, slot):
        if tab.title == title and _still_current(state, tab):
            state.push_slot_title(tab.key, title)


async def _retitle_one(
    state: DashboardState,
    slot: Any,
    gate: asyncio.Semaphore,
    *,
    epochs: _Epochs,
    include_renamed: bool,
) -> str:
    async with gate:
        if (
            _binding_moved(state, slot, epochs)
            or not _still_current(state, slot)
            or _binding_busy(state, slot)
        ):
            return _UNCHANGED
        if _binding_member_thread(state, slot):
            return _UNCHANGED
        if not include_renamed and _renamed(state, slot):
            return _UNCHANGED
        await load_window_off_loop(slot)
        if (
            _binding_moved(state, slot, epochs)
            or not _still_current(state, slot)
            or _binding_busy(state, slot)
        ):
            return _UNCHANGED
        title = await _model_manual_title(state, slot)
        if (
            not title
            or _binding_moved(state, slot, epochs)
            or not _still_current(state, slot)
            or _binding_busy(state, slot)
            or _binding_member_thread(state, slot)
        ):
            return _UNCHANGED
        applied_epoch = slot._title_epoch + 1
        refused = False

        def _may_write() -> bool:
            nonlocal refused
            refused = (
                _binding_busy(state, slot)
                or _binding_member_thread(state, slot)
                or _binding_moved(state, slot, epochs, skip=slot)
                or (not include_renamed and _renamed(state, slot))
            )
            return not refused

        def _may_overwrite(metadata: Mapping[str, Any]) -> bool:
            nonlocal refused
            refused = _renamed_on_disk(metadata)
            return not refused

        try:
            saved, applied_epoch = await save_regenerated_title(
                state,
                slot,
                title,
                still_current=lambda: _still_current(state, slot),
                may_write=_may_write,
                may_overwrite=None if include_renamed else _may_overwrite,
            )
        except CancelledAfterSave:
            _push_binding(state, slot, title)
            raise
        except Exception:
            logger.warning("Bulk title save failed for slot %s", slot.key, exc_info=True)
            saved = False
        if saved:
            _push_binding(state, slot, title)
        if refused or not _still_current(state, slot) or slot._title_epoch != applied_epoch:
            return _UNCHANGED
        if saved:
            return _RETITLED
        return _FAILED


async def _tracked(
    state: DashboardState,
    run: _BulkTitleRun,
    slot: Any,
    gate: asyncio.Semaphore,
    *,
    epochs: _Epochs,
    include_renamed: bool,
    settled: set[str],
) -> None:
    settled.add(slot.key)
    try:
        outcome = await _retitle_one(
            state, slot, gate, epochs=epochs, include_renamed=include_renamed
        )
    except asyncio.CancelledError:
        run.record_failure(slot)
        raise
    except Exception:
        run.record_failure(slot)
        logger.warning("Bulk title regeneration failed for slot %s", slot.key, exc_info=True)
        return
    if outcome == _RETITLED:
        run.retitled += 1
    elif outcome == _FAILED:
        run.record_failure(slot)
    else:
        run.unchanged += 1


async def run_bulk_titles(
    state: DashboardState,
    slots: list[Any],
    *,
    include_renamed: bool,
    run: _BulkTitleRun | None = None,
    epochs: _Epochs | None = None,
) -> None:
    if run is None:
        run = _BulkTitleRun(id=next(_run_ids), total=len(slots))
    if epochs is None:
        epochs = _binding_epochs(state, slots)
    gate = asyncio.Semaphore(BULK_TITLE_CONCURRENCY)
    settled: set[str] = set()
    try:
        await asyncio.gather(
            *(
                _tracked(
                    state,
                    run,
                    slot,
                    gate,
                    epochs=epochs,
                    include_renamed=include_renamed,
                    settled=settled,
                )
                for slot in slots
            ),
            return_exceptions=True,
        )
    finally:
        for slot in slots:
            if slot.key not in settled:
                run.record_failure(slot)


def _refusal(request: web.Request, operation: str) -> web.Response:
    sel().log_api_access(
        caller=str(request.get("app") or "unknown"),
        operation=operation,
        outcome="denied",
        source="app_isolation",
        resources="bulk_titles",
        error="only a dashboard user can regenerate titles",
    )
    return web.json_response({"error": "unauthorized", "code": "forbidden"}, status=403)


async def api_chat_slots_generate_titles_status(request: web.Request) -> web.Response:
    if request.get("app") != "":
        return _refusal(request, "chat.slots_generate_titles_status")
    denied = await require_owner_for_dashboard_caller(request, "chat.slots_generate_titles_status")
    if denied is not None:
        return denied
    run = _current_run(request.app["state"])
    return web.json_response({"ok": True, "run": run.to_json() if run is not None else None})


async def api_chat_slots_generate_titles(request: web.Request) -> web.Response:
    if request.get("app") != "":
        return _refusal(request, "chat.slots_generate_titles")
    denied = await require_owner_for_dashboard_caller(request, "chat.slots_generate_titles")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None
    include_renamed = body.get("include_renamed", False)
    dry_run = body.get("dry_run", False)
    if not isinstance(include_renamed, bool):
        return web.json_response(
            {"error": "include_renamed must be a boolean", "code": "invalid_include_renamed"},
            status=400,
        )
    if not isinstance(dry_run, bool):
        return web.json_response(
            {"error": "dry_run must be a boolean", "code": "invalid_dry_run"}, status=400
        )

    state: DashboardState = request.app["state"]
    active = _current_run(state)
    if not dry_run and active is not None and not active.finished:
        return web.json_response(
            {
                "error": "bulk_titles_in_progress",
                "code": "bulk_titles_in_progress",
                "run": active.to_json(),
            },
            status=409,
        )
    plan = plan_bulk_titles(state, include_renamed=include_renamed)
    run: _BulkTitleRun | None = None
    if not dry_run:
        admitted = []
        for slot in plan.queued:
            if allow_create(GENERATE_TITLE, slot.key):
                admitted.append(slot)
            else:
                plan.skipped_recent.append(slot.key)
        plan.queued = admitted
        if admitted:
            logger.info("Bulk title regeneration queued for %d sessions", len(admitted))
            sel().log_api_access(
                caller=str(request.get("user") or "dashboard"),
                operation="chat.slots_generate_titles",
                outcome="success",
                source="dashboard",
                resources=f"bulk_titles:{len(admitted)}",
            )
            run = _BulkTitleRun(id=next(_run_ids), total=len(admitted))
            state._bulk_title_run = run
            epochs = _binding_epochs(state, admitted)
            task = asyncio.create_task(
                run_bulk_titles(
                    state, admitted, include_renamed=include_renamed, run=run, epochs=epochs
                )
            )
            state._background_tasks.add(task)
            task.add_done_callback(state._background_tasks.discard)
    return web.json_response(plan.to_json(dry_run=dry_run, run=run))
