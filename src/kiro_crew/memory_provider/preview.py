"""The memory provider Feature preview switch.

Until the owner turns it on, no part of the memory provider feature can be
reached. With the switch off (the default) the configured ``memory.provider``
and every per-store ``provider_mode`` read as Crew's own memory
(:func:`kiro_crew.memory_provider.resolver._chosen`), every
``/api/memory/provider`` route answers 404, and ``permissions.memoryAdmin`` is
neither granted nor honoured.

Three things turn it on, any one enough:

* ``KIROCREW_MEMORY_PROVIDER_PREVIEW=1`` in the gateway's environment (exactly
  ``1``);
* the owner's stored choice in the ``memory_provider_preview.json`` keystone,
  written only by the owner-only ``PUT /api/memory/provider-preview``
  (:mod:`kiro_crew.memory_provider.routes_preview`); an in-sandbox agent cannot
  write the file;
* ``memory.provider.mode`` already set to ``replace`` or ``augment``
  (:func:`config_chose_provider`), as an owner could on 0.14.0, which shipped the
  setting before this switch existed.

The stored choice is read once, when the gateway starts
(:func:`snapshot_at_start`), and :func:`preview_enabled` answers from that
snapshot for the life of the process, so a changed choice applies on the next
start and the switch reports ``restart_required`` until then. The mechanism is
the Shared Crew switch's (:class:`kiro_crew.shared_crew.preview.PreviewSwitch`),
bound here to this switch's variable and keystone.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.shared_crew.preview import PreviewSetting, PreviewSwitch, gate

#: The gateway environment variable that opts this host into the preview.
PREVIEW_ENV = "KIROCREW_MEMORY_PROVIDER_PREVIEW"


def _path() -> Any:
    from kiro_crew.config.loader import memory_provider_preview_path

    return memory_provider_preview_path()


_SWITCH = PreviewSwitch(PREVIEW_ENV, _path)
env_override = _SWITCH.env_override
read_stored = _SWITCH.read_stored
#: Persists the owner's choice in place; the running process's answer stays.
write_stored = _SWITCH.write_stored
snapshot_at_start = _SWITCH.snapshot_at_start


#: Whether config named a provider when this process started; ``None`` until read.
_config_choice: bool | None = None


def config_chose_provider() -> bool:
    """Whether ``memory.provider.mode`` was ``replace`` or ``augment`` at start.

    0.14.0 shipped that setting with no preview switch, so an owner who picked a
    provider there counts as opted in and keeps it. Read once, like the stored
    choice; an unreadable config reads as no choice.
    """
    global _config_choice
    if _config_choice is None:
        try:
            from kiro_crew.config.loader import KiroCrewConfig

            mode = getattr(KiroCrewConfig.load().memory.provider, "mode", "builtin")
        except Exception:  # noqa: BLE001 -- no readable choice is no choice
            mode = "builtin"
        _config_choice = mode in ("replace", "augment")
    return _config_choice


def preview_enabled() -> bool:
    """The environment override, the stored choice at start, or a provider config chose."""
    return env_override() or snapshot_at_start() or config_chose_provider()


def current_setting() -> PreviewSetting:
    """Read the stored choice and compare it with what this process runs.

    A provider config chose reads as stored on: it keeps the preview on whatever the
    keystone says, so the switch shows on and asks for no restart.
    """
    stored = read_stored() or config_chose_provider()
    return PreviewSetting.of(stored, env_override(), preview_enabled())


def reset_for_tests() -> None:
    """Forget both start-time reads, so the next answer reads them again."""
    global _config_choice
    _config_choice = None
    _SWITCH.reset_for_tests()


def preview_only(handler: Callable[[Any], Awaitable[Any]]) -> Callable[[Any], Awaitable[Any]]:
    """404 while the memory provider preview is off, checked when the request arrives."""
    return gate(lambda: preview_enabled(), handler)


__all__ = [
    "PREVIEW_ENV",
    "current_setting",
    "env_override",
    "preview_enabled",
    "preview_only",
    "read_stored",
    "reset_for_tests",
    "snapshot_at_start",
    "write_stored",
]
