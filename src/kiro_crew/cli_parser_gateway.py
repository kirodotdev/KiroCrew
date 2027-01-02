"""Argparse definitions for the ``Start here``, ``Run the gateway`` and ``Set it up`` commands.

One registrar per command of those ``cli_help.COMMAND_GROUPS`` sections: doctor, service,
status, usage, restart, stop, gateway-pid, mcp, logs, token, logout, ledger-sweep, slack-posts, tmp,
update, setup, config, sandbox, kas and manifest. ``kiro_crew.cli.main`` builds the top-level
parser and
calls every registrar in the command line's registration order, so a new command of these
sections gets a registrar here and a call there. The ``gateway`` command's own arguments
stay in ``cli.py``: ``pod.runtime_boot.target_supports_flag`` reads them from that file.

Parser construction only (with the argparse actions those arguments use): the handlers
live where ``main`` dispatches them, and nothing
here reads a name a test patches through ``kiro_crew.cli``
(``test/test_cli_split_facade.py`` pins that).
"""

from __future__ import annotations

import argparse
from datetime import date
from typing import TYPE_CHECKING

from kiro_crew import cli_help
from kiro_crew.cli_arg_types import non_negative_int, positive_int

if TYPE_CHECKING:
    _Commands = argparse._SubParsersAction[argparse.ArgumentParser]

_examples_formatter = argparse.RawDescriptionHelpFormatter


class _ModeDroppedNote(argparse.Action):
    """Store a mode option; once its pair is on the line too, name the mode that is skipped.

    The handler runs one mode of the pair and returns, so the line still parses and
    exits as it does with that mode alone; the note says so instead of dropping the
    other mode silently. *note* builds the stderr line from the namespace.
    """

    def __init__(self, option_strings, dest, *, other, note, flag=False, **kwargs):
        if flag:
            kwargs.update(nargs=0, default=False)
        super().__init__(option_strings, dest, **kwargs)
        self._flag, self._other, self._note = flag, other, note

    def __call__(self, parser, namespace, values, option_string=None):
        import sys  # local: tests patch ``sys`` through ``kiro_crew.cli``

        repeated = getattr(namespace, self.dest, None) not in (None, False)
        setattr(namespace, self.dest, True if self._flag else values)
        if not repeated and getattr(namespace, self._other, None) not in (None, False):
            print(self._note(namespace), file=sys.stderr)


def _bundle_dropped(_ns: argparse.Namespace) -> str:
    return (
        "  ⚠️  --bundle is ignored with --reconcile-memory: no diagnostics zip is "
        "written. Run 'kirocrew doctor --bundle' for it."
    )


def _output_dropped(ns: argparse.Namespace) -> str:
    from kiro_crew.terminal_safe import safe_terminal_line

    shown = safe_terminal_line(str(ns.output)) or "''"
    return (
        f"⚠️  -o/--output is ignored with --url: {shown} was not written. "
        "Run it again without --url to save the manifest."
    )


def register_doctor_parser(sub: _Commands) -> None:
    _doctor_parser = cli_help.add_command(sub, "doctor")
    _doctor_parser.add_argument(
        "--bundle",
        action=_ModeDroppedNote,
        flag=True,
        other="reconcile_memory",
        note=_bundle_dropped,
        help="Collect logs + crash reports into a redacted diagnostics zip",
    )
    _doctor_parser.add_argument(
        "--reconcile-memory",
        action=_ModeDroppedNote,
        flag=True,
        other="bundle",
        note=_bundle_dropped,
        help="Re-check every memory row's record metadata now (the full pass a start skips)",
    )


def register_tmp_parser(sub: _Commands) -> None:
    # tmp reclaim -- the person's command for agent leftovers in the system temp
    # roots. Every check that decides a removal lives in ``temp_reclaim``.
    tmp_parser = cli_help.add_command(sub, "tmp")
    tmp_sub = tmp_parser.add_subparsers(dest="tmp_action", required=True)
    reclaim = tmp_sub.add_parser(
        "reclaim",
        description=(
            "Remove each named top-level entry of /tmp or /var/tmp once it is provably idle and "
            "unused: owned by you, unchanged for 30 minutes, holding no git repository, "
            "and named by no running process. Anything in doubt is kept and the reason "
            "is printed. Exit 0 when every path was removed, 1 when any was kept."
        ),
    )
    reclaim.add_argument(
        "paths", nargs="+", metavar="PATH", help="A /tmp/<name> or /var/tmp/<name> to remove"
    )
    reclaim.add_argument(
        "--dry-run", action="store_true", help="Run every check and remove nothing"
    )


