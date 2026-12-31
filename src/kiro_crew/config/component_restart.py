"""Restart one part of Kiro Crew when a setting it owns changes.

A field declared ``_meta(..., component="<name>")`` is not hot in place and does
not wait for a gateway restart either: its part restarts by itself. The fields of
a part are read off the schema (:func:`component_paths`), and what the part is and
what restarting it interrupts come from :data:`~kiro_crew.config.component_parts.PARTS`.

:func:`register_component` subscribes a part's restarter on the process config
watcher for exactly those fields. The restarter runs on the event loop and
receives the owner and the :class:`~kiro_crew.config.live.ConfigChange`. It checks
the change at once and returns ``None`` when it is done, or the work of the restart
as an awaitable. That work runs on a :class:`PartRestarts` queue, outside the
watcher's per-applier bound: a broker stop may drain for longer than the bound,
and a cancel in the middle of one would leave the part down. The queue runs one
restart at a time, in the order the changes came, so two quick saves never stop
and start the same part at once. A save that comes while a restart of its part is
still waiting its turn joins that restart instead of queueing another: the
restarter is asked again with both changes as one, and that one restart reads
the saved settings when it runs, so a burst of saves restarts the part, and
resets its chats, once. When the two as one leave nothing to restart (a later save
put the value back), the waiting restart is dropped.

A restarter that raises leaves the running part as it was: the watcher logs the
failure and retries the change on its next tick, and :class:`ConfigDeferred`
retries it without an error (a degraded section, a part not up yet). Work that
fails on the queue is retried the same way: its paths are marked stale on the
watcher, which delivers them again on the next tick.
"""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kiro_crew.config.component_parts import PARTS, Part, applies_in_place
from kiro_crew.config.schema import SCHEMA_REGISTRY, restarts_component

if TYPE_CHECKING:
    # The watcher is imported where a restarter registers, so a reader of the part
    # rows (a settings search, a change card) does not load it.
    from kiro_crew.config.live import ConfigChange, Subscription

logger = logging.getLogger(__name__)

#: Takes the owner and the change; returns ``None`` or the restart's awaitable work.
Restarter = Callable[[Any, "ConfigChange"], "Awaitable[object] | None"]


def component_paths(name: str) -> tuple[str, ...]:
    """The schema paths whose field names *name* as its part, in schema order."""
    return tuple(e.path for e in SCHEMA_REGISTRY if e.restarts_component == name)


def restarts_part(path: str) -> Part | None:
    """The part that restarts alone when dotted *path* changes, or ``None``.

    ``None`` for a setting the part's restarter applies in place
    (:attr:`~kiro_crew.config.component_parts.Part.in_place`): a change to it alone
    restarts nothing, so no surface (a ``setting.change`` card, ``find_settings``,
    ``kirocrew config``) names a restart for it.
    """
    name = restarts_component(path)
    if not name or applies_in_place(name, path):
        return None
    return PARTS.get(name)


def part_restart_rows(path: str) -> list[dict[str, str]]:
    """The change-card rows naming the part a write to *path* restarts, if any.

    A ``setting.change`` card shows them under the value change, so the owner
    sees what pressing it restarts and interrupts before pressing. Each row names
    its ``field`` and the ``part``, so the dashboard words them from its own
    catalog (the Settings badge's words for that part); ``label`` and ``after``
    stay the English for every other reader of the card.
    """
    name = restarts_component(path)
    return part_rows(name) if name and restarts_part(path) is not None else []


#: The ``restart_scope`` row's English, for a part an agent change restarts.
GATEWAY_WIDE = "Every chat on this gateway, not only this Bot"


def part_rows(name: str, *, gateway_wide: bool = False) -> list[dict[str, str]]:
    """The change rows naming part *name*'s restart and what it interrupts.

    With *gateway_wide*, a third row says the restart reaches every chat: the change
    is to one Bot (a capabilities save that restarts the shared MCP servers).
    """
    part = PARTS.get(name)
    if part is None:
        return []
    rows = [
        {"field": "restarts_part", "part": name, "label": "Restarts", "after": part.label},
        {
            "field": "restart_interrupts",
            "part": name,
            "label": "Interrupts",
            "after": part.interrupts,
        },
    ]
    if gateway_wide:
        rows.append(
            {"field": "restart_scope", "part": name, "label": "Affects", "after": GATEWAY_WIDE}
        )
    return rows


@dataclass
class _Queued:
    """One scheduled restart: its work, its retry, and the change it was asked for."""

    work: Awaitable[object]
    retry: Callable[[frozenset[str]], None] | None
    change: ConfigChange | None
    started: bool = False


