"""AWS credentials for a session whose own AWS files are hidden, after a person's yes.

A session asks with one tool (:data:`ACCESS_TOOL` on :data:`ACCESS_SERVER`). The
gateway resolves which account and role the request means through the owner's
host setup, and a person confirms the first use of each one since the gateway
started (``hold``). That yes covers every session. From then on an ``aws``
command in a session runs a small helper (``helper``), the helper asks the
gateway's listener (``listener``), and the listener hands back freshly resolved
credentials for the confirmed identity (``handout``). Nothing is handed out for
an identity no person confirmed, under any approval mode.

Everything that says who may have what is in this gateway's memory (``state``):
a restart forgets every confirm. No secret value is logged, recorded or returned
to a tool. Design: ``docs/request-for-change/rfc-aws-owner-granted-access.md``
(sections 6.2 and 8) and ``rfc-host-credential-vending.md`` (its AWS half).

Import the submodule you need; this package imports none of them.
"""

from __future__ import annotations

#: The Kiro Crew server and tool a session asks for AWS access with. The hold,
#: the approval record and the KAS ``ask`` rule all key on this exact pair, read
#: from the transport's trusted identity and never from a title or a payload.
ACCESS_SERVER = "kirocrew-core"
ACCESS_TOOL = "aws_access"

#: The variable that carries a spawn's hand-out bearer to the helper. It
#: authorises the hand-out listener and nothing else.
BEARER_ENV = "KIROCREW_AWS_HANDOUT"
