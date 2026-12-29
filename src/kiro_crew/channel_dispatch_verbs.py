"""The verbs a channel agent may not call because they start work outside its turn.

A leaf, so the containment gate every ``kirocrew-core`` call passes
(``mcp_core_parts.governance._deny_channel_agent_dispatch``) reads the list without
importing :mod:`kiro_crew.channel`, the channel runtime, which a core server
otherwise never loads. :mod:`kiro_crew.channel` re-exports it and folds it into
``CHANNEL_AGENT_BLOCKED_TOOLS``.
"""

from __future__ import annotations

# The dispatch verbs: a channel agent may not START work that outlives its own
# confined turn.  Every verb here creates or drives an execution context the
# channel agent does not itself occupy, and that context is NOT confined -- a
# spawned descendant's session key is ``subagent:<id>``, so a containment check
# keyed on a ``channel:`` identity does not recognise the descendant, and the
# descendant holds the full default toolset including every name in the list
# below.  The verbs are therefore refused at the channel agent's OWN hop, where
# its ``channel:`` identity is the one thing already verified.
#
# Per verb: ``spawn_run`` and ``spawn_sub_agents`` create a descendant outright;
# ``spawn_continue`` dispatches a fresh task into an existing run's
# conversation; ``spawn_steer`` injects text a running descendant executes as
# part of its turn; ``workflow_run`` and ``workflow_rerun_subtree`` run an
# orchestration of agents, and ``workflow_author`` exists only to feed them;
# ``task_run`` starts the autonomous task runner; ``register_hook`` opens a
# dedicated session an external POST drives; ``webhook_connection`` lets an external
# POST start turns in the caller's chat; ``pod_up`` boots a preview gateway;
# the restart, API and provision verbs restart it, drive it and build it.
#
# The observe-and-tear-down verbs are deliberately ABSENT, and their absence is
# the qualifier this invariant needs rather than an omission: ``spawn_list``,
# ``spawn_status``, ``spawn_release``, ``spawn_stop``, ``workflow_status``, ``workflow_result``,
# ``workflow_list``, ``workflow_cancel``, ``workflow_library_list``,
# ``pod_ls``, ``pod_status``, ``pod_provision_status`` and ``pod_down`` read or
# end a context that already exists and start no turn.  ``spawn_status`` returns
# a retained transcript, so how widely that read is scoped is a question about
# read scope and not about this boundary.
CHANNEL_AGENT_BLOCKED_DISPATCH_TOOLS: tuple[str, ...] = (
    "spawn_run",
    "spawn_sub_agents",
    "spawn_continue",
    "spawn_steer",
    "workflow_run",
    "workflow_author",
    "workflow_rerun_subtree",
    "task_run",
    "register_hook",
    "webhook_connection",
    "pod_up",
    "pod_restart",
    "pod_api",
    "pod_provision_start",
)