def register_ledger_sweep_parser(sub: _Commands) -> None:
    # ledger-sweep -- its own command, NOT a ``doctor`` mode. ``doctor`` is
    # read-only by its own contract (a diagnostic you run because something
    # broke must not unlink files), and ``--purge`` is irreversible; hosting the
    # purge there also gave every modifier a way to be parsed without its mode.
    ls_parser = cli_help.add_command(
        sub,
        "ledger-sweep",
        description=(
            "List the session and conductor-work ledgers that look finished. A dry "
            "run by default: nothing is deleted without --purge, and --purge is a "
            "second, separate invocation over the report the dry run printed."
        ),
    )
    ls_parser.add_argument(
        "--purge",
        action="store_true",
        help="Actually delete the listed ledgers (irreversible)",
    )
    ls_parser.add_argument(
        "--older-than-days",
        type=float,
        default=None,
        metavar="N",
        help="Idle window before a ledger qualifies (default: 30)",
    )
    ls_parser.add_argument(
        "--purge-unreadable",
        action="store_true",
        help=(
            "With --purge: also delete records this sweep could not parse "
            "(they are listed but kept by default)"
        ),
    )


def register_slack_posts_parser(sub: _Commands) -> None:
    # slack-posts -- reads the local record ``slack.sent_log`` writes; no gateway needed.
    sp_parser = cli_help.add_command(
        sub,
        "slack-posts",
        description=(
            "List the Slack posts this install's app made, oldest first: time, channel, "
            "ts, thread, kind and sender (a cron job, a session or a Bot). Message text "
            "is not kept."
        ),
    )
    sp_parser.add_argument(
        "--days",
        type=positive_int,
        default=7,
        metavar="N",
        help="UTC days to cover, today included (default: 7)",
    )
    sp_parser.add_argument("--channel", default="", help="Only posts in this channel id")
    sp_parser.add_argument(
        "--sender", default="", help="Only posts whose sender starts with this (e.g. cron:<id>)"
    )
    sp_parser.add_argument("--json", action="store_true", help="Print JSON instead of a table")


def register_setup_parser(sub: _Commands) -> None:
    setup_parser = cli_help.add_command(sub, "setup")
    setup_parser.add_argument(
        "--agent-only",
        action="store_true",
        help="Only install the agent config, skip the interactive wizard steps",
    )
    setup_parser.add_argument(
        "--slack",
        action="store_true",
        help=(
            "Also run the guided Slack credential setup (messaging channels are "
            "otherwise connected later from the dashboard); ignored with --agent-only"
        ),
    )
    setup_parser.add_argument(
        "--whatsapp",
        action="store_true",
        help=(
            "Also run the guided WhatsApp setup: report the optional 'whatsapp' "
            "extra and the pairing state, then enable the channel; ignored with "
            "--agent-only"
        ),
    )
    setup_parser.add_argument(
        "--electron-only",
        action="store_true",
        help="Only install the Kiro Crew desktop app (macOS), skip other setup",
    )
    setup_parser.add_argument(
        "--clean",
        action="store_true",
        help="Fresh install — don't merge MCP servers/tools from existing config",
    )


def register_manifest_parser(sub: _Commands) -> None:
    manifest_parser = cli_help.add_command(sub, "manifest")
    manifest_parser.add_argument("--alias", help="Override alias (default: auto-detect)")
    manifest_parser.add_argument(
        "-o",
        "--output",
        action=_ModeDroppedNote,
        other="url",
        note=_output_dropped,
        help="Output file (default: stdout)",
    )
    manifest_parser.add_argument(
        "--url",
        action=_ModeDroppedNote,
        flag=True,
        other="output",
        note=_output_dropped,
        help="Print a one-click Slack app creation URL",
    )


