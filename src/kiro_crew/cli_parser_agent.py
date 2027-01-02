"""Argparse definitions for the ``Work with the agent``, ``Memory and knowledge`` and
``Extend it`` commands.

One registrar per command of those ``cli_help.COMMAND_GROUPS`` sections: chat, run, cron,
spawn, computer, memory, knowledge, learn, consolidate, artifact, app, agent, workspace and
acceptance-check. ``kiro_crew.cli.main`` builds the top-level parser and calls every
registrar in the command line's registration order, so a new command of these sections gets
a registrar here and a call there.

Parser construction only: the handlers live where ``main`` dispatches them, and nothing
here reads a name a test patches through ``kiro_crew.cli``
(``test/test_cli_split_facade.py`` pins that).
"""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING

from kiro_crew import cli_help
from kiro_crew.artifact_store.images import IMAGE_NEEDS_PICTURE
from kiro_crew.cli_arg_types import interval_secs, non_negative_int, positive_int
from kiro_crew.cron_service import approval_modes as job_modes
from kiro_crew.cron_service.model import (
    _ALERT_AFTER_DEFAULT,
    _AUTO_PAUSE_MAX,
    _AUTO_PAUSE_THRESHOLD,
    ON_TAB_CLOSE_VALUES,
)
from kiro_crew.lesson_validation import LESSON_APPLIES_VALUES

if TYPE_CHECKING:
    _Commands = argparse._SubParsersAction[argparse.ArgumentParser]

# ``--auto-pause-after`` help for ``cron add`` and ``cron update``. The cap and
# the default are read from the cron model so this copy cannot drift from them.
_AUTO_PAUSE_AFTER_HELP = (
    f"Consecutive failed runs before the job auto-pauses (0..{_AUTO_PAUSE_MAX}, "
    f"default {_AUTO_PAUSE_THRESHOLD}; 0 = never auto-pause. With 0 or a limit "
    f"above {_AUTO_PAUSE_THRESHOLD}, from the {_AUTO_PAUSE_THRESHOLD}th consecutive "
    "failure each further run waits 5 minutes, doubling per failure up to "
    "one hour, until it succeeds or reaches a nonzero limit)"
)
_ALERT_AFTER_HELP = (
    f"Consecutive failed runs before the failure message is sent (1..{_AUTO_PAUSE_MAX}, "
    f"default {_ALERT_AFTER_DEFAULT}). The dashboard bell still records every failure; "
    "policy denials and the run that auto-pauses the job always alert"
)
_ON_TAB_CLOSE_HELP = (
    "What the job's chat tab shows when a run reopens it after you closed it: "
    "'resume' (a new job's default) brings its history back, 'fresh' opens it empty"
)
_HEADER_HELP = (
    "Caption each result post in Slack or a chat channel starts with, posted as typed "
    "in place of '⏰ *Cron: <name>*' and followed by a blank line. Failure messages, "
    "reminders and the dashboard notification keep their own"
)

_examples_formatter = argparse.RawDescriptionHelpFormatter


def register_chat_parser(sub: _Commands, _jail_opts: argparse.ArgumentParser) -> None:
    chat_parser = cli_help.add_command(
        sub,
        "chat",
        epilog="""
Examples:
  kirocrew chat                      # Interactive mode
  kirocrew chat -m 'check my CRs'    # Single message
  git diff | kirocrew chat -m -      # Single message read from stdin
  kirocrew chat -m 'hi' --json       # Its result as one JSON line, for scripts
  kirocrew chat --model claude-opus  # Use specific model
  kirocrew chat --continue           # Reopen your last chat in this directory
  kirocrew chat --resume ID          # Reopen the chat --list shows with this id
  kirocrew chat --continue --or-new  # Continue, or start a new chat when there is none
  kirocrew chat --list               # Recent terminal chats, newest first

Tool permission prompt (same keys as kiro-cli chat):
  y  allow this call once
  n  deny (default; anything else also denies)
  o  deny and type a reply to the agent instead
""",
        formatter_class=_examples_formatter,
        parents=[_jail_opts],
    )
    chat_parser.add_argument(
        "-m",
        "--message",
        help=(
            "Single message (non-interactive); '-' reads it from a piped stdin, up to 1 MiB "
            "(not with --headless, which takes --message-file)"
        ),
    )
    chat_parser.add_argument(
        "--model", help="Model to use (default: from config; `kirocrew models` lists the names)"
    )
    chat_parser.add_argument("--agent", help="Agent to use (default: from config)")
    earlier = chat_parser.add_mutually_exclusive_group()
    earlier.add_argument(
        "--list",
        dest="list_chats",
        action="store_true",
        help="List the recent terminal chats (id, last message time, directory, --agent, first "
        "prompt line) and exit",
    )
    earlier.add_argument(
        "--continue",
        dest="continue_chat",
        action="store_true",
        help="Reopen the newest terminal chat started in this directory with the same --agent, "
        "on KAS. Exits 1, starting no new chat, when it cannot be restored "
        "(unless --or-new)",
    )
    earlier.add_argument(
        "--resume",
        metavar="ID",
        help="Reopen the terminal chat --list shows with this id, from any directory, as "
        "--continue does (same --agent, KAS or Kiro CLI, exits 1 when it cannot be restored "
        "unless --or-new)",
    )
    chat_parser.add_argument(
        "--or-new",
        dest="or_new",
        action="store_true",
        help="With --continue or --resume: when the chat cannot be reopened, say why and "
        "start a new chat instead of exiting 1",
    )
    # --headless (rfc-builtin-eval.md §12): one unattended run on the local gateway.
    headless = chat_parser.add_argument_group("headless run (kirocrew chat --headless)")
    headless.add_argument(
        "--headless",
        action="store_true",
        help="Run one unattended task on the running gateway of this data home and exit with "
        "a result code; never reads the terminal. A request for a person ends the run (exit 3)",
    )
    headless.add_argument(
        "--message-file", dest="message_file", metavar="PATH", help="Read the seed from a file"
    )
    headless.add_argument(
        "--mode",
        choices=["chat", "conductor"],
        default=None,
        help="chat (default) or conductor: open the chat in conductor mode, on the agent "
        "agent.crew_mode_agent resolves to",
    )
    headless.add_argument(
        "--approval-mode",
        dest="approval_mode",
        choices=["trust"],
        default="",
        help="trust: auto-approve tools on the chat this run opens (audited); workers it "
        "creates inherit it. Unset: a tool approval ends the run as an ask",
    )
    headless.add_argument(
        "--until-done",
        dest="until_done",
        action="store_true",
        help="Stay through patrol, monitor and worker wakes until every work-ledger item is "
        "finished (conductor) or nothing ran for --idle-grace",
    )
    headless.add_argument(
        "--idle-grace",
        dest="idle_grace",
        type=float,
        default=None,
        metavar="SECS",
        help="With --until-done, quiet seconds that count as done (default 900)",
    )
    headless.add_argument("--cwd", metavar="DIR", help="Project directory for the chat (absolute)")
    headless.add_argument(
        "--folder",
        metavar="ID_OR_PATH",
        help="Sidebar folder to file the new chat in: a folder id or a '/'-separated path "
        "of folders that exist. An unknown folder ends the run before the chat opens",
    )
    headless.add_argument(
        "--title",
        metavar="TEXT",
        help="Title of the new chat (default: headless <UTC time>)",
    )
    headless.add_argument(
        "--timeout",
        type=float,
        default=None,
        metavar="SECS",
        help="Wall-clock cap (exit 4); default 6 hours, 0 turns it off",
    )
    headless.add_argument(
        "--budget", type=float, default=None, metavar="CREDITS", help="Kiro credit cap (exit 5)"
    )
    headless.add_argument(
        "--json", action="store_true", help="Print the result as one JSON object (also with -m)"
    )
    headless.add_argument(
        "--keep-open",
        dest="keep_open",
        action="store_true",
        help="On a done run, stop the chat's automation but leave it open, so a later "
        "--continue-slot run can send it the next turn",
    )
    headless.add_argument(
        "--detach",
        action="store_true",
        help="Start the run, wait until its first turn has started, print the chat and exit 0. "
        "The run then belongs to the gateway, like a chat opened in the dashboard: nothing "
        "stops it when the CLI exits, and you stop it from the dashboard. Takes no "
        "--until-done, --idle-grace, --timeout, --budget, --keep-open or --continue-slot",
    )
    headless.add_argument(
        "--continue-slot",
        dest="continue_slot",
        metavar="KEY",
        help="Send the seed as the next turn of this open chat (the slot an earlier "
        "--keep-open run printed) instead of opening a new one",
    )


