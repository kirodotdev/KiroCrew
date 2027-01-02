"""``kirocrew grants``: the machine owner answers an app's grant request in a terminal.

The commands for a grant that exists (``list``, ``pause``, ``resume``, ``revoke``) are
in :mod:`kiro_crew.cli_grants_held`; they use this module's credential, its calls and
its checks.

An app on this machine asks for a grant through local authorization
(``GET /oauth/authorize``) and waits. The owner answers on the Owner routes of the
Crew API. These commands are a terminal's way to those routes:

* ``requests`` lists what waits (``GET /v1/crew/owner/grant-requests``).
* ``show`` prints one request (``GET /v1/crew/owner/grant-requests/{request_id}``).
* ``approve`` and ``deny`` answer one
  (``POST /v1/crew/owner/grant-requests/{request_id}/decision``).

The commands hold no authority of their own. Each mints a two-minute owner credential
of kind ``session`` through ``/api/token/local``, over the connection that is proved
to be this install's gateway (``cli_server_peer``), and sends it as
``Authorization: Bearer``. The gateway's host-owner gate decides. The credential
stays in this process: it is never printed, logged or written.

``approve`` gives an app a credential, so a person has to be at the keyboard:

* it does not run from an agent session's shell (``mcp_caller.resolve_own_identity``);
* it needs an interactive terminal, and has no flag that stands in for one;
* it asks for the request's ``user_code``, the code the app shows on its own screen,
  so the owner approves the request of the app they are looking at.

No command prints that code, as text or as JSON: a code the terminal showed could be
typed back without a look at the app, and the typed code would prove nothing.

An approval that is asked for and known not to be given writes one ``denied``
audit row (``cli_grants.approve``) with the reason, whether this process refused it
or the gateway did. A row that cannot be written is a warning on stderr and changes
nothing else. An unconfirmed decision writes none unless its failure proves it
was not recorded: the command says the outcome is unknown, and the gateway's own
row is the record.

Those three keep an agent or a script from running the verb. They authorize nothing.
``deny`` only refuses, so it runs anywhere; without a terminal it needs ``--yes``.

Every text an app or a chat supplied is printed through :func:`_shown`.
"""

from __future__ import annotations

import argparse
import hmac
import json
import sys
import textwrap
import time
import unicodedata
import urllib.error
import urllib.request
from typing import Any, Final

from kiro_crew.cli_server_peer import (
    _GatewayPeerRefused,
    _owner_verified_secret_urlopen,
    loopback_dial_host,
    loopback_url_host,
)
from kiro_crew.config.loader import read_local_secret
from kiro_crew.port_resolution import resolve_client_port
from kiro_crew.preview_text import drop_format_chars
from kiro_crew.terminal_safe import safe_terminal_line

#: The audit operation of a connection these commands open and of an approval this
#: process refuses before it asks the gateway.
OPERATION: Final = "cli_grants"
_TIMEOUT_SECS: Final = 20
_REQUESTS: Final = "/v1/crew/owner/grant-requests"
#: The scope an approval never gives unless the owner names it (the route's rule).
_BOTS_CHAT: Final = "bots:chat"
#: The memory settings an approval may name, as the route accepts them.
MEMORY_SETTINGS: Final = ("read", "read_write", "none")
#: The scopes ``create-remote`` may name, as the route accepts them
#: (``crew_api_owner_remote.SCOPES``), and the days it accepts.
REMOTE_SCOPES: Final = (
    "responses:write",
    "approvals:answer",
    "bots:manage",
    "owner:read",
    "bots:restart",
)
#: Those the route gives only together with ``bots:manage`` (its ``NEEDS_MANAGE``).
REMOTE_NEEDS_MANAGE: Final = frozenset({"bots:restart"})
REMOTE_DAYS: Final = 30
REMOTE_DAYS_MAX: Final = 90
#: Line and paragraph separators that safe_terminal_line leaves as written.
#: Format characters go through drop_format_chars; tabs become spaces in _shown.
_NEVER_SHOWN: Final = frozenset({"Zl", "Zp"})
_NOT_VERIFIED: Final = "reported by the app, not verified"
#: Why a decision that was handed to the connection is known not to be recorded: the
#: gateway answered with a proven pre-write refusal, or the peer check refused the
#: socket before any request bytes were written. Any other failure is unknown.
_NOT_APPROVED: Final = frozenset({"gateway-refused", "gateway-not-verified"})
_AUDIT_TEXT_MAX: Final = 64
#: The same for a row that names a credential by its name: the longest name the gateway
#: takes (``local_authorization.CLIENT_NAME_MAX``).
_AUDIT_NAME_MAX: Final = 80


