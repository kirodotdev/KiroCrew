"""The manifest an in-place update checked, for that update's own activation.

An in-place update reads the checkout's ``app.json`` once, checks it, and records it.
Registration, scheduler sync and backend start then read the manifest again; inside
:func:`activating_checkout` they get the checked one, so a file changed in between
cannot be activated under the earlier approval. Nothing imports this module at start,
so a reader finds it in ``sys.modules`` only while an update may be activating.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import Context, ContextVar
from pathlib import Path

from kiro_crew.apps.manifest import AppManifest

_ACTIVATING: ContextVar[dict[Path, AppManifest] | None] = ContextVar("app_activation", default=None)


@contextmanager
def activating_checkout(path: Path, manifest: AppManifest) -> Iterator[None]:
    """Use *manifest* for the checkout manifest at *path* inside this block."""
    active = {path: manifest}
    token = _ACTIVATING.set(active)
    try:
        yield
    finally:
        active.clear()  # A task the activation started can outlive it.
        _ACTIVATING.reset(token)


def activating_manifest(path: Path) -> AppManifest | None:
    active = _ACTIVATING.get()
    return active.get(path) if active else None


def checkout_context() -> Context:
    """Carry just the checked manifest into a lifecycle executor call."""
    ctx = Context()
    if active := _ACTIVATING.get():
        ctx.run(_ACTIVATING.set, active)
    return ctx
