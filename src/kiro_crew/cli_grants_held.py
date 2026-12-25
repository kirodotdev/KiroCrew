"""``kirocrew grants list|pause|resume|revoke``: the grants apps already hold.

A terminal's way to four Owner routes of the Crew API, with the credential, the calls
and the checks of :mod:`kiro_crew.cli_grants`:

* ``list`` reads ``GET /v1/crew/owner/grants``, page after page.
* ``pause`` sends ``PATCH /v1/crew/owner/grants/{grant_id}`` with ``status: paused``.
* ``resume`` sends ``POST /v1/crew/owner/grants/{grant_id}/resume``.
* ``revoke`` sends ``DELETE /v1/crew/owner/grants/{grant_id}``.

The gateway does the work and writes its own audit row: these commands hold no second
copy of a pause, a resume or a revoke.

``pause``, ``resume`` and ``revoke`` change what an app may do, so a person has to be
at the keyboard: they do not run from an agent session's shell and they need an
interactive terminal, with or without ``--yes``. ``resume`` gives access back and
``revoke`` cannot be undone, so each shows the grant and asks first; ``--yes`` skips
only that question. ``list`` reads, and runs anywhere ``requests`` and ``show`` do.

A change that is asked for and known not to be done writes one ``denied`` audit row
(``cli_grants.pause``, ``.resume`` or ``.revoke``) with the reason. A change whose
answer was lost writes none: the command says the outcome is unknown.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any, Callable, Final

from kiro_crew import cli_grants
from kiro_crew.cli_grants import _is_id, _names, _Refused, _remaining, _shown

_GRANTS: Final = "/v1/crew/owner/grants"
#: The most rows the route gives in one page.
_PAGE: Final = 100
# shortcut: `list` stops after this many pages (10,000 grants) and says so; raise it
# when one gateway holds more grants than that.
_PAGES_MAX: Final = 100
_HOUR: Final = 3600
_DAY: Final = 24 * _HOUR
#: The ``kind`` of the grant an App the owner turned on holds; it has no expiry.
_INSTALLED: Final = "installed"
_FINAL: Final = "This cannot be undone."
#: Who paused an installed App's grant when its App was turned off (``pause.by``).
_APP_OFF: Final = "app_off"
_LOCAL_AFTER_REVOKE: Final = "This cannot be undone; the app has to ask again."
#: The feature preview an installed App's grant sits behind, by its name in Settings.
_PREVIEW: Final = '"Let installed Apps chat with your Bots"'


def _grant_path(grant_id: str) -> str:
    if not _is_id(grant_id):
        raise _Refused("that is not a grant id", "bad-grant-id")
    return f"{_GRANTS}/{grant_id}"


def _grants(token: str, port: int, status: str | None = None) -> list[dict[str, Any]]:
    """Every grant the route lists, oldest first."""
    rows: list[dict[str, Any]] = []
    query = f"?limit={_PAGE}" + (f"&status={status}" if status else "")
    after = ""
    for _page in range(_PAGES_MAX):
        answer = cli_grants._call_with(token, port, "GET", f"{_GRANTS}{query}{after}")
        data = answer.get("data")
        if not isinstance(data, list):
            raise _Refused("the gateway's list of grants is not a list")
        rows += [row for row in data if isinstance(row, dict)]
        last = answer.get("last_id")
        if not answer.get("has_more") or not data:
            return rows
        if not _is_id(last):
            raise _Refused("the gateway's list of grants names no next page")
        after = f"&after={last}"
    raise _Refused(f"more than {_PAGE * _PAGES_MAX} grants; the list was not read to its end")


def _until(expires_at: Any, now: float) -> str:
    if expires_at is None:  # an installed App's grant lasts while the App is installed
        return "never"
    try:
        left = int(expires_at) - int(now) if isinstance(expires_at, (int, float)) else 0
    except (ValueError, OverflowError):  # JSON's NaN and Infinity
        left = 0
    if left >= 2 * _DAY:
        return f"{left // _DAY} d"
    if left >= 2 * _HOUR:
        return f"{left // _HOUR} h"
    return _remaining(expires_at, now)


def _bots(row: dict[str, Any]) -> list[str]:
    bots = row.get("bots")
    if not isinstance(bots, dict):
        return []
    # An installed App's own Bots are listed apart from the ones the owner ticked.
    return _names(bots.get("ids")) + _names(bots.get("app_created_ids"))


def _app_name(row: dict[str, Any]) -> str:
    app = row.get("app")
    return _shown(app.get("name", "")) if isinstance(app, dict) else ""


def _table(rows: list[dict[str, Any]], now: float) -> list[str]:
    head = ("GRANT", "KIND", "APP", "CLIENT ID", "STATUS", "SCOPES", "BOTS", "MEMORY", "EXPIRES IN")
    cells = [
        (
            _shown(row.get("id", "")),
            _shown(row.get("kind") or "-"),
            _app_name(row),
            _shown(row.get("client_id", "")),
            _shown(row.get("status", "")),
            " ".join(_names(row.get("scopes"))) or "-",
            " ".join(_bots(row)) or "-",
            _shown(row.get("memory") or "-"),
            _until(row.get("expires_at"), now),
        )
        for row in rows
    ]
    widths = [max(len(line[i]) for line in (head, *cells)) for i in range(len(head))]
    return [
        "  ".join(cell.ljust(width) for cell, width in zip(line, widths, strict=True)).rstrip()
        for line in (head, *cells)
    ]


def _described(row: dict[str, Any], now: float) -> list[str]:
    """What the owner reads before a resume or a revoke: all the grant carries."""
    installed = row.get("kind") == _INSTALLED
    # An installed App's name is its manifest's and its client id its installed name,
    # both set by the gateway (``local_authorization_installed.turn_on``); a local
    # grant's are what the app reported.
    app_from = "from the App's manifest" if installed else cli_grants._NOT_VERIFIED
    client_from = (
        "   (the App's installed name)" if installed else f"   ({cli_grants._NOT_VERIFIED})"
    )
    lines = [
        f"Grant {_shown(row.get('id', ''))}  ({_shown(row.get('status', ''))})",
        "",
        f"  Kind          {_shown(row.get('kind') or '-')}",
        f"  App           {_app_name(row)}   ({app_from})",
        f"  Client ID     {_shown(row.get('client_id', ''))}{client_from}",
        f"  Scopes        {', '.join(_names(row.get('scopes'))) or 'none'}",
        f"  Bots          {', '.join(_bots(row)) or 'none'}",
    ]
    entitlements = _names(row.get("entitlements"))
    if entitlements:
        lines.append(f"  Entitlements  {', '.join(entitlements)}")
    if row.get("memory"):
        lines.append(f"  Memory        {_shown(row['memory'])}")
    lines.append(f"  Expires in    {_until(row.get('expires_at'), now)}")
    return lines


def _installed_note(verb: str, row: dict[str, Any] | None) -> str:
    """What the owner of an installed App needs to know at *verb*, or ``""`` for any
    other grant.

    The grant's row does not say whether its App is on or whether the feature preview
    is on, so no line here says either. What holds in every state: a pause or a revoke
    does not turn the App on or off. An installed App never asks for a grant: an owner
    enable makes or resumes it while the preview is on (``crew_api_grant.after_enable``),
    ``kirocrew app enable`` of an App already on included, and a gateway start never
    does. The App's page shows Enable for an App that is off and only Disable for one
    that is on. A pause the owner made stays through an enable
    (``local_authorization_installed.turn_on``); only the Owner resume route ends it.
    One the App's disable made (``pause.by`` ``app_off``) only such an enable ends.
    """
    if row is None or row.get("kind") != _INSTALLED:
        return ""
    pause = row.get("pause")
    if verb in ("paused", "resume"):
        if isinstance(pause, dict) and pause.get("by") == _APP_OFF:
            return (
                "This grant is paused because its App was turned off. It resumes when "
                f"the App is enabled while the feature preview {_PREVIEW} is on."
            )
        return ""
    if verb == "pause":
        return (
            "Pausing does not turn the App off. Turning the App off and on does not "
            f"resume this grant; resume it with: kirocrew grants resume "
            f"{_shown(row.get('id', ''))}"
        )
    if verb != "revoke":
        return ""
    app = _shown(row.get("client_id", ""))
    cli = f", or run: kirocrew app enable {app}" if app else "."
    return (
        "Revoking does not turn the App on or off. The App gets a new grant the next "
        f"time it is enabled while the feature preview {_PREVIEW} is on: press Enable "
        f"on the App's page in the dashboard (Disable first if the App is on){cli}"
    )


def _list(args: argparse.Namespace, port: int) -> int:
    rows = _grants(cli_grants._credential(port), port, args.status)
    if args.json:
        print(json.dumps(rows))
    elif rows:
        print("\n".join(_table(rows, time.time())))
    else:
        print("No grant.", file=sys.stderr)
    return 0


def _asked(question: str) -> None:
    """Ask *question* and stop the command unless the answer is yes."""
    try:
        typed = input(f"\n{question} [y/N] ")
    except (EOFError, KeyboardInterrupt):
        print()
        typed = ""
    if typed.strip().lower() not in ("y", "yes"):
        raise _Refused("not confirmed; nothing changed", "not-confirmed")


def _prepared(
    verb: str, args: argparse.Namespace, port: int, question: str | None, settled: str | None
) -> tuple[tuple[str, str] | None, dict[str, Any] | None]:
    """All of a change before it is sent: its path and the credential that sends it,
    and the grant as the list holds it (``None`` when the list does not hold it).

    The path and credential are ``None`` when the grant is already in the state
    *settled*, which the caller reports. Raises when the change is not to be sent.
    """
    cli_grants._refuse_without_a_person(verb, "changes a grant", "nothing changed")
    path = _grant_path(args.grant_id)
    token = cli_grants._credential(port)
    row = next((r for r in _grants(token, port) if r.get("id") == args.grant_id), None)
    if row is not None and settled is not None and row.get("status") == settled:
        return None, row
    if question is not None and not args.yes:
        if row is None:
            # The route answers for an id the list does not hold; the owner still
            # says yes first.
            print(f"{_shown(args.grant_id)} is not among the grants that work now.")
        else:
            print("\n".join(_described(row, time.time())))
            if note := _installed_note(verb, row):
                print(f"\n{note}")
        _asked(question)
        # The owner may take longer to answer than the first credential lives.
        token = cli_grants._credential(port)
    return (path, token), row


def _change(
    verb: str,
    args: argparse.Namespace,
    port: int,
    send: Callable[[str], tuple[str, str, dict[str, Any] | None]],
    *,
    question: str | None = None,
    settled: str | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Do one change of a grant: the gateway's answer, ``None`` when the grant was
    already *settled*, and the grant as the list held it before.

    A change that is known not to be done leaves one ``denied`` audit row that says
    why. One whose answer was lost leaves none: the gateway may have done it, and its
    own audit row is the record.
    """

    def refused(reason: str) -> None:
        cli_grants._audit_refused(args.grant_id, reason, verb, "grant")

    try:
        ready, row = _prepared(verb, args, port, question, settled)
    except _Refused as stopped:
        refused(stopped.reason)
        raise
    except BaseException:  # the owner's Ctrl-C, a terminal that closed
        refused("interrupted")
        raise
    if ready is None:
        return None, row
    path, token = ready
    unknown = (
        f"the {verb} was not confirmed, so it may have been done. "
        "Check with: kirocrew grants list"
    )
    method, target, body = send(path)
    try:
        answered: dict[str, Any] = cli_grants._call_with(token, port, method, target, body)
    except _Refused as stopped:
        if stopped.reason in cli_grants._NOT_APPROVED:
            refused(stopped.reason)
            raise
        raise _Refused(f"{stopped}; {unknown}", "outcome-unknown") from stopped
    except BaseException:  # the owner's Ctrl-C while the gateway answers
        print(f"Stopped; {unknown}", file=sys.stderr)
        raise
    return answered, row


