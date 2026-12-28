"""``python -m kiro_crew.channel_host``: ``connect``, ``gate-file`` and ``posture``."""

from __future__ import annotations

import argparse
import sys

from kiro_crew.channel_host.connect import connect


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m kiro_crew.channel_host")
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("connect", help="serve one channel server's bot tools on stdio")
    one.add_argument("--server", required=True)
    one.add_argument("--bot", required=True)
    one.add_argument("--builtin", action="store_true", help="Kiro bot messaging's own server")
    one.add_argument(
        "--only-conversation",
        default="",
        help="refuse every tool call that names another conversation (a Bot's own chat)",
    )
    one.add_argument(
        "--owner",
        default="",
        help="the Bot a WeCom group's key must be for (its session's own record)",
    )
    gate = sub.add_parser("gate-file", help="run file_send's upload gate for a channel server")
    gate.add_argument("--server", required=True)
    posture = sub.add_parser("posture", help="ask the policy's account ceiling for a chat app")
    posture.add_argument("--member", required=True)
    posture.add_argument("--serve", action="store_true", help="answer one request per line")
    posture.add_argument("--builtin", action="store_true", help="Kiro bot messaging's own server")
    args = parser.parse_args(argv)
    if args.command == "posture":
        from kiro_crew.channel_host.posture_gate import main as posture_gate

        return posture_gate(args.member, args.serve, args.builtin)
    if args.command == "gate-file":
        from kiro_crew.channel_host.file_gate import main as gate_file

        return gate_file(args.server)
    return connect(args.server, args.bot, args.builtin, args.only_conversation, args.owner)


if __name__ == "__main__":
    sys.exit(main())
