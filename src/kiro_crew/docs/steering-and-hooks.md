# Steering files, prompts and hooks

Three ways to change what an agent does without editing its agent spec:

- **Steering files** are markdown conventions the harness loads into a session
  before you type anything. Standing rules.
- **Chat lifecycle hooks** are shell commands that fire on an event — a session
  starting, a prompt arriving, a tool about to run. Automation.
- **Saved prompts** are reusable message bodies you call up by name. Shortcuts.

All three live under Customize in the dashboard, on the **Steering
files**, **Hooks** and **Prompts** tabs. Hooks also have their own page at
`/hooks`.

## Steering files

A steering file is a plain markdown document. The harness reads it at session
start and the agent treats its contents as instructions, so it is where project
conventions and personal working rules belong — the things you would otherwise
retype every conversation.

### Where they live

| Scope | Location | Loaded for |
|---|---|---|
| Global (`user`) | `~/.kiro/steering/**/*.md` | sessions on KAS; default-agent sessions on Claude Code, Codex, OpenCode, Pi and Antigravity |
| Workspace (`workspace`) | `<project>/.kiro/steering/**/*.md` | sessions on those backends whose project directory is that project |

KAS loads these roots natively (a saved `kiro` backend choice runs on KAS). On
Claude Code, Codex, OpenCode, Pi and Antigravity, the gateway loads them for
the Kiro Crew default agent when project context is included. Custom agents on
those backends, and every session on Copilot, Goose, DeepSeek, Strands and
MiMo Code, get neither root loaded whole: there a chat folder that lists a
steering directory under folder steering delivers it, sharing that section's
character cap. Two paths still reach a single file outside folder steering: a
Bot's member chats read both roots into their essential context on any
backend when project context is included and reads are allowed (a temporary
member chat skips both roots), and on Claude Code a workspace rule that
`CLAUDE.md` imports arrives with it.

Three different mechanisms put them there. kiro-cli loads both roots itself: the
global one for every session it starts, and the workspace one because the
session subprocess runs with the chat slot's project directory as its working
directory. On the `ACP_BACKENDS_CREW_LOADS_SPEC_STEERING` backends (Claude Code, Codex,
OpenCode, Pi and Antigravity), which do not read an agent
spec's `resources` array, the gateway loads them explicitly —
`steering_target_admissible` and `_load_steering_resources` in
`src/kiro_crew/context_assembly/agent_spec.py` anchor each `file://` entry the
way kiro-cli does: a relative glob such as the shipped
`file://.kiro/steering/**/*.md` at the chat's project (at `$HOME` when none is
bound), `~/` at `$HOME`, and an absolute path at its own glob-free prefix. They
add what kiro-cli inherits by default: the global root `~/.kiro/steering`
always (the host tree, which is the one folder steering skips as delivered),
and the project's steering root and `AGENTS.md` when a project is bound. Codex,
OpenCode and Pi read the project's `AGENTS.md` themselves from their
working directory, so there the gateway leaves that file out. On Claude Code it leaves it
out only when the project's `CLAUDE.md` or `.claude/CLAUDE.md` links to it or
directly imports it (`@AGENTS.md`), and the session loads the project's memory files,
which a project that owns its `.claude/settings.local.json` turns off. A rule
file that is directly in both `~/.kiro/steering` and `~/.claude/rules`, as the file
itself or as one link to it, reaches a Claude Code chat once: Claude Code loads it, and
the gateway leaves its copy out. When the gateway cannot be certain, the rule arrives
twice. That is so for a rule in a subfolder, one reached through a linked folder
(including `~/.claude/rules` as a link itself) or through two links, one that only your
`CLAUDE.md` links to or imports, a hard link or a second file with the same text, a rule
with `paths:`, settings with `claudeMdExcludes`, and while `CLAUDE_CONFIG_DIR` is set. A rule you link or edit while a chat runs
can arrive twice until that chat's next session. A hit is
admitted only when its resolved target stays under its entry's anchor, so a
project steering link to a file outside the project is not read. An entry that
cannot be globbed skips only itself. KAS reports its own steering load
(`native_steering`), so the gateway sends no `[Steering resources]` block
there; when the shipped resource glob is still kept is the next paragraph.

KAS loads both roots itself and honours `inclusion: manual` and `fileMatch`. So
on a KAS session the shipped `file://.kiro/steering/**/*.md` entry is not sent
when KAS already loads every file it names; otherwise those files would load on
every turn, and twice. When the workspace tree may hold `inclusion: auto` files,
Crew sends just those files, each by its own path, in the entry's place. The entry
itself is still sent when the tree holds a link or a folder Crew cannot read, or
when KAS might read those paths otherwise or not load them all in full, and a
rule in that tree can then arrive twice. The tree
is checked when the session starts, so such a file added during a session loads
from the next session (`src/kiro_crew/acp/kas_steering.py`).

A workspace file therefore needs a project bound to the chat slot. With no
resolvable project the Steering files tab offers only the global root, and
creating a workspace document is refused with `steering_workspace_unavailable`.

The listing is bounded: at most 500 files, 256 KiB per document. Within the
context Kiro Crew assembles, `_STEERING_CAP` bounds the folder steering section
with a fixed, window-independent allowance rather than a share of the budget
base: every document in it is an every-session rule, and on a harness that does
not load `.kiro/steering` itself that section is the only path the global and
project trees have to the model. Past the allowance the section still names
what it cut or left out. The `[Steering resources]` load on the backends above
is bounded too, at 64 documents and 65,000 characters, the member-essentials
limits: documents are kept whole in load order, one that does not fit is left
out, and a closing `[STEERING RESOURCES OMISSION: ...]` line, counted inside the
budget, names what was left out. The chat's Steering list marks a left-out file
as not included.

### What a document declares

Steering front matter is Kiro's format, not Kiro Crew's. Four fields matter:

- `inclusion` — one of `always`, `fileMatch`, `manual`, `auto`. Absent or
  misspelled reads as `always`.
- `fileMatchPattern` — a glob, meaningful only beside `inclusion: fileMatch`. A
  `fileMatch` document with no pattern is refused on save, because it could
  never match.
- `name` and `description` — what an on-demand index shows the model. Set them
  by editing the document; the tab does not write them.

```markdown
---
inclusion: always
name: api-conventions
description: How this service names endpoints and shapes errors
---

# API conventions

Endpoints are plural nouns. Errors carry a stable `code` field.
```

**On kiro-cli, Kiro Crew reports and edits the declaration; it does not decide
delivery from it.** The two loads Kiro Crew runs itself, folder steering and the
`ACP_BACKENDS_CREW_LOADS_SPEC_STEERING` backends' global-root load, apply one rule
(`every_session_body` in `src/kiro_crew/folder_steering.py`): a document
declaring `manual`, `auto` or `fileMatch` is withheld, and the front matter is
stripped from every document they deliver. What a mode causes on kiro-cli is the
harness's behaviour, it differs from the Kiro IDE, and it has changed between
releases — so this page does not restate a per-version measurement. The one row every measurement agrees on is `manual`:
there is no way to bring such a document into a turn over ACP. For the rest,
read the harness's own steering documentation rather than trusting a mode name to
mean what it sounds like.

So "always on" is the default, not a guarantee: a mode can withhold a document,
and the gateway's own CC-backend load reaches the workspace root only for a
chat bound to a project. Treat a
steering file as reliably reaching a session when it declares `always` (or
declares nothing) and lives in a root that session loads.

The Steering files tab reads, creates, edits and deletes these documents. The
inclusion mode is a segmented control in the editor, and the rewrite happens
server-side so your body text is preserved byte for byte. An entry that is a
symlink is listed and readable but never editable. A symlink that points
outside the folders the dashboard may read (for global steering, outside your
home folder) is listed as "linked, not shown": sessions can still load it, but
the dashboard never opens it or shows where it points. A workspace write must
echo the project it was listed under — a chat slot's project can move, and a
delete issued from a stale listing would otherwise unlink the same-named file in
a different project.

### Check what a chat receives

The Steering files tab lists what exists. To see what one chat gets, open that
chat's side panel, choose **+**, then **Context breakdown**. Its
**Steering in this chat** list has one row per global, project and folder
steering file. On Claude Code, Codex, OpenCode and Pi, in a chat on Kiro Crew's
default agent (`kirocrew`), it also lists as Agent resources each other file
Kiro Crew's own steering load reads, such as a file the agent's `resources`
names outside those folders or, on Claude Code, the project's `AGENTS.md`. Each
row says where the file comes from, when it applies, and whether this chat
receives it:

- **Included in this chat**: Kiro Crew sends it.
- **Loaded by the agent harness**: kiro-cli or KAS loads the file itself and
  applies its own `inclusion` rules, so the list does not claim either way. On
  Claude Code, a rule file that `~/.claude/rules` already brings to the running
  chat reads the same.
- **Not included**, with the reason, for example: the harness loads no global
  or project steering; it only loads files that always apply (Claude Code,
  Codex, OpenCode and Pi withhold `manual`, `auto` and `fileMatch` documents);
  the file links outside the folder the harness trusts; or the folder steering
  section was already full.
- **Switched off for this chat**: its switch (below) is off.

Project steering needs a project bound to the chat. A chat with no project lists
no Project rows and says "Project steering isn't loaded: this chat has no
project." Choose one with the **Project** button in the message box. A running
session with no project can still read the steering of the folder it runs in,
and then those files are listed as Project rows.

On Claude Code, a file that resolves inside the global or project steering
folder and whose only sender is Kiro Crew's own steering load has a switch on
its row that turns it off for this chat. A switch takes effect from the chat's
next new session, or after it compacts.

### Writing one an agent actually follows

Steering that gets followed reads like a rule, not like prose:

- **State the rule, then the reason.** "Use `pytest.raises`, not
  `try/except` — the assertion message names the expected type" beats a
  paragraph about testing philosophy.
- **Be decidable.** An agent can check "every new endpoint gets a route test".
  It cannot check "write clean code".
- **Name the file or the symbol.** A rule anchored to a path is one the agent can
  verify it obeyed.
- **Keep it short.** Steering is injected into every single session and competes
  for the same budget as your conversation. A 40-line document that is always
  true is worth more than a 400-line one that is mostly background.
- **Put project rules in the workspace root, habits in the global one.** A global
  document travels to every project you open, including the ones where it is
  wrong.

### Where steering sits against memory

Kiro Crew builds a session's context in a fixed order, and its stated
convention is that an earlier layer outranks a later one. Steering resources are
injected **before** the thread history, before memory, and before lessons. So
where a steering file and a stored memory disagree, the steering file is the one
the agent is meant to follow — and `learn_add`'s own guidance is not to save a
lesson that only duplicates steering.

Kiro Crew does **not** rank the global root against the workspace root. Both are
loaded; the order they arrive in, and whether a declared mode withholds one, is
the harness's decision, not something this product reimplements.

## Chat lifecycle hooks

A hook is a shell command bound to an event. It can inject context, inspect a
tool call before it runs, or block it outright.

### The eight events

| Event | Fires | Exit 0 does |
|---|---|---|
| `AgentSpawn` | a session starts | stdout is added to the session's context |
| `UserPromptSubmit` | you send a message | stdout is added to the turn's context |
| `PreToolUse` | before a tool runs | allows the tool; a JSON `additionalContext` is a note to the model (below) |
| `PostToolUse` | after a tool ran | nothing |
| `Stop` | the turn ends | usually nothing — but see the continuation contract below |
| `SessionLaneChanged` | a dashboard user moves a session between board lanes, or starts one in a folder whose tags include a lane — an agent's move fires nothing | nothing |
| `ApprovalRequested` | the approval card for a dashboard chat turn's own tool call starts waiting for an answer | nothing (notify-only, see [The approval events](#the-approval-events)) |
| `ApprovalDecided` | that card is answered or ends, after its `ApprovalRequested` run finished | nothing (notify-only) |

A workflow step's agent turn fires the same hooks as a chat turn: `AgentSpawn` on
its new session, `UserPromptSubmit` with the step's prompt, `PreToolUse` and
`PostToolUse` around each tool call, and `Stop` with its reply. A step's `Stop` hook
observes the reply and cannot request another turn, so the continuation contract below
does not apply to steps. These hooks are governed as in a chat turn: the surface's profile
decides, except that a task profile bound to the agent whose own (user) spec
supplied a hook may decide that hook in its place on a sealed host. A profile bound
to the step's agent, to the app that started the run, or to the surface of the chat
that started it can then refuse more of them, and never allows one the rules above
refuse. A hook scoped to a folder or a bot fires for a step when it would fire for
the chat that started the run.

A spawned sub-agent fires `AgentSpawn` (on a new session) and `UserPromptSubmit`
(with the task its parent wrote) before its prompt is sent, and their exit-0
stdout is added to that prompt the same way.

kiro-cli runs the spec's hooks itself and sends the `AgentSpawn` stdout with
every request. Where Crew fires the hooks instead (KAS, claude, codex, goose,
opencode and strands), a compaction summarizes the session's history, and that
stdout with it, so on a dashboard chat the first turn after a compaction sends
the stdout the session's first turn kept, once more. The hook does not run again.

`PreToolUse` is the only event whose exit code can decide anything — and only
on the path where the gateway is the one approving the call:

- **0** — a delivered allow.
- **2** — a delivered deny. stderr goes to the model, so write a reason the agent
  can act on. In the dashboard tab of a group chat (a Webex space, a Feishu or
  WhatsApp group) or of a channel guest, other people read what the agent answers,
  so the model is told only that a hook refused the call. The activity feed shows
  you the hook and its reason.
