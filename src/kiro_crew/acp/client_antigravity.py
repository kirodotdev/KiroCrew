"""Google Antigravity-specific checks for an ``AcpClient`` session.

The standalone Antigravity runtime advertises its per-tool permission flow in
``default`` mode on releases 1.4.4 and 1.5.2, while ``auto_edit`` and ``yolo``
suppress those requests. Crew accepts only the verified releases at the handshake
so a later runtime cannot silently change the wire shape it checks. Signed-in 1.4.4
and 1.5.2 turns showed that file reads run without asking.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.acp.harness.antigravity import (
    ANTIGRAVITY_INSTALL_HINT,
    ANTIGRAVITY_VERIFIED_VERSIONS,
)
from kiro_crew.acp.transport_errors import AcpToolGateUnroutable
from kiro_crew.agent_sdk.backends import ACP_BACKEND_ANTIGRAVITY

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient


def _refuse_unverified_antigravity_version(self: AcpClient) -> None:
    """Refuse an Antigravity ACP runtime other than a verified release."""
    if self.backend == ACP_BACKEND_ANTIGRAVITY:
        version = self.agent_version
        if version in ANTIGRAVITY_VERIFIED_VERSIONS:
            return
        verified = " or ".join(ANTIGRAVITY_VERIFIED_VERSIONS)
        what = (
            f"Google Antigravity ACP {version} is not a version Kiro Crew verified "
            f"({verified}), so this chat was refused."
            if version
            else "Google Antigravity ACP did not report its version, so Kiro Crew could "
            f"not confirm it is a verified release ({verified}) "
            "and refused this chat."
        )
        raise AcpToolGateUnroutable(
            f"{what} {ANTIGRAVITY_INSTALL_HINT} Then start a new chat.",
            transient=False,
            user_worded=True,
        )
