"""Send to an inbox, and look after one, from a shell.

Name a provider with ``--db FILE --account NAME`` or ``--url URL --token-file FILE``, then
``create KEY``, ``send ADDRESS`` (the event as JSON on stdin), ``backlog`` or
``requeue DELIVERY_ID``.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from .api import Fault, Port
from .http import Remote, unique_keys
from .store import SqliteStore


def main() -> None:
    parser = argparse.ArgumentParser(description="Send to an inbox, and look after one")
    parser.add_argument("--db", type=Path)
    parser.add_argument("--account")
    parser.add_argument("--url")
    parser.add_argument("--token-file", type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("create").add_argument("key")
    commands.add_parser("send").add_argument("address")
    commands.add_parser("backlog")
    commands.add_parser("requeue").add_argument("delivery_id")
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
            event = json.load(sys.stdin, object_pairs_hook=unique_keys)
            result = port.send(address=args.address, event=event)
        elif args.action == "backlog":
            result = port.backlog()
        else:
            port.requeue(delivery_id=args.delivery_id)
        print(json.dumps(result, ensure_ascii=False))
    except Fault as exc:
        parser.exit(1, f"{exc.code}\n")
    except (ValueError, OSError, sqlite3.Error, RecursionError) as exc:
        parser.exit(1, f"{type(exc).__name__}: check the provider options and the JSON\n")


if __name__ == "__main__":
    main()
