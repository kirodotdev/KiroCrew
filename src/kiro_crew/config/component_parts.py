"""The parts of Kiro Crew a setting can restart alone, and what each restart interrupts.

A config field declared ``_meta(..., component="<name>")`` takes effect when the
part *name* restarts by itself; the rest of Kiro Crew, open chats included, keeps
running. ``config.schema`` serves each such field's part name with the field
(``restartsComponent``), and the Settings badge shows the dashboard catalog's
words for that part and what restarting it interrupts
(``components.restartRequiredBadge.parts.<name>``), which
``test_every_part_has_dashboard_words`` pins to every part here, with the same name
for the part and the same interrupts text as the English here. The English text
here is what ``find_settings`` rows, a ``setting.change`` card and ``kirocrew config``
show. The RFC's table of parts (``rfc-agent-self-change``) states the same facts.

A part may list settings its restarter applies without restarting it
(:attr:`Part.in_place`): the schema serves no part for them, and no surface names a
restart for them.

This module is data only, so the schema can read it at import. The restarter of
each part is registered by the gateway (:mod:`kiro_crew.part_restarters`), and
``test_every_component_field_has_a_registered_restarter`` pins the two together.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping


@dataclass(frozen=True)
class Part:
    """One part a setting restarts: its name, what its restart interrupts, and the
    settings its restarter applies without restarting it."""

    label: str
    interrupts: str
    #: Settings of this part whose change alone the restarter applies in place, so no
    #: surface names a restart for them (:func:`applies_in_place`).
    in_place: tuple[str, ...] = ()


PARTS: Mapping[str, Part] = MappingProxyType(
    {
        "cron_pool": Part(
            label="the cron worker pool",
            interrupts=(
                "No cron is stopped. Script and command crons already running or waiting "
                "finish on the current pool; the next one runs on a pool of the new size."
            ),
        ),
        "kas_engines": Part(
            label="each chat's agent",
            interrupts=(
                "Replies already running finish first. Each chat's next reply starts on a "
                "restarted agent with the new settings and continues the conversation "
                "where it was. New chats, sub-agents and background runs also start on "
                "restarted agents."
            ),
        ),
        "mcp_broker": Part(
            label="the shared MCP servers",
            interrupts=(
                "An open tool call on a shared MCP server fails and can be retried. Each "
                "chat's agent restarts once its reply ends and keeps its conversation. "
                "Resource subscriptions resume. A sign-in kept only in memory is asked for "
                "again."
            ),
            # What MCP Management writes and applies by itself, each with the apply a
            # Share press runs (``part_restarters._restart_mcp_broker``): the routed set
            # (``stub_servers``, and its deprecated alias ``poolable_servers``), the
            # per-server Share decision (``stub_overrides``) and the working-folder
            # answers (``cwd_use``, ``cwd_use_launch``).
            in_place=(
                "mcp_gateway.stub_servers",
                "mcp_gateway.poolable_servers",
                "mcp_gateway.stub_overrides",
                "mcp_gateway.cwd_use",
                "mcp_gateway.cwd_use_launch",
            ),
        ),
        "mcp_subscriptions": Part(
            label="resource subscriptions",
            interrupts=(
                "No chat is interrupted. Each resource subscription reconnects and picks up "
                "where it was saved. An update still waiting to wake its chat is dropped; "
                "the next update wakes the chat."
            ),
        ),
    }
)


def applies_in_place(name: str, path: str) -> bool:
    """Whether part *name*'s restarter applies a change to dotted *path* in place.

    True for a setting a part's :attr:`Part.in_place` names, or one under it (a keyed
    ``config set mcp_gateway.stub_overrides.<server>``).
    """
    part = PARTS.get(name)
    return part is not None and any(
        path == pre or path.startswith(pre + ".") for pre in part.in_place
    )
