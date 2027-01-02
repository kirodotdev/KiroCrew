"""The ``gateway`` command's arguments, in one place for everyone who reads them.

``kiro_crew.cli.main`` registers the command with them, ``gateway_entry`` starts a gateway
with them, the restart reads the running gateway's command line with them
(``cli_restart_headless``), and ``pod.runtime_boot.target_supports_flag``
reads the flags a checkout knows from this file's text. Standard library only.
"""

from __future__ import annotations

import argparse
from typing import NoReturn


class NotAGatewayStart(Exception):
    """The arguments do not parse as a gateway start, or ask for its help."""


class _GatewayArguments(argparse.ArgumentParser):
    """The gateway command's parser, raising where argparse would print and exit."""

    def error(self, message: str) -> NoReturn:
        raise NotAGatewayStart(message)

    def exit(self, status: int = 0, message: str | None = None) -> NoReturn:
        raise NotAGatewayStart(message or "")

    def print_help(self, file: object = None) -> None:
        raise NotAGatewayStart("help")


def gateway_parser() -> argparse.ArgumentParser:
    """A parser holding exactly the arguments ``cli.main`` gives ``gateway``.

    It never prints: :class:`NotAGatewayStart` says that the arguments do not parse."""
    parser = _GatewayArguments(prog="kirocrew gateway")
    add_gateway_arguments(parser)
    return parser


def add_gateway_arguments(gw_parser: argparse.ArgumentParser) -> None:
    """Add the ``gateway`` command's arguments to *gw_parser*.

    The one definition of them: ``cli.main`` registers the command with it, and
    :func:`gateway_parser` serves everyone else, so no two can disagree on a flag.
    """
    gw_parser.add_argument(
        "--slack-only",
        action="store_true",
        help="Slack-only mode — skip dashboard web server and SSH tunnel instructions",
    )
    gw_parser.add_argument(
        "--headless",
        action="store_true",
        help=(
            "Serve the gateway's HTTP services with no dashboard: no dashboard pages or "
            "assets, no browser opened, no sign-in link printed. Listens on loopback "
            "only. Cannot be combined with --slack-only. "
            "Get a credential for a Crew API client with `kirocrew token --bearer`."
        ),
    )
    gw_parser.add_argument(
        "--no-crons",
        action="store_true",
        help="Skip cron scheduler — use when another instance handles cron execution",
    )
    gw_parser.add_argument(
        "--no-tunnel",
        action="store_true",
        help=(
            "Never publish a tunnel — this process refuses to start or provision "
            "one for its whole life, whatever tunnel.enabled says. Scoped to "
            "TUNNELS: it does not change where the dashboard binds, so a config "
            "that widens dashboard.url off loopback still does. Use for an "
            "instance that must not publish a tunnel (a Dev Fleet pod passes "
            "this); reach it with `ssh -L` instead."
        ),
    )
    gw_parser.add_argument(
        "--seed",
        metavar="FIXTURE",
        help=(
            "Seed $KIROCREW_HOME from the named fixture BEFORE starting the "
            "gateway (dev tool). Fixture must exist under "
            "src/kiro_crew/tests_fixtures/. The gateway then runs normally "
            "against the populated $KIROCREW_HOME, with --no-tunnel forced "
            "on. Refuses when "
            "$KIROCREW_HOME is the main gateway home (~/.kiro/crew) or "
            "when the target is non-empty (use --seed-replace to wipe + re-seed)."
        ),
    )
    gw_parser.add_argument(
        "--seed-replace",
        action="store_true",
        help=(
            "When used with --seed, wipe $KIROCREW_HOME (rmtree) before "
            "copying the fixture. Ignored without --seed. Does NOT "
            "override the main-gateway-home rail — ~/.kiro/crew is refused "
            "regardless."
        ),
    )
    gw_parser.add_argument(
        "--no-open",
        action="store_true",
        help="Do not auto-open the dashboard URL in the default browser on startup",
    )
    gw_parser.add_argument(
        "--port",
        metavar="PORT",
        help=(
            "Override the dashboard port. Pass an integer (e.g. --port 9999) "
            "for a fixed port, or --port auto to bind to an ephemeral port "
            "(OS-assigned). When omitted, falls back to the value in config "
            "(dashboard.url)."
        ),
    )
    gw_parser.add_argument(
        "--json-ready",
        action="store_true",
        help=(
            "Print a single line `KIROCREW_READY:{...}` to stdout once the "
            "dashboard is bound. Payload includes port, token, pid, and "
            "KIROCREW_HOME. Used by test harnesses to discover the bound "
            "ephemeral port and authenticate without polling. NOTE: the "
            "token grants gateway access for up to 20 hours — treat the "
            "READY line as sensitive and do not commit captured stdout to "
            "shared logs."
        ),
    )
    gw_parser.add_argument(
        "--approval",
        choices=["reads", "yolo", "interactive"],
        help=(
            "Default approval mode for tool invocations. 'reads' auto-approves "
            "read-only tools (read/list/get/search/* prefixes) on background "
            "turns (cron jobs, the task runner, subagents); a channel turn "
            "under 'reads' asks about every tool, as under 'interactive'. "
            "'yolo' auto-approves all tools (refused unless KIROCREW_HOME is "
            "explicitly set to a non-default location); 'interactive' uses "
            "the standard Slack/dashboard prompt flow. When omitted, config "
            "agent.approval_mode (default: auto) decides; 'auto' approves "
            "every channel tool call the tool gate allows, without asking. "
            "Whatever the mode, a dynamic workflow's agent steps (workflow_run) "
            "approve every tool call the tool gate allows, without asking."
        ),
    )
    gw_parser.add_argument(
        "--test-mode",
        action="store_true",
        help=(
            "Convenience alias for --port auto --no-open --json-ready "
            "--no-tunnel --approval reads. An explicit --port or --approval value "
            "overrides the bundle's default (e.g. --test-mode --approval "
            "yolo uses yolo). The boolean flags --no-open, --json-ready and "
            "--no-tunnel are forced on by --test-mode and cannot be opted out of."
        ),
    )
