"""The anchor roots of each gate decision, and the walk block that shares them.

A bulk walk on a worker thread, such as the dashboard skill catalog walk, asks
``is_sensitive_resolved_path`` about each path it resolved. Inside a
:func:`walk_decision_roots` block an inline decision takes the anchor roots the block's
first one resolved for the same variables (:func:`_decision_roots` reads and fills
:data:`_walk_roots`), and nothing is kept after the block.

``kiro_crew.security.paths`` serves every name defined here, and a patch through it
reaches this module (:mod:`kiro_crew._facade_mirror`). This module reads the roots from
``paths_targets``, below it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from .paths_targets import (
    _ADAPTER_ROOT_ENVS,
    _OVERRIDE_ROOT_ENVS,
    _expanded_env_root,
    _resolve_root_anchors,
    _resolved_root_key,
    _ResolvedRoots,
)

#: The anchor roots each :func:`walk_decision_roots` block resolved, by the variables
#: they come from; ``None`` outside a block. Each value is a ``_ResolvedRoots``.
_walk_roots: ContextVar[dict[tuple[str | None, ...], Any] | None] = ContextVar(
    "_walk_roots", default=None
)


@contextmanager
def walk_decision_roots() -> Iterator[None]:
    """Resolve the anchor roots once for every inline decision in this block.

    A bulk walk on a worker thread asks :func:`is_sensitive_resolved_path` about each
    path it resolved, and every decision resolved ``$HOME`` and every override root
    again. In the block an inline decision takes the roots its first one resolved for
    the same variables: one view of the roots, as one rebuild is one view of the
    leaves. Nothing is kept after it, so a root repointed during a walk is read by the
    next one. A bounded decision resolves its own; a nested block uses the outer one.
    """
    if _walk_roots.get() is not None:
        yield
        return
    token = _walk_roots.set({})
    try:
        yield
    finally:
        _walk_roots.reset(token)


def _decision_roots(*, inline: bool = False) -> _ResolvedRoots:
    """Resolve the anchor roots for ONE gate decision.

    A decision matches a path against several lists (the gate's own, the apps'
    masks, the keystone artifact parents). A gate resolves the roots here once
    and hands the answer to every :func:`_home_dir_targets` lookup, so no lookup
    resolves them on its own. Nothing is kept past the decision or its :func:`walk_decision_roots`
    block, so the roots are fresh for each one. *inline* is :func:`_home_dir_targets`'s.
    """
    if inline:
        logical_home = str(Path.home())
        held: dict[tuple[str | None, ...], _ResolvedRoots] | None = _walk_roots.get()
        if held is None:
            return _resolve_root_anchors(logical_home)
        envs = [env for _field, env in _OVERRIDE_ROOT_ENVS] + list(_ADAPTER_ROOT_ENVS)
        inputs = (logical_home, *map(_expanded_env_root, envs))
        if inputs not in held:
            held[inputs] = _resolve_root_anchors(logical_home)
        return held[inputs]
    return _resolved_root_key()