- **anything else**, including a timeout, a crash, a command that will not
  execute, and a plain exit 1 — the gate did not decide, so it resolves to
  **deny** and the tool is blocked. This is deliberate: breaking or deleting a
  deny hook must not silently disable the policy it enforces, and there is no
  per-hook opt-out. That is the Hooks tab's rule; a hook from an agent spec,
  `agent.kiro_hooks` included, keeps kiro-cli's instead (see
  [kiro-cli hooks that survive an update](#kiro-cli-hooks-that-survive-an-update)).

**A `PreToolUse` hook does not always get a vote.** Where kiro-cli has already
approved the call and the gateway is only being notified that it is starting, the
tool is running by the time hooks fire, so the same hook is informational there
— it can log, audit, or trigger a side effect, and no exit code stops the call.
Write a `PreToolUse` hook as a policy that holds where it is consulted, not as a
guarantee the tool can never run.

**A `PreToolUse` hook can leave a note without blocking.** A hook that exits 0
and prints this JSON object on stdout, the shape Claude Code uses, asks for a note:

```json
{"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "This edit takes the file past 1000 lines."}}
```

Once the call is approved, the text goes to the model in a `[Hook context]`
block that names the hook, as a note from automation, never as your words or an
attachment. The model reads it at its next step. The notes of one call share 2000
characters: a note cut at that limit says so, and the model and the activity feed
are told how many notes were cut or left out. Only `additionalContext` is read: `permissionDecision`, `decision`
and every other key are ignored, so a note never allows, approves or softens a
call. A hook that exits 2 still blocks, and a blocked or declined call sends no
note. Any other stdout gives no note, as before. When a hook's stdout passes its
output limit (the 64 KiB stream cap or the hook's `max_output_size`) in the
middle of a note, the cut JSON cannot be read: the model gets a short notice that
the hook left a note that was cut, and the activity feed says so. A note is text
from outside Crew, so once one is sent, that turn is no longer one of a Bot's own
goal check-ins: a change the Bot then asks to make to itself waits for your card,
as it does after any other outside text.

The note is shown in a dashboard chat, on a call whose `PreToolUse` hooks Kiro
Crew runs at its approval request, and only on an engine that takes a note
mid-turn: kiro-cli or the KAS engine. On any other engine the call still
runs, and the activity feed says the note was not shown. A dashboard chat turn
that a cron, a heartbeat or a linked Slack reply started gets the note too. It
is not shown for a hook kiro-cli runs itself, for a folder's `.kiro/hooks` file
the KAS engine runs itself, on a surface that runs no dashboard chat turn, for a
sub-agent's call, in the tab of a group chat or a channel guest (see exit code 2
above), or at the informational run described below. In each of those
cases the hook still runs and decides the call as before; only the note is not
sent.

**Approving a call does not run its `PreToolUse` hooks again.** The approval
card adds no run of its own. On a backend that also reports a call's start to
the gateway, as kiro-cli does, a Hooks-tab hook also gets the informational run
at that notice, described just above, so a hook that counts, rate-limits or
audits calls sees a call that asks for approval twice there: once at the notice
and once at its approval request.

The same holds for a turn an app runs on its own bot, when a call runs without
asking only because the owner approved that tool for the app. The hook is asked
again at the approval request, and only that second answer counts. If the hook
blocks then, fails, times out or cannot be read, the call waits for the owner. A
call the gateway approves by itself, such as a plain file read or a tool in
`auto_approve_tools`, does not get that second run in such a turn: there the hook
is informational.

On every other event a non-zero exit is warn-only: the run is recorded against
the hook with its error, and the turn continues. Any exit other than 0 or 2, on
any event, also leaves one WARNING in the gateway log,
`Hook <name> (<event>) failed: <detail>`, whose detail is the error, else the
end of the hook's stderr, else `exited with code N`.

**Exit 0 discards both streams except where the table says otherwise.** On
`PostToolUse` and `Stop` a successful run surfaces nothing — stderr included — and
only a non-zero exit records an error you can read on the hook's row. The one
place you always see both streams is the Test result panel, which is the reason
to test a hook rather than watch a session and hope.

**A `Stop` hook can keep the session going.** Exit 0 is not necessarily the end
of it: if the hook's stdout is a JSON object declaring
`{"decision": "block", "reason": "<text>"}`, the reason is injected and the agent
takes another turn. A blank or missing reason contributes nothing, and any other
stdout — including ordinary log output — is ignored, which is what keeps a `Stop`
hook that merely records something from looping the session. Write that JSON only
when you mean "not done yet", and make the reason the instruction you want the
agent to act on.

### The six Kiro Agent triggers

A Kiro Agent session has triggers the gateway has no event for. Six of them can
be authored and saved here, and a saved one reads back unchanged.

**No event fires any of them.** The gateway has no lifecycle moment for the six,
so nothing fires one on its own, and no other reader exists. Authoring one records
the intent; it does not schedule a command.

One thing does still run the command: the **Test** button on the hook's row, the
same as for any other hook. Test is how you check a command works, and it is the
only way one of these six runs at all today.

The six do not all sit the same distance from running, and the table says which
is which. A Kiro Agent asks its client for hooks by trigger name, and the names
it can ask for are a fixed list — `preTaskExecution` and `postTaskExecution` are
on it, and the file and manual triggers are not. So two of the six are waiting
on Kiro Crew answering that request, and the other four are waiting on a Kiro
Agent learning to ask at all. Save one of those four for the record, not for an
imminent run.

| Trigger | The agent's moment | Asked for | The row says |
|---|---|---|---|
| `PreTaskExecution` | before it starts a task | yes | `not fired yet` |
| `PostTaskExecution` | after it finishes one | yes | `not fired yet` |
| `FileCreated` | it created a file | no | `never fires` |
| `FileEdited` | it saved an edit | no | `never fires` |
| `FileDeleted` | it deleted a file | no | `never fires` |
| `UserTriggered` | you ran the hook by hand | no | `never fires` |

Each of the six is the PascalCase form of a trigger name Kiro's own hook schema
carries, which is why all six are worth storing: the hook you write today is
written against a documented name rather than a guess at one. The manual trigger
is the furthest of the six from running — Kiro's current hook-file schema has no
equivalent for it at all, so `Test` is its whole run path here.

**A hook on one of the six is saved switched off.** Nothing runs it either way
today, so that costs you nothing now, and it is what keeps a later release honest:
the change that starts firing these events finds your hook already off, so it
cannot run a command you wrote months ago and never looked at again. Switch it on
when you want it live. **Test runs it whether it is on or off**, so you can check
the command works today — for a trigger nothing fires, Test is not a rehearsal, it is
the only way the hook runs at all. The form says so before you save, so a row that
comes back with its switch off does not read as a save that failed.

If you switch one on anyway, the switch itself says what that means — for the two the
agent asks for, nothing fires them yet; for the other four, nothing ever fires them on
their own. Both are true at once: the switch is your intent, the mark is what the
gateway does.

**Editing a working hook onto one of the six switches it off too.** That is the same
rule, on the other write path: a hook that already runs on `PreToolUse` and is pointed
at `FileEdited` is stored off, because nothing has reconfirmed that command for the new
trigger. Switching it on in the same edit is honoured. A hook already on one of the six
keeps whatever state you gave it, so editing its command does not switch it off again.

**A hook on one of the six takes no matcher.** Saving one is refused. A matcher
filters something in the event's payload — a tool name on the tool events, your
message on the message ones — and these events have no payload, because nothing
fires them. A filter stored now would be written against whatever you had in mind
(`*.py` meaning a path, say) while the change that defines the payload is free to
pick a different subject, and your hook would then fire on the wrong things or on
nothing at all. So the field is refused until there is a payload to point it at,
and the form says that where the field would have been rather than leaving you to
guess why two fields disappeared. A matcher you already typed is not destroyed by
the detour: it is dropped when the hook is SAVED against one of the six, so picking
one of them and then picking a tool event again gives your filter back.

**You can see this on the row without reading this page.** The Hooks tab marks a
hook against one of the six in its Status column, and marks the trigger in the
picker as you choose it — `not fired yet` for the two the agent supports, `never fires`
for the four it does not. The two marks also LOOK different, because at pill size the
wording alone was still being mixed up: a trigger the agent asks for gets a solid pill,
one it does not gets a hollow dashed one. Both stay muted — neither is a fault. Choosing
one spells the mark out in the form as ordinary text, and either mark also carries the
same line as a tooltip on the row. The mark is read
from the same two sets the table above states, so a trigger that gains delivery
stops being marked without anyone editing the words. Once you Test such a hook the
run's result appears BESIDE the mark rather than replacing it: whether anything
fires the trigger and how the last run went are different facts, and a single Test
should not delete the first one from the table for good.

Two consequences worth knowing before you write one. There is no exit-code vote
here — the deny contract belongs to `PreToolUse` and to nothing else — and a
skills-only hook still pairs with `UserPromptSubmit` or `AgentSpawn` alone,
because the "Load skills:" directive has no reader on any of these.

These six also never travel in a generated kiro-cli agent spec. kiro-cli's hook
map is a closed set of its own five names, and a spec carrying a sixth key does
not load at all, so a hook saved against one of these triggers is kept here and
left out of that file.

### The approval events

`ApprovalRequested` and `ApprovalDecided` tell a script that a dashboard chat
turn is waiting for you, for a status light, a desk display or a phone ping.
They are notify-only: both ignore exit code and stdout, and both run as their own
task, off the prompt's path, so a hook can neither answer the card nor hold it up.

`ApprovalRequested` fires once when the approval card for the turn's own tool
call starts waiting. `ApprovalDecided` fires once when that card is answered or
ends, only for a card that fired `ApprovalRequested`, and always after that run
has finished. Its `decision` is `approved`, `rejected` or `expired` (nobody
answered: the window ran out, or the turn ended under the open card).
`approved` means the prompt was approved; the call can still be refused after
that.

Both read `hook_event_name`, `cwd`, `session_key`, `request_id` and `tool_name`
on stdin, plus `decision` on `ApprovalDecided`. `tool_name` is the tool's own
name, never the call's title or command line, and there is no tool input and no
sub-agent key. A prompt is named by `session_key` and `request_id` together,
because `request_id` alone repeats across sessions. A matcher filters on the tool
name, as on `PreToolUse`.

They are Hooks-page events only: an agent spec or a `~/.kiro/hooks` file cannot
name them. They fire nothing for approval cards raised outside the chat's own
turn (a spawned sub-agent's, a scheduled run's or a task run's), for an MCP
server's request for input, or for approvals asked in a messaging-channel turn.

### What a hook runs

A hook's `command` is one shell command line, stored in `~/.kiro/crew/hooks.json`.
It runs in the platform's native shell, so **a hook is not portable across
platforms**: `/bin/sh -c <command>` on POSIX, `%ComSpec% /c "<command>"` on
Windows. Write `$KIROCREW_HOOK_EVENT` on one and `%KIROCREW_HOOK_EVENT%` on the
other; single quotes group nothing under `cmd.exe`.

On POSIX, when the command's first word is a path to a script that starts with a
UTF-8 byte-order mark or has a CR before its first line feed (a file saved by a
Windows editor), the hook is not run and reports `blocked`, so a `PreToolUse`
guard refuses the tool instead of running as other bytes than you saved. Convert
the file with `dos2unix`. A script started any other way (`bash guard.sh`,
`cd dir && ./guard.sh`, `$HOME/guard.sh`; only `~` is expanded) is not checked.

Both platforms get `KIROCREW_HOOK_EVENT` and `KIROCREW_HOOK_CONTEXT` in the
environment, and the hook-event JSON on stdin. `KIROCREW_HOOK_CONTEXT` is capped
at 500 characters on every event. Read the full text from stdin instead: `prompt`
on `UserPromptSubmit`, `assistant_text` on `Stop`. On Windows, also keep
`%KIROCREW_HOOK_CONTEXT%` out of the command line and out of any `.bat` or
`.cmd` file: cmd.exe puts the value into the line before it parses the line,
so a `&` or a `"` in the event's text would be read as part of the command. A
Python or PowerShell script the command starts reads stdin as data. On `PostToolUse`,
`tool_response.output` holds at most the first 2,000 characters of the redacted
tool output: `truncated` says whether it was cut, and `output_length` is the
length of the text it was cut from, which is no more than about 8,000 for a tool
result Kiro Crew reads over ACP.

In a dashboard chat, and on a channel turn that runs the Hooks page's hooks (your
own conversation, such as a Slack 1:1 DM), `prompt` is your message, not the
prompt Kiro Crew builds for the model: it has none of the agent prompt, rules,
memory or session context. A dashboard turn can still put Kiro Crew text before
yours, and that text can be long. It can be background context an app queued for
the chat, a `[from: ...]` line in a shared chat, or the request a Stop cut off and
the reply so far. Two cases differ. On the other channel turns (a Slack channel
or group DM, a room or guest conversation, an autonudge or monitor wake) the
Hooks page's hooks do not run, and an agent spec's own `userPromptSubmit` hook
reads the prompt the backend receives, Kiro Crew's context included. And on
kiro-cli's older v2 engine kiro-cli runs an agent spec's `userPromptSubmit` hook
itself, on that same prompt, wherever the turn comes from; see
[kiro-cli hooks that survive an update](#kiro-cli-hooks-that-survive-an-update).

The stdin JSON names who fired the event, each key only when known, so read
them with a default: `session_key` is the firing session's own key (a dashboard
chat, a channel thread); `subagent_id` and `parent_session_key` appear only on
an event a spawned subagent fired. To tell a person's turn from a subagent's,
check for `subagent_id`, not `parent_session_key`.

On `Stop` in a dashboard chat, `turn_transcript` is the whole turn, in order: a
`{"type": "text", "text": ...}` entry for the text the agent showed before,
between or after its tool calls, and a `{"type": "tool", ...}` entry for each of
the turn's own calls that finished, in the order they finished, with the
`tool_name`, `tool_input` and `tool_response` its Hooks-page `PostToolUse` hook
gets, so `tool_response.output` holds at most the first 2,000 characters. A call
a native sub-agent of the turn made is not listed. The title and each string in
`tool_input` are cut to 2,000 characters too, and the whole input to 8,000
together, in order, each value or nested list or object counting at least one,
so its first keys stay whole, and a field whose key would be cut or match a key
already kept is left out, counting one; `tool_name_truncated` or
`tool_input_truncated` is then `true`. The list keeps the first 100 calls; after
them, `{"type": "omitted", "tool_calls": <n>}` counts the rest. Every value in
it is redacted through the loaded credential policy whatever the redaction
setting, and `assistant_text` is unchanged. The list is empty on a turn that
showed no text and made no call. Every `Stop` hook the turn runs gets the same
list, an agent spec's own included. A turn that a message in a linked channel
thread started, a channel turn and a sub-agent's `Stop` do not get the key.

On `PostToolUse`, `tool_input` is the input the call's `PreToolUse` gets, masked
the same way, so a hook can tell which file or command a result belongs to. A call
that raised no `PreToolUse`, such as one the agent ran without asking on KAS, gets
the input a `PreToolUse` for it would have got. When the `PreToolUse` payload has no
`tool_input`, the `PostToolUse` payload has none either. A call a KAS sub-agent makes
carries it only when that call asked for permission.

On `PostToolUse`, a skill load on KAS (`disclose_context`) that asked for permission
also gets `tool_input.name`, the skill's name, beside the call's own `id`
(`skill::<name>`), as the engine's own hooks are told, so a skill-usage hook written
for `kiro-cli chat --agent-engine v3` reads it here too. A load the agent ran without
asking keeps only its `id`: its `tool_call` frame does not name the tool.

A hook Kiro Crew runs in kiro-cli's place (a `~/.kiro/hooks` file, an agent spec's own
hook) gets a skill load's `tool_response` as the load's text, its `Skill directory: <dir>`
line first, as that engine hands it, so a skill-usage hook that credits a load by that line
counts it. A skill load is a call whose input names a plain `skill::<name>` id, a load the
agent ran without asking included; a `steering::` or `tool::` disclosure is not one. Every
other call's `tool_response` stays the object with `output`, `output_length` and `truncated`.