def register_models_parser(sub: _Commands) -> None:
    models_parser = cli_help.add_command(
        sub,
        "models",
        epilog="""
Examples:
  kirocrew models                  # Names --model accepts; * marks the default
  kirocrew models --json           # The same list for scripts
  kirocrew models claude-sonnet    # Is this name valid? Exit 1 with the closest if not
""",
        formatter_class=_examples_formatter,
    )
    models_parser.add_argument("name", nargs="?", default=None, help="A model name to check")
    models_parser.add_argument("--json", action="store_true", help="Print JSON instead of text")
    models_parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Dashboard port (default: found as `kirocrew status` finds it)",
    )


def register_cron_parser(sub: _Commands) -> None:
    cron_parser = cli_help.add_command(
        sub,
        "cron",
        epilog="""
Examples:
  kirocrew cron list
  kirocrew cron add 'daily-status' 'show status' --every 86400
  kirocrew cron add 'weekday-9am' 'check tickets' --cron '0 9 * * MON-FRI' --approval-mode auto
  kirocrew cron add 'c360-check' 'check pipeline' --every 600 --agent customer360-code-agent
  kirocrew cron update <job-id> --approval-mode auto
  kirocrew cron update <job-id> --agent oncall-agent
  kirocrew cron remove <job-id>
  kirocrew cron history <job-id> --status error
""",
        formatter_class=_examples_formatter,
    )
    cron_sub = cron_parser.add_subparsers(dest="cron_action")
    cron_list = cron_sub.add_parser("list", help="List cron jobs")
    cron_list.add_argument(
        "--folder",
        default=None,
        help='Only list jobs in this existing Schedule-page folder, by name or id; "-" '
        "or --folder= lists jobs in no folder.",
    )
    cron_list.add_argument("--json", action="store_true", help="Machine-readable output")
    cron_add = cron_sub.add_parser(
        "add",
        help="Add a cron job",
        description="Add a cron job. The job is persisted in one locked write and its id is "
        "printed on stdout; any refusal exits non-zero (2 for an argparse usage error such "
        "as two mutually exclusive flags, 1 for every refusal the command itself raises: "
        "a missing schedule, a validation, security or store refusal), so an installer "
        "can register a job headlessly and detect a refused one.",
        epilog="""
Examples:
  kirocrew cron add "standup" "post the standup" --cron "0 9 * * MON-FRI" --timezone Europe/Paris
  kirocrew cron add "version-check" "" --every 3600 --script ~/.kiro/crew/crons/check.py:run \\
      --no-persistent-session --minimal-context
  kirocrew cron add "board" "" --every 1800 --script ~/.kiro/crew/crons/board.py:run \\
      --agent <bot-name> --no-persistent-session --minimal-context
  kirocrew cron add "disk" "" --every 600 --command "df -h /" --timeout 30 --timeout-secs 60
  kirocrew cron add "reminder" "call the vet" --at "tomorrow 9am"
""",
        formatter_class=_examples_formatter,
    )
    cron_add.add_argument("name", help="Job name")
    cron_add.add_argument(
        "message",
        help="Message to send to the agent. For a --script job this is ctx.message; "
        "for a --command job it is recorded as typed but not used. Otherwise '-' reads "
        "it from a piped stdin (keeps double quotes Windows PowerShell 5.1 drops).",
    )
    cron_add_schedule = cron_add.add_mutually_exclusive_group()
    cron_add_schedule.add_argument(
        "--every", type=interval_secs, help="Interval in seconds, or with a unit: 90s, 30m, 1h, 1d"
    )
    cron_add_schedule.add_argument(
        "--cron", dest="cron_expr", help='Cron expression (e.g. "0 9 * * MON-FRI")'
    )
    cron_add_schedule.add_argument(
        "--at",
        dest="at",
        help="One-shot: fire once at this time and then delete the job. A Unix timestamp, "
        "or a time string ('5pm', 'in 30 minutes', 'tomorrow 9am', '2026-10-01 09:00') "
        "read in --timezone, or in the default timezone when --timezone is omitted. "
        "An ISO 8601 time with its own zone ('2026-10-01T09:00:00Z', "
        "'2026-10-01T09:00+02:00') names an instant and ignores --timezone.",
    )
    cron_add.add_argument(
        "--timezone",
        dest="timezone",
        default="",
        help="IANA timezone the job's wall clock is read in (e.g. America/New_York): the "
        "--cron expression's fields, or an --at time string such as '9am'. 'local' follows "
        "this computer's time zone wherever it travels. Defaults to the configured "
        "timezone, else 'local'; refused with --every (an interval has no wall clock).",
    )
    cron_add.add_argument("--channel", help="Slack channel ID to post results to")
    # One job KIND per job: --script and --command are exclusive here. --agent
    # sits outside the group because a --script job may name a Bot, which binds
    # the job to that Bot (its ctx.crew_log_append feeds the Bot's Dashboard
    # page); _cron_add refuses --agent with --command, and with --script unless
    # the name resolves to a Bot.
    cron_add_kind = cron_add.add_mutually_exclusive_group()
    cron_add.add_argument(
        "--agent",
        dest="agent",
        default="",
        help="Agent name for this job (e.g. 'customer360-code-agent'). "
        "Empty or omitted uses agent.default_agent, or the kirocrew agent "
        "when that is unset or not eligible (e.g. a default that restricts "
        "subagents). With --script it must name a Bot: the job is bound to "
        "that Bot, so ctx.crew_log_append() records land on its Dashboard page.",
    )
    cron_add_kind.add_argument(
        "--script",
        dest="script",
        default="",
        metavar="FILE.py:FUNC",
        help="Zero-token job: run this Python function instead of prompting an agent. "
        "The file must ALREADY be under ~/.kiro/crew/crons/ (this command registers, "
        "it does not copy) and is security-scanned before the job is stored.",
    )
    cron_add_kind.add_argument(
        "--command",
        # NOT dest="command": that is the top-level subcommand's dest, and a
        # subparser default silently overwrites the parent's parsed value (the
        # same trap the --no-jail comment in cli.main documents) -- `kirocrew cron add` would then
        # dispatch as command="" and print the top-level help.
        dest="shell_command",
        default="",
        metavar="SHELL",
        help="Zero-token job: run this shell command (sh -c, sandboxed) instead of "
        "prompting an agent. Vetted by the same deny-list as the bash tool.",
    )
    cron_add.add_argument(
        "--timeout",
        type=int,
        dest="timeout",
        default=None,
        help="Subprocess timeout in seconds for a --script/--command job "
        "(0..3600; omit for the store's per-kind default)",
    )
    cron_add.add_argument(
        "--timeout-secs",
        type=int,
        dest="timeout_secs",
        default=None,
        help="Per-wake execution budget in seconds (1..86400, default 1800). For a "
        "--script/--command job it must cover the subprocess timeout -- --timeout, or "
        "the store's per-kind default when --timeout is omitted -- plus 5s cleanup.",
    )
    cron_add.add_argument(
        "--auto-pause-after",
        type=int,
        dest="auto_pause_after_failures",
        default=None,
        help=_AUTO_PAUSE_AFTER_HELP,
    )
    cron_add.add_argument(
        "--alert-after",
        type=int,
        dest="alert_after_failures",
        default=None,
        help=_ALERT_AFTER_HELP,
    )
    cron_add.add_argument(
        "--model",
        dest="model",
        default="",
        help="Model id for the agent wake (`kirocrew models` lists the names)",
    )
    cron_add.add_argument(
        "--persistent-session",
        dest="persistent_session",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Resume one long-lived session across wakes (default on). Pass "
        "--no-persistent-session for a --script/--command job: it has no conversation "
        "to resume.",
    )
    cron_add.add_argument(
        "--minimal-context",
        dest="minimal_context",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Wake with a ~200-token context instead of the full memory/lessons/steering "
        "load (default off). Recommended for a --script/--command job.",
    )
    cron_add.add_argument(
        "--hide-in-chat",
        dest="hide_in_chat",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Keep the job's wakes out of the chat sidebar",
    )
    cron_add.add_argument(
        "--strict-schedule",
        dest="strict_schedule",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Fire at the exact scheduled time, with none of the jitter that spreads "
        "hourly and daily jobs (default off)",
    )
    cron_add.add_argument(
        "--on-tab-close",
        dest="on_tab_close",
        choices=ON_TAB_CLOSE_VALUES,
        default=None,
        help=_ON_TAB_CLOSE_HELP,
    )
    cron_add.add_argument(
        "--silent",
        action="store_true",
        help="Suppress auto-delivery; agent controls notifications",
    )
    cron_add_header = cron_add.add_mutually_exclusive_group()
    cron_add_header.add_argument(
        "--header",
        default=None,
        metavar="TEXT",
        help=_HEADER_HELP + "; an empty TEXT keeps the default",
    )
    cron_add_header.add_argument(
        "--no-header",
        dest="no_header",
        action="store_true",
        help="Post the job's results with no caption line",
    )
    cron_add.add_argument(
        "--folder",
        default="",
        help="Schedule-page folder to file the job in, by name or id. A missing "
        "name is created through the running gateway (start it first); an unknown id "
        "is refused.",
    )
    cron_add.add_argument(
        "--project-path",
        dest="project_path",
        default="",
        metavar="DIR",
        help="Run the job's agent session in this project directory, so that "
        "repo's own .kiro/steering/ and AGENTS.md load (absolute path to an "
        "existing directory; agent jobs only). Omit to keep today's directory.",
    )
    cron_add.add_argument(
        "--approval-mode",
        dest="approval_mode",
        # Every accepted spelling, plus approve_for_me so the store refuses it by code.
        choices=list(job_modes.SCHEMA_VALUES),
        default="",
        help="Tool approval mode, as in a chat: normal (the default: read-only commands "
        "run, other calls ask), trust_reads (also Kiro Crew's own read-only tools run), "
        "trust (every tool runs; alias auto). "
        "approve_for_me is refused for a job",
    )
    cron_add.add_argument(
        "--managed-by",
        dest="managed_by",
        default=None,
        metavar="KEY",
        help="Install-time owner key for an external installer (e.g. "
        "'mysystem:owner/asset-name'). Unique across the store: a second add with the "
        "same key is refused. Re-install with 'cron remove --managed-by KEY' and then "
        "add again.",
    )
    cron_update = cron_sub.add_parser("update", help="Update a cron job")
    cron_update.add_argument("job_id", help="Job ID to update")
    cron_update.add_argument("--name", help="New job name")
    cron_update.add_argument(
        "--message", help="New message; '-' reads it from a piped stdin (keeps double quotes)"
    )
    cron_update.add_argument(
        "--every",
        type=interval_secs,
        dest="every_secs",
        help="New interval in seconds, or with a unit: 90s, 30m, 1h, 1d",
    )
    cron_update.add_argument(
        "--timeout-secs",
        type=int,
        dest="timeout_secs",
        default=None,
        help="Per-wake execution budget in seconds (1..86400, default 1800)",
    )
    cron_update.add_argument(
        "--auto-pause-after",
        type=int,
        dest="auto_pause_after_failures",
        default=None,
        help=_AUTO_PAUSE_AFTER_HELP,
    )
    cron_update.add_argument(
        "--alert-after",
        type=int,
        dest="alert_after_failures",
        default=None,
        help=_ALERT_AFTER_HELP,
    )
    cron_update.add_argument("--cron", dest="cron_expr", help="New cron expression")
    cron_update.add_argument("--channel", help="New channel ID (--channel= clears it)")
    cron_update.add_argument(
        "--agent",
        dest="agent",
        default=None,
        help="New agent name (--agent= resets to agent.default_agent, "
        "or the kirocrew agent when that is unset or not eligible)",
    )
    cron_update.add_argument(
        "--project-path",
        dest="project_path",
        default=None,
        metavar="DIR",
        help="New project directory for the job's agent session (--project-path= "
        "clears it, back to the default directory)",
    )
    cron_update.add_argument(
        "--approval-mode",
        dest="approval_mode",
        choices=list(job_modes.SCHEMA_VALUES),
        default=None,
        help="Tool approval mode, as in a chat: normal (alias default), trust_reads, "
        "trust (alias auto). approve_for_me is refused for a job",
    )
    cron_update.add_argument(
        "--folder",
        default=None,
        help="Move the job to this Schedule-page folder, by name or id; --folder= moves it "
        "out of its folder. A missing name is created through the running gateway.",
    )
    cron_update.add_argument(
        "--model",
        dest="model",
        default=None,
        help="New model id for the agent wake; --model= clears it, back to the default model",
    )
    cron_update.add_argument(
        "--timezone",
        dest="timezone",
        default=None,
        help="New IANA timezone the job's wall clock is read in (e.g. America/New_York, "
        "or 'local'); --timezone= resets it to the configured timezone, else 'local'",
    )
    cron_update.add_argument(
        "--persistent-session",
        dest="persistent_session",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Resume one long-lived session across wakes, or start a fresh one each wake",
    )
    cron_update.add_argument(
        "--minimal-context",
        dest="minimal_context",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Wake with a ~200-token context instead of the full memory/lessons/steering load",
    )
    cron_update.add_argument(
        "--hide-in-chat",
        dest="hide_in_chat",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Keep the job's wakes out of the chat sidebar, or show them again",
    )
    cron_update.add_argument(
        "--strict-schedule",
        dest="strict_schedule",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Fire at the exact scheduled time with no jitter, or let jitter spread it again",
    )
    cron_update.add_argument(
        "--on-tab-close",
        dest="on_tab_close",
        choices=ON_TAB_CLOSE_VALUES,
        default=None,
        help=_ON_TAB_CLOSE_HELP,
    )
    cron_update.add_argument(
        "--silent",
        dest="silent",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Suppress auto-delivery (the agent controls notifications), or deliver again",
    )
    # argparse reads ``--s`` and ``--no-s`` as abbreviations of --silent and
    # --no-silent; --strict-schedule shares that prefix, so both are spelled out
    # here to keep that meaning.
    cron_update.add_argument(
        "--s",
        dest="silent",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=argparse.SUPPRESS,
    )
    cron_update_header = cron_update.add_mutually_exclusive_group()
    cron_update_header.add_argument(
        "--header",
        default=None,
        metavar="TEXT",
        help=_HEADER_HELP + "; --header= goes back to the default caption",
    )
    cron_update_header.add_argument(
        "--no-header",
        dest="no_header",
        action="store_true",
        help="Post the job's results with no caption line",
    )
    cron_rm = cron_sub.add_parser("remove", help="Remove a cron job")
    cron_rm_target = cron_rm.add_mutually_exclusive_group(required=True)
    cron_rm_target.add_argument("job_id", nargs="?", default=None, help="Job ID to remove")
    cron_rm_target.add_argument(
        "--managed-by",
        dest="managed_by",
        default=None,
        metavar="KEY",
        help="Remove the job registered with 'cron add --managed-by KEY'",
    )
    cron_pause = cron_sub.add_parser("pause", help="Pause a cron job")
    cron_pause.add_argument("job_id", help="Job ID to pause")
    cron_resume = cron_sub.add_parser("resume", help="Resume a cron job")
    cron_resume.add_argument("job_id", help="Job ID to resume")
    cron_trigger = cron_sub.add_parser("trigger", help="Trigger a cron job immediately")
    cron_trigger.add_argument("job_id", help="Job ID to trigger")
    cron_history = cron_sub.add_parser("history", help="Show a job's past runs (read-only)")
    history_target = cron_history.add_mutually_exclusive_group(required=True)
    history_target.add_argument("job_id", nargs="?", default=None, help="Job ID whose runs to show")
    history_target.add_argument(
        "--all",
        action="store_true",
        help="Read every job's runs from the cross-job index, newest first",
    )
    cron_history.add_argument(
        "-n",
        "--limit",
        type=positive_int,
        default=20,
        help="How many runs to show (default: 20)",
    )
    cron_history.add_argument(
        "--status",
        choices=(
            "success",
            "failure",
            "timeout",
            "cancelled",
            "held",
            "skipped",
            "stopped",
            "error",
        ),
        default=None,
        help="Keep only runs with this status; 'held' is a run that waits for your usage "
        "limit, 'skipped' one that did not start, 'stopped' one the person stopped, and 'error' "
        "keeps every run that went wrong",
    )
    cron_history.add_argument(
        "--run",
        dest="run_id",
        default=None,
        metavar="RUN_ID",
        help="Print that one run's full record, trace included (needs a job id)",
    )
    cron_history.add_argument("--json", action="store_true", help="Machine-readable output")

    cron_adopt = cron_sub.add_parser(
        "adopt",
        help="Give a cron job an owning chat session, so that session can manage it and receives its results",
    )
    cron_adopt.add_argument("job_id", help="Job ID to adopt")
    adopt_target = cron_adopt.add_mutually_exclusive_group(required=True)
    adopt_target.add_argument(
        "--session-of",
        metavar="SESSION",
        help='Dashboard slot name ("chat-3-1712793600") or a fully-qualified '
        'session key ("dashboard:chat-3-1712793600"); see `kirocrew cron list`',
    )
    adopt_target.add_argument(
        "--release",
        action="store_true",
        help="Clear the owning session, returning the job to CLI/dashboard-only management",
    )

    cron_preview = cron_sub.add_parser(
        "preview",
        help="Run a script cron locally with real MCP tools; notifications are captured and printed instead of delivered",
    )
    cron_preview.add_argument(
        "script", help="Script file in file.py:function format (e.g. ~/.kiro/crew/crons/my.py:run)"
    )
    cron_preview.add_argument(
        "--message",
        "-m",
        default="",
        help="ctx.message value; '-' reads it from a piped stdin (keeps double quotes)",
    )
    cron_preview.add_argument(
        "--env", "-e", action="append", metavar="K=V", help="Extra env vars (repeatable)"
    )


