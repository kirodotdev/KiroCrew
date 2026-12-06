"""The time one ``session_broadcast`` may spend on its deliveries, shared by the
backend that enforces it and the MCP client that sizes its one request from it.

Kept apart from ``validation.BROADCAST_TARGET_ALLOWANCE_SECS`` because that bound is
per delivery and this one is over the whole fan-out.
"""

from __future__ import annotations

#: Seconds ONE broadcast may spend on its deliveries, all targets together. kiro-cli
#: ends a whole MCP tool call at 120 s (``acp.kas_settings_mcp.KIRO_CLI_MCP_TIMEOUT_MS``),
#: well below ``MAX_BROADCAST_TARGETS * BROADCAST_TARGET_ALLOWANCE_SECS``, and a call
#: cut off there loses the per-target report while the gateway goes on delivering, so
#: a retry sends the message twice to the targets that already got it. The backend
#: starts a delivery only while a full per-target allowance still fits in this budget
#: and reports every target it did not reach as not sent; the MCP client sizes its one
#: request as this budget plus ``BROADCAST_RESPONSE_MARGIN_SECS``, which keeps the
#: report inside the call.
BROADCAST_DELIVERY_BUDGET_SECS = 90.0

#: The row code of a target the broadcast did not reach before its budget ran out.
#: Nothing was sent to it, so re-sending to it alone is safe; the MCP client keys its
#: "send again with only these targets" line on this code.
BROADCAST_NOT_SENT_CODE = "not_sent"
