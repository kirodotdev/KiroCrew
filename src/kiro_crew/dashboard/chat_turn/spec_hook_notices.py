"""The session-start notices for an agent spec's hooks a session does not run: ``confirm:
true`` hooks the backend cannot ask about, hooks nothing runs on the backend, and a
project spec's hooks Crew withholds. ``turn_spec_hooks`` posts them."""

from __future__ import annotations


def _spec_confirm_hooks_notice(agent: str, count: int) -> str:
    """The session-start notice for ``confirm: true`` spec hooks this backend skips."""
    hooks = "hook asks" if count == 1 else "hooks ask"
    return (
        f"Note: Agent {agent} has {count} {hooks} to be confirmed before running. "
        "This backend cannot ask, so they do not run in this session."
    )


def _spec_hooks_run_nowhere_notice(agent: str, events: list[str]) -> str:
    """The session-start notice for spec hooks that nothing runs on this backend."""
    return (
        f"Note: Agent {agent} has hooks on {', '.join(events)}. This backend does not run "
        "an agent's hooks, so they have no effect in this session."
    )


def _spec_withheld_hooks_notice(agent: str, *, user_hooks_run: bool) -> str:
    """The session-start notice for a project spec's ``hooks`` Crew does not run.

    *user_hooks_run* is whether the user-level spec of that name, the one read in
    the project spec's place, carries hooks this session runs. Only then does the
    notice say some still run; otherwise it names where a trusted hook can go.
    """
    lead = (
        f"Note: Project hooks for agent {agent} do not run in this session: Crew does "
        "not run commands from a project checkout."
    )
    if user_hooks_run:
        return f"{lead} The hooks in your user-level spec for agent {agent} still run."
    return f"{lead} To run a hook you trust, add it to your user-level spec for agent {agent}."
