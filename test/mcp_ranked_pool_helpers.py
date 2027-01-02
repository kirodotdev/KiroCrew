"""The runtime fabric's ranked step pool, made to fail once, for the shared loop's tests."""

from __future__ import annotations


def starve_the_ranked_pool_once(monkeypatch, attempts: list) -> None:
    """With the runtime fabric on the loop builds the fabric's ranked pool instead, so
    that pool's first start fails as ``_StarvedOnce``'s does (one *attempts* for both)."""
    from kiro_crew import mcp_shared_dispatch_fabric

    class _StarvedRanked(mcp_shared_dispatch_fabric.RankedStepPool):
        def __init__(self, workers: int, name: str) -> None:
            attempts.append(1)
            if len(attempts) == 1:
                raise RuntimeError("can't start new thread")
            super().__init__(workers, name)

    monkeypatch.setattr(mcp_shared_dispatch_fabric, "RankedStepPool", _StarvedRanked)
