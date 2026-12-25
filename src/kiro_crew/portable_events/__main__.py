"""Send to an inbox, and look after one, from a shell.

Name a provider with ``--db FILE --account NAME`` or ``--url URL --token-file FILE``, then
``create KEY``, ``send ADDRESS [--at TIME]`` (the event as JSON on stdin), ``backlog
[ADDRESS]``, ``requeue DELIVERY_ID`` or ``cancel DELIVERY_ID``.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from kiro_crew.bounded_read import bounded_read

from .api import Fault, Port
from .http import _MAX_IN, Remote, unique_keys
from .store import SqliteStore


def _seconds(text: str) -> float:
    """A time in ISO 8601 with its UTC offset, as seconds since 1970."""
    at = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if at.tzinfo is None:
        raise ValueError("no UTC offset")
    return at.timestamp()


def _whole_backlog(port: Port, address: str | None) -> dict:
    """Every page of a backlog as one, by inbox key."""
    page = port.backlog(address=address)
    boxes = {box["address"]: box for box in page["inboxes"]}
    while page["next"] is not None:
        page = port.backlog(address=address, after=page["next"])
        for box in page["inboxes"]:
            if box["address"] in boxes:
                box["parked_rows"] = boxes[box["address"]]["parked_rows"] + box["parked_rows"]
            boxes[box["address"]] = box
    del page["next"]
    return {**page, "inboxes": sorted(boxes.values(), key=lambda box: box["key"])}


def main() -> None:
    parser = argparse.ArgumentParser(description="Send to an inbox, and look after one")
    parser.add_argument("--db", type=Path)
    parser.add_argument("--account")
    parser.add_argument("--url")
    parser.add_argument("--token-file", type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("create").add_argument("key")
    send = commands.add_parser(
        "send",
        description="Send the event on stdin. The same id again is one delivery, until 14 days "
        "after it was read or 50,000 later events were. Then it is a new one.",
    )
    send.add_argument("address")
    send.add_argument(
        "--at", type=_seconds, help="not before this time, such as 2026-05-04T09:00:00+02:00"
    )
    commands.add_parser("backlog").add_argument("address", nargs="?")
    commands.add_parser("requeue").add_argument("delivery_id")
    commands.add_parser("cancel").add_argument("delivery_id")
    args = parser.parse_args()
    try:
        port: Port
        if args.db and args.account and not (args.url or args.token_file):
            port = SqliteStore(args.db).for_account(args.account)
        elif args.url and args.token_file and not (args.db or args.account):
            port = Remote(args.url, args.token_file.read_text(encoding="utf-8").strip())
        else:
            parser.error("give --db with --account, or --url with --token-file")
        result: dict | None = None
        if args.action == "create":
            result = port.ensure(key=args.key)
        elif args.action == "send":
            # JSON is UTF-8, whatever the console's code page is.
            raw = bounded_read(sys.stdin.buffer, _MAX_IN + 1)
            if len(raw) > _MAX_IN:
                raise Fault("too_large")
            event = json.loads(raw, object_pairs_hook=unique_keys)
            result = port.send(address=args.address, event=event, at=args.at)
        elif args.action == "backlog":
            result = _whole_backlog(port, args.address)
        elif args.action == "cancel":
            port.cancel(delivery_id=args.delivery_id)
        else:
            port.requeue(delivery_id=args.delivery_id)
        print(json.dumps(result))
    except Fault as exc:
        parser.exit(1, f"{exc.code}\n")
    except (ValueError, OSError, sqlite3.Error, RecursionError) as exc:
        parser.exit(1, f"{type(exc).__name__}: check the provider options and the JSON\n")


if __name__ == "__main__":
    main()
