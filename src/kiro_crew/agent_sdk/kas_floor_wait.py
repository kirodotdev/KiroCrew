"""The warm pool's start gates, reached through this boundary from ``session_pool``.

:func:`kas_extract_held` holds a KAS pool while the engine's unpacked files are
recorded broken (:mod:`kiro_crew.acp.kas_extract_repair`), and
:func:`warm_pool_start_held` adds the hold a signed-out start records
(:mod:`kiro_crew.acp.kiro_signin_hold`). The module name is kept for its importers.
"""

from __future__ import annotations


def wait_kas_floor_verdict_blocking() -> None:
    """Return at once: no kiro-cli floor verdict exists to wait for.

    Kept for the Auto-Improvement app: its releases 1.0.3 to 1.0.13 call it before every
    turn, and a host that adopted one keeps it until its owner updates the app. Delete it
    when no supported home can hold one of those releases.
    """


async def kas_extract_held(provider: object) -> bool:
    """Whether the warm pool should not start *provider* on a recorded broken KAS extract.

    No filesystem call unless one was recorded (``kas_extract_repair.warm_pool_held``).
    """
    from kiro_crew.acp.kas_extract_repair import warm_pool_held

    return await warm_pool_held(provider)


async def warm_pool_start_held(provider: object) -> bool:
    """Whether the warm pool should not start *provider* now, for any recorded cause.

    The causes are a broken KAS extract (:func:`kas_extract_held`) and a kiro-cli
    sign-in that failed a start (:mod:`kiro_crew.acp.kiro_signin_hold`).
    """
    from kiro_crew.acp import kiro_signin_hold

    backend = _pool_backend(provider)
    held = backend is not None and kiro_signin_hold.held(backend)
    return held or await kas_extract_held(provider)


def _pool_backend(provider: object) -> str | None:
    """The harness id *provider* starts, or None when it names none."""
    backend = getattr(getattr(provider, "_client", None), "backend", None)
    return backend if isinstance(backend, str) else None


def note_warm_pool_start_failed(exc: BaseException, provider: object) -> None:
    """Record a pool start failure that every retry would repeat until sign-in returns."""
    from kiro_crew.acp import kiro_signin_hold
    from kiro_crew.acp.transport_errors import AcpAuthRequired

    backend = _pool_backend(provider)
    if isinstance(exc, AcpAuthRequired) and backend is not None:
        kiro_signin_hold.note_signed_out(backend)
