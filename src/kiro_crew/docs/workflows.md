# Dynamic workflows

A dynamic workflow turns a goal into a multi-phase run you can watch, restart in
part, and save for reuse. Ask for one in plain language and the agent authors the
orchestration script itself, then runs it in the background — you get a run id
immediately and the result arrives back in the chat when it finishes.

Reach for a workflow instead of a plain sub-agent fan-out when the work has
distinct phases, when you want to see it progress, or when you expect to re-run
part of it after changing your mind about one step.

## Starting one

Say what you want. "Use a workflow to compare these three approaches and
recommend one" is enough — the agent passes your goal as the intent, and the
authoring and launching happen in one step. You do not write the script.

Two watching surfaces show a live run:

- The chat side panel's **Workflows** tab, next to Changes and Subagents.
- **Customize → Workflows**, which is the saved library rather than the
  live view: it creates, edits, and runs reusable workflows.

A run streams to the panel while it executes and injects its result into the
chat on completion, so you do not have to poll it yourself.

A workflow's agent steps run with automatic approval in every approval mode,
Normal and Reads included. The deny rules, any governance policy, the step
agent's own guards and the OS sandbox still apply to each call a step makes,
and a call that needs a person's yes, such as the first use of an AWS account
and role, is refused unless your chat's mode answers it, since a step has nobody
to ask. The steps of a run your chat started follow that chat's mode, as its
sub-agents do ([What Trust and YOLO ask](security-model.md#what-trust-and-yolo-ask)):

- **YOLO**, for that chat or the whole gateway, lets through the first use of an
  AWS account and role, a call under a limit your Bot asks you about first, and a
  command that a denied-command rule you turned on refuses.
- **Trust** lets through the first use of an AWS account and role. A denied command
  or a call under such a limit passes only when you already allowed that kind in that
  chat; if not, the call is refused and the step goes on without it.
- A rule held for you always refuses in a step.

A run that a teammate's or a messaging channel's turn started follows neither mode,
and nor does a chat's run that you start again after Kiro Crew restarts. A run a scheduled
job started follows that job: on Trust it goes as a chat's run on Trust does, also after
the job's own turn ended, and changing the job's mode reaches it at its next step. A run
from **Customize → Workflows** takes YOLO only when it is on for the whole gateway. In
every mode a cloud
command that cannot be undone runs without asking and is recorded in the security log
([Cloud commands that ask once](blocked-commands.md#cloud-commands-that-ask-once)).

In a dashboard chat on Normal or Reads, a workflow the agent starts asks first, as a
sub-agent does, and so does one that a sub-agent of that chat starts when the sub-agent's
own commands ask. When the gateway's approval mode is
`interactive` or `reads` (`kirocrew gateway --approval`, else `agent.approval_mode`),
so does one the agent starts anywhere else: a scheduled job, a messaging channel, a
step of a running workflow. Under the default `auto` those three do not ask, and nor do
a channel's sub-agents, the sub-agents a job's own work starts, a chat on Approve for me or one whose
`hooks.auto_approve_tools` is `*`. A sub-agent you open from a job's tab asks when its
own commands ask, and so does a job's sub-agent that was still queued when the gateway
restarted.
Asking covers `workflow_run` with a script, a
request or a saved workflow, and `workflow_rerun_subtree`. The start goes ahead
without asking under YOLO, from a chat you trust, from a cron job set to `auto` (or a
job a Bot on Trust made), or with `hooks.auto_approve_subagent_spawn` on. On Telegram, Discord, Webex and
Teams, a workflow another person's message asked for gets none of these, and
neither YOLO nor Trust answers its card, as for a sub-agent they start.
Otherwise one approval card shows
what would run (the script or request, the `/workflow` command of a saved one, or
the run to rerun, then any arguments the agent passed) where that chat's cards
show; on Telegram and Discord it asks "Approve workflow start?". As on a sub-agent's card, it shows at most the first 80 characters of that
text and says how many it leaves out. On the dashboard you can open the whole
text on the card, up to 32,000 characters, the arguments included. For a saved workflow
or a rerun it opens the script that would run, and if that script changes while the card waits,
your yes starts nothing and the agent is told to ask again. A card in your Slack DM shows the text up
to Slack's own limit. A step of a running workflow asks in the chat that started the
run, and goes ahead without asking if that chat is on Trust or YOLO. Approve
and it runs; its steps then run with automatic approval as above. Deny it, or let
the card expire as a sub-agent's card does, and the workflow does not start. If the
agent's call ends first, the card is taken down and nothing starts. With nowhere to
show the card, it does not start either. With 64 workflow starts already waiting
on their cards, a new one that needs a card does not start and the agent is told to
try again once some are answered. A
workflow you start yourself, from the dashboard, the Run button or `/workflow`,
never asks.

## Where each step runs

On the KAS backend, with `agent.session_sharing` on (the default), each agent
step of a run you started from a chat runs as a session on that chat's own KAS
process, as the chat's sub-agents do, instead of starting a process of its own.
The steps reuse the chat's MCP servers and start only their own Kiro Crew
servers, so even an empty step starts in seconds.

- **Where it works**: a step given no `cwd` works in the chat's folder, so steps
  running at the same time share that folder.
- **Who still gets a process of its own**: a step with an `effort`, a `backend` or
  a `session=` name, a step whose agent is a crew or has a configured reasoning effort, a step
  with a `cwd` other than the chat's folder, a crew member's run, a run that is
  not persistent, every step past 8 on one chat's process, and every step of a
  run whose chat is not on KAS or whose process cannot host sub-agents (see
  [Sub-agents on a KAS chat's process](subagents.md#sub-agents-on-a-kas-chats-process)).
- **Off switch**: `agent.session_sharing: false` gives every step a process of its
  own.

## Watching and steering a run

| Ask for | What you get |
|---|---|
| The live status | Whether the run is running, finished, failed, or cancelled, plus how many agents and events it has produced |
| The full result | Every phase, each agent's outcome, the logs, and the final return value |
| Recent runs | The newest runs first, with their status |
| Cancel | The run stops |

A run that ended without a usable return value still reports the agent payloads
that did complete, plus a per-agent failure reason for each one that did not — so
a partial failure is diagnosable rather than a bare error.

## Restarting part of a run

This is the reason to prefer a workflow over a one-shot fan-out. A restart
replays the unchanged prefix from cache and re-executes only from the step you
name: agent calls before that point reuse the prior run's results without
spending a model call, and calls from that point on run fresh. Restarting from
the very beginning re-runs everything.

Each restart produces a new run id, so the original run's record is preserved
rather than overwritten.

## Saving one for reuse

A workflow saved to the library can be run again by name instead of re-authored
from intent. Ask what is already saved before describing a new workflow — an
existing one that fits skips the authoring step entirely.

In dashboard chat, `/workflow` lists the saved workflows, and `/workflow <name> [input]`
runs one by the name the list shows, passing the rest of the line as
its input. The run starts at once and its result appears in the chat when it
finishes. Typing `/workflow ` in the chat box also opens a menu of the saved
workflows; picking one fills in `/workflow <name> ` for you to add the input
and send.

Kiro Crew also ships built-in workflows, listed with the saved ones. They are
read-only: you can run one by name but not change or remove it, and no saved
workflow can take its name. To change one, save a copy under a new name.
`/workflow ci-red-triage <pr> [repo folder] [base branch]` is the first: it
reads a pull request's red CI checks, sorts each into PR, main, flake, infra
or timeout, and names the next step for each. Its steps are told only to
read, never to edit, push, rerun or comment. That is an instruction, not a
limit: they have the normal agent tools and sandbox, and run with automatic
approval like every workflow's agent steps ([Starting one](#starting-one)).

## What comes back

Credentials, inside URLs too, are stripped from every workflow
response before it reaches you, including from mapping *keys* and not only
values — agent output is parsed into these structures, so a credential can arrive
as a key.

## Private member memory

Start a workflow from the member's chat to keep its workers in that member's
memory. Saved workflows and restarted steps keep the same memory boundary.
Changing a worker's role does not switch its memory. Other members cannot read
or control that run through their tools.

If the member's memory is missing, damaged or archived, the run stops rather
than switching to Global memory. Restore the member's memory before retrying.

## Who can start one

You, from a chat or the dashboard. The workflow routes refuse an app, and every cron
job or subagent the app owns. A script cron an app registered that calls
`/api/workflows/run` gets `403 dashboard_user_required`, with an error that says an
app-owned caller cannot use the workflow routes.

An app can run only the workflows it ships, as itself. It lists their ids in
`permissions.workflows` and starts them through `ctx.workflows`. The install trust
prompt lists those ids, and accepting it approves them. An id that a later update
adds waits for your approval on the app's page. Their steps run under the app's own limits and get none of
Kiro Crew's own tools. The app can read and cancel only the runs it started. See the
[App Kit API reference](https://github.com/kirodotdev/KiroCrew/blob/main/docs/app-kit/api-reference.md#workflows-ctxworkflows).

## Related docs

- [Subagents](subagents.md): parallel fan-out when the work needs no phases or restarts
- [Task runner](task-runner.md): autonomous multi-step execution from a spec file
- [Dashboard](dashboard.md): the chat side panel and the Customize tabs
