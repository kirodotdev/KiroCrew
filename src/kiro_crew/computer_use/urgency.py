"""Mark a function whose caller waits for it, on the systems that want to be told.

macOS is told by :mod:`work_interval_macos`. Elsewhere nothing is loaded, and the function stays
the very same one.
"""

from __future__ import annotations

from typing import Any, Callable, TypeVar

from kiro_crew import platform_compat

_Call = TypeVar("_Call", bound=Callable[..., Any])


def somebody_waits(call: _Call) -> _Call:
    """*call*, which answers the same either way."""
    if not platform_compat.IS_MACOS:
        return call
    from kiro_crew.computer_use import work_interval_macos

    return work_interval_macos.working()(call)


def warm() -> None:
    """Load what that needs, before the first call."""
    if platform_compat.IS_MACOS:
        from kiro_crew.computer_use import work_interval_macos

        work_interval_macos.warm()