def register_resource_subs_parser(sub: _Commands) -> None:
    """``kirocrew resource-subs``: dispatched by ``cli_resource_subs.resource_subs``."""
    parser = cli_help.add_command(
        sub,
        "resource-subs",
        epilog="""
Examples:
  kirocrew resource-subs list
  kirocrew resource-subs remove rsub_0123456789abcdef
""",
        formatter_class=_examples_formatter,
    )
    actions = parser.add_subparsers(dest="resource_subs_action")
    actions.add_parser("list", help="List every session's MCP resource subscriptions")
    remove = actions.add_parser("remove", help="Remove one subscription by its id")
    remove.add_argument("subscription_id", help="The id `list` shows (rsub_...)")


def register_spawn_parser(sub: _Commands) -> None:
    spawn_parser = cli_help.add_command(
        sub,
        "spawn",
        epilog="""
Examples:
  kirocrew spawn run 'check my open CRs'        # Wait for result
  kirocrew spawn run --async 'analyze logs'     # Fire-and-forget
  kirocrew spawn run --crew ops 'triage alerts' # Run as Bot 'ops'
  kirocrew spawn run --agent reviewer 'review'  # Run under agent 'reviewer'
  kirocrew spawn run --model MODEL_ID 'task'    # Run on model MODEL_ID
  kirocrew spawn list                           # Show subagents that no session started
""",
        formatter_class=_examples_formatter,
    )
    spawn_sub = spawn_parser.add_subparsers(dest="spawn_action")
    spawn_run = spawn_sub.add_parser("run", help="Spawn a subagent")
    spawn_run.add_argument("task", help="Task for the subagent")
    spawn_run.add_argument(
        "--async",
        dest="fire_and_forget",
        action="store_true",
        help="Fire-and-forget (don't wait for result)",
    )
    spawn_run.add_argument(
        "--agent",
        metavar="NAME",
        help="Run under this agent template; an unknown name is refused, never replaced",
    )
    spawn_run.add_argument(
        "--crew",
        metavar="NAME",
        help=(
            "Run as this Bot, with its memory store and template; "
            "an unknown member is refused, never replaced"
        ),
    )
    spawn_run.add_argument(
        "--model",
        metavar="ID",
        help="Run on this model id; it outranks the member's and the template's pin",
    )
    spawn_sub.add_parser("list", help="List subagents that no session started (CLI and app runs)")
    spawn_parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Dashboard port (default: found as `kirocrew status` finds it)",
    )