def register_update_parser(sub: _Commands) -> None:
    update_parser = cli_help.add_command(sub, "update")
    update_parser.add_argument(
        "action",
        nargs="?",
        choices=["approve"],
        help="approve: approve a pending in-app update armed from the dashboard",
    )
    update_parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "Discard local commits when a git checkout has diverged from its "
            "upstream (git installs only)"
        ),
    )
    # A plain string, never validated here: argparse's exit 2 is what tells the
    # hub's "Update remote" this CLI predates the option, so a bad value must be
    # refused by the update itself (exit 1), never by the parser.
    update_parser.add_argument(
        "--release",
        metavar="VERSION",
        default=None,
        help=(
            "For a git checkout detached at a release tag, move to the release tag "
            "of VERSION (never an older one) instead of origin's main branch; "
            "other installs ignore it"
        ),
    )


def register_stop_parser(sub: _Commands) -> None:
    stop_parser = cli_help.add_command(sub, "stop")
    stop_parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=(
            "Dashboard port (default: resolved from KIROCREW_PORT env or "
            "dashboard.url config). When passed explicitly, bypasses the "
            "systemd/launchd service short-circuit and SIGTERMs the gateway "
            "bound to that port — use this for parallel dev gateways on a "
            "non-default port."
        ),
    )
    stop_parser.add_argument(
        "--expect-pid",
        type=int,
        default=None,
        help=(
            "Stop only if this pid is the sole listener on --port AND holds this "
            "home's gateway.lock; otherwise refuse and signal nothing. For callers "
            "that already identified the gateway they mean to stop."
        ),
    )
    # The desktop's "Stop and restart" of an older gateway: a restart, not a stop the
    # user chose, so the grants kept across other exits are kept (``kept_grants``).
    stop_parser.add_argument("--keeps-grants", action="store_true", help=argparse.SUPPRESS)


def register_restart_parser(sub: _Commands) -> None:
    # restart — service-aware: restarts the systemd/launchd service if active,
    # otherwise asks the foreground gateway to restart itself in place (POSIX),
    # falling back to a stop and a detached spawn, so the shell returns
    # immediately. Mirrors `stop`.
    restart_parser = cli_help.add_command(sub, "restart")
    restart_parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=(
            "Dashboard port (default: resolved from KIROCREW_PORT env or "
            "dashboard.url config). When passed explicitly, bypasses the "
            "systemd/launchd service short-circuit and restarts the gateway "
            "bound to that port — use this for parallel dev gateways on a "
            "non-default port."
        ),
    )
    restart_parser.add_argument(
        "--when-idle",
        action="store_true",
        help=(
            "Restart only once the gateway has no chat turns, subagents, "
            "workflows or other work in flight; until then, wait and check "
            "again. Without it, restart stops whatever is running."
        ),
    )
    restart_parser.add_argument(
        "--max-wait",
        type=float,
        default=None,
        metavar="SECONDS",
        help=(
            "With --when-idle: how long to wait for the gateway to go idle "
            "before giving up without restarting (default 600; 0 checks once)."
        ),
    )


def register_resume_parser(sub: _Commands) -> None:
    resume_parser = cli_help.add_command(sub, "resume")
    resume_parser.add_argument(
        "sessions",
        nargs="*",
        metavar="SESSION",
        help=(
            "Session ids to resume (the ?sid= value), as each tab's Resume button. "
            "Without any, resume the chats the last gateway stop cut."
        ),
    )
    resume_parser.add_argument(
        "--all",
        action="store_true",
        help='Resume every interrupted session, as the sidebar\'s "Resume N sessions".',
    )
    resume_parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Dashboard port (default: resolved from KIROCREW_PORT env or dashboard.url config).",
    )


def register_gateway_pid_parser(sub: _Commands) -> None:
    # gateway-pid — read-only: print the PID holding this home's gateway.lock as
    # JSON, resolved through the same socket-independent lock_holder oracle that
    # `stop --expect-pid`/`restart` use. The desktop supervisor calls this when
    # its listener snapshot cannot name a draining gateway (socket released, lock
    # still held) so recovery can wait for that pid instead of giving up.
    gateway_pid_parser = cli_help.add_command(sub, "gateway-pid")
    gateway_pid_parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=(
            "When the lock is held but its holder cannot be named (a Windows "
            "mandatory lock), name it from the gateway's fresh run record for "
            "this port."
        ),
    )


