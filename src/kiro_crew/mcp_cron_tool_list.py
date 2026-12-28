"""The tool catalogue the cron MCP server returns for ``tools/list``, and the server's declaration.

One definition per cron tool: its name, description and input schema, with the
display titles :mod:`kiro_crew.mcp_tool_titles` adds; and :data:`SERVER`, what
``initialize`` says about the server.

Nothing here imports a tool handler: an agent engine holds a session's first prompt
until every MCP server has listed its tools, so this is all the server loads before it
answers (``kiro_crew.mcp_shared_listing``).

Served through :mod:`kiro_crew.mcp_cron`, which callers and tests import and
patch; this module never imports it.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.cron_service.model import (
    _ALERT_AFTER_DEFAULT,
    _AUTO_PAUSE_MAX,
    _AUTO_PAUSE_THRESHOLD,
)
from kiro_crew.mcp_instructions import CRON as _INSTRUCTIONS
from kiro_crew.mcp_shared_listing import StdioServer
from kiro_crew.mcp_tool_titles import with_titles
from kiro_crew.validation_parts.input_bounds import MAX_CRON_MESSAGE

# ``auto_pause_after_failures`` description for the ``cron_add`` and ``cron_update``
# tools. The cap and the default come from the cron model so the copy cannot drift.
_AUTO_PAUSE_AFTER_DESCRIPTION = (
    "Consecutive failed runs before this job auto-pauses "
    f"(0..{_AUTO_PAUSE_MAX}, default {_AUTO_PAUSE_THRESHOLD}; 0 = never auto-pause). "
    f"With 0 or a limit above {_AUTO_PAUSE_THRESHOLD}, retries from the "
    f"{_AUTO_PAUSE_THRESHOLD}th consecutive failure start 5 minutes apart and double "
    "after each further failure, up to one hour apart."
)
_ALERT_AFTER_DESCRIPTION = (
    "Send the failure message only after this many consecutive failed runs "
    f"(1..{_AUTO_PAUSE_MAX}, default {_ALERT_AFTER_DEFAULT}). The dashboard bell still "
    "records every failure; policy denials and the run that auto-pauses the job "
    "always alert."
)


#: Sends "come back to this chat" to the tool that does it. Only for a dashboard chat:
#: a channel conversation's job already posts there.
_WAKE_THIS_CHAT_HINT = (
    "In a dashboard chat, to wake yourself, or remind or message the user here later ('wake "
    "yourself', 'remind me here', 'check back in this chat in 10 minutes'), use the `schedule` "
    "tool of kirocrew-core if you have it, not this one: it starts your next turn in this chat. "
    "An agent job's results go to the bell or its own tab, not to this chat. "
)


def _wake_this_chat_hint() -> str:
    """The hint while this host lists the ``schedule`` tool, else nothing. Reads the config."""
    from kiro_crew.mcp_tools.catalog import automation

    return _WAKE_THIS_CHAT_HINT if automation.advertised() else ""


def _list_tools() -> list[dict[str, Any]]:
    """Return MCP tool definitions."""
    tools = _tool_catalog(_wake_this_chat_hint())
    _offer_host_sign_in_wait(tools)
    return with_titles("kirocrew-cron", tools)


def _list_tool_names() -> list[str]:
    """Tool NAMES only, the ones ``_list_tools`` lists, in the same order.

    For callers on the gateway's event loop (``api_cron_tools`` validating a name,
    ``mcp_discovery_managed._managed_tools_in_process``): it skips the host sign-in
    probe ``_offer_host_sign_in_wait`` runs and the config read of
    ``_wake_this_chat_hint``, which add only a property and a sentence.
    """
    return [tool["name"] for tool in _tool_catalog()]


def _tool_catalog(wake_hint: str = "") -> list[dict[str, Any]]:
    """The tool definitions before the host sign-in property and titles are added.

    *wake_hint* is a sentence for ``cron_add``'s description.
    """
    from kiro_crew.cron_service.approval_modes import SCHEMA_VALUES as _APPROVAL_MODE_VALUES

    tools: list[dict[str, Any]] = [
        {
            "name": "cron_list",
            "description": (
                "List scheduled cron jobs. By default returns a compact "
                "summary per job (id, name, status, schedule, next-run, "
                "kind, agent, channel, last-status, last-error/result "
                "preview, message preview) — sized to stay well under "
                "context budget even for large registries (50+ jobs). Set "
                "verbose=true for the full output (full message body and "
                'full last_error/last_result). Pass ids=["<job_id>", ...] '
                "to fetch full bodies for only those jobs (drill-in "
                "pattern after a compact list). ids takes precedence over "
                "verbose. SCOPED TO THE CALLING SESSION: only jobs this "
                "session owns are listed, so an empty result means none are "
                "owned HERE, not that none are scheduled. Jobs owned by "
                "another session, or created without one (the CLI, the "
                "onboarding importer), are managed with `kirocrew cron list` "
                "or on the dashboard Schedule page."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "verbose": {
                        "type": "boolean",
                        "description": "If true, return full per-job bodies "
                        "(legacy shape). Default false (compact summary).",
                    },
                    "ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional list of job IDs. When set, "
                        "returns full bodies for matching jobs only.",
                    },
                    "json": {
                        "type": "boolean",
                        "description": "If true, return a JSON document instead "
                        "of text: one record per owned job with its mode, "
                        "schedule, context settings, prompt, Schedule-page "
                        "folder ({id, name}, or null when ungrouped), and folded "
                        "run-history counts (runs, failures, distinct results, "
                        "runs that found nothing to do). Takes precedence over "
                        "verbose and over ids' implied verbose, because it "
                        "serves a program rather than a reader. Run history is "
                        "read through the gateway, which is the only reader "
                        "that can see it; when that read cannot happen, "
                        "history_available is false and each UNFETCHED job's "
                        "history is null rather than an empty tally, so a job "
                        "whose history is unknown is never mistaken for an idle "
                        "one. A partial read keeps the history it did fetch.",
                    },
                },
            },
        },
        {
            "name": "cron_add",
            "description": (
                "Add a scheduled cron job. Use when the user says 'every', "
                "'daily', 'weekly', 'remind me', 'check regularly', or "
                f"'schedule'. {wake_hint}"
                "Requires name + message, plus one of: every "
                "(seconds), cron_expr, at (unix timestamp), delay (seconds "
                "from now), or at_time (human string like '5pm', "
                "'tomorrow 9am', 'in 2 hours'). For 'remind me to X', set "
                "notify_only=true: the message reaches the user as written and "
                "no agent turn or tool runs. Without it, message is a prompt an "
                "agent acts on at each run. A Bot's scheduled agent turn "
                "runs on its worker, cannot message other sessions, and comes "
                "back to the Bot's chat as a worker report; to hand work to "
                "another session at a time, have the turn report back and send "
                "the message from the Bot's own chat when the report arrives. "
                # Codex shows no field text for a tool this size, so the rules a
                # model cannot guess are here as well as in the fields.
                # The function's name stands in angle brackets: written as
                # `file.py:function`, a small model scheduled a function named "function".
                "script='~/.kiro/crew/crons/<file>.py:<function name>' runs that "
                "Python function with no LLM: it takes one argument, ctx, reads "
                "ctx.message and delivers with ctx.notify(text). "
                "cron_expr, at_time and skip_dates are read in "
                "timezone: an IANA name ('America/New_York') or 'local' (the "
                "computer's own); omitted, the global config timezone, then 'local'. "
                "timeout bounds a script/command subprocess (default 30s/300s, max "
                "3600); timeout_secs bounds the whole run (default 1800, max 86400)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Job name"},
                    "message": {
                        "type": "string",
                        "maxLength": MAX_CRON_MESSAGE,
                        "description": (
                            f"Message to send to agent. HARD LIMIT: {MAX_CRON_MESSAGE} characters."
                        ),
                    },
                    "notify_only": {
                        "type": "boolean",
                        "description": "A reminder: each run delivers message to the user "
                        "as written (dashboard bell, plus the job's channel) and starts no "
                        "agent turn, so no tool runs (default false). Not with "
                        "command/script/silent.",
                    },
                    "every": {
                        "type": "integer",
                        "description": "Interval in seconds (min 60)",
                    },
                    "cron_expr": {
                        "type": "string",
                        "description": "Standard 5-field cron expression: "
                        '"min hour dom month dow" where dow: 0=Sun,1=Mon..6=Sat '
                        '(e.g. "0 9 * * 1-5" for weekdays at 9AM, '
                        '"30 15 * * 2,4" for Tue/Thu at 3:30PM), evaluated in '
                        "the job's timezone (default: the global config "
                        "timezone, then 'local')",
                    },
                    "at": {
                        "type": "number",
                        "description": "Unix timestamp for one-shot job (auto-deletes after)",
                    },
                    "delay": {
                        "type": "number",
                        "description": "Seconds from now for one-shot job (e.g. 120 for 2 minutes). "
                        "Converted to 'at' internally. Prefer this over 'at'.",
                    },
                    "at_time": {
                        "type": "string",
                        "description": "Human time string for one-shot job, parsed server-side. "
                        "Examples: '5pm', '17:00', 'tomorrow 9:30am', 'in 2 hours', "
                        "'in 3 days', '2026-03-28 14:00'. A clock time, and a relative "
                        "day or week count, is read in 'timezone' when given, "
                        "else the global config timezone, then 'local'. An ISO 8601 "
                        "time with its own zone ('2026-03-28T14:00:00Z', "
                        "'2026-03-28T14:00+02:00') names an instant and ignores 'timezone'. "
                        "Prefer this over 'at' for absolute times.",
                    },
                    "channel": {
                        "type": "string",
                        "description": "Slack channel ID to post results to (e.g. 'C0AP3QR7Z4M'). "
                        "If omitted, a job scheduled from Slack posts in the originating "
                        "thread/DM, and an agent job scheduled from another chat channel "
                        "posts in that conversation. A job scheduled from a dashboard chat "
                        "(not a Bot's) posts nothing in that chat but a script's Done/Report "
                        "message: an agent job's results go to the dashboard bell and, by "
                        "default, its own chat tab, a command's output to the bell. An agent "
                        "run can still write in that chat with send_message(session='origin').",
                    },
                    "thread_ts": {
                        "type": "string",
                        "description": "Slack thread timestamp to reply in. "
                        "Use with channel to post results as a thread reply instead of a new message. "
                        "When omitted and the cron is scheduled from inside a Slack thread in the "
                        "same channel it posts to, it DEFAULTS to the caller's own thread. "
                        "Pass an empty string to opt out and deliver at the channel top level.",
                    },
                    "agent": {
                        "type": "string",
                        "description": "Agent name for this job (e.g. 'customer360-code-agent'). "
                        "Empty or omitted uses agent.default_agent, or the kirocrew "
                        "agent when that is unset or not eligible (e.g. a default "
                        "that restricts subagents).",
                    },
                    "member_id": {
                        "type": "string",
                        "description": "Bot responsible for this schedule. Uses that "
                        "member's memory. Omit to inherit the creating conversation's "
                        "member; ordinary conversations retain global V1 memory.",
                    },
                    "silent": {
                        "type": "boolean",
                        "description": "When true, suppress automatic message delivery. "
                        "The agent controls when to notify via send_message.",
                    },
                    "approval_mode": {
                        "type": "string",
                        "enum": list(_APPROVAL_MODE_VALUES),
                        "description": "Tool approval mode. 'normal' (or empty): "
                        "default approval. 'trust_reads' and 'trust' ('auto') are "
                        "refused here (owner-only, Schedule page); "
                        "'approve_for_me' is never for a job.",
                    },
                    "model": {
                        "type": "string",
                        "description": "Model override for this job (canonical key or provider id, "
                        "e.g. 'sonnet', 'opus'). Empty or omitted inherits from the agent config "
                        "or global default. Applies when the job's session is created; a running "
                        "persistent session keeps its current model until it is reset.",
                    },
                    "skip_dates": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": 'ISO dates to skip (e.g. ["2026-04-06", "2026-12-25"]). '
                        "Job silently does not fire on these dates. Evaluated in job's timezone.",
                    },
                    "timezone": {
                        "type": "string",
                        "description": "IANA timezone for cron expression evaluation, an at_time "
                        "clock time, and skip_dates (e.g. 'America/New_York'), or 'local' to follow "
                        "the time zone of the computer Kiro Crew runs on, wherever it travels. Cron "
                        "hour/minute fields and an at_time such as '9am' are interpreted in this "
                        "timezone. Falls back to the global config timezone, then to 'local'.",
                    },
                    "folder": {
                        "type": "string",
                        "description": "Schedule-page folder to file this job in, by name or "
                        "id (e.g. 'Veille'). A missing name is created. Empty or omitted "
                        "leaves the job ungrouped.",
                    },
                    "chat_folder_id": {
                        "type": "string",
                        "description": "Files this job's chat in the sidebar chat folder "
                        "with this id (from chat_folder_tree). Persistent or new_chat_per_run "
                        "agent jobs only. Not `folder`. Empty or omitted: not filed.",
                    },
                    "persistent_session": {
                        "type": "boolean",
                        "description": "Whether this cron reuses one agent session across "
                        "runs (True, default) or opens a fresh session per run (False). "
                        "Either way the session is the job's own, not the chat that "
                        "scheduled it. "
                        "Set False for polling/scanner jobs with no conversational state — "
                        "avoids unbounded context growth. Set True (or omit) for "
                        "jobs that should remember their own prior runs.",
                    },
                    "new_chat_per_run": {
                        "type": "boolean",
                        "description": "When true, every run opens its own dashboard chat "
                        "tab on its own fresh session, so the user can review that run and "
                        "reply to it alone (default false). Implies persistent_session false "
                        "when that is omitted. Agent crons only; hide_in_chat still wins. "
                        "Use it only for infrequent jobs: every run keeps a tab, so the "
                        "schedule must leave at least 24 hours between runs or it is refused.",
                    },
                    "on_tab_close": {
                        "type": "string",
                        "enum": ["resume", "fresh"],
                        "description": "What the job's chat tab shows when a run reopens it "
                        "after the user closed it: 'resume' (default) brings its history back; "
                        "'fresh' reopens the tab empty and lists the messages it hid in History "
                        "as a chat of their own. The agent's memory of earlier runs is unchanged. "
                        "Applies to the job's own tab (a persistent job).",
                    },
                    "minimal_context": {
                        "type": "boolean",
                        "description": "When true, skip memory, lessons, skills, and "
                        "thread history injection — only date/time and agent identity "
                        "are included (~200 tokens vs ~30-55k). Also caps last_result "
                        "to 2000 chars. Use for simple polling/checker jobs.",
                    },
                    "hide_in_chat": {
                        "type": "boolean",
                        "description": "When true, this cron's runs do NOT appear as a chat "
                        "session in the dashboard active-session list (default false). Set true "
                        "for fire-and-forget jobs (digests, cleanups, polling) so they stay out "
                        "of the Chats sidebar — the result still goes to Slack/dashboard "
                        "notification and the History tab. Only applies to agent crons "
                        "(LLM jobs with a message); script/command crons never create a slot.",
                    },
                    "strict_schedule": {
                        "type": "boolean",
                        "description": "When true, fire exactly on schedule with no jitter. "
                        "Default false — jobs get random delay (0-5min hourly, 0-59min daily) "
                        "to spread load.",
                    },
                    "script": {
                        "type": "string",
                        "description": "Python callable path for code-based cron execution "
                        "(bypasses LLM entirely). Format: "
                        "'~/.kiro/crew/crons/file.py:function'. Scripts must be under "
                        "~/.kiro/crew/crons/. Function receives a "
                        "ScriptContext and can raise Skip() to retry or Done() to "
                        "remove the job. Use ctx.notify() to deliver messages, and "
                        "ctx.open_session() / ctx.send_to_session() / "
                        "ctx.set_session_mode() to open, seed and set the approval "
                        "mode (trust or trust_reads) of a dashboard session (never "
                        "shell out to 'kirocrew token'; the sandboxed child is "
                        "refused). ctx.send_to_session() and ctx.set_session_mode() "
                        "reach only sessions this cron created: a session another "
                        "creator made, the chat that armed the job included, is "
                        "refused with not_creator, and ctx.set_session_mode() "
                        "refuses a closed session as unknown slot. "
                        "ctx.send_to_session() on a name no session uses yet "
                        "opens a new session for this cron. A Bot's cron is refused "
                        "these three calls with member_scope_denied; "
                        'ctx.notify(text, session="origin") instead starts or queues '
                        "a turn in the chat that owns the job if that chat is reachable. "
                        "When set, 'message' is passed to the script as ctx.message "
                        "(used for arguments) rather than being sent to an LLM.",
                    },
                    "command": {
                        "type": "string",
                        "description": "Shell command, no LLM; exclusive with 'script'. "
                        "'message' is neither sent to an LLM nor passed to the command. "
                        "Clean stdout: bell + launch channel_type/target_id, not a chat; "
                        "else Slack --channel too, if its cron profile allows; silent: none.",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "Script/command subprocess timeout in "
                        "seconds (0..3600; 0 = defaults: 30s script, 300s "
                        "command). Raise timeout_secs with it.",
                    },
                    "timeout_secs": {
                        "type": "integer",
                        "description": "Per-wake execution budget in seconds "
                        "(1..86400; the asyncio deadline for one run of this "
                        "job, default 1800). Distinct from 'timeout', which "
                        "bounds only script/command subprocesses. Raise it for "
                        "agents whose single wake legitimately outgrows 30 min.",
                    },
                    "auto_pause_after_failures": {
                        "type": "integer",
                        "description": _AUTO_PAUSE_AFTER_DESCRIPTION,
                    },
                    "alert_after_failures": {
                        "type": "integer",
                        "description": _ALERT_AFTER_DESCRIPTION,
                    },
                },
                "required": ["name"],
            },
        },
        {
            "name": "cron_update",
            "description": "Update an existing cron job's name, message, schedule, agent, or channel.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "Job ID to update"},
                    "name": {"type": "string", "description": "New job name"},
                    "message": {
                        "type": "string",
                        "maxLength": MAX_CRON_MESSAGE,
                        "description": f"New message. HARD LIMIT: {MAX_CRON_MESSAGE} characters.",
                    },
                    "cron_expr": {"type": "string", "description": "New cron expression"},
                    "every": {"type": "integer", "description": "New interval in seconds (min 60)"},
                    "timeout": {
                        "type": "integer",
                        "description": "Script/command subprocess timeout in "
                        "seconds (0..3600; 0 = defaults: 30s script, 300s "
                        "command).",
                    },
                    "timeout_secs": {
                        "type": "integer",
                        "description": "Per-wake budget in seconds for one whole run "
                        "(1..86400, default 1800); 'timeout' bounds only the "
                        "script/command subprocess.",
                    },
                    "auto_pause_after_failures": {
                        "type": "integer",
                        "description": _AUTO_PAUSE_AFTER_DESCRIPTION,
                    },
                    "alert_after_failures": {
                        "type": "integer",
                        "description": _ALERT_AFTER_DESCRIPTION,
                    },
                    "agent": {"type": "string", "description": "New agent name"},
                    "channel": {"type": "string", "description": "New channel ID"},
                    "folder": {
                        "type": "string",
                        "description": "Move the job to this Schedule-page folder, by name "
                        "or id. A missing name is created. Empty string moves the job out "
                        "of its folder (ungrouped).",
                    },
                    "chat_folder_id": {
                        "type": "string",
                        "description": "Files this job's chat in the sidebar chat folder "
                        "with this id (from chat_folder_tree); a persistent job's chat moves too. "
                        "Persistent or new_chat_per_run agent jobs only. Not `folder`. "
                        "Empty string: not filed.",
                    },
                    "thread_ts": {
                        "type": "string",
                        "description": "New thread timestamp to reply in.",
                    },
                    "approval_mode": {
                        "type": "string",
                        "enum": list(_APPROVAL_MODE_VALUES),
                        "description": "New tool approval mode. 'normal' (or '') turns "
                        "a grant off; grants are owner-only (Schedule page).",
                    },
                    "silent": {"type": "boolean", "description": "Whether the job runs silently"},
                    "skip_dates": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "ISO dates to skip. Replaces existing list. To empty "
                        "it, pass clear_skip_dates: true instead of an empty list.",
                    },
                    "clear_skip_dates": {
                        "type": "boolean",
                        "description": "true removes every skip date, so the job fires on "
                        "all its scheduled days again. Use it rather than skip_dates: [], "
                        "which some clients drop before it reaches the server. Refused "
                        "beside a non-empty skip_dates.",
                    },
                    "timezone": {
                        "type": "string",
                        "description": "IANA timezone (or 'local', the computer's) for the "
                        "cron expression and skip_dates; a job with none uses the global config "
                        "timezone, then 'local'.",
                    },
                    "strict_schedule": {
                        "type": "boolean",
                        "description": "When true, fire exactly on schedule with no jitter.",
                    },
                    "persistent_session": {
                        "type": "boolean",
                        "description": "Whether this cron reuses one agent session across runs.",
                    },
                    "new_chat_per_run": {
                        "type": "boolean",
                        "description": "When true, every run opens its own chat tab on its "
                        "own fresh session. Turning it on implies persistent_session false "
                        "when that is omitted; persistent_session true turns it off. "
                        "Use it only for infrequent jobs: every run keeps a tab, so the "
                        "schedule must leave at least 24 hours between runs or it is refused.",
                    },
                    "on_tab_close": {
                        "type": "string",
                        "enum": ["resume", "fresh"],
                        "description": "What the job's chat tab shows when a run reopens it "
                        "after the user closed it: 'resume' (default) brings its history back; "
                        "'fresh' reopens the tab empty and lists the messages it hid in History "
                        "as a chat of their own. The agent's memory of earlier runs is unchanged. "
                        "Applies to the job's own tab (a persistent job).",
                    },
                    "minimal_context": {
                        "type": "boolean",
                        "description": "When true, skip memory/lessons/skills/history "
                        "injection. Only date/time + agent identity are included.",
                    },
                    "hide_in_chat": {
                        "type": "boolean",
                        "description": "When true, runs stay out of the dashboard's Chats "
                        "sidebar (results still reach Slack/bell and History): for "
                        "fire-and-forget jobs.",
                    },
                    "model": {
                        "type": "string",
                        "description": "Model override for this job (canonical key or provider id). "
                        "Empty string clears the override (inherits from agent/global). Applies "
                        "when the job's session is created; a running persistent session keeps "
                        "its current model until it is reset.",
                    },
                },
                "required": ["job_id"],
            },
        },
        {
            "name": "cron_remove",
            "description": "Remove a cron job by ID",
            "inputSchema": {
                "type": "object",
                "properties": {"job_id": {"type": "string", "description": "Job ID"}},
                "required": ["job_id"],
            },
        },
        {
            "name": "cron_remove_all",
            "description": "Remove all cron jobs owned by this session (other "
            "sessions' jobs are untouched; use `kirocrew cron` for those)",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "cron_pause",
            "description": "Pause a cron job",
            "inputSchema": {
                "type": "object",
                "properties": {"job_id": {"type": "string", "description": "Job ID"}},
                "required": ["job_id"],
            },
        },
        {
            "name": "cron_resume",
            "description": "Resume a paused cron job",
            "inputSchema": {
                "type": "object",
                "properties": {"job_id": {"type": "string", "description": "Job ID"}},
                "required": ["job_id"],
            },
        },
        {
            "name": "cron_trigger",
            "description": "Trigger immediate execution of a cron job regardless of its schedule",
            "inputSchema": {
                "type": "object",
                "properties": {"job_id": {"type": "string", "description": "Job ID to trigger"}},
                "required": ["job_id"],
            },
        },
        {
            "name": "cron_secret_request",
            "description": (
                "Request vault secrets for a SCRIPT cron job you own. "
                "This does NOT grant anything: it records a PENDING request "
                "(env-var name -> vault secret name, pinned to the job's "
                "current code) that the operator must approve in the dashboard "
                "(Schedule > job > Secrets) before the values are injected "
                "into the job's subprocess env at fire time. Tell the user to "
                "approve it. Secrets must already exist in the vault "
                "(Settings > Secrets). To withdraw a pending request, pass "
                "withdraw: true with no 'secrets'."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "Job ID to request secrets for"},
                    "secrets": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                        "description": (
                            "Mapping of env-var name (e.g. 'MY_SANDBOX_TOKEN', "
                            "[A-Z][A-Z0-9_]*) to the vault secret name to "
                            "inject under it. Required unless withdraw is true. "
                            "An empty object also withdraws the pending request, "
                            "but some clients drop it before it reaches the "
                            "server, so use withdraw for that."
                        ),
                    },
                    "withdraw": {
                        "type": "boolean",
                        "description": (
                            "true withdraws this job's pending secret request. "
                            "Pass it without 'secrets'; it is refused beside a "
                            "non-empty mapping."
                        ),
                    },
                },
                "required": ["job_id"],
            },
        },
    ]
    return tools


#: The job field an agent sets when a job needs none of the host's own sign-in.
_HOST_SIGN_IN_WAIT_PROPERTY: dict[str, Any] = {
    "type": "boolean",
    "description": (
        "Agent jobs only. Whether a scheduled run waits while this computer's own "
        "sign-in (the one its edition's tools use) has expired. Default true: the "
        "run waits and its owner is told how to sign in again. Set false when the "
        "job calls no tool that needs that sign-in (it only reads the web, writes "
        "files, or uses tools that sign in on their own); the run then starts "
        "whatever the sign-in says, and a tool that needs it fails inside the run. "
        "A run held for the sign-in names this field in its notice; set it false "
        "with cron_update when the job does not need the sign-in."
    ),
}


def _offer_host_sign_in_wait(tools: list[dict[str, Any]]) -> None:
    """Add ``wait_for_host_sign_in`` to cron_add and cron_update on an edition that has a host sign-in.

    The public edition has none (``preflight.has_host_sign_in``), so its agents never see it.
    """
    from kiro_crew.preflight import has_host_sign_in

    if not has_host_sign_in():
        return
    for tool in tools:
        if tool.get("name") in ("cron_add", "cron_update"):
            tool["inputSchema"]["properties"]["wait_for_host_sign_in"] = dict(
                _HOST_SIGN_IN_WAIT_PROPERTY
            )


def _redeem_pickup() -> None:
    """Redeem an enforced harness's one-time pickup, when this process carries one.

    As ``kirocrew-core`` does (``mcp_core_tool_list._redeem_pickup``): such a harness
    withholds the gateway secret, so without it every cron tool is refused, and the
    listing already reads this session's tool policy from the gateway.
    """
    from kiro_crew.agent_ipc_client import redeem_server_pickup

    redeem_server_pickup()


#: The server as ``initialize`` describes it. ``kiro_crew.mcp_cron.run_mcp_server``
#: passes the loop these same values, so the answers written before the handlers load
#: and the ones the loop writes after cannot differ.
SERVER = StdioServer(
    name="kirocrew-cron",
    version="1.0.0",
    list_tools=_list_tools,
    advertise_caller_identity=True,
    error_prefix_is_error=True,
    instructions=_INSTRUCTIONS,
    # One backend serves every session: each call runs off the tool thread.
    offload_calls=True,
    before_first_request=_redeem_pickup,
)
