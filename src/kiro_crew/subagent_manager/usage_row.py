"""The usage row a sub-agent's run persists for each prompt its child answers.

``run_turn._run_inner_impl`` owns the row's clock (``_row_t0``) and calls
:func:`persist_usage_row` from its nested ``_persist_usage_row``, so this body runs
exactly where it would inline. ``_run_inner_impl`` runs on ``kiro_crew.subagent``'s
globals (``bind_component_globals``), so ``time``, ``asyncio``, ``logger`` and
``provider_fallback_active`` are read from that module here too, at call time.
"""

from __future__ import annotations

from typing import Any


def persist_usage_row(
    coordinator: Any,
    completion: Any,
    session_key: str,
    client: Any,
    info: Any,
    agent: str,
    is_cc: bool,
    row_t0: list[float],
) -> None:
    """Persist one per-prompt usage row and restart *row_t0* (``_run_inner_impl``'s helper).

    The row names the spawn's pin (``info.model``) only when the session serves
    it. It names the bare model when a pair pin half applied and the engine's
    target when the engine moved the prompt; it is blank while a fallback serves
    the run or when the session refused or withheld the pin, so the writer reads
    the model that ran from ``model_source``.
    """
    # circular import: kiro_crew.subagent imports subagent_manager while it initialises;
    # by the time a run's prompt ends it is loaded.
    from kiro_crew import subagent as ns

    # Its inputs are read here, synchronously, and the append itself is
    # best-effort analytics on a task the manager holds (``_report_tasks``,
    # which ``cancel_all()`` drains within its bound): no ending waits on
    # it, so a cancel, the shutdown or a wedged FS can never hold one.
    try:
        # circular import: reached while kiro_crew.slack.handler is still
        # initialising (dashboard/file_api/channel_upload.py imports is_tracked_channel
        # from it), so a module-scope import raises ImportError under the
        # suite's import order.
        from kiro_crew.dashboard.chat_persistence import get_reasoning_effort_values
        from kiro_crew.dashboard.handlers.usage import (
            persist_token_record_async,
            read_context_tokens,
            read_effective_agent,
        )
        from kiro_crew.llm_helpers import (
            engine_attributed_model,
            provider_model_pin_partial,
            provider_model_pin_refused,
        )

        _used, _window = read_context_tokens(client)
        _effort = getattr(info, "reasoning_effort", "") or ""
        _usage_row = ns.asyncio.ensure_future(
            persist_token_record_async(
                session_key,
                # Blank while Crew's fallback serves this run or the session
                # refused or withheld the pin: the explicit pin would bill
                # the spend to a model that never executed; model_source
                # reports what actually ran. A half-applied pair pin bills
                # the bare model that ran, and an engine fallback the model
                # it moved to.
                (
                    ""
                    if (
                        ns.provider_fallback_active(client)
                        or (info.model and provider_model_pin_refused(client))
                    )
                    else engine_attributed_model(
                        (info.model and provider_model_pin_partial(client)) or info.model or "",
                        client,
                    )
                ),
                completion,
                provider="claude_code" if is_cc else "acp",
                surface="subagent",
                # Ownership stamp (see _build_token_record): an app-dispatched
                # subagent's spend must be readable by that app's audit — the
                # illustrator lane of an app is exactly this path.
                app=info.app or "",
                # Explicit/inherited `agent` FIRST here — unlike every other
                # surface. Under session sharing this subagent reuses the
                # PARENT's runtime, so read_effective_agent() would report the
                # parent's agent and misattribute a `spawn_run(agent="…")` turn.
                # `agent` is already the resolved value (it inherits the parent
                # session's agent when the spawn did not name one), and the
                # helper stays as the fallback for when it is empty.
                agent=agent or read_effective_agent(client) or "",
                context_used=_used,
                context_window=_window,
                elapsed_ms=int((ns.time.monotonic() - row_t0[0]) * 1000),
                model_source=client,
                trigger="subagent",
                # The level this spawn asked for, as the run record keeps it,
                # and only a level this gateway knows: it arrives as the
                # caller's text, bounded in length alone, where a chat's level
                # passed the same set before its slot kept it. A level from the
                # role pin or a default is not on the record, so the row names
                # none. The pin the spawn asked for stays off the row: it is
                # the caller's text too, which the run's frames redact.
                reasoning_effort=_effort if _effort in get_reasoning_effort_values() else "",
                # The kind of work the spawn named, which the row keeps only
                # when it is on the closed list of kinds.
                task_kind=getattr(info, "task_kind", "") or "",
                # The tier ``model.route`` put this start in, when it was routed.
                routed_tier=getattr(info, "routed_tier", "") or "",
                # The session the run tree started from ("" on the record reads as
                # the parent's own key), so the Bot Usage card can count the row for
                # the Bot whose chat started it.
                root_session_key=(
                    getattr(info, "root_session_key", "")
                    or getattr(info, "parent_session_key", "")
                    or ""
                ),
            )
        )
        coordinator._manager._report_tasks.add(_usage_row)
        _usage_row.add_done_callback(coordinator._manager._report_tasks.discard)
    except Exception:
        ns.logger.debug("usage row (subagent) persist failed", exc_info=True)
    row_t0[0] = ns.time.monotonic()
