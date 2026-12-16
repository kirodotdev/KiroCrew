"""Ask the owner on the dashboard for the host-exec grant an older install never got.

The pod gate's authority is a marker only the gateway writes (the host-exec grant),
not ``apps/dev-fleet/installed.json`` (agent writable, renamable). An install that
turned Dev Fleet on before the marker existed has ``enabled: true`` in the record and
no marker, so every agent pod tool is refused until the owner turns the app off and on
again.

This module gives that owner a direct path. When an agent's pod tool call finds no
grant, it asks the gateway for it through the App Kit context the gateway built for
this app, ``ctx.lifecycle.request_host_exec_grant`` (level 74, through ``_host``). The
gateway does the asking and the writing, for this app's own name only:

* it raises ONE person-only approval card in the calling chat, only while the record
  says Dev Fleet is on and governance permits activating it, so a Trust or YOLO sweep
  leaves it open and an app token never answers it;
* it writes the grant only on an answer the card's shared-decision record names the
  owner as giving, after reading the record and governance again under the record
  lock ``disable_app`` holds, so a teammate's yes, an answer no person gave and a
  disable in between write nothing;
* it writes the card's title and the closing sentence of its detail line, and a
  Security Event Log row for every decision (``dev-fleet.host_exec_grant``);
* it keeps the owner's "no" until it restarts, so a looping agent cannot raise the
  card again; an unanswered card can be asked again on a later call.

The record is only the reason to ask, never the authority: a forged record raises the
card at most. This module writes only the card's question and the first half of its
detail line, and the refusal an agent reads while the card is open.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.apps.builtins.dev_fleet._host import request_host_exec_grant

#: How long a pod tool call waits for the owner's answer before it is refused with
#: "asked, call again". Below the shortest declared ``timeoutSeconds`` of a pod tool
#: (30s, ``pod_provision_status``), so the agent always hears the answer.
ANSWER_WAIT_SECS = 20.0

#: The card's question. States only what the gateway measured: the record says on,
#: no grant exists. The record is agent-writable, so the card never claims the owner
#: turned the app on.
CARD_TEXT = (
    "An agent asks to start Dev Fleet pods on this machine. Pods run code outside "
    "the sandbox. Dev Fleet shows as on but holds no grant, which happens when it "
    "was turned on before a security update. Allow agents to start pods?"
)
#: The first half of the card's detail line. The gateway appends the rest: that Allow
#: does the same as turning the app on in the App Store, and to reject when the owner
#: never turned it on.
CARD_PURPOSE = "Reject keeps pods refused."

#: The refusal while the card is still open.
ASKED_TEXT = (
    "The owner was asked on the dashboard to allow Dev Fleet pods on this machine. "
    "Call this tool again after they allow it."
)


async def ask_owner_for_grant(request: Any) -> str:
    """Try to get the missing grant from the owner for one agent pod tool call.

    *request* is the agent tool call this gateway route is answering; the card shows
    in the dashboard tab of its session. ``"granted"`` when the grant is there now;
    ``"asked"`` while a card waits for the owner; ``""`` when nobody is asked (the
    grant was never due, the owner already said no, there is no dashboard to ask) or
    the owner did not allow it, so today's refusal stands.
    """
    return await request_host_exec_grant(
        request, text=CARD_TEXT, purpose=CARD_PURPOSE, wait_secs=ANSWER_WAIT_SECS
    )
