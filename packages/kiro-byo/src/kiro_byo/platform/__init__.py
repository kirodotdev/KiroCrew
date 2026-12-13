"""Cross-platform adapter foundation for the lightweight ACP core.

The core imports :class:`PlatformAdapter` and :func:`current_platform` from
here. Concrete Windows and POSIX/macOS behaviour stays behind the contract so
call sites do not accumulate ``sys.platform``/``os.name`` branches.
"""

from __future__ import annotations

from .contracts import (
    CONTRACT_VERSION,
    PlatformAdapter,
    SignalKind,
    SpawnOptions,
)
from .registry import current_platform

__all__ = [
    "CONTRACT_VERSION",
    "PlatformAdapter",
    "SignalKind",
    "SpawnOptions",
    "current_platform",
]
