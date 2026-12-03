"""The agent a start asks for: one rule for the code that starts it and the code that judges it."""


def requested_start_agent(
    named: str | None, execution: object = None, inherited: str | None = None
) -> str | None:
    """*named* (a run's agent, or what a chat's record runs), else the template a run's
    *execution* runs (a crewmate selection as its worker), else *inherited* (the slot's).

    ``None`` when nothing names one: each caller then applies its own default, and
    the session allocation may still start another agent than the one asked for.
    """
    if named:
        return named
    if execution is not None:
        from kiro_crew.mate_worker import spawn_worker_execution

        execution = spawn_worker_execution(execution) or execution
        recorded = str(getattr(execution, "template_id", "") or "")
        if recorded:
            return recorded
    return inherited or None
