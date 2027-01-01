"""KiroCrew computer use — read and drive desktop app windows via accessibility.

Public surface of the package. Importing it is **side-effect free**: no native
framework is loaded, no ``CDLL`` runs, no file is read, and no platform branch is
taken until :func:`get_shared_backend` is actually called. That is what lets the
Linux and Windows CI shards import the whole package and exercise its
platform-free logic without a driver.

Architecture in one paragraph: the ``kirocrew-computer`` MCP sidecar dispatches
tool calls into one synchronous chokepoint, which checks the keystone primary
enable, then governance, then the target policy, then the snapshot index's
freshness and fingerprint, and only then calls a
:class:`~kiro_crew.computer_use.backend.ComputerUseBackend`. The accessibility
tree is the primary channel; a screenshot is compressed, persisted to an
owner-only temp dir, and relayed as a path. A ``computer_get_state`` call that
asks with ``inline: true`` also gets it as an image when every condition in
:mod:`~kiro_crew.computer_use.inline_image` holds.

See ``docs/system-specs/modules/computer-use.md``.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.computer_use.backend import (  # noqa: F401
        ComputerUseBackend,
        UnsupportedBackend,
        get_shared_backend,
        platform_id_for_current_os,
        register_computer_use_backend,
        reset_shared_backend,
        select_default_backend,
    )
    from kiro_crew.computer_use.index import (  # noqa: F401
        SnapshotIndex,
        get_shared_index,
        reset_shared_index,
    )
    from kiro_crew.computer_use.types import (  # noqa: F401
        AppRef,
        BackendStatus,
        ComputerUseDenied,
        ComputerUseError,
        ComputerUseUnsupported,
        DriverResult,
        ElementRec,
        KeyParseError,
        PermissionProbe,
        PolicyConfig,
        Snapshot,
        SnapshotRequest,
        StaleIndex,
    )

#: Public name -> the module that binds it.
_LAZY_EXPORTS: dict[str, str] = {
    "ComputerUseBackend": "kiro_crew.computer_use.backend",
    "UnsupportedBackend": "kiro_crew.computer_use.backend",
    "get_shared_backend": "kiro_crew.computer_use.backend",
    "platform_id_for_current_os": "kiro_crew.computer_use.backend",
    "register_computer_use_backend": "kiro_crew.computer_use.backend",
    "reset_shared_backend": "kiro_crew.computer_use.backend",
    "select_default_backend": "kiro_crew.computer_use.backend",
    "SnapshotIndex": "kiro_crew.computer_use.index",
    "get_shared_index": "kiro_crew.computer_use.index",
    "reset_shared_index": "kiro_crew.computer_use.index",
    "AppRef": "kiro_crew.computer_use.types",
    "BackendStatus": "kiro_crew.computer_use.types",
    "ComputerUseDenied": "kiro_crew.computer_use.types",
    "ComputerUseError": "kiro_crew.computer_use.types",
    "ComputerUseUnsupported": "kiro_crew.computer_use.types",
    "DriverResult": "kiro_crew.computer_use.types",
    "ElementRec": "kiro_crew.computer_use.types",
    "KeyParseError": "kiro_crew.computer_use.types",
    "PermissionProbe": "kiro_crew.computer_use.types",
    "PolicyConfig": "kiro_crew.computer_use.types",
    "Snapshot": "kiro_crew.computer_use.types",
    "SnapshotRequest": "kiro_crew.computer_use.types",
    "StaleIndex": "kiro_crew.computer_use.types",
}

__all__ = [
    "AppRef",
    "BackendStatus",
    "ComputerUseBackend",
    "ComputerUseDenied",
    "ComputerUseError",
    "ComputerUseUnsupported",
    "DriverResult",
    "ElementRec",
    "KeyParseError",
    "PermissionProbe",
    "PolicyConfig",
    "Snapshot",
    "SnapshotIndex",
    "SnapshotRequest",
    "StaleIndex",
    "UnsupportedBackend",
    "get_shared_backend",
    "get_shared_index",
    "platform_id_for_current_os",
    "register_computer_use_backend",
    "reset_shared_backend",
    "reset_shared_index",
    "select_default_backend",
]


def __getattr__(name: str) -> Any:
    module = _LAZY_EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
