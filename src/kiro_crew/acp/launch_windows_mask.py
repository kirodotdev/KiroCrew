"""The Windows harness mask's launcher argv for one child (``launch.wrap_harness_child``).

``acp.launch`` imports :func:`_windows_mask_argv` and calls it for each harness child.
"""

from __future__ import annotations


def _windows_mask_argv(
    backend: str,
    argv: list[str],
    mode: str,
    hidden: tuple[str, ...],
    expose: tuple[str, ...],
    write: tuple[str, ...],
    grant: tuple[str, ...],
    project: str,
) -> tuple[list[str], str | None] | None:
    """The Windows-mask launcher argv for one child of *backend*, or ``None``.

    ``None`` whenever the Windows harness mask is not what masks this harness here
    (``tool_gate.windows_mask_state``): off Windows, an unlisted harness, or a host
    where a sandbox backend applies the mask itself. Blocking.
    """
    from kiro_crew import sandbox_windows
    from kiro_crew.agent_sdk import tool_gate

    state = tool_gate.windows_mask_state(backend, mode)
    if state is None:
        return None
    return sandbox_windows.mask_argv(
        argv,
        mode=mode,
        hidden=tool_gate.windows_mask_hidden(hidden),
        expose=tool_gate.windows_mask_expose_files(backend, hidden, expose),
        state=state,
        other_state=tool_gate.windows_mask_other_state(backend),
        write=write,
        grant=grant,
        project=project,
    )