def register_run_parser(sub: _Commands, _jail_opts: argparse.ArgumentParser) -> None:
    # run (autonomous task runner)
    run_parser = cli_help.add_command(
        sub,
        "run",
        epilog="""
Examples:
  kirocrew run TASK.md                  # Run task with auto-resume
  kirocrew run TASK.md --fresh          # Start from scratch
  kirocrew run TASK.md --no-test        # Skip test verification
  kirocrew run TASK.md --timeout 3600   # 1 hour timeout
""",
        formatter_class=_examples_formatter,
        parents=[_jail_opts],
    )
    run_parser.add_argument("spec", help="Path to the spec/task file (e.g. TASK.md)")
    run_parser.add_argument(
        "--name",
        default="",
        help="Human-readable task name (auto-derived from spec if omitted)",
    )
    run_parser.add_argument(
        "--no-test",
        action="store_true",
        help="Skip running build/test verification after each step",
    )
    run_parser.add_argument(
        "--fresh",
        action="store_true",
        help="Ignore checkpoint, start task from scratch",
    )
    run_parser.add_argument(
        "--timeout",
        type=int,
        default=0,
        help="Global timeout in seconds (0 = no limit)",
    )
    # Nothing in `kirocrew run` reads --port: the task runner reports to this
    # terminal, never to a dashboard. It is still accepted so a script that
    # passes it keeps parsing, and help does not offer it.
    run_parser.add_argument("--port", type=int, default=None, help=argparse.SUPPRESS)


def register_knowledge_parser(sub: _Commands) -> None:
    kn_parser = cli_help.add_command(sub, "knowledge")
    kn_sub = kn_parser.add_subparsers(dest="knowledge_action")
    kn_dedup = kn_sub.add_parser(
        "dedup", help="Collapse cross-source duplicate documents (dry-run unless --apply)"
    )
    kn_dedup.add_argument(
        "--apply",
        action="store_true",
        help="Apply the deletions (default: dry-run preview that changes nothing)",
    )
    kn_stats = kn_sub.add_parser(
        "stats", help="Count sources, documents and items in the knowledge library (read-only)"
    )
    kn_stats.add_argument(
        "--json", action="store_true", help="Emit the counts as JSON instead of a table"
    )


def register_consolidate_parser(sub: _Commands, _jail_opts: argparse.ArgumentParser) -> None:
    consolidate_parser = cli_help.add_command(sub, "consolidate", parents=[_jail_opts])
    consolidate_parser.add_argument(
        "session_key",
        nargs="?",
        default=None,
        help="Session key to consolidate (omit to list pending sessions)",
    )
    consolidate_parser.add_argument(
        "--all",
        action="store_true",
        dest="consolidate_all",
        help="Consolidate all sessions with unconsolidated messages",
    )


def register_computer_parser(sub: _Commands) -> None:
    # them in the ``kirocrew-computer`` MCP server instead.
    computer_parser = cli_help.add_command(
        sub,
        "computer",
        epilog="""
Examples:
  kirocrew computer doctor                     # Support + permission report
  kirocrew computer doctor --json              # The same report as JSON
  kirocrew computer apps                       # Apps with an on-screen window

Computer use is OFF by default and is enabled only from the dashboard
(Settings -> Computer Use). An agent cannot enable it.
""",
        formatter_class=_examples_formatter,
    )
    computer_parser.add_argument(
        "computer_args",
        nargs=argparse.REMAINDER,
        help="computer sub-command and its arguments",
    )


