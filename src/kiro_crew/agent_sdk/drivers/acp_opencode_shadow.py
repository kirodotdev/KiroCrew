"""The opencode Side Chat shadow-tool answer, beside the ACP driver.

:func:`opencode_side_shadow_issue` reports why an opencode Side Chat or
thread-reply session cannot confine its side turn (a plugin or custom tool that
could replace a read-only built-in name). It lives here rather than inside the
ACP driver, which is at the 2,000-line cap.
"""

from __future__ import annotations

from typing import Any


def opencode_side_shadow_issue(env: Any, work_dir: str) -> str:
    """Why opencode Side Chat cannot confine its side turn, or ``""`` when it can.

    A plugin or custom tool that could replace a read-only built-in name runs
    without asking, so the side turn must not start. Function-local import keeps
    the ACP layer behind this driver (the agent-sdk-boundary gate refuses a new
    edge from application code).
    """
    from kiro_crew.acp.harness.opencode import opencode_side_shadow_issue as _impl

    return _impl(env, work_dir)