def register_mcp_parser(sub: _Commands) -> None:
    # mcp reload <server> -- retire one MCP server's pooled backends on the
    # running MCP gateway daemon, so the next session to attach boots a fresh
    # process. For a boot-time input the pool key cannot see (a token file, an
    # env key left out of the identity hash); config edits already apply live.
    mcp_parser = cli_help.add_command(sub, "mcp")
    mcp_sub = mcp_parser.add_subparsers(dest="mcp_action")
    reload_parser = mcp_sub.add_parser(
        "reload",
        help="Recycle one server's running backends; idle ones stop now, busy ones finish first",
    )
    reload_parser.add_argument(
        "server",
        help="MCP server name, as it appears in mcp.json (its slash-free alias also works)",
    )
    # mcp serve -- the person's Bots as MCP tools over stdio, for an MCP client
    # outside Kiro Crew (Kiro CLI, Claude Code) to start from its own config.
    serve_parser = mcp_sub.add_parser(
        "serve",
        help="Serve your Bots over stdio to an MCP client such as Kiro CLI or Claude Code",
    )
    serve_parser.add_argument(
        "--bot",
        action="append",
        default=[],
        metavar="NAME",
        help=(
            "A Bot the client may ask; repeat it for each Bot. The owner approves the "
            "grant with `kirocrew grants approve`"
        ),
    )


def register_service_parser(sub: _Commands) -> None:
    # service — install/uninstall/status as a system-level systemd unit (Linux,
    # /etc/systemd/system/, requires sudo) or launchd LaunchAgent (macOS,
    # ~/Library/LaunchAgents/, no sudo) so the gateway survives SSH disconnect,
    # auto-restarts on crash, and auto-starts on boot.
    svc_parser = cli_help.add_command(sub, "service")
    svc_sub = svc_parser.add_subparsers(dest="service_action")
    install = svc_sub.add_parser(
        "install", help="Install and start the gateway service (sudo on Linux)"
    )
    # No default mode: with neither flag the install keeps what the installed
    # service already starts with (service.controller.install_service).
    install.add_argument(
        "--headless",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "Start the service's gateway with `gateway --headless`: no dashboard, "
            "loopback only. Kept by a later `service install` run without the flag; "
            "--no-headless installs the service with the dashboard again."
        ),
    )
    svc_sub.add_parser("uninstall", help="Stop and remove the gateway service (sudo on Linux)")
    svc_sub.add_parser("status", help="Show service status (systemctl/launchctl)")


