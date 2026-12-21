"""Which Bots a local grant may run a turn with, and what such a turn runs under.

An app credential from local authorization starts a turn on ``POST /v1/responses``
only with a Bot of its grant, and only while the grant holds ``bots:chat`` under the
terms its owner was shown (``LocalAuthorization.bots_a_turn_may_run``). ``GET
/v1/models`` lists the same Bots. Both read the grant and the Bot roster again on
every call, so a grant revoked, or a Bot deleted and made again, is out at once.

Every function here blocks: it reads ``config.json`` and the grant record.
"""

from __future__ import annotations

from dataclasses import dataclass

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import local_authorization
from kiro_crew.dashboard.crew_api_app_turn import LOCAL_GRANT_APP_PREFIX
from kiro_crew.dashboard.crew_api_bots import _bot_identities
from kiro_crew.dashboard.local_authorization import BOTS_CHAT, LocalCredential


@dataclass(frozen=True)
class GrantTurn:
    """What one turn of a local grant runs under, as read when its request arrived."""

    grant_id: str
    #: The member id of the Bot the turn names, as the grant holds it.
    member_id: str
    #: The grant's memory setting: ``read``, ``read_write`` or ``none``.
    memory: str

    @property
    def claim(self) -> str:
        """What the turn's session carries as its owner (``crew_api_app_turn.grant_of``)."""
        return LOCAL_GRANT_APP_PREFIX + self.grant_id


class TurnRefused(Exception):
    """Why a grant's turn is not started: the status, the error code and its message."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _may_run(
    credential: LocalCredential, cfg: KiroCrewConfig | None = None
) -> dict[str, str | None]:
    """The Bots *credential*'s grant may run a turn with now, each with its member id.

    *cfg* is the config the roster is read from, else a fresh load. Empty without
    ``bots:chat``. Raises when the roster or the grant record cannot be read: the
    caller answers that, and gives no Bot.
    """
    if not credential.allows(BOTS_CHAT):
        return {}
    now_is = _bot_identities(cfg if cfg is not None else KiroCrewConfig.load())
    names = local_authorization.gateway_local_authorization().bots_a_turn_may_run(
        credential.grant_id, now_is
    )
    return {name: now_is.get(name) for name in names}


def bots_of(credential: LocalCredential, cfg: KiroCrewConfig | None = None) -> list[str]:
    """The names ``GET /v1/models`` lists for *credential*, in the grant's order.

    *cfg*: read the roster from this config, so a caller that resolves those names
    again in it gets the same Bots the grant's member-id check named."""
    return list(_may_run(credential, cfg))


def admit(credential: LocalCredential, model: str) -> GrantTurn:
    """The turn *credential* may start with *model*, or :class:`TurnRefused`.

    A Bot outside the grant is answered as a name that does not exist. A record
    that cannot be read starts no turn.
    """
    if not credential.allows(BOTS_CHAT):
        raise TurnRefused(403, "insufficient_scope", f"needs {BOTS_CHAT}")
    try:
        allowed = _may_run(credential)
        memory = local_authorization.gateway_local_authorization().memory_setting(
            credential.grant_id
        )
    except Exception:  # noqa: BLE001 - neither the roster's nor the record's text is kept
        raise TurnRefused(503, "instance_unavailable", "the Bot roster is unavailable") from None
    member_id = allowed.get(model)
    if not member_id:
        raise TurnRefused(404, "model_not_found", "no agent or Bot has that name")
    return GrantTurn(credential.grant_id, member_id, memory)
