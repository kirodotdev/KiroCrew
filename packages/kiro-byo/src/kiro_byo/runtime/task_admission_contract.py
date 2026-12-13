"""Task eligibility and consumer-side admission port. No budget ownership."""
from __future__ import annotations
from typing import Any, Protocol

def fresh_optional_task(task: Any) -> bool:
    return (task.generation == 0 and task.continuation_count == 0
            and task.spec.role == 'worker' and not task.spec.required
            and task.spec.tool_policy == 'read_only' and task.spec.backend == 'model'
            and not task.cancel_event.is_set() and task.status in {'planned', 'running'})


class WorkerBatchAdmission(Protocol):
    def finish(self, task: Any) -> None: ...
    def initial_budget_refusal(self, task: Any) -> Any: ...
    def admit(self, task: Any, phase: str) -> tuple[bool, str, dict | None]: ...
    def retry_budget_exhausted(self, task: Any) -> bool: ...
    def note_tool_bundle(self, task: Any) -> None: ...