def register_sandbox_parser(sub: _Commands) -> None:
    # sandbox — the AppArmor grant a DIRECT launch needs. `service install`
    # already installs a named profile that systemd applies to its unit, but a
    # double-clicked AppImage has no unit: nothing transitions it into a profile,
    # so the agent sandbox fails closed on every spawn. These subcommands attach
    # the same single `userns` grant to the app's own executable path, which the
    # kernel applies at exec time without any privileged transition.
    sbx_parser = cli_help.add_command(
        sub,
        "sandbox",
        epilog="""
Examples:
  kirocrew sandbox status                      # is THIS launch covered?
  kirocrew sandbox install-profile             # attach to $APPIMAGE (sudo)
  kirocrew sandbox install-profile --path P    # attach to an explicit executable
  kirocrew sandbox remove-profile              # unload and delete it (sudo)

Only needed on hosts with kernel.apparmor_restrict_unprivileged_userns=1
(Ubuntu 23.10+ and derivatives). Everywhere else these are no-ops.
""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sbx_sub = sbx_parser.add_subparsers(dest="sandbox_action")
    sbx_install = sbx_sub.add_parser(
        "install-profile",
        help="Attach the userns AppArmor profile to this app (sudo on Linux)",
    )
    sbx_install.add_argument(
        "--path",
        default=None,
        help=(
            "Executable to attach the profile to. Defaults to $APPIMAGE. Refused "
            "for world-writable locations (/tmp and friends) and for shared "
            "interpreters such as /usr/bin/python3, which would over-grant."
        ),
    )
    sbx_status = sbx_sub.add_parser(
        "status", help="Report whether this launch is covered by the profile"
    )
    sbx_status.add_argument("--path", default=None, help="Executable to check instead of $APPIMAGE")
    sbx_sub.add_parser("remove-profile", help="Unload and remove the profile (sudo on Linux)")


def register_kas_parser(sub: _Commands) -> None:
    # kas — Kiro Crew's own KAS engine bundle (agent.kas_bundle route).
    from kiro_crew.cli_kas import KAS_PIN_VERSION, add_kas_parser

    # The --version example names the pin itself: ``kas install`` refuses any other
    # version without --unpinned, and ``scripts/kas_pin_bump.py`` rewrites only
    # ``acp/kas_pin.py``. shortcut: a Linux host below glibc 2.28 runs its own pin
    # (``host_pin_version``) and still sees this one; reading that while every CLI
    # start builds the parser costs about 70 ms, so it waits for a lazy epilog.
    kas_parser = cli_help.add_command(
        sub,
        "kas",
        epilog=f"""
Examples:
  kirocrew kas install                   # latest pinned engine + Node, from agent.kas_bundle_url
  kirocrew kas install --version {KAS_PIN_VERSION}
  kirocrew kas install --from ./bundle   # offline: manifest.json + artifacts in a directory
  kirocrew kas status
  kirocrew kas remove
  kirocrew kas login                     # sign Kiro Crew's vault in with a device code (Builder ID)
  kirocrew kas login --provider idc --start-url https://my-org.awsapps.com/start --region us-east-1
  kirocrew kas whoami --format json      # who the vault is signed in as; exit 1 when signed out
  kirocrew kas logout
  kirocrew kas route                     # kas-bundle: Kiro Crew's own engine owns the sign-in here

KAS always runs this engine.
The engine signs in through Kiro Crew's own login (dashboard → Sign in, or `kas login`).
""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add_kas_parser(kas_parser)


def register_logs_parser(sub: _Commands) -> None:
    # logs — tail the gateway log. Reads from the systemd journal when running
    # as a service on Linux, the launchd stdout file on macOS, or the
    # foreground gateway log file otherwise.
    logs_parser = cli_help.add_command(sub, "logs")
    logs_parser.add_argument(
        "-f", "--follow", action="store_true", help="Follow log output (live tail)"
    )
    logs_parser.add_argument(
        "-n",
        "--lines",
        type=non_negative_int,
        default=100,
        help="Number of lines to show (default: 100; 0 shows none, useful with -f)",
    )


def register_grants_parser(sub: _Commands) -> None:
    """``kirocrew grants``: answer an app's grant request and manage the grants apps
    hold, from a terminal (``cli_grants``, ``cli_grants_held``)."""
    from kiro_crew.cli_grants import (
        MEMORY_SETTINGS,
        REMOTE_DAYS,
        REMOTE_DAYS_MAX,
        REMOTE_SCOPES,
    )

    # No flag abbreviations here or on a verb: the deny floor reads these words, and an
    # accepted ``--po`` for ``--port`` is one more spelling it would have to know.
    grants = cli_help.add_command(sub, "grants", allow_abbrev=False)
    grants.add_argument(
        "--port",
        type=int,
        default=None,
        help="Dashboard port (default: resolved from KIROCREW_PORT env or dashboard.url config)",
    )
    verbs = grants.add_subparsers(dest="grants_command", metavar="<command>", required=True)
    listed = verbs.add_parser(
        "requests", help="List the grant requests that wait for an answer", allow_abbrev=False
    )
    listed.add_argument("--json", action="store_true", help="Print JSON instead of a table")
    shown = verbs.add_parser(
        "show", help="Show one grant request: who asks, and for what", allow_abbrev=False
    )
    shown.add_argument("request_id", help="The request's id (greq_...)")
    shown.add_argument("--json", action="store_true", help="Print JSON instead of text")
    approve = verbs.add_parser(
        "approve",
        help="Approve one request; asks you to type the code the app shows",
        description=(
            "Approve one grant request. It shows the request, then asks you to type the "
            "code the app shows on its own screen. It needs an interactive terminal and "
            "does not run from an agent session. With no --scope it gives every scope the "
            "app asked for except bots:chat; with no --bot it gives no Bot."
        ),
        allow_abbrev=False,
    )
    approve.add_argument("request_id", help="The request's id (greq_...)")
    approve.add_argument(
        "--scope",
        action="append",
        metavar="SCOPE",
        help="Give this scope; repeat it. Named once, only the named scopes are given",
    )
    approve.add_argument(
        "--bot", action="append", metavar="BOT", help="Give this Bot; repeat it (default: none)"
    )
    approve.add_argument(
        "--memory",
        choices=MEMORY_SETTINGS,
        help="What a Bot's turn for this app does with the Bot's memory (default: read)",
    )
    approve.add_argument(
        "--no-chat-titles", action="store_true", help="Hide chat titles from the chat list"
    )
    approve.add_argument(
        "--entitlement",
        action="append",
        metavar="NAME",
        help="Give this entitlement; repeat it (default: none)",
    )
    approve.add_argument(
        "--memory-global",
        action="store_true",
        help="Let the app search your Global memory (needs memory:read and memory.global)",
    )
    deny = verbs.add_parser("deny", help="Deny one request", allow_abbrev=False)
    deny.add_argument("request_id", help="The request's id (greq_...)")
    deny.add_argument("-y", "--yes", action="store_true", help="Skip the confirmation prompt")
    held = verbs.add_parser(
        "list", help="List the grants apps hold: active and paused", allow_abbrev=False
    )
    held.add_argument("--status", choices=("active", "paused"), help="List only these grants")
    held.add_argument("--json", action="store_true", help="Print JSON instead of a table")
    person = "It needs an interactive terminal and does not run from an agent session."
    pause = verbs.add_parser(
        "pause",
        help="Pause one grant: its credential is refused until you resume it",
        description=f"Pause one grant. {person}",
        allow_abbrev=False,
    )
    pause.add_argument("grant_id", help="The grant's id (grt_...)")
    resume = verbs.add_parser(
        "resume",
        help="Resume one paused grant; shows it and asks first",
        description=f"Resume one paused grant. {person} --yes skips only the question.",
        allow_abbrev=False,
    )
    resume.add_argument("grant_id", help="The grant's id (grt_...)")
    resume.add_argument("-y", "--yes", action="store_true", help="Skip the confirmation prompt")
    bot = verbs.add_parser(
        "resume-bot",
        help="Resume one paused Bot, such as one whose remote credential ended",
        description=(
            "Resume one paused Bot and its workers, as Resume on its profile does. The end of a "
            f"remote credential pauses each Bot it woke. {person} --yes skips only the question."
        ),
        allow_abbrev=False,
    )
    bot.add_argument("bot", help="The Bot's name")
    bot.add_argument("-y", "--yes", action="store_true", help="Skip the confirmation prompt")
    revoke = verbs.add_parser(
        "revoke",
        help="Revoke one grant for good; shows it and asks first",
        description=(
            f"Revoke one grant and every token under it. It cannot be undone. {person} "
            "--yes skips only the question."
        ),
        allow_abbrev=False,
    )
    revoke.add_argument("grant_id", help="The grant's id (grt_...)")
    revoke.add_argument("-y", "--yes", action="store_true", help="Skip the confirmation prompt")
    remote = verbs.add_parser(
        "create-remote",
        help="Make a credential for your own program on another machine",
        description=(
            "Make a credential that your own program on another machine uses through the "
            "entry port. It shows what the credential may do, asks you to type its name, "
            f"and prints the secret once. {person}"
        ),
        allow_abbrev=False,
    )
    remote.add_argument("name", help="A name you will know it by in `kirocrew grants list`")
    remote.add_argument(
        "--scope",
        action="append",
        choices=REMOTE_SCOPES,
        required=True,
        help="Give this scope; repeat it",
    )
    renew = verbs.add_parser(
        "renew-remote",
        help="Give a credential made with create-remote a new secret and a new end",
        description=(
            "Renew a credential made with create-remote, an expired one included. It keeps "
            "its id, name and scopes; its old secret stops working at once. It shows the "
            f"credential, asks you to type its name, and prints the new secret once. {person}"
        ),
        allow_abbrev=False,
    )
    renew.add_argument("grant_id", help="The credential's grant id (grt_...)")
    for issued in (remote, renew):
        issued.add_argument(
            "--days",
            type=int,
            default=REMOTE_DAYS,
            help=f"Days until it ends, 1 to {REMOTE_DAYS_MAX} (default: {REMOTE_DAYS})",
        )


def register_token_parser(sub: _Commands) -> None:
    token_parser = cli_help.add_command(sub, "token")

    token_parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Dashboard port (default: resolved from KIROCREW_PORT env or dashboard.url config)",
    )
    token_parser.add_argument(
        "--ttl",
        default="20h",
        help=(
            "Lifetime of the credential, e.g. 1h, 30m (default: 20h). Not a "
            "sign-in limit: a browser that opened the link keeps renewing its "
            "session, and stays signed in until `kirocrew logout` unless it "
            "goes unused for 30 days. A printed link must itself be opened "
            "within 5 minutes"
        ),
    )
    token_parser.add_argument(
        "--bearer",
        action="store_true",
        help=(
            "Print the credential alone, instead of a dashboard link, for a client "
            "to send in 'Authorization: Bearer' to the Crew API paths under /v1/. "
            "POST /v1/chat/completions does not read that header."
        ),
    )
    token_parser.add_argument(
        "--embed-parent-port",
        type=int,
        default=None,
        help=(
            "Parent dashboard port to authorize as a CSP frame-ancestor for the "
            "multi-instance embed (the embedding gateway's KIROCREW_PORT). Loopback "
            "origins at this port may frame this dashboard; omit for the default "
            "'self'-only policy."
        ),
    )


