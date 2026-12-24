"""Argparse definition for ``kirocrew server``: the self-hosted server.

Parser construction only; :mod:`kiro_crew.cli_kirocrew_server` runs the verbs, and
``kiro_crew.cli.main`` imports it only when this command is the one given, so the
gateway's boot path never loads the server package.
"""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING

from kiro_crew import cli_help

if TYPE_CHECKING:
    _Commands = argparse._SubParsersAction[argparse.ArgumentParser]

_HOME_HELP = "The server's home (default: $KIROCREW_SERVER_HOME, else ~/.kiro/kirocrew-server)"


def _home(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--home", default=None, help=_HOME_HELP)


def register_kirocrew_server_parser(sub: _Commands) -> None:
    parser = cli_help.add_command(
        sub,
        "server",
        description=(
            "Run a Kiro Crew Server: your organization signs in with its own "
            "identity provider, and its desktop clients share runner pools you control."
        ),
    )
    verbs = parser.add_subparsers(dest="pc_command", metavar="<command>")
    verbs.required = True

    init = verbs.add_parser("init", help="Write a server config")
    _home(init)
    init.add_argument(
        "--public-url",
        default="",
        help="The server's https:// origin (default: http://localhost:<port>, a local trial)",
    )
    init.add_argument(
        "--dev",
        action="store_true",
        help="A local trial: loopback and developer sign-in",
    )
    init.add_argument("--port", type=int, default=None, help="Port to listen on")
    init.add_argument(
        "--issuer",
        default="",
        help="Your OpenID Connect issuer URL (optional: providers can be added in the portal)",
    )
    init.add_argument("--client-id", default="", help="The OpenID Connect client id")
    init.add_argument(
        "--client-secret",
        default="",
        help="The client secret as a reference: env:NAME or file:/path (never the secret)",
    )
    init.add_argument(
        "--saml-metadata-url",
        default="",
        help="Your SAML 2.0 identity provider's https:// metadata URL (needs the "
        "kirocrew-server-saml extra)",
    )
    init.add_argument(
        "--saml-provider-id",
        default="saml",
        help="The id of the SAML provider; its ACS is <public url>/auth/saml/<id>/acs",
    )
    init.add_argument(
        "--allowed-domain",
        action="append",
        default=[],
        help="Admit verified emails of this domain (repeatable)",
    )
    init.add_argument(
        "--admin", action="append", default=[], help="Make this email an admin (repeatable)"
    )
    init.add_argument("--force", action="store_true", help="Overwrite an existing config")

    serve = verbs.add_parser("serve", help="Run the server in the foreground")
    _home(serve)

    admin = verbs.add_parser("admin", help="Administer the server from its own host")
    admin_verbs = admin.add_subparsers(dest="pc_admin_command", metavar="<command>")
    admin_verbs.required = True
    setup_code = admin_verbs.add_parser(
        "setup-code", help="Print the code that creates the first administrator"
    )
    _home(setup_code)
    token = admin_verbs.add_parser(
        "registration-token", help="Print a one-time token that registers a runner"
    )
    _home(token)
    token.add_argument(
        "--label", action="append", default=[], help="A label the runner carries (repeatable)"
    )
    token.add_argument("--hours", type=int, default=24, help="Hours until it expires (1-168)")
    promote = admin_verbs.add_parser("promote", help="Make a member an admin by email")
    _home(promote)
    promote.add_argument("email", help="The member's email; they must have signed in once")

    for name, text in (
        ("runner", "Run a registered runner that serves leases on this machine"),
        ("runner-fork", "Run by the server in a cloud sandbox it copies"),
        ("scaler", "Set an ECS service's runner count from a runner pool's demand"),
    ):
        # Their own parsers read every argument after the verb; with `-` not a prefix
        # character here, `runner --server URL` is not read as options this parser lacks.
        child = verbs.add_parser(name, help=text, add_help=False, prefix_chars="+")
        child.add_argument("pc_args", nargs=argparse.REMAINDER)