In a dashboard chat, Kiro Crew can send a prompt again, unchanged, when an
attempt the prompt hooks already ran for did not finish the turn: it failed, was
refused, or stopped early. The hooks fire again for the re-send, and that
`UserPromptSubmit` carries `"replay": true`, so a hook can tell it from a new
message and choose to skip it or still process the text. A continuation Kiro
Crew writes to resume a turn is never marked, even when re-sent, and a queued
re-send you edit is a new prompt and is not marked. The re-sent prompt is an earlier one from
this chat that got no reply, not always the one just before it: a message sent
while it waited can run first. The key is absent on every other prompt. Channel
turns fire `UserPromptSubmit` once per message and never carry it. On kiro-cli's
older v2 engine kiro-cli runs the agent's own hooks itself, and they do not get
it.

An agent spec's own `hooks` that Kiro Crew runs itself (for a chat session, a
subagent or the task runner) also get the session's ACP id, as
`KIRO_SESSION_ID` in the environment and as `session_id` on stdin, the same
names kiro-cli uses. The older stdin key `acp_session_id` carries the same
value. A subagent's hooks get the subagent's own id. Before the session has an
id, all of them are left out. Hooks-page hooks never get it. Kiro Crew runs up
to 64 of one spec's own hooks; any past that are named in one warning and do
not run.

When a dashboard chat fires them, Hooks-page hooks and the agent spec hooks
Kiro Crew runs in the harness's place (as on KAS) also get
`KIROCREW_SESSION_MODEL`: the model that session runs on, read when the hook
fires, so a model switch shows from the next hook on. It is left out while the
session has not reported a model, as on Auto, where the server picks one per
turn. When the engine falls back to another model inside a turn, the turn's
tool and Stop hooks name the model it fell back to, even on Auto. Spec hooks kiro-cli runs itself, channel turns and subagent runs do not
get it.

The agent spec hooks Kiro Crew runs in kiro-cli's place also read kiro-cli's own stdin names, so a script written for kiro-cli takes the same branch: `hook_event_name` in camelCase (`preToolUse`, `stop`), `tool_name` as kiro-cli names the tool (`shell`, `read`, `write`, or `@server/tool` for an MCP tool), `tool_tags`, and `assistant_response` on `stop`. `assistant_text` stays beside it. A `write` call's `tool_input` also carries kiro-cli's keys beside the KAS ones: `command` `create` with `content`, or `command` `strReplace` with `replaceAll`. Hooks-page hooks and `~/.kiro/hooks` files keep the names above.

On `postToolUse` such a hook, and a `~/.kiro/hooks` file Kiro Crew runs beside it, gets the tool output uncut, as kiro-cli gives the hooks it runs, rather than its first 2,000 characters. A result longer than the about 8,000 characters Kiro Crew keeps of a tool result reaches it as the redacted result up to 30,000 characters, so an MCP result of one JSON object in that range still parses. `output_length` is the length it got, and `truncated` is `true` only when that 30,000 bound cut the result. The chat's tool row keeps the about 8,000 characters, and Hooks-page hooks keep the 2,000-character cut.