def register_logout_parser(sub: _Commands) -> None:
    logout_parser = cli_help.add_command(sub, "logout")
    logout_parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Dashboard port (default: resolved from KIROCREW_PORT env or dashboard.url config)",
    )
    # ``None`` is "no --link was given", which is a different ask from a given
    # value: omitting it revokes every session, so an empty default would make
    # ``--link ""`` indistinguishable from omitting it and sign everyone out.
    logout_parser.add_argument(
        "--link",
        default=None,
        help=(
            "Revoke only this dashboard link (the URL or its token): the link, every "
            "session it opened and their refresh chains. Other sessions stay signed in."
        ),
    )


def register_open_parser(sub: _Commands) -> None:
    open_parser = cli_help.add_command(
        sub,
        "open",
        description=(
            "Open the Kiro Crew desktop app on a session through its kirocrew:// URL scheme. "
            "With no session the app is brought forward. "
            "Requires the desktop app (the scheme is registered by its installer); "
            "--print writes the URL instead of opening it, for scripts and other apps."
        ),
    )
    open_parser.add_argument(
        "session",
        nargs="?",
        default=None,
        help="Session key: the ?sid= value in the dashboard's URL when that session is open",
    )
    open_parser.add_argument(
        "--print",
        dest="print_url",
        action="store_true",
        help="Print the kirocrew:// URL and exit without opening anything",
    )


