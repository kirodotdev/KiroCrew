"""ACP request state and compatibility alias for Session-owned runtime state."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

from ..session.session_state import Session as Session


@dataclass
class PendingClientRequest:
    event: threading.Event = field(default_factory=threading.Event)
    response: dict[str, Any] | None = None
