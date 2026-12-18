"""The ``AcpClient`` start error for a Windows harness mask that did not finish labelling.

``client_start._admit_scope`` raises it when the launcher's labelling walk passes
``mask_start.PREPARE_TIMEOUT_S`` without writing the harness-started line (see
``mask_start``).
"""

from __future__ import annotations

from kiro_crew.acp.transport_errors import AcpError


class AcpMaskPrepareTimeout(AcpError):  # noqa: N818
    """The Windows harness mask did not finish labelling within its bound.

    The ``AcpClient`` twin of the runtime's ``AcpRuntimeError`` mask timeout, in the
    ``AcpError`` family so that every caller of the client handles it.
    ``transient`` is fixed ``False`` for the same reason: the cause is the size of
    the data home being labelled, and each retry repeats the whole walk. A distinct
    type, so ``ensure_ready`` can end the start without its one retry.
    ``user_worded`` is ``True``: the text is fixed Kiro Crew wording from
    ``mask_start.timeout_message``, so a chat surface shows the diagnosis
    instead of its generic "try again" reply.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, transient=False, user_worded=True)