class _Refused(Exception):
    """Why the command stops, as the line it prints. A decision may have been recorded.

    ``reason`` is the audit word of a refused approval (:func:`_approve`), ``code`` the
    gateway's own word for its refusal.
    """

    def __init__(self, message: str, reason: str = "gateway-unavailable", code: str = "") -> None:
        super().__init__(message)
        self.reason = reason
        self.code = code


def _shown(value: Any) -> str:
    """*value* as one terminal line: no control sequence, no line break or tab, and
    no invisible or text-reordering (format) character."""
    text = "".join(
        " " if ch == "\t" else ch
        for ch in str(value)
        if unicodedata.category(ch) not in _NEVER_SHOWN
    )
    return safe_terminal_line(drop_format_chars(text))


def _http_failure_reason(status: int) -> str:
    """Only proven pre-write refusals mean the decision was not recorded.

    The owner/token gates answer 401/403 before the handler; the decision handler
    and LocalAuthorization.decide reject 400/404/409/422 before _write. Other
    statuses are not classified as refusals: there is no decision rate limiter,
    and an unexpected status cannot prove that this POST was not recorded.
    """
    return "gateway-refused" if status in {400, 401, 403, 404, 409, 422} else "gateway-error"


def _api_error(exc: urllib.error.HTTPError) -> tuple[str, str]:
    """``(code, message)`` of a gateway error body, empty strings when it has none."""
    try:
        body = json.loads(exc.read())
    except Exception:  # noqa: BLE001 -- the peer's bytes must not crash the command
        return "", ""
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        return str(error.get("code") or ""), str(error.get("message") or "")
    if isinstance(body, dict):
        return str(body.get("code") or ""), str(error or "")
    return "", ""


def _send(req: urllib.request.Request, port: int) -> Any:
    """The JSON answer to *req* from this install's gateway on *port*.

    :class:`urllib.error.HTTPError` passes through for the caller to read.
    """
    try:
        with _owner_verified_secret_urlopen(
            req, port, _TIMEOUT_SECS, operation=OPERATION, tcp_after_stale_socket=True
        ) as resp:
            answer = json.loads(resp.read())
    except _GatewayPeerRefused as exc:
        # Refused on the connected socket, before a byte of the request is written.
        raise _Refused(
            f"gateway ownership could not be verified on port {port}: {exc}",
            "gateway-not-verified",
        ) from exc
    except urllib.error.HTTPError:
        raise
    except Exception as exc:  # noqa: BLE001 -- every transport failure is one line
        from kiro_crew.loopback_http import deadline_expired

        if deadline_expired(exc):
            raise _Refused(
                f"gateway on port {port} is up but did not answer in time (busy)"
            ) from exc
        raise _Refused(f"gateway not running (cannot reach it on port {port})") from exc
    if not isinstance(answer, dict):
        raise _Refused(f"the answer on port {port} is not a gateway's (no JSON object)")
    return answer


def _credential(port: int) -> str:
    """A two-minute owner credential for the Crew API, minted for this one use."""
    secret = read_local_secret(port, dial_host=loopback_dial_host(port))
    if not secret:
        raise _Refused("gateway not running; start it with: kirocrew gateway")
    mint = urllib.request.Request(
        f"http://{loopback_url_host(port)}:{port}/api/token/local?ttl=2m&kind=session",
        headers={"X-Local-Secret": secret},
    )
    try:
        token = _send(mint, port).get("token")
    except urllib.error.HTTPError as exc:
        code, message = _api_error(exc)
        raise _Refused(
            f"gateway refused the owner credential (HTTP {exc.code} {_shown(code)}): "
            f"{_shown(message)}",
            _http_failure_reason(exc.code),
        ) from exc
    if not isinstance(token, str) or not token:
        raise _Refused("gateway returned no credential")
    return token