def register_learn_parser(sub: _Commands) -> None:
    learn_parser = cli_help.add_command(
        sub,
        "learn",
        epilog="""
Examples:
  kirocrew learn list
  kirocrew learn add 'use snake_case for variables' --category tool
  kirocrew learn remove 'snake_case'
""",
        formatter_class=_examples_formatter,
    )
    learn_sub = learn_parser.add_subparsers(dest="learn_action")
    learn_add = learn_sub.add_parser("add", help="Save a lesson")
    learn_add.add_argument(
        "rule",
        help="The rule or correction to remember; '-' reads it from a piped stdin "
        "(keeps double quotes Windows PowerShell 5.1 drops from an argument)",
    )
    learn_add.add_argument(
        "--category",
        choices=["tool", "preference", "knowledge"],
        default="knowledge",
        help="Lesson category (default: knowledge)",
    )
    learn_add.add_argument("--negative", help="The thing to avoid, without 'do not' (optional)")
    learn_add.add_argument(
        "--applies",
        choices=list(LESSON_APPLIES_VALUES),
        help=(
            "When the lesson applies: always (a standing rule, loaded into every session) "
            "or on_topic (a past finding, loaded only when relevant). "
            "Omitted, the lesson is unstated and is treated as a standing rule"
        ),
    )
    learn_sub.add_parser("list", help="List all lessons")
    learn_rm = learn_sub.add_parser("remove", help="Remove lessons matching a substring")
    learn_rm.add_argument("query", help="Substring to match against lesson rules")
    learn_rm.add_argument(
        "--repo-scope",
        dest="repo_scope",
        default=None,
        help=(
            "Only remove lessons carrying this repo scope. A lesson's "
            "identity is (rule, repo_scope), so a scoped and a global lesson can "
            "share rule text; without this flag a matching substring removes both. "
            "Omit to match every scope (the default). Pass an empty value, "
            "--repo-scope=, to target only the unscoped (global) rows."
        ),
    )


def register_skills_parser(sub: _Commands) -> None:
    skills_parser = cli_help.add_command(
        sub,
        "skills",
        epilog="""
Examples:
  kirocrew skills list
  kirocrew skills list --all --json
  kirocrew skills show candidate-slug
""",
        formatter_class=_examples_formatter,
    )
    skills_sub = skills_parser.add_subparsers(dest="skills_action")
    skills_list = skills_sub.add_parser("list", help="List pending or live skills")
    skills_scope = skills_list.add_mutually_exclusive_group()
    skills_scope.add_argument("--live", action="store_true", help="List live skills")
    skills_scope.add_argument("--all", action="store_true", help="List pending and live skills")
    skills_list.add_argument("--json", action="store_true", help="Print JSON")
    skills_show = skills_sub.add_parser("show", help="Show a pending candidate")
    skills_show.add_argument("slug", help="Pending candidate slug")


def _save_kind(value: str) -> str:
    """``artifact save --kind``: refuse ``image`` with the way to keep a picture."""
    if value == "image":
        raise argparse.ArgumentTypeError(IMAGE_NEEDS_PICTURE)
    return value


def register_artifact_parser(sub: _Commands) -> None:
    art_parser = cli_help.add_command(
        sub,
        "artifact",
        epilog="""
Examples:
  kirocrew artifact list
  kirocrew artifact list --tag op --kind widget
  kirocrew artifact save --name "CR Queue" --content-file widget.html --tags ops,cr
  cat widget.html | kirocrew artifact save --name "Pipeline Health"
  kirocrew artifact show cr-queue
  kirocrew artifact show cr-queue --version 2
  kirocrew artifact show cr-queue --meta
  kirocrew artifact show cr-queue --docx cr-queue.docx
  kirocrew artifact show cr-queue --xlsx cr-queue.xlsx
  kirocrew artifact update cr-queue --content-file widget.html
  kirocrew artifact versions cr-queue
  kirocrew artifact delete cr-queue
""",
        formatter_class=_examples_formatter,
    )
    art_sub = art_parser.add_subparsers(dest="artifact_action")

    art_list = art_sub.add_parser("list", help="List saved artifacts")
    art_list.add_argument("--tag", help="Filter by tag")
    art_list.add_argument(
        "--kind",
        choices=["widget", "html", "markdown", "svg", "json", "text", "image"],
        help="Filter by kind",
    )
    art_list.add_argument("-q", "--q", help="Substring filter on artifact name")

    art_show = art_sub.add_parser("show", help="Print an artifact's content")
    art_show.add_argument("slug", help="Artifact slug")
    art_show.add_argument(
        "--version", type=positive_int, help="Specific version, 1 or more (default: current)"
    )
    show_form = art_show.add_mutually_exclusive_group()
    show_form.add_argument(
        "--meta",
        action="store_true",
        help="Print metadata as JSON instead of the content body",
    )
    show_form.add_argument(
        "--docx",
        metavar="FILE",
        help=(
            "Write a markdown or text artifact to a NEW Word file, one paragraph per source "
            "line with only headings styled; an existing file is refused"
        ),
    )
    show_form.add_argument(
        "--xlsx",
        metavar="FILE",
        help=(
            "Write the tables of a markdown or text artifact to a NEW spreadsheet file, one "
            "sheet per table with every cell as text; an existing file is refused"
        ),
    )

    art_save = art_sub.add_parser("save", help="Save a new artifact")
    art_save.add_argument("--name", required=True, help="Human-readable name")
    art_save.add_argument(
        "--slug",
        help=(
            "Explicit slug instead of one derived from --name. A taken or "
            "malformed slug is REFUSED, never renamed: use 'artifact update "
            "<slug>' to version one in place. Omit to let a collision resolve "
            "by suffixing (-2, -3, ...)"
        ),
    )
    art_save.add_argument(
        "--kind",
        type=_save_kind,
        choices=["widget", "html", "markdown", "svg", "json", "text"],
        default=None,
        help="Artifact kind (default: inferred from content / file extension)",
    )
    art_save.add_argument("--content", help="Inline content")
    art_save.add_argument("--content-file", help="Path to file containing the content")
    art_save.add_argument("--description", default="", help="Short description")
    art_save.add_argument("--tags", help="Comma-separated tag list")

    art_update = art_sub.add_parser("update", help="Update an artifact in place")
    art_update.add_argument("slug", help="Artifact slug to update")
    art_update.add_argument("--content", help="Inline new content")
    art_update.add_argument("--content-file", help="Path to file containing new content")
    art_update.add_argument("--name", help="New name (rename)")
    art_update.add_argument("--description", help="New description")
    art_update.add_argument("--tags", help="Replacement tag list (comma-separated)")

    art_del = art_sub.add_parser("delete", help="Delete an artifact and all its versions")
    art_del.add_argument("slug", help="Artifact slug to delete")

    art_ver = art_sub.add_parser("versions", help="List the version numbers for an artifact")
    art_ver.add_argument("slug", help="Artifact slug")


