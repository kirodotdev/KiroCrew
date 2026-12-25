"""Provider-neutral observations needed by prompt delivery, not wire messages."""

from __future__ import annotations

from typing import Protocol

CONTEXT_EVENT_AGENT_CHANGED = "agent_switched"
CONTEXT_EVENT_CLEAR = "clear_status"
CONTEXT_EVENT_COMPACTION = "compaction_status"
CONTEXT_EVENT_COMPLETED = "complete"
CONTEXT_EVENT_TEXT = "text_chunk"
CONTEXT_EVENT_TOOL = "tool_call"
CONTEXT_EVENT_TOOL_RESULT = "tool_result"
#: The ``tool_status`` values of a tool call that has not ended yet.
CONTEXT_TOOL_OPEN_STATUSES = frozenset({"pending", "in_progress"})


class ContextStreamEvent(Protocol):
    """Read-only completion evidence shared by context-capable drivers."""

    @property
    def kind(self) -> str: ...

    @property
    def text(self) -> str: ...

    @property
    def control_notice(self) -> bool: ...

    @property
    def stop_reason(self) -> str: ...

    @property
    def synthetic_completion(self) -> bool: ...

    @property
    def refusal(self) -> object | None: ...


class ContextPromptProvider(Protocol):
    """The narrow provider view the application prompt builder consumes.

    Obtain it through context_provider_of(), not a structural isinstance probe:
    dynamic mocks/proxies must not manufacture an opt-in through __getattr__.
    The delivery holder stays opaque here; its application owner validates it.
    """

    @property
    def essential_delivery(self) -> object: ...

    @property
    def context_incarnation(self) -> object: ...

    @property
    def context_provider_type(self) -> str: ...

    @property
    def native_context_documents(self) -> dict[str, str]: ...

    @property
    def member_dispatch_mounted(self) -> bool | None: ...

    @property
    def session_head_started(self) -> bool: ...

    @property
    def session_head_held(self) -> bool: ...

    @property
    def native_steering(self) -> bool: ...

    @property
    def reports_compaction(self) -> bool: ...

    @property
    def cwd(self) -> str: ...

    @property
    def served_model(self) -> str: ...

    @property
    def loads_project_memory(self) -> bool: ...

    @property
    def user_memory_loaded(self) -> frozenset[str]: ...

    @property
    def local_memory_held(self) -> bool | None: ...