def _call(port: int, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    """One Owner route call as the owner. Raises :class:`_Refused` for every error."""
    return _call_with(_credential(port), port, method, path, body)


def _call_with(
    token: str, port: int, method: str, path: str, body: dict[str, Any] | None = None
) -> Any:
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {"Authorization": f"Bearer {token}"}
    if path.startswith("/api/"):  # a dashboard route reads the session from its cookie alone
        headers = {"Cookie": f"mc_token_{port}={token}"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        f"http://{loopback_url_host(port)}:{port}{path}", data=data, headers=headers, method=method
    )
    try:
        return _send(req, port)
    except urllib.error.HTTPError as exc:
        code, message = _api_error(exc)
        raise _Refused(
            f"gateway refused (HTTP {exc.code} {_shown(code)}): {_shown(message)}",
            _http_failure_reason(exc.code),
            code,
        ) from exc


def _is_id(value: Any) -> bool:
    """Whether *value* is one path segment that can add nothing to a URL."""
    return (
        isinstance(value, str)
        and value.isascii()
        and value.replace("_", "").replace("-", "").isalnum()
    )


def _request_path(request_id: str) -> str:
    # The id is one path segment of the owner's own typing: nothing in it may add one.
    if not _is_id(request_id):
        raise _Refused("that is not a grant request id", "bad-request-id")
    return f"{_REQUESTS}/{request_id}"


def _remaining(expires_at: Any, now: float) -> str:
    try:
        left = int(expires_at) - int(now) if isinstance(expires_at, (int, float)) else 0
    except (ValueError, OverflowError):  # JSON's NaN and Infinity
        left = 0
    if left <= 0:
        return "expired"
    return f"{left // 60} min" if left >= 120 else f"{left} s"


def _names(values: Any) -> list[str]:
    return [_shown(v) for v in values] if isinstance(values, list) else []


def _table(rows: list[dict[str, Any]], now: float) -> list[str]:
    head = ("REQUEST", "APP", "CLIENT ID", "SCOPES", "BOTS", "EXPIRES IN")
    cells = [
        (
            _shown(row.get("id", "")),
            _shown(row.get("client_name", "")),
            _shown(row.get("client_id", "")),
            " ".join(_names(row.get("requested_scopes"))) or "-",
            " ".join(_names(row.get("requested_bots"))) or "-",
            _remaining(row.get("expires_at"), now),
        )
        for row in rows
    ]
    widths = [max(len(line[i]) for line in (head, *cells)) for i in range(len(head))]
    return [
        "  ".join(cell.ljust(width) for cell, width in zip(line, widths, strict=True)).rstrip()
        for line in (head, *cells)
    ]


def _giving(row: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    """The decision body an approval sends, checked against what the app asked for.

    A value the app did not ask for is refused here: the route would refuse it too,
    after the owner typed the code.
    """
    body: dict[str, Any] = {"decision": "approve"}
    for flag, field, asked in (
        ("scope", "scopes", "requested_scopes"),
        ("bot", "bots", "requested_bots"),
        ("entitlement", "entitlements", "requested_entitlements"),
    ):
        chosen = list(dict.fromkeys(getattr(args, flag) or []))
        listed = row.get(asked)
        wanted: list[Any] = listed if isinstance(listed, list) else []
        extra = [value for value in chosen if value not in wanted]
        if extra:
            raise _Refused(
                f"--{flag} {_shown(extra[0])} is not in this request; it asks for: "
                + (", ".join(_names(wanted)) or "none"),
                "not-requested",
            )
        if chosen:
            body[field] = chosen
    if args.memory:
        body["memory"] = args.memory
    if args.no_chat_titles:
        body["chat_titles"] = False
    if args.memory_global:
        body["memory_global"] = True
    return body


def _described(row: dict[str, Any], now: float, giving: dict[str, Any] | None) -> list[str]:
    """What the owner reads before answering: all the request carries."""
    status = _shown(row.get("status", ""))
    waits = (
        f"waits {_remaining(row.get('expires_at'), now)} more" if status == "pending" else status
    )
    lines = [
        f"Grant request {_shown(row.get('id', ''))}  ({waits})",
        "",
        f"  App          {_shown(row.get('client_name', ''))}   ({_NOT_VERIFIED})",
        f"  Client ID    {_shown(row.get('client_id', ''))}   ({_NOT_VERIFIED})",
        f"  Redirect     {_shown(row.get('redirect_uri', ''))}",
        "",
    ]

    def given(field: str, value: str, default: bool, flag: str) -> str:
        if giving is None:
            return ""
        chosen = giving.get(field)
        yes = default if chosen is None else value in chosen
        return "   -> given" if yes else f"   -> not given (add --{flag} {value})"

    # What the route gives when the approval names no scope: every scope asked for
    # but bots:chat and a scope whose entitlement the approval does not give.
    from kiro_crew.dashboard.local_authorization import ENTITLED_SCOPES

    entitled = set((giving or {}).get("entitlements", []))
    lines.append("  Scopes asked")
    for scope in _names(row.get("requested_scopes")) or ["(none)"]:
        default = scope != _BOTS_CHAT and ENTITLED_SCOPES.get(scope, "") in ("", *entitled)
        lines.append(f"    {scope}{given('scopes', scope, default, 'scope')}")
    lines.append("  Bots asked")
    for bot in _names(row.get("requested_bots")) or ["(none)"]:
        lines.append(f"    {bot}{given('bots', bot, False, 'bot') if bot != '(none)' else ''}")
    entitlements = _names(row.get("requested_entitlements"))
    if entitlements:
        lines.append("  Entitlements asked")
        for name in entitlements:
            lines.append(f"    {name}{given('entitlements', name, False, 'entitlement')}")
    folders = row.get("requested_workspace_roots")
    if isinstance(folders, list) and folders:
        # Counted, never listed: this command gives no folder, and a path is not
        # shown where the owner could mistake one spelling for another.
        lines.append(
            f"  Work folders asked   {len(folders)}   (not given here; the Owner API"
            " decision gives them)"
        )
    if giving is not None:
        lines.append(f"  Memory       {giving.get('memory', 'read')}   (applies with {_BOTS_CHAT})")
        titles = "hidden" if giving.get("chat_titles") is False else "shown"
        lines.append(f"  Chat titles  {titles}   (applies with the chat list scope)")
        recall = "readable" if giving.get("memory_global") is True else "not readable"
        lines.append(f"  Global memory {recall}   (applies with memory:read and memory.global)")
    for granted in ("granted_scopes", "granted_bots", "granted_entitlements"):
        if granted in row:
            label = granted.replace("_", " ").capitalize()
            lines.append(f"  {label}: {', '.join(_names(row[granted])) or 'none'}")
    if row.get("granted_memory"):
        lines.append(f"  Granted memory: {_shown(row['granted_memory'])}")
    notices = row.get("scope_notices")
    for scope, text in notices.items() if isinstance(notices, dict) else ():
        lines += ["", f"  About {_shown(scope)}:"]
        lines += textwrap.wrap(_shown(text), 76, initial_indent="    ", subsequent_indent="    ")
    titles_sample = _names(row.get("sample_titles"))
    if titles_sample:
        lines += ["", "  Chat titles this app would see:"]
        lines += [f"    {title}" for title in titles_sample]
    return lines


def _audit_text(value: str, kind: str) -> str:
    most = _AUDIT_NAME_MAX if kind == "name" else _AUDIT_TEXT_MAX
    return "".join(c for c in value if " " <= c <= "~")[:most]


def _audit_refused(
    target_id: str, reason: str, verb: str = "approve", kind: str = "request"
) -> None:
    """Record a *verb* that was asked for here and not done: an approval of a request,
    or a pause, a resume or a revoke of a grant."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="cli",
            operation=f"{OPERATION}.{verb}",
            outcome="denied",
            source="cli",
            resources=f"{kind}={_audit_text(target_id, kind)}",
            error=reason,
        )
    except Exception:  # noqa: BLE001 -- the audit row must never change the outcome
        print("warning: the refusal could not be written to the audit log", file=sys.stderr)


def _interactive_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _refuse_without_a_person(verb: str, why: str, nothing: str) -> None:
    """Stop *verb* where no person is at the keyboard, before anything is sent.

    *why* is what the verb needs the terminal for and *nothing* is what did not
    happen, both as the refusal says them.
    """
    from kiro_crew.mcp_caller import resolve_own_identity

    identity = resolve_own_identity()
    if identity.session_key or identity.failed:
        raise _Refused(
            f"`kirocrew grants {verb}` does not run from an agent session's shell; "
            f"{nothing}. Run it in your own terminal.",
            "agent-session",
        )
    if not _interactive_terminal():
        raise _Refused(
            f"`kirocrew grants {verb}` {why}, so it needs an interactive terminal; {nothing}.",
            "no-terminal",
        )


def _same_code(typed: str, code: str) -> bool:
    return bool(code) and hmac.compare_digest(
        typed.strip().upper().encode("utf-8"), code.strip().upper().encode("utf-8")
    )


def _without_code(row: Any) -> Any:
    """*row* as a command may print it: all the route answered but the ``user_code``."""
    if not isinstance(row, dict):
        return row
    return {key: value for key, value in row.items() if key != "user_code"}


def _requests(args: argparse.Namespace, port: int) -> int:
    rows = _call(port, "GET", _REQUESTS).get("data", [])
    if args.json:
        print(json.dumps([_without_code(row) for row in rows]))
    elif rows:
        print("\n".join(_table(rows, time.time())))
    else:
        print("No grant request is waiting.", file=sys.stderr)
    return 0


def _show(args: argparse.Namespace, port: int) -> int:
    row = _call(port, "GET", _request_path(args.request_id))
    if args.json:
        print(json.dumps(_without_code(row)))
    else:
        print("\n".join(_described(row, time.time(), None)))
    return 0


def _approve(args: argparse.Namespace, port: int) -> int:
    """Approve one request.

    Every approval that is asked for and known not to be given, whoever refused it,
    leaves one ``denied`` audit row that says why. An unconfirmed decision is not
    written as denied unless its failure proves it was not recorded: the gateway
    may have recorded it, and its own audit row is the record.
    """
    try:
        path, body, token = _confirmed(args, port)
    except _Refused as refused:
        _audit_refused(args.request_id, refused.reason)
        raise
    except BaseException:  # the owner's Ctrl-C, a terminal that closed
        _audit_refused(args.request_id, "interrupted")
        raise
    unknown = (
        "the decision was not confirmed, so it may have been recorded. "
        f"Check with: kirocrew grants show {_shown(args.request_id)}"
    )
    try:
        answered = _call_with(token, port, "POST", f"{path}/decision", body)
    except _Refused as refused:
        if refused.reason in _NOT_APPROVED:
            _audit_refused(args.request_id, refused.reason)
            raise
        raise _Refused(f"{refused}; {unknown}", "outcome-unknown") from refused
    except BaseException:  # the owner's Ctrl-C while the gateway answers
        print(f"Stopped; {unknown}", file=sys.stderr)
        raise
    print(f"Approved {_shown(answered.get('id', args.request_id))}.")
    print(f"  Scopes given: {', '.join(_names(answered.get('granted_scopes'))) or 'none'}")
    print(f"  Bots given:   {', '.join(_names(answered.get('granted_bots'))) or 'none'}")
    if answered.get("granted_memory"):
        print(f"  Memory:       {_shown(answered['granted_memory'])}")
    return 0


def _confirmed(args: argparse.Namespace, port: int) -> tuple[str, dict[str, Any], str]:
    """All of an approval before it is sent: the path, the decision body, and the
    credential that sends it. Raises when the approval is not to be sent."""
    _refuse_without_a_person(
        "approve", "asks you to type the code the app shows", "nothing was approved"
    )
    path = _request_path(args.request_id)
    row = _call(port, "GET", path)
    if row.get("status") != "pending":
        raise _Refused(
            f"this request was already answered ({_shown(row.get('status', ''))})",
            "already-answered",
        )
    body = _giving(row, args)
    print("\n".join(_described(row, time.time(), body)))
    print()
    try:
        typed = input("Type the code this app shows on its own screen to approve this request: ")
    except (EOFError, KeyboardInterrupt):
        print()
        raise _Refused("not confirmed; nothing was approved", "not-confirmed") from None
    if not _same_code(typed, str(row.get("user_code", ""))):
        raise _Refused("that is not this request's code; nothing was approved", "code-mismatch")
    return path, body, _credential(port)


def _deny(args: argparse.Namespace, port: int) -> int:
    path = _request_path(args.request_id)
    if not args.yes:
        if not _interactive_terminal():
            raise _Refused(
                "without a terminal, `kirocrew grants deny` needs --yes; nothing changed"
            )
        row = _call(port, "GET", path)
        print("\n".join(_described(row, time.time(), None)))
        try:
            typed = input("\nDeny this request? [y/N] ")
        except (EOFError, KeyboardInterrupt):
            typed = ""
        if typed.strip().lower() not in ("y", "yes"):
            raise _Refused("not confirmed; nothing changed")
    answered = _call(port, "POST", f"{path}/decision", {"decision": "deny"})
    print(f"Denied {_shown(answered.get('id', args.request_id))}.")
    return 0


_COMMANDS: Final = {"requests": _requests, "show": _show, "approve": _approve, "deny": _deny}


def run(args: argparse.Namespace) -> int:
    """Run one ``kirocrew grants`` command: 0 when it did what was asked, else 1."""
    as_json = bool(getattr(args, "json", False))
    command = _COMMANDS.get(args.grants_command)
    if command is None:
        # The grants that exist: list, pause, resume, revoke. Imported here: circular
        # import, that module uses this one's credential, calls and checks.
        from kiro_crew import cli_grants_held

        command = cli_grants_held.COMMANDS[args.grants_command]
    try:
        return command(args, resolve_client_port(args.port))
    except _Refused as refused:
        if as_json:
            print(json.dumps({"error": str(refused)}))
        else:
            print(f"Error: {refused}", file=sys.stderr)
        return 1