def register_memory_parser(sub: _Commands) -> None:
    mem_parser = cli_help.add_command(sub, "memory")
    mem_sub = mem_parser.add_subparsers(dest="mem_action")
    mem_list = mem_sub.add_parser("list", help="Show semantic memory entries")
    mem_list.add_argument(
        "--store", default=None, help="Store to read (default: the default store)"
    )
    mem_search = mem_sub.add_parser("search", help="Search memory (vector + markdown layers)")
    mem_search.add_argument("query", help="Search query text")
    # The markdown layer is the default store's only, so a named store searches its rows.
    mem_search.add_argument(
        "--store",
        default=None,
        help="Store to search (default: the default store); a named store has no history layer",
    )
    mem_search.add_argument(
        "--layer",
        choices=["vector", "history", "all"],
        default="all",
        help=(
            "Which memory to search: vector (episodic semantic recall), "
            "history (keyword FTS over preferences/projects/daily history), "
            "or all (default)"
        ),
    )
    mem_show = mem_sub.add_parser(
        "show", help="Show the markdown memory layer (preferences, projects, daily history)"
    )
    mem_show.add_argument(
        "target",
        nargs="?",
        choices=["preferences", "projects", "history"],
        help="Layer to show (default: all three)",
    )
    mem_show.add_argument(
        "--format",
        choices=["md", "json"],
        default="md",
        help="Output format: raw markdown or structured JSON (default: md)",
    )
    mem_show.add_argument(
        "--since",
        help="History only: include days on or after DATE (YYYY-MM-DD)",
    )
    mem_stats = mem_sub.add_parser("stats", help="Show memory statistics")
    mem_stats.add_argument(
        "--store", default=None, help="Store to read (default: the default store)"
    )
    mem_sub.add_parser("audit", help="Scan memory for suspicious content")
    mem_export = mem_sub.add_parser("export", help="Export one memory store's rows to JSON")
    mem_export.add_argument("--output", "-o", help="Output file (default: stdout)")
    # Named for the same reason `backups`, `restore` and `carve` are: a store is a
    # separate on-disk silo, so "all memory" was never a thing one file held. Without
    # this flag no surface could read a named store's rows in either direction.
    mem_export.add_argument(
        "--store", default=None, help="Store to export (default: the default store)"
    )
    mem_export.add_argument(
        "--include-markdown",
        action="store_true",
        help="Also include the markdown layer (preferences, projects, daily history)",
    )
    mem_sub.add_parser("migrate", help="Migrate legacy markdown memory to vector store")
    mem_backup = mem_sub.add_parser("backup", help="Back up active memory stores now")
    mem_backup.add_argument(
        "--keep", type=positive_int, default=None, help="How many backups to keep per store"
    )
    mem_backup.add_argument("--store", default=None, help="Back up only this store")
    mem_backups = mem_sub.add_parser("backups", help="List memory backups, newest first")
    mem_backups.add_argument("--store", default=None, help="Only this store")
    mem_restore = mem_sub.add_parser("restore", help="Restore a memory store from a backup")
    mem_restore.add_argument(
        "--store", default=None, help="Store to restore (default: the default store)"
    )
    mem_restore_choice = mem_restore.add_mutually_exclusive_group()
    mem_restore_choice.add_argument(
        "--from",
        dest="from_backup",
        default=None,
        help="Backup file to restore (default: the newest for that store)",
    )
    mem_restore_choice.add_argument(
        "--cancel-pending",
        action="store_true",
        help="Cancel a staged memory restore without changing active memory",
    )
    mem_restore_choice.add_argument(
        "--merge-from",
        default=None,
        help=(
            "Add back only the rows a member store is missing, from a memory.db of the same "
            "store (such as the one in a superseded-* copy); dry run unless --apply"
        ),
    )
    mem_restore.add_argument(
        "--apply", action="store_true", help="With --merge-from: write the merge"
    )
    mem_create = mem_sub.add_parser(
        "create-store",
        help="Create a declared memory store's directory (use never creates it)",
        description=(
            "Create the directory of a named V1 memory store declared in config.json "
            "memory_stores. A store is never created on first use, so a deleted store "
            "stays missing until this is run. Member stores are created with their member."
        ),
    )
    mem_create.add_argument("name", help="The declared store's name")
    mem_carve = mem_sub.add_parser(
        "carve", help="Filter or count a crew store's memory by its carve facets"
    )
    mem_carve.add_argument(
        "--store",
        default=None,
        help="Memory store to read (default: the default store, which carries no facets)",
    )
    # One flag per field of memory_schema.MemoryFacets, and each argparse dest IS the
    # column name, so `_memory_carve` reads them by facet name instead of restating the
    # list. The flag spellings and the two closed choice sets are LITERAL here rather
    # than derived from memory_schema: this parser is built on `kirocrew gateway`'s
    # boot path, where an import of the schema module is work every launch pays for
    # a verb it never runs. Drift is caught instead, not prevented -- the rendered
    # `memory carve --help` is checked against memory_schema.ALL_KINDS and
    # GROUPABLE_COLUMNS, so a sixth axis added to the dataclass without a flag or a
    # choice here fails that check rather than silently going unfilterable.
    mem_carve.add_argument("--scope", default=None, help="Only rows carved to this repo scope")
    mem_carve.add_argument("--surface", default=None, help="Only rows from this surface")
    mem_carve.add_argument("--crew", default=None, help="Only rows this crew produced")
    mem_carve.add_argument("--session-key", default=None, help="Only rows from this conversation")
    mem_carve.add_argument(
        "--derived-from", default=None, help="Only rows synthesized from this item id"
    )
    mem_carve.add_argument(
        "--kind",
        default=None,
        choices=["directive", "fact", "episode"],
        help="Only rows of this kind",
    )
    mem_carve.add_argument(
        "--count-by",
        default=None,
        choices=["scope", "surface", "crew", "session_key", "derived_from", "kind"],
        help="Report counts grouped by this axis instead of listing rows",
    )
    mem_carve.add_argument("--limit", type=positive_int, default=50, help="How many rows to list")
    mem_carve.add_argument(
        "--offset", type=non_negative_int, default=0, help="Rows to skip when listing"
    )
    mem_retired = mem_sub.add_parser(
        "retired", help="List episodes a semantic write superseded, and restore one"
    )
    mem_retired.add_argument("--restore", dest="restore_id", default=None, help="Restore this id")
    mem_retired.add_argument(
        "--limit", type=positive_int, default=20, help="How many to list (default: 20)"
    )
    mem_forget = mem_sub.add_parser(
        "forget",
        help="Delete one semantic memory key, or every key a file lists, after you "
        "confirm (owner only; needs a terminal and the running gateway; not on native Windows)",
        description="Delete one semantic memory key, or every key a file lists, after you "
        "confirm. Owner only: it needs an interactive terminal and the running gateway, "
        "and it is not available on native Windows, which has no dashboard Unix socket. "
        "There, delete the key from the dashboard Memory page.",
    )
    forget_target = mem_forget.add_mutually_exclusive_group(required=True)
    forget_target.add_argument("key", nargs="?", help="Semantic memory key to forget")
    forget_target.add_argument(
        "--file",
        dest="key_file",
        default=None,
        metavar="PATH",
        help="File with one key per line (pref.* and lesson.* alike); shown once, "
        "confirmed once by typing how many there are",
    )
    mem_forget.add_argument(
        "--superseded-by",
        dest="superseded_by",
        default=None,
        help="Live key that replaces this one; recorded on the tombstone",
    )
    mem_import = mem_sub.add_parser("import", help="Import memory from JSON file")
    mem_import.add_argument(
        "file",
        help=(
            "Path to a JSON file written by `kirocrew memory export`: an object with "
            "'semantic' and/or 'episodic' lists"
        ),
    )
    mem_import.add_argument(
        "--store", default=None, help="Store to import into (default: the default store)"
    )
    mem_import_text = mem_sub.add_parser(
        "import-text",
        help="Save facts from a text or Markdown file another assistant wrote about you",
    )
    mem_import_text.add_argument("file", help="Path to a plain text or Markdown file")
    mem_import_text.add_argument(
        "--store", default=None, help="Store to save into (default: the default store)"
    )
    mode = mem_import_text.add_mutually_exclusive_group()
    mode.add_argument("--yes", action="store_true", help="Save every listed fact without asking")
    mode.add_argument("--dry-run", action="store_true", help="List the facts and save nothing")
    mem_dream = mem_sub.add_parser(
        "dream",
        help="Ask for a Dreaming run, or list what it proposed (memory.dream propose)",
        description="Dreaming looks over stored lessons and facts while no chat turn "
        "runs and writes an approval list. Nothing in the list is applied.",
    )
    dream_sub = mem_dream.add_subparsers(dest="dream_action", required=True)
    dream_sub.add_parser("run", help="Ask the gateway for a run now (it still waits for idle)")
    dream_list = dream_sub.add_parser("list", help="Print the approval list (read-only)")
    dream_list.add_argument(
        "--store", default=None, help="Store to read (default: the default store)"
    )
    dream_list.add_argument("--json", action="store_true", help="Print JSON")
    dream_label = dream_sub.add_parser(
        "label",
        help="Mark a sample of proposals agree or disagree, and show precision per kind",
        description="Draws up to --per-kind open proposals of each kind that carry no "
        "label yet and asks agree or disagree for each. Labels go to a file under the "
        "data home, never into the store, and the shadow report shows precision per kind.",
    )
    dream_label.add_argument(
        "--store", default=None, help="Store to read (default: the default store)"
    )
    dream_label.add_argument(
        "--per-kind", type=int, default=10, help="Most proposals drawn per kind (default 10)"
    )
    dream_label.add_argument("--kind", default=None, help="Only this proposal kind")
    dream_label.add_argument("--seed", type=int, default=0, help="Draw seed (default 0)")
    label_mode = dream_label.add_mutually_exclusive_group()
    label_mode.add_argument(
        "--list", action="store_true", help="Print the draw with ids and ask nothing"
    )
    label_mode.add_argument(
        "--mark",
        nargs=2,
        action="append",
        metavar=("ID", "VERDICT"),
        help="Store VERDICT (agree or disagree) for proposal ID; repeatable",
    )
    label_mode.add_argument(
        "--report", action="store_true", help="Print precision per kind and ask nothing"
    )
    dream_label.add_argument("--json", action="store_true", help="Print JSON")
    mem_shadow = mem_sub.add_parser(
        "shadow",
        help="Report what each shadow memory stage would change (read-only)",
        description="Reads the injection receipts and the store's memory_meta logs "
        "that shadow stages already write, and prints counts per stage. Writes nothing.",
    )
    shadow_sub = mem_shadow.add_subparsers(dest="shadow_action", required=True)
    shadow_report = shadow_sub.add_parser(
        "report", help="Per stage: flag, window, days, sessions, would-change rate"
    )
    # Literal like carve's choices: this parser is built on the gateway boot path.
    shadow_report.add_argument(
        "--stage",
        default=None,
        choices=[
            "lesson_tier_policy",
            "pref_kind_routing",
            "dream",
            "inject_lessons_per_turn",
            "lesson_triggers",
            "lesson_topic_index",
        ],
        help="Only this stage, with its counts by day",
    )
    shadow_report.add_argument(
        "--since", default=None, help="Start no earlier than YYYY-MM-DD or <n>d ago"
    )
    shadow_report.add_argument(
        "--store", default=None, help="Store to read (default: the default store)"
    )
    shadow_report.add_argument("--json", action="store_true", help="Print JSON")
    mem_shown = mem_sub.add_parser("shown", help="Report which lessons recorded prompts carried")
    mem_shown.add_argument("--since", default=None, help="Start no earlier than YYYY-MM-DD or <n>d")
    mem_shown.add_argument("--store", default=None, help="Store to read (default: default store)")
    mem_shown.add_argument(
        "--limit", type=positive_int, default=20, help="Lessons each list shows (default 20)"
    )
    mem_shown.add_argument("--json", action="store_true", help="Print JSON")


