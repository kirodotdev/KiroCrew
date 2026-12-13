"""ACP host compatibility seams.

Stable ACP semantics live in the server. Product-specific metadata is decoded
through a host adapter so KiroCrew hints never become implicit protocol truth.
Other ACP clients simply receive the generic adapter and therefore cannot
silently pin Kiro-only model/effort fields.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..protocol import host_declares_visible_streaming

# Per-session negotiation result recorded at session creation. Runtime
# projections read this flag; absent means "not negotiated" (final-only).
VISIBLE_STREAMING_SESSION_FLAG = "visible_streaming_negotiated"


def session_supports_visible_streaming(session: Any) -> bool:
    """Whether this session negotiated opt-in visible streaming.

    The ACP server sets the flag from ``HostAdapter.supports_visible_streaming``
    when the session is created. Until then the safe default is ``False``.
    """
    return getattr(session, VISIBLE_STREAMING_SESSION_FLAG, False) is True


@dataclass(frozen=True)
class SessionHostHints:
    host: str = "generic"
    requested_model: str = ""
    requested_effort: str = ""
    requested_thinking: str = ""


class AcpHostAdapter:
    name = "generic"

    def session_hints(self, params: dict[str, Any]) -> SessionHostHints:
        return SessionHostHints(host=self.name)

    def supports_visible_streaming(self, params: dict[str, Any]) -> bool:
        """Generic ACP clients never negotiate Kiro-specific capabilities."""
        return False


class KiroCrewHostAdapter(AcpHostAdapter):
    name = "kirocrew"

    def session_hints(self, params: dict[str, Any]) -> SessionHostHints:
        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        kiro = meta.get("kiro") if isinstance(meta.get("kiro"), dict) else {}
        return SessionHostHints(
            host=self.name,
            requested_model=str(kiro.get("modelId") or "").strip(),
            requested_effort=str(kiro.get("effortLevel") or "").strip(),
            requested_thinking=str(kiro.get("thinkingMode") or "").strip().lower(),
        )

    def supports_visible_streaming(self, params: dict[str, Any]) -> bool:
        """Kiro/Crew opts in per session by mirroring the advertised path.

        Crew must send ``_meta.kiro.streaming.visible.v1 = true`` on
        ``session/new`` (or load/resume). The operator-side environment switch
        is checked separately by the runtime.
        """
        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        return host_declares_visible_streaming(meta)


_GENERIC = AcpHostAdapter()
_KIRO = KiroCrewHostAdapter()


def adapter_for_session_params(params: dict[str, Any]) -> AcpHostAdapter:
    meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
    if isinstance(meta.get("kiro"), dict):
        return _KIRO
    return _GENERIC