**A hook does not inherit the gateway's environment.** The gateway process holds
provider keys and tokens, so a hook subprocess gets an allowlisted slice instead
— `PATH`, the home and temp directories, locale, TLS trust, and `KIROCREW_HOME`.
The practical consequence: a command that works in your terminal can fail as a
hook because something like `VIRTUAL_ENV`, `PYTHONPATH`, `JAVA_HOME` or
`AWS_PROFILE` is not forwarded. Set what you need inside the command, or use
absolute paths.

A hook's `PATH` also gets the user tool directories Crew adds for kiro-cli, such
as `~/.local/bin` and Homebrew's, after the gateway's own entries. A CLI
installed there is found even when the desktop app or a service started the
gateway with a bare system `PATH`. The gateway's own `PATH` keeps its order and
the added directories come after it, so a bare-name command resolves by that
order. A guard that must run a specific system binary names it by absolute path.
The gateway interpreter's own directory comes last, as for kiro-cli, so a bare
`python` or `pip` with no other copy on the `PATH` runs the gateway's.

A hook's fields:

| Field | Means |
|---|---|
| `event` | one of the fourteen above |
| `matcher` | what the hook filters on; empty means every call, or every message |
| `matcher_mode` | `glob` (default), `regex`, or `contains` — read only for the message events, never for a tool matcher (a hook file's tool matcher written as a regular expression is read as one, see below) |
| `command` | the shell line |
| `skills` | skill keys to inject instead of running a command |
| `timeout` | seconds, 1 to 300, default 30 |
| `enabled` | off hooks stay on disk and never fire |
| `scope_bot` | a bot's id: the hook fires only in that bot's own chat, the tasks it starts and their sub-agents |
| `scope_folder` | an absolute folder: the hook fires only in a chat whose project is inside it |

**A tool matcher and a message matcher are matched differently.** On
`PreToolUse`, `PostToolUse`, `ApprovalRequested` and `ApprovalDecided` the
matcher is compared against the tool name with
a fixed glob-style vocabulary — an exact name, `prefix*`, `*suffix`,
`*contains*`, or `*` for everything, with `|` between plain tool names
(`fs_write|execute_bash` meets either tool, and the whole text is still one
pattern too, so the shell command `ls|wc` meets `ls|wc`; a matcher holding a glob
character or a space is not split) — and `matcher_mode` is not consulted at all.
The form knows this and hides the mode control for those four events. On
`UserPromptSubmit`, `AgentSpawn` and `Stop` the matcher runs against the message
or the final assistant text, and on `SessionLaneChanged` against the lane tokens
the transition produced (`added:<id>;` and `removed:<id>;`); in all four
`matcher_mode` decides: `glob`, a case-insensitive `regex`, or `contains` as
pipe-delimited substrings. A `regex` matcher reads a text of up to 1,000,000
characters; a longer text, an invalid pattern or a match that takes over 2 seconds
counts as no match and logs a warning. A `Stop` turn that ends on a tool call has
an empty final text, and only a matcher that meets an empty text, such as `*`,
runs on it.

For a lane matcher that means a bare lane id matches NOTHING, because `glob`
compares the whole string: write `*added:<id>;*` to catch a session entering that
lane, `*removed:<id>;*` to catch it leaving, and `*:<id>;*` for either. Keep both
the leading `:` and the trailing `;` — without them a selector also matches a lane
whose id merely contains yours, and runs your hook on somebody else's session.

The form helps with both halves. With `SessionLaneChanged` in `glob` mode it states
the grammar under the matcher, and its **Insert a lane** menu lists the status tags
(the lanes) by tag name and fills in `*added:<id>;*` with that tag's id, which no other
screen shows.

### Limiting a hook to one bot or one folder

**Runs in** on the hook's form limits where it fires. Pick a bot and the hook fires
only in that bot's own chat, in the tasks it starts (and the tasks those start), and
in their sub-agents. Type a folder and it fires in any chat whose project is inside
that folder. With both, it fires when either matches. With neither, it fires in
every chat, as before. The row says where it runs in the picker's words, for example
"Release Helper and its tasks, and chats working in /work/repo". A hook whose bot was
deleted reads "Deleted bot" in the picker; its row says how to fix it.

Kiro Crew decides this before the hook runs, from the session it runs the call
under, never from the hook's own input. A bot is named by its id, so renaming it
keeps the scope; a deleted bot's hook fires nowhere and its row says so. When Kiro
Crew cannot tell which session a call belongs to, a scoped hook does not run, and
the gateway log says so: a hook meant for one bot must not stop work in another chat.

Each event decides it from the session the same way: its bot, and its chat's current
project (`..` and symlinks resolved). A sub-agent takes the project of the chat it
was started from, through any nesting, and a task step takes the scope of the chat
that started the task. Every event reads the same answer: `PreToolUse`,
`PostToolUse`, the prompt and Stop events, lane changes, the hooks KAS lists and runs,
and `/hooks`.

Known limit: a folder hook does not fire when a chat whose project is elsewhere
touches files in that folder. The tool call's paths and its shell command are never
read for the scope. To guard a folder from every chat, scope the hook to All chats and
test the path in its command. The sandbox stays the boundary.

**Test** runs a scoped hook too, outside any chat.

### A hook an agent proposes

An agent that keeps making a mistake a rule can catch (a command, a path, a flag)
proposes a `PreToolUse` hook with `propose_hook`. A card appears in that chat with
a **Does** line first (one plain sentence the agent wrote about what the hook stops,
shown above the warning and not saved with the hook), the line the agent reads when
the hook stops a step (the first line the command prints to stderr; the command must
hold it word for word, and it is not saved with the hook either), then the hook's matcher, its
whole command, a **Why** line (the agent's own account of its mistake, in the first
person), and tick boxes for where it runs: the bot
and its tasks when the chat is a bot's, the folder of the chat's project when it has
one, or all chats. **Create hook** stores what the card shows at that moment; the
answer the agent gets names the scope that was created, the Hooks tab shows it in
the row's Runs in column. The card's Undo deletes that hook, unless it was edited
on the Hooks tab since; the Hooks tab edits, switches off and deletes the hook.

A hook made from a card is a hook like any other: it is listed on the Hooks tab with
your own hooks, and you edit, switch off or delete it there.

Only a message you sent in the dashboard can raise the card. A bot's task, a
schedule, a sub-agent or a channel turn gets a refusal saying so; a task tells its
bot, which asks you. A hook from a card runs where the gateway approves a call: on
kiro-cli, a call kiro-cli already approved does not wait for it. The command runs
through `sh -c`, or `cmd /c` on Windows.

### Creating, testing, enabling and deleting one

On the Hooks tab:

1. **New hook**, then name it, pick the event, and type the command. For a tool
   event add a matcher; for a message event pick its mode too.
2. **Save it.** Test runs against a stored hook, so there is nothing to test
   until this step. Note that a new hook is **enabled as soon as it saves** — it
   can fire before you have tried it.
3. **Turn it off first if that matters.** For a `PreToolUse` hook it usually
   does: a command that exits non-zero denies every call its matcher reaches. Use
   the row toggle to disable it, then test, then enable it again.
4. **Test** it. The run is real — the command executes — and the result panel
   shows the exit code, the duration, stdout and stderr.
5. **Delete** is armed: the first click arms it, the second confirms.

Each row also carries its own history — last run, last status, run count, and
the last error, expandable inline when something failed.

### A hook that loads skills instead of running a command

Leave `command` empty and pick skills instead, and the hook injects a directive
telling the agent to load them. No subprocess runs. This works only on
`UserPromptSubmit` and `AgentSpawn`, and only with no command — anywhere else
the directive has no consumer, and the save is refused with a message saying so.
A hook that already carries unusable skills shows them read-only with a warning
rather than silently dropping them.

### Provider hooks, shown read-only

When the active provider has hooks of its own, they appear in a second table
below your own: event, source, matcher, command. It is a mirror, not an editor —
change them in the provider's config file. A `bundled` row carries a lock and
ships with the provider; a `user` row is one you added there.

### kiro-cli hooks that survive an update

Separately from the Hooks tab, `agent.kiro_hooks` in `~/.kiro/crew/config.json`
holds kiro-cli hooks that persist across `kirocrew update`:

```json
{"agent": {"kiro_hooks": {"preToolUse": [{"matcher": "*", "command": "/path/to/hook.sh"}]}}}
```

Bundled hooks always come first and your entries are appended per event, deduped
by command and matcher. A command must be an absolute path to an existing file
outside sensitive locations, and only `command` and `matcher` are kept — extra
keys are stripped.

`kiro_hooks` also accepts the array of hook documents a kiro-agent profile uses,
so a spec written for either tool loads here:

```json
{"agent": {"kiro_hooks": [
  {"name": "guard", "trigger": "PreToolUse", "matcher": "*",
   "action": {"type": "command", "command": "/path/to/hook.sh"}}
]}}
```

Both shapes are held to the same bar: same command and matcher rules, same
dedup, same per-event and total caps. Fifteen triggers are accepted, each in
kiro-agent's own PascalCase, its IDE camelCase spelling, its CLI alias, or the
Open Plugins alias `afterFileEdit` — the whole table from kiro-agent's
`packages/kiro-agent/src/hooks/trigger-names.ts`, plus `PreCompact`,
`PostCompact` and `SubagentStop` from the pinned engine, matched without regard to case. The engine's
`PermissionRequest` trigger (`permissionRequest`) is not one of them: on the engine a
hook there can allow or deny the permission request itself, and Kiro Crew keeps that
answer in its own approval flow, so such a hook is skipped with an
`unknown trigger` warning; to refuse a tool call, use a `PreToolUse` hook. Five map onto the five kiro-cli event
names: `PreToolUse` to `preToolUse`, `PostToolUse` to `postToolUse`,
`UserPromptSubmit` to `userPromptSubmit`, `SessionStart` to `agentSpawn`, `Stop`
to `stop`. Only those five reach kiro-cli; a hook on `SessionEnd`, `PreTaskExec`,
`PostTaskExec`, `PostFileCreate`, `PostFileSave`, `PostFileDelete`, `Manual`,
`PreCompact`, `PostCompact` or `SubagentStop` stays in your config and is not installed for that trigger. Autoimport is a
separate path: a script sitting in your hooks directory is still discovered there
on its own, on the event that scan infers, unless a hook you switched off names
it. An `action` of type `agent` has no
kiro-cli slot either, so it does not run there. Same for the per-hook `name`,
`description` and `timeout`: kiro-cli is handed the command and the matcher, and
the rest stays in your config. A `timeout` is the one of those three that asked
for less, so it says so: the command still runs, under kiro-cli's own bound
rather than yours, and a line names the hook when that happens.

**These hooks follow kiro-cli's exit codes, not the Hooks tab's.** On the
kiro-cli backend, kiro-cli runs them itself. Where Kiro Crew runs them in its
place (a Kiro Agent session, goose, opencode, Strands), a `preToolUse` exit 2
blocks the call, and so does a policy refusing to run the hook. Anything else —
a plain exit 1, a crash, a timeout, a command that will not execute — logs a
warning and the tool runs, as on kiro-cli, so one broken hook cannot stop every
tool call.

**A policy can let only named hooks run.** The `capabilities.script_hooks` row
of a policy or profile, such as the one bound to scheduled jobs, takes an inner
`hooks` list beside `events`:

```json
{"capabilities": {"script_hooks": {"enabled": true, "scopes": {
  "hooks": {"mode": "allow", "allow": ["my-agent/PreToolUse/2"]}}}}}
```

An agent spec's hook is named `<agent>/<Event>/<n>`, where `n` is the `#n` in
the name the log gives it (`my-agent spec hook (PreToolUse #2)`). A Hooks-page
hook is named by its name. The refusal prints the exact name to copy. A hook
the list leaves out is refused, and a refused `preToolUse` hook blocks the
call. While the row is off, every hook is refused, and the refusal the agent
reads names the row and the hook; for any event but `preToolUse` it also says
tools are not affected. With no `hooks` list every hook runs. The list only decides whether a
hook runs: a listed hook still meets the blocked-commands list and the sandbox,
as in a chat. The number is the hook's place in the spec, so reordering the
spec's hooks changes which one a name means. A `PreCompact`, `PostCompact` or
`SubagentStop` hook, which Kiro Crew does not fire, takes no number. A hook
file's hooks are numbered the same way, under `userfile:<name>` for
`~/.kiro/hooks/<name>.json` and `projectfile:<name>` for a project's, except that a
tool hook whose matcher is read as a regular expression takes its number after
the file's other hooks. The list applies where Kiro Crew
fires the hooks (Kiro Agent, goose, opencode, Strands); on the kiro-cli
backend kiro-cli runs them itself.

A hook document with a `name` of its own also answers to
`<agent>/<Event>/<name>`, such as `my-agent/PreToolUse/read-guard`, which
reordering does not change, and the refusal prints it beside the number. It
names the hook, not its command: an update that keeps the name and changes the
command is still admitted. A deny of either name refuses the hook. Each name
is judged by the policy and the profile together, so when both carry a `hooks`
list, name the hook the same way in both. These keep only the number: a
document with no `name`, whose `<Trigger>-<n>` name is positional too, a name
that is all digits or holds `/`, `\`, `*`, `?` or `[`, a name two of the
agent's hook documents share (not counting a `PreCompact`, `PostCompact` or
`SubagentStop` document), and every hook in the object form, which has no
name. The list takes `fnmatch` globs: `my-agent/PreToolUse/*` lets
every `preToolUse` hook of that agent run, including one a later update adds,
and a glob meets these names too, so `*-guard` admits a document named
`read-guard`.

**A policy can also let only named commands run.** When a program on the
machine writes the same hook into every agent file, its place in the file can
move, so name it by its command instead, in an inner `commands` list:

```json
{"capabilities": {"script_hooks": {"enabled": true, "scopes": {
  "commands": {"mode": "allow", "allow": ["~/bin/audit-relay pre-tool"]}}}}}
```

An entry is the hook's whole command, character for character. On Linux and
macOS a leading `~/` is your home folder, on either side, when `HOME` is a
plain absolute path (it starts with `/`, has no trailing `/`, and holds only
letters, digits, `/`, `.`, `_`, `-`): `~/bin/audit-relay pre-tool` in the list
matches the same text in the agent file or the full path to your home folder.
Otherwise write the full path. Nothing else is expanded (a bare `~`, `$HOME`
and `~user` match only as written), and `*`, `?` and `[` are plain
characters. On Windows `~` is not expanded: write the entry exactly as the
hook's command is written. A command with anything added (`; other`, a second line, an extra
space) is another command and is refused, and a refused `preToolUse` hook
blocks the call. Both lists must let a hook run when both are present. The
list checks the command, not the program it starts, so list only programs you
trust, and write the command as the agent file spells it. Use it as an allow
list: in `deny` mode it refuses only that exact string, and a trailing space
gets past it. It names a command wherever it appears, so a Hooks-page hook or
another event's hook with the same command runs too; add an `events` list
beside it to keep it to the events you mean.

**A profile bound to an agent decides for that agent's own hooks.** A profile with `"bind": {"type": "task", "id": "my-agent"}` that names the `capabilities.script_hooks` row has a say over the hooks in `my-agent`'s spec. How much depends on where it lives:

| Spec | The agent's profile |
| --- | --- |
| Your own agents folder (`~/.kiro/agents`), when no spec file there is a link and Kiro Crew's sandbox keeps agents from writing that folder | Answers in place of the profile bound to where the hook runs (scheduled jobs, sub-agents), as it does for `my-agent`'s tool calls. It can turn the hooks on or off. |
| A project's `.kiro/agents`, a Bot's folder, or your agents folder when a spec file there is a link or agents can write it | Is asked after the profile of where the hook runs, and both must allow the hook. It can only keep hooks off. |

Only your own agents folder gets this: not a repository's spec with the same agent name, and not on Windows, with `agent.sandbox` set to `off`, with no sandbox, or when `~/.kiro/agents` is a link to another folder. The agent's own spec file must have been saved since Kiro Crew started, so save it again after each restart; other files in the folder do not count. A spec Kiro Crew writes also needs Kiro Crew to write it again since it started, which each gateway start does for the specs it builds; that write keeps every hook already in the spec narrow-only, and only a hook you add after it can widen. An app's agent, a forked agent, a template copied on the Agents page or imported from an archive, and a spec Kiro Crew rewrites that you had not saved since it started stay narrow-only while the file holds what Kiro Crew wrote, whatever its times say: change the file and save it yourself to end that. If an agent ever runs outside the sandbox, Kiro Crew writes `~/.kiro/agents/.sandbox-unsealed` and stops widening: check your specs, delete that file, restart, then save them. The row's `events`, `hooks` and `commands` lists decide which of those hooks run. A task profile without the row changes nothing. Hooks-page hooks and hook files belong to no agent, and so does every hook Kiro Crew copies into a spec it writes from your hooks folder or config: the agent's profile can only keep those off. The profile is matched by the agent file the session runs, so bind it to the agent a Bot runs on, not the Bot's name.

**Upgrading:** a profile bound to an agent that already names the row now decides that agent's hooks, so `"enabled": false` turns off spec hooks that ran before, a narrower `events`, `hooks` or `commands` list turns off the ones it leaves out, and `"enabled": true` can turn on hooks the profile of where they run keeps off. Remove the row to leave them to the profile of where they run.

**No session runs on kiro-cli's v2 engine any more.** A Kiro CLI choice runs on
KAS, Kiro Crew's own engine. There the agent spec's `userPromptSubmit` hook gets
the message you typed in a dashboard chat and on a channel turn that runs the
Hooks page's hooks (your own conversation, such as a Slack 1:1 DM), and the prompt
the backend receives on the other channel turns; see
[What a hook runs](#what-a-hook-runs). A Hooks-tab `UserPromptSubmit` hook never
gets the agent prompt, rules or memory, wherever it runs.

`enabled` and `confirm` are the two that change what runs, so they are not
dropped. `enabled: false` means the hook is off, and `confirm: true` asks you
first — a kiro-cli hook cannot ask. Either one keeps the hook out of the kiro-cli
spec entirely, rather than handing over a command that runs unconditionally, and
it says which in the log and in the security event log.

Off stays off through autoimport too. A script under `~/.kiro/hooks` is normally
picked up on its own, so a hook you switched off by naming that script would come
back as a fresh discovery on autoimport's default event. The script named by a
hook you switched off is left out of that scan.

On Windows a `.sh` script, found in the hooks directory or named in
`agent.kiro_hooks`, runs with Git for Windows' bash from its install folder
(`C:\Program Files\Git` or `C:\Program Files (x86)\Git`), so it reads the event
on stdin and returns its own exit code. The agent file then holds that bash
command rather than the script's path, and a policy's `commands` list names it
as the agent file spells it. Without Git for Windows in one of those folders,
Windows opens the script by its file association instead: it gets no event, its
exit code is not read, and the log names the script.

The Hooks page shows each of these hooks. In the **ACP Agent Hooks** table,
after the hooks kiro-cli was handed, every hook in `agent.kiro_hooks` that was
accepted but left out gets a row with no order number and the `never fires` mark.
Under its command the row says why: kiro-cli has no event for the trigger, it
cannot run an `agent` action, or the hook is set to `enabled: false` or
`confirm: true` (and its script is also left out of the scan). The reason comes
from the same function that builds the kiro-cli spec
(`hook_document_unsent_reason`). The rows are read from `config.json` as it is
now, while the rows above them are the spec as last written, so an edit you have
not refreshed yet shows on this list first. A hook that fails validation is not
listed; the log and the security event log name it.

Both the hooks directory and `agent.kiro_hooks` are read when Kiro Crew writes
the agent config: at start, and after a dashboard change that rewrites it, such as
installing a skill or an MCP server. To pick up a script you just added, or an
edit to `agent.kiro_hooks`, without a restart, press **Rescan hooks folder** on
that card. New chats use the list it then shows; a script that is not on it was
rejected, and the Logs page says why. Only the dashboard owner can rescan.

The standalone hook-file wrapper `{"version": "v1", "hooks": [...]}` is a file
format, not a spec value, and is rejected.

The hooks directory is yours, not the agent's. An agent's file tools are refused
there, and in the sandbox the directory is read-only, like `~/.kiro/agents`, so an
agent cannot delete, edit or add a hook. That covers `~/.kiro/hooks` and the
`KIRO_HOME/hooks` kiro-cli reads. In the sandbox, the file a hook links to outside
the folder is read-only too, and so is the whole folder a folder link there reaches,
such as `~/.kiro/hooks/lib -> ~/dotfiles/lib`, with the links inside it followed the
same way (the file tools are not refused there, so with the sandbox off it stays
writable). Every existing file in that folder becomes read-only in the sandbox, and no
file can be added to it, so link a folder that holds only hook scripts, not a whole
repository or your project. A folder link to a folder that holds a hooks folder or Kiro
Crew's data folder, such as your home, or to a shared folder such as `/tmp`, is logged
and nothing in it is sealed. A hook link that cannot load because a name on its way is
not there (a deleted target, or a folder that no longer exists) is logged. On macOS
the sandbox denies creating that name. On Linux the folder that would hold it becomes
read-only in the sandbox until you fix or remove the link, so the name cannot be
created there, unless that folder holds the hooks folder or Kiro Crew's data
folder (such as your home), a folder the session works in (its project, starting folder,
or a writable or visible folder it was given), a tool folder such as `~/.config`,
`~/.cache`, `~/.local/share` or `~/.local/state`, or is a shared folder such as `/tmp`,
or sits directly in a shared sticky folder that the caller owns neither. After the Linux
sandbox builds its full mount plan, it also leaves the folder open when the sandbox or
host has a mount at or below it, or when a writable sandbox mount sits above it. This
includes private windows and accepted operator writable exceptions. If Kiro Crew cannot
read the host mount table, it leaves every such
folder open rather than risk stopping the sandbox from starting. Kiro Crew does not seal
an open folder, so its own permissions and the other sandbox rules decide whether the name
can be created. Kiro Crew only logs a warning naming the link, so fix or remove a broken
hook link. A folder inside the project
can still be sealed on Linux while a broken hook link points into it. On Linux, a hook
file with a second hard link elsewhere refuses the spawn when you can write it because
you own it or the kernel grants write access, including through a group or ACL. A file
marked immutable counts as writable by nobody. On a read-only mount, any group or other
write bit counts. The error names the file and tells you to replace the hard link with a
regular copy of its own. For a hook link whose file sits outside the hooks folders, the
error names both the hook link and its target and tells you to replace the hook link
with a regular copy. A link to another hook in those folders gets the plain message for
that file. A hard-linked file you cannot write, such as a system program owned by root,
is only logged. A hook link the kernel cannot follow, including a link loop, is also
only logged. If the check runs out of file descriptors, or a step that reports it runs
out of memory, the spawn is refused; try again once the gateway has some to spare. The
write-access test cannot tell running out of memory from no access, so then the file is
only logged. On macOS, Kiro Crew only logs a
warning and the file stays writable through the other name. Windows has no OS sandbox, so
nothing is sealed there. An agent spec (`*.json`, `*.md`) directly in `~/.kiro/agents`
that links to a file elsewhere has that file sealed the same way; one with a second hard
link is still only logged. The folder `agent.kiro_hooks_dir`
names, when Kiro Crew reads your hooks from there, is covered the same way, except
that the links in it are not followed, so a file a hook there links to outside it
stays writable and is not checked for a second hard link. A hook file directly in the
folder with a second hard link is handled as in `~/.kiro/hooks`; one in a subfolder of
it is checked only when the folder is, or is reached from, `~/.kiro/hooks` or
`KIRO_HOME/hooks`. The
`agent.kiro_hooks_dir` setting is not used when its text contains a `..` path
segment or cannot be encoded for filesystem lookup, when it names a file rather
than a folder, or when it holds the agent scratch folder. Kiro Crew reads the default
`~/.kiro/hooks` folder instead and logs a warning. The Hooks page and
`kirocrew doctor` name the unused folder and the reason. Write an encodable path to a folder,
without `..`, to use the configured folder. Change the setting with
`kirocrew config edit`: `kirocrew config set` does not change
`agent.kiro_hooks_dir`, `agent.kiro_hooks` or
`agent.kiro_hooks_autoimport`.
A chat that is already running when you change `agent.kiro_hooks_dir` reads hooks
from the new folder at its next turn, but its sandbox keeps sealing the folder it
started with, so start a new chat after you change the setting.
Agents still read the files. You edit them as before, outside a chat. A hook
script runs in the sandbox too, so one that writes a file of its own (a log,
a state file) must write it somewhere else.

On the Kiro Agent backend, a project's own `.kiro/hooks/*.json` files (the
format `kiro-cli chat --agent-engine v3` runs) run in a folder you trusted in
kiro-cli, or once you press **Turn on** on the project hooks notice in a chat in
that folder. After a Turn on, editing, adding or renaming a file turns off all
of that folder's project hooks, its agent file's included, until you press it again.

In those files, and in your own `~/.kiro/hooks/*.json` files, a `PreToolUse` or
`PostToolUse` matcher written as a regular expression runs as one, the way the
engine reads it (`^(?!(?:read|grep)$)` for every tool but those two). A matcher
with regex syntax (`^ $ ( ) [ ] { } | + \`) that is not a plain tool name or glob
is kept instead of being dropped. It must compile, fit on one line and be at most
512 characters. On any other event such a matcher is still dropped. A JavaScript-only
form, such as a named group `(?<name>...)`, does not compile and is dropped too.
When a hook in these files is dropped for its matcher, a dashboard chat on the Kiro
Agent backend says so in one notice naming the file, the event and the matcher of
up to three such hooks, and how many more: in a new chat, or on the first turn
after **Turn on** or an edit brings such a hook in.

The matcher is tested against the one tool id the Kiro Agent states for the call
(`fs_write`, `read_file`, `invoke_sub_agent`, `remote_web_search`, an MCP tool's
id), never against other names for the tool. So `^(?!web_search$)` meets a
`remote_web_search` call, as it does in the engine. When the call states no tool
id, a `PreToolUse` hook runs (its exit code decides) and a `PostToolUse` hook does
not. The agent states a built-in tool's id only when it asks permission, so a
`PostToolUse` hook skips a built-in call the agent approved on its own, which the
engine would run it on. A shell command it approved on its own is the exception:
Crew names it `run_command`, the agent's shell tool, and tests the matcher
against that.

Each test runs in a separate process that is stopped after 2 seconds, so such a
hook can add up to 2 seconds to a call. A pattern that does not finish or cannot
be evaluated counts as no match, the hook does not run for that call, and the log
says so. In a dashboard chat, the chat also says so the first time it happens to
each hook. A timed-out answer is not kept, so the next call tries again.

While a `PreToolUse` hook with such a matcher is on, Crew treats it as covering
every tool, so calls the agent would approve on its own ask for permission and the
hook runs at that gate. Under normal approval those calls ask you, and a task run
without run trust can be refused. One in `~/.kiro/hooks` does this in every Kiro
Agent session, in every folder, and runs with no ask, as that file's other hooks
do.

Such a hook takes its number after its file's other hooks and fires after them,
before the next file's hooks. When the files hold more hooks than the 64 that
run, every other hook is kept before it.

A project folder turned on before Crew read these matchers asks once more when
one of its hook files holds one, whichever backend the chat uses, and its project
hooks wait for that Turn on. A folder you trusted only in kiro-cli runs them with
no ask in Crew, as kiro-cli does.

The engine also reads a plain name or glob as a regular expression (`read` meets
`fs_read` there); Crew keeps reading those as names and globs.

## `register_hook` is a different thing

The `register_hook` MCP tool is **not** a lifecycle hook, despite the name. It
registers a *webhook listener* so an external system can push a message into a
dedicated session later: submit a code review, then let the review bot call back
with the results.

| | Chat lifecycle hook | `register_hook` |
|---|---|---|
| Created by | you, on the Hooks tab | an agent, mid-turn |
| Fires on | one of six session events | an inbound HTTP POST |
| Runs | a shell command you wrote | a fresh agent turn |
| Lives in | the `hooks` list in `hooks.json` | a top-level entry in the same file |

It takes `hook_id` and `context_summary`, both required, and returns the webhook
URL (`/api/hooks/agent`), the session key (`hook:<hook_id>`), and the JSON body
the caller should POST. Calls need a webhook token of the older kind — created
under Settings → Webhooks → Advanced, shown once, then stored hashed; with none
configured every call is refused with 401. Registration is refused outright in Incognito and Temporary
sessions, because the resume context it saves is persistent by definition.

To wake the same chat with its conversation intact, the agent makes a connection
with `webhook_connection` instead: see [inbound webhooks](inbound-webhooks.md),
which also covers tokens, signatures and run history.

## The prompt library

A saved prompt is a reusable message body with a name. The Prompts tab lists
them, and there are two scopes:

| Scope | Location |
|---|---|
| Global | `~/.kiro/prompts` |
| Local | `<project>/.kiro/prompts` |

To use one, start a message with `@<name>`, then a space and anything you want
to add, which reaches the agent after the prompt's text. The name is read only
at the very start of the message; `@<name>` anywhere else is sent as plain
text. The composer's `@` picker lists files, not prompts, so type the name in
full. Three other routes reach the same prompt:

- In a dashboard chat, `/prompts` lists the prompts that chat can see, and
  `/prompts get <name>` runs one there.
- From the Prompts tab, **Send to** picks the destination: a new chat, or one
  of your open sessions.
- The search palette's **Prompts** tab matches names as you type and puts
  `@<name>` in the open chat's composer, or starts a new session with it when
  no chat is open. `Cmd+K` / `Ctrl+K` opens that palette only when
  `dashboard.command_bar_enabled` is `false` (Settings → General → Controls); by
  default the same keys open the Command Bar, which does not list prompts.

A saved prompt must be UTF-8 text; a UTF-8 byte-order mark is accepted. A prompt
saved as UTF-16 or UTF-32 (Windows PowerShell 5.1's `>` writes UTF-16) is not
loaded: `@<name>` and `/prompts get <name>` answer which of the two it is saved
as and to re-save it as UTF-8, and its row on the Prompts tab says the same
where the description goes.

A global prompt can also be a slash command. Add `slash_command: true` to its
frontmatter and `~/.kiro/prompts/review-cr.md` answers to `/review-cr`, with a row
in the composer's `/` menu (its `description:`, or else its first line). It works
wherever the message reaches Kiro Crew as text, such as the dashboard, Telegram, a
cron job or a subagent. Slack and Discord keep a leading `/` for their own
commands, so it does not reach Kiro Crew from there. Webex answers a name made
only of letters (`/standup`) as an unknown command, but passes one with a hyphen
(`/review-cr`). Text typed after the command replaces `{arg}` in the prompt, or
is added at the end when the prompt has no `{arg}`:

```markdown
---
description: Review a code change
slash_command: true
---
Review the change at {arg}. List blocking issues first.
```

The file name starts with a letter and holds only lowercase letters, digits and
hyphens. A name some surface already uses as a command (`/help`, `/new`,
`/review`, a channel's own commands) is not turned into one, so the command
means the same thing everywhere.

Save the file as UTF-8, with or without a byte-order mark. A file saved as
UTF-16 (what Windows PowerShell 5.1's `>` and `Out-File` and Notepad's
"Unicode" option write), or as UTF-32 with a byte-order mark, is not read as a
command. When the file sets `slash_command: true` and Kiro Crew would open it
for its command (its name in lowercase letters, digits and hyphens is not a
built-in command, and the file is the one `/<name>` reads), `kirocrew doctor`
names it under **Saved prompts**, and the log names it once, and again after it
is saved wide again. Re-save it as UTF-8 to get the command.

Built-in names win, including ones added after you saved the prompt. When an
update makes a built-in command of a name you already use, such as `/fork`, the
file stays where it is but stops answering to that name: its row leaves the `/`
menu, and typing the name runs the built-in command. `kirocrew doctor` names
each such file under **Saved prompts**. Rename the file to get the command
back; `@<name>` still finds it under its old name. The reserved names
are listed in `_RESERVED_TOKENS` in `src/kiro_crew/quick_prompts.py`, and each
channel's own commands are on its integration page.

The difference from a steering file is when it applies. A steering document is
loaded without you asking for it, as far as its mode and backend allow; a
prompt is something you reach for. A long request you make weekly is a prompt. A rule that
should hold always is steering.

## Related docs

- [Agents](agents.md): agent specs, and the resources a spec loads
- [Skills](skills.md): markdown knowledge packs; `$<name>` in a message loads one
- [Inbound webhooks](inbound-webhooks.md): the endpoint `register_hook` points at
- [Memory and learning](memory-and-learning.md): the layer steering outranks
- [Dashboard](dashboard.md): where the Steering files, Hooks and Prompts tabs sit
