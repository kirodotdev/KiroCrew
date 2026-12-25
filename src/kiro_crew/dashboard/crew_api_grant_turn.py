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
from typing import Final

from kiro_crew import session_mounts
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import local_authorization
from kiro_crew.dashboard.crew_api_app_turn import LOCAL_GRANT_APP_PREFIX
from kiro_crew.dashboard.crew_api_bots import _bot_identities
from kiro_crew.dashboard.local_authorization import BOTS_CHAT, LocalCredential

#: What ``POST /v1/responses`` needs of an app credential (``crew_api_scopes``).
RESPONSES_WRITE: Final = "responses:write"
_NO_BOT: Final = "no agent or Bot has that name"
_UNREADABLE: Final = "the Bot roster is unavailable"


@dataclass(frozen=True)
class GrantTurn:
    """What one turn of a local grant runs under, as read when its request arrived."""

    grant_id: str
    #: The member id of the Bot the turn names, as the grant holds it.
    member_id: str
    #: The grant's memory setting: ``read``, ``read_write`` or ``none``.
    memory: str
    #: The work folder of the turn's conversation, ``None`` for a turn with none.
    workspace: session_mounts.SessionWorkspace | None = None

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
    grant_id: str, needs: str | None, cfg: KiroCrewConfig | None = None
) -> dict[str, str | None]:
    """The Bots grant *grant_id* may run a turn with now, each with its member id.
    *cfg* is the config the roster is read from, else a fresh load.

    The one check of a grant's turn: :func:`_admit` asks it before a turn starts and
    :func:`may_continue` while one runs. Empty when the grant does not work now, is
    paused, its App is off, or it lost ``bots:chat`` or the scope *needs*. Raises when
    the roster or the grant record cannot be read: the caller answers that, and gives
    no Bot.
    """
    now_is = _bot_identities(cfg if cfg is not None else KiroCrewConfig.load())
    store = local_authorization.gateway_local_authorization()
    if needs is not None and not store.holds_scope(grant_id, needs):
        return {}
    return {name: now_is.get(name) for name in store.bots_a_turn_may_run(grant_id, now_is)}


def bots_of(credential: LocalCredential, cfg: KiroCrewConfig | None = None) -> list[str]:
    """The names ``GET /v1/models`` lists for *credential*, in the grant's order.

    *cfg*: read the roster from this config, so a caller that resolves those names
    again in it gets the same Bots the grant's member-id check named."""
    if not credential.allows(BOTS_CHAT):
        return []
    return grant_bots(credential.grant_id, cfg)


def grant_bots(grant_id: str, cfg: KiroCrewConfig | None = None) -> list[str]:
    """The Bot names grant *grant_id* may run a turn with now, as the grant's record
    reads (no token): none while it is paused, revoked, run out, its App is off, or it
    lost ``bots:chat``. Raises when the roster or the record cannot be read."""
    return list(_may_run(grant_id, None, cfg))


def gives_folder(grant_id: str, workspace: session_mounts.SessionWorkspace) -> bool:
    """Whether grant *grant_id* still gives the folder *workspace* works in. An installed
    App's work folder is no entry of its grant and goes only with the grant, so it is
    not asked for here. Raises when the grant record cannot be read."""
    store = local_authorization.gateway_local_authorization()
    if session_mounts.roots_still_given(workspace, store.workspace_roots(grant_id)):
        return True
    grant = store._working_grant(grant_id)
    return grant is not None and grant.get("kind") == local_authorization.KIND_INSTALLED


def may_continue(turn: GrantTurn) -> bool:
    """Whether *turn*, a ``POST /v1/responses`` turn, may run on: its grant would still
    be given a turn with the same Bot (:func:`_may_run`), and still gives the folder the
    turn works in (:func:`gives_folder`). A turn's lease asks this
    (``crew_api_response_background``), and so does the sweep after an owner's change
    (``crew_api_response_cancel``). Raises when the roster or the grant record cannot
    be read."""
    if turn.member_id not in _may_run(turn.grant_id, RESPONSES_WRITE).values():
        return False
    return turn.workspace is None or gives_folder(turn.grant_id, turn.workspace)


def judge_again(turn: GrantTurn) -> None:
    """Raise the :class:`TurnRefused` a request for *turn* would get now for its Bot or
    its work folder, by the reads of :func:`may_continue`; nothing while it may go on."""
    try:
        bot = turn.member_id in _may_run(turn.grant_id, RESPONSES_WRITE).values()
        folder = turn.workspace is None or gives_folder(turn.grant_id, turn.workspace)
    except Exception:  # noqa: BLE001 - neither the roster's nor the record's text is kept
        raise TurnRefused(503, "instance_unavailable", _UNREADABLE) from None
    if not bot:
        raise TurnRefused(404, "model_not_found", _NO_BOT)
    if not folder:
        raise TurnRefused(
            403, "workspace_not_granted", "the grant no longer gives this turn's work folder"
        )


def admit(credential: LocalCredential, model: str) -> GrantTurn:
    """The turn *credential* may start with *model*, or :class:`TurnRefused`. Asks no
    scope but ``bots:chat`` of the grant: the route judged the credential's own."""
    return _admit(credential, model, None)


def admit_response(credential: LocalCredential, model: str) -> GrantTurn:
    """:func:`admit` for ``POST /v1/responses``, whose scope the grant must also hold
    now: what :func:`may_continue` asks again while the turn runs."""
    return _admit(credential, model, RESPONSES_WRITE)


def _admit(credential: LocalCredential, model: str, needs: str | None) -> GrantTurn:
    """The turn *credential* may start with *model*, or :class:`TurnRefused`. *needs* is
    the scope of the route that starts it, asked of the grant as it is now.

    A Bot outside the grant is answered as a name that does not exist. A record
    that cannot be read starts no turn.
    """
    if not credential.allows(BOTS_CHAT):
        raise TurnRefused(403, "insufficient_scope", f"needs {BOTS_CHAT}")
    try:
        allowed = _may_run(credential.grant_id, needs)
        memory = local_authorization.gateway_local_authorization().memory_setting(
            credential.grant_id
        )
    except Exception:  # noqa: BLE001 - neither the roster's nor the record's text is kept
        raise TurnRefused(503, "instance_unavailable", _UNREADABLE) from None
    member_id = allowed.get(model)
    if not member_id:
        raise TurnRefused(404, "model_not_found", _NO_BOT)
    return GrantTurn(credential.grant_id, member_id, memory)