def register_status_parser(sub: _Commands) -> None:
    status_parser = cli_help.add_command(sub, "status")
    status_parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Dashboard port (default: resolved from KIROCREW_PORT env or dashboard.url config)",
    )


def _iso_day(raw: str) -> date:
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(f"must be a day as YYYY-MM-DD, got {raw!r}") from None


def register_usage_parser(sub: _Commands) -> None:
    usage_parser = cli_help.add_command(
        sub,
        "usage",
        formatter_class=_examples_formatter,
        epilog="""
Reads this install's usage store directly; no running gateway is needed.

Examples:
  kirocrew usage                     # spend per day, last 7 days
  kirocrew usage --by model          # the same window, one row per model
  kirocrew usage --by effort         # one row per reasoning effort the turns asked for
  kirocrew usage --since 2026-11-01  # from that local day through today
  kirocrew usage --days 1 --json     # today, as one JSON document
  kirocrew usage --days 30 models    # sub-agent runs per model, credits per clean run
  kirocrew usage models --by-effort  # the same, one row per model and reasoning effort
  kirocrew usage models --by-kind    # the same, one row per model and kind of work
  kirocrew usage models --by-tier    # the same, one row per model and routed difficulty tier
""",
    )
    window = usage_parser.add_mutually_exclusive_group()
    window.add_argument(
        "--days",
        type=positive_int,
        default=7,
        help="Last N local days, today included (default: 7; at most 30)",
    )
    window.add_argument(
        "--since",
        type=_iso_day,
        default=None,
        metavar="YYYY-MM-DD",
        help="From this local day through today (at most the last 30 days, today included)",
    )
    usage_parser.add_argument(
        "--by",
        choices=("model", "agent", "channel", "session", "effort"),
        default=None,
        help="Group the window's totals by this field instead of by day",
    )
    usage_parser.add_argument(
        "--json", action="store_true", help="Print one JSON document instead of a table"
    )
    views = usage_parser.add_subparsers(dest="usage_view", metavar="{models}")
    models = views.add_parser(
        "models",
        help="Sub-agent runs per model: how they ended, credits per clean run, median time",
        description=(
            "Sub-agent runs per model over the window: runs, clean, partial and error "
            "endings, credits, credits per clean run and the median run time."
        ),
    )
    # The window stays on the parent, so --days and --since stay one either-or pair.
    # SUPPRESS: --json given before the view name keeps its value.
    models.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Print one JSON document instead of a table",
    )
    models.add_argument(
        "--by-effort",
        action="store_true",
        help="One row per model and reasoning effort instead of one per model",
    )
    models.add_argument(
        "--by-kind",
        action="store_true",
        help="Split each row by the kind of work the spawn named (research, coding, ...)",
    )
    models.add_argument(
        "--by-tier",
        action="store_true",
        help="Split each row by the difficulty tier a routed sub-agent start was put in",
    )