class PartRestarts:
    """One owner's part restarts, run one at a time in the order they were asked for.

    Each restart runs on its own task, kept in the owner's ``_background_tasks`` when
    it has that set (the gateway does) so shutdown sees it, and here as well so it is
    never collected mid-run. A restart starts once the one before it has finished,
    whatever that one's outcome; a cancel of the queue's task does not cancel the one
    before it. A restart scheduled for a *part* that already has one waiting (not
    started) replaces that one's work and keeps its place (:meth:`waiting`).
    """

    def __init__(self) -> None:
        self._tail: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._waiting: dict[str, tuple[_Queued, asyncio.Task[None]]] = {}

    def waiting(self, part: str) -> ConfigChange | None:
        """The change a restart of *part* that has not started yet was asked for, or ``None``."""
        held = self._waiting.get(part)
        return held[0].change if held is not None else None

    def discard(self, part: str) -> None:
        """Drop a restart of *part* that has not started: a later change left nothing to do."""
        held = self._waiting.pop(part, None)
        if held is not None:
            entry = held[0]
            _close(entry.work)
            entry.work, entry.retry, entry.change = _nothing(), None, None

    def schedule(
        self,
        owner: object,
        work: Awaitable[object],
        *,
        label: str,
        retry: Callable[[frozenset[str]], None] | None = None,
        part: str | None = None,
        change: ConfigChange | None = None,
    ) -> asyncio.Task[None]:
        """Run *work* after every restart scheduled before it; returns its task.

        *label* names the part in the failure warning. *retry* receives the paths to
        deliver again when *work* raises: those a :class:`ConfigDeferred` names, or
        none for "all of them". With *part*, a restart of that part still waiting its
        turn takes *work*, *retry* and *change* in place of its own (its work is
        closed unrun), and its task is returned.
        """
        from kiro_crew.config.live import ConfigDeferred

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            _close(work)
            raise
        held = self._waiting.get(part) if part is not None else None
        if held is not None:
            entry, waiting = held
            _close(entry.work)
            entry.work, entry.retry, entry.change = work, retry, change
            return waiting
        entry = _Queued(work=work, retry=retry, change=change)
        before = self._tail

        def leave() -> None:
            if part is not None and self._waiting.get(part, (None,))[0] is entry:
                del self._waiting[part]

        async def run() -> None:
            try:
                if before is not None and not before.done():
                    # ``wait`` and not ``gather``: a cancel of this task must not
                    # cancel the restart it waits behind.
                    await asyncio.wait({before})
                entry.started = True
                leave()
                await entry.work
            except asyncio.CancelledError:
                raise
            except ConfigDeferred as deferred:
                logger.debug("%s restart deferred; retried on the next tick", label)
                if entry.retry is not None:
                    entry.retry(deferred.paths)
            except Exception:
                logger.warning(
                    "%s did not take the new settings; what runs keeps its previous "
                    "settings until a later try succeeds",
                    label,
                    exc_info=True,
                )
                if entry.retry is not None:
                    entry.retry(frozenset())
            finally:
                if not entry.started:
                    leave()
                    _close(entry.work)

        task: asyncio.Task[None] = loop.create_task(run(), name=f"part-restart: {label}")
        self._tail = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        if part is not None:
            self._waiting[part] = (entry, task)
        tracked = getattr(owner, "_background_tasks", None)
        if isinstance(tracked, set):
            tracked.add(task)
            task.add_done_callback(tracked.discard)
        return task


async def _nothing() -> None:
    """The work of a restart a later change made unnecessary."""


def _close(work: Awaitable[object]) -> None:
    """Close a coroutine that will never run, so it is not reported as never awaited."""
    close = getattr(work, "close", None)
    if callable(close):
        close()


def register_component(
    name: str, owner: object, restart: Restarter, *, queue: PartRestarts | None = None
) -> Subscription:
    """Subscribe *restart* for the fields of part *name*, acting on *owner*.

    *owner* is held weakly, so a discarded orchestrator drops out of the watcher.
    The restart's work runs on *queue* (a queue of its own when none is given). The
    caller keeps the returned subscription alive and cancels it on teardown.
    """
    from kiro_crew.config import live
    from kiro_crew.config.live import ConfigDeferred

    part = PARTS[name]
    paths = component_paths(name)
    if not paths:
        raise ValueError(f"no setting names the part {name!r}")
    restarts = queue if queue is not None else PartRestarts()
    label = part.label[:1].upper() + part.label[1:]
    subscription: list[Subscription] = []

    def apply(target: object, change: ConfigChange) -> None:
        earlier = restarts.waiting(name)
        if earlier is not None:
            # One restart for both: it reads the saved settings when it runs.
            change = dataclasses.replace(
                change, old=earlier.old, changed=earlier.changed | change.changed
            )
        try:
            work = restart(target, change)
        except ConfigDeferred:
            raise
        except Exception:
            logger.warning(
                "%s did not restart with the new settings; the running one keeps its "
                "previous settings until a later try succeeds",
                label,
            )
            raise
        if not inspect.isawaitable(work):
            # The merged change needs no restart, so the waiting one, made for the
            # earlier values, must not run.
            restarts.discard(name)
            return
        missed = frozenset(p for pre in paths for p in change.under(pre))

        def retry(deferred: frozenset[str]) -> None:
            sub = subscription[0] if subscription else None
            watcher = sub._watch if sub is not None else None
            if sub is not None and watcher is not None:
                watcher._mark_stale(sub, deferred or missed)

        restarts.schedule(target, work, label=label, retry=retry, part=name, change=change)

    sub = live.watch()._subscribe_owned(owner, paths, apply, f"component.{name}")
    subscription.append(sub)
    return sub
