"""The write side of the automation model: one request in, the store's own answer out.

:class:`AutomationWrites` is built with one adapter per tool (dependency
injection): the callable that writes that tool's existing store today. It
applies a request by handing that adapter the request's arguments, so the store
bytes, the tool's answer and its errors are the store's own. A recorder sees
every request and its answer.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from kiro_crew.automation_model.requests import AutomationRequest

Writer = Callable[[Mapping[str, Any]], Any]


class AutomationWrites:
    def __init__(self, writers: Mapping[str, Writer], *, recorder: Any = None) -> None:
        self._writers = dict(writers)
        self._recorder = recorder

    def apply(self, request: AutomationRequest) -> Any:
        """Write *request* through its tool's store adapter; returns its answer as is."""
        writer = self._writers[request.tool]
        answer = writer(request.args)
        if self._recorder is not None:
            try:
                self._recorder.record((request, answer))
            except Exception:
                pass  # a recorder never changes a write's answer
        return answer