def register_config_parser(sub: _Commands) -> None:
    cfg_parser = cli_help.add_command(
        sub,
        "config",
        epilog="""
Examples:
  kirocrew config get                   # Show all config
  kirocrew config get agent.provider    # Get a specific value
  kirocrew config set dashboard.url http://localhost:5476
  kirocrew config set skills.extra_paths --value-base64=WyIvb3B0L3NraWxscyJd  # ["/opt/skills"]
  kirocrew config edit                  # Open in $EDITOR
  kirocrew config defaults              # Stored values holding a superseded default
  kirocrew config defaults --adopt      # Take the current defaults for all of them
  kirocrew config defaults --keep session.autocompact_pct   # Affirm one as intentional
  kirocrew config pending               # Files changed outside Kiro Crew, held for review

The dashboard port comes from the port in dashboard.url; the KIROCREW_PORT
env var overrides it.
""",
        formatter_class=_examples_formatter,
    )
    cfg_sub = cfg_parser.add_subparsers(dest="config_action")
    cfg_get = cfg_sub.add_parser("get", help="Get a config value (or all if no key)")
    cfg_get.add_argument("key", nargs="?", help="Dot-separated key (e.g. agent.provider)")
    cfg_set = cfg_sub.add_parser("set", help="Set a config value")
    cfg_set.add_argument("key", nargs="?", help="Dot-separated key (e.g. agent.provider)")
    cfg_set.add_argument("value", nargs="?", help="Value to set")
    cfg_set.add_argument(
        "--value-base64",
        dest="value_base64",
        default=None,
        metavar="TOKEN",
        help=(
            "Value as standard Base64 of its UTF-8 text, attached with '=' "
            "(--value-base64=TOKEN) so no shell can alter or drop it; "
            "an empty token sets empty text"
        ),
    )
    cfg_set.add_argument("--file", "-f", dest="file", help="Load full config from a JSON file")
    cfg_set.add_argument(
        "--local",
        action="store_true",
        help="Save to config.local.json, the overlay whose values win over config.json",
    )
    cfg_sub.add_parser("edit", help="Open config in $EDITOR")
    cfg_defaults = cfg_sub.add_parser(
        "defaults",
        help="Review stored values that still hold a superseded default",
    )
    cfg_defaults.add_argument(
        "keys",
        nargs="*",
        help="Limit to these dotted keys (default: every drifted key)",
    )
    _cfg_def_mode = cfg_defaults.add_mutually_exclusive_group()
    _cfg_def_mode.add_argument(
        "--adopt",
        action="store_true",
        help="Remove the stored keys so the current defaults apply",
    )
    _cfg_def_mode.add_argument(
        "--keep",
        action="store_true",
        help="Record the stored values as intentional and stop reporting them",
    )
    cfg_restore = cfg_sub.add_parser(
        "restore",
        help="List the kept earlier versions of config.json and put one back",
    )
    cfg_restore.add_argument(
        "id",
        nargs="?",
        help="The version to put back (default: list them and ask)",
    )
    cfg_restore.add_argument("--all", action="store_true", help="List more than the newest 20")
    cfg_pending = cfg_sub.add_parser(
        "pending",
        help="Apply or discard a settings file changed outside Kiro Crew (no dashboard needed)",
    )
    pending_sub = cfg_pending.add_subparsers(dest="pending_action")
    pending_sub.add_parser("list", help="Show each file held for review and what changed (default)")
    for action, text in (
        ("apply", "Keep the outside change"),
        ("discard", "Put the saved version back"),
    ):
        resolve = pending_sub.add_parser(action, help=text)
        resolve.add_argument("file", help="The file name, e.g. config.json")
        resolve.add_argument("signature", help="The version `kirocrew config pending` printed")
