"""Own partially constructed Session resources until publication succeeds.

The protocol adapter supplies its existing release/publish callbacks. No
session admission, authorization, persistence or tool availability is inferred
here. Both new and restored candidates follow the same ownership boundary.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable


@dataclass
class SessionCandidate:
    mcp: Any = None
    native: Any = None
    session: Any = None
    published: bool = False

    def publish(self, callback: Callable[..., None], **kwargs: Any) -> None:
        if self.session is None or self.published:
            raise RuntimeError("invalid Session candidate publication")
        callback(self.session, **kwargs)
        self.published = True


@contextmanager
def session_candidate(*, release: Callable[..., None], current: Callable[[str], Any],
                      trace: Callable[[str], None]):
    candidate = SessionCandidate()
    try:
        yield candidate
    finally:
        if not candidate.published:
            if candidate.session is not None:
                # A publisher may fail after committing the live identity. Its
                # resources then belong to the live registry, not this scope.
                if current(candidate.session.session_id) is not candidate.session:
                    release(candidate.session, suppress_errors=True)
            else:
                # Session construction itself may raise. Close only the raw
                # resources successfully returned to the candidate so far.
                failures = []
                for name, runtime in (("mcp", candidate.mcp), ("native", candidate.native)):
                    if runtime is not None:
                        try:
                            runtime.close()
                        except Exception as exc:
                            failures.append(f"{name}={type(exc).__name__}")
                if failures:
                    trace("unpublished session cleanup incomplete: " + ", ".join(failures))
