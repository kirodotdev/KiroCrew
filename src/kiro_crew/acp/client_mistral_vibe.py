"""``class MistralVibeAcpClient``: the per-session client for Mistral Vibe.

``AcpClient`` is the client every per-session backend shares. What only a
mistral-vibe session does lives here instead: reading the resolved permission
profile back off the answers that open and restore the session, the same hook
goose fills (``_reads_back_session_mode`` / ``_verify_session_mode``), so the
mid-session tripwire reaches Vibe too. ``AcpClient`` reaches it through the hook
it declares with the behaviour every other backend keeps, and this class fills
the hook. Building ``AcpClient`` for the mistral-vibe backend builds this class
(``AcpClient.__new__``), so no caller names it.
"""

from __future__ import annotations

from kiro_crew.acp import client_mistral_vibe_session as _client_mistral_vibe_session
from kiro_crew.acp.client_class import AcpClient
from kiro_crew.acp.types import ACP_BACKEND_MISTRAL_VIBE


class MistralVibeAcpClient(AcpClient, serves=ACP_BACKEND_MISTRAL_VIBE):
    """The ``AcpClient`` of a mistral-vibe session."""

    # The facade is the class's import path, so pickles and reprs keep naming it.
    __module__ = "kiro_crew.acp.client"

    # The ``AcpClient`` hooks this class fills, bound from the vibe session owner:
    # the session's ``modes`` block reports the profile the seeded ``VIBE_*``
    # clamp resolved, read back on session open and held mid-session.
    _reads_back_session_mode = True
    _verify_session_mode = _client_mistral_vibe_session._verify_session_mode
    _tripwire_mistral_vibe_mode = _client_mistral_vibe_session._tripwire_mistral_vibe_mode
    _tripwire_session_mode = _client_mistral_vibe_session._tripwire_session_mode