def register_agent_parser(sub: _Commands) -> None:
    agent_parser = cli_help.add_command(sub, "agent")
    agent_sub = agent_parser.add_subparsers(dest="agent_action")
    agent_sub.add_parser("list", help="List Kiro Crew agents")
    agent_create = agent_sub.add_parser("create", help="Create a Kiro Crew agent")
    agent_create.add_argument(
        "--name",
        required=True,
        help="Agent id, or any name: shown as typed, stored under a URL-safe id",
    )
    agent_create.add_argument("--display-name", default="", help="Label the dashboard shows")
    agent_create.add_argument(
        "--kiro-agent",
        default="kirocrew",
        help=(
            "Template the crew starts from. Only 'kirocrew', the built-in worker "
            "(the default), is accepted; add other abilities in the crew's editor"
        ),
    )
    agent_create.add_argument(
        "--workspace",
        default="",
        help=(
            "Share an existing workspace by name; omitted, the member gets a workspace "
            "of its own (member-<slug>)"
        ),
    )
    agent_create.add_argument(
        "--memory-store",
        default="default",
        help="Create a fresh member store (already enabled for explicit member creation)",
    )
    agent_create.add_argument(
        "--model",
        default=None,
        help=(
            "Default model for the agent's sessions; omitted or 'auto', it follows "
            "the template's pinned model, then agent.model"
        ),
    )
    agent_create.add_argument(
        "--backend",
        default=None,
        help=(
            "Agent harness the agent's own chat and its workers run on (kas, claude, "
            "codex, ...); omitted, it inherits the harness Settings names for crew agents"
        ),
    )
    agent_update = agent_sub.add_parser("update", help="Update a Kiro Crew agent")
    agent_update.add_argument("name", help="Agent name to update")
    agent_update.add_argument("--kiro-agent", help="New kiro agent name")
    agent_update.add_argument("--workspace", help="New workspace name")
    agent_update.add_argument(
        "--display-name",
        help="New label the dashboard shows; --display-name= clears it back to the agent name",
    )
    agent_update.add_argument(
        "--memory-store",
        help="Existing memory store identity (cannot be changed; any other value is refused)",
    )
    agent_update.add_argument(
        "--model",
        help=(
            "New default model for the agent's sessions; --model= or 'auto' clears the pin "
            "so it follows the template's pinned model, then agent.model"
        ),
    )
    agent_update.add_argument(
        "--backend",
        help=(
            "New agent harness for the agent's own chat and its workers; --backend= clears "
            "the pin so it inherits the harness Settings names for crew agents"
        ),
    )
    agent_delete = agent_sub.add_parser("delete", help="Delete a Kiro Crew agent")
    agent_delete.add_argument("name", help="Agent name to delete")
    agent_pin = agent_sub.add_parser(
        "pin",
        help=(
            "Choose which spec file an agent name runs when several declare it "
            "(agent.spec_pins); with no arguments, list the pins"
        ),
    )
    agent_pin.add_argument("name", nargs="?", help="Agent name the specs declare")
    agent_pin.add_argument(
        "file", nargs="?", help="Bare file name in the agents directory, e.g. PkgA-helper.json"
    )
    agent_pin.add_argument("--clear", action="store_true", help="Remove the pin for this name")
    agent_validate = agent_sub.add_parser(
        "validate",
        help=(
            "Check agent specs offline (unknown fields, wrong value shapes, malformed "
            "tools entries); exits 1 on a problem"
        ),
    )
    agent_validate.add_argument(
        "path",
        nargs="?",
        help="Spec file, or a directory of specs (default: the user-level agents directory)",
    )
    agent_validate.add_argument(
        "--allow-unknown-fields",
        action="store_true",
        help="Do not report top-level fields this release does not list",
    )
    agent_validate.add_argument(
        "--print-schema",
        action="store_true",
        help="Print the JSON Schema of an agent spec and exit",
    )
    agent_reset_model = agent_sub.add_parser(
        "reset-model",
        help="Clear an agent spec's pinned model so it tracks the shipped default again",
    )
    agent_reset_model.add_argument(
        "--agent",
        # Literal rather than an import: this parser is built on every CLI
        # invocation and `agent.py` pulls in config.loader, which is the import
        # cost the lazy dispatch in main() exists to avoid. Same spelling the
        # resolver itself compares against in resolve_effective_model.
        default="kirocrew",
        help="Kiro agent spec to reset (default: kirocrew)",
    )


def register_trace_parser(sub: _Commands) -> None:
    trace_parser = cli_help.add_command(
        sub,
        "trace",
        epilog="""
Examples:
  kirocrew trace list --limit 5
  kirocrew trace show 3f2a9c1e5b7d4a6c8e0f1a2b3c4d5e6f
  kirocrew trace show <session key>
""",
        formatter_class=_examples_formatter,
    )
    trace_sub = trace_parser.add_subparsers(dest="trace_action", required=True)
    trace_show = trace_sub.add_parser(
        "show",
        help="Print one turn's spans as a waterfall",
        description=(
            "Read <data home>/traces/spans-*.jsonl (written while telemetry.traces_enabled "
            "is on) and print the most recent trace holding KEY: its model calls, tool "
            "calls, sub-agents and the gaps between them. Reads files only."
        ),
    )
    trace_show.add_argument(
        "key", help="A turn id, a session key or id, an ACP session id or a trace id"
    )
    trace_list = trace_sub.add_parser(
        "list",
        help="List recent traces, newest first",
        description=(
            "Read the same span files as trace show and print one row per trace: its "
            "start, duration, span count, trace id and root span name, with ! when a "
            "span failed. Reads files only."
        ),
    )
    trace_list.add_argument(
        "--limit", type=positive_int, default=20, help="How many to list (default: 20)"
    )
    trace_list.add_argument("--json", action="store_true", help="Print the rows as JSON")


