"""The one result type every handler returns.

``accepted`` carries the handler's result, ``refused`` a reason, ``error`` the
exception the handler raised. Cancellation is never an outcome: it propagates,
so the caller that owns the attempt still owns its cancellation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final, Literal

Status = Literal["accepted", "refused", "error"]

ACCEPTED: Final = "accepted"
REFUSED: Final = "refused"
ERROR: Final = "error"


@dataclass(frozen=True)
class Outcome:
    status: Status
    result: Any = None
    reason: str = ""
    error: BaseException | None = None

    @classmethod
    def accepted(cls, result: Any = None) -> Outcome:
        return cls(ACCEPTED, result=result)

    @classmethod
    def refused(cls, reason: str) -> Outcome:
        return cls(REFUSED, reason=reason or "refused")

    @classmethod
    def failed(cls, error: BaseException) -> Outcome:
        return cls(ERROR, error=error, reason=type(error).__name__)

    @property
    def is_accepted(self) -> bool:
        return self.status == ACCEPTED

    @property
    def is_refused(self) -> bool:
        return self.status == REFUSED

    def unwrap(self) -> Any:
        """The result; re-raises the handler's own exception; ``None`` on refusal."""
        if self.status == ERROR and self.error is not None:
            raise self.error
        return self.result if self.status == ACCEPTED else None
