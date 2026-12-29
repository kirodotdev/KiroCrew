"""``POST /v1/crew/token``.

The exchange is served on the entry port only. These cases call the gateway's own port,
where it is a Crew API route that needs a credential: the owner's bearer reaches it and
is answered 404, and an app credential is refused by tier. The exchange itself is
``test_crew_api_entry_grants.py``'s.
"""

from __future__ import annotations

from e2e.crew_api_contract_spec import APP, OWNER, Case

CASES = [
    Case("off the entry port the route is not served", OWNER, 404, "not_found"),
    Case("an app credential is refused", APP, 403, "owner_only"),
]
