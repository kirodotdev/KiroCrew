"""``load().hooks`` as the next ``KiroCrewConfig.load()`` serves it, without building the rest."""

from __future__ import annotations

from typing import Any, Callable

from kiro_crew.config import loader_pipeline as _pipeline
from kiro_crew.config.load_memo import _loader_is_original


def live_hooks_section(load: Callable[[], Any]) -> dict:
    """A cache hit: the entry's ``hooks`` coerced as ``build_config`` does. Else ``load().hooks``."""
    if not _loader_is_original(load):
        return load().hooks
    holder = _pipeline._CONFIG_CACHE.section(_pipeline._config_fingerprint(), "hooks")
    if holder is None:
        return load().hooks
    return _pipeline._coerced_section(holder, "hooks", set())