def register_workspace_parser(sub: _Commands) -> None:
    ws_parser = cli_help.add_command(sub, "workspace")
    ws_sub = ws_parser.add_subparsers(dest="workspace_action")
    ws_sub.add_parser("list", help="List workspaces")
    ws_create = ws_sub.add_parser("create", help="Create a workspace")
    ws_create.add_argument("--name", required=True, help="Workspace name")
    ws_create.add_argument(
        "--dir",
        default=None,
        help=(
            "Workspace directory NAME, relative to the Kiro Crew data home "
            "(default: workspace-<name>). Any path resolving outside the data "
            "home is rejected."
        ),
    )
    ws_create.add_argument("--copy-from", help="Copy dir from an existing workspace")
    ws_update = ws_sub.add_parser("update", help="Update a workspace")
    ws_update.add_argument("name", help="Workspace name to update")
    ws_update.add_argument(
        "--dir",
        help=(
            "New workspace directory NAME, relative to the Kiro Crew data home. "
            "Any path resolving outside the data home is rejected."
        ),
    )
    ws_delete = ws_sub.add_parser("delete", help="Delete a workspace")
    ws_delete.add_argument("name", help="Workspace name to delete")


def register_app_parser(sub: _Commands) -> None:
    app_parser = cli_help.add_command(
        sub,
        "app",
        epilog="""
Examples:
  kirocrew app install /path/to/oncall-watchtower
  kirocrew app install git@github.com:you/my-app.git
  kirocrew app install https://gitlab.com/you/apps.git --subdirectory my-app --ref v1.2.0
  kirocrew app list
  kirocrew app enable oncall-watchtower
  kirocrew app update oncall-watchtower
  kirocrew app update oncall-watchtower --source /path/to/oncall-watchtower
  kirocrew app config oncall-watchtower set root /srv/oncall
  kirocrew app disable oncall-watchtower
  kirocrew app info oncall-watchtower
  kirocrew app uninstall oncall-watchtower

The app.json keys (permissions, their consent, contributes.*):
  https://github.com/kirodotdev/KiroCrew/blob/main/docs/app-kit/manifest-reference.md
""",
        formatter_class=_examples_formatter,
    )
    app_sub = app_parser.add_subparsers(dest="app_action")
    app_install = app_sub.add_parser(
        "install", help="Install an app from a local directory or a git URL"
    )
    app_install.add_argument(
        "source",
        help=(
            "Path to an app directory containing app.json, or a git URL (https://, "
            "ssh:// or git@host:org/repo.git) cloned with your own git credentials"
        ),
    )
    app_install.add_argument(
        "--ref",
        help="Git URL only: the branch or tag to clone (default: the remote's default branch)",
    )
    app_install.add_argument(
        "--subdirectory",
        help=(
            "Git URL only: the repository folder holding app.json (default: the "
            "repository root, or its one top-level folder holding an app.json)"
        ),
    )
    app_import = app_sub.add_parser(
        "import",
        help="Convert a manifest-declared plugin package into an app directory",
    )
    app_import.add_argument("source", help="Path to the plugin package directory")
    app_import.add_argument(
        "--out",
        help="Output app directory (default: ./<app-name>-app)",
    )
    app_import.add_argument(
        "--name",
        help="Override the derived app name (kebab-case)",
    )
    app_import.add_argument(
        "--install",
        action="store_true",
        help="Install the converted app after writing it",
    )
    app_sub.add_parser("list", help="List installed apps")
    app_enable = app_sub.add_parser("enable", help="Enable an installed app")
    app_enable.add_argument("name", help="App name to enable")
    app_update = app_sub.add_parser(
        "update",
        help="Update an installed app to its newest published version (needs a running "
        "gateway; not on native Windows)",
        description="Update an installed app in place, as the Update (or Sync) button on "
        "its page does. It needs a running gateway, and it is not available on native "
        "Windows, which has no dashboard Unix socket; there, use that button instead.",
    )
    app_update.add_argument("name", help="App name")
    app_update.add_argument(
        "--source",
        help=(
            "App directory to update from; it becomes the app's recorded source "
            "(default: the recorded source, where it was installed or last updated from)"
        ),
    )
    app_update.add_argument(
        "--in-place",
        action="store_true",
        help="The app's folder is a git checkout you keep current: bring its install "
        "record up to the files already there, moving none of them (not with --source)",
    )
    app_update.add_argument(
        "--approve-permissions",
        action="store_true",
        help="Allow what the new version adds without being asked (it is still listed)",
    )
    app_config = app_sub.add_parser(
        "config",
        help="Read or set an installed app's config (needs a running gateway; not on "
        "native Windows)",
        description="Print an installed app's config, or set one top-level key in it, "
        "through the running gateway. `set` runs none of the app's own checks and works "
        "only for an app whose config the host stores.",
    )
    app_config.add_argument("name", help="App name")
    app_config_sub = app_config.add_subparsers(dest="config_action")
    app_config_sub.add_parser("get", help="Print the app's config (the default)")
    app_config_set = app_config_sub.add_parser("set", help="Set one top-level key")
    app_config_set.add_argument("key", help="Top-level key, taken literally (a.b is one key)")
    app_config_set.add_argument(
        "value", help="Value, typed as `kirocrew config set` types it (JSON for an object)"
    )
    app_disable = app_sub.add_parser("disable", help="Disable an installed app")
    app_disable.add_argument("name", help="App name to disable")
    app_mcp = app_sub.add_parser(
        "mcp",
        help="Run an app's MCP server on stdio (spawned by kiro-cli, not for humans)",
    )
    app_mcp.add_argument("name", help="App name whose MCP server to run")
    app_uninstall = app_sub.add_parser(
        "uninstall", help="Uninstall an app (preserves app data by default)"
    )
    app_uninstall.add_argument("name", help="App name to uninstall")
    app_uninstall.add_argument(
        "--purge-data",
        action="store_true",
        help="Permanently delete the app data directory",
    )
    app_info = app_sub.add_parser("info", help="Show app details")
    app_info.add_argument("name", help="App name")
    app_dev = app_sub.add_parser(
        "dev",
        help="Toggle dev mode (no-store UI serving + live reload on file change)",
        # No flag abbreviations: --confirm-out-of-install-root is the
        # operator's out-of-install attestation and the builtin agent deny
        # rule matches its LITERAL text, so an accepted abbreviation
        # (`--confirm`, `--c`) would sail past the rule and let an agent
        # shell self-supply the attestation. Only the exact flag parses.
        allow_abbrev=False,
    )
    app_dev.add_argument("name", help="App name")
    app_dev.add_argument("--off", action="store_true", help="Turn dev mode off")
    app_dev.add_argument(
        "--confirm-out-of-install-root",
        action="store_true",
        help=(
            "Confirm enabling dev mode on a ui root that resolves outside the "
            "app's install directory (e.g. a ui/ symlinked to your source tree)"
        ),
    )
    app_startup = app_sub.add_parser(
        "startup",
        help="Approve an app's ui.startup module to run on every dashboard load",
        allow_abbrev=False,
    )
    app_startup.add_argument("name", help="App name")
    app_startup.add_argument("--revoke", action="store_true", help="Withdraw the approval")
    app_init = app_sub.add_parser(
        "init",
        help="Scaffold a new app",
        # Raw, so argparse does not wrap a URL at its hyphen.
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Extension points (contributes) and permissions in app.json:\n"
            "  https://github.com/kirodotdev/KiroCrew/blob/main/docs/app-kit/manifest-reference.md\n"
            "App Kit docs:\n"
            "  https://github.com/kirodotdev/KiroCrew/blob/main/docs/app-kit/README.md"
        ),
    )
    app_init.add_argument("name", help="App name (kebab-case)")
    app_init.add_argument("--dir", default=".", help="Output directory (default: current)")
    app_init.add_argument("--backend", action="store_true", help="Include backend stub")
    app_init.add_argument("--ui", action="store_true", help="Include UI frontend (ESM + Vite)")
    app_init.add_argument("--cron", action="store_true", help="Include sample cron job")


def register_acceptance_check_parser(sub: _Commands) -> None:
    check_parser = cli_help.add_command(sub, "acceptance-check")
    check_parser.add_argument(
        "--json", action="store_true", required=True, help="Print the report as one JSON object"
    )
    check_parser.add_argument("check", help="Name of the edition's check")
    check_parser.add_argument("ref", help="The item the check is about")
