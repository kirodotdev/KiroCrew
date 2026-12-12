"""The chat rows naming MCP servers that wait for a client secret or an organization sign-in.

KAS reports a remote server that cannot connect for one of two reasons a person
must act on, and neither is a sign-in a message can start:

- the authorization server refused its pre-registered OAuth client while Kiro
  Crew holds no client secret for it (``errorCode: client_secret_required``).
  The client may be a public one (PKCE, no secret) the server does not allow
  this sign-in flow, so the row hedges: a confidential client's secret goes on
  that server's MCP Servers row (``mcp_client_secret_store``), and any other
  client is checked on the authorization server. A ``client-credentials``
  server always needs a secret, so its own row says so plainly;
- it uses Enterprise-Managed Authorization (``oauth.mode`` ``enterprise`` or
  ``auto``) and waits for the organization (identity provider) sign-in, which a
  Kiro Crew chat cannot start (``enterpriseAuthorization.reason``
  ``idp-not-configured``, ``idp-sign-in-required`` or ``idp-session-expired``).

Both report ``failedAuthorization: false``, so the sign-in row
(``mcp_session._notice_mcp_sign_in_needed``) never names them and the chat would
otherwise only list them as failed. The session's MCP report keeps each such
server's kind (``mcp_report_bound.blocked_on``); this owner turns it into a row
per kind, naming each server once per chat. A row names servers and the identity provider's display
name, never a client id, an issuer URL or any other value from the server's config.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.gateway_notice import (
    GATEWAY_NOTICE_MCP_CLIENT_CREDENTIALS_SECRET_NEEDED_SEVERAL,
    GATEWAY_NOTICE_MCP_CLIENT_CREDENTIALS_SECRET_NEEDED_SINGLE,
    GATEWAY_NOTICE_MCP_CLIENT_SECRET_NEEDED_SEVERAL,
    GATEWAY_NOTICE_MCP_CLIENT_SECRET_NEEDED_SINGLE,
    GATEWAY_NOTICE_MCP_ORGANIZATION_SIGN_IN_NEEDED_SEVERAL,
    GATEWAY_NOTICE_MCP_ORGANIZATION_SIGN_IN_NEEDED_SINGLE,
    gateway_notice_meta,
)

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        DashboardState,
        _ChatSlot,
        append_and_surface,
        logger,
    )

#: The kinds the session MCP report's ``blocked`` map holds: the payload's wire
#: values of ``acp.mcp_report_bound.BLOCKED_CLIENT_SECRET`` and
#: ``BLOCKED_ORGANIZATION``. Restated here because application code reaches the
#: agent backend only through ``kiro_crew.agent_sdk``;
#: ``test_mcp_auth_blocked_notice.py`` pins the two equal.
BLOCKED_CLIENT_SECRET = "client_secret"
BLOCKED_ORGANIZATION = "organization"

#: ``meta.kind`` of the row naming servers that wait for a client secret.
MCP_CLIENT_SECRET_NEEDED_KIND = "mcp_client_secret_needed"
#: ``meta.kind`` of the row naming servers that wait for the organization sign-in.
MCP_ORGANIZATION_SIGN_IN_NEEDED_KIND = "mcp_organization_sign_in_needed"
#: How many servers a row names; the rest are counted.
_AUTH_BLOCKED_NOTICE_NAMES = 5

_KIND_BY_BLOCKED = {
    BLOCKED_CLIENT_SECRET: MCP_CLIENT_SECRET_NEEDED_KIND,
    BLOCKED_ORGANIZATION: MCP_ORGANIZATION_SIGN_IN_NEEDED_KIND,
}
#: The localized copy's token for a ``client-credentials`` server's row, which
#: always needs a secret: one server and several.
_CLIENT_CREDENTIALS_TOKENS = (
    GATEWAY_NOTICE_MCP_CLIENT_CREDENTIALS_SECRET_NEEDED_SINGLE,
    GATEWAY_NOTICE_MCP_CLIENT_CREDENTIALS_SECRET_NEEDED_SEVERAL,
)
#: The localized copy's token, for one server and for several (``gateway_notice``).
_TOKENS_BY_BLOCKED = {
    BLOCKED_CLIENT_SECRET: (
        GATEWAY_NOTICE_MCP_CLIENT_SECRET_NEEDED_SINGLE,
        GATEWAY_NOTICE_MCP_CLIENT_SECRET_NEEDED_SEVERAL,
    ),
    BLOCKED_ORGANIZATION: (
        GATEWAY_NOTICE_MCP_ORGANIZATION_SIGN_IN_NEEDED_SINGLE,
        GATEWAY_NOTICE_MCP_ORGANIZATION_SIGN_IN_NEEDED_SEVERAL,
    ),
}


def _listed(names: list[str], more: int) -> tuple[str, bool]:
    """*names* (and *more*) as one phrase, and whether it is one server."""
    if len(names) == 1 and not more:
        return names[0], True
    if more:
        return ", ".join(names) + f" and {more} more", False
    return ", ".join(names[:-1]) + f" and {names[-1]}", False


def _client_secret_needed_notice(names: list[str], more: int) -> str:
    """The row for servers whose authorization server refused their OAuth client,
    which may be a confidential client missing its secret or a public one."""
    listed, one = _listed(names, more)
    if one:
        return (
            f"⚠ {listed} is not connected: the authorization server refused its OAuth "
            "client. For a confidential client, add its secret on the server's row under "
            "MCP Servers, then start a new chat. Otherwise, check the client is allowed "
            "this sign-in flow."
        )
    return (
        f"⚠ These MCP servers are not connected: {listed}. Their authorization servers "
        "refused their OAuth clients. For a confidential client, add its secret on its "
        "server's row under MCP Servers, then start a new chat. Otherwise, check it is "
        "allowed this flow."
    )


def _client_credentials_secret_needed_notice(names: list[str], more: int) -> str:
    """The row for ``client-credentials`` servers, which always need a client secret."""
    listed, one = _listed(names, more)
    subject = f"{listed} is" if one else "These MCP servers are"
    tail = "" if one else f": {listed}"
    return (
        f"⚠ {subject} not connected{tail}. "
        f"{'Its OAuth client needs a client secret' if one else 'Their OAuth clients need client secrets'}"
        ", and Kiro Crew has none to send. "
        f"{'Add it' if one else 'Add each one'} on "
        f"{'the' if one else 'its'} server's row under MCP Servers, then start a new chat."
    )


def _organization_sign_in_needed_notice(names: list[str], more: int, idp: str) -> str:
    """The row for servers that wait for the organization sign-in."""
    listed, one = _listed(names, more)
    subject = f"{listed} (an MCP server you added) is" if one else "These MCP servers you added are"
    tail = "" if one else f": {listed}"
    via = f" ({idp})" if idp else ""
    return (
        f"⚠ {subject} not connected{tail}. "
        f"{'It uses' if one else 'They use'} your organization's sign-in{via}, which a Kiro "
        "Crew chat cannot start. To use "
        f"{'it' if one else 'them'} here, remove oauth.mode from "
        f"{'the' if one else 'each'} server's entry in your MCP config and sign in to "
        f"{'the server' if one else 'each server'} instead."
    )


def _told_in_chat(slot: "_ChatSlot", kind: str) -> set[str]:
    """The servers a row of *kind* already covered in this chat: the ones it named
    and the ones it counted as "and N more" (``meta.covered``)."""
    return {
        name
        for row in slot.messages
        if isinstance(row, dict)
        and row.get("role") == "notice"
        and isinstance(meta := row.get("meta"), dict)
        and meta.get("kind") == kind
        for key in ("servers", "covered")
        for name in meta.get(key) or ()
        if isinstance(name, str)
    }


def _notice_mcp_auth_blocked(
    state: "DashboardState",
    slot: "_ChatSlot",
    blocked: Any,
    idp: str,
    client_credentials: frozenset[str] = frozenset(),
) -> None:
    """One row per kind naming this session's servers that wait for a client secret
    or the organization sign-in, each server named once per chat.

    *blocked* is the session MCP report's ``blocked`` map, *idp* its identity
    provider's display name and *client_credentials* the servers the session sent
    with ``oauth.mode`` ``client-credentials`` (the report's ``client_credentials``,
    read off the sent entry, so drawing a row reads no file), all already redacted
    by the caller (``mcp_session._redacted_auth_blocked``). The map comes from the host's status
    snapshots only, so a host that reports no such kind draws nothing.
    Best-effort: a row that cannot be built is skipped.
    """
    import json

    try:
        if not isinstance(blocked, dict) or not blocked:
            return
        rows: list[tuple[str, list[str], str, tuple[str, str]]] = []
        for blocked_kind, kind in _KIND_BY_BLOCKED.items():
            told = _told_in_chat(slot, kind)
            names = [
                name
                for name, what in blocked.items()
                if what == blocked_kind and isinstance(name, str) and name and name not in told
            ]
            if not names:
                continue
            if blocked_kind != BLOCKED_CLIENT_SECRET:
                rows.append((kind, names, blocked_kind, _TOKENS_BY_BLOCKED[blocked_kind]))
                continue
            plain = client_credentials
            for group, tokens in (
                ([n for n in names if n in plain], _CLIENT_CREDENTIALS_TOKENS),
                ([n for n in names if n not in plain], _TOKENS_BY_BLOCKED[blocked_kind]),
            ):
                if group:
                    rows.append((kind, group, blocked_kind, tokens))
        for kind, names, blocked_kind, (single, several) in rows:
            shown = names[:_AUTH_BLOCKED_NOTICE_NAMES]
            more = len(names) - len(shown)
            secret = blocked_kind == BLOCKED_CLIENT_SECRET
            if not secret:
                text = _organization_sign_in_needed_notice(shown, more, idp)
            elif single == GATEWAY_NOTICE_MCP_CLIENT_CREDENTIALS_SECRET_NEEDED_SINGLE:
                text = _client_credentials_secret_needed_notice(shown, more)
            else:
                text = _client_secret_needed_notice(shown, more)
            args: dict[str, str | int] = {"servers": json.dumps(shown), "more": more}
            if not secret:
                args["idp"] = idp
            # The English `text` is for channel mirrors and SSE readers; the
            # dashboard draws the token's copy in the reader's language.
            append_and_surface(
                state,
                slot,
                "notice",
                text,
                "msg msg-warn",
                meta={
                    "kind": kind,
                    "servers": shown,
                    "more": more,
                    # Every server the row stands for, the counted ones too, so a
                    # later publish does not post a second row for them.
                    **({"covered": names} if more else {}),
                    **gateway_notice_meta(
                        single if len(shown) == 1 and not more else several, **args
                    ),
                },
            )
    except Exception:  # noqa: BLE001 - an informational row must never fail a turn
        logger.debug("Failed to show the MCP client secret or organization notice", exc_info=True)