def _pause(args: argparse.Namespace, port: int) -> int:
    answered, row = _change(
        "pause", args, port, lambda path: ("PATCH", path, {"status": "paused"}), settled="paused"
    )
    if answered is None:
        note = _installed_note("paused", row)
        print(f"{_shown(args.grant_id)} is already paused." + (f" {note}" if note else ""))
    else:
        # The route's answer is the grant as it is now: an App turned off between the
        # list and the pause made this pause its own, which an enable ends.
        note = _installed_note("paused", answered) or _installed_note("pause", answered)
        print(f"Paused {_shown(answered.get('id', args.grant_id))}." + (f" {note}" if note else ""))
    return 0


def _resume(args: argparse.Namespace, port: int) -> int:
    answered, _row = _change(
        "resume",
        args,
        port,
        lambda path: ("POST", f"{path}/resume", None),
        question="Resume this grant?",
        settled="active",
    )
    if answered is None:
        print(f"{_shown(args.grant_id)} is already active.")
    else:
        print(f"Resumed {_shown(answered.get('id', args.grant_id))}.")
    return 0


def _revoke(args: argparse.Namespace, port: int) -> int:
    answered, row = _change(
        "revoke",
        args,
        port,
        lambda path: ("DELETE", path, None),
        question="Revoke this grant? It cannot be undone.",
    )
    # No state settles a revoke before it is sent, so there is always an answer.
    answered = answered or {}
    # A grant the list did not hold is of no known kind: only that it is final is known.
    kind = row.get("kind") if row else None
    if kind == "local":
        after = _LOCAL_AFTER_REVOKE
    else:
        note = _installed_note("revoke", row)
        after = f"{_FINAL} {note}" if note else _FINAL
    print(f"Revoked {_shown(answered.get('id', args.grant_id))}. {after}")
    return 0


COMMANDS: Final = {"list": _list, "pause": _pause, "resume": _resume, "revoke": _revoke}
